> 🌐 Перевод с китайского (оригинал: [gemini-cli.md](../../ecosystem/gemini-cli.md)). Машинный перевод может быть неточным; при расхождениях верьте оригиналу.

# Gemini CLI: поверхность интеграции

> `gemini-cli` от Google (`@google/gemini-cli`). Документ составлен по исходному коду вышестоящего репозитория + фактическому состоянию `~/.gemini/` на этой машине.
>
> База исследования: gemini-cli `0.44.0-nightly.20260512` (`/home/user/learn/gemini-cli`); локальные данные — `~/.gemini/projects.json`, `~/.gemini/tmp/work/chats/session-2026-04-23T06-25-183b8d5f.jsonl` и т.д.

## 1. Контекст: модель skill, изоморфная CC

Skill в Gemini CLI в высокой степени изоморфны Claude Code — оба следуют открытому стандарту [agentskills.io](https://agentskills.io):

- каталог = skill;
- в шапке YAML frontmatter обязательны `name` / `description`;
- при запуске в системный промпт внедряются только метаданные (progressive disclosure);
- модель сама решает, когда инструментом `activate_skill` притащить body + дерево файлов в контекст;
- при активации появляется UI-запрос согласия, а каталог skill добавляется в пути, доступные агенту для чтения.

**SKILL.md, который пишет xskill, совместим на уровне байтов**: проверено — `packages/sdk/test-data/skills/pirate-skill/SKILL.md` не отличается от текущего формата xskill. **Писать новый генератор SKILL.md не нужно**.

## 2. Механизм загрузки skill

### 2.1 Каталог загрузки (4 tier'а)

| Tier | Путь | Описание |
|---|---|---|
| 1. Built-in | внутри каталога установки gemini-cli | содержит `skill-creator` и другие |
| 2. Extension | внутри gemini extension | устанавливаются через `gemini extensions install` |
| 3. **User** | `~/.gemini/skills/<name>/` или `~/.agents/skills/<name>/` | общие между проектами |
| 4. **Workspace** | `<cwd>/.gemini/skills/<name>/` или `<cwd>/.agents/skills/<name>/` | следуют за repo |

Доказательство: `packages/core/src/skills/skillManager.ts:60-99`, `packages/core/src/config/storage.ts:101-107`.

### 2.2 Порядок загрузки

От низкого приоритета к высокому: **Built-in → Extension → User → Workspace**. Одноимённый skill более старшего tier переопределяет младший.

**Внутри одного tier** `.agents/skills` имеет более высокий приоритет, чем `.gemini/skills` (`skills.md:53-56`). `.agents/skills` — это **универсальный межвендорный путь**, явно заявленный как «interoperable across different AI tools».

### 2.3 Инструмент чтения skill: `activate_skill`

- Единственный параметр `name: enum` (может принимать только имя уже обнаруженного skill).
- **Только для агента**: «You cannot invoke this tool manually» (`docs/tools/activate-skill.md:23`).
- Поведение: всплывающее окно с запросом согласия пользователя → внедрение body SKILL.md в историю диалога → добавление каталога skill в белый список чтения файлов → модель продолжает выполнение по указаниям skill.

Влияние на xskill: как и инструмент Skill у CC, это чёрный ящик. xskill лишь размещает каталог в правильное место, активацией gemini занимается сам.

### 2.4 Команды управления

```bash
gemini skills list --all
gemini skills install <git-url-or-path> [--consent] [--scope user|workspace]
gemini skills uninstall <name> [--scope workspace]
gemini skills link <path>          # symbolic link локального каталога в user skills
```

Когда xskill сам устанавливает skill, проходить через CLI не нужно — достаточно просто положить файлы (та же symlink-схема, что и у CC).

## 3. Механизм приёма trajectory

### 3.1 Пути траекторий (самое важное открытие для интеграции xskill)

```
~/.gemini/tmp/<slug>/chats/session-<timestamp>-<sid8>.jsonl
~/.gemini/tmp/<slug>/.project_root          ← внутри исходный cwd
~/.gemini/projects.json                     ← глобальный реестр slug ↔ cwd
```

**Значение slug**: `path.basename(projectPath)` (`packages/core/src/config/projectRegistry.ts:308`), при конфликте добавляется суффикс. Проверено на этой машине:

```
$ cat ~/.gemini/projects.json
{
  "projects": {
    "/home/user/work": "work",
    "/home/user/traj2skill": "traj2skill"
  }
}

$ cat ~/.gemini/tmp/work/.project_root
/home/user/work
```

> **Уточнение исторической справки**: в ранних версиях (hash-based) storage.ts каталог именовался через `sha256(projectRoot)` (`paths.ts:318`, `getProjectHash` всё ещё существует, но ободрён через `Storage.initialize()`); в новой версии используется slug + реестр + маркер `.project_root` в каждом каталоге (`storage.ts:154-244`), так что cwd **восстанавливается в обратном порядке**. Итоговая форма документа опирается на новую версию.

### 3.2 Два пути обратного поиска cwd (на выбор)

| Способ | Путь | Плюсы и минусы |
|---|---|---|
| Центральный реестр | `~/.gemini/projects.json` | всё в одном месте; но нужна аккуратность с блокировками чтения/записи |
| Маркер в каждом каталоге | `~/.gemini/tmp/<slug>/.project_root` | самодокументируемость; работает даже при неполноте локальных данных; рекомендуется |

Для интеграции xskill рекомендуется **читать маркер**: при приёме каждого файла trajectory брать cwd напрямую из `.project_root` его родительского каталога, не завися от глобального файла.

### 3.3 Формат JSONL

Каждая строка — JSON-объект. Начало локального образца `~/.gemini/tmp/work/chats/session-2026-04-23T06-25-183b8d5f.jsonl`:

**Header** (первая строка, один раз метаданные session):

```json
{"sessionId":"183b8d5f-1383-4398-8172-a529d8c0ae2b",
 "projectHash":"bdfe2652c106ec...",
 "startTime":"2026-04-23T06:25:03.895Z",
 "lastUpdated":"2026-04-23T06:25:03.895Z",
 "kind":"main"}
```

Примечание: поле `projectHash` в новой версии по-прежнему записывается, но имя каталога уже строится из slug; hash сохранён ради обратной совместимости.

**User event** (`type: "user"`, `content` — массив `[{text}]`):

```json
{"id":"559be20e-...","timestamp":"...","type":"user",
 "content":[{"text":"Как установить playwright MCP?"}]}
```

**Gemini event** (`type: "gemini"`, `content` — строка; могут присутствовать `thoughts[]` / `toolCalls[]` / `tokens`):

```json
{"id":"8f1eb7bf-...","timestamp":"...","type":"gemini",
 "content":"I will search for any documentation...",
 "thoughts":[{"subject":"...","description":"...","timestamp":"..."}],
 "tokens":{"input":10456,"output":37,"cached":0,"thoughts":99,"tool":0,"total":10592},
 "model":"gemini-3-flash-preview",
 "toolCalls":[{"id":"grep_search_...","name":"grep_search","args":{...},"result":[...],"status":"success",...}]}
```

**Инкрементальное обновление** (строки `$set`):

```json
{"$set":{"lastUpdated":"..."}}
```

**Повторная запись с тем же id**: модель сначала кладёт `gemini` event в форме «без toolCall», затем **с тем же `id`** перезаписывает его с добавлением `toolCalls`. Приёмщик должен либо позволять позднейшей записи переопределять раннюю, либо брать запись с данным id, встречающуюся *последней*.

### 3.4 Характеристики записи

Синхронный append (`chatRecordingService.ts:411`), каждое событие сразу ложится на диск → дружелюбно к inotify, можно читать через tail.

Но watcher'у нужен режим **recursive**: корень — `~/.gemini/tmp/`, глубина = `tmp/<slug>/chats/<file>`.

### 3.5 Ключевые отличия от trajectory CC

| Измерение | Claude Code | Gemini CLI |
|---|---|---|
| Наличие cwd | каждое событие содержит поле `cwd` | внутри события cwd **нет**; нужно обходным образом искать через `.project_root` или `projects.json` |
| Плоскость каталогов | `projects/<encoded-cwd>/<sid>.jsonl` (два уровня) | `tmp/<slug>/chats/<file>` (три уровня) |
| Перезапись с тем же id | редко | часто (сначала без toolCalls, затем с toolCalls) |
| Инкрементальный маркер | нет | строки вида `{"$set":...}` |
| Типы событий | богатая номенклатура (`user/assistant/attachment/permission-mode/...`) | бинарная (`user/gemini`) + несколько метасобытий |

## 4. Дизайн интеграции xskill

### 4.1 Общий объём изменений (симметрично CC)

```
src/xskill/ecosystems.py
  + в KNOWN_ECOSYSTEMS добавить запись gemini_cli
  + install_to_gemini_cli(skill_path, target_root, side)        # симметрично install_to_claude_code
  + install_all_to_gemini_cli(...)
  + ingest_gemini_cli_sessions(home_root, target_traj_dir, seen_sessions)
  + в detect_known_ecosystems() добавить детект gemini

src/xskill/adapters.py
  + _adapt_gemini_chat_jsonl(...)        # JSONL → traj_*.md
```

### 4.2 Инкремент спеки KNOWN_ECOSYSTEMS

```python
{
    "id": "gemini_cli",
    "source_subpath": ".gemini/tmp",        # рекурсивно сканировать <slug>/chats/*.jsonl
    "bridge": "gemini_chat_jsonl",
}
```

### 4.3 install_to_gemini_cli: единственное отличие от версии для CC

Меняется только целевой путь:

| side | Путь |
|---|---|
| main | `<target_root>/.gemini/skills/<name>/` (или опционально `<target_root>/.agents/skills/<name>/`) |
| staging | symlink target → `<skill_path>/../.canary/<name>/` |

Остальная логика — детект no-op для symlink, резервное копирование старого каталога, предупреждение о Developer Mode в Win — переиспользуется напрямую.

**Об стандартном пути `.agents/skills`**: стоит рассмотреть флаг `xskill ecosystems install --interop-agents`, устанавливающий skill в единственную точку `~/.agents/skills/<name>`, чтобы Gemini / OpenCode / Codex / openclaw распознавали его одновременно. Но сперва нужно убедиться, сканирует ли текущая версия Claude Code `~/.agents/skills`; консервативный подход — отдельный symlink на каждую экосистему, в соответствии с текущим поведением CC.

### 4.4 Ключевые моменты _adapt_gemini_chat_jsonl

```python
def _adapt_gemini_chat_jsonl(jsonl_path: Path) -> AdaptedTraj:
    # 1. Заголовочная строка: sessionId, startTime
    # 2. cwd: файл ../.project_root родительского каталога (одна строка текста)
    # 3. timeline: обход последующих строк
    #    - {"$set":...}        → пропустить (инкрементальные метаданные)
    #    - {"type":"user","content":[{"text":...}]}      → сообщение пользователя
    #    - {"type":"gemini","content":<str>,"toolCalls":...} → сообщение ассистента
    #      где toolCalls содержит result — эквивалент объединённых tool_use + tool_result из CC
    # 4. Дедупликация по одинаковому id: dict.setdefault(id, ...) не подходит (поздняя запись должна побеждать),
    #    использовать dict[id] = record (побеждает последний)
    # 5. При отсутствии ключевых полей сразу raise (правило 1 из CLAUDE.md: не писать fallback)
```

### 4.5 Пути watcher

- Корень регистрации: `~/.gemini/tmp/`
- glob: `*/chats/*.jsonl` (глубина постоянно равна 2)
- `.project_root` не считается trajectory; при встрече с не-JSONL / каталогом просто пропускать.

## 5. Различия платформ

| ОС | `home_dir` | Примечание |
|---|---|---|
| Linux | `$HOME` | проверено на этой машине |
| macOS | `$HOME` | должно быть как в Linux |
| Windows | `%USERPROFILE%` | `projectRegistry.ts:97` приводит путь к нижнему регистру для ключа — slug берётся из basename и не затрагивается; установка skill через symlink по-прежнему требует Developer Mode |

Переменная окружения `GEMINI_CLI_HOME` может переопределить `home_dir` (`paths.ts:18-27`). Детектор xskill должен уважать её:

```python
home_root = Path(os.environ.get("GEMINI_CLI_HOME") or Path.home())
```

## 6. Известные подводные камни

1. **Перезапись с тем же id**: описано выше в 4.4 — потреблять строго по принципу «поздняя запись переопределяет раннюю».
2. **Риск дрейфа схемы**: 0.44-nightly всё ещё активно итерируется, поля `ChatRecord` могут меняться. Adapter писать строгим (отсутствующее поле — ошибка), без fallback.
3. **Общий путь `.agents/skills` между экосистемами**: на поверхности привлекательно, но на деле нужно по отдельности подтверждать, как каждая экосистема обрабатывает symlink и приоритеты. Рекомендуется сначала независимые пути для каждой экосистемы, а **сквозное решение — отдельным проектом позже**.
4. **Конфликт slug'ов**: как gemini-cli поступит, если два каталога оба называются `work`? `projectRegistry.ts:308` добавляет суффикс, но точные правила подробно не изучены. Со стороны xskill это неважно, поскольку используется только обратный поиск через `.project_root`.
5. **subagent**: Gemini тоже поддерживает subagent; файл называется `<sessionId>.jsonl` (`chatRecordingService.ts:404`) и лежит вперемешку с основными сессиями в том же каталоге `chats/`. Приёмщик может просто создать отдельные поля `kind` для main / subagent (их задаёт поле `kind: "main"` vs `"subagent"` в заголовочной строке).

## 7. План приёмки (запускать после завершения интеграции)

Согласно правилу 2 из `CLAUDE.md`, «E2E интеграционный тест»:

1. Запустить `xskill serve`, убедиться, что в логе демона печатается «detected gemini_cli at ~/.gemini/tmp».
2. Локально начать интерактивную сессию `gemini`, задать несколько вопросов, из которых можно дистиллировать skill, чтобы появился файл session.
3. Дождаться, пока watcher xskill его обнаружит → дистилляция → запись skill в `~/.xskill/skill/<name>/`.
4. Проверить, что symlink `~/.gemini/skills/<name>/` успешно создан и указывает на правильный источник.
5. Открыть новую сессию `gemini` и задать вопрос, попадающий в этот skill → должно появиться окно согласия `activate_skill` (если в интерактивном режиме включён consent); в неинтерактивном режиме с `--consent` skill должен активироваться напрямую.
6. Canary-путь: сформировать staging-кандидата и проверить, что после переключения symlink target на `.canary/<name>/` gemini видит новую версию SKILL.md.







