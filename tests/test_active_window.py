"""Тесты защиты «окно активности» ИИ-воркеров клиента."""
from __future__ import annotations

import json
from datetime import datetime

from xskill.team.client import active_window as AW


def _write_cfg(tmp_path, text):
    (tmp_path / "client.yaml").write_text(text, encoding="utf-8")


def test_window_disabled_or_missing(tmp_path):
    assert AW.load_active_window(tmp_path) is None
    _write_cfg(tmp_path, "split: {enabled: true}\n")
    assert AW.load_active_window(tmp_path) is None
    _write_cfg(tmp_path, "active_window:\n  enabled: false\n  start: '09:00'\n  end: '21:00'\n")
    assert AW.load_active_window(tmp_path) is None
    assert AW.is_active(None) is True


def test_window_bounds_and_overnight_and_days(tmp_path):
    _write_cfg(tmp_path,
               "active_window:\n  enabled: true\n  start: '09:00'\n  end: '21:00'\n")
    win = AW.load_active_window(tmp_path)
    assert AW.is_active(win, datetime(2026, 12, 21, 10, 0)) is True
    assert AW.is_active(win, datetime(2026, 12, 21, 8, 59)) is False
    assert AW.is_active(win, datetime(2026, 12, 21, 21, 0)) is False
    assert AW.is_active(win, datetime(2026, 12, 21, 20, 59)) is True

    _write_cfg(tmp_path,
               "active_window:\n  enabled: true\n  start: '22:00'\n  end: '08:00'\n"
               "  days: [sat, sun]\n")
    win = AW.load_active_window(tmp_path)
    # 2026-12-20 — воскресенье
    assert AW.is_active(win, datetime(2026, 12, 20, 23, 0)) is True
    assert AW.is_active(win, datetime(2026, 12, 20, 7, 59)) is True
    assert AW.is_active(win, datetime(2026, 12, 20, 12, 0)) is False
    # понедельник — не в days
    assert AW.is_active(win, datetime(2026, 12, 21, 23, 0)) is False
    assert "sat,sun" in AW.describe_window(win)


def test_window_invalid_fail_closed(tmp_path):
    _write_cfg(tmp_path,
               "active_window:\n  enabled: true\n  start: '25:99'\n  end: '21:00'\n")
    win = AW.load_active_window(tmp_path)
    assert win["invalid"] is True
    assert AW.is_active(win, datetime(2026, 12, 21, 12, 0)) is False


def test_edit_worker_does_not_claim_outside_window(tmp_path, monkeypatch):
    _write_cfg(tmp_path,
               "active_window:\n  enabled: true\n  start: '09:00'\n  end: '21:00'\n")
    monkeypatch.setattr(AW, "_now", lambda: datetime(2026, 12, 21, 3, 0))
    from xskill.team.client.edit_worker import EditWorker

    class _NoHttp:
        def post(self, *a, **k):
            raise AssertionError("вне окна активности HTTP/LLM не должны вызываться")

    w = EditWorker(tmp_path, {"llm": {"base_url": "x", "model": "m", "api_key": "k"}},
                   http=_NoHttp(), headers_fn=lambda: {})
    assert w.tick() is False
