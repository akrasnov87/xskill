"""atom_import.py — импорт клиентских атомов в /upload (client-side split).

Дизайн: docs/dev-plan/client-side-split-design.md

Клиент режет траекторию у себя (TaskAgent + свой LLM) и присылает атомы
вместе с траекторией. Сервер валидирует их и кладёт в AtomTaskStore —
watcher потом видит ``last_offset`` у EOF и стадия split не тратит LLM
(TaskAgent.run: ``resume_line > total_lines → return []``). Частичное
покрытие тоже легально: сервер дорезжет хвост своим TaskAgent'ом
(инкрементальное продолжение от last_offset).

Модель доверия: атомы — НЕДОВЕРЕННЫЙ вход. Жёсткая валидация схемы,
лимитов и тайлинга; при любом несоответствии атомы отбрасываются ЦЕЛИКОМ
(fallback — серверный split), а устаревшие атомы этой траектории сбрасываются
(контент траектории изменился → старые offsets невалидны).

``ux_score`` приходит от клиента (его считает TaskAgent — тот же промпт,
что теперь исполняется на клиенте) и валидируется здесь: только int 1..10
или None. ``clustered`` выставляет только серверный cluster-агент (в DTO
поля нет — жёстко False).
"""
from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import TYPE_CHECKING

from xskill.pipeline.atom import AtomTask, AtomTaskStore
from xskill.utils.sanitize import sanitize_trajectory_text

if TYPE_CHECKING:
    from xskill.team.shared.protocol import AtomDTO

logger = logging.getLogger("xskill.team.atom_import")

# atom_<traj_id>_<NNNN> — формат, который использует standalone TaskAgent
ATOM_ID_RE = re.compile(r"^atom_(?P<traj>traj_[A-Za-z0-9_.\-]+)_(?P<seq>\d{4})$")

# ── Лимиты (защита от неограниченного payload от недоверенного клиента) ──
MAX_ATOMS_PER_TRAJ = 512
MAX_INTENT_LEN = 2_000
MAX_SUMMARY_LEN = 8_000
MAX_RAW_SEGMENT_LEN = 200_000
MAX_CONTEXT_PREFIX_LEN = 4_000
MAX_TAGS = 32
MAX_TAG_LEN = 64
MAX_SKILLS_PER_ATOM = 32


class AtomImportError(ValueError):
    """Атомы не прошли валидацию — импорт отклонён целиком (fallback)."""


def _clean_field(value: str, limit: int, field: str) -> str:
    """Тот же sanitize, что и для траектории, + строгий лимит длины."""
    cleaned = sanitize_trajectory_text(value or "")
    if len(cleaned) > limit:
        raise AtomImportError(f"{field}: длиннее лимита {limit}")
    return cleaned


def _clean_list(values: list[str], limit_count: int, limit_len: int,
                field: str) -> list[str]:
    if len(values) > limit_count:
        raise AtomImportError(f"{field}: больше {limit_count} элементов")
    out = []
    for v in values:
        cv = sanitize_trajectory_text(v or "").strip()
        if len(cv) > limit_len:
            raise AtomImportError(f"{field}: элемент длиннее {limit_len}")
        if cv:
            out.append(cv)
    return out


def validate_atoms(
    traj_id: str,
    model: str,
    atoms: list["AtomDTO"],
    clean_text: str,
) -> tuple[list[AtomTask], bool]:
    """Проверить DTO-атомы и собрать AtomTask. Возвращает (атомы, покрыт_ли_EOF).

    Инварианты (зеркалят контракт standalone TaskAgent):
      - первый атом начинается с строки 1;
      - интервалы тайлятся [start, end) без щелей и наложений;
      - offset_end не больше (число строк + 1);
      - atom_id уникален, по формату и к своей траектории;
      - intent/summary непустые после чистки.
    Покрытие до EOF НЕ обязательно: недорезанный хвост дорежет серверный
    TaskAgent (инкрементальный resume от last_offset).
    """
    if not atoms:
        raise AtomImportError("пустой список атомов")
    if len(atoms) > MAX_ATOMS_PER_TRAJ:
        raise AtomImportError(f"больше {MAX_ATOMS_PER_TRAJ} атомов на траекторию")

    total_lines = len(clean_text.splitlines())
    ordered = sorted(atoms, key=lambda a: a.offset_start)
    seen_ids: set[str] = set()
    result: list[AtomTask] = []
    prev_end: int | None = None

    for a in ordered:
        if a.traj_id != traj_id:
            raise AtomImportError(f"atom_id={a.atom_id}: traj_id не совпадает")
        m = ATOM_ID_RE.match(a.atom_id)
        if not m or m.group("traj") != traj_id:
            raise AtomImportError(f"некорректный atom_id: {a.atom_id!r}")
        if a.atom_id in seen_ids:
            raise AtomImportError(f"дубликат atom_id: {a.atom_id}")
        seen_ids.add(a.atom_id)

        if a.offset_start < 1:
            raise AtomImportError(f"{a.atom_id}: offset_start < 1")
        if a.offset_end <= a.offset_start:
            raise AtomImportError(f"{a.atom_id}: offset_end <= offset_start")
        if a.offset_end > total_lines + 1:
            raise AtomImportError(
                f"{a.atom_id}: offset_end={a.offset_end} вне файла "
                f"({total_lines} строк)")
        if prev_end is not None and a.offset_start != prev_end:
            raise AtomImportError(
                f"{a.atom_id}: щель/наложение — предыдущий атом кончился "
                f"на {prev_end}, этот начинается с {a.offset_start}")
        prev_end = a.offset_end

        intent = _clean_field(a.intent, MAX_INTENT_LEN, f"{a.atom_id}.intent")
        if not intent.strip():
            raise AtomImportError(f"{a.atom_id}: пустой intent")
        summary = _clean_field(a.summary, MAX_SUMMARY_LEN, f"{a.atom_id}.summary")
        if not summary.strip():
            raise AtomImportError(f"{a.atom_id}: пустой summary")
        raw_segment = _clean_field(
            a.raw_segment, MAX_RAW_SEGMENT_LEN, f"{a.atom_id}.raw_segment")
        if not raw_segment.strip():
            # Клиент может не слать raw_segment — дорисовываем из приложенной
            # траектории: экономит payload (~2x на полного тайлинга) и
            # гарантирует побайтовое совпадение с санитизированным контентом.
            _lines = clean_text.splitlines(keepends=True)
            raw_segment = "".join(_lines[a.offset_start - 1:a.offset_end - 1])
        context_prefix = _clean_field(
            a.context_prefix, MAX_CONTEXT_PREFIX_LEN, f"{a.atom_id}.context_prefix")
        tags = _clean_list(a.tags, MAX_TAGS, MAX_TAG_LEN, f"{a.atom_id}.tags")
        used_skills = _clean_list(
            a.used_skills, MAX_SKILLS_PER_ATOM, MAX_TAG_LEN,
            f"{a.atom_id}.used_skills")

        # ux_score: от клиентского TaskAgent, но диапазон проверяем строго.
        ux_score = a.ux_score
        if ux_score is not None:
            if (isinstance(ux_score, bool) or not isinstance(ux_score, int)
                    or not (1 <= ux_score <= 10)):
                raise AtomImportError(
                    f"{a.atom_id}: ux_score вне диапазона 1..10: {ux_score!r}")

        result.append(AtomTask(
            atom_id=a.atom_id,
            traj_id=traj_id,
            offset_start=a.offset_start,
            offset_end=a.offset_end,
            intent=intent,
            summary=summary,
            tags=tags,
            used_skills=used_skills,
            ux_score=ux_score,      # валидировано выше (1..10 или None)
            pre_atom_id=a.pre_atom_id,
            post_atom_id=a.post_atom_id,
            context_prefix=context_prefix,
            raw_segment=raw_segment,
            source_model=model,     # как в standalone: наследуется от sidecar
            clustered=False,        # только серверный cluster-агент
        ))

    if result[0].offset_start != 1:
        raise AtomImportError("первый атом должен начинаться со строки 1")
    covered_eof = result[-1].offset_end >= total_lines + 1
    return result, covered_eof


def reset_traj_atoms(store: AtomTaskStore, traj_id: str) -> int:
    """Удалить все атом-файлы траектории и строки индексов. Возвращает count.

    Вызывается ПЕРЕД re-import: контент траектории мог измениться (новая sha),
    старые offsets невалидны. Индексы чистятся штатным
    remove_locations_for_trajs (location + vector projection).
    """
    task_dir = store._traj_dir(traj_id)  # within-package доступ к layout
    removed = 0
    if task_dir.is_dir():
        for f in task_dir.iterdir():
            is_atom_json = f.name.startswith("atom_") and f.suffix == ".json"
            is_tmp = f.name.startswith(".atom_") and f.name.endswith(".tmp")
            if is_atom_json or is_tmp:
                try:
                    f.unlink()
                    removed += 1
                except OSError:
                    logger.warning("reset: не удалось удалить %s", f, exc_info=True)
    try:
        store.remove_locations_for_trajs([traj_id])
    except Exception:
        logger.warning("reset: очистка индексов не удалась traj=%s",
                       traj_id, exc_info=True)
    return removed


def import_client_atoms(
    *,
    sessions_dir: Path,
    traj_id: str,
    model: str,
    atoms: list["AtomDTO"],
    clean_text: str,
) -> tuple[int, bool]:
    """Валидировать и импортировать атомы клиентского split'а.

    Порядок: validate → reset старых → save_many. При AtomImportError старые
    атомы ВСЁ РАВНО сбрасываются (они устарели относительно нового контента),
    а вызывающий получает исключение и уходит на серверный split (fallback).

    Возвращает (импортировано_атомов, покрыт_ли_EOF).
    """
    store = AtomTaskStore(sessions_dir)
    try:
        validated, covered_eof = validate_atoms(traj_id, model, atoms, clean_text)
    except AtomImportError:
        reset_traj_atoms(store, traj_id)
        raise
    reset_traj_atoms(store, traj_id)
    paths = store.save_many(validated)
    if len(paths) != len(validated):
        raise AtomImportError(
            f"save_many сохранил {len(paths)} из {len(validated)} атомов")
    return len(validated), covered_eof