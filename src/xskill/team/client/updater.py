"""updater.py — xskill client 自动更新

TeamClient 跑起来后每隔一段时间（默认 1 小时）查 PyPI，发现新版就升级并重启。
如果 PyPI 查询或安装失败，且 client 已连接 team server，则读取 server 版本；
server 版本高于本地版本时，下载 server 暴露的 wheel 并安装。

重启机制
────────
- Linux / macOS：``os.execv`` 原地替换进程（同 PID，守护进程/systemd 不感知）
- Windows schtasks：spawn 一个脱离的短命 relauncher，等老进程真的退出后
  ``schtasks /Run`` 起一个**受管**的新实例，再退出老进程
- Windows startup_folder：spawn 新 detach 进程（用 daemon state 里登记的完整
  argv，含解释器）+ 校验它确实活着，再退出老进程

两条 Windows 路径都不再赌 Task Scheduler 的 ``RestartOnFailure``——它的语义是
"任务*启动失败*时重试"，对"动作进程跑完后非零退出"多半不触发，退出即永久掉线
到下次登录。拉不起新进程时一律抛错并**保持老进程在线跑老版本**，不留静默掉线。

版本策略
────────
- 包含预发版（a/b/rc），因为内部用 alpha 版本
- 严格大于当前版本才升级，不降级
- 网络/PyPI/server 故障不会打断主循环
"""
from __future__ import annotations

import logging
import os
from pathlib import Path
import random
import subprocess
import sys
import tempfile
import threading
from typing import Any, Optional

from xskill.utils.proc import windowless_subprocess_kwargs

logger = logging.getLogger("xskill.team.client.updater")

_PYPI_JSON_URL = "https://pypi.org/pypi/{package}/json"


def _team_api_url(server_url: str, path: str) -> str:
    return f"{server_url.rstrip('/')}/api/v1/team{path}"


def _team_headers(join_token: str, client_id: str) -> dict[str, str]:
    return {
        "X-Xskill-Token": join_token,
        "X-Xskill-Client": client_id,
    }


def _current_version(package: str) -> Optional[str]:
    try:
        from importlib.metadata import version
        return version(package)
    except Exception:
        return None


def _latest_pypi_version(package: str) -> Optional[str]:
    """查 PyPI JSON API 取最新版本（含预发版）。超时/网络错误返回 None。"""
    import json
    import urllib.request
    url_template = os.environ.get("XSKILL_PYPI_JSON_URL", _PYPI_JSON_URL)
    url = url_template.format(package=package)
    try:
        with urllib.request.urlopen(url, timeout=10) as r:
            data = json.loads(r.read().decode("utf-8", errors="replace"))
        # info.version — это «последняя стабильная версия» по мнению PyPI;
        # чтобы включить предрелизные версии, нужно просканировать ключ releases и взять максимальную версию.
        from packaging.version import InvalidVersion, Version
        # try для каждого: раньше было `Version(v) for v in releases` одним махом — **любая**
        # непарсибельная историческая строка release на PyPI выбрасывалась наружу и проглатывалась
        # except-ом ниже как «не удалось запросить PyPI» — один плохой release отравлял канал PyPI у всех, пока его не удалят.
        all_versions = []
        for raw_version in data.get("releases", {}):
            try:
                parsed_version = Version(raw_version)
            except InvalidVersion:
                logger.debug("updater: 跳过不可解析的 PyPI release: %s", raw_version)
                continue
            if not parsed_version.is_devrelease:  # исключая dev-версии, a/b/rc сохраняем
                all_versions.append(parsed_version)
        if not all_versions:
            return None
        return str(max(all_versions))
    except Exception:
        logger.debug("updater: 查 PyPI 失败", exc_info=True)
        return None


def _server_version(
    server_url: str,
    join_token: str,
    client_id: str,
    use_proxy: bool = False,
) -> dict[str, Any] | None:
    """从 team server 读取版本信息。网络/鉴权失败返回 None。"""
    import json
    import urllib.request

    req = urllib.request.Request(
        _team_api_url(server_url, "/version"),
        headers=_team_headers(join_token, client_id),
    )
    # Запросы в сторону сервера по умолчанию идут напрямую: ProxyHandler({}) обходит прокси окружения, в согласии с trust_env=False httpx в daemon.
    opener = (urllib.request.build_opener() if use_proxy
              else urllib.request.build_opener(urllib.request.ProxyHandler({})))
    try:
        with opener.open(req, timeout=10) as r:
            return json.loads(r.read().decode("utf-8", errors="replace"))
    except Exception:
        logger.debug("updater: 查询 server 版本失败", exc_info=True)
        return None


def _download_server_wheel(
    server_url: str,
    join_token: str,
    client_id: str,
    dest_dir: Path,
    filename: str | None,
    use_proxy: bool = False,
) -> Path | None:
    """从 team server 下载 wheel 到临时目录。失败返回 None。"""
    import urllib.request

    safe_name = Path(filename or "xskill-server.whl").name
    if not safe_name.endswith(".whl"):
        safe_name = "xskill-server.whl"
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / safe_name
    req = urllib.request.Request(
        _team_api_url(server_url, "/wheel"),
        headers=_team_headers(join_token, client_id),
    )
    # Запросы в сторону сервера по умолчанию идут напрямую: ProxyHandler({}) обходит прокси окружения, в согласии с trust_env=False httpx в daemon.
    opener = (urllib.request.build_opener() if use_proxy
              else urllib.request.build_opener(urllib.request.ProxyHandler({})))
    try:
        with opener.open(req, timeout=60) as r:
            data = r.read()
        if not data:
            logger.warning("updater: server wheel 为空")
            return None
        dest.write_bytes(data)
        return dest
    except Exception:
        logger.debug("updater: 下载 server wheel 失败", exc_info=True)
        return None


# Исходник коротживущего relauncher, порождаемого перед выходом старого процесса (выполняется через ``python -c``).
#
# Зачем он нужен: путь schtasks изначально после ``os._exit(1)`` делал ставку на то, что Планировщик
# задач через RestartOnFailure поднимет новую версию. Семантика RestartOnFailure — «повтор, когда *запуск
# задачи* не удался», а на «процесс действия штатно отработал и вышел с ненулевым кодом» она в большинстве
# случаев** не срабатывает** → старого процесса нет, нового нет, пользователь висит офлайн до следующего
# LogonTrigger (следующего входа). Это и был корень проблемы «после обновления так и не вернулся» в проде.
#
# relauncher ждёт по объекту ядра (OpenProcess + WaitForSingleObject), без опроса и без
# sleep: ``schtasks /Run`` запускается только после того, как старый процесс реально исчез; при этом
# MultipleInstancesPolicy=IgnoreNew у задачи нас не заблокирует, а поднявшийся новый экземпляр
# по-прежнему останется под управлением Планировщика задач (а не сиротой вне присмотра).
#
# Три жёстких ограничения (все в этом скрипте, не ронять обратно):
# 1. **Обязательно проверяем returncode /Run и повторяем**. Когда старый процесс только что пал, /Run может
# ещё наткнуться на не до конца завершённый экземпляр и временно упасть; раньше check=False просто выбрасывал
# результат — если /Run упал, а старый процесс уже ушёл, никто не подхватывает = вечный офлайн, и код выхода 0
# означает, что RestartOnFailure уже не является запасным вариантом.
# 2. **Ошибки обязательно пишем на диск**. Этот процесс detach-нутый, stdout/stderr — всё в DEVNULL, без логов
# тишина абсолютная; путь к логам родительский процесс вычисляет заранее и передаёт через argv (родитель
# — это ещё здоровая старая версия; relauncher никогда не импортирует xskill — только что установленная новая
# версия может вообще не импортироваться, и это как раз тот формат краша, от которого мы страхуемся).
# 3. **Никогда не деградировать до прямого spawn argv**. Так поднимется сирота вне присмотра, а при следующем
# входе LogonTrigger поднимется ещё одна = два демона. Повторы + громкая ошибка — единственно верная форма.
#
# Для ожидания — threading.Event().wait() (stdlib, работает на голом интерпретаторе), не time.sleep.
_WINDOWS_RELAUNCHER_SOURCE = """\
import ctypes
import datetime
import locale
import subprocess
import sys
import threading

target_pid = int(sys.argv[1])
task_name = sys.argv[2]
log_path = sys.argv[3]

SYNCHRONIZE = 0x00100000
CREATE_NO_WINDOW = 0x08000000
OLD_PROCESS_WAIT_MS = 120000
RUN_ATTEMPTS = 3
RETRY_WAIT_SECONDS = 5.0


def log_line(message):
    stamp = datetime.datetime.now().isoformat(timespec="seconds")
    try:
        with open(log_path, "a", encoding="utf-8", errors="replace") as log_file:
            log_file.write("%s xskill-relauncher [%s] %s\\n"
                           % (stamp, task_name, message))
    except OSError:
        pass   # 日志都写不下去时无处可报；不能让 relauncher 死在这一步


kernel32 = ctypes.windll.kernel32
handle = kernel32.OpenProcess(SYNCHRONIZE, False, target_pid)
if handle:
    kernel32.WaitForSingleObject(handle, OLD_PROCESS_WAIT_MS)
    kernel32.CloseHandle(handle)
else:
    log_line("OpenProcess(%d) 拿不到句柄，老进程多半已退出，直接尝试 /Run"
             % target_pid)

# schtasks 是 Windows 原生工具，输出是 ANSI(中文机器 cp936)，不是 UTF-8。
console_encoding = locale.getpreferredencoding(False)
for attempt in range(1, RUN_ATTEMPTS + 1):
    result = subprocess.run(["schtasks", "/Run", "/TN", task_name],
                            capture_output=True,
                            creationflags=CREATE_NO_WINDOW)
    output = (result.stdout + result.stderr).decode(
        console_encoding, errors="replace").strip()
    if result.returncode == 0:
        log_line("schtasks /Run 成功（第 %d 次尝试）: %s" % (attempt, output))
        break
    log_line("schtasks /Run 失败（第 %d/%d 次）rc=%s: %s"
             % (attempt, RUN_ATTEMPTS, result.returncode, output))
    if attempt < RUN_ATTEMPTS:
        threading.Event().wait(RETRY_WAIT_SECONDS)
else:
    log_line("schtasks /Run 连续 %d 次失败，任务 %s 没能拉起：客户端将一直掉线到"
             "下次登录(LogonTrigger)。请检查该计划任务是否被删除/改名/禁用。"
             % (RUN_ATTEMPTS, task_name))
"""

# Семантика detach на Windows: помимо флага бесоконности добавляем DETACHED_PROCESS,
# новый процесс не уходит вместе со старым процессом/консолью.
_DETACHED_PROCESS = 0x00000008

# Если порождённый процесс прожил эту секундную марку — считаем, что он действительно поднялся (типичные лица неудачи:
# CreateProcess сразу бросает OSError или интерпретатор мгновенно выходит с ненулевым кодом).
_SPAWN_LIVENESS_TIMEOUT = 3.0


def _spawn_detached(argv: list[str]) -> subprocess.Popen:
    """脱离式 spawn 一个进程，并确认它没有立刻死掉。

    起不来（OSError）或起来就退（非零/零都算）一律抛错：调用方据此**放弃重启、
    保持老进程在线**。宁可继续跑老版本，也不能退出后没人接班 = 永久掉线。
    """
    proc = subprocess.Popen(
        argv,
        close_fds=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        **windowless_subprocess_kwargs(
            extra_creationflags=_DETACHED_PROCESS
        ),
    )
    try:
        proc.wait(timeout=_SPAWN_LIVENESS_TIMEOUT)
    except subprocess.TimeoutExpired:
        return proc   # всё ещё работает = поднялся, это единственный путь успеха
    raise RuntimeError(
        f"新进程 {argv[0]} (pid={proc.pid}) 起来就以 {proc.returncode} 退出，"
        f"放弃重启：老进程继续在线跑老版本"
    )


def _restart() -> None:
    """升级成功后重启进程，加载新版本代码。

    - Linux/macOS：``os.execv`` 原地替换，PID 不变，对 systemd 透明
    - Windows schtasks：spawn relauncher（等老进程退出 → ``schtasks /Run``）后退出
    - Windows startup_folder：spawn 新进程（daemon state 里登记的完整 argv）后退出

    拉不起接班进程时抛错，绝不退出——退出后没人接班就是永久掉线。
    """
    logger.info("updater: 升级完成，即将重启...")
    if sys.platform != "win32":
        # os.execv подменяет образ текущего процесса, новый PID не создаётся
        os.execv(sys.executable, [sys.executable] + sys.argv)
        return

    from xskill.team.client.service import WINDOWS_TASK_NAME, read_daemon_state
    state = read_daemon_state()
    method = str(state.get("method") or "")

    if method == "schtasks":
        task_name = str(state.get("task_name") or WINDOWS_TASK_NAME)
        # Путь к логам вычисляем здесь: этот процесс — ещё здоровая старая версия. Пусть relauncher сам импортирует
        # xskill ради пути — только что установленная новая версия, если она не импортируется, то relauncher даже
        # не сможет записать «я упал».
        from xskill.config import get_logs_dir
        relauncher_log = get_logs_dir() / "connect-relauncher.log"
        logger.info("updater: schtasks 路径 — spawn relauncher 等本进程退出后 /Run %s"
                    "（relauncher 日志: %s）", task_name, relauncher_log)
        _spawn_detached([sys.executable, "-c", _WINDOWS_RELAUNCHER_SOURCE,
                         str(os.getpid()), task_name, str(relauncher_log)])
        os._exit(0)

    if method == "startup_folder":
        # .vbs не умеет перезапускаться: чтобы сразу пользоваться новой версией, нужно самим поднять новый процесс.
        # argv берём тот, что записан в daemon state (формирует service._foreground_argv,
        # вида [pythonw.exe, -m, xskill, connect, --foreground]). Раньше здесь
        # был прямой Popen(sys.argv) — не хватало интерпретатора! При ``-m xskill`` sys.argv[0] — это
        # путь к __main__.py, CreateProcess для него сразу даёт WinError 193, а старый процесс уже
        # покончил с собой = вечный офлайн.
        argv = state.get("argv")
        if not isinstance(argv, list) or not argv:
            raise RuntimeError(
                "startup_folder 路径重启缺少 daemon state 里的 argv，"
                "无法确定重启命令：放弃重启，老进程继续在线跑老版本"
            )
        logger.info("updater: startup_folder 路径 — spawn 新进程后退出: %s", argv)
        _spawn_detached([str(part) for part in argv])
        os._exit(0)

    raise RuntimeError(
        f"未知的 Windows 持久化方式 {method!r}（daemon state 缺失或损坏），"
        f"无从拉起接班进程：放弃重启，老进程继续在线跑老版本"
    )


class AutoUpdater:
    """后台线程：每隔 ``interval`` 秒检查 PyPI，有新版则升级并重启。

    用法::

        updater = AutoUpdater()
        updater.start()
        # ... 主循环 ...
        updater.stop()
    """

    def __init__(
        self,
        package: str = "xskill",
        interval: float = 3600,       # по умолчанию 1 час
        pypi_url: str | None = None,
        server_url: str | None = None,
        client_id: str | None = None,
        join_token: str | None = None,
        use_proxy: bool = False,
    ):
        # pypi_url по умолчанию None = не передавать -i, уважая pip-конфигурацию машины пользователя (pip.ini /
        # pip.conf, index-url; во внутренней сети обычно настроено корпоративное зеркало). Раньше было жёстко
        # прописано https://pypi.org/simple/ — принудительно обходили корпоративное зеркало и шли напрямую в интернет,
        # в условиях прокси это верный таймаут, а настроенное пользователем зеркало превращалось в фикцию. Переопределяем только при явной передаче.
        self.package = package
        self.interval = interval
        self.pypi_url = pypi_url
        self.server_url = server_url
        self.client_id = client_id
        self.join_token = join_token
        # Запросы к серверу по умолчанию напрямую; при True — через системный/окруженческий прокси (следует --use-proxy из connect).
        self.use_proxy = use_proxy
        self._last_pip_failure_summary = ""
        self._last_server_fallback_failure_summary = ""
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        """启动后台检查线程（daemon=True，主进程退出时自动终止）。"""
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._loop, daemon=True, name="xskill-auto-updater",
        )
        self._thread.start()
        logger.info("updater: 自动更新已启用（每 %.0f 分钟检查一次）",
                    self.interval / 60)

    def stop(self) -> None:
        self._stop.set()

    # ─────────────────────────────────────────────────────────────

    # Окно задержки первой проверки (сек). Раньше ждали полный interval (по умолчанию 3600с) до первой проверки, а этот
    # таймер при каждом перезапуске процесса отсчитывает с нуля — на машинах с частыми перезапусками или ежедневным
    # входом первая проверка могла не наступать долгое время или вообще никогда. Стали проверять сразу при старте;
    # равномерный джиттер 30~120с нужен только чтобы разести «всю компанию в одну минуту долбящую PyPI», а не для затягивания.
    _FIRST_CHECK_MIN_DELAY = 30.0
    _FIRST_CHECK_MAX_DELAY = 120.0

    def _loop(self) -> None:
        first_delay = min(
            self.interval,
            random.uniform(self._FIRST_CHECK_MIN_DELAY, self._FIRST_CHECK_MAX_DELAY),
        )
        self._stop.wait(first_delay)
        while not self._stop.is_set():
            try:
                self._check_and_update()
            except Exception:
                # Этот поток daemon=True: исключение, выбравшееся за пределы этого места, = смерть потока = автообновление бесшумно
                # исчезает на всём жизненном цикле процесса (по образцу страховочной обвязки daemon._tick).
                logger.warning("updater: 本轮检查异常，跳过，等下一轮", exc_info=True)
            self._stop.wait(self.interval)

    def _check_and_update(self) -> None:
        current_str = _current_version(self.package)
        if not current_str:
            logger.debug("updater: 无法读取当前版本，跳过本次检查")
            return
        try:
            from packaging.version import Version
            current = Version(current_str)
        except Exception:
            logger.debug("updater: 当前版本不可解析: %s", current_str, exc_info=True)
            return

        latest_str = _latest_pypi_version(self.package)
        if not latest_str:
            self._check_server_fallback(current_str, current, reason="pypi_query_failed")
            return

        try:
            latest = Version(latest_str)
        except Exception:
            return

        if latest <= current:
            logger.debug("updater: 当前版本 %s 不低于 PyPI 最新 %s",
                         current_str, latest_str)
            # Во внутреннем сценарии wheel, подготовленный сервером, часто опережает публичный PyPI (сначала внутренняя раздача,
            # потом доливка в PyPI). Здесь раньше был прямой return — пока JSON API pypi.org
            # доступен и новой версии нет, канал сервера никогда не опрашивался, и обновления во внутренней сети
            # бесшумно отключались. Нет новой версии на PyPI ≠ нет обновления.
            self._check_server_fallback(current_str, current,
                                        reason="pypi_not_ahead")
            return

        logger.info("updater: 发现新版本 %s（当前 %s），开始升级...",
                    latest_str, current_str)
        if self._install(latest_str):
            _restart()   # перезапуск после успешного обновления; код после этой строки не выполнится
            # (_restart на Windows делает os._exit; на Linux — execv)
            return
        if not self._check_server_fallback(current_str, current,
                                           reason="pypi_install_failed"):
            logger.warning(
                "updater: 升级到 %s 失败——pip 原因: %s；server 回退原因: %s",
                latest_str,
                self._last_pip_failure_summary or "未知",
                self._last_server_fallback_failure_summary or "未知")

    # Жёсткий предел для зависшего pip. Собственный socket timeout у pip покрывает только «совсем нет данных»,
    # «чёрная дыра» прокси с редкими каплями его никогда не активирует; а updater — однопоточный цикл:
    # один намертво зависший subprocess.run = исчезают все последующие почасовые проверки, автообновление тихо умирает.
    _PIP_TIMEOUT = 600

    @property
    def detection_proxy(self) -> str:
        """检测通道（urllib）实际会用的代理；没有则空串。

        安装通道必须和检测通道同源，否则就是线上那条日志：``_latest_pypi_version``
        用 urllib 查到了 0.6.17，pip 却 "No matching distribution ... (ssl)"，
        **每个版本**都升不上去。不对称出在代理来源上——``urlopen`` 的默认 opener
        是 ``ProxyHandler(getproxies())``，而 ``getproxies()`` 在 Windows 上除了
        环境变量还读注册表里的系统/IE 代理设置；pip 只认环境变量，读不到系统代理，
        于是在公司代理/MITM 机器上直连必挂。这里把检测用的同一个代理显式喂给 pip。
        """
        import urllib.parse
        import urllib.request
        target = self.pypi_url or os.environ.get("XSKILL_PYPI_JSON_URL", _PYPI_JSON_URL)
        split = urllib.parse.urlsplit(target)
        scheme = split.scheme or "https"
        host = split.hostname or ""
        # Сначала обязательно проверяем no_proxy: ProxyHandler у urllib **уважает** список обхода и идёт напрямую, а
        # --proxy у pip — **принудительно** через прокси. Не проверив, подсунуть прокси — значит на машинах, где «PyPI в
        # no_proxy, но прокси одновременно задан», протолкнуть через прокси обновление, которое и так работало бы напрямую —
        # новая асимметрия в обратную сторону, равносильная поломке машин, которые нормально обновлялись.
        if host and urllib.request.proxy_bypass(host):
            return ""
        return urllib.request.getproxies().get(scheme, "")

    @property
    def pip_network_args(self) -> list[str]:
        """pip 的 index / 代理参数，与检测通道同源。

        不显式配置 ``pypi_url`` 时不传 ``-i``：尊重机器上 pip.ini/pip.conf 里的
        企业镜像（曾写死 ``-i https://pypi.org/simple/`` 绕过镜像，代理环境必超时）。
        """
        args: list[str] = []
        if self.pypi_url:
            args += ["-i", self.pypi_url]
        proxy = self.detection_proxy
        if proxy:
            args += ["--proxy", proxy]
        return args

    @property
    def subprocess_text_kwargs(self) -> dict[str, Any]:
        """跑 pip / 核验解释器的解码与环境参数。

        pip 是 Python 程序，``PYTHONIOENCODING=utf-8`` 能钉死它 stdout 的编码，
        于是我们可以确定性地按 utf-8 解；``errors="replace"`` 兜住 pip 转发的
        Windows 原生 GBK 报错。曾经只写 ``text=True``：按 cp936-strict 解码，
        UTF-8 输出变乱码，非法字节直接 UnicodeDecodeError——还会被下面宽 except
        误报成"pip 失败"，把一个**可能已经装成功**的版本丢掉。
        """
        return {
            "encoding": "utf-8",
            "errors": "replace",
            "env": {**os.environ, "PYTHONIOENCODING": "utf-8"},
        }

    def _verify_installed(self, target_version: str) -> str:
        """另起解释器核验装后结果：包能 import + 版本已达 target。

        返回失败原因；空串 = 通过。装完当前进程的 metadata 不刷新，必须新起进程。
        """
        module_name = self.package.replace("-", "_")
        # Одного чтения importlib.metadata.version недостаточно: «установлен, но не импортируется» (не сумела та же
        # плохая сеть вытянуть транзитивные зависимости — дело обычное) тоже «пройдёт проверку» → перезапуск → цикл крашей.
        verify_code = (
            "import importlib, importlib.metadata as metadata; "
            f"importlib.import_module({module_name!r}); "
            f"print(metadata.version({self.package!r}))"
        )
        try:
            verify = subprocess.run(
                [sys.executable, "-c", verify_code],
                capture_output=True, timeout=30,
                **self.subprocess_text_kwargs,
                **windowless_subprocess_kwargs())
        except Exception:
            logger.debug("updater: 装后核验子进程未能执行，按 pip 退出码为准",
                         exc_info=True)
            return ""
        if verify.returncode != 0:
            detail = ((verify.stderr or "").strip() or (verify.stdout or "").strip()
                      or f"核验进程以 {verify.returncode} 退出")
            return f"装后 import {module_name} 失败（装坏了/缺传递依赖）: {detail.splitlines()[-1]}"
        installed_version = (verify.stdout or "").strip()
        # Если при проверке версию получить не удалось — доверяем коду выхода pip; ошибкой считаем только парсибельную и явно иную версию.
        if not installed_version:
            return ""
        from packaging.version import InvalidVersion, Version
        try:
            reached_target = Version(installed_version) == Version(target_version)
        except InvalidVersion:
            return ""
        if not reached_target:
            return f"装完核验版本 {installed_version} 未达目标 {target_version}"
        return ""

    def _install(self, target_version: str) -> bool:
        """用 pip 升级到指定版本。返回是否成功。"""
        cmd = [
            sys.executable, "-m", "pip", "install", "--upgrade",
            f"{self.package}=={target_version}",
            "--timeout", "15", "--retries", "2",
            "-q",     # quiet: печатаем только ошибки
        ] + self.pip_network_args
        try:
            result = subprocess.run(cmd, capture_output=True,
                                    timeout=self._PIP_TIMEOUT,
                                    **self.subprocess_text_kwargs,
                                    **windowless_subprocess_kwargs())
        except subprocess.TimeoutExpired:
            self._last_pip_failure_summary = f"pip 超过 {self._PIP_TIMEOUT}s 未退出"
            logger.warning("updater: %s，放弃本次升级", self._last_pip_failure_summary)
            return False
        except Exception as pip_error:
            self._last_pip_failure_summary = f"执行 pip 异常: {pip_error}"
            logger.warning("updater: 执行 pip 失败", exc_info=True)
            return False
        if result.returncode != 0:
            self._last_pip_failure_summary = (
                (result.stderr.strip() or result.stdout.strip()
                 or "pip 返回非零退出码").splitlines()[-1])
            logger.warning("updater: pip 升级失败:\n%s",
                           result.stderr.strip() or result.stdout.strip())
            return False
        verify_failure = self._verify_installed(target_version)
        if verify_failure:
            self._last_pip_failure_summary = verify_failure
            logger.warning("updater: %s，改走 server 回退", verify_failure)
            return False
        logger.info("updater: 升级到 %s 成功", target_version)
        return True

    def _check_server_fallback(
        self, current_str: str, current, *, reason: str, restart: bool = True,
    ) -> bool:
        """PyPI 不可用时从 server 下载 wheel 回退升级，返回是否成功。

        ``restart=False`` 供一次性 CLI 用：装完直接返回，不 ``_restart``——
        CLI 进程重启只会重跑 update 命令本身，还会以报错收场。
        """
        if not (self.server_url and self.client_id and self.join_token):
            self._last_server_fallback_failure_summary = "无 server 回退配置"
            logger.debug("updater: 无 server 回退配置，跳过（%s）", reason)
            return False

        info = _server_version(self.server_url, self.join_token, self.client_id,
                               self.use_proxy)
        if not info:
            self._last_server_fallback_failure_summary = "查询 server 版本失败"
            return False

        server_version_str = str(info.get("version") or "")
        try:
            from packaging.version import Version
            server_version = Version(server_version_str)
        except Exception:
            self._last_server_fallback_failure_summary = (
                f"server 版本不可解析: {server_version_str}")
            logger.debug("updater: server 版本不可解析: %s",
                         server_version_str, exc_info=True)
            return False

        if server_version <= current:
            self._last_server_fallback_failure_summary = (
                f"server 版本 {server_version_str} 不高于当前 {current_str}")
            logger.debug("updater: server 版本 %s 不高于当前版本 %s",
                         server_version_str, current_str)
            return False
        if not info.get("wheel_available"):
            self._last_server_fallback_failure_summary = (
                f"server 版本 {server_version_str} 未提供 wheel")
            logger.warning("updater: server 版本 %s 可用，但未提供 wheel",
                           server_version_str)
            return False

        with tempfile.TemporaryDirectory(prefix="xskill-update-") as td:
            wheel = _download_server_wheel(
                self.server_url,
                self.join_token,
                self.client_id,
                Path(td),
                str(info.get("wheel_filename") or ""),
                self.use_proxy,
            )
            if wheel is None:
                self._last_server_fallback_failure_summary = "下载 server wheel 失败"
                return False
            logger.info("updater: PyPI 不可用（%s），改用 server wheel 升级到 %s",
                        reason, server_version_str)
            if self._install_wheel(wheel, server_version_str):
                if restart:
                    _restart()
                return True
            self._last_server_fallback_failure_summary = "安装 server wheel 失败"
            return False

    def _install_wheel(self, wheel_path: Path, target_version: str) -> bool:
        """用 pip 安装 server 下载的 wheel。返回是否成功**且版本确已推进到 target**。"""
        # Сам wheel — локальный файл, но его транзитивные зависимости всё равно тянутся с index — index/прокси берём
        # из того же источника, что и канал детекции, иначе wheel установится, а зависимости нет (проверка D7 это отловит).
        cmd = [
            sys.executable, "-m", "pip", "install", "--upgrade",
            str(wheel_path),
            "-q",
        ] + self.pip_network_args
        try:
            result = subprocess.run(cmd, capture_output=True,
                                    timeout=self._PIP_TIMEOUT,
                                    **self.subprocess_text_kwargs,
                                    **windowless_subprocess_kwargs())
        except subprocess.TimeoutExpired:
            logger.warning("updater: pip 装 server wheel 超过 %ds 未退出，放弃",
                           self._PIP_TIMEOUT)
            return False
        except Exception:
            logger.warning("updater: 执行 pip 安装 server wheel 失败", exc_info=True)
            return False
        if result.returncode != 0:
            logger.warning("updater: server wheel 安装失败:\n%s",
                           result.stderr.strip() or result.stdout.strip())
            return False
        # После установки проверяем: импорт работает + версия реально продвинулась; не достигнуто — считаем ошибкой,
        # иначе wheel, не поднявший версию (или вообще не импортирующийся), всё равно триггерит _restart, клиент
        # вернётся к старой версии, на следующем круге снова обновление и перезапуск — пользователя будет регулярно ронять в офлайн.
        verify_failure = self._verify_installed(target_version)
        if verify_failure:
            logger.warning("updater: server wheel %s，判失败不重启", verify_failure)
            return False
        logger.info("updater: 安装 server wheel 成功: %s", wheel_path.name)
        return True
