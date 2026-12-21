"""Тесты атрибуции LLM-токенов по стадиям пайплайна (use_step, фаза 3).

Дизайн: docs/dev-plan/client-side-split-design.md §8 Observability.

До фазы 3 в ledger все вызовы падали в step='llm' — экономию от переноса
split на клиент было не измерить. Теперь стадии обёрнуты use_step()
(atom_split / atom_cluster / skill_edit / desc_opt / generate), а
current_step() читается в момент записи в ledger.
"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import Mock

import pytest

from xskill.pipeline.atom import AtomTask, AtomTaskStore
from xskill.pipeline.runner import process_atom_task
from xskill.usage import current_step, use_step
from tests.test_atom_task_store import _FakeEmbed


# ── сам use_step ───────────────────────────────────────────────────

def test_use_step_default_and_nested():
    assert current_step() == "llm"
    with use_step("atom_split"):
        assert current_step() == "atom_split"
        with use_step("atom_cluster"):
            assert current_step() == "atom_cluster"
        assert current_step() == "atom_split"
    assert current_step() == "llm"


def test_use_step_resets_on_exception():
    with pytest.raises(RuntimeError):
        with use_step("skill_edit"):
            assert current_step() == "skill_edit"
            raise RuntimeError("boom")
    assert current_step() == "llm"


# ── atom_cluster: process_atom_task атрибутирует вызовы ────────────

class _CapturingClusterStub:
    """Stub cluster-агента: запоминает current_step() внутри run()."""
    seen_steps: list[str] = []

    def __init__(self, *, instructions, tools):
        self.tools = tools

    def run(self, user_msg, **kw):
        _CapturingClusterStub.seen_steps.append(current_step())
        for fn in self.tools:
            name = getattr(fn, "__name__", None) or getattr(fn, "name", "")
            if name == "new_skill_folder":
                entry = fn if callable(fn) else fn.entrypoint
                entry("attr-skill", "stub")
        class _R:
            content = "ok"
        return _R()


def _seed_atom(store: AtomTaskStore) -> AtomTask:
    atom = AtomTask(
        atom_id="atom_x_0001", traj_id="x",
        offset_start=0, offset_end=10,
        intent="настроить деплой", summary="сделал",
        tags=["deploy"], used_skills=[], ux_score=7,
        pre_atom_id=None, post_atom_id=None,
        context_prefix="", raw_segment="",
    )
    store.save(atom)
    return atom


def test_process_atom_task_attributes_cluster(tmp_path, monkeypatch):
    from xskill.pipeline import registry

    _CapturingClusterStub.seen_steps = []
    skill_dir = tmp_path / "skill"; skill_dir.mkdir()
    store_root = tmp_path / "cc-sessions"; store_root.mkdir()
    instance_db = tmp_path / "instance" / "registry.db"
    monkeypatch.setattr(registry, "get_registry_db_path",
                        Mock(return_value=tmp_path / "global" / "registry.db"))
    store = AtomTaskStore(root=store_root)
    atom = _seed_atom(store)
    store.rebuild_vector_index(_FakeEmbed())

    process_atom_task(
        atom_id=atom.atom_id,
        config={"llm": {"base_url": "test://", "model": "stub", "api_key": "k"}},
        skill_dir=skill_dir, store=store,
        embed_client=_FakeEmbed(),
        agno_agent_factory=lambda **kw: _CapturingClusterStub(**kw),
        db_path=instance_db,
    )
    assert _CapturingClusterStub.seen_steps == ["atom_cluster"]
    # после возврата — дефолт восстановлен
    assert current_step() == "llm"


# ── desc_opt: обёртка вокруг optimize_description ─────────────────

def test_desc_opt_attributed(tmp_path, monkeypatch):
    from xskill.agents import agent_tools
    import xskill.skill.description_opt as desc_mod
    import xskill.utils.llm as llm_mod

    seen: list[str] = []

    def fake_opt(*args, **kwargs):
        seen.append(current_step())

    monkeypatch.setattr(llm_mod, "create_llm_client", lambda *a, **k: object())
    monkeypatch.setattr(llm_mod, "create_embed_client", lambda *a, **k: object())
    monkeypatch.setattr(desc_mod, "optimize_description", fake_opt)

    ctx = agent_tools.AgentToolContext(
        configured=True,
        config={"skill_opt": {"enabled": True}},
        atom_skill_dir=tmp_path,
    )
    token = agent_tools.bind_agent_tool_context(ctx)
    try:
        agent_tools._run_description_optimization(tmp_path, "slug")
    finally:
        agent_tools.reset_agent_tool_context(token)

    assert seen == ["desc_opt"]
    assert current_step() == "llm"