> 🌐 Перевод с китайского (оригинал: [../dev-plan/adapter-research.md](../dev-plan/adapter-research.md)). Машинный перевод может быть неточным; при расхождениях верьте оригиналу.

# Исследование адаптеров Codex / OpenCode

> Цель задачи: обеспечить фактическую базу для проектирования абстракций ingester / installer xskill основным агентом.
> Источники данных: статические исходники локальных клонов `/home/user/learn/codex/` (Rust-воркспейс `codex-rs/`) и `/home/user/learn/opencode/` (Bun + Effect-TS); рантайм-проверки на локальной машине через `~/.local/share/opencode/opencode.db`; а также официальная документация/GitHub апстрима.
> Смежные существующие документы: [`docs/ecosystem/codex.md`](../../ecosystem/codex.md), [`docs/ecosystem/opencode.md`](../../ecosystem/opencode.md), [`docs/ecosystem/CATALOG.md`](../../ecosystem/CATALOG.md). Настоящий документ — сжатая выборка для дизайна интерфейса adapter'ов + новая глава о реализуемости проверки в CI.

---

## TL;DR

**Обе экосистемы могут быть подключены, и формат SKILL.md полностью совместим** — YAML frontmatter `name + description` является общим минимальным набором для всех трёх: CC / Codex / OpenCode. На стороне Installer меняется только целевой путь, артефакт SKILL.md — нет. **Настоящий объём работы — на стороне ingester**:

| Аспект | Codex | OpenCode | Уже есть в xskill (CC) |
|---|---|---|---|
| Форма траекторий | JSONL append-only | **SQLite + WAL** | JSONL append-only |
| Момент записи на диск | Потоково построчно (mpsc на 256 слотов) | Атомарно, транзакциями SQLite | Потоково построчно |
| Источник cwd | Первая строка JSONL, `SessionMeta.cwd` | Колонка `session.directory` | Каждое событие несёт `cwd` |
| Стратегия Watcher'а | mtime + offset cursor (переиспользуется из CC) | **cursor poll** `SELECT WHERE time_updated > ?` | mtime + offset cursor |
| Место установки навыка | `~/.agents/skills/<name>/` (предпочтительно для общего доступа между экосистемами) | То же (рекомендуется) или `<repo>/.opencode/skills/<name>/` | `~/.claude/skills/<name>/` |
| Симлинки | std::fs следует по умолчанию (нужна проверка) | **Явно поддерживается** (`Glob.scan(symlink: true)`) | Уже используется |
| Загрузка после перезапуска | Вступает в силу со следующей сессии (при старте сканирует каталоги) | То же | То же |

**Самый похожий на CC путь**: Codex. JSONL append-only + `SessionMeta` с `cwd` в первой строке — практически можно напрямую переиспользовать скелет обхода из `ingest_claude_code_sessions`, заменив только glob и адаптер.

**Главная ловушка**: OpenCode использует SQLite, а текущий watcher xskill предполагает файлы JSONL, — **обязательно нужно добавить измерение `source_kind: sqlite`** в spec `_KNOWN_ECOSYSTEMS` и реализовать cursor-based poller. Это дизайн-вопрос, который нужно решить в первую очередь при абстрагировании интерфейса ingester.

---

## Codex CLI

### Сбор траекторий

**Расположение (кроссплатформенно)**: `$CODEX_HOME/sessions/{YYYY}/{MM}/{DD}/rollout-{YYYY-MM-DDThh-mm-ss}-{thread-uuid}.jsonl`

- По умолчанию `$CODEX_HOME = ~/.codex/`, может быть полностью переопределён через env.
- macOS / Linux: `~/.codex/sessions/...`
- Windows: `%USERPROFILE%\.codex\sessions\...`; в именах файлов двоеточия уже заменены на `-` для совместимости с NTFS — это явно видно в исходниках: `codex-rs/rollout/src/recorder.rs:1329-1346`, `precompute_log_file_info()`.
- Архив: `$CODEX_HOME/archived_sessions/` (по умолчанию ingester игнорирует).
- **Не XDG** — `codex` идёт по традиционной схеме «всё в одном месте» `~/.<app>/`, как и `dirs::home_dir()` со стандартным фолбэком.

**Формат**: JSONL, каждая строка = `RolloutLine { timestamp, item: RolloutItem }`. `RolloutItem` — tagged union; основные варианты:

| Тип `item` | Значение |
|---|---|
| `SessionMeta` | **Только первая строка**, метаданные сессии (`id`, `cwd`, `timestamp`, `originator`, `cli_version`, `forked_from_id`, ...) |
| `ResponseItem` | Ответы модели (message / tool call / function output) |
| `EventMsg` | Поток событий (включая `EventMsg::TokenCount`) |
| `TurnContext` | Контекст каждого turn (cwd / approval / sandbox / model) |
| `Compacted` | Событие сжатия контекста |

**Пример полей**: `SessionMeta` (`codex-rs/protocol/src/protocol.rs:2701-2732`)

```rust
pub struct SessionMeta {
    pub id: ThreadId,
    pub forked_from_id: Option<ThreadId>,
    pub timestamp: String,
    pub cwd: PathBuf,                          // ← cwd в первой строке, обратный поиск не нужен
    pub originator: String,                    // "codex-cli"|"vscode"|"atlas"|"chatgpt"
    pub cli_version: String,
    pub source: SessionSource,
    pub model_provider: Option<String>,
    pub base_instructions: Option<BaseInstructions>,
    // ... есть ещё около десятка опциональных полей
}
```

**cwd / workspace**: ✅ прямо в первой строке, `SessionMeta.cwd` — так же удобно, как в CC.

**Границы turn**: ✅ `ResponseItem` — гранулярность отдельных сообщений; assistant / tool / user — всё отдельные строки, границы естественные. Строки `TurnContext` могут служить якорями для нарезки turn.

**Момент записи на диск**: **потоковый построчный append** (`codex-rs/rollout/src/recorder.rs:1376`, `RolloutWriterState`, mpsc на 256 слотов → фоновая задача пишет на диск), с явными `Flush` / `Shutdown`. **Дружелюбно к inotify / mtime tail** — можно напрямую переиспользовать подход `_scan_seen_sessions` + offset cursor.

**Побочная SQLite**: в `codex-rs/rollout/src/state_db.rs:27` есть `StateDbHandle`, расположение — `config.sqlite_home()` (предположительно что-то вроде `$CODEX_HOME/state.db`), хранит только thread index + телеметрию, **xskill трогать это не нужно**.

### Установка навыков

**Концепция Skills**: ✅ есть, в форме YAML frontmatter + body, совместима с CC.

**Каталоги загрузки** (`codex-rs/core-skills/src/loader.rs:267-336`), 4 уровня scope:

| Scope | Путь | Приоритет (меньшее число — выше) |
|---|---|---|
| Repo | `<repo>/.codex/skills/`, `<repo>/.agents/skills/` | 0 |
| User | `$CODEX_HOME/skills/` (deprecated!), **`$HOME/.agents/skills/`** | 1 |
| System | `$CODEX_HOME/skills/.system/` (собственные навыки codex, вписываются через `include_dir!` при старте) | 2 |
| Admin | `/etc/codex/skills/` (место для корпоративного MDM, Unix) | 3 |

**Важно**: `$CODEX_HOME/skills/` уже помечен в официальном исходнике как `/* Deprecated */` (`loader.rs:294`). **xskill должен писать только в `~/.agents/skills/<name>/`** — это фактический стандартный каталог общего доступа между Codex / OpenCode / openclaw.

**Схема frontmatter** (`codex-rs/core-skills/src/loader.rs:38-46`):

```yaml
---
name: skill-creator          # обязательно, ≤ 64 символов
description: ...             # обязательно, ≤ 1024 символа
metadata:
  short-description: ...     # опционально, эксклюзив Codex, ≤ 1024 символа
---
```

`name + description` общи для CC / OpenCode, **xskill не должен дополнительно выводить для Codex** никаких других полей. `agents/openai.yaml` — эксклюзивный только для Codex metadata-файл того же уровня (`display_name` / `brand_color` / и т.д.), его xskill тоже не нужно создавать.

**Симлинки**: в исходниках явного переключателя `follow_links` не найдено; Rust `std::fs::read_dir` по умолчанию следует по ссылкам. **Один раз проверить эмпирически перед деплоем** (на этой машине codex CLI не установлен, сразу подтвердить нельзя).

**Перезапуск**: не нужен; codex сканирует каталоги загрузки при старте каждой новой сессии.

### Способы установки (CI)

- Глобально через npm: `npm i -g @openai/codex` (основной способ, рекомендуемый официальным README)
- Homebrew (macOS): `brew install --cask codex`
- Для запуска нужна учётная запись ChatGPT или OpenAI API key — **в CI реально запустить процесс codex невозможно**, но xskill ingester — **чистое сканирование файлов** (`ingest_claude_code_sessions` вообще не спавнит процесс `claude`), поэтому всю цепочку можно проверить в CI на **fixture JSONL**.

---

## OpenCode

### Сбор траекторий

**Расположение (XDG, а не `~/.<app>/`!)**:

```
data    = $XDG_DATA_HOME/opencode      # Linux: по умолчанию ~/.local/share/opencode/
config  = $XDG_CONFIG_HOME/opencode    # Linux: по умолчанию ~/.config/opencode/
state   = $XDG_STATE_HOME/opencode     # Linux: по умолчанию ~/.local/state/opencode/
cache   = $XDG_CACHE_HOME/opencode     # Linux: по умолчанию ~/.cache/opencode/
```

Исходники: `packages/core/src/global.ts:9-27`. На локальной машине проверено: `~/.local/share/opencode/opencode.db` ✅ существует.

**Ключевые файлы БД** (внутри `data`):
```
opencode.db          # основная БД, drizzle ORM
opencode.db-shm      # SQLite shared mem
opencode.db-wal      # WAL log
log/                 # логи
storage/migration/   # миграции
storage/session_diff/ # бинарные снимки
```

Кроссплатформенно:
- Linux: ✅ проверено на этой машине: `~/.local/share/opencode/`
- macOS: OpenCode не использует `~/Library/Application Support`, а xdg-basedir на маке по POSIX-правилу откатывается к `~/.local/share/opencode/`. **Не проверялось эмпирически**.
- Windows: xdg-basedir на Windows при unset `$XDG_DATA_HOME` может дать undefined; **инициализация OpenCode может упасть**, пользователю нужно вручную выставить env. **Не проверялось, обязательно проверить перед деплоем**.

Разделение по каналам (`packages/opencode/src/storage/db.ts:30-43`): `{latest, beta, prod}` → `opencode.db`; `{dev, nightly}` → `opencode-<channel>.db`. Env `OPENCODE_DB` может полностью переопределить.

**Формат**: **SQLite + WAL** (не JSONL). Ключевые таблицы:

```sql
-- session.sql.ts:16-53
session(
  id SessionID,
  project_id → project.id,
  slug,                    -- случайный, вроде "quiet-harbor"
  directory ABSOLUTE_PATH, -- ← cwd здесь
  title,
  version,
  agent,                   -- "build" / "plan" / свой
  model,
  time_created, time_updated, time_compacting, time_archived
)

-- session.sql.ts:55-67
message(
  id, session_id, role, data TEXT(JSON), ...
)
```

`message.data` — JSON внутри text (drizzle `text({ mode: "json" })`).

**Примеры полей** (проверено на этой машине: по одному user message и assistant message):

```json
{"role":"user","time":{"created":1777530036589},"agent":"build",
 "model":{"providerID":"deepseek","modelID":"deepseek-v4-flash"},
 "summary":{"diffs":[]}}
```

```json
{"parentID":"msg_...","role":"assistant","mode":"build","agent":"build",
 "path":{"cwd":"/tmp/dh-e2e-opencode","root":"/"},
 "cost":0.00165858,"tokens":{"total":11710,...}}
```

**cwd / workspace**: ✅ `session.directory` — колонка с абсолютным cwd.

**Границы turn**: ✅ таблица `message` сортируется по `time_created`, поле role различает `user / assistant` — границы естественные.

**Момент записи на диск**: **транзакции SQLite, атомарный коммит**. В отличие от JSONL, inotify tail не получится.

### Установка навыков

**Концепция Skills**: ✅ есть, сканирует 5 типов источников (`packages/opencode/src/skill/index.ts:146-204`, `discoverSkills`), по приоритету от низкого к высокому:

```
глобальные ~/.claude/skills/  <  глобальные ~/.agents/skills/
  <  .claude/.agents skills/ по дереву проекта вверх
  <  <repo>/.opencode/skills/
  <  cfg.skills.paths[]
  <  cfg.skills.urls[]
```

**Схема frontmatter**: как в CC, YAML `name + description` (уникальных обязательных полей OpenCode не найдено).

**Ключевые пути**:
- Рекомендуется **`~/.agents/skills/<name>/`** (глобально, общий доступ между CC / Codex / openclaw);
- Запасной вариант `<repo>/.opencode/skills/<name>/` (только OpenCode).

**Симлинки**: ✅ **явно поддерживаются** — `Glob.scan(..., symlink: true)` (`index.ts:128`). Существующую стратегию установки симлинков xskill можно напрямую переиспользовать, — **надёжнее, чем у Codex**.

**Путь активации** (влияет на xskill, но актуально только при отладке «почему навык не был вызван»): инструмента `Skill` нет. OpenCode внедряет все навыки `(name, description, location)` в XML-блок `<available_skills>` системного промпта, а модель сама читает SKILL.md по `location` инструментом Read.

**Флаг**: `OPENCODE_DISABLE_EXTERNAL_SKILLS` отключает всё сканирование `.claude/.agents`; установка в `.opencode/skills/` или `~/.agents/skills/` не затрагивается.

**Перезапуск**: не нужен; сканирование при каждой новой сессии.

### Способы установки (CI)

- npm: `npm i -g opencode-ai@latest`
- Bun: `bun install -g opencode-ai`
- Есть также brew / chocolatey / curl one-liner; полный список — [`opencode.ai/docs/`](https://opencode.ai/docs/).
- Для запуска нужен API key LLM-провайдера (`anthropic` / `openai` / `deepseek` — на выбор один); **в CI тоже нельзя запустить реальный процесс**. Но ingester — чистое чтение SQLite (не спавнит `opencode`), поэтому fixture `.db` в CI — полностью рабочий вариант.

---

## Сводная таблица кроссплатформенных путей

| Agent | macOS | Linux | Windows | Источник |
|---|---|---|---|---|
| **Codex CLI** (траектории) | `~/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl` | Как на mac | `%USERPROFILE%\.codex\sessions\YYYY\MM\DD\rollout-*.jsonl` (`:` уже заменены на `-`) | `codex-rs/rollout/src/recorder.rs:1329-1346` |
| Codex CLI (предпочтительное место установки навыков) | `~/.agents/skills/<name>/` | Как на mac | `%USERPROFILE%\.agents\skills\<name>\` | `codex-rs/core-skills/src/loader.rs:267-336` |
| Codex CLI (deprecated, не использовать) | `$CODEX_HOME/skills/` | Как на mac | `%CODEX_HOME%\skills\` | `loader.rs:294` `/* Deprecated */` |
| **OpenCode** (БД траекторий) | `~/.local/share/opencode/opencode.db` (**не `~/Library/...`**) | Как на mac; **проверено на этой машине ✅** | `$XDG_DATA_HOME\opencode\opencode.db`; поведение xdg-basedir на Win нестандартно | `packages/core/src/global.ts:9-27` |
| OpenCode (предпочтительное место установки навыков) | `~/.agents/skills/<name>/` | Как на mac | `%USERPROFILE%\.agents\skills\<name>\` | `packages/opencode/src/skill/index.ts:146-204` |
| OpenCode (проектный запасной вариант) | `<repo>/.opencode/skills/<name>/` | То же | То же | То же, что выше |

Правило получения `home_dir`: на Linux/macOS — `$HOME`, на Windows — `%USERPROFILE%` (под капотом у обоих стандартное поведение Rust `dirs::home_dir()` / Node `os.homedir()`).

### Переопределение через env

| Переменная | Влияние |
|---|---|
| `CODEX_HOME` | Полностью переопределяет корень `~/.codex/` (включая sessions / skills / state.db / .system) |
| `XDG_DATA_HOME` | Полностью переносит корень данных OpenCode |
| `OPENCODE_DB` | Переопределяет только имя/путь файла БД OpenCode (относительно `data`; абсолютный путь или `:memory:`) |
| `OPENCODE_TEST_HOME` | Переопределяет `home` у OpenCode (для тестов) |
| `OPENCODE_DISABLE_EXTERNAL_SKILLS` | Отключает сканирование `.claude/.agents` |
| `OPENCODE_DISABLE_CHANNEL_DB` | Не различает файлы db по каналам |

---

## Реализуемость проверки в CI

### Ключевой инсайт: ingester xskill читает только файлы, запуск самого агента не нужен

`src/xskill/ecosystems.py::ingest_claude_code_sessions` полностью полагается на сканирование JSONL на диске (не спавнит процесс `claude`), а `install_to_claude_code` — на симлинки (не дергает API агента). **Поэтому в CI адаптеры можно проверять одними fixture-файлами**, без реального запуска процессов Codex / OpenCode на runner (там всё застрянет на запросе API key).

### Codex CLI на runner'ах GitHub Actions

| Runner | Команда установки | Примечание |
|---|---|---|
| ubuntu-latest | `npm i -g @openai/codex` | Глобально через npm, sudo не нужен (runner'ы actions настроены по умолчанию) |
| macos-latest | `brew install --cask codex` или `npm i -g @openai/codex` | brew cask официально поддерживается |
| windows-latest | `npm i -g @openai/codex` | Поддержка scoop не проверена; npm — самый надёжный путь |

**Реальный запуск codex требует OpenAI API key или вход через ChatGPT** — в CI это невозможно выполнить. Поэтому CI-матрица должна:
- **Слой smoke**: `npm i -g @openai/codex && codex --version` — проверка успешности установки
- **Слой адаптера**: своими `tests/fixtures/codex_rollout_*.jsonl` от xskill прогонять `_adapt_codex_rollout_jsonl + install_to_codex(target_root=$tmp)` — полностью офлайн
- **Реальный E2E**: пропустить, пометить `manual`

### OpenCode на runner'ах GitHub Actions

| Runner | Команда установки | Примечание |
|---|---|---|
| ubuntu-latest | `npm i -g opencode-ai@latest` или `curl -fsSL https://opencode.ai/install \| bash` | На выбор один из двух |
| macos-latest | `brew install sst/tap/opencode` или `npm i -g opencode-ai@latest` | brew tap |
| windows-latest | `scoop install opencode` или `npm i -g opencode-ai@latest` | На Windows xdg-basedir требует ручной установки `XDG_DATA_HOME`, иначе запуск падает |

**Реальный запуск opencode** также требует key LLM-провайдера. Но ingester — **только чтение SQLite**, и xskill может в CI использовать fixture `.db` (на этой машине уже есть `~/.local/share/opencode/opencode.db` с 3 сессиями; его можно анонимизировать и положить в репозиторий как fixture) и прогнать `_adapt_opencode_sqlite + install_to_opencode` — полностью офлайн.

### Стратегия fixture (рекомендуется записать в testing-strategy)

```
tests/fixtures/codex/
  rollout-2026-01-15T10-00-00-deadbeef.jsonl   # Одна маленькая сессия: SessionMeta + 2 turn
  rollout-archived-...jsonl                     # Проверка, что archived игнорируется

tests/fixtures/opencode/
  opencode.db                                   # Анонимизированная маленькая БД, 1-2 сессии
  README.md                                     # Описание: как эта БД сделана
```

В CI-матрице достаточно прогнать: `pytest tests/test_codex_adapter.py tests/test_opencode_adapter.py` — и проверка на всех платформах готова. **Устанавливать сам codex / opencode не нужно**.

---

## Не подтверждено / требует последующей проверки

1. **Совместимость симлинков у Codex**: в исходниках нет явного `follow_links`; Rust `std::fs` по умолчанию следует по ссылкам, но в конкретной реализации сканирования в `core-skills/src/loader.rs` явной конфигурации follow не видно. Нужно один раз проверить в среде с установленным codex CLI (сейчас на этой машине его нет), обнаруживает ли codex нормально `~/.agents/skills/<name>` как симлинк.
2. **Мультиисточники `SessionSource` у Codex**: один и тот же пользователь может писать в один и тот же `~/.codex/sessions/` из нескольких входов — `cli` / `vscode` / `atlas` / `chatgpt`. Нужно ли при дистилляции навыков xskill разбивать по источникам? Это должен решить основной агент при проектировании ingester (в metadata-полях рекомендуется нести `originator` для проброса в адаптер).
3. **`forked_from_id` у Codex**: `SessionMeta.forked_from_id` означает, что сессия получена форком. Насколько глубока цепочка форков? Форкнутая траектория копирует содержимое родителя или только ссылается? В исходниках подробно не читал; **в краткосрочной перспективе для xskill влияние мало** (каждая траектория по-прежнему самодостаточна и валидна), но в долгосрочной может привести к двойному учёту данных при дистилляции.
4. **Таблица `event` у OpenCode**: на этой машине проверено — в ней 0 строк; возможно, какой-то режим event sourcing включается только при определённых каналах / конфиге. Если она окажется источником истины, ingester придётся переписать. Но текущей таблицы `message` пока достаточно; глубоко не копали.
5. **Поведение OpenCode на Windows**: фолбэк xdg-basedir на Windows при unset `$XDG_DATA_HOME` определяется пакетом npm `xdg-basedir`, **лично не проверял**. В худшем случае OpenCode на Win вообще не сможет нормально работать, и тогда xskill тоже не обязан поддерживать подключение OpenCode на Win (либо потребовать от пользователя заранее выставлять env).
6. **Боевая совместимость общего каталога `~/.agents/skills/`**: исходники всех трёх — Codex / OpenCode / openclaw — сканируют этот путь, но **конфликтные ситуации на одной машине одновременно не проверялись**. Например, поведение дедупликации каждого агента, когда одно и то же имя навыка присутствует и в `~/.agents/skills/foo`, и в `~/.codex/skills/foo`. Рекомендация основному агенту: проектируя `install_*`, писать единообразно только в `~/.agents/skills/`, избегая множественной записи.
7. **Соответствует ли npm-пакет Codex `@openai/codex` реально codex-rs**: `codex-rs/` — Rust-воркспейс, но существует и каталог `codex-cli/` (в локальном клоне — `/home/user/learn/codex/codex-cli`). Что именно является `@openai/codex` на npm? Если это codex-cli (JS), а не codex-rs, дизайн адаптера придётся переделать. Нужно один раз установить `npm i -g @openai/codex` и проверить через `codex --version` + `which codex` + `find ~/.codex -newer ...`.
8. **WAL-блокировки, которые держит работающий OpenCode**: xskill при чтении `opencode.db` обязан использовать `?mode=ro&immutable=1` или аналогичный connection string, чтобы не провоцировать write-lock. При реализации адаптера нужно эмпирически проверить, действительно ли `sqlite3.connect("file:...?mode=ro", uri=True)` не вызывает `database is locked`, когда OpenCode одновременно работает.
