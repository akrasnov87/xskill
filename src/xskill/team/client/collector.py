"""collector.py — client 端本地轨迹采集（SP1）

两件事：
1. start_ingesters() —— 复用既有 JsonlIngester(CC_SPEC/CODEX_SPEC) +
   SqliteIngester(OPENCODE_SPEC) 把本机 code-agent session 镜像成
   ``traj_*.md`` 落进**标准 bridge 目录** ``~/.xskill/<eco>_sessions/``
   （即 ``detect_known_ecosystems`` 返回的 ``bridge`` 路径——不另造一份
   平行 outbox）。这些 ingester 是纯镜像——不做 canary/header 注入。
2. pending() —— 扫 ``~/.xskill/*_sessions/``，吐出"静默 ≥quiet_seconds 且
   未上传过/内容已变"的 traj，content 已过脱敏 hook。上传状态落
   ``client_state.db``，旧 ``cursor.json`` / ``cursor.debounce.json`` 只作为
   一次性迁移来源。

静默窗口 = 设计里约定的上传时机点（与 xskill 既有的"用户手改静默 3min
才吸收"同源），也天然是脱敏 hook 的插入位。
"""
from __future__ import annotations

import hashlib
import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from xskill.team.client.upload_state import TrajectoryUploadStateStore
from xskill.team.client.privacy import (
    ACTION_SKIP, effective_mode, load_policy, read_sidecar_metadata,
)
from xskill.team.client.redact import redact_text

logger = logging.getLogger("xskill.team.client.collector")


@dataclass
class PendingTrajectory:
    traj_id: str
    content: str       # уже редактировано (redact)
    sha256: str        # sha256 content после редактирования (redact)
    model: str = ""    # модель агент-а пользователя; берётся из поля "model" одноимённого .json sidecar
    harness: str = ""  # coding agent пользователя, определяется по каталогу bridge (cc_sessions→claude_code)


# Имя каталога bridge → каноническое имя harness (=ecosystem). Коллектор зеркалит
# экосистемы в <home>/.xskill/<bridge>/; по имени каталога восстанавливаем, какой coding agent использовал пользователь.
_HARNESS_BY_BRIDGE = {
    "cc_sessions": "claude_code",
    "codex_sessions": "codex",
    "opencode_sessions": "opencode",
    "ngagent_sessions": "ngagent",
    "trae_sessions": "trae",
    "cursor_sessions": "cursor",
    # Явное отображение: иначе сработает откат к имени каталога bridge без _sessions = "dsh",
    # что расходится с идентификатором экосистемы deepseek_harness; статистика/маршрутизация на стороне сервера «уплывёт».
    "dsh_sessions": "deepseek_harness",
}


def harness_for_bridge(md_path: Path) -> str:
    """从 traj_*.md 所在 bridge 目录名推断 harness（coding agent）。"""
    bridge = md_path.parent.name
    return _HARNESS_BY_BRIDGE.get(bridge, bridge.replace("_sessions", ""))


class TeamCollector:
    """采集本机生态轨迹 → 标准 bridge 目录；吐 pending 给 TeamClient 上传。"""

    def __init__(
        self,
        *,
        cursor_path: Path,
        quiet_seconds: int = 180,
        min_change_interval: int = 600,
        home_root: Path | None = None,
        poll_interval: float = 10.0,
        time_fn: Callable[[], float] = time.time,
        state_db_path: Path | None = None,
        privacy_path: Path | None = None,
    ):
        self.cursor_path = Path(cursor_path)
        self.quiet_seconds = quiet_seconds
        # Ограничение частоты загрузки: содержимое (hash) той же traj должно «промолчать»
        # ≥ min_change_interval секунд после последнего изменения — только тогда загрузка разрешена. Вызовы инструментов
        # агентом дописывают файл траектории каждые ~30 с; грузи мы каждый инкремент, сервер каждый раз
        # прогонял бы полный конвейер, атомы крошились бы на части и не складывались в систему. Здесь дебаунс
        # по изменению hash: пока содержимое меняется, таймер постоянно сбрасывается, и пропуск даётся только
        # после стабильных 10 минут (по умолчанию) — загружается относительно цельная, связно делимая траектория.
        self.min_change_interval = min_change_interval
        self.home_root = Path(home_root) if home_root else Path.home()
        self.poll_interval = poll_interval
        self._now = time_fn
        # Стандартные каталоги bridge лежат в <home_root>/.xskill/ (cc_sessions /
        # codex_sessions / opencode_sessions) — те же пути bridge, что возвращает
        # detect_known_ecosystems.
        self._bridge_root = self.home_root / ".xskill"
        self._ingesters: list = []
        self.state_db_path = (
            Path(state_db_path) if state_db_path
            else self.cursor_path.with_name("client_state.db")
        )
        self._state_store = TrajectoryUploadStateStore(
            db_path=self.state_db_path,
            legacy_cursor_path=self.cursor_path,
            home_root=self.home_root,
            time_fn=self._now,
        )
        # Файл правил перечитывается каждым pending(); изменения действуют со следующего цикла; режим от сервера записывает TeamClient.
        self.privacy_path = (
            Path(privacy_path) if privacy_path
            else self._bridge_root / "privacy.json"
        )
        self.server_privacy_mode: str | None = None

    def mark_uploaded(self, traj_id: str, sha256: str) -> None:
        """记录某 traj 的某版本已上传。同时清掉它的去抖状态（该版本已落地）。"""
        self._state_store.mark_uploaded(traj_id, sha256)

    # ── Жизненный цикл ингестеров ────────────────────────────────────────
    def start_ingesters(self) -> None:
        """探测本机生态，对每个起一个纯镜像 ingester 写进标准 bridge 目录。"""
        from xskill.ecosystems import detect_known_ecosystems
        from xskill.ecosystems.local_bootstrap import make_session_ingester

        for det in detect_known_ecosystems(home_root=self.home_root):
            eco = det["ecosystem"]
            bridge = det["bridge"]
            bridge.mkdir(parents=True, exist_ok=True)
            ing = make_session_ingester(
                det, home_root=self.home_root, poll_interval=self.poll_interval,
            )
            if ing is None:
                continue
            ing.start()
            self._ingesters.append(ing)
            logger.info("collector ingester started: %s -> %s", eco, bridge)

    def stop_ingesters(self) -> None:
        for ing in self._ingesters:
            try:
                ing.stop()
            except Exception:
                logger.warning("failed to stop ingester", exc_info=True)
        self._ingesters.clear()

    # ── pending ─────────────────────────────────────────────────
    def _read_trajectory_text(self, md_path: Path) -> str:
        """读一条 traj_*.md。非 utf-8 字节用 U+FFFD 顶掉并告警，不抛错。

        轨迹文件可能由 Windows 上的工具以 GBK(cp936) 写入。严格 utf-8 解码会抛
        UnicodeDecodeError，从 pending() 里逃出去打断整个 collect/upload 轮询——
        一条坏编码的轨迹就让这台机器再也不上传任何东西。坏字符只影响这一条轨迹
        的可读性(且已被 redact 之后的 hash 稳定表达)，故按 CLAUDE.md 的 GBK 规则
        降级解码 + 落日志，而不是拖垮轮询。
        """
        text = md_path.read_text(encoding="utf-8", errors="replace")
        if "�" in text:
            logger.warning(
                "轨迹含非 utf-8 字节(疑似 GBK),已用替换字符降级解码: %s", md_path)
        return text

    def pending(self) -> list[PendingTrajectory]:
        """扫 ``~/.xskill/*_sessions/`` 所有 traj_*.md，吐出满足放行条件的轨迹。

        放行条件（两道闸，都过才上传）：
        1. **mtime 静默** ≥ quiet_seconds：避免读到正在写一半的文件。
        2. **hash-变更去抖** ≥ min_change_interval（默认 10 分钟）：内容自上次变更
           起必须稳定够久。内容每变一次就把计时重置——agent 频繁工具调用导致的
           连续增量会被一直拦住，直到轨迹稳定下来，才作为一段连贯轨迹上传。

        不依赖 start_ingesters 是否已跑——直接扫盘。每次调用会就地推进 / 重置
        去抖计时并落盘,所以 daemon 的周期性 poll 就是计时驱动。
        """
        now = self._now()
        out: list[PendingTrajectory] = []
        seen_ids: set[str] = set()
        policy = load_policy(self.privacy_path)
        privacy_mode = effective_mode(self.server_privacy_mode, policy.local_mode)
        for md in sorted(self._bridge_root.glob("*_sessions/traj_*.md")):
            if not md.is_file():
                continue
            traj_id = md.stem
            seen_ids.add(traj_id)
            try:
                stat = md.stat()
            except OSError:
                continue
            # Ворота 1: окно молчания mtime
            if (now - stat.st_mtime) < self.quiet_seconds:
                continue
            harness_name = harness_for_bridge(md)
            sidecar = read_sidecar_metadata(md)
            if sidecar.present and not sidecar.readable:
                logger.warning("读 sidecar 失败,model 记 unknown、cwd 视为缺失: %s", md.with_suffix(".json"))
            # Фильтр приватности — до чтения тела и записи состояния; для пропущенных траекторий состояние не пишется, после ослабления правил они загружаются как обычно.
            decision = policy.decide(sidecar.cwd, sidecar.readable, privacy_mode)
            if decision.action == ACTION_SKIP:
                logger.debug("privacy: skip %s (%s)", traj_id, decision.reason)
                continue
            model_name = sidecar.model
            state = self._state_store.get(traj_id)
            metadata_same = (
                state is not None
                and state["file_size_bytes"] == stat.st_size
                and state["file_modified_time_nanoseconds"] == stat.st_mtime_ns
                and state["file_changed_time_nanoseconds"] == stat.st_ctime_ns
            )
            if metadata_same:
                sha = state["cleaned_content_hash"]
                if sha and state["uploaded_cleaned_content_hash"] == sha:
                    if state["waiting_content_hash"] is not None:
                        self._state_store.clear_waiting(traj_id)
                    continue
                if not sha:
                    raw = self._read_trajectory_text(md)
                    raw_sha = hashlib.sha256(raw.encode("utf-8")).hexdigest()
                    content = redact_text(raw)
                    sha = hashlib.sha256(content.encode("utf-8")).hexdigest()
                    self._state_store.record_seen_file(
                        trajectory_id=traj_id,
                        file_path=str(md),
                        harness_name=harness_name,
                        model_name=model_name,
                        file_size_bytes=stat.st_size,
                        file_modified_time_nanoseconds=stat.st_mtime_ns,
                        file_changed_time_nanoseconds=stat.st_ctime_ns,
                        original_content_hash=raw_sha,
                        cleaned_content_hash=sha,
                    )
                else:
                    content = None
            else:
                raw = self._read_trajectory_text(md)
                raw_sha = hashlib.sha256(raw.encode("utf-8")).hexdigest()
                if state is not None and state["original_content_hash"] == raw_sha:
                    sha = state["cleaned_content_hash"]
                    content = None
                    self._state_store.record_seen_file(
                        trajectory_id=traj_id,
                        file_path=str(md),
                        harness_name=harness_name,
                        model_name=model_name,
                        file_size_bytes=stat.st_size,
                        file_modified_time_nanoseconds=stat.st_mtime_ns,
                        file_changed_time_nanoseconds=stat.st_ctime_ns,
                        original_content_hash=raw_sha,
                    )
                    refreshed = self._state_store.get(traj_id)
                    if (
                        sha
                        and refreshed is not None
                        and refreshed["uploaded_cleaned_content_hash"] == sha
                    ):
                        if refreshed["waiting_content_hash"] is not None:
                            self._state_store.clear_waiting(traj_id)
                        continue
                else:
                    content = redact_text(raw)
                    sha = hashlib.sha256(content.encode("utf-8")).hexdigest()
                    self._state_store.record_seen_file(
                        trajectory_id=traj_id,
                        file_path=str(md),
                        harness_name=harness_name,
                        model_name=model_name,
                        file_size_bytes=stat.st_size,
                        file_modified_time_nanoseconds=stat.st_mtime_ns,
                        file_changed_time_nanoseconds=stat.st_ctime_ns,
                        original_content_hash=raw_sha,
                        cleaned_content_hash=sha,
                    )
                    refreshed = self._state_store.get(traj_id)
                    if (
                        refreshed is not None
                        and refreshed["uploaded_cleaned_content_hash"] == sha
                    ):
                        if refreshed["waiting_content_hash"] is not None:
                            self._state_store.clear_waiting(traj_id)
                        continue
            if not sha:
                continue
            # Ворота 2: дебаунс по изменению hash. Каждое изменение содержимого (hash) сбрасывает since на текущий момент,
            # пропуск только после стабильных min_change_interval секунд с последнего изменения.
            state = self._state_store.get(traj_id)
            if state is None or state["waiting_content_hash"] != sha:
                self._state_store.set_waiting(
                    trajectory_id=traj_id,
                    waiting_content_hash=sha,
                    waiting_started_at_seconds=now,
                )
                waiting_started_at = now
            else:
                waiting_started_at = float(state["waiting_started_at_seconds"] or now)
            if (now - waiting_started_at) < self.min_change_interval:
                continue  # ещё не набрано стабильное окно — продолжаем блокировать (при min_change_interval<=0 пропускаем всегда)
            if content is None:
                raw = self._read_trajectory_text(md)
                content = redact_text(raw)
            out.append(PendingTrajectory(traj_id=traj_id, content=content,
                                         sha256=sha, model=model_name,
                                         harness=harness_name))
        # Чистим состояние дебаунса для исчезнувших traj, чтобы не росло бесконечно
        self._state_store.clear_waiting_for_missing(seen_ids)
        return out
