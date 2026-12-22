> 🌐 Перевод с китайского (оригинал: [../northbound-api.md](../northbound-api.md)). Машинный перевод может быть неточным; при расхождениях верьте оригиналу.

# Документация северного (northbound) интерфейса xskill

> Этот документ описывает RESTful HTTP-интерфейсы, которые xskill server
> (`xskill serve` / `xskill serve --server`) открывает наружу, для «северных» (external)
> потребителей: эксплуатационных dashboard'ов, сторонних интеграций, оркестрации CI и т.п.
>
> Все эндпоинты по умолчанию слушают `http://<host>:<port>` с префиксом `/api/v1`. В team server
> режиме дополнительно есть `/api/v1/team/*` (протокол C/S). Эндпоинты dashboard требуют
> `dashboard.enabled: true` в `config.yaml`.
>
> Интерфейсы, добавленные в этом PR (skill-recommend-engine), отмечены ★.

---

## 1. Протокол Team C/S (`/api/v1/team/*`)

Протокол между тонким клиентом (`xskill connect`) и server в режиме team server
(`xskill serve --server`). Кроме `register`, все эндпоинты требуют аутентификации HTTP-заголовками:

| Заголовок | Значение |
|---|---|
| `X-Xskill-Token` | join token сервера (печатается при запуске `xskill serve --server` / в `~/.xskill/team_server.json`) |
| `X-Xskill-Client` | client_id (возвращается `register`) |

### POST `/api/v1/team/register` — регистрация / продолжение использования identity клиента

★ В этом PR добавлено поле `user_name` (`--name` — стабильная identity).

**Request body**:
```json
{
  "token": "<join_token>",
  "client_label": "alice-laptop",      // читаемый label, по умолчанию = имя хоста
  "hostname": "alice-laptop",
  "claimed_client_id": null,           // при переподключении клиент сам сообщает существующий client_id и хочет продолжить его использование
  "user_name": "alice"                 // ★ явный ключ identity; непусто → детерминированный client_id (одинаковый name на разных устройствах — общий профиль)
                                       //   null → анонимно (под контролем server-гейта allow_anonymous_user)
}
```
**Response 200**:
```json
{"client_id": "7e8e2d7833a2eb0f"}     // с --name = sha256("name:"+norm)[:16]; анонимно = uuid
```
**Response 403**: при `allow_anonymous_user: false` и пустом `user_name` → `{"detail":"anonymous users not allowed"}`

**Приоритет разрешения identity**: `user_name` (детерминированный id) > `claimed_client_id` (продолжение использования) > поиск по отпечатку `(hostname,label)` > новый uuid.

### POST `/api/v1/team/upload` — загрузка обезличенных (деперсонализированных) trajectory

**Request body**:
```json
{
  "trajectories": [
    {
      "traj_id": "traj_cc_xxx_001",    // обязателен префикс traj_
      "content": "<markdown полный текст>",     // уже обезличен
      "sha256": "<content sha256>",     // проверка целостности
      "model": "deepseek-v4-flash",     // модель пользовательского агента, породившего эту trajectory
      "harness": "claude_code"          // coding agent, породивший эту trajectory
    }
  ]
}
```
**Response 200**: `{"accepted": ["traj_id", ...], "rejected": [{"traj_id","reason"}, ...]}`

Trajectory сохраняется на диск в `<traj_root>/clients/<client_id>/sessions/<traj_id>.md`; watcher автоматически разбивает atom'ы, строит профиль и попадает в пул рекомендаций.

### GET `/api/v1/team/sync` — получение skill manifest (≤100 слотов)

★ В этом PR: перед sync server вызывает `SkillRecommendEngine.update_user_interest`, обновляя профиль данного client'а (при изменении atom'ов — пересчёт; при совпадении отпечатка без изменений — пропуск); корзина recommended в manifest формируется движком по релевантности профиля, корзина ranked — по скользящему окну ux.

**Response 200**:
```json
{
  "slots": [
    {"skill_name": "python-basics", "side": "main", "sha": "abc123...", "bucket": "ranked"},
    {"skill_name": "web-flask", "side": "staging", "sha": "def456...", "bucket": "recommended"}
  ],
  "server_time": 1700000000.0
}
```
- `bucket`: `ranked` (скользящее окно ux, первые `ranked_slots` штук) | `recommended` (слоты релевантности профиля, остальные)
- `side`: `main` | `staging` (★ приоритет выполнения объёма staging: если staging не достиг `staging_need` → сначала staging; если staging достиг объёма, а main нет → main; если обе достигли объёма → детерминированное распределение через `pick_side`)

### GET `/api/v1/team/skill/{name}/bundle` — получение git bundle навыка

**Response 200**: `application/octet-stream` (бинарный git bundle; клиент распаковывает его в рабочую копию)

### POST `/api/v1/team/push-edit` — отправка локально вручную изменённого навыка

**Headers**: дополнительно `X-Xskill-Skill: <skill_name>`
**Body**: бинарный git bundle
**Response 200**: `{"branch": "user-staging/<client_id>", "ref_sha": "..."}`

### POST `/api/v1/team/ingest-db` — загрузка исходных db-файлов (SQLite ngagent/opencode)

**multipart**: `file=<db>`, `eco=ngagent|opencode`
**Response 200**: `{"client_id": "...", "saved": "<path>", "bridged": <n_traj>}`

---

## 2. Основные API Skill / Trajectory / Canary

Доступны и в standalone, и в team server режиме (team token не нужен).

### Управление Skill

| Метод | Путь | Описание |
|---|---|---|
| GET | `/api/v1/skills` | список навыков (name/version/eval_score/tags/frozen) |
| GET | `/api/v1/skills/{name}` | детали навыка (description/metadata/body/files) |
| GET | `/api/v1/skills/{name}/log` | git log |
| GET | `/api/v1/skills/{name}/diff` | git diff (HEAD~1 vs HEAD) |
| POST | `/api/v1/skills/{name}/rollback` | откат к указанному коммиту |
| POST | `/api/v1/skills/{name}/freeze` | заморозка (metadata.frozen=true) |
| POST | `/api/v1/skills/{name}/unfreeze` | снятие заморозки |
| GET | `/api/v1/skills/{name}/export` | экспорт каталога навыка (zip) |
| POST | `/api/v1/skills/import` | импорт навыка (zip) |
| POST | `/api/v1/skills/search` | семантический поиск навыков (вектора) |
| POST | `/api/v1/skills/resolve` | разрешение версии навыка (main/staging) |
| GET | `/api/v1/skills/{name}/candidates` | буфер кандидатов (.candidates.yml) |
| GET | `/api/v1/skills/{name}/canary` | состояние canary + ux-баллы |

### Canary

| Метод | Путь | Описание |
|---|---|---|
| GET | `/api/v1/canary/overview` | глобальный обзор canary |

### Trajectory / Registry

| Метод | Путь | Описание |
|---|---|---|
| POST | `/api/v1/trajectories/search` | семантический поиск trajectory/atom |
| GET | `/api/v1/trajectories/content` | чтение исходного текста trajectory |
| GET | `/api/v1/trajectories/logs` | журнал обработки trajectory |
| GET | `/api/v1/trajectories/list` | список trajectory |
| GET | `/api/v1/registry/dirs` | список зарегистрированных watch dir |
| POST | `/api/v1/registry/dirs` | регистрация watch dir |
| POST | `/api/v1/reindex` | перестроение векторного индекса навыков. Query `scope=search` (**по умолчанию**): пишет только embeddings description→`.skill_index.pkl`, не сканирует atom'ы; `scope=full`: дополнительно считает `atom_feats` (сканирует все atom'ы всех клиентов, дорого). После перестроения кэш движка сбрасывается. Неверный scope → 400. |

---

## 3. Dashboard API (`/api/v1/dashboard/*`)

Требует `dashboard.enabled: true`. Статистика только для чтения + детали навыков + ★ запросы ux.

### Обзор / статистика

| Метод | Путь | Описание |
|---|---|---|
| GET | `/api/v1/dashboard/overview` | обзор |
| GET | `/api/v1/dashboard/by-domain` | группировка по предметным областям |
| GET | `/api/v1/dashboard/rates` | производные коэффициенты (частота срабатывания рекомендаций / доля принятия atom / частота продвижения canary) |
| GET | `/api/v1/dashboard/cost` | оценка стоимости токенов |
| GET | `/api/v1/dashboard/models` | распределение моделей |
| GET | `/api/v1/dashboard/dirs` | watch dir |
| GET | `/api/v1/dashboard/canary` | статистика двух сторон canary |
| GET | `/api/v1/dashboard/users` | ★ список team client + общее число (`{total, users:[{client_id,user_name,label,...}]}`) |
| GET | `/api/v1/dashboard/tags` | статистика тегов |
| GET | `/api/v1/dashboard/skills` | список навыков (включая состояние canary) |

### Детали Skill

| Метод | Путь | Описание |
|---|---|---|
| GET | `/api/v1/dashboard/skill/{name}/detail` | детали навыка |
| GET | `/api/v1/dashboard/skill/{name}/tree` | дерево файлов |
| GET | `/api/v1/dashboard/skill/{name}/file` | чтение содержимого файла |
| GET | `/api/v1/dashboard/skill/{name}/diff` | git diff |
| GET | `/api/v1/dashboard/skill/{name}/trigger` | обзор оптимизации срабатываний |
| GET | `/api/v1/dashboard/skill/{name}/trigger/cases` | список кейсов срабатываний |
| POST | `/api/v1/dashboard/skill/{name}/trigger/rerun` | повторный запуск оптимизации срабатываний |

### ★ Запросы UX-баллов (новое в этом PR)

#### GET `/api/v1/dashboard/skill/{name}/ux` — агрегация ux собственных навыков по версиям

**Query**:
| Параметр | Тип | По умолчанию | Описание |
|---|---|---|---|
| `side` | `main`\|`staging` | null (обе стороны вместе) | фильтр стороны |
| `days` | int | 30 | последние N дней |

**Response 200**:
```json
{
  "skill": "python-basics",
  "versions": [
    {
      "commit_sha": "abc123...",          // git commit sha (40 символов)
      "side": "main",
      "count": 3,                          // число ux-записей этой версии
      "avg": 8.0,                          // средний балл
      "first_scored_at": "2026-07-07T...",
      "last_scored_at": "2026-07-07T..."
    }
  ],
  "current_version": {"main": "abc123...", "staging": null}
}
```
- `versions` сгруппированы по `commit_sha`; при `side=null` main+staging одного и того же sha объединяются в одну группу (в `side` ставится `"mixed"`).
- **Эволюция версий**: изменили содержимое skill с тем же именем → новый commit sha → баллы старой версии остаются в `.ux_scores.jsonl`, каждая версия агрегируется отдельно, без смешивания.

#### GET `/api/v1/dashboard/skill/{name}/ux/atoms` — детализация ux собственных навыков + связанные atom'ы

**Query**:
| Параметр | Тип | По умолчанию | Описание |
|---|---|---|---|
| `side` | `main`\|`staging` | null | фильтр стороны |
| `commit_sha` | string | null (все версии) | указать версию; не передан = вся история |
| `days` | int | 30 | последние N дней |

**Response 200**:
```json
{
  "skill": "python-basics",
  "atom_lookup": "ok",                    // "unavailable" = team traj_root недоступен
  "scores": [
    {
      "atom_id": "atom_traj_xxx_0001",
      "commit_sha": "abc123...",
      "side": "main",
      "score": 8.0,
      "reasons": "...",
      "scored_at": "2026-07-07T...",
      "user_model": "deepseek-v4-flash",
      "atom": {                            // связанный content atom'а; если файл atom не существует или traj_root недоступен → null
        "traj_id": "traj_xxx",
        "summary": "...",
        "intent": "...",
        "tags": ["python", "loop"],
        "used_skills": ["python-basics"]
      }
    }
  ]
}
```
- Поле `atom`: обратный поиск по `<traj_root>/clients/*/sessions/*/tasks/<atom_id>.json`.
- `atom_lookup: "unavailable"`: dashboard не в team-режиме / traj_root недоступен → везде `atom: null` (без ошибок).
- `commit_sha` не передан → возвращается детализация всех версий; каждая запись содержит поле `commit_sha`, вызывающая сторона может сгруппировать сама.

#### GET `/api/v1/dashboard/skillhub/{name}/ux` — агрегация ux сторонних навыков skillhub по версиям

**Response 200**:
```json
{
  "skill": "pytest-fixtures",
  "versions": [
    {
      "commit_sha": "e384aa165b1a6488",   // = sha256(содержимое SKILL.md)[:16] (нет git → хэш содержимого, 16 символов)
      "side": "main",                      // у сторонних навыков нет staging, всегда main
      "count": 3,
      "avg": 8.0,
      "first_scored_at": "...",
      "last_scored_at": "..."
    }
  ],
  "current_version": {"content_sha": "e384aa165b1a6488"}
}
```
- **skillhub отключён или навык не существует → 404**.
- Определение номера версии отличается от собственных навыков: собственные = git commit sha (40 символов), сторонние = `sha256(SKILL.md)[:16]` (16 символов, только содержимое SKILL.md).

#### GET `/api/v1/dashboard/skillhub/{name}/ux/atoms` — детализация ux сторонних навыков skillhub + связанные atom'ы

**Query**: `commit_sha`, `days` (как у собственных навыков; у сторонних нет параметра `side`, всегда main)

**Response 200**: структура та же, что у `/skill/{name}/ux/atoms` (логика связывания `scores[].atom` аналогична).

---

## 4. Пояснение к определению номера версии (sha)

| Источник навыка | Алгоритм sha | Длина | Значение |
|---|---|---|---|
| Собственный навык (`skill_dir`, есть git) | `git rev-parse main` / `staging` | 40 символов | git commit-снимок всего каталога навыка |
| Сторонний навык skillhub (`skillhub_dir`, без git) | `sha256(байты файла SKILL.md)[:16]` | 16 символов | только версия содержимого SKILL.md (без скриптов/вспомогательных файлов) |

**Отсутствие унификации сделано намеренно**: git sha собственного навыка — это существующий ключ версий системы canary xskill (`check_and_decide`, `commit_sha` в `.ux_scores.jsonl`); у сторонних навыков нет git, поэтому в качестве номера версии используется хэш содержимого. Каждый из них замкнут в себя и не смешивается с другим.

---

## 5. Краткая справка по аутентификации и конфигурации

| Группа эндпоинтов | Аутентификация | Переключатели конфигурации |
|---|---|---|
| `/api/v1/team/*` | `X-Xskill-Token` + `X-Xskill-Client` (кроме register) | `xskill serve --server` |
| `/api/v1/skills/*`, `/canary/*`, `/trajectories/*`, `/registry/*`, `/reindex` | нет (standalone по умолчанию локальный) | включено по умолчанию |
| `/api/v1/dashboard/*` | опционально `dashboard.password` (HTTP Basic) | `dashboard.enabled: true`; `dashboard.public: true` — доступ из внешней сети |

**Ключевые секции config** (связанные с этим PR):
```yaml
team:
  server:
    allow_anonymous_user: false   # true=разрешить анонимный connect; false=принудительно --name
    skill_slots: 100              # общее число слотов manifest
    ranked_slots: 80              # из них под скользящее окно ux; остальные = recommended (релевантность профиля)
recommend:
  quality_ratio: 0.8              # устарело: движок игнорирует; recommended — чистая ротация по релевантности
  cluster_centers: 5              # предел числа центров кластеризации интересов пользователя
  last_n_atoms: 5                 # skill.atom_feat берёт последние N atom'ов
  staging_need: 3                 # опционально; по умолчанию = переиспользуется canary.min_samples
skillhub:
  enabled: false                  # переключатель сканирования каталога сторонних навыков
  dir: ~/.xskill/skillhub_skills
dashboard:
  enabled: false                  # переключатель dashboard API
  public: false                   # доступность из внешней сети
```
