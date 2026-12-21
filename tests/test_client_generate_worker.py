"""Тесты клиентского GenerateWorker (client-side generate-jobs, этап 4)."""
from __future__ import annotations

import json

from xskill.team.client.generate_worker import (
    GenerateWorker, load_generate_config)


def _write_cfg(tmp_path, text):
    (tmp_path / "client.yaml").write_text(text, encoding="utf-8")


def test_load_generate_config(tmp_path):
    assert load_generate_config(tmp_path) is None
    _write_cfg(tmp_path,
               "split:\n  llm:\n    base_url: http://x/v1\n    model: m\n"
               "    api_key: k\n  rate_limit: {max_inflight: 1}\n"
               "generate:\n  enabled: true\n  workers: 1\n")
    cfg = load_generate_config(tmp_path)
    assert cfg is not None
    assert cfg["llm"]["model"] == "m"
    assert cfg["rate_limit"]["max_inflight"] == 1


class _Resp:
    def __init__(self, status=200, data=None):
        self.status_code = status
        self._data = data or {}
        self.text = json.dumps(self._data)

    def json(self):
        return self._data


class _FakeHttp:
    def __init__(self, job):
        self.job = job
        self.calls = []

    def post(self, path, headers=None, json=None):  # noqa: A002
        self.calls.append((path, json))
        if path.endswith("/release"):
            return _Resp(200, {"released": 0})
        if path.endswith("/claim"):
            return _Resp(200, {"job": self.job})
        return _Resp(200, {"ok": True})


def _job():
    return {"job_id": "g1", "user_id": "a-krasnov",
            "instruction": "сделай навык", "preferred_names": [],
            "skills": {"existing-skill": {"SKILL.md": "---\nname: existing-skill\ndescription: d\n---\n# x\n"}}}


def test_generate_worker_tick_complete(tmp_path):
    http = _FakeHttp(_job())
    w = GenerateWorker(tmp_path, {"llm": {"base_url": "x", "model": "m", "api_key": "k"}},
                       http=http, headers_fn=lambda: {"H": "1"})
    w._run_job = lambda job: {
        "skills": {"gen-skill": {"files": {"SKILL.md": "x"}, "message": "m"}},
        "log": "log tail"}
    assert w.tick() is True
    paths = [c[0] for c in http.calls]
    assert any(p.endswith("/generate-jobs/claim") for p in paths)
    assert paths[-1].endswith("/generate-jobs/g1/complete")
    assert http.calls[-1][1]["skills"]["gen-skill"]["files"]["SKILL.md"] == "x"
    assert http.calls[-1][1]["log"] == "log tail"


def test_generate_worker_failure_sends_fail(tmp_path):
    http = _FakeHttp(_job())
    w = GenerateWorker(tmp_path, {"llm": {"base_url": "x", "model": "m", "api_key": "k"}},
                       http=http, headers_fn=lambda: {})
    def boom(job):
        raise RuntimeError("agent failed")
    w._run_job = boom
    assert w.tick() is False
    assert http.calls[-1][0].endswith("/generate-jobs/g1/fail")
    assert "agent failed" in http.calls[-1][1]["reason"]


class _FakeGetHttp:
    def __init__(self):
        self.calls = []

    def get(self, path, params=None, headers=None):
        self.calls.append((path, params))
        if path.endswith("/trajectories/search"):
            if (params or {}).get("cards"):
                return _Resp(200, {"text": "CARD-TEXT"})
            return _Resp(200, {"results": [
                {"traj_id": "traj_x", "line": 3, "snippet": "hit",
                 "hit_count": 1, "context": []}], "meta": {"total": 1}})
        if path.endswith("/trajectories/read"):
            return _Resp(200, {"result": {"offset_start": 1, "total_lines": 10,
                                          "text": "line one\nline two\n"}})
        if path.endswith("/atoms/search"):
            return _Resp(200, {"results": [
                {"atom_id": "atom_1", "traj_id": "traj_x",
                 "offset_start": 1, "offset_end": 3, "intent": "i", "summary": "s"}]})
        return _Resp(200, {})


def test_proxy_traj_tools_and_read_gate(tmp_path):
    from xskill.agents import agent_tools
    from xskill.team.client import generate_worker as GW
    ctx = agent_tools.create_agent_tool_context(
        skill_dir=tmp_path, data_dir=tmp_path,
        config={"llm": {}}, atom_skill_dir=tmp_path,
        wiki_root=tmp_path / "wiki", generate_user_id="u",
    )
    (tmp_path / "wiki").mkdir()
    agent_tools.reset_generate_session()
    token = agent_tools.bind_agent_tool_context(ctx)
    pto = GW._PROXY_CTX.set({"http": _FakeGetHttp(), "headers": {}})
    try:
        res = GW.gen_traj_search.entrypoint("deploy")
        assert "traj_x" in res and "hit" in res
        cards = GW.gen_traj_cards.entrypoint(["traj_x"])
        assert cards == "CARD-TEXT"
        at = GW.gen_atom_search.entrypoint("deploy")
        assert "atom_1" in at
        rd = GW.gen_read_traj.entrypoint("traj_x", offset=1, limit=2)
        assert "1| line one" in rd and "2| line two" in rd
        assert "traj_x" in agent_tools.generate_read_traj_ids()
    finally:
        GW._PROXY_CTX.reset(pto)
        agent_tools.reset_agent_tool_context(token)
