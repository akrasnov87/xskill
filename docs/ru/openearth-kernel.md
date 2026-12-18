> 🌐 Перевод с китайского (оригинал: [../openearth-kernel.md](../openearth-kernel.md)).机器翻译可能不完美; при расхождениях верьте оригиналу.

# Опционально: использование алгоритмического ядра OpenEarth

xskill по умолчанию использует встроенное native-ядро (три агента: разбиение, классификация, редактирование) для эволюции навыков. Если вы хотите переключиться на алгоритмическое ядро OpenEarth для управления эволюцией, действуйте по этому документу. Переключение необязательно и не влияет на существующие функции.

> Соответствующие проектные документы: [дизайн внедрения](plans/2026-08-27-openearth-landing-on-main.md), [пользовательское руководство первого этапа](plans/2026-08-27-openearth-first-user-guide.md)

## Что такое алгоритмическое ядро

Алгоритмическое ядро — это сменяемый слой между поступлением trajectory в приёмник и публикацией Skill. Native-ядро поставляется с платформой; OpenEarth — стороннее ядро, подключаемое к платформе через мостовой каталог. Смена ядра меняет только то, «кто генерирует Skill после состояния ready»; сбор trajectory, разбиение, рекомендации, canary и прочие процессы не меняются.

## Предварительные условия

- team-режим (`xskill serve --server`) штатно запущен
- права admin

## Включение в три шага

### 1. Установите wheel и скопируйте каталог

Работайте в том же Python-окружении, где запущен `xskill serve`:

```bash
python -m pip install \
  examples/kernels/openearth/wheels/openearth_skill_sdk-0.10.1-py3-none-any.whl

mkdir -p "$HOME/.xskill/kernels"
cp -R examples/kernels/openearth "$HOME/.xskill/kernels/openearth"
cp "$HOME/.xskill/kernels/openearth/config.yaml.example" \
   "$HOME/.xskill/kernels/openearth/config.yaml"
```

### 2. Заполните собственный config.yaml ядра

Отредактируйте `~/.xskill/kernels/openearth/config.yaml` (платформа этот файл не читает):

```yaml
reflect:
  base_url: opencode
  model: YOUR_OPENEARTH_MODEL
  binary: opencode
  timeout: 600

benchmark:
  enabled: false
```

Замените `model` и `binary` на реально доступные значения на этой машине. benchmark обязательно отключить, потому что kernel-host на первом витке запуска выполняет `full_rebuild`.

### 3. Переключите kernel_id на странице настроек

Войдите в dashboard под admin, откройте настройки и в полном редакторе добавьте:

```yaml
kernel:
  kernel_id: openearth
  kernels_path: ~/.xskill/kernels   # можно опустить — значение по умолчанию
```

Нажмите «Проверить и выполнить горячую перезагрузку» (hot reload). Секция `kernel` относится к области перезапуска, поэтому для вступления в силу требуется перезапуск `xskill serve`.

## Типичный вывод

Успешная проверка:

```
✓ 校验通过
```

Неверный формат kernel_id (например, написано `OpenEarth`):

```
✗ kernel id must match [a-z0-9][a-z0-9_-]{0,63}: 'OpenEarth'
```

Каталог не существует:

```
✗ kernel not found: not-a-real-kernel
```

SDK не установлен:

```
✗ kernel openearth is unavailable: ModuleNotFoundError: No module named 'openearth_skill_sdk'
```

Сообщение после успешной смены ядра:

```
✓ 已生效 无变更;⚠ kernel 段需重启 serve
```

После перезапуска в логах появится:

```
10:28:01 [xskill.kernel.host] INFO external kernel host selected openearth (interval 30.0s, server=True)
```

## Примечания

- Переключение действует только на стороне server; клиент `xskill connect` секцию `kernel` не читает
- Не меняйте боевое ядро через `xskill distill`; `xskill generate` не связан со сменой ядра
- Не записывайте конфигурации платформы `llm`, `embedding`, `canary` и т.п. в приватный config.yaml ядра
- То, что ядро печатает само, сейчас не видно (stdout отправлен в DEVNULL); смотрите только `~/.xskill/logs/xskill.log`

## Возврат к native

Верните `kernel_id` обратно на `native` (или удалите секцию `kernel`) и перезапустите serve — ядро по умолчанию восстановится.

## Больше деталей

Подробности см. в [пользовательском руководстве первого этапа](plans/2026-08-27-openearth-first-user-guide.md): там примеры оформления страницы настроек, разделение ответственности двух конфигураций, полный список сценариев ошибок и т.д.
