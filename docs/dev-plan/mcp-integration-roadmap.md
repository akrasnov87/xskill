# Оценка проекта и дорожная карта MCP-интеграции с OpenCode

> Статус: **предложение / дорожная карта** · Ветка: `feat/client-side-split` ·
> Дата: 2026-12-21

## 1. Оценка проекта xskill (форк `akrasnov87/xskill`)

### Сильные стороны

- **Зрелая многокомпонентная архитектура**: CLI (`xskill …`), локальный
  демон/сервер (FastAPI + watcher + agent-worker), веб-дашборд, team-режим
  клиент/сервер, отдельный git-репозиторий на каждый навык, canary A/B по
  UX-оценкам, рекомендации, SkillHub, метрики/статистика.
- **Тестовая база**: 3000+ тестов (включая e2e/acceptance), подробные
  `docs/dev-plan/*`, продуманная модель данных (атомы → кандидаты → навыки,
  траектории, регистрация клиентов).
- **Интеграция с OpenCode уже есть на уровне экосистемы**: сессии читаются из
  SQLite `~/.local/share/opencode/opencode.db` (включая v2-схему), навыки
  ставятся в официальный путь OpenCode `~/.agents/skills/`, есть
  `/xskill-helper`.
- **Client-side all-AI (наш форк)**: LLM-стадии (split, cluster,
  edit/graduate/jam, desc_opt, generate) выполняются на клиентах, сервер —
  координатор без LLM-ключей (`ai_on_clients: true`, `llm=off
  (clients-only)`); embeddings — локальный Ollama
  (`embeddinggemma:300m-qat-q4_0`, `127.0.0.1:11434`); плюс защиты
  `active_window`, rate limits, ownership-first, валидация недоверенных
  результатов.

### Слабые стороны / риски

- Высокая сложность и связность кода; много legacy-путей (серверные fallbacks,
  дублирующая логика), часть комментариев/строк на китайском.
- Зависимость от LLM-провайдера и его лимитов (qwen4 — 2 сессии, deepseek —
  лимиты); без онлайн-клиентов AI-задачи ждут. `desc_opt` включён и может быть
  тяжёлым (до 400 LLM-вызовов на правку).
- **MCP сейчас отсутствует**: в README он только в «Дорожной карте» («Нативный
  MCP-серверный интерфейс — навыки как инструменты»), в коде MCP-сервера/клиента
  нет.
- Для MCP потребуется закрыть безопасность (чужие траектории,
  `allow_read_others`, секреты, write-операции), лимиты вывода (контекст
  OpenCode) и таймауты.

### Вывод

Проект функционально зрелый, с готовым набором функций/API, поэтому прикрутить
MCP — **реально и относительно недорого**: потребуется тонкий адаптер, а не
переделка ядра.

## 2. Можно ли прикрутить MCP и как

Да. Два основных варианта:

1. **Локальный stdio MCP-сервер (рекомендуется для OpenCode)**: новая команда
   `xskill mcp --stdio` (FastMCP или минимальный JSON-RPC stdio). Читает
   `~/.xskill/` и `~/.xskill/team_client.json`, для командных операций ходит в
   team server через HTTP с `X-Xskill-Token` / `X-Xskill-Client` (как CLI). Не
   требует открывать порты и встраивается в текущий
   `~/.config/opencode/opencode.jsonc` в `mcp.servers` (там уже `fess`,
   `mediawiki`, `atlassian`, `yandex-mail` в формате `type: "local",
   command: [...]`).
2. **Удалённый HTTP MCP на team server** (streamable HTTP/SSE, `/xskill/mcp`
   за nginx, отдельная авторизация) — полезно для веб-клиентов/нескольких машин,
   но больше работы по auth/безопасности.

Пример в OpenCode (в `mcp.servers`):

```jsonc
"xskill": {
  "type": "local",
  "command": ["/home/a-krasnov/venvs/xskill/bin/python", "-m", "xskill", "mcp", "--stdio"],
  "disabled": false,
  "timeout": { "startup": 15000 }
}
```

## 3. Где MCP полезен в связке с OpenCode

OpenCode уже сам подхватывает установленные `SKILL.md` из `~/.agents/skills/`,
поэтому MCP не нужен, чтобы «раздавать» статические навыки. Его главная
ценность — **динамические действия, которых не может статический скилл**.

### 3.1. Поиск и подтягивание навыков по задаче

- `xskill_search_skills(query)` — поиск по всей командной библиотеке (включая
  не установленные навыки);
- `xskill_skill_read(name)` — прочитать `SKILL.md`/бандл конкретного навыка;
- `xskill_skill_download(name)` / `xskill_recommended()` — установить/закрепить
  нужный навык или посмотреть персональные рекомендации.

Ценность: OpenCode не обязан иметь все 80+ навыков в контексте — агент
спрашивает xskill, когда навык действительно нужен.

### 3.2. Коллективная память прошлых сессий (самое уникальное)

- `xskill_traj_search(query, names?)`, `xskill_traj_cards(ids)`,
  `xskill_traj_read(traj_id, offset, limit)`;
- `xskill_atom_search(query, top_k)`, `xskill_atom_read(atom_id)`.

Ценность: агент в OpenCode может спросить «как коллеги решали такую задачу» и
прочитать фрагмент реальной сессии/атома — это RAG поверх живого опыта команды,
чего статические скиллы не дают. На сервере это уже есть
(`/api/v1/team/trajectories/*`, `/atoms/*`), нужно только обернуть.

### 3.3. Обратная связь и эволюция навыков

- `xskill_feedback(skill, score 1..10, comment?)` / `xskill_report_usage(...)` —
  отметить, помог ли навык, чтобы работали UX-оценки, canary и приоритеты
  рекомендаций;
- `xskill_report_problem(skill, description)` / `xskill_propose_edit(skill,
  changes)` — передать замечание или предложить правку (push-edit/user-staging);
- `xskill_generate(instruction, names?)` — попросить систему сгенерировать или
  переписать навык из траекторий, вернуть `job_id`/статус; OpenCode-агент может
  сам инициировать «зафиксируй это в навык»;
- `xskill_upload_skill(path)` / `xskill_import_skill(path)` — отправить локальный
  навык в команду.

### 3.4. Наблюдаемость и служебное

- `xskill_status()` — подключён ли клиент, версия, сервер, режим;
- `xskill_stats()` — расход токенов/стоимость, включая «Обработка на клиенте»;
- `xskill_pipeline_status()` — что в очереди edit/cluster/generate (через
  `/api/v1/dashboard/pipeline/live`);
- `xskill_dashboard_link()` — одноразовая ссылка входа в дашборд;
- `xskill_privacy_status()` — что можно читать/выгружать.

### 3.5. MCP resources/prompts

- resource `xskill://skill/<name>` — содержимое `SKILL.md`;
- prompt `/xskill-helper` как MCP prompt;
- удобно для OpenCode, но вторично по сравнению с tools.

## 4. Что учесть при реализации

- **По умолчанию read-only**: tools только на чтение; мутации (`generate`,
  `upload`, `feedback`, `download/pin`, `propose_edit`) — явными отдельными
  инструментами с понятными названиями и проверкой прав.
- Уважать `team.server.allow_read_others=false` и `names`-фильтр (не отдавать
  чужие траектории), не логировать секреты, ограничивать размеры ответов
  (строки/символы), ставить таймауты.
- Переиспользовать существующие функции CLI/API (`traj_search`, `atom_search`,
  `skill_manifest`, REST `/trajectories/search` и т.д.) — не дублировать логику.
- **Этап 1 (быстро, ~день)**: `xskill mcp --stdio` с read-only инструментами
  `status/stats/search_skills/skill_read/traj_search/traj_cards/traj_read/
  atom_search/atom_read/dashboard_link`, добавить блок в `opencode.jsonc`,
  проверить, что OpenCode видит tools и они не ломают контекст.
- **Этап 2**: write-инструменты (`generate`, `feedback`, `download`, `upload`,
  `propose_edit`) + опционально HTTP MCP на сервере.
- **Этап 3**: resources/prompts, авто-триггер обратной связи, лимиты/квоты.
