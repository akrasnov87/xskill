# Русская документация xskill

Переводы документации проекта [xskill](../../README.md) с китайского и английского языков. При расхождениях верьте [оригиналам](../).

## Основные документы

| Документ | Описание |
|---|---|
| [targeted-distillation.md](targeted-distillation.md) | ([оригинал](../targeted-distillation.md)) — Дистилляция указанного навыка: ограничение прогона дистилляции одним навыком через веб-консоль и CLI. |
| [dashboard-metrics.md](dashboard-metrics.md) | ([оригинал](../dashboard-metrics.md)) — Определения метрик Dashboard: аудит всех метрик, найденные «мёртвые колонки» и рекомендации по исправлению. |
| [openearth-kernel.md](openearth-kernel.md) | ([оригинал](../openearth-kernel.md)) — Опциональное подключение стороннего алгоритмического ядра OpenEarth вместо встроенного native-ядра. |
| [northbound-api.md](northbound-api.md) | ([оригинал](../northbound-api.md)) — Северный (external) REST API сервера xskill: team C/S протокол, Skill/Trajectory/Canary API, Dashboard API. |
| [thresholds.md](thresholds.md) | ([оригинал](../thresholds.md)) — Список всех порогов, лимитов и градаций оценок в конвейере xskill v2 (AtomTask). |
| [runtime-data-structure.md](runtime-data-structure.md) | ([оригинал](../runtime-data-structure.md)) — Структуры данных trajectory во время выполнения: тройка файлов, класс Trajectory, таблица SQLite. |
| [agent.md](agent.md) | ([оригинал](../agent.md), с английского) — Дизайн агентов: TaskAgent, TaskClusterAgent и SkillEditAgent, как они строят навыки из траекторий. |
| [deployment-mode.md](deployment-mode.md) | ([оригинал](../deployment-mode.md), с английского) — Режимы развёртывания: standalone (одиночное использование) и team (клиент-сервер). |
| [task-graph-runtime.md](task-graph-runtime.md) | ([оригинал](../task-graph-runtime.md)) — Логический граф задач (Logical Task Graph) в рантайме: read-модель, очередь грязных записей, воркеры. |
| [auto-update-audit.md](auto-update-audit.md) | ([оригинал](../auto-update-audit.md)) — Аудит сбоев автообновления клиента на Windows: цепочка дефектов и починки. |

## Архитектурные решения (ADR)

| Документ | Описание |
|---|---|
| [adr/0001-rate-limit-diy-not-litellm.md](adr/0001-rate-limit-diy-not-litellm.md) | ([оригинал](../adr/0001-rate-limit-diy-not-litellm.md)) — ADR-0001: собственный токен-бакет для ограничения частоты запросов без внедрения LiteLLM. |
| [adr/0002-logical-task-and-attempt-model.md](adr/0002-logical-task-and-attempt-model.md) | ([оригинал](../adr/0002-logical-task-and-attempt-model.md)) — ADR-0002: модель Logical Task и Task Attempt поверх Atom. |

## Экосистемы агентов

Матрица «экосистема агента × ОС»: где агент хранит траектории, куда xskill пишет навыки, приоритеты загрузки.

| Документ | Описание |
|---|---|
| [ecosystem/CATALOG.md](ecosystem/CATALOG.md) | ([оригинал](../ecosystem/CATALOG.md)) — Каталог экосистем: сводная матрица путей и механизмов для всех агентов и ОС. |
| [ecosystem/claude-code.md](ecosystem/claude-code.md) | ([оригинал](../ecosystem/claude-code.md)) — Claude Code: пути траекторий и навыков, порядок загрузки, инструменты. |
| [ecosystem/codex.md](ecosystem/codex.md) | ([оригинал](../ecosystem/codex.md)) — Codex CLI: сессии, скилы, scope-приоритеты. |
| [ecosystem/gemini-cli.md](ecosystem/gemini-cli.md) | ([оригинал](../ecosystem/gemini-cli.md)) — Gemini CLI: chats, skills, activate_skill. |
| [ecosystem/hermes.md](ecosystem/hermes.md) | ([оригинал](../ecosystem/hermes.md)) — Hermes: пути и механизмы подключения. |
| [ecosystem/openclaw.md](ecosystem/openclaw.md) | ([оригинал](../ecosystem/openclaw.md)) — OpenClaw: интеграция и особенности. |
| [ecosystem/openclaw-install-fix.md](ecosystem/openclaw-install-fix.md) | ([оригинал](../ecosystem/openclaw-install-fix.md)) — Уточнённый план установки OpenClaw через copy вместо symlink. |
| [ecosystem/opencode.md](ecosystem/opencode.md) | ([оригинал](../ecosystem/opencode.md)) — OpenCode: SQLite-сессии, skills.paths/urls, переопределение. |
| [ecosystem/trae.md](ecosystem/trae.md) | ([оригинал](../ecosystem/trae.md)) — Trae: пути и механизмы подключения. |

## Планирование разработки (форк)

Документы форка, написанные сразу на русском, и переводы планов апстрима.

| Документ | Описание |
|---|---|
| [dev-plan/client-side-all-ai-design.md](../dev-plan/client-side-all-ai-design.md) | Перенос всех ИИ-вычислений на клиентов, локальный Ollama-embedding на сервере, клиентский и серверный `config`/`client.yaml`. |
| [dev-plan/mcp-integration-roadmap.md](../dev-plan/mcp-integration-roadmap.md) | Оценка проекта и дорожная карта MCP-интеграции с OpenCode (stdio MCP-сервер, tools, этапы). |
| [dev-plan/client-side-split-design.md](../dev-plan/client-side-split-design.md) | Дизайн: клиентский split («split у клиента, мозг на сервере»). |
| [dev-plan/client-side-edit-jobs-design.md](../dev-plan/client-side-edit-jobs-design.md) | Дизайн: client-side edit-jobs (перенос SkillEditAgent на клиентов, ownership-first). |
| [dev-plan/testing-strategy.md](../dev-plan/testing-strategy.md) | ([оригинал](../dev-plan/testing-strategy.md)) — Стратегия тестирования: оси риска и уровни исполнения. |
| [dev-plan/adapter-research.md](../dev-plan/adapter-research.md) | ([оригинал](../dev-plan/adapter-research.md)) — Исследование адаптеров Codex / OpenCode. |