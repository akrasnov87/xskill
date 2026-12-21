"""Тесты клиентского ClusterWorker (client-side cluster-jobs, этап 1)."""
from __future__ import annotations

import json

from xskill.team.client.cluster_worker import ClusterWorker, load_cluster_config


def _write_cfg(tmp_path, text):
    (tmp_path / "client.yaml").write_text(text, encoding="utf-8")


def test_load_cluster_config_disabled_or_missing(tmp_path):
    assert load_cluster_config(tmp_path) is None
    _write_cfg(tmp_path, "split:\n  llm: {base_url: http://x/v1, model: m, api_key: k}\n"
                         "cluster:\n  enabled: false\n")
    assert load_cluster_config(tmp_path) is None


def test_load_cluster_config_falls_back_to_split_llm_and_rate(tmp_path):
    _write_cfg(tmp_path,
               "split:\n  llm:\n    base_url: http://x/v1\n    model: m\n"
               "    api_key: k\n  rate_limit: {max_inflight: 1}\n"
               "cluster:\n  enabled: true\n  workers: 2\n")
    cfg = load_cluster_config(tmp_path)
    assert cfg is not None
    assert cfg["llm"]["model"] == "m"
    assert cfg["llm"]["api_key"] == "k"
    assert cfg["rate_limit"]["max_inflight"] == 1
    assert cfg["workers"] == 2


def test_load_cluster_config_requires_llm(tmp_path):
    _write_cfg(tmp_path, "cluster:\n  enabled: true\n")
    assert load_cluster_config(tmp_path) is None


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


class _FakeLLM:
    def __init__(self, replies):
        if isinstance(replies, str):
            replies = [replies]
        self.replies = list(replies)
        self.prompts = []

    def chat(self, prompt, system=""):
        self.prompts.append(prompt)
        return self.replies.pop(0)


def _job():
    return {
        "job_id": "j1",
        "catalog": "- fix-foo[baby]: Починить foo\n",
        "catalog_version": "abc",
        "atoms": [
            {"atom_id": "atom_traj_x_0001", "traj_id": "traj_x",
             "intent": "настроить", "summary": "сделал", "tags": ["deploy"],
             "used_skills": [], "ux_score": 8,
             "raw_segment": "текст атома " * 50},
        ],
    }


def test_cluster_worker_tick_claim_complete(tmp_path):
    http = _FakeHttp(_job())
    w = ClusterWorker(tmp_path, {"llm": {"base_url": "x", "model": "m", "api_key": "k"}},
                      http=http, headers_fn=lambda: {"H": "1"})
    reply = json.dumps({"decisions": [
        {"atom_id": "atom_traj_x_0001", "action": "add_candidates",
         "skill_name": "fix-foo", "weightscore": 8, "note": "n"},
    ]})
    w._llm = _FakeLLM(reply)
    assert w.tick() is True
    paths = [c[0] for c in http.calls]
    assert any(p.endswith("/cluster-jobs/claim") for p in paths)
    assert paths[-1].endswith("/cluster-jobs/j1/complete")
    body = http.calls[-1][1]
    assert body["decisions"][0]["skill_name"] == "fix-foo"
    prompt = w._llm.prompts[0]
    assert "fix-foo" in prompt and "atom_traj_x_0001" in prompt


def test_cluster_worker_invalid_json_retries_then_fails(tmp_path):
    http = _FakeHttp(_job())
    w = ClusterWorker(tmp_path, {"llm": {"base_url": "x", "model": "m", "api_key": "k"}},
                      http=http, headers_fn=lambda: {})
    w._llm = _FakeLLM(["не json", "тоже не json"])
    assert w.tick() is False
    assert len(w._llm.prompts) == 2
    assert "ВАЖНО (повтор)" in w._llm.prompts[1]
    assert http.calls[-1][0].endswith("/cluster-jobs/j1/fail")


def test_cluster_worker_llm_error_sends_fail(tmp_path):
    http = _FakeHttp(_job())
    w = ClusterWorker(tmp_path, {"llm": {"base_url": "x", "model": "m", "api_key": "k"}},
                      http=http, headers_fn=lambda: {})

    class _Boom:
        def chat(self, prompt, system=""):
            raise RuntimeError("llm down")

    w._llm = _Boom()
    assert w.tick() is False
    assert http.calls[-1][0].endswith("/cluster-jobs/j1/fail")
    assert "llm down" in http.calls[-1][1]["reason"]


def test_cluster_worker_no_job_returns_false(tmp_path):
    http = _FakeHttp(None)
    w = ClusterWorker(tmp_path, {"llm": {"base_url": "x", "model": "m", "api_key": "k"}},
                      http=http, headers_fn=lambda: {})
    assert w.tick() is False


def test_cluster_worker_prompt_caps_excerpt(tmp_path):
    job = _job()
    job["atoms"][0]["raw_segment"] = "x" * 10000
    w = ClusterWorker(tmp_path, {"llm": {"base_url": "x", "model": "m", "api_key": "k"},
                                 "atom_chars": 100},
                      http=_FakeHttp(job), headers_fn=lambda: {})
    prompt = w._build_prompt(job)
    assert "x" * 101 not in prompt
    assert "x" * 100 in prompt
