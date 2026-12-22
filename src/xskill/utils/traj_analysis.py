"""
utils/traj_analysis.py — 从轨迹文本片段做分析式指标（不靠埋点）
================================================================

看板要每个版本 atom 的"平均工具调用次数"和"token 消耗量"。这些**不另埋点**，
直接从轨迹文本算：bridged 轨迹里每次工具调用都渲染成 ``## Tool Call: <tool>``
段（CC / opencode / ngagent 同构），数一下即可；token 用字符数估算。

纯函数、无副作用、给定输入必出同结果——确定性，方便单测断言。
"""
from __future__ import annotations

import re

# ``## Tool Call`` в начале строки (допускается далее ``: <tool>`` или ` [ERROR]`). Рендеринг во всех экосистемах одинаков.
_TOOL_CALL_RE = re.compile(r"^##\s+Tool Call\b", re.MULTILINE)

# Грубый коэффициент оценки токенов: для английского/кода около 4 символа/token, для китайского плотнее. Берём 4 как общее приближение —
# дашборду нужен «относительный тренд между версиями», точность абсолютных значений не важна.
_CHARS_PER_TOKEN = 4


def count_tool_calls(segment: str) -> int:
    """数一段轨迹文本里的工具调用次数（``## Tool Call`` 段计数）。"""
    if not segment:
        return 0
    return len(_TOOL_CALL_RE.findall(segment))


def estimate_tokens(segment: str) -> int:
    """按字符数粗估 token 消耗量（``len // 4``）。"""
    if not segment:
        return 0
    return len(segment) // _CHARS_PER_TOKEN


def analyze_segment(segment: str) -> dict:
    """一段轨迹文本 → ``{"tool_calls": N, "est_tokens": M, "chars": C}``。"""
    return {
        "tool_calls": count_tool_calls(segment),
        "est_tokens": estimate_tokens(segment),
        "chars": len(segment or ""),
    }
