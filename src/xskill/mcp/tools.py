"""tools.py — определения MCP-инструментов и их обработчики (этап 1: read-only).

Имена — без префикса сервера: OpenCode сам группирует их как
``tools.xskill.<tool>`` (Code Mode) / ``xskill_<tool>`` (native).

Обработчики возвращают текст; ошибки бросают ``ToolError`` (человекочитаемое
сообщение, без traceback и секретов). Все ответы ограничиваются по размеру.
"""
from __future__ import annotations

import json
import logging
from typing import Any, Callable

from xskill.mcp.backend import (
    MAX_DESC_CHARS,
    MAX_INTENT_CHARS,
    MAX_SNIPPET_CHARS,
    MAX_SUMMARY_CHARS,
    MAX_TOOL_TEXT_CHARS,
    TeamAccess,
    build_stats,
    build_status,
    local_atom_read,
    local_atom_search,
    local_skill_search,
    local_traj_cards,
    local_traj_read,
    local_traj_search,
    read_local_skill_doc,
    resolve_local_skill,
)

logger = logging.getLogger("xskill.mcp.tools")


class ToolError(Exception):
    """Ожидаемая ошибка инструмента — превращается в isError-ответ."""


# ═══════════════════════════════════════════════════════════════
# Валидация аргументов
# ═══════════════════════════════════════════════════════════════


def _req_str(args: dict, key: str, *, max_len: int = 500) -> str:
    val = args.get(key)
    if not isinstance(val, str) or not val.strip():
        raise ToolError(f"аргумент '{key}' обязателен (непустая строка)")
    return val.strip()[:max_len]


def _opt_str(args: dict, key: str, *, max_len: int = 200) -> str:
    val = args.get(key)
    if val is None:
        return ""
    if not isinstance(val, str):
        raise ToolError(f"аргумент '{key}' должен быть строкой")
    return val.strip()[:max_len]


def _opt_int(
    args: dict, key: str, *, default: int, minimum: int, maximum: int,
) -> int:
    val = args.get(key, default)
    if val is None:
        return default
    if isinstance(val, bool) or not isinstance(val, (int, float, str)):
        raise ToolError(f"аргумент '{key}' должен быть числом")
    try:
        val = int(val)
    except (TypeError, ValueError):
        raise ToolError(f"аргумент '{key}' должен быть целым числом") from None
    return max(minimum, min(maximum, val))


def _opt_bool(args: dict, key: str, *, default: bool = False) -> bool:
    val = args.get(key, default)
    if isinstance(val, str):
        return val.strip().lower() in ("1", "true", "yes", "on")
    return bool(val)


def _opt_ids(args: dict, key: str, *, limit: int = 8) -> list[str]:
    val = args.get(key)
    if val is None:
        raise ToolError(f"аргумент '{key}' обязателен (список id)")
    if isinstance(val, str):
        items = [part for part in val.replace(",", " ").split() if part]
    elif isinstance(val, list):
        items = [str(item).strip() for item in val if str(item).strip()]
    else:
        raise ToolError(f"аргумент '{key}' должен быть списком строк")
    if not items:
        raise ToolError(f"аргумент '{key}' пуст")
    if len(items) > limit:
        raise ToolError(f"аргумент '{key}': максимум {limit} элементов")
    return items


def _safe_id(value: str, key: str) -> str:
    from xskill.traj_read import is_safe_read_id

    if not is_safe_read_id(value):
        raise ToolError(f"аргумент '{key}' содержит недопустимые символы")
    return value


def _opt_offset(args: dict, key: str) -> int | None:
    val = args.get(key)
    if val is None or val == "":
        return None
    if isinstance(val, bool) or not isinstance(val, (int, float, str)):
        raise ToolError(f"аргумент '{key}' должен быть целым числом")
    num = int(val)
    if num < 1:
        raise ToolError(f"аргумент '{key}' должен быть >= 1")
    return num


# ═══════════════════════════════════════════════════════════════
# Форматирование
# ═══════════════════════════════════════════════════════════════


def _fmt_json(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, default=str)


def _truncate(text: str, limit: int = MAX_TOOL_TEXT_CHARS) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n… [обрезано: {len(text)} → {limit} символов]"


def _render_read_payload(payload: dict, kind: str) -> str:
    """Текст окна чтения траектории/атома (заголовок + исходник по строкам)."""
    lines = [
        f"{ 'Атом' if kind == 'atom' else 'Траектория' }: "
        f"{payload.get('atom_id') or payload.get('traj_id') or '(без id)'}"
        f" (пользователь: {payload.get('user') or '-'})",
    ]
    if kind == "atom":
        if payload.get("intent"):
            lines.append(f"Намерение: {str(payload['intent'])[:MAX_INTENT_CHARS]}")
        if payload.get("summary"):
            lines.append(f"Кратко: {str(payload['summary'])[:MAX_SUMMARY_CHARS]}")
        if payload.get("traj_id"):
            lines.append(f"Траектория: {payload['traj_id']}")
    lines.append(
        f"Строки L{payload.get('offset_start')}-L{payload.get('offset_end')} "
        f"(всего L{payload.get('total_start')}-L{payload.get('total_end')}, "
        f"{payload.get('total_lines')} строк)"
    )
    if payload.get("truncated"):
        lines.append(
            "⚠ окно обрезано — продолжение: вызовите с offset_start="
            f"{payload.get('offset_end')}"
        )
    lines.append("---")
    lines.append(str(payload.get("text") or ""))
    return "\n".join(lines)


def _render_skill_doc(doc: dict, max_chars: int) -> str:
    content = str(doc.get("content") or "")
    truncated = bool(doc.get("truncated"))
    if len(content) > max_chars:
        content = content[:max_chars]
        truncated = True
    header = [f"Навык: {doc.get('display_name') or doc.get('name')} ({doc.get('source')})"]
    if doc.get("description"):
        header.append(f"Описание: {str(doc['description'])[:MAX_DESC_CHARS]}")
    files = doc.get("files") or []
    if files:
        shown = ", ".join(files[:50]) + ("…" if len(files) > 50 else "")
        header.append(f"Файлы: {shown}")
    if truncated:
        header.append("⚠ содержимое обрезано (слишком большое)")
    return "\n".join(header) + "\n---\n" + content


# ═══════════════════════════════════════════════════════════════
# Обработчики
# ═══════════════════════════════════════════════════════════════


def _handle_status(args: dict) -> str:
    return _fmt_json(build_status())


def _handle_search_skills(args: dict) -> str:
    query = _req_str(args, "query", max_len=300)
    top_k = _opt_int(args, "top_k", default=5, minimum=1, maximum=10)
    scope = (_opt_str(args, "scope", max_len=10) or "auto").lower()
    if scope not in ("auto", "local", "team"):
        raise ToolError("scope может быть только auto | local | team")

    results: list[dict] = []
    warnings: list[str] = []
    used: str | None = None

    if scope in ("auto", "team"):
        ta = TeamAccess()
        if not ta.configured:
            if scope == "team":
                raise ToolError(
                    "нет подключения к team server — выполните "
                    "`xskill connect <host> --token <t>` или используйте scope=local",
                )
            warnings.append("нет подключения к team server — ищу локально")
        else:
            resp = ta.skill_hub_search(query, top_k)
            if resp["ok"]:
                used = "team"
                data = resp["data"]
                for item in data.get("results") or []:
                    if not isinstance(item, dict):
                        continue
                    results.append({
                        "name": item.get("display_name") or item.get("skill_id"),
                        "skill_id": item.get("skill_id"),
                        "description": str(item.get("description") or "")[:MAX_DESC_CHARS],
                        "source": item.get("source"),
                        "ux_avg": item.get("ux_avg"),
                    })
                meta = data.get("meta") or {}
                if meta.get("corpus_empty"):
                    warnings.append("в SkillHub пока нет навыков (база пуста)")
                if meta.get("degraded_to_bm25"):
                    warnings.append("семантический поиск недоступен — откат на BM25")
            else:
                if scope == "team":
                    raise ToolError(resp["error"])
                warnings.append(f"team server недоступен ({resp['error']}) — ищу локально")

    if used is None:
        used = "local"
        hits, mode = local_skill_search(query, top_k)
        for hit in hits:
            results.append({
                "name": hit.get("name"),
                "description": str(hit.get("description") or "")[:MAX_DESC_CHARS],
                "score": hit.get("score"),
                "source": "local",
                "mode": mode,
            })
        if not hits:
            warnings.append("в локальной библиотеке совпадений нет")

    return _fmt_json({
        "query": query,
        "scope_used": used,
        "count": len(results),
        "results": results,
        "warnings": warnings,
        "hint": "читайте выбранный навык: skill_read(skill=<skill_id или имя>)",
    })


def _handle_skill_read(args: dict) -> str:
    skill = _req_str(args, "skill", max_len=200)
    if (skill in {".", ".."} or "\x00" in skill
            or "/" in skill or "\\" in skill):
        raise ToolError("аргумент 'skill' должен быть именем навыка (без путей)")
    max_chars = _opt_int(
        args, "max_chars", default=60_000, minimum=1_000, maximum=131_072,
    )

    local_dir = resolve_local_skill(skill)
    if local_dir is not None:
        try:
            doc = read_local_skill_doc(local_dir)
        except OSError as exc:
            raise ToolError(f"локальный навык не читается: {type(exc).__name__}") from None
        return _truncate(_render_skill_doc(doc, max_chars))

    ta = TeamAccess()
    if not ta.configured:
        raise ToolError(
            f"навык '{skill}' не найден в локальной библиотеке и нет подключения "
            "к team server (xskill connect)"
        )
    resp = ta.skill_document(skill)
    if not resp["ok"]:
        raise ToolError(
            f"навык '{skill}' не найден: {resp['error']}. "
            "Проверьте написание через search_skills; статические навыки "
            "OpenCode (не из библиотеки xskill) читаются штатным skill-тулом."
        )

    data = resp["data"]
    doc = {
        "name": data.get("name"),
        "display_name": data.get("display_name"),
        "description": data.get("description"),
        "source": f"team:{data.get('source')}",
        "content": data.get("content") or "",
        "files": data.get("files") or [],
        "truncated": data.get("truncated"),
    }
    return _truncate(_render_skill_doc(doc, max_chars))


def _handle_traj_search(args: dict) -> str:
    query = _req_str(args, "query", max_len=300)
    top_k = _opt_int(args, "top_k", default=10, minimum=1, maximum=30)
    page = _opt_int(args, "page", default=1, minimum=1, maximum=200)
    cards = _opt_bool(args, "cards")
    names = _opt_str(args, "names")

    warnings: list[str] = []
    ta = TeamAccess()
    if ta.configured:
        resp = ta.trajectories_search(
            query=query, limit=top_k, page=page, cards=cards, names=names,
        )
        if resp["ok"]:
            data = resp["data"]
            if cards:
                return _truncate(str(data.get("text") or ""))
            rows = [
                {k: v for k, v in row.items() if k != "context"}
                for row in (data.get("results") or []) if isinstance(row, dict)
            ]
            return _fmt_json({
                "query": query,
                "scope_used": "team",
                "count": data.get("count", len(rows)),
                "results": rows,
                "meta": data.get("meta") or {},
                "warnings": warnings,
            })
        warnings.append(f"team server недоступен ({resp['error']}) — ищу локально")

    # локальный поиск (клиентские мост-сессии / standalone)
    if cards:
        listed = local_traj_search(query, top_k=min(top_k, 8), page=1)
        ids = [str(r.get("traj_id")) for r in listed["results"] if r.get("traj_id")]
        text = local_traj_cards(ids) if ids else "Совпадений нет."
        return _truncate(text)
    listed = local_traj_search(query, top_k, page)
    return _fmt_json({
        "query": query,
        "scope_used": "local",
        "count": len(listed["results"]),
        "results": listed["results"],
        "meta": {"total": listed["total"], "page": page,
                 "page_size": listed["page_size"]},
        "warnings": warnings,
    })


def _handle_traj_cards(args: dict) -> str:
    ids = _opt_ids(args, "ids", limit=8)
    names = _opt_str(args, "names")
    ta = TeamAccess()
    if ta.configured:
        resp = ta.trajectories_search(query="", limit=8, page=1, cards=True, names=names, ids=ids)
        if resp["ok"]:
            return _truncate(str(resp["data"].get("text") or ""))
    return _truncate(local_traj_cards(ids))


def _handle_traj_read(args: dict) -> str:
    traj_id = _safe_id(_req_str(args, "traj_id", max_len=120), "traj_id")
    offset_start = _opt_offset(args, "offset_start")
    offset_end = _opt_offset(args, "offset_end")
    names = _opt_str(args, "names")

    ta = TeamAccess()
    if ta.configured:
        resp = ta.trajectories_read(
            traj_id, offset_start=offset_start, offset_end=offset_end, names=names,
        )
        if resp["ok"]:
            payload = (resp["data"].get("result") or {})
            return _truncate(_render_read_payload(payload, "traj"))
        if "запрещено сервером" in str(resp["error"]):
            raise ToolError(resp["error"])
    payload = local_traj_read(
        traj_id, offset_start=offset_start, offset_end=offset_end,
    )
    if payload is None:
        raise ToolError(
            f"траектория '{traj_id}' не найдена (локально и на team server)"
        )
    return _truncate(_render_read_payload(payload, "traj"))


def _handle_atom_search(args: dict) -> str:
    query = _req_str(args, "query", max_len=300)
    top_k = _opt_int(args, "top_k", default=5, minimum=1, maximum=20)
    names = _opt_str(args, "names")

    warnings: list[str] = []
    ta = TeamAccess()
    if ta.configured:
        resp = ta.atoms_search(query, top_k, names)
        if resp["ok"]:
            data = resp["data"]
            rows = []
            for item in data.get("results") or []:
                if not isinstance(item, dict):
                    continue
                rows.append({
                    "atom_id": item.get("atom_id"),
                    "traj_id": item.get("traj_id"),
                    "intent": str(item.get("intent") or "")[:MAX_INTENT_CHARS],
                    "summary": str(item.get("summary") or "")[:MAX_SUMMARY_CHARS],
                    "offset_start": item.get("offset_start"),
                    "offset_end": item.get("offset_end"),
                    "score": item.get("score"),
                    "used_skills": item.get("used_skills") or [],
                })
            return _fmt_json({
                "query": query,
                "scope_used": "team",
                "count": len(rows),
                "results": rows,
                "meta": data.get("meta") or {},
                "warnings": warnings,
                "hint": "читать фрагмент: atom_read(atom_id=...)",
            })
        warnings.append(f"team server недоступен ({resp['error']}) — ищу локально")

    rows = []
    for item in local_atom_search(query, top_k):
        if not isinstance(item, dict):
            continue
        rows.append({
            "atom_id": item.get("atom_id"),
            "traj_id": item.get("traj_id"),
            "intent": str(item.get("intent") or "")[:MAX_INTENT_CHARS],
            "summary": str(item.get("summary") or "")[:MAX_SUMMARY_CHARS],
            "offset_start": item.get("offset_start"),
            "offset_end": item.get("offset_end"),
            "score": item.get("score"),
            "used_skills": item.get("used_skills") or [],
            "source": "local",
        })
    return _fmt_json({
        "query": query,
        "scope_used": "local",
        "count": len(rows),
        "results": rows,
        "warnings": warnings,
        "hint": "читать фрагмент: atom_read(atom_id=...)",
    })


def _handle_atom_read(args: dict) -> str:
    atom_id = _safe_id(_req_str(args, "atom_id", max_len=120), "atom_id")
    offset_start = _opt_offset(args, "offset_start")
    offset_end = _opt_offset(args, "offset_end")
    names = _opt_str(args, "names")

    ta = TeamAccess()
    if ta.configured:
        resp = ta.atoms_read(
            atom_id, offset_start=offset_start, offset_end=offset_end, names=names,
        )
        if resp["ok"]:
            payload = (resp["data"].get("result") or {})
            return _truncate(_render_read_payload(payload, "atom"))
        if "запрещено сервером" in str(resp["error"]):
            raise ToolError(resp["error"])
    payload = local_atom_read(
        atom_id, offset_start=offset_start, offset_end=offset_end,
    )
    if payload is None:
        raise ToolError(
            f"атом '{atom_id}' не найден (локально и на team server)"
        )
    return _truncate(_render_read_payload(payload, "atom"))


def _handle_stats(args: dict) -> str:
    return _fmt_json(build_stats())


def _handle_dashboard_link(args: dict) -> str:
    ta = TeamAccess()
    if not ta.configured:
        raise ToolError("нет подключения к team server (xskill connect)")
    resp = ta.dashboard_link()
    if not resp["ok"]:
        raise ToolError(f"не удалось получить ссылку дашборда: {resp['error']}")
    data = resp["data"]
    url = f"{ta.server_url.rstrip('/')}{data.get('path') or ''}"
    return _fmt_json({
        "user": data.get("user"),
        "url": url,
        "note": (
            "одноразовая ссылка входа в дашборд xskill; секрет — не логируйте "
            "и не публикуйте"
        ),
    })


_HANDLERS: dict[str, Callable[[dict], str]] = {
    "status": _handle_status,
    "search_skills": _handle_search_skills,
    "skill_read": _handle_skill_read,
    "traj_search": _handle_traj_search,
    "traj_cards": _handle_traj_cards,
    "traj_read": _handle_traj_read,
    "atom_search": _handle_atom_search,
    "atom_read": _handle_atom_read,
    "stats": _handle_stats,
    "dashboard_link": _handle_dashboard_link,
}


def call_tool(name: str, arguments: Any) -> tuple[str, bool]:
    """Диспетчер tools/call → (text, isError). Никогда не бросает наружу."""
    handler = _HANDLERS.get(str(name or ""))
    if handler is None:
        return f"неизвестный инструмент: {name}", True
    if not isinstance(arguments, dict):
        arguments = {}
    try:
        return handler(arguments), False
    except ToolError as exc:
        return f"error: {exc}", True
    except Exception as exc:  # noqa: BLE001 — внутренний сбой не роняет сервер
        logger.exception("tool %s failed", name)
        return f"error: внутренний сбой инструмента ({type(exc).__name__})", True


# ═══════════════════════════════════════════════════════════════
# Определения инструментов (tools/list)
# ═══════════════════════════════════════════════════════════════


def _obj(properties: dict, required: list[str] | None = None) -> dict:
    schema: dict[str, Any] = {
        "type": "object",
        "properties": properties,
        "additionalProperties": False,
    }
    if required:
        schema["required"] = required
    return schema


TOOL_DEFINITIONS: list[dict] = [
    {
        "name": "status",
        "description": (
            "Состояние xskill: роль (client/server/standalone), версия, "
            "подключение к team server, connect-демон, privacy-режим. "
            "Вызывайте первым при неполадках."
        ),
        "inputSchema": _obj({}),
    },
    {
        "name": "search_skills",
        "description": (
            "Поиск по библиотеке навыков (локальной и командной SkillHub) "
            "по задаче. Возвращает список {name, description, skill_id}. "
            "Затем прочитайте подходящий навык через skill_read."
        ),
        "inputSchema": _obj({
            "query": {"type": "string", "description": "Поисковый запрос (ключевые слова задачи)"},
            "top_k": {"type": "integer", "minimum": 1, "maximum": 10, "default": 5},
            "scope": {
                "type": "string",
                "enum": ["auto", "local", "team"],
                "default": "auto",
                "description": (
                    "auto — по режиму развёртывания; local — только локальная "
                    "библиотека; team — только team server"
                ),
            },
        }, ["query"]),
    },
    {
        "name": "skill_read",
        "description": (
            "Полный текст SKILL.md навыка по имени/id (локальная библиотека "
            "или team server). Обязательный шаг перед применением найденного "
            "навыка: сначала этот инструмент, потом следуйте инструкции."
        ),
        "inputSchema": _obj({
            "skill": {
                "type": "string",
                "description": "Имя навыка, display_name или skill_id из search_skills",
            },
            "max_chars": {
                "type": "integer", "minimum": 1000, "maximum": 131072, "default": 60000,
                "description": "Максимум символов текста навыка в ответе",
            },
        }, ["skill"]),
    },
    {
        "name": "traj_search",
        "description": (
            "Поиск по прошлым сессиям команды (коллективная память): как "
            "решали похожую задачу. Возвращает traj_id/snippet; полный текст — "
            "через traj_read или cards."
        ),
        "inputSchema": _obj({
            "query": {"type": "string", "description": "Поисковый запрос"},
            "top_k": {"type": "integer", "minimum": 1, "maximum": 30, "default": 10},
            "page": {"type": "integer", "minimum": 1, "default": 1},
            "cards": {
                "type": "boolean", "default": False,
                "description": "Вернуть карточки траекторий (текст) вместо списка",
            },
            "names": {
                "type": "string",
                "description": "Отбор по табельным номерам через запятую (team)",
            },
        }, ["query"]),
    },
    {
        "name": "traj_cards",
        "description": (
            "Карточки траекторий по списку traj_id (до 8) — краткий индекс "
            "содержимого сессий."
        ),
        "inputSchema": _obj({
            "ids": {
                "type": "array", "items": {"type": "string"}, "maxItems": 8,
                "description": "Список traj_id (или строка через запятую)",
            },
            "names": {"type": "string", "description": "Отбор по табельным номерам"},
        }, ["ids"]),
    },
    {
        "name": "traj_read",
        "description": (
            "Читать исходный текст траектории построчно (диапазон L_start–L_end). "
            "Если на сервере allow_read_others=false — читать можно только свои "
            "траектории."
        ),
        "inputSchema": _obj({
            "traj_id": {"type": "string", "description": "ID траектории"},
            "offset_start": {"type": "integer", "minimum": 1, "description": "Первая строка (с 1)"},
            "offset_end": {"type": "integer", "minimum": 1, "description": "Последняя строка"},
            "names": {"type": "string", "description": "Отбор по табельным номерам"},
        }, ["traj_id"]),
    },
    {
        "name": "atom_search",
        "description": (
            "Поиск атомов (атомарных задач, извлечённых из траекторий) по "
            "намерению/краткому описанию; на team server — гибрид векторного "
            "и BM25 поиска."
        ),
        "inputSchema": _obj({
            "query": {"type": "string", "description": "Поисковый запрос"},
            "top_k": {"type": "integer", "minimum": 1, "maximum": 20, "default": 5},
            "names": {"type": "string", "description": "Отбор по табельным номерам"},
        }, ["query"]),
    },
    {
        "name": "atom_read",
        "description": (
            "Читать фрагмент исходной траектории, соответствующий атому "
            "(диапазон строк атома)."
        ),
        "inputSchema": _obj({
            "atom_id": {"type": "string", "description": "ID атома"},
            "offset_start": {"type": "integer", "minimum": 1},
            "offset_end": {"type": "integer", "minimum": 1},
            "names": {"type": "string", "description": "Отбор по табельным номерам"},
        }, ["atom_id"]),
    },
    {
        "name": "stats",
        "description": (
            "Локальная статистика токенов/стоимости xskill (registry.db): "
            "итоги, разбивка по шагам и моделям."
        ),
        "inputSchema": _obj({}),
    },
    {
        "name": "dashboard_link",
        "description": (
            "Одноразовая ссылка входа в дашборд team server xskill. Ссылка — "
            "секрет: не логируйте и не пересылайте третьим лицам."
        ),
        "inputSchema": _obj({}),
    },
]
