"""splitter.py — клиентский split траекторий (client-side distillation).

Дизайн: docs/dev-plan/client-side-split-design.md

Идея: самая тяжёлая LLM-стадия пайплайна (split траектории на атомы,
TaskAgent) выполняется на машине разработчика с его моделью (общий
LiteLLM-ключ), а сервер занимает только cluster/edit/canary/reco.

Поток данных (на каждую pending-траекторию из collector.pending()):
  1. content уже обезличен collector'ом (redact_text);
  2. splitter пишет ЗЕРКАЛО: sanitize_trajectory_text(content) →
     <xskill_home>/team_split/<traj_id>.md (+ sidecar <traj_id>.json с model).
     sanitize — та же функция, что сервер применяет к загруженной траектории,
     поэтому line-numbered атомов совпадают побайтово (offsets валидны);
  3. TaskAgent (тот же код, что в standalone) режет зеркало своим LLM и
     сам кладёт атомы в AtomTaskStore(<mirror_root>)/<traj_id>/tasks/;
  4. при загрузке атомы-снапшот прикрепляются к UploadTrajectory.atoms;
     сервер импортирует их (team/server/atom_import.py) и не тратит LLM.

Состояние — файловая система + .split_state.json на траекторию
(filesystem-as-queue, как в standalone): атом-файлы = checkpoint,
last_offset = точка продолжения. Изменённая сессия дорезывается инкрементально;
перезапись файломменьше → сброс атомов и переспил с нуля.

Graceful degradation: нет client.yaml / split.enabled=false / нет llm-секции →
splitter не создаётся, поведение клиента прежнее (сервер режет сам).
Ошибка split → статус failed → траекториягружается без атомов (fallback),
без бесконечных ретраев.
"""
from __future__ import annotations

import json
import logging
import queue
import threading
import time
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger("xskill.team.client.splitter")

CLIENT_CONFIG_NAME = "client.yaml"
DEFAULT_DEFER_TIMEOUT = 3600     # сек: сколько деферить загрузку в ожидании split
DEFAULT_MAX_WORKERS = 1


# ─────────────────────────────────────────────────────────────────
# Конфиг
# ─────────────────────────────────────────────────────────────────

def load_split_config(xskill_home: Path) -> Optional[dict]:
    """Читает ``<xskill_home>/client.yaml`` → секция ``split`` или None.

    None означает «клиентский split выключен» (отсутствует файл, enabled!=true,
    неполная llm-секция). Вызывающий (TeamClient) тогда не создаёт splitter —
    прежнее поведение: траектории режет сервер.
    """
    p = Path(xskill_home) / CLIENT_CONFIG_NAME
    if not p.is_file():
        return None
    try:
        import yaml
        cfg = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except Exception:
        logger.warning("client-split: не удалось прочитать %s — split выключен",
                       p, exc_info=True)
        return None
    split = cfg.get("split") or {}
    if not split.get("enabled", False):
        return None
    llm = split.get("llm") or {}
    if not (llm.get("base_url") and llm.get("model") and llm.get("api_key")):
        logger.warning("client-split: split.enabled=true, но llm-секция неполная "
                       "(base_url/model/api_key) — split выключен")
        return None
    return split


# ─────────────────────────────────────────────────────────────────
# Состояние одной траектории
# ─────────────────────────────────────────────────────────────────

@dataclass
class SplitState:
    traj_id: str
    content_sha256: str = ""
    status: str = "pending"        # pending | in_progress | done | failed
    last_offset: int = 0
    atom_count: int = 0
    first_seen_ts: float = 0.0
    updated_ts: float = 0.0
    error: str = ""


# ─────────────────────────────────────────────────────────────────
# Splittter
# ─────────────────────────────────────────────────────────────────

class ClientSplitter:
    """Фоновый воркер клиентского split'а + маршрутизация загрузок.

    Публичный контракт для TeamClient.collect_and_upload — метод
    :meth:`route`: решает, грузить траекторию сейчас (с атомами / без них)
    или отложить (split ещё идёт), и попутно ставит задачу в очередь.
    """

    def __init__(
        self,
        xskill_home: Path,
        split_cfg: dict,
        *,
        defer_timeout: Optional[int] = None,
        max_workers: Optional[int] = None,
    ):
        self.home = Path(xskill_home)
        self.mirror_root = self.home / "team_split"
        self.state_dir = self.mirror_root / "_states"
        self.mirror_root.mkdir(parents=True, exist_ok=True)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.cfg = split_cfg
        self.defer_timeout = int(
            split_cfg.get("defer_timeout",
                          DEFAULT_DEFER_TIMEOUT if defer_timeout is None else defer_timeout))
        self._max_workers = int(
            split_cfg.get("max_workers",
                          DEFAULT_MAX_WORKERS if max_workers is None else max_workers))
        self._factory_cache = None
        self._q: "queue.Queue[Optional[tuple]]" = queue.Queue()
        self._threads: list[threading.Thread] = []
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._inflight: set[str] = set()

    # ── lifecycle ────────────────────────────────────────────────

    def start(self) -> None:
        for i in range(max(1, self._max_workers)):
            t = threading.Thread(target=self._worker_loop,
                                 name=f"xskill-client-split-{i}", daemon=True)
            t.start()
            self._threads.append(t)
        logger.info("client-split: запущено %d воркер(ов), mirror=%s",
                    len(self._threads), self.mirror_root)

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        for _ in self._threads:
            self._q.put(None)
        for t in self._threads:
            t.join(timeout=timeout)
        self._threads.clear()

    # ── состояние ────────────────────────────────────────────────

    def _state_path(self, traj_id: str) -> Path:
        return self.state_dir / f"{_safe(traj_id)}.json"

    def load_state(self, traj_id: str) -> Optional[SplitState]:
        p = self._state_path(traj_id)
        if not p.is_file():
            return None
        try:
            return SplitState(**json.loads(p.read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError, TypeError):
            logger.warning("client-split: повреждённый state %s", p, exc_info=True)
            return None

    def save_state(self, st: SplitState) -> None:
        st.updated_ts = time.time()
        p = self._state_path(st.traj_id)
        tmp = p.with_suffix(f".{threading.get_ident()}.tmp")
        try:
            tmp.write_text(json.dumps(asdict(st), ensure_ascii=False),
                           encoding="utf-8")
            tmp.replace(p)
        except OSError:
            logger.warning("client-split: не удалось сохранить state %s", p,
                           exc_info=True)

    # ── LLM-фабрика (ленивая) ────────────────────────────────────

    def _get_factory(self):
        if self._factory_cache is None:
            from xskill.agents.agno_factory import make_default_factory
            llm = dict(self.cfg.get("llm") or {})
            rl = self.cfg.get("rate_limit")
            if rl:
                llm["rate_limit"] = {**(llm.get("rate_limit") or {}), **rl}
            self._factory_cache = make_default_factory({"llm": llm}, stage="split")
        return self._factory_cache

    # ── маршрутизация для collect_and_upload ─────────────────────

    def route(self, traj_id: str, content_sha: str,
              content: str = "", model: str = "") -> tuple[str, list]:
        """Решение по одной pending-траектории.

        Возвращает ``(kind, atoms)``:
          - ``("ready", [AtomDTO...])``  — split готов, грузить С атомами;
          - ``("defer", [])``            — split идёт/в очереди, загрузку отложить;
          - ``("fallback", [])``         — грузить БЕЗ атомов (split не удался
                                           или истёк defer_timeout — сервер
                                           порежет сам).
        Побочные эффекты: станция в очередь на split, обновление state.
        """
        st = self.load_state(traj_id)
        now = time.time()
        if st is None:
            st = SplitState(traj_id=traj_id, first_seen_ts=now)
            self.save_state(st)
        elif not st.first_seen_ts:
            st.first_seen_ts = now
            self.save_state(st)

        fresh = (st.status == "done" and st.content_sha256 == content_sha)
        if fresh:
            atoms = self.load_atoms_dto(traj_id)
            if atoms is not None:
                return ("ready", atoms)
            # state говорит done, а атомов нет (сбой диска) — переспилить
            fresh = False

        if fresh is False and st.status == "failed" and st.content_sha256 == content_sha:
            # Отказ зафиксирован для ТОГО ЖЕ контента — не ретраим вечно,
            # грузим без атомов (fallback на серверный split).
            return ("fallback", [])

        expired = (now - st.first_seen_ts) >= self.defer_timeout
        if expired:
            logger.info("client-split: %s — defer_timeout истёк, "
                        "грузим без атомов (server split fallback)", traj_id)
            return ("fallback", [])

        self.submit(traj_id, content_sha, content, model)
        return ("defer", [])

    def submit(self, traj_id: str, content_sha: str,
               content: str = "", model: str = "") -> bool:
        """Поставить задачу split'а в очередь (идемпотентно по in-flight)."""
        with self._lock:
            if traj_id in self._inflight:
                return False
            self._inflight.add(traj_id)
        self._q.put((traj_id, content_sha, content, model))
        return True

    # ── воркер ───────────────────────────────────────────────────

    def _worker_loop(self) -> None:
        while not self._stop.is_set():
            job = self._q.get()
            if job is None:
                self._q.task_done()
                continue
            traj_id, content_sha, content, model = job
            try:
                self._split_one(traj_id, content_sha, content, model)
            except Exception as e:
                logger.exception("client-split: ошибка split'а %s", traj_id)
                st = self.load_state(traj_id) or SplitState(traj_id=traj_id)
                st.status = "failed"
                st.content_sha256 = content_sha
                st.error = f"{type(e).__name__}: {e}"[:500]
                self.save_state(st)
            finally:
                with self._lock:
                    self._inflight.discard(traj_id)
                self._q.task_done()

    def _split_one(self, traj_id: str, content_sha: str,
                   content: str, model: str) -> None:
        from xskill.pipeline.atom import AtomTaskStore
        from xskill.utils.sanitize import sanitize_trajectory_text

        st = self.load_state(traj_id) or SplitState(traj_id=traj_id,
                                                    first_seen_ts=time.time())
        st.status = "in_progress"
        st.content_sha256 = content_sha
        self.save_state(st)

        # 1. зеркало: sanitize(content) — ровно то, что сервер получит после
        #    своего sanitize_trajectory_text(uploaded). offsets совпадут побайтово.
        mirror_text = sanitize_trajectory_text(content)
        mirror_md = self.mirror_root / f"{traj_id}.md"
        mirror_md.write_text(mirror_text, encoding="utf-8")
        sidecar = self.mirror_root / f"{traj_id}.json"
        sidecar.write_text(json.dumps({"model": model or ""}, ensure_ascii=False),
                           encoding="utf-8")

        store = AtomTaskStore(self.mirror_root)
        total_lines = len(mirror_text.splitlines())

        # 2. перезапись файлом меньше, чем прошлый split: это rewrite — старые offsets ядовиты → сброс.
        last_off = store.last_offset(traj_id)
        if last_off > total_lines + 1:
            logger.info("client-split: %s — файл уменьшился (%d > %d строк), "
                        "сброс атомов", traj_id, last_off, total_lines + 1)
            self._reset_atoms(store, traj_id)

        # 3. split тем же TaskAgent, что в standalone (resume из last_offset).
        from xskill.agents.task_agent import TaskAgent
        agent = TaskAgent(
            agno_agent_factory=self._get_factory(),
            store=store,
            traj_root=self.mirror_root,
            skill_dir=None,
            interests=None,
            logs_dir=self.home / "logs",
        )
        t0 = time.monotonic()
        try:
            from xskill.usage import use_step
            with use_step("atom_split"):
                atoms = agent.run(traj_id=traj_id, traj_path=mirror_md)
        finally:
            dt = time.monotonic() - t0

        all_atoms = store.list_by_traj(traj_id)
        st.status = "done"
        st.content_sha256 = content_sha
        st.last_offset = store.last_offset(traj_id)
        st.atom_count = len(all_atoms)
        st.error = ""
        self.save_state(st)
        logger.info("client-split: %s готов — %d атомов за %.1fs (+%d новых)",
                    traj_id, len(all_atoms), dt, len(atoms))

    @staticmethod
    def _reset_atoms(store, traj_id: str) -> None:
        task_dir = store._traj_dir(traj_id)  # within-package доступ к layout
        if task_dir.is_dir():
            for f in task_dir.iterdir():
                is_atom = f.name.startswith("atom_") and f.suffix == ".json"
                is_tmp = f.name.startswith(".atom_") and f.name.endswith(".tmp")
                if is_atom or is_tmp:
                    try:
                        f.unlink()
                    except OSError:
                        pass
        try:
            store.remove_locations_for_trajs([traj_id])
        except Exception:
            logger.warning("client-split: очистка индексов не удалась %s",
                           traj_id, exc_info=True)

    # ── атомы → DTO для upload ───────────────────────────────────

    def load_atoms_dto(self, traj_id: str) -> Optional[list]:
        """Полный снапшот атомов траектории как list[AtomDTO] (или None).

        raw_segment НЕ передаём: сервер дорисует его из приложенной
        траектории (см. atom_import.validate_atoms) — payload вдвое меньше.
        """
        try:
            from xskill.pipeline.atom import AtomTaskStore
            from xskill.team.shared.protocol import AtomDTO
            store = AtomTaskStore(self.mirror_root)
            atoms = store.list_by_traj(traj_id)
            if not atoms:
                return None
            return [
                AtomDTO(
                    atom_id=a.atom_id,
                    traj_id=a.traj_id,
                    offset_start=a.offset_start,
                    offset_end=a.offset_end,
                    intent=a.intent,
                    summary=a.summary,
                    tags=list(a.tags),
                    used_skills=list(a.used_skills),
                    ux_score=a.ux_score,
                    pre_atom_id=a.pre_atom_id,
                    post_atom_id=a.post_atom_id,
                    context_prefix=a.context_prefix,
                    raw_segment="",
                )
                for a in atoms
            ]
        except Exception:
            logger.warning("client-split: не удалось собрать атомы %s",
                           traj_id, exc_info=True)
            return None


def _safe(traj_id: str) -> str:
    """traj_id санитизирован при ingest, но на всякий случай — без /."""
    return traj_id.replace("/", "_").replace("..", "_")