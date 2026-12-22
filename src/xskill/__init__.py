"""xskill — 从 AI Agent 执行轨迹自动蒸馏可复用 Skill。

公开 SDK：
    from xskill import XSkill, Skill, Trajectory
    from xskill.types import (
        WatchDir, SkillHit, TrajectoryHit,
        Candidate, UxScoreResult,
    )

进阶（少数场景，例如单测直接拿子系统）：
    from xskill import Registry, SkillRepo
"""

from __future__ import annotations

# Единственный источник правды для версии — генерируемый setuptools_scm файл _version.py (от git tag).
# В пакете установки _version.py есть всегда; из checkout исходников — fallback, если сборки ещё не было.
try:
    from xskill._version import __version__
except ImportError:  # Дерево исходников без сборки
    __version__ = "0.0.0+unknown"

# Публичный верхний уровень: 3 основных класса
from xskill.core import XSkill
from xskill.skill.skill import Skill
from xskill.pipeline.trajectory import Trajectory

# Продвинутый уровень: классы подсистем (не обязательно частое использование)
from xskill.pipeline.registry import Registry
from xskill.skill.repo import SkillRepo

__all__ = [
    "XSkill", "Skill", "Trajectory",
    "Registry", "SkillRepo",
]
