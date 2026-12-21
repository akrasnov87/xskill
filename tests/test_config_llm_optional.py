"""Тесты: llm-секция на сервере опциональна (clients-only AI)."""
from __future__ import annotations

import pytest

from xskill import config as cfgmod


def _write(tmp_path, text):
    p = tmp_path / "config.yaml"
    p.write_text(text, encoding="utf-8")
    return p


def test_load_config_without_llm_section(tmp_path):
    old = cfgmod._config
    try:
        p = _write(tmp_path, (
            "skill_dir: ~/.xskill/skill\n"
            "embedding:\n  base_url: http://127.0.0.1:11434/v1\n"
            "  model: qwen3-embedding:0.6b\n  api_key: ollama\n  dim: 1024\n"
        ))
        cfg = cfgmod.load_config(p)
        assert not (cfg.get("llm") or {}).get("base_url")
        assert cfg["embedding"]["model"] == "qwen3-embedding:0.6b"
    finally:
        cfgmod._config = old


def test_load_config_llm_without_api_key_still_raises(tmp_path):
    old = cfgmod._config
    try:
        p = _write(tmp_path, (
            "skill_dir: ~/.xskill/skill\n"
            "llm:\n  base_url: http://x/v1\n  model: m\n"
            "embedding:\n  base_url: http://127.0.0.1:11434/v1\n"
            "  model: qwen3-embedding:0.6b\n  api_key: ollama\n"
        ))
        with pytest.raises(KeyError, match="llm.api_key"):
            cfgmod.load_config(p)
    finally:
        cfgmod._config = old


def test_server_llm_enabled_modes():
    from xskill.config import server_llm_enabled
    assert server_llm_enabled({}) is True
    assert server_llm_enabled({"ai_on_clients": True}) is False
    assert server_llm_enabled({"ai_on_clients": True, "ai_fallback": False}) is False
    assert server_llm_enabled({"ai_on_clients": True, "ai_fallback": True}) is True
