> 🌐 Перевод с китайского (оригинал: [../runtime-data-structure.md](../runtime-data-structure.md)). Машинный перевод может быть неточным; при расхождениях верьте оригиналу.

# Структуры данных Trajectory во время выполнения

## Тройка файлов на диске

Каждая trajectory состоит из трёх файлов на диске; пример для `traj_cc_dsv4_890da9d9`:

```
data/watch/claude_code/traj_cc_dsv4_890da9d9.md       # стандартизованный исходный текст диалога (markdown)
data/watch/claude_code/traj_cc_dsv4_890da9d9.md.meta   # структурированные метаданные (JSON, на уровне ключей)
data/watch/claude_code/traj_cc_dsv4_890da9d9.json       # исходный формат upstream (продукт adapter'а, JSON)
```

### `.md` — тело диалога (основное)

Стандартизованная история диалога агента в формате markdown, разбитая на сегменты по `## User` / `## Assistant`:

```markdown
<!-- xskill:skill=fix_django_migration side=staging sha=a1b2c3d4 -->

## User
帮我修复 Django migration 冲突

## Assistant
我来分析你的 migration 文件。首先检查 ...

## User
具体来说，我有两个 migration 都修改了同一张表 ...
```

### `.md.meta` — структурированный meta

Метаданные вида key-value, извлечённые upstream-adapter'ом при сохранении; **все ключи видны в продакшене** (в отличие от `.json`, где могут быть внутренние поля adapter'а):

```json
{
  "success": true,
  "source": "claude_code",
  "source_model": "deepseek-v4-flash",
  "user_intent_count": 2,
  "adapter_version": "1.0"
}
```

### `.json` — исходные данные upstream

Полная JSON-структура, конвертированная adapter'ом из исходного формата конкретного агента; **без обязательств по схеме**, используется как откат для `raw_json` нисходящего ETL:

```json
{
  "conversation_id": "890da9d9",
  "model": "deepseek-v4-flash",
  "turns": [
    {"role": "user", "content": "帮我修复 Django migration 冲突"},
    {"role": "assistant", "content": "我来分析你的 migration 文件..."}
  ],
  "total_tokens": 2843,
  "adapter": "claude_code_dsv4"
}
```

---

## Модель класса — `Trajectory` (src/xskill/pipeline/trajectory.py:28)

Слой представлений над тройкой файлов; **не держит LLM, не держит DB session**, занимается только доступом к данным:

```python
class Trajectory:
    def __init__(self, path, registry=None):
        self.path = Path(path)          # → traj_cc_dsv4_890da9d9.md
        self._registry = registry       # опциональный хэндл обратного поиска в DB
        self.md_text                    # → path.read_text() → весь markdown целиком
        self.meta                       # → path + ".meta"  → JSON dict
        self.raw_json                   # → path.with_suffix(".json") → JSON dict
        self.is_success                 # → meta.get("success")  bool
        self.skill_used                 # → _row["skill_used"]       "fix_django,git_ops"
        self.skill_generated            # → _row["skill_generated"]  "fix_django_migration"
        self.canary_side                # → _row["canary_side"]      "staging" | "control"
        self.status                     # → _row["status"]  "discovered" | "indexed" | "promoted"
```

### Конструирование и загрузка

```python
# Способ 1: прямое конструирование из файла (без обратного поиска в DB, skill_used и т.п. возвращают None)
traj = Trajectory(Path("data/watch/claude_code/traj_cc_dsv4_890da9d9.md"))

# Способ 2: связать с Registry (можно выполнять обратный поиск skill_used / skill_generated / canary_side)
traj = Trajectory.load("data/watch/.../traj_cc_dsv4_890da9d9.md", registry=reg)
```

---

## Слой DB — таблица SQLite `trajectories`

`registry.trajectory_status(traj_path)` возвращает dict всей строки:

| Колонка | Пример значения | Описание |
|---|---|---|
| `id` | 42 | PK |
| `watch_dir_id` | 5 | FK владельца watch_dir |
| `filename` | `traj_cc_dsv4_890da9d9.md` | имя файла (с расширением) |
| `has_meta` | 1 | существует ли `.md.meta` |
| `has_embedding` | 1 | векторизован ли |
| `status` | `"promoted"` | `discovered` → `indexed` → `promoted` |
| `process_action` | `"embed+canary"` | запись действий, которые конвейер выполнил для этой trajectory |
| `skill_generated` | `"fix_django_migration"` | имя навыка, созданного из этой trajectory |
| `skill_used` | `"fix_django,git_ops"` | навыки, использованные при выполнении этой trajectory |
| `canary_side` | `"staging"` | метка стороны canary («канарейки») |
| `source_model` | `"deepseek-v4-flash"` | модель, породившая диалог |
| `source_harness` | `"claude_code"` | агентная платформа-источник |
| `ux_score` | 8.5 | UX-оценка 1-10 |
| `error_msg` | `null` | причина сбоя |
| `retry_count` | 0 | число повторных попыток |

---

## Трёхступенчатое продвижение Trajectory → Skill

```
[файл сохранён на диск]
     │
     ▼
discovered ──→ indexed ──→ promoted
     │            │
     │            ├── pipeline/atom.py  → разбиение на User intent
     │            ├── pipeline/embed.py → векторизация
     │            └── skill/candidate   → извлечение candidate
     │
     └── skill/promote.py  → кандидат созрел → запись файлов навыка → status = promoted
```

## Типичный снимок времени выполнения (mocked)

```python
# ── файлы на диске ──
traj.md_text = """\
## User
帮我写一个 FastAPI CRUD

## Assistant
from fastapi import APIRouter, Depends
router = APIRouter()
...
"""

traj.meta = {"success": True, "source": "claude_code"}
traj.raw_json = {"turns": [...], "total_tokens": 1024}

# ── обратный поиск в DB ──
traj.status           # "promoted"
traj.skill_generated  # "fastapi_crud_generator"
traj.skill_used       # "python_boilerplate"
traj.canary_side      # "staging"
```
