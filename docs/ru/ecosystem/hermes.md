> 🌐 Перевод с китайского (оригинал: [hermes.md](../../ecosystem/hermes.md)). Машинный перевод может быть неточным; при расхождениях верьте оригиналу.

# Hermes: поверхность интеграции

> [`hermes-agent`](https://github.com/collinear-ai) от Nous Research (Python, две формы — CLI + Gateway).
>
> **Версия на этой машине: `Hermes Agent v0.9.0 (2026.4.13)`**, исходники `~/hermes-agent/` (форк собственной работы пользователя), бинарник `~/.local/bin/hermes`, данные `~/.hermes/`. Все факты подтверждены двойной проверкой: по исходному коду на этой машине + по локальным данным.

## 1. Контекст: уникальное положение Hermes

Hermes — не IDE coding agent, а **гибрид «personal agent для нескольких платформ» + «harness для RL-обучения»**:

- **Много входов**: cli / weixin / discord / whatsapp / telegram / acp_adapter могут поднимать сессию, а сохраняется всё в один общий корень данных.
- **Поддержка обучения**: в репозитории уже есть инфраструктура RL-обучения — `environments/hermes_swe_env/`, `batch_runner.py`, `rl_cli.py`, `trajectory_compressor.py` и др. — таков бэкграунд Nous в обучении; интеграции xskill нужна только часть обычных «пользовательских сессий».

По дизайну ближе всего к Claude Code (вызов skill slash-командой + ленивая загрузка через инструмент skill_view), но **нет понятия cwd** (это не агент внутри проекта), **загрузка skill только в 2 tier'а** (локальные + внешние только для чтения), **двойная запись в JSONL + SQLite** (этот пункт **расходится с прежними данными survey** — описанное в survey «пишет `trajectory_samples.jsonl` в cwd, opt-in» является *поведением training batch_runner*; обычные сессии пишут в `~/.hermes/sessions/` + `~/.hermes/state.db`).

## 2. Механизм загрузки skill

### 2.1 Каталог загрузки (источники: `hermes_constants.py` + `agent/skill_utils.py:174-235`)

| Уровень | Путь | Запись | Примечание |
|---|---|---|---|
| **Local** | `<HERMES_HOME>/skills/` (по умолчанию `~/.hermes/skills/`) | ✅ | Основной каталог skill; агент создаёт свои skill здесь |
| **External** | каталоги, перечисленные в `skills.external_dirs: [...]` в `config.yaml` | ❌ только чтение | Может быть несколько; при одинаковых именах побеждает local |
| **Optional** | `<HERMES_HOME>/optional-skills/` или env `HERMES_OPTIONAL_SKILLS` | ❌ | Дополнительные bundles skill, установленные менеджером пакетов |

Фактически всего **2 tier'а** (writable local + read-only external). При одинаковых именах побеждает local (`get_all_skills_dirs()` ставит local на первое место).

**Поддерживается вложенность по категориям**: `~/.hermes/skills/<category>/<name>/SKILL.md`. Категории, проверенные на этой машине (`ls ~/.hermes/skills/`):

```
apple, autonomous-ai-agents, creative, data-science, devops, diagramming,
dogfood, domain, email, feeds, ...
```

Когда xskill записывает skill, можно писать плоско — `~/.hermes/skills/<name>/` — или с категорией — `~/.hermes/skills/distilled/<name>/`; оба варианта распознаются.

### 2.2 Инструмент чтения skill

У Hermes **есть выделенный инструмент**, в отличие от OpenCode/OpenClaw, где используется только XML-инъекция:

| Способ вызова | Точка входа |
|---|---|
| Slash-команда | `/skill-name` (при user_invocable=true) |
| Инструмент модели | `skill_view(name="...", file_path="<path>")` — ленивое чтение подфайлов skill |
| Метаданные skill | при запуске `name + description` внедряются в системный промпт, а body модель активно вытягивает через `skill_view` |

При внедрении добавляется **конфигурационный блок per-skill** (`_inject_skill_config()` в `agent/skill_commands.py:82`):

```
[Skill config: image-lab]
endpoint: ...
model: ...
[Skill has supporting files you can load with the skill_view tool: ...]
```

Это уникальное для Hermes *внедрение динамических параметров* — `skills.entries.<name>.{env, apiKey, config}` запихиваются в промпт в момент его формирования.

### 2.3 Frontmatter

Специфичные для Hermes поля (уже обобщены в survey):

```yaml
---
name: my-skill
description: ...
version: "1.0"                  # опционально
license: MIT                    # опционально
platforms: ["linux", "darwin"]  # опционально; отсечение по ОС
compatibility:                  # опционально; совместимость с моделью/версией
  hermes: ">=0.9.0"
metadata:
  hermes:
    tags: ["productivity"]
    related_skills: ["other-skill"]
    config:                     # схема конфига (рендерится через _inject_skill_config)
      api_key: { type: string, required: true }
---
```

Для xskill достаточно записать минимальный `name + description`; специфичные для hermes поля выводить не обязательно.

### 2.4 Самостоятельное управление skill (прямое пересечение с xskill)

`tools/skill_manager_tool.py` предоставляет 6 действий — `create / edit / patch / delete / write_file / remove_file`, — **позволяя агенту hermes самому писать собственную библиотеку skill**. Кроме того, у Hermes есть встроенный `skills_guard.py` для security-сканирования.

Что это значит для xskill: **пересечение функциональности**. Hermes сам по себе занимаетесь тем, чтобы «агент осваивал успешный опыт в skill», но триггер — «модель решает сама»; у xskill триггер — «фоновое сканирование истории с автоматической дистилляцией». Оба пути пишут в `~/.hermes/skills/`, поэтому **возможно взаимное перезаписывание**. При интеграции рекомендуется xskill использовать отдельный подкаталог (например, `~/.hermes/skills/xskill-distilled/<name>/`), чтобы избежать конфликтов имён.

## 3. Механизм приёма trajectory

### 3.1 Двойная запись: JSONL + SQLite (текущее состояние v0.9.0)

Проверено на этой машине: mtime двух путей обновляются одновременно (один и тот же момент — `1778516838`):

```
~/.hermes/sessions/<YYYYMMDD_HHMMSS>_<xxxxxxxx>.jsonl    ← последние 8 символов имени файла = префикс sessionId
~/.hermes/state.db                                         ← SQLite, schema_version=6
~/.hermes/state.db-{shm,wal}                              ← режим WAL
```

В шапке файла `hermes_state.py` прямо сказано:

> Provides persistent session storage with FTS5 full-text search, **replacing the per-session JSONL file approach**.

— то есть **SQLite — новое основное хранилище, а JSONL — legacy-путь / совместимость с экспортом**, но текущая версия пишет в оба сразу. Поле `message_count` в локальной db показывает **216 сессий × 2135 сообщений** — это данные продакшн-уровня.

### 3.2 Схема SQLite (рекомендуемый источник приёма)

Таблица `sessions` (ключевые колонки):

```
id TEXT PRIMARY KEY                       ← id сессии
source TEXT NOT NULL                      ← cli / telegram / discord / weixin / ...
user_id TEXT
model TEXT
model_config TEXT (JSON)
system_prompt TEXT
parent_session_id TEXT                    ← дерево сессий (ветвление при compaction)
started_at REAL                           ← epoch seconds, float
ended_at REAL
end_reason TEXT
message_count INTEGER
tool_call_count INTEGER
input_tokens / output_tokens / cache_read_tokens / cache_write_tokens / reasoning_tokens
billing_provider / billing_base_url / billing_mode
estimated_cost_usd / actual_cost_usd / cost_status / cost_source / pricing_version
title TEXT (уникальный индекс, может быть пустым)
```

Плюс таблица `messages` и виртуальная таблица FTS5 `messages_fts` (полнотекстовый поиск).

**Важно: поля cwd нет.** Hermes не привязан к проекту; если xskill нужно «разбиение по корзинам», можно разбивать по `source` (вход точки платформы).

### 3.3 Схема JSONL (путь совместимости)

Первая строка файла:

```json
{"role": "session_meta",
 "tools": [/* полный массив спецификаций инструментов, может быть на сотни КБ */],
 "model": "deepseek-v4-pro",
 "platform": "weixin",
 "timestamp": "2026-05-11T20:31:08.015498"}
```

Последующие строки (стандартный стиль сообщений OpenAI ChatCompletion):

```
{role: "user", content, timestamp}
{role: "assistant", content, reasoning, finish_reason, tool_calls?, timestamp}
{role: "tool", content, tool_call_id, timestamp}
```

**Особенности**:
- **Нет поля sessionId**: его необходимо разбирать из суффикса имени файла (`<YYYYMMDD_HHMMSS>_<8-char>.jsonl` → префикс sessionId) либо объединять (join) с `sessions.id` в SQLite (внимание: в SQLite лежит полный id, а в имени файла JSONL — только префикс).
- **Массив `tools` в первой строке огромен** (на этой машине 39KB); внутри — все схемы инструментов, видимые модели. xskill может его игнорировать — для дистилляции trajectory сами спецификации инструментов не нужны.
- Нет cwd / workspaceDir.

### 3.4 Характеристики записи

JSONL: стандартный append; дружелюбно к inotify (**но mtime на обеих сторонах обновляется синхронно** — при инкрементальном детекте по mtime xskill нужно выбрать один источник истины).

SQLite: режим WAL («WAL mode for concurrent readers + one writer», `hermes_state.py:9`).

### 3.5 Рекомендуемый источник приёма: SQLite

Причины:
- основное хранилище (прямо указано в комментарии шапки файла);
- все структурированные поля на месте: token/cost/source;
- не нужно разбирать sessionId из имени файла;
- FTS5 опционально используется как grep.

Приём xskill идёт через cursor polling по SQLite (та же схема, что и у OpenCode: `SELECT WHERE ended_at IS NOT NULL AND ended_at > :last_seen` или `started_at > :last_seen` — выбрать одну из двух стратегий).

### 3.6 Что такое `request_dump_*.json`

В локальном `~/.hermes/sessions/` лежат также файлы `request_dump_<sid>_<ts>.json` — это полный дамп единичного LLM-запроса для отладки, а **не trajectory**. При glob'ировании xskill их нужно исключать.

### 3.7 Специальные пути для обучения trajectory (старый источник данных survey)

Корень репозитория `~/.hermes-agent/` — это не оно; дело в том, что при запуске обучения через `batch_runner.py` внутри репозитория `~/hermes-agent/` файлы `trajectory_samples.jsonl` и `failed_trajectories.jsonl` пишутся **в CWD**, а включается это флагом `--save_trajectories` (opt-in). Это поведение *сборщика RL-обучения* — со записью personal-agent сессий на диск это **совсем разные пути**. Survey описывает первый вариант; интеграции xskill нужен только второй (сессии personal-agent).

## 4. Дизайн интеграции xskill

### 4.1 Сторона установки

```
target: <HERMES_HOME>/skills/xskill-distilled/<name>/SKILL.md   ← symlink на исходник xskill
```

Подкаталог `xskill-distilled/` используется для изоляции от пространства записи собственного `skill_manager_tool` у hermes, чтобы избежать конфликтов имён. Hermes поддерживает вложенность по категориям.

`external_dirs` не пишем — это read-only пути, настраиваемые пользователем вручную в `config.yaml`; они не зона ответственности xskill.

Переопределение через env: и приём, и установка уважают `HERMES_HOME`:

```python
hermes_home = Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes")
```

### 4.2 Сторона приёма (основной путь — SQLite)

```python
src/xskill/adapters.py
  + _adapt_hermes_sqlite(db_path, session_id) -> AdaptedTraj
      # открывать через sqlite3 из stdlib только для чтения
      # SELECT * FROM sessions WHERE id=?; взять source, model, started_at, end_reason
      # SELECT * FROM messages WHERE session_id=? ORDER BY ...; собрать timeline по role/content/tool_call_*
      # cwd нет — поле 'cwd' оставить пустым или заполнить 'hermes-agent'
      # поле source использовать как замену 'project_root' для разбиения по корзинам
```

watcher: как и у OpenCode, cursor polling — следим за монотонным продвижением `sessions.ended_at` или `sessions.started_at`.

### 4.3 Инкремент спеки KNOWN_ECOSYSTEMS

```python
{
    "id": "hermes",
    "source_kind": "sqlite",
    "source_path_resolver": lambda home: home / ".hermes" / "state.db",
    "home_env_override": "HERMES_HOME",
    "bridge": "hermes_sqlite",
}
```

`detect_known_ecosystems()` регистрирует Hermes при обнаружении `~/.hermes/state.db` (**это надёжнее детекта по JSONL**, поскольку JSONL — legacy).

### 4.4 Что не требуется

- **Не нужно трогать JSONL**: SQLite — основное хранилище; JSONL — избыточная двойная запись.
- **Не нужно искать cwd обходным путём**: у Hermes нет понятия cwd; сторона дистилляции xskill должна это учитывать (алгоритм дистилляции не должен жёстко зависеть от измерения cwd).
- **Не нужно конкурировать с skill_manager_tool**: достаточно изоляции через отдельный подкаталог `~/.hermes/skills/xskill-distilled/`.

## 5. Различия платформ

| ОС | `HERMES_HOME` по умолчанию | Примечание |
|---|---|---|
| Linux | `$HOME/.hermes/` | проверено на этой машине ✅ |
| macOS | `$HOME/.hermes/` | POSIX, как в Linux |
| Windows | `%USERPROFILE%\.hermes\` | `Path.home()` на Win возвращает `%USERPROFILE%`; в profile-режиме разделители путей нужно конвертировать; не проверялось |

Переменные окружения:

| Переменная | Влияние |
|---|---|
| `HERMES_HOME` | Полностью переопределяет корень home (может указывать на `/opt/data` в Docker) |
| `HERMES_OPTIONAL_SKILLS` | Переопределяет каталог optional-skills |

**Profile-режим**: `HERMES_HOME=<root>/profiles/<name>` допускает сосуществование нескольких профилей (`hermes_constants.py:29-46`), где `<root>` — истинный корень. При детекте xskill должен уважать env и не хардкодить `~/.hermes`.

## 6. Известные подводные камни

1. **Риск рассинхронизации двойной записи JSONL и SQLite**: запись производится двумя отдельными операциями (в разных транзакциях), в крайних случаях (крах) данные могут оказаться с одной стороны и отсутствовать с другой. Приём xskill из SQLite не затрагивается, но если кто-то примет решение идти по пути JSONL — нужно это учитывать.
2. **Строка `session_meta` огромна**: на этой машине первая строка — 39KB (с полным массивом спецификаций инструментов). Для xskill разбор одиночной строки через `json.loads` — ок, но bash-инструменты grep/head/tail обрежут её.
3. **Нет cwd**: если алгоритм дистилляции xskill использует cwd для «разбиения по проектам», его нужно понизить до разбиения по `source` (входная точка платформы).
4. **`request_dump_*.json` валяются в каталоге sessions/**: glob не должен быть `*.json`; обязательно `<YYYYMMDD>_<HHMMSS>_<hex>.jsonl`.
5. **Конфликты имён с `skill_manager_tool`**: собственный агент Hermes может создать skill с тем же именем. xskill изолируется подкаталогом.
6. **`schema_version=6` всё ещё развивается**: в `hermes_state.py:273` видны следы миграций v3 → v6; в будущем возможны обновления. Код приёма читать строго по полям; при отсутствии поля — raise.
7. **Write-lock SQLite**: в режиме WAL Hermes безопасен для конкурентного чтения/записи; приём xskill обязан использовать `mode=ro&immutable=1`, чтобы не заблокировать его по ошибке.

## 7. План приёмки

Согласно правилу 2 из `CLAUDE.md`, «E2E интеграционный тест»:

1. Запустить `xskill serve`, убедиться в логе «detected hermes at ~/.hermes/state.db (schema v6, 216 sessions)».
2. Через любую платформу (cli / weixin / discord) провести несколько раундов диалога с hermes, чтобы SQLite + JSONL обновились инкрементально.
3. Дождаться, пока cursor poller xskill их подхватит → дистилляция → запись skill в `~/.xskill/skill/<name>/`.
4. Проверить, что symlink `~/.hermes/skills/xskill-distilled/<name>/` успешно создан.
5. Перезапустить hermes или вызвать `/reload_skills` (если есть), запустить `hermes`, а затем slash-командой `/<name>` активировать этот skill.
6. Проверить, что метаданные этого skill внедрены в системный промпт; модель может вытянуть body через `skill_view(name=<name>)`.
7. Canary-путь: после переключения symlink target staging → `.canary/<name>/` в следующей сессии hermes видит новую версию.








