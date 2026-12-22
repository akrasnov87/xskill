> 🌐 Перевод с китайского (оригинал: [../../ecosystem/trae.md](../../ecosystem/trae.md)). Машинный перевод может быть неточным; при расхождениях верьте оригиналу.

# Точка интеграции Trae

> Пути ингеста траекторий и установки скилов для Trae IDE (trae.cn / trae.ai) и Trae Agent CLI (`bytedance/trae-agent`).

## Каталоги загрузки скилов

| Версия | Глобальный каталог скилов | Проектный уровень (опционально) |
| ---- | ---------------- | -------------- |
| Внутренняя версия trae.cn | `~/.trae-cn/skills/<name>/SKILL.md` | `<repo>/.trae/skills/<name>/` |
| Международная версия trae.ai | `~/.trae/skills/<name>/SKILL.md` | То же, что выше |

`xskill` через `install_to_trae` / `install_all_to_trae` устанавливает по одной копии в **каждый каталог версии, уже существующий на этой машине** (symlink-first с трёхступенчатым fallback, как у Cursor).

## Хранение траекторий (IDE)

Trae IDE основан на слое данных семейства VS Code. Каждый воркспейс находится в:

| ОС | Путь |
| -- | ---- |
| Windows (распространено во внутреннем регионе) | `%APPDATA%\TRAE SOLO CN\User\workspaceStorage\<hash>\state.vscdb` |
| Windows (международная) | `%APPDATA%\Trae\User\workspaceStorage\<hash>\state.vscdb` |
| macOS | `~/Library/Application Support/Trae/User/workspaceStorage/<hash>/state.vscdb` |
| Linux | `~/.config/Trae/User/workspaceStorage/<hash>/state.vscdb` |

`state.vscdb` — это SQLite-таблица `ItemTable` (key/value). Типичные ключи chat-blob:

- `memento/icube-ai-agent-storage` (основное хранилище Builder / Agent)
- `chat.ChatSessionStore.index`
- `ChatStore`

`TraeIngester` из xskill открывает БД только для чтения, разбирает сессии и мостом преобразует их в `traj_trae_*.md` (format: `trae_ide_session_json`).

История чатов внутри проекта может также находиться в `<repo>/.trae/chat/`; в текущей версии основным является **workspaceStorage** (совпадает с глобальными сессиями IDE).

## Хранение траекторий (Trae Agent CLI)

[trae-agent](https://github.com/bytedance/trae-agent) записывает весь ход выполнения в JSON:

- По умолчанию: `./trajectories/trajectory_YYYYMMDD_HHMMSS.json`
- Либо `--trajectory-file <path>`

xskill сканирует:

- `~/trajectories/`
- `~/.trae-cn/trajectories/`
- `~/.trae/trajectories/`

Префикс моста `traj_trae_cli_*` (format: `trae_agent_trajectory_json`).

## Автообнаружение и каталог моста

При запуске `xskill serve`, если обнаруживаются конфигурация Trae или `workspaceStorage`:

- Регистрируется мост: `~/.xskill/trae_sessions/`
- Запускается `TraeIngester`, периодически зеркалящий сессии
- Для уже имеющихся скилов выполняется `install_all_to_trae`

Логика обнаружения см. в `detect_trae_record()` (`src/xskill/ecosystems/trae.py`).

## Ручной мост

```bash
# Одноразово пробриджовать сессии Trae с этой машины в пользовательский каталог траекторий
python -c "
from pathlib import Path
from xskill.ecosystems import ingest_trae_sessions
ingest_trae_sessions(Path('~/.xskill/trae_sessions').expanduser())
"
```

## Ссылки

- Реверс-инжиниринг хранилища IDE сообществом: `trae-chats-exporter` (workspaceStorage + `state.vscdb`)
- Формат траекторий CLI: документация `trae-agent`, `docs/TRAJECTORY_RECORDING.md`
