"""server.py — минимальный MCP-сервер: stdio-транспорт, JSON-RPC 2.0, 0 зависимостей.

Протокол: ревизии ≤ 2025-11-25 (legacy). OpenCode в режиме ``auto`` шлёт
зонд ``server/discover`` (ревизия 2026-07-28); этот сервер отвечает на него
``-32601 Method not found``, и клиент откатывается к классическому
initialize-хендшейку. В конфиге OpenCode рекомендуется явно указывать
``"protocol": "legacy"`` — тогда зонд не шлётся вовсе.

Жёсткое правило транспорта: **stdout — только JSON-RPC-строки**, все логи —
в stderr. Один входной message (строка JSON) → максимум один ответ
(у уведомлений ответа нет).

Запуск: ``xskill mcp --stdio``.
"""
from __future__ import annotations

import json
import logging
import sys
from typing import Any

logger = logging.getLogger("xskill.mcp.server")

# Ревизии, которые сервер действительно умеет (legacy-эра, до 2025-11-25).
SUPPORTED_VERSIONS = (
    "2024-10-07", "2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25",
)
DEFAULT_VERSION = "2025-11-25"

# Короткая инструкция попадает в системный промпт клиента (mcp_instructions) —
# держим её одной-двумя фразами, чтобы не раздувать контекст.
SERVER_INSTRUCTIONS = (
    "xskill — библиотека навыков команды и коллективная память сессий. "
    "Если задача попадает в домен, для которого нет статического навыка, "
    "вызовите search_skills, затем skill_read перед применением. Опыт "
    "коллег — traj_search/traj_read, atom_search/atom_read. Только чтение."
)


def _server_version() -> str:
    try:
        from xskill import __version__
        return str(__version__)
    except Exception:  # noqa: BLE001 — сервер не должен падать из-за версии
        return "0.0.0"


def _ok(msg_id: Any, result: Any) -> dict:
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _err(msg_id: Any, code: int, message: str, data: Any = None) -> dict:
    error: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    return {"jsonrpc": "2.0", "id": msg_id, "error": error}


def handle_message(msg: Any, session: dict) -> dict | None:
    """Обработать одно сообщение; None — ответа нет (уведомление/ошибка парсинга)."""
    if not isinstance(msg, dict):
        return _err(None, -32600, "Invalid Request")
    method = msg.get("method")
    msg_id = msg.get("id")
    is_request = "id" in msg
    params = msg.get("params")
    if not isinstance(params, dict):
        params = {}
    if not isinstance(method, str):
        return _err(msg_id, -32600, "Invalid Request") if is_request else None

    try:
        # ── рукопожатие ──────────────────────────────────────────
        if method == "initialize":
            requested = params.get("protocolVersion")
            version = (
                requested
                if isinstance(requested, str) and requested in SUPPORTED_VERSIONS
                else DEFAULT_VERSION
            )
            session["protocol_version"] = version
            return _ok(msg_id, {
                "protocolVersion": version,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "xskill", "version": _server_version()},
                "instructions": SERVER_INSTRUCTIONS,
            })
        if method in ("notifications/initialized", "initialized"):
            return None
        if method.startswith("notifications/"):
            # cancelled / progress и прочие — молча принимаем
            return None

        # ── служебное ────────────────────────────────────────────
        if method == "ping":
            return _ok(msg_id, {})

        # ── инструменты ──────────────────────────────────────────
        if method == "tools/list":
            from xskill.mcp.tools import TOOL_DEFINITIONS
            return _ok(msg_id, {"tools": list(TOOL_DEFINITIONS)})
        if method == "tools/call":
            name = params.get("name")
            arguments = params.get("arguments")
            from xskill.mcp.tools import call_tool
            text, is_error = call_tool(
                name if isinstance(name, str) else "", arguments,
            )
            return _ok(msg_id, {
                "content": [{"type": "text", "text": text}],
                "isError": is_error,
            })

        # ── пустые ветки ресурсов/промптов (клиенты могут спрашивать) ──
        if method == "resources/list":
            return _ok(msg_id, {"resources": []})
        if method == "resources/templates/list":
            return _ok(msg_id, {"resourceTemplates": []})
        if method == "prompts/list":
            return _ok(msg_id, {"prompts": []})

        # ── неизвестное: server/discover сюда же (-32601) → legacy-откат ──
        if is_request:
            return _err(msg_id, -32601, f"Method not found: {method}")
        return None
    except Exception:  # noqa: BLE001 — транспорт живёт всегда
        logger.exception("handler failed for %s", method)
        if is_request:
            return _err(msg_id, -32603, "Internal error")
        return None


def _configure_logging(debug: bool, quiet: bool) -> None:
    """Логи строго в stderr; stdout зарезервирован под JSON-RPC."""
    level = logging.DEBUG if debug else (logging.WARNING if quiet else logging.INFO)
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter(
        "%(asctime)s [%(name)s] %(levelname)s %(message)s", "%H:%M:%S",
    ))
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)
    for noisy in ("httpx", "httpcore", "openai", "urllib3", "agno"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def _reconfigure_streams() -> None:
    for stream in (sys.stdout, sys.stdin):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, OSError, ValueError):
            pass


def _write(stream: Any, payload: dict) -> None:
    stream.write(json.dumps(payload, ensure_ascii=False, default=str) + "\n")
    stream.flush()


def run_stdio(*, debug: bool = False, quiet: bool = False) -> int:
    """Основной цикл: stdin (по строке JSON) → stdout (ответ). Возврат — по EOF."""
    _configure_logging(debug, quiet)
    _reconfigure_streams()
    try:
        sys.stdout.reconfigure(line_buffering=True)  # type: ignore[union-attr]
    except (AttributeError, OSError, ValueError):
        pass
    session: dict[str, Any] = {}
    out = sys.stdout
    logger.info(
        "xskill mcp server starting (version=%s)", _server_version(),
    )
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            _write(out, _err(None, -32700, "Parse error"))
            continue
        response = handle_message(msg, session)
        if response is not None:
            _write(out, response)
    logger.info("stdin closed — shutdown")
    return 0
