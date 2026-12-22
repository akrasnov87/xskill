# openspec/ — исторический архив spec-driven предложений

В папке proposals **OpenSpec-workflow** апстрим-проекта (SkillNerds/xskill):
spec-driven разработка для AI-агентов. На каждый чейндж фичи — `proposal.md`
(зачем и что), `design.md` (как), `tasks.md` (чек-лист шагов), дельты
спецификаций (`specs/`, SHALL-кликузы) и мокапы (`mockups/`).

## Статус

- **Не активный workflow.** Все три чейнджа (`dashboard-console-redesign`,
  `skill-recommend-engine`, `recommend-version-assignment`) уже реализованы в
  коде; чекбоксы в `tasks.md` не поддерживаются и могут быть неполными.
- Активное планирование форка живёт в [`docs/dev-plan/`](../docs/dev-plan/),
  журнал изменений — в [`FORK-CHANGELOG.md`](../FORK-CHANGELOG.md).
- Папка сохранена как архив дизайн-решений: спеки используются как источник
  требований тестами (`tests/test_dashboard_console_p2.py`,
  `tests/test_dashboard_p3.py` — SHALL-кликузы), а мокап
  `dashboard-console-redesign/mockups/tailwind.js` задействован в
  `src/xskill/dashboard/static/BUILD.md` при пересборке CSS дашборда. Не
  удалять, не проверив эти ссылки.
- Новые чейнджи здесь не создавать: дизайн-документы новых доработок — в
  `docs/dev-plan/`.
