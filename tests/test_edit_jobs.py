"""Тесты client-side edit-jobs (SkillEditAgent на клиентах, v1).

Дизайн: docs/dev-plan/client-side-edit-jobs-design.md
"""
from __future__ import annotations

import subprocess
import time
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from xskill.skill import candidates as C
from xskill.team.server import api as server_api
from xskill.team.server import edit_jobs as EJ
from xskill.team.server.client_registry import ClientRegistry

GOOD_SKILL_MD = (
    "---\n"
    "name: fix-foo\n"
    "description: Починить foo\n"
    "metadata:\n"
    "  version: 1\n"
    "---\n"
    "# fix-foo\n\n"
    "Делай раз, два, три.\n"
)


def _git(args, cwd):
    subprocess.run(["git"] + args, cwd=str(cwd), capture_output=True, text=True, check=True)


def _make_baby_skill(skill_dir: Path, name: str = "fix-foo") -> Path:
    d = skill_dir / name
    d.mkdir(parents=True)
    _git(["init", "-q"], d)
    _git(["checkout", "-q", "-b", "baby"], d)
    _git(["config", "user.email", "t@t"], d)
    _git(["config", "user.name", "t"], d)
    (d / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: заглушка\nmetadata:\n  version: 0\n  state: baby\n---\n# {name}\n\n(placeholder)\n",
        encoding="utf-8")
    _git(["add", "."], d)
    _git(["commit", "-q", "-m", "stub"], d)
    return d


def _setup(tmp_path):
    skill_dir = tmp_path / "skill"
    skill_dir.mkdir()
    skill = _make_baby_skill(skill_dir)
    C.add_atom_contributions(skill, [
        ("atom_traj_x_0001", 6, "note1"),
        ("atom_traj_x_0002", 5, ""),
    ])
    db = tmp_path / "edit_jobs.db"
    return skill_dir, skill, db


# ── store / lifecycle ─────────────────────────────────────────────

def test_ensure_job_creates_and_is_idempotent(tmp_path):
    skill_dir, skill, db = _setup(tmp_path)
    assert EJ.ensure_job_or_fallback(skill, watch_dirs=[], config={}, db_path=db) == "created"
    assert EJ.ensure_job_or_fallback(skill, watch_dirs=[], config={}, db_path=db) == "active"
    jobs = EJ.list_jobs(db_path=db)
    assert len(jobs) == 1
    j = jobs[0]
    assert j["skill_name"] == "fix-foo" and j["branch"] == "baby"
    assert j["state"] == "pending"
    payload = EJ.get_job(j["job_id"], db_path=db)
    assert "SKILL.md" in payload["files"]
    assert len(payload["candidates"]) == 2
    assert payload["base_sha"]


def test_pending_job_expires_to_fallback(tmp_path):
    skill_dir, skill, db = _setup(tmp_path)
    cfg = {"edit_jobs": {"fallback_after_seconds": 0.01}}
    assert EJ.ensure_job_or_fallback(skill, watch_dirs=[], config=cfg, db_path=db) == "created"
    time.sleep(0.05)
    assert EJ.ensure_job_or_fallback(skill, watch_dirs=[], config=cfg, db_path=db) == "fallback"
    jobs = EJ.list_jobs(db_path=db)
    assert jobs[0]["state"] == "expired"


def test_claim_heartbeat_complete_commits_to_main(tmp_path):
    skill_dir, skill, db = _setup(tmp_path)
    assert EJ.ensure_job_or_fallback(skill, watch_dirs=[], config={}, db_path=db) == "created"
    job = EJ.claim_next("cid1", skill_dir=skill_dir, db_path=db)
    assert job is not None and job["skill_name"] == "fix-foo"
    # второй клиент не получит арендованную задачу
    assert EJ.claim_next("cid2", skill_dir=skill_dir, db_path=db) is None
    assert EJ.heartbeat_job(job["job_id"], "cid1", db_path=db) is not None
    assert EJ.heartbeat_job(job["job_id"], "cid2", db_path=db) is None

    res = EJ.complete_job(job["job_id"], "cid1",
                          {"SKILL.md": GOOD_SKILL_MD}, "обновление навыка",
                          skill_dir=skill_dir, db_path=db)
    assert res["ok"] and res["branch"] == "baby"
    from xskill.skill.git import current_branch
    assert current_branch(str(skill)) == "main"
    assert "Делай раз" in (skill / "SKILL.md").read_text(encoding="utf-8")
    assert C.load_candidates(skill).get("candidates") == []
    jobs = EJ.list_jobs(db_path=db)
    assert jobs[0]["state"] == "completed" and jobs[0]["result_sha"]


def test_complete_rejected_when_base_sha_stale(tmp_path):
    skill_dir, skill, db = _setup(tmp_path)
    assert EJ.ensure_job_or_fallback(skill, watch_dirs=[], config={}, db_path=db) == "created"
    job = EJ.claim_next("cid1", skill_dir=skill_dir, db_path=db)
    # кто-то изменил скилл (новый коммит) → base_sha устарел
    (skill / "extra.txt").write_text("x", encoding="utf-8")
    _git(["add", "."], skill)
    _git(["commit", "-q", "-m", "other"], skill)
    with pytest.raises(EJ.EditJobError, match="stale"):
        EJ.complete_job(job["job_id"], "cid1", {"SKILL.md": GOOD_SKILL_MD},
                        "m", skill_dir=skill_dir, db_path=db)


def test_fail_job_and_max_attempts_fallback(tmp_path):
    skill_dir, skill, db = _setup(tmp_path)
    assert EJ.ensure_job_or_fallback(skill, watch_dirs=[], config={}, db_path=db) == "created"
    # 2 провала: после fail задача возвращается в pending (следующий ensure создаст новую)
    for _ in range(2):
        job = EJ.claim_next("cid1", skill_dir=skill_dir, db_path=db)
        assert job is not None
        assert EJ.fail_job(job["job_id"], "cid1", "boom", db_path=db) is True
        assert EJ.fail_job(job["job_id"], "cid2", "x", db_path=db) is False
        # после fail — новая задача создаётся (attempts < max)
        assert EJ.ensure_job_or_fallback(skill, watch_dirs=[], config={}, db_path=db) == "created"
    # третий провал → лимит попыток → серверный fallback
    job = EJ.claim_next("cid1", skill_dir=skill_dir, db_path=db)
    assert job is not None
    assert EJ.fail_job(job["job_id"], "cid1", "boom3", db_path=db) is True
    assert EJ.ensure_job_or_fallback(skill, watch_dirs=[], config={}, db_path=db) == "fallback"


def test_claim_marks_stale_when_candidates_drained(tmp_path):
    skill_dir, skill, db = _setup(tmp_path)
    assert EJ.ensure_job_or_fallback(skill, watch_dirs=[], config={}, db_path=db) == "created"
    # кандидатов разобрали (например, другой путь/серверный SEA)
    C.clear_candidates(skill)
    assert EJ.claim_next("cid1", skill_dir=skill_dir, db_path=db) is None
    assert EJ.list_jobs(db_path=db)[0]["state"] == "stale"


def test_owner_preferred_before_pool(tmp_path, monkeypatch):
    skill_dir, skill, db = _setup(tmp_path)
    monkeypatch.setattr(EJ, "_client_id_for_label", lambda label: "owner-cid")
    watch_dirs = [{"path": str(tmp_path), "label": "owner-name"}]
    # атомов физически нет в watch_dir → owner не определится, обойдём через owners
    monkeypatch.setattr(EJ, "_collect_atoms",
                        lambda ids, wds, mc: ([], {"atom_traj_x_0001": "owner-cid"}))
    assert EJ.ensure_job_or_fallback(skill, watch_dirs=watch_dirs,
                                     config={}, db_path=db) == "created"
    jobs = EJ.list_jobs(db_path=db)
    assert jobs[0]["preferred_client_id"] == "owner-cid"
    # другой клиент не получает targeted-job, пока окно владельца не истекло
    assert EJ.claim_next("other-cid", skill_dir=skill_dir, db_path=db) is None
    job = EJ.claim_next("owner-cid", skill_dir=skill_dir, db_path=db)
    assert job is not None and job["skill_name"] == "fix-foo"


# ── валидация результата ──────────────────────────────────────────

@pytest.mark.parametrize("files,needle", [
    ({"references/a.md": "x"}, "SKILL.md"),
    ({"SKILL.md": "без frontmatter"}, "frontmatter"),
    ({"SKILL.md": "---\nname: other\ndescription: d\n---\n# x\n"}, "name"),
    ({"SKILL.md": "---\nname: fix-foo\ndescription: ''\n---\n# x\n"}, "description"),
    ({"SKILL.md": GOOD_SKILL_MD, "../evil.sh": "x"}, "путь"),
    ({"SKILL.md": GOOD_SKILL_MD, "/abs.md": "x"}, "путь"),
    ({"SKILL.md": GOOD_SKILL_MD, "other/x.md": "x"}, "путь"),
])
def test_validate_result_files_rejects(tmp_path, files, needle):
    with pytest.raises(EJ.EditJobError) as ei:
        EJ._validate_result_files("fix-foo", files)
    assert needle in str(ei.value).lower() or needle in str(ei.value)


def test_validate_result_files_accepts_aux():
    cleaned = EJ._validate_result_files("fix-foo", {
        "SKILL.md": GOOD_SKILL_MD,
        "references/guide.md": "гайд",
        "scripts/run.sh": "echo hi",
    })
    assert set(cleaned) == {"SKILL.md", "references/guide.md", "scripts/run.sh"}


# ── REST API ──────────────────────────────────────────────────────

@pytest.fixture
def api_client(tmp_path, monkeypatch):
    monkeypatch.setattr("xskill.config.XSKILL_HOME", tmp_path)
    skill_dir = tmp_path / "skill"
    skill_dir.mkdir()
    skill = _make_baby_skill(skill_dir)
    C.add_atom_contributions(skill, [
        ("atom_traj_x_0001", 10, ""),
    ])
    reg = ClientRegistry(tmp_path / "team_clients.db")
    traj_root = tmp_path / "team_traj"
    server_api.init_team_context(
        join_token="secret-token", client_registry=reg,
        skill_dir=skill_dir, traj_root=traj_root,
        register_dir=lambda path, label: None)
    app = FastAPI()
    app.include_router(server_api.router)
    return TestClient(app), skill_dir, skill


def _hdr(client):
    r = client.post("/api/v1/team/register", json={"token": "secret-token"})
    cid = r.json()["client_id"]
    return {"X-Xskill-Token": "secret-token", "X-Xskill-Client": cid}


def test_api_claim_complete_flow(api_client):
    client, skill_dir, skill = api_client
    hdr = _hdr(client)
    assert EJ.ensure_job_or_fallback(skill, watch_dirs=[], config={}) == "created"
    r = client.post("/api/v1/team/edit-jobs/claim", headers=hdr)
    assert r.status_code == 200
    job = r.json()["job"]
    assert job and job["skill_name"] == "fix-foo"
    jid = job["job_id"]
    # повторный claim — пусто
    assert client.post("/api/v1/team/edit-jobs/claim", headers=hdr).json()["job"] is None
    # detail/atom/traj/heartbeat
    assert client.get(f"/api/v1/team/edit-jobs/{jid}", headers=hdr).status_code == 200
    assert client.get(f"/api/v1/team/edit-jobs/{jid}/atom/atom_traj_x_0001",
                      headers=hdr).status_code == 404  # атома нет в payload (watch_dirs=[])
    assert client.post(f"/api/v1/team/edit-jobs/{jid}/heartbeat", headers=hdr).status_code == 200
    # complete
    r = client.post(f"/api/v1/team/edit-jobs/{jid}/complete", headers=hdr,
                    json={"files": {"SKILL.md": GOOD_SKILL_MD}, "message": "m"})
    assert r.status_code == 200
    assert r.json()["ok"] is True
    from xskill.skill.git import current_branch
    assert current_branch(str(skill)) == "main"
    # повторный complete — уже не leased
    r = client.post(f"/api/v1/team/edit-jobs/{jid}/complete", headers=hdr,
                    json={"files": {"SKILL.md": GOOD_SKILL_MD}, "message": "m"})
    assert r.status_code == 409


def test_api_fail_and_bad_files(api_client):
    client, skill_dir, skill = api_client
    hdr = _hdr(client)
    assert EJ.ensure_job_or_fallback(skill, watch_dirs=[], config={}) == "created"
    job = client.post("/api/v1/team/edit-jobs/claim", headers=hdr).json()["job"]
    jid = job["job_id"]
    # невалидные файлы → 409, задача остаётся leased (клиент может fail/retry)
    r = client.post(f"/api/v1/team/edit-jobs/{jid}/complete", headers=hdr,
                    json={"files": {"SKILL.md": "bad"}, "message": "m"})
    assert r.status_code == 409
    r = client.post(f"/api/v1/team/edit-jobs/{jid}/fail", headers=hdr,
                    json={"reason": "llm failed"})
    assert r.status_code == 200
    assert EJ.list_jobs()[0]["state"] == "failed"


# ── дашборд: снимок edit-jobs для экрана «Конвейер» ────────────────

def test_edit_jobs_snapshot_for_dashboard(tmp_path, monkeypatch):
    from xskill.dashboard import pipeline_live as PL
    monkeypatch.setattr(EJ, "list_jobs", lambda limit=50, db_path=None: [
        {"job_id": "j1", "skill_name": "fix-foo", "branch": "baby",
         "state": "leased", "preferred_client_id": "c-owner",
         "lease_client_id": "c-worker", "attempts": 1, "error": None,
         "created_at": 1.0, "updated_at": 2.0, "lease_until": 3.0,
         "result_sha": None},
        {"job_id": "j0", "skill_name": "bar", "branch": "main",
         "state": "completed", "preferred_client_id": "c-worker",
         "lease_client_id": "c-worker", "attempts": 1, "error": None,
         "created_at": 1.0, "updated_at": 2.0, "lease_until": None,
         "result_sha": "abc"},
    ])
    snap = PL.edit_jobs_snapshot()
    assert len(snap["active"]) == 1 and snap["active"][0]["skill_name"] == "fix-foo"
    # без registry имена = client_id
    assert snap["active"][0]["client"] == "c-worker"
    assert snap["active"][0]["owner"] == "c-owner"
    assert snap["by_client_completed"] == {"c-worker": 1}


def test_expired_lease_reclaimed_to_pool(tmp_path):
    skill_dir, skill, db = _setup(tmp_path)
    assert EJ.ensure_job_or_fallback(skill, watch_dirs=[], config={}, db_path=db) == "created"
    job = EJ.claim_next("cid1", skill_dir=skill_dir, db_path=db)
    assert job is not None
    # аренда истекла (клиент умер) → другой клиент забирает задачу
    import sqlite3
    con = sqlite3.connect(db)
    con.execute("UPDATE edit_jobs SET lease_until=? WHERE job_id=?",
                (time.time() - 10, job["job_id"]))
    con.commit(); con.close()
    job2 = EJ.claim_next("cid2", skill_dir=skill_dir, db_path=db)
    assert job2 is not None and job2["job_id"] == job["job_id"]


def test_release_client_jobs_on_restart(tmp_path):
    skill_dir, skill, db = _setup(tmp_path)
    assert EJ.ensure_job_or_fallback(skill, watch_dirs=[], config={}, db_path=db) == "created"
    job = EJ.claim_next("cid1", skill_dir=skill_dir, db_path=db)
    assert job is not None
    n = EJ.release_client_jobs("cid1", db_path=db)
    assert n == 1
    # другой (или тот же после рестарта) клиент сразу забирает задачу
    job2 = EJ.claim_next("cid2", skill_dir=skill_dir, db_path=db)
    assert job2 is not None and job2["job_id"] == job["job_id"]


def test_pending_not_expired_while_client_is_active(tmp_path):
    """Большая очередь: старый pending не должен уходить в fallback, пока
    клиент активно берёт/завершает задачи (иначе хвост очереди сгорает
    через fallback_after_seconds и ошибочно уходит на сервер)."""
    skill_dir, skill, db = _setup(tmp_path)
    cfg = {"edit_jobs": {"fallback_after_seconds": 0.01}}
    assert EJ.ensure_job_or_fallback(skill, watch_dirs=[], config=cfg, db_path=db) == "created"
    import sqlite3, time
    con = sqlite3.connect(db)
    # сымитировать: задача висит дольше fallback_after
    con.execute("UPDATE edit_jobs SET created_at=?", (time.time() - 10,))
    con.commit(); con.close()
    # без активности клиента — fallback
    assert EJ.ensure_job_or_fallback(skill, watch_dirs=[], config=cfg, db_path=db) == "fallback"

    # второй скилл: задача висит, но у клиента есть свежая завершённая работа
    b2 = tmp_path / "b"
    b2.mkdir()
    skill2 = _make_baby_skill(b2, name="sk2")
    C.add_atom_contributions(skill2, [
        ("atom_traj_y_0001", 6, "n"),
        ("atom_traj_y_0002", 5, ""),
    ])
    db2 = b2 / "edit_jobs.db"
    cfg2 = {"edit_jobs": {"fallback_after_seconds": 3600}}
    assert EJ.ensure_job_or_fallback(skill2, watch_dirs=[], config=cfg2, db_path=db2) == "created"
    con = sqlite3.connect(db2)
    now = time.time()
    con.execute("UPDATE edit_jobs SET created_at=?, updated_at=?", (now - 7200, now))
    con.execute(
        "INSERT INTO edit_jobs (job_id, skill_name, branch, base_sha, state, "
        "created_at, updated_at, payload_json) VALUES (?,?,?,?,?,?,?,?)",
        ("done1", "other", "baby", "", "completed", now - 60, now - 60, "{}"))
    con.commit(); con.close()
    assert EJ.ensure_job_or_fallback(skill2, watch_dirs=[], config=cfg2, db_path=db2) == "active"


def test_last_editor_owner_overrides_atom_weights(tmp_path):
    """Last-editor приоритетнее вклада атомов: если навык последним менял
    клиент (completed job с result_sha == HEAD), следующий job — его."""
    skill_dir, skill, db = _setup(tmp_path)
    head = EJ._skill_head_sha(skill)
    import sqlite3, time
    now = time.time()
    con = EJ._connect(db)
    con.execute(
        "INSERT INTO edit_jobs (job_id, skill_name, branch, base_sha, state, "
        "preferred_client_id, lease_client_id, created_at, updated_at, "
        "result_sha, payload_json) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        ("prev1", skill.name, "baby", head, "completed", "cidX", "cidD",
         now - 300, now - 100, head, "{}"))
    con.commit(); con.close()
    # атомы без известных владельцев — старый rule дал бы owner=None,
    # но last_editor должен выставить cidD
    assert EJ.ensure_job_or_fallback(skill, watch_dirs=[], config={}, db_path=db) == "created"
    con = EJ._connect(db)
    row = con.execute(
        "SELECT preferred_client_id FROM edit_jobs WHERE state='pending'").fetchone()
    con.close()
    assert row[0] == "cidD"


def test_last_editor_ignored_if_skill_changed_since(tmp_path):
    """Если после клиентской правки навык изменился (result_sha != HEAD) —
    последний редактор не применяется, работает старое правило."""
    skill_dir, skill, db = _setup(tmp_path)
    import sqlite3, time
    now = time.time()
    con = EJ._connect(db)
    con.execute(
        "INSERT INTO edit_jobs (job_id, skill_name, branch, base_sha, state, "
        "preferred_client_id, lease_client_id, created_at, updated_at, "
        "result_sha, payload_json) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        ("prev1", skill.name, "baby", "deadbeef", "completed", "cidX", "cidD",
         now - 300, now - 100, "deadbeef", "{}"))
    con.commit(); con.close()
    assert EJ.ensure_job_or_fallback(skill, watch_dirs=[], config={}, db_path=db) == "created"
    con = EJ._connect(db)
    row = con.execute(
        "SELECT preferred_client_id FROM edit_jobs WHERE state='pending'").fetchone()
    con.close()
    assert row[0] is None


def test_ranked_owner_turns_last_editor_then_contributors(tmp_path, monkeypatch):
    """Ход задачи: last_editor → следующий по вкладу (weightscore);
    если не забрал за owner_ttl — ход переходит следующему."""
    skill_dir, skill, db = _setup(tmp_path)
    head = EJ._skill_head_sha(skill)
    import time as _t
    now = _t.time()
    con = EJ._connect(db)
    con.execute(
        "INSERT INTO edit_jobs (job_id, skill_name, branch, base_sha, state, "
        "preferred_client_id, lease_client_id, created_at, updated_at, "
        "result_sha, payload_json) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        ("prev1", skill.name, "baby", head, "completed", "cidX", "cidD",
         now - 300, now - 100, head, "{}"))
    con.commit(); con.close()
    monkeypatch.setattr(
        EJ, "_collect_atoms",
        lambda ids, wds, mc: ([], {"atom_traj_x_0001": "cidA",
                                   "atom_traj_x_0002": "cidB"}))
    assert EJ.ensure_job_or_fallback(skill, watch_dirs=[], config={}, db_path=db) == "created"
    con = EJ._connect(db)
    row = con.execute(
        "SELECT preferred_client_id, owner_candidates_json FROM edit_jobs "
        "WHERE state='pending'").fetchone()
    import json as _json
    ranked = _json.loads(row["owner_candidates_json"])
    assert row["preferred_client_id"] == "cidD"
    assert ranked == ["cidD", "cidA", "cidB"]  # cidA вклад 6 > cidB 5
    # ход cidD истёк → забрать может только cidA (следующий), не cidB/другой
    con.execute("UPDATE edit_jobs SET owner_expires_at=? WHERE state='pending'",
                (now - 1,))
    con.commit(); con.close()
    assert EJ.claim_next("cidB", skill_dir=skill_dir, db_path=db) is None
    job = EJ.claim_next("cidA", skill_dir=skill_dir, db_path=db)
    assert job is not None and job["skill_name"] == skill.name


def test_ranked_owners_fall_to_pool_when_exhausted(tmp_path, monkeypatch):
    """Когда все кандидаты (crosser → контрибьюторы) не забрали за свои TTL,
    задача открывается общему пулу (preferred_client_id=NULL)."""
    skill_dir, skill, db = _setup(tmp_path)
    import time as _t
    monkeypatch.setattr(
        EJ, "_collect_atoms",
        lambda ids, wds, mc: ([], {"atom_traj_x_0001": "cidA",
                                   "atom_traj_x_0002": "cidB"}))
    assert EJ.ensure_job_or_fallback(skill, watch_dirs=[], config={}, db_path=db) == "created"
    con = EJ._connect(db)
    row = con.execute(
        "SELECT preferred_client_id, owner_candidates_json FROM edit_jobs "
        "WHERE state='pending'").fetchone()
    import json as _json
    ranked = _json.loads(row["owner_candidates_json"])
    # 6+5: порог 10 пересекается на атоме cidB (threshold_crosser) → он первый
    assert ranked == ["cidB", "cidA"]
    assert row["preferred_client_id"] == "cidB"
    con.execute("UPDATE edit_jobs SET owner_expires_at=? WHERE state='pending'",
                (_t.time() - 1,))
    con.commit(); con.close()
    # ход cidB истёк → cidA; левый клиент cidC пока не может взять
    assert EJ.claim_next("cidC", skill_dir=skill_dir, db_path=db) is None
    con = EJ._connect(db)
    assert con.execute("SELECT preferred_client_id FROM edit_jobs WHERE state='pending'").fetchone()[0] == "cidA"
    con.execute("UPDATE edit_jobs SET owner_expires_at=? WHERE state='pending'",
                (_t.time() - 1,))
    con.commit(); con.close()
    # ход cidA истёк → кандидаты кончились → общий пул
    job = EJ.claim_next("cidC", skill_dir=skill_dir, db_path=db)
    assert job is not None and job["skill_name"] == skill.name
    con = EJ._connect(db)
    assert con.execute("SELECT preferred_client_id FROM edit_jobs WHERE state='pending'").fetchone() is None
    con.close()


# ── edit v2: progressive batches / graduate / jam ─────────────────

def _skill_md(version: int) -> str:
    return (
        "---\n"
        "name: fix-foo\n"
        "description: Починить foo\n"
        "metadata:\n"
        f"  version: {version}\n"
        "---\n"
        f"# fix-foo\n\n"
        f"Итерация {version}.\n"
    )


def test_progressive_batches_baby_checkpoint_then_graduate(tmp_path):
    skill_dir = tmp_path / "skill"
    skill_dir.mkdir()
    skill = _make_baby_skill(skill_dir)
    ids = [f"atom_traj_x_{i:04d}" for i in range(1, 8)]
    C.add_atom_contributions(skill, [(a, 2, "") for a in ids])  # 7*2=14
    db = tmp_path / "edit_jobs.db"
    cfg = {"edit_jobs": {"batch_size": 3}}
    from xskill.skill.git import current_branch

    for n in (1, 2, 3):
        assert EJ.ensure_job_or_fallback(
            skill, watch_dirs=[], config=cfg, db_path=db) == "created"
        job = EJ.claim_next("cid1", skill_dir=skill_dir, config=cfg, db_path=db)
        assert job["mode"] == "edit"
        assert len(job["candidates"]) == (3 if n < 3 else 1)
        res = EJ.complete_job(
            job["job_id"], "cid1", {"SKILL.md": _skill_md(n)},
            f"batch {n}", skill_dir=skill_dir, db_path=db)
        if n < 3:
            assert res["graduated"] is False
            assert res["remaining_candidates"] == 7 - 3 * n
            assert current_branch(str(skill)) == "baby"
        else:
            assert res["graduated"] is True
            assert res["remaining_candidates"] == 0
            assert current_branch(str(skill)) == "main"
    assert not (C.load_candidates(skill).get("candidates") or [])


def test_graduate_job_without_candidates(tmp_path):
    skill_dir = tmp_path / "skill"
    skill_dir.mkdir()
    skill = _make_baby_skill(skill_dir)
    (skill / "SKILL.md").write_text(_skill_md(1), encoding="utf-8")
    from xskill.skill.git import commit_baby_checkpoint, current_branch
    assert commit_baby_checkpoint(str(skill), "checkpoint") is not None
    db = tmp_path / "edit_jobs.db"
    assert EJ.ensure_job_or_fallback(
        skill, watch_dirs=[], config={}, db_path=db) == "created"
    job = EJ.claim_next("cid1", skill_dir=skill_dir, db_path=db)
    assert job["mode"] == "graduate" and job["candidates"] == []
    res = EJ.complete_job(
        job["job_id"], "cid1", job["files"], "graduate",
        skill_dir=skill_dir, db_path=db)
    assert res["graduated"] is True
    assert current_branch(str(skill)) == "main"


def test_jam_mode_merges_staging_and_updates_main(tmp_path, monkeypatch):
    skill_dir = tmp_path / "skill"
    skill_dir.mkdir()
    skill = _make_baby_skill(skill_dir)
    from xskill.skill.git import (
        commit_baby_to_main_branch, commit_to_staging_branch,
        current_branch, run_git,
    )
    # stub baby → main, затем ставим staging-кандидат
    (skill / "SKILL.md").write_text(_skill_md(1), encoding="utf-8")
    assert commit_baby_to_main_branch(str(skill), "init main")
    (skill / "SKILL.md").write_text(_skill_md(2), encoding="utf-8")
    assert commit_to_staging_branch(str(skill), "staging candidate")
    assert current_branch(str(skill)) == "main"
    # кандидатов ≥ jam_threshold (50)
    ids = [f"atom_jam_{i:04d}" for i in range(1, 9)]
    C.add_atom_contributions(skill, [(a, 7, "") for a in ids])  # 56
    monkeypatch.setattr(
        "xskill.canary.evaluate_jam_gates",
        lambda *a, **kw: {"ok": True})
    db = tmp_path / "edit_jobs.db"
    cfg = {"edit_jobs": {"batch_size": 5}}
    assert EJ.ensure_job_or_fallback(
        skill, watch_dirs=[], config=cfg, db_path=db) == "created"
    job = EJ.claim_next("cid1", skill_dir=skill_dir, config=cfg, db_path=db)
    assert job["mode"] == "jam" and job["branch"] == "main"
    # база — содержимое staging (version 2), а не main (version 1)
    assert "Итерация 2" in job["files"]["SKILL.md"]
    res = EJ.complete_job(
        job["job_id"], "cid1", {"SKILL.md": _skill_md(3)},
        "jam merge", skill_dir=skill_dir, db_path=db)
    assert res["mode"] == "jam"
    assert res["remaining_candidates"] == 3
    assert current_branch(str(skill)) == "main"
    assert "Итерация 3" in (skill / "SKILL.md").read_text(encoding="utf-8")
    assert run_git(["rev-parse", "--verify", "staging"],
                   cwd=str(skill))[0] != 0
