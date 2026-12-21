"""Тесты client-side generate-jobs (GenerateAgent на клиентах, этап 4 all-ai)."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from xskill.team.server import api as server_api
from xskill.team.server import generate_jobs as GJ
from xskill.team.server.client_registry import ClientRegistry

GOOD_SKILL_MD = (
    "---\n"
    "name: gen-skill\n"
    "description: Сгенерированный навык\n"
    "metadata:\n"
    "  version: 1\n"
    "---\n"
    "# gen-skill\n\n"
    "Делай раз, два, три.\n"
)


def _git(args, cwd):
    subprocess.run(["git"] + args, cwd=str(cwd), capture_output=True,
                   text=True, check=True)


def _make_main_skill(skill_dir: Path, name: str = "existing-skill") -> Path:
    d = skill_dir / name
    d.mkdir(parents=True)
    _git(["init", "-q"], d)
    _git(["checkout", "-q", "-b", "main"], d)
    _git(["config", "user.email", "t@t"], d)
    _git(["config", "user.name", "t"], d)
    (d / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: существующий\nmetadata:\n  version: 1\n---\n# {name}\n",
        encoding="utf-8")
    _git(["add", "."], d)
    _git(["commit", "-q", "-m", "init"], d)
    return d


def _setup(tmp_path):
    skill_dir = tmp_path / "skill"
    skill_dir.mkdir()
    _make_main_skill(skill_dir)
    logs_dir = tmp_path / "logs"
    logs_dir.mkdir()
    job = GJ.create_job(
        client_id="cid-own", user_id="a-krasnov",
        instruction="сделай навык про деплой", preferred_names=[],
        logs_dir=logs_dir)
    GJ.enqueue_generate_job(job, logs_dir=logs_dir)
    db = tmp_path / "registry.db"
    return skill_dir, logs_dir, job, db


def test_claim_complete_generate_job(tmp_path):
    skill_dir, logs_dir, job, db = _setup(tmp_path)
    claimed = GJ.claim_next_for_client(
        "cid1", logs_dir=logs_dir, skill_dir=skill_dir, config={})
    assert claimed is not None
    assert claimed["job_id"] == job["job_id"]
    assert "existing-skill" in claimed["skills"]
    assert claimed["attempts"] == 1
    assert GJ.get_job(job["job_id"])["status"] == "running"
    # повторный claim пуст (файл в claimed)
    assert GJ.claim_next_for_client(
        "cid2", logs_dir=logs_dir, skill_dir=skill_dir, config={}) is None
    assert GJ.heartbeat_generate_job(
        job["job_id"], "cid1", logs_dir=logs_dir, config={}) is not None
    assert GJ.heartbeat_generate_job(
        job["job_id"], "cid2", logs_dir=logs_dir, config={}) is None
    res = GJ.complete_generate_job(
        job["job_id"], "cid1",
        {"gen-skill": {"files": {"SKILL.md": GOOD_SKILL_MD},
                       "message": "created"}},
        "client log tail\n",
        skill_dir=skill_dir, logs_dir=logs_dir, config={}, db_path=db)
    assert res["ok"] is True
    assert res["skill_names"] == ["gen-skill"]
    target = skill_dir / "gen-skill"
    assert (target / "SKILL.md").is_file()
    from xskill.skill.git import current_branch
    assert current_branch(str(target)) == "main"
    log_path = Path(job["log_path"])
    assert "client log tail" in log_path.read_text(encoding="utf-8")
    status = GJ.get_job(job["job_id"])
    assert status["status"] == "succeeded"
    assert status["skill_names"] == ["gen-skill"]
    assert not (GJ.jobs_root(logs_dir) / "claimed" / f"{job['job_id']}.json").exists()


def test_complete_validation_rejects_bad_files(tmp_path):
    skill_dir, logs_dir, job, db = _setup(tmp_path)
    GJ.claim_next_for_client("cid1", logs_dir=logs_dir, skill_dir=skill_dir, config={})
    with pytest.raises(GJ.GenerateJobError):
        GJ.complete_generate_job(
            job["job_id"], "cid1",
            {"gen-skill": {"files": {"../evil.sh": "x"}}},
            skill_dir=skill_dir, logs_dir=logs_dir, config={}, db_path=db)
    with pytest.raises(GJ.GenerateJobError):
        GJ.complete_generate_job(
            job["job_id"], "cid1",
            {"Other_Name": {"files": {"SKILL.md": GOOD_SKILL_MD}}},
            skill_dir=skill_dir, logs_dir=logs_dir, config={}, db_path=db)
    # задача остаётся leased
    assert (GJ.jobs_root(logs_dir) / "claimed" / f"{job['job_id']}.json").is_file()


def test_fail_retry_then_terminal(tmp_path):
    skill_dir, logs_dir, job, db = _setup(tmp_path)
    cfg = {"generate_jobs": {"max_attempts": 2}}
    assert GJ.claim_next_for_client(
        "cid1", logs_dir=logs_dir, skill_dir=skill_dir, config=cfg) is not None
    assert GJ.fail_generate_job(
        job["job_id"], "cid1", "llm down", logs_dir=logs_dir, config=cfg) is True
    assert GJ.get_job(job["job_id"])["status"] == "queued"
    job2 = GJ.claim_next_for_client(
        "cid2", logs_dir=logs_dir, skill_dir=skill_dir, config=cfg)
    assert job2["job_id"] == job["job_id"] and job2["attempts"] == 2
    assert GJ.fail_generate_job(
        job["job_id"], "cid2", "down again", logs_dir=logs_dir, config=cfg) is True
    assert GJ.get_job(job["job_id"])["status"] == "failed"
    assert GJ.claim_next_for_client(
        "cid3", logs_dir=logs_dir, skill_dir=skill_dir, config=cfg) is None


def test_release_and_expired_lease_reclaim(tmp_path):
    skill_dir, logs_dir, job, db = _setup(tmp_path)
    cfg = {"generate_jobs": {"max_attempts": 5}}
    GJ.claim_next_for_client(
        "cid1", logs_dir=logs_dir, skill_dir=skill_dir, config=cfg)
    assert GJ.release_client_jobs("cid1", logs_dir=logs_dir, config=cfg) == 1
    claimed = GJ.claim_next_for_client(
        "cid2", logs_dir=logs_dir, skill_dir=skill_dir, config=cfg)
    assert claimed is not None and claimed["attempts"] == 2
    # истёкшая аренда → возврат в pending
    path = GJ.jobs_root(logs_dir) / "claimed" / f"{job['job_id']}.json"
    data = json.loads(path.read_text())
    data["lease_until"] = 1.0
    path.write_text(json.dumps(data), encoding="utf-8")
    claimed2 = GJ.claim_next_for_client(
        "cid3", logs_dir=logs_dir, skill_dir=skill_dir, config=cfg)
    assert claimed2 is not None and claimed2["job_id"] == job["job_id"]


@pytest.fixture
def api_client(tmp_path, monkeypatch):
    monkeypatch.setattr("xskill.config.XSKILL_HOME", tmp_path)
    from xskill import config as cfgmod
    monkeypatch.setattr(cfgmod, "get_logs_dir", lambda: tmp_path / "logs")
    (tmp_path / "logs").mkdir()
    skill_dir = tmp_path / "skill"
    skill_dir.mkdir()
    _make_main_skill(skill_dir)
    reg = ClientRegistry(tmp_path / "team_clients.db")
    server_api.init_team_context(
        join_token="secret-token", client_registry=reg,
        skill_dir=skill_dir, traj_root=tmp_path / "team_traj",
        register_dir=lambda path, label: None)
    app = FastAPI()
    app.include_router(server_api.router)
    return TestClient(app), skill_dir, tmp_path / "logs"


def _hdr(client):
    r = client.post("/api/v1/team/register", json={"token": "secret-token"})
    cid = r.json()["client_id"]
    return {"X-Xskill-Token": "secret-token", "X-Xskill-Client": cid}


def test_api_generate_job_flow(api_client):
    client, skill_dir, logs_dir = api_client
    hdr = _hdr(client)
    r = client.post("/api/v1/team/generate", headers=hdr,
                    json={"instruction": "сделай навык про деплой"})
    assert r.status_code == 200
    job_id = r.json()["job_id"]
    r = client.post("/api/v1/team/generate-jobs/claim", headers=hdr)
    assert r.status_code == 200
    job = r.json()["job"]
    assert job and job["job_id"] == job_id
    assert "existing-skill" in job["skills"]
    assert client.post("/api/v1/team/generate-jobs/claim", headers=hdr).json()["job"] is None
    assert client.post(f"/api/v1/team/generate-jobs/{job_id}/heartbeat",
                       headers=hdr).status_code == 200
    r = client.post(f"/api/v1/team/generate-jobs/{job_id}/complete", headers=hdr,
                    json={"skills": {"gen-skill": {"files": {"SKILL.md": GOOD_SKILL_MD}}},
                          "log": "done log"})
    assert r.status_code == 200, r.text
    assert r.json()["skill_names"] == ["gen-skill"]
    assert (skill_dir / "gen-skill" / "SKILL.md").is_file()
    # события generate показывают succeeded
    r = client.get(f"/api/v1/team/generate/{job_id}/events", headers=hdr)
    assert r.status_code == 200
    assert "succeeded" in r.text or "done" in r.text
