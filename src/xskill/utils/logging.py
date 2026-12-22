"""
utils/logging.py — StreamLog 流式日志 + 按 component 拆分文件日志
=================================================================

日志设计约定（best practice）
------------------------------
1. **库只 log、入口配置**：各模块用 ``getLogger("xskill.<component>")`` 直接打日志，
   handler / level / 落盘**只**在这里的 ``configure_logging`` 配置。
2. **level 是语义不是路由**：
   - DEBUG —— 排查用细节（默认关，``--debug`` 才开）。
   - INFO  —— 正常运行里程碑（split 开始/完成、cluster 结果、install、灰度决策）。
   - WARNING —— 可恢复异常（atom 被 drop、重试、限流）。
   - ERROR / exception —— 失败。
3. **永不产空文件**：file handler 用 ``delay=True``——文件只在第一次真写入时创建。
   所以"声明了文件但 logger 不写"的死/事件型 logger **不会**留下 0 字节空 .log。
4. **一份汇总 + 按需分组**：``xskill.log`` 是全 ``xskill.*`` 合并视图（真源）；
   其余分组文件（watcher/server/canary/ecosystems/skill_edit）是便利,懒创建。

StreamLog —— 带前缀的流式日志，方便 grep 和观测。

按 component 把 logging 拆到独立文件
======================================================

daemon 跑起来同一个 stdout 里 watcher / canary / ux_score / ecosystems
/ agno / httpx 各种东西交错刷，根本看不清谁在干啥。这个模块给每个 logger
namespace 单独开一份 RotatingFileHandler，写到 ~/.xskill/logs/<name>.log。

文件清单（落在 ``get_logs_dir()`` 下）：

  xskill.log                  — 全部 xskill.* + agno + httpx 的合并视图
  xskill.watcher.log          — watcher 流水线（discover/meta/embed/process）
  xskill.server.log           — FastAPI 路由 + startup hook
  xskill.canary.log           — 灰度路由 / staging 分支管理
  xskill.ux_score.log         — LLM 评分员每条 traj 给的分 + reasons
  xskill.ecosystems.log       — CCSessionIngester / 翻牌子 / install
  xskill.registry.log         — watch_dirs / trajectories 表 CRUD
  xskill.kernel.log           — xskill.kernel.*（含 OpenEarth stage 进度）
  agno.log                    — agno 内部（reasoning_content 流式输出多）
  httpx.log                   — HTTP 请求记录（debug 用）

stdout 保留简略输出（只 xskill.* INFO+），日常 ``xskill serve`` 终端
不会被噪音淹。

调用约定：``cli.py`` 在 ``cmd_serve`` 前调一次 ``configure_logging(...)``
即可——它 hooks Python ``logging`` 全局配置，所有 logger 自动 inherit。
``cmd_stats`` / ``cmd_registry`` 这种短命令不需要文件 handler，保留
stdout-only basicConfig 即可。
"""
from __future__ import annotations

import json
import logging
import logging.handlers
from datetime import datetime
from pathlib import Path


class StreamLog:
    """带前缀的流式日志，方便 grep 和观测"""

    def __init__(self, verbose=True):
        self.verbose = verbose
        self.events = []

    def __call__(self, msg: str, tag: str = "info"):
        entry = {"t": datetime.now().isoformat(), "tag": tag, "msg": msg}
        self.events.append(entry)
        if self.verbose:
            icon = {"step": ">", "tool": "[T]", "decision": "[D]", "git": "[G]",
                    "eval": "[E]", "error": "[!]", "ok": "[+]"}.get(tag, "  ")
            print(f"  {icon} [{tag}] {msg}", flush=True)

    def save(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.events, ensure_ascii=False, indent=2),
                        encoding="utf-8")


# У каждого namespace свой отдельный file handler; остальные дочерние logger xskill.* отдельный файл не открывают —
# через propagate всплывают в сводный вид xskill.log.
#
# Правило: **отдельный файл только тем logger-ам, которые реально пишут INFO**, иначе получится вечно пустой мёртвый файл.
#   - Важный урок (выжжено на практике): в исходниках двух агентов task_agent / task_cluster_agent
#     **нет ни одного вызова logger** — рабочие логи split/кластеризации все под именем xskill.watcher
#     из runner.py; ux_score / registry тоже пишут WARNING только при ошибках парсинга, обычно INFO нет. Им
#     отдельный файл = куча пустых .log по 0 байт. Поэтому **им отдельный файл не даём** — пусть всплывают в xskill.log.
#   - Отдельный файл только тем, кто реально пишет INFO: конвейер (watcher) / server / канарейка (canary) /
#     экосистемы (ecosystems) / SkillEdit (пишет только когда реально вышел edit, событийный) / ядро алгоритмов (kernel).
#   - Сторонние не из namespace xskill (agno / httpx) изолируем отдельно, чтобы не загрязняли.
_PER_LOGGER_FILES: dict[str, str] = {
    "xskill":                    "xskill.log",        # Сводный вид всех xskill.* (страховка)
    "xskill.watcher":            "xskill.watcher.log",
    "xskill.process":            "xskill.watcher.log",  # Тоже конвейер — объединяем с watcher
    "xskill.server":             "xskill.server.log",
    "xskill.canary":             "xskill.canary.log",
    "xskill.ecosystems":         "xskill.ecosystems.log",
    "xskill.skill_edit_agent":   "xskill.skill_edit_agent.log",  # Событийный — пишет только когда вышел edit
    "xskill.kernel":             "xskill.kernel.log",  # Logger прогресса плагинов вроде OpenEarth
    "agno":                      "agno.log",          # Внутренности agno — изолируем отдельно, чтобы не загрязняли
    "httpx":                     "httpx.log",
    "httpcore":                  "httpx.log",
    "openai":                    "httpx.log",
}

# Ежедневно шумные, но неважные logger-ы — по умолчанию WARNING, чтобы xskill.log не тонул
_QUIETER_LOGGERS = ("httpx", "httpcore", "openai")


def configure_logging(
    logs_dir: Path | str,
    *,
    debug: bool = False,
    quiet: bool = False,
    stdout: bool = True,
    rotate_max_bytes: int = 10 * 1024 * 1024,
    rotate_backups: int = 3,
) -> None:
    """配置 xskill 全局 logging。

    幂等：多次调用只配一次。日常 ``xskill serve`` 启动调一次即可。

    Args:
        logs_dir: 日志目录（一般 ``~/.xskill/logs``）。
        debug: True → root level DEBUG（含 SQL / HTTP wire 等）；否则 INFO。
        quiet: True → stdout handler 降到 WARNING（脚本场景）。
        stdout: 是否还往 stdout 打——daemon 长跑保留 True 方便 tail -f 看；
                CI / 离线 batch 可设 False。
        rotate_max_bytes / rotate_backups: 每个文件超过 max 就 rotate，保留
                几份历史。10MB × 3 = 30MB 上限 per file。
    """
    logs_dir = Path(logs_dir)
    logs_dir.mkdir(parents=True, exist_ok=True)

    root_level = logging.DEBUG if debug else logging.INFO
    root = logging.getLogger()
    # Идемпотентная проверка: все handler-ы, добавленные самим xskill, помечены меткой _xskill_managed=True
    if any(getattr(h, "_xskill_managed", False) for h in root.handlers):
        return
    root.setLevel(root_level)

    common_fmt = logging.Formatter(
        "%(asctime)s [%(name)s] %(levelname)s %(message)s",
        datefmt="%H:%M:%S",
    )
    # Для stdout — более компактный формат (в стиле прежнего cli.py)
    stdout_fmt = logging.Formatter(
        "%(asctime)s [%(name)s] %(message)s",
        datefmt="%H:%M:%S",
    )

    # ── stdout handler: и «операторский tail», и «не утонуть» ──
    if stdout:
        sh = logging.StreamHandler()
        sh.setLevel(logging.WARNING if quiet else logging.INFO)
        sh.setFormatter(stdout_fmt)
        sh._xskill_managed = True  # type: ignore[attr-defined]
        root.addHandler(sh)

    # ── По одному независимому file handler на namespace ──
    # Внимание: file handler вешается прямо на named logger, а не на root, и отключается
    # поведение propagate=True по умолчанию — иначе сообщения xskill.watcher шли бы сразу
    # в xskill.watcher.log и через propagate в xskill.log. Мы propagate **сохраняем**
    # (пользователю нужен «один полностью сводный xskill.log»), поэтому весь xskill.* ниже
    # всплывает до root и попадает в xskill.log; на root не вешаем file, только stdout.
    # Сводный файл xskill.log висит на logger="xskill", и все xskill.* ниже
    # проходят через него.
    # Несколько logger-ов могут маппиться в один файл (например, xskill.process + xskill.watcher оба идут
    # в xskill.watcher.log) — дедуплицируем по пути файла и переиспользуем один и тот же объект handler,
    # иначе два RotatingFileHandler на один файл будут мешать друг другу при rollover.
    _handler_by_path: dict[Path, logging.Handler] = {}
    for name, fname in _PER_LOGGER_FILES.items():
        fpath = logs_dir / fname
        fh = _handler_by_path.get(fpath)
        if fh is None:
            fh = logging.handlers.RotatingFileHandler(
                fpath,
                maxBytes=rotate_max_bytes,
                backupCount=rotate_backups,
                encoding="utf-8",
                delay=True,   # Ключевое: файл создаётся только при **первой реальной записи** —
                              # logger-ы, в которые не писали (мёртвые/событийные), на диск не попадают — так в корне устраняются пустые .log.
            )
            fh.setLevel(root_level)
            fh.setFormatter(common_fmt)
            fh._xskill_managed = True  # type: ignore[attr-defined]
            _handler_by_path[fpath] = fh
        logger = logging.getLogger(name)
        logger.addHandler(fh)
        logger.setLevel(root_level)
        # Propagate намеренно не выключаем — пусть дочерние logger-ы вроде xskill.watcher пишут одновременно
        # в xskill.watcher.log и (через всплытие) в xskill.log

    # ── Понижение уровня для logger-ов, известных «заспамом лога» ──
    for name in _QUIETER_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)
