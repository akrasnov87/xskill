"""Тесты MCP-инструментов: обработчики с замоканным бэкендом + локальный резолв."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from xskill.mcp import backend, tools


# ═══════════════════════════════════════════════════════════════
# Фейковый team-доступ
# ═══════════════════════════════════════════════════════════════


class FakeTeam:
    def __init__(self):
        self.configured = True
        self.server_url = "http://fake.test/xskill"
        self.calls: list[tuple] = []
        self.skill_hub_search_result = {"ok": True, "data": {"results": [], "meta": {}}}
        self.skill_document_result = {"ok": False, "error": "не найдено (HTTP 404)"}
        self.trajectories_search_result = {"ok": True, "data": {"results": [], "count": 0, "meta": {}}}
        self.trajectories_read_result = {"ok": False, "error": "не найдено (HTTP 404)"}
        self.atoms_search_result = {"ok": True, "data": {"results": [], "meta": {}}}
        self.atoms_read_result = {"ok": False, "error": "не найдено (HTTP 404)"}
        self.dashboard_link_result = {
            "ok": True,
            "data": {"user": "u1", "path": "/api/v1/dashboard/login/link?t=otp"},
        }
        self.version_result = {"ok": True, "version": "9.9.9"}

    def skill_hub_search(self, query, limit):
        self.calls.append(("search", query, limit))
        return self.skill_hub_search_result

    def skill_document(self, name):
        self.calls.append(("doc", name))
        return self.skill_document_result

    def trajectories_search(self, **kw):
        self.calls.append(("traj_search", kw))
        return self.trajectories_search_result

    def trajectories_read(self, traj_id, **kw):
        self.calls.append(("traj_read", traj_id, kw))
        return self.trajectories_read_result

    def atoms_search(self, query, limit, names=""):
        self.calls.append(("atom_search", query, limit, names))
        return self.atoms_search_result

    def atoms_read(self, atom_id, **kw):
        self.calls.append(("atom_read", atom_id, kw))
        return self.atoms_read_result

    def dashboard_link(self):
        self.calls.append(("dash",))
        return self.dashboard_link_result

    def version(self):
        return self.version_result


@pytest.fixture
def fake_team(monkeypatch):
    fake = FakeTeam()
    monkeypatch.setattr(tools, "TeamAccess", lambda **kw: fake)
    return fake


def _text(result):
    text, is_error = result
    return text, is_error


# ═══════════════════════════════════════════════════════════════
# search_skills
# ═══════════════════════════════════════════════════════════════


def test_search_skills_team_ok(fake_team):
    fake_team.skill_hub_search_result = {"ok": True, "data": {"results": [
        {"skill_id": "repo@abc", "display_name": "TFS", "description": "описание",
         "source": "repo", "ux_avg": None},
    ], "meta": {"corpus_empty": False}}}
    text, is_error = _text(tools.call_tool("search_skills", {"query": "tfs"}))
    assert is_error is False
    payload = json.loads(text)
    assert payload["scope_used"] == "team"
    assert payload["count"] == 1
    assert payload["results"][0]["skill_id"] == "repo@abc"
    assert payload["results"][0]["name"] == "TFS"
    assert "hint" in payload


def test_search_skills_team_degraded_warning(fake_team):
    fake_team.skill_hub_search_result = {"ok": True, "data": {"results": [], "meta": {
        "degraded_to_bm25": True, "corpus_empty": False}}}
    text, _ = _text(tools.call_tool("search_skills", {"query": "x"}))
    payload = json.loads(text)
    assert any("BM25" in w for w in payload["warnings"])


def test_search_skills_auto_falls_back_to_local_on_team_error(fake_team, monkeypatch):
    fake_team.skill_hub_search_result = {"ok": False, "error": "boom"}
    monkeypatch.setattr(
        tools, "local_skill_search",
        lambda q, k: ([{"name": "loc", "description": "d", "score": 1.0, "source": "local"}], "bm25"),
    )
    text, is_error = _text(tools.call_tool("search_skills", {"query": "x"}))
    assert is_error is False
    payload = json.loads(text)
    assert payload["scope_used"] == "local"
    assert payload["results"][0]["name"] == "loc"
    assert any("boom" in w for w in payload["warnings"])


def test_search_skills_scope_team_without_connection_raises(fake_team):
    fake_team.configured = False
    text, is_error = _text(tools.call_tool("search_skills", {"query": "x", "scope": "team"}))
    assert is_error is True
    assert "xskill connect" in text


def test_search_skills_requires_query(fake_team):
    text, is_error = _text(tools.call_tool("search_skills", {}))
    assert is_error is True
    assert "query" in text


def test_search_skills_top_k_clamped(fake_team):
    text, _ = _text(tools.call_tool("search_skills", {"query": "x", "top_k": 999}))
    assert json.loads(text)["count"] == 0
    assert fake_team.calls[0][2] == 10  # limit передан как maximum=10


# ═══════════════════════════════════════════════════════════════
# skill_read
# ═══════════════════════════════════════════════════════════════


def test_skill_read_local(fake_team, tmp_path, monkeypatch):
    skill_dir = tmp_path / "my-skill"
    skill_dir.mkdir()
    (skill_dir / "SKILL.md").write_text(
        "---\nname: My Skill\ndescription: desc\n---\n# workflow\nstep 1\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(tools, "resolve_local_skill", lambda s: skill_dir)
    text, is_error = _text(tools.call_tool("skill_read", {"skill": "my-skill"}))
    assert is_error is False
    assert "Навык: My Skill (local)" in text
    assert "# workflow" in text
    assert "step 1" in text
    # в team server ходить не нужно
    assert fake_team.calls == []


def test_skill_read_local_truncates_by_max_chars(fake_team, tmp_path, monkeypatch):
    skill_dir = tmp_path / "big"
    skill_dir.mkdir()
    (skill_dir / "SKILL.md").write_text(
        "---\nname: big\n---\n" + "y" * 5000, encoding="utf-8",
    )
    monkeypatch.setattr(tools, "resolve_local_skill", lambda s: skill_dir)
    text, _ = _text(tools.call_tool("skill_read", {"skill": "big", "max_chars": 1000}))
    assert "обрезано" in text
    assert len(text) < 3000


def test_skill_read_server_fallback(fake_team, monkeypatch):
    monkeypatch.setattr(tools, "resolve_local_skill", lambda s: None)
    fake_team.skill_document_result = {"ok": True, "data": {
        "name": "remote-one", "display_name": "Remote", "description": "d",
        "source": "repo", "content": "# hello", "files": ["SKILL.md"],
        "truncated": False,
    }}
    text, is_error = _text(tools.call_tool("skill_read", {"skill": "repo@abc"}))
    assert is_error is False
    assert "team:repo" in text
    assert "# hello" in text
    assert fake_team.calls[0] == ("doc", "repo@abc")


def test_skill_read_not_found_hint(fake_team, monkeypatch):
    monkeypatch.setattr(tools, "resolve_local_skill", lambda s: None)
    text, is_error = _text(tools.call_tool("skill_read", {"skill": "ghost"}))
    assert is_error is True
    assert "search_skills" in text
    assert "skill-тул" in text


def test_skill_read_rejects_paths(fake_team):
    for bad in ("../../etc/passwd", "a/b", "..", "a\\b"):
        text, is_error = _text(tools.call_tool("skill_read", {"skill": bad}))
        assert is_error is True, bad
        assert "именем навыка" in text
    # до team-сервера дело не дошло
    assert fake_team.calls == []


def test_skill_read_without_connection_and_without_local(fake_team, monkeypatch):
    fake_team.configured = False
    monkeypatch.setattr(tools, "resolve_local_skill", lambda s: None)
    text, is_error = _text(tools.call_tool("skill_read", {"skill": "x"}))
    assert is_error is True
    assert "xskill connect" in text


# ═══════════════════════════════════════════════════════════════
# traj_search / traj_cards / traj_read
# ═══════════════════════════════════════════════════════════════


def test_traj_search_team_strips_context(fake_team):
    fake_team.trajectories_search_result = {"ok": True, "data": {"results": [
        {"kind": "traj", "traj_id": "traj_x", "user": "u", "line": 3,
         "snippet": "s", "hit_count": 1,
         "context": [{"line": 1, "hit": False, "text": "шум"}]},
    ], "count": 1, "meta": {"total": 5}}}
    text, is_error = _text(tools.call_tool(
        "traj_search", {"query": "q", "top_k": 5, "page": 2}))
    assert is_error is False
    payload = json.loads(text)
    row = payload["results"][0]
    assert "context" not in row
    assert row["traj_id"] == "traj_x"
    sent = fake_team.calls[0][1]
    assert sent == {"query": "q", "limit": 5, "page": 2, "cards": False, "names": ""}


def test_traj_search_team_cards_text(fake_team):
    fake_team.trajectories_search_result = {"ok": True, "data": {"text": "--- traj_x ---\nкарточка"}}
    text, is_error = _text(tools.call_tool("traj_search", {"query": "q", "cards": True}))
    assert is_error is False
    assert "карточка" in text


def test_traj_search_local_fallback(fake_team, monkeypatch):
    fake_team.trajectories_search_result = {"ok": False, "error": "timeout"}
    monkeypatch.setattr(tools, "local_traj_search", lambda q, k, p: {
        "results": [{"traj_id": "traj_l", "snippet": "s"}], "total": 1,
        "page": p, "page_size": k,
    })
    text, _ = _text(tools.call_tool("traj_search", {"query": "q"}))
    payload = json.loads(text)
    assert payload["scope_used"] == "local"
    assert payload["results"][0]["traj_id"] == "traj_l"


def test_traj_search_local_cards_mode(fake_team, monkeypatch):
    fake_team.configured = False
    monkeypatch.setattr(tools, "local_traj_search", lambda query, top_k, page: {
        "results": [{"traj_id": "traj_1"}, {"traj_id": "traj_2"}],
        "total": 2, "page": 1, "page_size": 2,
    })
    captured = {}

    def fake_cards(ids):
        captured["ids"] = ids
        return "карточки"

    monkeypatch.setattr(tools, "local_traj_cards", fake_cards)
    text, _ = _text(tools.call_tool("traj_search", {"query": "q", "cards": True}))
    assert text == "карточки"
    assert captured["ids"] == ["traj_1", "traj_2"]


def test_traj_cards_limits_and_ids(fake_team):
    text, is_error = _text(tools.call_tool("traj_cards", {"ids": [f"t{i}" for i in range(9)]}))
    assert is_error is True
    assert "максимум 8" in text
    fake_team.trajectories_search_result = {"ok": True, "data": {"text": "CARD TEXT"}}
    text, is_error = _text(tools.call_tool("traj_cards", {"ids": "t1, t2"}))
    assert is_error is False
    assert "CARD TEXT" in text
    assert fake_team.calls[0][1]["ids"] == ["t1", "t2"]


def test_traj_read_renders_payload(fake_team):
    fake_team.trajectories_read_result = {"ok": True, "data": {"result": {
        "kind": "traj", "traj_id": "traj_x", "user": "a-krasnov",
        "offset_start": 10, "offset_end": 20, "total_start": 1, "total_end": 500,
        "total_lines": 499, "truncated": True, "text": "строка\n"},
        "meta": {}}}
    text, is_error = _text(tools.call_tool("traj_read", {"traj_id": "traj_x"}))
    assert is_error is False
    assert "Траектория: traj_x" in text
    assert "L10-L20" in text
    assert "offset_start=20" in text  # подсказка продолжения
    assert "строка" in text


def test_traj_read_forbidden_others_message(fake_team):
    fake_team.trajectories_read_result = {
        "ok": False,
        "error": "чужие траектории читать запрещено сервером (team.server.allow_read_others=false); доступны только свои",
    }
    text, is_error = _text(tools.call_tool("traj_read", {"traj_id": "traj_x"}))
    assert is_error is True
    assert "allow_read_others=false" in text


def test_traj_read_rejects_unsafe_id(fake_team):
    text, is_error = _text(tools.call_tool("traj_read", {"traj_id": "../etc"}))
    assert is_error is True
    assert "недопустимые символы" in text
    assert fake_team.calls == []


def test_traj_read_local_not_found(fake_team, monkeypatch):
    fake_team.configured = False
    monkeypatch.setattr(tools, "local_traj_read", lambda tid, **kw: None)
    text, is_error = _text(tools.call_tool("traj_read", {"traj_id": "traj_x"}))
    assert is_error is True
    assert "не найдена" in text


# ═══════════════════════════════════════════════════════════════
# atom_search / atom_read
# ═══════════════════════════════════════════════════════════════


def test_atom_search_caps_fields(fake_team):
    fake_team.atoms_search_result = {"ok": True, "data": {"results": [{
        "atom_id": "atom_1", "traj_id": "traj_1",
        "intent": "и" * 500, "summary": "с" * 900,
        "offset_start": 1, "offset_end": 9, "score": 0.5,
        "used_skills": ["tfs"],
    }], "count": 1, "meta": {}}}
    text, _ = _text(tools.call_tool("atom_search", {"query": "q"}))
    row = json.loads(text)["results"][0]
    assert len(row["intent"]) <= backend.MAX_INTENT_CHARS
    assert len(row["summary"]) <= backend.MAX_SUMMARY_CHARS
    assert row["atom_id"] == "atom_1"


def test_atom_search_local_fallback(fake_team, monkeypatch):
    fake_team.atoms_search_result = {"ok": False, "error": "boom"}
    monkeypatch.setattr(tools, "local_atom_search", lambda q, k: [
        {"atom_id": "a1", "traj_id": "t1", "intent": "i", "summary": "s",
         "offset_start": 1, "offset_end": 2, "score": 0.1, "used_skills": []},
    ])
    text, _ = _text(tools.call_tool("atom_search", {"query": "q"}))
    payload = json.loads(text)
    assert payload["scope_used"] == "local"
    assert payload["results"][0]["atom_id"] == "a1"


def test_atom_read_renders_and_validates(fake_team):
    fake_team.atoms_read_result = {"ok": True, "data": {"result": {
        "kind": "atom", "atom_id": "atom_1", "traj_id": "traj_1",
        "user": "u", "intent": "намерение", "summary": "кратко",
        "offset_start": 5, "offset_end": 15, "total_start": 5, "total_end": 15,
        "total_lines": 10, "truncated": False, "text": "тело\n"}}}
    text, is_error = _text(tools.call_tool("atom_read", {"atom_id": "atom_1"}))
    assert is_error is False
    assert "Атом: atom_1" in text
    assert "намерение" in text
    assert "тело" in text

    text, is_error = _text(tools.call_tool("atom_read", {"atom_id": "bad id!"}))
    assert is_error is True


# ═══════════════════════════════════════════════════════════════
# status / stats / dashboard_link
# ═══════════════════════════════════════════════════════════════


def test_status_returns_backend_dict(monkeypatch):
    monkeypatch.setattr(tools, "build_status", lambda: {"role": "client", "ok": True})
    text, is_error = _text(tools.call_tool("status", {}))
    assert is_error is False
    assert json.loads(text)["role"] == "client"


def test_stats_internal_error_is_caught(monkeypatch):
    def boom():
        raise RuntimeError("db gone")

    monkeypatch.setattr(tools, "build_stats", boom)
    text, is_error = _text(tools.call_tool("stats", {}))
    assert is_error is True
    assert "внутренний сбой" in text
    assert "db gone" not in text  # детали исключения агенту не светим


def test_dashboard_link_requires_connection(fake_team):
    fake_team.configured = False
    text, is_error = _text(tools.call_tool("dashboard_link", {}))
    assert is_error is True


def test_dashboard_link_builds_url(fake_team):
    text, is_error = _text(tools.call_tool("dashboard_link", {}))
    assert is_error is False
    payload = json.loads(text)
    assert payload["url"] == "http://fake.test/xskill/api/v1/dashboard/login/link?t=otp"
    assert "секрет" in payload["note"]


# ═══════════════════════════════════════════════════════════════
# backend: локальный резолв навыков (без моков на самих функциях)
# ═══════════════════════════════════════════════════════════════


def _make_local_skill(root: Path, name: str, fm_name: str | None = None):
    d = root / name
    d.mkdir(parents=True)
    shown = fm_name or name
    (d / "SKILL.md").write_text(
        f"---\nname: {shown}\ndescription: d\n---\nbody\n", encoding="utf-8",
    )
    return d


def test_resolve_local_skill_by_name_and_repo_id(tmp_path, monkeypatch):
    lib = tmp_path / "skill"
    lib.mkdir()
    target = _make_local_skill(lib, "fix-foo")
    (lib / "other").mkdir()
    monkeypatch.setattr(backend, "local_skill_roots", lambda: [lib])

    assert backend.resolve_local_skill("fix-foo") == target
    repo_id = "repo@" + hashlib.sha256(b"fix-foo").hexdigest()
    assert backend.resolve_local_skill(repo_id) == target
    assert backend.resolve_local_skill("не-существует") is None


def test_resolve_local_skill_by_display_name(tmp_path, monkeypatch):
    lib = tmp_path / "skill"
    lib.mkdir()
    target = _make_local_skill(lib, "dir-name", fm_name="Pretty Name")
    monkeypatch.setattr(backend, "local_skill_roots", lambda: [lib])
    assert backend.resolve_local_skill("pretty name") == target
    assert backend.resolve_local_skill("Pretty Name") == target


def test_resolve_local_skill_rejects_paths(tmp_path, monkeypatch):
    monkeypatch.setattr(backend, "local_skill_roots", lambda: [tmp_path])
    assert backend.resolve_local_skill("../etc") is None
    assert backend.resolve_local_skill("a/b") is None
    assert backend.resolve_local_skill("") is None


def test_repo_search_id_matches_server_module(tmp_path, monkeypatch):
    from xskill.team.server.skill_manifest import repo_search_id as server_rid

    assert backend.repo_search_id("fix-foo") == server_rid("fix-foo")


def test_list_skill_files_skips_hidden_and_git(tmp_path):
    d = tmp_path / "s"
    (d / ".git" / "objects").mkdir(parents=True)
    (d / ".git" / "config").write_text("x")
    (d / ".marker").write_text("x")
    (d / "references").mkdir()
    (d / "SKILL.md").write_text("x")
    (d / "references" / "a.md").write_text("x")
    files = backend.list_skill_files(d)
    assert files == ["SKILL.md", "references/a.md"]


def test_local_skill_search_bm25_fallback(monkeypatch):
    from xskill import runtime

    monkeypatch.setattr(runtime, "read_status", lambda: {"running": False})
    monkeypatch.setattr(
        "xskill.cli._local_bm25_hits",
        lambda query, top_k: [
            {"skill_name": "hit-one", "description": "d", "bm25_score": 2.5},
        ],
    )
    hits, mode = backend.local_skill_search("query", 5)
    assert mode == "bm25"
    assert hits[0]["name"] == "hit-one"
    assert hits[0]["score"] == 2.5
