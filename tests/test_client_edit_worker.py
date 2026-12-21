"""Тесты клиентского EditWorker (client-side edit-jobs v1)."""
from __future__ import annotations

import json

import pytest

from xskill.team.client.edit_worker import (
    EditWorker, _parse_json_object, load_edit_config)


def _write_cfg(tmp_path, text):
    (tmp_path / "client.yaml").write_text(text, encoding="utf-8")


def test_load_edit_config_disabled_or_missing(tmp_path):
    assert load_edit_config(tmp_path) is None
    _write_cfg(tmp_path, "edit:\n  enabled: false\n")
    assert load_edit_config(tmp_path) is None


def test_load_edit_config_falls_back_to_split_llm(tmp_path):
    _write_cfg(tmp_path,
               "split:\n  llm:\n    base_url: http://x/v1\n    model: m\n    api_key: k\n"
               "edit:\n  enabled: true\n")
    cfg = load_edit_config(tmp_path)
    assert cfg is not None and cfg["llm"]["model"] == "m"


def test_load_edit_config_requires_llm(tmp_path):
    _write_cfg(tmp_path, "edit:\n  enabled: true\n")
    assert load_edit_config(tmp_path) is None


def test_parse_json_object_variants():
    assert _parse_json_object('```json\n{"a": 1}\n```') == {"a": 1}
    assert _parse_json_object('вот: {"files": {"SKILL.md": "x"}} ок')["files"]["SKILL.md"] == "x"
    assert _parse_json_object("не json") == {}
    assert _parse_json_object("") == {}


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
        if path.endswith("/claim"):
            return _Resp(200, {"job": self.job})
        return _Resp(200, {"ok": True})


class _FakeLLM:
    def __init__(self, reply):
        self.reply = reply
        self.prompts = []

    def chat(self, prompt, system=""):
        self.prompts.append(prompt)
        return self.reply


def _job():
    return {
        "job_id": "j1", "skill_name": "fix-foo", "branch": "baby",
        "files": {"SKILL.md": "---\nname: fix-foo\ndescription: d\n---\n# fix-foo\n"},
        "candidates": [{"atom_id": "a1", "weightscore": 9, "note": "n"}],
        "atoms": [{"atom_id": "a1", "intent": "настроить", "summary": "сделал",
                   "tags": ["deploy"], "raw_segment": "текст атома " * 50}],
    }


def test_tick_claim_run_complete(tmp_path):
    http = _FakeHttp(_job())
    w = EditWorker(tmp_path, {"llm": {"base_url": "x", "model": "m", "api_key": "k"}},
                   http=http, headers_fn=lambda: {"H": "1"})
    reply = json.dumps({"files": {"SKILL.md": "новый sk"}, "message": "msg"})
    w._llm = _FakeLLM(reply)
    assert w.tick() is True
    paths = [c[0] for c in http.calls]
    assert paths[0].endswith("/edit-jobs/claim")
    assert paths[-1].endswith("/edit-jobs/j1/complete")
    body = http.calls[-1][1]
    assert body["files"] == {"SKILL.md": "новый sk"}
    assert body["message"] == "msg"
    prompt = w._llm.prompts[0]
    assert "fix-foo" in prompt and "a1" in prompt and "настроить" in prompt


def test_tick_llm_failure_sends_fail(tmp_path):
    http = _FakeHttp(_job())
    w = EditWorker(tmp_path, {"llm": {"base_url": "x", "model": "m", "api_key": "k"}},
                   http=http, headers_fn=lambda: {})

    class _Boom:
        def chat(self, prompt, system=""):
            raise RuntimeError("llm down")

    w._llm = _Boom()
    assert w.tick() is False
    assert http.calls[-1][0].endswith("/edit-jobs/j1/fail")
    assert "llm down" in http.calls[-1][1]["reason"]


def test_tick_no_job_returns_false(tmp_path):
    http = _FakeHttp(None)
    w = EditWorker(tmp_path, {"llm": {"base_url": "x", "model": "m", "api_key": "k"}},
                   http=http, headers_fn=lambda: {})
    assert w.tick() is False
    assert len(http.calls) == 1


def test_prompt_caps_atoms_and_excerpt(tmp_path):
    cfg = {"llm": {"base_url": "x", "model": "m", "api_key": "k"},
           "max_atoms": 2, "atom_chars": 10}
    job = _job()
    job["candidates"] = [
        {"atom_id": f"a{i}", "weightscore": i} for i in range(1, 6)
    ]
    job["atoms"] = [{"atom_id": f"a{i}", "intent": "i", "summary": "s",
                     "raw_segment": "y" * 100} for i in range(1, 6)]
    http = _FakeHttp(job)
    w = EditWorker(tmp_path, cfg, http=http, headers_fn=lambda: {})
    prompt = w._build_prompt(job)
    # топ-2 по весу (a5, a4), не a1
    assert "a5" in prompt and "a4" in prompt and "a2" not in prompt
    assert "y" * 11 not in prompt


def test_llm_client_request_timeout_from_config():
    from xskill.utils.llm import LLMClient
    c = LLMClient.from_config({"base_url": "http://x/v1", "model": "m",
                               "api_key": "k", "request_timeout": 600})
    assert c.request_timeout == 600.0


def test_parse_json_object_with_raw_newlines_in_strings():
    from xskill.team.client.edit_worker import _parse_json_object
    # qwen4 кладёт реальные переводы строк в строковое значение — строгий
    # json.loads падает, парсер должен экранировать
    raw = '{"files": {"SKILL.md": "# Навык\n\nШаг 1\tпроверь"}, "message": "ok"}'
    data = _parse_json_object(raw)
    assert data["files"]["SKILL.md"].startswith("# Навык")
    assert "Шаг 1" in data["files"]["SKILL.md"]
    assert data["message"] == "ok"


def test_tick_retries_on_invalid_json(tmp_path):
    http = _FakeHttp(_job())
    w = EditWorker(tmp_path, {"llm": {"base_url": "x", "model": "m", "api_key": "k"}},
                   http=http, headers_fn=lambda: {})

    class _RetryLLM:
        def __init__(self):
            self.prompts = []
            self.replies = [
                '{"files":{"SKILL.md":"обрезано',  # невалидный/обрезанный JSON
                json.dumps({"files": {"SKILL.md": "новый sk"}, "message": "ok"}),
            ]

        def chat(self, prompt, system=""):
            self.prompts.append(prompt)
            return self.replies.pop(0)

    w._llm = _RetryLLM()
    assert w.tick() is True
    assert len(w._llm.prompts) == 2
    assert "ВАЖНО (повтор)" in w._llm.prompts[1]
    assert http.calls[-1][0].endswith("/edit-jobs/j1/complete")


def test_release_retries_until_server_ready(tmp_path):
    """Рестарт клиента при ещё не поднятом сервере: release повторяется,
    пока не вернёт 200, и вызывается только один раз за процесс."""
    from xskill.team.client.edit_worker import EditWorker

    class _H:
        def __init__(self):
            self.calls = []
            self.fail_first = 2

        def post(self, path, headers=None, json=None):  # noqa: A002
            self.calls.append(path)
            if path.endswith("/edit-jobs/release"):
                if self.fail_first > 0:
                    self.fail_first -= 1
                    raise RuntimeError("connection refused")
                return _Resp(200, {"released": 1})
            if path.endswith("/claim"):
                return _Resp(200, {"job": None})
            return _Resp(200, {})

    h = _H()
    w = EditWorker(tmp_path, {"llm": {"base_url": "x", "model": "m", "api_key": "k"}},
                   http=h, headers_fn=lambda: {})
    w._release_once()
    w._release_once()
    w._release_once()
    w._release_once()
    assert sum(1 for c in h.calls if c.endswith("/release")) == 3  # 2 fail + 1 ok
    assert w._released is True


def test_edit_worker_parallel_workers(tmp_path):
    """edit.workers=2 запускает 2 потока-исполнителя и обрабатывает 2 задачи
    параллельно (каждая занимает свой поток)."""
    import threading as _th, time as _time
    from xskill.team.client.edit_worker import EditWorker

    jobs = [
        {"job_id": f"j{i}", "skill_name": f"s{i}", "branch": "baby",
         "files": {"SKILL.md": "---\nname: s\ndescription: d\n---\n"},
         "candidates": [], "atoms": []}
        for i in range(2)
    ]
    lock = _th.Lock()
    completed = []
    active = {"n": 0, "max": 0}

    class _Http:
        def __init__(self):
            self.calls = []

        def post(self, path, headers=None, json=None):  # noqa: A002
            self.calls.append((path, json))
            if path.endswith("/release"):
                return _Resp(200, {"released": 0})
            if path.endswith("/claim"):
                with lock:
                    job = jobs.pop(0) if jobs else None
                return _Resp(200, {"job": job})
            if path.endswith("/complete"):
                with lock:
                    completed.append(json)
                return _Resp(200, {"ok": True})
            return _Resp(200, {"ok": True})

    class _SlowLLM:
        def chat(self, prompt, system=""):
            with lock:
                active["n"] += 1
                active["max"] = max(active["max"], active["n"])
            _time.sleep(0.25)
            with lock:
                active["n"] -= 1
            return json.dumps({"files": {"SKILL.md": "ok"}, "message": "m"})

    http = _Http()
    w = EditWorker(tmp_path, {"llm": {"base_url": "x", "model": "m", "api_key": "k"},
                              "workers": 2, "poll_interval": 0.05},
                   http=http, headers_fn=lambda: {})
    w._llm = _SlowLLM()
    assert w.workers == 2
    w.start()
    _time.sleep(0.8)
    w.stop()
    assert len(completed) == 2
    assert active["max"] == 2, f"задачи не шли параллельно: max={active['max']}"


def test_tick_graduate_mode_needs_no_llm(tmp_path):
    job = _job()
    job["mode"] = "graduate"
    job["candidates"] = []
    job["atoms"] = []
    http = _FakeHttp(job)
    w = EditWorker(tmp_path, {"llm": {"base_url": "x", "model": "m", "api_key": "k"}},
                   http=http, headers_fn=lambda: {})
    # _llm не задан — graduate не должен обращаться к LLM
    assert w.tick() is True
    assert http.calls[-1][0].endswith("/edit-jobs/j1/complete")
    assert "SKILL.md" in http.calls[-1][1]["files"]


def test_edit_worker_desc_opt_runs_on_client_and_uses_server_catalog(tmp_path, monkeypatch):
    job = _job()
    job["skill_opt"] = {"enabled": True, "n_cases": 2}
    job["skill_catalog"] = [
        {"name": "other", "description": "очистка и разбор CSV-файлов"},
        {"name": "fix-foo", "description": "сам навык — исключается"},
        {"name": "unrelated", "description": "работа с kubernetes"},
    ]
    http = _FakeHttp(job)
    w = EditWorker(tmp_path, {"llm": {"base_url": "x", "model": "m", "api_key": "k"}},
                   http=http, headers_fn=lambda: {})
    reply = json.dumps({"files": {"SKILL.md": "---\nname: fix-foo\ndescription: old\n---\n# fix-foo\n"},
                        "message": "m"})
    w._llm = _FakeLLM(reply)
    catalog_calls = []

    class _Http(_FakeHttp):
        def post(self, path, headers=None, json=None):  # noqa: A002
            if path.endswith("/desc-opt/catalog"):
                catalog_calls.append(json)
                return _Resp(200, {"catalog": [{"name": "other", "description": "d"}]})
            return super().post(path, headers=headers, json=json)

    http = _Http(job)
    w.http = http

    def fake_optimize(skill_dir, **kwargs):
        provider = kwargs["catalog_provider"]
        cat = provider("очистка csv файлов")
        assert cat and cat[0]["name"] == "other"
        assert all(e["name"] != "fix-foo" for e in cat)
        md = skill_dir / "SKILL.md"
        md.write_text(md.read_text(encoding="utf-8").replace("description: old", "description: new desc"),
                      encoding="utf-8")
        return {"enabled": True, "best_description": "new desc", "n_llm_calls": 1}

    monkeypatch.setattr("xskill.skill.description_opt.optimize_description", fake_optimize)
    assert w.tick() is True
    assert not catalog_calls  # локальный выбор: серверный catalog endpoint не нужен
    body = http.calls[-1][1]
    assert "description: new desc" in body["files"]["SKILL.md"]


def test_edit_worker_desc_opt_disabled_no_call(tmp_path, monkeypatch):
    job = _job()
    job["skill_opt"] = {"enabled": False}
    http = _FakeHttp(job)
    w = EditWorker(tmp_path, {"llm": {"base_url": "x", "model": "m", "api_key": "k"}},
                   http=http, headers_fn=lambda: {})
    w._llm = _FakeLLM(json.dumps({"files": {"SKILL.md": "новый sk"}, "message": "m"}))

    def boom(*a, **k):
        raise AssertionError("desc_opt disabled → не должен вызываться")

    monkeypatch.setattr("xskill.skill.description_opt.optimize_description", boom)
    assert w.tick() is True
    assert http.calls[-1][1]["files"] == {"SKILL.md": "новый sk"}
