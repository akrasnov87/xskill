"""client_activity.py — статус-хартбиты клиентов для дашборда «Конвейер».

Клиентский демон (``team/client/activity_reporter.py``) каждые ~10 c шлёт
снапшот занятости воркеров (split/edit/cluster/generate): только счётчики
и id выполняемых задач, без контента сессий. Сервер хранит **последний**
снапшот на клиента (``client_activity.db``); дашборд читает их через
``dashboard/pipeline_live.client_activity_snapshot()`` и показывает в
колонке Split + агрегат-пузырьком.

Зачем: сервер — координатор без LLM (``ai_on_clients=true``), серверные
пулы «Конвейера» пусты by design; без хартбита дашборд не показывает,
что обработка на клиентах идёт.

Принцип: сервер — хранилище, не обработчик. Payload недоверенный: проходит
sanitize (типы/лимита/усечение), неизвестные ключи отбрасываются.
"""
from __future__ import annotations

import json
import logging
import sqlite3
import time
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger("xskill.team.client_activity")

CLIENT_ACTIVITY_DB_NAME = "client_activity.db"

# Лимиты недоверенного payload'а (реальный снапшот — ~0.5–1 КБ).
MAX_PAYLOAD_BYTES = 16 * 1024
MAX_RUNNING_PER_WORKER = 20   # список «в работе» обрезаем
MAX_LABEL_LEN = 120
MAX_ID_LEN = 80
MAX_WORKERS = 64

WORKER_KEYS = ("split", "edit", "cluster", "generate")
# Общие целочисленные счётчики секции («workers» обрабатывается отдельно
# с собственным лимитом MAX_WORKERS).
_INT_KEYS = ("queued", "completed_today", "failed_today", "atoms_today")


class ClientActivityError(ValueError):
    """Ошибка валидации отчёта активности."""


def _db_path() -> Path:
    from xskill.config import XSKILL_HOME
    return Path(XSKILL_HOME) / CLIENT_ACTIVITY_DB_NAME


def _connect(db_path: Optional[Path] = None) -> sqlite3.Connection:
    p = Path(db_path) if db_path else _db_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(p), timeout=10.0)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA busy_timeout=10000")
    con.execute("""
        CREATE TABLE IF NOT EXISTS client_activity (
            client_id TEXT PRIMARY KEY,
            payload_json TEXT NOT NULL,
            updated_at REAL NOT NULL
        )
    """)
    return con


def _clamp_int(value: Any, *, lo: int = 0, hi: int = 10 ** 9) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return lo
    return max(lo, min(hi, n))


def _clean_id(value: Any) -> str:
    return str(value or "")[:MAX_ID_LEN]


def _sanitize_worker(section: Any) -> dict:
    """Нормализация секции одного воркера: лишние ключи отбрасываются."""
    if not isinstance(section, dict):
        return {"enabled": False}
    out: dict[str, Any] = {"enabled": bool(section.get("enabled", False))}
    if "workers" in section:
        out["workers"] = _clamp_int(section.get("workers"), hi=MAX_WORKERS)
    if "window_active" in section:
        out["window_active"] = bool(section.get("window_active"))
    for key in _INT_KEYS:
        if key in section:
            out[key] = _clamp_int(section.get(key))
    running = section.get("running")
    if isinstance(running, list):
        items = []
        for item in running[:MAX_RUNNING_PER_WORKER]:
            if not isinstance(item, dict):
                continue
            items.append({
                "job_id": _clean_id(item.get("job_id")),
                "started_ts": float(item.get("started_ts") or 0.0),
                "label": str(item.get("label") or "")[:MAX_LABEL_LEN],
            })
        out["running"] = items
    return out


def sanitize_payload(payload: Any) -> dict:
    """Привести недоверенный payload к каноничному виду или ClientActivityError."""
    if not isinstance(payload, dict):
        raise ClientActivityError("payload must be an object")
    out: dict[str, Any] = {}
    try:
        out["ts"] = float(payload.get("ts") or 0.0)
    except (TypeError, ValueError):
        out["ts"] = 0.0
    for key in WORKER_KEYS:
        out[key] = _sanitize_worker(payload.get(key))
    encoded = json.dumps(out, ensure_ascii=False)
    if len(encoded.encode("utf-8")) > MAX_PAYLOAD_BYTES:
        raise ClientActivityError(
            f"payload too large: {len(encoded.encode('utf-8'))} bytes")
    return out


def upsert_activity(client_id: str, payload: Any,
                    *, db_path: Optional[Path] = None) -> dict:
    """Сохранить последний снапшот клиента (sanitized). Бросает ClientActivityError."""
    data = sanitize_payload(payload)
    now = time.time()
    con = _connect(db_path)
    try:
        con.execute(
            "INSERT OR REPLACE INTO client_activity "
            "(client_id, payload_json, updated_at) VALUES (?, ?, ?)",
            (str(client_id), json.dumps(data, ensure_ascii=False), now))
        con.commit()
    finally:
        con.close()
    return {"ok": True, "updated_at": now}


def get_activity(client_id: str,
                 *, db_path: Optional[Path] = None) -> Optional[dict]:
    con = _connect(db_path)
    try:
        row = con.execute(
            "SELECT payload_json, updated_at FROM client_activity "
            "WHERE client_id=?", (str(client_id),)).fetchone()
    finally:
        con.close()
    if row is None:
        return None
    try:
        payload = json.loads(row["payload_json"])
    except (json.JSONDecodeError, TypeError):
        payload = {}
    return {"client_id": str(client_id), "payload": payload,
            "updated_at": float(row["updated_at"] or 0.0)}


def list_activity(limit: int = 200,
                  *, db_path: Optional[Path] = None) -> list[dict]:
    """Все снапшоты, свежие первыми (для дашборда)."""
    con = _connect(db_path)
    try:
        rows = con.execute(
            "SELECT client_id, payload_json, updated_at FROM client_activity "
            "ORDER BY updated_at DESC LIMIT ?", (_clamp_int(limit, hi=1000),),
        ).fetchall()
    finally:
        con.close()
    out = []
    for row in rows:
        try:
            payload = json.loads(row["payload_json"])
        except (json.JSONDecodeError, TypeError):
            payload = {}
        out.append({"client_id": row["client_id"], "payload": payload,
                    "updated_at": float(row["updated_at"] or 0.0)})
    return out