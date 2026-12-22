# Перенос всех ИИ-вычислений на клиентов (clients-only AI)

> Статус: **все этапы 1–6 реализованы**: 1 (cluster-jobs) — 0.7.19,
> 2 (edit v2) — 0.7.22, 3 (desc_opt на клиенте) — 0.7.23, 5
> (Ollama-embedding на прод-сервере + LLM убран из config.yaml) и 6
> (clients-only switch) — 0.7.24, 4 (GenerateAgent на клиенте) — 0.7.25; desc_opt полностью локально (decoy-каталог из snapshota навыков) — 0.7.26.
> Ветка: `feat/client-side-split` · Дата: 2026-12-21
> Предыдущие этапы: `docs/dev-plan/client-side-split-design.md`,
> `docs/dev-plan/client-side-edit-jobs-design.md`

## 1. Цель

Вынести с сервера `xskill team server` **все LLM-вычисления** на клиентов
команды (`xskill connect`). **Embeddings решено оставить на сервере** — но
перевести их с внешнего LiteLLM на **локальный embedding-сервис на
прод-сервере** (Ollama; см. этап 5), чтобы сервер не зависел от внешнего
ИИ-API и не гонял трафик эмбеддингов наружу. Сервер оставляет за собой
детерминированную логику: состояние, очереди задач, аренду/lease, валидацию
недоверенного результата, git-коммиты, консистентность каталога навыков,
canary/UX-скоринг, embedding-сервис и API/дашборд.

Критерий готовности: в server-режиме при включённом `ai_on_clients` сервер
**не создаёт LLMClient для генерации** (LLM-стадии split, cluster,
edit/graduate, desc-opt, generate выполняются на клиентах через единый
протокол задач); `EmbedClient` на сервере есть, но указывает **только на
локальный Ollama (127.0.0.1:11434)** — внешних ИИ-вызовов нет. При отсутствии
клиентов LLM-задачи ждут в очереди (опциональный серверный fallback — только
явным флагом конфига для аварийного режима).

## 2. Инвентаризация: где ИИ сейчас

| Стадия | use_step | Где сейчас | Файлы |
| --- | --- | --- | --- |
| Split траектории на атомы | `atom_split` | клиент (+ серверный fallback) | `team/client/splitter.py`, `pipeline/runner.py` |
| Роутинг атомов по существующим навыкам (proposals) | `atom_router` | клиент (частично) | `team/client/splitter.py` |
| Cluster: маршрутизация остатка + создание новых baby-навыков | `atom_cluster` | **сервер** | `agents/task_cluster_agent.py`, `pipeline/runner.py` |
| Редактирование навыка по кандидатам | `skill_edit_client` / `skill_edit` | клиент (v1) + **серверный fallback/graduate/jam** | `team/client/edit_worker.py`, `team/server/edit_jobs.py`, `pipeline/runner.py` |
| Оптимизация description + trigger_probe | `desc_opt` | **сервер** | `skill/description_opt.py`, `skill/trigger_probe.py`, `agents/agent_tools.py` |
| GenerateAgent (генерация навыков по запросу) | `generate` | **сервер** | `agents/generate_agent.py`, `team/server/generate_jobs.py` |
| Embeddings (навыки, атомы, поиск, рекомендации) | — | **сервер** (остаётся; переводится на локальный Ollama на прод-сервере) | `team/server/engine_factory.py`, `recommend/`, `pipeline/runner.py` (`embed` пул) |
| Canary A/B, UX-скоринг | — | сервер (без LLM) | `canary.py`, `agents/agent_tools.py` |

Вердикт по переносимости:

- **Cluster (включая создание новых навыков)** — да, клиентским cluster-job с
  каталогом-снапшотом и валидацией действий на сервере.
- **SkillEditAgent (fallback/graduate/jam)** — да, расширением edit-jobs:
  graduate и progressive-батчи как дополнительные режимы задачи.
- **Description optimization + trigger_probe** — да, отдельный desc-job
  (клиент прогоняет кейсы и возвращает лучший description + метрики).
- **GenerateAgent** — да, generate-job (клиент выполняет агента, возвращает
  файлы; сервер валидирует и коммитит); нужен доступ к разрешённым
  read-roots (навыки/траектории) — передавать через bundle/API.
- **Embeddings** — **не переносим на клиентов** (решение заказчика).
  Остаются на сервере, но переводятся на локальный embedding-сервис
  (Ollama на прод-сервере, `127.0.0.1:11434`) — см. этап 5. Внешний
  LiteLLM-эмбеддинг отключается.
- **Split** — уже на клиенте; серверный fallback отключается флагом
  (`split.server_fallback: false`).
- **Неперееносимые вещи**: git-коммиты и ветки, валидация результатов,
  выбор/назначение canary-сторон, UX-агрегация, состояние watched skills,
  каталог, ownership/аренда.

## 3. Целевая архитектура

```none
КЛИЕНТ (xskill connect, 1..N машин)               СЕРВЕР (координатор, БЕЗ LLM)
┌─────────────────────────────────────┐   REST     ┌──────────────────────────────┐
│ AI-workers (пул потоков):           │◄──────────►│ /api/v1/team/ai-jobs/*       │
│  ● split worker                     │  claim     │  ● job store (sqlite)        │
│  ● cluster worker (TCA)             │  heartbeat │  ● lease/heartbeat/attempts  │
│  ● edit worker (SEA v2)             │  complete  │  ● валидация результата      │
│  ● desc-opt worker (trigger_probe)  │  fail      │  ● применение к состоянию    │
│  ● generate worker                  │            │    (candidates, git, index)  │
│  свой LLM ключ из client.yaml       │            │  ● каталог/снапшоты версий   │
└─────────────────────────────────────┘            │  ● дашборд/статистика        │
                                                    │  ┌────────────────────────┐  │
                                                    │  │ Ollama (локально)      │  │
                                                    │  │ embeddinggemma:300m    │  │
                                                    │  │ 127.0.0.1:11434/v1     │  │
                                                    │  └────────────────────────┘  │
                                                    └──────────────────────────────┘
```

Ключевой принцип: **клиент предлагает — сервер проверяет и применяет**.
Никакой клиент не пишет в git и не меняет БД напрямую.

### 3.1 Единый протокол AI-задач

Типизированная очередь задач на сервере (вариант: единая таблица `ai_jobs`
с колонкой `type`, либо отдельные таблицы по образцу `edit_jobs.db`):
`job_id`, `type` (`cluster|edit|desc_opt|generate`), `state`
(`pending|leased|completed|failed|expired|stale`), `payload_json`,
`result_json`, `preferred_client_id`, `owner_candidates_json`, `owner_index`,
`lease_client_id`, `lease_until`, `attempts`, `error`, `created_at`,
`updated_at`, `base_version` (версия каталога/HEAD навыка для идемпотентности).

REST (по образцу `/api/v1/team/edit-jobs`):

- `POST /api/v1/team/ai-jobs/claim` (или `/ai-jobs/{type}/claim`) — атомарная
  аренда: owner-first цепочка (last_editor → вкладчики → пул), TTL, heartbeat;
- `POST /api/v1/team/ai-jobs/{id}/heartbeat` — продление аренды;
- `POST /api/v1/team/ai-jobs/{id}/complete` — результат (валидируется);
- `POST /api/v1/team/ai-jobs/{id}/fail` — ошибка (attempts++, fallback);
- `POST /api/v1/team/ai-jobs/release` — возврат своих аренд при старте клиента.

Общее для всех типов: идемпотентность по `(type, subject_key, base_version)`;
повторная доставка результата не создаёт дублей; истёкшая аренда возвращается в
пул; клиент при старте отпускает свои аренды; лимит `max_attempts` → fallback
(если разрешён) или задача снова в пул.

### 3.2 Клиентские воркеры и конфиг

`~/.xskill/client.yaml` — секции `split`/`edit`/`cluster`/`generate` (общий
`llm` и общий process-wide `rate_limit` по `base_url`). **Конфигурация по
умолчанию — `deepseek/deepseek-flash`:**

```yaml
split:
  enabled: true
  max_workers: 2
  llm: { base_url: https://litellm.example.com/v1, model: deepseek/deepseek-flash,
         api_key: ..., max_tokens: 16384, max_context: 256000, request_timeout: 180 }
  rate_limit: { rpm: 60, tpm: 120000, max_inflight: 4 }
edit:    { enabled: true, poll_interval: 10, workers: 2, max_atoms: 12, atom_chars: 1000, rate_limit: { max_inflight: 4 } }
cluster: { enabled: true, poll_interval: 10, workers: 2, atom_chars: 1200 }
generate:{ enabled: true, poll_interval: 10, workers: 1, request_timeout: 300 }
active_window: { enabled: false, start: "09:00", end: "21:00" }  # окно активности ИИ (вне него LLM не вызывается)
```

Для `qwen4` (2 сессии на аккаунт): `model: qwen4`, `workers: 1` у всех
воркеров, `max_inflight: 1` в `split.rate_limit` и `edit.rate_limit`.
`edit`/`cluster`/`generate` наследуют `split.llm` и `split.rate_limit`.

### 3.3 Серверный координатор

- `server.ai_on_clients: true` — watcher не запускает серверные LLM-пулы
  (split/cluster/edit/generate), а только создаёт задачи; `embed`-пул остаётся
  (обслуживает локальный Ollama, см. этап 5);
- health/online-клиенты: `ClientRegistry.last_seen`, наличие клиентов с
  включёнными воркерами; в дашборде — «клиентов онлайн: N, воркеры: ...»;
- политика при отсутствии клиентов: задачи ждут (по умолчанию) либо
  аварийный серверный fallback при `server.ai_fallback: true` (по умолчанию
  `false` для clients-only режима);
- ограничение payload (как в edit-jobs): размеры файлов/атомов, лимиты;
- все результаты проходят строгую валидацию (пути, размеры, схемы JSON,
  существование навыков, вес 1..10, SHA и т.п.).

## 4. Этапы работ

### Этап 0. Общая инфраструктура AI-задач (1–2 коммита)

- Вынести общий код из `team/server/edit_jobs.py` (lease, heartbeat,
  reclaim, owner-chain, валидация, store) в переиспользуемый слой
  `team/server/ai_jobs.py`; edit-jobs становится типом `edit`.
- Миграция схемы: либо `ai_jobs` с `type`, либо общий префикс таблиц;
  сохранить обратную совместимость (старую `edit_jobs.db` читать/мигрировать).
- Клиент: обобщённый базовый воркер (`BaseAIWorker`) с пулом потоков
  (`workers`), общим rate-limiter, claim/heartbeat/complete/fail/release.
- Дашборд «Конвейер»: единая под-дорожка «На клиентах» по типам задач
  (навык/атомы/кейсы, состояние, владелец, клиент-исполнитель); `xskill stats`
  — блок «Обработка на клиенте» по всем новым шагам.
- Тесты: общий протокол, owner-chain, идемпотентность, параллельные воркеры.

**Приёмка:** edit-jobs работают на обобщённом слое, все существующие тесты
зелёные; дашборд показывает обобщённые задачи.

### Этап 1. Cluster-jobs: TaskClusterAgent на клиенте (главный остаток LLM)

**Проблема:** на сервере остаётся `atom_cluster` — роутинг атомов, не
покрытых клиентскими proposals, и создание новых baby-навыков.

**Дизайн:**

- watcher формирует `cluster-job`: батч нераспределённых атомов
  (`atom_id`, `intent`, `summary`, `tags`, `used_skills`, `raw_segment` срез,
  `context_prefix`), снапшот каталога навыков (`catalog_block`, `catalog_version`
  = хеш/версия каталога), настройки (`sysprompt_budget_chars`, лимиты батча).
- Клиентский `cluster_worker` запускает локально `TaskClusterAgent` (тот же
  системный промпт и инструменты, но без прямого доступа к серверной ФС:
  инструменты — `catalog_lookup`/`atom_read` из payload, ответ — строгий JSON
  решений вместо агентских tool-вызовов `add_candidates`/`init_skill`).
- Формат результата (жёсткая схема):
  ```json
  {"decisions": [
    {"atom_id": "...", "action": "add_candidates",
     "skill_name": "existing-skill", "weightscore": 1..10, "note": "..."},
    {"atom_id": "...", "action": "new_skill",
     "new_skill": {"name": "kebab-case", "description": "...",
                   "stub_body": "..."},
     "weightscore": 1..10, "note": "..."}
  ]}
  ```
- Сервер валидирует: все `atom_id` из задания, `catalog_version` актуален
  (навык существует и не удалён), `weightscore` 1..10, имя нового навыка
  уникально/нормализовано, нет дублей; применяет транзакционно: обновляет
  `.candidates.yml`, помечает атом `clustered`, при `new_skill` создаёт
  baby-навык (init stub) и кандидата — в одном месте/очереди записи.
- Конфликты: если два клиента предложили одинаковое имя нового навыка —
  первый выигрывает, второй получает валидацию «skill already exists» и его
  атомы могут быть переотправлены/маршрутизированы; `catalog_version`
  устарел → переотправить job с новым каталогом (attempts не тратим).
- Fallback: если клиентов нет/задача не взята за `fallback_after` — при
  `server.ai_fallback: true` работает серверный TCA, иначе задача ждёт.
- Оценка объёма: средний размер батча ~8–16 атомов; payload ~20–50 КБ.

**Приёмка:** атом помечается `clustered` ровно один раз; новые навыки
создаются с той же струкутурой, что серверный TCA; на тестовом наборе
результат совпадает по смыслу с серверным; повторный `complete` не дублирует
кандидатов; e2e: клиент кластеризует атомы, дашборд показывает исполнителя.

### Этап 2. Edit v2 → полный SkillEditAgent (graduate / батчи / jam)

- Расширить `edit`-job режимами: `edit` (v1, есть), `graduate` (baby→main),
  `progressive_batch` (несколько checkpoint-коммитов), `jam` (откат/сквош),
  `main_staging` (canary-кандидат).
- Клиентский воркер для сложных режимов либо повторяет цикл SEA (несколько
  раундов `LLM → tool-запрос`), либо выполняет его локально с теми же
  инструментами (файлы навыка — в payload/через API; коммиты — только через
  серверный `complete`).
- Сервер валидирует финальные файлы/сообщение, коммитит в нужную ветку,
  обновляет `.candidates.yml`, запускает canary-назначение.
- Убрать серверный `skill_edit` при `ai_on_clients` (оставить только fallback
  по флагу).

**Приёмка:** ни один сценарий редактирования не требует серверного LLM;
градуация и canary-кандидаты проходят e2e на клиенте; fallback выключен.

**Статус (0.7.22): реализовано.**
- `edit_jobs`: payload `mode=edit|graduate|jam`, `batch_size` (default 5).
  Baby: `commit_baby_checkpoint` + `remove_candidates` только батча; пустой
  buffer → graduate `baby→main`. Main: `commit_to_staging_branch` + remove
  батча. `graduate`: baby checkpoint без кандидатов (клиент возвращает файлы,
  LLM не нужен). `jam`: база = staging-файлы, ff-merge staging→main,
  `commit_update_main_branch`, `discard_staging`.
- `edit_worker`: `mode=graduate` без LLM.
- `runner`: при `llm=None` (clients-only) серверный SkillEditAgent/GenerateAgent
  не запускаются (guard).
- Тесты: progressive batches, graduate, jam, graduate-без-LLM (+ регрессия) —
  66 passed.

### Этап 3. Description optimization + trigger_probe на клиенте

- `desc_opt`-job: сервер готовит payload — текущий `SKILL.md` (frontmatter),
  сгенерированные/закэшированные cases (train/test), `skill_opt` настройки
  (`n_cases`, `runs_per_case`, `max_iters`, `probe_case_timeout`), снапшот
  каталога для decoy-списка (embedding остаётся на сервере, поэтому decoy
  подбирает сервер и кладёт список в payload).
- Клиент выполняет `optimize_description` + `trigger_probe` локально своим
  LLM-ключом, возвращает `best_description`, `chosen_reason`, метрики
  (scores/iterations) и, опционально, отчёт кейсов (для `xskill stats`).
- Сервер применяет description (fast commit) и продолжает цепочку
  graduate/canary; на время ожидания graduate-задача остаётся `pending`
  (`awaiting_desc_opt`) с таймаутом → fallback по флагу или применение по
  текущему description (как при ошибке desc_opt сейчас: не блокируем commit).
- Кэш `cases.json` можно переносить в job (или хранить на сервере в
  `payload`, т.к. он общий для всех клиентов; генерация cases — тоже LLM →
  делать на клиенте в том же desc_opt-job).

**Приёмка:** серверный `desc_opt` не вызывается при `ai_on_clients`; e2e на
`mediawiki-upload-fallback-api`-подобном навыке: клиент прогоняет кейсы,
description обновляется, коммит проходит.

**Статус (0.7.26): механизм реализован и включён (`skill_opt.enabled: true`);**
выполняется полностью на клиенте (decoy-каталог — локально из snapshot-каталога
навыков). До `max_llm_calls` LLM-вызовов на правку/graduate навыка — на qwen4
1-сессии может надолго занять edit-воркер (лучше deepseek или уменьшить
`n_cases`/`runs_per_case`/`max_iters`/`max_llm_calls`).
- `description_opt.optimize_description`: `catalog_provider` (decoy-каталог с
  сервера) и `record_eval=False` (клиент не пишет в серверный registry).
- **0.7.26:** decoy-каталог выбирается **локально на клиенте** из лёгкого `skill_catalog` (name+description всех навыков в payload edit-job): лексическая близость query ↔ name/description + детерминированное заполнение до `catalog_max_skills`; `/api/v1/team/desc-opt/catalog` остаётся опциональным endpoint-ом (совместимость), клиент его больше не вызывает.
- `edit_jobs`: payload несёт `skill_opt`-конфиг; `edit_worker` после LLM-правки
  (и в `mode=graduate` при включённом desc_opt) запускает
  `optimize_description` в temp-директории, каталоги тянет через REST,
  возвращает обновлённый `SKILL.md`; ошибка desc_opt не блокирует edit.
- `usage` stats: строка `desc_opt (trigger_probe)`.
- Тесты: catalog_provider/record_eval=False, client desc_opt on/off, API endpoint
  — 71 passed.

### Этап 4. GenerateAgent на клиентов

**Статус (0.7.25): реализовано.**
- Очередь `generate-jobs` REST: `POST /api/v1/team/generate-jobs/claim`,
  `release`, `{id}/heartbeat`, `{id}/complete`, `{id}/fail` (поверх
  файловой очереди `generate_jobs.py`, lease/heartbeat/reclaim, `max_attempts`).
- При claim клиент получает снапшот всех навыков (SKILL.md + references/scripts)
  и выполняет `GenerateAgent` локально в temp-каталоге своим LLM-ключом;
  `traj_search`/`atom_search`/`traj_cards`/`read_traj` — REST-прокси к серверу
  (`/trajectories/*`, `/atoms/*`), skill/wiki-инструменты работают локально.
- Клиент возвращает файлы закоммиченных навыков (`commit_generate_main`) + лог;
  сервер валидирует (пути/frontmatter/имя), пишет в skill_dir, делает
  `commit_generate_to_main_branch`, пиннит навыки (`pin_generated_skills`) и
  обновляет статус job (CLI `/generate/{id}/events` стримит лог/пинги).
- Клиент: `client.yaml: generate.enabled: true` (`workers`, `poll_interval`,
  `request_timeout`; llm/rate_limit наследуются из split), воркер
  `team/client/generate_worker.py`; `xskill stats` — строка GenerateAgent.
- Тесты: `tests/test_generate_jobs.py`, `tests/test_client_generate_worker.py`.

- `generate_jobs.py` остаётся менеджером очереди, но исполнение — клиентское
  задание `generate`: `instruction`, `user_id`, `job_id`, `preferred_names`,
  снапшот разрешённых read-roots (каталог навыков, разрешённые wiki/трейсы
  через существующие API), ограничения безопасности.
- Клиентский `generate_worker` запускает `GenerateAgent` локально (файлы
  результата — в ответ job'а или через API), сервер валидирует, коммитит,
  пинит навыки `pin_generated_skills`, обновляет статус job'а и отдаёт
  результат в дашборд/пользователю.
- Логи/трейс генерации: клиент присылает сжатый tail или кладёт через upload
  endpoint (как split-зеркало), чтобы дашборд «Конвейер → лог» работал.

**Приёмка:** generate-запрос пользователя выполняется клиентом; на сервере
нет LLM-вызова; результат виден в дашборде, права/слоты пина соблюдаются.

### Этап 5. Embedding остаётся на сервере: локальный embedding-сервис на прод-сервере (Ollama)

**Решение:** embeddings НЕ переносим на клиентов. Сервер по-прежнему считает
векторы атомов/навыков/запросов (atom_search, рекомендации, desc-opt decoys,
SkillHub), но **перестаёт использовать для этого внешний LiteLLM**: на
На прод-сервере поднимается локальный embedding-сервис.

#### 5.1 Ресурсы прод-сервера (разведка 2026-12-21)

- **CPU:** 8 vCPU Intel Xeon E5-2699 v4 (AVX2), GPU нет; inference только CPU.
- **RAM:** 11 GiB всего, доступно ~5.1 GiB (4.9 GiB занимает Pentaho Java; xskill ~0.3 GiB), swap 8 GiB.
- **Диск:** 18 GB свободно на `/` (модель 0.6–1.2 GB + бинарник Ollama ~1 GB — помещается).
- **Права:** passwordless `sudo` нет; пользователь не в группе `docker` (API недоступен) → ставим **user-level без root**.
- **Сеть:** ollama.com / github.com / huggingface.co / pypi.org доступны (HTTP 200).
- **systemd --user:** работает (`xskill-server.service`); порт `11434` свободен.
- **Сейчас:** `embedding.base_url=https://litellm.example.com/v1`, `model=embeddings`, `dim=768`, `max_inflight=4`, `agent_worker.pools.embed.workers=4`.

#### 5.2 Варианты и выбор

| Вариант | Плюсы | Минусы / вывод |
| --- | --- | --- |
| **Ollama (user-level binary) + `qwen3-embedding:0.6b`** (609 MB, dim 1024) | OpenAI-compatible `/v1/embeddings`, мультиязычная (вкл. русский), без root/Docker, user-systemd, простая установка | нужен отдельный демон ~0.6–1.2 GB RAM; CPU-инференс медленнее GPU — для нашей нагрузки (атомы/поиск) достаточно |
| Ollama + `bge-m3` (1.1 GB, dim 1024) | очень сильный мультиязычный embedding, проверенный | чуть тяжелее и медленнее на CPU; запасной вариант / кандидат на A/B по качеству |
| Ollama + `nomic-embed-text` (261 MB, dim 768) | самый лёгкий/быстрый, dim совпадает с текущим | слабее на русском; только если ресурсы впритык |
| fastembed/ONNX + свой мини-сервер `/v1/embeddings` | нет демона, быстрый CPU, минимум RAM | нужно писать/сопровождать сервис, качать ONNX-модель; сложнее обновлять |
| `llama.cpp` `llama-server --embedding` | лёгкий бинарник, без Ollama-демона | ручной подбор GGUF/сборка, меньше эргономики |
| HF TEI (Text Embeddings Inference) | максимальная пропускная способность | обычно Docker/root — недоступно на этом хосте |

**Итоговый выбор:** **Ollama + `embeddinggemma:300m-qat-q4_0`** (238 MB,
dim 768, 100+ языков) — быстрая на CPU и качественная на RU/EN. Сначала
пробовали `qwen3-embedding:0.6b`, но на Xeon E5-2699 v4 он оказался слишком
медленным (~5–10 с/запрос, полная переиндексация ~2 ч) и был удалён.
`bge-m3` — альтернатива по A/B при необходимости.

#### 5.3 Установка без root (прод-сервер)

1. Скачать и распаковать user-level бинарник в `~/opt/ollama`:
   ```bash
   mkdir -p ~/opt/ollama ~/bin
   curl -L https://ollama.com/download/ollama-linux-amd64.tgz | tar -xz -C ~/opt/ollama
   ln -sf ~/opt/ollama/bin/ollama ~/bin/ollama
   ~/bin/ollama --version
   ```
2. User-systemd unit `~/.config/systemd/user/ollama.service`:
   ```ini
   [Unit]
   Description=Ollama local embeddings (127.0.0.1:11434)
   After=network.target

   [Service]
   ExecStart=%h/bin/ollama serve
   Environment=OLLAMA_HOST=127.0.0.1:11434
   Environment=OLLAMA_MODELS=%h/.ollama/models
   Environment=OLLAMA_MAX_LOADED_MODELS=1
   Environment=OLLAMA_NUM_PARALLEL=1
   Environment=OLLAMA_KEEP_ALIVE=10m
   Restart=always
   RestartSec=5
   MemoryMax=2G

   [Install]
   WantedBy=default.target
   ```
   ```bash
   systemctl --user daemon-reload
   systemctl --user enable --now ollama.service
   ```
3. Загрузить модель:
   ```bash
   ~/bin/ollama pull embeddinggemma:300m-qat-q4_0   # ~238 MB, dim 768
   # ~/bin/ollama pull bge-m3                       # ~1.1 GB, опционально для A/B
   ```
4. Smoke-тест (dim и время ответа):
   ```bash
   curl -s http://127.0.0.1:11434/v1/embeddings \
     -H 'Content-Type: application/json' \
     -d '{"model":"embeddinggemma:300m-qat-q4_0","input":["деплой навыка на сервер"]}' \
     | python3 -c 'import json,sys; d=json.load(sys.stdin); print(len(d["data"][0]["embedding"]))'
   ```
   Ожидается 768 измерений; замерить latency на 100 коротких текстах (цель:
   приемлемо для фоновых embed-задач и query-поиска).
5. Ограничения ресурсов: `MemoryMax=2G`, `OLLAMA_NUM_PARALLEL=1`,
   `OLLAMA_MAX_LOADED_MODELS=1`; проверить, что Pentaho Java (4.9 GiB) не
   вызывает OOM; при необходимости — `Nice=5` / `CPUWeight=50` для user-юнита.

#### 5.3.1 Статус выполнения на прод-сервере (2026-12-21)

- **Установлено (без sudo, user-level):** Ollama `v0.40.25` в
  `~/opt/ollama` (~2.6 GB), симлинк `~/bin/ollama`; юнит
  `~/.config/systemd/user/ollama.service` (`enabled`, `active`), слушает
  `127.0.0.1:11434`; лимиты `MemoryMax=2G`, `OLLAMA_MAX_LOADED_MODELS=1`,
  `OLLAMA_NUM_PARALLEL=1`.
- **Модель (итог):** `embeddinggemma:300m-qat-q4_0` (238 MB, dim **768**,
  100+ языков). Изначально пробовали `qwen3-embedding:0.6b` (639 MB, dim 1024),
  но на CPU Xeon E5-2699 v4 он оказался слишком медленным: короткий запрос
  ~5 с, длинный текст ~10 с, полная переиндексация ~2 ч. `embeddinggemma q4`
  показала: короткий запрос **0.13 с**, длинный (945 симв.) 2.1 с, батч 6
  текстов 0.77 с (129 мс/текст).
- **Качество (косинус):** RU похожие 0.853 vs несвязанные 0.213; EN 0.874
  vs 0.247; RU↔EN один смысл 0.843 — для русско-английских текстов хорошо.
  `qwen3-embedding` удалена из Ollama.
- **Конфиг сервера:** `embedding.base_url=http://127.0.0.1:11434/v1`,
  `model=embeddinggemma:300m-qat-q4_0`, `dim=768`, `api_key=ollama`,
  `rate_limit.max_inflight=2`, `pools.embed.workers=2`.
- **LLM-модели/ключи убраны из server `config.yaml`:** секции `llm` и
  `llm_agents` удалены (LLM-стадии — на клиентах); `skill_opt.enabled=false`
  (desc_opt этап 3 — на клиентов); `load_config`/serve допускают отсутствие
  `llm` для team server (`llm=off (clients-only)`). Бэкап конфига:
  `~/xskill-backups/config.yaml.pre-clients-only.bak`.
- **Автозапуск после перезагрузки проверен:**
  `loginctl show-user <user> -p Linger` → `Linger=yes`;
  `xskill-server.service` — `enabled`/`active` (user-unit с linger);
  `ollama.service` — `enabled`/`active`; `nginx` — `enabled`/`active`;
  `systemd-analyze --user verify` — без ошибок; рестарт обоих сервисов
  пройден (xskill: `server ready`, `watcher started`; ollama: `/api/version`
  отвечает).
- **Sudo:** не потребовался (user-level + linger уже включён). При желании
  можно перенести в системный `/etc/systemd/system/ollama.service` от
  отдельного пользователя — необязательно.

#### 5.4 Конфиг сервера (`~/.xskill/config.yaml`)

```yaml
embedding:
  base_url: http://127.0.0.1:11434/v1
  model: embeddinggemma:300m-qat-q4_0   # или bge-m3 после A/B
  api_key: ollama               # любой непустой (OpenAI-совместимый клиент)
  dim: 768                      # обязательно явно (или 0 для auto-probe)
  api: openai
  rate_limit:
    max_inflight: 2             # CPU: не более 2 параллельных запросов

agent_worker:
  pools:
    embed:
      workers: 2                # было 4 — снизить под CPU/RAM
```

`llm.*` и `embedding.*` независимы: LLM-стадии сервера (`llm.base_url`)
остаются на внешнем LiteLLM до этапа 6, а embedding — локальный.

#### 5.5 Миграция векторных индексов и переключение

Смена embedding-модели (`embeddings` → `embeddinggemma:300m-qat-q4_0`, dim
остался 768, но векторы разных моделей несовместимы — проверка по имени
модели) требует **полного пересчёта**:

- атомный векторный индекс (`AtomVectorProjection` / `vector_db` в atom-сторах) —
  `rebuild()` сам делает полную пересборку при смене `model`
  (`meta.model != embed_client.model`) или `force_full=True`; watcher запускает
  reconcile в embed-пуле;
- векторы навыков (`.skill_index.pkl["embeddings"]`, skill_feature) — пересобрать
  через `POST /api/v1/reindex?scope=full` (или `rebuild_skill_index(...)`),
  затем инвалидировать кэш recommend-engine; без этого старые векторы
  модели `embeddings` несовместимы с новой моделью;
- кэши рекомендаций/тегов (`recommend_dirty`, `catalog_vector_dirty`,
  `TAG_EMBED_CACHE_NAME`, профили) — профильные vector-cache уже ключуются по
  `model` и пересчитаются; помечить dirty при необходимости;
- SkillHub embed-cache (сейчас disabled) — неактуален.

Порядок безопасного переключения:
1. Бэкап `~/.xskill/registry.db`, `~/.xskill/skill/` и конфига (`~/.xskill/config.yaml.bak`).
2. Установить Ollama, поднять сервис, проверить `/v1/embeddings` и latency.
3. Переключить `embedding.*` на `127.0.0.1:11434/v1`, рестарт `xskill-server.service`.
4. Запустить пересчёт векторов (rebuild/индексация) и дождаться завершения;
   проверить `has_embedding` (trajectories), `atom_search`, рекомендации.
5. Если качество/стабильность не устроили — откат: вернуть `embedding.*` из
   `config.yaml.bak` (LiteLLM), рестарт, при необходимости восстановить БД из бэкапа.

#### 5.6 Приёмка

- `curl http://127.0.0.1:11434/v1/embeddings` возвращает 768-мерный вектор;
- в логе сервера: `Embedding: EmbedClient(base_url=http://127.0.0.1:11434/v1, model=embeddinggemma:300m-qat-q4_0, dim=768)`;
- `atom_search` / поиск по навыкам / рекомендации работают; новые атомы получают
  векторы локально; в `xskill stats` расход на внешние эмбеддинги = 0;
- RAM сервера стабилен (Ollama RSS ~0.6–1.2 GB, нет OOM), latency приемлема;
- при включённом `ai_on_clients` сервер не делает внешних ИИ-вызовов (LLM — на
  клиентах, embeddings — локально).

### Этап 6. Выключение серверных ИИ-стадий и режим clients-only

- Конфиг сервера:
  ```yaml
  ai_on_clients: true          # главный переключатель
  ai_fallback: false           # аварийный серверный LLM (по умолчанию выкл)
  split:
    server_fallback: false
  ```
- `watcher_factory`/`engine_factory` при `ai_on_clients` не создают
  серверные LLM-клиенты (только при `ai_fallback`), LLM-пулы
  split/cluster/edit/generate на сервере не запускаются; watcher только
  создаёт AI-задачи и обрабатывает результаты. `embed`-пул остаётся, но
  его `EmbedClient` указывает только на локальный Ollama (127.0.0.1).
- В дашборде: статус «AI: clients-only», список клиентов и их воркеров,
  предупреждение, если онлайн-клиентов с AI-воркерами нет.
- Обновить документацию: wiki (раздел для разработчиков и пользователей),
  `FORK-CHANGELOG.md`, README, заметки по деплою.

**Приёмка:** на сервере нет ни одного **внешнего** ИИ-вызова за прогон
полного цикла (траектория → атомы → cluster → edit → desc_opt → canary →
локальная индексация); LLM выключен/только аварийный, embeddings — локальный
Ollama; приложение работает при 0 клиентов без ошибок (LLM-задачи ждут в
очереди).

**Статус (0.7.24): реализовано.**
- В server `config.yaml`: `ai_on_clients: true`, `ai_fallback: false`, секции
  `llm`/`llm_agents` удалены, `skill_opt.enabled: false` (включается
  осознанно), `embedding` → локальный Ollama `embeddinggemma:300m-qat-q4_0`
  (dim 768), `edit_jobs`/`cluster_jobs` включены, `agent_worker.pools.embed`
  workers 2.
- Код: `config.server_llm_enabled()`; `watcher_factory` и `api/app` не создают
  LLM-клиент при `ai_on_clients=true, ai_fallback=false` (`llm=off (clients-only)`
  в логе); runner-гарды не запускают серверные split/cluster/edit/generate
  без LLM; embeddings остаются локальными на сервере.
- Автозапуск после перезагрузки проверен: `Linger=yes`,
  `xskill-server.service` и `ollama.service` (systemd --user) `enabled+active`,
  `nginx` `enabled+active`, `systemd-analyze --user verify` без ошибок.
- Документация: README.md/README.en.md (раздел «Форк: client-side all-AI»),
  `FORK-CHANGELOG.md`, wiki Confluence (страница «Библиотека скилов»).

## 5. Изменения конфигов (сводно)

Сервер (`~/.xskill/config.yaml`):

```yaml
ai_on_clients: true
ai_fallback: false
split:
  server_fallback: false
edit_jobs:
  enabled: true
  owner_ttl_seconds: 900
  lease_ttl_seconds: 1800
  fallback_after_seconds: 1800
  max_attempts: 3
cluster_jobs:
  enabled: true
  batch_size: 8
  lease_ttl_seconds: 900
  fallback_after_seconds: 900
  max_attempts: 3
desc_opt_jobs: { enabled: true, lease_ttl_seconds: 1800, max_attempts: 2 }
generate_jobs: { enabled: true, lease_ttl_seconds: 1800, max_attempts: 2 }

# Embeddings остаются на сервере, но локально (Ollama, этап 5):
embedding:
  base_url: http://127.0.0.1:11434/v1
  model: embeddinggemma:300m-qat-q4_0
  api_key: ollama
  dim: 768
  api: openai
  rate_limit: { max_inflight: 2 }
agent_worker:
  pools:
    embed: { workers: 2 }
```

Клиент (`~/.xskill/client.yaml`): см. §3.2 (общий `ai.llm`/`ai.rate_limit` и
`ai.workers` по типам; существующие `split`/`edit` секции — обратная
совместимость).

## 6. Модель данных (эскиз)

```sql
-- вариант A: единая таблица
CREATE TABLE ai_jobs (
  job_id TEXT PRIMARY KEY,
  type TEXT NOT NULL,              -- cluster|edit|desc_opt|generate
  subject_key TEXT NOT NULL,       -- skill_name | atom_id | user_id | query_hash
  state TEXT NOT NULL,             -- pending|leased|completed|failed|expired|stale
  base_version TEXT,               -- catalog_version | git sha | ...
  payload_json TEXT NOT NULL,
  result_json TEXT,
  preferred_client_id TEXT,
  owner_candidates_json TEXT NOT NULL DEFAULT '',
  owner_index INTEGER NOT NULL DEFAULT 0,
  owner_expires_at REAL,
  lease_client_id TEXT,
  lease_until REAL,
  attempts INTEGER NOT NULL DEFAULT 0,
  error TEXT,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE INDEX ix_ai_jobs_claim ON ai_jobs(type, state, created_at);
```

Вариант B — сохранять отдельные файлы БД (`edit_jobs.db`, `cluster_jobs.db`,
…) по образцу уже работающего edit-jobs; выбор — по результатам этапа 0.

## 7. Тестирование и приёмка

- **Unit/API**: для каждого типа job — claim/complete/fail/heartbeat/release,
  owner-chain (last_editor → вкладчики → пул), идемпотентность, истёкшие
  аренды, невалидные/злонамеренные результаты (пути, размеры, ws вне 1..10,
  несуществующий навык, дубли atom_id), конфликт версий каталога.
- **E2E** (реальный клиент + сервер): траектория → split → cluster (новый и
  существующий навык) → edit → desc_opt → canary → индексация; повторный
  прогон без дублей; рестарт клиента посреди задачи (lease/release).
- **Отказоустойчивость**: 0 клиентов — задачи ждут, сервер healthy; клиент
  упал — аренда возвращается; сервер перезапустился — состояние сохраняется.
- **Нагрузка**: 2+ клиента, батч 20+ навыков; проверить отсутствие
  SQLite lock-контеншена, размеры payload, таймауты.
- **Безопасность**: клиент не может коммитить/менять состояние напрямую;
  валидация путей (никаких `..`/абсолютных), лимиты размера, frontmatter;
  доступ клиента только к разрешённым данным.
- **«Сервер без внешнего ИИ»**: при `ai_on_clients` на сервере нет LLMClient
  генерации; EmbedClient указывает только на `127.0.0.1:11434` (юнит-тест на
  конфиг/фабрику + grep логов e2e).
- **Локальный embedding (этап 5)**: smoke `curl /v1/embeddings` (dim 768),
  latency на 100 текстах, пересчёт индексов после смены модели, откат на
  LiteLLM по бэкапу конфига, проверка отсутствия OOM под Pentaho.

## 8. Риски и митигации

| Риск | Митигация |
| --- | --- |
| Нет онлайн-клиентов → ИИ-стадии встают | очередь ждёт; явный статус в дашборде; опциональный `ai_fallback: true` |
| Недоверенный результат клиента | строгая JSON-схема + валидация на сервере; транзакционное применение; лимиты размеров; никогда не коммитить сырые файлы без проверки |
| Гонки/дубли (2 клиента, новый навык) | уникальные индексы/проверка `catalog_version`; атомарный claim; идемпотентность по subject/version |
| Рассинхрон каталога (cluster по старому каталогу) | `catalog_version` в job; устаревший результат → переотправка |
| Лимит сессий провайдера (qwen4 — 2 сессии) | по умолчанию `deepseek/deepseek-flash` (`max_inflight: 4`); для qwen4 — `max_inflight: 1`/workers 1; общий лимитер процесса |
| Непреднамеренный расход токенов ночью/вне работы | `active_window` в client.yaml: вне окна (с поддержкой ночного перехода и дней недели) split/edit/cluster/generate/desc_opt не берут задачи и не вызывают LLM; `enabled: false` → 24/7 |
| Долгий desc_opt (trigger_probe 60с/кейс) | отдельный job с lease/heartbeat; graduate ждёт с таймаутом → применяем текущий description, как сейчас |
| Локальный Ollama не влезет в RAM (11 GiB, из них 4.9 — Pentaho) | MemoryMax=2G, `OLLAMA_NUM_PARALLEL=1`, `OLLAMA_MAX_LOADED_MODELS=1`, embed workers 2, замер RSS/OOM; при нехватке — nomic-embed-text (261 MB) или fastembed/ONNX |
| Смена embedding-модели ломает старые векторы (`embeddings` → `embeddinggemma`) | полный пересчёт индексов (атомы/навыки/кэши) по плану §5.5, бэкап БД/конфига и откат на LiteLLM |
| CPU-конкуренция с Pentaho/сервисами (8 vCPU) | `max_inflight: 2`, `embed.workers: 2`, Nice/CPUWeight для user-юнита, замер latency |
| Качество русскоязычных эмбеддингов новой модели | A/B на 10–20 реальных запросах/атомах против текущих `embeddings`; запасной `bge-m3` |
| Большие payload (атомы/траектории) | те же лимиты, что в edit-jobs (`max_atom_chars`), ссылки на API для чтения больших данных |
| Утечка данных | клиент получает только необходимый минимум; существующие read-roots/политики приватности |

## 9. Порядок и оценка

1. **Этап 0** — обобщение очереди/воркеров — ~1–2 рабочих дня.
2. **Этап 1** — cluster-jobs — ~2–3 дня (главный выигрыш: убирает основной
   остаток серверного LLM).
3. **Этап 2** — edit v2 (graduate/батчи/jam) — ~2–3 дня.
4. **Этап 3** — desc_opt/trigger_probe — ~1–2 дня.
5. **Этап 4** — generate — ~1–2 дня.
6. **Этап 5** — локальный embedding на прод-сервере (Ollama +
   `embeddinggemma:300m-qat-q4_0`, пересчёт индексов, откат) — сделано 0.7.24.
7. **Этап 6** — `ai_on_clients`/clients-only, документация, e2e — сделано 0.7.24.
8. **Этап 4** — GenerateAgent на клиентов — сделано 0.7.25.

Каждый этап — отдельный коммит(ы) в `feat/client-side-split` с записью в
`FORK-CHANGELOG.md`, тестами и выкладкой с подъёмом версии. Переходный период:
старые серверные стадии остаются доступны за флагами до завершения этапа 6.
