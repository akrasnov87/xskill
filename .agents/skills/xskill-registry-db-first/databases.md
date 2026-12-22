# Инвентарь баз и структура таблиц

Пути по умолчанию под `XSKILL_HOME` (обычно `~/.xskill`). `client_state.db` хранится
в подкаталогах по подключённому серверу. Схемы ниже — действующие колонки после
выполненных runtime-миграций, а не копия первых CREATE.

| База | Сторона | Что делает |
| --- | --- | --- |
| `registry.db` | server / standalone | главная база конвейера и дашборда |
| `team_clients.db` | server | регистрация клиентов и состояние входа в дашборд |
| `team_profile.db` | server | профили рекомендаций и записи рекомендаций |
| `client_activity.db` | server | последний снимок занятости воркеров клиента (хартбит, ≥ 0.7.33) |
| `edit_jobs.db` | server | очередь задач SkillEdit (lease, попытки, результаты) |
| `cluster_jobs.db` | server | очередь кластерных задач (маршрутизация атомов по скиллам) |
| `client_state.db` | client | прогресс загрузки локальных траекторий |
| `installations.sqlite` | client | журнал установок скиллов на этой машине |

Бизнес-запросы на чтение выбирают базу из таблицы выше. Не заводите параллельную
новую базу для того же класса информации.

Собственные базы внешних экосистем или пользовательские каталоги — источники
ингеста или цели установки, а не объекты повторного полного сканирования в
горячих путях бизнеса. После ингеста бизнес всё равно читает свои базы из
таблицы выше.

Клиенты не читают и не пишут серверные баз задач напрямую: обмен идёт через REST-
эндпоинты (`/api/v1/team/edit-jobs/*`, `/api/v1/team/cluster-jobs/*`), а снимок
занятости воркеров клиент отправляет на `/api/v1/team/client-activity`.

## registry.db

Состояние конвейера, запросы дашборда и большинство проекционных таблиц здесь.

### watch_dirs

Наблюдаемые каталоги-источники траекторий.

```sql
CREATE TABLE watch_dirs (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    path       TEXT UNIQUE NOT NULL,
    label      TEXT DEFAULT '',
    auto_index INTEGER DEFAULT 1,
    ecosystem  TEXT DEFAULT 'manual',
    source_scope_id TEXT UNIQUE,
    created_at TEXT DEFAULT (datetime('now'))
);
```

`source_scope_id` — идентификатор области источника: изоляция наборов при
нескольких инстансах / независимых home.

### trajectories

Каждый найденный файл траектории и его состояние обработки.

```sql
CREATE TABLE trajectories (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    watch_dir_id  INTEGER NOT NULL REFERENCES watch_dirs(id) ON DELETE CASCADE,
    filename      TEXT NOT NULL,
    has_meta      INTEGER DEFAULT 0,
    has_embedding INTEGER DEFAULT 0,
    status        TEXT DEFAULT 'discovered',
    process_action TEXT,
    interest_fingerprint TEXT,
    skill_generated TEXT,
    skill_used    TEXT,
    canary_side   TEXT,
    source_model  TEXT,
    source_harness TEXT,
    user_key      TEXT DEFAULT '',
    ux_score      REAL,
    error_msg     TEXT,
    retry_count   INTEGER DEFAULT 0,
    process_log   TEXT,
    tasks_extracted INTEGER DEFAULT 0,
    last_offset   INTEGER DEFAULT 0,
    last_atom_id  TEXT,
    file_mtime    REAL DEFAULT 0,
    discovered_at TEXT DEFAULT (datetime('now')),
    indexed_at    TEXT,
    updated_at    TEXT DEFAULT (datetime('now')),
    UNIQUE(watch_dir_id, filename)
);
```

### llm_usage

Учёт использования и стоимости LLM-вызовов конвейера.

```sql
CREATE TABLE llm_usage (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    ts           TEXT DEFAULT (datetime('now')),
    step         TEXT,
    model        TEXT,
    prompt       INTEGER DEFAULT 0,
    completion   INTEGER DEFAULT 0,
    total        INTEGER DEFAULT 0,
    cost_usd     REAL DEFAULT 0,
    price_source TEXT,
    usage_event_id TEXT UNIQUE,
    usage_plane TEXT DEFAULT 'xskill_processing',
    measurement_quality TEXT,
    allocation_mode TEXT DEFAULT 'unattributed',
    estimation_method TEXT,
    unavailable_reason TEXT,
    tenant_id TEXT,
    task_scope_id TEXT,
    source_scope_id TEXT,
    traj_id TEXT,
    atom_id TEXT,
    generation_id TEXT,
    legacy INTEGER NOT NULL DEFAULT 0
);
```

Колонки плоскости учёта (`usage_event_id`, `usage_plane`, `measurement_quality`,
`allocation_mode`, `estimation_method`, `unavailable_reason`) и привязки к
логическим задачам (`tenant_id`, `task_scope_id`, `source_scope_id`, `traj_id`,
`atom_id`, `generation_id`, `legacy`) добавлены атрибуцией расхода по задачам;
старые записи помечены `legacy`.

### recommendation_log

Записи показа пользователю рекомендационных или ранжирующих слотов, для расчёта
частот на дашборде. Дедупликация по паре клиент+скилл+сторона+sha.

```sql
CREATE TABLE recommendation_log (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    ts        TEXT DEFAULT (datetime('now')),
    client_id TEXT,
    skill     TEXT,
    side      TEXT,
    bucket    TEXT,
    sha       TEXT DEFAULT ''
);
```

### atom_adoption

Запись о формальном принятии атома в скилл.

```sql
CREATE TABLE atom_adoption (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          TEXT DEFAULT (datetime('now')),
    atom_id     TEXT,
    skill       TEXT,
    weightscore INTEGER,
    was_new     INTEGER
);
```

### atom_candidate_pending

Проекция атомов, которые ещё в буфере кандидатов и не приняты. Файлы кандидатов
на диске — правда; бизнес читает эту таблицу.

```sql
CREATE TABLE atom_candidate_pending (
    atom_id     TEXT PRIMARY KEY,
    skill       TEXT NOT NULL,
    weightscore INTEGER NOT NULL DEFAULT 0,
    updated_at  TEXT DEFAULT (datetime('now'))
);
```

### atom_candidate_pending_meta

Готова ли pending-проекция и mtime файлов кандидатов по скиллам — для объединённого
сканирования, чтобы пропускать неизменённые файлы.

```sql
CREATE TABLE atom_candidate_pending_meta (
    root_key      TEXT PRIMARY KEY,
    backfilled_at TEXT NOT NULL
);
```

### canary_decision

Результаты вердиктов canary (promotion, rejection, discard по таймауту и т.п.).

```sql
CREATE TABLE canary_decision (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    ts              TEXT DEFAULT (datetime('now')),
    skill           TEXT,
    action          TEXT,
    main_avg        REAL,
    staging_avg     REAL,
    main_samples    INTEGER,
    staging_samples INTEGER,
    age_days        REAL,
    main_sha        TEXT DEFAULT '',
    staging_sha     TEXT DEFAULT ''
);
```

### skill_prefs

Пин/блок-предпочтения пользователя или глобальные. `user_key='*global*'` —
глобальные.

```sql
CREATE TABLE skill_prefs (
    user_key   TEXT NOT NULL,
    skill_name TEXT NOT NULL,
    pref       TEXT NOT NULL CHECK(pref IN ('pinned','blocked')),
    set_by     TEXT DEFAULT '',
    -- при пине можно закрепить сторону (main|staging); пустая строка = через
    -- pick_side / resolve_side
    side       TEXT NOT NULL DEFAULT '',
    ts         TEXT DEFAULT (datetime('now')),
    PRIMARY KEY (user_key, skill_name)
);
```

### skill_lifecycle

Жизненный цикл скилла. Сейчас встречается chiefly отключение (retired). Нет строки — скилл в строю.

```sql
CREATE TABLE skill_lifecycle (
    skill_name TEXT PRIMARY KEY,
    state      TEXT NOT NULL CHECK(state IN ('retired')),
    set_by     TEXT DEFAULT '',
    ts         TEXT DEFAULT (datetime('now'))
);
```

### skills_catalog

Проекция списка скиллов для пагинации и фильтров дашборда. Каталоги скиллов на
диске — правда.

```sql
CREATE TABLE skills_catalog (
    catalog_key       TEXT PRIMARY KEY,
    root_key          TEXT NOT NULL DEFAULT '',
    name              TEXT NOT NULL,
    repo_name         TEXT NOT NULL DEFAULT '',
    source            TEXT NOT NULL CHECK(source IN ('native','skillhub')),
    state             TEXT NOT NULL,
    description       TEXT NOT NULL DEFAULT '',
    version           INTEGER NOT NULL DEFAULT 0,
    candidates_count  INTEGER NOT NULL DEFAULT 0,
    main_sha          TEXT NOT NULL DEFAULT '',
    staging_sha       TEXT NOT NULL DEFAULT '',
    distributable     INTEGER NOT NULL DEFAULT 0,
    search_id         TEXT NOT NULL DEFAULT '',
    hub               TEXT NOT NULL DEFAULT '',
    skill_id          TEXT NOT NULL DEFAULT '',
    use_count         INTEGER NOT NULL DEFAULT 0,
    content_sha       TEXT NOT NULL DEFAULT '',
    updated_at        TEXT DEFAULT (datetime('now'))
);
```

### skills_catalog_meta

Загружалась ли проекция каталога в базу для данного корня скиллов.

```sql
CREATE TABLE skills_catalog_meta (
    root_key      TEXT PRIMARY KEY,
    backfilled_at TEXT NOT NULL,
    skillhub_key  TEXT NOT NULL DEFAULT '',
    generation    INTEGER NOT NULL DEFAULT 0
);
```

### events / event_targets / event_reads

Уведомления и мировые сообщения. Тело события в `events`, получатели в
`event_targets`, курсор прочитанного на пользователя в `event_reads`.

```sql
CREATE TABLE events (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    ts      TEXT DEFAULT (datetime('now')),
    kind    TEXT NOT NULL CHECK(kind IN ('feedback','push_edit','canary','pin')),
    actor   TEXT DEFAULT '',
    skill   TEXT DEFAULT '',
    traj_id TEXT DEFAULT '',
    payload TEXT DEFAULT '{}'
);

CREATE TABLE event_targets (
    event_id INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    user_key TEXT NOT NULL,
    PRIMARY KEY (event_id, user_key)
);

CREATE TABLE event_reads (
    user_key     TEXT PRIMARY KEY,
    last_read_id INTEGER NOT NULL DEFAULT 0
);
```

### skill_trigger_eval

Результаты офлайн-оценки срабатываний триггеров — для дашборда: точность
срабатывания описаний скиллов.

```sql
CREATE TABLE skill_trigger_eval (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    ts           TEXT DEFAULT (datetime('now')),
    skill        TEXT,
    version_sha  TEXT,
    exp_id       TEXT,
    train_score  REAL,
    test_score   REAL,
    n_cases      INTEGER,
    catalog_size INTEGER
);
```

### scatter_cache

Материализованный кэш скаттер-графика профилей; эндпоинт в основном читает из
базы.

```sql
CREATE TABLE scatter_cache (
    user_key    TEXT NOT NULL,
    method      TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    payload     TEXT NOT NULL,
    computed_at TEXT DEFAULT (datetime('now')),
    PRIMARY KEY (user_key, method)
);
```

### ux_scores / ux_scores_meta

Проекция UX-оценок. Файлы UX-оценок по скиллам на диске — правда, плановое
объединённое сканированиезагружает их в базу. meta хранит прогресс синхронизации и
mtime файлов.

```sql
CREATE TABLE ux_scores (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    skill_name  TEXT NOT NULL,
    side        TEXT NOT NULL,
    commit_sha  TEXT NOT NULL DEFAULT '',
    score       REAL NOT NULL,
    scored_at   TEXT NOT NULL,
    atom_id     TEXT NOT NULL DEFAULT '',
    traj_id     TEXT NOT NULL DEFAULT '',
    reasons     TEXT NOT NULL DEFAULT '',
    user_model  TEXT NOT NULL DEFAULT ''
);

CREATE TABLE ux_scores_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
```

### Прочие таблицы registry.db

Перечисленное выше покрывает основные бизнес-чтения; в базе также есть служебные
таблицы — не стройте под них новые чтения, не заглянув сюда:

- логический граф задач: `logical_tasks`, `task_attempts`,
  `task_attempt_relations`, `task_atom_memberships`, `task_relations`,
  `task_evidence_ranges`, `task_usage_allocations`, `task_graph_generations`,
  `task_graph_source_state`, `task_graph_dirty_scopes`,
  `task_graph_dirty_sources`;
- управление дистилляцией: `distillation_runs`, `distillation_atoms`,
  `distillation_control`;
- грязные-флаги и маркеры синхронизаций: `skill_edit_dirty`, `profile_dirty`,
  `profile_refresh_meta`, `recommend_dirty`, `catalog_vector_dirty`,
  `catalog_vector_sync_meta`;
- слоты и настройки клиентов: `client_recommend_slots` (предрасчёт слотов
  рекомендаций на пользователя), `user_client_settings` (take_n на пользователя);
- учёт исполнения: `execution_usage_events`;
- происхождение скиллов: `skill_origin`.

## team_clients.db

### clients

Клиенты, подключившиеся к команде. Включает last-seen, имя пользователя, учётные
данные входа в дашборд,пауза ингеста и т.п.

```sql
CREATE TABLE clients (
    client_id      TEXT PRIMARY KEY,
    label          TEXT DEFAULT '',
    hostname       TEXT DEFAULT '',
    user_name      TEXT DEFAULT '',
    client_version TEXT DEFAULT '',
    dashboard_token TEXT DEFAULT '',
    ingest_paused  INTEGER NOT NULL DEFAULT 0,
    ingest_paused_at TEXT,
    ingest_paused_by TEXT DEFAULT '',
    ingest_pause_reason TEXT DEFAULT '',
    joined_at      TEXT NOT NULL,
    last_seen      TEXT NOT NULL
);
```

## team_profile.db

Профили и записи рекомендаций делят один файл.

### client_interest

Профиль интересов каждого пользователя. Тензор и координаты скаттера хранятся
бинарями, метаданные — текстом.

```sql
CREATE TABLE client_interest (
    user_id         TEXT PRIMARY KEY,
    feature_tensor  BLOB,
    mean_tensor     BLOB,
    used_skills     TEXT DEFAULT '[]',
    points          BLOB,
    point_meta      TEXT DEFAULT '[]',
    embed_model     TEXT DEFAULT '',
    source_revision TEXT DEFAULT '',
    updated_at      TEXT NOT NULL
);
```

### recommendations

Какие ветки и версии скиллов сейчас рекомендованы данному пользователю.

```sql
CREATE TABLE recommendations (
    user_id     TEXT NOT NULL,
    skill_name  TEXT NOT NULL,
    side        TEXT NOT NULL,
    sha         TEXT NOT NULL,
    ts          TEXT NOT NULL,
    PRIMARY KEY (user_id, skill_name, side)
);
```

## client_activity.db

Последний снимок занятости воркеров на клиента. Демон клиента репортит примерно
раз в 10 секунд (счётчики за сутки и id задач, без контента сессий); дашборд
«Конвейер» читает снимки отсюда; нет данных 90 секунд — клиент считается
offline. Payload с сервера sanitize-ится как недоверенный.

### client_activity

```sql
CREATE TABLE client_activity (
    client_id   TEXT PRIMARY KEY,
    payload_json TEXT NOT NULL,
    updated_at  REAL NOT NULL
);
```

## edit_jobs.db

Серверная очередь задач SkillEdit: клиенты забирают задачи по lease
(`/api/v1/team/edit-jobs/*`).

### edit_jobs

```sql
CREATE TABLE edit_jobs (
    job_id TEXT PRIMARY KEY,
    skill_name TEXT NOT NULL,
    branch TEXT NOT NULL,
    base_sha TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL DEFAULT 'pending',
    preferred_client_id TEXT,
    owner_expires_at REAL,
    lease_client_id TEXT,
    lease_until REAL,
    attempts INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    result_sha TEXT,
    error TEXT,
    payload_json TEXT NOT NULL,
    owner_candidates_json TEXT NOT NULL DEFAULT '',
    owner_index INTEGER NOT NULL DEFAULT 0
);
```

`preferred_client_id` + `owner_expires_at` — окно приоритетного владельца
(ownership-first); `owner_candidates_json`/`owner_index` — цепочка владельцев по
убыванию приоритета; `lease_*`/`attempts` — аренда и попытки исполнения.

## cluster_jobs.db

Серверная очередь кластерных задач (маршрутизация атомов по скиллам, создание
новых baby-скиллов); клиенты забирают задачи по lease
(`/api/v1/team/cluster-jobs/*`).

### cluster_jobs

```sql
CREATE TABLE cluster_jobs (
    job_id TEXT PRIMARY KEY,
    state TEXT NOT NULL DEFAULT 'pending',
    lease_client_id TEXT,
    lease_until REAL,
    attempts INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    result_json TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    payload_json TEXT NOT NULL
);
```

## client_state.db

Клиентская локальная база; путь — в подкаталоге подключённого сервера.

### trajectory_upload_state

Загружена ли каждая локальная траектория, хэши содержимого, ожидание дебаунса
и т.п.

```sql
CREATE TABLE trajectory_upload_state (
    trajectory_id TEXT PRIMARY KEY,
    file_path TEXT NOT NULL,
    harness_name TEXT DEFAULT '',
    model_name TEXT DEFAULT '',
    file_size_bytes INTEGER,
    file_modified_time_nanoseconds INTEGER,
    file_changed_time_nanoseconds INTEGER,
    original_content_hash TEXT,
    cleaned_content_hash TEXT,
    uploaded_cleaned_content_hash TEXT,
    uploaded_at_seconds REAL,
    waiting_content_hash TEXT,
    waiting_started_at_seconds REAL,
    first_seen_at_seconds REAL NOT NULL,
    last_seen_at_seconds REAL NOT NULL,
    updated_at_seconds REAL NOT NULL
);
```

### client_state_metadata

Ключ-значение прочего, например, завершена ли миграция старого JSON-состояния.

```sql
CREATE TABLE client_state_metadata (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
```

## installations.sqlite

Журнал установок клиента, обычно в том же каталоге, где логика установок.

### installations

Текущая (или tombstone) запись установки на данной цели установки.

```sql
CREATE TABLE installations (
    dest_key TEXT PRIMARY KEY,
    skill_name TEXT NOT NULL,
    mode TEXT NOT NULL,
    source TEXT NOT NULL,
    source_sha TEXT NOT NULL DEFAULT '',
    installation_id TEXT NOT NULL,
    content_identity TEXT NOT NULL,
    baseline_identity TEXT,
    file_fingerprints_json TEXT,
    generation INTEGER NOT NULL DEFAULT 1,
    installed_at REAL NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('active', 'tombstone'))
);
```

### removal_jobs

Асинхронные задачи удаления и их машины состояний.

```sql
CREATE TABLE removal_jobs (
    job_id TEXT PRIMARY KEY,
    dest_key TEXT NOT NULL,
    expected_generation INTEGER NOT NULL,
    expected_installation_id TEXT NOT NULL,
    expected_content_identity TEXT NOT NULL,
    expected_target_identity_json TEXT,
    state TEXT NOT NULL CHECK(state IN (
        'pending', 'deleting', 'done', 'superseded', 'aborted'
    )),
    mode TEXT NOT NULL,
    updated_at REAL NOT NULL,
    last_error TEXT
);
```
