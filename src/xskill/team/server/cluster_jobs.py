"""cluster_jobs.py — TaskClusterAgent на клиентах (cluster-jobs v1).

Дизайн: docs/dev-plan/client-side-all-ai-design.md (этап 1).

Вместо серверного LLM-вызова TaskClusterAgent для «остаточных» атомов
(не покрытых клиентскими routing_proposals) watcher создаёт задачу
``cluster_jobs``: батч атомов + снапшот каталога навыков. Клиент выполняет
LLM-классификацию своим ключом и возвращает строгий JSON решений:

    {"decisions": [
        {"atom_id": "...", "action": "add_candidates",
         "skill_name": "existing-skill", "weightscore": 1..10, "note": ""},
        {"atom_id": "...", "action": "new_skill",
         "new_skill": {"name": "kebab-slug", "description": "2-3 фразы"},
         "weightscore": 1..10, "note": ""}
    ]}

Сервер валидирует недоверенный результат и применяет его транзакционно:
  - existing skill → ``candidates.add_atom_contributions`` (как add_tasks_to_skill);
  - new_skill → ``init_skill_repo_on_baby`` (stub SKILL.md) + кандидат
    (если slug уже существует — трактуем как add_candidates);
  - помечает атомы ``clustered=True`` (durable consumption marker).

Принцип «клиент предлагает — сервер применяет»: клиент не пишет в git и не
меняет состояние. Каждая задача — пул (owner-chain не нужен: батч может
содержать атомы разных клиентов); lease/heartbeat/reclaim как в edit_jobs.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger("xskill.team.cluster_jobs")

CLUSTER_JOB_DB_NAME = "cluster_jobs.db"

DEFAULT_BATCH_SIZE = 8
DEFAULT_LEASE_TTL = 900          # 15 мин: аренда cluster-job
DEFAULT_MAX_ATTEMPTS = 3         # N неудач → атомы помечаются dropped (clustered)
DEFAULT_MAX_ATOM_CHARS = 1600    # срез raw_segment атома в промпте
DEFAULT_CATALOG_MAX_CHARS = 25000
MAX_DECISIONS_PER_ATOM = 4
MAX_DECISIONS = 512
MAX_NOTE_LEN = 200
MAX_SKILL_DESC_LEN = 1000
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")

_APPLY_LOCK = threading.Lock()


class ClusterJobError(ValueError):
    """Ошибка операции/валидации cluster-job."""


def _cfg(config: Optional[dict]) -> dict:
    c = (config or {}).get("cluster_jobs") or {}
    return {
        "batch_size": int(c.get("batch_size", DEFAULT_BATCH_SIZE)),
        "lease_ttl": float(c.get("lease_ttl_seconds", DEFAULT_LEASE_TTL)),
        "max_attempts": int(c.get("max_attempts", DEFAULT_MAX_ATTEMPTS)),
        "max_atom_chars": int(c.get("max_atom_chars", DEFAULT_MAX_ATOM_CHARS)),
        "catalog_max_chars": int(c.get("catalog_max_chars", DEFAULT_CATALOG_MAX_CHARS)),
    }


def _db_path() -> Path:
    from xskill.config import XSKILL_HOME
    return Path(XSKILL_HOME) / CLUSTER_JOB_DB_NAME


def _connect(db_path: Optional[Path] = None) -> sqlite3.Connection:
    p = Path(db_path) if db_path else _db_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(p), timeout=10.0)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA busy_timeout=10000")
    con.execute("""
        CREATE TABLE IF NOT EXISTS cluster_jobs (
            job_id TEXT PRIMARY KEY,
            state TEXT NOT NULL DEFAULT 'pending',
            lease_client_id TEXT,
            lease_until REAL,
            attempts INTEGER NOT NULL DEFAULT 0,
            error TEXT,
            result_json TEXT,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            payload_json TEXT NOT NULL
        )
    """)
    con.execute(
        "CREATE INDEX IF NOT EXISTS idx_cluster_jobs_state "
        "ON cluster_jobs(state, created_at)")
    return con


def _slugify(name: str) -> str:
    return (str(name or "").strip().lower().replace("_", "-")
            .replace(" ", "-"))


def _existing_skill_slugs(skill_dir: Optional[Path]) -> set[str]:
    if not skill_dir:
        return set()
    root = Path(skill_dir)
    if not root.is_dir():
        return set()
    out = {
        d.name for d in root.iterdir()
        if d.is_dir() and not d.name.startswith(".") and (d / "SKILL.md").is_file()
    }
    return out


def _load_atoms(atom_ids: list[str], watch_dirs: Optional[list],
                max_chars: int) -> tuple[list[dict], dict[str, tuple[Any, Any]]]:
    """Загрузить AtomTask'ы из watch-dir сторов → items + refs (store, atom)."""
    from xskill.pipeline.atom import AtomTaskStore
    remaining = set(atom_ids)
    items: list[dict] = []
    refs: dict[str, tuple[Any, Any]] = {}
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
        for aid in list(remaining):
            try:
                a = store.load(aid)
            except Exception:
                continue
            remaining.discard(aid)
            refs[aid] = (store, a)
            items.append({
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
    return items, refs


def _build_payload(skill_dir: Path, atom_ids: list[str],
                   watch_dirs: Optional[list], cfg: dict) -> Optional[dict]:
    items, _refs = _load_atoms(atom_ids, watch_dirs, cfg["max_atom_chars"])
    if not items:
        return None
    try:
        from xskill.agents.task_cluster_agent import build_skill_catalog_block
        catalog = build_skill_catalog_block(
            Path(skill_dir), cfg["catalog_max_chars"])
    except Exception:
        logger.warning("cluster_jobs: build catalog failed", exc_info=True)
        catalog = "(catalog unavailable)"
    version = hashlib.sha1(catalog.encode("utf-8")).hexdigest()[:16]
    return {
        "atoms": items,
        "catalog": catalog,
        "catalog_version": version,
        "created_at": time.time(),
    }


def _reclaim_expired_leases(con: sqlite3.Connection, now: float) -> int:
    cur = con.execute(
        "UPDATE cluster_jobs SET state='pending', lease_client_id=NULL, "
        "lease_until=NULL, updated_at=? "
        "WHERE state='leased' AND lease_until IS NOT NULL AND lease_until < ?",
        (now, now))
    if cur.rowcount:
        con.commit()
        logger.info("cluster_jobs: возвращено в pending %d истёкших аренд",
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
            "UPDATE cluster_jobs SET state='pending', lease_client_id=NULL, "
            "lease_until=NULL, updated_at=? "
            "WHERE state='leased' AND lease_client_id=?",
            (now, client_id))
        con.commit()
        n = int(cur.rowcount or 0)
        if n:
            logger.info("cluster_jobs: client %s отпустил %d задач(и)",
                        client_id[:8], n)
        return n
    finally:
        con.close()


def _active_atom_ids(con: sqlite3.Connection) -> set[str]:
    """Атомы, уже покрытые pending/leased задачами (дедуп при рестарте watcher)."""
    out: set[str] = set()
    rows = con.execute(
        "SELECT payload_json FROM cluster_jobs "
        "WHERE state IN ('pending','leased')").fetchall()
    for r in rows:
        try:
            payload = json.loads(r["payload_json"] or "{}")
        except json.JSONDecodeError:
            continue
        for a in payload.get("atoms") or []:
            aid = str(a.get("atom_id") or "")
            if aid:
                out.add(aid)
    return out


def ensure_job_for_batch(
    atom_ids: list[str],
    *,
    skill_dir: Optional[Path] = None,
    watch_dirs: Optional[list] = None,
    config: Optional[dict] = None,
    db_path: Optional[Path] = None,
) -> str:
    """Создать cluster-job для атомов (или сообщить, что они уже в работе).

    Возвращает ``created`` / ``active`` / ``none``. Дубликаты атомов между
    активными задачами исключены на уровне БД-запроса.
    """
    if not atom_ids:
        return "none"
    if skill_dir is None:
        raise ClusterJobError("skill_dir не задан")
    cfg = _cfg(config)
    now = time.time()
    con = _connect(db_path)
    try:
        _reclaim_expired_leases(con, now)
        active = _active_atom_ids(con)
        uncovered = []
        seen: set[str] = set()
        for aid in atom_ids:
            a = str(aid or "")
            if not a or a in seen:
                continue
            seen.add(a)
            if a in active:
                continue
            uncovered.append(a)
        if not uncovered:
            return "active"
        payload = _build_payload(Path(skill_dir), uncovered, watch_dirs, cfg)
        if payload is None:
            return "none"
        job_id = uuid.uuid4().hex
        con.execute(
            "INSERT INTO cluster_jobs (job_id, state, attempts, created_at, "
            "updated_at, payload_json) VALUES (?,?,?,?,?,?)",
            (job_id, "pending", 0, now, now,
             json.dumps(payload, ensure_ascii=False)))
        con.commit()
        logger.info("cluster_jobs: создан job %s для %d атомов (catalog=%s)",
                    job_id[:8], len(payload["atoms"]),
                    payload.get("catalog_version"))
        return "created"
    finally:
        con.close()


def _job_out(row: sqlite3.Row) -> dict:
    try:
        payload = json.loads(row["payload_json"] or "{}")
    except json.JSONDecodeError:
        payload = {}
    out = dict(payload)
    out.update({
        "job_id": row["job_id"],
        "state": row["state"],
        "lease_until": row["lease_until"],
        "attempts": row["attempts"],
    })
    return out


def claim_next(
    client_id: str,
    *,
    config: Optional[dict] = None,
    db_path: Optional[Path] = None,
) -> Optional[dict]:
    """Атомарно выдать клиенту pending cluster-job."""
    cfg = _cfg(config)
    now = time.time()
    con = _connect(db_path)
    try:
        _reclaim_expired_leases(con, now)
        rows = con.execute(
            "SELECT * FROM cluster_jobs WHERE state='pending' "
            "ORDER BY created_at ASC").fetchall()
        for row in rows:
            lease_until = now + cfg["lease_ttl"]
            cur = con.execute(
                "UPDATE cluster_jobs SET state='leased', lease_client_id=?, "
                "lease_until=?, attempts=attempts+1, updated_at=? "
                "WHERE job_id=? AND state='pending'",
                (client_id, lease_until, now, row["job_id"]))
            con.commit()
            if cur.rowcount != 1:
                continue
            fresh = con.execute(
                "SELECT * FROM cluster_jobs WHERE job_id=?",
                (row["job_id"],)).fetchone()
            out = _job_out(fresh)
            out["lease_until"] = lease_until
            return out
        return None
    finally:
        con.close()


def get_job(job_id: str, db_path: Optional[Path] = None) -> Optional[dict]:
    con = _connect(db_path)
    try:
        row = con.execute(
            "SELECT * FROM cluster_jobs WHERE job_id=?", (job_id,)).fetchone()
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
            "UPDATE cluster_jobs SET lease_until=?, updated_at=? "
            "WHERE job_id=? AND state='leased' AND lease_client_id=?",
            (lease_until, now, job_id, client_id))
        con.commit()
        return lease_until if cur.rowcount == 1 else None
    finally:
        con.close()


def _job_atom_ids(con: sqlite3.Connection, job_id: str) -> list[str]:
    row = con.execute(
        "SELECT payload_json FROM cluster_jobs WHERE job_id=?",
        (job_id,)).fetchone()
    if row is None:
        return []
    try:
        payload = json.loads(row["payload_json"] or "{}")
    except json.JSONDecodeError:
        return []
    return [str(a.get("atom_id") or "") for a in payload.get("atoms") or []
            if a.get("atom_id")]


def _mark_atoms_clustered(atom_ids: list[str],
                          watch_dirs: Optional[list]) -> int:
    """Пометить атомы ``clustered=True`` (durable consumption marker)."""
    from xskill.pipeline.atom import AtomTaskStore
    remaining = set(atom_ids)
    marked = 0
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
        for aid in list(remaining):
            try:
                atom = store.load(aid)
            except Exception:
                continue
            if not atom.clustered:
                atom.clustered = True
                store.save(atom)
            remaining.discard(aid)
            marked += 1
    return marked


def fail_job(job_id: str, client_id: str, reason: str = "", *,
             watch_dirs: Optional[list] = None,
             config: Optional[dict] = None,
             db_path: Optional[Path] = None) -> bool:
    """Ошибка клиента: до max_attempts задача возвращается в пул; после —
    терминальный failed, а её атомы помечаются clustered (чтобы не зациклиться)."""
    cfg = _cfg(config)
    now = time.time()
    con = _connect(db_path)
    try:
        row = con.execute(
            "SELECT * FROM cluster_jobs WHERE job_id=?", (job_id,)).fetchone()
        if row is None:
            return False
        if row["state"] != "leased" or row["lease_client_id"] != client_id:
            return False
        text = str(reason or "")[:500]
        if int(row["attempts"] or 0) >= cfg["max_attempts"]:
            atom_ids = _job_atom_ids(con, job_id)
            con.execute(
                "UPDATE cluster_jobs SET state='failed', error=?, updated_at=? "
                "WHERE job_id=?", (text, now, job_id))
            con.commit()
            if atom_ids:
                marked = _mark_atoms_clustered(atom_ids, watch_dirs)
                logger.warning(
                    "cluster_jobs: job %s failed после %d попыток — "
                    "атомы dropped (clustered), помечено %d/%d: %s",
                    job_id[:8], row["attempts"], marked, len(atom_ids), text)
            return True
        con.execute(
            "UPDATE cluster_jobs SET state='pending', lease_client_id=NULL, "
            "lease_until=NULL, error=?, updated_at=? WHERE job_id=?",
            (text, now, job_id))
        con.commit()
        logger.info("cluster_jobs: job %s failed (%s) → возвращён в пул "
                    "(attempts=%d/%d)", job_id[:8], text,
                    row["attempts"], cfg["max_attempts"])
        return True
    finally:
        con.close()


def _validate_decisions(decisions: Any, batch_atom_ids: list[str],
                        existing_slugs: set[str]) -> list[dict]:
    """Строгая валидация недоверенного результата клиента."""
    if not isinstance(decisions, list) or not decisions:
        raise ClusterJobError("decisions пуст")
    if len(decisions) > MAX_DECISIONS:
        raise ClusterJobError(f"слишком много decisions (> {MAX_DECISIONS})")
    allowed_atoms = set(batch_atom_ids)
    per_atom: dict[str, int] = {}
    covered: set[str] = set()
    cleaned: list[dict] = []
    for i, d in enumerate(decisions):
        if not isinstance(d, dict):
            raise ClusterJobError(f"decision[{i}] не объект")
        atom_id = d.get("atom_id")
        if not isinstance(atom_id, str) or atom_id not in allowed_atoms:
            raise ClusterJobError(
                f"decision[{i}]: atom_id {atom_id!r} не из текущей задачи")
        action = str(d.get("action") or "add_candidates").strip()
        ws = d.get("weightscore")
        if isinstance(ws, bool) or not isinstance(ws, int) or not (1 <= ws <= 10):
            raise ClusterJobError(
                f"decision[{i}]: weightscore вне 1..10: {ws!r}")
        note = d.get("note") or ""
        if not isinstance(note, str):
            raise ClusterJobError(f"decision[{i}]: note должен быть строкой")
        note = note[:MAX_NOTE_LEN]
        per_atom[atom_id] = per_atom.get(atom_id, 0) + 1
        if per_atom[atom_id] > MAX_DECISIONS_PER_ATOM:
            raise ClusterJobError(
                f"atom {atom_id}: больше {MAX_DECISIONS_PER_ATOM} решений")
        if action == "add_candidates":
            name = _slugify(d.get("skill_name") or "")
            if not name:
                raise ClusterJobError(f"decision[{i}]: пустой skill_name")
            if name not in existing_slugs:
                raise ClusterJobError(
                    f"decision[{i}]: навык {name!r} не существует "
                    f"(для нового используйте action=new_skill)")
            cleaned.append({
                "atom_id": atom_id, "action": "add_candidates",
                "skill_name": name, "weightscore": ws, "note": note,
            })
            covered.add(atom_id)
        elif action == "new_skill":
            spec = d.get("new_skill")
            if not isinstance(spec, dict):
                raise ClusterJobError(f"decision[{i}]: new_skill должен быть объектом")
            name = _slugify(spec.get("name") or "")
            desc = str(spec.get("description") or "").strip()
            if not name or not SLUG_RE.match(name):
                raise ClusterJobError(
                    f"decision[{i}]: некорректное имя нового навыка "
                    f"{spec.get('name')!r} (kebab-case)")
            if not desc:
                raise ClusterJobError(
                    f"decision[{i}]: пустое описание нового навыка")
            if len(desc) > MAX_SKILL_DESC_LEN:
                raise ClusterJobError(
                    f"decision[{i}]: слишком длинное описание навыка")
            cleaned.append({
                "atom_id": atom_id, "action": "new_skill",
                "new_skill": {"name": name, "description": desc},
                "weightscore": ws, "note": note,
            })
            covered.add(atom_id)
        else:
            raise ClusterJobError(
                f"decision[{i}]: неизвестный action {action!r}")
    missing = sorted(allowed_atoms - covered)
    if missing:
        raise ClusterJobError(
            f"не обработаны атомы ({len(missing)}): {missing[:8]}")
    return cleaned


def complete_job(
    job_id: str,
    client_id: str,
    decisions: Any,
    *,
    skill_dir: Optional[Path] = None,
    watch_dirs: Optional[list] = None,
    config: Optional[dict] = None,
    db_path: Optional[Path] = None,
) -> dict:
    """Применить результат клиента: валидация → кандидаты/новые навыки →
    маркеры clustered."""
    now = time.time()
    con = _connect(db_path)
    try:
        row = con.execute(
            "SELECT * FROM cluster_jobs WHERE job_id=?", (job_id,)).fetchone()
        if row is None:
            raise ClusterJobError("job not found")
        if row["state"] == "completed" and row["lease_client_id"] == client_id:
            return {"job_id": job_id, "ok": True, "already": True}
        if row["state"] != "leased" or row["lease_client_id"] != client_id:
            raise ClusterJobError("job не арендован этим клиентом")
        if skill_dir is None:
            raise ClusterJobError("skill_dir не задан")
        skill_dir = Path(skill_dir)
        batch_atom_ids = _job_atom_ids(con, job_id)
        existing = _existing_skill_slugs(skill_dir)
        cleaned = _validate_decisions(decisions, batch_atom_ids, existing)

        from xskill.skill import candidates as C
        from xskill.skill.git import init_skill_repo_on_baby

        def _apply():
            created_skills: list[str] = []
            updated_skills: set[str] = set()
            # группируем вклады по целевому slug
            contribs: dict[str, list[tuple[str, int, str]]] = {}
            new_descs: dict[str, str] = {}
            for d in cleaned:
                if d["action"] == "add_candidates":
                    slug = d["skill_name"]
                else:
                    slug = d["new_skill"]["name"]
                    new_descs.setdefault(slug, d["new_skill"]["description"])
                contribs.setdefault(slug, []).append(
                    (d["atom_id"], d["weightscore"], d["note"]))
            applied_atoms: set[str] = set()
            for slug, items in contribs.items():
                target = skill_dir / slug
                if not target.is_dir():
                    if slug in new_descs:
                        init_skill_repo_on_baby(
                            str(target), name=slug,
                            description=new_descs[slug])
                        created_skills.append(slug)
                    else:
                        raise ClusterJobError(
                            f"навык исчез во время применения: {slug}")
                new_flags, _total = C.add_atom_contributions(target, items)
                updated_skills.add(slug)
                for (aid, ws, _note), was_new in zip(items, new_flags):
                    applied_atoms.add(aid)
                    try:
                        from xskill.pipeline.registry import record_atom_adoption
                        record_atom_adoption(
                            atom_id=aid, skill=slug,
                            weightscore=ws, was_new=bool(was_new))
                    except Exception:
                        logger.debug("cluster_jobs: adoption telemetry skipped",
                                     exc_info=True)
            return created_skills, sorted(updated_skills), applied_atoms

        with _APPLY_LOCK:
            created_skills, updated_skills, applied_atoms = _apply()

        marked = _mark_atoms_clustered(batch_atom_ids, watch_dirs)
        summary = {
            "job_id": job_id, "ok": True,
            "atoms": len(batch_atom_ids),
            "atoms_marked": marked,
            "skills_created": created_skills,
            "skills_updated": updated_skills,
            "decisions": len(cleaned),
        }
        con.execute(
            "UPDATE cluster_jobs SET state='completed', result_json=?, "
            "error=NULL, updated_at=? WHERE job_id=?",
            (json.dumps(summary, ensure_ascii=False), time.time(), job_id))
        con.commit()
        logger.info(
            "cluster_jobs: job %s completed: атомов=%d, навыков=%d "
            "(создано: %s), clustered=%d",
            job_id[:8], len(batch_atom_ids), len(updated_skills),
            created_skills or "-", marked)
        return summary
    finally:
        con.close()


def list_jobs(*, limit: int = 50, db_path: Optional[Path] = None) -> list[dict]:
    """Последние cluster-jobs (для дашборда/наблюдаемости)."""
    con = _connect(db_path)
    try:
        rows = con.execute(
            "SELECT job_id, state, lease_client_id, lease_until, attempts, "
            "error, created_at, updated_at, payload_json, result_json "
            "FROM cluster_jobs ORDER BY updated_at DESC LIMIT ?",
            (int(limit),)).fetchall()
        out = []
        for r in rows:
            try:
                payload = json.loads(r["payload_json"] or "{}")
            except json.JSONDecodeError:
                payload = {}
            atoms = payload.get("atoms") or []
            out.append({
                "job_id": r["job_id"],
                "state": r["state"],
                "client_id": r["lease_client_id"],
                "lease_until": r["lease_until"],
                "attempts": r["attempts"],
                "error": r["error"],
                "created_at": r["created_at"],
                "updated_at": r["updated_at"],
                "atoms_count": len(atoms),
                "atom_ids": [str(a.get("atom_id") or "") for a in atoms][:8],
                "trajs": sorted({
                    str(a.get("traj_id") or "") for a in atoms
                } - {""})[:4],
            })
        return out
    finally:
        con.close()
