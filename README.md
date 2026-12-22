<div align="center">

<img src="docs/assets/header.png" width="820" alt="xskill — Решил один — получили все.">

<h3>Пусть навыки вашего coding-агента эволюционируют из каждой реальной сессии — вы просто пишите код.</h3>

<p><em>Между сессиями, агентами, устройствами и коллегами. Опыт накапливается. Навыки растут.</em></p>

[![PyPI](https://img.shields.io/pypi/v/xskill.svg?style=flat-square&color=E07A5F&label=PyPI)](https://pypi.org/project/xskill/)
[![Python](https://img.shields.io/pypi/pyversions/xskill.svg?style=flat-square&color=4A90B8)](https://pypi.org/project/xskill/)
[![License](https://img.shields.io/badge/license-MIT-5B8C5A?style=flat-square)](LICENSE)
[![GitHub stars](https://img.shields.io/github/stars/SkillNerds/xskill?style=flat-square&color=F4805E)](https://github.com/SkillNerds/xskill/stargazers)
<br>
[![GitHub](https://img.shields.io/badge/code-SkillNerds%2Fxskill-243B45?style=flat-square&logo=github)](https://github.com/SkillNerds/xskill)
[![Paper](https://img.shields.io/badge/paper-PDF-8E44AD?style=flat-square&logo=readthedocs&logoColor=white)](paper/xskill_v4.pdf)
[![Live demo](https://img.shields.io/badge/demo-xskill.wiki-0E7C86?style=flat-square)](https://xskill.wiki/story/)
[![LINUX DO](https://img.shields.io/badge/LINUX%20DO-community-FFB003?style=flat-square)](https://linux.do)

<sub>📄 Статья: <em>xskill: Team-Level Skill Distillation, Sharing, and Evolution for Coding Agents</em> · <a href="paper/xskill_v4.pdf">PDF (19 стр.)</a></sub>

<br>

<img src="docs/assets/demo-v5.gif" width="720" alt="Coding-агент показывает список навыков, дистиллированных xskill из его же прошлых сессий">

</div>

* * *

## ✨ Зачем xskill

Ваш coding-агент каждый раз заново решает одну и ту же знакомую проблему. Вы либо снова всё объясняете, либо вручную ведёте библиотеку промптов, которая тихо гниёт, когда на неё никто не смотрит. xskill убирает эту работу:

- 🚀 **Быстрая установка** — `pip install xskill`, один конфиг, и готово.
- 💬 **Просто пишите код** — демон в фоне наблюдает за вашими реальными сессиями и дистиллирует работающие решения в `SKILL.md`-файлы, которые агент подхватывает автоматически. Ноль дополнительных усилий.
- 🧬 **Самоэволюция, а не самолюбование** — новая версия навыка заменяет старую только если она *измеримо* лучше обслуживает пользователей на живом трафике. Решение по UX-оценкам, а не наивная самопроверка LLM.
- 👥 **Командный мультипликатор** — один решил — вся команда получила. Чем больше команда, тем быстрее и точнее эволюция.

* * *

## 🔁 Решил один — получили все

Как только один коллега разбирается с проблемой в своей сессии, это решение превращается в навык — и агенты остальных сами его получают. Никто ничего не должен записывать вручную.

<div align="center">
<img src="docs/assets/xs_multiplier.svg" width="820" alt="Один человек решает проблему однажды; xskill дистиллирует её в навык, который мгновенно расходится по всей команде">
</div>

## 🧩 Через любой агент и любое устройство — одна библиотека

Claude Code на ноутбуке, Codex на сервере, Cursor в IDE. xskill собирает обезличенные траектории отовсюду, развивает единую общую библиотеку и синхронизирует результат обратно в каждого вашего агента.

<div align="center">
<img src="docs/assets/xs_crosscontext.svg" width="860" alt="Несколько агентов и устройств питают один trajectory watcher и одну эволюционирующую библиотеку навыков, которая синхронизируется обратно во все агенты">
</div>

## 🌱 От башен к коллективной эволюции

Без общей самоусовершенствующейся библиотеки каждый разработчик в одиночку переизобретает одни и те же решения. xskill превращает эти потраченные впустую изолированные усилия в складывающийся общий опыт.

<div align="center">
<img src="docs/assets/xs_silos_vs_collective.svg" width="860" alt="Слева: разработчики поодиночке решают одну и ту же проблему. Справа: разработчики подключены к одной эволюционирующей общей библиотеке.">
</div>

* * *

## 🏗 Архитектура

<div align="center">
<img src="docs/assets/xs_architecture.svg" width="900" alt="Архитектура xskill: экосистемы агентов → trajectory watcher → сплиттер атомов → маршрутизатор навыков → агент-редактор навыков → canary A/B → репозиторий навыков, с командным режимом">
</div>

Работу выполняют несколько узких LLM-агентов. Один режет траекторию на **Атомы** (кусочки с единственным намерением); один **маршрутизирует** каждый Атом к нужному навыку; один **перепишивает** `SKILL.md`, когда у навыка накопилось достаточно материала; один **A/B-тестирует** новые версии на живом трафике и оставляет победителя. Каждый навык — отдельный git-репозиторий, поэтому любое изменение версионируется и обратимо. Подробности: [`docs/agent.md`](docs/agent.md).

* * *

## ⚙️ Форк: client-side all-AI (main)

В нашем форке тяжёлые LLM-стадии вынесены на клиентов команды, а сервер
работает координатором и **не хранит LLM-ключей**:

| Стадия | Где выполняется | Механизм |
| --- | --- | --- |
| split траекторий + routing proposals | **клиент** (`client.yaml: split`) | `team/client/splitter.py` |
| cluster (TaskClusterAgent, включая новые навыки) | **клиент** (`client.yaml: cluster`) | cluster-jobs (`/api/v1/team/cluster-jobs/*`) |
| edit / graduate / jam (SkillEditAgent) | **клиент** (`client.yaml: edit`) | edit-jobs v2 (`/api/v1/team/edit-jobs/*`) |
| desc_opt + trigger_probe | **клиент** (`skill_opt.enabled: true` по умолчанию) | локально из `skill_catalog` в payload edit-job (decoy-каталог без серверного embedding) |
| generate (`GenerateAgent`) | **клиент** (`client.yaml: generate`) | generate-jobs (`/api/v1/team/generate-jobs/*`) |
| embeddings (поиск, рекомендации, decoys) | **сервер, локально** | Ollama `embeddinggemma:300m-qat-q4_0`, `127.0.0.1:11434` |
| очереди / lease / валидация / git / canary / UX | сервер | координатор |

Клиентский `~/.xskill/client.yaml` (конфигурация по умолчанию — `deepseek/deepseek-flash`;
для `qwen4` см. примечание ниже):

```yaml
split:
  enabled: true
  max_workers: 2            # 2 параллельных split-траектории
  llm:
    base_url: https://litellm.example.com/v1   # пример; свой эндпоинт выдаёт администратор
    model: deepseek/deepseek-flash   # модель по умолчанию; для qwen4 — см. ниже
    api_key: <ключ LiteLLM>
    max_tokens: 16384
    max_context: 256000
    request_timeout: 180
  rate_limit:
    rpm: 60
    tpm: 120000
    max_inflight: 4         # общий лимит одновременных LLM-запросов процесса
edit:
  enabled: true
  poll_interval: 10
  workers: 2                # 2 edit-задачи параллельно
  max_atoms: 12
  atom_chars: 1000
  rate_limit:
    max_inflight: 4
cluster:
  enabled: true
  poll_interval: 10
  workers: 2                # 2 cluster-задачи параллельно
  atom_chars: 1200
generate:
  enabled: true
  poll_interval: 10
  workers: 1                # generate редкий, но тяжёлый
  request_timeout: 300

# Защита: окно активности ИИ-воркеров (вне окна LLM не вызывается, токены не тратятся)
active_window:
  enabled: false            # true → ограничить расход по времени
  start: "09:00"
  end: "21:00"
  # days: [mon, tue, wed, thu, fri, sat, sun]   # опционально; по умолчанию все дни
```

> **Если возвращаетесь на `qwen4`:** `model: qwen4`, `split.max_workers: 1`,
> `edit.workers: 1`, `cluster.workers: 1`, `generate.workers: 1`,
> `max_inflight: 1` в `split.rate_limit` и `edit.rate_limit` (qwen4 держит
> 2 сессии на аккаунт; одно окно оставляем серверу/другим клиентам).
> `edit`/`cluster`/`generate` наследуют `split.llm` и `split.rate_limit`.
> `active_window` — окно локального времени, когда клиент принимает и обрабатывает ИИ-задачи: вне окна `split`/`edit`/`cluster`/`generate`/`desc_opt` не вызывают LLM (в логе `вне окна активности (...)`).

Серверный `~/.xskill/config.yaml` (LLM нет; embedding — локальный Ollama):

```yaml
ai_on_clients: true
ai_fallback: false
embedding:
  base_url: http://127.0.0.1:11434/v1
  model: embeddinggemma:300m-qat-q4_0
  api_key: ollama
  dim: 768
  rate_limit: { max_inflight: 2 }
edit_jobs:
  enabled: true
  batch_size: 5
cluster_jobs:
  enabled: true
  batch_size: 8
```

Автозапуск на сервере (`systemd --user` + linger; после перезагрузки
поднимаются сами):

```bash
systemctl --user enable --now xskill-server.service ollama.service
loginctl show-user "$USER" -p Linger     # должно быть Linger=yes
```

Установка/проверка локального Ollama-embedding на сервере:

```bash
# Ollama user-level (без sudo): ~/opt/ollama + ~/bin/ollama
~/bin/ollama pull embeddinggemma:300m-qat-q4_0
curl -s http://127.0.0.1:11434/v1/embeddings -H 'Content-Type: application/json' \
  -d '{"model":"embeddinggemma:300m-qat-q4_0","input":["проверка"]}'
```

`xskill generate` выполняется на клиенте (задача `generate-jobs`: снапшот
навыков + REST-прокси поиска/чтения траекторий; сервер валидирует и коммитит).
`desc_opt` включён (`skill_opt.enabled: true`) и выполняется на клиенте полностью локально (до 400 LLM-вызовов на правку — на qwen4 может быть долго). Подробный
план и дизайн: [`docs/dev-plan/client-side-all-ai-design.md`](docs/dev-plan/client-side-all-ai-design.md),
журнал изменений: [`FORK-CHANGELOG.md`](FORK-CHANGELOG.md).

### MCP-сервер и избирательные навыки для OpenCode (0.7.30+)

`xskill mcp --stdio` — локальный MCP-сервер (stdio, JSON-RPC 2.0, без новых
зависимостей), который даёт агенту навыки библиотеки и коллективную память
команды как инструменты: `search_skills` / `skill_read`, `traj_search` /
`traj_cards` / `traj_read`, `atom_search` / `atom_read`, `status` / `stats` /
`dashboard_link` — всё строго на чтение. Подключение в OpenCode — запись
`xskill` в `mcp.servers` с `"protocol": "legacy"`; вместе с `permissions`
(`skill * → deny` + `allow` для ядра навыков) это убирает из промпта рекламу
всей библиотеки (~15k токенов на каждый шаг) при том, что все навыки
остаются доступны агенту он-деманд. Инструкция агента — раздел «xskill MCP»
в `AGENTS.md`.

Серверная часть дополнена endpoint'ом чтения текста навыка
(`/api/v1/team/skill/{name}/document`). Пошаговая установка клиента
(Linux/Windows), wheel-скачивание из раздела дашборда **«Загрузка»** (0.7.31)
и готовые шаблоны `opencode.jsonc` / `AGENTS.md` — на wiki-страницах команды
«Библиотека скилов» и «Клиент» (приложение А).

* * *

## 🚀 Начало работы

> **Примечание для форка:** `pip install xskill` с PyPI — оригинальная версия
> без патчей форка (поддержка OpenCode v2, русский CLI/дашборд, client-side
> all-AI, MCP-сервер). Команде устанавливайте пакет из ветки **main** форка
> либо wheel'ом с текущего сервера — раздел дашборда **«Загрузка»** (см.
> «Форк: client-side all-AI» ниже и [`FORK-CHANGELOG.md`](FORK-CHANGELOG.md)).

### Путь A — один пользователь, локально

```bash
pip install xskill          # Python 3.9+
xskill serve                # создаст ~/.xskill/config.yaml, затем завершится
```

Откройте `~/.xskill/config.yaml` и заполните два эндпоинта моделей (LLM и модель эмбеддингов):

```yaml
skill_dir: ~/.xskill/skill

llm:
  base_url: https://api.deepseek.com
  model:    deepseek-v4-flash
  api_key:  YOUR_KEY

embedding:
  # У DeepSeek нет эмбеддингов. Используйте DashScope / OpenAI / Ollama, например:
  base_url: https://dashscope.aliyuncs.com/compatible-mode/v1
  model:    text-embedding-v4
  api_key:  YOUR_KEY
  dim:      0
```

Блок `llm` — общий по умолчанию. Если конфиг уже есть, можно оставить как есть.

Хотите отдельную модель или эндпоинт для стадий split, cluster или edit? Добавьте необязательный блок `llm_agents` — его можно и вовсе пропустить. Любая неназначенная стадия или поле берётся из `llm_skill` (если задан), затем из `llm`. `xskill generate` по-прежнему использует только `llm` и `llm_skill`. После изменений просто перезапустите `xskill serve`.

```yaml
# необязательно — если не задавать, все три стадии используют llm выше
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

Запустите `xskill serve` ещё раз — он сам найдёт всех поддерживаемых агентов на вашей машине и начнёт наблюдение. Чтобы подтянуть архив старых траекторий:

```bash
xskill registry add /path/to/trajectories
```

### Путь B — командный режим (главный сценарий)

Одна машина становится сервером; остальные подключаются тонкими клиентами и работают с одной эволюционирующей библиотекой.

```bash
xskill serve --server                          # напечатает join-токен
xskill connect <host:port> --token <token> --name <user-id>
```

По умолчанию загружается всё. Чтобы грузить только отдельные проекты: `xskill privacy mode allowlist`, затем `xskill privacy allow` в каждом проекте; `xskill privacy status` показывает решение по каждому проекту. Администратор сервера может потребовать allowlist для всех через `team.server.privacy_mode: allowlist` (клиентам этой версии или новее).

После успешного connect наберите `/xskill-helper` в Claude Code, Codex, OpenCode, Cursor или другом обнаруженном агенте — увидите команды generate, search и обновления. Если у вас ещё нет адреса и токена —воспользуйтесь командой выше как примером и запросите данные у администратора своего сервера. Не подключайтесь к публичным внешним инстансам.

- **Тихо дистиллировать лучших** — решение одного человека автоматически доходит до всей команды.
- **Любой workflow подключается** — Codex, Claude Code, Cursor IDE; все присоединяются к одной библиотеке, синхронизированной между инструментами.
- **Траектории остаются приватными** — сессии обезличиваются перед загрузкой.
- **Эволюция по A/B** — изменение измеряется на каждого пользователя, прежде чем распространиться. Больше людей → быстрее и точнее эволюция.
- **Эксперты могут учить вручную** — отредактируйте навык локально, и он будет подхвачен как `user-staging/<client_id>` для следующего цикла эволюции.

#### Генерация или переработка навыка по требованию

`generate` не создаёт навык с нуля. Он дистиллирует или перерабатывает навык из существующих траекторий, к которым team-сервер даёт доступ; инструкция на естественном языке лишь описывает желаемый результат. Подключившись к командному серверу с поддержкой `generate`, создайте навык так:

```bash
xskill generate "Создай навык для диагностики утечек памяти Python с частыми диагностическими командами"
```

Той же командой можно переработать существующий навык на основе траекторий. Укажите имя навыка и опишите изменение в инструкции:

```bash
xskill generate "Перепиши существующий навык python-memory-debug, добавив шаги диагностики для Windows"
```

Если агент должен в приоритете опереться на траектории конкретных пользователей, используйте `--name`; несколько идентификаторов — через запятую. Без этого параметра агент может искать по всем траекториям, доступным серверу:

```bash
xskill generate --name alice,bob "Построй навык миграций баз данных из успешных сессий этих пользователей"
```

Задача может подождать свободного места в пуле SkillEdit. CLI печатает логи очереди и выполнения; по завершении сгенерированный или переработанный навык коммитится прямо в main и закрепляется в рекомендациях инициатора. Если CLI сообщает, что сервер слишком стар, попросите администратора обновить team-сервер.

#### Постоянная работа в фоне

По умолчанию `xskill connect` подключается **напрямую**, минуя корпоративные прокси — коллегам во внутренней сети больше не нужно вручную настраивать `NO_PROXY`. Флаг `--use-proxy` добавляйте только если единственный выход машины — прокси, реально доступный серверу.

На **Windows** `connect` сам устанавливается как задача Планировщика (запуск при входе, перезапуск при падении, без ограничения по времени) и сразу возвращает управление — терминал держать не нужно:

```bash
xskill connect <host:port> --token <TOKEN>   # первый раз: handshake + фоновая автозадача
xskill status                                 # состояние демона (pid / сервер / client_id)
xskill stop / xskill start                    # остановить / перезапустить (после первого connect)
```

На **Linux** `xskill start` устанавливает connect фоновой службой (systemd --user: автозапуск, самовосстановление после сбоев; для WSL требуется `[boot] systemd=true` в `/etc/wsl.conf`). На **macOS** launchd-бэкенд в разработке — пока используйте foreground-форму `xskill connect --foreground`.

#### Поиск и обмен навыками по требованию (SkillHub)

Помимо персональных рекомендаций сервера, навыки можно напрямую искать, скачивать и публиковать:

```bash
xskill search <keywords>                                      # поиск навыков: метаданные и ID
xskill download <skill-id>                                    # интерактивный выбор агентов для установки
xskill download <skill-id> --agent claude-code --agent codex -y  # неинтерактивная установка в указанных агентов
xskill upload ./my-skill                                      # упаковать и расшарить локальный навык с командой
xskill search <keywords> --download                           # временный поиск и установка в ротационные слоты
```

`search` использует гибрид ключевых слов и семантических векторов. `download` устанавливает навык постоянно в выбранные harness'ы. `upload` публикует папку навыка (с `SKILL.md`), чтобы остальная команда сразу могла найти и использовать его.

#### Поиск и изучение траекторий сессий

При сложных багах или нетривиальных workflow запрашивайте историю командных или локальных сессий (траектории) и дистиллированные атомарные задачи (Атомы), чтобы увидеть проверенные решения и диагностические шаги:

```bash
xskill traj search "утечка памяти"                            # поиск релевантных траекторий сессий
xskill traj search --name alice,bob "утечка памяти"           # сузить поиск до конкретных членов команды
xskill traj read <traj_id> --offset-start 1 --offset-end 100  # чтение строк транскрипта в диапазоне

xskill atom search "обновление oauth токена"                  # поиск дистиллированных атомарных сегментов
xskill atom read <atom_id>                                     # чтение строк транскрипта конкретного Атома
```

Готовность standalone: `xskill traj search` работает сразу после `pip install xskill` без подключения к серверу. Первый поиск автоматически сканирует локальные harness'ы и строит индекс, либо запустите `xskill init` для пошаговой настройки. Подключившись к командному серверу, поиск по умолчанию идёт по командному каталогу; `--local` ограничивает поиском этой машины.

#### Опционально: смена алгоритмического ядра

xskill поставляется с встроенным native-ядром (агенты split, cluster, edit), которое двигает эволюцию навыков. В командном режиме администратор может на странице настроек сменить `kernel_id` на стороннее ядро, например OpenEarth. Внешнее ядро берёт на себя этап «сгенерировать навыки из готовых атомов», остальное не меняется. Это полностью опционально — не задавайте блок `kernel`, и ничего не изменится.

Инструкция по настройке: [руководство по алгоритмическим ядрам](docs/openearth-kernel.md).

* * *

## 🔌 Работает с вашими агентами

| Агент | Статус | Сбор траекторий | Установка навыков |
| ----- | ------ | ----------------- | ------------- |
| **Claude Code** | ✅ проверено | `~/.claude/projects/` | symlink → `~/.claude/skills/<name>/` |
| **Codex CLI** | ✅ проверено | `~/.codex/sessions/` | symlink → `~/.agents/skills/<name>/` |
| **OpenCode** | ✅ проверено | SQLite `~/.local/share/opencode/opencode.db` (форк: схемы v1+v2) | symlink → `~/.agents/skills/<name>/` |
| **OpenClaw** | 🟡 реализовано | `~/.openclaw/agents/` | copy → `~/.agents/skills/<name>/` |
| **Cursor** | 🟡 реализовано | `~/.cursor/projects/*/agent-transcripts/` | symlink → `~/.cursor/skills/<name>/` |
| **Trae** | 🟡 реализовано | IDE `state.vscdb` / CLI `trajectory_*.json` | symlink → `~/.trae-cn/skills/`, `~/.trae/skills/` |
| **DeepSeek Harness (dsh)** | 🟡 реализовано | `~/.dsh/sessions/` (обычные и zstd-сессии) | symlink → `~/.dsh/skills/<name>/` |
| **Любой другой агент** | вручную | SDK `xskill.adapters.submit_trajectory` | copy/symlink каталога `SKILL.md` |

## 📖 Концепции

| Термин | Значение |
| ---- | ------- |
| **Траектория (Trajectory)** | Один запуск агента — транскрипт сессии (`traj_*.md`). |
| **Атом (Atom)** | Минимальный слайс траектории с единственным намерением. Маршрутизация происходит на этом уровне. |
| **Навык (Skill)** | `SKILL.md` плюс опциональные скрипты, в собственном версионируемом git-каталоге. |
| **Canary** | A/B-тест текущего навыка против нового кандидата на живом трафике. |
| **UX-оценка** | Насколько хорошо навык обслужил пользователя на Атоме; 1–10 по итогу самого взаимодействия. Canary оставляет версию с бо́льшим средним. |

* * *

## 🗺 Дорожная карта

- Больше адаптеров агентов — Goose, OpenHands, Aider
- ~~Нативный MCP-серверный интерфейс (навыки как инструменты)~~ — ✅ в форке с 0.7.30: `xskill mcp --stdio`, 10 read-only инструментов (навыки, траектории/атомы, статусы)
- ~~Web UI для просмотра библиотеки и статистики canary~~ — ✅ дашборд; в форке добавлен раздел «Загрузка» (установка клиента, 0.7.31)
- Маркетплейс навыков — импорт/экспорт переносимых бандлов
- Мульти tenant-библиотеки (отдельный `skill_dir` на команду)

## 📰 Новости

- **2026-12-22** Форк `v0.7.31`: раздел дашборда «Загрузка» — пошаговая установка клиента (Linux/Windows, client.yaml, приватность, синхронизация с OpenCode) и скачивание wheel текущей версии сервера прямо со страницы.
- **2026-12-22** Форк `v0.7.30`: MCP-сервер `xskill mcp --stdio` (навыки и коллективная память команды как инструменты OpenCode, protocol legacy) + серверный endpoint чтения текста навыка `/api/v1/team/skill/{name}/document`.
- **2026-12-18…21** Форк `v0.7.19–0.7.28`: client-side all-AI (split/edit/cluster/generate на клиентах, сервер без LLM-ключей), поддержка схемы БД OpenCode v2, русский CLI/дашборд, окно активности ИИ-воркеров (`active_window`).
- **2026-08-27** `v0.7.0`: Generate читает траектории через traj_search, traj_cards, atom_search и read_traj, умеет инкрементально пополнять wiki; `xskill init` может пропустить подключение к команде и не рвёт существующее соединение клиента.
- **2026-08-17** `v0.6.32a1`: Свежайшие траектории сплитятся и кластеризуются первыми; админы могут на лету менять места в пулах и веса LLM; generate, ждущий слот LLM, всегда проходит первым; импортированные навыки, уже готовые к SkillEdit, занимают место редактирования раньше дистиллированных.
- **2026-08-14** `v0.6.31`: `xskill rebuild --force` больше не падает на непустом `.git/objects`; полный rebuild сохраняет навыки, внесённые через `xskill import`, и очищает только дистиллированные.
- **2026-08-14** `v0.6.30`: Командный `xskill import` закрепляет навык в рекомендациях инициатора; в библиотеке навыков появилась звезда для pin в свою ленту и индикаторы «отправлено/закреплено»; импортированные навыки сразу видны в списке.
- **2026-08-14** `v0.6.30a3`: Командный `xskill generate` печатает статус очереди/выполнения в CLI вместо пустого ожидания; смешанная legacy-история установок больше не блокирует установку импортированного навыка в harness'ы.
- **2026-08-14** `v0.6.30a2`: После компакции контекста командный `xskill generate` сохраняет уже выполненную работу инструментов вместо обнуления памяти агента.
- **2026-08-14** `v0.6.30a1`: В командном режиме появились `xskill generate` (запись навыков в main по инструкции пользователя) и `xskill import` (перенос существующих навыков в native-репозиторий).
- **2026-08-03** `v0.6.29a6`: `pymilvus` стал опциональным (`xskill[milvus]`) с numpy/in-memory фолбэком; на странице «Моё» — лимиты установок клиента, использование загруженных навыков, статусы коммитов; точные совпадения имени/ID в SkillHub ранжируются Top1; дашборд показывает назначения версий рекомендаций.
- **2026-08-03** `v0.6.29a5`: Тяжёлая работа рекомендаций изолирована от веб-процесса; добавлены векторная сверка Milvus Lite и предрасчёт рекомендаций для «грязных» пользователей.
- **2026-07-30** `v0.6.29a4`: Дашборд получил персональную страницу «Моё» как landing по умолчанию с пагинацией вкладов и лентой мира; install ledger чинит сиротские установки после сбоя миграции.
- **2026-07-30** `v0.6.29a3`: Движок рекомендаций перешёл на чистый round-robin по центрам интересов; UX-оценки хранятся в registry.db; install ledger переехал в SQLite с транзакционным удалением.
- **2026-07-07** — `v0.6.2a2`: Исправлен «Access Denied» на Windows при блокировке schtasks групповой политикой; автофолбэк в папку Startup, чтобы `connect` уходил в фон без админ-прав.
- **2026-07-07** — `v0.6.2`: Профилирование пользователей + движок рекомендаций навыков (`--name`, кластеризация интересов, гибрид качество/релевантность 80/20, canary с приоритетом staging); сторонний SkillHub; REST-запрос UX-оценок; Windows-демон через планировщик (`xskill start/stop/status`).
- **2026-05-29** — Адаптер Trae IDE / Trae Agent.
- **2026-05-23** — `v0.5.0`: командный режим (client-server), обезличивание траекторий, Python 3.9, системный `git` больше не нужен.
- **2026-05-20** — MIT open source; публикация на PyPI: `pip install xskill`.
- **2026-05-12** — Поддержка Claude Code, Codex, OpenCode; подключены OpenClaw и Cursor.

* * *

## 🙏 Благодарности

xskill опирается на общее направление исследований trajectory-to-skill (HKU OpenSpace, Alibaba Trace2Skill, ECNU AutoSkill и другие) и на экосистемы агентов, к которым подключается — Claude Code, Codex, OpenCode, Cursor, OpenClaw, Trae.

## 🤝 Вклад

Issues и PR приветствуются — особенно адаптеры новых агентов. Guidelines — в репозитории.

## 📝 Цитирование

```bibtex
@misc{xskill2026,
  title        = {xskill: Team-Level Skill Distillation, Sharing, and Evolution for Coding Agents},
  author       = {SkillNerds},
  year         = {2026},
  howpublished = {\url{https://github.com/SkillNerds/xskill}}
}
```

## 📄 Лицензия

MIT © [370025263](https://github.com/370025263). См. [LICENSE](LICENSE).

---

> 🌐 Русская версия — единственный актуальный README форка (перевод с китайского/английского, сообщество форка); ранее существовавшие README.en.md / README.zh-CN.md удалены как устаревшие. Оригинал апстрима: [SkillNerds/xskill](https://github.com/SkillNerds/xskill).