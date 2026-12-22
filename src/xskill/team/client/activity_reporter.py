"""activity_reporter.py — статус-хартбит клиента на team server (дашборд «Конвейер»).

Демон ``xskill connect`` каждые ``interval`` секунд (по умолчанию 10) собирает
``status_snapshot()`` всех клиентских воркеров (split / edit / cluster /
generate) и отправляет на ``POST /api/v1/team/client-activity``. Payload
содержит только счётчики и id выполняемых задач — никакого контента сессий
(совместимо с privacy-режимом denylist).

Зачем: сервер — координатор без LLM (ai_on_clients=true), серверные пулы
«Конвейера» пусты by design; без хартбита дашборд не показывает, что
обработка на клиентах вообще идёт. Хартбит возвращает на «Конвейер» видимость
занятости клиентов (колонка Split + агрегат-пузырёк).

Best-effort: сетевые ошибки/4xx логируются на debug и не влияют на основной
цикл демона (старый сервер без эндпоинта → тихий пропуск 404).
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable, Optional

logger = logging.getLogger("xskill.team.client.activity")

DEFAULT_INTERVAL = 10.0
ENDPOINT = "/api/v1/team/client-activity"
# Порядок и имена секций payload'а (совпадают с ClientActivityRequest на сервере).
COMPONENT_KEYS = ("split", "edit", "cluster", "generate")


def build_activity_payload(components: dict) -> dict:
    """Собрать payload из ``{key: компонент|None}``; сбой снапшота → enabled=False."""
    payload: dict[str, Any] = {"ts": time.time()}
    for key in COMPONENT_KEYS:
        comp = components.get(key)
        try:
            if comp is None:
                payload[key] = {"enabled": False}
            else:
                snap = comp.status_snapshot()
                payload[key] = snap if isinstance(snap, dict) else {"enabled": False}
        except Exception:  # pylint: disable=broad-exception-caught
            logger.debug("activity: snapshot %s не собран", key, exc_info=True)
            payload[key] = {"enabled": False, "error": True}
    return payload


class ActivityReporter:
    """Фоновый тред: раз в ``interval`` c слать снапшот занятости воркеров."""

    def __init__(
        self,
        *,
        http: Any,
        headers_fn: Callable[[], dict],
        components: dict,
        interval: float = DEFAULT_INTERVAL,
    ):
        self.http = http
        self._headers = headers_fn
        self.components = components
        self.interval = float(interval or DEFAULT_INTERVAL)
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    # ── lifecycle ────────────────────────────────────────────────

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._loop, name="xskill-client-activity", daemon=True)
        self._thread.start()
        logger.info("activity-reporter: запущен (interval=%.0fs)", self.interval)

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)
            self._thread = None

    def _loop(self) -> None:
        while not self._stop.is_set():
            self.report_once()
            self._stop.wait(self.interval)

    # ── отправка ─────────────────────────────────────────────────

    def report_once(self) -> bool:
        """Одна best-effort попытка: собрать и отправить снапшот. True = 200."""
        try:
            payload = build_activity_payload(self.components)
            resp = self.http.post(ENDPOINT, json=payload, headers=self._headers())
            status = getattr(resp, "status_code", 200)
            if status != 200:
                logger.debug("activity: сервер ответил HTTP %s", status)
                return False
            return True
        except Exception:  # pylint: disable=broad-exception-caught
            logger.debug("activity: отчёт не ушёл (best-effort)", exc_info=True)
            return False