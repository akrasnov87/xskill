"""子进程调度器：支持守护常驻 worker 和定时运行短命任务。

子进程在独立解释器进程里运行，GIL 与 web 事件循环隔离。

沿用 ``team/client/updater.py`` AutoUpdater 的"daemon 线程 + Event.wait + 短命子进程
(带 timeout 硬上限)"范式:

- ``Popen.communicate`` **阻塞**本调度线程直到子进程退出,故同一任务天然串行、不可能
  自重叠；同时保留进程句柄，停服时可终止并回收正在运行的短命子进程;
- 调度线程只等子进程(I/O 阻塞、释放 GIL),不做任何重计算,不占 web 事件循环;
- 用 ``Event.wait(interval)`` 定时(禁 time.sleep),``stop()`` 竖旗即时中断等待。
"""
from __future__ import annotations

import logging
import os
import subprocess
import threading
from pathlib import Path

from xskill.utils.proc import windowless_subprocess_kwargs

logger = logging.getLogger("xskill.pipeline.scheduler")
WORKER_DRAIN_ENV = "XSKILL_DISTILLATION_DRAIN_TOKEN"


class IntervalSubprocessScheduler:
    """调度子进程；``persistent=True`` 时守护单个常驻子进程。"""

    def __init__(
        self,
        name: str,
        command: list[str],
        *,
        interval: float,
        timeout: float,
        persistent: bool = False,
        log_path: str | Path | None = None,
        stop_on_stdin_close: bool = False,
    ):
        if interval <= 0:
            raise ValueError("interval 必须 > 0")
        if timeout <= 0:
            raise ValueError("timeout 必须 > 0")
        self._name = name
        self._command = list(command)
        self._interval = float(interval)
        self._timeout = float(timeout)
        self._persistent = bool(persistent)
        self._log_path = Path(log_path) if log_path is not None else None
        self._stop_on_stdin_close = stop_on_stdin_close
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._process: subprocess.Popen | None = None
        self._process_lock = threading.Lock()
        self._child_env: dict[str, str] = {}
        self._drain_token: str | None = None

    def start(self, *, env: dict[str, str] | None = None) -> None:
        """幂等启动调度 daemon 线程。"""
        if self._thread is not None and self._thread.is_alive():
            return
        self._child_env = dict(env or {})
        self._drain_token = None
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._loop, name=f"xskill-sched-{self._name}", daemon=True,
        )
        self._thread.start()

    @property
    def child_pid(self) -> int | None:
        with self._process_lock:
            process = self._process
            return process.pid if process is not None and process.poll() is None else None

    @property
    def is_stopped(self) -> bool:
        return (self._thread is None or not self._thread.is_alive()) and self.child_pid is None

    def set_drain(self, token: str | None) -> None:
        """Pause/resume a worker, or defer launches for a periodic subprocess."""
        if self._persistent and not self._stop_on_stdin_close:
            raise RuntimeError("child has no cooperative control channel")
        with self._process_lock:
            self._drain_token = token
            if self._persistent:
                self._send_drain()

    def _send_drain(self) -> None:
        process = self._process
        if process is not None and process.poll() is None and not process.stdin.closed:
            command = f"drain {self._drain_token}\n" if self._drain_token else "resume\n"
            try:
                process.stdin.write(command.encode("ascii"))
                process.stdin.flush()
            except BrokenPipeError:
                # A replacement child will get the latest request on spawn.
                pass

    def stop_gracefully(self, timeout: float = 15.0) -> bool:
        """Ask a cooperative child to exit. Leave it draining on timeout."""
        if not self._stop_on_stdin_close:
            raise RuntimeError("child has no cooperative stop channel")
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout)
        return self.is_stopped

    def stop(self, timeout: float = 5.0) -> None:
        """竖停机旗、中断 wait，并终止、回收正在运行的子进程。"""
        self._stop.set()
        with self._process_lock:
            process = self._process
        if process is not None and process.poll() is None:
            try:
                process.terminate()
            except OSError:
                logger.warning(
                    "调度任务 %s 停止时 terminate 失败",
                    self._name,
                    exc_info=True,
                )
        if self._thread is not None:
            self._thread.join(timeout)

        # Между Popen и stop есть гонка: после первого чтения поток планировщика мог только что завершить spawn.
        # После join обязательно перечитать текущий хэндл, нельзя работать только со старым process.
        with self._process_lock:
            process = self._process
        if process is not None and process.poll() is None:
            try:
                process.kill()
            except OSError:
                logger.warning(
                    "调度任务 %s 停止时 kill 失败",
                    self._name,
                    exc_info=True,
                )
            if self._thread is not None:
                self._thread.join(timeout)

        # Штатный путь: сбор и очистку хэндла делает communicate()/wait(). Если поток планировщика уже вышел, но
        # хэндл ещё на месте, в конце делаем ещё один wait, чтобы завершившийся дочерний процесс не остался зомби.
        with self._process_lock:
            process = self._process
        if (
            process is not None
            and (self._thread is None or not self._thread.is_alive())
        ):
            try:
                process.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                logger.warning("调度任务 %s 停止后子进程未退出", self._name)
            except OSError:
                logger.warning(
                    "调度任务 %s 停止时 wait 失败",
                    self._name,
                    exc_info=True,
                )

    def _loop(self) -> None:
        if self._persistent:
            self._persistent_loop()
            return
        # Сначала ждём один цикл перед первым запуском: в момент startup не отбираем ресурсы у другой инициализации (по образцу AutoUpdater).
        # Event.wait вернул True — нас прервал поднятый флаг stop → выходим из цикла.
        while not self._stop.wait(self._interval):
            # Этот поток — daemon: любое непойманное исключение тихо убьёт его, и после этого профили
            # никогда больше не запустятся (процесс жив, просто не работает). Как в daemon._tick — ловим и пишем в лог.
            try:
                self._run_once()
            except Exception:  # noqa: BLE001 — граница задачи верхнего уровня, глотаем, но обязательно логируем
                logger.warning("调度任务 %s 本轮异常,下轮继续", self._name,
                               exc_info=True)

    def _persistent_loop(self) -> None:
        """守护一个常驻轻量子进程；退出后有界退避重启。"""
        while not self._stop.is_set():
            log_file = None
            try:
                popen_kwargs: dict = {
                    "stdout": subprocess.DEVNULL,
                    "stderr": subprocess.DEVNULL,
                    **windowless_subprocess_kwargs(),
                }
                if self._stop_on_stdin_close:
                    popen_kwargs["stdin"] = subprocess.PIPE
                    popen_kwargs["bufsize"] = 0
                if self._child_env:
                    popen_kwargs["env"] = {**os.environ, **self._child_env}
                if self._log_path is not None:
                    self._log_path.parent.mkdir(parents=True, exist_ok=True)
                    log_file = open(self._log_path, "ab")
                    env = popen_kwargs.get("env", os.environ.copy())
                    env["PYTHONUNBUFFERED"] = "1"
                    popen_kwargs["stdout"] = log_file
                    popen_kwargs["stderr"] = subprocess.STDOUT
                    popen_kwargs["env"] = env
                with self._process_lock:
                    if self._drain_token is not None:
                        env = popen_kwargs.setdefault("env", os.environ.copy())
                        env[WORKER_DRAIN_ENV] = self._drain_token
                    process = subprocess.Popen(self._command, **popen_kwargs)
                    self._process = process
            except OSError:
                if log_file is not None:
                    log_file.close()
                logger.warning(
                    "常驻调度任务 %s 启动子进程失败",
                    self._name,
                    exc_info=True,
                )
                if self._stop.wait(self._interval):
                    return
                continue
            if log_file is not None:
                log_file.close()
            while process.poll() is None:
                if self._stop.wait(min(self._interval, 0.5)):
                    if self._stop_on_stdin_close:
                        with self._process_lock:
                            process.stdin.close()
                        process.wait()
                        break
                    try:
                        process.terminate()
                    except OSError:
                        logger.warning(
                            "常驻调度任务 %s terminate 失败",
                            self._name,
                            exc_info=True,
                        )
                    try:
                        process.wait(timeout=self._timeout)
                    except subprocess.TimeoutExpired:
                        try:
                            process.kill()
                            process.wait()
                        except OSError:
                            logger.warning(
                                "常驻调度任务 %s kill 失败",
                                self._name,
                                exc_info=True,
                            )
                    break
            return_code = process.poll()
            with self._process_lock:
                if self._stop_on_stdin_close:
                    process.stdin.close()
                if self._process is process:
                    self._process = None
            if self._stop.is_set():
                return
            logger.warning(
                "常驻调度任务 %s 退出码=%s，%.1fs 后重启",
                self._name,
                return_code,
                self._interval,
            )
            if self._stop.wait(self._interval):
                return

    def _run_once(self) -> None:
        try:
            with self._process_lock:
                if self._drain_token is not None or self._stop.is_set():
                    return
                process = subprocess.Popen(
                    self._command,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    # Windows: без флага скрытого окна каждый цикл будет показывать пользователю чёрное окно cmd.
                    # Кодировка: вывод дочернего процесса на китайском Windows по умолчанию идёт в cp936;
                    # строгое декодирование, недопустимые байты бросят UnicodeDecodeError — он пройдёт сквозь
                    # нижележащий except (ловит только Timeout/OSError) и добьёт поток планировщика. Явно utf-8+replace:
                    # дочерний процесс — наш собственный python -m xskill._workers, везде выдаёт utf-8.
                    encoding="utf-8", errors="replace",
                    **windowless_subprocess_kwargs(),
                )
                self._process = process
        except OSError:
            logger.warning("调度任务 %s 启动子进程失败", self._name, exc_info=True)
            return

        stdout = ""
        stderr = ""
        timed_out = False
        try:
            # Покрытие гонки, когда stop() случается ровно между возвратом Popen и регистрацией хэндла.
            if self._stop.is_set() and process.poll() is None:
                process.terminate()
            try:
                stdout, stderr = process.communicate(timeout=self._timeout)
            except subprocess.TimeoutExpired:
                timed_out = True
                try:
                    process.kill()
                except OSError:
                    logger.warning(
                        "调度任务 %s 超时后 kill 失败",
                        self._name,
                        exc_info=True,
                    )
                # После kill обязателен communicate/wait, нельзя оставить завершившийся дочерний процесс зомби.
                stdout, stderr = process.communicate()
        finally:
            with self._process_lock:
                if self._process is process:
                    self._process = None

        if timed_out:
            logger.warning("调度任务 %s 超过 %.0fs 上限被杀", self._name, self._timeout)
            return
        if process.returncode != 0 and not self._stop.is_set():
            logger.warning(
                "调度任务 %s 退出码=%d stderr=%s", self._name, process.returncode,
                (stderr or stdout or "")[:500],
            )
