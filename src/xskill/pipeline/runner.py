"""
pipeline/runner.py -- 流水线式目录监听器 + AtomTask 流水线核心入口
====================================================================

每条轨迹独立流转，四类任务互不占用线程：

  discovered → meta_extracting → meta_done → indexed → processing → done

每次扫描：
  1. 发现新文件
  2. 对每条 discovered 提交 meta 提取任务（不等待）
  3. 对每条 meta_done 提交 embedding 任务（不等待）
  4. 对每条 indexed 提交 process_traj 任务（不等待）
  5. 提交全局 Cluster batch、收割已完成的 futures
  6. 解析 xskill header → ux_score

split / cluster / edit / embed 各自在独立的有界线程池中异步执行。

本模块还含 AtomTask 流水线核心入口 ``process_atom_task``（原 process.py）：
v2 (AtomTask) 流水线下，对一个 atom 的"cluster → 触发 SkillEdit"是单一原子
操作。``api/sse.py`` 与本模块的 ``DirectoryWatcher`` 都调它。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import threading
import time
from collections import deque
from concurrent.futures import CancelledError, Future
from functools import partial
from pathlib import Path

from xskill.config import (
    interests_config,
    interests_fingerprint,
    read_agent_worker_pools,
    read_interests_config,
)
from xskill.pipeline.registry import (
    ProcessAction,
    TrajectoryStatus,
    list_watch_dirs,
    list_watcher_dirs,
    discover_trajectories,
    get_pending_traj_ids,
    get_trajs_by_status,
    mark_indexed,
    mark_skill_used,
    mark_not_fit,
    reset_not_fit_for_interest_change,
    update_traj_status,
    increment_retry,
)
from xskill.pipeline.trajectory import parse_traj_header
from xskill.pipeline.trajectory import validate_trajectory_source
from xskill.usage import use_step

logger = logging.getLogger("xskill.watcher")


def _with_distillation_policy(function):
    """Bind immutable run authority also for watcher callbacks and direct calls."""
    from functools import wraps

    @wraps(function)
    def bound(self, *args, **kwargs):
        if not getattr(self, "restricted_distillation", False):
            return function(self, *args, **kwargs)
        from xskill.skill.write_policy import use_write_policy
        from xskill.ecosystems.install_ledger import use_ledger
        from contextlib import ExitStack
        with ExitStack() as bindings:
            bindings.enter_context(use_write_policy(self.distillation_policy))
            ledger = getattr(self, "installation_ledger", None)
            if ledger is not None:
                bindings.enter_context(use_ledger(ledger))
            return function(self, *args, **kwargs)
    return bound

# После стольких последовательных неудач SkillEdit N=1 поднимаем error-балл планировщика, чтобы впереди бежали другие навыки.
SKILL_EDIT_N1_FAIL_DEPRIORITIZE = 3

# Отображение action → status для v2 (пайплайн AtomTask)
# splitting → split_done → indexed → clustering → done
_ACTION_STATUS = {
    "clustered": "done",
    "skip": "indexed",
    "error": "error",
}

def _agent_context_llm_config(
    config: dict, stage: str, *, inherit_skill: bool,
) -> dict:
    """Resolve settings read by an Agent outside the model factory.

    SkillEdit historically inherited non-empty ``llm_skill`` values, including
    explicit ``False`` and ``0``; TaskCluster historically read only ``llm``.
    Keep those contracts while applying the new explicit stage override last.
    """
    result = dict(config.get("llm", {}) or {})
    sections = []
    if inherit_skill:
        sections.append(config.get("llm_skill", {}) or {})
    sections.append(((config.get("llm_agents", {}) or {}).get(stage, {}) or {}))
    for section in sections:
        result.update({
            key: value for key, value in section.items()
            if value not in (None, "")
        })
    return result


def _install_thread_event_loop() -> None:
    """给工作线程装一个事件循环（Python 3.9 兼容）。

    Python 3.9 上，在没有事件循环的非主线程里构造 asyncio 对象（如
    ``asyncio.Lock()``）会 ``raise RuntimeError``。``agno`` 在模块导入期就
    构造了一个 ``asyncio.Lock()``，而 watcher 线程 / pool 工作线程会懒加载
    agno —— 不显式给线程装循环,导入即崩。3.10+ 的 ``asyncio.Lock()`` 不在
    构造期抓 loop,本函数对其无影响。
    """
    asyncio.set_event_loop(asyncio.new_event_loop())


class DirectoryWatcher:
    """流水线式目录监听器。每条 traj 独立流转，不分批不阻塞。

    v2 状态机：
      discovered → splitting → split_done → indexed → done

    与 v1 (meta-level) 的差异：
    - splitting 阶段调 TaskAgent 拆 AtomTask，落盘到 ``<traj_root>/<traj_id>/tasks/``
    - indexed 阶段增量维护 Atom SQLite 向量投影；``index.pkl`` 仅作发现标记
    - cluster 阶段**跨轨迹池化**：把所有 indexed 轨迹里尚未落地的 atom 汇成一池，
      按 ``cluster.batch_size`` 分批，提交给全局 cluster pool。
    - indexed → done 由 ``_reconcile_indexed_atoms`` 标：一条轨迹的 atom 全部落进某个
      skill 的 ``.candidates.yml`` 时才 done（文件系统即队列，天然去重+断点续传）。
    """

    def __init__(self, *, llm=None, embed_client=None, config=None,
                 skill_dir=None, poll_interval=5.0, pool_config=None,
                 max_retries=3, db_path=None,
                 store=None, agno_agent_factory=None, home_root=None,
                 xskill_home=None, config_path=None,
                 logs_dir=None,
                 spill_root=None,
                 usage_ledger=None,
                 server_mode=False, install_history_path=None,
                 on_poll_hook=None, native_distill=True,
                 distillation_store=None, distillation_policy=None):
        self.llm = llm
        self.embed_client = embed_client
        self.usage_ledger = usage_ledger
        self.config = config or {}
        self.skill_dir = Path(skill_dir) if skill_dir else None
        # home_root: target root для install_to_claude_code. Продакшн daemon не
        # передаёт (None) → берётся server._home_root() (по умолчанию Path.home()). Тесты
        # обязаны явно передавать tmp_path, чтобы не замусоривать реальный ~/.claude/skills/.
        self.home_root = Path(home_root) if home_root else None
        # server_mode: режим team server. server — чистый сервер: не ставит навыки в
        # локальную экосистему, не делает canary-поворотов на одиночной машине, не втягивает локальные ручные правки обратно (ручные правки идут через client
        # push-edit → ветка user-staging/<client_id>). Только крутит agent-пайплайн
        # (split/cluster/SkillEdit/canary-решения) + CS-атрибуционный скоринг.
        self.server_mode = bool(server_mode)
        # When an external algorithm kernel is selected, the platform must
        # still discover and split trajectories. Native SkillEdit is the
        # part that must stay off so OpenEarth (or another kernel) owns
        # Skill production. Cluster submission is gated the same way so
        # the native classifier does not create baby skills that occupy
        # names the external kernel would publish.
        self.native_distill = bool(native_distill)
        from xskill.skill.write_policy import DistillationPolicy
        self.distillation_store = distillation_store
        self.distillation_policy = distillation_policy or (
            distillation_store.policy() if distillation_store is not None
            else DistillationPolicy()
        )
        self.restricted_distillation = self.distillation_policy.mode != "auto"
        self._distillation_cursors = {}
        if self.restricted_distillation and (
            self.server_mode or not self.native_distill or distillation_store is None
        ):
            raise ValueError("restricted distillation requires a local native run store")
        # Корень собственного состояния XSkill и home_root экосистемы Agent — разные типы путей, смешивать нельзя.
        from xskill.config import XSKILL_HOME
        xskill_state_root = (
            Path(xskill_home)
            if xskill_home is not None
            else (self.distillation_store.db_path.parent
                  if self.restricted_distillation else XSKILL_HOME)
        ).expanduser().resolve()
        self.installation_ledger = None
        if self.restricted_distillation:
            from xskill.ecosystems.install_ledger import InstallLedger
            state = self.distillation_store.db_path.parent
            self.installation_ledger = InstallLedger(
                state / "installations.sqlite", staging_root=state / "removal-staging",
            )
        self.install_history_path = (
            Path(install_history_path) if install_history_path
            else xskill_state_root / "install_history.jsonl"
        )
        # Сохраняем только ещё не восстановившиеся текущие сбои обратной синхронизации; copy-on-write даёт потоку отчёта о состоянии
        # стабильный срез для чтения и не даёт каждому опросу дублировать одну и ту же неисправность в install_history.
        self._reverse_sync_failures: dict[str, str] = {}
        # Пакетный flush холодного старта: после того как rebuild записал файл COLD_START, watcher ждёт простоя пайплайна и потом
        # делает один проход SkillEdit-скана; это состояние XSkill, с home_root экосистемы смешивать нельзя.
        from xskill.pipeline.cold_start import ColdStartSignal
        self._cold_start_signal = ColdStartSignal(xskill_state_root)
        self.config_path = (
            Path(config_path)
            if config_path is not None
            else xskill_state_root / "config.yaml"
        ).expanduser().resolve()
        self.logs_dir = (
            Path(logs_dir)
            if logs_dir is not None
            else xskill_state_root / "logs"
        ).expanduser().resolve()
        self.spill_root = (
            Path(spill_root)
            if spill_root is not None
            else xskill_state_root / "tmp" / "spill"
        ).expanduser().resolve()
        self.poll_interval = poll_interval
        watcher_config = self.config.get("watcher") or {}
        configured_reconcile_interval = watcher_config.get(
            "full_reconcile_interval",
        )
        # Production defaults to a low-frequency correctness sweep.  Tests and
        # direct callers traditionally use poll_interval=0 to request an eager
        # scan on every call, so preserve that behavior unless configured.
        if configured_reconcile_interval is None:
            configured_reconcile_interval = 60.0 if poll_interval > 0 else 0.0
        self.full_reconcile_interval = max(
            0.0,
            float(configured_reconcile_interval),
        )
        # watch_dir_id -> ((device, inode, directory mtime ns), last full scan)
        # Only the watcher thread reads/writes this map.
        self._discovery_snapshots: dict[int, tuple[tuple[int, int, int], float]] = {}
        self._last_skill_edit_reconcile_ts: float | None = None
        self._last_cluster_catalog_reconcile: float | None = None
        self.max_retries = max_retries
        self.db_path = db_path
        # Хук, вызываемый каждый круг _loop перед _scan_once: чтобы логика server-стороны «обнаружение
        # экосистем + запуск ingester» отрабатывала каждый круг (подхватывая агентов, установленных уже при работающем daemon).
        # Идемпотентность хука обеспечивается in-check'ом server._watcher_ref[f"ingester_{eco}"].
        # Исключение из хука не должно валить цикл watcher'а — после catch только запись в лог.
        self.on_poll_hook = on_poll_hook

        default_pools = {
            "split": {"workers": 24, "llm_weight": 6},
            "cluster": {"workers": 8, "batch_size": 8, "llm_weight": 3},
            "edit": {"workers": 4, "batch_size": 5, "llm_weight": 1},
            "embed": {"workers": 4},
        }
        self.pool_config = pool_config or default_pools
        self.cluster_batch_size = int(self.pool_config["cluster"]["batch_size"])
        self.skill_edit_batch_size = int(
            self.pool_config["edit"].get("batch_size", 5)
        )
        self.interests = interests_config(self.config)
        self.interest_fingerprint = interests_fingerprint(self.interests)

        # Инъекция v2: AtomTaskStore + фабрика agno-агента
        # При store=None этот watcher не может запускать splitting/clustering (может работать только ux_score)
        self.store = store
        self.agno_agent_factory = agno_agent_factory

        self._stop = threading.Event()
        self._pause = threading.Event()
        self._wake = threading.Event()
        self._drain_lock = threading.Lock()
        self._drain_token: str | None = None
        self._drain_ready = False
        self._inline_task: str | None = None
        self._thread: threading.Thread | None = None
        from xskill.pipeline.worker_runtime import BoundedExecutor, ClusterWriteQueue
        self._pools = {
            name: BoundedExecutor(name, int(self.pool_config[name]["workers"]))
            for name in ("split", "cluster", "edit", "embed")
        }
        # TaskScope writes are intentionally serialized: generation publication,
        # override replay and SQLite projection share one transaction boundary.
        self._task_graph_pool = BoundedExecutor("task_graph", 1)
        from xskill.tasks.service import TaskGraphService
        self._task_graph_service = TaskGraphService(
            state_root=xskill_state_root,
            db_path=Path(db_path) if db_path is not None else None,
            server_mode=self.server_mode,
            config=self.config,
        )
        self.cluster_write_queue = ClusterWriteQueue()
        self._futures: dict[Future, dict] = {}
        # Only the watcher thread mutates these scheduling collections.
        self.pending_atoms: deque[str] = deque()
        self.claimed_atoms: set[str] = set()
        self.cluster_futures: set[Future] = set()
        self._round_new_atoms: list[str] = []
        self._pool_hot_fingerprint = self._pools_hot_fingerprint(self.pool_config)
        self._pool_disk_fingerprint_at_start = self._read_pool_disk_fingerprint()
        from xskill.utils.rate_limit import set_llm_pool_weights
        set_llm_pool_weights(self._llm_pool_weights())
        # SkillEdit baby: при провале переваривания на N=1 освобождаем worker; следующий круг watcher'а идёт от 1
        # и далее; после успешного checkpoint'а агент сам восстанавливает значение по умолчанию из конфига. Только в памяти,
        # после рестарта процесса само вернётся к значению из конфига.
        self._skill_edit_retry_batch_sizes: dict[Path, int] = {}
        # Счётчик последовательных неудач при N=1; по достижении SKILL_EDIT_N1_FAIL_DEPRIORITIZE раз поднимаем
        # error_count, и в планировании оно встаёт в хвост (без вечного error и без экспоненциального backoff).
        self._skill_edit_n1_fail_counts: dict[Path, int] = {}
        self._skill_edit_error_counts: dict[Path, int] = {}
        self._last_poll: float | None = None
        self._started_at = time.time()
        # Троттлинг поворота canary на одиночной машине: timestamp последнего реального запуска _reconcile_skill_sides.
        # None = никогда не запускался (в первом scan обязательно один раз).
        self._last_rotate_ts: float | None = None
        # Обычный опрос canary читает активное множество из catalog; этот timestamp управляет редкой сверкой с фактовым источником на диске.
        self._last_canary_catalog_reconcile_ts: float | None = None
        self._stats = {
            "polls": 0, "new_trajs": 0,
            "atoms_extracted": 0,    # v2: накопленное число атомов (вместо meta_extracted)
            "indexed": 0,            # число перестроений индекса по-прежнему учитывается
            "atoms_clustered": 0,    # v2: накопленное число вызовов cluster
            "skills_edited": 0,      # v2: число триггернутых SkillEdit
            "scores": 0, "errors": 0, "retries": 0,
            "task_graph_generations": 0,
        }
        # generate и SkillEdit используют общий edit-пул; завершение/провал пишутся отдельно — для четвёртой колонки пайплайна.
        self._generate_completed = 0
        self._generate_failed = 0

    def _distillation_skill_paths(self):
        if self.restricted_distillation:
            return [self.skill_dir / self.distillation_policy.target_skill]
        return sorted(self.skill_dir.iterdir())

    def _distillation_allows(self, path):
        return (not self.restricted_distillation
                or Path(path) == self.skill_dir / self.distillation_policy.target_skill)

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="xskill-watcher")
        self._thread.start()
        logger.info("watcher started (interval=%.1fs, four independent pools)", self.poll_interval)

    def stop(self, *, wait=False):
        self._stop.set()
        self._wake.set()
        if self._thread:
            # Поток watcher'а — daemon, не обязательно досиживать весь poll-цикл (дефолтные 30s+5s
            # протянут graceful shutdown дольше stopwaitsecs у supervisor); после короткого ожидания сразу отказываемся
            self._thread.join(timeout=None if wait else 5)
        # cancel_futures: задачи в очереди, не начавшиеся, отбрасываются. Запущенные worker'ы
        # останавливаются событием SHUTTING_DOWN (цикл повторов agno_factory), здесь их не ждём.
        for pool in self._pools.values():
            pool.shutdown(wait=wait, cancel_futures=True)
        self._task_graph_pool.shutdown(wait=wait, cancel_futures=True)
        self.cluster_write_queue.shutdown(wait=wait)
        if wait and self._drain_ready:
            self._harvest_drained()
        logger.info("watcher stopped")

    def set_drain(self, token: str | None) -> None:
        with self._drain_lock:
            if token == self._drain_token:
                return
            for pool in (*self._pools.values(), self._task_graph_pool):
                pool.set_paused(token is not None)
            self._drain_ready = False
            self._drain_token = token
        self._wake.set()

    @property
    def drain_status(self):
        with self._drain_lock:
            token, ready = self._drain_token, self._drain_ready
        if token is None:
            return None
        labels = {"split": "轨迹拆分", "cluster": "聚类", "edit": "技能编辑",
                  "embed": "向量化", "graph": "任务图更新"}
        tasks = []
        inline_task = self._inline_task
        if inline_task is not None:
            tasks.append(inline_task)
        for name, pool in {**self._pools, "graph": self._task_graph_pool}.items():
            for seat in pool.status["seats"]:
                if seat is not None:
                    task = seat["task"]
                    target = task.get("skill_name") or task.get("traj_id") or task.get("job_id")
                    tasks.append(f"{labels[name]} · {target}" if target else labels[name])
        if not tasks and not ready:
            tasks.append("扫描或结果写入")
        return {"token": token, "ready": ready, "tasks": tasks}

    @_with_distillation_policy
    def _harvest_drained(self):
        self._harvest()

    def pause(self):
        self._pause.set()
        logger.info("watcher paused")

    def resume(self):
        self._pause.clear()
        logger.info("watcher resumed")

    @property
    def is_paused(self):
        return self._pause.is_set()

    @property
    def is_running(self):
        return self._thread is not None and self._thread.is_alive()

    @property
    def stats(self):
        """Watcher-only scan state retained by ``/watcher/status``."""
        return {
            **self._stats,
            "last_scan": self._last_poll,
            "scans": self._stats["polls"],
            "running": self.is_running,
            "paused": self.is_paused,
            **({"distillation": self.distillation_store.status()}
               if self.restricted_distillation else {}),
        }

    @property
    def agent_worker_status(self):
        from xskill.utils.rate_limit import request_limiter_status

        reverse_sync_failures = self._reverse_sync_failures
        return {
            "pid": os.getpid(),
            "started_at": self._started_at,
            "heartbeat_at": time.time(),
            "watcher": self.stats,
            "pools": {name: pool.status for name, pool in self._pools.items()},
            "task_graph": {
                "enabled": self._task_graph_service.enabled,
                **self._task_graph_pool.status,
            },
            # Отображаемые значения config-chip'ов на странице «Пайплайн» дашборда (слоты/соотношение квот/партия);
            # ключи конфига не меняются; hot-update вынесен на отдельное ревью в P1.
            "pool_config": {
                name: {
                    **dict(self.pool_config.get(name) or {}),
                    "workers": self._pools[name].workers,
                }
                for name in ("split", "cluster", "edit")
            },
            "generate": {
                "completed": self._generate_completed,
                "failed": self._generate_failed,
            },
            "cluster": {
                "pending_atoms": len(self.pending_atoms),
                "claimed_atoms": len(self.claimed_atoms),
                "running_batches": len(self.cluster_futures),
            },
            "cluster_write_queue": self.cluster_write_queue.status,
            "reverse_sync": {
                "failed": len(reverse_sync_failures),
                "failures": [
                    {
                        "skill": skill,
                        "ecosystem": "openclaw",
                        "error_type": error_type,
                    }
                    for skill, error_type in sorted(
                        reverse_sync_failures.items(),
                    )
                ],
            },
            "llm": request_limiter_status("llm"),
            "embedding": request_limiter_status("embedding"),
        }

    def _db_kw(self):
        return {"db_path": self.db_path} if self.db_path else {}

    def _refresh_interests(self):
        """Hot-reload top-level interests without rebuilding LLM/embed clients."""
        current_interests = read_interests_config(self.config_path)
        current_interest_fingerprint = interests_fingerprint(current_interests)
        if current_interest_fingerprint == self.interest_fingerprint:
            return
        previous_interest_fingerprint = self.interest_fingerprint
        self.interests = current_interests
        self.interest_fingerprint = current_interest_fingerprint
        reset_count = reset_not_fit_for_interest_change(
            old_interest_fingerprint=previous_interest_fingerprint,
            new_interest_fingerprint=current_interest_fingerprint,
            **self._db_kw(),
        )
        logger.info(
            "interests reloaded: %d active, %d stale not_fit trajectories reset",
            len(current_interests),
            reset_count,
        )

    def _llm_pool_weights(self) -> dict[str, int]:
        return {
            name: int((self.pool_config.get(name) or {}).get("llm_weight") or 1)
            for name in ("split", "cluster", "edit")
        }

    @staticmethod
    def _pools_hot_fingerprint(pools: dict) -> tuple:
        return tuple(
            (
                name,
                int((pools.get(name) or {}).get("workers") or 0),
                int((pools.get(name) or {}).get("llm_weight") or 0),
            )
            for name in ("split", "cluster", "edit", "embed")
        )

    def _read_pool_disk_fingerprint(self) -> tuple | None:
        try:
            return self._pools_hot_fingerprint(
                read_agent_worker_pools(self.config_path),
            )
        except (FileNotFoundError, ValueError, OSError):
            return None

    def _refresh_pool_config(self):
        """Hot-reload pool seats and LLM weights without restarting the worker."""
        try:
            pools = read_agent_worker_pools(self.config_path)
        except FileNotFoundError:
            return
        except Exception:
            logger.exception("agent_worker pool config reload failed")
            return
        fingerprint = self._pools_hot_fingerprint(pools)
        if fingerprint == self._pool_hot_fingerprint:
            return
        # Тесты часто инжектят pool_config, а config.yaml остаётся дефолтным для процесса; если на диске ничего не менялось —
        # не перекрываем конструкторные параметры слотами из файла. После правки диска администратором отпечаток покинет срез момента запуска.
        if fingerprint == self._pool_disk_fingerprint_at_start:
            return
        for name, pool in self._pools.items():
            new_workers = int((pools.get(name) or {}).get("workers") or pool.workers)
            if new_workers != pool.workers:
                pool.set_workers(new_workers)
            current = dict(self.pool_config.get(name) or {})
            current["workers"] = new_workers
            if "llm_weight" in (pools.get(name) or {}):
                current["llm_weight"] = int(pools[name]["llm_weight"])
            self.pool_config[name] = current
        from xskill.utils.rate_limit import set_llm_pool_weights
        set_llm_pool_weights(self._llm_pool_weights())
        self._pool_hot_fingerprint = fingerprint
        self._pool_disk_fingerprint_at_start = fingerprint
        logger.info(
            "agent_worker pools reloaded: %s",
            {name: {"workers": self._pools[name].workers,
                    "llm_weight": (self.pool_config.get(name) or {}).get("llm_weight")}
             for name in ("split", "cluster", "edit")},
        )

    # ───────────────────────────────────────────────────────────
    # Main loop
    # ───────────────────────────────────────────────────────────

    def _loop(self):
        # Внутри потока watcher'а agno грузится лениво (на импорте конструируется asyncio.Lock()).
        # На Python 3.9 вне главного потока без event loop конструктор падает — сначала ставим loop этому потоку.
        _install_thread_event_loop()
        while not self._stop.is_set():
            self._wake.clear()
            token = self._drain_token
            if token is not None:
                try:
                    self._harvest_drained()
                    pools = (*self._pools.values(), self._task_graph_pool)
                    states = [pool.status for pool in pools]
                    # A pool seat can be released just before its Future
                    # becomes done. Wait for the watcher to harvest that result.
                    if (not any(state["running"] for state in states)
                            and len(self._futures) == sum(state["queued"] for state in states)):
                        with self._drain_lock:
                            if token == self._drain_token:
                                self._drain_ready = True
                except Exception:
                    logger.exception("watcher drain error")
            elif not self._pause.is_set():
                if self.on_poll_hook is not None:
                    try:
                        self._inline_task = "会话采集"
                        self.on_poll_hook()
                    except Exception:
                        logger.exception("watcher on_poll_hook failed")
                    finally:
                        self._inline_task = None
                try:
                    if self._drain_token is None:
                        self._inline_task = "轨迹扫描"
                        self._scan_once()
                except Exception:
                    logger.exception("watcher scan error")
                finally:
                    self._inline_task = None
            if not self._stop.is_set():
                self._wake.wait(0.25 if token is not None else self.poll_interval)

    @_with_distillation_policy
    def _scan_once(self):
        """一次扫描：收割 → 发现 → 提交任务 → 调度 pending skill edits。"""
        self._last_poll = time.time()
        self._stats["polls"] += 1
        kw = self._db_kw()
        self._refresh_interests()
        self._refresh_pool_config()
        self._round_new_atoms.clear()

        # ── Step 0: сбор завершившихся futures ──
        self._harvest()

        # ── Индекс потреблённого за этот круг (ленивый): сканируем диск и строим индекс
        # atom_id→skill только если реально встретился атом без метки clustered; _atom_consumed получает O(1)-попадание вместо
        # полного перечитывания диска по каждому атому (корень проблемы O(atoms×skills), жгущей ядра и вцепляющейся в GIL). В установившемся состоянии всё clustered → диск вообще не трогаем,
        # не греем впустую 10 тыс. .candidates.yml каждый круг при 10 тыс. навыков. Внутри круга срез согласованно валиден.
        from xskill.skill.candidates import LazyConsumedIndex
        consumed_index = LazyConsumedIndex(self.skill_dir)

        # ── Step 1-4: скан каждого каталога + отправка split/embed + сбор атомов для cluster ──
        watch_dirs = list_watcher_dirs(**kw)
        for wd in watch_dirs:
            if self._stop.is_set() or self._drain_token is not None:
                break
            if not wd.get("auto_index"):
                continue
            self._scan_dir(wd, consumed_index, **kw)

        if self._round_new_atoms:
            if self.native_distill:
                self.pending_atoms.extendleft(reversed(self._round_new_atoms))
            self._round_new_atoms.clear()
        if self._drain_token is not None:
            return
        # Все watch_dir используют общую очередь pending/claimed; непрерывно отправляем, пока cluster-пул не заполнится.
        # Хвостовую партию меньше batch_size тоже отправляем сразу.
        # External kernels own Skill production; keep split/embed running but
        # do not let the native classifier create baby skills.
        if self.native_distill:
            self._submit_cluster_batches()
            if not self.restricted_distillation:
                self._submit_task_graph()

        # ── Step 5a: generate по явной просьбе пользователя встаёт в очередь того же thread pool, что и SkillEdit ──
        # Отправляем раньше автоматических SkillEdit, чтобы фоновая уборка не выдавила пользовательскую задачу за пределы пула.
        if self._drain_token is not None:
            return
        self._submit_generate_jobs()

        # ── Step 5: планирование candidates buffer из персистентной dirty-очереди ──
        # Этот шаг отвязан от обработки конкретных атомов: кандидаты на диске помечают dirty свой навык; редкая полная
        # reconciliation подстрахует рестарты процессов, внешние записи и temporal jam gate.
        # Не внутри _scan_dir, потому что skill_dir — не watch_dir и с циклом по wd
        # не связан — у каждого watcher один глобальный skill_dir.
        if self.native_distill:
            self._run_skill_edit_step()
        if self._drain_token is not None:
            return
        self._check_scripting_requests()

        # ── Step 6: независимый опрос canary-решений ──
        # Для каждого навыка с существующей веткой staging гоняем AtomCanary.check_and_decide:
        # Собрались 5 оценок — вердикт promote/reject; таймаут max_days_hold — discard.
        # Эта цепочка полностью расцеплена с cluster / score — canary-система автономна.
        if self._drain_token is not None:
            return
        self._check_canary_decisions()

        # ── Step 7: детекция обратного втягивания ручных правок пользователя ──
        # Пользователь изменил ~/.claude/skills/<name>/* (symlink ведёт в исходный репозиторий), прошло ≥3 минут
        # без новых изменений → триггерим UserEditAbsorbAgent, втягивающего ручную правку обратно в main, и удаляем любой
        # in-flight staging (правка пользователя — ground truth, её приоритет выше canary).
        # В режиме server пропускаем: на самом server нет навыков, разданных symlink'ом для правки пользователем;
        # ручные правки клиента идут через push-edit в ветку user-staging/<client_id>.
        if self._drain_token is not None:
            return
        if not self.server_mode:
            self._check_user_edits()

        # ── Step 8: поворот точки входа трафика canary на одиночной машине ──
        # Периодически (раз в canary.rotate_interval секунд) с некоторой вероятностью каждый дочерний репозиторий навыка с веткой staging
        # checkout'им на main или staging — это единственный вход, через который staging получает реальные
        # образцы ux_score. Иначе у staging никогда не будет трафика → check_and_decide
        # вечный waiting → в итоге timeout_discarded, и canary превратится в фикцию.
        # В режиме server пропускаем: server не ставит навыки локально, понятия «вход трафика» нет.
        # Бакетирование в CS-режиме делается на клиенте в reconcile_skill_sides по client_id.
        if self._drain_token is not None:
            return
        if not self.server_mode:
            self._reconcile_skill_sides()
        if self.restricted_distillation:
            self._refresh_distillation_artifact()

    def _refresh_distillation_artifact(self):
        from xskill.canary import main_sha, staging_sha, load_ux_scores
        from xskill.skill.candidates import load_candidates, ATOM_PROMOTION_THRESHOLD
        from xskill.skill.artifact_validation import (
            ArtifactValidationError, validate_skill_artifact,
        )
        runs = self.distillation_store
        run = runs.run()
        target = self.skill_dir / self.distillation_policy.target_skill
        try:
            staging = staging_sha(target)
            main = main_sha(target)
            if staging:
                artifact = validate_skill_artifact(target, expected_name=target.name, ref=staging)
                materialized = self.skill_dir / ".canary" / target.name
                copy_artifact = validate_skill_artifact(materialized, expected_name=target.name)
                if set(copy_artifact["files"]) != set(artifact["files"]):
                    raise ArtifactValidationError("materialized staging tree is incomplete")
                from dulwich.repo import Repo
                with Repo(str(target)) as repository:
                    from xskill.skill.git import _lookup_path_in_tree, _read_blob
                    commit = repository[artifact["sha"].encode()]
                    for relative in artifact["files"]:
                        blob = _lookup_path_in_tree(repository, commit.tree, relative)
                        if blob is None or (materialized / relative).read_bytes() != _read_blob(repository, blob):
                            raise ArtifactValidationError("materialized staging differs from its commit")
                    message = commit.message.decode("utf-8", "replace")
                produced_here = f"XSkill-Run: {run['run_id']}" in message.splitlines()
                runs.set_artifact(
                    "candidate_committed" if produced_here else "waiting_canary",
                    branch="staging", sha=artifact["sha"],
                )
                return
            if main and main != run["base_sha"]:
                artifact = validate_skill_artifact(target, expected_name=target.name, ref=main)
                runs.set_artifact("main_committed", branch="main", sha=artifact["sha"])
                return
            pending = load_candidates(target).get("candidates", [])
            if not pending and not main:
                from xskill.skill.git import run_git
                if run_git(["rev-parse", "--verify", "baby~1"], cwd=str(target))[0] == 0:
                    # An empty checkpointed baby is awaiting graduation or
                    # repair, not more material. Inspect the durable draft.
                    validate_skill_artifact(target, expected_name=target.name, ref="baby")
                    runs.set_artifact("draft")
                    return
            total = sum(int(c.get("weightscore", 0)) for c in pending)
            status = runs.status()
            if not pending and not status["accepted"]:
                state = "no_relevant_material" if status["skipped"] else "draft"
            elif total < ATOM_PROMOTION_THRESHOLD:
                state = "waiting_evidence"
            elif main and not any(r.get("side") == "main" for r in load_ux_scores(target)):
                state = "waiting_main_feedback"
            else:
                state = "draft"
            runs.set_artifact(state)
        except ArtifactValidationError as error:
            runs.set_artifact("failed", error=str(error))

    def _submit_task_graph(self) -> None:
        """Run the durable semantic branch without delaying Atom→Skill work."""
        if not self._task_graph_service.enabled:
            return
        if any(info.get("stage") == "task_graph" for info in self._futures.values()):
            return
        try:
            from xskill.tasks.projection import (
                list_dirty_task_scopes,
                list_dirty_sources,
            )
            self._task_graph_service.ensure_backfill_enqueued()
            if (
                not list_dirty_sources(limit=1, db_path=self.db_path)
                and not list_dirty_task_scopes(
                    limit=1, db_path=self.db_path,
                )
            ):
                return
        except Exception:
            logger.warning("Task Graph dirty reconciliation failed", exc_info=True)
            return
        future = self._task_graph_pool.submit(
            self._task_graph_service.process_dirty,
            task={"kind": "task_graph_rebuild"},
        )
        if future is not None:
            self._futures[future] = {"stage": "task_graph"}

    def _submit_generate_jobs(self):
        """把 web 进程入队的 generate 任务提交到 SkillEdit 同一线程池。

        不另开池：占 edit 席位、走 edit 的 llm_weight。pending 文件在
        ``<home>/generate_jobs/pending/``，与 logs 同级，web 与 worker 都能见。
        """
        if self.restricted_distillation:
            return
        if self.llm is None:
            # clients-only сервер: серверный GenerateAgent недоступен
            # (перенос generate на клиентов — этап 4 плана).
            return
        if self.skill_dir is None or not self.skill_dir.is_dir():
            return
        from xskill.team.server import generate_jobs as gen_jobs

        inflight = {
            info.get("job_id")
            for info in self._futures.values()
            if info.get("stage") == "generate" and info.get("job_id")
        }
        gen_jobs.reclaim_orphans(self.logs_dir, inflight)
        for pending_path in gen_jobs.list_pending_paths(self.logs_dir):
            job = gen_jobs.try_claim(self.logs_dir, pending_path)
            if job is None:
                continue
            job_id = job.get("job_id") or pending_path.stem
            if job_id in inflight:
                gen_jobs.release_claim(self.logs_dir, job_id)
                continue

            def _run(claimed=job):
                traj_root = None
                if self.server_mode:
                    from xskill.config import get_team_trajectories_dir
                    try:
                        traj_root = get_team_trajectories_dir()
                    except Exception:
                        logger.debug(
                            "generate traj_root unavailable", exc_info=True,
                        )
                gen_jobs.run_claimed_generate_job(
                    claimed,
                    skill_dir=self.skill_dir,
                    config=self.config,
                    db_path=self.db_path,
                    logs_dir=self.logs_dir,
                    traj_root=traj_root,
                )

            fut = self._pools["edit"].submit(
                _run,
                task=gen_jobs.monitor_task(job),
            )
            if fut is None:
                gen_jobs.release_claim(self.logs_dir, job_id)
                break
            self._futures[fut] = {"stage": "generate", "job_id": job_id}

    def _run_skill_edit_step(self):
        """Step 5 的冷启动感知封装：hold 只等 rebuild 快照内轨迹到终态。"""
        if self.restricted_distillation:
            self._check_pending_skill_edits()
            return
        from xskill.pipeline.cold_start import COLD_START_MAX_HOLD_SECONDS
        cold_start_signal = self._cold_start_signal
        if not cold_start_signal.exists:
            self._check_pending_skill_edits()
            return
        snapshot_payload = cold_start_signal.snapshot()
        if snapshot_payload is None:
            # Пустые touch-сигнальные файлы версий ≤0.6.11: срез дособираем на месте, имеющиеся при rebuild всё равно сойдутся.
            snapshot_payload = cold_start_signal.create(
                get_pending_traj_ids(**self._db_kw()),
            )
            logger.info(
                "冷启动遗留信号无快照，已按当前 pending 轨迹补录（%d 条）",
                len(snapshot_payload["trajectory_ids"]),
            )
        snapshot_pending_ids = get_pending_traj_ids(
            snapshot_payload["trajectory_ids"], **self._db_kw(),
        )
        hold_age_seconds = (
            time.time() - float(snapshot_payload.get("created_at", 0.0))
        )
        if snapshot_pending_ids and hold_age_seconds <= COLD_START_MAX_HOLD_SECONDS:
            return
        if snapshot_pending_ids:
            logger.warning(
                "冷启动 hold 超过 %ds 仍有 %d 条快照轨迹未到终态，强制 flush",
                COLD_START_MAX_HOLD_SECONDS, len(snapshot_pending_ids),
            )
        from xskill.skill import candidates
        logger.info(
            "冷启动批量 flush 触发 → SkillEdit (threshold=%d, snapshot=%d 条)",
            candidates.ATOM_PROMOTION_THRESHOLD,
            len(snapshot_payload["trajectory_ids"]),
        )
        self._check_pending_skill_edits(
            threshold=candidates.ATOM_PROMOTION_THRESHOLD,
        )
        cold_start_signal.consume()

    @_with_distillation_policy
    def _check_pending_skill_edits(self, threshold=None):
        """从持久脏队列选出 skill，调 ``SkillEditAgent.maybe_run()``。

        ``threshold``：None 时各 skill 用默认 ATOM_PROMOTION_THRESHOLD；cold
        start 显式传同一个常量，避免在配置里散落另一套数值。

        独立于 process_atom_task：不依赖任何 atom 处理成功；只看 candidates.yml
        当前累计 weightscore 是否够阈值。即便某次 cluster 抛异常导致 buffer
        虽满阈值但 process_atom_task 没机会触发 edit，下一轮 watcher scan 这步
        会兜底重试。

        要求 skill_dir + agno_factory_factory + store 都可用；任何一项缺失
        直接跳过（保留单测路径）。
        """
        if self.skill_dir is None or not self.skill_dir.is_dir():
            return
        from xskill.pipeline.registry import (
            acknowledge_skill_edit_dirty,
            list_skill_edit_dirty,
            reconcile_skill_edit_dirty,
        )

        now = time.monotonic()
        reconcile_due = (
            self._last_skill_edit_reconcile_ts is None
            or self.full_reconcile_interval == 0
            or now - self._last_skill_edit_reconcile_ts
            >= self.full_reconcile_interval
        )
        if reconcile_due:
            try:
                if self.restricted_distillation:
                    from xskill.pipeline.registry import mark_skill_edit_dirty
                    mark_skill_edit_dirty(
                        self.skill_dir / self.distillation_policy.target_skill,
                        reason="restricted_reconcile", **self._db_kw(),
                    )
                else:
                    reconcile_skill_edit_dirty(self.skill_dir, **self._db_kw())
            except Exception:
                # Источник истины — YAML/каталог навыка; сбой проекции очереди не должен блокировать остальной пайплайн.
                logger.exception("skill_edit dirty reconciliation failed")
            finally:
                # Постоянные сбои ФС/DB не должны деградировать каждый быстрый poll в полный
                # скан skill_dir; следующая периодическая сверка продолжит чинить проекцию.
                self._last_skill_edit_reconcile_ts = now
        try:
            dirty_rows = list_skill_edit_dirty(
                self.skill_dir,
                **self._db_kw(),
            )
        except Exception:
            logger.exception("skill_edit dirty queue read failed")
            return
        if not dirty_rows:
            return

        def _acknowledge_dirty(skill: str, generation: int) -> bool:
            try:
                return acknowledge_skill_edit_dirty(
                    self.skill_dir,
                    skill,
                    generation,
                    **self._db_kw(),
                )
            except Exception:
                logger.exception(
                    "skill_edit dirty acknowledgement failed: %s",
                    skill,
                )
                return False

        dirty_skills: list[tuple[Path, int]] = []
        for row in dirty_rows:
            skill_path = self.skill_dir / str(row["skill"])
            if not self._distillation_allows(skill_path):
                continue
            generation = int(row["generation"])
            if (
                not skill_path.is_dir()
                or skill_path.name.startswith(".")
            ):
                _acknowledge_dirty(skill_path.name, generation)
                continue
            dirty_skills.append((skill_path, generation))
        if not dirty_skills:
            return

        skill_edit_in_flight = {
            info.get("skill_dir") for info in self._futures.values()
            if info.get("stage") in ("skill_edit", "skill_scripting")
        }
        dirty_skills = [
            item for item in dirty_skills if item[0] not in skill_edit_in_flight
        ]
        if not dirty_skills:
            return

        from xskill.agents.skill_edit_agent import SkillEditAgent
        from xskill.canary import CanaryConfig
        # ── Параллельная запись тела между навыками, без блокировки цикла скана ──
        # Каждая папка навыка — отдельный git-репозиторий (skill/git.py делает git init каждый сам), замки репозиториев
        # _repo_lock_for(repo_dir) — per-skill → разные навыки = разные замки = ноль конфликтов,
        # кросс-навыкная конкурентность безопасна. Каждый future явно привязан к своему неизменяемому AgentToolContext;
        # write_file / commit_baby_to_main / commit_to_staging / skill_read берут корневой каталог
        # из текущего task context и не шарят process-level изменяемый путь.
        #
        # Не ждём as_completed здесь: SkillEditAgent теперь поддерживает многораунсовое поступательное переваривание,
        # maybe_run() одного навыка может идти часами (когда buffer накопил десятки или сотни партий кандидатов).
        # Как split/cluster — отправляем maybe_run() каждого навыка в
        # self._futures (stage="skill_edit"), и этот метод сразу возвращается; результаты
        # собирает ``_harvest`` (в начале каждого scan) + инкрементит _stats / делает мгновенный install.
        # Одновременно в полёте допускается только один skill_edit future на навык, чтобы один и тот же навык
        # не получил два конкурентных maybe_run (когда второй входит, первый в большинстве случаев всё ещё правит candidates/git).
        from xskill.skill import candidates as candidate_buffer
        from xskill.skill.git import current_branch, run_git
        from xskill.canary import evaluate_jam_gates, load_ux_scores
        from xskill.skill.importer import is_imported_skill

        jam_cfg = CanaryConfig.from_dict(self.config.get("canary", {}))
        edit_threshold = (
            int(threshold)
            if threshold is not None
            else candidate_buffer.ATOM_PROMOTION_THRESHOLD
        )

        def _skill_edit_actionable(
            skill_path: Path,
        ) -> tuple[bool | None, int]:
            """与 maybe_run 守门对齐：不会开 LLM 的 skill 不进 edit 池。

            单目录异常只排除该 skill，禁止拖垮整轮 edit submit。
            无 ``.git`` 的目录仍返回 True：交由 worker 侧 ``_run_one`` /
            ``maybe_run`` 吞错（与过滤前提交语义一致），避免 listcomp 里
            ``current_branch`` 抛穿扫描；也不把「脏目录」误当成可过滤的
            伪 skill 状态机。
            """
            try:
                data = candidate_buffer.load_candidates(skill_path)
                candidates = list(data.get("candidates") or [])
                pending_count = len(candidates)
                if not (skill_path / ".git").exists():
                    logger.warning(
                        "SkillEdit schedule: %s has no .git; submit and let "
                        "worker isolate failures",
                        skill_path.name,
                    )
                    return True, pending_count
                total_ws = 0
                for item in candidates:
                    try:
                        total_ws += int(item.get("weightscore") or 0)
                    except (TypeError, ValueError):
                        pass
                staging_exists = run_git(
                    ["rev-parse", "--verify", "staging"],
                    cwd=str(skill_path),
                )[0] == 0
                # jam: конъюнкция трёх условий age ∧ plateau ∧ ws (см. evaluate_jam_gates)
                jam = False
                if staging_exists:
                    gates = evaluate_jam_gates(
                        skill_path, total_ws=total_ws, config=jam_cfg,
                    )
                    jam = bool(gates.get("ok"))
                    if not jam:
                        return False, pending_count
                if jam:
                    return True, pending_count
                ready = bool(
                    candidate_buffer.ready_for_promotion_v2(
                        data, threshold=edit_threshold,
                    )
                )
                baby_checkpoint = run_git(
                    ["rev-parse", "baby~1"],
                    cwd=str(skill_path),
                )[0] == 0
                branch = current_branch(str(skill_path)) or ""
                if branch == "baby":
                    return baby_checkpoint or ready, pending_count
                if branch == "main":
                    if not ready:
                        return False, pending_count
                    try:
                        scores = load_ux_scores(skill_path)
                    except Exception:
                        logger.exception(
                            "load_ux_scores failed during skill_edit "
                            "filter: %s",
                            skill_path.name,
                        )
                        return None, pending_count
                    return (
                        any(score.get("side") == "main" for score in scores),
                        pending_count,
                    )
                if "_turn" in branch:
                    return baby_checkpoint or ready, pending_count
                return False, pending_count
            except Exception:
                logger.exception(
                    "skill_edit actionable check failed: %s",
                    skill_path.name,
                )
                return None, 0

        actionable_skills: list[tuple[Path, int]] = []
        for skill_path, generation in dirty_skills:
            actionable, pending_count = _skill_edit_actionable(skill_path)
            if actionable is None:
                # При исключениях чтения/гейта dirty-запись сохраняем, в следующем круге действует штатный повтор.
                continue
            if not actionable:
                _acknowledge_dirty(skill_path.name, generation)
                continue
            actionable_skills.append((skill_path, pending_count))
        if not actionable_skills:
            return

        # ── client-side edit-jobs (v1): вместо серверного SkillEditAgent
        #    создаём задачу для клиентов (ownership-first). Сложные случаи и
        #    fallback (нет клиентов/истёк pending/много неудач) — серверный SEA.
        edit_jobs_cfg = self.config.get("edit_jobs") or {}
        if (self.server_mode and bool(edit_jobs_cfg.get("enabled"))
                and not self.restricted_distillation):
            from xskill.team.server import edit_jobs as _edit_jobs
            try:
                from xskill.pipeline.registry import list_watch_dirs as _lwd
                _watch_dirs = _lwd(**self._db_kw())
            except Exception:  # pylint: disable=broad-exception-caught
                logger.warning("edit_jobs: list_watch_dirs failed", exc_info=True)
                _watch_dirs = []
            _server_skills = []
            for _d, _pending_count in actionable_skills:
                try:
                    _action = _edit_jobs.ensure_job_or_fallback(
                        _d, watch_dirs=_watch_dirs, config=self.config)
                except Exception:  # pylint: disable=broad-exception-caught
                    logger.exception("edit_jobs: ensure failed for %s", _d.name)
                    _action = "fallback"
                if _action in ("created", "active"):
                    continue
                _server_skills.append((_d, _pending_count))
            actionable_skills = _server_skills
            if not actionable_skills:
                return

        if self.llm is None:
            # clients-only сервер: LLM не настроен → серверный SkillEditAgent
            # недоступен (fallback не запускаем; клиенты/graduate-jobs).
            logger.warning(
                "SkillEdit: llm не настроен (clients-only) — пропуск "
                "серверного SkillEditAgent для %d навык(ов)",
                len(actionable_skills),
            )
            return

        factory = self._factory("edit")
        # Какой store выбрать: инструментам edit-агента (atom_task_read/read_traj) нужны store +
        # traj_root, чтобы прочитать исходный текст атома. На одиночной машине один watch_dir (cc_sessions).
        # На team-CS server N watch_dir (каждая загруженная клиентом траектория регистрируется как один wd с
        # label=client_id), атомы в candidates какого-либо навыка могут приходить от любого клиента
        # — если привязать только store первого wd, кросс-клиентские атомы обречены на not found.
        # Поэтому собираем store всех wd: при >1 оборачиваем в MultiAtomTaskStore для кросс-store
        # роутинга; при одном используем его напрямую (поведение на одиночной машине не меняется).
        stores = []
        for wd in list_watch_dirs(**self._db_kw()):
            try:
                stores.append(self._store_for(Path(wd["path"])))
            except Exception:
                logger.warning(
                    "failed to open atom store for watch dir %s",
                    wd.get("path"),
                    exc_info=True,
                )
        if not stores:
            return
        if len(stores) == 1:
            store = stores[0]
        else:
            from xskill.pipeline.atom import MultiAtomTaskStore
            store = MultiAtomTaskStore(stores)
        traj_root = Path(stores[0].root)
        # ContextVar автоматически не реплицируется через ThreadPoolExecutor. Здесь конструируется только неизменяемый срез;
        # каждый worker обязан сделать bind на своём входе и reset в finally.
        from xskill.agents import agent_tools
        tool_context = agent_tools.create_agent_tool_context(
            distillation_policy=self.distillation_policy,
            distillation_store=self.distillation_store,
            installation_ledger=self.installation_ledger,
            skill_dir=self.skill_dir,
            data_dir=self.skill_dir,
            config=self.config,
            atom_skill_dir=self.skill_dir,
            atom_store=store,
            default_traj_root=traj_root,
            spill_root=self.spill_root,
            usage_ledger=self.usage_ledger,
            registry_db_path=self.db_path,
        )

        # Меньше ошибок — раньше; навык уже принят и достигший условия триггера идёт перед автоматической дистилляцией;
        # кандидаты важнее пустого buffer; затем lean-first.
        # Пустые каталоги (без .git и т.п.), которые всё равно отправляются, за счёт empty-last не занимают окно зря.
        def _skill_edit_sort_key(item: tuple[Path, int]):
            path, pending = item
            return (
                self._skill_edit_error_counts.get(path, 0),
                0 if is_imported_skill(path) else 1,
                0 if pending > 0 else 1,
                pending,
                path.name,
            )

        actionable_skills.sort(key=_skill_edit_sort_key)

        skill_llm_cfg = _agent_context_llm_config(
            self.config, "edit", inherit_skill=True,
        )

        def _run_one(d):
            """在 pool 工作线程里跑单个 skill 的 maybe_run；返回 (d, promoted)。
            异常吞在这里 log，不抛回 future 以免中断整批收集。"""
            with agent_tools.use_agent_tool_context(tool_context):
                editor = SkillEditAgent(
                    skill_dir=d, store=store,
                    agno_agent_factory=factory,
                    llm_cfg=skill_llm_cfg,
                    traj_root=traj_root,
                    logs_dir=self.logs_dir,
                    jam_threshold=jam_cfg.jam_threshold,
                    min_jam_age_sec=jam_cfg.min_jam_age_sec,
                    jam_plateau_sec=jam_cfg.jam_plateau_sec,
                    batch_size=self.skill_edit_batch_size,
                    retry_batch_size=self._skill_edit_retry_batch_sizes.get(d),
                    **({} if threshold is None else {"threshold": threshold}),
                )
                try:
                    with use_step("skill_edit"):
                        promoted = bool(editor.maybe_run())
                    return d, promoted, getattr(
                        editor,
                        "next_batch_size",
                        self.skill_edit_batch_size,
                    )
                except Exception:
                    logger.exception("SkillEditAgent failed: %s", d.name)
                    return d, False, getattr(
                        editor,
                        "next_batch_size",
                        self.skill_edit_batch_size,
                    )

        for d, _pending_count in actionable_skills:
            fut = self._pools["edit"].submit(
                _run_one,
                d,
                task={"kind": "skill", "skill_name": d.name},
                task_factory=partial(self._skill_edit_task_meta, d),
            )
            if fut is None:
                break
            self._futures[fut] = {"stage": "skill_edit", "skill_dir": d}

    def _skill_edit_task_meta(self, d: Path) -> dict:
        """流水线 Monitor 的 edit 席位元数据：A→B 转移 + buffer 事实。

        作为 ``task_factory`` 在 pool 工作线程起跑时求值：git / candidates
        都是当时的鲜活读数，且不花 watcher 扫描线程的时间。SkillEdit 只占
        席位时一定在做三种转移之一：``baby_main``（冷启动消化后 graduate）、
        ``main_staging``（产灰度候选）、``staging_main``（Jam 强砍回 main）。
        读失败不拖垮真任务——退回 submit 时的静态元数据（仅 skill 名）。
        """
        from xskill.canary import CanaryConfig, evaluate_jam_gates
        from xskill.skill import candidates as candidate_buffer
        from xskill.skill.git import current_branch, run_git

        meta = {"kind": "skill", "skill_name": d.name}
        data = candidate_buffer.load_candidates(d)
        items = list(data.get("candidates") or [])
        total_ws = 0
        for item in items:
            try:
                total_ws += int(item.get("weightscore") or 0)
            except (TypeError, ValueError):
                pass
        meta["candidates"] = len(items)
        meta["weightscore"] = total_ws
        staging_exists = run_git(
            ["rev-parse", "--verify", "staging"], cwd=str(d),
        )[0] == 0
        jam_cfg = CanaryConfig.from_dict(self.config.get("canary", {}))
        branch = current_branch(str(d)) or ""
        meta["branch"] = branch
        if staging_exists and evaluate_jam_gates(
            d, total_ws=total_ws, config=jam_cfg,
        ).get("ok"):
            meta["xfer"] = "staging_main"
        elif branch == "main":
            meta["xfer"] = "main_staging"
        else:
            meta["xfer"] = "baby_main"
        return meta

    @_with_distillation_policy
    def _on_skill_edit_done(self, result) -> None:
        """``_harvest`` 收割 stage="skill_edit" future 用：_stats 自增 + 即时
        install。回主线程串行做（避免对无锁的 self._stats 并发自增）。"""
        d, ok, next_batch_size = result
        if not self._distillation_allows(d):
            raise PermissionError("skill edit callback is outside the fixed target")
        if ok:
            self._skill_edit_retry_batch_sizes.pop(d, None)
            self._skill_edit_n1_fail_counts.pop(d, None)
            self._skill_edit_error_counts.pop(d, None)
        elif next_batch_size == self.skill_edit_batch_size:
            self._skill_edit_retry_batch_sizes.pop(d, None)
        else:
            self._skill_edit_retry_batch_sizes[d] = next_batch_size
            if next_batch_size == 1:
                fails = self._skill_edit_n1_fail_counts.get(d, 0) + 1
                if fails >= SKILL_EDIT_N1_FAIL_DEPRIORITIZE:
                    self._skill_edit_error_counts[d] = (
                        self._skill_edit_error_counts.get(d, 0) + 1
                    )
                    self._skill_edit_n1_fail_counts[d] = 0
                    logger.warning(
                        "SkillEdit N=1 failed %d times; deprioritize %s "
                        "(error_count=%d, atoms kept)",
                        SKILL_EDIT_N1_FAIL_DEPRIORITIZE,
                        d.name,
                        self._skill_edit_error_counts[d],
                    )
                else:
                    self._skill_edit_n1_fail_counts[d] = fails
        if not ok:
            return
        # При успехе и пустом buffer сразу подтверждаем наблюдавшую dirty-версию. Если здесь параллельно идёт запись из cluster,
        # хук записи кандидата на диск инкрементирует generation, compare-and-delete закономерно провалится,
        # новый кандидат останется на планирование следующего круга.
        try:
            from xskill.pipeline.registry import (
                acknowledge_skill_edit_dirty,
                skill_edit_dirty_generation,
            )
            from xskill.skill.candidates import load_candidates

            dirty_generation = skill_edit_dirty_generation(
                d,
                **self._db_kw(),
            )
            if (
                dirty_generation is not None
                and not (load_candidates(d).get("candidates") or [])
            ):
                acknowledge_skill_edit_dirty(
                    d.parent,
                    d.name,
                    dirty_generation,
                    **self._db_kw(),
                )
        except Exception:
            logger.exception(
                "failed to acknowledge completed skill_edit: %s",
                d.name,
            )
        self._stats["skills_edited"] += 1
        logger.info("SkillEditAgent promoted: %s", d.name)
        # Мгновенный install позволяет Claude Code сразу увидеть свежий сгенерированный SKILL.md, не дожидаясь
        # рестарта daemon. install_to_claude_code теперь через symlink, и последующие изменения SKILL.md от xskill
        # CC сразу подхватывает.
        try:
            self._install_skill_to_all_detected(d)
        except Exception:
            logger.exception("install after SkillEdit failed: %s", d.name)

    @_with_distillation_policy
    def _check_scripting_requests(self) -> None:
        """扫 ``.scripting_requested``，丢进和编辑代理同一个 worker 池。"""
        if self.skill_dir is None or not self.skill_dir.is_dir():
            return
        from xskill.skill.scripting import has_scripting_request

        requested = [
            skill_path for skill_path in self._distillation_skill_paths()
            if skill_path.is_dir()
            and not skill_path.name.startswith(".")
            and has_scripting_request(skill_path)
        ]
        if not requested:
            return
        from xskill.agents import agent_tools
        from xskill.agents.skill_scripting_agent import SkillScriptingAgent
        from xskill.skill.scripting import (
            clear_scripting_request,
            scripting_gate_reason,
        )

        factory = self._factory()
        base_llm_cfg = self.config.get("llm", {}) or {}
        skill_llm_override = self.config.get("llm_skill", {}) or {}
        skill_llm_cfg = {
            **base_llm_cfg,
            **{
                key: value
                for key, value in skill_llm_override.items()
                if value not in (None, "")
            },
        }
        stores = []
        for wd in list_watch_dirs(**self._db_kw()):
            try:
                stores.append(self._store_for(Path(wd["path"])))
            except Exception:
                logger.warning(
                    "failed to open atom store for scripting: %s",
                    wd.get("path"),
                    exc_info=True,
                )
        store = stores[0] if stores else None
        traj_root = Path(stores[0].root) if stores else self.skill_dir
        tool_context = agent_tools.create_agent_tool_context(
            distillation_policy=self.distillation_policy,
            distillation_store=self.distillation_store,
            installation_ledger=self.installation_ledger,
            skill_dir=self.skill_dir,
            data_dir=self.skill_dir,
            config=self.config,
            atom_skill_dir=self.skill_dir,
            atom_store=store,
            default_traj_root=traj_root,
            spill_root=self.spill_root,
            usage_ledger=self.usage_ledger,
            registry_db_path=self.db_path,
        )
        busy = {
            info.get("skill_dir") for info in self._futures.values()
            if info.get("stage") in ("skill_edit", "skill_scripting")
        }

        def _run_scripting(skill_path: Path):
            with agent_tools.use_agent_tool_context(tool_context):
                agent = SkillScriptingAgent(
                    skill_dir=skill_path,
                    agno_agent_factory=factory,
                    llm_cfg=skill_llm_cfg,
                    logs_dir=self.logs_dir,
                )
                try:
                    return skill_path, bool(agent.run())
                except Exception:
                    logger.exception("SkillScriptingAgent failed: %s", skill_path.name)
                    return skill_path, False

        for skill_path in requested:
            if skill_path in busy:
                continue
            gate = scripting_gate_reason(skill_path)
            if gate:
                logger.info(
                    "scripting request dropped for %s: %s",
                    skill_path.name, gate,
                )
                clear_scripting_request(skill_path)
                continue
            fut = self._pools["edit"].submit(
                _run_scripting,
                skill_path,
                task={"kind": "skill", "skill_name": skill_path.name,
                      "xfer": "main_scripting"},
                task_factory=lambda d=skill_path: {
                    "kind": "skill",
                    "skill_name": d.name,
                    "xfer": "main_scripting",
                },
            )
            if fut is None:
                break
            self._futures[fut] = {"stage": "skill_scripting", "skill_dir": skill_path}
            busy.add(skill_path)

    @_with_distillation_policy
    def _on_skill_scripting_done(self, result) -> None:
        from xskill.skill.scripting import clear_scripting_request

        skill_path, ok = result
        if not self._distillation_allows(skill_path):
            raise PermissionError("scripting callback is outside the fixed target")
        clear_scripting_request(skill_path)
        if not ok:
            logger.warning("scripting did not update main: %s", skill_path.name)
            return
        logger.info("SkillScriptingAgent updated main: %s", skill_path.name)
        try:
            from xskill.team.server.skill_manifest import invalidate_manifest_cache
            if self.skill_dir is not None:
                invalidate_manifest_cache(self.skill_dir)
        except Exception:
            logger.debug("invalidate manifest after scripting failed", exc_info=True)
        try:
            self._install_skill_to_all_detected(skill_path)
        except Exception:
            logger.exception("install after scripting failed: %s", skill_path.name)

    def _drain_futures(self, stage: str | None = None, timeout: float = 30.0) -> None:
        """阻塞等到 ``self._futures`` 里指定 stage（``None`` = 全部）的 future
        都跑完并被 ``_harvest`` 收割。

        生产扫描循环从不调用本方法——SkillEdit 移出内联执行就是为了不阻塞
        扫描；这里存在纯粹是给测试/优雅关停一个"等它跑完"的钩子，不必重新
        发明"轮询 self._futures 直到清空"这套逻辑。
        """
        deadline = time.time() + timeout
        while True:
            pending = [
                fut for fut, info in self._futures.items()
                if stage is None or info.get("stage") == stage
            ]
            if not pending:
                return
            for fut in pending:
                fut.result(timeout=max(0.01, deadline - time.time()))
            self._harvest()

    def _resolve_target_root(self):
        """target_root 优先级：

        1) ``self.home_root``（测试注入的 tmp_path，或 daemon ``--home``）
        2) ``xskill.api.app._home_root()``（生产 daemon：默认 Path.home()，
           server 启动时可被 set 成 ``_home_root_override``）

        测试如果不传 ``home_root`` 又没启 server，会 fallback 到真
        ``Path.home()`` → 污染用户 ``~/.claude/skills/``。本仓库
        ``tests/conftest.py`` 加了 autouse 守卫拦截这种调用，请勿在新测试
        里走这条路径。
        """
        if self.home_root is not None:
            return self.home_root
        from xskill.api import app as _srv
        return _srv._home_root() if hasattr(_srv, "_home_root") else None

    @_with_distillation_policy
    def _install_skill_to_all_detected(
        self,
        skill_path,
        *,
        excluded_ecosystems: set[str] | None = None,
    ):
        """把该 skill 装到**当前 detected 的所有 agent 生态**。

        每次调用实时跑 ``detect_known_ecosystems`` 决定要装哪些 agent
        ——3 次 ``Path.is_dir/is_file`` 开销可忽略，比启动时缓存稳定（用户
        中途装新 agent 也能被发现）。

        每个 installer 独立 ``try/except``：一个失败不影响其它 agent 继续
        装；失败记录写到 ``~/.xskill/install_history.jsonl`` 的同一个文件
        （加 ``action="fail"`` 字段）。至少一个成功就算整体 OK——daemon
        不抛异常给上层 watcher loop。

        Args:
            skill_path: ``self.skill_dir / <name>`` 的 Path 对象

        Returns:
            dict[str, Path | Exception]: agent → 安装结果（成功为 dest 路径，
            失败为异常对象）。便于调用方 / 测试断言。
        """
        # Режим server: чистый server не ставит навыки в локальную экосистему, сразу no-op.
        if not self._distillation_allows(skill_path):
            raise PermissionError("installation is outside the fixed target")
        if self.server_mode:
            return {}
        from xskill.ecosystems import (
            detect_known_ecosystems,
            install_to_claude_code,
            install_to_codex,
            install_to_nga3,
            install_to_opencode,
            install_to_ngagent,
            install_to_openclaw,
            install_to_cursor,
            install_to_deepseek_harness,
            install_to_trae,
        )

        target_root = self._resolve_target_root()
        # Realtime detect. В тестовом сценарии self.home_root — tmp_path, и detect
        # тоже идёт в tmp_path — эта экосистема будет обнаружена только если в tmp_path реально созданы каталоги вроде .claude/projects,
        # и реальные каталоги пользователя не замусорятся.
        detect_root = self.home_root or target_root
        detections = detect_known_ecosystems(home_root=detect_root) if detect_root else []

        installer_by_ecosystem = {
            "claude_code": install_to_claude_code,
            "codex": install_to_codex,
            "nga3": install_to_nga3,
            "opencode": install_to_opencode,
            "ngagent": install_to_ngagent,  # корпоративная ветка opencode, отдельный каталог навыков
            "openclaw": install_to_openclaw,  # режим copy, подробнее в docstring install_to_openclaw
            "cursor": install_to_cursor,
            "trae": install_to_trae,
            "deepseek_harness": install_to_deepseek_harness,
        }

        results: dict = {}
        any_ok = False
        excluded = excluded_ecosystems or set()
        attempted_count = 0
        for det in detections:
            agent = det["ecosystem"]
            if agent in excluded:
                continue
            installer = installer_by_ecosystem.get(agent)
            if installer is None:
                continue
            attempted_count += 1
            try:
                dest = installer(skill_path, target_root=target_root, side="main")
                results[agent] = dest
                any_ok = True
                logger.info("installed (symlink) to %s: %s", agent, dest)
            except Exception as e:
                results[agent] = e
                logger.warning(
                    "install_to_%s failed for %s: %s",
                    agent, skill_path.name, e,
                )
                self._record_install_fail(
                    skill=skill_path.name, agent=agent, reason=str(e)[:200],
                )
        if not detections:
            logger.debug(
                "_install_skill_to_all_detected(%s): no agent detected under %s",
                skill_path.name, detect_root,
            )
        elif attempted_count and not any_ok:
            logger.warning(
                "_install_skill_to_all_detected(%s): all %d attempted agent(s) failed",
                skill_path.name,
                attempted_count,
            )
        return results

    def _record_install_fail(self, *, skill: str, agent: str, reason: str) -> None:
        """把一条 install 失败写到当前 XSkill 实例的 install_history。

        失败记录走 ``InstallHistory.record_fail``（带 ``action="fail"``
        字段），与成功 install 记录在同一文件，不分两份避免 source 熵增。

        写盘本身失败不传播——失败日志的失败只能 logger.warning。
        """
        try:
            from xskill.ecosystems._history import InstallHistory
            InstallHistory(self.install_history_path).record_fail(
                skill=skill, agent=agent, reason=reason,
            )
        except Exception:
            logger.exception(
                "record_install_fail failed (skill=%s agent=%s)",
                skill, agent,
            )

    def _update_reverse_sync_failure(
        self, *, skill: str, error_type: str | None,
    ) -> bool:
        """更新当前回流故障快照，返回故障是否发生了状态迁移。"""
        current = self._reverse_sync_failures
        if error_type is None:
            if skill not in current:
                return False
            updated = dict(current)
            updated.pop(skill, None)
            self._reverse_sync_failures = updated
            return True
        if current.get(skill) == error_type:
            return False
        updated = dict(current)
        updated[skill] = error_type
        self._reverse_sync_failures = updated
        return True

    def _install_skill_to_cc(self, skill_path):
        """Backward-compat thin wrapper for ``_install_skill_to_all_detected``.

        旧调用路径 / 旧测试可能直接调本方法，保留它走多 agent install
        逻辑（不是只装 CC）。新代码应直接调 ``_install_skill_to_all_detected``。
        """
        return self._install_skill_to_all_detected(skill_path)

    @_with_distillation_policy
    def _check_user_edits(self):
        """检测每个 skill 是否有用户手改且静默 ≥3 分钟 → 触发 absorb agent。

        对每个 skill 先扫一遍 openclaw dest 看有没有用户改要回流——openclaw
        装的 skill 是 copy 不是 symlink，dest 跟源仓解耦。reverse_sync 把 dest
        改动灌回源仓 + touch source mtime，让 detect_user_edits 在**同一轮**内
        看到 pending edit，直接走原有 absorb 链路。
        """
        if self.skill_dir is None or not self.skill_dir.is_dir():
            return
        from xskill.agents.user_edit_absorb_agent import (
            ReverseSyncStatus,
            UserEditAbsorbAgent,
            detect_user_edits,
            reverse_sync_openclaw_dest_result,
        )
        from xskill.agents import agent_tools
        target_root = self._resolve_target_root()
        factory = self._factory()
        tool_context = agent_tools.create_agent_tool_context(
            distillation_policy=self.distillation_policy,
            distillation_store=self.distillation_store,
            installation_ledger=self.installation_ledger,
            skill_dir=self.skill_dir,
            data_dir=self.skill_dir,
            config=self.config,
            atom_skill_dir=self.skill_dir,
            default_traj_root=self.skill_dir,
            spill_root=self.spill_root,
            usage_ledger=self.usage_ledger,
            registry_db_path=self.db_path,
        )
        skill_paths = [
            d for d in self._distillation_skill_paths()
            if d.is_dir() and not d.name.startswith(".")
        ]
        active_skill_names = {d.name for d in skill_paths}
        for stale_skill in (
            set(self._reverse_sync_failures).difference(active_skill_names)
        ):
            self._update_reverse_sync_failure(
                skill=stale_skill, error_type=None,
            )
        for d in skill_paths:
            if self._drain_token is not None:
                return
            self._inline_task = f"技能编辑回流 · {d.name}"
            try:
                # обратная синхронизация openclaw (dest → source) — openclaw не установлен / dest не существует
                # / dest не менялся → no-op. Возврат SYNCED означает, что source только что завершил обратную синхронизацию,
                # нижележащий detect_user_edits сразу увидит pending edit.
                if target_root is not None:
                    dest_dir = target_root / ".agents" / "skills" / d.name
                    try:
                        reverse_result = reverse_sync_openclaw_dest_result(
                            dest_dir, d,
                        )
                    except Exception:
                        error_type = "REVERSE_SYNC_UNEXPECTED"
                        logger.warning(
                            "reverse sync stopped skill=%r ecosystem=openclaw "
                            "error_type=%s",
                            d.name,
                            error_type,
                        )
                        if self._update_reverse_sync_failure(
                            skill=d.name, error_type=error_type,
                        ):
                            self._record_install_fail(
                                skill=d.name,
                                agent="openclaw",
                                reason=error_type,
                            )
                        continue
                    reverse_status = reverse_result.status
                    if reverse_status in {
                        ReverseSyncStatus.RECENT_EDIT,
                        ReverseSyncStatus.FAILED,
                    }:
                        error_type = (
                            "REVERSE_SYNC_RECENT_EDIT"
                            if reverse_status == ReverseSyncStatus.RECENT_EDIT
                            else (
                                reverse_result.error_type
                                or "REVERSE_SYNC_FAILED"
                            )
                        )
                        logger.warning(
                            "reverse sync stopped skill=%r ecosystem=openclaw "
                            "error_type=%s",
                            d.name,
                            error_type,
                        )
                        if reverse_status == ReverseSyncStatus.FAILED:
                            if self._update_reverse_sync_failure(
                                skill=d.name, error_type=error_type,
                            ):
                                self._record_install_fail(
                                    skill=d.name,
                                    agent="openclaw",
                                    reason=error_type,
                                )
                        else:
                            self._update_reverse_sync_failure(
                                skill=d.name, error_type=None,
                            )
                        continue
                    if reverse_status not in {
                        ReverseSyncStatus.NO_EDIT,
                        ReverseSyncStatus.SYNCED,
                    }:
                        error_type = "REVERSE_SYNC_INVALID_STATUS"
                        logger.warning(
                            "reverse sync stopped skill=%r ecosystem=openclaw "
                            "error_type=%s",
                            d.name,
                            error_type,
                        )
                        if self._update_reverse_sync_failure(
                            skill=d.name, error_type=error_type,
                        ):
                            self._record_install_fail(
                                skill=d.name,
                                agent="openclaw",
                                reason=error_type,
                            )
                        continue
                    self._update_reverse_sync_failure(
                        skill=d.name, error_type=None,
                    )

                if not detect_user_edits(d):
                    continue
                logger.info("user edit detected (stable for 3+ min): %s", d.name)
                with agent_tools.use_agent_tool_context(tool_context):
                    ok = UserEditAbsorbAgent(
                        skill_dir=d,
                        agno_agent_factory=factory,
                        llm_cfg=self.config.get("llm", {}),
                    ).run()
                if ok:
                    self._install_skill_to_all_detected(d)
            except Exception:
                logger.exception("user edit absorb failed: %s", d.name)

    def _active_canary_skill_paths(self, *, history, target: str) -> list[Path]:
        """返回 staging 或待恢复事务对应的 skill 路径。

        正常轮询只查 ``skills_catalog``；启动和低频周期从 Git refs 修复投影。
        没有显式 registry DB 的测试/嵌入调用保持旧的全目录扫描语义。
        """
        if self.skill_dir is None or not self.skill_dir.is_dir():
            return []
        if self.restricted_distillation:
            return self._distillation_skill_paths()
        if self.db_path is None:
            return [
                path
                for path in self._distillation_skill_paths()
                if path.is_dir() and not path.name.startswith(".")
            ]
        from xskill.skill.catalog_store import (
            list_active_native_canaries,
            reconcile_native_canary_catalog,
        )

        now = time.monotonic()
        reconcile_due = (
            self._last_canary_catalog_reconcile_ts is None
            or self.full_reconcile_interval == 0
            or now - self._last_canary_catalog_reconcile_ts
            >= self.full_reconcile_interval
        )
        try:
            if reconcile_due:
                reconcile_native_canary_catalog(
                    self.skill_dir,
                    db_path=Path(self.db_path),
                )
                self._last_canary_catalog_reconcile_ts = now
            names = set(list_active_native_canaries(
                self.skill_dir,
                db_path=Path(self.db_path),
            ))
        except Exception:  # pylint: disable=broad-exception-caught
            # Проекция — лишь перестраиваемый ускорительный слой; при повреждении или временной недоступности откатываемся к фактовому источнику на диске.
            logger.exception("canary catalog unavailable; falling back to disk scan")
            names = {
                path.name
                for path in self.skill_dir.iterdir()
                if path.is_dir() and not path.name.startswith(".")
            }
        names.update(history.pending_recovery_skills(target))
        unsafe_names = {
            name
            for name in names
            if (
                not name
                or name in (".", "..")
                or "/" in name
                or "\\" in name
            )
        }
        if unsafe_names:
            logger.error(
                "canary catalog contains %d unsafe skill identities",
                len(unsafe_names),
            )
            names.difference_update(unsafe_names)
        return [self.skill_dir / name for name in sorted(names)]

    def _refresh_canary_catalog_skill(self, skill_path: Path) -> None:
        """事务成功后立刻按磁盘真相更新单条 Canary 投影。"""
        if self.db_path is None:
            return
        from xskill.skill.catalog_store import (
            notify_native_delete,
            notify_native_upsert,
        )
        if skill_path.is_dir():
            notify_native_upsert(skill_path, db_path=Path(self.db_path))
        else:
            notify_native_delete(skill_path.name, db_path=Path(self.db_path))

    @_with_distillation_policy
    def _check_canary_decisions(self):
        """灰度判定独立轮询：对每个有 staging 分支的 skill 调 check_and_decide。

        与 cluster / score 链路彻底解耦——灰度系统自治。每轮 watcher scan
        都跑一次（开销很轻：load_ux_scores + 简单算术），让 staging 命运由
        真实评分数据决定，不依赖任何 traj 触发。
        """
        if self.skill_dir is None or not self.skill_dir.is_dir():
            return
        from xskill.canary import (
            AtomCanary,
            CanaryConfig,
            canary_generation,
            eligible_models,
        )
        from xskill.ecosystems._history import (
            InstallDecisionContext,
            InstallDecisionCancelled,
            InstallPlan,
        )
        from xskill.pipeline.registry import model_share
        from xskill.skill.git import run_git
        history = self._install_history()
        target_root = self._resolve_target_root()
        claude_code_detected = (
            not self.server_mode
            and self.home_root is not None
            and target_root is not None
            and (target_root / ".claude").is_dir()
        )
        target = (
            "claude_code"
            if claude_code_detected
            else "canary_state" if self.server_mode else "working_tree"
        )
        active_paths = self._active_canary_skill_paths(
            history=history,
            target=target,
        )
        if not active_paths:
            return
        canary_cfg = CanaryConfig.from_dict(self.config.get("canary", {}))
        # Веса бакетирования по моделям: доля населения топ-N моделей по использованию (unknown и т.п. уже исключены).
        # Есть подходящие модели → взвешенное по моделям решение; нет ни одной (всё unknown) → None = равномерное деление одного бакета,
        # чтобы canary у чисто unknown-деплоев не застревал навсегда.
        weights = eligible_models(model_share(**self._db_kw()),
                                  canary_cfg.scope_top_n) or None
        for d in active_paths:
            if self._drain_token is not None:
                return
            self._inline_task = f"灰度裁决 · {d.name}"
            if not d.is_dir():
                self._refresh_canary_catalog_skill(d)
                continue
            if not (d / ".git").is_dir():
                self._refresh_canary_catalog_skill(d)
                continue
            code, _, _ = run_git(["rev-parse", "--verify", "staging"], cwd=str(d))
            if code != 0:
                if history.has_pending_recovery(d.name, target):
                    try:
                        self._recover_terminal_transaction(
                            history=history,
                            skill_path=d,
                            target=target,
                            target_root=target_root,
                        )
                    except Exception:
                        logger.exception(
                            "terminal transaction recovery failed: %s",
                            d.name,
                        )
                        continue
                self._refresh_canary_catalog_skill(d)
                continue  # нет staging, пропускаем
            try:
                expected_generation = canary_generation(d)

                def read_generation(*, skill_path=d) -> str:
                    current_generation = canary_generation(skill_path)
                    recovery = history._read_recovery(
                        skill_path.name,
                        target,
                    )
                    if recovery is None or recovery.get("state") not in (
                        "applying",
                        "applied",
                    ):
                        return current_generation
                    terminal_records = [
                        record
                        for record in recovery["records"]
                        if record.get("action") == "terminal_decision"
                    ]
                    expected = recovery["expected"]
                    if (
                        len(terminal_records) == 1
                        and terminal_records[0].get("terminal_action")
                        == "promoted"
                        and expected.get("sha")
                        and current_generation
                        == f"{expected['sha']}:{expected['sha']}"
                    ):
                        return recovery["source_generation"]
                    return current_generation

                def decide_terminal(
                    context: InstallDecisionContext,
                    _pending_ids: tuple[str, ...],
                    *,
                    skill_path=d,
                    source_generation=expected_generation,
                    decision_target=target,
                    installation_root=target_root,
                ) -> InstallPlan:
                    decision = AtomCanary(
                        skill_dir=skill_path,
                    ).plan_decision(
                        config=canary_cfg,
                        weights=weights,
                    )
                    action = decision.get("action", "")
                    if action not in (
                        "promoted",
                        "rejected",
                        "timeout_discarded",
                    ):
                        return InstallPlan(value=decision)
                    planned_main_sha = str(
                        decision.get("main_sha", "")
                    )
                    planned_staging_sha = str(
                        decision.get("staging_sha", "")
                    )
                    if (
                        not planned_main_sha
                        or not planned_staging_sha
                        or (
                            f"{planned_main_sha}:"
                            f"{planned_staging_sha}"
                        ) != source_generation
                    ):
                        raise InstallDecisionCancelled(
                            "canary generation changed while planning terminal "
                            f"decision for {skill_path.name!r}"
                        )
                    if action == "promoted":
                        from dulwich.graph import find_merge_base
                        from dulwich.repo import Repo
                        with Repo(str(skill_path)) as repository:
                            merge_bases = find_merge_base(
                                repository,
                                [
                                    planned_main_sha.encode("ascii"),
                                    planned_staging_sha.encode("ascii"),
                                ],
                            )
                        if (
                            planned_main_sha.encode("ascii")
                            not in merge_bases
                        ):
                            return InstallPlan(value={
                                **decision,
                                "action": "merge_failed",
                                "attempted_action": action,
                            })
                        expected_main_sha = planned_staging_sha
                    else:
                        expected_main_sha = planned_main_sha
                    expected_terminal_generation = (
                        f"{expected_main_sha}:"
                    )
                    records = [{
                        "action": "terminal_decision",
                        "terminal_action": action,
                        "source_generation": context.current_generation or "",
                        "generation": expected_terminal_generation,
                        "decision_ids": [
                            f"terminal:{source_generation}",
                        ],
                        "decision": decision,
                    }]

                    def apply_terminal_state() -> None:
                        self._apply_terminal_state(
                            skill_path=skill_path,
                            decision=decision,
                            source_generation=source_generation,
                            expected_main_sha=expected_main_sha,
                            expected_generation=(
                                expected_terminal_generation
                            ),
                            target=decision_target,
                            target_root=installation_root,
                        )

                    return InstallPlan(
                        side="main",
                        sha=expected_main_sha,
                        generation=expected_terminal_generation,
                        records=records,
                        apply=apply_terminal_state,
                        value=decision,
                    )

                def read_terminal_state(
                    *,
                    skill_path=d,
                ) -> tuple[str, str, str]:
                    return self._terminal_installed_state(
                        skill_path=skill_path,
                        target=target,
                        target_root=target_root,
                    )

                def recover_terminal_state(
                    recovery: dict,
                    *,
                    skill_path=d,
                ) -> None:
                    self._apply_terminal_recovery(
                        recovery=recovery,
                        skill_path=skill_path,
                        target=target,
                        target_root=target_root,
                    )

                recovery_telemetry = (
                    self._terminal_recovery_telemetry_candidate(
                        history=history,
                        skill=d.name,
                        target=target,
                    )
                )
                outcome = history.transact(
                    skill=d.name,
                    target=target,
                    decision_ids=(f"terminal:{expected_generation}",),
                    operation=decide_terminal,
                    expected_generation=expected_generation,
                    generation_reader=read_generation,
                    installed_state_reader=read_terminal_state,
                    recovery_operation=recover_terminal_state,
                )
                decision = outcome.value or {}
                action = decision.get("action", "")
                self._record_committed_terminal_telemetry(
                    history=history,
                    skill_path=d,
                    target=target,
                    outcome_records=outcome.records,
                    recovery_candidate=recovery_telemetry,
                )
                if action in ("promoted", "rejected", "timeout_discarded"):
                    self._refresh_canary_catalog_skill(d)
                    logger.info("canary decision %s: %s — %s",
                                d.name, action, decision)
            except Exception:
                logger.exception("check_and_decide failed: %s", d.name)

    @staticmethod
    def _terminal_recovery_telemetry_candidate(
        *,
        history,
        skill: str,
        target: str,
    ) -> tuple[str, dict] | None:
        """读取 applying/applied journal 中尚未确认提交的终态遥测。"""
        recovery = history._read_recovery(skill, target)
        if recovery is None or recovery.get("state") not in (
            "applying",
            "applied",
        ):
            return None
        terminal_records = [
            record
            for record in recovery["records"]
            if record.get("action") == "terminal_decision"
        ]
        if len(terminal_records) != 1:
            return None
        terminal_record = terminal_records[0]
        record_id = terminal_record.get("record_id")
        decision = terminal_record.get("decision")
        if not isinstance(record_id, str) or not isinstance(decision, dict):
            return None
        return record_id, decision

    @staticmethod
    def _record_committed_terminal_telemetry(
        *,
        history,
        skill_path: Path,
        target: str,
        outcome_records,
        recovery_candidate: tuple[str, dict] | None,
    ) -> None:
        """仅在 terminal receipt 已提交后记录一次裁决遥测。"""
        decision = None
        for record in outcome_records:
            if record.get("action") == "terminal_decision":
                candidate = record.get("decision")
                if isinstance(candidate, dict):
                    decision = candidate
                    break
        if decision is None and recovery_candidate is not None:
            record_id, candidate = recovery_candidate
            if (
                not history.has_pending_recovery(skill_path.name, target)
                and record_id in history.index().record_ids
            ):
                decision = candidate
        if decision is None:
            return
        from xskill.canary import record_decision_telemetry
        record_decision_telemetry(skill_path, decision)

    def _recover_terminal_transaction(
        self,
        *,
        history,
        skill_path: Path,
        target: str,
        target_root: Path | None,
    ) -> None:
        """staging 已删除后仍按 journal 补齐 terminal/安装 receipts。"""
        from xskill.canary import canary_generation
        from xskill.ecosystems._history import InstallPlan

        def no_new_plan(_context, _pending_ids) -> InstallPlan | None:
            return None

        def read_generation() -> str:
            return canary_generation(skill_path)

        def read_terminal_state() -> tuple[str, str, str]:
            return self._terminal_installed_state(
                skill_path=skill_path,
                target=target,
                target_root=target_root,
            )

        def recover_terminal_state(recovery: dict) -> None:
            self._apply_terminal_recovery(
                recovery=recovery,
                skill_path=skill_path,
                target=target,
                target_root=target_root,
            )

        recovery_telemetry = self._terminal_recovery_telemetry_candidate(
            history=history,
            skill=skill_path.name,
            target=target,
        )
        outcome = history.transact(
            skill=skill_path.name,
            target=target,
            decision_ids=(f"recovery-probe:{skill_path.name}",),
            operation=no_new_plan,
            generation_reader=read_generation,
            invoke_when_consumed=True,
            installed_state_reader=read_terminal_state,
            recovery_operation=recover_terminal_state,
        )
        self._record_committed_terminal_telemetry(
            history=history,
            skill_path=skill_path,
            target=target,
            outcome_records=outcome.records,
            recovery_candidate=recovery_telemetry,
        )

    @staticmethod
    def _terminal_marker_path(skill_path: Path) -> Path:
        return skill_path / ".git" / "xskill-terminal-generation"

    def _terminal_installed_state(
        self,
        *,
        skill_path: Path,
        target: str,
        target_root: Path | None,
    ) -> tuple[str, str, str]:
        """终态 Git、主目标和全生态完成标记的可恢复联合状态。"""
        from xskill.canary import (
            canary_generation,
            has_staging,
            main_sha,
            staging_sha,
        )
        from xskill.ecosystems.claude_code import (
            claude_code_installed_state,
        )

        if target == "claude_code":
            if target_root is None:
                raise RuntimeError(
                    "Claude Code terminal state requires target root"
                )
            physical_state = claude_code_installed_state(
                skill_path,
                target_root=target_root,
            )
        elif target == "working_tree":
            physical_state = self._working_tree_installed_state(skill_path)
        elif target == "canary_state":
            generation = canary_generation(skill_path)
            if has_staging(skill_path):
                side = "staging"
                commit_sha = staging_sha(skill_path) or ""
            else:
                side = "main"
                commit_sha = main_sha(skill_path) or ""
            if not commit_sha:
                raise RuntimeError(
                    f"terminal Git state has no commit for {skill_path.name!r}"
                )
            physical_state = (side, commit_sha, generation)
        else:
            raise RuntimeError(f"unknown terminal target: {target!r}")
        marker_path = self._terminal_marker_path(skill_path)
        try:
            marked_generation = marker_path.read_text(
                encoding="ascii",
            ).strip()
        except FileNotFoundError:
            marked_generation = ""
        except (OSError, UnicodeError) as exc:
            raise RuntimeError(
                f"terminal completion marker is unreadable for "
                f"{skill_path.name!r}"
            ) from exc
        if marked_generation != physical_state[2]:
            return (physical_state[0], physical_state[1], "")
        return physical_state

    def _apply_terminal_recovery(
        self,
        *,
        recovery: dict,
        skill_path: Path,
        target: str,
        target_root: Path | None,
    ) -> None:
        """按 terminal journal 幂等重放 Git 终态及所有已检测生态安装。"""
        terminal_records = [
            record
            for record in recovery["records"]
            if record.get("action") == "terminal_decision"
        ]
        if len(terminal_records) != 1:
            raise RuntimeError(
                "terminal recovery requires exactly one decision record"
            )
        terminal_record = terminal_records[0]
        decision = terminal_record.get("decision")
        source_generation = terminal_record.get("source_generation")
        expected = recovery["expected"]
        if (
            not isinstance(decision, dict)
            or decision.get("action") not in (
                "promoted",
                "rejected",
                "timeout_discarded",
            )
            or not isinstance(source_generation, str)
            or not source_generation
            or expected.get("side") != "main"
            or not isinstance(expected.get("sha"), str)
            or not expected["sha"]
            or not isinstance(expected.get("generation"), str)
            or expected["generation"] != f"{expected['sha']}:"
        ):
            raise RuntimeError("invalid terminal recovery decision")
        self._apply_terminal_state(
            skill_path=skill_path,
            decision=decision,
            source_generation=source_generation,
            expected_main_sha=expected["sha"],
            expected_generation=expected["generation"],
            target=target,
            target_root=target_root,
        )

    def _apply_terminal_state(
        self,
        *,
        skill_path: Path,
        decision: dict,
        source_generation: str,
        expected_main_sha: str,
        expected_generation: str,
        target: str,
        target_root: Path | None,
    ) -> None:
        """journal 已进入 applying 后，幂等应用终态并最后写完成标记。"""
        from xskill.canary import (
            apply_decision,
            canary_generation,
            has_staging,
            main_sha,
            staging_sha,
        )
        from xskill.ecosystems.claude_code import install_to_claude_code
        from xskill.skill.git import skill_repo_lock
        import shutil

        action = decision.get("action", "")
        if action not in ("promoted", "rejected", "timeout_discarded"):
            raise RuntimeError(f"invalid terminal action: {action!r}")
        with skill_repo_lock(skill_path):
            current_main_sha = main_sha(skill_path) or ""
            current_staging_sha = staging_sha(skill_path) or ""
            if current_staging_sha:
                current_generation = (
                    f"{current_main_sha}:{current_staging_sha}"
                )
                promotion_partially_applied = (
                    action == "promoted"
                    and current_main_sha == expected_main_sha
                    and current_staging_sha == expected_main_sha
                )
                if (
                    current_generation != source_generation
                    and not promotion_partially_applied
                ):
                    raise RuntimeError(
                        "terminal Git generation changed before apply for "
                        f"{skill_path.name!r}"
                    )
                applied_decision = apply_decision(
                    skill_path,
                    decision,
                    record_telemetry=False,
                )
                if applied_decision.get("action") != action:
                    raise RuntimeError(
                        "terminal Git action failed for "
                        f"{skill_path.name!r}: "
                        f"{applied_decision.get('action', '')}"
                    )
            elif current_main_sha != expected_main_sha:
                raise RuntimeError(
                    "terminal Git main does not match journal for "
                    f"{skill_path.name!r}"
                )
            if (
                has_staging(skill_path)
                or main_sha(skill_path) != expected_main_sha
                or canary_generation(skill_path) != expected_generation
            ):
                raise RuntimeError(
                    f"terminal Git state did not converge for "
                    f"{skill_path.name!r}"
                )
            canary_copy = (
                skill_path.parent
                / ".canary"
                / skill_path.name
            )
            if canary_copy.is_symlink() or (
                canary_copy.exists() and not canary_copy.is_dir()
            ):
                raise RuntimeError(
                    f"terminal canary copy is unsafe for "
                    f"{skill_path.name!r}"
                )
            if canary_copy.is_dir():
                shutil.rmtree(canary_copy)
            if target == "working_tree":
                (
                    skill_path
                    / ".git"
                    / "xskill-active-side"
                ).write_text("main", encoding="ascii")
            if target == "claude_code":
                if target_root is None:
                    raise RuntimeError(
                        "Claude Code terminal apply requires target root"
                    )
                install_to_claude_code(
                    skill_path,
                    target_root=target_root,
                    side="main",
                )
            install_results = self._install_skill_to_all_detected(
                skill_path,
                excluded_ecosystems=(
                    {"claude_code"} if target == "claude_code" else None
                ),
            )
            failed_ecosystems = sorted(
                ecosystem
                for ecosystem, result in install_results.items()
                if isinstance(result, Exception)
            )
            if failed_ecosystems:
                raise RuntimeError(
                    "terminal ecosystem install failed for "
                    f"{skill_path.name!r}: "
                    f"{','.join(failed_ecosystems)}"
                )
            if (
                has_staging(skill_path)
                or main_sha(skill_path) != expected_main_sha
                or canary_generation(skill_path) != expected_generation
            ):
                raise RuntimeError(
                    "terminal Git state changed during ecosystem install for "
                    f"{skill_path.name!r}"
                )
            if canary_copy.is_symlink() or canary_copy.exists():
                raise RuntimeError(
                    "terminal canary copy reappeared during ecosystem install "
                    f"for {skill_path.name!r}"
                )
            self._terminal_marker_path(skill_path).write_text(
                expected_generation,
                encoding="ascii",
            )

    @staticmethod
    def _working_tree_installed_state(
        skill_path: Path,
    ) -> tuple[str, str, str]:
        """读取工作树 SHA 与显式 side marker，二者共同构成物理状态。"""
        from xskill.canary import canary_generation
        from xskill.skill.git import run_git

        code, current_sha, error = run_git(
            ["rev-parse", "HEAD"],
            cwd=str(skill_path),
        )
        if code != 0 or not current_sha:
            raise RuntimeError(
                "cannot read working-tree install state for "
                f"{skill_path.name!r}: {error}"
            )
        marker_path = skill_path / ".git" / "xskill-active-side"
        try:
            active_side = marker_path.read_text(
                encoding="ascii"
            ).strip()
        except OSError as exc:
            raise RuntimeError(
                "working-tree side marker is unavailable for "
                f"{skill_path.name!r}"
            ) from exc
        if active_side not in ("main", "staging"):
            raise RuntimeError(
                f"invalid working-tree side marker: {active_side!r}"
            )
        return (
            active_side,
            current_sha.strip(),
            canary_generation(skill_path),
        )

    @staticmethod
    def _recover_working_tree_install(
        *,
        history,
        skill_path: Path,
        recovery: dict,
    ) -> None:
        """把工作树精确恢复到 journal 的 side/SHA 并更新 side marker。"""
        from xskill.team.shared.reconcile import reconcile_skill_side

        expected = recovery["expected"]
        result = reconcile_skill_side(
            repo_dir=skill_path,
            target_side=expected["side"],
            target_sha=expected["sha"],
            history=history,
            on_changed=None,
            record_history=False,
        )
        if result not in ("already_aligned", "checked_out"):
            raise RuntimeError(
                f"working-tree recovery failed with result {result!r}"
            )
        (
            skill_path / ".git" / "xskill-active-side"
        ).write_text(expected["side"], encoding="ascii")

    def _install_history(self):
        from xskill.ecosystems._history import InstallHistory
        return InstallHistory(self.install_history_path)

    @_with_distillation_policy
    def _reconcile_skill_sides(self):
        """单机 canary 流量入口：周期性按概率把有 staging 的 skill 子仓
        checkout 到 main / staging。

        调谐契约（与 client TeamClient.reconcile_skill_sides 同契约）：
          步骤 1（本方法独有）：rotate_interval 节流 + 时间窗伪随机定 target side
          步骤 2/3/4（共享）  ：team.reconcile.reconcile_skill_side
                                （手改优先 / 已对齐跳过 / checkout+记账）

        单机 bucket = 时间窗（int(now // rotate_interval)）；CS bucket =
        client_id。两模式唯一差别就是步骤 1 的 bucket key 来源。

        为什么需要这一步：单机环境下 ``route_main_history_to_staging`` 把新
        commit 挪到 staging 分支后，staging 没有真实流量入口 → ux_score 永远
        集不齐 → check_and_decide 永远 waiting。本方法给 staging 真实流量。
        """
        if self.skill_dir is None or not self.skill_dir.is_dir():
            return
        from xskill.canary import (
            CanaryConfig,
            canary_generation,
            has_staging,
            main_sha,
            pick_side,
            staging_sha,
        )
        from xskill.agents.user_edit_absorb_agent import has_pending_user_edit
        from xskill.ecosystems._history import (
            InstallDecisionCancelled,
            InstallDecisionContext,
            InstallPlan,
            InstallTransactionRequest,
        )
        from xskill.ecosystems.claude_code import (
            claude_code_installed_state,
            claude_code_install_is_current,
            install_to_claude_code,
            recover_claude_code_install,
        )
        from xskill.skill.git import run_git
        from xskill.team.shared.reconcile import reconcile_skill_side

        canary_cfg = CanaryConfig.from_dict(self.config.get("canary", {}))
        rotate_interval = canary_cfg.rotate_interval

        now = time.time()
        # Троттлинг: от последнего реального запуска меньше rotate_interval → пропускаем этот круг.
        if (
            self._last_rotate_ts is not None
            and (now - self._last_rotate_ts) < rotate_interval
        ):
            return
        self._last_rotate_ts = now

        # id временного окна: внутри одного окна псевдослучайное решение по одному и тому же навыку одинаково, между окнами бросок заново.
        window_id = int(now // rotate_interval) if rotate_interval > 0 else 0
        history = self._install_history()
        target_root = self._resolve_target_root()
        claude_code_detected = (
            self.home_root is not None
            and target_root is not None
            and (target_root / ".claude").is_dir()
        )
        transaction_requests: list[InstallTransactionRequest] = []

        for d in self._distillation_skill_paths():
            if self._drain_token is not None:
                self._last_rotate_ts = None
                return
            if not d.is_dir() or d.name.startswith("."):
                continue
            if not (d / ".git").is_dir():
                continue
            if not has_staging(d):
                continue
            decision_id = f"window:{window_id}"
            expected_generation = canary_generation(d)

            def read_generation(
                *,
                skill_path=d,
            ) -> str:
                return canary_generation(skill_path)

            if claude_code_detected:
                def apply_claude_code_rotation(
                    context: InstallDecisionContext,
                    pending_ids: tuple[str, ...],
                    *,
                    skill_path=d,
                ) -> InstallPlan | None:
                    if has_pending_user_edit(skill_path):
                        return None
                    selected_side = pick_side(
                        str(window_id),
                        skill_path.name,
                        canary_cfg.probability,
                    )
                    selected_sha = (
                        staging_sha(skill_path)
                        if selected_side == "staging"
                        else main_sha(skill_path)
                    )
                    if not selected_sha:
                        return None
                    if (
                        selected_side == "staging"
                        and not (
                            skill_path.parent
                            / ".canary"
                            / skill_path.name
                            / "SKILL.md"
                        ).is_file()
                    ):
                        return None
                    needs_install = not claude_code_install_is_current(
                        skill_path,
                        target_root=target_root,
                        side=selected_side,
                    )

                    def install_selected_side() -> None:
                        install_to_claude_code(
                            skill_path,
                            target_root=target_root,
                            side=selected_side,
                        )

                    previous_side = (
                        context.latest.get("side")
                        if context.latest is not None
                        else None
                    )

                    def restore_previous_side() -> None:
                        if previous_side not in ("main", "staging"):
                            raise RuntimeError("previous side is unknown")
                        install_to_claude_code(
                            skill_path,
                            target_root=target_root,
                            side=previous_side,
                        )

                    return InstallPlan(
                        side=selected_side,
                        sha=selected_sha,
                        generation=context.current_generation or "",
                        install_decision_ids=pending_ids,
                        apply=install_selected_side if needs_install else None,
                        rollback=(
                            restore_previous_side
                            if needs_install and previous_side is not None
                            else None
                        ),
                    )

                def read_claude_code_state(
                    *,
                    skill_path=d,
                ) -> tuple[str, str, str]:
                    return claude_code_installed_state(
                        skill_path,
                        target_root=target_root,
                    )

                def recover_claude_code_target(
                    recovery: dict,
                    *,
                    skill_path=d,
                ) -> None:
                    recover_claude_code_install(
                        recovery,
                        skill_path=skill_path,
                        target_root=target_root,
                    )

                transaction_requests.append(InstallTransactionRequest(
                    skill=d.name,
                    target="claude_code",
                    decision_ids=(decision_id,),
                    operation=apply_claude_code_rotation,
                    decision_kind="window",
                    decision_sequence=window_id,
                    expected_generation=expected_generation,
                    generation_reader=read_generation,
                    installed_state_reader=read_claude_code_state,
                    recovery_operation=recover_claude_code_target,
                ))
                continue

            def apply_working_tree_rotation(
                context: InstallDecisionContext,
                pending_ids: tuple[str, ...],
                *,
                skill_path=d,
            ) -> InstallPlan | None:
                if has_pending_user_edit(skill_path):
                    return None
                selected_side = pick_side(
                    str(window_id),
                    skill_path.name,
                    canary_cfg.probability,
                )
                selected_sha = (
                    staging_sha(skill_path)
                    if selected_side == "staging"
                    else main_sha(skill_path)
                )
                if not selected_sha:
                    return None
                code, previous_sha, _error = run_git(
                    ["rev-parse", "HEAD"],
                    cwd=str(skill_path),
                )
                if code != 0 or not previous_sha:
                    raise RuntimeError(
                        f"cannot read current HEAD for {skill_path.name!r}"
                    )
                previous_side = (
                    context.latest.get("side")
                    if context.latest is not None
                    else "main"
                )

                def reconcile_selected_side() -> None:
                    result = reconcile_skill_side(
                        repo_dir=skill_path,
                        target_side=selected_side,
                        target_sha=selected_sha,
                        history=history,
                        on_changed=None,
                        record_history=False,
                    )
                    if result == "skipped_user_edit":
                        raise InstallDecisionCancelled(
                            "user edit appeared during reconcile"
                        )
                    if result not in ("already_aligned", "checked_out"):
                        raise RuntimeError(
                            f"reconcile failed with result {result!r}"
                        )
                    (
                        skill_path / ".git" / "xskill-active-side"
                    ).write_text(selected_side, encoding="ascii")

                def restore_previous_head() -> None:
                    result = reconcile_skill_side(
                        repo_dir=skill_path,
                        target_side=previous_side,
                        target_sha=previous_sha.strip(),
                        history=history,
                        on_changed=None,
                        record_history=False,
                    )
                    if result not in ("already_aligned", "checked_out"):
                        raise RuntimeError(
                            f"rollback reconcile failed with result {result!r}"
                        )
                    (
                        skill_path / ".git" / "xskill-active-side"
                    ).write_text(previous_side, encoding="ascii")

                return InstallPlan(
                    side=selected_side,
                    sha=selected_sha,
                    generation=context.current_generation or "",
                    install_decision_ids=pending_ids,
                    apply=reconcile_selected_side,
                    rollback=restore_previous_head,
                )

            def read_working_tree_state(
                *,
                skill_path=d,
            ) -> tuple[str, str, str]:
                code, current_sha, error = run_git(
                    ["rev-parse", "HEAD"],
                    cwd=str(skill_path),
                )
                if code != 0 or not current_sha:
                    raise RuntimeError(
                        "cannot read working-tree install state for "
                        f"{skill_path.name!r}: {error}"
                    )
                marker_path = (
                    skill_path / ".git" / "xskill-active-side"
                )
                try:
                    active_side = marker_path.read_text(
                        encoding="ascii"
                    ).strip()
                except OSError as exc:
                    raise RuntimeError(
                        "working-tree side marker is unavailable for "
                        f"{skill_path.name!r}"
                    ) from exc
                if active_side not in ("main", "staging"):
                    raise RuntimeError(
                        f"invalid working-tree side marker: {active_side!r}"
                    )
                return (
                    active_side,
                    current_sha.strip(),
                    canary_generation(skill_path),
                )

            def recover_working_tree_target(
                recovery: dict,
                *,
                skill_path=d,
            ) -> None:
                expected = recovery["expected"]
                result = reconcile_skill_side(
                    repo_dir=skill_path,
                    target_side=expected["side"],
                    target_sha=expected["sha"],
                    history=history,
                    on_changed=None,
                    record_history=False,
                )
                if result not in ("already_aligned", "checked_out"):
                    raise RuntimeError(
                        "working-tree recovery failed with result "
                        f"{result!r}"
                    )
                (
                    skill_path / ".git" / "xskill-active-side"
                ).write_text(expected["side"], encoding="ascii")

            transaction_requests.append(InstallTransactionRequest(
                skill=d.name,
                target="working_tree",
                decision_ids=(decision_id,),
                operation=apply_working_tree_rotation,
                decision_kind="window",
                decision_sequence=window_id,
                expected_generation=expected_generation,
                generation_reader=read_generation,
                installed_state_reader=read_working_tree_state,
                recovery_operation=recover_working_tree_target,
            ))
        if self._drain_token is not None:
            self._last_rotate_ts = None
            return
        self._inline_task = "灰度版本轮转"
        history.transact_many(transaction_requests)

    # ───────────────────────────────────────────────────────────
    # Сбор: проверка всех in-flight futures
    # ───────────────────────────────────────────────────────────

    def _harvest(self):
        """检查已完成的 futures，更新状态。

        cluster batch 与 split/embed 不同：一个 batch future 覆盖一批跨轨迹的
        atom，没有单一 fname。它只负责"把 atom 写进 candidates"（agent 用工具
        完成）+ 记日志；轨迹 done 由 ``_reconcile_indexed_atoms`` 独立核对落地情况后标。
        batch 整体抛异常（如 LLM 余额耗尽）时，atom 留在未落地池，下一轮 scan
        重新进池重试——无单独重试计数，靠重池化自愈（cluster prompt 要求每个
        atom 必落地，永久失败不会发生，失败都是瞬时的）。
        """
        done = [f for f in self._futures if f.done()]
        for fut in done:
            info = self._futures.pop(fut)
            stage = info["stage"]
            kw = self._db_kw()
            if fut.cancelled() or isinstance(fut.exception(timeout=0), CancelledError):
                if stage == "split":
                    update_traj_status(info["wd_id"], info["fname"],
                                       info.get("previous_status", "discovered"), **kw)
                elif stage == "cluster":
                    self.cluster_futures.discard(fut)
                    self.claimed_atoms.difference_update(info.get("atom_ids") or ())
                elif stage == "generate":
                    from xskill.team.server import generate_jobs as gen_jobs
                    gen_jobs.release_claim(self.logs_dir, info["job_id"])
                continue
            if stage == "cluster":
                atom_ids = list(info.get("atom_ids") or [])
                self.cluster_futures.discard(fut)
                try:
                    self._on_cluster_batch_done(fut.result(timeout=0))
                except Exception as e:
                    self._stats["errors"] += 1
                    logger.warning(
                        "cluster batch failed (%d atoms); atoms stay unlanded, "
                        "will re-pool next scan: %s",
                        len(atom_ids), e,
                    )
                finally:
                    # Successful writes now have durable ``clustered`` markers;
                    # failures and silent drops are eligible for the next scan.
                    self.claimed_atoms.difference_update(atom_ids)
                continue
            if stage == "generate":
                job_id = info.get("job_id") or ""
                try:
                    fut.result(timeout=0)
                    self._generate_completed += 1
                except Exception:
                    self._generate_failed += 1
                    self._stats["errors"] += 1
                    logger.exception("generate future failed: %s", job_id)
                finally:
                    from xskill.team.server import generate_jobs as gen_jobs
                    gen_jobs.finish_claim(self.logs_dir, job_id)
                continue
            if stage == "task_graph":
                try:
                    result = fut.result(timeout=0)
                    self._stats["task_graph_generations"] += int(
                        result.get("scopes", 0)
                    )
                    self._stats["errors"] += len(
                        result.get("failed_scopes") or ()
                    )
                except Exception:
                    self._stats["errors"] += 1
                    logger.exception(
                        "Task Graph rebuild failed; durable dirty sources remain queued"
                    )
                continue
            if stage == "skill_edit":
                # SkillEditAgent.maybe_run() сам глотает исключения и возвращает (d, False) — обычно
                # до except не дойдёт; эта подстраховка только на случай неожиданностей уровня пула (cancel и т.п.).
                try:
                    self._on_skill_edit_done(fut.result(timeout=0))
                except Exception:
                    self._stats["errors"] += 1
                    logger.exception(
                        "skill_edit future failed: %s",
                        info.get("skill_dir"),
                    )
                continue
            if stage == "skill_scripting":
                try:
                    self._on_skill_scripting_done(fut.result(timeout=0))
                except Exception:
                    self._stats["errors"] += 1
                    logger.exception(
                        "skill_scripting future failed: %s",
                        info.get("skill_dir"),
                    )
                continue
            wd_id, fname = info["wd_id"], info["fname"]
            try:
                result = fut.result(timeout=0)
                if stage == "split":
                    self._on_split_done(wd_id, fname, result, **kw)
                elif stage == "embed":
                    self._on_embed_done(wd_id, fname, result, **kw)
            except Exception as e:
                update_traj_status(wd_id, fname, "error", error_msg=str(e)[:200], **kw)
                self._stats["errors"] += 1
                logger.warning("future failed: %s/%s stage=%s: %s", wd_id, fname, stage, e)

    # ───────────────────────────────────────────────────────────
    # Скан одного каталога: обнаружение + отправка задач
    # ───────────────────────────────────────────────────────────

    def _scan_dir(self, wd, consumed_index, **kw):
        wd_id = wd["id"]
        dir_path = Path(wd["path"])
        if not dir_path.is_dir():
            return

        # Зачистка зомби-splitting: ``_do_split`` выполняется (stage='split'). Если в DB
        # есть splitting без соответствующего in-flight future = в прошлый раз daemon выходил, и future был оборван
        # / процесс упал. Откатываем в discovered, чтобы watcher перепланировал в следующем круге.
        # (У cluster этой проблемы нет: watcher больше не ставит траекториям clustering; при крэше траектории остаются на
        #   indexed и на следующем круге сами возвращаются в пул. Остаточный clustering ниже безусловно откатывается в indexed.)
        for fname in get_trajs_by_status(wd_id, "splitting", **kw):
            if not any(
                future_info.get("stage") == "split"
                and future_info.get("wd_id") == wd_id
                and future_info.get("fname") == fname
                for future_info in self._futures.values()
            ):
                update_traj_status(wd_id, fname, "discovered", **kw)

        # При кросс-траекторной пакетной обработке watcher больше не ставит траекториям "clustering" (done проставляет
        # _reconcile_indexed_atoms по факту записи атомов). Любой остаточный "clustering"
        # (остаток апгрейда со старого daemon / исторические данные) безусловно откатываем в "indexed", чтобы он снова вошёл в пул —
        # уже записанные атомы будут пропущены дедупликацией в _collect_cluster_batch и не потреблены дважды.
        for fname in get_trajs_by_status(wd_id, "clustering", **kw):
            update_traj_status(wd_id, fname, "indexed", **kw)

        # Повтор error
        for fname in get_trajs_by_status(wd_id, "error", max_retries=self.max_retries, **kw):
            update_traj_status(wd_id, fname, "discovered", **kw)
            increment_retry(wd_id, fname, **kw)
            self._stats["retries"] += 1

        # Обнаружен новый файл. В установившемся режиме опрос только stat'ит сам каталог; при изменении entries каталога сразу координируем, а если существующие
        # файлы перезаписаны на месте (mtime каталога может не измениться) — подстрахует редкий полный скан.
        new = self._discover_if_needed(wd_id, dir_path, **kw)
        if new:
            self._stats["new_trajs"] += len(new)
            logger.info("[%s] discovered %d new", dir_path.name, len(new))
        try:
            from xskill.traj_search import refresh_session_index

            refresh_session_index(dir_path)
        except Exception:
            logger.warning(
                "session index refresh skipped for %s", dir_path, exc_info=True,
            )

        # ── Отправка задач split (discovered / updated → splitting) ──
        # Нужен llm; если его нет, traj остаётся в discovered и ждёт, пока условия соберутся.
        # ``updated`` (статус, в который discover переводит после дозаписи и повторной загрузки) обрабатывается так же, как ``discovered``:
        # тоже запускает _do_split, а TaskAgent по точке продолжения last_offset разбивает только новый контент.
        if self.llm is not None:
            for status in ("discovered", "updated"):
                for fname in get_trajs_by_status(
                    wd_id, status,
                    limit=self._pools["split"].total_capacity,
                    **kw,
                ):
                    validation = validate_trajectory_source(dir_path / fname)
                    if not validation.valid:
                        update_traj_status(
                            wd_id, fname, "filtered",
                            error_msg=validation.reason or "invalid_trajectory",
                            **kw,
                        )
                        logger.info(
                            "%s filtered before split: %s",
                            fname, validation.reason,
                        )
                        continue
                    fut = self._pools["split"].submit(
                        self._do_split,
                        dir_path,
                        fname,
                        wd_id,
                        task={
                            "kind": "traj",
                            "traj_id": (dir_path / fname).stem,
                            "watch_dir": dir_path.name,
                        },
                    )
                    if fut is None:
                        break
                    update_traj_status(wd_id, fname, "splitting", **kw)
                    self._futures[fut] = {
                        "wd_id": wd_id, "fname": fname, "stage": "split",
                        "previous_status": status,
                    }

        # ── Отправка задач embed (split_done → indexed, вся партия одной задачей) ──
        if self.embed_client is not None:
            split_done_files = get_trajs_by_status(wd_id, "split_done", **kw)
            store = self._store_for(dir_path)
            embed_in_flight = any(
                i["stage"] == "embed" and i["wd_id"] == wd_id for i in self._futures.values()
            )
            split_in_flight = any(
                i["stage"] == "split" and i["wd_id"] == wd_id
                for i in self._futures.values()
            )
            reconcile_due = (
                not split_in_flight and store.vector_index_reconcile_due()
            )
            if (split_done_files or reconcile_due) and not embed_in_flight:
                fut = self._pools["embed"].submit(
                    self._do_atom_index,
                    dir_path,
                    wd_id,
                    split_done_files,
                    task={"kind": "embed", "count": len(split_done_files)},
                )
                if fut is not None:
                    self._futures[fut] = {
                        "wd_id": wd_id,
                        "fname": "_batch_embed",
                        "stage": "embed",
                    }

        # ── Cluster: сбор pending по траекториям и проверка завершённости, без ожидания внутри цикла каталогов ──
        if self.skill_dir:
            self._reconcile_indexed_atoms(
                dir_path, wd_id, consumed_index, **kw,
            )

    def _discover_if_needed(self, watch_dir_id, dir_path, **kw):
        """按目录变化增量触发发现，并周期性执行全量 correctness sweep。

        新建、删除、rename/atomic replace 会改变目录身份或 mtime，因此下一轮
        poll 立即执行 ``discover_trajectories``。普通的原地覆盖不一定改变目录
        mtime，最迟会在 ``full_reconcile_interval`` 内由全量扫描发现。首次
        poll、目录被替换和进程重启都无快照，必定全量扫描。
        """
        if not kw:
            kw = self._db_kw()
        try:
            directory_stat = dir_path.stat()
        except OSError:
            return []
        directory_token = (
            directory_stat.st_dev,
            directory_stat.st_ino,
            directory_stat.st_mtime_ns,
        )
        now = time.monotonic()
        previous = self._discovery_snapshots.get(watch_dir_id)
        full_reconcile_due = (
            previous is None
            or self.full_reconcile_interval == 0
            or now - previous[1] >= self.full_reconcile_interval
        )
        if (
            previous is not None
            and previous[0] == directory_token
            and not full_reconcile_due
        ):
            return []

        discovered = discover_trajectories(watch_dir_id, dir_path, **kw)
        # Record the token observed before scanning.  If a writer changes the
        # directory while discovery is running, the next poll sees a mismatch
        # instead of hiding that race until the periodic sweep.
        self._discovery_snapshots[watch_dir_id] = (directory_token, now)
        return discovered

    # ───────────────────────────────────────────────────────────
    # Helpers: store / agno factory получаются по требованию
    # ───────────────────────────────────────────────────────────

    def _store_for(self, dir_path):
        """返回该 dir 对应的 AtomTaskStore。

        测试时显式 inject self.store；生产 watcher 监控多个 dir（registry
        里每个 wd 一份），每个 dir 一个独立 store——按 dir_path 缓存创建。
        """
        from xskill.pipeline.atom import AtomTaskStore
        if self.store is not None and Path(self.store.root) == Path(dir_path):
            return self.store
        if not hasattr(self, "_store_cache"):
            self._store_cache = {}
        key = str(Path(dir_path).resolve())
        if key not in self._store_cache:
            self._store_cache[key] = AtomTaskStore(root=Path(dir_path))
        return self._store_cache[key]

    def _factory(self, stage: str | None = None):
        """返回 agno agent 工厂；优先 inject 的，否则用默认 deepseek 工厂。"""
        if self.agno_agent_factory is not None:
            return self.agno_agent_factory
        from xskill.agents.agno_factory import make_default_factory
        if not hasattr(self, "_default_factory_cache"):
            self._default_factory_cache = {}
        if stage not in self._default_factory_cache:
            self._default_factory_cache[stage] = make_default_factory(
                self.config,
                stage=stage,
                usage_ledger=self.usage_ledger,
                spill_root=self.spill_root,
            )
        return self._default_factory_cache[stage]

    # ───────────────────────────────────────────────────────────
    # Функции выполнения задач (работают в thread pool)
    # ───────────────────────────────────────────────────────────

    # Задачи пайплайна v2: split / atom_index / cluster

    @_with_distillation_policy
    def _do_split(self, dir_path, fname, wd_id=None):
        """跑 TaskAgent 拆 AtomTask。返回 (fname, num_atoms_added, last_offset, last_atom_id, err)。

        v2.3: TaskAgent 走 agentic 工具调用（submit_atom/readfile/grep），用
        和 cluster/edit 同一个 agno 工厂。``updated`` 状态的续写轨迹和首次
        ``discovered`` 走同一条路径——TaskAgent 内部用 last_offset 续接点只拆
        新增内容。
        """
        import time
        from xskill.agents.task_agent import TaskAgent, TrajectoryNotFit
        md_path = dir_path / fname
        validation = validate_trajectory_source(md_path)
        if not validation.valid:
            logger.info("⊘ split 跳过 %s（%s）", fname, validation.reason or "invalid")
            return (
                fname, 0, 0, None,
                validation.reason or "invalid_trajectory",
            )
        traj_id = md_path.stem
        store = self._store_for(dir_path)
        # До обработки: логируем «начали разбивать» (с числом строк) — это настоящая граница работы: видно, что она бежит,
        # какую траекторию и какого объёма, а не только тупо листать 0-total на стадии cluster.
        try:
            n_lines = sum(1 for _ in md_path.open(encoding="utf-8", errors="ignore"))
        except OSError:
            n_lines = -1
        logger.info("⟳ split 开始 %s（%d 行）", fname, n_lines)
        t0 = time.monotonic()
        current_interests = list(self.interests)
        current_interest_fingerprint = self.interest_fingerprint
        from xskill.agents import agent_tools
        tool_context = agent_tools.create_agent_tool_context(
            distillation_policy=self.distillation_policy,
            distillation_store=self.distillation_store,
            installation_ledger=self.installation_ledger,
            skill_dir=self.skill_dir,
            data_dir=self.skill_dir,
            config=self.config,
            atom_skill_dir=self.skill_dir,
            atom_store=store,
            default_traj_root=dir_path,
            spill_root=self.spill_root,
            usage_ledger=self.usage_ledger,
            registry_db_path=self.db_path,
        )
        usage_scope = {}
        if wd_id is not None and self._task_graph_service.enabled:
            try:
                from xskill.tasks.projection import live_source_row
                source_row = live_source_row(
                    int(wd_id), fname, db_path=self.db_path,
                )
                if source_row is not None:
                    watch_dir, trajectory = source_row
                    scope = self._task_graph_service.resolver.resolve(
                        watch_dir=watch_dir, trajectory=trajectory,
                    )
                    usage_scope = {
                        "tenant_id": scope.tenant_id,
                        "task_scope_id": scope.task_scope_id,
                        "source_scope_id": scope.source_scope_id,
                        "traj_id": traj_id,
                        "allocation_mode": "direct",
                    }
            except Exception:  # pylint: disable=broad-exception-caught
                logger.debug("split usage scope unavailable", exc_info=True)
        from xskill.usage import use_processing_scope
        try:
            scope_context = (
                use_processing_scope(**usage_scope)
                if usage_scope else contextlib.nullcontext()
            )
            with scope_context:
                with use_step("atom_split"):
                    with agent_tools.use_agent_tool_context(tool_context):
                        atoms = TaskAgent(
                            agno_agent_factory=self._factory("split"),
                            store=store,
                            traj_root=dir_path,
                            skill_dir=self.skill_dir,
                            interests=current_interests,
                            logs_dir=self.logs_dir,
                        ).run(traj_id=traj_id, traj_path=md_path)
        except TrajectoryNotFit as not_fit_error:
            logger.info(
                "⊘ split not_fit %s（interest_fingerprint=%s）: %s",
                fname,
                current_interest_fingerprint[:12],
                not_fit_error.reason,
            )
            return (
                fname,
                0,
                store.last_offset(traj_id),
                store.last_atom_id(traj_id),
                {
                    "process_action": ProcessAction.NOT_FIT.value,
                    "reason": not_fit_error.reason,
                    "interest_fingerprint": current_interest_fingerprint,
                },
            )
        last_off = store.last_offset(traj_id)
        last_id = store.last_atom_id(traj_id)
        # После обработки: логируем «разбили» (с числом атомов + длительностью); даже 0 — явно указываем «нечего разбивать: нет User-раундов».
        dt = time.monotonic() - t0
        if atoms:
            logger.info("✓ split 完成 %s → %d atoms（%.1fs）", fname, len(atoms), dt)
        else:
            logger.info("✓ split 完成 %s → 0 atoms（无可拆 User 回合,%.1fs）", fname, dt)
        return (fname, len(atoms), last_off, last_id, None)

    def _do_atom_index(self, dir_path, wd_id, filenames):
        """整批重建 AtomTask 向量索引。返回 (wd_id, filenames)。"""
        store = self._store_for(dir_path)
        store.rebuild_vector_index(self.embed_client)
        return (wd_id, filenames)

    def _reconcile_indexed_atoms(self, dir_path, wd_id, consumed_index, **kw):
        """Read each indexed trajectory once, then release its full Atom view.

        过滤靠 atom 的耐久 ``clustered`` 标记——已消费 atom（含上一批刚写入的、
        以及进程被 kill 前已消费的）一律跳过。这从机制上同时实现了**去重**与
        **断点续传**：文件系统即队列（atom json = 待消费池，atom.clustered =
        已消费标记），不需要额外的 DB 表或游标。用 atom 上的耐久标记而非
        ``.candidates.yml`` 成员判定——后者会被 SkillEdit 晋升清空，会让已消费
        atom 看起来又"未消费"而被重复送 LLM。

        ``claimed_atoms`` covers both pending and running batches, so repeated
        scans never enqueue the same atom twice.  Collection, completion, and
        scoring share one stable tuple for the current trajectory; the helper
        returns before the next trajectory is loaded, bounding retained full
        Atom content to one trajectory instead of the entire indexed backlog.
        """
        store = self._store_for(dir_path)
        if self.restricted_distillation:
            from xskill.pipeline.registry import pooled_connection
            cursor = self._distillation_cursors.get(wd_id, 0)
            with pooled_connection(self.db_path) as connection:
                rows = connection.execute(
                    "SELECT id,filename FROM trajectories WHERE watch_dir_id=? "
                    "AND id>? AND status IN ('indexed','done') ORDER BY id LIMIT 128",
                    (wd_id, cursor),
                ).fetchall()
            self._distillation_cursors[wd_id] = int(rows[-1][0]) if rows else 0
            for _row_id, fname in rows:
                self._reconcile_indexed_traj(
                    store, dir_path, wd_id, fname, consumed_index, **kw,
                )
            return
        for fname in get_trajs_by_status(wd_id, "indexed", **kw):
            self._reconcile_indexed_traj(
                store, dir_path, wd_id, fname, consumed_index, **kw,
            )

    def _reconcile_indexed_traj(
        self, store, dir_path, wd_id, fname, consumed_index, **kw,
    ):
        """Reconcile one trajectory against a single durable Atom snapshot."""
        traj_id = (dir_path / fname).stem
        atoms = tuple(store.list_by_traj(traj_id))
        if self.restricted_distillation:
            from xskill.pipeline.distillation import source_key_for
            source = source_key_for(dir_path)
            for atom in atoms:
                runs = self.distillation_store
                if runs.processed(atom, source_key=source):
                    continue
                record = runs.atom_record(atom, source_key=source)
                if record and record["state"] in {"error", "failed"} and record["retry_count"] >= self.max_retries:
                    continue
                if atom.atom_id not in self.claimed_atoms:
                    self.claimed_atoms.add(atom.atom_id)
                    self._round_new_atoms.append(atom.atom_id)
            # Real usage feedback is independent of this run's learning ledger.
            # The scorer itself filters the fixed target before any side effect.
            self._score_atoms_for_traj(wd_id, fname, atoms=atoms, **kw)
            return
        all_consumed = True
        for atom in atoms:
            if self._atom_consumed(atom, consumed_index):
                continue  # уже потреблено → пропускаем (дедупликация + продолжение с точки обрыва)
            all_consumed = False
            if atom.atom_id in self.claimed_atoms:
                continue
            self.claimed_atoms.add(atom.atom_id)
            self._round_new_atoms.append(atom.atom_id)

        if not all_consumed:
            return
        update_traj_status(
            wd_id, fname, "done", process_action="clustered", **kw,
        )
        # Все атомы этой траектории уже на диске — ux_score использует тот же срез, чтобы не читать JSON повторно.
        if self.server_mode:
            self._score_atoms_for_traj_server(
                wd_id, fname, atoms=atoms, **kw,
            )
        else:
            self._score_atoms_for_traj(wd_id, fname, atoms=atoms, **kw)

    def _submit_cluster_batches(self) -> None:
        """Fill the cluster pool without ever waiting in the watcher thread."""
        if not self.pending_atoms:
            return
        cj_cfg = self.config.get("cluster_jobs") or {}
        if (self.server_mode and bool(cj_cfg.get("enabled"))
                and not self.restricted_distillation):
            self._submit_cluster_jobs(cj_cfg)
            return
        if self._pools["cluster"].available_capacity <= 0:
            return
        self._reconcile_cluster_catalog_if_due()
        while self.pending_atoms:
            batch_size = min(self.cluster_batch_size, len(self.pending_atoms))
            atom_ids = list(self.pending_atoms)[:batch_size]
            future = self._pools["cluster"].submit(
                self._do_cluster_batch,
                atom_ids,
                task={"kind": "atom_batch", "atom_ids": list(atom_ids)},
            )
            if future is None:
                return
            for _ in atom_ids:
                self.pending_atoms.popleft()
            self._futures[future] = {
                "stage": "cluster",
                "atom_ids": atom_ids,
            }
            self.cluster_futures.add(future)

    def _submit_cluster_jobs(self, cj_cfg: dict) -> None:
        """cluster-jobs v1: вместо серверного TCA создать задачи клиентам.

        Батч атомов → ``cluster_jobs.ensure_job_for_batch`` (батч + снапшот
        каталога). Клиент выполняет LLM-классификацию своим ключом, сервер
        валидирует решения и применяет их. При ошибке создания задачи атомы
        остаются в pending до следующего скана.
        """
        from xskill.team.server import cluster_jobs as CJ
        self._reconcile_cluster_catalog_if_due()
        try:
            watch_dirs = list_watch_dirs(**self._db_kw())
        except Exception:  # pylint: disable=broad-exception-caught
            logger.warning("cluster_jobs: list_watch_dirs failed", exc_info=True)
            watch_dirs = []
        batch_size = max(1, int(cj_cfg.get("batch_size") or self.cluster_batch_size))
        while self.pending_atoms:
            n = min(batch_size, len(self.pending_atoms))
            atom_ids = [self.pending_atoms[i] for i in range(n)]
            try:
                action = CJ.ensure_job_for_batch(
                    atom_ids, skill_dir=self.skill_dir,
                    watch_dirs=watch_dirs, config=self.config)
            except Exception:  # pylint: disable=broad-exception-caught
                logger.exception(
                    "cluster_jobs: ensure failed for %d atom(s)", n)
                break
            if action not in ("created", "active", "none"):
                break
            for _ in atom_ids:
                self.pending_atoms.popleft()
            if action == "created":
                logger.info("cluster_jobs: создана задача на %d атом(ов)", n)

    def _reconcile_cluster_catalog_if_due(self) -> None:
        """低频修复磁盘→catalog 投影漂移；正常 batch 只读 generation 快照。"""
        if self.db_path is None or self.skill_dir is None:
            return
        now = time.monotonic()
        due = (
            self._last_cluster_catalog_reconcile is None
            or self.full_reconcile_interval == 0
            or now - self._last_cluster_catalog_reconcile
            >= self.full_reconcile_interval
        )
        if not due:
            return
        try:
            from xskill.skill.catalog_store import reconcile_native_skills_catalog

            stats = reconcile_native_skills_catalog(
                self.skill_dir,
                db_path=self.db_path,
            )
            if stats["changed"]:
                logger.info("cluster catalog reconciled: %s", stats)
        except Exception:  # pylint: disable=broad-exception-caught
            logger.warning("cluster catalog reconciliation failed", exc_info=True)
        finally:
            # Avoid hammering a broken filesystem/DB on every fast watcher poll.
            self._last_cluster_catalog_reconcile = now

    def _atom_consumed(self, atom, consumed_index) -> bool:
        """atom 是否已被 cluster 消费。耐久标记 ``clustered`` 为主（O(1)，扛得住
        SkillEdit 晋升清空 .candidates.yml 与进程重启）；未打标记的（旧 daemon 落
        的 / 外部预置的）回退查本轮 ``consumed_index``（惰性索引）——任何 skill buffer
        里出现过即视为消费过。常态走快路径不碰索引；回退时索引惰性建一次、本轮复用
        （稳态全 clustered → 索引根本不构建，1 万 skill 下零扫盘）。"""
        if atom.clustered:
            return True
        return consumed_index.contains(atom.atom_id)

    @_with_distillation_policy
    def _do_cluster_batch(self, atom_ids):
        """对一批（可能跨多条轨迹）atom 调**一个** ClusterAgent，只跑 cluster。

        把"逐 atom 一次 LLM 往返"压成"一批一次往返"。edit 触发独立由
        ``_check_pending_skill_edits`` 每轮 scan 完成，不依赖本批成功。整批
        抛异常（如 LLM 余额耗尽）由 ``_harvest`` 记日志后忽略：atom 留在未
        落地池，下一轮 scan 重新进池——已落地的会被 ``_collect_cluster_batch``
        去重跳过，不重复烧 token。

        返回 ``[result_dict, ...]``（顺序同 atom_ids）。
        """
        from xskill.pipeline.atom import MultiAtomTaskStore

        stores = [
            self._store_for(Path(wd["path"]))
            for wd in list_watch_dirs(**self._db_kw())
            if wd.get("auto_index") and Path(wd["path"]).is_dir()
        ]
        if not stores:
            raise RuntimeError("cluster batch has no active AtomTaskStore")
        store = stores[0] if len(stores) == 1 else MultiAtomTaskStore(stores)
        factory = self._factory("cluster")
        return process_atom_batch(
            atom_ids=atom_ids,
            config=self.config,
            skill_dir=self.skill_dir,
            store=store,
            embed_client=self.embed_client,
            agno_agent_factory=factory,
            db_path=self.db_path,
            usage_ledger=self.usage_ledger,
            logs_dir=self.logs_dir,
            spill_root=self.spill_root,
            cluster_write_queue=self.cluster_write_queue,
            distillation_store=self.distillation_store,
            distillation_policy=self.distillation_policy,
        )

    # ───────────────────────────────────────────────────────────
    # Callback сбора
    # ───────────────────────────────────────────────────────────

    def _on_split_done(self, wd_id, fname, result, **kw):
        from xskill.pipeline.registry import update_traj_offset
        _fname, n_atoms, last_off, last_id, err = result
        if err is not None:
            if (
                isinstance(err, dict)
                and err.get("process_action") == ProcessAction.NOT_FIT.value
            ):
                mark_not_fit(
                    wd_id,
                    fname,
                    str(err.get("reason") or "not fit"),
                    str(err.get("interest_fingerprint") or self.interest_fingerprint),
                    **kw,
                )
                return
            update_traj_status(
                wd_id,
                fname,
                TrajectoryStatus.FILTERED.value,
                error_msg=str(err),
                **kw,
            )
            return
        update_traj_status(wd_id, fname, TrajectoryStatus.SPLIT_DONE.value, **kw)
        # tasks_extracted берётся в полном объёме: TaskAgent для дописанной траектории возвращает только число атомов
        # **новых** за продолжающий split; прямая запись в базу затрёт накопленное значение приращением (аудит P0-3).
        # Полный объём = текущее суммарное число файлов атомов этой траектории.
        matched = [w for w in list_watch_dirs(**kw) if w["id"] == wd_id]
        if not matched:
            raise RuntimeError(
                f"watch_dir id={wd_id} vanished during split of {fname}")
        stem = fname[:-3] if fname.endswith(".md") else fname
        total_atoms = len(
            self._store_for(Path(matched[0]["path"])).list_by_traj(stem))
        update_traj_offset(
            wd_id, fname,
            last_offset=last_off, last_atom_id=last_id,
            tasks_extracted=total_atoms, **kw,
        )
        self._stats["atoms_extracted"] += n_atoms
        if wd_id is not None:
            try:
                self._task_graph_service.mark_dirty(
                    wd_id, fname, reason="atom_split",
                )
            except Exception:  # pylint: disable=broad-exception-caught
                logger.warning(
                    "Task Graph dirty mark failed after split %s", fname,
                    exc_info=True,
                )
        if n_atoms:
            try:
                from xskill.recommend.profile_dirty import (
                    mark_profile_dirty_for_store,
                )
                mark_profile_dirty_for_store(
                    matched[0]["path"],
                    reason="atom_split",
                    db_path=kw.get("db_path"),
                )
            except Exception:  # pylint: disable=broad-exception-caught
                logger.debug("profile dirty mark failed after split", exc_info=True)

    def _on_embed_done(self, wd_id, _filename, result, **kw):
        _wd_id, filenames = result
        for f in filenames:
            update_traj_status(wd_id, f, "indexed", **kw)
            mark_indexed(wd_id, f, **kw)
            self._stats["indexed"] += 1

    def _on_cluster_batch_done(self, results):
        """cluster batch 收割：只记日志（落地审计 + silent-drop 告警），不改
        轨迹状态。

        轨迹 done 与具体 batch 解耦——一个 batch 跨多条轨迹，done 由
        ``_reconcile_indexed_atoms`` 按"该轨迹 atom 是否全落地"独立判定。
        """
        n_total = len(results)
        in_skills = [r for r in results if _result_skill_assignments(r)]
        dropped = [
            r for r in results
            if (
                r.get("action") == "clustered"
                and not _result_skill_assignments(r)
            )
        ]

        _emit = logger.info if n_total > 0 else logger.debug
        _emit(
            "cluster batch → %d total, %d in skills, %d dropped",
            n_total, len(in_skills), len(dropped),
        )
        # По одной строке info на каждую связь atom→skill (per-association аудит-цепочка).
        for r in in_skills:
            for assignment in _result_skill_assignments(r):
                logger.info(
                    "  %s → %s @ ws=%s",
                    r.get("atom_id"),
                    assignment.get("skill_name"),
                    assignment.get("weightscore"),
                )
        # Dropped атомы идут через WARNING, чтобы их можно было найти grep'ом. После правки нового prompt'а появления быть не должно,
        # но оставлено как defensive — если cluster agent действительно нарушит
        # жёсткое ограничение «любой скор обязан add» — это должно быть немедленно замечено.
        if dropped:
            logger.warning(
                "%d atom(s) DROPPED (silent in cluster agent): %s",
                len(dropped), [r.get("atom_id") for r in dropped],
            )
        self._stats["atoms_clustered"] += len(in_skills)

    # ───────────────────────────────────────────────────────────
    # ux_score
    # ───────────────────────────────────────────────────────────

    def _notify_skill_edit_ux_change(self, skill_path: Path, **kw) -> None:
        """自有 skill 新增 UX 分数后立即重新检查 SkillEdit 门控。

        SkillHub 目录不属于本 watcher 的 SkillEdit 状态机，不能写入自有
        ``skill_edit_dirty`` root。通知失败只影响触发时效；低频盘→库对账仍会
        从事实源修复。
        """
        if self.skill_dir is None or Path(skill_path).parent != self.skill_dir:
            return
        registry_db_path = kw.get("db_path") or self.db_path
        if registry_db_path is None:
            return
        try:
            from xskill.pipeline.registry import mark_skill_edit_dirty

            mark_skill_edit_dirty(
                skill_path,
                reason="ux_score",
                db_path=registry_db_path,
            )
        except Exception:
            logger.exception(
                "skill_edit dirty UX notification failed: %s",
                Path(skill_path).name,
            )

    @_with_distillation_policy
    def _score_atoms_for_traj(self, wd_id, fname, atoms=None, **kw):
        """对一条已跑完 cluster 的 traj 扫所有 atom 打 ux_score。

        前置：
        - traj.md 顶部含 ``<!-- xskill:skill=X side=Y sha=Z -->`` header
        - 该 traj 已拆出 atom

        每个 atom 直接使用 TaskAgent 拆分时生成的 ``ux_score``，再调
        ``AtomCanary.append``。同一 atom
        在同 (skill, side) 上幂等：``AtomCanary.append`` 自带去重。
        所有 atom 处理完调一次 ``check_and_decide`` 让 staging 该升的升 /
        该弃的弃。

        skill 定位走两步查找：先自有 ``skill_dir/<name>``（有 git / 灰度），
        未命中再查三方 ``skillhub_dir/<name>``（无 git → side 恒 ``main``、
        sha = ``SKILL.md`` 内容哈希前 16 位）。两处都无 → 该 skill 未装/未索引，
        跳过（不报错）。
        """
        if self.skill_dir is None:
            return
        from xskill.canary import AtomCanary
        # Находим dir_path этого wd
        for wd in list_watch_dirs(**kw):
            if wd["id"] == wd_id:
                dir_path = Path(wd["path"])
                break
        else:
            return
        md_path = dir_path / fname
        if not md_path.is_file():
            return
        md_text = md_path.read_text(encoding="utf-8")
        header = parse_traj_header(md_text)
        if not header or not header.get("skill") or not header.get("side"):
            return
        skill_name = header["skill"]
        if self.restricted_distillation and skill_name != self.distillation_policy.target_skill:
            return
        traj_id = md_path.stem
        if atoms is None:
            atoms = self._store_for(dir_path).list_by_traj(traj_id)
        if not atoms:
            return
        skill_sub, side, commit_sha = self._resolve_skill_for_scoring(
            skill_name, header)
        if skill_sub is None:
            return
        ac = AtomCanary(skill_dir=skill_sub)
        new_scores: list[float] = []
        for atom in atoms:
            try:
                if atom.ux_score is None:
                    continue
                if ac.append(
                    atom_id=atom.atom_id, skill_name=skill_name,
                    side=side, commit_sha=commit_sha,
                    score=atom.ux_score,
                    reasons=["TaskAgent split ux_score"],
                    user_model=atom.source_model,
                ):
                    new_scores.append(float(atom.ux_score))
                self._stats["scores"] += 1
            except Exception:
                logger.exception("score_atom failed: %s/%s",
                                 fname, atom.atom_id)
        # Определение вердикта
        # check_and_decide больше не привязан к цепочке скоринга — перенесён в периодический
        # опрос watcher'а _check_canary_decisions() как независимый polling, чтобы canary-система была автономна и не зависела
        # от триггеров traj. Здесь только запись скоров на диск.
        if new_scores:
            self._notify_skill_edit_ux_change(skill_sub, **kw)
        mark_skill_used(wd_id, fname, skill_name, side, **kw)
        if new_scores:
            self._emit_feedback_event(
                wd_id, fname, skill_name=skill_name, traj_id=traj_id,
                scores=new_scores, side=side, sha=commit_sha, **kw)

    def _resolve_skill_for_scoring(
        self, skill_name: str, header: dict,
    ) -> tuple[Path | None, str, str]:
        """两步定位打分目标 skill：先 ``skill_dir``（自有），后 ``skillhub_dir``（三方）。

        返回 ``(skill_sub, side, commit_sha)``；两处都无 → ``(None, "", "")``，
        调用方据此跳过（该 skill 未装/未索引，非错误）。

        - 自有 skill：side/sha 取自 traj header（client 在推荐时写入）。
        - 三方 skill：无 git/staging → side 恒 ``"main"``、sha = ``SKILL.md``
          内容 sha256 前 16 位（``SkillHub.content_sha``）。
        """
        own = self.skill_dir / skill_name
        if own.is_dir():
            return own, header["side"], header.get("sha", "")
        from xskill.recommend.skillhub import SkillHub
        hub = SkillHub.from_config(self.config, self.embed_client)
        hub_sub = hub.skill_path(skill_name)
        if hub_sub is None:
            return None, "", ""
        return hub_sub, "main", hub.content_sha(skill_name) or ""

    def _score_atoms_for_traj_server(self, wd_id, fname, atoms=None, **kw):
        """CS 模式打分：遍历每个 atom 的 used_skills，对每个用到的 team skill
        用 pick_side(client_id, ...) 现算 side，逐个 score + AtomCanary.append。

        与单机 _score_atoms_for_traj 的差异：
        - 不读 traj header（一条上传轨迹可能用多个 team skill）
        - client_id 从 watch_dir 的 label 取（upload 端点注册时 label=client_id）
        - side 由 pick_side 现算，不是 header 里写死的

        skill 定位同样走两步查找：先自有 ``skill_dir/<name>``（有 git → 走灰度
        路由），未命中再查三方 ``skillhub_dir/<name>``（无 git → side 恒 ``main``、
        sha = 内容哈希）。两处都无 → 跳过该 skill（不报错）。
        """
        if self.skill_dir is None:
            return
        from xskill.canary import AtomCanary
        from xskill.canary import CanaryConfig, eligible_models
        from xskill.pipeline.registry import model_share
        from xskill.recommend.skillhub import SkillHub

        # Находим dir_path + client_id (label) этого wd
        client_id = None
        dir_path = None
        for wd in list_watch_dirs(**kw):
            if wd["id"] == wd_id:
                dir_path = Path(wd["path"])
                client_id = wd.get("label") or ""
                break
        if dir_path is None or not client_id:
            return
        md_path = dir_path / fname
        if not md_path.is_file():
            return
        traj_id = md_path.stem
        if atoms is None:
            atoms = self._store_for(dir_path).list_by_traj(traj_id)
        if not atoms:
            return
        canary_cfg = CanaryConfig.from_dict(self.config.get("canary", {}))
        # Роутинг бакетирования по моделям: в staging могут попасть только топ-N моделей, unknown/вне топ-N — всегда main.
        eligible = eligible_models(model_share(**kw), canary_cfg.scope_top_n) or None
        hub = SkillHub.from_config(self.config, self.embed_client)
        used_any = False
        # Fanout событий агрегируется по (traj, skill) (D7: несколько атомов одной траектории, попавших в один навык, дают одну отправку)
        new_by_skill: dict[str, dict] = {}
        for atom in atoms:
            for skill_name in (atom.used_skills or []):
                skill_sub, side, sha = self._resolve_server_skill(
                    skill_name, hub=hub, client_id=client_id,
                    source_model=atom.source_model,
                    canary_cfg=canary_cfg, eligible=eligible,
                    user_key=client_id, db_path=kw.get("db_path"),
                )
                if skill_sub is None:
                    continue
                try:
                    if atom.ux_score is None:
                        continue
                    if AtomCanary(skill_dir=skill_sub).append(
                        atom_id=atom.atom_id, skill_name=skill_name,
                        side=side, commit_sha=sha,
                        score=atom.ux_score,
                        reasons=["TaskAgent split ux_score"],
                        user_model=atom.source_model,
                    ):
                        entry = new_by_skill.setdefault(
                            skill_name,
                            {
                                "scores": [],
                                "side": side,
                                "sha": sha,
                                "skill_path": skill_sub,
                            },
                        )
                        entry["scores"].append(float(atom.ux_score))
                    self._stats["scores"] += 1
                    used_any = True
                except Exception:
                    logger.exception("CS score_atom failed: %s/%s/%s",
                                     fname, atom.atom_id, skill_name)
        for skill_name, entry in new_by_skill.items():
            self._notify_skill_edit_ux_change(entry["skill_path"], **kw)
            self._emit_feedback_event(
                wd_id, fname, skill_name=skill_name, traj_id=traj_id,
                scores=entry["scores"], side=entry["side"],
                sha=entry["sha"], **kw)
        if used_any:
            logger.info("CS attribution done: %s (client=%s)", fname, client_id)

    def _resolve_server_skill(
        self, skill_name: str, *, hub, client_id: str,
        source_model: str, canary_cfg, eligible,
        user_key: str = "",
        db_path=None,
    ) -> tuple[Path | None, str, str]:
        """CS 模式两步定位打分目标 skill：先 ``skill_dir``（自有，走灰度路由），
        后 ``skillhub_dir``（三方，side 恒 ``main``）。

        返回 ``(skill_sub, side, sha)``；两处都无 → ``(None, "", "")``。
        - 自有 skill：有 staging → ``pick_side_scoped`` 现算 side + 对应 sha；
          无 staging → ``main`` + main_sha。
        - 三方 skill：无 git/staging → ``main`` + ``SkillHub.content_sha``。
        """
        from xskill.canary import (
            auto_canary_side, has_staging, main_sha, pick_side_scoped,
            staging_sha,
        )
        from xskill.pipeline.registry import is_auto_canary_user
        own = self.skill_dir / skill_name
        if (own / ".git").is_dir():
            if has_staging(own):
                side = pick_side_scoped(
                    client_id, skill_name, canary_cfg.probability,
                    user_model=source_model, eligible=eligible)
                model_ok = eligible is None or source_model in eligible
                if model_ok and is_auto_canary_user(
                        user_key, skill_name, db_path=db_path):
                    m_sha = main_sha(own) or ""
                    s_sha = staging_sha(own) or ""
                    side = auto_canary_side(
                        own,
                        main_sha=m_sha,
                        staging_sha=s_sha,
                        need=max(int(canary_cfg.min_samples), 1),
                        fallback=side,
                    )
                sha = staging_sha(own) if side == "staging" else main_sha(own)
            else:
                side = "main"
                sha = main_sha(own)
            return own, side, sha or ""
        hub_sub = hub.skill_path(skill_name)
        if hub_sub is None:
            return None, "", ""
        return hub_sub, "main", hub.content_sha(skill_name) or ""

    @staticmethod
    def _emit_feedback_event(wd_id, fname, *, skill_name, traj_id, scores,
                             side, sha, **kw):
        """打分落盘后发 feedback 事件(P3-3.1,D7)。

        旁路 telemetry:发送失败绝不阻断打分主链路（与
        ``record_canary_decision`` 同款约定）。actor = 该 traj 的
        ``user_key``(D5)——EventStore 会把 actor 从通知对象里排除
        （本人触发本人贡献的 skill 不通知）。
        """
        try:
            from xskill.events import EventStore
            from xskill.pipeline.registry import pooled_connection
            with pooled_connection(kw.get("db_path")) as conn:
                row = conn.execute(
                    "SELECT user_key FROM trajectories"
                    " WHERE watch_dir_id=? AND filename=?",
                    (wd_id, fname)).fetchone()
            EventStore(kw.get("db_path")).emit_feedback(
                actor=(row["user_key"] or "") if row else "",
                skill=skill_name, traj_id=traj_id,
                score_avg=sum(scores) / len(scores), n_atoms=len(scores),
                side=side, sha=sha)
        except Exception:  # pylint: disable=broad-exception-caught
            logger.debug("feedback event emit skipped", exc_info=True)


# ═══════════════════════════════════════════════════════════════════
# Главный вход пайплайна AtomTask (бывший process.py)
# ═══════════════════════════════════════════════════════════════════
# В пайплайне v2 (AtomTask) «cluster → триггер SkillEdit» для одного атома — единственная атомарная
# операция; концепции «скормить LLM всю траекторию целиком» нет. DirectoryWatcher из api/sse.py / runner
# оба вызывают эту функцию, передавая atom_id уже завершённых split + indexed.

_process_logger = logging.getLogger("xskill.process")


def _result_skill_assignments(result: dict) -> list[dict]:
    """Return the multi-skill view, with legacy result compatibility."""
    assignments = result.get("skill_assignments")
    if assignments:
        return list(assignments)
    skill_name = result.get("skill_name")
    if not skill_name:
        return []
    return [{
        "skill_name": skill_name,
        "weightscore": result.get("weightscore"),
    }]


def _recorded_skill_assignments(recorder, atom_id: str) -> list[dict]:
    if recorder is None:
        return []
    return [
        {"skill_name": skill_name, "weightscore": weightscore}
        for skill_name, weightscore in recorder.get_all(atom_id)
    ]


def process_atom_task(*, atom_id: str, config: dict, skill_dir: Path,
                      store, embed_client, agno_agent_factory,
                      db_path: Path | None = None,
                      usage_ledger=None,
                      logs_dir: Path | None = None,
                      spill_root: Path | None = None,
                      cluster_write_queue=None,
                      distillation_store=None, distillation_policy=None) -> dict:
    """Run one atom with an isolated AgentToolContext."""
    if distillation_store is not None:
        return process_atom_batch(
            atom_ids=[atom_id], config=config, skill_dir=skill_dir, store=store,
            embed_client=embed_client, agno_agent_factory=agno_agent_factory,
            db_path=db_path, usage_ledger=usage_ledger, logs_dir=logs_dir,
            spill_root=spill_root, cluster_write_queue=cluster_write_queue,
            distillation_store=distillation_store,
            distillation_policy=distillation_policy,
        )[0]
    from xskill.agents import agent_tools

    from xskill.pipeline.worker_runtime import ClusterResultRecorder
    recorder = ClusterResultRecorder()
    tool_context = agent_tools.create_agent_tool_context(
        skill_dir=skill_dir,
        data_dir=skill_dir,
        config=config,
        atom_skill_dir=skill_dir,
        atom_store=store,
        default_traj_root=store.root,
        spill_root=spill_root,
        usage_ledger=usage_ledger,
        cluster_write_queue=cluster_write_queue,
        cluster_result_recorder=recorder,
        registry_db_path=db_path,
    )
    with agent_tools.use_agent_tool_context(tool_context):
        return _process_atom_task_bound(
            atom_id=atom_id,
            config=config,
            skill_dir=skill_dir,
            store=store,
            embed_client=embed_client,
            agno_agent_factory=agno_agent_factory,
            db_path=db_path,
            logs_dir=logs_dir,
            cluster_result_recorder=recorder,
        )


def _process_atom_task_bound(*, atom_id: str, config: dict,
                             skill_dir: Path, store, embed_client,
                             agno_agent_factory,
                             db_path: Path | None = None,
                             logs_dir: Path | None = None,
                             cluster_result_recorder=None) -> dict:
    """处理一个 AtomTask：只跑 cluster，**不跑 edit**。

    edit 触发由 watcher 每轮独立扫描所有 skill 目录完成（见
    ``DirectoryWatcher._check_pending_skill_edits``）。把 edit 从 cluster
    解耦后，即便某次 cluster 抛异常，buffer 已满阈值的 skill 仍能在后续
    watcher 轮次中被检出 + 触发——不会因为某个 atom cluster 失败错失整批
    candidates 的 promote 机会。

    Args:
        atom_id: AtomTask 主键
        config: xskill 配置（含 llm 段）
        skill_dir: skill 根目录（其下每个子目录是一个 skill 仓库）
        store: AtomTaskStore（持有所有 atom + 索引）
        embed_client: 向量客户端（重建 atom 向量索引用）
        agno_agent_factory: callable(*, instructions, tools) -> agno-like Agent。
                            生产环境用 ``agno_factory.make_default_factory(config)``；
                            单测注入 stub。

    Returns:
        dict 含 keys: action / atom_id / cluster_log
    """
    from xskill.agents.task_cluster_agent import TaskClusterAgent
    from xskill.agents import agent_tools

    del embed_client  # kept for API compatibility; cluster tools no longer use it

    atom = store.load(atom_id)

    cluster = TaskClusterAgent(
        skill_dir=skill_dir, store=store,
        agno_agent_factory=agno_agent_factory,
        llm_cfg=_agent_context_llm_config(
            config, "cluster", inherit_skill=False,
        ),
        logs_dir=logs_dir,
        db_path=db_path,
        tools=[
            agent_tools.atom_task_read, agent_tools.read_traj,
            agent_tools.skill_read, agent_tools.read_skill_tasks,
            agent_tools.new_skill_folder, agent_tools.add_task_to_skill,
            agent_tools.move_task_to,
            agent_tools.score_task,
        ],
    )
    cluster_error = None
    cluster_content = ""
    try:
        with use_step("atom_cluster"):
            cluster_content = cluster.process(atom)
    except BaseException as error:  # preserve successful tool writes before failure
        cluster_error = (error, error.__traceback__)

    skill_assignments = _recorded_skill_assignments(
        cluster_result_recorder,
        atom_id,
    )
    latest_assignment = skill_assignments[-1] if skill_assignments else None
    skill_name = (
        latest_assignment["skill_name"] if latest_assignment else None
    )
    weightscore = (
        latest_assignment["weightscore"] if latest_assignment else None
    )

    # По записи сразу ставим персистентную метку потребления (как в пакетном варианте process_atom_batch), чтобы
    # дедупликация/определение done у watcher'а не зависели от .candidates.yml, который промоушен SkillEdit очищает.
    if skill_assignments:
        latest_atom = store.load(atom_id)
        if not latest_atom.clustered:
            latest_atom.clustered = True
            store.save(latest_atom)

    # Инструментация: атом реально лёг в навык = одна adoption (best-effort, сбой не блокирует).
    # После cluster (вызов большой модели, секунды) эта запись в базу (миллисекунды) пренебрежима — на том же
    # уровне затрат, что и record_usage; на проде влияния нет.
    for assignment in skill_assignments:
        try:
            from xskill.pipeline.registry import record_atom_adoption
            record_atom_adoption(
                atom_id=atom_id,
                skill=assignment["skill_name"],
                weightscore=assignment["weightscore"],
                was_new=True,
                db_path=db_path,
            )
        except Exception:  # pylint: disable=broad-exception-caught
            logger.debug("atom adoption telemetry skipped", exc_info=True)

    if cluster_error is not None:
        error, traceback = cluster_error
        raise error.with_traceback(traceback)

    return {
        "action": "clustered",
        "atom_id": atom_id,
        "skill_name": skill_name,
        "weightscore": weightscore,
        "skill_assignments": skill_assignments,
        "cluster_log": (cluster_content or "")[:500],
    }


def process_atom_batch(*, atom_ids: list[str], config: dict, skill_dir: Path,
                       store, embed_client, agno_agent_factory,
                       db_path: Path | None = None,
                       usage_ledger=None,
                       logs_dir: Path | None = None,
                       spill_root: Path | None = None,
                       cluster_write_queue=None,
                       distillation_store=None, distillation_policy=None) -> list[dict]:
    """Run one atom batch with an isolated AgentToolContext."""
    if distillation_store is not None:
        return _process_restricted_atom_batch(
            atom_ids=atom_ids, config=config, skill_dir=skill_dir, store=store,
            agno_agent_factory=agno_agent_factory, db_path=db_path,
            usage_ledger=usage_ledger, logs_dir=logs_dir, spill_root=spill_root,
            cluster_write_queue=cluster_write_queue,
            runs=distillation_store, policy=distillation_policy or distillation_store.policy(),
        )
    from xskill.agents import agent_tools

    from xskill.pipeline.worker_runtime import ClusterResultRecorder
    recorder = ClusterResultRecorder()
    tool_context = agent_tools.create_agent_tool_context(
        skill_dir=skill_dir,
        data_dir=skill_dir,
        config=config,
        atom_skill_dir=skill_dir,
        atom_store=store,
        default_traj_root=store.root,
        spill_root=spill_root,
        usage_ledger=usage_ledger,
        cluster_write_queue=cluster_write_queue,
        cluster_result_recorder=recorder,
        registry_db_path=db_path,
    )
    with agent_tools.use_agent_tool_context(tool_context):
        return _process_atom_batch_bound(
            atom_ids=atom_ids,
            config=config,
            skill_dir=skill_dir,
            store=store,
            embed_client=embed_client,
            agno_agent_factory=agno_agent_factory,
            db_path=db_path,
            logs_dir=logs_dir,
            cluster_result_recorder=recorder,
        )


def _process_restricted_atom_batch(*, atom_ids, config, skill_dir, store,
                                   agno_agent_factory, db_path, usage_ledger,
                                   logs_dir, spill_root, cluster_write_queue,
                                   runs, policy):
    from xskill.agents import agent_tools
    from xskill.agents.task_cluster_agent import TaskClusterAgent
    from xskill.pipeline.distillation import source_key_for
    from xskill.pipeline.worker_runtime import ClusterResultRecorder
    from xskill.skill import candidates
    from xskill.skill.git import skill_repo_lock

    if policy.mode == "auto":
        raise ValueError("restricted batch requires a fixed target policy")
    if runs.policy() != policy:
        raise RuntimeError("stale distillation audit authority")
    policy.require_skill(policy.target_skill, operation="add_candidates")
    atoms = [store.load(aid) for aid in atom_ids]
    if any(atom.atom_id != aid for atom, aid in zip(atoms, atom_ids)):
        raise RuntimeError("atom store returned a different cluster source/content identity")
    sources = {}
    for atom in atoms:
        if hasattr(store, "stores"):
            hits = []
            for candidate in store.stores:
                try:
                    candidate.load(atom.atom_id)
                except FileNotFoundError:
                    continue
                hits.append(candidate.root)
            if len(hits) != 1:
                for duplicate in store.stores:
                    try:
                        evidence = duplicate.load(atom.atom_id)
                    except FileNotFoundError:
                        continue
                    runs.record_atom(
                        evidence, "error", source_key=source_key_for(duplicate.root),
                        reason=f"ambiguous atom source: {atom.atom_id}",
                    )
                raise RuntimeError(f"ambiguous atom source: {atom.atom_id}")
            source = hits[0]
        else:
            source = store.root
        sources[atom.atom_id] = source_key_for(source)

    outcomes = {}
    recorder = ClusterResultRecorder()
    target = Path(skill_dir) / policy.target_skill
    if (target / candidates.CANDIDATES_FILENAME).is_file():
        with skill_repo_lock(target, use_git_write_limit=False):
            existing = {str(item["atom_id"]): item for item in
                        candidates.load_candidates(target).get("candidates", []) if item.get("atom_id")}
            adopted = runs.adopt_existing_candidates(
                ((atom, sources[atom.atom_id]) for atom in atoms), existing,
            )
        for atom_id, weightscore in adopted.items():
            outcomes[atom_id] = "accepted"
            recorder.record(atom_id, policy.target_skill, weightscore)
    # The scanner can queue an Atom before the editor adopts/commits an
    # existing candidate. Recheck the exact version before asking the model.
    for atom in atoms:
        if atom.atom_id in outcomes:
            continue
        record = runs.atom_record(atom, source_key=sources[atom.atom_id])
        if record and record["state"] in {"accepted", "committed", "skipped"}:
            outcomes[atom.atom_id] = "skipped" if record["state"] == "skipped" else "accepted"
            if outcomes[atom.atom_id] == "accepted":
                recorder.record(atom.atom_id, policy.target_skill, record["weightscore"])
    unclassified = [atom for atom in atoms if atom.atom_id not in outcomes]
    context = agent_tools.create_agent_tool_context(
        skill_dir=skill_dir, data_dir=skill_dir, config=config,
        atom_skill_dir=skill_dir, atom_store=store, default_traj_root=store.root,
        spill_root=spill_root, usage_ledger=usage_ledger,
        cluster_write_queue=cluster_write_queue, cluster_result_recorder=recorder,
        registry_db_path=db_path, distillation_policy=policy,
        distillation_store=runs, distillation_sources=sources,
        distillation_results=outcomes, skill_edit_skill_name=policy.target_skill,
    )
    cluster = TaskClusterAgent(
        skill_dir=skill_dir, store=store, agno_agent_factory=agno_agent_factory,
        llm_cfg=_agent_context_llm_config(config, "cluster", inherit_skill=False),
        logs_dir=logs_dir, db_path=db_path, target_skill=policy.target_skill,
        target_description=runs.run()["description_snapshot"],
        tools=[agent_tools.atom_task_read, agent_tools.read_traj,
               agent_tools.skill_read, agent_tools.read_skill_tasks,
               agent_tools.add_tasks_to_skill, agent_tools.skip_atom],
    )
    failure = None
    content = ""
    with agent_tools.use_agent_tool_context(context):
        try:
            with use_step("atom_cluster"):
                content = cluster.process_batch(unclassified)
        except Exception as error:
            failure = error
        missing = [a for a in atoms if a.atom_id not in outcomes]
        for atom in missing:
            runs.record_atom(
                atom, "error", source_key=sources[atom.atom_id],
                reason=str(failure or "no explicit result for atom"),
            )
    if failure is not None:
        raise failure
    if missing:
        raise RuntimeError(f"no explicit result for atoms: {[a.atom_id for a in missing]}")
    results = []
    for atom in atoms:
        assignments = _recorded_skill_assignments(recorder, atom.atom_id)
        latest = assignments[-1] if assignments else {}
        results.append({
            "action": "clustered" if outcomes[atom.atom_id] == "accepted" else "skipped",
            "atom_id": atom.atom_id, "skill_name": latest.get("skill_name"),
            "weightscore": latest.get("weightscore"), "skill_assignments": assignments,
            "cluster_log": (content or "")[:500],
        })
    return results


def _process_atom_batch_bound(*, atom_ids: list[str], config: dict,
                              skill_dir: Path, store, embed_client,
                              agno_agent_factory,
                              db_path: Path | None = None,
                              logs_dir: Path | None = None,
                              cluster_result_recorder=None) -> list[dict]:
    """批量版 ``process_atom_task``：一次 LLM 会话覆盖**多个 atom 的位置**，只跑 cluster。

    与单 atom 版语义等价，只是把"逐 atom 一次往返"压成"一批一次往返"——
    ``atom_ids`` 可能跨多条轨迹（watcher 跨轨迹池化后传入）。batch 跑完后直接读取
    当前执行上下文的写入结果，构造与单 atom 版同形的 result dict 列表（顺序同
    ``atom_ids``），不再遍历所有 candidates 文件反查落点。

    Args 同 ``process_atom_task``，只是 ``atom_id`` → ``atom_ids``（list）。

    Returns:
        list[dict]，每条含 keys: action / atom_id / skill_name / weightscore /
        skill_assignments / cluster_log。``skill_name`` 和 ``weightscore`` 保留
        最近一次写入作为兼容视图；完整结果以 ``skill_assignments`` 为准。
    """
    from xskill.agents.task_cluster_agent import TaskClusterAgent
    from xskill.agents import agent_tools

    del embed_client  # kept for API compatibility; cluster tools no longer use it

    atoms = [store.load(aid) for aid in atom_ids]
    atom_by_id = {a.atom_id: a for a in atoms}

    cluster = TaskClusterAgent(
        skill_dir=skill_dir, store=store,
        agno_agent_factory=agno_agent_factory,
        llm_cfg=_agent_context_llm_config(
            config, "cluster", inherit_skill=False,
        ),
        logs_dir=logs_dir,
        db_path=db_path,
        tools=[
            agent_tools.atom_task_read, agent_tools.read_traj,
            agent_tools.skill_read, agent_tools.read_skill_tasks,
            agent_tools.new_skill_folder, agent_tools.add_tasks_to_skill,
            agent_tools.move_task_to,
            agent_tools.score_task,
        ],
    )
    cluster_error = None
    cluster_content = ""
    try:
        with use_step("atom_cluster"):
            cluster_content = cluster.process_batch(atoms)
    except BaseException as error:  # tools may already have committed part of the batch
        cluster_error = (error, error.__traceback__)

    results: list[dict] = []
    for aid in atom_ids:
        skill_assignments = _recorded_skill_assignments(
            cluster_result_recorder,
            aid,
        )
        latest_assignment = (
            skill_assignments[-1] if skill_assignments else None
        )
        skill_name = (
            latest_assignment["skill_name"] if latest_assignment else None
        )
        weightscore = (
            latest_assignment["weightscore"] if latest_assignment else None
        )
        # По записи сразу ставим персистентную метку потребления (этот контрольный до-поиск завершается до того, как SkillEdit может очистить .candidates.yml,
        # чтобы дедупликация/определение done у watcher'а не страдали от последующих промоушенов навыка.
        if skill_assignments and aid in atom_by_id:
            latest_atom = store.load(aid)
            if not latest_atom.clustered:
                latest_atom.clustered = True
                store.save(latest_atom)
        # Инструментация: атом лёг в навык = одна adoption (best-effort, сбой не блокирует).
        for assignment in skill_assignments:
            try:
                from xskill.pipeline.registry import record_atom_adoption
                record_atom_adoption(
                    atom_id=aid,
                    skill=assignment["skill_name"],
                    weightscore=assignment["weightscore"],
                    was_new=True,
                    db_path=db_path,
                )
            except Exception:  # pylint: disable=broad-exception-caught
                logger.debug("atom adoption telemetry skipped", exc_info=True)
        results.append({
            "action": "clustered",
            "atom_id": aid,
            "skill_name": skill_name,
            "weightscore": weightscore,
            "skill_assignments": skill_assignments,
            "cluster_log": (cluster_content or "")[:500],
        })
    if cluster_error is not None:
        error, traceback = cluster_error
        raise error.with_traceback(traceback)
    return results
