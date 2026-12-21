"""active_window.py — окно активности ИИ-воркеров клиента.

Защита от непреднамеренного расхода токенов: вне заданного окна клиент не
принимает и не обрабатывает ИИ-задачи (split/edit/cluster/generate/desc_opt).
Окно задаётся в ``~/.xskill/client.yaml`` (локальное время машины):

    active_window:
      enabled: true
      start: "09:00"
      end: "21:00"
      days: [mon, tue, wed, thu, fri, sat, sun]   # опционально

Поддерживается переход через полночь (start > end, например 22:00–08:00).
Если секции нет / enabled: false → ограничений нет (24/7). При некорректной
конфигурации включённого окна используется fail-closed (воркеры не работают)
с явным предупреждением в логе.
"""
from __future__ import annotations

import logging
import re
import threading
from datetime import datetime
from pathlib import Path
from typing import Optional

logger = logging.getLogger("xskill.team.client.active_window")

DAY_NAMES = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_TIME_RE = re.compile(r"^\s*(\d{1,2}):(\d{2})\s*$")


def _now() -> datetime:
    return datetime.now()


def _parse_hhmm(value: object, field: str) -> int:
    if not isinstance(value, str):
        raise ValueError(f"{field} должен быть строкой HH:MM")
    m = _TIME_RE.match(value)
    if not m:
        raise ValueError(f"{field}={value!r} — ожидается HH:MM")
    hours, minutes = int(m.group(1)), int(m.group(2))
    if not (0 <= hours <= 23 and 0 <= minutes <= 59):
        raise ValueError(f"{field}={value!r} вне диапазона")
    return hours * 60 + minutes


def _parse_days(value: object) -> set[int]:
    if value is None:
        return set(range(7))
    if not isinstance(value, (list, tuple)) or not value:
        raise ValueError("days должен быть непустым списком (mon..sun или 0..6)")
    out: set[int] = set()
    for item in value:
        if isinstance(item, bool):
            raise ValueError(f"некорректный день: {item!r}")
        if isinstance(item, int):
            if not (0 <= item <= 6):
                raise ValueError(f"день вне 0..6: {item!r}")
            out.add(item)
            continue
        text = str(item).strip().lower()
        if text in DAY_NAMES:
            out.add(DAY_NAMES.index(text))
            continue
        if text[:3] in DAY_NAMES:
            out.add(DAY_NAMES.index(text[:3]))
            continue
        raise ValueError(f"неизвестный день недели: {item!r}")
    return out


def load_active_window(xskill_home: Path) -> Optional[dict]:
    """Прочитать ``active_window`` из client.yaml. None = ограничений нет."""
    p = Path(xskill_home) / "client.yaml"
    if not p.is_file():
        return None
    try:
        import yaml
        cfg = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except Exception:
        logger.warning("active_window: не удалось прочитать %s", p, exc_info=True)
        return None
    raw = cfg.get("active_window")
    if not isinstance(raw, dict) or not raw.get("enabled", False):
        return None
    try:
        start = _parse_hhmm(raw.get("start", "09:00"), "start")
        end = _parse_hhmm(raw.get("end", "21:00"), "end")
        days = _parse_days(raw.get("days"))
    except Exception as err:  # noqa: BLE001
        logger.warning(
            "active_window: некорректная конфигурация (%s) — ИИ-воркеры "
            "остановлены (fail-closed); исправьте client.yaml", err)
        return {"enabled": True, "invalid": True, "error": str(err)}
    return {
        "enabled": True,
        "start": start,
        "end": end,
        "days": sorted(days),
        "invalid": False,
    }


def _fmt_minutes(value: int) -> str:
    return f"{value // 60:02d}:{value % 60:02d}"


def describe_window(window: Optional[dict]) -> str:
    if not window or not window.get("enabled"):
        return "24/7 (active_window выключено)"
    if window.get("invalid"):
        return f"некорректное окно ({window.get('error', '?')}) — ИИ-воркеры остановлены"
    days = list(window.get("days") or [])
    if len(days) == 7:
        days_txt = "ежедневно"
    else:
        days_txt = ",".join(DAY_NAMES[d] for d in days if 0 <= d < 7)
    return (f"{_fmt_minutes(int(window['start']))}–"
            f"{_fmt_minutes(int(window['end']))} ({days_txt}, локальное время)")


def is_active(window: Optional[dict], now: Optional[datetime] = None) -> bool:
    if not window or not window.get("enabled", False):
        return True
    if window.get("invalid"):
        return False
    current = now if now is not None else _now()
    if current.weekday() not in (window.get("days") or range(7)):
        return False
    minute = current.hour * 60 + current.minute
    start = int(window["start"])
    end = int(window["end"])
    if start == end:
        return True
    if start < end:
        return start <= minute < end
    return minute >= start or minute < end


class ActiveWindowGate:
    """Гейт с однократным логом паузы/возобновления для компонента."""

    def __init__(self, window: Optional[dict], component: str):
        self.window = window
        self.component = component
        self._paused_logged = False
        self._lock = threading.Lock()

    def active(self) -> bool:
        ok = is_active(self.window)
        with self._lock:
            if not ok and not self._paused_logged:
                self._paused_logged = True
                logger.info(
                    "%s: вне окна активности (%s) — ИИ-задачи не берутся и "
                    "LLM не вызывается, токены не расходуются",
                    self.component, describe_window(self.window))
            elif ok and self._paused_logged:
                self._paused_logged = False
                logger.info(
                    "%s: окно активности открыто (%s) — возобновляем работу",
                    self.component, describe_window(self.window))
        return ok
