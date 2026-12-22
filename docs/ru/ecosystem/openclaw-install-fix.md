> 🌐 Перевод с китайского (оригинал: [openclaw-install-fix.md](../../ecosystem/openclaw-install-fix.md)). Машинный перевод может быть неточным; при расхождениях верьте оригиналу.

# Детализированный план: openclaw использует copy вместо symlink

## Предыстория

Доказательства, полученные при настоящем e2e: на уровне `agents-skills-personal` openclaw выполняет проверку безопасности symlink'ов на escape-root (разрешённый realpath обязан оставаться внутри `~/.agents/skills/`).
Текущая установка xskill создаёт ссылку на `~/.xskill/skill/<name>`, она уходит за корень → openclaw просто пропускает.

Старый e2e (на fixture'ах) этого не обнаружил, потому что настоящий процесс openclaw вообще не запускался — проверялось только
`~/.agents/skills/<name>/SKILL.md exists`, но не задавался вопрос «openclaw действительно это видит?».

## Идея

Не трогаем CC / Codex / OpenCode (они продолжают использовать symlink, всё работает). **Только для openclaw**
переходим на copy. Цена — со стороны openclaw теряется live-update и автоматическая обратная синхронизация ручных правок пользователя,
но обе вещи можно подстраховать иными способами, ниже разобрано отдельно.

---

## Изменение install_to_openclaw

`install_to_openclaw(skill_path, target_root, side)` выполняет copytree напрямую, не проходя
трёхступенчатый symlink-first fallback через `_install_skill_into`. Процесс:

1. По side определяется исходный каталог (main=`<skill_path>`, staging=`<skill_path>/../.canary/<name>/`)
2. Если target уже существует — symlink / файл / каталог удаляются через unlink/rmtree
3. `shutil.copytree(src, dest)` — target становится настоящим каталогом, а не symlink'ом
4. В target записывается `.xskill-install-meta.json` с фиксацией `{source_sha, side,
   installed_at}`, чтобы позже при canary flip можно было определить «какая версия сейчас установлена»
   и не делать слепой re-copy каждый раз

Почему не переиспользуем ветку `install_fallback.copy`: тот fallback — запасной путь, срабатывающий
**только при сбое** symlink/junction, а здесь copy выбранный **осознанно**. Семантика другая, а логика — это всего лишь
shutil.copytree + запись метаданных, отдельная реализация понятнее.

## Как проходит canary в режиме standalone

Сейчас canary в standalone — это `pick_side(traj_id, skill_name, probability)`, хеш-разбиение,
по сути ответ «эта сессия попадает в main или staging». На стороне CC
CCSessionIngester решает это при старте каждой сессии + переключает symlink. Переключение symlink'а
занимает константное время, поэтому частые flip'ы бесплатны.

Для openclaw symlink переключить нельзя — как тогда делать flip?

Момент триггера copy-overwrite выбирается **«перед стартом сессии»**:

- xskill заводит для openclaw OCSessionIngester (либо просто добавляет hook в `_loop`
  существующего `JsonlIngester(OPENCLAW_SPEC)`)
- На каждом цикле poll сканируется `~/.openclaw/agents/<agent>/sessions/`; для каждого **впервые появляющегося**
  `.trajectory.jsonl` (то есть новой сессии) выполняется pick_side, чтобы решить, какой
  side эта сессия должна видеть
- Сравнивается с последним установленным side из install_history; если изменился → copy-overwrite
- Примечание: snapshot skill у openclaw фиксируется на старте сессии, поэтому строго говоря
  наш «flip» готовится для **следующей** сессии и не влияет на текущую запущенную сессию.
  Это отличается от CC (в CC внутри одной сессии hot reload по триггеру watcher'а тоже может показать новый
  skill). Достаточно задокументировать.

Переиспользуем шаблон install_history: после каждого copy дописывается запись `{skill, side, sha,
installed_at, agent="openclaw"}` — точь-в-точь как у CC сейчас.

Граница: copy — операция недешёвая (десятки КБ ~ сотни КБ), часто её триггерить не стоит. Решение
«изменился ли side» принимается сравнением последней записи install_history с текущим результатом pick_side; при совпадении
— no-op, без слепого copy.

## Как проходит canary в режиме team

Текущее состояние team-режима:

- server по хешу client_id определяет, какой side / sha видит каждый пользователь, и толкает manifest клиенту
- client TeamClient daemon тянет bundle → reconcile_skill_side → checkout до целевого
  sha → вызывает `on_changed(repo_dir)` → `_install_to_ecosystems(repo_dir)`, устанавливая во все
  экосистемы

То есть в team-режиме **клиент больше сам не выбирает side** — server уже «раскрыл карты», содержимое
working tree — это та версия, которую пользователь должен видеть в данный момент. Каждый раз, когда server решает переключить (изменился
bucket пользователя / staging продвинут в main), server толкает новый manifest, клиент тянет bundle, делает checkout
нового sha и переустанавливает.

Для openclaw: если `_install_to_ecosystems` вызывает новую версию `install_to_openclaw`
(то есть copy, а не symlink), вся team-цепочка **заработает автоматически** — каждый раз server толкает переключение →
клиент делает checkout → copytree в `~/.agents/skills/`, и openclaw в следующей сессии видит
новую версию.

Team-режиму не нужна отдельная логика «окон времени», потому что team server уже решил за каждого пользователя
текущий side.

## Что делать с ручными правками пользователя

В режиме copy пользователь может править в двух местах:
- `~/.xskill/skill/<name>/` (исходный репозиторий) — штатный absorb уже это обрабатывает
- `~/.agents/skills/<name>/` (копия target для openclaw) — сейчас не обрабатывается, нужно сделать

**Не заводим новый механизм, достаточно добавить мост обратной синхронизации target→source**: пусть правки пользователя
в target сначала вливаются обратно в source, после чего штатные цепочки absorb (standalone) / push-edit (team)
смогут поглотить их как обычные изменения исходного репозитория.

### Обнаружение правок пользователя в target

Текущий цикл watcher'а уже сканирует `~/.xskill/skill/<name>/`. Добавляем участок сканирования
target'ов openclaw:

Каждый цикл poll:
1. Выписываем все skill на этой машине, установленные в openclaw (берём из install_history те, где
   agent="openclaw" и последнее action — "install")
2. Для каждого target (`~/.agents/skills/<name>/`) рекурсивно ищем самый свежий mtime — пропуская
   `.xskill-install-meta.json`, `README.openclaw.md`, `.git/` (хотя в target
   не должно быть .git, пропускаем на всякий случай)
3. Сравниваем с `installed_at`, зафиксированным в target/`.xskill-install-meta.json`

Если самый свежий mtime в target > installed_at + 3 мин (пользователь не трогал файлы 3 минуты,
совпадает с окном затишья absorb на стороне source), запускаем обратную синхронизацию.

### Операция обратной синхронизации

Обратная синхронизация — это копирование содержимого target обратно в source, после чего идёт штатный absorb:

1. **Захват лока source** (`skill_repo_lock(repo_dir)`) — та же самая
   лока, что и у absorb в CC, чтобы не столкнуться с canary flip / cluster init
2. Сравнение каждого файла source и target
   - Есть в target, нет в source → source создаётся заново
   - Есть в target и в source, но содержимое различается → source перезаписывается
   - Нет в target, есть в source (не служебные файлы xskill вроде `.git/`) → в source удаляется
3. Пропускаемые служебные файлы xskill: `.xskill-install-meta.json`, `README.openclaw.md` —
   они кладутся при установке и не относятся к самому skill
4. mtime target (самого свежего файла) также синхронизируется в `<source>/.xskill-meta-dest-mtime`
   (либо просто трогаем одноимённый файл в source), чтобы mtime source выглядел так,
   «будто пользователь только что закончил править» — тогда сработает обнаружение 3-минутного
   окна затишья штатного absorb
5. Освобождение лока

После обратной синхронизации watcher на следующем цикле сам увидит новый mtime в source → пойдёт штатный absorb (standalone)
или push_user_edits (team). Сторону target не трогаем — при следующем canary flip или следующей установке
она естественно будет перезалита из обновлённого source.

### Граница: одновременное правление source и target

Теоретически пользователь может править обе стороны одновременно. Простая стратегия:

- Если в source тоже есть несинхронизированные правки (mtime > время последнего commit и до текущего момента ≥ 3 мин)
  **и** в target тоже есть правки → смотрим, у какой стороны mtime свежее, побеждает более новое
- Пишем warning в лог, чтобы пользователь знал о состоявшемся слиянии при конфликте

Ручной UI для разрешения конфликтов не вводим — это corner case; арбитраж по mtime несовершенен, но достаточен.

### Граница: canary flip наткнулся на правки пользователя в target

Canary flip хочет сделать copy-overwrite target, но в target есть несинхронизированные правки пользователя → сначала
обратная синхронизация, потом flip. Порядок:

```
Триггер flip
  → захват лока source
  → проверка: есть ли в target несинхронизированные изменения
      yes: сначала reverse-copy в source, трогаем mtime source → освобождаем лока и возвращаемся
           absorb штатно отработает на следующем poll'е watcher'а
           этот flip пропускаем (пускай absorb сначала поглотит изменения, flip рассмотрим в следующий раз)
      no:  обычный copytree нового side → target
  → освобождение лока
```

Так гарантируется, что правки пользователя не будут молча проглочены.

### Team-режим

Team-клиент использует ту же логику, что и standalone — «source» обратной синхронизации
в team-режиме — это working copy клиента (тот же путь `~/.xskill/skill/<name>/`). После
обратной синхронизации в working copy есть изменения → следующий `push_user_edits` естественно отправит их
в ветку `user-staging/<client_id>`. В team-цепочке — нулевые дополнительные изменения.

### Ключевые изменения в файлах

- В `src/xskill/agents/user_edit_absorb_agent.py` добавить новую функцию
  `reverse_sync_openclaw_dest(dest, source) -> bool`, реализующую обратную синхронизацию (возврат
  True означает, что изменения действительно были синхронизированы обратно)
- В цикле poll файла `src/xskill/watcher.py`, перед сканированием `~/.xskill/skill/`, сначала сканировать
  все установленные для openclaw skill в `~/.agents/skills/` и при необходимости вызывать
  `reverse_sync_openclaw_dest`
- В `install_to_openclaw` файла `src/xskill/ecosystems.py` перед copytree вызывать
  `reverse_sync_openclaw_dest`, чтобы flip не проглатывал изменения

## Список точек изменения

1. `src/xskill/ecosystems.py`
   - Переписать `install_to_openclaw`: больше не ходить через `_install_skill_into`, реализовать copy самостоятельно
   - Перед copy сначала вызывать `reverse_sync_openclaw_dest` (чтобы не проглотить правки пользователя)
   - При записи target класть `.xskill-install-meta.json` (фиксировать source_sha / side / installed_at)

2. `src/xskill/ecosystems.py` (тот же файл, часть JsonlIngester)
   - Добавить в JsonlIngester опциональный hook для canary flip в режиме standalone:
     появление нового файла сессии → pick_side → сравнение с install_history → вызов
     `install_to_openclaw(side=new_side)` для триггера copy (внутри уже включена защита обратной синхронизации)

3. `src/xskill/agents/user_edit_absorb_agent.py`
   - Новая `reverse_sync_openclaw_dest(dest_dir, source_dir) -> bool`: сканирует mtime target,
     обнаружив правки пользователя → захватывает лока source → вливает обратно в source → трогает source, чтобы watcher
     увидел на следующем цикле → возвращает True
   - Пропускать `.xskill-install-meta.json` / `README.openclaw.md` / `.git/`

4. `src/xskill/watcher.py`
   - В начале poll loop добавить участок: сканировать в install_history skill'ы с agent="openclaw",
     для каждого target вызывать `reverse_sync_openclaw_dest`. Этот шаг обязан выполняться до штатного
     «сканирования source с проверкой mtime для триггера absorb» (чтобы mtime source после обратной синхронизации
     был замечен в том же цикле)
   - Добавить openclaw в `_install_skill_to_all_detected` (добавить один элемент в словарь installer_by_ecosystem)

5. `src/xskill/team/client/daemon.py`
   - Добавить точку входа openclaw в `_install_to_ecosystems` (в словарь installer'ов добавить
     `"openclaw": install_to_openclaw`)
   - Собственный poll loop team daemon'а тоже должен сканировать target'ы для обратной синхронизации
     (либо переиспользовать тот участок watcher'а — а так уже ли team client запускает watcher'? Нужно уточнить)

6. Тесты
   - Добавить в `tests/test_openclaw_adapter.py`:
     - `TestInstallToOpenClaw`: target — настоящий каталог, содержимое идентично, после изменения
       source target не меняется автоматически (проверка, что это не symlink), `.xskill-install-meta.json` на месте
     - `TestReverseSync`: изменение одного файла в target → после reverse_sync source синхронизирован,
       mtime source тронут; в target правок нет → возвращается False, source не тронут
     - `TestCanaryFlipWithPendingDestEdit`: в target есть несинхронизированные правки → install_to_openclaw
       сначала синхронизирует обратно, потом копирует, правки пользователя не теряются
   - Настоящий e2e (`tests/docker_e2e/openclaw_real_llm/`):
     - Запустить настоящий openclaw, ассертом проверить, что `trace.metadata.data.skills` содержит demo-marker
     - Вручную изменить SKILL.md в target, дождаться цикла watcher'а, ассертом проверить, что source синхронизировался

7. Документация
   - Обновить `docs/ecosystem/openclaw.md` §4 / §6 / §8

## Что не делаем

- Не трогаем пути установки CC / Codex / OpenCode
- Не вводим новую абстракцию установки (copy — так copy)
- Для сценария конфликта при одновременной правке source и target не делаем ручной UI разрешения —
  арбитраж по mtime + warning

## Порядок внедрения

1. Изменить `install_to_openclaw` + meta-файл, юнит-тестом проверить, что target — copy, а не symlink
2. Добавить `reverse_sync_openclaw_dest`, юнит-тестом проверить логику обратной синхронизации
3. Изменить poll loop watcher'а: добавить сканирование для обратной синхронизации + точку установки openclaw
4. Изменить team daemon: точка установки openclaw + сканирование для обратной синхронизации
5. Добавить canary flip для standalone (hook в JsonlIngester или отдельный flipper)
6. Настоящий e2e: marker появляется в trace.metadata + ручная правка target синхронизируется обратно
7. Обновить документацию
