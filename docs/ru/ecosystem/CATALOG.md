> 🌐 Перевод с китайского (оригинал: [../../ecosystem/CATALOG.md](../../ecosystem/CATALOG.md)). Машинный перевод может быть неточным; при расхождениях верьте оригиналу.

# Каталог экосистем

> Быстрая справочная таблица точек интеграции xskill: ключевые пути и механизмы для каждой агентной экосистемы × каждой ОС.
>
> Этот файл — **индекс + сводная матрица**. Детали каждой строки изложены отдельно в `docs/ecosystem/<ecosystem>.md`.
>
> Определения измерений:
> - **Каталог хранения траекторий**: куда агент пишет историю сессий (отсюда xskill выполняет ингест).
> - **Каталог загрузки скилов**: место, где агент при запуске сканирует SKILL.md (сюда пишет xskill).
> - **Порядок загрузки скилов**: кто побеждает при конфликте скилов с одинаковым именем; от низкого приоритета → к высокому.
> - **Инструмент чтения скилов**: чем агент во время выполнения подтягивает тело скила в контекст.

## Сводная матрица

| Экосистема × ОС | Каталог хранения траекторий | Каталог загрузки скилов | Порядок загрузки скилов (низкий→высокий) | Инструмент чтения скилов |
|---|---|---|---|---|
| **claude-code-linux** | `~/.claude/projects/<encoded-cwd>/<sid>.jsonl`<br/>кодирование: `/` внутри cwd → `-` | Пользователь: `~/.claude/skills/<name>/`<br/>Проект: `<repo>/.claude/skills/<name>/` | Встроенные → пользовательские → проектные<br/>(при одинаковых именах мемоизируется по cwd, проектный уровень побеждает) | Инструмент `Skill` (жадная загрузка meta+body) |
| **claude-code-mac** | Как в Linux | Как в Linux | Как в Linux | Как в Linux |
| **claude-code-win** | `%USERPROFILE%\.claude\projects\<encoded-cwd>\<sid>.jsonl`<br/>кодирование: `\` и `:` → `-` (на Windows лично не проверялось, относиться осторожно) | Пользователь: `%USERPROFILE%\.claude\skills\<name>\`<br/>Проект: `<repo>\.claude\skills\<name>\` | Как в Linux | Как в Linux |
| **gemini-cli-linux** | `~/.gemini/tmp/<slug>/chats/session-<ts>-<sid>.jsonl`<br/>обратный поиск slug: `~/.gemini/projects.json` или `~/.gemini/tmp/<slug>/.project_root` | Пользователь: `~/.gemini/skills/<name>/` или `~/.agents/skills/<name>/`<br/>Проект: `<repo>/.gemini/skills/<name>/` или `<repo>/.agents/skills/<name>/` | Встроенные → extension → пользовательские → проектные<br/>внутри одного уровня `.agents/skills` > `.gemini/skills` | Инструмент `activate_skill` (progressive disclosure: сначала внедряется meta, после активации внедряется body) |
| **gemini-cli-mac** | Как в Linux | Как в Linux | Как в Linux | Как в Linux |
| **gemini-cli-win** | `%USERPROFILE%\.gemini\tmp\<slug>\chats\...jsonl`<br/>(разделители путей на Windows приводятся к нижнему регистру, см. `projectRegistry.ts:97`) | `%USERPROFILE%\.gemini\skills\<name>\` и т.п. | Как в Linux | Как в Linux |
| **codex-linux** | `$CODEX_HOME/sessions/YYYY/MM/DD/rollout-{ISO8601}-{uuid}.jsonl` (по умолчанию `~/.codex/sessions/...`)<br/>архив: `$CODEX_HOME/archived_sessions/` | repo: `<repo>/.codex/skills/`<br/>repo: `<repo>/.agents/skills/` (project_root → cwd на каждом уровне)<br/>user: `~/.agents/skills/`<br/>user (устарел): `$CODEX_HOME/skills/`<br/>system: `$CODEX_HOME/skills/.system/` (встроенные)<br/>admin: `/etc/codex/skills/` | **Repo > User > System > Admin** (`scope_rank` 0→3, чем меньше число, тем выше приоритет) | В системный промпт заранее внедряются блоки `<skills_instructions><skill><name><path>...</skill>`, модель подтягивает SKILL.md через Read; **специального инструмента нет** |
| **codex-mac** | Как в Linux | Как в Linux | Как в Linux | Как в Linux |
| **codex-win** | `%CODEX_HOME%\sessions\YYYY\MM\DD\rollout-...jsonl` (по умолчанию `%USERPROFILE%\.codex\sessions\...`)<br/>в имени файла `:` заменён на `-` для совместимости с NTFS | user: `%USERPROFILE%\.agents\skills\`<br/>repo: `<repo>\.codex\skills\` и `<repo>\.agents\skills\`<br/>поведение admin scope на Windows требует дальнейшего изучения исходного кода | Как в Linux | Как в Linux |
| **opencode-linux** | `$XDG_DATA_HOME/opencode/opencode.db` (по умолчанию `~/.local/share/opencode/opencode.db`, **SQLite + WAL**)<br/>разделение по каналам: `opencode-<channel>.db`<br/>перекрытие: `$OPENCODE_DB` | Глобальные: `<home>/.claude/skills/**/SKILL.md`, `<home>/.agents/skills/**/SKILL.md`<br/>вверх по проекту: от `directory` до `worktree`, на каждом уровне `.claude/.agents skills/`<br/>внутри проекта: `<repo>/.opencode/skills/<name>/SKILL.md` или `<repo>/.opencode/skill/...`<br/>config: `skills.paths[]` / `skills.urls[]` (удалённые подтягиваются в `<cache>/skills/`) | Глобальные `.claude` → глобальные `.agents` → вверх по проекту `.claude/.agents` → `.opencode/skills` → config.paths → config.urls<br/>**последний перезаписывает предыдущие** (duplicate warn) | В системный промпт заранее внедряется XML `<available_skills>` (с `<location>` URL), модель подтягивает SKILL.md инструментом Read; **tool call отсутствует** |
| **opencode-mac** | Как в Linux (xdg-basedir на macOS откатывается к POSIX, **не** использует `~/Library/Application Support`) | Как в Linux | Как в Linux | Как в Linux |
| **opencode-win** | Поведение xdg-basedir на Windows нестандартно, если `$XDG_DATA_HOME` не задан, возможно undefined → сбой запуска<br/>**на Windows лично не проверялось** | Как в Linux | Как в Linux | Как в Linux |
| **ngagent-linux** | `~/.local/share/opencode/db/ngagent.db` (корпоративная ветка opencode; схема полностью совпадает с opencode: три таблицы session/message/part + JSON-in-text data, **SQLite + WAL**; может сосуществовать с opencode) | `~/.config/opencode/skills/<name>/SKILL.md` (**не** использует `~/.agents/skills`; приватный путь ngagent)<br/>**copy + reverse_sync** (начиная с v0.5.1a2, issue #34): в Windows без DevMode junction Node.js через `Dirent.isDirectory()` не распознаёт как symlink → принудительный режим copy + обратная синхронизация через `reverse_sync_copy_dest`; Linux/macOS тоже выровнены | Как у opencode (схема общая) | Как у opencode |
| **ngagent-mac** | Как в Linux | Как в Linux | Как в Linux | Как в Linux |
| **ngagent-win** | `%USERPROFILE%\.local\share\opencode\db\ngagent.db` (**на Windows лично не проверялось**, наследует известное ограничение xdg-basedir от opencode) | `%USERPROFILE%\.config\opencode\skills\<name>\` | Как в Linux | Как в Linux |
| **openclaw-linux** | `~/.openclaw/agents/<agent-id>/sessions/<sid>.trajectory.jsonl`<br/>в том же каталоге `<sid>.trajectory-path.json` (указатель)<br/>в том же каталоге `<sid>.jsonl` (runtime) + `.jsonl.bak-<pid>-<ms>` + `.jsonl.reset.*Z` (glob обязан их исключать)<br/>перекрытие: `OPENCLAW_TRAJECTORY_DIR`; отключение: `OPENCLAW_TRAJECTORY=0` | 1️⃣ `<workspace>/skills/`<br/>2️⃣ `<workspace>/.agents/skills/`<br/>3️⃣ `~/.agents/skills/` (сюда устанавливает xskill)<br/>**copy + reverse_sync** (начиная с v0.5.1a2, fix junction-aware cleanup включает issue #35): openclaw делает проверку realpath для всех не-bundled записей, symlink/junction, выходящие за корень, отклоняются → режим copy; цели типа junction определяются через `_is_link_or_junction`, после чего используется `unlink` вместо `shutil.rmtree`<br/>4️⃣ `~/.openclaw/skills/`<br/>5️⃣ `<install>/skills/` (bundled, 53 штуки)<br/>6️⃣ `skills.load.extraDirs[]` + plugin-скилы (низший приоритет)<br/>Все корни поддерживают одноуровневую группировку `<root>/<group>/<skill>/` | **Workspace > Project-agent > Personal-agent > Managed > Bundled > Extra** (высокий→низкий)<br/>дедупликация через `fs.realpathSync`<br/>debounce watcher по умолчанию 250 мс | В системный промпт заранее внедряется XML `<available_skills>` (с `<location>`); tool call отсутствует<br/>Формула по символам: `195 + Σ(97 + name + desc + location)` символов (после XML-экранирования), 97 символов ≈ 24 токена |
| **openclaw-mac** | Как в Linux | Как в Linux (множество mac-only скилов: `apple-notes`/`things-mac`/`peekaboo` и др.) | Как в Linux | Как в Linux |
| **openclaw-win** | `%USERPROFILE%\.openclaw\agents\...\<sid>.trajectory.jsonl` | Как в Linux | Как в Linux (mac-only скилы отфильтровываются через `metadata.openclaw.os: ["darwin"]`) | Как в Linux |
| **hermes-linux** | **Двойная запись**:<br/>основная: `~/.hermes/state.db` (SQLite + WAL + FTS5)<br/>избыточная: `~/.hermes/sessions/<YYYYMMDD_HHMMSS_xxx>.jsonl`<br/>перекрытие: `HERMES_HOME` (может указывать на Docker `/opt/data`, поддерживается режим профилей `<root>/profiles/<name>`) | local: `<HERMES_HOME>/skills/<...>/SKILL.md` (поддерживается вложенность категорий, на этой машине 12+ категорий)<br/>external только чтение: `skills.external_dirs[]` в `config.yaml`<br/>optional: `<HERMES_HOME>/optional-skills/` или `HERMES_OPTIONAL_SKILLS` | **Local > External** (при одинаковом имени побеждает local); optional — это package-installed extras, идёт отдельным списком | Три пути:<br/>(a) slash-команда `/skill-name`, вызывается пользователем<br/>(b) `skill_view(name, file_path)` — инструмент ленивого подтягивания файлов<br/>(c) при старте промпта внедряется блок `name + description + [Skill config: ...]` |
| **hermes-mac** | Как в Linux | Как в Linux | Как в Linux | Как в Linux |
| **hermes-win** | `%USERPROFILE%\.hermes\state.db` + JSONL; в режиме профилей разделители путей нужно преобразовывать | Как в Linux | Как в Linux | Как в Linux |

## Версии, исследованные на этой машине (момент сбора данных: 2026-05-13)

| Экосистема | Версия | Источник | Данные на этой машине |
|---|---|---|---|
| Claude Code | (поставляется с CLI, отдельная версия не указана) | `~/.claude/projects/` | ✅ траектории нескольких проектов |
| Gemini CLI | `0.44.0-nightly.20260512.g022e8baef` (`/home/user/learn/gemini-cli/package.json:3`) | clone апстрима | ✅ `~/.gemini/tmp/work/...` |
| OpenCode | `bun@1.3.13`, следует dev-ветке (время коммита 2025-Q4) | clone апстрима | ✅ `~/.local/share/opencode/opencode.db` (3 сессии) |
| Codex | nightly-воркспейс `codex-rs/` (package.json отдельно npm-версию не указывает) | clone апстрима | ❌ codex CLI на этой машине не установлен |
| **OpenClaw** | **`2026.5.7 (eeef486)`** | npm глобально: `~/.nvm/versions/node/v24.14.1/lib/node_modules/openclaw/`; репозиторий исходников `github.com/openclaw/openclaw` (MIT, наличие подтверждено); частичный clone на этой машине `~/openclaw/` (root + apps + .agents/skills; src/packages/extensions из-за сетевых ограничений загружены не полностью) | ✅ `~/.openclaw/agents/main/sessions/*.trajectory.jsonl` (3 сессии, 56 / 84 / 175 событий, типы событий: `session.started / trace.metadata / context.compiled / prompt.submitted / model.completed / trace.artifacts / session.ended`) |
| **Hermes** | **`v0.9.0 (2026.4.13)`**, Python 3.11.13 | форк на этой машине `~/hermes-agent/` | ✅ `~/.hermes/state.db` (216 сессий × 2135 сообщений) + `~/.hermes/sessions/*.jsonl` |

## Правила определения home_dir на разных платформах

Все экосистемы производят пути от `home_dir`. Значения `home_dir` на трёх платформах:

| ОС | Значение `home_dir` | Способ перекрытия |
|---|---|---|
| Linux | `$HOME`, например `/home/user` | — |
| macOS | `$HOME`, например `/Users/admin` | — |
| Windows | `%USERPROFILE%`, например `C:\Users\admin` | — |

Специфичные для экосистем переменные окружения для перекрытия home:

| Экосистема | Переменная окружения | Поведение |
|---|---|---|
| Gemini CLI | `GEMINI_CLI_HOME` | Перекрыывает весь `home_dir`, все `.gemini/*` переезжают следом |
| Codex | `CODEX_HOME` | Перекрыывает весь корень `~/.codex/` (включая `sessions/`, `skills/`, `skills/.system/` и возможный `state.db`) |
| OpenCode | `OPENCODE_DB`, `$XDG_DATA_HOME`, `OPENCODE_TEST_HOME` | Перекрыывает только путь к БД / корень данных / `home` |
| OpenClaw | `OPENCLAW_TRAJECTORY` (`=false` отключает), `OPENCLAW_TRAJECTORY_DIR` | Управляет переключателем записи траекторий на диск и каталогом |
| Hermes | `HERMES_HOME`, `HERMES_OPTIONAL_SKILLS` | Перекрытие всего корня (включая режим Docker `/opt/data` и режим профилей `<root>/profiles/<name>`) |
| Claude Code | (явного перекрытия home нет) | — |

## Сравнение форматов хранения траекторий (определяет стратегию watcher)

| Экосистема | Формат | Стиль инкрементальности | Дружелюбность к inotify/poll |
|---|---|---|---|
| Claude Code | JSONL, append-only | Асинхронная пакетная дозапись (`drainWriteQueue`), mode 0600 | ✅ работает построчный tail |
| Gemini CLI | JSONL, **запись+инкремент**: строки `ChatRecord` чередуются со строками `{"$set":...}` | Синхронная дозапись; каждое событие сразу попадает на диск | ✅ но ингест должен распознавать семантику обновлений `$set` |
| Codex | JSONL, append-only<br/>Дополнительный SQLite (`state.db`) служит только индексом потоков / телеметрией, траектории **не** хранит | Потоковая поштучная дозапись (mpsc на 256 слотов), с явными `Flush`/`Shutdown` | ✅ |
| OpenCode | **SQLite (WAL)**, drizzle ORM; три таблицы session/message/part разделены | Каждая операция — атомарная транзакция; `message.data` — это JSON-in-text | ❌ обязателен cursor poll (`SELECT WHERE time_updated > ?`) либо подключение плагина opencode |
| OpenClaw | JSONL trace-событий (каждая строка содержит `traceSchema/schemaVersion/seq/sourceSeq/ts/type/data`); указатель `.trajectory-path.json` в том же каталоге; транскрипт находится в `model.completed.data.messagesSnapshot` (**не** в отдельных tool/llm-событиях) | Синхронная постановка в очередь → запись файла через очередь; одно событие ≤256 КиБ (при превышении обрезается, внутри строки стоит метка truncated), **один живой файл ≤10 МиБ считается заполненным** (дозапись прекращается; 50 МиБ — это лимит импорта `/export-trajectory`, а не лимит записи на диск) | ✅ построчный tail; glob обязан использовать `*.trajectory.jsonl`, чтобы исключать runtime `*.jsonl` + бэкапы `*.jsonl.bak-*` + сбросы `*.jsonl.reset.*Z` |
| Hermes | **Двойная запись**: SQLite (WAL+FTS5) — основное хранилище + избыточный legacy-путь JSONL, mtime синхронизируется | Транзакции SQLite; дозапись JSONL; на этой машине 216 сессий × 2135 сообщений | SQLite — через cursor poll; JSONL — построчный tail (но нужно исключать `request_dump_*.json`) |

## Поддерживается xskill / ожидает интеграции

| Экосистема | Текущий статус xskill | Ключевой код |
|---|---|---|
| Claude Code | **Поддерживается** (проверено на Linux) | `src/xskill/ecosystems.py:42` `install_to_claude_code` / `ingest_claude_code_sessions`; `src/xskill/adapters.py` `_adapt_claude_code_jsonl` |
| Gemini CLI | **Не поддерживается**, проект см. в [`gemini-cli.md`](./gemini-cli.md) | Предполагается добавить `install_to_gemini_cli` / `ingest_gemini_cli_sessions` / `_adapt_gemini_chat_jsonl` |
| OpenCode | **Не поддерживается**, проект см. в [`opencode.md`](./opencode.md) (нужно расширить spec `KNOWN_ECOSYSTEMS`, внедрив `source_kind: sqlite`) | Предполагается добавить `install_to_opencode` / `ingest_opencode_sessions` / `_adapt_opencode_sqlite` |
| ngagent | **Поддерживается** (корпоративная ветка opencode, схема совпадает; отдельный документ не пишется, отличия — в строке ngagent-linux этой таблицы) | `src/xskill/ecosystems/ngagent.py`: `install_to_ngagent` + `NGAGENT_SPEC`, SqliteIngester общий с opencode |
| Codex | **Не поддерживается**, проект см. в [`codex.md`](./codex.md) | Предполагается добавить `install_to_codex` / `ingest_codex_sessions` / `_adapt_codex_rollout_jsonl` |
| OpenClaw | **Поддерживается частично**: adapter / ingester / базовый install влиты (`openclaw@2026.5.7`); настоящий e2e выявил, что openclaw отклоняет symlink-escape → перевод install в режим copy + добавление моста обратной синхронизации dest→source ещё не влиты, подробнее см. [`openclaw-install-fix.md`](./openclaw-install-fix.md) | Уже есть `install_to_openclaw` / `ingest_openclaw_sessions` / `_adapt_openclaw_trajectory_jsonl`; install_to_openclaw нужно перевести на copy + добавить `reverse_sync_openclaw_dest` |
| Hermes | **Не поддерживается**, проект см. в [`hermes.md`](./hermes.md); на этой машине есть данные (`hermes@0.9.0`) | Предполагается добавить `install_to_hermes` / `ingest_hermes_sessions` / `_adapt_hermes_sqlite` |
| Trae | **Поддерживается** (IDE `workspaceStorage/state.vscdb` + Agent CLI `trajectory_*.json`; тестов немного) | `src/xskill/ecosystems/trae.py`: `TraeIngester` / `install_to_trae` / `_adapt_trae_*`; подробнее см. [`trae.md`](./trae.md) |

## Заявление о достоверности данных

- **Строки Linux**: пути всех пяти экосистем — claude-code / gemini-cli / opencode / openclaw / hermes — проверены на этой машине вживую (`~/.claude/projects/-home-user-traj2skill/...`, `~/.gemini/tmp/work/chats/...`, `~/.local/share/opencode/opencode.db` с 3 реальными сессиями, `~/.openclaw/agents/main/sessions/*.trajectory.jsonl`, `~/.hermes/state.db` с 216 сессиями). **Codex на этой машине не установлен**, все пути получены статическим выводом из исходников Rust апстрима (`codex-rs/`).
- **Строки macOS**: на Mac лично не проверялось, экстраполировано по принципу «POSIX как в Linux», в соответствии с формулировкой раздела «Platforms» в README. Для OpenCode учтите: xdg-basedir на macOS не использует `~/Library/Application Support`; OpenClaw на mac — основная площадка (множество mac-only скилов).
- **Строки Windows**: **на Windows лично не проверялось**. Пути основаны на коде (для Gemini см. `packages/core/src/utils/paths.ts:18-27`; OpenCode зависит от xdg-basedir, поведение которого на Windows нестандартно; для Claude Code / OpenClaw / Hermes пути выведены из стандартного поведения `os.homedir()` / `Path.home()`). Перед продакшн-деплоем нужно один раз проверить вживую на Windows.

## Подробная документация

- [Точка интеграции Claude Code](./claude-code.md)
- [Точка интеграции Gemini CLI](./gemini-cli.md)
- [Точка интеграции OpenCode](./opencode.md)
- [Точка интеграции Codex](./codex.md)
- [Точка интеграции OpenClaw](./openclaw.md)
- [Точка интеграции Hermes](./hermes.md)
- [Точка интеграции Trae](./trae.md)
