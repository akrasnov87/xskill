> 🌐 Перевод с китайского (оригинал: [../../ecosystem/opencode.md](../../ecosystem/opencode.md)). Машинный перевод может быть неточным; при расхождениях верьте оригиналу.

# Точка интеграции OpenCode

> [`opencode`](https://github.com/sst/opencode) (`sst/opencode`, Bun + Effect-TS). Документ основан на локальном clone `/home/user/learn/opencode/` (время коммита 2025-Q4) и на живой проверке локального `~/.local/share/opencode/opencode.db`.
>
> OpenCode отличается от Claude Code / Gemini CLI по трем главным измерениям: **пути идут по XDG, а не через `~/.<app>/`; траектории хранятся в SQLite, а не в JSONL; точка входа загрузки скилов — слияние нескольких источников**. Это экосистема с самой высокой сложностью интеграции для xskill.

## 1. Предыстория: отличия дизайна от CC/Gemini

OpenCode не следует традиционному подходу «все в `~/.<app>/`», а использует спецификацию **XDG Base Directory** (данные/конфиги/кэш/состояние — раздельно). Это общепринятый подход в экосистеме Linux-десктопов, но для xskill это означает:

- Нельзя предполагать `~/.opencode/`; нужно использовать отдельно `Path.data`, `Path.cache` и т.д.
- Переменная окружения `XDG_DATA_HOME` способна перенести весь корень данных; детекция xskill должна смотреть на env.
- Поведение отката библиотеки `xdg-basedir` на Windows нестандартно, **перед развертыванием обязательна живая проверка**.

Философия дизайна скиллов, напротив, близка к CC/Gemini: каталог и есть скилл, YAML frontmatter, `name + description`. **Но механизм активации совершенно иной**: OpenCode **не использует tool call** — все метаданные скиллов напрямую заранее внедряются в XML `<available_skills>` системного промпта, а модель сама решает, читать ли SKILL.md по этому location.

## 2. Механизм загрузки скиллов

### 2.1 Глобальный корень: `Global.Path`

```
home    = OPENCODE_TEST_HOME ?? os.homedir()
data    = $XDG_DATA_HOME/opencode      # в Linux по умолчанию ~/.local/share/opencode
cache   = $XDG_CACHE_HOME/opencode     # в Linux по умолчанию ~/.cache/opencode
config  = $XDG_CONFIG_HOME/opencode    # в Linux по умолчанию ~/.config/opencode
state   = $XDG_STATE_HOME/opencode     # в Linux по умолчанию ~/.local/state/opencode
tmp     = os.tmpdir()/opencode
```

Доказательство: `packages/core/src/global.ts:9-27`.

### 2.2 Каталоги загрузки (сканируются в порядке кода, 5 типов источников)

Код: `packages/opencode/src/skill/index.ts:146-204` `discoverSkills(...)`, по порядку:

1. **Глобальные external** (управляются флагом `OPENCODE_DISABLE_EXTERNAL_SKILLS`):
   - `<home>/.claude/skills/**/SKILL.md` (могут быть отключены отдельно через `OPENCODE_DISABLE_CLAUDE_CODE_SKILLS`)
   - `<home>/.agents/skills/**/SKILL.md`
2. **Проектные external**: от `directory` вверх до корня `worktree`, на каждом уровне сканируются `.claude/skills/`, `.agents/skills/` (реализовано через `fsys.up()`).
3. **Проектный уровень OpenCode**: в каталогах, которые возвращает `directories()` из конфига, сканируется `{skill,skills}/**/SKILL.md` — **это и есть точка входа `<repo>/.opencode/skills/`** (пример — входящий в состав репозитория `.opencode/skills/effect/SKILL.md`).
4. **Явные пути из конфига**: `cfg.skills.paths[]`, поддерживается раскрытие `~/` и присоединение относительно `directory`.
5. **Удаленная подтяжка из конфига**: `cfg.skills.urls[]` → `Discovery.pull(url)` → скачивание в `<cache>/skills/<name>/` с последующим сканированием.

### 2.3 Порядок загрузки и конфликты

Код: `packages/opencode/src/skill/index.ts:99-113` `add(...)`.

**Поздняя запись перекрывает раннюю** (`state.skills[name] = info`) + при дублях выводится warn. Вместе с порядком сканирования из 2.2 **приоритет низкий→высокий** таков:

```
глобальные .claude  <  глобальные .agents  <  вверх по проекту .claude/.agents  <  .opencode/skills  <  config.paths  <  config.urls
```

То есть *`.opencode/skills/` локального проекта* имеет более высокий приоритет, чем *глобальные `~/.agents/skills/`*; *явная конфигурация через config* выше сканирования каталогов.

### 2.4 Инструмент чтения скиллов: **специального инструмента нет**

В OpenCode нет инструмента `activate_skill`, как у Gemini, и нет инструмента `Skill`, как у CC. Код: `packages/opencode/src/skill/index.ts:271-294` `fmt(...)` — внедряет `(name, description, location)` всех скиллов в XML системного промпта:

```xml
<available_skills>
  <skill>
    <name>effect</name>
    <description>Work with Effect v4 / effect-smol TypeScript code in this repo</description>
    <location>file:///path/to/SKILL.md</location>
  </skill>
  ...
</available_skills>
```

**Путь активации**: увидев этот XML, модель при необходимости в скилле **сама читает `location` инструментом Read**. Это означает:

- Не нужно окно согласия пользователя (шага activate нет);
- SKILL.md от xskill становится «доступен» сразу, как только попадет в сканируемый каталог;
- Но чтение модели SKILL.md — это один вызов инструмента Read, расходующий единицу tool budget.

### 2.5 Совместимость с symlink

`Glob.scan(..., symlink: true)` (`index.ts:128`) — **symlink поддерживается явно**. Стратегию установки через symlink из xskill можно использовать как есть.

### 2.6 Управление флагами

| Флаг | Поведение |
|---|---|
| `OPENCODE_DISABLE_EXTERNAL_SKILLS` | Отключает все сканирования `.claude/.agents` |
| `OPENCODE_DISABLE_CLAUDE_CODE_SKILLS` | Отключает только `.claude/skills/`, оставляя `.agents/skills/` |

Если xskill устанавливает в `.opencode/skills/` (проектный уровень) или `.agents/skills/` (глобальный), на это влияние не распространяется.

## 3. Механизм ингеста траекторий (самый коварный)

### 3.1 Формат хранения: SQLite + WAL

```
<Global.Path.data>/opencode.db          # основная БД, drizzle ORM
<Global.Path.data>/opencode.db-shm      # SQLite shared mem
<Global.Path.data>/opencode.db-wal      # WAL-журнал
<Global.Path.data>/log/                 # каталог логов
<Global.Path.data>/storage/migration/   # файлы миграций
<Global.Path.data>/storage/session_diff/ # бинарные снимки
```

**Разделение по каналам**: `packages/opencode/src/storage/db.ts:30-43`. `InstallationChannel ∈ {latest, beta, prod}` → используется `opencode.db`; прочие (dev/nightly) → `opencode-<channel>.db`. Env `OPENCODE_DB` способно перекрыть это целиком (относительный путь отсчитывается от `data`; абсолютный путь или `:memory:` используются напрямую).

### 3.2 Ключевые таблицы

```
session         # по одной строке на сессию
message         # по одной строке на сообщение (JSON в колонке data)
part            # части сообщения (для streaming)
session_message # таблица связи
todo            # TODO режима plan
permission      # правила прав
project         # проект (включает путь worktree)
workspace       # изоляция workspace
event           # event sourcing (на этой машине 0 строк, возможно включен только в определенных режимах)
account / account_state / control_account  # удаленные аккаунты
```

Ключевые колонки таблицы `session` (`packages/opencode/src/session/session.sql.ts:16-53`):

```
id              SessionID
project_id      → project.id
slug            "quiet-harbor" (adjective-noun, случайный)
directory       абсолютный cwd               ← источник cwd для ингеста xskill
path            ?
title           человекочитаемый заголовок сессии
version         версия opencode
agent / model   тип агента / описание модели
time_created / time_updated / time_compacting / time_archived
```

**Поле `directory` — это сразу абсолютный cwd**, в отличие от Gemini, где нужен обратный поиск по `.project_root`.

Таблица `message` (там же, :55-67): колонка `data` — JSON-строка; role/agent/model/cost/tokens/path все внутри нее. Пример с этой машины:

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

### 3.3 Характеристики записи

**Транзакции SQLite, атомарная запись** — в отличие от JSONL, здесь нельзя сделать inotify tail. Либо *опрашивать БД*, либо *подвесить plugin hook*.

## 4. Дизайн интеграции xskill

### 4.1 Сторона установки

Прямо симметрично `install_to_claude_code`, целевой путь — один из двух вариантов:

| Вариант | Путь | Применение |
|---|---|---|
| A. Глобальный | `<home>/.agents/skills/<name>/` (symlink) | Установка один раз — читать могут также CC/Codex/openclaw |
| B. Проектный | `<repo>/.opencode/skills/<name>/` (symlink) | Только для OpenCode; на том же месте, что и существующий `.opencode/skills/effect/` |

**Рекомендуется A** (`.agents/skills/`) — максимальная выгода для нескольких экосистем; однако сперва нужно проверить на CC, сканирует ли он тоже этот путь, иначе сохранить две независимые симлинки. Совместимость с symlink подтверждена (`Glob.scan` с включенным `symlink: true`).

`EXTERNAL_SKILL_PATTERN = "skills/**/SKILL.md"` из `packages/opencode/src/skill/index.ts:24` определяет структуру каталогов: `<root>/skills/<name>/SKILL.md`. Существующая структура xskill ей соответствует.

### 4.2 Сторона ингеста: требуется переделка

CC / Gemini — это JSONL с inotify-tail, и текущие мосты xskill `_adapt_*_jsonl` исходят из этого формата. OpenCode — SQLite, **мост нужно переписать иначе**:

```
src/xskill/adapters.py
  + _adapt_opencode_sqlite(db_path, session_id) -> traj_*.md
      # читать три таблицы session + message + part через stdlib sqlite3
      # SELECT * FROM session WHERE id=?; directory и есть cwd
      # SELECT data FROM message WHERE session_id=? ORDER BY time_created; по записи JSON.loads
      # собрать в timeline и записать в traj_*.md
```

**Watcher переключается на polling**: inotify больше нельзя использовать. Две возможных стратегии:

1. **Cursor-based polling**: периодически выполнять `SELECT id, time_updated FROM session WHERE time_updated > :last_seen ORDER BY time_updated` и прогонять каждую найденную запись через мост. `last_seen` персистится в собственном state-файле xskill.
2. **Plugin hook**: написать opencode-плагин (`@opencode-ai/plugin`), подписанный на событие `chat.message`, чтобы OpenCode сам уведомлял xskill. В раннем горизонтальном исследовании упоминалось 15+ точек hook. **Инвазивно, но хорошая оперативность**.

**Рекомендуется вариант 1** (cursor polling), без вторжения; OpenCode использует WAL-режим (наблюдаемый файл `opencode.db-wal`), поэтому параллельное чтение безопасно. Интервал опроса может быть большим (например, 30 с), поскольку дистилляция скиллов не требует секундной точности.

### 4.3 Инкремент spec в KNOWN_ECOSYSTEMS

```python
{
    "id": "opencode",
    "source_kind": "sqlite",                       # новое измерение: различение jsonl / sqlite
    "source_path_resolver": _resolve_opencode_db,  # разрешение XDG + override через env
    "bridge": "opencode_sqlite",
}
```

Реализация `_resolve_opencode_db`:

```python
def _resolve_opencode_db(home_root: Path) -> Path:
    if env := os.environ.get("OPENCODE_DB"):
        if env == ":memory:":
            raise RuntimeError("opencode using :memory: db, no trajectory to ingest")
        return Path(env) if Path(env).is_absolute() else _xdg_data(home_root) / "opencode" / env
    data = _xdg_data(home_root)
    # при нескольких каналах отдавать предпочтение opencode.db; перечислить все opencode*.db для настройки в registry
    return data / "opencode" / "opencode.db"

def _xdg_data(home: Path) -> Path:
    return Path(os.environ.get("XDG_DATA_HOME") or (home / ".local" / "share"))
```

### 4.4 Что делать не нужно

- **Новый формат SKILL.md не нужен**: YAML frontmatter полностью совместим.
- **Обратный поиск cwd обрабатывать не нужно**: `session.directory` — сразу абсолютный путь.
- **Различий activate_skill / инструмента Skill учитывать не нужно**: OpenCode идет через инъекцию XML, xskill достаточно положить файл в правильное место.

## 5. Различия платформ

| ОС | `Path.data` по умолчанию | Примечание |
|---|---|---|
| Linux | `$XDG_DATA_HOME/opencode` → `~/.local/share/opencode/` | Живая проверка на этой машине ✅ |
| macOS | Как в Linux (xdg-basedir на macOS по-прежнему использует POSIX-откат) | OpenCode не использует macOS-стандартный `~/Library/Application Support`; не проверялось вживую |
| Windows | Если на Windows `$XDG_DATA_HOME` не задан, xdg-basedir может вернуть undefined → инициализация opencode завершится сбоем | **Не проверялось вживую, перед развертыванием обязательно проверить**; возможно, потребуется вручную задать `$XDG_DATA_HOME` |

Переменные окружения:

| Переменная | Влияние |
|---|---|
| `XDG_DATA_HOME` | Переносит весь корень данных |
| `OPENCODE_DB` | Отдельно меняет имя файла/путь БД |
| `OPENCODE_TEST_HOME` | Перекрыывает `home` (только для тестов) |
| `OPENCODE_DISABLE_EXTERNAL_SKILLS` | Отключает сканирование `.claude/.agents` |
| `OPENCODE_DISABLE_CLAUDE_CODE_SKILLS` | Отключает только `.claude` |
| `OPENCODE_DISABLE_CHANNEL_DB` | Не разделяет файлы БД по каналам |

## 6. Известные подводные камни

1. **Параллелизм SQLite**: пока OpenCode работает, он удерживает WAL; xskill читать следует с SQLite `mode=ro` или `immutable=1`, чтобы исключить случайную запись; также нужно обрабатывать ретраи при `database is locked`.
2. **Расщепление по каналам**: если пользователь установил два канала, `latest` + `dev`, появятся два файла — `opencode.db` и `opencode-dev.db`. xskill следует *сканировать все opencode*.db*, а не хардкодить `opencode.db`.
3. **Удаленные сессии**: у OpenCode есть `time_archived`, и archived-сессия не обязательно действительно удалена. Ингестер должен игнорировать сессии с `time_archived IS NOT NULL`, чтобы не поглощать повторно устаревшие данные.
4. **message.data — это JSON-in-text**: drizzle сериализует через `text({ mode: "json" })`, поэтому при чтении по-прежнему нужен `json.loads`; на уровне SQLite этот mode — обычная TEXT-колонка.
5. **Поле agent**: `session.agent` может быть `build` / `plan` / произвольным агентом; при дистилляции xskill, возможно, захочет разбивать по бакетам (скиллы, исходящие от разных агентов, различаются по природе).

## 7. План приемки (запускать после завершения интеграции)

Согласно требованию пункта 2 «E2E-интеграционные тесты» из `CLAUDE.md`:

1. Запустить `xskill serve`, убедиться, что в логе демона печатается "detected opencode at ~/.local/share/opencode/opencode.db".
2. Запустить интерактивную сессию `opencode` (`bun --cwd packages/opencode src/index.ts`), провести несколько раундов диалога, пригодных для дистилляции.
3. Дождаться, пока cursor poller xskill обнаружит → пройти дистилляцию → записать скилл в `~/.xskill/skill/<name>/`.
4. Проверить, что симлинк в `<repo>/.opencode/skills/<name>/` или `~/.agents/skills/<name>/` успешно создан.
5. Открыть новую сессию opencode и задать вопрос, активирующий скилл; модель должна увидеть этот скилл в `<available_skills>` системного промпта и сама прочитать SKILL.md через Read. Можно проверить системный промпт на диске через `OPENCODE_LOG=...`.
6. Канареевый путь: переключиться на staging → цель симлинка переключается на `.canary/<name>/` → новая сессия видит staging-версию SKILL.md.
