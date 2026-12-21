# Дизайн: client-side edit-jobs (перенос SkillEditAgent на клиентов, ownership-first)

> Статус: предложение к обсуждению · Ветка: `feat/client-side-split` · Дата: 2026-12-21
> Предыдущий документ: `docs/dev-plan/client-side-split-design.md` (split/cluster уже на клиентах)

## 1. Проблема

После переноса split и cluster на клиентов последним крупным серверным LLM-этапом
остался **SkillEditAgent (`skill_edit`)** — написание/обновление `SKILL.md`.
Замер на волне промоушена (21.12, 20 мин): на qwen4 — 118 вызовов, 4.78M токенов,
**$4.84**; та же по объёму работа на deepseek-flash — $0.158. Этап также тормозит
сервер (qwen4 reasoning).

## 2. Цель и не-цели

**Цель:** LLM-прогон SkillEditAgent выполняют клиентские машины (их LLM-ключи и
модели — свой `client.yaml`). Сервер оставляет «дешёвую» и критическую часть:

- гейтинг: `weightscore ≥ 10`, нет staging, `side=main` UX-score, jam-гейты,
  ветка baby/main;
- git-репозиторий скилла (ветки baby/main/staging), canary A/B, write-policy;
- потребление `.candidates.yml`, graduation baby→main, desc_opt (опционально);
- валидацию результата клиента и коммит.

**Не-цели:** перенос canary/git-логики на клиент; изменение trust-модели
(клиент — только «предложение», сервер — валидатор и единственный писатель).

## 3. Распределение работы: ownership-first («кто причина — тот и редактор»)

Клиенты берут работу через **pull-очередь** (`claim`), но с приоритетом владельца:

```
гейты сработали (sum ≥ 10, можно редактировать)
  └─ edit_job: preferred_client_id = «причина», owner_expires_at = now + TTL(15–30 мин)
       ├─ claim от preferred_client — job виден только ему (адресно)
       │     ├─ взял (lease) → агент → heartbeat → complete
       │     └─ TTL истёк / offline / edit не настроен
       │           → job открывается пулу (кто свободен — тот и взял, pull)
       └─ никто не взял → fallback: серверный SkillEditAgent (qwen4)
```

### 3.1 Кто такая «причина»

В `.candidates.yml` сейчас `{atom_id, weightscore, note}` — автора нет.
Владелец атома вычисляется сервером: `atom_id → traj_id → watch_dir → label`
(в team-режиме `label = client_id` при upload). Либо при добавлении кандидата
писать рядом `client_id` (расширение `add_atom_contributions`).

Правило выбора (в порядке приоритета, зафиксировать в конфиге `edit_jobs.owner_rule`):

1. **`threshold_crosser`** (по умолчанию) — автор атома(ов), добавление которых
   дотолкнуло сумму до порога (кандидаты, добавленные последними);
2. `top_contributor` — клиент с наибольшим суммарным весом в буфере (tie → последний);
3. `last_contributor` — кто последним добавил кандидата.

### 3.2 Параметры

| Параметр | Значение |
|---|---|
| активных job на skill | не более 1 (иначе конфликт git) |
| `edit.max_concurrent` на клиента | по умолчанию 1 (настраивается в `client.yaml`) |
| TTL владельца (`owner_ttl`) | 15–30 мин |
| lease задачи | 30–60 мин, heartbeat каждые 1–2 мин |
| повторы | fail/expiry → backoff; после N неудач → серверный fallback |
| участники | клиенты с включённой секцией `edit` в `client.yaml` |

## 4. REST API (префикс `/api/v1/team/edit-jobs`, auth Token+Client)

| Метод | Назначение |
|---|---|
| `POST /edit-jobs/claim` | атомарно взять задачу в аренду; для owner — targeted-job, для остальных пул (только после `owner_expires_at`) |
| `GET /edit-jobs/{job_id}` | детали: `skill_name`, `branch`, `base_sha`, файлы скилла, кандидаты, атомы (или ссылки) |
| `GET /edit-jobs/{job_id}/atom/{atom_id}` | AtomTask JSON (job-scoped доступ к атомам чужих клиентов) |
| `GET /edit-jobs/{job_id}/traj/{traj_id}?offset_start=&offset_end=` | чтение строк траектории (для ReadTraj) |
| `POST /edit-jobs/{job_id}/heartbeat` | продлить аренду |
| `POST /edit-jobs/{job_id}/complete` | результат: файлы (zip/json) + `commit_message` + метаданные |
| `POST /edit-jobs/{job_id}/fail` | вернуть задачу с причиной |

**Claim-ответ:**
```json
{"job": {
  "job_id": "...", "skill_name": "skr-db-operations",
  "branch": "main", "base_sha": "abc123",
  "lease_until": "2026-12-21T16:30:00Z",
  "candidates": [{"atom_id": "...", "weightscore": 9, "note": "..."}],
  "files": {"SKILL.md": "...", "...": "..."},
  "limits": {"max_files": 32, "max_bytes": 524288}
}}
```

## 5. Состояния и идемпотентность

`edit_jobs` (SQLite): `job_id, skill_name, branch, base_sha, state,
preferred_client_id, owner_expires_at, lease_client_id, lease_until,
attempts, created_at, updated_at, result_sha, error`.

Переходы: `pending → targeted (owner) → leased → done | failed → pending (retry)`;
`expired` возвращает в пул. `base_sha` фиксирует основание: если репо ушло вперёд —
результат отклоняется, job переочередится со свежим снимком (optimistic concurrency).

## 6. Валидация результата (клиент — недоверенный)

- только относительные пути: `SKILL.md`, `references/*`, `scripts/*`; без `..`/symlink;
- лимиты размера/числа файлов; `SKILL.md` проходит строгий frontmatter-парс
  (`name` совпадает, description непустой);
- коммит — сервером под `skill_repo_lock` (переиспользуем существующие
  `commit_baby_to_main` / `commit_update_main` / `commit_to_staging`), новая версия
  попадает в canary → качество защищено A/B;
- сервер сам обновляет `.candidates.yml` (потребляет обработанных кандидатов).

## 7. Объём v1 / v2

- **v1:** один job = один прогон агента по кандидатам → клиент возвращает файлы →
  сервер коммитит (baby→main или main→staging) и consume candidates.
  Сложные случаи (прогрессивные много-батчевые baby, `_run_baby_until_empty`,
  jam-merge, `_recover_crashed_turns`) → **fallback на серверный SEA**.
- **v2:** перенос батчевого/чекпоинтного flow, desc_opt в job (клиент возвращает и
  оптимизированное `description`).

## 8. Клиентская часть

- `team/client/edit_worker.py`: поток в демоне — `claim` (в тике ~10–15с при
  `edit.enabled`) → sandbox `~/.xskill/edit_jobs/<job_id>/` → прогон агента
  (переиспользуем инструкции SkillEditAgent; инструменты: чтение файлов/grep/
  write_file/edit_file; атомы/траектории — через job-scoped REST) → `complete`.
- `client.yaml`:
  ```yaml
  edit:
    enabled: true
    max_concurrent: 1
    llm: { base_url: ..., model: ..., api_key: ... }   # или наследовать split.llm
  ```
- Версия поднимается (0.7.5+), wheel развозится клиентам как обычно.

## 9. Риски

| Риск | Митигация |
|---|---|
| Владелец офлайн / выключил ПК | TTL владельца → пул → серверный fallback |
| У владельца нет edit-конфига | сразу пул |
| Концентрация на самом активном клиенте (у нас ~90% траекторий — ПК администратора) | приемлемо: «кто внёс вклад — тот и делает»; сервер разгружен в любом случае |
| Атрибуция «причины» при кандидатах 3+ клиентов | правило `owner_rule` + таймаут/пул |
| Слабый LLM клиента | canary A/B; можно маршрутизировать «сложные» на сильных |
| Устаревший base_sha | reject + повтор с актуальным снимком |

## 10. Оценка

| Этап | Оценка |
|---|---|
| API-контракт + `edit_jobs` + claim/lease/heartbeat + validation + apply-путь | 2–3 дня |
| Клиентский edit_worker + локальные инструменты + конфиг | 2–3 дня |
| Тесты (claim/lease/expiry/stale/валидация/fallback), e2e | 1–2 дня |
| Docs + раскатка | 0.5–1 день |
| **Итого** | **~6–9 дней** |
