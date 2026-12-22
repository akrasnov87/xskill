"""Тесты MCP-транспорта: JSON-RPC 2.0 поверх stdio (server.py + CLI-команда)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from xskill.mcp import server as mcp_server

SRC = Path(__file__).resolve().parent.parent / "src"


def _call(msg, session=None):
    return mcp_server.handle_message(msg, session if session is not None else {})


# ── initialize ───────────────────────────────────────────────────


def test_initialize_echoes_supported_version():
    resp = _call({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                  "params": {"protocolVersion": "2025-06-18",
                             "capabilities": {}, "clientInfo": {"name": "t"}}})
    assert resp["result"]["protocolVersion"] == "2025-06-18"
    assert resp["result"]["serverInfo"]["name"] == "xskill"
    assert resp["result"]["capabilities"]["tools"] == {"listChanged": False}
    assert resp["result"]["instructions"]


def test_initialize_falls_back_for_unknown_version():
    resp = _call({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                  "params": {"protocolVersion": "2026-07-28",
                             "capabilities": {}, "clientInfo": {"name": "t"}}})
    # ревизию 2026-07-28 сервер не поддерживает → отвечает своей дефолтной
    assert resp["result"]["protocolVersion"] == mcp_server.DEFAULT_VERSION


def test_initialize_without_version():
    resp = _call({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert resp["result"]["protocolVersion"] == mcp_server.DEFAULT_VERSION


# ── уведомления ──────────────────────────────────────────────────


def test_initialized_notification_has_no_response():
    assert _call({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    assert _call({"jsonrpc": "2.0", "method": "notifications/cancelled",
                  "params": {"requestId": 1}}) is None
    # неизвестное уведомление тоже молча
    assert _call({"jsonrpc": "2.0", "method": "notifications/whatever"}) is None


# ── служебные методы ─────────────────────────────────────────────


def test_ping():
    assert _call({"jsonrpc": "2.0", "id": 2, "method": "ping"})["result"] == {}


def test_empty_lists():
    assert _call({"jsonrpc": "2.0", "id": 3, "method": "resources/list"})["result"] == {"resources": []}
    assert _call({"jsonrpc": "2.0", "id": 4, "method": "prompts/list"})["result"] == {"prompts": []}


def test_unknown_request_method_not_found():
    resp = _call({"jsonrpc": "2.0", "id": 5, "method": "server/discover", "params": {}})
    assert resp["error"]["code"] == -32601


def test_invalid_message():
    assert _call("not-a-dict")["error"]["code"] == -32600
    assert _call({"jsonrpc": "2.0", "id": 6})["error"]["code"] == -32600


# ── tools/list и tools/call ──────────────────────────────────────


def test_tools_list_shape():
    resp = _call({"jsonrpc": "2.0", "id": 7, "method": "tools/list", "params": {}})
    tools = resp["result"]["tools"]
    names = [t["name"] for t in tools]
    assert names == [
        "status", "search_skills", "skill_read", "traj_search", "traj_cards",
        "traj_read", "atom_search", "atom_read", "stats", "dashboard_link",
    ]
    for tool in tools:
        assert tool["description"]
        schema = tool["inputSchema"]
        assert schema["type"] == "object"
        assert schema["additionalProperties"] is False
        for prop in schema["properties"].values():
            assert "type" in prop


def test_tools_call_unknown_tool_is_error_result():
    resp = _call({"jsonrpc": "2.0", "id": 8, "method": "tools/call",
                  "params": {"name": "nope", "arguments": {}}})
    result = resp["result"]
    assert result["isError"] is True
    assert "неизвестный инструмент" in result["content"][0]["text"]


def test_tools_call_missing_arguments_defaults_to_empty():
    # status не требует аргументов — вызов без arguments не должен падать
    resp = _call({"jsonrpc": "2.0", "id": 9, "method": "tools/call",
                  "params": {"name": "status"}})
    assert resp["result"]["isError"] is False


# ── сквозной subprocess-тест: stdout — только JSON-RPC ───────────


def test_stdio_subprocess_purity_and_handshake():
    """Реальный запуск `python -m xskill mcp --stdio`: stdout чистый, логи в stderr."""
    env = dict(os.environ)
    env["PYTHONPATH"] = str(SRC) + os.pathsep + env.get("PYTHONPATH", "")
    env["PYTHONIOENCODING"] = "utf-8"
    requests = "\n".join([
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                    "params": {"protocolVersion": "2025-11-25", "capabilities": {},
                               "clientInfo": {"name": "probe", "version": "0"}}},
                   ensure_ascii=False),
        json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
        json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
                   ensure_ascii=False),
        json.dumps({"jsonrpc": "2.0", "id": 3, "method": "ping"}, ensure_ascii=False),
        # строка с русским текстом в ошибке — проверка кодировки stdout
        json.dumps({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                    "params": {"name": "skill_read", "arguments": {"skill": ""}}},
                   ensure_ascii=False),
    ]) + "\n"
    proc = subprocess.run(
        [sys.executable, "-m", "xskill", "mcp", "--stdio"],
        input=requests, capture_output=True, text=True, encoding="utf-8",
        env=env, cwd=str(SRC.parent), timeout=120,
    )
    assert proc.returncode == 0, proc.stderr[-2000:]
    lines = [line for line in proc.stdout.splitlines() if line.strip()]
    # 4 запроса с id → 4 ответa; уведомление ответа не даёт
    assert len(lines) == 4, proc.stdout
    parsed = [json.loads(line) for line in lines]  # не должно бросить
    by_id = {item["id"]: item for item in parsed}
    assert by_id[1]["result"]["serverInfo"]["name"] == "xskill"
    assert len(by_id[2]["result"]["tools"]) == 10
    assert by_id[3]["result"] == {}
    assert by_id[4]["result"]["isError"] is True
    assert "обязателен" in by_id[4]["result"]["content"][0]["text"]
    # в stderr — только логи, ни одной JSON-RPC-строки
    for line in proc.stderr.splitlines():
        stripped = line.strip()
        assert not (stripped.startswith("{") and '"jsonrpc"' in stripped)
