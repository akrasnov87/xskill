# AGENTS.md — правила работы с репозиторием xskill (форк)

Форк: <https://github.com/akrasnov87/xskill> (апстрим — SkillNerds/xskill).
Каноническая ветка разработки — **`main`** (ветки фичей сливаются в неё
fast-forward'ем). Журнал отличий от апстрима — `FORK-CHANGELOG.md`;
правила ведения журнала — в его конце («Как вести журнал»).

## Правило: синхронизация инструкций по установке и настройке клиента

**Если изменение проекта затрагивает работу клиентского приложения и/или
правила установки — в том же изменении обнови инструкцию по загрузке.**

Триггеры (примеры изменений, требующих обновления инструкций):

* новые версии пакета, смена/переименование веток установки;
* процедура `xskill connect` / подключения к team server / фоновых служб;
* структура или смысл `~/.xskill/client.yaml` (секции, ключи, лимиты);
* интеграция с агентами: MCP-сервер (`xskill mcp --stdio`), конфиги OpenCode
  (`mcp.servers`, `permissions` навыков, `AGENTS.md` агента), список
  поддерживаемых harness'ов;
* режимы приватности, правила обновления/отката, требования к окружению.

Что обновлять (полный чеклист):

1. **Раздел «Загрузка» дашборда** — `src/xskill/dashboard/static/index.html`
   (секция `pg-download`) и при необходимости `src/xskill/dashboard/static/app.js`
   (внешние ссылки `EXT_LINKS`, wheel-кнопка). Колесо обозрения: wheel
   отдаётся роутом `GET /api/v1/dashboard/download/wheel`
   (`src/xskill/dashboard/router.py`) автоматически — версия подтягивается
   из установленного пакета, править не нужно.
2. **Wiki команды (Confluence, space Mobile):**
   «Клиент» (pageId=62697122) — пошаговая настройка; «Библиотека скилов»
   (pageId=62696762) — разделы установки и подключения. Адрес wiki внутренний
   (у мейнтейнера; в репозитории не указывается из соображений безопасности).
3. **README.md** — секция «Форк: client-side all-AI» (и подсекция MCP),
   если изменение меняет состав стадий/архитектуру или способ установки.
4. **FORK-CHANGELOG.md** — запись об изменении (вместе с пунктами выше).

Проверка после правок раздела «Загрузка»:

```bash
PYTHONPATH=src python -m pytest \
  tests/test_dashboard_frontend_smoke.py \
  tests/test_dashboard_router.py \
  tests/test_dashboard_standalone.py -q
```

Помни: в `index.html` запрещены внешние `href="http…"` (политика
«zero external references», см. smoke-тест) — внешние URL проставляются
в `app.js` (`EXT_LINKS`); новые Tailwind-классы в секции использовать
нельзя без пересборки CSS (см. `src/xskill/dashboard/static/BUILD.md`) —
предпочитай уже скомпилированные.

## Прочее

* Тесты: `PYTHONPATH=src python -m pytest tests/ -q --ignore=tests/live
  --ignore=tests/docker_e2e --ignore=tests/stress --ignore=tests/bdd`.
* Версия пакета растёт при каждой выкладке (`SETUPTOOLS_SCM_PRETEND_VERSION`
  при установке из git); кэш wheel на сервере (`~/.xskill/whls`) ключуется
  по версии — старый wheel удалять. Выкладка сервера/клиентов — по
  инструкции команды (wiki «Библиотека скилов», раздел выкладки).
* Продакшн-сервер: внутренний hostname в репозитории не указывается; systemd
  user `xskill-server.service`, nginx-префикс `/xskill`; клиентский демон —
  `xskill-connect.service`.
* `openspec/` — исторический архив spec-driven-предложений апстрима (все
  чейнджи реализованы); не активный workflow — планирование в `docs/dev-plan/`.
