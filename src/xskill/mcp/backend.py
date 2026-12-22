"""backend.py — источники данных MCP-инструментов: team server + локальная база.

Транспорт (``server.py``) ничего не знает про данные; всё здесь:

* **team server** — тонкий клиент: учётка из ``~/.xskill/team_client.json``
  (перечитывается при изменении файла, чтобы ``xskill connect`` / смена
  сервера не требовали рестарта MCP), заголовки ``X-Xskill-*`` как у CLI;
* **локальная библиотека навыков** — ``~/.xskill/skill`` (рабочие копии из
  sync), ``downloaded_skills``, ``search_skills``, ``client_skill``;
* **локальные траектории/атомы** — watch_dirs из registry (мост OpenCode и пр.).

Секреты (join token) наружу не отдаются и не логируются.
"""
from __future__ import annotations

import hashlib
import logging
from pathlib import Path
from typing import Any

logger = logging.getLogger("xskill.mcp.backend")

# Лимиты вывода инструментов — защита контекста агента.
MAX_TOOL_TEXT_CHARS = 60_000
MAX_DESC_CHARS = 400
MAX_SNIPPET_CHARS = 300
MAX_INTENT_CHARS = 200
MAX_SUMMARY_CHARS = 400

TEAM_TIMEOUT_S = 30.0
TEAM_PROBE_TIMEOUT_S = 6.0

# Каталоги, не попадающие в список файлов навыка (как на сервере).
_SKILL_SKIP_DIRS = frozenset({
    ".git", ".canary", ".description_optimization", "__pycache__",
})
_SKILL_MAX_FILES = 50


# ═══════════════════════════════════════════════════════════════
# Team server
# ═══════════════════════════════════════════════════════════════


class TeamAccess:
    """Ленивый HTTP-доступ к team server с учёткой из team_client.json."""

    def __init__(self, *, timeout: float = TEAM_TIMEOUT_S):
        self._timeout = timeout
        self._http: Any = None
        self._headers: dict[str, str] = {}
        self._state_key: tuple[int, int] | None = None
        self._server_url = ""

    @staticmethod
    def state_path() -> Path:
        from xskill.config import get_team_client_state_path
        return get_team_client_state_path()

    @property
    def configured(self) -> bool:
        try:
            return self.state_path().is_file()
        except OSError:
            return False

    @property
    def server_url(self) -> str:
        self._ensure_state()
        return self._server_url

    def _ensure_state(self) -> bool:
        """(Пере)читывает состояние подключения; True — можно ходить в сеть."""
        path = self.state_path()
        if not path.is_file():
            self._http = None
            self._state_key = None
            self._server_url = ""
            return False
        try:
            stat = path.stat()
        except OSError:
            return False
        key = (stat.st_mtime_ns, stat.st_size)
        if self._http is not None and key == self._state_key:
            return True
        try:
            from xskill.team.client.state import load_client_state
            state = load_client_state(path)
        except (OSError, ValueError, KeyError) as exc:
            logger.warning("team state unreadable: %s", type(exc).__name__)
            self._http = None
            self._state_key = None
            return False
        from xskill import __version__
        if self._http is None or self._server_url != state.server_url:
            import httpx
            if self._http is not None:
                try:
                    self._http.close()
                except Exception:  # noqa: BLE001 — best effort
                    pass
            self._http = httpx.Client(
                base_url=state.server_url, timeout=self._timeout,
                trust_env=False,
            )
            self._server_url = state.server_url
        self._headers = {
            "X-Xskill-Token": state.join_token,
            "X-Xskill-Client": state.client_id,
            "X-Xskill-Version": __version__,
        }
        self._state_key = key
        return True

    # ── низкоуровневый запрос ───────────────────────────────────

    def request(self, method: str, url: str, **kw: Any) -> Any:
        """httpx.Response или None (нет учётки / сеть недоступна)."""
        if not self._ensure_state():
            return None
        try:
            return self._http.request(method, url, headers=self._headers, **kw)
        except Exception as exc:  # httpx.HTTPError/OSError/timeout
            logger.warning(
                "team request failed %s %s: %s",
                method, url, type(exc).__name__,
            )
            return None

    @staticmethod
    def _payload(resp: Any) -> tuple[dict | None, str | None]:
        """(payload, error) из ответа; error — человекочитаемая причина."""
        import httpx

        if resp is None:
            return None, "team server недоступен (сеть или сервер не отвечает)"
        if resp.status_code == 200:
            try:
                data = resp.json()
            except ValueError:
                return None, "team server вернул не-JSON ответ"
            return (data if isinstance(data, dict) else {"data": data}), None
        detail = ""
        try:
            body = resp.json()
            if isinstance(body, dict):
                detail = str(body.get("detail") or body.get("message") or "")[:200]
        except Exception:  # noqa: BLE001 — тело ошибки может быть не-JSON
            pass
        if resp.status_code == 403 and detail == "others_read_disabled":
            return None, (
                "чужие траектории читать запрещено сервером "
                "(team.server.allow_read_others=false); доступны только свои"
            )
        if resp.status_code in (401, 403):
            text = f"доступ к team server отклонён (HTTP {resp.status_code})"
            return None, f"{text}: {detail}. Проверьте `xskill connect`." if detail else text
        if resp.status_code == 404:
            text = "не найдено на team server (HTTP 404)"
            return None, f"{text}: {detail}" if detail else text
        text = f"ошибка team server (HTTP {resp.status_code})"
        return None, f"{text}: {detail}" if detail else text

    # ── высокоуровневые методы: {"ok": bool, "data"/"error": ...} ──

    def version(self) -> dict:
        resp = self.request("GET", "/api/v1/team/version")
        data, error = self._payload(resp)
        if error:
            return {"ok": False, "error": error}
        return {
            "ok": True,
            "version": data.get("version"),
            "wheel_available": data.get("wheel_available"),
        }

    def skill_hub_search(self, query: str, limit: int) -> dict:
        resp = self.request(
            "GET", "/api/v1/team/skill_hub/search",
            params={"query": query, "limit": limit},
        )
        data, error = self._payload(resp)
        if error:
            return {"ok": False, "error": error}
        return {"ok": True, "data": data}

    def skill_document(self, name: str) -> dict:
        from urllib.parse import quote
        resp = self.request("GET", f"/api/v1/team/skill/{quote(name, safe='')}/document")
        data, error = self._payload(resp)
        if error:
            return {"ok": False, "error": error}
        return {"ok": True, "data": data}

    def trajectories_search(
        self, *, query: str, limit: int, page: int,
        cards: bool, names: str = "", ids: list[str] | None = None,
    ) -> dict:
        params: dict[str, Any] = {"query": query, "limit": limit, "page": page}
        if cards:
            params["cards"] = "1"
        if ids:
            params["ids"] = ",".join(ids)
        if names:
            params["names"] = names
        resp = self.request("GET", "/api/v1/team/trajectories/search", params=params)
        data, error = self._payload(resp)
        if error:
            return {"ok": False, "error": error}
        return {"ok": True, "data": data}

    def trajectories_read(
        self, traj_id: str, *,
        offset_start: int | None, offset_end: int | None, names: str,
    ) -> dict:
        params: dict[str, Any] = {"traj_id": traj_id, "names": names}
        if offset_start is not None:
            params["offset_start"] = offset_start
        if offset_end is not None:
            params["offset_end"] = offset_end
        resp = self.request("GET", "/api/v1/team/trajectories/read", params=params)
        data, error = self._payload(resp)
        if error:
            return {"ok": False, "error": error}
        return {"ok": True, "data": data}

    def atoms_search(self, query: str, limit: int, names: str = "") -> dict:
        params: dict[str, Any] = {"query": query, "limit": limit}
        if names:
            params["names"] = names
        resp = self.request("GET", "/api/v1/team/atoms/search", params=params)
        data, error = self._payload(resp)
        if error:
            return {"ok": False, "error": error}
        return {"ok": True, "data": data}

    def atoms_read(
        self, atom_id: str, *,
        offset_start: int | None, offset_end: int | None, names: str,
    ) -> dict:
        params: dict[str, Any] = {"atom_id": atom_id, "names": names}
        if offset_start is not None:
            params["offset_start"] = offset_start
        if offset_end is not None:
            params["offset_end"] = offset_end
        resp = self.request("GET", "/api/v1/team/atoms/read", params=params)
        data, error = self._payload(resp)
        if error:
            return {"ok": False, "error": error}
        return {"ok": True, "data": data}

    def dashboard_link(self) -> dict:
        resp = self.request("POST", "/api/v1/team/dashboard_link")
        data, error = self._payload(resp)
        if error:
            return {"ok": False, "error": error}
        return {"ok": True, "data": data}


# ═══════════════════════════════════════════════════════════════
# Локальная библиотека навыков
# ═══════════════════════════════════════════════════════════════


def local_skill_roots() -> list[Path]:
    """Корни локальных навыков: основная библиотека + скачанные/search-слоты."""
    from xskill.config import XSKILL_HOME, resolve_local_skill_dir

    candidates: list[Path] = []
    try:
        candidates.append(Path(resolve_local_skill_dir()))
    except Exception:  # noqa: BLE001 — без config.yaml fallback на XSKILL_HOME
        candidates.append(XSKILL_HOME / "skill")
    candidates += [
        XSKILL_HOME / "downloaded_skills",
        XSKILL_HOME / "search_skills",
        XSKILL_HOME / "client_skill",
    ]
    roots: list[Path] = []
    seen: set[str] = set()
    for candidate in candidates:
        try:
            key = str(candidate.resolve())
        except OSError:
            continue
        if key in seen or not candidate.is_dir():
            continue
        seen.add(key)
        roots.append(candidate)
    return roots


def repo_search_id(skill_name: str) -> str:
    """Копия team.server.skill_manifest.repo_search_id (клиент не импортирует server)."""
    return "repo@" + hashlib.sha256(skill_name.encode("utf-8")).hexdigest()


def _frontmatter_of(skill_dir: Path) -> dict:
    from xskill.skill.frontmatter import parse as fm_parse

    md = skill_dir / "SKILL.md"
    if not md.is_file():
        return {}
    try:
        text = md.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {}
    fm, _body = fm_parse(text)
    return fm if isinstance(fm, dict) else {}


def resolve_local_skill(skill: str) -> Path | None:
    """Каталог навыка по имени каталога / repo@search-id / display_name."""
    needle = str(skill or "").strip()
    if (not needle or needle in {".", ".."} or "\x00" in needle
            or "/" in needle or "\\" in needle):
        return None
    roots = local_skill_roots()

    def children(root: Path) -> list[Path]:
        try:
            return sorted(p for p in root.iterdir() if p.is_dir())
        except OSError:
            return []

    # 1) точное имя каталога
    for root in roots:
        cand = root / needle
        if (cand / "SKILL.md").is_file():
            return cand
    # 2) id вида repo@<sha> или <display>@<hash> → имя каталога
    prefix = needle.split("@", 1)[0] if "@" in needle else ""
    if prefix:
        for root in roots:
            for d in children(root):
                if not (d / "SKILL.md").is_file():
                    continue
                if needle.startswith("repo@"):
                    if repo_search_id(d.name) == needle:
                        return d
                elif d.name.lower() == prefix.lower():
                    return d
    # 3) display_name из frontmatter (совпадает с display_name в поиске)
    lowered = needle.lower()
    for root in roots:
        for d in children(root):
            if d.name.lower() == lowered or not (d / "SKILL.md").is_file():
                continue
            if str(_frontmatter_of(d).get("name") or "").lower() == lowered:
                return d
    return None


def list_skill_files(skill_dir: Path, *, limit: int = _SKILL_MAX_FILES) -> list[str]:
    """Относительные пути файлов навыка (скрытое и skip-каталоги пропускаем)."""
    files: list[str] = []
    try:
        entries = sorted(skill_dir.rglob("*"), key=lambda p: p.as_posix())
    except OSError:
        return files
    for path in entries:
        if len(files) >= limit:
            break
        try:
            rel = path.relative_to(skill_dir)
        except ValueError:
            continue
        parts = rel.parts
        if not parts:
            continue
        if any(
            part in _SKILL_SKIP_DIRS or part.startswith(".") for part in parts
        ):
            continue
        if path.is_file():
            files.append(rel.as_posix())
    return files


def read_local_skill_doc(skill_dir: Path) -> dict:
    """SKILL.md локального навыка как doc-словарь (тот же формат, что у server)."""
    from xskill.skill.frontmatter import parse as fm_parse

    md = skill_dir / "SKILL.md"
    raw = md.read_bytes()
    content = raw.decode("utf-8", errors="replace")
    fm, _body = fm_parse(content)
    return {
        "name": skill_dir.name,
        "display_name": str(fm.get("name") or skill_dir.name),
        "description": str(fm.get("description") or ""),
        "source": "local",
        "content": content,
        "files": list_skill_files(skill_dir),
        "bytes_total": len(raw),
        "truncated": False,
        "source_path": str(skill_dir),
    }


def local_skill_search(query: str, top_k: int) -> tuple[list[dict], str]:
    """Локальный поиск навыков: семантика демона (если запущен) → BM25.

    Возвращает (hits, mode); hits — [{name, description, score}].
    """
    hits: list[dict] = []
    mode = "empty"
    # 1) семантический поиск локального демона (standalone/server)
    try:
        from xskill.runtime import read_status
        st = read_status()
        if st.get("running") and st.get("port"):
            import httpx
            resp = httpx.post(
                f"http://127.0.0.1:{int(st['port'])}/api/v1/skills/search",
                json={"query": query, "top_k": top_k},
                timeout=10.0, trust_env=False,
            )
            if resp.status_code == 200:
                data = resp.json()
                if isinstance(data, dict):
                    data = data.get("results", [])
                if isinstance(data, list) and data:
                    for row in data[:top_k]:
                        if not isinstance(row, dict):
                            continue
                        hits.append({
                            "name": row.get("skill_name") or row.get("name") or "",
                            "description": str(row.get("description") or ""),
                            "score": row.get("similarity"),
                            "source": "local",
                        })
                    mode = "semantic"
    except Exception as exc:  # noqa: BLE001 — демона может не быть, это не ошибка
        logger.debug("local semantic search unavailable: %s", type(exc).__name__)
    if hits:
        return hits, mode
    # 2) BM25 по name+description+tags (переиспользуем функцию CLI)
    try:
        from xskill.cli import _local_bm25_hits
        for row in _local_bm25_hits(query, top_k=top_k):
            hits.append({
                "name": row.get("skill_name") or "",
                "description": str(row.get("description") or ""),
                "score": row.get("bm25_score"),
                "source": "local",
            })
        if hits:
            mode = "bm25"
    except Exception as exc:  # noqa: BLE001
        logger.debug("local bm25 search failed: %s", type(exc).__name__)
    return hits, mode


# ═══════════════════════════════════════════════════════════════
# Локальные траектории / атомы
# ═══════════════════════════════════════════════════════════════


def local_traj_search(query: str, top_k: int, page: int) -> dict:
    from xskill.traj_browse import (
        LIST_PAGE, find_query_hits, listing_rows, page_slice,
    )

    hits = find_query_hits(query)
    size = max(1, min(top_k, LIST_PAGE))
    rows = listing_rows(page_slice(hits, page, size))
    for row in rows:
        row.pop("context", None)  # контекстные окна экономят токены — не отдаём
    return {
        "results": rows,
        "total": len(hits),
        "page": page,
        "page_size": size,
    }


def local_traj_cards(ids: list[str]) -> str:
    from xskill.traj_browse import CARDS_MAX, format_cards

    return format_cards(list(ids)[:CARDS_MAX])


def local_traj_read(
    traj_id: str, *, offset_start: int | None, offset_end: int | None,
) -> dict | None:
    from xskill.traj_read import read_trajectory

    return read_trajectory(
        traj_id, offset_start=offset_start, offset_end=offset_end,
    )


def local_atom_search(query: str, top_k: int) -> list[dict]:
    from xskill.traj_search import search_indexed_atoms

    try:
        return search_indexed_atoms(query, top_k=top_k)
    except Exception as exc:  # noqa: BLE001 — индекс может отсутствовать
        logger.warning("local atom search failed: %s", type(exc).__name__)
        return []


def local_atom_read(
    atom_id: str, *, offset_start: int | None, offset_end: int | None,
) -> dict | None:
    from xskill.traj_read import read_atom

    return read_atom(
        atom_id, offset_start=offset_start, offset_end=offset_end,
    )


# ═══════════════════════════════════════════════════════════════
# Статус / статистика
# ═══════════════════════════════════════════════════════════════


def build_status() -> dict:
    """Сводка для инструмента status: роль, версии, подключение, демон."""
    from xskill import __version__
    from xskill.runtime import read_status, role

    data: dict[str, Any] = {"version": __version__, "role": role()}
    st = read_status()
    data["local_daemon"] = {
        "running": bool(st.get("running")),
        "port": st.get("port"),
        "mode": st.get("mode"),
    }
    ta = TeamAccess()
    data["team_connected"] = ta.configured
    if ta.configured:
        data["server_url"] = ta.server_url
        try:
            from xskill.team.client.state import load_client_state
            state = load_client_state(ta.state_path())
            data["privacy_mode"] = state.server_privacy_mode
        except Exception:  # noqa: BLE001 — privacy не блокирует status
            pass
        # доступность сервера — коротким таймаутом, чтобы status не висел
        probe = TeamAccess(timeout=TEAM_PROBE_TIMEOUT_S)
        data["server"] = probe.version()
    try:
        from xskill.team.client.service import get_backend
        svc = get_backend().status() or {}
        data["connect_daemon"] = {
            key: svc.get(key)
            for key in ("installed", "running", "pid", "method", "unit_name")
            if key in svc
        }
    except Exception as exc:  # noqa: BLE001 — служебная информация не критична
        data["connect_daemon"] = {"error": type(exc).__name__}
    return data


def build_stats() -> dict:
    """Локальная статистика токенов/стоимости из registry.db."""
    from xskill.config import dashboard_attribution_defaults
    from xskill.pipeline.registry import model_share, usage_summary

    unknown = "unknown"
    try:
        unknown = dashboard_attribution_defaults()["model"] or "unknown"
    except Exception:  # noqa: BLE001
        pass
    summary = usage_summary()
    for key in ("by_step", "by_model"):
        rows = summary.get(key)
        if isinstance(rows, list) and len(rows) > 10:
            summary[key] = rows[:10]
    try:
        models = model_share(unknown_label=unknown)
        if isinstance(models, list) and len(models) > 10:
            models = models[:10]
    except Exception:  # noqa: BLE001
        models = []
    return {"usage": summary, "models": models}
