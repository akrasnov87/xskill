# xskill — установка и настройка

## Standalone (один пользователь, локально)

```bash
# форк: версия с патчами (OpenCode v2, русский CLI, clients-only, MCP)
python3 -m venv ~/venvs/xskill
SETUPTOOLS_SCM_PRETEND_VERSION=<версия> \
  ~/venvs/xskill/bin/pip install --force-reinstall --no-deps \
  "git+https://github.com/akrasnov87/xskill.git@main"
# либо wheel из раздела «Загрузка» дашборда команды (проще всего во внутренней сети):
~/venvs/xskill/bin/pip install --force-reinstall --no-deps \
    ~/Downloads/xskill-<версия>-py3-none-any.whl
```

`pip install xskill` с PyPI — сток **без** патчей форка; в команде не использовать.

Первый запуск `xskill serve` создаёт `~/.xskill/config.yaml` и завершается. Заполни в
нём два модельных эндпоинта — LLM и модель эмбеддингов:

```yaml
skill_dir: ~/.xskill/skill

llm:
  base_url: https://api.deepseek.com
  model:    deepseek-v4-flash
  api_key:  YOUR_KEY

embedding:
  # У DeepSeek нет эндпоинта эмбеддингов — DashScope / OpenAI / Ollama, например:
  base_url: https://dashscope.aliyuncs.com/compatible-mode/v1
  model:    text-embedding-v4
  api_key:  YOUR_KEY
  dim:      0
```

Блок `llm` — общий по умолчанию. Если конфиг уже есть, можно оставить как есть.

Нужна другая модель или эндпоинт для split, cluster или edit? Добавь необязательный
блок `llm_agents`. Его можно пропустить целиком: любая незаданная стадия/поле берутся
из `llm_skill` (если задан), затем из `llm`. `xskill generate` по-прежнему использует
только `llm` и `llm_skill`. После изменений просто перезапусти `xskill serve`.

```yaml
# необязательно — без него все три стадии используют llm выше
llm_agents:
  split:
    model: qwen-plus
  cluster:
    model: deepseek-v4-flash
  edit:
    base_url: http://localhost:8000/v1
    model: local-skill-editor
    api_key: local
```

Снова запусти `xskill serve` — он сам найдёт всех поддерживаемых агентов на машине и
начнёт наблюдение. Добрать архив старых траекторий:

```bash
xskill registry add /path/to/trajectories
```

## Team-режим (один сервер, много клиентов)

Одна машина становится сервером-координатором; остальные подключаются клиентами и
работают с одной эволюционирующей библиотекой.

```bash
xskill serve --server                          # печатает join token
xskill connect <host:port> --token <token> --name <id>   # на машине каждого участника команды
```

Модель доверия: клиенты **не доверяются в части git** — не пишут в `main`, их ручные
правки попадают только в ветки `user-staging/<client_id>` (материал для следующего
цикла эволюции). Авторитетное состояние — на сервере. При этом в форке (clients-only)
клиенты **выполняют ИИ-стадии locally** личными LiteLLM-ключами из
`~/.xskill/client.yaml` (chmod 600); сервер LLM-ключей не имеет и валидирует
результаты. Полная конфигурация клиента — `references` вики-страницы «Клиент» и
раздел «Загрузка» дашборда.

### Постоянная работа `connect`

Токен нужен **один раз** (записывается в `~/.xskill/team_client.json`); постоянный
процесс запускает `connect` без токена, переиспользует сохранённое соединение и
переподключается после рестарта сервера. Автозапуск + автоперезапуск:

- **Linux** — `xskill start` ставит systemd user-службу (`Restart=always`,
  `WantedBy=default.target`) либо юнит вручную: `ExecStart=%h/venvs/xskill/bin/xskill connect`
  (для git-установок добавляй `--no-auto-update`); `loginctl enable-linger` — чтобы
  жила после перезагрузки.
- **Windows** — планировщик задач: триггер AtLogOn, `ExecutionTimeLimit 0`,
  перезапуск при сбое. `connect` ставит задачу сам.
- **macOS** — launchd-бэкенд в разработке; пока `xskill connect --foreground` под
  своей init-системой.

Проверка: постоянная задача Running; через ~10 минут появляется
`~/.xskill/clients/<server>/` и его `*.json` обновляются (окно дебаунса ~10 мин перед
первой загрузкой).

> Никогда не клади настоящий токен в публичный репозиторий или лог чата.

## Пути сбора и установки по агентам

| Агент | Статус | Источник траекторий | Установка скиллов |
|-------|--------|---------------------|-------------------|
| Claude Code | проверено | `~/.claude/projects/` | symlink → `~/.claude/skills/<name>/` |
| Codex CLI | проверено | `~/.codex/sessions/` | symlink → `~/.agents/skills/<name>/` |
| OpenCode | проверено | SQLite `~/.local/share/opencode/opencode.db` (форк: схемы v1+v2) | symlink → `~/.agents/skills/<name>/` |
| OpenClaw | реализовано | `~/.openclaw/agents/` | copy → `~/.agents/skills/<name>/` |
| Cursor | реализовано | `~/.cursor/projects/*/agent-transcripts/` | symlink → `~/.cursor/skills/<name>/` |
| Trae | реализовано | IDE `state.vscdb` / CLI `trajectory_*.json` | symlink → `~/.trae-cn/skills/`, `~/.trae/skills/` |
| Любой другой | вручную | SDK `xskill.adapters.submit_trajectory` | copy/symlink каталога `SKILL.md` |

Экосистемы, отвергающие symlink (например OpenClaw), получают установку `copytree()`.

## OpenCode: MCP и избирательные навыки (форк, ≥ 0.7.30)

Скиллы ставятся в `~/.agents/skills/` автоматически — OpenCode обнаруживает их сам.
Дополнительно в `~/.config/opencode/opencode.jsonc`:

1. `mcp.servers.xskill` — сервер `xskill mcp --stdio` с `"protocol": "legacy"`:
   поиск навыков (`search_skills`), чтение SKILL.md (`skill_read`), память команды
   (`traj_*`, `atom_*`), статусы — всё read-only;
2. `permissions` — `skill * → deny` плюс точечные `allow` для ядра часто используемых
   навыков: реклама всей библиотеки (~15k токенов в промпте) сжимается до ядра,
   остальные навыки остаются доступны агенту он-деманд;
3. раздел «xskill MCP» в `~/.config/opencode/AGENTS.md` — инструкция для агента.

Проверка: `opencode mcp list` → `✓ xskill connected`. Шаблон конфигурации — на wiki
и в разделе «Загрузка» дашборда.
