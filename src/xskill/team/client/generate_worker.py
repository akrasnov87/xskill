"""generate_worker.py — клиентский исполнитель generate-jobs (этап 4 all-ai).

GenerateAgent выполняется на клиенте своим LLM-ключом в изолированном
temp-каталоге:
  - снапшот навыков приходит в payload job (SKILL.md + references/scripts);
  - skill/wiki инструменты работают локально в temp-каталоге;
  - traj_search / atom_search / traj_cards / read_traj — REST-прокси к серверу
    (траектории и embeddings остаются на сервере);
  - результат (файлы закоммиченных навыков + лог) возвращается на сервер,
    сервер валидирует, коммитит в main и пиннит навыки.
"""
from __future__ import annotations

import contextvars
import json
import logging
import tempfile
import threading
from pathlib import Path
from typing import Any, Callable, Optional

from xskill.team.client.active_window import (
    ActiveWindowGate, describe_window, load_active_window,
)
from xskill.team.client.worker_stats import WorkerStats

logger = logging.getLogger("xskill.team.client.generate_worker")

DEFAULT_POLL_INTERVAL = 10.0
DEFAULT_REQUEST_TIMEOUT = 600.0

_PROXY_CTX: contextvars.ContextVar[Optional[dict]] = contextvars.ContextVar(
    "xskill_generate_proxy", default=None)


def load_generate_config(xskill_home: Path) -> Optional[dict]:
    """Читает ``<xskill_home>/client.yaml`` → секция ``generate`` (или None).

    ``llm`` и ``rate_limit`` наследуются из ``split``.
    """
    p = Path(xskill_home) / "client.yaml"
    if not p.is_file():
        return None
    try:
        import yaml
        cfg = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except Exception:
        logger.warning("generate-worker: не удалось прочитать %s", p, exc_info=True)
        return None
    gen = cfg.get("generate") or {}
    if not gen.get("enabled", False):
        return None
    split = cfg.get("split") or {}
    llm = gen.get("llm") or split.get("llm") or {}
    if not (llm.get("base_url") and llm.get("model") and llm.get("api_key")):
        logger.warning("generate-worker: generate.enabled=true, но llm-секция "
                       "неполная (и split.llm отсутствует) — воркер выключен")
        return None
    out = dict(gen)
    out["llm"] = llm
    out["rate_limit"] = gen.get("rate_limit") or split.get("rate_limit")
    return out


def _api_get(path: str, params: dict) -> dict:
    ctx = _PROXY_CTX.get()
    if not ctx:
        return {"_error": "generate proxy context is not bound"}
    http = ctx["http"]
    headers = ctx["headers"]
    try:
        resp = http.get(path, params=params, headers=headers)
    except Exception as err:  # noqa: BLE001
        return {"_error": f"network error: {type(err).__name__}: {err}"}
    if resp.status_code != 200:
        return {"_error": f"HTTP {resp.status_code}: {resp.text[:200]}"}
    try:
        return resp.json()
    except ValueError:
        return {"_error": "invalid JSON response"}


try:
    from agno.tools import tool
except Exception:  # pragma: no cover
    def tool(*_a, **_kw):
        def deco(fn):
            return fn
        return deco


@tool(name="traj_search")
def gen_traj_search(query: str = "", offset: int = 1, limit: int = 30,
                    context: int = 0) -> str:
    """全文/关键词搜索团队轨迹（server REST）。query 为空时翻目录。

    Args:
        query: 关键词/报错片段/命令名。
        offset: 页码（1-based）。
        limit: 返回条数（<=30）。
        context: 命中上下文行数（保留参数）。
    """
    params = {
        "query": str(query or ""),
        "limit": max(1, min(int(limit or 30), 30)),
        "page": max(1, int(offset or 1)),
    }
    data = _api_get("/api/v1/team/trajectories/search", params)
    if "_error" in data:
        return f"error: traj_search: {data['_error']}"
    rows = data.get("results") or []
    meta = data.get("meta") or {}
    if not rows:
        return f"query={query!r} 没有命中。换一组更常见的词。"
    lines = [
        f"query={query!r} 命中 {meta.get('total', len(rows))} 条，"
        f"показано {len(rows)} 条（page={meta.get('page', params['page'])}）。"
    ]
    for h in rows:
        tid = h.get("traj_id") or "-"
        snip = str(h.get("snippet") or "").replace("\n", " ")[:140]
        count = int(h.get("hit_count") or 0)
        extra = f"（共命中 {count} 处）" if count > 1 else ""
        lines.append(f"- {tid}  line={h.get('line')}  {snip}{extra}")
        for c in (h.get("context") or [])[:5]:
            txt = str(c.get("text") or c.get("snippet") or "").replace("\n", " ")[:140]
            lines.append(f"    {c.get('line')}| {txt}")
    return "\n".join(lines)


@tool(name="atom_search")
def gen_atom_search(query: str, top_k: int = 5) -> str:
    """语义检索团队轨迹原子（server REST, embedding 在 сервере）。

    Args:
        query: 整句自然语言描述。
        top_k: 返回数量（<=20）。
    """
    params = {"query": str(query or ""), "limit": max(1, min(int(top_k or 5), 20))}
    data = _api_get("/api/v1/team/atoms/search", params)
    if "_error" in data:
        return f"error: atom_search: {data['_error']}"
    rows = data.get("results") or []
    if not rows:
        return f"query={query!r}: атомы не найдены"
    out = [f"query={query!r}: {len(rows)} атом(ов):"]
    for r in rows:
        if not isinstance(r, dict):
            out.append(f"- {r}")
            continue
        out.append(
            f"- atom_id={r.get('atom_id')} traj_id={r.get('traj_id')} "
            f"lines=[{r.get('offset_start')}..{r.get('offset_end')}) "
            f"intent={r.get('intent', '')} summary={str(r.get('summary') or '')[:240]}"
        )
    return "\n".join(out)


@tool(name="traj_cards")
def gen_traj_cards(traj_ids: list[str]) -> str:
    """查看轨迹概要卡片（一次最多 8 条）。卡片不算精读。

    Args:
        traj_ids: 轨迹 id 列表。
    """
    ids = [str(x).strip() for x in (traj_ids or []) if str(x).strip()]
    if isinstance(traj_ids, str):
        ids = [x for x in traj_ids.replace(",", " ").split() if x]
    ids = ids[:8]
    if not ids:
        return "error: traj_ids пуст"
    data = _api_get("/api/v1/team/trajectories/search",
                    {"query": "", "cards": "1", "ids": ",".join(ids)})
    if "_error" in data:
        return f"error: traj_cards: {data['_error']}"
    return str(data.get("text") or "(нет данных)")


@tool(name="read_traj")
def gen_read_traj(traj_id: str, offset: int = 1, limit: int = 120) -> str:
    """精读轨迹原文（按行号），提交前必须精读至少 8 条不同轨迹。

    Args:
        traj_id: 轨迹 id。
        offset: 1-based 起始行号。
        limit: 读取行数（<=400）。
    """
    from xskill.agents.agent_tools import (
        _note_generate_traj_read, generate_read_traj_ids,
    )
    wanted = str(traj_id or "").strip()
    if not wanted:
        return "error: traj_id пуст"
    start = max(1, int(offset or 1))
    take = max(1, min(int(limit or 120), 400))
    data = _api_get("/api/v1/team/trajectories/read",
                    {"traj_id": wanted, "offset_start": start,
                     "offset_end": start + take})
    if "_error" in data:
        return f"error: read_traj: {data['_error']}"
    res = data.get("result") or {}
    text = str(res.get("text") or "")
    lines = text.splitlines()
    first = int(res.get("offset_start") or start)
    numbered = "\n".join(f"{first + i}| {line}" for i, line in enumerate(lines))
    total = int(res.get("total_lines") or res.get("file_lines") or len(lines))
    try:
        _note_generate_traj_read(Path(f"/virtual/{wanted}.md"))
    except Exception:
        logger.debug("note_generate_traj_read failed", exc_info=True)
    read_count = len(generate_read_traj_ids())
    end = first + max(0, len(lines) - 1)
    footer = f"\n\nПрочитано разных траекторий: {read_count}."
    if end < total:
        footer += f" Осталось {total - end} строк, продолжай offset={end + 1}."
    header = f"{wanted}  строки {first}..{end} / всего {total}\n"
    return header + numbered + footer


class GenerateWorker:
    """Фоновый воркер: claim generate-job → GenerateAgent локально → complete/fail."""

    def __init__(
        self,
        xskill_home: Path,
        gen_cfg: dict,
        *,
        http: Any,
        headers_fn: Callable[[], dict],
    ):
        self.home = Path(xskill_home)
        self.cfg = gen_cfg
        self.http = http
        self._headers = headers_fn
        self.poll_interval = float(gen_cfg.get("poll_interval", DEFAULT_POLL_INTERVAL))
        self.workers = max(1, int(gen_cfg.get("workers") or 1))
        self._llm = None
        self._llm_lock = threading.Lock()
        self._release_lock = threading.Lock()
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._released = False
        # Счётчики для статус-хартбита на дашборд «Конвейер» (см. WorkerStats).
        self._stats = WorkerStats()
        self._window = load_active_window(self.home)
        self._window_gate = ActiveWindowGate(self._window, "generate-worker")

    # ── lifecycle ────────────────────────────────────────────────

    def start(self) -> None:
        if any(t.is_alive() for t in self._threads):
            return
        self._threads = [
            threading.Thread(target=self._loop,
                             name=f"xskill-client-generate-{i}", daemon=True)
            for i in range(self.workers)
        ]
        for t in self._threads:
            t.start()
        logger.info("generate-worker: запущен (model=%s, poll=%.0fs, workers=%d, окно: %s)",
                    (self.cfg.get("llm") or {}).get("model"),
                    self.poll_interval, self.workers,
                    describe_window(self._window))

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        for t in self._threads:
            t.join(timeout=timeout)
        self._threads = []

    # ── статус для дашборда «Конвейер» ───────────────────────────

    def status_snapshot(self) -> dict:
        """Снапшот занятости generate-воркеров для статус-хартбита.

        Только счётчики и id выполняемых задач — без instruction/контента.
        """
        snap = {
            "enabled": True,
            "workers": self.workers,
            "window_active": bool(self._window_gate.active()),
            "running": self._stats.running(),
        }
        snap.update(self._stats.counts())
        return snap

    def _loop(self) -> None:
        while not self._stop.is_set():
            self._release_once()
            try:
                self.tick()
            except Exception:
                logger.warning("generate-worker: ошибка тика", exc_info=True)
            self._stop.wait(self.poll_interval)

    def _release_once(self) -> None:
        if self._released:
            return
        with self._release_lock:
            if self._released:
                return
            try:
                resp = self.http.post("/api/v1/team/generate-jobs/release",
                                      headers=self._headers())
                if getattr(resp, "status_code", 200) == 200:
                    self._released = True
            except Exception:
                logger.debug("generate-worker: release не прошёл", exc_info=True)

    def _llm_cfg(self) -> dict:
        llm = dict(self.cfg.get("llm") or {})
        rl = self.cfg.get("rate_limit")
        if rl:
            llm["rate_limit"] = {**(llm.get("rate_limit") or {}), **rl}
        llm.setdefault(
            "request_timeout",
            float(self.cfg.get("request_timeout", DEFAULT_REQUEST_TIMEOUT)))
        return llm

    # ── tick ─────────────────────────────────────────────────────

    def tick(self) -> bool:
        if not self._window_gate.active():
            return False
        job = self._claim()
        if not job:
            return False
        job_id = str(job.get("job_id") or "")
        logger.info("generate-worker: получена задача %s (%s)",
                    job_id[:8], job.get("instruction", "")[:80])
        # Метка задачи намеренно пустая: instruction — контент, в хартбит не шлём.
        self._stats.start(job_id)
        hb_stop = threading.Event()
        hb = threading.Thread(target=self._heartbeat_loop,
                              args=(job_id, hb_stop),
                              name="xskill-gen-hb", daemon=True)
        hb.start()
        try:
            result = self._run_job(job)
            ok = self._complete(job_id, result)
            self._stats.finish(job_id, ok=bool(ok))
            if ok:
                logger.info("generate-worker: задача %s завершена: %s",
                            job_id[:8], list((result or {}).get("skills") or {}))
            else:
                logger.warning("generate-worker: complete отклонён (%s)", job_id[:8])
            return ok
        except Exception as err:
            logger.warning("generate-worker: задача %s не удалась: %s",
                           job_id[:8], err)
            self._stats.finish(job_id, ok=False)
            try:
                self._fail(job_id, f"{type(err).__name__}: {err}")
            except Exception:
                logger.debug("generate-worker: fail-запрос не прошёл", exc_info=True)
            return False
        finally:
            hb_stop.set()

    def _heartbeat_loop(self, job_id: str, stop: threading.Event) -> None:
        while not stop.wait(60.0):
            try:
                self.http.post(
                    f"/api/v1/team/generate-jobs/{job_id}/heartbeat",
                    headers=self._headers())
            except Exception:
                logger.debug("generate-worker: heartbeat не прошёл", exc_info=True)

    def _claim(self) -> Optional[dict]:
        try:
            resp = self.http.post("/api/v1/team/generate-jobs/claim",
                                  headers=self._headers())
        except Exception:
            logger.debug("generate-worker: claim network error", exc_info=True)
            return None
        if resp.status_code != 200:
            logger.debug("generate-worker: claim HTTP %s", resp.status_code)
            return None
        try:
            return (resp.json() or {}).get("job")
        except ValueError:
            return None

    def _complete(self, job_id: str, result: dict) -> bool:
        try:
            resp = self.http.post(
                f"/api/v1/team/generate-jobs/{job_id}/complete",
                headers=self._headers(),
                json={"skills": result.get("skills") or {},
                      "log": result.get("log") or ""})
        except Exception:
            logger.warning("generate-worker: complete network error", exc_info=True)
            return False
        if resp.status_code != 200:
            logger.warning("generate-worker: complete HTTP %s: %s",
                           resp.status_code, resp.text[:200])
            return False
        return True

    def _fail(self, job_id: str, reason: str) -> None:
        self.http.post(f"/api/v1/team/generate-jobs/{job_id}/fail",
                       headers=self._headers(),
                       json={"reason": reason[:500]})

    # ── execution ────────────────────────────────────────────────

    def _run_job(self, job: dict) -> dict:
        from xskill.agents import agent_tools, llm_wiki
        from xskill.agents.agno_factory import make_default_factory
        from xskill.agents.generate_agent import GenerateAgent
        from xskill.agents.llm_wiki import seed_generate_wiki
        from xskill.usage import use_step

        job_id = str(job.get("job_id") or "")
        user_id = str(job.get("user_id") or "unknown")
        instruction = str(job.get("instruction") or "")
        preferred_names = list(job.get("preferred_names") or [])
        llm_cfg = self._llm_cfg()
        factory = make_default_factory({"llm": llm_cfg})

        tools = [
            gen_traj_search, gen_atom_search, gen_traj_cards, gen_read_traj,
            llm_wiki.wiki_status, llm_wiki.wiki_read, llm_wiki.wiki_write,
            llm_wiki.wiki_edit, llm_wiki.wiki_search, llm_wiki.wiki_log,
            agent_tools.list_files, agent_tools.grep_files, agent_tools.read_file,
            agent_tools.skill_read, agent_tools.write_file, agent_tools.edit_file,
            agent_tools.new_skill_folder, agent_tools.commit_generate_main,
        ]

        with tempfile.TemporaryDirectory(prefix="xskill-generate-") as td:
            root = Path(td)
            skill_dir = root / "skills"
            skill_dir.mkdir(parents=True, exist_ok=True)
            for name, files in (job.get("skills") or {}).items():
                if not isinstance(name, str) or not name or "/" in name or ".." in name:
                    continue
                for rel, content in (files or {}).items():
                    if not isinstance(rel, str) or not isinstance(content, str):
                        continue
                    parts = Path(rel).parts
                    if any(p == ".." for p in parts) or Path(rel).is_absolute():
                        continue
                    dest = skill_dir / name / rel
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_text(content, encoding="utf-8")
            logs_dir = root / "logs"
            wiki_root = seed_generate_wiki(root / "wiki")
            spill = root / "spill"
            spill.mkdir(parents=True, exist_ok=True)

            ctx = agent_tools.create_agent_tool_context(
                skill_dir=skill_dir, data_dir=skill_dir,
                config={"llm": llm_cfg},
                atom_skill_dir=skill_dir, spill_root=spill,
                extra_read_roots=(skill_dir,),
                generate_user_id=user_id, wiki_root=wiki_root,
                embed_client=None,
            )
            agent_tools.reset_generate_session()
            token = agent_tools.bind_agent_tool_context(ctx)
            proxy_token = _PROXY_CTX.set(
                {"http": self.http, "headers": self._headers()})
            try:
                agent = GenerateAgent(
                    skill_dir=skill_dir,
                    agno_agent_factory=factory,
                    llm_cfg=llm_cfg,
                    logs_dir=logs_dir,
                    extra_read_roots=(skill_dir,),
                    tools_override=tuple(tools),
                )
                with use_step("generate_client"):
                    agent.run(
                        instruction=instruction,
                        user_id=user_id,
                        job_id=job_id,
                        preferred_names=preferred_names,
                    )
                names = agent_tools.generate_committed_skills()
            finally:
                _PROXY_CTX.reset(proxy_token)
                agent_tools.reset_agent_tool_context(token)

            if not names:
                raise RuntimeError(
                    "generate завершён, но commit_generate_main не закоммитил ни одного навыка")
            skills_payload: dict[str, dict] = {}
            for name in names:
                d = skill_dir / name
                if not d.is_dir():
                    continue
                files_out: dict[str, str] = {}
                for f in sorted(d.rglob("*")):
                    if not f.is_file():
                        continue
                    rel = f.relative_to(d).as_posix()
                    if rel.startswith(".git/") or any(
                            p.startswith(".") for p in Path(rel).parts):
                        continue
                    if not (rel == "SKILL.md" or rel.startswith(
                            ("references/", "scripts/"))):
                        continue
                    try:
                        text = f.read_text(encoding="utf-8")
                    except (OSError, UnicodeDecodeError):
                        continue
                    if len(text.encode("utf-8")) > 65536:
                        continue
                    files_out[rel] = text
                skills_payload[name] = {
                    "files": files_out,
                    "message": f"generate: {instruction[:160]}",
                }
            log_text = ""
            trace = (logs_dir / "agents" / "generate_agents"
                     / user_id / f"{job_id}.log")
            if trace.is_file():
                try:
                    log_text = trace.read_text(encoding="utf-8", errors="replace")[-120000:]
                except OSError:
                    log_text = ""
            return {"skills": skills_payload, "log": log_text}
