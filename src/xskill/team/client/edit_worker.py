"""edit_worker.py — клиентский исполнитель edit-jobs (client-side SkillEditAgent v1).

Дизайн: docs/dev-plan/client-side-edit-jobs-design.md

Клиент опрашивает ``POST /api/v1/team/edit-jobs/claim`` (если в
``~/.xskill/client.yaml`` включена секция ``edit``), получает задачу:
текущий ``SKILL.md`` + вспомогательные файлы + кандидаты-атомы. Своим LLM
просит написать обновлённый ``SKILL.md`` (и опционально новые файлы) и
возвращает результат через ``POST .../complete``. Сервер валидирует и коммитит
(baby→main или main→staging/canary) — клиент не пишет в git и не решает
судьбу навыка.

Graceful degradation: нет ``edit.enabled`` / llm → воркер не создаётся;
ошибка LLM → ``POST .../fail`` (сервер вернёт задачу в пул / серверный SEA).
"""
from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

from xskill.team.client.active_window import (
    ActiveWindowGate, describe_window, load_active_window,
)
from xskill.team.client.worker_stats import WorkerStats

logger = logging.getLogger("xskill.team.client.edit_worker")

DEFAULT_POLL_INTERVAL = 10.0
DEFAULT_MAX_ATOMS = 12
DEFAULT_ATOM_CHARS = 1000
DEFAULT_MAX_AUX_CHARS = 20000

EDIT_SYSTEM_PROMPT = (
    "Ты — редактор навыков (SKILL.md) для coding-агентов. "
    "Отвечай строго валидным JSON, без пояснений и без обрамления ```."
)

EDIT_PROMPT = """Обнови навык `{skill_name}` (ветка `{branch}`) на основе накопленных
кандидатов — фрагментов реальных рабочих сессий агента.

## Текущий SKILL.md
```
{skill_md}
```

## Вспомогательные файлы навыка
{aux_files}

## Кандидаты (атомы из реальных сессий; weightscore — сила вклада 1..10)
{atoms}

## Задача
Верни обновлённый навык:
1. Полный текст `SKILL.md` (с YAML-frontmatter: `name` = `{skill_name}`,
   `description` непустой, `metadata` сохрани как было; при необходимости
   уточни description и metadata).
2. При необходимости — новые/изменённые вспомогательные файлы (только пути
   `references/...` или `scripts/...`) — если без них навык неполный.
3. `message` — короткое описание изменения (одна строка, для commit message).

Правила:
- Если текущий SKILL.md — заглушка (placeholder), напиши полноценный навык:
  конкретные шаги, команды, проверки, подводные камни из кандидатов.
- Опирайся на кандидатов: не выдумывай шаги, противоречащие их содержимому.
- Сохраняй язык и стиль текущего SKILL.md (русский, если он на русском).
- Если кандидаты не добавляют ничего существенного — верни SKILL.md без
  смысловых изменений (но с непустым description).

Ответ — строго JSON:
{{"files": {{"SKILL.md": "<новый текст>", "references/...": "<опционально>"}},
  "message": "<краткое описание>"}}
"""


def load_edit_config(xskill_home: Path) -> Optional[dict]:
    """Читает ``<xskill_home>/client.yaml`` → секция ``edit`` (или None).

    ``llm`` в секции ``edit`` опционален — при отсутствии берётся из
    ``split.llm`` (тот же ключ/модель). Включается только явным ``enabled: true``.
    """
    p = Path(xskill_home) / "client.yaml"
    if not p.is_file():
        return None
    try:
        import yaml
        cfg = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except Exception:
        logger.warning("edit-worker: не удалось прочитать %s", p, exc_info=True)
        return None
    edit = cfg.get("edit") or {}
    if not edit.get("enabled", False):
        return None
    llm = edit.get("llm") or (cfg.get("split") or {}).get("llm") or {}
    if not (llm.get("base_url") and llm.get("model") and llm.get("api_key")):
        logger.warning("edit-worker: edit.enabled=true, но llm-секция неполная "
                       "(и split.llm отсутствует) — воркер выключен")
        return None
    out = dict(edit)
    out["llm"] = llm
    return out


def _escape_control_chars_in_strings(text: str) -> str:
    """Экранировать «сырые» управляющие символы внутри JSON-строк.

    Reasoning-модели (qwen4) иногда кладут в значение строки настоящий
    перевод строки/табуляцию вместо ``\\n`` / ``\\t`` — строгий
    ``json.loads`` на этом падает. Вне строк не трогаем.
    """
    out: list[str] = []
    in_str = False
    escaped = False
    for ch in text:
        if in_str:
            if escaped:
                out.append(ch)
                escaped = False
            elif ch == "\\":
                out.append(ch)
                escaped = True
            elif ch == '"':
                out.append(ch)
                in_str = False
            elif ch == "\n":
                out.append("\\n")
            elif ch == "\r":
                out.append("\\r")
            elif ch == "\t":
                out.append("\\t")
            elif ord(ch) < 0x20:
                out.append("\\u%04x" % ord(ch))
            else:
                out.append(ch)
        else:
            out.append(ch)
            if ch == '"':
                in_str = True
    return "".join(out)


def _parse_json_object(raw: str) -> dict:
    if not raw:
        return {}
    t = raw.strip()
    if t.startswith("```"):
        body = t.split("\n", 1)[1] if "\n" in t else t.lstrip("`")
        if body.rstrip().endswith("```"):
            body = body.rstrip()[:-3]
        t = body.strip()
    start = t.find("{")
    end = t.rfind("}")
    if start < 0 or end <= start:
        return {}
    candidate = t[start:end + 1]
    for attempt in (candidate, _escape_control_chars_in_strings(candidate)):
        try:
            data = json.loads(attempt)
            if isinstance(data, dict):
                return data
        except json.JSONDecodeError:
            continue
    return {}


class EditWorker:
    """Фоновый воркер: claim → LLM-редактирование → complete/fail."""

    def __init__(
        self,
        xskill_home: Path,
        edit_cfg: dict,
        *,
        http: Any,
        headers_fn: Callable[[], dict],
    ):
        self.home = Path(xskill_home)
        self.cfg = edit_cfg
        self.http = http
        self._headers = headers_fn
        self.poll_interval = float(edit_cfg.get("poll_interval", DEFAULT_POLL_INTERVAL))
        self.max_atoms = int(edit_cfg.get("max_atoms") or DEFAULT_MAX_ATOMS)
        self.atom_chars = int(edit_cfg.get("atom_chars") or DEFAULT_ATOM_CHARS)
        # Число параллельных edit-исполнителей (каждый: claim → LLM → complete).
        # Ограничение одновременных LLM-запросов всё равно задаёт rate_limit.
        self.workers = max(1, int(edit_cfg.get("workers") or 1))
        self._llm = None
        self._llm_lock = threading.Lock()
        self._release_lock = threading.Lock()
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._released = False
        # Счётчики для статус-хартбита на дашборд «Конвейер» (см. WorkerStats).
        self._stats = WorkerStats()
        self._window = load_active_window(self.home)
        self._window_gate = ActiveWindowGate(self._window, "edit-worker")

    # ── lifecycle ────────────────────────────────────────────────

    def start(self) -> None:
        if any(t.is_alive() for t in self._threads):
            return
        self._threads = [
            threading.Thread(target=self._loop,
                             name=f"xskill-client-edit-{i}", daemon=True)
            for i in range(self.workers)
        ]
        for t in self._threads:
            t.start()
        logger.info("edit-worker: запущен (model=%s, poll=%.0fs, workers=%d, окно: %s)",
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
        """Снапшот занятости edit-воркеров для статус-хартбита.

        Только счётчики и id выполняемых задач — без контента навыка.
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
                logger.warning("edit-worker: ошибка тика", exc_info=True)
            self._stop.wait(self.poll_interval)

    def _release_once(self) -> None:
        """Один раз за жизнь процесса вернуть свои прежние аренды в пул.

        Повторяем на каждом тике, пока сервер не ответит 200 (при рестарте
        клиента сервер может быть ещё не поднят — иначе аренды зависли бы
        до истечения lease_ttl).
        """
        if self._released:
            return
        with self._release_lock:
            if self._released:
                return
            try:
                resp = self.http.post("/api/v1/team/edit-jobs/release",
                                      headers=self._headers())
                if getattr(resp, "status_code", 200) == 200:
                    self._released = True
            except Exception:
                logger.debug("edit-worker: release не прошёл", exc_info=True)

    # ── LLM ──────────────────────────────────────────────────────

    def _get_llm(self):
        if self._llm is None:
            with self._llm_lock:
                if self._llm is None:
                    from xskill.utils.llm import create_llm_client
                    llm = dict(self.cfg.get("llm") or {})
                    rl = self.cfg.get("rate_limit")
                    if rl:
                        llm["rate_limit"] = {**(llm.get("rate_limit") or {}), **rl}
                    # qwen4 reasoning на edit-промпте думает минуты — дефолтных 60с мало
                    llm.setdefault("request_timeout",
                                   float(self.cfg.get("request_timeout", 600.0)))
                    self._llm = create_llm_client({"llm": llm})
        return self._llm

    # ── tick ─────────────────────────────────────────────────────

    def tick(self) -> bool:
        """Один цикл: claim → (если есть job) выполнить → complete/fail."""
        if not self._window_gate.active():
            return False
        job = self._claim()
        if not job:
            return False
        job_id = str(job.get("job_id") or "")
        logger.info("edit-worker: получена задача %s — навык %s (%s)",
                    job_id[:8], job.get("skill_name"), job.get("branch"))
        self._stats.start(job_id, label=str(job.get("skill_name") or ""))
        hb_stop = threading.Event()
        hb = threading.Thread(target=self._heartbeat_loop,
                              args=(job_id, hb_stop),
                              name="xskill-edit-hb", daemon=True)
        hb.start()
        try:
            files, message = self._run_job(job)
            ok = self._complete(job_id, files, message)
            self._stats.finish(job_id, ok=bool(ok))
            if ok:
                logger.info("edit-worker: задача %s завершена (%s, файлов: %d)",
                            job_id[:8], job.get("skill_name"), len(files))
            else:
                logger.warning("edit-worker: complete отклонён сервером (%s)", job_id[:8])
            return ok
        except Exception as err:
            logger.warning("edit-worker: задача %s не удалась: %s", job_id[:8], err)
            self._stats.finish(job_id, ok=False)
            try:
                self._fail(job_id, f"{type(err).__name__}: {err}")
            except Exception:
                logger.debug("edit-worker: fail-запрос не прошёл", exc_info=True)
            return False
        finally:
            hb_stop.set()

    def _heartbeat_loop(self, job_id: str, stop: threading.Event) -> None:
        """Продлевать аренду, пока LLM-редактор работает (qwen4 может долго)."""
        while not stop.wait(60.0):
            try:
                self.http.post(
                    f"/api/v1/team/edit-jobs/{job_id}/heartbeat",
                    headers=self._headers())
            except Exception:
                logger.debug("edit-worker: heartbeat не прошёл", exc_info=True)

    def _claim(self) -> Optional[dict]:
        try:
            resp = self.http.post("/api/v1/team/edit-jobs/claim",
                                  headers=self._headers())
        except Exception:
            logger.debug("edit-worker: claim network error", exc_info=True)
            return None
        if resp.status_code != 200:
            logger.debug("edit-worker: claim HTTP %s", resp.status_code)
            return None
        try:
            return (resp.json() or {}).get("job")
        except ValueError:
            return None

    def _build_prompt(self, job: dict) -> str:
        files = job.get("files") or {}
        skill_md = str(files.get("SKILL.md") or "(SKILL.md пуст)")
        aux_lines = []
        for path, content in files.items():
            if path == "SKILL.md":
                continue
            text = str(content or "")
            if len(text) > 4000:
                text = text[:4000] + "\n…(truncated)"
            aux_lines.append(f"### {path}\n```\n{text}\n```")
        aux = "\n".join(aux_lines) if aux_lines else "(нет)"
        cands = job.get("candidates") or []
        atoms_by_id = {str(a.get("atom_id")): a for a in (job.get("atoms") or [])}
        # сортировка по весу (сильнейшие первыми) + срез
        ordered = sorted(cands, key=lambda c: int(c.get("weightscore") or 0),
                         reverse=True)[: self.max_atoms]
        lines = []
        for c in ordered:
            aid = str(c.get("atom_id") or "")
            a = atoms_by_id.get(aid, {})
            excerpt = str(a.get("raw_segment") or "").strip().replace("\n", " ")
            excerpt = excerpt[: self.atom_chars]
            lines.append(
                f"- atom_id={aid} | weightscore={c.get('weightscore')} | "
                f"intent: {a.get('intent', '')}\n"
                f"  summary: {a.get('summary', '')}\n"
                f"  tags: {', '.join(a.get('tags') or [])}\n"
                f"  фрагмент: {excerpt}\n"
                + (f"  note: {c.get('note')}\n" if c.get("note") else ""))
        atoms_text = "\n".join(lines) if lines else "(нет атомов)"
        return EDIT_PROMPT.format(
            skill_name=job.get("skill_name", ""),
            branch=job.get("branch", ""),
            skill_md=skill_md,
            aux_files=aux,
            atoms=atoms_text,
        )

    _RETRY_SUFFIX = (
        "\n\n## ВАЖНО (повтор)\n"
        "Предыдущий ответ не разобрался как JSON (обрезан или невалиден). "
        "Верни **строго валидный компактный JSON** целиком, без пояснений:\n"
        "- только `files.SKILL.md` (и вспомогательные файлы — только если "
        "реально необходимы);\n"
        "- не раздувай текст, сократи дублирование, уложись в ответ;\n"
        "- JSON должен быть целиком закрыт: `}}\n"
    )

    @staticmethod
    def _local_probe_catalog(
        skill_name: str, catalog: list, query: str,
        max_skills: int = 12, desc_cap: int = 256,
    ) -> list[dict]:
        """Локальный выбор decoy-навыков из лёгкого каталога (без сервера).

        Семантический отбор (embedding) остаётся на сервере; здесь —
        лексическая близость query ↔ name+description + детерминированное
        заполнение каталога до max_skills, чтобы desc_opt работал полностью на
        клиенте (trigger_probe всё равно проверяет конкуренцию).
        """
        import re
        token_re = re.compile(r"[0-9a-zA-Zа-яА-ЯёЁ_-]{3,}")

        def tokens(text: str) -> set[str]:
            return {t.lower() for t in token_re.findall(str(text or ""))}

        q_tokens = tokens(query)
        entries: list[tuple[float, str, str]] = []
        for item in catalog or []:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            desc = str(item.get("description") or "").strip()
            if not name or name == skill_name or not desc:
                continue
            name_tokens = tokens(name)
            desc_tokens = tokens(desc)
            overlap = len(q_tokens & desc_tokens)
            name_overlap = len(q_tokens & name_tokens)
            score = overlap + 0.5 * name_overlap
            if desc_cap > 0:
                desc = desc[:desc_cap]
            entries.append((score, name, desc))
        entries.sort(key=lambda x: (-x[0], x[1]))
        limit = max(1, int(max_skills or 12))
        return [{"name": n, "description": d} for _s, n, d in entries[:limit]]

    def _run_desc_opt(self, job: dict, files: dict) -> tuple[dict, Optional[dict]]:
        """description optimization + trigger_probe на клиенте (этап 3).

        Decoy-каталог для каждого query запрашивается у сервера
        (``/api/v1/team/desc-opt/catalog``) — embedding и skill_index остаются
        на сервере. Любая ошибка desc_opt не блокирует edit: возвращаем
        исходные файлы (как серверный _run_description_optimization «失败只 log»).
        """
        opt = job.get("skill_opt") or {}
        if not opt.get("enabled", False):
            return files, None
        llm = self._get_llm()
        if llm is None:
            return files, None
        import tempfile
        from pathlib import Path
        from xskill.agents.agno_factory import make_default_factory
        from xskill.skill.description_opt import optimize_description
        from xskill.usage import use_step

        llm_cfg = dict(self.cfg.get("llm") or {})
        rl = self.cfg.get("rate_limit")
        if rl:
            llm_cfg["rate_limit"] = {**(llm_cfg.get("rate_limit") or {}), **rl}
        llm_cfg.setdefault(
            "request_timeout", float(self.cfg.get("request_timeout", 300.0)))
        factory = make_default_factory({"llm": llm_cfg})
        skill_name = str(job.get("skill_name") or "")

        catalog_snapshot = job.get("skill_catalog") or []
        max_skills = int(opt.get("catalog_max_skills", 12) or 12)
        desc_cap = int(opt.get("catalog_desc_cap", 256) or 256)

        def _catalog_provider(query: str) -> list:
            # Полностью локальный выбор decoy-каталога из снапшота навыков
            # (серверный /desc-opt/catalog не требуется).
            return self._local_probe_catalog(
                skill_name, catalog_snapshot, str(query),
                max_skills=max_skills, desc_cap=desc_cap)

        with tempfile.TemporaryDirectory(prefix="xskill-desc-opt-") as td:
            root = Path(td)
            sdir = root / (skill_name or "skill")
            for rel, content in (files or {}).items():
                if not isinstance(rel, str) or not isinstance(content, str):
                    continue
                dest = sdir / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(content, encoding="utf-8")
            try:
                with use_step("desc_opt_client"):
                    res = optimize_description(
                        sdir, llm=llm, config={"skill_opt": opt},
                        agno_agent_factory=factory, embed_client=None,
                        skill_root=root, catalog_provider=_catalog_provider,
                        record_eval=False)
            except Exception as err:
                logger.warning("edit-worker: desc-opt failed (%s): %s",
                               skill_name, err)
                return files, None
            md = sdir / "SKILL.md"
            if md.is_file():
                new_files = dict(files or {})
                new_files["SKILL.md"] = md.read_text(encoding="utf-8")
                logger.info(
                    "edit-worker: desc-opt %s: best_desc=%r calls=%s",
                    skill_name, str(res.get("best_description") or "")[:60],
                    res.get("n_llm_calls"))
                return new_files, res
        return files, None

    def _run_job(self, job: dict) -> tuple[dict, str]:
        mode = str(job.get("mode") or "edit")
        if mode == "graduate":
            # graduate baby→main: LLM не нужен (если desc_opt не включён) —
            # возвращаем файлы как есть, сервер выполнит git-переименование.
            files = dict(job.get("files") or {})
            if not files.get("SKILL.md"):
                raise RuntimeError("graduate: в задаче нет SKILL.md")
            if (job.get("skill_opt") or {}).get("enabled", False):
                files, _desc = self._run_desc_opt(job, files)
            return files, (
                f"graduate {job.get('skill_name')} baby→main (client job)")
        llm = self._get_llm()
        if llm is None:
            raise RuntimeError("LLM-клиент для edit не создан")
        base_prompt = self._build_prompt(job)
        from xskill.usage import use_step
        last_err = "LLM не вернул files (невалидный JSON)"
        for attempt in (1, 2):
            prompt = base_prompt if attempt == 1 else base_prompt + self._RETRY_SUFFIX
            with use_step("skill_edit_client"):
                raw = llm.chat(prompt, system=EDIT_SYSTEM_PROMPT)
            data = _parse_json_object(raw)
            files = data.get("files")
            if not isinstance(files, dict) or not files:
                logger.warning(
                    "edit-worker: невалидный JSON от LLM (попытка %d, len=%d): "
                    "head=%r tail=%r", attempt, len(raw or ""),
                    (raw or "")[:160], (raw or "")[-160:])
                if attempt == 1:
                    continue
                raise RuntimeError(last_err)
            if "SKILL.md" not in files:
                if attempt == 1:
                    last_err = "LLM не вернул SKILL.md"
                    continue
                raise RuntimeError(last_err)
            message = str(data.get("message") or "").strip()[:200]
            files, _desc = self._run_desc_opt(job, files)
            return files, message
        raise RuntimeError(last_err)

    def _complete(self, job_id: str, files: dict, message: str) -> bool:
        try:
            resp = self.http.post(
                f"/api/v1/team/edit-jobs/{job_id}/complete",
                headers=self._headers(),
                json={"files": files, "message": message})
        except Exception:
            logger.warning("edit-worker: complete network error", exc_info=True)
            return False
        if resp.status_code != 200:
            logger.warning("edit-worker: complete HTTP %s: %s",
                           resp.status_code, resp.text[:200])
            return False
        return True

    def _fail(self, job_id: str, reason: str) -> None:
        self.http.post(f"/api/v1/team/edit-jobs/{job_id}/fail",
                       headers=self._headers(),
                       json={"reason": reason[:500]})