> 🌐 Перевод с китайского (оригинал: [openclaw.md](../../ecosystem/openclaw.md)). Машинный перевод может быть неточным; при расхождениях верьте оригиналу.

# Интерфейс подключения OpenClaw

> [`openclaw`](https://www.npmjs.com/package/openclaw) (npm-пакет, реализация на Node). Репозиторий исходного кода: [`github.com/openclaw/openclaw`](https://github.com/openclaw/openclaw) (MIT).
>
> **Версия на этой машине: `openclaw@2026.5.7 (eeef486)`**, место глобальной установки npm — `~/.nvm/versions/node/v24.14.1/lib/node_modules/openclaw/`; частичная копия исходников склонирована в `~/openclaw/` (ветки `src/` / `packages/` / `extensions/` загружены не полностью из-за сетевых ограничений, поэтому фактами в этом документе служат официальные доки `docs/tools/*.md` внутри npm-установки + замеры по реальным трекам в `~/.openclaw/agents/main/sessions/` на этой машине + файлы `AGENTS.md` / `VISION.md` / `CHANGELOG.md` в корне репозитория). js-файлы в npm dist минифицированы, константы из них обратно не восстановить.
>
> **Момент сбора данных: 2026-05-19** (сверены типы событий trajectory.jsonl / ограничения по размеру / форма OPENCLAW_TRAJECTORY).

## 1. Контекст: уникальное позиционирование OpenClaw

OpenClaw — не coding agent внутри IDE, а **универсальный personal agent с приоритетом macOS** (совместим с Linux): из коробки 53+ bundled skill, покрывающие интеграции с инструментами «повседневной жизни/работы» — Apple Notes / Reminders / Sonos / Hue / Whisper / Spotify / Slack / Discord / Trello / Things и другими. По модели исполнения: Gateway daemon + мультиагентные workspace + публичный реестр skill ClawHub.

Философия дизайна похожа на OpenCode (XML-инъекция + отсутствие tool), но **иерархия каталогов самая сложная**: 6 источников загрузки skill, каждый plugin может добавлять собственные skill, плюс удалённый реестр ClawHub — в целом больше всего похоже на многослойный mount в экосистеме Linux desktop.

## 2. Механизм загрузки Skill

### 2.1 Каталоги загрузки (официально авторитетно, по приоритету **высокий → низкий**)

Источник: `<install>/docs/tools/skills.md` (путь установки на этой машине, раздел «Locations and precedence»)

| # | Источник | Путь |
|---|---|---|
| 1 | **Workspace skills** | `<workspace>/skills/` |
| 2 | **Project agent skills** | `<workspace>/.agents/skills/` |
| 3 | **Personal agent skills** | `~/.agents/skills/` |
| 4 | **Managed/local skills** | `~/.openclaw/skills/` |
| 5 | **Bundled skills** | `<install>/skills/` (входят в npm pkg, на этой машине 53 штуки: `apple-notes`, `things-mac`, `sonoscli`, ...) |
| 6 | **Extra skill folders** | `skills.load.extraDirs[]` (config, низший приоритет) |

`<workspace>` — рабочий каталог текущего agent; при нескольких agents у каждого свой отдельный workspace (workspace дефолтного agent `main` находится в `~/.openclaw/workspace/`).

**Пути с группировкой**: все корни skill дополнительно поддерживают **группировку первого уровня** (`<root>/<group>/<skill>/SKILL.md`), чтобы удобно было раскладывать сторонние skill по темам; xskill при установке skill по-прежнему может класть плоско по схеме `<root>/<name>/SKILL.md`.

**Skill Codex не общие**: OpenClaw **не** считает нативный `$CODEX_HOME/skills/` CLI Codex корнем skill (в режиме harness Codex используется изолированный per-agent Codex home). Чтобы занести Codex-скиллы в OpenClaw, нужно вручную выполнить `openclaw migrate codex` или выборочно скопировать через `--skill <name>` в workspace OpenClaw. Это напоминание для xskill: **установка копии для Codex + копии для OpenClaw не связываются автоматически**.

**Plugin skills — особый путь**: каждый plugin объявляет `skills/` в своём корне, а затем они симлинкуются в `~/.openclaw/plugin-skills/<plugin-id>/`. Проверено на этой машине:

```
~/.openclaw/plugin-skills/browser-automation -> 
    ~/.nvm/.../openclaw/dist/extensions/browser/skills/browser-automation
```

Plugin skill сливаются на **тот же уровень, что и Extra dirs** (низший приоритет) и могут быть перекрыты skill более высокого уровня с тем же именем.

### 2.2 Порядок загрузки и конфликты

`Workspace > Project-agent > Personal-agent > Managed > Bundled > Extra`. **Побеждает более высокий приоритет**. В доках прямо сказано: "Same name in multiple places → highest source wins".

Дедупликация через `fs.realpathSync` по inode (опрос это подтвердил). Симлинки поддерживаются.

### 2.3 Инструмент чтения Skill: без tool, XML-инъекция

Как и в OpenCode, при старте метаданные всех eligible skill форматируются в XML и инжектируются в system prompt (раздел «Token impact» в `docs/tools/skills.md` приводит **точную формулу стоимости в символах**):

```
total_chars = 195 + Σ (97 + len(name_escaped) + len(description_escaped) + len(location_escaped))
```

Поля проходят XML-экранирование (`& < > " '` → `&amp; &lt; &gt; &quot; &#39;`), фактическая длина раздувается. При оценке ~4 символа/токен в стиле OpenAI, **97 символов на skill ≈ 24 токена** плюс токены на сами длины полей.

Инъекцию выполняет `formatSkillsForPrompt` модуля `pi-coding-agent`. **Инструмента activate_skill нет**; модель напрямую видит `<location>` и затем подтягивает SKILL.md обычным инструментом чтения файлов.

**Особый случай: backend `claude-cli`** — если пользователь использует Claude Code CLI в качестве бэкенда (`agents.defaults.backend: "claude-cli"`), OpenClaw **материализует** eligible skill текущего turn'а как **плагин Claude Code** и пробрасывает его в CC через `--plugin-dir`, позволяя CC использовать нативный парсер skill (при этом приоритеты / allowlist / gating по-прежнему контролирует OpenClaw). Следствие для xskill: **когда на одной машине у пользователя одновременно установлены CC + OpenClaw и используется backend claude-cli, OpenClaw «не увидит через CC skill, установленные xskill в `~/.claude/skills/`»** — он зеркалит в CC только собственные eligible skill OpenClaw. Поэтому xskill обязан независимо установить копию в корень skill OpenClaw, нельзя полагаться на то, что «копия для CC попутно будет видна OpenClaw».

### 2.4 Agent allowlist (уникальная фича)

Для каждого agent можно отдельно настроить `agents.list[<id>].skills: [...]`, ограничивая видимое подмножество skill — установка skill ещё не означает, что agent его видит. При развёртывании skill xskill отвечает только за «установку в соответствующий каталог», видимость настраивает пользователь.

### 2.5 Snapshot + Watcher

**Skill snapshot** фиксируется на старте сессии (раздел «Snapshots and refresh» в `docs/tools/skills.md`); внутри одной сессии библиотека skill перечитывается. Список skill может обновиться в середине сессии двумя триггерами:

1. **Skills watcher** (`skills.load.watch: true`, по умолчанию debounce `watchDebounceMs: 250`) — следит за изменениями `SKILL.md`, вступает в силу со следующего turn'а.
2. **Появление нового macOS remote node** (Linux gateway + удалённый mac) — при обнаружении бинарников, нужных mac-only skill, на новой машине OpenClaw автоматически помечает эти skill как eligible.

Если пользователь включил **плагин Skill Workshop** (по умолчанию disabled, `plugins.entries.skill-workshop`), он после записи нового skill **активно обновляет snapshot**, что ещё оперативнее, чем watcher.

Влияние на xskill: **после изменения SKILL.md xskill запущенная сессия не увидит изменение сразу — нужна новая сессия или hot reload по триггеру watcher'а**. То же верно для canary-переключения цели симлинка. **Если при установке skill xskill у пользователя уже открыт Skill Workshop**, теоретически две системы будут конкурировать за один и тот же каталог `<workspace>/skills/`, но документация OpenClaw явно указывает, что Skill Workshop пишет **только** в `<workspace>/skills`, а xskill, если работает через `~/.agents/skills/` или `~/.openclaw/skills/`, конфликта не создаст.

### 2.6 Gating (фича, отсутствующая во всех других экосистемах)

`metadata.openclaw.requires.{bins,anyBins,env,config}` фильтрует skill при загрузке. Например, требование `bins: ["uv"]` — если `uv` отсутствует в PATH, skill скрыт. Поле `os: "darwin"|"linux"|"win32"` ограничивает платформу. Если в SKILL.md, генерируемом xskill, эти поля не указаны, skill по умолчанию всегда доступен — как и в других экосистемах.

### 2.7 Frontmatter SKILL.md

Минимальные поля те же, что и в других экосистемах (`name + description`), опциональные уникальные поля:

```yaml
---
name: image-lab
description: Generate or edit images via a provider-backed image workflow
homepage: https://...
user-invocable: true           # Whether to expose as /image-lab slash command
disable-model-invocation: false # Whether to prevent autonomous model invocation
command-dispatch: tool          # Dispatch directly to tool without going through the model
command-tool: image_generate
command-arg-mode: raw           # Forward raw args as-is to the tool on tool dispatch
metadata:
  {
    "openclaw": {
      "always": false,
      "emoji": "🎨",
      "os": ["darwin", "linux"],
      "requires": { "bins": ["uv"], "env": ["GEMINI_API_KEY"], "config": ["browser.enabled"] },
      "primaryEnv": "GEMINI_API_KEY",
      "install": [...]
    }
  }
---
```

**Ключевой момент**: `metadata` должен быть **однострочным JSON** («The parser used by the embedded agent supports single-line frontmatter keys only»). Многострочный YAML metadata не распознаётся. Если xskill пишет SKILL.md только с `name + description` — проблем нет; если позже понадобится OpenClaw-specific metadata, её придётся писать inline-JSON.

**Совместимость со старым**: старые skill с блоком `metadata.clawdbot` распознаются даже при отсутствии `metadata.openclaw` (сохранена обратная совместимость, в новом не использовать).

**Шаблонная переменная `{baseDir}`**: в тексте SKILL.md можно писать `{baseDir}` для ссылки на собственный корень skill (используется в install-скриптах / относительных путях к ресурсам). При дистилляции контента xskill стоит осторожно относиться к occurrence этой строки, чтобы она не была ошибочно заменена.

## 3. Механизм приёма траекторий

### 3.1 Пути файлов (проверено на этой машине)

В одном каталоге OpenClaw одновременно ведёт несколько типов файлов, xskill обязан их точно различать:

```
~/.openclaw/agents/<agent-id>/sessions/<sid>.trajectory.jsonl              ← "структурированная хронология", которую принимает xskill
~/.openclaw/agents/<agent-id>/sessions/<sid>.trajectory-path.json          ← файл-указатель, определяющий расположение runtime trajectory
~/.openclaw/agents/<agent-id>/sessions/<sid>.jsonl                          ← runtime session (поток событий сообщений, внутренний протокол OpenClaw)
~/.openclaw/agents/<agent-id>/sessions/<sid>.jsonl.reset.<ISO>.<ms>Z       ← бэкап старого runtime при сбросе сессии
~/.openclaw/agents/<agent-id>/sessions/<sid>.jsonl.bak-<pid>-<epoch_ms>   ← периодический mirror-бэкап runtime jsonl (на этой машине десятки)
```

В `~/.openclaw/agents/main/sessions/` на этой машине лежит 3 реальные сессии (`06401578…`, `3a725ac2…`, `70dffe85…`) + множество `.bak-*` бэкапов. Glob обязан **точно матчиться на `*.trajectory.jsonl`**, нельзя брать `*.jsonl` — иначе прогонит по десяткам runtime-бэкапов.

`.trajectory-path.json` — файл-указатель:

```json
{
  "traceSchema": "openclaw-trajectory-pointer",
  "schemaVersion": 1,
  "sessionId": "06401578-04d1-492d-b225-c11d5d4437f9",
  "runtimeFile": "/home/user/.openclaw/agents/main/sessions/06401578-04d1-492d-b225-c11d5d4437f9.trajectory.jsonl"
}
```

Переопределение через env (официальные `docs/tools/trajectory.md`):
- `OPENCLAW_TRAJECTORY=0`: полностью отключает запись trajectory (**значение именно "0", а не "false"** — ранее в документации была ошибка)
- `OPENCLAW_TRAJECTORY_DIR`: меняет каталог trajectory (runtime sidecar переезжает в этот каталог, по одному jsonl на сессию)

**Экспорт bundle**: когда пользователь отправляет внутри OpenClaw slash-команду `/export-trajectory` или `/trajectory`, OpenClaw берёт trajectory + transcript + настройки модели этой сессии, редактирует их (redact) и упаковывает в каталог `<workspace>/.openclaw/trajectory-exports/openclaw-trajectory-<session>-<timestamp>/`; каждый bundle содержит `manifest.json / events.jsonl / session-branch.json / metadata.json / artifacts.json / prompts.json / system-prompt.txt / tools.json`. **xskill не потребляет этот export-путь** — это support bundle, который пользователь сам отредактировал перед отправкой, а не живая траектория. xskill достаточно принимать живой `<sid>.trajectory.jsonl`.

### 3.2 Схема JSONL

Каждая строка — trace event, самодокументируемая (`traceSchema/schemaVersion/traceId/seq/sourceSeq/ts/type/data/...`), версионирование схемы простое. На трёх trajectory-файлах этой машины (56 / 84 / 175 событий) проверено, что **всех встречающихся типов событий — 7** (плюс официальный `docs/tools/trajectory.md` упоминает `model.fallback_step`, который тоже появляется при откатах chain'а):

| Диапазон seq | type | Основные поля data | Ценность для xskill |
|---|---|---|---|
| Начало | `session.started` | `trigger / sessionFile / workspaceDir / agentId / messageProvider / toolCount / clientToolCount` | **Обязательно читать**: берём `workspaceDir`, `agentId`, `messageProvider`, `sessionId`, `provider`, `modelId` |
| Начало+ | `trace.metadata` | `capturedAt / harness / model / config / plugins / skills` | Можно читать: получаем **список eligible skill** текущей сессии — чтобы понять, «видела ли эта сессия реально какой-то skill, записанный xskill» |
| Каждый turn | `context.compiled` | `systemPrompt / prompt / messages / tools / imagesCount / streamStrategy` | Можно читать: `messages` — диалог, отправляемый модели на текущем turn'е (**по замерам может быть пуст** — основной носитель transcript в следующей строке); `tools` содержит определения инструментов |
| Каждый turn | `prompt.submitted` | `prompt / systemPrompt / messages / imagesCount` | Та же форма, что и `context.compiled`, это реально отправленная версия |
| Каждый turn | `model.completed` | `assistantTexts / messagesSnapshot / finalPromptText / promptCache / compactionCount / aborted / timedOut...` | **Ядро**: `messagesSnapshot` — **внутренняя история сообщений OpenClaw** (`role: user/assistant/custom` + массив content blocks), transcript xskill **обязан брать отсюда** |
| Опционально | `model.fallback_step` | source/next модель + позиция в chain + advanced/succeeded/exhausted | Можно игнорировать (инфраструктурное событие, не связано с триггером skill) |
| Конец | `trace.artifacts` | `finalStatus / aborted / usage / promptCache / compactionCount / assistantText / toolMetadata` | Можно читать: берём `finalStatus` (success/failed/...) для вывода «успешно ли завершилась эта траектория» |
| Конец | `session.ended` | `status / aborted / externalAbort / timedOut / ...` | Сигнальное событие, подтверждает завершение сессии |

**Пример первой строки** (`session.started`):

```json
{
  "traceSchema": "openclaw-trajectory",
  "schemaVersion": 1,
  "traceId": "06401578-04d1-492d-b225-c11d5d4437f9",
  "source": "runtime",
  "type": "session.started",
  "ts": "2026-05-09T09:16:59.878Z",
  "seq": 1,
  "sourceSeq": 1,
  "sessionId": "06401578-04d1-492d-b225-c11d5d4437f9",
  "sessionKey": "agent:main:main",
  "runId": "b30a7490-5cc7-405b-b64b-55eba093be8a",
  "workspaceDir": "/home/user/.openclaw/workspace",
  "provider": "deepseek",
  "modelId": "deepseek-v4-pro",
  "modelApi": "openai-completions",
  "data": {
    "trigger": "user",
    "sessionFile": ".../<sid>.jsonl",
    "workspaceDir": "...",
    "agentId": "main",
    "messageProvider": "openclaw-weixin",
    "toolCount": 28,
    "clientToolCount": 0
  }
}
```

**Важная корректировка для адаптера xskill** (преждняя документация предполагала события `llm.input/output` / `tool.call/result`, **в реальности их нет**):

- Типов событий `llm.input` / `llm.output` / `tool.call` / `tool.result` **нет**.
- Единственный надёжный источник transcript — **`data.messagesSnapshot` последнего события `model.completed`** (каждый раз это полный снапшот от начала сессии до текущего turn'а — взять последний означает взять всё).
- Список `assistantTexts` — это текстовый вывод модели за текущий turn; если turn завершился досрочно из-за timeout / abort, в `messagesSnapshot` останется заглушка `[assistant turn failed before producing content]`.
- Детали вызовов инструментов в отдельном turn'е: парсятся из `messagesSnapshot[i].content` по блокам `tool_use`/`tool_result` в стиле content-block Anthropic; trajectory-файл **не** выдаёт отдельные tool-события.

**Замена cwd**: OpenClaw — не coding agent, традиционного cwd у него нет. У каждого события верхнем уровне есть `workspaceDir`, и `session.started.data.workspaceDir` тоже — при дистилляции xskill использует `workspaceDir + agentId` как «замену cwd» для разбиения по корзинам. Первая строка runtime `<sid>.jsonl` также несёт поле `cwd` (может служить дополнительным источником сверки).

### 3.3 Особенности записи

Синхронная постановка в очередь → буферизованная запись файла, **дружественно к inotify** ✅. Три уровня ограничений по размеру (официальные `docs/tools/trajectory.md`, раздел «Privacy and limits») — xskill нужно их учитывать:

| Ограничение | Порог | Что происходит при срабатывании |
|---|---|---|
| Одна строка события | 256 KiB | Строка обрезается, внутрь trajectory вставляется метка усечения |
| Один trajectory **runtime sidecar** | **10 MiB** live-записи | Прекращает добавление, в файле фиксируется событие truncation (**корректировка**: ранее указывавшиеся «50 MB» относились к лимиту экспорта; лимит записи на диск — 10 MiB) |
| Разовый импорт при **`/export-trajectory`** | 50 MiB / файл, 200,000 runtime events, 250,000 total events | Экспорт отклоняется |

Влияние на xskill:

1. Лимит 10 MiB на файл означает, что длинные сессии не растут бесконечно, стоимость сканирования диска контролируется; но для действительно очень длинных сессий (контент >10 MiB) xskill может потерять вторую половину — чем ближе к концу файла будет прочитанный `model.completed`, тем полнее дистилляция.
2. Усечение одиночной строки на 256 KiB означает, что `messagesSnapshot` при гигантских tool result (например, base64-картинки) может быть обрезан — адаптер xskill должен терпимо относиться к ошибкам JSON parse.
3. Когда сессия вытесняется по disk budget sessions,associated trajectory тоже удаляется; watcher xskill должен обрабатывать случай «файл внезапно исчез».

### 3.4 Отношение к SQLite

OpenClaw, в отличие от OpenCode/Hermes, не имеет главного SQLite-хранилища содержимого сессий. Trajectory + transcript полностью идут через JSONL.

## 4. Дизайн подключения xskill

### 4.1 Сторона установки

**Устанавливаем в `~/.agents/skills/<name>/`** (уровень Personal agent skills, tier 3, этот каталог общий с Codex / OpenCode).

| Альтернатива | Путь | Примечание |
|---|---|---|
| `~/.openclaw/skills/<name>/` (managed, tier 4) | Эксклюзив OpenClaw | Приоритет на ступень ниже personal-agent, ставить туда незачем |
| `~/.agents/skills/<name>/` (personal-agent, tier 3) | Фактический выбор | Codex / OpenCode тоже сканируют этот каталог — одна установка работает для всех трёх |

Workspace skill (tier 1) требует записи в `<workspace>/skills/`, но путь workspace — per-agent, xskill не знает конкретного agent, **workspace tier не трогаем**.

**Способ установки: copy (не symlink)** — этим он отличается от CC / Codex / OpenCode.
Skill discovery в OpenClaw для personal-agent / workspace / extra-dir выполняет
проверку realpath (см. раздел «Security» в `docs/tools/skills.md`: "discovery only accepts
skill roots and `SKILL.md` files whose resolved realpath stays inside the
configured root"). Исходный репозиторий xskill лежит в `~/.xskill/skill/<name>/`,
что вне корня `~/.agents/skills/`, и symlink с таким target openclaw пропускает —
в `trace.metadata.data.skills` при старте сессии его не видно.

Поэтому `install_to_openclaw` использует `shutil.copytree` — копирует напрямую,
target становится настоящим каталогом и проходит проверку realpath. Цена того —
target развязан с исходным репозиторием, нужен отдельный мост «обратная синхронизация
пользовательских правок из target обратно в репозиторий» — подробнее в §8.

В target попадут два файла от самого xskill:
- `.xskill-install-meta.json`: хранит `{source_sha, side, installed_at}`, нужен
  для детекции обратной синхронизации и решений canary flip
- собственно файлы skill (SKILL.md + связанные ресурсы) копируются как есть

### 4.2 Сторона приёма

```python
src/xskill/adapters.py
  + _adapt_openclaw_trajectory_jsonl(content, metadata) -> (md, meta)
      # 1. Построчно json.loads; фильтрация по traceSchema == "openclaw-trajectory"
      # 2. Верхние данные берём из session.started:
      #      sessionId / agentId / workspaceDir / provider / modelId
      #      / messageProvider / toolCount / runId
      # 3. Собираем список skills из trace.metadata (для «активировался ли skill в этой сессии»)
      # 4. Находим **последний model.completed** — data.messagesSnapshot это
      #    полный transcript (внутренний формат сообщений OpenClaw, content чаще
      #    массив content-block в стиле Anthropic); data.assistantTexts — текстовый вывод текущего turn'а
      # 5. Из trace.artifacts берём finalStatus / usage / promptCache
      # 6. Превращаем messagesSnapshot в стандартный markdown timeline xskill:
      #      role=user/assistant/custom превращаются в ## User / ## Assistant
      #      блоки tool_use в content превращаются в ## Tool Call
      #      блоки tool_result в content превращаются в ## Tool Output
      # 7. Поле ts — ISO-8601 UTC, можно перевести в epoch для session_start_t
```

Нужно добавить ветку `"openclaw_trajectory_jsonl"` в `format` внутри `adapt_trajectory()`.

Маппинг полей `EcosystemSpec` (см. `CC_SPEC` / `CODEX_SPEC` в `ecosystems.py`):

```python
OPENCLAW_SPEC = EcosystemSpec(
    name="openclaw",
    source_kind="jsonl",
    sessions_path=lambda home: home / ".openclaw" / "agents",
    sessions_glob="*/sessions/*.trajectory.jsonl",       # Ключевое: обязательна подстрока .trajectory.
    session_id_from_path=lambda p: p.name.split(".trajectory.")[0],
    cwd_from_content=_read_workspace_dir_from_openclaw_jsonl,  # Из первой строки session.started.workspaceDir
    adapter_format="openclaw_trajectory_jsonl",
    traj_id_prefix="traj_oc_",
    skills_install_path=_agents_skills_path,             # ~/.agents/skills (общий с codex / opencode)
    label="openclaw",
)
```

### 4.3 Инкремент spec в KNOWN_ECOSYSTEMS

```python
{
    "id": "openclaw",
    "source_subpath": ".openclaw/agents",     # Регистрируется при наличии каталога
    "bridge_subpath": ".xskill/openclaw_sessions",
    "source_kind": "dir",
},
```

`detect_known_ecosystems` регистрирует экосистему при обнаружении `~/.openclaw/agents/` (как и CC / Codex, использует `source_kind=dir`).

### 4.4 Что делать не нужно

- **Не нужна конвертация JSON metadata**: достаточно минимального frontmatter `name + description` от xskill.
- **Не нужен обратный поиск cwd**: `workspaceDir` прямо указан в каждом trace event.
- **Не нужно трогать SQLite**: у OpenClaw нет главного SQLite-хранилища trajectory.
- **Не обязательно обрабатывать Skill Workshop**: у OpenClaw есть собственный `plugins.entries.skill-workshop`, занимающийся «генерацией skill из работы», **функция пересекается с xskill**, но по умолчанию disabled. Не конфликтуют; пользователь может выбрать что-то одно.

## 5. Различия платформ

| ОС | `~/.openclaw/` | Примечание |
|---|---|---|
| Linux | `$HOME/.openclaw/` | Проверено на этой машине ✅ |
| macOS | `$HOME/.openclaw/` | Основная площадка OpenClaw (macOS-first), множество mac-only skill (`apple-notes`/`things-mac`/`peekaboo`) |
| Windows | `%USERPROFILE%\.openclaw\` | **Официально рекомендован WSL2** (`README.md` явно пишет "macOS, Linux, and Windows via WSL2; strongly recommended"), нативные пути Windows на этой машине не проверялись; mac-only skill на всех не-darwin системах отсеиваются gating'ом `metadata.openclaw.os` |

**Удалённые macOS-узлы (Linux gateway)**: если OpenClaw gateway работает на Linux, но к нему подключён macOS node и разрешён `system.run`, OpenClaw сделает mac-only skill «видимыми» на Linux gateway — через `system.which` / `system.run` проверяются бинарники на удалённой стороне. Agent выполняет skill на mac-узле через `exec(host=node)`. **Следствие для xskill**: когда xskill пишет skill в `~/.openclaw/skills/` на Linux, OS gating по умолчанию пуст и это ок; если пользователь включил мультихостовый режим, локальная детекция бинарников по-прежнему действует только для локального хоста.

Переменные окружения:

| Переменная | Влияние |
|---|---|
| `OPENCLAW_TRAJECTORY` | `=0` отключает запись trajectory (**корректировка**: ранее указанное `=false` — ошибка, официальный `docs/tools/trajectory.md` явно указывает именно `=0`) |
| `OPENCLAW_TRAJECTORY_DIR` | Меняет каталог trajectory (независимо от каталога agents) |

## 6. Известные подводные камни

1. **`.jsonl` vs `.trajectory.jsonl` vs `.jsonl.bak-*` vs `.jsonl.reset.*`**: в одном каталоге вперемешку четыре типа файлов:
   - `<sid>.trajectory.jsonl` — **единственный**, который обязан сканировать xskill, поток trace events
   - `<sid>.jsonl` — runtime session (внутренний протокол OpenClaw, `type: message/custom/...`), содержит transcript, но не является стандартной точкой входа xskill
   - `<sid>.jsonl.bak-<pid>-<epoch_ms>` — периодический mirror runtime jsonl (на этой машине десятки), **обязательно исключить**
   - `<sid>.jsonl.reset.<iso>.<ms>Z` — старое переименованное runtime после сброса сессии, **обязательно исключить**
   - `<sid>.trajectory-path.json` — json-указатель, xskill тоже игнорирует
   → glob используем `*/sessions/*.trajectory.jsonl`, точно фиксируясь по подстроке `.trajectory.`.
2. **Схема событий trajectory**: событий `llm.input/output` / `tool.call/result` **нет** (ранняя документация их предполагала). В реальности всего 8 типов: `session.started / trace.metadata / context.compiled / prompt.submitted / model.completed / model.fallback_step / trace.artifacts / session.ended`. Единственный авторитетный источник transcript — **`data.messagesSnapshot` последнего `model.completed`** (каждый `model.completed` несёт полный снапшот от начала сессии до текущего turn'а).
3. **Из 53 bundled skill готов только 1**: `openclaw skills list` на этой машине показывает, что большинство skill находится в статусе "needs setup" из-за недостающих зависимостей в `metadata.openclaw.requires.bins`. Дистицированные xskill skill по умолчанию без gating, видны на том же уровне, что и готовые bundled skill.
4. **Холодный старт Skill snapshot**: после установки skill требуется новая сессия (или запущенный watcher), чтобы изменения вступили в силу. При canary-смене версии xskill (copy-overwrite target) новая версия увидится только в следующей сессии. **Плагин Skill Workshop** (если включён пользователем) активно обновляет snapshot, но только в пределах уровня `<workspace>/skills/`.
5. **Перекос macOS-first**: множество mac-only skill; пользователи Linux могут устанавливать, но реально доступных skill мало. Дистицированные xskill skill по умолчанию без OS gate, кроссплатформенность ок.
6. **`~/.agents/skills/` — общий между экосистемами**: OpenClaw / Codex / OpenCode сканируют этот каталог. Но **CC / Codex / OpenCode ставятся сюда через symlink, а OpenClaw — через copy** (в одном каталоге смешаны два вида entry — symlink-каталоги для первых трёх, настоящие каталоги для openclaw). Причина: openclaw отклоняет симлинки, выходящие за пределы корня (см. следующий пункт). CC ходит через `~/.claude/skills/`, независимо.
7. **openclaw отклоняет symlink-escape** (**ключевой момент**): skill discovery в openclaw для personal-agent / workspace / extra-dir выполняет проверку безопасности realpath — разрешённый путь обязан оставаться внутри настроенного корня (`~/.agents/skills/`). xskill по умолчанию размещает исходный репозиторий в `~/.xskill/skill/<name>/`, что вне корня, и симлинк openclaw пропускает. **При установке xskill в openclaw отдельно используем `shutil.copytree`**, target становится настоящим каталогом. Цена того — target развязан с исходным репозиторием; см. §8 о том, как обрабатывать правки пользователя и canary-переключение.
8. **Сценарий отключения OPENCLAW_TRAJECTORY=0**: если пользователь отключил запись trajectory, у xskill нет входа. `detect_known_ecosystems` смотрит только на наличие каталога `~/.openclaw/agents/`, не проверяя, включён ли trajectory; если каталог есть, но `*.trajectory.jsonl` постоянно не пополняется новыми файлами, молчание ingester'а xskill — ожидаемое поведение, не стоит паниковать.
9. **Зеркалирование skill при backend claude-cli**: если пользователь внутри OpenClaw выставил backend claude-cli, OpenClaw **временно** материализует свои eligible skill текущей сессии как плагин CC (через `--plugin-dir`). Skill, записанные xskill в `~/.claude/skills/`, в таком режиме backend'а **не будут видны OpenClaw** — поэтому установку нужно делать в обе стороны.
10. **Граница между Skill Workshop и xskill**: после включения Skill Workshop сам OpenClaw будет генерировать skill из взаимодействий и писать их в `<workspace>/skills/`; xskill идёт через `~/.agents/skills/` или `~/.openclaw/skills/` — конфликта нет. Сценарий конфликта: одноимённый skill у пользователя. Приоритет у OpenClaw: workspace > personal-agent > managed, поэтому когда xskill по умолчанию ставит в уровень personal-agent, **одноимённый skill из Skill Workshop его перекроет**.

## 7. План приёмки

Приёмка обязана реально запускать openclaw с настоящим LLM — ранняя схема «поставил SKILL.md, он существует — пройдено» как псевдо-e2e упустила баг symlink-escape, такие проверки больше не используем.

### Настоящий e2e (обязательно)

`make e2e-openclaw-real` или `tests/docker_e2e/openclaw_real_llm/run_host.sh`:

1. Запустить xskill daemon (фейковый LLM нужен самому daemon'у, потому что на этом шаге настоящий LLM не требуется)
2. Триггернуть `install_all_to_openclaw`, чтобы demo-skill установился в `~/.agents/skills/`
3. Запустить настоящий `openclaw agent --local --agent main --message "..."`, реально обратившись к DeepSeek
4. Ассерты:
   - В созданном `<sid>.trajectory.jsonl` поле `trace.metadata.data.skills.entries`
     **содержит имя skill, установленного xskill** — доказательство, что openclaw действительно просканировал target
   - Мост xskill в `~/.xskill/openclaw_sessions/` выдаёт `traj_oc_*.md` — доказательство,
     что ingester нормально принимает траектории

### Юнит-тесты (вторично)

- `tests/test_openclaw_adapter.py`: три отдельных юнит-теста — разбор адаптером /
  мост ingest / установка. **Не** зависят от настоящего LLM. Fixture'ы лежат
  в `tests/fixtures/openclaw/`.
- `TestInstallToOpenClaw`: ассерт, что target — настоящий каталог (не symlink);
  после изменения исходного репозитория target не меняется автоматически
  (проверка, что это не symlink)
- `TestReverseSync`: в target есть правки пользователя → после reverse_sync source
  синхронизирован, mtime source тронут; в target правок нет → no-op
- `TestCanaryFlipWithPendingDestEdit`: в target есть несинхронизированные правки →
  `install_to_openclaw` сначала синхронизирует обратно, потом копирует, правки пользователя не теряются

### Известные edge case

- `OPENCLAW_TRAJECTORY=0` отключает trajectory: `detect_known_ecosystems` xskill
  смотрит только на наличие каталога, не проверяя состояние trajectory → молчание
  ingester'а — ожидаемое поведение
- `OPENCLAW_TRAJECTORY_DIR=...` меняет каталог: у xskill сейчас `sessions_path`
  жёстко прописан как `~/.openclaw/agents/`, **этот env override не отрабатывается**.
  Известное ограничение, как и у CC / Codex
- Сессия после заполнения 10 MiB подрезается: адаптер терпимо отбрасывает строки,
  на которых `json.loads` падает с ошибкой усечения
- Пользователи с backend claude-cli: xskill ставит копию в `~/.claude/skills/` для CC
  и ещё одну копию в `~/.agents/skills/` для openclaw (обе обязательны, потому что
  при backend claude-cli openclaw не смотрит на копию, установленную для CC)

## 8. Как подключать

### Что уже в релизе

Изменения в трёх местах — `src/xskill/ecosystems.py` / `adapters.py` / `server.py` — влиты:
`OPENCLAW_SPEC` по образцу `CODEX_SPEC`, три обёртки `install_to_openclaw` /
`ingest_openclaw_sessions` / `install_all_to_openclaw`, адаптер
`_adapt_openclaw_trajectory_jsonl` (берёт transcript из `model.completed.data.messagesSnapshot`),
в startup hook сервера добавлена ветка `elif eco == "openclaw":`.

Все 23 юнит-теста проходят (`tests/test_openclaw_adapter.py`), fixture e2e-сценарий
тоже проходит целиком (`tests/docker_e2e/scenarios/runtime_openclaw_detect/`).

### Баг, вскрытый настоящим e2e, + план исправления

**Баг**: при реальном запуске openclaw + реальном обращении к DeepSeek выяснилось, что
openclaw видит симлинк, установленный xskill в `~/.agents/skills/<name>`, но
**realpath уходит за корень — и openclaw его отклоняет** (проверка безопасности
symlink-escape). В результате в `trace.metadata.data.skills` нет skill, установленного
xskill, — openclaw фактически его не видит.

Старый e2e это упустил, потому что проверял только `dest/SKILL.md exists` и ни разу
не запускал настоящий openclaw с вопросом «ты его видишь?».

**Направление исправления**: для openclaw отдельно использовать `shutil.copytree` вместо
симлинка. Target становится настоящим каталогом и проходит проверку realpath. Цена —
развязка target с исходным репозиторием: нужен мост «обратная синхронизация правок
пользователя из target в репозиторий», чтобы подстраховать цепочки absorb / push-edit.

**Canary-переключение версий**:
- standalone: хеш-разбиение `pick_side` не меняется, момент flip меняется с
  «переключения цели симлинка» на «copy-overwrite каталога target». В цикле poll'а
  `JsonlIngester(OPENCLAW_SPEC)` при обнаружении новой сессии → запускается pick_side →
  сравнивается с install_history → при расхождении триггерится
  `install_to_openclaw(side=new_side)` и повторная копия
- team: сервер толкает manifest, определяющий side / sha, клиент после reconcile checkout
  вызывает `_install_to_ecosystems`. Достаточно добавить `install_to_openclaw` в словарь
  installer'ов — цепочка заработает сама

**Мост обратной синхронизации правок пользователя в target**:
- watcher на каждом цикле сначала сканирует все target'ы, куда устанавливал openclaw,
  сравнивая mtime с `.xskill-install-meta.json.installed_at` внутри target; при
  обнаружении правок пользователя + 3 минутах затишья → захватывает лока исходного
  репозитория → копирует содержимое target обратно в репозиторий → трогает mtime репозитория,
  чтобы absorb на следующем цикле это увидел
- дальше штатный absorb (standalone) / push_user_edits (team) обрабатывают это как обычную
  правку исходного репозитория, нулевая дополнительная логика
- `install_to_openclaw` перед copytree тоже один раз прогоняет проверку обратной
  синхронизации, чтобы canary-переключение версии не глотало молча несинхронизированные
  правки пользователя на target

**Граница конфликта**: одновременное изменение репозитория и target → арбитраж по mtime,
побеждает более новый, пишется warning в лог. Ручной UI для конфликтов не делаем
(corner case).

Полные детали дизайна + список изменений — в [`openclaw-install-fix.md`](./openclaw-install-fix.md).

### Три файла, которые нужно поменять (уже в релизе, но install_to_openclaw скоро перепишут по плану выше)

**`src/xskill/ecosystems.py`** — по образцу набора определений Codex скопировать версию для OpenClaw:

- добавить `OPENCLAW_SPEC` (взять за `CODEX_SPEC`, пути заменить на `~/.openclaw/agents`, glob — `*/sessions/*.trajectory.jsonl`, skill ставить в `~/.agents/skills/`, каталог общий с Codex)
- добавить три однострочные обёртки `install_to_openclaw` / `ingest_openclaw_sessions` / `install_all_to_openclaw` (посмотреть, как написаны обёртки вроде `install_to_codex`, и писать по тому же образцу)
- в конец списка `_KNOWN_ECOSYSTEMS` добавить строку `{"id": "openclaw", "source_subpath": ".openclaw/agents", "bridge_subpath": ".xskill/openclaw_sessions", "source_kind": "dir"}`

**`src/xskill/adapters.py`** — добавить адаптер формата траекторий OpenClaw:

- в `adapt_trajectory` добавить ветку `"openclaw_trajectory_jsonl"`
- реализовать `_adapt_openclaw_trajectory_jsonl(content, metadata)`: брать sessionId / workspaceDir / agentId / model и прочие метаданные из `session.started`, диалог — из **последнего `model.completed.data.messagesSnapshot`**, превращать в стандартный markdown timeline xskill. Типы content block'ов — `text` / `tool_use` / `tool_result`, парсить в стиле Anthropic.

**`src/xskill/server.py`** — в startup hook'е по образцу блока `elif eco == "codex":` скопировать `elif eco == "openclaw":`, вызывающий добавленные выше `install_all_to_openclaw` + `JsonlIngester(OPENCLAW_SPEC).start()`. В imports добавить `OPENCLAW_SPEC` и `install_all_to_openclaw`.

### E2E docker-тест

В `tests/docker_e2e/scenarios/runtime_ecosystem_detect/` уже есть сценарий версии Claude Code как готовый шаблон. Скопировать каталог, переименовать в `runtime_openclaw_detect/`, затем заменить в нём три вещи:

- `fixtures/cc_session.jsonl` → заменить на `openclaw_session.trajectory.jsonl`. Исходные данные взять с этой машины из `~/.openclaw/agents/main/sessions/06401578-…trajectory.jsonl`, заменив личное содержимое (тексты пользовательских сообщений, абсолютные пути) на `[REDACTED]`.
- В `actions.sh` заменить `mkdir -p $TESTHOME/.claude/projects/foo` на `mkdir -p $TESTHOME/.openclaw/agents/main/sessions`, к целевому имени файла в `cp` добавить суффикс `.trajectory.jsonl`.
- В `assertions.sh` заменить `claude_code` на `openclaw`, `traj_cc_*` на `traj_oc_*`. Добавить ещё один ассерт: в `pre_state` заранее положить фейковый skill `~/.xskill/skill/demo-skill/SKILL.md` и ассертом проверить, что после старта сервера существует `$TESTHOME/.agents/skills/demo-skill/SKILL.md` (проверка, что `install_all_to_openclaw` тоже отработал).

Запуск: `tests/docker_e2e/run.sh runtime_openclaw_detect`, либо `make e2e` для всего набора.

### Юнит-тесты

Добавить в `tests/` два файла:

- `test_adapters_openclaw.py`: взять тот же обезличенный fixture, ассертом проверить, что после разбора адаптером в timeline есть сообщения user / assistant, а метаданные вроде session_id / workspaceDir присутствуют в meta.
- `test_ecosystems_openclaw.py`: через tmp_path создать фейковый `.openclaw/agents/main/sessions/xxx.trajectory.jsonl`, проверить, что `detect_known_ecosystems` обнаруживает openclaw, `install_to_openclaw` ставит skill в `.agents/skills/`, а `ingest_openclaw_sessions` выдаёт в мост `traj_oc_*.md`.

### Один реальный риск

Все три траектории на этой машине — чисто текстовые диалоги в WeChat, **образцов с реальными вызовами инструментов нет**. Часть адаптера с `tool_use` / `tool_result` написана по предположению о стандартном формате Anthropic, и до начала работ невозможно на 100% подтвердить, что OpenClaw хранит данные именно так.

Перед реализацией лучше на этой машине отправить в OpenClaw фразу с явным триггером инструмента (например, `vyvedi xxx cherez brave-search`), взять свежий trajectory.jsonl в качестве fixture, и тогда адаптер пишется по реальным данным. Так не случится ситуации, когда после релиза на первой же реальной сессии с инструментом разбор выдаст пустоту.

### Документы, которые надо поменять синхронно

- В `docs/ecosystem/CATALOG.md` строку OpenClaw перевести из статуса «не поддерживается» в «поддерживается»
- В список поддерживаемых экосистем в `README.md` / `README.zh-CN.md` добавить OpenClaw
