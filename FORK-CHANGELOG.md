# FORK-CHANGELOG — журнал отличий от upstream

Форк [SkillNerds/xskill](https://github.com/SkillNerds/xskill) для сопровождения
локальных патчей и обратной отправки в апстрим.

- **origin:** https://github.com/akrasnov87/xskill.git
- **upstream:** https://github.com/SkillNerds/xskill.git
- Правило: **каждое** изменение в этом репозитории (и каждый патч рабочего
  окружения) фиксируется здесь — см. также навык `xskill-fork-maintenance`.

Формат записи:

```
## YYYY-MM-DD — краткое название
- Файл(ы): ...
- Суть: что изменено и зачем
- Статус: наш патч / отправлено в апстрим (issue/PR) / принято апстримом
```

---

## 2026-12-18 — Создание форка, настройка remote

- Репозиторий перенесён в `~/data/code/utils/xskill`, origin → akrasnov87/xskill,
  добавлен upstream → SkillNerds/xskill. выполнена полная история (`--unshallow`),
  main синхронизирован с origin (d07bdcf).
- Создан навык `~/.config/opencode/skills/xskill-fork-maintenance.md`.

## 2026-12-18 — Патч: поддержка схемы БД OpenCode v2 (локально, site-packages)

- Файл: `src/xskill/ecosystems/opencode.py` (установлено в `~/venvs/xskill`,
  бэкап `opencode.py.orig-v1`)
- Суть: OpenCode v2 мигрировал SQLite-схему (`session` → `session_v2`,
  `message` → `session_message`, `part` → `session_part`). Адаптер xskill 0.7.0
  знает только v1-схему и падал с `no such table: session`. Внесены правки:
  1. SQL-запросы переписаны на v2-таблицы (порядок сообщений: `time_created, seq`;
     порядок parts: `time_created, ordinal`);
  2. роль сообщения берётся из колонки `type` (v1 держал её в JSON `data.role`),
     фильтруются шумные типы (`idle`, `compaction`, `*-switched` и т.п.);
  3. у user-сообщений в v2 нет parts — текст синтезируется из `data.text`;
  4. модель извлекается из `model.id` (v1: `model.modelID`);
  5. имя инструмента из `part.name` (v1: `part.tool`);
  6. вывод инструмента из `state.content` (список блоков `{type:text}`; v1: `state.output`).
- Проверено: 203 траектории из боевой БД OpenCode успешно ingested, пайплайн
  дистилляции работает (9+ скиллов создано, 0 ошибок).
- Статус: **наш патч, кандидат в апстрим** (в SkillNerds/xskill нет поддержки
  OpenCode v2 и открытых issue по теме — geplant оформить PR).

## 2026-12-18 — Патч: httpx2-совместимость LLM-клиента (локально, site-packages)

- Файл: `src/xskill/agents/agno_factory.py` (установлено в `~/venvs/xskill`,
  бэкап `agno_factory.py.orig`)
- Суть: openai>=3.x использует библиотеку `httpx2`; xskill передавал объект
  `httpx.Timeout`, и все LLM-вызовы падали с
  `Invalid timeout: expected ... httpx2.Timeout, got httpx.Timeout`.
  Исправление: `import httpx2 as _httpx` с фолбэком на `httpx` при ImportError.
- Проверено: ошибки исчезли после патча, дистилляция идёт.
- Статус: **наш патч, кандидат в апстрим** (проблема проявится у всех
  пользователей с свежим openai).

---

## 2026-12-18 — Перевод на русский: README + доки + пользовательские строки

- **README.ru.md** — полный перевод главной страницы (создан, закоммичен `226c4a8`);
  в language-строки README.md / README.en.md добавлена ссылка на русскую версию.
- **docs/ru/** — перевод 6 эксплуатационных документов (targeted-distillation,
  dashboard-metrics, openearth-kernel, northbound-api, thresholds,
  runtime-data-structure) + индекс README.md.
- **src/xskill/cli.py** — перевод пользовательских строк CLI (print, argparse help,
  интерактивные вопросы, вывод поиска/статистики). Комментарии NOT переводятся.
- **src/xskill/dashboard/static/** (app.js, index.html) — перевод UI-строк
  дашборда. JS-комментарии NOT переводятся.
- Стратегия: минимальный diff против апстрима — код не трогаем, кроме строк,
  видимых пользователю; комментарии и логи остаются на китайском/английском.
- Статус: **наши правки, НЕ для апстрима** (локализация под русскоязычную команду;
  при merge с upstream ожидаемые конфликты только в этих файлах — брать нашу версию).

## 2026-12-21 — Патч OpenCode v2 перенесён в исходники форка

- Файл: `src/xskill/ecosystems/opencode.py` (те же 7 правок, что были наложены
  на site-packages 18.12 — см. запись выше; применены к актуальному main репо).
- httpx2-патч (`agno_factory.py`) **не переносился**: апстрим уже исправил эту
  проблему в main более чистым способом (`openai.Timeout` вместо `httpx.Timeout`,
  работает для openai 1/2/3). Локальный патч в site-packages после переустановки
  из форка станет не нужен.
- Статус: **наш патч в git, кандидат в апстрим** (issue/PR в SkillNerds/xskill
  по поддержке OpenCode v2 не оформлены).

---

## 2026-12-21 — Развёртывание за nginx под префиксом /xskill/ (порт 80)

- Патч `a0f89f7` (app.js): хелперы j()/jpost() и distillationUrl префиксуют
  абсолютные пути базовым путём страницы — дашборд работает под /xskill/.
  Клиент (team/client) патча не потребовался: httpx base_url сохраняет путь.
- На прод-сервере: nginx reverse proxy `location /xskill/ → 127.0.0.1:8000/`
  (/etc/nginx/conf.d/xskill.locations, include в iflow.conf и default.conf —
  sites-enabled на этой машине НЕ подключён!). Прямые порты 8000/8080 закрыты
  ufw (политика: только стандартные порты). dashboard.public: true + вход по
  токену пользователя.
- Адрес сервера: http://<прод-сервер>/xskill/ (внутреннее DNS-имя скрыто).
- Статус: **наша инфраструктурная настройка**; патч app.js — общий (обратимо,
  при развёртывании в корне _BASE='' поведение прежнее), кандидат в апстрим.

---

## 2026-12-21 — Рефакторинг nginx: изолированный conf.d/xskill.conf

- По замечанию владельца (риск случайного удаления настроек при правках чужих
  конфигов) убраны include-строки из iflow.conf и default.conf — оба файла
  возвращены к исходному виду.
- Настройки xskill теперь полностью изолированы: `conf.d/xskill.conf`
  (отдельный server-блок, server_name <прод-сервер>, порт 80)
  + `snippets/xskill-proxy.conf` (общие proxy-настройки).
- Канонический адрес: **http://<прод-сервер>/** (корень сайта,
  без префикса). Старый префикс /xskill/ на FQDN тоже поддерживается (редирект/проксирование).
  Короткое имя машины осталось за iflow — больше не используется для xskill.
- Клиент переключён на FQDN (sync 200 проверен); инструкция и
  team-server.local.json обновлены.

---

## 2026-12-21 — Канонический адрес: только префикс /xskill/

- Из `conf.d/xskill.conf` удалён `location /` — корень сайта отдаёт 404,
  доступ исключительно через `http://<прод-сервер>/xskill/`.
- `/xskill` (без слэша) → 301 → `/xskill/`.
- Клиент переключён на `http://<прод-сервер>/xskill` (sync 200 проверен).
- Инструкция, team-server.local.json и референс-копия nginx-конфига обновлены.

---

## 2026-12-21 — Языковая политика скиллов: патч промптов + перевод библиотеки

### Часть A: патч промптов (`38305a3`, в апстрим-кандидатах)
- Причина китайских описаний: промпты пайплайна на китайском, включая прямое
  указание «description 必填(2-3 句中文)» в TaskClusterAgent.
- Добавлено языковое требование (язык исходной траектории) в системные промпты:
  `skill_edit_agent.py` (SKILL.md), `task_agent.py` (intent/summary атомов),
  `task_cluster_agent.py` (имя/description скилла), `prompts/case_gen.txt` и
  `prompts/improve_description.txt` (eval-кейсы и оптимизация description —
  иначе skill_opt откатил бы описание обратно к китайскому).
- Проверено в бою: новые скиллы после патча рождаются с русскими description
  (db-function-optimization, skr-db-operations, support-faq и др.).

### Часть B: разовый перевод библиотеки (инфраструктурная операция, НЕ в git)
- Скрипт: `~/translate_skills.py` на прод-сервере (копия: /tmp/opencode/).
  Идемпотентен (пропуск при CJK<2%), валидирует результат (ключи frontmatter/
  name/metadata неизменны, YAML парсится), коммитит каждый скилл в его git.
- Бэкап до начала: `~/xskill-skill-backup-20261221-1102.tar.gz` на сервере.
- Инцидент в процессе: новый LiteLLM-ключ initially не имел доступа к qwen4
  (403) — владелец починил allowlist на своей стороне; заодно это ломало
  дистилляцию сервера (~20 мин простоя LLM-этапов).
- Нюанс перевода: ASCII-двоеточие в description ломает YAML plain scalar →
  переводчик теперь требует блочный скаляр `description: >-`.
- Статус: перевод 41 скилла — выполнялся 21.12.2026.

---

## 2026-12-21 — Client-side split: split у клиента, «мозг» на сервере (ветка feat/client-side-split)

Полный дизайн: `docs/dev-plan/client-side-split-design.md`. Цель — снять с
сервера самую тяжёлую LLM-стадию (split, промпты до 102K токенов; 41.3M
токенов на сервере vs 83K embeddings), отдав её машинам разработчиков.

Фазы (коммиты ветки):
- `dab503a` — дизайн-док (решения: payload v1 = траектория+атомы; общий
  LiteLLM-ключ разработчика; split.enabled=true по умолчанию; ветка → merge).
- `68aab2d` — **фаза 1, сервер**: AtomDTO + atoms[]/split_v в протоколе;
  atom_import.py (валидация недоверенного входа, тайлинг offsets, лимиты,
  sanitize; сброс устаревших атомов при re-upload; fallback на серверный
  split); импорт в /upload ДО записи .md (watcher не успевает отсечь split).
  Ключ: покрытие до EOF → TaskAgent.run возвращает [] без LLM (resume>total).
- `24ce0fe` — **фаза 2, клиент**: team/client/splitter.py (фоновый воркер,
  зеркало sanitize(redact(content)), TaskAgent с LLM из ~/.xskill/client.yaml,
  state-машина route(): ready/defer/fallback, defer_timeout, reset при shrink);
  daemon.py (создание splitter'а из client.yaml, маршрутизация upload, start/stop);
  серверная дорисовка пустого raw_segment из траектории (payload −2x).
- `7ac3bd9` — **фаза 3, observability**: use_step() для atom_split/atom_cluster/
  skill_edit/desc_opt/generate (раньше всё падало в step='llm' — экономию
  было не измерить); тесты атрибуции.
- `3e7c296` — фикс регрессии OpenCode v2: определять схему БД (v1/v2) вместо
  жёсткого session_v2 (сломалось у v1-БД и фикстур тестов).
- `f1e4308` — починка i18n-тестов: апстримные тесты проверяли китайские строки
  вывода (последствия локализации 8d5db6f/d7ef074) — заменены на русские;
  + заглушка location в frontend-smoke (после prefix-патча a0f89f7).

Dogfood (21.12): сервер и локальный клиент переустановлены с ветки;
`~/.xskill/client.yaml` (split.enabled=true, qwen4 @ litellm); connect-демон
перезапущен — splitter запущен.

### Инцидент dogfood: автообновление клиента откатило сборку с ветки

- После установки из git-ветки (версия `0.0.1.dev...` из setuptools-scm)
  клиентский `AutoUpdater` увидел на PyPI **0.7.1a3** (новее по версии) и
  переустановил пакет со стока → пропали все патчи (OpenCode v2, i18n,
  splitter). В логах: `no such table: session`.
- Фикс: systemd-юнит `xskill-connect.service` переведён на
  `xskill connect --foreground --no-auto-update`, пакет переустановлен с ветки.
  **Важно для всех, кто ставит форк с git: добавлять `--no-auto-update`**
  (или прописать версию выше 0.7.1a3), иначе апдейтер откатит на PyPI.
- На сервере автообновление не запускается (это клиентский механизм).

### Проверка dogfood (21.12, 13:36–13:43 MSK)

- splitter взял 3 pending-траектории, изолированно раскидал с qwen4:
  5 атомов / 1 атом / (третья в работе).
- Клиент: `uploaded 1 trajectories`; сервер: `client-split: traj=... imported=5
  covered_eof=True` → `team upload ... 1 accepted` — атомы импортированы.
- Серверный split этих траекторий: fast-path (`resume > total → []`) — LLM
  не тратится; но они встали в общую очередь split-пула (там ещё старый
  бэклог 205 траекторий, ~17 мин/шт на qwen4).
- Атрибуция: после рестарта с ветки ledger пишет раздельно atom_split 125
  calls / atom_cluster 51 / skill_edit 17 (раньше — единый 'llm').

Статус: **ветка, НЕ мержена в main** (по решению владельца — merge после
готовности и проверки на бою).
## 2026-12-21 — Русская README стала основной (README.md)

- GitHub рендерит на главной README.md → русская версия (бывш. README.ru.md)
  переехала в README.md; полный китайский оригинал — в README.zh-CN.md
  (прежний короткий zh-CN заменён); language-ссылки поправлены во всех трёх.
- Коммит `d344f72` в main.

---

## 2026-12-21 — Фикс ux_score для client-split + доставка обновления клиенту коллеги

- `57ea748`: AtomDTO принимает `ux_score` (int 1..10, строгая валидация в
  atom_import; иначе fallback); клиентский splitter пробрасывает a.ux_score.
  Причина: ux_score считает TaskAgent (теперь на клиенте), а сервер его НЕ
  генерирует — без этого canary не получал оценок и blocked promotion.
- Версия сервера поднята до **0.7.2** (SETUPTOOLS_SCM_PRETEND_VERSION) — наша
  сборка ветки выше PyPI 0.7.1a3, поэтому stock-клиент на машине коллеги
  (0.7.1a3) по server-fallback сам скачает wheel с /api/v1/team/wheel и
  обновится (проверка раз в час). client.yaml на той машине (для local split)
  нужно создать вручную (у коллеги свой LiteLLM-ключ) — код приедет сам.

---

## 2026-12-21 — Client-side cluster v1: routing proposals (`0cbb1a5`)

Следующий перенос после split: постоянная LLM-стадия cluster (TCA) ~2.37M
токенов/109 вызовов. Теперь клиент сам предлагает маршрутизацию атомов по
СУЩЕСТВУЮЩИМ навыкам, сервер валидирует и применяет.

- Клиент (`team/client/splitter.py`): `update_catalog(catalog_block)` из /sync;
  `_propose_routing()` — один LLM-вызов на траекторию (каталог + атомы
  intent/summary/tags/фрагмент → JSON {atom_id: [{skill_name, weightscore 1-10,
  note}]}); файл `_states/<traj>.proposals.json`; best-effort (ошибка роутера не
  блокирует split). `load_atoms_dto` прикрепляет `routing_proposals` к AtomDTO.
- Сервер: `team/server/routing_import.py` — валидация (навык есть в skill_dir,
  weightscore int 1..10, ≤3 предложений, note ≤200), запись в `.candidates.yml`
  (`candidates.add_atom_contributions` под skill_repo_lock), пометка
  `atom.clustered=True` (watcher пропускает TCA), adoption-телеметрия;
  атом без валидных предложений остаётся unconsumed → серверный TCA (fallback).
  Новые навыки — только серверный TCA.
- Протокол: `RoutingProposal`, `AtomDTO.routing_proposals`,
  `SyncResponse.catalog_block` (TTL-кэш 30с на сервере).
- Тесты: 8 новых; прогон 83 passed.
- Раскатано: сервер (0.7.2) и клиент переустановлены с ветки, каталог до клиента
  доехал (32.8 КБ).

---

## 2026-12-21 — Guard'ы расхода токенов на клиенте (0.7.4) + команда `xskill` в PATH

- `9d0fe19`: клиентские ограничители токенов:
  * `rate_limit` (`rpm`, `tpm`, `token_burst`, `max_inflight`) — для split-фабрики
    и роутера (TokenBucket; `tpm` — потолок токенов/мин);
  * `split.max_tokens_per_day` (дефолт 2 000 000, 0 = без лимита) — считается по
    локальному ledger `~/.xskill/registry.db` (llm_usage, шаги atom_split/atom_router
    за сегодня UTC); при исчерпании — fallback на серверный split (`route()` →
    fallback, воркер → state failed «daily token budget exceeded»);
  * срез промпта роутера: `router_max_atoms` 12 (остальные атомы → серверный TCA),
    `router_excerpt_chars` 600 (было 1200);
  * атрибуция роутера: `use_step("atom_router")`.
- Версия сервера/клиента — **0.7.4** (wheel 0.7.3 удалён, новый содержит guard'ы).
- Команда `xskill` в PATH:
  * локально: `~/.local/bin/xskill → ~/venvs/xskill/bin/xskill`;
  * сервер: `~/.local/bin/xskill`, `/usr/local/bin/xskill` + PATH в `~/.bashrc`/`~/.profile`.

---

## 2026-12-21 — Дизайн client-side edit-jobs (SkillEditAgent на клиентов, ownership-first)

- `223cc87`: `docs/dev-plan/client-side-edit-jobs-design.md`
- Идея: последний крупный серверный LLM-этап (`skill_edit`) уезжает на клиентов;
  сервер оставляет гейтинг/git/canary/валидацию/коммит.
- Распределение **ownership-first**: «причина» (автор атома, дотолкнувшего порог /
  топ-контрибьютор) получает targeted-job с TTL 15–30 мин → затем пул (pull) →
  серверный fallback. REST API `/api/v1/team/edit-jobs` (claim/job/atom/traj/
  heartbeat/complete/fail), lease+heartbeat, идемпотентность по base_sha.
- Статус: дизайн, реализация не начата.

---

## 2026-12-21 — Client-side edit-jobs v1 (SkillEditAgent на клиентах) — реализовано

- Сервер (`team/server/edit_jobs.py`): SQLite `edit_jobs` (pending/leased/
  completed/failed/expired/stale), `ensure_job_or_fallback` (ownership-first:
  owner = threshold_crosser по watch_dir label→client_id, затем top_contributor;
  TTL владельца; истёк pending / ≥max_attempts неудач → серверный fallback),
  claim_next (атомарная аренда + валидация актуальности: candidates≥10, branch,
  base_sha), heartbeat/fail, complete_job (валидация недоверенного ввода: пути
  SKILL.md/references/scripts, размеры, frontmatter name/description; коммит
  baby→main / main→staging; clear candidates).
- REST API: `/api/v1/team/edit-jobs/{claim,{id},atom,traj,heartbeat,complete,fail}`
  (модели EditJobCompleteRequest/EditJobFailRequest).
- Watcher (`runner._check_pending_skill_edits`): при `edit_jobs.enabled` в
  server_mode — создаёт job вместо серверного SEA; active → ждём; fallback →
  штатный серверный SkillEditAgent.
- Клиент (`team/client/edit_worker.py`): claim → промпт (текущий SKILL.md +
  aux + атомы-кандидаты, топ-12) → LLM (шаг `skill_edit_client`) → JSON files →
  complete/fail; `edit.enabled` в client.yaml (llm наследуется из split.llm).
- Dashboard «Конвейер»: блок «Client-side edit-jobs» — активные/последние
  задачи с клиентом-исполнителем и владельцем, счётчик завершивших
  (`pipeline_live.edit_jobs_snapshot`, `/pipeline/live` → `client_edit_jobs`,
  app.js `pmRenderClientEdit`, index.html `#pm-client-edit`).
- Тесты: tests/test_edit_jobs.py (17) + tests/test_client_edit_worker.py (9) —
  26 passed; регрессия 101 + dashboard_pipeline_live 13.

---

## 2026-12-21 — Client-side edit-jobs: доработки 0.7.6–0.7.8 + отчёт в `xskill stats`

- `xskill stats` (`usage.render_stats`): блок «Обработка на клиенте (раньше
  выполнял сервер)» — split (`atom_split`), cluster-роутер (`atom_router`),
  SkillEditAgent (`skill_edit_client`): токены, стоимость, вызовы + итог.
- edit-jobs lease: `_reclaim_expired_leases` в `claim_next` и
  `ensure_job_or_fallback` — истёкшая аренда (клиент перезапустился/умер)
  возвращается в `pending` и её забирает другой клиент.
- `edit_worker`: фоновый heartbeat каждые 60с на время LLM-вызова.
- `LLMClient.request_timeout` (default 60с, читается из конфига): qwen4
  reasoning на edit-промпте работает дольше 60с (первая задача падала
  `APITimeoutError`); edit_worker → 600с, router splitter → 300с.
- Проверено e2e: клиент выполнил edit-job `analysis-folder-materials-curation`
  (qwen4, 18.9K токенов, $0.0416) → baby→main, .candidates.yml очищен;
  dashboard «Конвейер» показывает клиента (active/recent/by_client_completed).

---

## 2026-12-21 — Client-side edit-jobs: дашборд в колонке SkillEditAgent + устойчивость (0.7.9–0.7.12)

- Dashboard: отдельный блок-таблица «Client-side edit-jobs» удалён (дублировал
  колонку и заливал экран 70+ строками) — клиентские edit-задачи теперь внутри
  колонки SkillEditAgent: под-дорожка «На клиентах» с состоянием (ждёт клиента /
  в работе на клиенте), владельцем и клиентом-исполнителем; leased первыми,
  pending — топ-8 + «ещё N»; внизу ошибки и «Завершили: <клиент>: N».
- `pipeline_live.edit_jobs_snapshot`: `list_jobs(limit=1000)` вместо 50
  (обрезало счётчики при бэклоге ~70 задач).
- `edit_worker`: устойчивый разбор JSON (сырые `\n`/`\t` внутри строк) + лог
  сырого ответа; повторная попытка с компактным промптом при невалидном/
  обрезанном qwen4 JSON (qwen4 иногда упирается в лимит вывода).
- `POST /edit-jobs/release`: при старте клиента его прежние аренды
  возвращаются в pending (не ждать lease_ttl 30 мин после рестарта).

---

## 2026-12-21 — Client-side edit-jobs: владелец/состояние в карточках SkillEditAgent + fallback-фикс (0.7.14–0.7.15)

- Dashboard (0.7.14): в карточках серверного edit-пула показаны состояние
  (в работе / в очереди), исполнитель «сервер (SkillEditAgent)» и владелец
  (из client_edit_jobs по skill_name, иначе «—»).
- edit_jobs (0.7.15): `fallback_after_seconds` больше не истекает у pending
  по возрасту `created_at`, если клиент активен (есть leased или недавние
  completed за окно fallback_after). Раньше при бэклоге ~70 задач хвост
  очереди старше 30 мин массово помечался expired → серверный fallback и
  дубли pending.
- Серверная задача graduation (напр. mediawiki-upload-fallback-api из 16:01)
  без кандидатов остаётся серверным SkillEditAgent (description_opt).

---

## 2026-12-21 — edit-jobs: приоритет last_editor + пул edit-воркеров клиента (0.7.16–0.7.17)

- edit_worker (0.7.16): `edit.workers` — пул клиентских edit-исполнителей
  (несколько потоков claim→LLM→complete); LLM-клиент и release под lock.
  На клиенте: 2 split-воркера + 2 edit-воркера, `max_inflight: 4`,
  модель deepseek/deepseek-flash.
- edit_jobs (0.7.17): владелец задачи (preferred_client_id) — **last_editor**:
  если последний завершённый edit-job по навыку имеет result_sha == текущему
  HEAD навыка, next job достаётся его lease_client_id независимо от авторов
  атомов; иначе прежнее правило threshold_crosser → top_contributor.
  В логе: `owner=... rule=atoms|last_editor`.

---

## 2026-12-21 — edit-jobs: цепочка владельцев last_editor → вкладчики → пул (0.7.18)

- Новые колонки edit_jobs: `owner_candidates_json` (упорядоченный список
  клиентов-кандидатов) и `owner_index`.
- Порядок: last_editor (кто последним менял навык, result_sha==HEAD) →
  threshold_crosser (если last_editor нет) → остальные контрибьюторы по
  убыванию weightscore.
- Ход каждого кандидата = `owner_ttl_seconds` (900с); по истечении
  `_advance_owner_turns` передаёт задачу следующему кандидату, после
  последнего `preferred_client_id=NULL` — общий пул.

---

## 2026-12-21 — План: перенос всех ИИ-вычислений на клиентов (clients-only AI)

- Добавлен `docs/dev-plan/client-side-all-ai-design.md`: инвентаризация
  серверных ИИ-стадий (cluster/TCA, edit fallback/graduate/jam, desc_opt +
  trigger_probe, generate, embed, split fallback), целевая архитектура
  «клиентский воркер — серверный координатор», общий протокол AI-задач,
  этапы 0–6, конфиги, модель данных, тесты, риски и порядок работ.

---

## 2026-12-21 — Client-side cluster-jobs: TaskClusterAgent на клиентах (0.7.19, этап 1 all-ai)

- `team/server/cluster_jobs.py`: очередь `cluster_jobs` (SQLite
  `~/.xskill/cluster_jobs.db`): `ensure_job_for_batch` (батч атомов + снапшот
  каталога навыков, дедуп по активным задачам), `claim_next` (атомарная
  аренда), heartbeat/fail/release, `complete_job`: строгая валидация
  недоверенных `decisions` (только atom_id из задачи, каждый атом покрыт,
  ws 1..10, существующий skill / kebab-case new_skill), применение
  `add_atom_contributions` + `init_skill_repo_on_baby`, маркер атомов
  `clustered=True`. `max_attempts` → атомы dropped (clustered), без зацикливания.
- REST: `/api/v1/team/cluster-jobs/{claim,release,{id}/heartbeat,{id}/complete,{id}/fail}`
  + протокол `ClusterJobCompleteRequest`/`ClusterJobFailRequest`.
- Watcher (`runner._submit_cluster_batches`): при `cluster_jobs.enabled` в
  server_mode создаёт cluster-jobs вместо серверного TCA-пула; серверный
  cluster-LLM не вызывается.
- Клиент (`team/client/cluster_worker.py`): claim → промпт (каталог + атомы) →
  LLM (шаг `atom_cluster_client`) → JSON decisions → complete/fail; секция
  `cluster` в client.yaml (llm/rate_limit наследуются из split); пул воркеров.
- Дашборд: `client_cluster_jobs` в `/pipeline/live` + под-дорожка «Cluster на
  клиентах» в колонке Cluster; `xskill stats`: строка «Cluster (TCA)».
- Тесты: tests/test_cluster_jobs.py + tests/test_client_cluster_worker.py (24)
  + регрессия 122.

---

## 2026-12-21 — План: embedding остаётся на сервере (локальный Ollama на прод-сервере)

- Решение: embeddings НЕ переносим на клиентов; сервер переводит их на
  локальный OpenAI-совместимый embedding-сервис на прод-сервере.
- Разведка хоста: 8 vCPU Xeon E5-2699 v4 (без GPU), RAM 11 GiB (~5.1 доступно,
  4.9 — Pentaho), диск 18 GB свободно, sudo/docker недоступны пользователю,
  ollama.com/hf/github/pypi доступны, systemd --user работает, порт 11434 свободен.
- Рекомендация: user-level Ollama + `qwen3-embedding:0.6b` (dim 1024,
  запасной `bge-m3`), `embedding.base_url=http://127.0.0.1:11434/v1`,
  `max_inflight: 2`, embed workers 2, MemoryMax=2G; миграция индексов при
  dim 768→1024 + бэкап/откат на LiteLLM.
- `docs/dev-plan/client-side-all-ai-design.md`: этап 5 переписан на локальный
  embedding на сервере (архитектура/конфиги/тесты/риски/оценка обновлены).

---

## 2026-12-21 — Ollama на прод-сервере (user-level systemd) + qwen3-embedding:0.6b

- Установлен Ollama v0.40.25 в `~/opt/ollama` (curl tarball, без sudo),
  user-юнит `ollama.service` (enabled/active, 127.0.0.1:11434, MemoryMax=2G,
  MAX_LOADED_MODELS=1, NUM_PARALLEL=1).
- Загружена модель `qwen3-embedding:0.6b` (639 MB): smoke dim=1024, ~360 мс/текст
  на CPU, косинус RU similar 0.708 vs unrelated 0.331, EN 0.842 vs 0.295,
  RU↔EN 0.755.
- Проверен автозапуск: Linger=yes; xskill-server.service, ollama.service,
  nginx — enabled+active; unit verify без ошибок; рестарт сервисов пройден.
- Конфиг xskill НЕ переключён на локальный embedding (следующий шаг: бэкап →
  смена embedding.* → `/api/v1/reindex?scope=full` + rebuild atom-индексов).
- `docs/dev-plan/client-side-all-ai-design.md`: добавлен §5.3.1 со статусом
  установки/бенчмарком/проверкой автозапуска.

---

## 2026-12-21 — xskill переключён на локальный Ollama-embedding; LLM-конфиг убран с сервера

- прод-сервер: `embedding` → `http://127.0.0.1:11434/v1`,
  `embeddinggemma:300m-qat-q4_0` (dim 768, 0.13с короткий запрос, 2.1с
  длинный текст; RU similar 0.853/unrelated 0.213, EN 0.874/0.247,
  RU↔EN 0.843). `qwen3-embedding:0.6b` на этом CPU оказался слишком
  медленным (~5–10с/запрос, ~2ч полная переиндексация) — удалён.
- Серверный `config.yaml` очищен от LLM: секции `llm`/`llm_agents` и
  API-ключи удалены (LLM на клиентах), `skill_opt.enabled=false`;
  сохранён бэкап `~/xskill-backups/config.yaml.pre-clients-only.bak`.
- Код (0.7.20–0.7.21): `load_config` и `_startup_runtime` допускают team
  server без LLM-клиента (`llm=off (clients-only)`); если llm задан —
  api_key по-прежнему обязателен (fail-loud). Тесты config — 70 passed.
- Skill index пересобран (`POST /api/v1/reindex?scope=full`), атомные
  векторные индексы пересобираются под новую модель (скрипт в фоне).

---

## 2026-12-21 — edit v2: прогрессивные батчи, graduate, jam на клиенте (0.7.22, этап 2 all-ai)

- `team/server/edit_jobs.py`: `mode=edit|graduate|jam` в payload; `batch_size`
  (default 5). Baby: `commit_baby_checkpoint` + `remove_candidates` только
  обработанного батча; пустой buffer → graduate `baby→main`. Main:
  `commit_to_staging_branch` + remove батча. Graduate: baby checkpoint без
  кандидатов (LLM не нужен). Jam: payload из staging, ff-merge staging→main,
  `commit_update_main_branch`, `discard_staging`, remove батча.
- `_validate_active_row` учитывает режимы/checkpoint/прогрессивные батчи.
- `team/client/edit_worker.py`: `mode=graduate` не требует LLM.
- `pipeline/runner.py`: при `llm=None` (clients-only) не запускает серверный
  SkillEditAgent и GenerateAgent (guard вместо падений).
- Конфиг сервера: `edit_jobs.batch_size: 5`.
- Тесты: progressive batches / graduate / jam / graduate-без-LLM — 66 passed
  (edit_jobs + client_edit_worker + cluster_jobs + config).

---

## 2026-12-21 — desc_opt + trigger_probe на клиенте (0.7.23, этап 3 all-ai)

- `description_opt.optimize_description`: `catalog_provider` (decoy-каталог
  запрашивается у сервера) + `record_eval=False` (без записи в серверный registry).
- API `POST /api/v1/team/desc-opt/catalog` (auth): сервер строит decoy-каталог
  по query через локальный Ollama-embedding + `build_probe_catalog`.
- `edit_jobs` payload содержит `skill_opt`; клиентский `edit_worker` после
  LLM-редактирования (и в `mode=graduate` при включённом desc_opt) запускает
  `optimize_description` в temp-каталоге, каталоги получает через REST, шлёт
  обновлённый `SKILL.md` в complete; ошибка desc_opt не блокирует edit.
- `xskill stats`: строка «desc_opt (trigger_probe)» в блоке клиентской обработки.
- Конфиг: `skill_opt.enabled: false` (включать осознанно — до 400 LLM-вызовов
  на правку; на qwen4 1-сессии долго).
- Тесты: catalog_provider/record_eval=False, desc_opt on/off на клиенте, API —
  71 passed.

---

## 2026-12-21 — clients-only режим: ai_on_clients + чистка конфигов/доков (0.7.24, этап 6 all-ai)

- `config.server_llm_enabled()` + `watcher_factory`/`api/app`: при
  `ai_on_clients: true` и `ai_fallback: false` сервер не создаёт LLM-клиент
  (`llm=off (clients-only)`); аварийный LLM возвращается флагом `ai_fallback`.
- Server `config.yaml`: добавлены `ai_on_clients: true`, `ai_fallback: false`;
  `llm`/`llm_agents` удалены, `skill_opt.enabled: false`, embedding — локальный
  Ollama `embeddinggemma:300m-qat-q4_0` (dim 768), `edit_jobs.batch_size: 5`,
  `cluster_jobs` включён.
- Документация: README.md / README.en.md — раздел «Форк: client-side all-AI»
  (таблица стадий, примеры `client.yaml`/`config.yaml`, автозапуск systemd,
  Ollama); docs/ru/README.md — ссылка на дизайн; план
  `client-side-all-ai-design.md` обновлён (статусы этапов 1–3, 5, 6; этап 4
  generate — отложен); wiki Confluence обновлена.
- Проверено: сервер `active`, Ollama `active`, autostart (linger/enabled),
  клиент 0.7.24 настроен.

---

## 2026-12-21 — GenerateAgent на клиентах: generate-jobs (0.7.25, этап 4 all-ai)

- Server `generate_jobs`: REST-очередь `generate-jobs` (claim/release/heartbeat/
  complete/fail) поверх файловой очереди: lease/heartbeat/reclaim, `max_attempts`,
  выдача клиенту снапшота всех навыков (SKILL.md+references/scripts, ~1.4 MB),
  строгая валидация возвращённых файлов/frontmatter, коммит в main
  (`commit_generate_to_main_branch`) + `pin_generated_skills`.
- API: `/api/v1/team/generate-jobs/{claim,release,{id}/heartbeat,complete,fail}`.
- Client `generate_worker.py`: `GenerateAgent` выполняется локально в temp-
  каталоге своим LLM-ключом; `traj_search`/`atom_search`/`traj_cards`/`read_traj`
  — REST-прокси к серверу (траектории и embeddings на сервере), skill/wiki
  инструменты — локально; результат: файлы закоммиченных навыков + лог.
- `GenerateAgent.tools_override` для клиентских прокси-инструментов; daemon
  запускает/останавливает `GenerateWorker`; `client.yaml: generate.enabled`.
- Server config: `generate_jobs: {enabled: true, lease_ttl_seconds: 1800,
  max_attempts: 2}`.
- `xskill stats`: строка GenerateAgent в клиентском блоке.
- Тесты: `tests/test_generate_jobs.py` + `tests/test_client_generate_worker.py` —
  36 passed (с usage); README/README.en/план обновлены.

---

## 2026-12-21 — desc_opt полностью на клиенте + skill_opt.enabled: true (0.7.26)

- `edit_jobs` payload: лёгкий `skill_catalog` (name+description всех навыков)
  для клиентского выбора decoy-навыков.
- `edit_worker`: `_local_probe_catalog` выбирает decoy локально (лексическая
  близость query ↔ name/description + заполнение до `catalog_max_skills`);
  серверный `/api/v1/team/desc-opt/catalog` больше не вызывается (остаётся
  опциональным endpoint-ом).
- Server `config.yaml`: `skill_opt: {enabled: true}` — оптимизация description
  при edit/graduate/jam теперь выполняется полностью на клиенте.
- Тесты обновлены (80 passed); README/план/Confluence обновлены.

---

## 2026-12-21 — clients-only: закрыт последний серверный LLM-эндпоинт (0.7.27)

- Dashboard `POST /api/v1/dashboard/skill/{name}/trigger/rerun` при
  `ai_on_clients=true/ai_fallback=false` возвращает 503 (desc_opt/trigger_probe
  выполняется только на клиенте); серверный `rerun_probe_case` больше не
  доступен в clients-only режиме.
- Проверено: серверные логи содержат только локальный `EmbedClient`
  (`127.0.0.1:11434`, `embeddinggemma:300m-qat-q4_0`), LLM-вызовов нет.

---

## 2026-12-21 — клиент по умолчанию на deepseek/deepseek-flash

- Локальный `~/.xskill/client.yaml` переведён на `deepseek/deepseek-flash`:
  `split.max_workers: 2`, `edit.workers: 2`, `cluster.workers: 2`,
  `generate.workers: 1`, общий `rate_limit.max_inflight: 4`, `rpm: 60`,
  `tpm: 120000`, `request_timeout: 180/300`.
- Инструкции по умолчанию обновлены на deepseek: `README.md`, `README.en.md`,
  `docs/dev-plan/client-side-all-ai-design.md`, wiki Confluence (пример
  `client.yaml` и инструкция для коллеги); отдельно описан возврат на qwen4
  (одна сессия: workers=1, max_inflight=1).

---

## 2026-12-21 — защита active_window: окно активности ИИ-воркеров клиента (0.7.28)

- `client.yaml`: новая секция `active_window` (`enabled`, `start`/`end` HH:MM,
  опционально `days`); вне окна все ИИ-воркеры (split, edit, cluster, generate,
  desc_opt внутри edit) не берут задачи и не вызывают LLM — токены не
  расходуются; поддерживается переход через полночь; при некорректном
  включённом окне fail-closed с предупреждением в логе.
- `team/client/active_window.py`: `load_active_window`, `is_active`,
  `describe_window`, `ActiveWindowGate` (однократный лог паузы/возобновления);
  гейт встроен в `splitter._worker_loop`, `edit_worker.tick`,
  `cluster_worker.tick`, `generate_worker.tick`; в стартовых логах воркеров
  печатается текущее окно (или «24/7»).
- Локальный `~/.xskill/client.yaml`: секция добавлена (`enabled: false` по
  умолчанию — включите `true` и укажите свои часы).
- Тесты: `tests/test_active_window.py` (границы, ночной переход, дни,
  fail-closed, edit-worker не вызывает HTTP вне окна) — 32 passed с воркерами.
- Документация: README.md / README.en.md / план / skill maintenance обновлены.

---

## 2026-12-21 — оценка проекта и дорожная карта MCP-интеграции с OpenCode

- Добавлен `docs/dev-plan/mcp-integration-roadmap.md`: оценка проекта
  (сильные/слабые стороны), вывод о возможности MCP (сейчас MCP отсутствует,
  только в roadmap), варианты (локальный `xskill mcp --stdio` для OpenCode /
  удалённый HTTP MCP), список полезных tools (поиск навыков, траектории/атомы,
  feedback/generate/upload, статус/статистика/дашборд), этапы 1–3 и требования
  по безопасности/лимитам.
- Ссылка добавлена в `docs/ru/README.md`.

---

## 2026-12-22 — MCP-сервер `xskill mcp --stdio` + серверный endpoint чтения текста навыка (0.7.30)

- Новый пакет `src/xskill/mcp/` — минимальный MCP-сервер (stdio, JSON-RPC 2.0,
  **ноль новых зависимостей** — свой транспорт, чтобы не ломать автообновление
  клиентов через прокси):
  - `server.py` — newline-delimited JSON-RPC; handshake `initialize` (ревизии
    ≤2025-11-25, legacy), `tools/list`, `tools/call`, `ping`, пустые ветки
    resources/prompts; `server/discover` ревизии 2026-07-28 сознательно не
    поддерживается (-32601 → OpenCode откатывается на legacy; в конфиге
    сервера рекомендуется `"protocol": "legacy"`). stdout — только JSON-RPC,
    все логи в stderr.
  - `tools.py` — 10 read-only инструментов: `status`, `search_skills`,
    `skill_read`, `traj_search`, `traj_cards`, `traj_read`, `atom_search`,
    `atom_read`, `stats`, `dashboard_link`. Валидация/clamp аргументов, лимиты
    вывода (60K символов с пометкой обрезки), ошибки — текстом ToolError без
    traceback и секретов; учтён `allow_read_others=false` (чужие траектории не
    обходятся, 403 транслируется в понятную ошибку).
  - `backend.py` — источники данных: `TeamAccess` (учётка из
    `~/.xskill/team_client.json`, перечитывается при изменении файла —
    reconnect/смена сервера без рестарта MCP; httpx `trust_env=False`,
    заголовки `X-Xskill-*` как у CLI), локальный резолв навыков
    (`~/.xskill/skill`, `downloaded_skills`, `search_skills`, `client_skill`;
    по имени каталога / `repo@sha256` / display_name из frontmatter), локальный
    поиск навыков (семантика демона → BM25-fallback через `cli._local_bm25_hits`),
    локальные траектории/атомы (`traj_browse`/`traj_read`/`traj_search`).
- `cli.py`: сабкоманда `mcp --stdio` (`cmd_mcp`) — тонкий клиентский режим,
  не требует `config.yaml`/`llm.api_key`.
- `team/server/api.py`: новый endpoint `GET /api/v1/team/skill/{name}/document`
  — текст SKILL.md с метаданными и списком файлов (в отличие от `/bundle`
  git-bundle/zip — готовый текст для агентов). Принимает имя repo,
  `repo@search-id`, SkillHub-id; auth как у остальных team-эндпоинтов;
  защита от path traversal (валидация имени + `resolve().relative_to` корня),
  лимит 128 KiB с флагом `truncated`, содержимое в логи не пишется.
- Тесты: `tests/test_mcp_server.py` (framing, handshake, неизвестные методы,
  subprocess-тест чистоты stdout), `tests/test_mcp_tools.py` (все обработчики
  с замоканным бэкендом + локальный резолв, 30+ кейсов),
  `tests/test_team_skill_document.py` (endpoint: auth, резолв по имени/id,
  404, truncation, traversal) — 55 passed.
- Конфигурация рабочего окружения (вне репозитория, зафиксирована здесь для
  воспроизводимости): `~/.config/opencode/opencode.jsonc` — MCP-сервер
  `xskill` (`type: local`, `protocol: "legacy"`, timeout startup 30s) +
  `permissions` c правилом `skill * → deny` и точечными `allow` ядра
  (`xskill-helper`, `tfs`, `passbolt`, `skr-db-operations`,
  `android-emulator-ui-testing`, `xskill-registry-db-first`): реклама навыков
  в промпте сжата с ~82 до 6 (~15k токенов/шаг → ~1k), остальные доступны
  агенту он-деманд через `tools.xskill.*`. `~/.config/opencode/AGENTS.md` —
  раздел «xskill MCP» с инструкцией пользования.
- Статус: **наш патч, кандидат в апстрим** (этап 1 read-only из
  `docs/dev-plan/mcp-integration-roadmap.md`; write-инструменты — этап 2).

---

## 2026-12-22 — Тесты приведены в соответствие с clients-only режимом (9 падений → 0)

- Причина: после clients-only переделки (0.7.19–0.7.27) runner намеренно
  пропускает серверный SkillEditAgent/GenerateAgent при ненастроенном LLM
  (guard на `watcher.llm`), а dashboard rerun-probe отвечает 503 (коммит
  53407cd) — но тесты не обновлены: они строили `DirectoryWatcher` без
  параметра `llm` и ожидали серверную обработку.
- **Только тесты** (продакшн-код не менялся):
  - `tests/test_dashboard_trigger.py`: rerun-тесты теперь подают
    `llm.base_url` в конфиг (guard стоит до валидации query); два новых
    теста фиксируют clients-only поведение — 503 без llm-секции и 503 при
    `ai_on_clients: true` + `ai_fallback: false` (53407cd вышел без теста);
  - `tests/test_skill_edit_dirty_queue.py`,
    `tests/test_agent_tool_context_isolation.py`,
    `tests/test_distillation_e2e.py`, `tests/test_generate_command.py`:
    плейсхолдер `watcher.llm` («LLM настроен») — исполнение в этих тестах
    мокается/перехватывается (`capture_submit`, `_EditorFactory`,
    `fake_run`), до реальной LLM дело не доходит.
- Проверка: полный suite — **3301 passed, 0 failed** (было 3290 passed / 9 failed).
- Статус: наш патч (согласование тестов с clients-only архитектурой).

---

## 2026-12-22 — Дашборд: раздел «Загрузка» — установка клиента и синхронизация с OpenCode (0.7.31)

- `dashboard/router.py`: новый read-only роут `GET /api/v1/dashboard/download/wheel`
  — wheel текущей версии сервера (переиспользует ленивую сборку
  `team/server/api.py::_ensure_server_wheel` с кэшем `~/.xskill/whls`; 404,
  если собрать не удалось). Приватный импорт осознанный — единственный
  генератор wheel живёт в team-модуле.
- `dashboard/static/index.html`: пункт навигации «Загрузка» (виден всем
  вошедшим, без auth-гейта) + секция `pg-download` с пошаговыми инструкциями:
  Linux (venv → wheel/git → connect → systemd user unit + linger → проверки),
  Windows (Python/venv/wheel → connect с Task Scheduler → обязательный патч),
  client.yaml (пример, chmod 600, наследование llm/rate_limit, qwen4-вариант),
  синхронизация с OpenCode ≥0.7.30 (MCP-сервер `xskill` c `protocol: legacy`,
  permissions `skill deny *` + allow ядра, раздел AGENTS.md, проверка
  `opencode mcp list`), приватность, обновление. Join token и ключ LiteLLM —
  плейсхолдеры (секреты на странице не публикуются).
- `dashboard/static/app.js`: запись `NAMES.download`; блок инициализации
  страницы «Загрузка» — внешние ссылки (wiki «Библиотека скилов», wiki
  «Клиент», GitHub форк) проставляются через `data-extlink`-атрибуты и
  константу `EXT_LINKS`, wheel-кнопка получает href через `_fix()`
  (учёт nginx-префикса /xskill). В index.html нет `href="http…"` —
  политика «zero external references» (frontend smoke) соблюдена.
  Использованы только уже скомпилированные Tailwind-классы (+ dark-пары),
  пересборка CSS не требовалась (BUILD.md).
- Тесты: `test_dashboard_frontend_smoke.py` — привязка секции (контейнер, nav,
  кнопка, JS-инициализация); `test_dashboard_router.py` — wheel-роут
  (200+content-disposition / 404); `test_dashboard_standalone.py` — роут
  добавлен в `_STANDALONE_ALLOWED_OPERATIONS` (установочный пакет, не
  пользовательские данные — уместен и в standalone-формате).
- Проверка: dashboard-набор — 75 passed; полный suite см. в следующем
  прогоне (ветка feat/dashboard-download).
- Статус: наш патч (страница установки для команды; заменяет «скачай у
  администратора» на self-service во внутренней сети).

---

## 2026-12-22 — Удалены устаревшие README.en.md / README.zh-CN.md

- Единственный актуальный README форка — русская README.md (с d344f72);
  английская и китайская версии давно не обновлялись и расходились с
  реальностью (client-side all-AI, MCP, инструкции установки).
- `README.md`: убрана строка языкового переключателя ([简体中文] · [English] ·
  **Русский**) и мёртвые ссылки в сноске под лицензией; ссылка на оригинал
  апстрима (SkillNerds/xskill) сохранена.
- Оригиналы остаются в истории git и на GitHub апстрима; при необходимости
  версии восстанавливаются.
- Проверено: тестов и кода, ссылающихся на эти файлы, нет (grep по репо) —
  удаление безопасно.
- Статус: наш патч.

---

## 2026-12-22 — README.md актуализирован под состояние форка (0.7.30/0.7.31)

- Раздел «Форк: client-side all-AI»: ветка `feat/client-side-split` → **main**
  (ветка слита fast-forward); добавлена подсекция «MCP-сервер и избирательные
  навыки для OpenCode (0.7.30+)» — `xskill mcp --stdio`, permissions, endpoint
  чтения навыка, отсылки к wiki-страницам и разделу «Загрузка» дашборда.
- «Начало работы»: примечание, что PyPI-версия не содержит патчей форка
  (установка из main или wheel'ом из дашборда «Загрузка»).
- Дорожная карта: «Нативный MCP-серверный интерфейс» и «Web UI» отмечены
  выполненными в форке (0.7.30 / 0.7.31).
- Новости: добавлены записи форка `v0.7.19–0.7.28`, `v0.7.30` (MCP),
  `v0.7.31` («Загрузка»).
- Персистентность: Linux — `xskill start` (systemd --user; для WSL нужен
  `systemd=true`), macOS launchd ещё в разработке (было: «в работе» для обеих).
- Таблица агентов: OpenCode — поддержка схем БД v1+v2; в списке `/xskill-helper`
  явно упомянут OpenCode.
- Статус: наш патч.

---

## 2026-12-22 — Правило синхронизации инструкций по установке + вынос настоящего эндпоинта LiteLLM из публичных файлов

- Новый `AGENTS.md` в корне репозитория: правило — **при изменении работы
  клиентского приложения и/или правил установки обновлять в том же изменении
  инструкцию по загрузке**: раздел «Загрузка» дашборда (`pg-download` +
  `app.js`), wiki «Клиент» (62697122) / «Библиотека скилов» (62696762),
  секцию форка README.md, `FORK-CHANGELOG.md`. Внутри — триггеры, чеклист
  обновления, команды проверки, напоминания о политиках «zero external
  references» в index.html и пересборки Tailwind (BUILD.md).
- `index.html`: maintenance-комментарий над секцией «Загрузка» — куда идти
  при правке файла.
- Настоящий эндпоинт LiteLLM заменён на пример
  `https://litellm.example.com/v1` (реальный адрес убран из публичных
  файлов; с пометкой «эндпоинт выдаёт администратор») в: `README.md`,
  разделе «Загрузка» дашборда,
  `docs/dev-plan/client-side-all-ai-design.md` (2 места),
  `docs/dev-plan/client-side-split-design.md` — чтобы реальный адрес не
  попадал в публичный GitHub-репозиторий. egg-info не отслеживается git —
  пересоберётся при следующей сборке. Wiki-страницы приводятся в порядок
  тем же днём (раздел «Загрузка» дашборда и страницы обновляются по
  правилу AGENTS.md).
- Проверка: dashboard-тесты (frontend smoke / router / standalone) — зелёные.
- Статус: наш патч.

---

## 2026-12-22 — README и графика: формулировки под форк, русские SVG, удаление «китайских» ассетов

- `README.md`:
  - подпись «Автор форк-версии — модель qwen4»;
  - формулировки под форк: установка (wheel из раздела «Загрузка» дашборда /
    main-ветка вместо `pip install xskill`), архитектура (LLM-агенты на ПК
    клиентов, сервер — координатор без LLM-ключей, Ollama-эмбеддинги, MCP
    `xskill mcp --stdio`), командный режим (сервер-координатор + ИИ-задачи на
    клиентах), generate (выполняется клиентом через generate-jobs);
  - «Новости»: только декабрьские записи форка (0.7.19–0.7.28, 0.7.30, 0.7.31)
    + отсылка к FORK-CHANGELOG и истории апстрима; история релизов апстрима
    убрана;
  - сноска без упоминаний китайской/английской версий README.
- Графика (`docs/assets/`): 4 SVG переведены на русский точечными заменами текста
  с сохранением анимаций (animateMotion): `xs_multiplier` («Решил один —
  получили все.»), `xs_crosscontext`, `xs_silos_vs_collective`,
  `xs_architecture` (архитектура форка: конвейер clients-only, сервер
  координатор без LLM, Ollama, «Загрузка» и `mcp --stdio` в блоке CLI,
  opencode.db v1+v2). XML проверен парсером после правок.
- `header.png`: новый баннер, сгенерированный qwen-image-turbo (вордмарк
  «xskill», потоки сессий трёх ноутбуков → ядро дистилляции → карточки
  навыков; без прочего текста), обрезан до 16:9 (1024×576) из квадратного
  результата генерации; прежний апстрим-баннер — в истории git.
- Удалены осиротевшие «китайские» ассеты, на которые нет ссылок: `xs_*.zh.svg`
  (4 шт.) и `wechat-qr.jpg` (ссылались только удалённые README.en/zh-CN).
- Статус: наш патч.

---

## 2026-12-22 — Перевод skills/* на русский + актуализация под состояние форка

- `skills/using-xskill/` (SKILL.md + 3 references): английский → русский; исправлены
  утверждения, неверные для форка: установка из main-ветки/wheel вместо
  `pip install xskill` (PyPI — сток без патчей); team server — координатор **без
  LLM-ключей**, ИИ-стадии на клиентах (`client.yaml`); модель доверия (клиенты
  не доверяются только в части git); macOS launchd в разработке (Linux — `xskill start`
  /systemd); добавлены MCP-строка и раздел про OpenCode (`xskill mcp --stdio`,
  permissions навыков, AGENTS.md) и форк-ловушки (PyPI без патчей; ожидание
  серверных LLM-стадий в clients-only). Встроенный китайский промпт в
  rebuilding-skill-library.md переведён на русский; добавлены примечания про
  team-режим (на сервере нет LLM — rebuild лишь сбрасывает состояние) и про
  перезапуск клиентского демона после правки client.yaml.
- `skills/xskill-dev/SKILL.md`: китайский → русский; убраны мёртвые ссылки на машину
  апстрим-автора (`~/xskill/.venv`, `scratch/standalone-generate/...` —
  в форке отсутствуют); отмечено, что скрипт dump_schema не поставляется
  (воспроизвести через agno_factory). Утверждения сверены с кодом перед сохранением:
  `_wrap_with_context_mgmt` оборачивает только `model.invoke` (invoke_stream — лишь
  для внутреннего compact — ловушка стриминга реальна); ключ `enable_spill` существует.
- Frontmatter: description на русском; YAML провалидирован yaml.safe_load (двоеточие
  внутри значения теперь в кавычках).
- Проверка: CJK в skills/ — 0.
- Статус: наш патч.

---

## 2026-12-22 — Статус-хартбит клиентов → дашборд «Конвейер»

- Файлы:
  - `src/xskill/team/client/worker_stats.py` (новый): in-memory счётчики
    воркера (completed/failed/atoms за сегодня, список выполняемых задач,
    сброс при смене локальных суток);
  - `src/xskill/team/client/activity_reporter.py` (новый): `ActivityReporter` —
    тред демона, раз в ~10 c шлёт снапшот занятости воркеров на
    `POST /api/v1/team/client-activity`; best-effort (сеть упала / старый
    сервер без эндпоинта → тихий пропуск, debug-лог);
  - `src/xskill/team/client/splitter.py`, `edit_worker.py`,
    `cluster_worker.py`, `generate_worker.py`: метод `status_snapshot()` +
    учёт задач в воркер-циклах/tick (у splitter'а `_split_one` теперь
    возвращает число атомов);
  - `src/xskill/team/client/daemon.py`: TeamClient создаёт, запускает и
    останавливает `ActivityReporter` рядом с воркерами;
  - `src/xskill/team/shared/protocol.py`: модель `ClientActivityRequest`
    (+ эндпоинт в списке шапки модуля);
  - `src/xskill/team/server/client_activity.py` (новый): хранение последнего
    снапшота на клиента (`client_activity.db`, WAL), sanitize недоверенного
    payload'а (типы, лимиты, усечение строк, лишние ключи отбрасываются,
    16 КБ на снапшот);
  - `src/xskill/team/server/api.py`: эндпоинт `POST /client-activity`
    (auth `_auth` как у всех клиентских вызовов; 400 на невалидный payload);
  - `src/xskill/dashboard/pipeline_live.py`: `client_activity_snapshot()` —
    снапшоты + имена клиентов из ClientRegistry, offline-порог 90 c;
    ответ `pipeline/live` дополнен полем `client_activity`;
  - `src/xskill/dashboard/router.py`: публичный инстанс
    (`expose_sensitive=False`) скрывает id/метки выполняемых задач из
    снапшота (та же identity-категория, что atom_ids/trajs/skill_name);
  - `src/xskill/dashboard/static/app.js`: в колонку Split — дорожка «На
    клиентах» (карточки по клиентам: в работе/очередь/сегодня трасс и атомов,
    занятость cluster/edit/generate, последняя готовая задача, офлайн гаснет)
    + агрегат-пузырёк «Split на клиентах» в шапке; явный empty-state
    «клиенты не отчитываются», без выдуманных данных;
  - `tests/test_client_activity.py` (новый, 19 тестов): WorkerStats (счётчики,
    rollover суток, truncate), ActivityReporter (post/best-effort/поток),
    status_snapshot воркеров, sanitize, эндпоинт (401/403/200),
    pipeline_live (online/offline/имена), редация публичного инстанса.
- Суть: после перехода на clients-only (`ai_on_clients=true`, `ai_fallback=false`)
  серверные пулы Split/Cluster на дашборде «Конвейер» пусты by design и
  дашборд не показывал, что обработка вообще идёт. Клиентские демоны теперь
  репортят статус занятости воркеров (только счётчики и id задач, без
  контента сессий — совместимо с privacy denylist), и «Конвейер» показывает
  фактическую картину: кто из клиентов чем занят и сколько обработал за
  сутки. Совместимость в обе стороны: старый клиент на новом сервере →
  пустое состояние («клиенты не отчитываются»); новый клиент на старом
  сервере → тихий пропуск 404. Установка/конфиг не меняются (новых ключей
  `client.yaml` нет) → раздел «Загрузка» дашборда и процедура установки
  не требуют обновления.
- Проверка: `PYTHONPATH=src pytest tests/ -q --ignore=tests/live
  --ignore=tests/docker_e2e --ignore=tests/stress --ignore=tests/bdd` —
  3322 passed, 13 skipped.
- Выкладка в прод (2026-12-22): прод-сервер → 0.7.33
  (`llm=off (clients-only) embed=ok`, старый wheel 0.7.32 из `~/.xskill/whls`
  удалён), локальный клиент → 0.7.33 (`xskill-connect` перезапущен, в логе
  `activity-reporter: запущен (interval=10s)`). Сквозная проверка: на сервере
  появился `client_activity.db` с живой записью клиента (age 3–8 c), а
  `pipeline_live(None)` отдаёт дашборду `client: "<клиент>", offline: false,
  split: {enabled: true, workers: 2}` — карточка и агрегат-пузырёк на
  «Конвейере» работают. Остальные клиенты ПК команды обновятся автоматически
  (server_version 0.7.33 > текущих → скачают wheel → рестарт, ≤1 ч).
- Статус: наш патч.

---

## 2026-12-22 — CODE_OF_CONDUCT.md переписан под форк (на русском)

- Старый апстрим-текст (английский, база Speak Up! 2014 г.) заменён коротким
  кодексом поведения форка на русском: скоуп — пространства форка (репозиторий,
  wiki, рабочие чаты/встречи); базовые правила адаптированы (гостеприимство,
  уважение, бережные слова, конструктивные разногласия, «stop = stop»).
- Исправлены дефекты старого файла: две оборванные фразы с потерянными ссылками;
  скоуп «IRC / mailing lists / DSF events / SkillNerds» (следствие копипасты);
  личный email апстрим-мейнтейнера как канал жалоб.
- Канал сообщений о нарушениях и вопросов: GitHub issues репозитория форка
  (личный email мейнтейнера заменён на публичный канал по соображениям
  приватности). Добавлена атрибуция источников (Speak Up! / Contributor Covenant)
  и дата адаптации.
- Текст показан владельцу на утверждение перед коммитом (подтверждён).
- Статус: наш патч.

---

## 2026-12-22 — Синхронизация документации с хартбитом занятости клиентов (0.7.33)

- Функция и выкладка в прод уже зафиксированы в `c8b7b96` (feat(team): статус-
  хартбит клиентов → дашборд «Конвейер») и `c32e551` (запись о выкладке 0.7.33,
  прод-сервер + локальный клиент); сервер на 0.7.33 проверен по SSH.
- Пропуски, закрытые этим коммитом (правило AGENTS.md — документация синхронна):
  - `README.md` «Новости»: запись форка `v0.7.33` (хартбит → «Конвейер»);
  - wiki «Библиотека скилов» §6: bullet про дорожку «На клиентах» и offline-
    порог 90 с (вне репозитория, обновлено через MCP);
  - wiki «Клиент» §7: пометка, что демон репортит занятость автоматически
    (~10 с, best-effort), настройка не требуется (вне репозитория).
- `skills/*` и инструкции по установке не затрагиваются: новых ключей
  client.yaml нет (отмечено в сообщении самого коммита фичи).
- Статус: наш патч.

---

## 2026-12-22 — openspec/: пометка статуса (исторический архив)

- Добавлен `openspec/README.md`: папка — исторический архив OpenSpec-workflow
  апстрима; все три чейнджа реализованы, чекбоксы tasks.md не поддерживаются;
  активное планирование — docs/dev-plan/. Зафиксированы живые ссылки, которые
  нельзя рвать: спеки → тесты P2/P3 (SHALL-кликузы), mockups/tailwind.js →
  BUILD.md (пересборка CSS дашборда).
- `AGENTS.md`: строка в «Прочем», чтобы агенты не принимали openspec за
  активный workflow и не создавали там новых чейнджей.
- Статус: наш патч.

---

## 2026-12-22 — paper/: пометка статуса + вычистка артефактов сборки LaTeX

- Добавлен `paper/README.md`: `xskill_v4` — актуальная версия (ссылки README и
  wiki), v1–v3 — исторические; статья описывает базовый алгоритм апстрима,
  отличия форка — в README/FORK-CHANGELOG/wiki; пересборка требует LaTeX и
  NeurIPS-стилей из папки.
- Из репозитория удалены артефакты сборки LaTeX: `*.aux`, `*.log`, `*.out`
  всех четырёх версий (~150 КБ мусора с апстрима); `.tex`, `.pdf`, `figures/`
  и стили сохранены.
- Статус: наш патч.

---

## 2026-12-22 — .agents/skills/xskill-registry-db-first: перевод на русский + синхронизация схем

- SKILL.md и databases.md (проектный скилл из каталога `.agents/skills/`)
  переведены с китайского на русский; принципы не изменены (fs — источник правды,
  воркеры синхронизируют в базу, бизнес-чтения только через базу, ядро пишет
  напрямую).
- databases.md сверена с живыми схемами (прод-сервер + клиент):
  - в инвентарь добавлены БД `client_activity.db` (хартбит ≥ 0.7.33),
    `edit_jobs.db`, `cluster_jobs.db` (серверные очереди; клиенты ходят в них
    через REST, файлы живут в XSKILL_HOME сервера);
  - исправлены расхождения схем: `watch_dirs` (+source_scope_id), `llm_usage`
    (+13 колонок учёта расхода по задачам), `skill_prefs` (+side),
    `skills_catalog` (+content_sha), `skills_catalog_meta` (+generation);
  - добавлен список прочих таблиц registry.db (граф задач, дистилляция,
    грязные-флаги, слоты/настройки клиентов, учёт исполнения, происхождение
    скиллов) — честный инвентарь относительно 41 таблицы;
  - пояснения про расположение client_state.db и REST-взаимодействие клиента.
- Проверка: CJK в обоих файлах — 0; YAML-frontmatter валиден.
- Статус: наш патч.

---

## 2026-12-22 — docs/: чистка устаревшей документации (−47 файлов)

- Удалены разовые исторические записи о завершённой работе (всё восстанавливается
  из истории git): аудит старой ветки `8780-mock-vs-branch-diff.md`,
  `release-review-v0.6.25.md` (релиз давно позади — сейчас 0.7.33),
  `task-agent-splitting-redesign.md` (предложение заменено реализованным
  редизайном), `lint-baseline.md` (июльский снапшот; гейт не в CI),
  `acceptance/` (4 файла) + скриншоты `assets/dashboard-p1/` (7 png),
  `reports/` (5 отчётов прогонов), `research/related-work-survey.md`
  (майский обзор с отсутствующими входными отчётами).
- Удалены реализованные апстрим-планы/спеки: `plans/` (12) и `superpowers/` (8) —
  тот же статус, что у `openspec/` (архив, планирование в `docs/dev-plan/`).
- Из `dev-plan/` удалены заменённые артефакты: `ci-workflow-draft.yml`
  (живой CI — `.github/workflows/ci.yml`), `cross-platform-multi-agent-design.md`
  (матрица 3×3 реализована; поддерживаемый документ — `testing-strategy.md`,
  на него ссылается ci.yml), дубли генераторов фикстур
  (`codex-/opencode-fixture-generator.py`; авторитетные версии живут в
  `tests/fixtures/*/generate.py`, opencode-версия новее).
- Удалены неиспользуемые ассеты: `demo.gif` (README использует demo-v5),
  `architecture.svg` (README использует xs_architecture.svg).
- Починены ссылки на удалённое: докстринги `src/xskill/skill/{trigger_probe,
  description_opt}.py`, `skills/xskill-dev/SKILL.md`,
  `docs/{targeted-distillation,openearth-kernel}.md` и их ru-переводы,
  `docs/ecosystem/{CATALOG,codex,claude-code,opencode}.md` (ссылка на survey,
  которого нет в репозитории), README и docstring'и `tests/fixtures/*`,
  Makefile (комментарий про baseline).
- Сохранены: живые справочные доки (agent, deployment-mode,
  runtime-data-structure, thresholds, northbound-api, dashboard-metrics,
  task-graph-runtime, targeted-distillation, openearth-kernel, диаграммы
  классов/UML), `adr/`, `ecosystem/`, `auto-update-audit.md` (на него ссылается
  регрессионный тест `tests/test_team_client_updater.py`), актуальные
  dev-plan'ы форка + adapter-research/testing-strategy, переводы `ru/`.
- Проверка: битых md-ссылок по репозиторию — 0; py_compile правленых модулей OK.
- Статус: наш патч.

---

## 2026-12-22 — docs/ru/: полная русская документация (17 новых переводов)

- Переведены на русский все оставшиеся не-русские документы `docs/` по сложившейся
  конвенции (оригиналы не меняются; переводы в `docs/ru/` с зеркальной структурой
  и спецшапкой «Перевод … (оригинал: …)»):
  - основные: `agent.md`, `deployment-mode.md` (с английского),
    `auto-update-audit.md`, `task-graph-runtime.md`;
  - ADR: `adr/0001` (самодельный token bucket вместо LiteLLM),
    `adr/0002` (Logical Task / Task Attempt поверх Atom);
  - экосистемы: `CATALOG.md` + 8 документов (claude-code, codex, gemini-cli,
    hermes, openclaw, openclaw-install-fix, opencode, trae);
  - dev-plan: `testing-strategy.md`, `adapter-research.md`.
- Переписан индекс `docs/ru/README.md`: секции «Основные документы / ADR /
  Экосистемы агентов / Планирование разработки (форк)»; добавлены два отсутствовавших
  в индексе русскоязычных dev-plan'ов форка (client-side-split-design,
  client-side-edit-jobs-design).
- Вычищены китайские фрагменты из шапок шести существующих переводов
  («机器翻译可能不完美» → русский текст) и из заголовка `northbound-api.md`.
- Сознательно не переводились: исходники диаграмм (`.puml`/`.mmd`) и ассеты — это
  код/графика; китайские примеры внутри code-блоков (вывод CLI, sample-данные
  траекторий, аргументы команд) сохранены дословно как иллюстративный материал.
- Проверка: CJK-скан всего `docs/ru/` — чисто (кроме намеренных примеров в
  code-блоках); структура каждого перевода против оригинала (заголовки /
  code-fence'и / строки таблиц) — 1:1; битых md-ссылок по репозиторию — 0.
- Статус: наш патч.

---

## 2026-12-22 — docs/: русский — основной язык документации (оригиналы заменены переводами)

- По решению команды `docs/` становится одноязычно-русским: 23 перевода из
  `docs/ru/` заменили китайские/английские оригиналы на их местах
  (структура `adr/`, `ecosystem/`, `dev-plan/` сохранена — ссылки не сломались);
  `docs/ru/` и двуязычный индекс удалены.
- Шапки «Перевод с … (оригинал: …)» убраны — оригиналов в дереве больше нет
  (остаются в истории git).
- Починены глубинные ссылки в `dev-plan/adapter-research.md`
  (`../../ecosystem/` → `../ecosystem/`).
- Сознательно не переводились и остались как были: исходники диаграмм
  (`.puml`/`.mmd`, `trajectory-class-diagram.md` — почти сплошной mermaid-код)
  и ассеты; китайские примеры внутри code-блоков (вывод CLI, sample-данные
  траекторий, аргументы команд) сохранены дословно.
- Проверка: битых md-ссылок — 0; CJK-скан staged diff — 0 (оставшийся CJK в
  `docs/` — идентичные строки внутри code-блоков); ссылок на `docs/ru/` вне
  исторических записей журнала нет.
- Статус: наш патч.

---

## 2026-12-22 — Дашборд «Конвейер»: клиентские задачи слиты в основные ленты

- Клиентские задачи трёх колонок (Split / SkillEditAgent / Cluster) рендерятся
  теперь в основных лентах «В работе» / «в очереди» с атрибутикой клиента под
  каждой записью (клиент, владелец, состояние, попытки, ветка, ошибка) — без
  отдельных реек под футером (pmClientActivityLane / pmClientEditLane /
  pmClientClusterLane удалены).
- Клиентские карточки кликабельны (`data-pm-cjob="kind:job_id"` /
  `split:client_id:job_id`); выбор ключуется job_id (стабилен между опросами,
  в отличие от индекса слота); повторный клик снимает выбор.
- В нижнем drawer'е ветка клиентской задачи: атрибуты очереди + явная заметка
  «журнал остаётся на машине клиента и на сервер не передаётся» (никаких
  fallback'ов: серверных журналов клиентских задач нет по построению). Задача
  исчезла из снапшота → «завершена» и сброс выбора.
- Счётчики колонок: «В работе N · на клиентах M», очередь «· ждут клиента K»;
  компактная сводная строка под колонкой сохранена (онлайн/офлайн, счётчики
  «сегодня»). Pending split остаётся только счётчиком (хартбит не несёт id) —
  отражён в сводке.
- Источники данных не менялись (pipeline/live: edit_jobs.db, cluster_jobs.db,
  client_activity.db); публичный режим сохраняет вырезание identity-полей —
  карточки деградируют до job_id/счётчиков штатно.
- Проверка: node --check OK; добавлены тесты в
  tests/test_dashboard_frontend_smoke.py (статика + поведение node-VM
  pmClientLaneData / pmFindClientJob / pmRenderClientJobDrawer) — 22/22
  дашбордных; полный прогон 3324 passed, 13 skipped, 0 failed; живая проверка UI в
  headless Chrome против мок-API: записи в основных лентах, клик → drawer с
  атрибутами, toggle-off, старых реек нет, счётчик «В работе 0 · на клиентах 1».
- Статус: наш патч.

---

## 2026-12-22 — Выкладка в прод (прод-сервер → 0.7.34)

- Сервер: установка из git main с `SETUPTOOLS_SCM_PRETEND_VERSION=0.7.34`
  (`pip install --force-reinstall --no-deps`), старый wheel 0.7.33 удалён из
  `~/.xskill/whls`, `xskill-server.service` перезапущен (active).
- В релиз вошли: клиентские задачи в основных лентах «Конвейера» + клик →
  drawer (`c21a6fb`), чистка и переводы документации (`8aa9062`, `01d2806`,
  `13488bf`), `.agents/skills/xskill-registry-db-first` (`83c78f2`).
- Проверка: раздающийся `/app.js` содержит `data-pm-cjob` (3 совпадения —
  новый фронтенд); `/api/v1/dashboard/pipeline/live` → 200; роут
  `/api/v1/dashboard/download/wheel` лениво собрал и отдал
  `xskill-0.7.34-py3-none-any.whl` (закэширован в whls, 1.2 МБ).
- Локальный клиент → 0.7.34: `xskill-connect` перезапущен, в логе
  `activity-reporter: запущен (interval=10s)` и `reconciled 76 skills`;
  на сервере обновлён `client_activity.db` (живая запись клиента).
  Остальные клиенты ПК команды обновятся автоматически (server_version
  0.7.34 > текущих → скачают wheel → рестарт, ≤1 ч).
- README «Новости»: запись форка v0.7.34 (дашборд). Wiki не затрагивается —
  настройка клиента и библиотека скилов не менялись.
- Статус: наш патч.

---

## 2026-12-22 — Безопасность: вычистка идентификаторов из md-файлов

- По просьбе владельца из всех md удалены идентификаторы, которые могли бы
  помочь злоумышленникам (значения нигде не дублируются — только описания):
  - hostname продакшн-сервера и его FQDN во внутреннем домене → «прод-сервер» /
    `<прод-сервер>` (адреса в URL-примерах заменены на плейсхолдеры);
  - логин мейнтейнера и персональные home-пути → «клиент», `~/`, `<user>`;
  - адрес внутренней wiki → «внутренняя wiki» (идентификаторы страниц сохранены);
  - личный email мейнтейнера → публичный канал GitHub issues форка
    (CODE_OF_CONDUCT + запись журнала о замене канала).
- Файлы: AGENTS.md, README.md, FORK-CHANGELOG.md, CODE_OF_CONDUCT.md,
  docs/dev-plan/client-side-all-ai-design.md, docs/dev-plan/mcp-integration-roadmap.md.
- Оставлены после проверки как безвредные: обобщённые пути-примеры
  (/home/user, /Users/admin в документации сторонних агентов), метки раннеров CI
  (ubuntu-latest), loopback-адреса (127.0.0.1, 0.0.0.0), плейсхолдер
  litellm.example.com (вынесен из публичных файлов ранее), синтетический
  пример client_id в northbound-api, публичный адрес github-форка.
- Вне md (вне заданного скоупа, доложено владельцу, ждёт решения): страница
  «Загрузка» дашборда (index.html) — функциональные инструкции установки с
  адресом сервера и логином поддержки; EXT_LINKS в app.js — адреса внутренней
  wiki; ©-строка LICENSE — публичный никнейм.
- Проверка: скан всех отслеживаемых md маркерами (hostname, логины, внутренние
  домены, публичные IP, email, токены, conn-string, ssh-строки) — ноль реальных
  вхождений; грамматика замен просмотрена построчно.
- Статус: наш патч.

---

## 2026-12-22 — Китайские комментарии src/ и scripts/ переведены на русский (~2370 строк)

- Переведены все китайские комментарии в коде: 116 .py-файлов src/xskill/** и
  scripts/**, а также app.js (105 строк), index.html (19 HTML/CSS-комментариев),
  tailwind.config.js, tw.in.css и 3 shell-скрипта (relocate_xskill.sh,
  capture_openclaw_fixture/run.sh, run_capture.sh). Итого 123 файла, 2374
  строки заменены 1:1 — код не затронут.
- Ход: 7 параллельных воркеров по модулям (pipeline; api+core+canary+cli+config;
  agents; skill+recommend; team+utils; dashboard+ecosystems; scripts);
  терминология выровнена по уже существующим русским комментариям (траектория,
  атом, навык, дистилляция, хартбит, аренда, слот, пул, конвейер, canary…).
- Сознательно не тронуто: docstrings, строковые литералы (LLM-промпты, сообщения
  логов, UI-текст, ошибки), regex-литералы с китайскими словами для поиска по
  логам (данные), JSON-фикстуры, *.md (проза, не комментарии). Остаточный объём
  CJK (~7000 строк в docstrings/строках) — отдельная задача по отдельному
  согласованию.
- Верификация (независимая, против git HEAD, без доверия самопроверкам
  воркеров):
  - токено-эквивалентность: поток токенов без COMMENT у всех 116 .py байт-в-байт
    идентичен оригиналу; число строк 1:1;
  - app.js/index.html: изменённые строки отличаются только комментарной частью
    (код-префиксы до // идентичны; index.html — только комментарии);
    node --check и bash -n OK;
  - CJK в комментариях — 0 (tokenize-скан); 3 CJK-строки в добавленных — data-
    строки с русскими хвостовыми комментариями в gen_cases_v2.py (легитимно);
  - смешения письменностей в комментариях — 0 (timeout=жёсткий, k=2(…),
    O(пользователей²) проверены и признаны легитимными формами);
  - полный набор тестов: 3324 passed, 13 skipped, 0 failed (4:09).
- У одного воркера промежуточный баг скрипта применения был откатан из бэкапов в
  процессе; финальное состояние пересобрано и подтверждено независимой
  верификацией против HEAD.
- Статус: наш патч (локализация комментариев под русскоязычную команду).

---

## 2026-12-22 — Безопасность, часть 2: рантайм-инъекция адресов на странице «Загрузка» + чистка фикстур тестов

- Продолжение скраба md (предыдущая запись): внутренние адреса остались в
  раздаваемых файлах дашборда — `index.html` (адрес сервера ×3, логин поддержки)
  и `app.js` (EXT_LINKS: адреса внутренней wiki ×2). Захардкожены убраны,
  функциональность страницы сохранена через рантайм-инъекцию:
  - `__XSKILL_SERVER_HOST__` (index.html) — роутер подставляет Host-заголовок
    запроса (nginx сохраняет `$host`); строгая валидация
    `^[A-Za-z0-9.-]+(:\d+)?$` + лимит длины, при невалидном значении —
    плейсхолдер «<хост-дашборда>» (защита от host-header injection);
  - `__XSKILL_WIKI_BASE__` (app.js) — подставляется из нового необязательного
    ключа серверного config.yaml `dashboard.docs_wiki_base` (валидация
    http(s)-URL, json.dumps в JS-контекст); если ключ не задан — пустая строка,
    ссылки wiki деградируют в текст с подсказкой (href снят, title — где
    настраивается);
  - контакт поддержки на странице → «через GitHub issues репозитория форка»
    (консистентно с CODE_OF_CONDUCT);
  - maintenance-комментарий секции «Загрузка» в index.html дополнён описанием
    токенов.
- Новый ключ серверного конфига (НЕ client.yaml): `dashboard.docs_wiki_base` —
  чтобы wiki-ссылки боевого дашборда работали, добавить при следующей выкладке.
- Фикстуры тестов: логин мейнтейнера (10 вхождений в 5 файлах:
  test_client_activity, test_client_generate_worker, test_cluster_jobs,
  test_generate_jobs, test_mcp_tools) заменён на синтетический «alice».
- Сохранены сознательно (публичная идентичность, не внутренняя информация):
  © akranov87 в LICENSE и публичные ссылки github-форка в README/app.js/
  index.html.
- Проверка: новый тест `test_download_page_runtime_injection` (инъекция Host,
  невалидный Host → плейсхолдер, wiki-база: не задана → '', валидна → URL,
  невалидна → ''); 23/23 дашбордных; 77/77 затронутых тест-файлов фикстур;
  node --check app.js до и после подстановки токена; полный набор — см. коммит.
- Статус: наш патч.

---

## 2026-12-22 — Выкладка в прод (прод-сервер → 0.7.35)

- Сервер: установка из git main с `SETUPTOOLS_SCM_PRETEND_VERSION=0.7.35`,
  старый wheel 0.7.34 удалён из `~/.xskill/whls`, `xskill-server.service`
  перезапущен (active).
- Перед апгрейдом в серверный config.yaml добавлен необязательный ключ
  `dashboard.docs_wiki_base` (база wiki для ссылок страницы «Загрузка»;
  бэкап конфига — `/tmp/config.yaml.bak-0.7.35`). Старый код ключ игнорирует —
  порядок безопасный.
- В релиз вошли: рантайм-инъекция адресов страницы «Загрузка» (`37abc06`),
  чистка фикстур тестов (`0911862`), перевод комментариев (`7af40c2`),
  скраб md (`6288106`).
- Проверка: в статике пакета только токены — ноль внутренних адресов; прямой
  доступ (:8000) и через nginx (`/xskill/`, Host сохраняется): `/` и `/app.js`
  отдают подставленные значения (адрес сервера из Host-заголовка, wiki-база из
  конфига), `pipeline/live` → 200, `download/wheel` отдаёт
  `xskill-0.7.35-py3-none-any.whl`; локальный клиент → 0.7.35 (`xskill-connect`
  перезапущен, activity-reporter живой, team client running). Остальные клиенты
  ПК команды обновятся автоматически (≤1 ч).
- README «Новости»: запись форка v0.7.35.
- Статус: наш патч.

---

## 2026-12-22 — Баг: остановленный клиент показывался «в сети» на «Пользователях и профилях» (исправлено, 0.7.36)

- Симптом (сообщение владельца): локальный клиент остановлен, а на дашборде у
  него статус «В сети».
- Причина: `explore.users_status()` определял онлайн только по `last_seen` из
  team_clients.db в окне 600 с. `last_seen` обновляется редко (по sync-итогам)
  и после штатной остановки остаётся «свежим» до 10 минут, тогда как источник
  правды о присутствии — хартбит активности (client_activity.db, раз в ~10 с;
  на «Конвейере» уже используется порог 90 с).
- Исправление: онлайн = свежесть хартбита (порог CLIENT_ACTIVITY_OFFLINE_AFTER =
  90 с, общая константа с pipeline_live); `last_seen` — только fallback для
  клиентов без строки хартбита (версии старше 0.7.33 / репортёр выключен).
  В ответ добавлены поля `heartbeat_age_s` и `last_activity`; колонка
  «Последняя активность» показывает время хартбита (точнее last_seen);
  у статуса — tooltip с возрастом хартбита (или явной пометкой, что хартбитов нет).
- Тесты: `test_users_status_online_by_heartbeat` (свежий хартбит → онлайн;
  устаревший хартбит + свежий last_seen → офлайн, тот самый баг; нет строки
  хартбита → fallback); прежний fallback-тест не изменился и прошёл;
  дашбордные тесты 39/39.
- Верификация на реальных данных (копии серверных БД, новый код): клиент
  владельца (остановлен в 16:32) → offline, возраст хартбита 466 с; второй
  клиент команды → online, 6 с. До исправления первое состояние выглядело бы
  «онлайн» (466 с < 600-с окна).
- Дочистка журнала: в исторических записях оставались логин и hostname машины
  коллеги (4 места) — заменены нейтральными формулировками; паттерны скана
  расширены (логины вида «буква-фамилия», hostname-маркеры).
- Статус: наш патч.

---

## 2026-12-22 — Выкладка в прод (прод-сервер → 0.7.36)

- Сервер: установка из git main с `SETUPTOOLS_SCM_PRETEND_VERSION=0.7.36`,
  wheel 0.7.35 удалён из кэша, `xskill-server.service` перезапущен (active).
- Живая проверка после выкладки: `users/status` → остановленный клиент
  владельца **offline** (хартбит 857 с назад), активный клиент команды
  online (3 с); раздающийся app.js содержит новую логику статуса;
  `pipeline/live` → 200 (регрессий нет).
- Локальный клиент: пакет обновлён до 0.7.36; `xskill-connect` НЕ поднимался
  (остановлен намеренно владельцем для проверки статуса) — при запуске
  сразу пойдёт новая версия.
- Статус: наш патч.

---

## Как вести журнал

1. Любая правка → отдельный подробный коммит + запись выше (до или после коммита).
2. После merge апстрима — отметить, какие наши патчи уже приняты upstream,
   и удалить их из локального site-packages при следующем обновлении pip.
3. Перед пушем в origin — убедиться, что журнал актуален.