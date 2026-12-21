"""edit_jobs.py — клиентский SkillEditAgent: очередь edit-задач (v1).

Дизайн: docs/dev-plan/client-side-edit-jobs-design.md

Идея: последний крупный серверный LLM-этап (skill_edit) выполняется на клиенте.
Сервер оставляет гейтинг, git-репозиторий скилла (ветки baby/main/staging),
canary, валидацию результата и коммит.

Распределение ownership-first:
  - «причина» (автор атома, дотолкнувшего порог / топ-контрибьютор) получает
    targeted-job с TTL owner_ttl_seconds;
  - после истечения TTL / если он не забрал — задача открывается пулу (pull);
  - если задачу никто не взял за fallback_after_seconds (или ≥ max_attempts
    неудач) — watcher разрешает серверный SkillEditAgent (fallback).

VIP: v1 работает «одна задача = один прогон агента на клиенте → файлы →
валидация → коммит сервером (baby→main или main→staging) → consume candidates».
Сложные серверные сценарии (прогрессивные батчи, jam) остаются штатному SEA.
"""
from __future__ import annotations

import json
import logging
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger("xskill.team.edit_jobs")

EDIT_JOB_DB_NAME = "edit_jobs.db"

DEFAULT_OWNER_TTL = 900          # 15 мин: targeted-окно владельца
DEFAULT_LEASE_TTL = 1800         # 30 мин: аренда задачи
DEFAULT_FALLBACK_AFTER = 1800    # 30 мин: pending без claim → серверный SEA
DEFAULT_MAX_ATTEMPTS = 3         # N неудач (за окно) → серверный SEA
DEFAULT_MAX_ATOM_CHARS = 1200    # обрезка raw_segment атома в payload
DEFAULT_EDIT_BATCH_SIZE = 5      # прогрессивные батчи на baby (как в SkillEditAgent)
FAILURES_WINDOW_SECONDS = 3600
MAX_FILES = 32
MAX_FILE_BYTES = 65536
MAX_TOTAL_BYTES = 262144
ACTIVE_STATES = ("pending", "leased")


class EditJobError(ValueError):
    """Ошибка операции с edit-job (невалидный запрос/состояние)."""


def _cfg(config: Optional[dict]) -> dict:
    c = (config or {}).get("edit_jobs") or {}
    return {
        "owner_ttl": float(c.get("owner_ttl_seconds", DEFAULT_OWNER_TTL)),
        "lease_ttl": float(c.get("lease_ttl_seconds", DEFAULT_LEASE_TTL)),
        "fallback_after": float(c.get("fallback_after_seconds", DEFAULT_FALLBACK_AFTER)),
        "max_attempts": int(c.get("max_attempts", DEFAULT_MAX_ATTEMPTS)),
        "max_atom_chars": int(c.get("max_atom_chars", DEFAULT_MAX_ATOM_CHARS)),
        "batch_size": max(1, int(c.get("batch_size", DEFAULT_EDIT_BATCH_SIZE))),
    }


def _db_path() -> Path:
    from xskill.config import XSKILL_HOME
    return Path(XSKILL_HOME) / EDIT_JOB_DB_NAME


def _connect(db_path: Optional[Path] = None) -> sqlite3.Connection:
    p = Path(db_path) if db_path else _db_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(p), timeout=10.0)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA busy_timeout=10000")
    con.execute("""
        CREATE TABLE IF NOT EXISTS edit_jobs (
            job_id TEXT PRIMARY KEY,
            skill_name TEXT NOT NULL,
            branch TEXT NOT NULL,
            base_sha TEXT NOT NULL DEFAULT '',
            state TEXT NOT NULL DEFAULT 'pending',
            preferred_client_id TEXT,
            owner_expires_at REAL,
            lease_client_id TEXT,
            lease_until REAL,
            attempts INTEGER NOT NULL DEFAULT 0,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            result_sha TEXT,
            error TEXT,
            payload_json TEXT NOT NULL
        )
    """)
    con.execute(
        "CREATE INDEX IF NOT EXISTS idx_edit_jobs_skill_state "
        "ON edit_jobs(skill_name, state)")
    _cols = {r[1] for r in con.execute("PRAGMA table_info(edit_jobs)")}
    if "owner_candidates_json" not in _cols:
        con.execute(
            "ALTER TABLE edit_jobs ADD COLUMN owner_candidates_json TEXT NOT NULL DEFAULT ''")
    if "owner_index" not in _cols:
        con.execute(
            "ALTER TABLE edit_jobs ADD COLUMN owner_index INTEGER NOT NULL DEFAULT 0")
    return con


# ── сбор данных для job'а ─────────────────────────────────────────

def _skill_head_sha(skill_path: Path) -> str:
    try:
        from xskill.skill.git import run_git
        code, out, _ = run_git(["rev-parse", "HEAD"], cwd=str(skill_path))
        if code == 0:
            return out.strip()
    except Exception:
        logger.debug("edit_jobs: rev-parse HEAD failed for %s",
                     skill_path, exc_info=True)
    return ""


def _skill_files(skill_path: Path) -> dict[str, str]:
    """Текстовые файлы скилла: SKILL.md + references/ + scripts/."""
    out: dict[str, str] = {}
    md = skill_path / "SKILL.md"
    if md.is_file():
        try:
            out["SKILL.md"] = md.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            pass
    for base in ("references", "scripts"):
        root = skill_path / base
        if not root.is_dir():
            continue
        for f in sorted(root.rglob("*")):
            if not f.is_file():
                continue
            rel = f.relative_to(skill_path).as_posix()
            try:
                if f.stat().st_size > MAX_FILE_BYTES:
                    continue
                out[rel] = f.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            if len(out) >= MAX_FILES:
                break
    return out


def _client_id_for_label(label: str) -> Optional[str]:
    label = (label or "").strip()
    if not label:
        return None
    try:
        from xskill.config import get_team_clients_db_path
        from xskill.team.server.client_registry import ClientRegistry
        reg = ClientRegistry(get_team_clients_db_path())
        for row in reg.list():
            if str(row.get("client_id") or "") == label:
                return label
            if str(row.get("user_name") or "") == label:
                return str(row.get("client_id") or "") or None
    except Exception:
        logger.debug("edit_jobs: client registry lookup failed", exc_info=True)
    return None


def _collect_atoms(atom_ids: list[str], watch_dirs: Optional[list],
                   max_chars: int) -> tuple[list[dict], dict[str, str]]:
    """Загрузить AtomTask'ы кандидатов из watch-dir сторов + карту owner'ов."""
    from xskill.pipeline.atom import AtomTaskStore
    remaining = set(atom_ids)
    atoms: list[dict] = []
    owners: dict[str, str] = {}
    label_cache: dict[str, Optional[str]] = {}
    for wd in watch_dirs or []:
        if not remaining:
            break
        path = Path(str(wd.get("path") or ""))
        if not path.is_dir():
            continue
        try:
            store = AtomTaskStore(path)
        except Exception:
            continue
        label = str(wd.get("label") or "")
        for aid in list(remaining):
            try:
                a = store.load(aid)
            except Exception:
                continue
            remaining.discard(aid)
            atoms.append({
                "atom_id": a.atom_id,
                "traj_id": a.traj_id,
                "offset_start": a.offset_start,
                "offset_end": a.offset_end,
                "intent": a.intent,
                "summary": a.summary,
                "tags": list(a.tags or []),
                "used_skills": list(a.used_skills or []),
                "ux_score": a.ux_score,
                "raw_segment": str(a.raw_segment or "")[:max_chars],
                "context_prefix": str(a.context_prefix or "")[:400],
            })
            if label:
                if label not in label_cache:
                    label_cache[label] = _client_id_for_label(label)
                cid = label_cache[label]
                if cid:
                    owners[aid] = cid
    return atoms, owners


def _pick_owner(candidates: list[dict], owner_by_atom: dict[str, str],
                threshold: int = 10) -> Optional[str]:
    """Кто «причина»: threshold_crosser → top_contributor → None."""
    acc = 0
    for c in candidates:
        try:
            ws = int(c.get("weightscore") or 0)
        except (TypeError, ValueError):
            ws = 0
        acc += ws
        if acc >= threshold:
            owner = owner_by_atom.get(str(c.get("atom_id") or ""))
            if owner:
                return owner
            break
    totals: dict[str, int] = {}
    last_owner: Optional[str] = None
    for c in candidates:
        o = owner_by_atom.get(str(c.get("atom_id") or ""))
        if not o:
            continue
        try:
            ws = int(c.get("weightscore") or 0)
        except (TypeError, ValueError):
            ws = 0
        totals[o] = totals.get(o, 0) + ws
        last_owner = o
    if not totals:
        return None
    return max(totals.items(), key=lambda kv: (kv[1], 1 if kv[0] == last_owner else 0))[0]


def _rank_owners(candidates: list[dict], owner_by_atom: dict[str, str],
                 last_editor: Optional[str] = None,
                 threshold: int = 10) -> list[str]:
    """Упорядоченный список кандидатов-владельцев задачи.

    Порядок: last_editor (кто последним менял навык) → threshold_crosser
    (если last_editor нет) → остальные контрибьюторы по убыванию вклада
    (weightscore; при равенстве — чей атом в файле последний).
    Если кандидат не забрал задачу за owner_ttl — ход переходит следующему,
    после последнего задача открывается общему пулу.
    """
    ranked: list[str] = []
    if last_editor:
        ranked.append(last_editor)
    # threshold_crosser
    acc = 0
    crosser: Optional[str] = None
    for c in candidates:
        try:
            ws = int(c.get("weightscore") or 0)
        except (TypeError, ValueError):
            ws = 0
        acc += ws
        if acc >= threshold:
            crosser = owner_by_atom.get(str(c.get("atom_id") or ""))
            break
    if not last_editor and crosser and crosser not in ranked:
        ranked.append(crosser)
    totals: dict[str, int] = {}
    last_owner: Optional[str] = None
    for c in candidates:
        o = owner_by_atom.get(str(c.get("atom_id") or ""))
        if not o:
            continue
        try:
            ws = int(c.get("weightscore") or 0)
        except (TypeError, ValueError):
            ws = 0
        totals[o] = totals.get(o, 0) + ws
        last_owner = o
    ordered = sorted(
        totals.items(),
        key=lambda kv: (kv[1], 1 if kv[0] == last_owner else 0),
        reverse=True)
    for o, _ in ordered:
        if o not in ranked:
            ranked.append(o)
    return ranked


def _skill_catalog(skill_dir: Optional[Path]) -> list[dict]:
    """Лёгкий каталог навыков (name + description) для клиентского desc_opt:
    локальный выбор decoy-навыков без обращения к серверному embedding."""
    if skill_dir is None:
        return []
    root = Path(skill_dir)
    if not root.is_dir():
        return []
    from xskill.skill.frontmatter import parse as fm_parse
    out: list[dict] = []
    for d in sorted(root.iterdir()):
        if not d.is_dir() or d.name.startswith("."):
            continue
        MD = d / "SKILL.md"
        if not MD.is_file():
            continue
        try:
            fm, _body = fm_parse(MD.read_text(encoding="utf-8"))
            desc = str(fm.get("description") or "").strip().replace("\n", " ")
        except Exception:
            continue
        if desc:
            out.append({"name": d.name, "description": desc[:400]})
    return out


def _skill_files_at_ref(skill_path: Path, ref: str) -> Optional[dict[str, str]]:
    """Текстовые файлы навыка на указанной ветке (dulwich, без checkout)."""
    try:
        from dulwich.objects import Blob, Tree
        from xskill.skill.git import _open_repo, _resolve_rev
    except Exception:
        return None
    out: dict[str, str] = {}
    try:
        with _open_repo(skill_path) as repo:
            sha = _resolve_rev(repo, ref)
            if not sha:
                return None
            commit = repo[sha]
            tree = repo[commit.tree]

            def walk(t, prefix=""):
                for entry in t.items():
                    name = entry.path.decode("utf-8", "strict")
                    rel = f"{prefix}{name}"
                    obj = repo[entry.sha]
                    if isinstance(obj, Tree):
                        walk(obj, rel + "/")
                    elif isinstance(obj, Blob):
                        if rel == "SKILL.md" or rel.startswith((
                                "references/", "scripts/")):
                            if rel != "SKILL.md" and len(obj.data) > MAX_FILE_BYTES:
                                continue
                            try:
                                out[rel] = obj.data.decode("utf-8")
                            except UnicodeDecodeError:
                                continue

            walk(tree)
        return out
    except Exception:
        logger.warning("edit_jobs: read files at %s failed for %s",
                       ref, skill_path, exc_info=True)
        return None


def _build_payload(
    skill_path: Path, watch_dirs: Optional[list], cfg: dict,
    config: Optional[dict] = None,
) -> Optional[tuple[dict, Optional[str], dict[str, str]]]:
    """Собрать payload edit-job: mode=edit|graduate|jam.

    - edit: батч кандидатов (<= batch_size) на baby/main;
    - graduate: baby с checkpoint и пустым buffer → клиент возвращает файлы,
      сервер поднимает baby→main (без LLM);
    - jam: staging + jam-гейты → база = содержимое staging, клиент дописывает
      кандидатов, сервер ff-merge staging→main + commit + discard staging.
    """
    from xskill.skill import candidates as C
    from xskill.skill.git import current_branch, run_git
    data = C.load_candidates(skill_path)
    all_candidates = list(data.get("candidates") or [])
    branch = current_branch(str(skill_path)) or ""
    base_sha = _skill_head_sha(skill_path)
    staging_exists = run_git(
        ["rev-parse", "--verify", "staging"], cwd=str(skill_path))[0] == 0

    mode = "edit"
    files: Optional[dict[str, str]] = None
    if staging_exists:
        # jam-режим или hold (не планируем)
        try:
            from xskill.canary import CanaryConfig, evaluate_jam_gates
            jam_cfg = CanaryConfig.from_dict(
                ((config or {}).get("canary") or {}))
            total_ws = sum(int(c.get("weightscore") or 0)
                           for c in all_candidates)
            if not evaluate_jam_gates(
                    skill_path, total_ws=total_ws, config=jam_cfg).get("ok"):
                return None
        except Exception:
            logger.warning("edit_jobs: jam gate check failed for %s",
                           skill_path.name, exc_info=True)
            return None
        files = _skill_files_at_ref(skill_path, "staging")
        if files is None:
            return None
        mode = "jam"
        branch = "main"
    elif branch == "baby" and not all_candidates:
        # graduate без кандидатов (baby checkpoint с пустым buffer)
        if run_git(["rev-parse", "--verify", "baby~1"],
                   cwd=str(skill_path))[0] != 0:
            return None
        payload = {
            "skill_name": skill_path.name,
            "mode": "graduate",
            "branch": "baby",
            "base_sha": base_sha,
            "files": _skill_files(skill_path),
            "candidates": [],
            "atoms": [],
            "total_candidates": 0,
            "batch_size": 0,
            "skill_opt": dict((config or {}).get("skill_opt") or {}),
            "skill_catalog": _skill_catalog(skill_path.parent),
        }
        return payload, None, {}
    elif branch not in ("baby", "main"):
        return None

    batch = all_candidates[:cfg.get("batch_size", DEFAULT_EDIT_BATCH_SIZE)]
    if mode == "edit" and not batch:
        return None
    norm_cands = []
    atom_ids = []
    for c in batch:
        aid = str(c.get("atom_id") or "")
        if not aid:
            continue
        try:
            ws = int(c.get("weightscore") or 0)
        except (TypeError, ValueError):
            ws = 0
        norm_cands.append({"atom_id": aid, "weightscore": ws,
                           "note": str(c.get("note") or "")})
        atom_ids.append(aid)
    if mode == "edit" and not norm_cands:
        return None
    atoms, owners = _collect_atoms(atom_ids, watch_dirs, cfg["max_atom_chars"])
    owner = _pick_owner(norm_cands, owners) if norm_cands else None
    payload = {
        "skill_name": skill_path.name,
        "mode": mode,
        "branch": branch,
        "base_sha": base_sha,
        "files": files if files is not None else _skill_files(skill_path),
        "candidates": norm_cands,
        "atoms": atoms,
        "total_candidates": len(all_candidates),
        "batch_size": len(norm_cands),
        "skill_opt": dict((config or {}).get("skill_opt") or {}),
        "skill_catalog": _skill_catalog(skill_path.parent),
    }
    return payload, owner, owners


# ── жизненный цикл job'ов ─────────────────────────────────────────

def _reclaim_expired_leases(con: sqlite3.Connection, now: float) -> int:
    """Истёкшие аренды (клиент умер/перезапустился) → обратно в pending."""
    cur = con.execute(
        "UPDATE edit_jobs SET state='pending', lease_client_id=NULL, "
        "lease_until=NULL, updated_at=? "
        "WHERE state='leased' AND lease_until IS NOT NULL AND lease_until < ?",
        (now, now))
    if cur.rowcount:
        con.commit()
        logger.info("edit_jobs: возвращено в pending %d истёкших аренд",
                    cur.rowcount)
    return int(cur.rowcount or 0)


def release_client_jobs(client_id: str, *, db_path: Optional[Path] = None) -> int:
    """Отдать обратно в пул все арендованные задачи клиента (рестарт клиента)."""
    if not client_id:
        return 0
    now = time.time()
    con = _connect(db_path)
    try:
        cur = con.execute(
            "UPDATE edit_jobs SET state='pending', lease_client_id=NULL, "
            "lease_until=NULL, updated_at=? "
            "WHERE state='leased' AND lease_client_id=?",
            (now, client_id))
        con.commit()
        n = int(cur.rowcount or 0)
        if n:
            logger.info("edit_jobs: client %s отпустил %d задач(и)", client_id[:8], n)
        return n
    finally:
        con.close()


def _advance_owner_turns(con: sqlite3.Connection, now: float,
                          owner_ttl: float) -> int:
    """Передать pending-задачу следующему кандидату после истечения хода.

    Ход каждого кандидата = owner_ttl. Когда кандидаты кончились —
    preferred_client_id=NULL (задача открыта общему пулу).
    """
    rows = con.execute(
        "SELECT job_id, owner_index, owner_candidates_json FROM edit_jobs "
        "WHERE state='pending' AND preferred_client_id IS NOT NULL "
        "AND owner_expires_at IS NOT NULL AND owner_expires_at <= ?",
        (now,)).fetchall()
    changed = 0
    for r in rows:
        try:
            cands = json.loads(r["owner_candidates_json"] or "[]")
            if not isinstance(cands, list):
                cands = []
        except Exception:
            cands = []
        nxt = int(r["owner_index"] or 0) + 1
        if nxt < len(cands):
            new_owner = str(cands[nxt])
            new_exp = now + owner_ttl
            new_idx = nxt
        else:
            new_owner = None
            new_exp = None
            new_idx = int(r["owner_index"] or 0)
        con.execute(
            "UPDATE edit_jobs SET preferred_client_id=?, owner_index=?, "
            "owner_expires_at=?, updated_at=? WHERE job_id=?",
            (new_owner, new_idx, new_exp, now, r["job_id"]))
        changed += 1
        logger.info("edit_jobs: job %s ход владельца → %s",
                    r["job_id"][:8], new_owner or "общий пул")
    if changed:
        con.commit()
    return changed


def ensure_job_or_fallback(
    skill_path: Path,
    *,
    watch_dirs: Optional[list] = None,
    config: Optional[dict] = None,
    db_path: Optional[Path] = None,
) -> str:
    """Вызывается watcher'ом для actionable skill.

    Возвращает:
      "created"  — создан новый pending job (серверный SEA не нужен);
      "active"   — job уже есть (pending/leased) — ждём клиента;
      "fallback" — разрешить серверный SkillEditAgent (pending завис/много неудач).
    """
    cfg = _cfg(config)
    name = skill_path.name
    now = time.time()
    con = _connect(db_path)
    try:
        _reclaim_expired_leases(con, now)
        _advance_owner_turns(con, now, cfg["owner_ttl"])
        row = con.execute(
            "SELECT job_id, state, created_at FROM edit_jobs "
            "WHERE skill_name=? AND state IN ('pending','leased') "
            "ORDER BY created_at DESC LIMIT 1", (name,)).fetchone()
        if row is not None:
            if (row["state"] == "pending"
                    and now - float(row["created_at"]) >= cfg["fallback_after"]):
                # Таймаут fallback — про «клиентов нет/они не берут задачи»,
                # а не про возраст хвоста большой очереди. Если клиент активен
                # (держит аренду или недавно завершил задачу), старый pending
                # не отдаём серверу — пусть клиент дорабатывает очередь.
                client_alive = (
                    con.execute(
                        "SELECT 1 FROM edit_jobs WHERE state='leased' LIMIT 1"
                    ).fetchone() is not None
                    or con.execute(
                        "SELECT 1 FROM edit_jobs WHERE state='completed' "
                        "AND updated_at >= ? LIMIT 1",
                        (now - cfg["fallback_after"],),
                    ).fetchone() is not None
                )
                if not client_alive:
                    con.execute(
                        "UPDATE edit_jobs SET state='expired', updated_at=? "
                        "WHERE job_id=?", (now, row["job_id"]))
                    con.commit()
                    logger.info(
                        "edit_jobs: %s pending job истёк → server fallback",
                        name)
                    return "fallback"
            return "active"
        failures = con.execute(
            "SELECT COUNT(*) AS c FROM edit_jobs WHERE skill_name=? "
            "AND state='failed' AND updated_at >= ?",
            (name, now - FAILURES_WINDOW_SECONDS)).fetchone()["c"]
        if int(failures or 0) >= cfg["max_attempts"]:
            return "fallback"
        built = _build_payload(skill_path, watch_dirs, cfg, config)
        if built is None:
            return "fallback"
        payload, _atom_owner, atom_owners = built
        mode = payload.get("mode", "edit")
        # last_editor: если навык последним менял клиент (его edit-job завершён
        # и result_sha == текущему HEAD навыка), следующую правку отдаём ему —
        # независимо от того, кто автор атомов-кандидатов.
        last = con.execute(
            "SELECT lease_client_id, result_sha FROM edit_jobs "
            "WHERE skill_name=? AND state='completed' "
            "AND lease_client_id IS NOT NULL AND lease_client_id != '' "
            "ORDER BY updated_at DESC LIMIT 1", (name,)).fetchone()
        last_editor = None
        if (last is not None and last["lease_client_id"]
                and (last["result_sha"] or "") == (payload.get("base_sha") or "")):
            last_editor = last["lease_client_id"]
        if mode == "graduate":
            ranked = []
            owner = None
            owner_rule = "graduate"
        else:
            ranked = _rank_owners(
                payload.get("candidates") or [], atom_owners,
                last_editor=last_editor)
            owner = ranked[0] if ranked else None
            owner_rule = "last_editor" if last_editor else "atoms"
        job_id = uuid.uuid4().hex
        con.execute(
            "INSERT INTO edit_jobs (job_id, skill_name, branch, base_sha, state, "
            "preferred_client_id, owner_expires_at, owner_candidates_json, "
            "owner_index, created_at, updated_at, payload_json) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (job_id, name, payload["branch"], payload.get("base_sha", ""),
             "pending", owner, (now + cfg["owner_ttl"]) if owner else None,
             json.dumps(ranked, ensure_ascii=False), 0,
             now, now, json.dumps(payload, ensure_ascii=False)))
        con.commit()
        logger.info(
            "edit_jobs: создан job %s для %s (mode=%s, branch=%s, owner=%s, "
            "rule=%s, candidates=%d/%d)",
            job_id[:8], name, mode, payload["branch"], owner or "-",
            owner_rule, len(ranked), payload.get("total_candidates", 0))
        return "created"
    finally:
        con.close()


def _validate_active_row(row: sqlite3.Row, skill_dir: Optional[Path]) -> bool:
    """Job ещё актуален? (навык существует, ветка/HEAD/candidates не изменились)."""
    if skill_dir is None:
        return True
    skill_path = Path(skill_dir) / row["skill_name"]
    if not skill_path.is_dir():
        return False
    from xskill.skill import candidates as C
    from xskill.skill.git import current_branch, run_git
    try:
        payload = json.loads(row["payload_json"] or "{}")
    except (json.JSONDecodeError, IndexError, KeyError):
        payload = {}
    mode = str(payload.get("mode") or "edit")
    data = C.load_candidates(skill_path)
    candidates = list(data.get("candidates") or [])
    total = 0
    for c in candidates:
        try:
            total += int(c.get("weightscore") or 0)
        except (TypeError, ValueError):
            pass
    branch = current_branch(str(skill_path)) or ""
    if branch != row["branch"]:
        return False
    base = row["base_sha"] or ""
    if base and _skill_head_sha(skill_path) != base:
        return False
    if mode == "graduate":
        # baby checkpoint без кандидатов; если появились кандидаты — пусть
        # их обработает обычный edit-job
        return branch == "baby" and not candidates
    if mode == "jam":
        return run_git(
            ["rev-parse", "--verify", "staging"],
            cwd=str(skill_path))[0] == 0
    if branch == "baby":
        # прогрессивные батчи: baby с checkpoint валиден и при сумме < порога
        baby_checkpoint = run_git(
            ["rev-parse", "baby~1"], cwd=str(skill_path))[0] == 0
        return bool(candidates) and (
            baby_checkpoint or total >= C.ATOM_PROMOTION_THRESHOLD)
    if branch == "main":
        return (total >= C.ATOM_PROMOTION_THRESHOLD
                and run_git(["rev-parse", "--verify", "staging"],
                            cwd=str(skill_path))[0] != 0)
    return False


def _job_out(row: sqlite3.Row) -> dict:
    payload = {}
    try:
        payload = json.loads(row["payload_json"] or "{}")
    except json.JSONDecodeError:
        payload = {}
    out = dict(payload)
    out.update({
        "job_id": row["job_id"],
        "skill_name": row["skill_name"],
        "branch": row["branch"],
        "base_sha": row["base_sha"],
        "lease_until": row["lease_until"],
        "attempts": row["attempts"],
    })
    return out


def claim_next(
    client_id: str,
    *,
    skill_dir: Optional[Path] = None,
    config: Optional[dict] = None,
    db_path: Optional[Path] = None,
) -> Optional[dict]:
    """Атомарно выдать клиенту pending-job (owner-first, затем пул)."""
    cfg = _cfg(config)
    now = time.time()
    con = _connect(db_path)
    try:
        _reclaim_expired_leases(con, now)
        _advance_owner_turns(con, now, cfg["owner_ttl"])
        rows = con.execute(
            "SELECT * FROM edit_jobs WHERE state='pending' "
            "ORDER BY created_at ASC").fetchall()
        for row in rows:
            owner = row["preferred_client_id"]
            owner_exp = row["owner_expires_at"]
            eligible = (not owner) or owner == client_id or (
                owner_exp is not None and float(owner_exp) <= now)
            if not eligible:
                continue
            if not _validate_active_row(row, skill_dir):
                con.execute(
                    "UPDATE edit_jobs SET state='stale', updated_at=? WHERE job_id=?",
                    (now, row["job_id"]))
                con.commit()
                continue
            lease_until = now + cfg["lease_ttl"]
            cur = con.execute(
                "UPDATE edit_jobs SET state='leased', lease_client_id=?, "
                "lease_until=?, attempts=attempts+1, updated_at=? "
                "WHERE job_id=? AND state='pending'",
                (client_id, lease_until, now, row["job_id"]))
            con.commit()
            if cur.rowcount != 1:
                continue
            row = con.execute(
                "SELECT * FROM edit_jobs WHERE job_id=?", (row["job_id"],)).fetchone()
            out = _job_out(row)
            out["lease_until"] = lease_until
            return out
        return None
    finally:
        con.close()


def get_job(job_id: str, db_path: Optional[Path] = None) -> Optional[dict]:
    con = _connect(db_path)
    try:
        row = con.execute(
            "SELECT * FROM edit_jobs WHERE job_id=?", (job_id,)).fetchone()
        return _job_out(row) if row is not None else None
    finally:
        con.close()


def heartbeat_job(job_id: str, client_id: str, *,
                  config: Optional[dict] = None,
                  db_path: Optional[Path] = None) -> Optional[float]:
    cfg = _cfg(config)
    now = time.time()
    lease_until = now + cfg["lease_ttl"]
    con = _connect(db_path)
    try:
        cur = con.execute(
            "UPDATE edit_jobs SET lease_until=?, updated_at=? "
            "WHERE job_id=? AND state='leased' AND lease_client_id=?",
            (lease_until, now, job_id, client_id))
        con.commit()
        return lease_until if cur.rowcount == 1 else None
    finally:
        con.close()


def fail_job(job_id: str, client_id: str, reason: str = "", *,
             db_path: Optional[Path] = None) -> bool:
    now = time.time()
    con = _connect(db_path)
    try:
        cur = con.execute(
            "UPDATE edit_jobs SET state='failed', error=?, updated_at=? "
            "WHERE job_id=? AND state='leased' AND lease_client_id=?",
            (str(reason or "")[:500], now, job_id, client_id))
        con.commit()
        return cur.rowcount == 1
    finally:
        con.close()


def list_jobs(*, limit: int = 50, db_path: Optional[Path] = None) -> list[dict]:
    """Последние edit-jobs (для дашборда/наблюдаемости)."""
    con = _connect(db_path)
    try:
        rows = con.execute(
            "SELECT job_id, skill_name, branch, state, preferred_client_id, "
            "owner_expires_at, lease_client_id, lease_until, attempts, "
            "created_at, updated_at, result_sha, error FROM edit_jobs "
            "ORDER BY updated_at DESC LIMIT ?", (int(limit),)).fetchall()
        return [dict(r) for r in rows]
    finally:
        con.close()


# ── валидация результата и коммит ─────────────────────────────────

def _validate_result_files(skill_name: str, files: Any) -> dict[str, str]:
    if not isinstance(files, dict) or not files:
        raise EditJobError("files пуст")
    if "SKILL.md" not in files:
        raise EditJobError("SKILL.md обязателен")
    if len(files) > MAX_FILES:
        raise EditJobError(f"слишком много файлов (> {MAX_FILES})")
    cleaned: dict[str, str] = {}
    total = 0
    for path, content in files.items():
        if not isinstance(path, str) or not isinstance(content, str):
            raise EditJobError("files: путь и содержимое должны быть строками")
        p = path.strip().replace("\\", "/")
        if (not p or p.startswith("/") or "\x00" in p
                or ".." in Path(p).parts):
            raise EditJobError(f"недопустимый путь: {path!r}")
        if p != "SKILL.md" and not (
                p.startswith("references/") or p.startswith("scripts/")):
            raise EditJobError(f"недопустимый путь (разрешены только SKILL.md, "
                               f"references/*, scripts/*): {p!r}")
        if len(content.encode("utf-8")) > MAX_FILE_BYTES:
            raise EditJobError(f"файл слишком большой: {p}")
        total += len(content.encode("utf-8"))
        if total > MAX_TOTAL_BYTES:
            raise EditJobError("превышен общий лимит размера файлов")
        cleaned[p] = content
    if not cleaned["SKILL.md"].strip():
        raise EditJobError("пустой SKILL.md")
    from xskill.skill.frontmatter import parse_strict, FrontmatterError
    try:
        fm, _body = parse_strict(cleaned["SKILL.md"])
    except (FrontmatterError, ValueError, OSError) as err:
        raise EditJobError(f"SKILL.md frontmatter невалиден: {err}") from err
    if not isinstance(fm, dict) or str(fm.get("name") or "") != skill_name:
        raise EditJobError("SKILL.md name не совпадает со skill_name")
    if not str(fm.get("description") or "").strip():
        raise EditJobError("SKILL.md: пустой description")
    return cleaned


def complete_job(
    job_id: str,
    client_id: str,
    files: Any,
    message: str = "",
    *,
    skill_dir: Optional[Path] = None,
    db_path: Optional[Path] = None,
) -> dict:
    """Применить результат клиента (edit v2): валидация → запись → коммит →
    consume только обработанного батча (baby checkpoint → graduate при пустом
    buffer; main → staging; jam → ff-merge staging + main update)."""
    now = time.time()
    con = _connect(db_path)
    try:
        row = con.execute(
            "SELECT * FROM edit_jobs WHERE job_id=?", (job_id,)).fetchone()
        if row is None:
            raise EditJobError("job not found")
        if row["state"] != "leased" or row["lease_client_id"] != client_id:
            raise EditJobError("job не арендован этим клиентом")
        skill_name = row["skill_name"]
        branch = row["branch"]
        base_sha = row["base_sha"] or ""
        if skill_dir is None:
            raise EditJobError("skill_dir не задан")
        skill_path = Path(skill_dir) / skill_name
        if not skill_path.is_dir():
            raise EditJobError(f"skill не найден: {skill_name}")
        if base_sha and _skill_head_sha(skill_path) != base_sha:
            raise EditJobError("stale: base_sha скилла изменился")
        try:
            payload = json.loads(row["payload_json"] or "{}")
        except json.JSONDecodeError:
            payload = {}
        mode = str(payload.get("mode") or "edit")
        processed_ids = {
            str(c.get("atom_id")) for c in (payload.get("candidates") or [])
            if c.get("atom_id")
        }
        cleaned = _validate_result_files(skill_name, files)

        from xskill.skill import candidates as C
        from xskill.skill.git import (
            commit_baby_checkpoint,
            commit_baby_to_main_branch,
            commit_to_staging_branch,
            commit_update_main_branch,
            run_git,
        )

        if mode == "jam":
            if run_git(["rev-parse", "--verify", "staging"],
                       cwd=str(skill_path))[0] != 0:
                raise EditJobError("jam: staging уже отсутствует")
            # staging является потомком main (создан из main HEAD) →
            # fast-forward обновляет main и рабочий каталог до staging-контента
            code, _out, err = run_git(
                ["merge", "--ff-only", "staging"], cwd=str(skill_path))
            if code != 0:
                raise EditJobError(f"jam: merge staging failed: {err[:120]}")

        # запись файлов
        for rel, content in cleaned.items():
            dest = skill_path / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(content, encoding="utf-8")

        commit_message = str(message or "").strip() or \
            f"skill edit: {skill_name} (client job {job_id[:8]})"
        graduated = False
        remaining: Optional[int] = None
        if mode == "graduate":
            ok = commit_baby_to_main_branch(str(skill_path), commit_message)
            if not ok:
                raise EditJobError("git commit failed (graduate)")
            try:
                C.clear_candidates(skill_path)
            except Exception:
                logger.warning("edit_jobs: clear_candidates failed for %s",
                               skill_name, exc_info=True)
            graduated = True
            remaining = 0
        elif mode == "jam":
            ok = commit_update_main_branch(str(skill_path), commit_message)
            if not ok and _skill_head_sha(skill_path) == base_sha:
                raise EditJobError("git commit failed (jam main update)")
            from xskill.canary import discard_staging
            if not discard_staging(skill_path):
                raise EditJobError("jam: discard_staging failed")
            if processed_ids:
                C.remove_candidates(skill_path, processed_ids)
            else:
                C.clear_candidates(skill_path)
            remaining = len(
                C.load_candidates(skill_path).get("candidates") or [])
        elif branch == "baby":
            # прогрессивный батч: checkpoint на baby, затем graduate при пустом buffer
            sha = commit_baby_checkpoint(str(skill_path), commit_message)
            if sha is None:
                raise EditJobError("git commit failed (baby checkpoint)")
            if processed_ids:
                C.remove_candidates(skill_path, processed_ids)
            else:
                C.clear_candidates(skill_path)
            remaining = len(
                C.load_candidates(skill_path).get("candidates") or [])
            if remaining == 0:
                ok = commit_baby_to_main_branch(
                    str(skill_path), commit_message + " (graduate)")
                if not ok:
                    raise EditJobError("git commit failed (graduate)")
                graduated = True
        elif branch == "main":
            if run_git(["rev-parse", "--verify", "staging"],
                       cwd=str(skill_path))[0] == 0:
                raise EditJobError("staging уже существует")
            ok = commit_to_staging_branch(str(skill_path), commit_message)
            if not ok:
                raise EditJobError("git commit failed (main→staging)")
            if processed_ids:
                C.remove_candidates(skill_path, processed_ids)
            else:
                C.clear_candidates(skill_path)
            remaining = len(
                C.load_candidates(skill_path).get("candidates") or [])
        else:
            raise EditJobError(f"неподдерживаемая ветка: {branch!r}")

        result_sha = _skill_head_sha(skill_path)
        con.execute(
            "UPDATE edit_jobs SET state='completed', result_sha=?, updated_at=? "
            "WHERE job_id=?", (result_sha, time.time(), job_id))
        con.commit()
        logger.info(
            "edit_jobs: job %s completed: %s (mode=%s, branch=%s, "
            "graduated=%s, remaining_candidates=%s)",
            job_id[:8], skill_name, mode, branch, graduated, remaining)
        return {"job_id": job_id, "skill_name": skill_name, "ok": True,
                "branch": branch, "mode": mode, "result_sha": result_sha,
                "graduated": graduated, "remaining_candidates": remaining}
    finally:
        con.close()


def read_traj_lines(
    traj_id: str, offset_start: int, offset_end: int,
    *, traj_root: Optional[Path] = None,
) -> dict:
    """Прочитать строки траектории [offset_start, offset_end) (1-based)."""
    if not traj_root:
        raise EditJobError("traj_root не задан")
    root = Path(traj_root)
    matches = sorted(root.glob(f"clients/*/sessions/{traj_id}.md"))
    if not matches:
        raise EditJobError(f"trajectory not found: {traj_id}")
    try:
        lines = matches[0].read_text(encoding="utf-8").splitlines()
    except OSError as err:
        raise EditJobError(f"read failed: {err}") from err
    total = len(lines)
    start = max(1, int(offset_start or 1))
    end = min(total + 1, int(offset_end or (total + 1)))
    return {"traj_id": traj_id, "total_lines": total,
            "offset_start": start, "offset_end": end,
            "lines": lines[start - 1:end - 1]}