"""Тесты client-side cluster-jobs (TaskClusterAgent на клиентах, этап 1).

Дизайн: docs/dev-plan/client-side-all-ai-design.md
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from xskill.pipeline.atom import AtomTask, AtomTaskStore
from xskill.team.server import api as server_api
from xskill.team.server import cluster_jobs as CJ
from xskill.team.server.client_registry import ClientRegistry


def _git(args, cwd):
    subprocess.run(["git"] + args, cwd=str(cwd), capture_output=True,
                   text=True, check=True)


def _make_baby_skill(skill_dir: Path, name: str = "fix-foo") -> Path:
    d = skill_dir / name
    d.mkdir(parents=True)
    _git(["init", "-q"], d)
    _git(["checkout", "-q", "-b", "baby"], d)
    _git(["config", "user.email", "t@t"], d)
    _git(["config", "user.name", "t"], d)
    (d / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: заглушка\nmetadata:\n"
        f"  version: 0\n  state: baby\n---\n# {name}\n\n(placeholder)\n",
        encoding="utf-8")
    _git(["add", "."], d)
    _git(["commit", "-q", "-m", "stub"], d)
    return d


def _make_atoms(tmp_path: Path, traj_root: Path | None = None,
                client: str = "a-krasnov"):
    root = traj_root or (tmp_path / "team_traj")
    sessions = root / "clients" / client / "sessions"
    sessions.mkdir(parents=True, exist_ok=True)
    store = AtomTaskStore(sessions)
    atoms = [
        AtomTask(
            atom_id="atom_traj_oc_a_ses_0001", traj_id="traj_oc_a_ses",
            offset_start=1, offset_end=5, intent="настроить деплой",
            summary="сделал сборку и деплой", tags=["deploy"],
            raw_segment="raw segment one " * 10,
        ),
        AtomTask(
            atom_id="atom_traj_oc_a_ses_0002", traj_id="traj_oc_a_ses",
            offset_start=5, offset_end=9, intent="проверить логи",
            summary="посмотрел логи контейнера", tags=["logs"],
            raw_segment="raw segment two " * 10,
        ),
    ]
    store.save_many(atoms)
    return sessions, [{"path": str(sessions), "label": client}], store


def _setup(tmp_path, with_atoms=True):
    skill_dir = tmp_path / "skill"
    skill_dir.mkdir()
    skill = _make_baby_skill(skill_dir)
    db = tmp_path / "cluster_jobs.db"
    if with_atoms:
        sessions, watch_dirs, store = _make_atoms(tmp_path)
    else:
        sessions, watch_dirs, store = None, [], None
    return skill_dir, skill, db, watch_dirs, store


def test_ensure_claim_complete_add_candidates(tmp_path):
    skill_dir, skill, db, watch_dirs, store = _setup(tmp_path)
    ids = ["atom_traj_oc_a_ses_0001", "atom_traj_oc_a_ses_0002"]
    assert CJ.ensure_job_for_batch(
        ids, skill_dir=skill_dir, watch_dirs=watch_dirs, db_path=db) == "created"
    # дедуп: те же атомы уже в активной задаче
    assert CJ.ensure_job_for_batch(
        ids, skill_dir=skill_dir, watch_dirs=watch_dirs, db_path=db) == "active"
    job = CJ.claim_next("cid1", db_path=db)
    assert job is not None
    assert len(job["atoms"]) == 2
    assert "fix-foo" in job["catalog"]
    jid = job["job_id"]
    assert CJ.heartbeat_job(jid, "cid1", db_path=db) is not None
    decisions = [
        {"atom_id": ids[0], "action": "add_candidates",
         "skill_name": "fix-foo", "weightscore": 8, "note": "n1"},
        {"atom_id": ids[1], "action": "add_candidates",
         "skill_name": "fix-foo", "weightscore": 7, "note": "n2"},
    ]
    res = CJ.complete_job(jid, "cid1", decisions, skill_dir=skill_dir,
                          watch_dirs=watch_dirs, db_path=db)
    assert res["ok"] is True and res["atoms"] == 2 and res["atoms_marked"] == 2
    from xskill.skill import candidates as C
    data = C.load_candidates(skill)
    by_atom = {c["atom_id"]: c["weightscore"] for c in data["candidates"]}
    assert by_atom == {ids[0]: 8, ids[1]: 7}
    assert all(store.load(a).clustered for a in ids)
    # идемпотентный повтор complete
    res2 = CJ.complete_job(jid, "cid1", decisions, skill_dir=skill_dir,
                           watch_dirs=watch_dirs, db_path=db)
    assert res2.get("already") is True
    assert CJ.list_jobs(db_path=db)[0]["state"] == "completed"


def test_complete_new_skill_and_existing_slug_passthrough(tmp_path):
    skill_dir, skill, db, watch_dirs, store = _setup(tmp_path)
    ids = ["atom_traj_oc_a_ses_0001", "atom_traj_oc_a_ses_0002"]
    assert CJ.ensure_job_for_batch(
        ids, skill_dir=skill_dir, watch_dirs=watch_dirs, db_path=db) == "created"
    job = CJ.claim_next("cid1", db_path=db)
    decisions = [
        {"atom_id": ids[0], "action": "new_skill",
         "new_skill": {"name": "deploy-logs", "description": "Деплой и логи."},
         "weightscore": 9, "note": "new"},
        {"atom_id": ids[1], "action": "new_skill",
         "new_skill": {"name": "fix-foo", "description": "dup"},
         "weightscore": 6, "note": "existing"},
    ]
    res = CJ.complete_job(job["job_id"], "cid1", decisions,
                          skill_dir=skill_dir, watch_dirs=watch_dirs, db_path=db)
    assert res["skills_created"] == ["deploy-logs"]
    assert set(res["skills_updated"]) == {"deploy-logs", "fix-foo"}
    new_skill = skill_dir / "deploy-logs"
    assert (new_skill / "SKILL.md").is_file()
    from xskill.skill.git import current_branch
    assert current_branch(str(new_skill)) == "baby"
    from xskill.skill import candidates as C
    assert C.load_candidates(new_skill)["candidates"][0]["atom_id"] == ids[0]
    assert C.load_candidates(skill)["candidates"][0]["atom_id"] == ids[1]


@pytest.mark.parametrize("decisions,needle", [
    ([{"atom_id": "atom_traj_oc_a_ses_0001", "action": "add_candidates",
       "skill_name": "no-such-skill", "weightscore": 8}], "не существует"),
    ([{"atom_id": "atom_traj_oc_a_ses_0001", "action": "add_candidates",
       "skill_name": "fix-foo", "weightscore": 11}], "weightscore"),
    ([{"atom_id": "atom_traj_oc_a_ses_0001", "action": "add_candidates",
       "skill_name": "fix-foo", "weightscore": True}], "weightscore"),
    ([{"atom_id": "atom_traj_oc_a_ses_0001", "action": "add_candidates",
       "skill_name": "fix-foo", "weightscore": 8}], "не обработаны"),
    ([{"atom_id": "atom_traj_oc_a_ses_0001", "action": "add_candidates",
       "skill_name": "fix-foo", "weightscore": 8},
      {"atom_id": "atom_fake", "action": "add_candidates",
       "skill_name": "fix-foo", "weightscore": 8}], "не из текущей задачи"),
    ([{"atom_id": "atom_traj_oc_a_ses_0001", "action": "new_skill",
       "new_skill": {"name": "Bad Name!!", "description": "x"},
       "weightscore": 8}], "имя"),
    ([{"atom_id": "atom_traj_oc_a_ses_0001", "action": "new_skill",
       "new_skill": {"name": "good-name", "description": ""},
       "weightscore": 8}], "описание"),
])
def test_complete_validation_rejects(tmp_path, decisions, needle):
    skill_dir, skill, db, watch_dirs, store = _setup(tmp_path)
    ids = ["atom_traj_oc_a_ses_0001", "atom_traj_oc_a_ses_0002"]
    assert CJ.ensure_job_for_batch(
        ids, skill_dir=skill_dir, watch_dirs=watch_dirs, db_path=db) == "created"
    job = CJ.claim_next("cid1", db_path=db)
    with pytest.raises(CJ.ClusterJobError) as ei:
        CJ.complete_job(job["job_id"], "cid1", decisions,
                        skill_dir=skill_dir, watch_dirs=watch_dirs, db_path=db)
    assert needle in str(ei.value)
    # после ошибки валидации задача всё ещё leased (клиент может fail/retry)
    assert CJ.get_job(job["job_id"], db_path=db)["state"] == "leased"


def test_fail_retries_then_drops_atoms(tmp_path):
    skill_dir, skill, db, watch_dirs, store = _setup(tmp_path)
    ids = ["atom_traj_oc_a_ses_0001", "atom_traj_oc_a_ses_0002"]
    cfg = {"cluster_jobs": {"max_attempts": 2}}
    assert CJ.ensure_job_for_batch(
        ids, skill_dir=skill_dir, watch_dirs=watch_dirs, config=cfg,
        db_path=db) == "created"
    job = CJ.claim_next("cid1", config=cfg, db_path=db)
    assert job["attempts"] == 1
    assert CJ.fail_job(job["job_id"], "cid1", "llm down",
                       watch_dirs=watch_dirs, config=cfg, db_path=db) is True
    assert CJ.get_job(job["job_id"], db_path=db)["state"] == "pending"
    assert not any(store.load(a).clustered for a in ids)
    job2 = CJ.claim_next("cid2", config=cfg, db_path=db)
    assert job2["job_id"] == job["job_id"] and job2["attempts"] == 2
    assert CJ.fail_job(job2["job_id"], "cid2", "llm down again",
                       watch_dirs=watch_dirs, config=cfg, db_path=db) is True
    assert CJ.get_job(job["job_id"], db_path=db)["state"] == "failed"
    # терминальный fail → атомы помечены clustered (dropped), без бесконечного цикла
    assert all(store.load(a).clustered for a in ids)
    assert CJ.claim_next("cid3", config=cfg, db_path=db) is None


def test_expired_lease_reclaimed_and_released(tmp_path):
    skill_dir, skill, db, watch_dirs, store = _setup(tmp_path)
    ids = ["atom_traj_oc_a_ses_0001", "atom_traj_oc_a_ses_0002"]
    assert CJ.ensure_job_for_batch(
        ids, skill_dir=skill_dir, watch_dirs=watch_dirs, db_path=db) == "created"
    job = CJ.claim_next("cid1", db_path=db)
    con = CJ._connect(db)
    con.execute("UPDATE cluster_jobs SET lease_until=? WHERE job_id=?",
                (0.0, job["job_id"]))
    con.commit(); con.close()
    job2 = CJ.claim_next("cid2", db_path=db)
    assert job2 is not None and job2["job_id"] == job["job_id"]
    assert job2["attempts"] == 2
    assert CJ.release_client_jobs("cid2", db_path=db) == 1
    job3 = CJ.claim_next("cid1", db_path=db)
    assert job3 is not None and job3["attempts"] == 3


@pytest.fixture
def api_client(tmp_path, monkeypatch):
    monkeypatch.setattr("xskill.config.XSKILL_HOME", tmp_path)
    skill_dir = tmp_path / "skill"
    skill_dir.mkdir()
    _make_baby_skill(skill_dir)
    traj_root = tmp_path / "team_traj"
    sessions, watch_dirs, store = _make_atoms(tmp_path, traj_root=traj_root)
    reg = ClientRegistry(tmp_path / "team_clients.db")
    server_api.init_team_context(
        join_token="secret-token", client_registry=reg,
        skill_dir=skill_dir, traj_root=traj_root,
        register_dir=lambda path, label: None)
    app = FastAPI()
    app.include_router(server_api.router)
    return TestClient(app), skill_dir, traj_root, watch_dirs, store


def _hdr(client):
    r = client.post("/api/v1/team/register", json={"token": "secret-token"})
    cid = r.json()["client_id"]
    return {"X-Xskill-Token": "secret-token", "X-Xskill-Client": cid}


def test_api_cluster_jobs_flow(api_client):
    client, skill_dir, traj_root, watch_dirs, store = api_client
    hdr = _hdr(client)
    ids = ["atom_traj_oc_a_ses_0001", "atom_traj_oc_a_ses_0002"]
    assert CJ.ensure_job_for_batch(
        ids, skill_dir=skill_dir, watch_dirs=watch_dirs) == "created"
    r = client.post("/api/v1/team/cluster-jobs/claim", headers=hdr)
    assert r.status_code == 200
    job = r.json()["job"]
    assert job and len(job["atoms"]) == 2
    jid = job["job_id"]
    assert client.post("/api/v1/team/cluster-jobs/claim", headers=hdr).json()["job"] is None
    assert client.get(f"/api/v1/team/cluster-jobs/{jid}", headers=hdr).status_code == 200
    assert client.post(f"/api/v1/team/cluster-jobs/{jid}/heartbeat",
                       headers=hdr).status_code == 200
    decisions = [
        {"atom_id": ids[0], "action": "add_candidates",
         "skill_name": "fix-foo", "weightscore": 8},
        {"atom_id": ids[1], "action": "add_candidates",
         "skill_name": "fix-foo", "weightscore": 7},
    ]
    r = client.post(f"/api/v1/team/cluster-jobs/{jid}/complete", headers=hdr,
                    json={"decisions": decisions})
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True
    assert all(store.load(a).clustered for a in ids)
    # повторный complete (idempotent) → 200 already
    r = client.post(f"/api/v1/team/cluster-jobs/{jid}/complete", headers=hdr,
                    json={"decisions": decisions})
    assert r.status_code == 200
    assert r.json().get("already") is True
    # невалидная задача → 409
    assert CJ.ensure_job_for_batch(
        ["atom_traj_x_0001"], skill_dir=skill_dir, watch_dirs=watch_dirs) == "none"
    r = client.post("/api/v1/team/cluster-jobs/claim", headers=hdr)
    assert r.json()["job"] is None


def test_api_cluster_job_release_and_fail(api_client):
    client, skill_dir, traj_root, watch_dirs, store = api_client
    hdr = _hdr(client)
    ids = ["atom_traj_oc_a_ses_0001", "atom_traj_oc_a_ses_0002"]
    assert CJ.ensure_job_for_batch(
        ids, skill_dir=skill_dir, watch_dirs=watch_dirs) == "created"
    job = client.post("/api/v1/team/cluster-jobs/claim", headers=hdr).json()["job"]
    r = client.post("/api/v1/team/cluster-jobs/release", headers=hdr)
    assert r.status_code == 200 and r.json()["released"] == 1
    job2 = client.post("/api/v1/team/cluster-jobs/claim", headers=hdr).json()["job"]
    assert job2["job_id"] == job["job_id"]
    r = client.post(f"/api/v1/team/cluster-jobs/{job2['job_id']}/fail",
                    headers=hdr, json={"reason": "boom"})
    assert r.status_code == 200
    assert CJ.get_job(job2["job_id"])["state"] == "pending"
    # кривая валидация complete → 409
    job3 = client.post("/api/v1/team/cluster-jobs/claim", headers=hdr).json()["job"]
    r = client.post(f"/api/v1/team/cluster-jobs/{job3['job_id']}/complete",
                    headers=hdr, json={"decisions": [{"atom_id": "x"}]})
    assert r.status_code == 409


def test_cluster_jobs_snapshot_for_dashboard(monkeypatch):
    from xskill.dashboard import pipeline_live as PL
    monkeypatch.setattr(CJ, "list_jobs", lambda limit=50, db_path=None: [
        {"job_id": "j1", "state": "leased", "client_id": "c-worker",
         "lease_until": 123.0, "attempts": 1, "error": None,
         "created_at": 1.0, "updated_at": 2.0, "atoms_count": 3,
         "atom_ids": ["a1", "a2", "a3"], "trajs": []},
        {"job_id": "j2", "state": "completed", "client_id": "c-worker",
         "lease_until": None, "attempts": 1, "error": None,
         "created_at": 0.0, "updated_at": 1.5, "atoms_count": 2,
         "atom_ids": ["a4", "a5"], "trajs": []},
    ])
    monkeypatch.setattr(
        "xskill.team.server.client_registry.ClientRegistry.list",
        lambda self: [{"client_id": "c-worker", "user_name": "a-krasnov"}])
    snap = PL.cluster_jobs_snapshot()
    assert snap["active"][0]["client"] == "a-krasnov"
    assert snap["active"][0]["atoms_count"] == 3
    assert snap["by_client_completed"] == {"a-krasnov": 1}


def test_api_desc_opt_catalog(api_client, monkeypatch):
    client, skill_dir, traj_root, watch_dirs, store = api_client
    hdr = _hdr(client)
    monkeypatch.setattr(
        server_api, "_desc_opt_build_catalog",
        lambda skill, query: [{"name": "other-skill", "description": "d"}])
    r = client.post("/api/v1/team/desc-opt/catalog", headers=hdr,
                    json={"skill_name": "fix-foo", "query": "clean csv"})
    assert r.status_code == 200
    assert r.json()["catalog"] == [{"name": "other-skill", "description": "d"}]
