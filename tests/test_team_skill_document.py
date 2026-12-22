"""Тесты endpoint'а GET /api/v1/team/skill/{name}/document (чтение SKILL.md)."""
from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from xskill.team.server import api as server_api
from xskill.team.server.client_registry import ClientRegistry


def _git(args, cwd):
    subprocess.run(["git"] + args, cwd=str(cwd), capture_output=True, text=True, check=True)


def _make_skill(skill_dir: Path, name: str, *, big: bool = False):
    d = skill_dir / name
    d.mkdir(parents=True)
    _git(["init", "-q"], d)
    _git(["checkout", "-q", "-b", "main"], d)
    _git(["config", "user.email", "t@t"], d)
    _git(["config", "user.name", "t"], d)
    body = "# body\n"
    if big:
        body += "x" * (150 * 1024)
    (d / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: test description\nmetadata:\n  version: 1\n---\n{body}",
        encoding="utf-8",
    )
    (d / "references").mkdir()
    (d / "references" / "extra.md").write_text("extra", encoding="utf-8")
    _git(["add", "."], d)
    _git(["commit", "-q", "-m", "v1"], d)
    return d


@pytest.fixture
def doc_client(tmp_path):
    skill_dir = tmp_path / "skill"
    skill_dir.mkdir()
    _make_skill(skill_dir, "fix-foo")
    traj_root = tmp_path / "team_traj"
    reg = ClientRegistry(tmp_path / "clients.db")
    server_api.init_team_context(
        join_token="secret-token",
        client_registry=reg,
        skill_dir=skill_dir,
        traj_root=traj_root,
        register_dir=lambda path, label: None,
    )
    app = FastAPI()
    app.include_router(server_api.router)
    return TestClient(app), skill_dir, reg


def _register(client: TestClient) -> dict:
    r = client.post("/api/v1/team/register",
                    json={"token": "secret-token", "client_label": "alice", "hostname": "a"})
    assert r.status_code == 200
    return {"X-Xskill-Token": "secret-token", "X-Xskill-Client": r.json()["client_id"]}


def test_document_requires_auth(doc_client):
    client, _skill_dir, _reg = doc_client
    r = client.get("/api/v1/team/skill/fix-foo/document")
    assert r.status_code == 401


def test_document_unknown_client_rejected(doc_client):
    client, _skill_dir, _reg = doc_client
    r = client.get(
        "/api/v1/team/skill/fix-foo/document",
        headers={"X-Xskill-Token": "secret-token", "X-Xskill-Client": "ghost"},
    )
    assert r.status_code == 403


def test_document_by_name(doc_client):
    client, skill_dir, _reg = doc_client
    hdr = _register(client)
    r = client.get("/api/v1/team/skill/fix-foo/document", headers=hdr)
    assert r.status_code == 200
    data = r.json()
    assert data["name"] == "fix-foo"
    assert data["display_name"] == "fix-foo"
    assert data["description"] == "test description"
    assert data["source"] == "repo"
    assert data["served_from"] == "working_tree"
    assert data["truncated"] is False
    assert "description: test description" in data["content"]
    assert "# body" in data["content"]
    assert data["bytes_total"] > 0
    assert "SKILL.md" in data["files"]
    assert "references/extra.md" in data["files"]
    # .git и dot-файлы в список не попадают
    assert not any(f.startswith(".git") for f in data["files"])


def test_document_by_repo_search_id(doc_client):
    from xskill.team.server.skill_manifest import repo_search_id

    client, _skill_dir, _reg = doc_client
    hdr = _register(client)
    search_id = repo_search_id("fix-foo")
    r = client.get(f"/api/v1/team/skill/{search_id}/document", headers=hdr)
    assert r.status_code == 200
    data = r.json()
    assert data["name"] == "fix-foo"
    assert data["requested"] == search_id
    assert data["content_sha"]  # main sha репозитория


def test_document_404_unknown_skill(doc_client):
    client, _skill_dir, _reg = doc_client
    hdr = _register(client)
    r = client.get("/api/v1/team/skill/nope-nothing/document", headers=hdr)
    assert r.status_code == 404


def test_document_truncation_large_file(tmp_path):
    skill_dir = tmp_path / "skill"
    skill_dir.mkdir()
    _make_skill(skill_dir, "big-one", big=True)
    traj_root = tmp_path / "team_traj"
    reg = ClientRegistry(tmp_path / "clients2.db")
    server_api.init_team_context(
        join_token="secret-token",
        client_registry=reg,
        skill_dir=skill_dir,
        traj_root=traj_root,
        register_dir=lambda path, label: None,
    )
    app = FastAPI()
    app.include_router(server_api.router)
    client = TestClient(app)
    hdr = _register(client)
    r = client.get("/api/v1/team/skill/big-one/document", headers=hdr)
    assert r.status_code == 200
    data = r.json()
    assert data["truncated"] is True
    assert data["bytes_total"] > server_api._SKILL_DOCUMENT_MAX_BYTES
    # обрезка по байтам + errors="replace" — длина в символах может чуть
    # отличаться от лимита байтов, но не сильно превышать его
    assert len(data["content"]) <= server_api._SKILL_DOCUMENT_MAX_BYTES + 16


def test_valid_document_name_rejects_traversal():
    assert server_api._valid_document_name("fix-foo") is True
    assert server_api._valid_document_name("..") is False
    assert server_api._valid_document_name(".") is False
    assert server_api._valid_document_name("") is False
    assert server_api._valid_document_name("a/b") is False
    assert server_api._valid_document_name("a\\b") is False
    assert server_api._valid_document_name("a\x00b") is False


def test_document_helper_rejects_traversal_name(doc_client):
    """_team_skill_document для имени вне корня — 404, а не чтение чужого файла."""
    _client, skill_dir, _reg = doc_client
    reg_row = _reg  # noqa: F841 — контекст инициализирован фикстурой
    with pytest.raises(HTTPException) as exc_info:
        server_api._team_skill_document("..", "cid")
    assert exc_info.value.status_code == 404
    # и для явного absoluta-имени
    with pytest.raises(HTTPException) as exc_info2:
        server_api._team_skill_document(str(skill_dir.parent / "elsewhere"), "cid")
    assert exc_info2.value.status_code == 404


def test_document_sha_matches_content(doc_client):
    """content_sha для repo = main sha (тот же источник, что у search-результатов)."""
    from xskill.canary import main_sha

    client, skill_dir, _reg = doc_client
    hdr = _register(client)
    r = client.get("/api/v1/team/skill/fix-foo/document", headers=hdr)
    assert r.status_code == 200
    assert r.json()["content_sha"] == main_sha(skill_dir / "fix-foo")
