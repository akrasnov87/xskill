"""Тесты клиентского split'а (фаза 2): splitter + маршрутизация загрузки.

Дизайн: docs/dev-plan/client-side-split-design.md
LLM не дёргаем: TaskAgent подменяется фикстурами.
"""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

import pytest

from xskill.team.client.splitter import (
    ClientSplitter, SplitState, load_split_config)
from xskill.team.shared.protocol import AtomDTO

CFG = {
    "enabled": True,
    "llm": {"base_url": "http://llm.test/v1", "model": "test-model",
            "api_key": "sk-test"},
}


def _sha(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


@pytest.fixture
def splitter(tmp_path):
    sp = ClientSplitter(tmp_path, dict(CFG))
    return sp


# ── load_split_config ─────────────────────────────────────────────

def test_load_config_missing_file(tmp_path):
    assert load_split_config(tmp_path) is None


def test_load_config_disabled(tmp_path):
    (tmp_path / "client.yaml").write_text("split:\n  enabled: false\n")
    assert load_split_config(tmp_path) is None


def test_load_config_incomplete_llm(tmp_path):
    (tmp_path / "client.yaml").write_text(
        "split:\n  enabled: true\n  llm:\n    base_url: http://x/v1\n")
    assert load_split_config(tmp_path) is None


def test_load_config_full(tmp_path):
    (tmp_path / "client.yaml").write_text(
        "split:\n  enabled: true\n  llm:\n    base_url: http://x/v1\n"
        "    model: m\n    api_key: k\n")
    cfg = load_split_config(tmp_path)
    assert cfg is not None and cfg["llm"]["model"] == "m"


# ── route(): машина состояний ─────────────────────────────────────

def test_route_fresh_defers_and_submits(splitter):
    kind, atoms = splitter.route("traj_x", "sha1", content="a\nb\n")
    assert kind == "defer" and atoms == []
    st = splitter.load_state("traj_x")
    assert st is not None and st.first_seen_ts > 0
    assert "traj_x" in splitter._inflight or not splitter._q.empty()


def test_route_ready_when_done_and_fresh(splitter, tmp_path):
    # кладём атомы в зеркало + state done
    from xskill.pipeline.atom import AtomTask, AtomTaskStore
    store = AtomTaskStore(splitter.mirror_root)
    store.save_many([AtomTask(
        atom_id="atom_traj_x_0001", traj_id="traj_x",
        offset_start=1, offset_end=3, intent="i", summary="s")])
    splitter.save_state(SplitState(traj_id="traj_x", status="done",
                                   content_sha256="sha1"))
    kind, atoms = splitter.route("traj_x", "sha1", content="a\nb\n")
    assert kind == "ready"
    assert len(atoms) == 1 and isinstance(atoms[0], AtomDTO)
    assert atoms[0].atom_id == "atom_traj_x_0001"
    assert atoms[0].raw_segment == ""   # сервер дорисует из траектории


def test_route_failed_same_sha_is_fallback(splitter):
    splitter.save_state(SplitState(traj_id="traj_x", status="failed",
                                   content_sha256="sha1",
                                   first_seen_ts=time.time()))
    kind, atoms = splitter.route("traj_x", "sha1")
    assert kind == "fallback" and atoms == []


def test_route_failed_new_sha_resubmits(splitter):
    splitter.save_state(SplitState(traj_id="traj_x", status="failed",
                                   content_sha256="old",
                                   first_seen_ts=time.time()))
    kind, _ = splitter.route("traj_x", "new")
    assert kind == "defer"


def test_route_done_but_sha_changed_defers(splitter):
    splitter.save_state(SplitState(traj_id="traj_x", status="done",
                                   content_sha256="old",
                                   first_seen_ts=time.time()))
    kind, _ = splitter.route("traj_x", "new")
    assert kind == "defer"   #resume-сплит через очередь


def test_route_defer_timeout_expiry(splitter):
    old = time.time() - splitter.defer_timeout - 10
    splitter.save_state(SplitState(traj_id="traj_x", status="pending",
                                   content_sha256="", first_seen_ts=old))
    kind, _ = splitter.route("traj_x", "sha1")
    assert kind == "fallback"


def test_route_done_but_atoms_missing_resplits(splitter):
    # state=done, но атом-файлов нет (сбой диска) → не ready, а пересплит
    splitter.save_state(SplitState(traj_id="traj_x", status="done",
                                   content_sha256="sha1",
                                   first_seen_ts=time.time()))
    kind, _ = splitter.route("traj_x", "sha1")
    assert kind == "defer"


# ── _split_one(): зеркало + TaskAgent (фиктивный) ─────────────────

class _FakeAgent:
    """Подменяет TaskAgent: пишет 1 атом [1, total+1) через тот же store."""
    last_kwargs = None

    def __init__(self, **kwargs):
        _FakeAgent.last_kwargs = kwargs
        self.store = kwargs.get("store")

    def run(self, *, traj_id, traj_path):
        from xskill.pipeline.atom import AtomTask
        lines = traj_path.read_text(encoding="utf-8").splitlines()
        total = len(lines)
        self.store.save_many([AtomTask(
            atom_id=f"atom_{traj_id}_0001", traj_id=traj_id,
            offset_start=1, offset_end=total + 1,
            intent="настроить", summary="сделал")])
        return [AtomTask(atom_id="x", traj_id=traj_id, offset_start=1,
                         offset_end=2, intent="i", summary="s")]


def test_split_one_writes_mirror_sidecar_and_state(splitter, monkeypatch):
    # подменяем класс внутри модуля splitter (импорт отложенный — правим атрибут)
    import xskill.agents.task_agent as ta_mod
    monkeypatch.setattr(ta_mod, "TaskAgent", _FakeAgent)

    content = "строка1\nстрока2\n\x0cконтрольный\n"
    splitter._split_one("traj_m", _sha(content), content, "qwen4")

    mirror_md = splitter.mirror_root / "traj_m.md"
    assert mirror_md.is_file()
    text = mirror_md.read_text(encoding="utf-8")
    assert "\x0c" not in text                      # sanitize срезал control
    assert text == "строка1\nстрока2\nконтрольный\n"
    sidecar = json.loads((splitter.mirror_root / "traj_m.json").read_text())
    assert sidecar["model"] == "qwen4"
    st = splitter.load_state("traj_m")
    assert st.status == "done" and st.atom_count == 1
    assert (splitter.mirror_root / "traj_m" / "tasks"
            / "atom_traj_m_0001.json").is_file()
    assert _FakeAgent.last_kwargs["traj_root"] == splitter.mirror_root


def test_split_one_reset_on_shrink(splitter, monkeypatch):
    import xskill.agents.task_agent as ta_mod
    from xskill.pipeline.atom import AtomTask, AtomTaskStore
    monkeypatch.setattr(ta_mod, "TaskAgent", _FakeAgent)

    # «старый» сплит: атомы до строки 20
    store = AtomTaskStore(splitter.mirror_root)
    store.save_many([AtomTask(atom_id="atom_traj_s_0001", traj_id="traj_s",
                              offset_start=1, offset_end=20,
                              intent="i", summary="s")])
    # новый контент меньше → сброс + пересплит с нуля
    content = "a\nb\n"
    splitter._split_one("traj_s", _sha(content), content, "")
    tasks = splitter.mirror_root / "traj_s" / "tasks"
    names = sorted(p.name for p in tasks.glob("atom_*.json"))
    assert names == ["atom_traj_s_0001.json"]        # перезаписан, не склеен
    data = json.loads(tasks.joinpath(names[0]).read_text(encoding="utf-8"))
    assert data["offset_end"] == 3                   # [1, 2+1) нового файла


def test_split_one_marks_failed_on_error(splitter, monkeypatch):
    import xskill.agents.task_agent as ta_mod

    class _Boom:
        def __init__(self, **kw): pass
        def run(self, **kw): raise RuntimeError("llm down")

    monkeypatch.setattr(ta_mod, "TaskAgent", _Boom)
    with pytest.raises(RuntimeError):
        splitter._split_one("traj_e", "sha", "a\n", "")
    st = splitter.load_state("traj_e")
    assert st.status == "in_progress"   # _split_one кинул до записи failed;
                                        # статус failed ставит воркер-обёртка


def test_worker_loop_marks_failed(splitter, monkeypatch):
    import xskill.agents.task_agent as ta_mod

    class _Boom:
        def __init__(self, **kw): pass
        def run(self, **kw): raise RuntimeError("llm down")

    monkeypatch.setattr(ta_mod, "TaskAgent", _Boom)
    splitter.start()
    splitter.submit("traj_w", "sha", "a\n", "")
    deadline = time.time() + 5
    while time.time() < deadline:
        st = splitter.load_state("traj_w")
        if st and st.status == "failed":
            break
        time.sleep(0.05)
    splitter.stop()
    st = splitter.load_state("traj_w")
    assert st.status == "failed" and "llm down" in st.error


# ── load_atoms_dto ────────────────────────────────────────────────

def test_load_atoms_dto_empty_when_no_atoms(splitter):
    assert splitter.load_atoms_dto("traj_none") is None


def test_load_atoms_dto_fields(splitter):
    from xskill.pipeline.atom import AtomTask, AtomTaskStore
    store = AtomTaskStore(splitter.mirror_root)
    store.save_many([
        AtomTask(atom_id="atom_traj_d_0001", traj_id="traj_d",
                 offset_start=1, offset_end=2, intent="первый",
                 summary="s1", tags=["t"], raw_segment="полный текст",
                 ux_score=7),
        AtomTask(atom_id="atom_traj_d_0002", traj_id="traj_d",
                 offset_start=2, offset_end=4, intent="второй", summary="s2"),
    ])
    dtos = splitter.load_atoms_dto("traj_d")
    assert [d.atom_id for d in dtos] == ["atom_traj_d_0001", "atom_traj_d_0002"]
    assert all(d.raw_segment == "" for d in dtos)   # сервер дорисует сам
    assert dtos[0].ux_score == 7 and dtos[1].ux_score is None

# ── client-side cluster v1: routing proposals ─────────────────────

def test_parse_proposals_json_variants():
    from xskill.team.client.splitter import _parse_proposals_json
    d = _parse_proposals_json('```json\n{"a": [{"skill_name": "s", "weightscore": 7}]}\n```')
    assert d["a"][0]["skill_name"] == "s"
    assert _parse_proposals_json("не json") == {}
    assert _parse_proposals_json("") == {}
    d2 = _parse_proposals_json('вот ответ: {"a": []} спасибо')
    assert d2 == {"a": []}


def test_update_catalog_writes_file(splitter):
    splitter.update_catalog("- fix-foo[main]: описание")
    p = splitter._catalog_path()
    assert p.is_file() and "fix-foo" in p.read_text(encoding="utf-8")
    splitter.update_catalog("")   # пустой не затирает
    assert "fix-foo" in p.read_text(encoding="utf-8")


class _FakeRouterLLM:
    def __init__(self, reply):
        self.reply = reply
        self.calls = []

    def chat(self, prompt, system=""):
        self.calls.append(prompt)
        return self.reply


def test_propose_routing_and_dto_attachment(splitter, monkeypatch):
    from xskill.pipeline.atom import AtomTask, AtomTaskStore
    store = AtomTaskStore(splitter.mirror_root)
    store.save_many([AtomTask(
        atom_id="atom_traj_r_0001", traj_id="traj_r",
        offset_start=1, offset_end=3, intent="настроить деплой",
        summary="сделал", raw_segment="текст")])
    splitter.save_state(SplitState(traj_id="traj_r", status="done",
                                   content_sha256="sha1"))
    splitter.update_catalog("- fix-foo[main]: описание навыка")
    fake = _FakeRouterLLM(
        '{"atom_traj_r_0001": [{"skill_name": "fix-foo", "weightscore": 9, "note": "ok"}]}')
    monkeypatch.setattr(splitter, "_get_router_llm", lambda: fake)

    n = splitter._propose_routing("traj_r", store.list_by_traj("traj_r"))
    assert n == 1 and fake.calls and "fix-foo" in fake.calls[0]
    kind, atoms = splitter.route("traj_r", "sha1")
    assert kind == "ready"
    assert atoms[0].routing_proposals[0].skill_name == "fix-foo"
    assert atoms[0].routing_proposals[0].weightscore == 9


def test_propose_routing_no_catalog_skips(splitter):
    from xskill.pipeline.atom import AtomTask, AtomTaskStore
    store = AtomTaskStore(splitter.mirror_root)
    store.save_many([AtomTask(
        atom_id="atom_traj_n_0001", traj_id="traj_n",
        offset_start=1, offset_end=2, intent="i", summary="s")])
    # каталог не загружен → 0 предложений, без LLM-вызова
    assert splitter._propose_routing("traj_n", store.list_by_traj("traj_n")) == 0
    assert not splitter._proposals_path("traj_n").exists()


# ── guards: суточный бюджет токенов + срез промпта роутера ─────────

def test_today_token_spend_reads_local_ledger(tmp_path):
    import sqlite3, time as _t
    db = tmp_path / "registry.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE llm_usage (ts TEXT, step TEXT, total INT)")
    now = _t.strftime("%Y-%m-%d %H:%M:%S", _t.gmtime())
    con.executemany("INSERT INTO llm_usage VALUES (?,?,?)", [
        (now, "atom_split", 500),
        (now, "atom_router", 300),
        (now, "llm", 9999),            # чужие шаги не считаем
        ("2020-01-01 00:00:00", "atom_split", 7777),  # не сегодня
    ])
    con.commit(); con.close()
    sp = ClientSplitter(tmp_path, dict(CFG))
    assert sp._today_token_spend() == 800


def test_budget_exhausted_route_fallback(tmp_path, monkeypatch):
    sp = ClientSplitter(tmp_path, dict(CFG))
    sp.max_tokens_per_day = 1000
    monkeypatch.setattr(sp, "_today_token_spend", lambda: 1500)
    kind, atoms = sp.route("traj_b", "sha1", content="a\nb\n")
    assert kind == "fallback" and atoms == []


def test_budget_not_exhausted_under_limit(tmp_path, monkeypatch):
    sp = ClientSplitter(tmp_path, dict(CFG))
    sp.max_tokens_per_day = 1000
    monkeypatch.setattr(sp, "_today_token_spend", lambda: 10)
    kind, _ = sp.route("traj_b", "sha1", content="a\nb\n")
    assert kind == "defer"


def test_budget_zero_means_unlimited(tmp_path, monkeypatch):
    sp = ClientSplitter(tmp_path, dict(CFG))
    sp.max_tokens_per_day = 0
    monkeypatch.setattr(sp, "_today_token_spend", lambda: 10**12)
    kind, _ = sp.route("traj_b", "sha1", content="a\nb\n")
    assert kind == "defer"


def test_worker_marks_failed_on_budget(tmp_path, monkeypatch):
    sp = ClientSplitter(tmp_path, dict(CFG))
    sp.max_tokens_per_day = 1000
    monkeypatch.setattr(sp, "_today_token_spend", lambda: 5000)
    sp.start()
    try:
        sp.submit("traj_wb", "sha1", "a\nb\n", "")
        deadline = time.time() + 5
        while time.time() < deadline:
            st = sp.load_state("traj_wb")
            if st and st.status == "failed":
                break
            time.sleep(0.05)
        st = sp.load_state("traj_wb")
        assert st is not None and st.status == "failed"
        assert "budget" in st.error
        # после failed route уходит в fallback для того же sha
        kind, _ = sp.route("traj_wb", "sha1")
        assert kind == "fallback"
    finally:
        sp.stop()


def test_router_prompt_limits_atoms_and_excerpt(tmp_path, monkeypatch):
    from xskill.pipeline.atom import AtomTask, AtomTaskStore
    sp = ClientSplitter(tmp_path, dict(CFG))
    store = AtomTaskStore(sp.mirror_root)
    atoms = [AtomTask(
        atom_id=f"atom_traj_l_{i:04d}", traj_id="traj_l",
        offset_start=i, offset_end=i + 1, intent=f"i{i}", summary="s",
        raw_segment="x" * 2000) for i in range(1, 21)]
    store.save_many(atoms)
    sp.update_catalog("- fix-foo[main]: описание")
    captured = {}

    class _LLM:
        def chat(self, prompt, system=""):
            captured["prompt"] = prompt
            return "{}"

    monkeypatch.setattr(sp, "_get_router_llm", lambda: _LLM())
    sp._propose_routing("traj_l", store.list_by_traj("traj_l"))
    prompt = captured["prompt"]
    assert "atom_traj_l_0012" in prompt
    assert "atom_traj_l_0013" not in prompt      # атомы сверх лимита не в промпте
    assert "x" * 601 not in prompt               # фрагмент урезан до 600
    assert "x" * 600 in prompt
