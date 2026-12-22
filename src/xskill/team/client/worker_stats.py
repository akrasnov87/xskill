"""worker_stats.py — in-memory счётчики клиентских воркеров для статус-хартбита.

Каждый клиентский воркер (splitter / edit / cluster / generate) держит
экземпляр :class:`WorkerStats` и отмечает в нём:
  - ``start(job_id)``  — задача взята в работу;
  - ``finish(job_id, ok, atoms)`` — задача завершилась (успех/отказ).

Счётчики «сегодня» сбрасываются при смене локальной даты; ``busy`` —
прямой список выполняемых задач (id + время старта + метка). Потокобезопасно:
воркеры пишут из своих потоков, снапшоты читает поток ActivityReporter.

Данные исключительно для дашборда «Конвейер» (статус-хартбит
``POST /api/v1/team/client-activity``): только счётчики и id задач,
никакого контента сессий.
"""
from __future__ import annotations

import threading
import time
from typing import Any

# Метка задачи в снапшоте (имя навыка / «N атомов») — обрезается.
MAX_LABEL_LEN = 120


class WorkerStats:
    """Счётчики занятости одного воркера (или пула воркеров splitter'а)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._day = self._today()
        self.completed_today = 0
        self.failed_today = 0
        self.atoms_today = 0
        self.last_done_ts = 0.0
        # job_id/traj_id → {"started_ts": float, "label": str}
        self.busy: dict[str, dict] = {}

    @staticmethod
    def _today() -> str:
        # Отдельный метод — точки переопределения в тестах (смена суток).
        return time.strftime("%Y-%m-%d")

    def _rollover(self) -> None:
        day = self._today()
        if day != self._day:
            self._day = day
            self.completed_today = 0
            self.failed_today = 0
            self.atoms_today = 0

    def start(self, job_id: str, label: str = "") -> None:
        with self._lock:
            self._rollover()
            self.busy[str(job_id)] = {
                "started_ts": time.time(),
                "label": str(label or "")[:MAX_LABEL_LEN],
            }

    def finish(self, job_id: str, ok: bool, atoms: int = 0) -> None:
        with self._lock:
            self._rollover()
            self.busy.pop(str(job_id), None)
            if ok:
                self.completed_today += 1
                self.atoms_today += max(0, int(atoms or 0))
                self.last_done_ts = time.time()
            else:
                self.failed_today += 1

    def release_all(self) -> None:
        """Забыть «выполняемые» задачи (стоп воркера / потеря процесса)."""
        with self._lock:
            self.busy.clear()

    def running(self) -> list[dict[str, Any]]:
        with self._lock:
            self._rollover()
            return [
                {"job_id": jid, **meta}
                for jid, meta in sorted(
                    self.busy.items(),
                    key=lambda kv: kv[1].get("started_ts") or 0,
                )
            ]

    def counts(self) -> dict[str, Any]:
        with self._lock:
            self._rollover()
            return {
                "completed_today": self.completed_today,
                "failed_today": self.failed_today,
                "atoms_today": self.atoms_today,
                "last_done_ts": self.last_done_ts,
            }