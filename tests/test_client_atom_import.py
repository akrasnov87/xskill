"""Тесты client-side split: импорт атомов в /upload (фаза 1).

Дизайн: docs/dev-plan/client-side-split-design.md
"""
from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from xskill.team.server import api as server_api
from xskill.team.server.client_registry import ClientRegistry


def _git(args, cwd):
    subprocess.run(["git"] + args, cwd=str(cwd), capture_output=True, text=True, check=True)


def _sha(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


@pytest.fixture
def client(tmp_path):
    skill_dir = tmp_path / "skill"
    skill_dir.mkdir()
    d = skill_dir / "fix-foo"
    d.mkdir()
    _git(["init", "-q"], d)
    _git(["checkout", "-q", "-b", "main"], d)
    _git(["config", "user.email", "t@t"], d)
    _git(["config", "user.name", "t"], d)
    (d / "SKILL.md").write_text(
        "---\nname: fix-foo\ndescription: d\nmetadata:\n  version: 1\n---\n# fix-foo\n",
        encoding="utf-8")
    _git(["add", "."], d)
    _git(["commit", "-q", "-m", "v1"], d)
    reg = ClientRegistry(tmp_path / "clients.db")
    server_api.init_team_context(
        join_token="secret-token",
        client_registry=reg,
        skill_dir=skill_dir,
        traj_root=tmp_path / "team_traj",
        register_dir=lambda path, label: None,
    )
    app = FastAPI()
    app.include_router(server_api.router)
    return TestClient(app)


def _register(client):
    r = client.post("/api/v1/team/register", json={"token": "secret-token"})
    cid = r.json()["client_id"]
    return {"X-Xskill-Token": "secret-token", "X-Xskill-Client": cid}


def _sessions(tmp_path, cid) -> Path:
    return tmp_path / "team_traj" / "clients" / cid / "sessions"


def _atom(traj_id: str, seq: int, start: int, end: int, **over) -> dict:
    a = {
        "atom_id": f"atom_{traj_id}_{seq:04d}",
        "traj_id": traj_id,
        "offset_start": start,
        "offset_end": end,
        "intent": "настроить деплой",
        "summary": "агент собрал и запушил сервис",
        "tags": ["deploy"],
        "used_skills": [],
        "pre_atom_id": None,
        "post_atom_id": None,
        "context_prefix": "",
        "raw_segment": "## User\nнастрой деплой\n",
    }
    a.update(over)
    return a


TRAJ_ID = "traj_oc_test_0001"
CONTENT_3LINES = "line1\nline2\nline3\n"  # 3 строки → EOF-покрытие [1, 4)


def test_valid_atoms_imported(client, tmp_path):
    hdr = _register(client)
    body = {"trajectories": [{
        "traj_id": TRAJ_ID, "content": CONTENT_3LINES, "sha256": _sha(CONTENT_3LINES),
        "model": "qwen4", "split_v": 1,
        "atoms": [_atom(TRAJ_ID, 1, 1, 4)],
    }]}
    r = client.post("/api/v1/team/upload", headers=hdr, json=body)
    assert r.status_code == 200
    assert r.json()["accepted"] == [TRAJ_ID]

    sess = _sessions(tmp_path, hdr["X-Xskill-Client"])
    atom_file = sess / TRAJ_ID / "tasks" / f"atom_{TRAJ_ID}_0001.json"
    assert atom_file.is_file(), "атом не импортирован"
    data = json.loads(atom_file.read_text(encoding="utf-8"))
    assert data["intent"] == "настроить деплой"
    assert data["ux_score"] is None          # только серверный судья
    assert data["clustered"] is False        # только серверный cluster
    assert data["source_model"] == "qwen4"   # унаследован от sidecar
    assert data["offset_start"] == 1 and data["offset_end"] == 4
    # траектория на месте (watcher её потом проиндексирует и скопстерит)
    assert (sess / f"{TRAJ_ID}.md").is_file()


def test_ux_score_accepted_from_client_and_clustered_not_injectable(client, tmp_path):
    """ux_score от клиентского TaskAgent принимается (1..10); clustered — нет."""
    hdr = _register(client)
    body = {"trajectories": [{
        "traj_id": TRAJ_ID, "content": CONTENT_3LINES, "sha256": _sha(CONTENT_3LINES),
        "atoms": [_atom(TRAJ_ID, 1, 1, 4, ux_score=8, clustered=True)],
    }]}
    r = client.post("/api/v1/team/upload", headers=hdr, json=body)
    assert r.status_code == 200
    sess = _sessions(tmp_path, hdr["X-Xskill-Client"])
    data = json.loads((sess / TRAJ_ID / "tasks" / f"atom_{TRAJ_ID}_0001.json")
                      .read_text(encoding="utf-8"))
    assert data["ux_score"] == 8        # от клиента принят
    assert data["clustered"] is False   # только серверный cluster


@pytest.mark.parametrize("bad_ux,why", [(0, "меньше 1"), (11, "больше 10")])
def test_ux_score_out_of_range_rejected(client, tmp_path, bad_ux, why):
    """ux_score вне 1..10 (или bool) → атомы отклоняются целиком (fallback)."""
    hdr = _register(client)
    body = {"trajectories": [{
        "traj_id": TRAJ_ID, "content": CONTENT_3LINES, "sha256": _sha(CONTENT_3LINES),
        "atoms": [_atom(TRAJ_ID, 1, 1, 4, ux_score=bad_ux)],
    }]}
    r = client.post("/api/v1/team/upload", headers=hdr, json=body)
    assert r.status_code == 200
    assert r.json()["accepted"] == [TRAJ_ID]
    sess = _sessions(tmp_path, hdr["X-Xskill-Client"])
    tasks = sess / TRAJ_ID / "tasks"
    assert not (tasks.exists() and any(tasks.glob("atom_*.json"))), why


@pytest.mark.parametrize("bad_atom,why", [
    (_atom("traj_oc_test_9999", 1, 1, 4), "atom_id чужой траектории"),
    (_atom(TRAJ_ID, 1, 1, 99), "offset_end за EOF"),
    (_atom(TRAJ_ID, 1, 0, 4), "offset_start < 1"),
    (_atom(TRAJ_ID, 1, 2, 4), "первый атом не с строки 1"),
])
def test_invalid_atoms_rejected_with_fallback(client, tmp_path, bad_atom, why):
    """Невалидные атомы отбрасываются ЦЕЛИКОМ; траектория принимается
    (fallback — серверный split), md на диске есть, атомов нет."""
    hdr = _register(client)
    body = {"trajectories": [{
        "traj_id": TRAJ_ID, "content": CONTENT_3LINES, "sha256": _sha(CONTENT_3LINES),
        "atoms": [bad_atom],
    }]}
    r = client.post("/api/v1/team/upload", headers=hdr, json=body)
    assert r.status_code == 200
    assert r.json()["accepted"] == [TRAJ_ID]
    sess = _sessions(tmp_path, hdr["X-Xskill-Client"])
    assert (sess / f"{TRAJ_ID}.md").is_file()
    tasks = sess / TRAJ_ID / "tasks"
    assert not (tasks.exists() and any(tasks.glob("atom_*.json"))), why


def test_gap_between_atoms_rejected(client, tmp_path):
    hdr = _register(client)
    content = "l1\nl2\nl3\nl4\n"  # 4 строки
    atoms = [_atom(TRAJ_ID, 1, 1, 3), _atom(TRAJ_ID, 2, 4, 5)]  # щель [3,4)
    body = {"trajectories": [{
        "traj_id": TRAJ_ID, "content": content, "sha256": _sha(content),
        "atoms": atoms,
    }]}
    r = client.post("/api/v1/team/upload", headers=hdr, json=body)
    assert r.status_code == 200
    sess = _sessions(tmp_path, hdr["X-Xskill-Client"])
    tasks = sess / TRAJ_ID / "tasks"
    assert not (tasks.exists() and any(tasks.glob("atom_*.json")))


def test_partial_coverage_accepted(client, tmp_path):
    """Атомы покрывают только начало — сервер дорезжет хвост сам (resume)."""
    hdr = _register(client)
    content = "l1\nl2\nl3\nl4\nl5\n"  # 5 строк, атом покрывает [1,3)
    body = {"trajectories": [{
        "traj_id": TRAJ_ID, "content": content, "sha256": _sha(content),
        "atoms": [_atom(TRAJ_ID, 1, 1, 3)],
    }]}
    r = client.post("/api/v1/team/upload", headers=hdr, json=body)
    assert r.status_code == 200
    sess = _sessions(tmp_path, hdr["X-Xskill-Client"])
    assert (sess / TRAJ_ID / "tasks" / f"atom_{TRAJ_ID}_0001.json").is_file()


def test_reupload_replaces_stale_atoms(client, tmp_path):
    """Повторная загрузка изменённой сессии: старые атомы сбрасываются,
    новые импортируются (иначе offsets указывали бы в старом контенте)."""
    hdr = _register(client)
    cid = hdr["X-Xskill-Client"]
    sess = _sessions(tmp_path, cid)

    old = "a\nb\nc\n"
    r = client.post("/api/v1/team/upload", headers=hdr, json={"trajectories": [{
        "traj_id": TRAJ_ID, "content": old, "sha256": _sha(old),
        "atoms": [_atom(TRAJ_ID, 1, 1, 2), _atom(TRAJ_ID, 2, 2, 4)],
    }]})
    assert r.json()["accepted"] == [TRAJ_ID]
    tasks = sess / TRAJ_ID / "tasks"
    assert len(list(tasks.glob("atom_*.json"))) == 2

    new = "x\ny\n"
    r = client.post("/api/v1/team/upload", headers=hdr, json={"trajectories": [{
        "traj_id": TRAJ_ID, "content": new, "sha256": _sha(new),
        "atoms": [_atom(TRAJ_ID, 1, 1, 3)],
    }]})
    assert r.json()["accepted"] == [TRAJ_ID]
    files = sorted(p.name for p in tasks.glob("atom_*.json"))
    assert files == [f"atom_{TRAJ_ID}_0001.json"]
    data = json.loads(tasks.joinpath(files[0]).read_text(encoding="utf-8"))
    assert data["offset_end"] == 3  # новый атом, а не старый


def test_reupload_with_rejected_atoms_clears_stale(client, tmp_path):
    """Если новые атомы невалидны, СТАРЫЕ всё равно сбрасываются
    (контент сменился → старые offsets ядовиты; сервер порежет с нуля)."""
    hdr = _register(client)
    cid = hdr["X-Xskill-Client"]
    sess = _sessions(tmp_path, cid)
    tasks = sess / TRAJ_ID / "tasks"

    old = "a\nb\nc\n"
    client.post("/api/v1/team/upload", headers=hdr, json={"trajectories": [{
        "traj_id": TRAJ_ID, "content": old, "sha256": _sha(old),
        "atoms": [_atom(TRAJ_ID, 1, 1, 4)],
    }]})
    assert len(list(tasks.glob("atom_*.json"))) == 1

    new = "x\ny\n"
    bad = _atom(TRAJ_ID, 1, 1, 99)  # за EOF нового файла
    r = client.post("/api/v1/team/upload", headers=hdr, json={"trajectories": [{
        "traj_id": TRAJ_ID, "content": new, "sha256": _sha(new),
        "atoms": [bad],
    }]})
    assert r.json()["accepted"] == [TRAJ_ID]
    assert not any(tasks.glob("atom_*.json")), "устаревшие атомы не сброшены"


def test_raw_segment_backfilled_from_trajectory(client, tmp_path):
    """Пустой raw_segment в DTO → сервер дорисует его из приложенной
    траектории (экономия payload + побайтовое совпадение с sanitize)."""
    hdr = _register(client)
    content = "alpha\nbeta\ngamma\n"  # 3 строки
    a = _atom(TRAJ_ID, 1, 1, 4, raw_segment="")   # явный пустой сегмент
    body = {"trajectories": [{
        "traj_id": TRAJ_ID, "content": content, "sha256": _sha(content),
        "atoms": [a],
    }]}
    r = client.post("/api/v1/team/upload", headers=hdr, json=body)
    assert r.status_code == 200
    sess = _sessions(tmp_path, hdr["X-Xskill-Client"])
    data = json.loads((sess / TRAJ_ID / "tasks" / f"atom_{TRAJ_ID}_0001.json")
                      .read_text(encoding="utf-8"))
    assert data["raw_segment"] == content   # строки [1,4) = весь файл


# ── юнит-тесты валидатора ──────────────────────────────────────────

def test_validate_strips_control_chars():
    from xskill.team.server.atom_import import validate_atoms
    from xskill.team.shared.protocol import AtomDTO

    dto = AtomDTO(**_atom(TRAJ_ID, 1, 1, 3, intent="чисто\x00Intent\x07"))
    atoms, covered = validate_atoms(TRAJ_ID, "m", [dto], "a\nb\n")
    assert atoms[0].intent == "чистоIntent"
    assert covered is True


def test_validate_rejects_oversize_fields():
    from xskill.team.server.atom_import import (
        AtomImportError, MAX_INTENT_LEN, validate_atoms)
    from xskill.team.shared.protocol import AtomDTO

    dto = AtomDTO(**_atom(TRAJ_ID, 1, 1, 2, intent="д" * (MAX_INTENT_LEN + 1)))
    with pytest.raises(AtomImportError):
        validate_atoms(TRAJ_ID, "m", [dto], "a\nb\n")

# ── client-side cluster v1: routing proposals ─────────────────────

def _with_proposals(traj_id, seq, start, end, props, **over):
    a = _atom(traj_id, seq, start, end, **over)
    a["routing_proposals"] = props
    return a


def test_valid_routing_proposal_applied(client, tmp_path, monkeypatch):
    """Предложение «атом→навык» пишется в .candidates.yml; атом clustered."""
    from xskill.skill import candidates as C
    monkeypatch.setattr("xskill.pipeline.registry.record_atom_adoption",
                        lambda **kw: None)
    hdr = _register(client)
    props = [{"skill_name": "fix-foo", "weightscore": 8, "note": "подходит"}]
    body = {"trajectories": [{
        "traj_id": TRAJ_ID, "content": CONTENT_3LINES, "sha256": _sha(CONTENT_3LINES),
        "atoms": [_with_proposals(TRAJ_ID, 1, 1, 4, props)],
    }]}
    r = client.post("/api/v1/team/upload", headers=hdr, json=body)
    assert r.status_code == 200
    # кандидат записан
    data = C.load_candidates(tmp_path / "skill" / "fix-foo")
    ids = [c["atom_id"] for c in data.get("candidates", [])]
    assert f"atom_{TRAJ_ID}_0001" in ids
    # атом помечен consumed (clustered=True) → серверный TCA его пропустит
    sess = _sessions(tmp_path, hdr["X-Xskill-Client"])
    atom = json.loads((sess / TRAJ_ID / "tasks" / f"atom_{TRAJ_ID}_0001.json")
                      .read_text(encoding="utf-8"))
    assert atom["clustered"] is True


def test_unknown_skill_proposal_ignored_atom_not_consumed(client, tmp_path):
    """Предложение неизвестного навыка отбрасывается; атом остаётся
    unconsumed (fallback — серверный TCA)."""
    hdr = _register(client)
    props = [{"skill_name": "nonexistent-skill", "weightscore": 8}]
    body = {"trajectories": [{
        "traj_id": TRAJ_ID, "content": CONTENT_3LINES, "sha256": _sha(CONTENT_3LINES),
        "atoms": [_with_proposals(TRAJ_ID, 1, 1, 4, props)],
    }]}
    r = client.post("/api/v1/team/upload", headers=hdr, json=body)
    assert r.status_code == 200
    sess = _sessions(tmp_path, hdr["X-Xskill-Client"])
    atom = json.loads((sess / TRAJ_ID / "tasks" / f"atom_{TRAJ_ID}_0001.json")
                      .read_text(encoding="utf-8"))
    assert atom["clustered"] is False


def test_bad_weightscore_proposal_ignored(client, tmp_path):
    hdr = _register(client)
    props = [{"skill_name": "fix-foo", "weightscore": 0}]
    body = {"trajectories": [{
        "traj_id": TRAJ_ID, "content": CONTENT_3LINES, "sha256": _sha(CONTENT_3LINES),
        "atoms": [_with_proposals(TRAJ_ID, 1, 1, 4, props)],
    }]}
    r = client.post("/api/v1/team/upload", headers=hdr, json=body)
    assert r.status_code == 200
    sess = _sessions(tmp_path, hdr["X-Xskill-Client"])
    atom = json.loads((sess / TRAJ_ID / "tasks" / f"atom_{TRAJ_ID}_0001.json")
                      .read_text(encoding="utf-8"))
    assert atom["clustered"] is False


def test_sync_returns_catalog_block(client):
    hdr = _register(client)
    r = client.get("/api/v1/team/sync", headers=hdr)
    assert r.status_code == 200
    block = r.json().get("catalog_block", "")
    assert "fix-foo" in block          # каталог содержит навык-фикстуру
