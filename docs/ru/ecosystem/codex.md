> 🌐 Перевод с китайского (оригинал: [codex.md](../../ecosystem/codex.md)). Машинный перевод может быть неточным; при расхождениях верьте оригиналу.

# Codex: поверхность интеграции

> Официальный CLI OpenAI [`codex`](https://github.com/openai/codex) (реализация на Rust). Документ составлен по исходному коду локального клона `/home/user/learn/codex/` (рабочее пространство `codex-rs/`).
>
> Codex CLI на этой машине не установлен (`~/.codex/` не существует); все пути получены из исходного кода + раннего сравнительного исследования. **Колонку «проверено на Linux» нужно заполнить после фактического запуска codex**.

## 1. Контекст: отличия от CC / Gemini / OpenCode

В модели skill Codex согласован с остальными тремя (YAML frontmatter + `SKILL.md`), но есть две особенности:

- **4 уровня scope вместо 3**: помимо repo / user / system есть ещё **admin scope** (`/etc/codex/skills/`), явно зарезервированный для корпоративных развёртываний MDM.
- **Дополнительный metadata-файл `agents/openai.yaml`**: наравне с `SKILL.md` может существовать одноимённый `agents/openai.yaml`, объявляющий `interface / dependencies / policy` (включая `display_name`, `icon_small`, `brand_color`, `allow_implicit_invocation`, `products: [Product]` и т.д.). Это уникально для Codex; CC / Gemini / OpenCode это не распознают. **xskill достаточно записать `SKILL.md`; выводить `openai.yaml` не нужно**.

Формат trajectory ближе всего к CC: JSONL append-only. Но есть **боковая база состояния SQLite** (`codex_state::StateRuntime`, хранит thread index / telemetry), трогать которую xskill не должен.

## 2. Механизм загрузки skill

### 2.1 Каталог загрузки (выводится из ConfigLayer; источник: `codex-rs/core-skills/src/loader.rs:267-336`)

| Scope | Путь | Источник layer |
|---|---|---|
| **Repo** | `<repo>/.codex/skills/`<br/>`<repo>/.agents/skills/` (каталоги на всех уровнях между project_root и cwd) | `ConfigLayerSource::Project` + `repo_agents_skill_roots` |
| **User** | `$CODEX_HOME/skills/` (устарело, комментарий `/* Deprecated */`)<br/>`$HOME/.agents/skills/` | `ConfigLayerSource::User` |
| **System** | `$CODEX_HOME/skills/.system/` (**встроенные skill при запуске извлекаются сюда**) | особое: не config layer, копируются через `install_system_skills` |
| **Admin** | `/etc/codex/skills/` (Unix) | `ConfigLayerSource::System` |

Встроенные skill: в репозитории в `codex-rs/skills/src/assets/samples/` лежат три — `skill-creator`, `plugin-creator`, `skill-installer`; при запуске они встраиваются в бинарник через `include_dir!` и записываются в `$CODEX_HOME/skills/.system/`, при этом поддерживается маркер `.codex-system-skills.marker` для защиты от повторной записи.

`$CODEX_HOME` по умолчанию равен `~/.codex/`, может быть переопределён через env.

### 2.2 Порядок загрузки

Код: `codex-rs/core-skills/src/loader.rs:210-217`

```rust
fn scope_rank(scope: SkillScope) -> u8 {
    match scope {
        SkillScope::Repo => 0,   // наивысший приоритет
        SkillScope::User => 1,
        SkillScope::System => 2,
        SkillScope::Admin => 3,  // низший приоритет
    }
}
```

**Repo > User > System > Admin**: чем меньше значение rank, тем выше приоритет. Для одноимённых skill берётся тот, у которого rank минимален; внутри одного rank — дедупликация по path.

### 2.3 Инструмент чтения skill

Способ внедрения похож на OpenCode: **список skill + метаданные предварительно внедряются в системный промпт**, а модель сама читает SKILL.md инструментом Read. Доказательство: в `protocol.rs:100` `SKILLS_INSTRUCTIONS_OPEN_TAG = "<skills_instructions>"` оборачивает блок внедрения skill; форма, наблюдаемая в тесте `core/src/session/tests.rs:1516`:

```xml
<skill>
<name>demo</name>
<path>/tmp/skills/demo/SKILL.md</path>
use [$calendar](app://calendar)
</skill>
```

Обратите внимание: Codex внедряет абсолютный путь `<path>` (не file:// URL, в отличие от OpenCode), и в body встроено **разрешение mention** (`$calendar` → app URL).

**Управление бюджетом**: в survey упоминается «≤ 2% ctx или 8000 chars»; при превышении запихиваются только name+description, а body читается после активации. Skill уровня `SkillScope::System` (то есть встроенный `skill-creator`) по правилам, возможно, всегда получает внедрённый полный body — таков механизм, позволяющий модели-активатору и дальше дистиллировать skill самостоятельно.

### 2.4 Поля frontmatter (отличаются от CC / Gemini / OpenCode)

`codex-rs/core-skills/src/loader.rs:38-46`:

```yaml
---
name: skill-creator          # ≤ 64 chars
description: ...             # ≤ 1024 chars
metadata:
  short-description: ...     # опционально, ≤ 1024 chars, уникально для Codex
---
```

`name`, `description` — общий минимальный набор; `metadata.short-description` специфичен для Codex, но *опционален*; xskill его не пишет — на чтение в других экосистемах это не влияет.

### 2.5 Совместимость с symlink

Явная настройка `follow_links` в исходном коде не обнаружена; Rust `std::fs::read_dir` по умолчанию следует за symlink, так что должно быть совместимо. **Перед развёртыванием один раз проверить на практике**.

## 3. Механизм приёма trajectory

### 3.1 Путь к файлу

```
{codex_home}/sessions/{YYYY}/{MM}/{DD}/rollout-{YYYY-MM-DDThh-mm-ss}-{thread-uuid}.jsonl
```

Доказательство: `codex-rs/rollout/src/recorder.rs:1329-1346`, `precompute_log_file_info()`; путь строится через `time::OffsetDateTime::now_local()`; двоеточия заменяются на `-` для совместимости с файловой системой.

Значение `codex_home` (выведено + подсказки из исходного кода):
- По умолчанию: `~/.codex/`
- Переопределение через env: `CODEX_HOME`

Путь архивных сессий — `{codex_home}/archived_sessions/` (`codex-rs/rollout/src/lib.rs:23`); xskill по умолчанию принимает и активные, и архивные траектории одновременно, а при одинаковом session id выбирает только источник с самым свежим mtime.

### 3.2 Структура строк JSONL

Каждая строка = `RolloutLine { timestamp, item: RolloutItem }`. `RolloutItem` — tagged union; распространённые типы (из survey и констант исходного кода):

| Вариант `item` | Значение |
|---|---|
| `SessionMeta` | только первая строка; метаданные session |
| `ResponseItem` | ответ модели (сообщение / tool call / function output) |
| `EventMsg` | поток событий (включая счётчики токенов, `EventMsg::TokenCount`) |
| `TurnContext` | контекст каждого turn (cwd / approval / sandbox / model и т.д.) |
| `Compacted` | событие сжатия контекста |

**SessionMeta** (`codex-rs/protocol/src/protocol.rs:2701-2732`):

```rust
pub struct SessionMeta {
    pub id: ThreadId,
    pub forked_from_id: Option<ThreadId>,
    pub timestamp: String,
    pub cwd: PathBuf,                        // ← место, откуда xskill берёт cwd (есть уже в первой строке)
    pub originator: String,                  // "codex-cli" / "vscode" / "atlas" / "chatgpt"
    pub cli_version: String,
    pub source: SessionSource,
    pub thread_source: Option<ThreadSource>,
    pub agent_nickname: Option<String>,
    pub agent_role: Option<String>,
    pub agent_path: Option<String>,
    pub model_provider: Option<String>,
    pub base_instructions: Option<BaseInstructions>,
    pub dynamic_tools: Option<Vec<DynamicToolSpec>>,
    pub memory_mode: Option<String>,
}
```

**cwd сразу в первой строке** — столько же удобства, сколько в CC (не нужно обходным образом искать каталог и не нужно, как у Gemini, читать боковой файл `.project_root`).

### 3.3 Характеристики записи

- **Потоковая поштучная append-запись**: `codex-rs/rollout/src/recorder.rs:1376`, `RolloutWriterState`, mpsc на 256 слотов → фоновая задача пишет на диск.
- Явные операции `Flush` / `Shutdown`; при сбое I/O незаписанный остаток сохраняется и повторяется.
- **Дружелюбно к inotify** ✅ — каждая строка JSONL сразу ложится на диск и её можно читать через tail; текущая идея watcher'а в xskill может быть использована повторно.

### 3.4 Боковая SQLite (не относится к приёму trajectory)

`codex-rs/rollout/src/state_db.rs:27`, `StateDbHandle = Arc<codex_state::StateRuntime>`. Расположение определяется через `config.sqlite_home()` (предположительно `$CODEX_HOME/state.db` или подобное); хранит thread index + telemetry и нужен только самому codex для вывода списка session / ускорения работы. **xskill трогать это не должно**; источник истины для trajectory — JSONL.

## 4. Дизайн интеграции xskill

### 4.1 Сторона установки

Полностью симметрично `install_to_claude_code` / `install_to_gemini_cli`:

| side | Целевой путь |
|---|---|
| main | `<home>/.agents/skills/<name>/` (рекомендуется, общая точка для экосистем)<br/>или `<home>/.codex/skills/<name>/` (официально помечено deprecated, следует избегать) |
| staging | symlink target → `<skill_path>/../.canary/<name>/` |

Или на уровне проекта: `<repo>/.codex/skills/<name>/` (то же место, где лежат встроенные примеры репозитория codex вроде `.codex/skills/code-review/`).

**Важно**: официальный user-путь `$CODEX_HOME/skills/` уже помечен deprecated; новые развёртывания должны писать только в `~/.agents/skills/`. xskill по умолчанию может использовать `.agents/skills/` — это автоматически совместимо с Codex + Gemini + OpenCode (возможно, и с CC, если там поддержат `.agents/skills`), и это вариант с наименьшими затратами на установку.

Совместимость symlink нужно один раз проверить на Codex (в исходном коде нет явного управления follow_links; поведение std::fs по умолчанию это позволяет).

### 4.2 Сторона приёма

Используется та же схема моста через JSONL:

```
src/xskill/adapters.py
  + _adapt_codex_rollout_jsonl(jsonl_path) -> AdaptedTraj
      # 1. Первая строка RolloutLine{item: SessionMeta}: взять id, cwd, originator, cli_version
      # 2. Последующие строки: раздать по ResponseItem / EventMsg / TurnContext / Compacted
      # 3. Сборка timeline: user msg / assistant msg / tool calls / token usage
      # 4. При отсутствии ключевых полей — raise (правило 1 из CLAUDE.md: не писать fallback)
```

### 4.3 Инкремент спеки KNOWN_ECOSYSTEMS

```python
{
    "id": "codex",
    "source_kind": "jsonl",
    "source_subpath": ".codex",
    "bridge": "codex_rollout_jsonl",
}
```

`detect_known_ecosystems()` регистрирует Codex при наличии `<home>/.codex/`, поэтому среды, где остались только архивные траектории, тоже не будут упущены.

### 4.4 Конфигурация watcher

- Корень: `<codex_home>/`.
- Глоб активных: `sessions/*/*/*/rollout-*.jsonl`.
- Глоб архивных: `archived_sessions/rollout-*.jsonl`.
- Траектории читаются как стабильные снимки после барьера stability (settle); большие файлы обрабатываются потоковым adapter'ом по пути, и вся UTF-8 история не загружается в память целиком.

### 4.5 Что не требуется

- **Не нужен новый формат SKILL.md**: YAML frontmatter `name + description` совместим; `metadata.short-description` опционален и может не писаться.
- **Не нужно трогать SQLite**: state_db — это боковой индекс.
- **Нужно обходиться без поиска cwd**: `SessionMeta.cwd` лежит прямо в первой строке JSONL.
- **Не нужно обрабатывать admin scope**: xskill достаточно писать в user scope (`~/.agents/skills/`); admin scope зарезервирован для корпоративных развёртываний MDM.

## 5. Различия платформ

| ОС | `codex_home` по умолчанию | Примечание |
|---|---|---|
| Linux | `~/.codex/` (`dirs::home_dir()`) | codex на этой машине не установлен, не проверялось |
| macOS | как в Linux | не проверялось |
| Windows | `%USERPROFILE%\.codex\` (стандартное поведение `dirs::home_dir()` на Win) | не проверялось; в имени rollout-файла `:` уже заменён на `-` для совместимости с NTFS (прямо указано в комментарии `recorder.rs:1339`) |

Переменные окружения:

| Переменная | Влияние |
|---|---|
| `CODEX_HOME` | Полностью переопределяет корень `~/.codex/` |

Admin scope (`/etc/codex/skills/`) — только Unix; поведение `ConfigLayerSource::System` на Windows требует дополнительного изучения исходного кода (не входит в поверхность интеграции xskill, здесь не разбирается).

## 6. Известные подводные камни

1. **`$CODEX_HOME/skills/` устарел**: в исходном коде `loader.rs:294` комментарий «Deprecated user skills location, kept for backward compatibility». xskill не должен писать сюда; следует писать только в `~/.agents/skills/`.
2. **Глубина пути не фиксирована**: у Codex `sessions/YYYY/MM/DD/*.jsonl` на один уровень разбиения по датам больше, чем у CC `projects/<encoded-cwd>/*.jsonl`. Дизайн `source_subpath + watch glob` должен учитывать обе глубины.
3. **`SessionSource` — несколько источников**: `Cli` / `VSCode` / `Custom("atlas")` / `Custom("chatgpt")` идут через один и тот же rollout-файл (`lib.rs:24-31`). Дистилляция xskill, возможно, должна разбивать их по bucket'ам по source (стиль бесед с разных входов сильно различается).
4. **forked session**: `SessionMeta.forked_from_id` означает, что эта session получена fork'ом от другой session. Если xskill при приёме будет считать её совершенно новой независимой траекторией, это завысит «общее число сессий» — но на дистилляцию skill это не влияет (каждая независимая trajectory по-прежнему остаётся законной единицей дистилляции).
5. **archived sessions**: по умолчанию `archived_sessions/` не принимается, чтобы не разбавлять данные устаревшей информацией; если пользователь вручную архивирует *заслуживающую дистилляции* сессию, она сейчас потеряется. В будущем можно добавить флаг `--include-archived`.
6. **Встроенные skill в System scope**: встроенный у codex `skill-creator` пересекается по взгляду с функцией «автоматической дистилляции» самого xskill. Они не конфликтуют (один запускается промптом и создаёт skill интерактивно, другой сканирует историю в фоне), но для пользовательского опыта это нужно чётко описать в документации.

## 7. План приёмки

Согласно правилу 2 из `CLAUDE.md`, «E2E интеграционный тест»:

1. Установить codex: `npm i -g @openai/codex`, один раз запустить `codex`, чтобы он сгенерировал `~/.codex/`.
2. Запустить `xskill serve` и убедиться в логе «detected codex_cli at ~/.codex/sessions».
3. Провести несколько раундов интерактивного диалога с codex, чтобы в `sessions/YYYY/MM/DD/rollout-*.jsonl` появились новые файлы.
4. Дождаться, пока watcher xskill их подхватит → дистилляция → запись skill в `~/.xskill/skill/<name>/`.
5. Проверить, что symlink `~/.agents/skills/<name>/` успешно создан.
6. Открыть новую сессию codex и задать вопрос, запускающий skill; через `codex --verbose` или лог проверить, содержит ли блок `<skills_instructions>` в системном промпте этот skill.
7. Canary-путь: после переключения symlink target staging → `.canary/<name>/` codex видит новую версию.






