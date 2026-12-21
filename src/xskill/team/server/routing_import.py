"""routing_import.py — применение клиентских routing proposals (client-side cluster v1).

Дизайн: docs/dev-plan/client-side-split-design.md + FORK-CHANGELOG.

Клиент после локального split'а прогоняет лёгкий LLM-роутер по каталогу
существующих навыков (``catalog_block`` из /sync) и присылает предложения
«атом → навык → weightscore» (AtomDTO.routing_proposals). Сервер:

  - валидирует предложения: навык существует в skill_dir, weightscore — int
    1..10, note ≤ 200 символов, ≤ 3 предложений на атом; невалидные молча
    отбрасываются;
  - пишет кандидатов в ``<skill>/.candidates.yml`` тем же атомарным путём, что
    ``add_task_to_skill`` (``candidates.add_atom_contributions`` под
    ``skill_repo_lock``);
  - помечает ``atom.clustered = True`` (durable consumption marker) — watcher
    больше не отправит атом в серверный TCA;
  - атомы без валидных предложений не трогаются → серверный TCA (fallback).

Создание новых навыков остаётся исключительно за серверным TCA.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Iterable, Optional

from xskill.pipeline.atom import AtomTaskStore
from xskill.skill import candidates as C

logger = logging.getLogger("xskill.team.routing_import")

MAX_PROPOSALS_PER_ATOM = 3
MAX_NOTE_LEN = 200


def _existing_skill_slugs(skill_dir: Optional[Path]) -> set[str]:
    """Slug'и существующих навыков-репозиториев в skill_dir (с SKILL.md)."""
    if not skill_dir:
        return set()
    root = Path(skill_dir)
    if not root.is_dir():
        return set()
    out: set[str] = set()
    for d in root.iterdir():
        if d.is_dir() and not d.name.startswith(".") and (d / "SKILL.md").is_file():
            out.add(d.name)
    return out


def apply_routing_proposals(
    *,
    skill_dir: Optional[Path],
    sessions_dir: Path,
    imported_atoms: Iterable,
    proposals_by_atom: dict[str, list[tuple[str, int, str]]],
    db_path: Optional[Path] = None,
) -> int:
    """Применить клиентские предложения маршрутизации.

    Возвращает число атомов, принятых через клиентскую маршрутизацию.
    Невалидные предложения отбрасываются поштучно; атом без валидных
    предложений остаётся unconsumed (его заберёт серверный TCA).
    """
    slugs = _existing_skill_slugs(skill_dir)
    if not slugs or not proposals_by_atom:
        return 0
    store = AtomTaskStore(sessions_dir)
    consumed = 0
    for atom in imported_atoms:
        raw = proposals_by_atom.get(atom.atom_id) or []
        valid: list[tuple[str, int, str]] = []
        seen: set[str] = set()
        for name, ws, note in raw[:MAX_PROPOSALS_PER_ATOM]:
            name = str(name or "").strip()
            if name not in slugs or name in seen:
                continue
            if isinstance(ws, bool) or not isinstance(ws, int) or not (1 <= ws <= 10):
                continue
            seen.add(name)
            valid.append((name, ws, str(note or "")[:MAX_NOTE_LEN]))
        if not valid:
            continue
        applied = False
        for name, ws, note in valid:
            try:
                C.add_atom_contributions(
                    Path(skill_dir) / name, [(atom.atom_id, ws, note)])
                applied = True
                try:
                    from xskill.pipeline.registry import record_atom_adoption
                    record_atom_adoption(
                        atom_id=atom.atom_id, skill=name,
                        weightscore=ws, was_new=True, db_path=db_path,
                    )
                except Exception:  # pylint: disable=broad-exception-caught
                    logger.debug("routing adoption telemetry skipped", exc_info=True)
            except Exception:
                logger.warning(
                    "routing proposal apply failed atom=%s skill=%s",
                    atom.atom_id, name, exc_info=True,
                )
        if applied:
            atom.clustered = True
            store.save(atom)
            consumed += 1
    return consumed