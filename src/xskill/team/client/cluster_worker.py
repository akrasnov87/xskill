"""cluster_worker.py — клиентский исполнитель cluster-jobs (этап 1 all-ai).

Дизайн: docs/dev-plan/client-side-all-ai-design.md

Клиент опрашивает ``POST /api/v1/team/cluster-jobs/claim`` и получает задачу:
батч «остаточных» атомов (не покрытых routing_proposals) + снапшот каталога
навыков. Своим LLM классифицирует атомы и возвращает строгий JSON решений
(``add_candidates`` для существующего навыка или ``new_skill`` для нового).
Сервер валидирует недоверенный результат, применяет кандидатов/создаёт baby-
навык и помечает атомы ``clustered``. Клиент не пишет в git и не меняет
состояние.

Graceful degradation: нет секции ``cluster`` / ``enabled: false`` / нет llm →
воркер не создаётся; ошибка LLM → ``POST .../fail`` (сервер вернёт задачу в
пул / после max_attempts пометит атомы dropped).
"""
from __future__ import annotations

import json
import logging
import threading
from pathlib import Path
from typing import Any, Callable, Optional

from xskill.team.client.edit_worker import _parse_json_object
from xskill.team.client.active_window import (
    ActiveWindowGate, describe_window, load_active_window,
)
from xskill.team.client.worker_stats import WorkerStats

logger = logging.getLogger("xskill.team.client.cluster_worker")

DEFAULT_POLL_INTERVAL = 10.0
DEFAULT_ATOM_CHARS = 1200

CLUSTER_SYSTEM_PROMPT = (
    "Ты — TaskClusterAgent: классифицируешь атомы (фрагменты рабочих сессий "
    "агента) по каталогу навыков. Отвечай строго валидным JSON, без "
    "пояснений и без обрамления ```."
)

CLUSTER_PROMPT = """Каталог навыков (формат `- <name>[<state>]: <description>`;
state: baby/main/staging):
{catalog}

Атомы для классификации:
{atoms}

## Задача
Для КАЖДОГО атома реши, каким навыкам он полезен как материал для улучшения:
- `add_candidates` — существующий навык из каталога (используй ТОЛЬКО точные
  имена из каталога), `weightscore` 1..10;
- `new_skill` — новый навык, если ни один существующий не подходит и
  weightscore >= 7; дай kebab-case имя и описание 2-3 фразы (на языке атома).

Один атом может относиться к нескольким разным навыкам (несколько решений с
одним atom_id). Каждый atom_id из списка выше должен встретиться хотя бы в
одном решении. Не создавай near-duplicate навыки, если подходящий уже есть
(особенно baby).

Шкала weightscore:
10 — один атом полностью и надёжно закрывает ключевой сценарий навыка;
8-9 — полная ключевая стадия, конкретные команды/пути + проверяемый результат;
6-7 — один подэтап/предупреждение, нужен ещё материал;
4-5 — тема близка, детали неполные;
2-3 — пограничное/контекстное упоминание;
1 — слабое пересечение с самым близким навыком (не создавай новый навык).

Ответ — строго JSON:
{{"decisions": [
  {{"atom_id": "<id>", "action": "add_candidates",
    "skill_name": "<имя из каталога>", "weightscore": 8, "note": "<кратко>"}},
  {{"atom_id": "<id>", "action": "new_skill",
    "new_skill": {{"name": "<kebab-case>", "description": "<2-3 фразы>"}},
    "weightscore": 8, "note": "<кратко>"}}
]}}
"""

_RETRY_SUFFIX = (
    "\n\n## ВАЖНО (повтор)\n"
    "Предыдущий ответ не разобрался как JSON (обрезан или невалиден). "
    "Верни строго валидный компактный JSON целиком, без пояснений, "
    "с закрывающей скобкой `}`, покрывающий все atom_id.\n"
)


def load_cluster_config(xskill_home: Path) -> Optional[dict]:
    """Читает ``<xskill_home>/client.yaml`` → секция ``cluster`` (или None).

    ``llm`` и ``rate_limit`` опциональны — наследуются из ``split`` (тот же
    ключ/модель и общий process-wide лимитер). Включается только явным
    ``enabled: true``.
    """
    p = Path(xskill_home) / "client.yaml"
    if not p.is_file():
        return None
    try:
        import yaml
        cfg = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except Exception:
        logger.warning("cluster-worker: не удалось прочитать %s", p, exc_info=True)
        return None
    cluster = cfg.get("cluster") or {}
    if not cluster.get("enabled", False):
        return None
    split = cfg.get("split") or {}
    llm = cluster.get("llm") or split.get("llm") or {}
    if not (llm.get("base_url") and llm.get("model") and llm.get("api_key")):
        logger.warning("cluster-worker: cluster.enabled=true, но llm-секция "
                       "неполная (и split.llm отсутствует) — воркер выключен")
        return None
    out = dict(cluster)
    out["llm"] = llm
    out["rate_limit"] = cluster.get("rate_limit") or split.get("rate_limit")
    return out


class ClusterWorker:
    """Фоновый воркер: claim → LLM-классификация → complete/fail."""

    def __init__(
        self,
        xskill_home: Path,
        cluster_cfg: dict,
        *,
        http: Any,
        headers_fn: Callable[[], dict],
    ):
        self.home = Path(xskill_home)
        self.cfg = cluster_cfg
        self.http = http
        self._headers = headers_fn
        self.poll_interval = float(cluster_cfg.get("poll_interval", DEFAULT_POLL_INTERVAL))
        self.atom_chars = int(cluster_cfg.get("atom_chars") or DEFAULT_ATOM_CHARS)
        self.workers = max(1, int(cluster_cfg.get("workers") or 1))
        self._llm = None
        self._llm_lock = threading.Lock()
        self._release_lock = threading.Lock()
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._released = False
        # Счётчики для статус-хартбита на дашборд «Конвейер» (см. WorkerStats).
        self._stats = WorkerStats()
        self._window = load_active_window(self.home)
        self._window_gate = ActiveWindowGate(self._window, "cluster-worker")

    # ── lifecycle ────────────────────────────────────────────────

    def start(self) -> None:
        if any(t.is_alive() for t in self._threads):
            return
        self._threads = [
            threading.Thread(target=self._loop,
                             name=f"xskill-client-cluster-{i}", daemon=True)
            for i in range(self.workers)
        ]
        for t in self._threads:
            t.start()
        logger.info("cluster-worker: запущен (model=%s, poll=%.0fs, workers=%d, окно: %s)",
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
        """Снапшот занятости cluster-воркеров для статус-хартбита.

        Только счётчики и id выполняемых задач — без атомов/контента.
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
                logger.warning("cluster-worker: ошибка тика", exc_info=True)
            self._stop.wait(self.poll_interval)

    def _release_once(self) -> None:
        if self._released:
            return
        with self._release_lock:
            if self._released:
                return
            try:
                resp = self.http.post("/api/v1/team/cluster-jobs/release",
                                      headers=self._headers())
                if getattr(resp, "status_code", 200) == 200:
                    self._released = True
            except Exception:
                logger.debug("cluster-worker: release не прошёл", exc_info=True)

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
                    llm.setdefault("request_timeout",
                                   float(self.cfg.get("request_timeout", 300.0)))
                    self._llm = create_llm_client({"llm": llm})
        return self._llm

    # ── tick ─────────────────────────────────────────────────────

    def tick(self) -> bool:
        if not self._window_gate.active():
            return False
        job = self._claim()
        if not job:
            return False
        job_id = str(job.get("job_id") or "")
        n_atoms = len(job.get("atoms") or [])
        logger.info("cluster-worker: получена задача %s (атомов: %d)",
                    job_id[:8], n_atoms)
        self._stats.start(job_id, label=f"{n_atoms} атомов")
        hb_stop = threading.Event()
        hb = threading.Thread(target=self._heartbeat_loop,
                              args=(job_id, hb_stop),
                              name="xskill-cluster-hb", daemon=True)
        hb.start()
        try:
            decisions = self._run_job(job)
            ok = self._complete(job_id, decisions)
            self._stats.finish(job_id, ok=bool(ok), atoms=n_atoms if ok else 0)
            if ok:
                logger.info("cluster-worker: задача %s завершена "
                            "(атомов: %d, решений: %d)",
                            job_id[:8], n_atoms, len(decisions))
            else:
                logger.warning("cluster-worker: complete отклонён (%s)", job_id[:8])
            return ok
        except Exception as err:
            logger.warning("cluster-worker: задача %s не удалась: %s",
                           job_id[:8], err)
            self._stats.finish(job_id, ok=False)
            try:
                self._fail(job_id, f"{type(err).__name__}: {err}")
            except Exception:
                logger.debug("cluster-worker: fail-запрос не прошёл", exc_info=True)
            return False
        finally:
            hb_stop.set()

    def _heartbeat_loop(self, job_id: str, stop: threading.Event) -> None:
        while not stop.wait(60.0):
            try:
                self.http.post(
                    f"/api/v1/team/cluster-jobs/{job_id}/heartbeat",
                    headers=self._headers())
            except Exception:
                logger.debug("cluster-worker: heartbeat не прошёл", exc_info=True)

    def _claim(self) -> Optional[dict]:
        try:
            resp = self.http.post("/api/v1/team/cluster-jobs/claim",
                                  headers=self._headers())
        except Exception:
            logger.debug("cluster-worker: claim network error", exc_info=True)
            return None
        if resp.status_code != 200:
            logger.debug("cluster-worker: claim HTTP %s", resp.status_code)
            return None
        try:
            return (resp.json() or {}).get("job")
        except ValueError:
            return None

    def _build_prompt(self, job: dict) -> str:
        catalog = str(job.get("catalog") or "(каталог пуст)")
        lines = []
        for a in job.get("atoms") or []:
            excerpt = str(a.get("raw_segment") or "").strip().replace("\n", " ")
            excerpt = excerpt[: self.atom_chars]
            lines.append(
                f"- atom_id={a.get('atom_id')} | traj={a.get('traj_id')} | "
                f"intent: {a.get('intent', '')}\n"
                f"  summary: {a.get('summary', '')}\n"
                f"  tags: {', '.join(a.get('tags') or [])}\n"
                f"  used_skills: {', '.join(a.get('used_skills') or [])} | "
                f"ux_score: {a.get('ux_score')}\n"
                f"  фрагмент: {excerpt}\n")
        atoms_text = "\n".join(lines) if lines else "(нет атомов)"
        return CLUSTER_PROMPT.format(catalog=catalog, atoms=atoms_text)

    def _run_job(self, job: dict) -> list:
        llm = self._get_llm()
        if llm is None:
            raise RuntimeError("LLM-клиент для cluster не создан")
        base_prompt = self._build_prompt(job)
        from xskill.usage import use_step
        last_err = "LLM не вернул decisions (невалидный JSON)"
        for attempt in (1, 2):
            prompt = base_prompt if attempt == 1 else base_prompt + _RETRY_SUFFIX
            with use_step("atom_cluster_client"):
                raw = llm.chat(prompt, system=CLUSTER_SYSTEM_PROMPT)
            data = _parse_json_object(raw)
            decisions = data.get("decisions")
            if not isinstance(decisions, list) or not decisions:
                logger.warning(
                    "cluster-worker: невалидный JSON от LLM (попытка %d, len=%d): "
                    "head=%r tail=%r", attempt, len(raw or ""),
                    (raw or "")[:160], (raw or "")[-160:])
                if attempt == 1:
                    continue
                raise RuntimeError(last_err)
            return decisions
        raise RuntimeError(last_err)

    def _complete(self, job_id: str, decisions: list) -> bool:
        try:
            resp = self.http.post(
                f"/api/v1/team/cluster-jobs/{job_id}/complete",
                headers=self._headers(),
                json={"decisions": decisions})
        except Exception:
            logger.warning("cluster-worker: complete network error", exc_info=True)
            return False
        if resp.status_code != 200:
            logger.warning("cluster-worker: complete HTTP %s: %s",
                           resp.status_code, resp.text[:200])
            return False
        return True

    def _fail(self, job_id: str, reason: str) -> None:
        self.http.post(f"/api/v1/team/cluster-jobs/{job_id}/fail",
                       headers=self._headers(),
                       json={"reason": reason[:500]})
