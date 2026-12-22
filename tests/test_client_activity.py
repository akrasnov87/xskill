"""Тесты статус-хартбита клиентов (ActivityReporter → /client-activity → «Конвейер»).

Стек: WorkerStats (клиент) → status_snapshot() воркеров → ActivityReporter →
POST /api/v1/team/client-activity → client_activity.db (сервер) →
pipeline_live.client_activity_snapshot() → дашборд (включая редацию
публичного инстанса).
"""
from __future__ import annotations

import json
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from xskill.team.client.activity_reporter import (
    ActivityReporter, build_activity_payload)
from xskill.team.client.worker_stats import WorkerStats
from xskill.team.server import api as server_api
from xskill.team.server import client_activity as CA
from xskill.team.server.client_registry import ClientRegistry
from xskill.utils import status_file


# ── WorkerStats ───────────────────────────────────────────────────

def test_worker_stats_counters_and_busy():
    st = WorkerStats()
    st.start("j1", label="fix-foo")
    running = st.running()
    assert [r["job_id"] for r in running] == ["j1"]
    assert running[0]["label"] == "fix-foo"
    st.finish("j1", ok=True, atoms=3)
    assert st.running() == []
    c = st.counts()
    assert c["completed_today"] == 1
    assert c["atoms_today"] == 3
    assert c["failed_today"] == 0
    assert c["last_done_ts"] > 0
    st.start("j2")
    st.finish("j2", ok=False)
    assert st.counts()["failed_today"] == 1
    assert st.running() == []


def test_worker_stats_day_rollover(monkeypatch):
    st = WorkerStats()
    st.finish("j1", ok=True, atoms=2)
    assert st.counts()["completed_today"] == 1
    # Смена суток: monkeypatch переопределяет единственный хук даты.
    monkeypatch.setattr(WorkerStats, "_today",
                        staticmethod(lambda: "1999-01-01"))
    c = st.counts()
    assert c["completed_today"] == 0
    assert c["atoms_today"] == 0


def test_worker_stats_label_truncated_and_release_all():
    from xskill.team.client.worker_stats import MAX_LABEL_LEN
    st = WorkerStats()
    st.start("j1", label="x" * 500)
    assert len(st.running()[0]["label"]) == MAX_LABEL_LEN
    st.start("j2")
    st.release_all()
    assert st.running() == []
    # Счётчики не сбрасываются release_all (это не «отмена», а стоп воркера).
    assert st.counts()["completed_today"] == 0


# ── build_activity_payload / ActivityReporter ─────────────────────

class _SnapComp:
    def __init__(self, snap=None, exc=False):
        self.snap = snap or {"enabled": True}
        self.exc = exc

    def status_snapshot(self):
        if self.exc:
            raise RuntimeError("boom")
        return self.snap


class _Resp:
    def __init__(self, status=200):
        self.status_code = status


class _FakeHttp:
    def __init__(self, status=200, exc=None):
        self.status = status
        self.exc = exc
        self.calls = []

    def post(self, path, headers=None, json=None):  # noqa: A002
        self.calls.append((path, json))
        if self.exc:
            raise self.exc
        return _Resp(self.status)


def test_build_payload_components_and_errors():
    payload = build_activity_payload({
        "split": _SnapComp({"enabled": True, "queued": 2}),
        "edit": None,
        "cluster": _SnapComp(exc=True),
    })
    assert payload["split"]["queued"] == 2
    assert payload["edit"] == {"enabled": False}
    assert payload["cluster"] == {"enabled": False, "error": True}
    assert payload["generate"] == {"enabled": False}
    assert payload["ts"] > 0


def test_reporter_post_once_and_best_effort():
    http = _FakeHttp()
    rep = ActivityReporter(http=http, headers_fn=lambda: {"X": "1"},
                           components={"split": _SnapComp()}, interval=0.01)
    assert rep.report_once() is True
    assert len(http.calls) == 1
    path, body = http.calls[0]
    assert path == "/api/v1/team/client-activity"
    assert body["split"]["enabled"] is True

    # Сеть упала — best-effort: исключения наружу нет.
    rep2 = ActivityReporter(http=_FakeHttp(exc=OSError("net down")),
                            headers_fn=lambda: {}, components={})
    assert rep2.report_once() is False

    # Старый сервер без эндпоинта — 404 тихонько.
    rep3 = ActivityReporter(http=_FakeHttp(status=404),
                            headers_fn=lambda: {}, components={})
    assert rep3.report_once() is False


def test_reporter_start_stop_thread():
    http = _FakeHttp()
    rep = ActivityReporter(http=http, headers_fn=lambda: {},
                           components={}, interval=0.01)
    rep.start()
    rep.start()  # идемпотентно: второй тред не создаётся
    time.sleep(0.05)
    rep.stop(timeout=2.0)
    assert len(http.calls) >= 1


# ── status_snapshot() клиентских воркеров ─────────────────────────

SPLIT_CFG = {
    "enabled": True,
    "llm": {"base_url": "http://l.test/v1", "model": "m", "api_key": "k"},
    "max_workers": 2,
}


def test_splitter_status_snapshot(tmp_path):
    from xskill.team.client.splitter import ClientSplitter
    sp = ClientSplitter(tmp_path, dict(SPLIT_CFG))
    snap = sp.status_snapshot()
    assert snap["enabled"] is True
    assert snap["workers"] == 2
    assert snap["queued"] == 0
    assert snap["running"] == []
    assert snap["completed_today"] == 0
    sp.submit("traj_x", "sha")
    assert sp.status_snapshot()["queued"] == 1
    sp._stats.start("traj_x")
    snap = sp.status_snapshot()
    assert snap["queued"] == 1
    assert [r["job_id"] for r in snap["running"]] == ["traj_x"]
    sp._stats.finish("traj_x", ok=True, atoms=4)
    snap = sp.status_snapshot()
    assert snap["completed_today"] == 1
    assert snap["atoms_today"] == 4
    assert snap["running"] == []


def _make_job_worker(cls, tmp_path):
    return cls(tmp_path, {"poll_interval": 1, "workers": 1},
               http=_FakeHttp(), headers_fn=lambda: {})


def test_edit_worker_status_snapshot(tmp_path):
    from xskill.team.client.edit_worker import EditWorker
    w = _make_job_worker(EditWorker, tmp_path)
    snap = w.status_snapshot()
    assert snap["enabled"] is True and snap["workers"] == 1
    assert snap["running"] == [] and snap["completed_today"] == 0
    w._stats.start("j1", label="fix-foo")
    assert w.status_snapshot()["running"][0]["job_id"] == "j1"


def test_cluster_worker_status_snapshot(tmp_path):
    from xskill.team.client.cluster_worker import ClusterWorker
    w = _make_job_worker(ClusterWorker, tmp_path)
    snap = w.status_snapshot()
    assert snap["enabled"] is True and snap["workers"] == 1
    w._stats.finish("j1", ok=True, atoms=5)
    snap = w.status_snapshot()
    assert snap["completed_today"] == 1 and snap["atoms_today"] == 5


def test_generate_worker_status_snapshot(tmp_path):
    from xskill.team.client.generate_worker import GenerateWorker
    w = _make_job_worker(GenerateWorker, tmp_path)
    snap = w.status_snapshot()
    assert snap["enabled"] is True
    assert "instruction" not in json.dumps(snap)  # контент не утекает


# ── серверный модуль client_activity ──────────────────────────────

def test_upsert_get_list_roundtrip(tmp_path):
    db = tmp_path / "ca.db"
    res = CA.upsert_activity(
        "c1", {"ts": 1.0, "split": {"enabled": True, "queued": 2}}, db_path=db)
    assert res["ok"] is True
    got = CA.get_activity("c1", db_path=db)
    assert got is not None
    assert got["payload"]["split"]["queued"] == 2
    CA.upsert_activity("c2", {"split": {"enabled": False}}, db_path=db)
    rows = CA.list_activity(db_path=db)
    assert {r["client_id"] for r in rows} == {"c1", "c2"}
    # Второй upsert того же клиента — REPLACE, не дубль.
    CA.upsert_activity("c1", {"split": {"enabled": True, "queued": 7}}, db_path=db)
    rows = CA.list_activity(db_path=db)
    assert len(rows) == 2
    assert CA.get_activity("c1", db_path=db)["payload"]["split"]["queued"] == 7
    assert CA.get_activity("nope", db_path=db) is None


def test_sanitize_strips_unknown_and_clamps():
    data = CA.sanitize_payload({
        "ts": "abc",
        "split": {
            "enabled": True, "queued": -5, "workers": 999,
            "running": [{"job_id": "x" * 200, "label": "y" * 500}] * 30,
            "evil": {"a": 1},
        },
        "unknown_section": {"enabled": True},
    })
    assert data["ts"] == 0.0
    assert data["split"]["queued"] == 0
    assert data["split"]["workers"] == CA.MAX_WORKERS
    assert len(data["split"]["running"]) == CA.MAX_RUNNING_PER_WORKER
    assert len(data["split"]["running"][0]["job_id"]) == CA.MAX_ID_LEN
    assert len(data["split"]["running"][0]["label"]) == 120
    assert "evil" not in data["split"]
    assert "unknown_section" not in data


def test_sanitize_rejects_non_object_and_huge():
    with pytest.raises(CA.ClientActivityError):
        CA.sanitize_payload(["x"])
    # Максимально «жирные» легальные секции → выше лимита → отказ.
    fat = {
        "split": {"enabled": True, "running": [
            {"job_id": f"j{i:03d}" + "x" * 76, "started_ts": 1.0,
             "label": "z" * 120} for i in range(20)]},
    }
    for key in ("edit", "cluster", "generate"):
        fat[key] = {"enabled": True, "running": [
            {"job_id": f"j{i:03d}" + "x" * 76, "started_ts": 1.0,
             "label": "z" * 120} for i in range(20)]}
    with pytest.raises(CA.ClientActivityError):
        CA.sanitize_payload(fat)


# ── эндпоинт POST /client-activity ────────────────────────────────

def _make_api(tmp_path, monkeypatch):
    reg = ClientRegistry(tmp_path / "clients.db")
    monkeypatch.setattr(CA, "_db_path", lambda: tmp_path / "ca.db")
    monkeypatch.setattr("xskill.config.get_team_clients_db_path",
                        lambda: tmp_path / "clients.db")
    server_api.init_team_context(
        join_token="secret-token",
        client_registry=reg,
        skill_dir=tmp_path / "skill",
        traj_root=tmp_path / "traj",
        register_dir=lambda path, label: None,
    )
    app = FastAPI()
    app.include_router(server_api.router)
    return TestClient(app), reg


HDRS = {"X-Xskill-Token": "secret-token"}


class TestClientActivityEndpoint:
    def test_ok_and_row_stored(self, tmp_path, monkeypatch):
        c, reg = _make_api(tmp_path, monkeypatch)
        cid = reg.register(user_name="a-krasnov", hostname="h")
        r = c.post("/api/v1/team/client-activity",
                   headers={**HDRS, "X-Xskill-Client": cid},
                   json={"ts": 1.0,
                         "split": {"enabled": True, "queued": 1,
                                   "running": [{"job_id": "traj_x",
                                                "started_ts": 1.0,
                                                "label": ""}]}})
        assert r.status_code == 200
        assert r.json()["ok"] is True
        got = CA.get_activity(cid)
        assert got is not None
        assert got["payload"]["split"]["queued"] == 1
        assert got["payload"]["split"]["running"][0]["job_id"] == "traj_x"

    def test_wrong_token_401(self, tmp_path, monkeypatch):
        c, reg = _make_api(tmp_path, monkeypatch)
        cid = reg.register(user_name="x", hostname="h")
        r = c.post("/api/v1/team/client-activity",
                   headers={"X-Xskill-Token": "bad", "X-Xskill-Client": cid},
                   json={})
        assert r.status_code == 401

    def test_unknown_client_403(self, tmp_path, monkeypatch):
        c, _reg = _make_api(tmp_path, monkeypatch)
        r = c.post("/api/v1/team/client-activity",
                   headers={**HDRS, "X-Xskill-Client": "nobody"}, json={})
        assert r.status_code == 403


# ── pipeline_live.client_activity_snapshot ────────────────────────

def _status_payload(tmp_path, *, running=True):
    db = tmp_path / "reg.db"
    db.touch()
    status = {
        "ok": True, "error": None, "ended_at": time.time(), "pid": 1,
        "stats": {
            "watcher": {"running": running},
            "heartbeat_at": time.time(),
            "pools": {"split": {"workers": 2, "seats": [], "queue": []}},
            "pool_config": {},
        },
    }
    (tmp_path / status_file.AGENT_WORKER_STATUS_FILE).write_text(
        json.dumps(status), encoding="utf-8")
    return db


def test_client_activity_snapshot_online_offline(tmp_path, monkeypatch):
    from xskill.dashboard import pipeline_live as PL
    reg = ClientRegistry(tmp_path / "clients.db")
    cid1 = reg.register(user_name="a-krasnov", hostname="h1")
    cid2 = reg.register(user_name="bob", hostname="h2")
    now = time.time()
    monkeypatch.setattr(CA, "list_activity", lambda limit=200, **kw: [
        {"client_id": cid1, "updated_at": now - 5,
         "payload": {"split": {"enabled": True}}},
        {"client_id": cid2, "updated_at": now - 500,
         "payload": {"split": {"enabled": True}}},
    ])
    monkeypatch.setattr("xskill.config.get_team_clients_db_path",
                        lambda: tmp_path / "clients.db")
    snap = PL.client_activity_snapshot()
    assert snap["offline_after"] == PL.CLIENT_ACTIVITY_OFFLINE_AFTER
    by_id = {c["client_id"]: c for c in snap["clients"]}
    assert by_id[cid1]["client"] == "a-krasnov"
    assert by_id[cid1]["offline"] is False
    assert by_id[cid1]["age"] <= 10
    assert by_id[cid2]["client"] == "bob"
    assert by_id[cid2]["offline"] is True


def test_pipeline_live_includes_client_activity(tmp_path, monkeypatch):
    from xskill.dashboard import pipeline_live as PL
    db = _status_payload(tmp_path)
    monkeypatch.setattr(CA, "list_activity", lambda limit=200, **kw: [])
    monkeypatch.setattr("xskill.config.get_team_clients_db_path",
                        lambda: tmp_path / "clients.db")
    live = PL.pipeline_live(db_path=db)
    assert live["running"] is True
    assert live["client_activity"]["clients"] == []


def test_public_instance_strips_running_ids(tmp_path, monkeypatch):
    """Публичный инстанс дашборда: id выполняемых задач скрыты, счётчики — нет."""
    from xskill.dashboard.router import build_dashboard_router
    db = _status_payload(tmp_path)
    now = time.time()
    monkeypatch.setattr(CA, "_db_path", lambda: tmp_path / "ca.db")
    monkeypatch.setattr("xskill.config.get_team_clients_db_path",
                        lambda: tmp_path / "clients.db")
    CA.upsert_activity("c1", {
        "split": {"enabled": True, "queued": 1,
                  "running": [{"job_id": "traj_secret", "started_ts": now,
                               "label": "fix-foo"}]},
    })
    app = FastAPI()
    app.include_router(build_dashboard_router(db_path=db,
                                              expose_sensitive=False))
    r = TestClient(app).get("/api/v1/dashboard/pipeline/live")
    assert r.status_code == 200
    entry = (r.json().get("client_activity") or {}).get("clients") or []
    assert len(entry) == 1
    section = entry[0]["payload"]["split"]
    assert section["running"] == []
    assert section["queued"] == 1