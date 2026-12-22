"""
types.py — SDK dataclass 集中地
═══════════════════════════════════════
所有跨模块共享的 dataclass。**只放数据，不放行为。**
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Optional

if TYPE_CHECKING:  # Чтобы избежать циклического import
    from xskill.skill.skill import Skill
    from xskill.pipeline.trajectory import Trajectory


# ─── Registry / Watch ─────────────────────────────────────────────
@dataclass
class WatchDir:
    id: int
    path: Path
    label: str
    auto_index: bool
    traj_count: int
    indexed_count: int
    # Метка источника: ``manual`` = пользователь вручную выполнил ``xskill registry add``; другие, например
    # ``claude_code`` = мостовой каталог, автоматически detect+register при запуске ``xskill serve``.
    # При одновременном использовании codex / opencode различие и агрегация — по этому полю.
    ecosystem: str = "manual"


# ─── Search ───────────────────────────────────────────────────────
@dataclass
class SkillHit:
    skill: "Skill"
    similarity: float


@dataclass
class TrajectoryHit:
    trajectory: "Trajectory"
    similarity: float


# ─── Skill candidates ─────────────────────────────────────────────
@dataclass
class Candidate:
    pattern: str
    kind: Literal["step", "warning", "decision_branch"]
    attach_to: Optional[str]
    supporting_trajs: list[str]
    first_seen: Optional[date]
    promoted: bool


# ─── UX Score ─────────────────────────────────────────────────────
@dataclass
class UxScoreResult:
    scored: bool                      # False = уже существует (идемпотентный пропуск)
    score: Optional[int]              # 1-10
    reasons: str
    decision: dict                    # вывод canary.check_and_decide
