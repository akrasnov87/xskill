#!/usr/bin/env python3
"""
cli.py — xskill 紧凑 CLI
═══════════════════════════════════════════════════════
仅 5 个子命令（无 --no-watch / --no-ui / --skill-dir / --llm-* 这类散 flag）：
    xskill serve [--host] [--port]
    xskill registry add|remove|list <path>
    xskill search <关键词...> [--top-k]
    xskill download <skill-id>

所有筛选/格式化交给 shell（grep/awk）。状态/配置全在 ~/.xskill/。
"""

from __future__ import annotations

import argparse
import logging
import re
import sys

from xskill import __version__
from xskill._sqlite_connect import connect_with_lock
from xskill.config import set_overrides
from xskill.ecosystems import SQLITE_SPEC_BY_ECO

logger = logging.getLogger("xskill.cli")


_MANAGEMENT_COMMANDS = {
    "init", "connect", "start", "download", "upload", "generate", "import",
    "read", "rebuild", "repair-baselines", "registry",
}


def _check_persisted_cli_management() -> None:
    """Fresh CLI processes must read fixed authority before any side effect."""
    import yaml
    from xskill.config import XSKILL_HOME, get_registry_db_path, get_skill_dir
    from xskill.pipeline.distillation import DistillationStore
    from xskill.skill.write_policy import SkillWriteDenied, current_write_policy
    config_path = XSKILL_HOME / "config.yaml"
    config = yaml.safe_load(config_path.read_text(encoding="utf-8")) if config_path.exists() else {}
    config = config or {}
    if not isinstance(config, dict):
        raise ValueError("config.yaml must contain a mapping")
    root = get_skill_dir(config, xskill_home=XSKILL_HOME)
    status = DistillationStore(get_registry_db_path(xskill_home=XSKILL_HOME), root).status()
    if status["mode"] != "auto" or current_write_policy(root).mode != "auto":
        raise SkillWriteDenied("administrative writes are disabled during targeted distillation; stop serve and configure auto first")


def _cli_mutates(command: str, args) -> bool:
    if command == "registry":
        return getattr(args, "registry_action", "") != "list"
    if command == "search":
        return bool(getattr(args, "download", False))
    return command in _MANAGEMENT_COMMANDS


def _guard_cli_mutation(function):
    from functools import wraps
    @wraps(function)
    def guarded(args, *positional, **keywords):
        command = function.__name__.removeprefix("cmd_").replace("_", "-")
        if _cli_mutates(command, args):
            try:
                _check_persisted_cli_management()
            except Exception as exc:
                print(f"error: {exc}", file=sys.stderr)
                return 2
        return function(args, *positional, **keywords)
    return guarded


# ═══════════════════════════════════════════════════════════════
# Подкоманды
# ═══════════════════════════════════════════════════════════════

def cmd_serve(args, xskill) -> int:
    # --home нужен для debug-режима: сканирование экосистем смотрит только на .claude/ в этом каталоге и не трогает настоящее
    # $HOME. Требует, чтобы верхнеуровневый --debug был одновременно включён, чтобы избежать ошибочного использования в проде.
    home_root = None
    if args.home:
        if not args.debug:
            print('error: --home работает только в режиме --debug; добавьте --debug или убберите --home',
                  file=sys.stderr)
            return 2
        from pathlib import Path
        home_root = Path(args.home).expanduser().resolve()
        if not home_root.is_dir():
            print(f"error: каталог --home не существует: {home_root}", file=sys.stderr)
            return 2
    from xskill.runtime import read_status, write_running
    # ── Защита от второго экземпляра: при живом daemon отказ в запуске ──
    # Два daemon будут бороться за один и тот же registry (после rebuild старый daemon мог бы обработать первым со старой моделью).
    # read_status уже проверяет живость pid; устаревший рантайм-файл состояния не заблокирует ошибочно. --force перехватывает принудительно.
    status = read_status()
    if status.get("running") and not args.force:
        print(
            f"✗ Уже запущен демон xskill (pid {status.get('pid')}, порт {status.get('port')}).",
            file=sys.stderr,
        )
        print(
            """  Два демона будут тянуть один registry: rebuild со сменой модели может быть перехвачен старым демоном и обработан старой моделью.
  Сначала остановите его и запускайте заново; для принудительного перехвата добавьте --force.""",
            file=sys.stderr,
        )
        return 2
    write_running(port=args.port, mode="server" if args.server else "standalone")
    xskill.serve(host=args.host, port=args.port, home_root=home_root,
                 server_mode=args.server)
    return 0


@_guard_cli_mutation
def cmd_registry(args, xskill) -> int:
    action = args.registry_action
    if action == "add":
        wd = xskill.registry.add(args.path, label=args.label or "")
        print(f"Registered: {wd.path}  id={wd.id}  label={wd.label!r}")
        return 0
    if action == "remove":
        ok = xskill.registry.remove(args.path)
        print("Removed." if ok else "Not found.")
        return 0 if ok else 1
    if action == "list":
        dirs = xskill.registry.list()
        if not dirs:
            print("(no registered directories)")
            return 0
        # Порядок колонок: id  ecosystem  traj  indexed  label  path
        # ecosystem — метка источника: ``manual`` = зарегистрировано пользователем вручную; другие, например
        # ``claude_code`` = каталог экосистемы, автоматически обнаруженный (detect) при запуске daemon.
        # При одновременном использовании других инструментов (codex / opencode и т.п.) источник виден сразу.
        # Заголовок и строки данных разделяются \t; парсеру достаточно брать строки данных с именем ecosystem.
        print("ID\tECOSYSTEM\tTRAJ\tINDEXED\tLABEL\tPATH")
        for w in dirs:
            print(
                f"{w.id}\t{w.ecosystem}\t{w.traj_count}\t{w.indexed_count}\t"
                f"{w.label or '-'}\t{w.path}"
            )
        return 0
    return 1


def _standalone_watch_dir_count() -> int:
    """轻量读 registry.db 里 watch_dirs 行数（不建表、不走 facade/config）。

    用于判断本机是否有 standalone/server 数据。库文件或表不存在都视作 0
    ——这是"尚未初始化"的正常状态，不是错误，故显式查表而非吞异常。
    """
    import sqlite3
    from xskill.config import get_registry_db_path
    db = get_registry_db_path()
    if not db.is_file():
        return 0
    conn = connect_with_lock(sqlite3.connect, str(db))
    try:
        has_table = conn.execute(
            "SELECT name FROM sqlite_master "
            "WHERE type='table' AND name='watch_dirs'"
        ).fetchone()
        if not has_table:
            return 0
        return int(conn.execute("SELECT COUNT(*) FROM watch_dirs").fetchone()[0])
    finally:
        conn.close()


def cmd_registry_list_client() -> int:
    """team 客户端模式的 ``registry list``。

    瘦客户端不写 ``watch_dirs`` / ``trajectories`` 表（那是 standalone/server
    的存储），它靠实时 ``detect_known_ecosystems`` 采集 + client SQLite 状态
    记上传进度。所以这里**现算**视图：每个探测到的生态显示

        ECOSYSTEM  COLLECTED  UPLOADED  SOURCE

    - COLLECTED = 该生态 bridge 目录下 ``traj_*.json`` 数（已镜像采集的轨迹）
    - UPLOADED  = 上述轨迹里已记入 client_state.db（已上传 server）的数
    - SOURCE    = 用户真实的原生目录（如 ~/.claude/projects），非内部 bridge

    不依赖 config.yaml / XSkill 门面——纯客户端机器也能直接看。
    """
    from pathlib import Path
    from xskill.config import (
        XSKILL_HOME, get_team_client_state_path, get_team_client_cursor_path,
        get_team_client_state_db_path,
    )
    from xskill.ecosystems import detect_known_ecosystems
    from xskill.team.client.state import load_client_state
    from xskill.team.client.upload_state import TrajectoryUploadStateStore

    home = XSKILL_HOME.parent  # Из того же источника, что и XSKILL_HOME, чтобы избежать расхождения при разборе home
    # Статус загрузки разделён по каталогам серверов (вариант A) — сначала нужно прочитать состояние подключения, чтобы получить server_url и найти нужный каталог.
    # Если сервера ещё не касались (нет state), статусов загрузки нет вовсе, uploaded везде 0.
    uploaded_ids: set[str] = set()
    state_path = get_team_client_state_path()
    if state_path.is_file():
        state = load_client_state(state_path)
        store = TrajectoryUploadStateStore(
            db_path=get_team_client_state_db_path(state.server_url),
            legacy_cursor_path=get_team_client_cursor_path(state.server_url),
            home_root=home,
        )
        uploaded_ids = store.uploaded_trajectory_ids()

    dets = detect_known_ecosystems(home_root=home)
    if not dets:
        print("(no agent ecosystems detected)")
        return 0
    print("ECOSYSTEM\tCOLLECTED\tUPLOADED\tSOURCE")
    for det in dets:
        bridge = Path(det["bridge"])
        bridge_ids = (
            {p.stem for p in bridge.glob("traj_*.json")}
            if bridge.is_dir() else set()
        )
        collected = len(bridge_ids)
        uploaded = len(bridge_ids & uploaded_ids)
        print(f"{det['ecosystem']}\t{collected}\t{uploaded}\t{det['source']}")
    return 0


def _print_init_harnesses(detections: list[dict]) -> None:
    if not detections:
        print(
            'Известные harness не обнаружены (Claude Code, Codex, Cursor, OpenCode, Trae, DeepSeek Harness, ngagent).'
        )
        return
    print('На этой машине обнаружены такие harness:')
    for index, detection in enumerate(detections, 1):
        print(
            f"  [{index}] {detection['ecosystem']}  источник={detection['source']}  каталог траекторий={detection['bridge']}"
        )


def _print_init_next_steps(connected: bool) -> None:
    if connected:
        print('Подключено к team server. По умолчанию xskill traj search идёт через команду; чтобы смотреть только свою машину, добавьте --local.')
    else:
        print('Подключения к team пока нет. Локальные траектории можно искать:')
        print('  xskill traj search <запрос>')
        print("  xskill traj read <traj_id>")
    print('Подключиться к удалённой команде ради общих навыков и траекторий коллег:')
    print('  xskill connect <host:port> --token <token> --name <табельный номер>')
    print('Можно поднять собственный team server:')
    print("  xskill serve --server")


def _print_init_connect_guide(*, address: str = "") -> None:
    print('Токен запрашивайте у администратора вашего сервера — он печатается при выполнении xskill serve --server.')
    print('Не используйте публичные адреса, найденные в интернете.')
    if address:
        print('Подключиться, указав токен:')
        print(f"  xskill connect {address} --token <token> --name <табельный номер>")
    else:
        print('Чтобы подключиться позднее, выполните:')
        print('  xskill connect <host:port> --token <token> --name <табельный номер>')
    print('Можно поднять свой сервер:')
    print("  xskill serve --server")


def _init_connect_args(args, address: str, token: str, name: str | None):
    return argparse.Namespace(
        address=address,
        token=token,
        label=getattr(args, "label", "") or "",
        name=name,
        use_proxy=bool(getattr(args, "use_proxy", False)),
        foreground=False,
        no_auto_update=bool(getattr(args, "no_auto_update", False)),
        no_skill=True,
        target_root=getattr(args, "target_root", None),
        privacy=None,
    )


def _offer_optional_connect(args, connected: bool) -> None:
    """交互式可选连团队。回车或空 token 都算跳过，不让 init 失败。"""
    if connected or args.yes:
        _print_init_next_steps(connected)
        return
    print('Подключение к team server необязательно. Можно пропустить: локальный traj search уже работает.')
    print('  Enter / skip: пока не подключаться')
    print('  1: подключиться сейчас (нужны адрес и токен от администратора)')
    print('  2: показать команды запуска собственного team server')
    choice = input('Выбор: ').strip().lower()
    if choice in ("", "0", "skip", "n", "no", "none", "later"):
        print('Подключение пропущено. Локальный поиск:')
        print('  xskill traj search <запрос>')
        print("  xskill traj read <traj_id>")
        _print_init_connect_guide()
        return
    if choice in ("2", "serve", "server"):
        print('Собственный team server:')
        print("  xskill serve --server")
        print('После запуска терминал напечатает join token. Затем на этой машине или у коллег:')
        print('  xskill connect <host:port> --token <напечатанный токен> --name <табельный номер>')
        print('Не используйте публичные адреса, найденные в интернете.')
        print('Локальный поиск доступен уже сейчас: xskill traj search <запрос>')
        return
    if choice not in ("1", "c", "connect", "y", "yes"):
        print('Неизвестный вариант; подключение считается пропущенным.')
        print('Локальный поиск: xskill traj search <запрос>')
        _print_init_connect_guide()
        return
    address = input('Адрес сервера host:port (Enter = пропустить подключение): ').strip()
    if not address:
        print('Адрес не указан, подключение пропущено.')
        _print_init_connect_guide()
        return
    token = input('join token (Enter = пропустить; запрашивайте у администратора сервера): ').strip()
    if not token:
        print('Токен не указан, подключение пропущено.')
        _print_init_connect_guide(address=address)
        return
    name = input('Табельный номер / ID пользователя (Enter — можно указать позже): ').strip() or None
    print(f"Подключение к {address} …")
    code = cmd_connect(_init_connect_args(args, address, token, name))
    if code != 0:
        print('Подключиться не удалось. Локальная настройка уже завершена, можно пользоваться:')
        print('  xskill traj search <запрос>')
        print('Запустите connect после подключения.')


def _choose_helper_ecosystems(args, detections: list[dict], interactive: bool) -> list[str]:
    names = [str(row["ecosystem"]) for row in detections]
    selected = [str(item) for item in (getattr(args, "harness", None) or []) if item]
    if selected:
        unknown = [name for name in selected if name not in names]
        if unknown:
            print('warning: не обнаружены: ' + ', '.join(unknown), file=sys.stderr)
        return [name for name in selected if name in names]
    if not names:
        return []
    if (not interactive) or args.yes:
        return names
    print('В какие harness установить /xskill-helper?')
    print('  Enter или all: все    none: не устанавливать    или введите номера через запятую')
    raw = input('Выбор: ').strip().lower()
    if raw in ("", "all", "y", "yes"):
        return names
    if raw in ("none", "n", "no", "skip"):
        return []
    picked: list[str] = []
    for part in raw.replace("，", ",").split(","):
        part = part.strip()
        if not part:
            continue
        if part.isdigit():
            index = int(part)
            if 1 <= index <= len(names):
                picked.append(names[index - 1])
        elif part in names:
            picked.append(part)
    return picked


@_guard_cli_mutation
def cmd_init(args) -> int:
    """本机引导：扫描 harness、转换轨迹、可选装 /xskill-helper。

    不要求 connect。交互时可选连团队，回车或空 token 都跳过并给出后续命令。
    ``--yes`` 无头：全量扫描并把 helper 装到已扫到的 harness，不询问连接。
    """
    from pathlib import Path

    from xskill.config import get_team_client_state_path
    from xskill.ecosystems import detect_known_ecosystems
    from xskill.ecosystems.bundled_guide import install_bundled_xskill_guide
    from xskill.ecosystems.local_bootstrap import ensure_local_sessions

    interactive = not args.yes
    home = None
    if args.target_root:
        home = Path(args.target_root).expanduser().resolve()

    detections = detect_known_ecosystems(home_root=home)
    _print_init_harnesses(detections)
    connected = get_team_client_state_path().is_file()
    if connected:
        print('Team-подключение уже есть, командный поиск доступен.')
    else:
        print('Team server не подключён. Сначала завершите локальную обработку траекторий; connect не обязателен.')

    if not args.skills_only:
        print('Обработка траекторий: включена. Сканирую и преобразую локальные сессии…')
        report = ensure_local_sessions(
            home_root=home, force=args.force, skip_if_server=False,
        )
        if report.get("ran"):
            for eco, count in (report.get("bridged") or {}).items():
                print(f"  {eco}: преобразовано {count} шт.")
            for eco, err in (report.get("errors") or {}).items():
                print(f"  warning: {eco} {err}", file=sys.stderr)
        elif report.get("reason") == "already":
            print('Обработка траекторий: локальный индекс уже есть, полный проход не повторялся (добавьте --force для пересканирования).')
        print('Локальный поиск: xskill traj search <запрос>    чтение текста: xskill traj read <id>')

    if args.no_skill:
        _offer_optional_connect(args, connected)
        return 0

    chosen = _choose_helper_ecosystems(args, detections, interactive)
    if chosen:
        install_bundled_xskill_guide(target_root=home, ecosystems=chosen)
    elif detections:
        print('/xskill-helper не установлен. Позже можно снова выполнить xskill init или он установится автоматически после xskill connect.')
    _offer_optional_connect(args, connected)
    return 0


@_guard_cli_mutation
def cmd_connect(args) -> int:
    """team 瘦客户端：连上 server。

    ``xskill connect <host:port> --token <t>``  首次握手 + 落盘连接信息
    ``xskill connect``                          复用已存连接
    ``xskill connect ... --foreground``          前台阻塞跑守护循环

    默认（非 --foreground）：完成握手 / 校验连接信息后，把常驻循环交给操作系统的
    守护设施（Windows「计划任务」；Linux/WSL 优先 systemd user）在
    后台拉起，命令随即返回——用户不必一直开着终端。``--foreground`` 才是真正阻塞的
    轮询循环，也是后台任务实际 execute 的形态（见 team.client.service）。
    """
    from xskill.config import get_team_client_state_path
    from xskill.team.client.state import load_client_state

    state_path = get_team_client_state_path()

    requested_privacy = getattr(args, "privacy", None)
    if requested_privacy:
        from xskill.team.client.privacy import load_policy, save_policy
        try:
            policy = load_policy()
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        policy.local_mode = requested_privacy
        save_policy(policy)

    if args.address:
        state = _connect_handshake(args, state_path)
        if state is None:
            return 1 if args.token else 2
    else:
        try:
            state = load_client_state(state_path)
        except FileNotFoundError as e:
            print(f"error: {e}", file=sys.stderr)
            return 1

    from xskill.team.client.privacy import load_policy
    try:
        report = _privacy_report(state, load_policy(), time_budget_seconds=2.0)
    except ValueError as exc:
        report = None
        print(f"privacy: файл правил повреждён, сбор остановлен: {exc}", file=sys.stderr)
    except Exception as exc:  # noqa: BLE001 сводка — лишь отображение, не должна блокировать connect
        report = None
        print(f"privacy: не удалось подсчитать список локальных траекторий; проверьте позже через xskill privacy status: {exc}", file=sys.stderr)
    if report is not None:
        print(f"privacy: {report.mode} ({_PRIVACY_ORIGIN_LABEL[report.origin]}; "
              f"{_PRIVACY_MODE_MEANING[report.mode]})")
        total = report.upload + report.skip
        if not report.complete:
            print('  Локальных траекторий много; список проектов ещё подсчитывается — проверьте позже через xskill privacy status.')
        elif report.mode == "allowlist":
            if report.upload == 0:
                print(f"  Обнаружено {len(report.projects)} проектов, всего {total} траекторий — сейчас ничего не будет загружаться.")
            else:
                print(f"  Обнаружено {len(report.projects)} проектов, всего {total} траекторий, к загрузке {report.upload}, не загружено {report.skip}.")
            print('  Как разрешать:')
            print('    cd <каталог проекта> && xskill privacy allow     разрешить один проект')
            print('    xskill privacy review                       просмотреть по одному')
            print('    xskill privacy status                       посмотреть список')
        else:
            print(f"  Обнаружено {len(report.projects)} проектов, всего {total} траекторий — загрузка начнётся в фоне.")
            print('  Проекты, которые не нужно загружать: xskill privacy deny <path> (вступит в силу со следующего прохода сканирования; уже загруженное не удаляется)')
            print('  Переключиться на загрузку только разрешённых проектов: xskill privacy mode allowlist')

    # Установка /xskill-helper после рукопожатия или успешного переиспользования сохранённого подключения: её нужно установить до начала блокирующего цикла во foreground,
    # иначе на Linux после деградации в run_forever эта команда уже никогда не дойдёт до установки.
    if not getattr(args, "no_skill", False):
        from xskill.ecosystems.bundled_guide import install_bundled_xskill_guide
        install_bundled_xskill_guide(
            target_root=getattr(args, "target_root", None),
        )

    from xskill.team.client.service import ServiceError, get_backend
    backend = get_backend()

    # Foreground-режим, или на этой платформе ещё нет нативного постоянного фонового backend: просто блокирующе запустить демон-цикл.
    if args.foreground or not backend.supported:
        print(f"reconnecting: client_id={state.client_id}  server={state.server_url}")
        _run_team_client_forever(state, use_proxy=args.use_proxy,
                                 auto_update=not args.no_auto_update)
        return 0

    # По умолчанию (платформы с нативным backend, например Windows): запускаем в фоне средствами ОС.
    try:
        st = backend.install_and_start()
    except ServiceError as e:
        print(f"error: не удалось запустить фоновую службу: {e}", file=sys.stderr)
        print('  Сначала можно проверить подключение в переднем плане: `xskill connect --foreground`.',
              file=sys.stderr)
        return 1
    print(f"background task started: {st.get('task_name') or st.get('backend')}"
          f"  (pid={st.get('pid')})")
    print('  Состояние — `xskill status`, остановка — `xskill stop`.')
    return 0


def _connect_handshake(args, state_path):
    """带 address 的首次/重连握手：register → 落盘 state。返回 ClientState 或 None。"""
    import socket as _socket
    from xskill.team.client.state import (
        ClientState, load_client_state, save_client_state,
    )
    from xskill.team.client.daemon import register_with_server_full

    if not args.token:
        print('error: первый connect требует --token (join token печатается сервером при запуске)',
              file=sys.stderr)
        return None
    server_url = args.address
    if not server_url.startswith("http"):
        server_url = f"http://{server_url}"
    # connect с аргументами тоже по возможности не даёт идентичности «уехать»: если локальный state-файл есть, читаем существующий client_id
    # и отправляем серверу как ``claimed_client_id`` — сервер решает о продолжении использования по трём уровням (claimed/fingerprint/
    # new). state нет → existing_client_id=None; пусть сервер ищет обратно по отпечатку.
    existing_client_id: str | None = None
    if state_path.is_file():
        try:
            existing_client_id = load_client_state(state_path).client_id
        except Exception:
            # Повреждённый state-файл не блокирует переподключение — трактуем как «нет локальной идентичности», пусть сервер ищет обратно по отпечатку
            # или выдаёт новый. Повреждённый state затем будет перезаписан новым сохранением.
            existing_client_id = None
    import httpx
    # По умолчанию trust_env=False: team server — известная напрямую доступная внутренняя машина; обход корпоративного прокси
    # (SWG) и есть правильная семантика — через прокси часто получается 504, потому что выход прокси не видит server. При --use-proxy
    # снова читаем системный/переменный прокси (включая прокси из реестра Windows).
    http = httpx.Client(base_url=server_url, timeout=30.0,
                        trust_env=args.use_proxy)
    try:
        reg = register_with_server_full(
            http, token=args.token,
            label=args.label or _socket.gethostname(),
            hostname=_socket.gethostname(),
            existing_client_id=existing_client_id,
            user_name=args.name or None,
        )
        client_id = reg["client_id"]
    except Exception as e:
        print(f"error: ошибка регистрации: {e}", file=sys.stderr)
        return None
    state = ClientState(server_url=server_url, client_id=client_id,
                        join_token=args.token,
                        server_privacy_mode=(reg.get("privacy_mode")
                                             if reg.get("privacy_mode") in ("allowlist", "denylist")
                                             else None))
    save_client_state(state, state_path)
    name_hint = f"  (--name={args.name})" if args.name else ""
    print(f"connected: client_id={client_id}  server={server_url}{name_hint}")
    # P2-2.2 (Q2a): сервер выдаёт токен входа в dashboard именованному пользователю; здесь печатаем его один раз.
    # Токен идемпотентен (при переподключении тот же самый); потеряли — просто выполните connect заново и увидите снова.
    dash_token = reg.get("dashboard_token")
    if dash_token:
        print(f"Вход в dashboard: пользователь {args.name} + token {dash_token}"
              f"  (адрес дашборда сервера {server_url}/)")
    return state


def _run_team_client_forever(state, *, use_proxy: bool,
                             auto_update: bool = True) -> None:
    """构造 TeamClient 并阻塞跑守护循环。"""
    import httpx
    from xskill.config import (
        get_team_client_cursor_path, get_team_client_history_path,
        get_team_client_state_path, resolve_local_skill_dir,
    )
    from xskill.team.client.daemon import TeamClient

    http = httpx.Client(base_url=state.server_url, timeout=30.0,
                        trust_env=use_proxy)
    client = TeamClient(
        state=state, http=http,
        skill_dir=resolve_local_skill_dir(),
        cursor_path=get_team_client_cursor_path(state.server_url),
        history_path=get_team_client_history_path(state.server_url),
        auto_update=auto_update,
        use_proxy=use_proxy,
        state_path=get_team_client_state_path(),
    )
    client.run_forever()   # Блокирует


def _print_connect_status(st: dict, as_json: bool) -> None:
    """渲染 `xskill status` 输出。"""
    import json as _json
    if as_json:
        printable = {k: v for k, v in st.items() if k != "schtasks_query"}
        print(_json.dumps(printable, ensure_ascii=False, indent=2))
        return
    running = st.get("running")
    mark = "● running" if running else ("○ stopped" if st.get("installed")
                                        else "— not installed")
    print(f"connect daemon: {mark}")
    if st.get("task_name"):
        print(f"  task     : {st['task_name']} ({st.get('backend')})")
    elif st.get("unit_name"):
        print(f"  service  : {st['unit_name']} ({st.get('backend')})")
    elif st.get("backend"):
        print(f"  backend  : {st['backend']}")
    if st.get("platform"):
        print(f"  platform : {st['platform']}")
    if st.get("method"):
        print(f"  method   : {st['method']}")
    if st.get("pid"):
        print(f"  pid      : {st['pid']}")
    if st.get("log_path"):
        print(f"  log      : {st['log_path']}")
    if st.get("server_url"):
        print(f"  server   : {st['server_url']}")
    if st.get("client_id"):
        print(f"  client_id: {st['client_id']}")
    privacy = st.get("privacy")
    # Для пользователей чистого апгрейда (нет правил, denylist активен) вывод status остаётся как есть, этой строки не добавляем.
    if privacy and (privacy["mode"] == "allowlist" or privacy["rules"]["allow"] or privacy["rules"]["deny"]):
        rules = privacy["rules"]
        server_text = privacy["server_mode"] or ('не задан' if privacy["connected"] else '(не подключено)')
        print(f"  privacy  : {privacy['mode']} ({_PRIVACY_ORIGIN_LABEL[privacy['mode_origin']]}"
              f"; server {server_text})  "
              f"allow {rules['allow']}, deny {rules['deny']}; загружено {privacy['upload']} шт. / не загружено {privacy['skip']} шт.")
    if st.get("privacy_error"):
        print(f"  privacy  : файл правил повреждён, сбор остановлен: {st['privacy_error']}")
    if st.get("warning"):
        print(f"  warning  : {st['warning']}")


@_guard_cli_mutation
def cmd_start(args) -> int:
    """安装并启动 connect 常驻任务（未 connect 过则提示先 connect）。"""
    from xskill.config import get_team_client_state_path
    from xskill.team.client.service import ServiceError, get_backend
    if not get_team_client_state_path().is_file():
        print("""error: вы ещё не подключались к серверу. Сначала выполните:
  xskill connect <host:port> --token <token>""",
              file=sys.stderr)
        return 2
    try:
        st = get_backend().install_and_start()
    except ServiceError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    _print_connect_status(st, as_json=getattr(args, "json", False))
    return 0


def cmd_update(args) -> int:
    """立即检查 PyPI 是否有新版 xskill；PyPI 通道失败时走 team server wheel 回退。"""
    from packaging.version import Version
    from xskill.config import get_team_client_state_path
    from xskill.team.client.updater import (
        AutoUpdater, _current_version, _latest_pypi_version, _restart,
    )
    current = _current_version("xskill")
    if not current:
        print('error: не удалось определить текущую версию', file=sys.stderr)
        return 1
    try:
        current_version = Version(current)
    except Exception:
        current_version = None

    # Если уже выполнено подключение к team server, передаём данные подключения; при сбое PyPI можно откатиться на wheel с server.
    server_kwargs: dict = {}
    client_state_path = get_team_client_state_path()
    if client_state_path.is_file():
        from xskill.team.client.state import load_client_state
        try:
            client_state = load_client_state(client_state_path)
            server_kwargs = {
                "server_url": client_state.server_url,
                "client_id": client_state.client_id,
                "join_token": client_state.join_token,
            }
        except Exception as state_error:
            # Повреждённые данные подключения влияют только на канал отката и не должны блокировать основной путь через PyPI.
            print(f"warning: не удалось прочитать данные team-подключения, резервный канал через сервер отключён ({state_error})",
                  file=sys.stderr)
    updater = AutoUpdater(**server_kwargs, use_proxy=args.use_proxy)

    print(f"Текущая версия: {current}")
    print('Запрашиваю PyPI...')
    latest = _latest_pypi_version("xskill")
    if not latest:
        print('Не удалось запросить PyPI, пробую канал team server...')
        if current_version is not None and updater._check_server_fallback(
            current, current_version, reason="pypi_query_failed", restart=False,
        ):
            print('Обновление через wheel с team server завершено')
            return 0
        print('error: запрос к PyPI не удался и канал сервера недоступен — проверьте сеть',
              file=sys.stderr)
        return 1
    try:
        if current_version is not None and Version(latest) <= current_version:
            if updater._check_server_fallback(
                current, current_version, reason="pypi_not_ahead", restart=False,
            ):
                print('Обновление через wheel с team server завершено')
                return 0
            print(f"Уже последняя версия ({current})")
            return 0
    except Exception:
        logger.warning('Не удалось сравнить версию, возвращённую PyPI: %s', latest, exc_info=True)
    print(f"Найдена новая версия: {latest}, начинаю обновление...")
    if not updater._install(latest):
        print('Обновление через pip не удалось, пробую канал team server...')
        if current_version is not None and updater._check_server_fallback(
            current, current_version, reason="pypi_install_failed", restart=False,
        ):
            print('Обновление через wheel с team server завершено')
            return 0
        print('error: обновление не удалось — проверьте конфигурацию pip и журнал', file=sys.stderr)
        return 1
    print(f"Обновление до {latest} завершено, перезапускаюсь...")
    _restart()
    return 0  # Сюда выполнение не доходит


def cmd_dashboard(args) -> int:
    """向 server 要一条免密登录链接并打印：点开即以自己的身份进入看板。"""
    del args  # CLI handler signature compatibility.
    import json
    import urllib.error
    import urllib.request
    from xskill.config import get_team_client_state_path
    from xskill.team.client.state import load_client_state

    state_path = get_team_client_state_path()
    if not state_path.is_file():
        from xskill.runtime import read_status
        status = read_status()
        if status.get("running"):
            print(f"Локальный дашборд: http://127.0.0.1:{status.get('port')}/")
            return 0
        print("""error: нет подключения к team server и нет запущенного serve на этой машине.
  Сначала выполните: xskill connect <host:port> --token <t> --name <ваше имя>""",
              file=sys.stderr)
        return 1
    state = load_client_state(state_path)
    server_base = state.server_url.rstrip("/")
    request = urllib.request.Request(
        f"{server_base}/api/v1/team/dashboard_link",
        method="POST",
        headers={
            "X-Xskill-Token": state.join_token,
            "X-Xskill-Client": state.client_id,
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            link_info = json.loads(
                response.read().decode("utf-8", errors="strict")
            )
    except urllib.error.HTTPError as http_error:
        detail = http_error.read().decode("utf-8", "replace")[:300]
        if http_error.code == 404:
            print('error: версия server слишком стара, ссылки входа без пароля не поддерживаются (нужно ≥0.6.14), попросите администратора обновить сервер', file=sys.stderr)
        else:
            print(f"error: сервер отказался выдавать ссылку входа (HTTP {http_error.code}): "
                  f"{detail}", file=sys.stderr)
        return 1
    except Exception as network_error:
        print(f"error: нет связи с сервером: {network_error}", file=sys.stderr)
        return 1
    print(f"Пользователь: {link_info['user']}")
    print('Ссылка входа без пароля (действует 10 минут, одноразовая):')
    print(f"  {server_base}{link_info['path']}")
    print('  (если не открывается: на дашборде сервера должен быть разрешён удалённый доступ, см. настройку dashboard.public)')
    return 0


def cmd_stop(args) -> int:
    """停止并撤销 connect 常驻任务。"""
    from xskill.team.client.service import ServiceError, get_backend
    try:
        st = get_backend().stop()
    except ServiceError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    if getattr(args, "json", False):
        _print_connect_status(st, as_json=True)
        return 0
    if st.get("warning"):
        print(f"warning: {st['warning']}", file=sys.stderr)
    print("stopped.")
    return 0


def cmd_status(args) -> int:
    """汇报 connect 常驻任务状态。"""
    from xskill.team.client.service import ServiceError, get_backend
    try:
        st = get_backend().status()
    except ServiceError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    try:
        from xskill.config import get_team_client_state_path
        from xskill.team.client.privacy import default_privacy_path, load_policy
        from xskill.team.client.state import load_client_state
        state_path = get_team_client_state_path()
        state = load_client_state(state_path) if state_path.is_file() else None
        policy_path = default_privacy_path()
        policy = load_policy(policy_path)
        report = _privacy_report(state, policy, time_budget_seconds=2.0)
        st["privacy"] = {
            **report.to_dict(),
            "connected": state is not None,
            "rules": {
                "allow": sum(1 for rule in policy.projects.values() if rule.rule == "allow"),
                "deny": sum(1 for rule in policy.projects.values() if rule.rule == "deny"),
            },
        }
    except Exception as exc:  # noqa: BLE001 строка приватности — лишь отображение, не должна блокировать status
        st["privacy_error"] = str(exc)
    _print_connect_status(st, as_json=getattr(args, "json", False))
    return 0


def cmd_mcp(args) -> int:
    """`xskill mcp --stdio` — MCP-сервер (JSON-RPC 2.0 поверх stdio).

    Транспорт-специфика: stdout зарезервирован под JSON-RPC-потоки, все логи
    уходят в stderr (настраивает ``xskill.mcp.server.run_stdio``). Для OpenCode
    в конфиге сервера указывайте ``"protocol": "legacy"`` — клиент не будет
    слать зонд ``server/discover`` ревизии 2026-07-28, который этот сервер
    сознательно не поддерживает.
    """
    from xskill.mcp.server import run_stdio

    return run_stdio(debug=args.debug, quiet=args.quiet)


def cmd_stats(args) -> int:
    """token/成本统计。直接读 registry(~/.xskill/registry.db)。

    模型分布的 unknown 兜底标签复用 config 的 ``dashboard.default_model``——与看板
    口径一致，让"没记到模型名"的存量轨迹在 stats 里也归到指定模型而非 unknown。
    经 ``dashboard_attribution_defaults`` 读取：只看 dashboard 段、不校验
    llm/embedding key，config.yaml 缺失则退 'unknown'，瘦客户端无 config 也能用。
    纯展示——不改库里真实值、不影响 canary（灰度走 runner 里另一条默认 unknown 的
    路径，与此互不串）。
    """
    import json as _json
    import threading
    from xskill.config import dashboard_attribution_defaults
    from xskill.pipeline.registry import model_share, usage_summary
    from xskill.runtime import read_status
    from xskill.usage import render_stats

    unknown_model = dashboard_attribution_defaults()["model"]

    def _emit() -> None:
        s = usage_summary()
        st = read_status()
        ms = model_share(unknown_label=unknown_model)
        if args.json:
            print(_json.dumps({"status": st, "cost": s, "models": ms},
                              ensure_ascii=False, indent=2))
        else:
            print(render_stats(s, status=st, models=ms))

    if args.watch and not args.json:
        refresh_waiter = threading.Event()
        try:
            while True:
                print("\033[2J\033[H", end="")  # Очистка экрана + курсор в начало
                _emit()
                refresh_waiter.wait(2)
        except KeyboardInterrupt:
            return 0
    _emit()
    return 0


def _team_client_http_and_headers():
    """瘦客户端命令共用：读连接 state，返回 (httpx client, 鉴权头)。

    未 connect 过返回 (None, None)（调用方打印引导后退出）。
    """
    from xskill.config import get_team_client_state_path
    from xskill.team.client.state import load_client_state

    state_path = get_team_client_state_path()
    if not state_path.is_file():
        print("""error: нет подключения к team server. Сначала выполните:
  xskill connect <host:port> --token <t> --name <ваше имя>""",
              file=sys.stderr)
        return None, None
    state = load_client_state(state_path)
    import httpx
    http = httpx.Client(base_url=state.server_url, timeout=60.0, trust_env=False)
    headers = {"X-Xskill-Token": state.join_token,
               "X-Xskill-Client": state.client_id,
               "X-Xskill-Version": __version__}
    return http, headers


def _write_search_output(text: str, *, to_stderr: bool = False) -> None:
    """仅为 search 子命令做终端编码安全写入，不改变其他 CLI 输出。"""
    stream = sys.stderr if to_stderr else sys.stdout
    encoding = getattr(stream, "encoding", None) or "utf-8"
    safe_text = text.encode(
        encoding, errors="backslashreplace",
    ).decode(encoding, errors="strict")
    stream.write(safe_text)
    if not safe_text.endswith("\n"):
        stream.write("\n")


def _emit_skillhub_search_meta_warnings(
    search_meta: dict, *, has_results: bool,
) -> None:
    """根据 skill_hub/search 的 meta 向 stderr 提示空库 / BM25 降级。"""
    if search_meta.get("corpus_empty") and not has_results:
        _write_search_output(
            'warning: в SkillHub пока нет навыков для поиска (база пуста)',
            to_stderr=True,
        )
    if search_meta.get("degraded_to_bm25"):
        _write_search_output(
            'warning: семантический поиск недоступен, выполнен откат на BM25 (ключевые слова)',
            to_stderr=True,
        )


_DOWNLOAD_AGENT_OPTIONS = (
    ("claude_code", "claude-code", "Claude Code"),
    ("codex", "codex", "Codex"),
    ("nga3", "nga3", "CodeAgent3 / NGA3"),
    ("opencode", "opencode", "OpenCode"),
    ("ngagent", "ngagent", "NGAgent"),
    ("openclaw", "openclaw", "OpenClaw"),
    ("cursor", "cursor", "Cursor"),
    ("trae", "trae", "Trae"),
    ("deepseek_harness", "deepseek-harness", "DeepSeek Harness"),
)
_DOWNLOAD_AGENT_ALIASES = {
    "claude-code": "claude_code",
    "claude_code": "claude_code",
    "cc": "claude_code",
    "codex": "codex",
    "nga3": "nga3",
    "codeagent3": "nga3",
    "code-agent3": "nga3",
    "opencode": "opencode",
    "open-code": "opencode",
    "ngagent": "ngagent",
    "ng-agent": "ngagent",
    "openclaw": "openclaw",
    "open-claw": "openclaw",
    "cursor": "cursor",
    "trae": "trae",
    "deepseek-harness": "deepseek_harness",
    "deepseek_harness": "deepseek_harness",
    "dsh": "deepseek_harness",
}
_DOWNLOAD_AGENT_CHOICES = tuple(_DOWNLOAD_AGENT_ALIASES)
_DOWNLOAD_AGENT_LABELS = {
    ecosystem: label
    for ecosystem, _cli_name, label in _DOWNLOAD_AGENT_OPTIONS
}


def _source_label(row: dict) -> str:
    source = str(row.get("source") or "")
    source_path = str(row.get("source_path") or "")
    path_parts = source_path.replace("\\", "/").split("/")
    if source == "repo":
        return 'создано самодистилляцией XSkill'
    if source.startswith("上传者:"):  # data-значение бэкенда, не переводим
        who = source.split(":", 1)[1].strip()
        return f"загружено пользователем: {who}" if who else "загружено пользователем"
    if len(path_parts) >= 2 and path_parts[0] == "user_skill_hub":
        return f"Загружено пользователем ({path_parts[1]})"
    return "SkillHub"


def _match_summary(row: dict) -> str:
    match = row.get("match")
    match_parts: list[str] = []
    if isinstance(match, dict) and match.get("bm25_rank") is not None:
        match_parts.append(f"ранг по ключевым словам #{match['bm25_rank']}")
    if isinstance(match, dict) and match.get("semantic_rank") is not None:
        match_parts.append(f"ранг по семантике #{match['semantic_rank']}")
    if row.get("ux_avg") is not None:
        match_parts.append(f"ux {row['ux_avg']}")
    return "    ".join(match_parts)


def _render_search_metadata_results(results: list[dict], query: str) -> None:
    """精简渲染只读搜索结果，绝不展示本机路径或 harness 安装信息。"""
    output_lines = [
        f"Поиск: {query}",
        f"Найдено {len(results)} навыков",
        "=" * 64,
    ]
    for index, row in enumerate(results, start=1):
        if index > 1:
            output_lines.append("-" * 64)
        display_name = row.get("display_name") or row.get("name")
        output_lines.append(
            f"[{index}/{len(results)}] {display_name or row['skill_id']}"
        )
        output_lines.append(f"ID: {row['skill_id']}")
        description = " ".join(str(row.get("description") or "").split())
        if len(description) > 180:
            description = f"{description[:177].rstrip()}..."
        output_lines.append(f"Описание: {description or '(без описания)'}")
        output_lines.append(f"Источник: {_source_label(row)}")
        match_summary = _match_summary(row)
        if match_summary:
            output_lines.append(f"Совпадение: {match_summary}")
        output_lines.append(f"Загрузка: xskill download {row['skill_id']}")
    output_lines.append("=" * 64)
    _write_search_output("\n".join(output_lines))


def _render_search_results(
    results: list[dict], query: str, *, heading: str = 'Поиск',
) -> None:
    """渲染已经下载/安装的结果，不重新探测本机生态。"""
    harness_names = {
        "claude_code": "Claude Code",
        "codex": "Codex",
        "opencode": "OpenCode",
        "openclaw": "OpenClaw",
        "ngagent": "NGAgent",
        "nga3": "CodeAgent3 / NGA3",
        "cursor": "Cursor",
        "trae": "Trae",
    }
    output_lines = [
        f"{heading}: {query}",
        f"Найдено {len(results)} навыков",
        "=" * 64,
    ]
    successful_installations = 0
    for index, row in enumerate(results, start=1):
        if index > 1:
            output_lines.append("-" * 64)
        display_name = row.get("display_name") or row.get("name")
        output_lines.append(
            f"[{index}/{len(results)}] {display_name or row['skill_id']}"
        )
        output_lines.append(f"ID: {row['skill_id']}")

        description = " ".join(str(row.get("description") or "").split())
        if len(description) > 180:
            description = f"{description[:177].rstrip()}..."
        output_lines.append(f"Описание: {description or '(без описания)'}")

        source_path = str(row.get("source_path") or "")
        output_lines.append(f"Источник: {_source_label(row)}")
        if source_path:
            output_lines.append(f"  {source_path}")

        match_summary = _match_summary(row)
        if match_summary:
            output_lines.append(f"Совпадение: {match_summary}")

        installation_records = row.get("installations")
        if not isinstance(installation_records, list):
            installation_records = []
        local_path = row.get("path")
        if local_path:
            output_lines.append(f"Локально: {local_path}")
        successful_groups: dict[tuple[str, str], list[str]] = {}
        failed_records: list[dict] = []
        for record in installation_records:
            if not isinstance(record, dict):
                continue
            ecosystem = str(record.get("ecosystem") or "")
            harness_name = harness_names.get(ecosystem, ecosystem)
            if record.get("status") == "installed":
                group_key = (
                    str(record.get("target") or ""),
                    str(record.get("mode") or ""),
                )
                names = successful_groups.setdefault(group_key, [])
                if harness_name and harness_name not in names:
                    names.append(harness_name)
                successful_installations += 1
            elif record.get("status") == "failed":
                failed_record = dict(record)
                failed_record["harness_name"] = harness_name
                failed_records.append(failed_record)
        if successful_groups or failed_records:
            output_lines.append('Установлено в:')
        for (target, mode), names in successful_groups.items():
            output_lines.append(f"  [успешно] {' / '.join(names)} [{mode}]")
            output_lines.append(f"    {target}")
        for record in failed_records:
            error_text = " ".join(str(record.get("error") or "").split())
            output_lines.append(
                f"  [ошибка] {record['harness_name']}: установка не удалась"
            )
            output_lines.append(
                f"    цель: {record.get('target') or '(неизвестно)'}"
            )
            output_lines.append(
                f"    причина: {error_text or 'установщик не сообщил причину ошибки'}"
            )
    output_lines.append("=" * 64)
    output_lines.append(
        f"Готово: {len(results)} навыков, "
        f"{successful_installations} записей установки в harness"
    )
    _write_search_output("\n".join(output_lines))


def _safe_search_http_error(response) -> dict:
    """只从已知结构化错误中提取安全字段，绝不回显原始响应。"""
    canonical_messages = {
        "SKILL_HUB_SOURCE_UNAVAILABLE": 'Источник SkillHub временно недоступен',
        "SKILL_HUB_SEARCH_FAILED": 'На сервере произошла ошибка при выполнении поиска SkillHub',
    }
    try:
        response_payload = response.json()
    except (TypeError, ValueError) as parse_error:
        error_type = (
            "TypeError" if isinstance(parse_error, TypeError) else "ValueError"
        )
        logging.getLogger("xskill.cli").warning(
            "search error JSON parse failed http_status=%s error_type=%s",
            int(response.status_code), error_type,
        )
        response_payload = {}
    if not isinstance(response_payload, dict):
        response_payload = {}
    raw_code = response_payload.get("code")
    code = raw_code if raw_code in canonical_messages else "HTTP_ERROR"
    message = canonical_messages.get(
        code, 'Сервер не предоставил структурированную ошибку, безопасную для отображения',
    )
    raw_request_id = response_payload.get("request_id")
    response_headers = getattr(response, "headers", {})
    header_request_id = (
        response_headers.get("X-Request-ID")
        if hasattr(response_headers, "get") else None
    )
    request_id = None
    if (
        isinstance(raw_request_id, str)
        and re.fullmatch(r"search-[0-9a-f]{16}", raw_request_id) is not None
        and header_request_id == raw_request_id
    ):
        request_id = raw_request_id
    safe_error = {
        "http_status": int(response.status_code),
        "code": code,
        "message": message[:200],
        "request_id": request_id,
    }
    if isinstance(response_payload.get("retryable"), bool):
        safe_error["retryable"] = response_payload["retryable"]
    return safe_error


def _normalize_download_agents(raw_agents: list[str]) -> list[str]:
    normalized: list[str] = []
    for raw_agent in raw_agents:
        canonical = _DOWNLOAD_AGENT_ALIASES.get(
            str(raw_agent).strip().lower(),
        )
        if canonical is None:
            raise ValueError(f"unsupported agent: {raw_agent}")
        if canonical not in normalized:
            normalized.append(canonical)
    return normalized


def _detected_download_agents() -> list[str]:
    from pathlib import Path
    from xskill.ecosystems import detect_known_ecosystems

    detected = {
        str(record.get("ecosystem") or "")
        for record in detect_known_ecosystems(home_root=Path.home())
        if isinstance(record, dict)
    }
    return [
        ecosystem for ecosystem, _cli_name, _label
        in _DOWNLOAD_AGENT_OPTIONS
        if ecosystem in detected
    ]


def _stdin_is_interactive() -> bool:
    return bool(getattr(sys.stdin, "isatty", lambda: False)())


def _prompt_download_agents(candidates: list[str]) -> list[str] | None:
    """用无依赖的编号多选询问 harness；None 表示用户取消。"""
    lines = ['Harness для установки (можно выбрать несколько): ']
    for index, ecosystem in enumerate(candidates, start=1):
        lines.append(
            f"  {index}. {_DOWNLOAD_AGENT_LABELS[ecosystem]}"
        )
    lines.append('Введите номера (через запятую/пробел); Enter — выбрать все; q — отмена. ')
    _write_search_output("\n".join(lines), to_stderr=True)
    while True:
        sys.stderr.write("> ")
        sys.stderr.flush()
        raw_selection = sys.stdin.readline()
        if raw_selection == "":
            return None
        selection = raw_selection.strip().lower()
        if selection in {"q", "quit", "cancel"}:
            return None
        if not selection:
            return list(candidates)
        tokens = [
            token for token in re.split(r"[\s,]+", selection) if token
        ]
        try:
            indexes = [int(token) for token in tokens]
        except ValueError:
            indexes = []
        if (
            indexes and all(1 <= index <= len(candidates) for index in indexes)
        ):
            return list(dict.fromkeys(
                candidates[index - 1] for index in indexes
            ))
        _write_search_output(
            f"Введите номер от 1 до {len(candidates)}, либо q для отмены.",
            to_stderr=True,
        )


def _select_download_agents(args) -> tuple[list[str] | None, int]:
    """解析 download 的自动/交互选择；返回 (agents, rc)。"""
    try:
        explicit_agents = _normalize_download_agents(
            list(getattr(args, "agent", None) or [])
        )
    except ValueError as agent_error:
        _write_search_output(
            f"error: {agent_error}", to_stderr=True,
        )
        return None, 2

    if bool(getattr(args, "yes", False)):
        selected = explicit_agents or _detected_download_agents()
        if not selected:
            _write_search_output(
                'warning: устанавливаемые harness не обнаружены; навык будет только постоянно загружен, также можно установить явно через --agent <name> -y.',
                to_stderr=True,
            )
        return selected, 0

    if not _stdin_is_interactive():
        _write_search_output(
            'error: текущий терминал не интерактивный; используйте повторяемый --agent <name> с -y или только -y для автовыбора обнаруженных harness.',
            to_stderr=True,
        )
        return None, 2
    candidates = explicit_agents or _detected_download_agents()
    if not candidates:
        _write_search_output(
            'warning: устанавливаемые harness не обнаружены; навык будет только постоянно загружен, также можно установить явно через --agent <name> -y.',
            to_stderr=True,
        )
        return [], 0
    selected = _prompt_download_agents(candidates)
    if selected is None:
        _write_search_output('Загрузка отменена.', to_stderr=True)
        return None, 0
    return selected, 0


def cmd_search_hub(args, http=None, headers=None) -> int:
    """`xskill search <query>` —— 默认只搜元信息。

    结果由 BM25 关键词与语义向量混合检索自产 skill 与 SkillHub；语义服务
    不可用时退化为 BM25。下载由 ``xskill download <skill-id>`` 显式执行。
    ``--download`` 兼容旧 search：把全部命中放进 10 槽 LRU 并自动安装到
    已检测 harness。
    ``http``/``headers`` 参数仅测试注入用。
    """
    import json as _json
    import httpx

    if http is None:
        http, headers = _team_client_http_and_headers()
        if http is None:
            return 1
    query = " ".join(args.terms).strip()
    try:
        resp = http.get("/api/v1/team/skill_hub/search",
                        params={"query": query, "limit": args.top_k},
                        headers=headers)
        if resp.status_code == 404:
            _write_search_output(
                'error: версия server слишком стара, поиск SkillHub не поддерживается (нужно ≥0.6.17), попросите администратора обновить сервер',
                to_stderr=True,
            )
            return 1
        if resp.status_code != 200:
            safe_error = _safe_search_http_error(resp)
            if args.json:
                _write_search_output(_json.dumps(
                    {"error": safe_error}, ensure_ascii=True, indent=2,
                ))
            else:
                error_lines = [
                    f"error: поиск не удался, HTTP {safe_error['http_status']}",
                    f"  причина: {safe_error['message']}",
                ]
                if safe_error["request_id"]:
                    error_lines.append(
                        f"  ID ошибки: {safe_error['request_id']}"
                    )
                _write_search_output(
                    "\n".join(error_lines), to_stderr=True,
                )
            return 1
        payload = resp.json()
        results = payload.get("results", [])
        search_meta = payload.get("meta") or {}
        _emit_skillhub_search_meta_warnings(search_meta, has_results=bool(results))
        if not results:
            if args.json:
                _write_search_output("[]")
            else:
                if search_meta.get("corpus_empty"):
                    _write_search_output('В SkillHub пока нет навыков для поиска')
                else:
                    _write_search_output('В SkillHub нет подходящих навыков')
            return 0
        if getattr(args, "download", False):
            from xskill.config import XSKILL_HOME
            from xskill.team.client.search_slots import SearchSlots

            slots = SearchSlots(xskill_home=XSKILL_HOME)
            installed = []
            for result in results:
                bundle = http.get(
                    f"/api/v1/team/skill/{result['skill_id']}/bundle",
                    headers=headers,
                )
                if bundle.status_code != 200:
                    _write_search_output(
                        f"warning: не удалось загрузить {result['skill_id']}, HTTP {bundle.status_code}",
                        to_stderr=True,
                    )
                    continue
                slot_result = slots.install(
                    result, bundle.content, query=query,
                    return_details=True,
                )
                local_path = slot_result["cache_path"]
                installed_entry = dict(result)
                installed_entry["name"] = (
                    result.get("display_name") or result["skill_id"]
                )
                installed_entry["path"] = str(local_path)
                installed_entry["cache_path"] = str(local_path)
                installed_entry["installations"] = [
                    dict(record)
                    for record in slot_result["installations"]
                ]
                installed.append(installed_entry)
    except (httpx.HTTPError, OSError) as network_error:
        _write_search_output(
            f"error: не удалось подключиться к team server ({type(network_error).__name__}): сервер, возможно, не отвечает — проверьте сеть или обратитесь к администратору",
            to_stderr=True,
        )
        return 1
    output_results = (
        installed if getattr(args, "download", False) else results
    )
    if args.json:
        _write_search_output(_json.dumps(
            output_results, ensure_ascii=True, indent=2,
        ))
        return 0
    if getattr(args, "download", False):
        _render_search_results(output_results, query)
    else:
        _render_search_metadata_results(output_results, query)
    return 0


def _clip_search_description(text: str) -> str:
    description = " ".join(str(text or "").split())
    if len(description) > 180:
        return f"{description[:177].rstrip()}..."
    return description


def _traj_search_extra_flags(args) -> str:
    if getattr(args, "local", False):
        return "--local"
    return ""


def _render_traj_search_lines(
    hits: list[dict], query: str, *, meta: dict | None = None, extra_flags: str = "",
) -> None:
    from xskill.traj_browse import format_listing

    info = meta or {}
    total = int(info.get("total") if info.get("total") is not None else len(hits))
    page = int(info.get("page") or 1)
    page_size = int(info.get("page_size") or max(len(hits), 1))
    _write_search_output(format_listing(
        query, hits, total=total, page=page, page_size=page_size,
        extra_flags=extra_flags,
    ))


def _traj_match_line(hit: dict) -> str:
    labels: list[str] = []
    for item in hit.get("sources") or []:
        name = str(item)
        if name == "vector":
            labels.append('семантика')
        elif name == "keyword":
            labels.append('ключевые слова')
        elif name:
            labels.append(name)
    score = f"{float(hit.get('score') or 0.0):.3f}"
    if labels:
        return f"{score} ({', '.join(labels)})"
    return score


def _render_search_kind_hits(
    hits: list[dict], query: str, *, kind: str, meta: dict | None = None,
) -> None:
    unknown = list((meta or {}).get("unknown_names") or [])
    if unknown:
        _write_search_output(
            'warning: нераспознанные табельные номера: ' + ', '.join(unknown),
            to_stderr=True,
        )
    if kind != "atom":
        _render_traj_search_lines(
            hits, query, meta=meta, extra_flags=str((meta or {}).get("extra_flags") or ""),
        )
        return
    if not hits:
        if (meta or {}).get("corpus_empty"):
            _write_search_output(
                'Индекс атомов ещё не построен или для указанных табельных номеров пока нет каталогов для поиска',
            )
        else:
            _write_search_output(f"По атомам совпадений нет: {query}")
        return
    count_label = f"Найдено {len(hits)} атомов"
    output_lines = [
        f"Поиск: {query}",
        count_label,
        "=" * 64,
    ]
    for index, hit in enumerate(hits, start=1):
        if index > 1:
            output_lines.append("-" * 64)
        title = (
            hit.get("intent")
            or hit.get("summary")
            or hit.get("traj_id")
            or "(unnamed)"
        )
        description = hit.get("summary") or ""
        output_lines.append(f"[{index}/{len(hits)}] {title}")
        output_lines.append(f"ID траектории: {hit.get('traj_id') or '-'}")
        output_lines.append(f"Табельный номер: {hit.get('user') or '(неизвестно)'}")
        if hit.get("atom_id"):
            output_lines.append(f"ID атома: {hit['atom_id']}")
        start = hit.get("offset_start")
        end = hit.get("offset_end")
        if start is not None or end is not None:
            output_lines.append(f"Строки: L{start}-L{end}")
        output_lines.append(
            f"Описание: {_clip_search_description(description) or '(без описания)'}"
        )
        output_lines.append(f"Совпадение: {_traj_match_line(hit)}")
        used = [str(item) for item in (hit.get("used_skills") or []) if item]
        if used:
            output_lines.append('Использованные навыки: ' + ', '.join(used))
    output_lines.append("=" * 64)
    _write_search_output("\n".join(output_lines))


def _local_traj_md_hint() -> str:
    """``--local`` 时告诉 agent 本机 traj_*.md 在哪，方便用 harness 自带 grep。"""
    from xskill.traj_search import iter_local_bridge_session_dirs

    directories = [
        str(path) for _label, path in iter_local_bridge_session_dirs()
        if path.is_dir()
    ]
    if not directories:
        return (
            'На этой машине ещё нет ~/.xskill/*_sessions. Выполните xskill init, затем ищите traj_*.md в этих каталогах через grep самого harness.'
        )
    lines = [
        'Каталоги с исходными траекториями на этой машине; внутри можно искать traj_*.md через grep самого harness:',
    ]
    lines.extend(f"  {directory}" for directory in directories)
    return "\n".join(lines)


def _write_local_traj_md_hint(*, json_mode: bool) -> None:
    _write_search_output(_local_traj_md_hint(), to_stderr=json_mode)


def _maybe_bootstrap_local_traj() -> None:
    """standalone 或 --local 时，首次把本机 harness 会话转成可搜轨迹。

    提示一律打 stderr，避免污染 ``--json`` 的 stdout。
    """
    from xskill.ecosystems.local_bootstrap import ensure_local_sessions

    report = ensure_local_sessions()
    if not report.get("ran"):
        return
    harnesses = [str(name) for name in (report.get("harnesses") or [])]
    new_count = sum((report.get("bridged") or {}).values())
    if harnesses:
        message = (
            f"Локально просканировано: {(', '.join(harnesses))}, преобразовано {new_count} новых сессий. Дальше доступен xskill traj search."
        )
    else:
        message = (
            'Harness вроде Claude Code, Codex, Cursor не обнаружены. Установите один из них и снова выполните xskill init.'
        )
    _write_search_output(message, to_stderr=True)


def cmd_search_traj(args, http=None, headers=None) -> int:
    """`xskill traj search <query>` —— 搜已上传轨迹文件，不经拆分代理。"""
    return _cmd_search_kind(args, kind="traj", http=http, headers=headers)


def cmd_search_atom(args, http=None, headers=None) -> int:
    """`xskill atom search <query>` —— 搜已拆好的 Atom。

    Atom 是拆分代理的中间产物，粒度可能随版本变化。
    """
    return _cmd_search_kind(args, kind="atom", http=http, headers=headers)


def _cmd_search_kind(args, *, kind: str, http=None, headers=None) -> int:
    from xskill.traj_search import parse_search_names

    terms = [str(item) for item in (getattr(args, "terms", None) or []) if item]
    cards = bool(getattr(args, "cards", False)) if kind == "traj" else False
    id_mode = bool(cards and terms and all(item.startswith("traj_") for item in terms))
    query = "" if id_mode else " ".join(terms).strip()
    usage = "xskill atom search <query>" if kind == "atom" else "xskill traj search <query>"
    if not query and not id_mode:
        _write_search_output(f"error: использование: {usage}", to_stderr=True)
        return 2
    page = int(getattr(args, "page", 1) or 1)
    if page < 1:
        _write_search_output('error: --page начинается с 1', to_stderr=True)
        return 2
    names = parse_search_names(getattr(args, "name", "") or "")
    force_team = getattr(args, "team", False)
    force_local = getattr(args, "local", False)
    extra = _traj_search_extra_flags(args) if kind == "traj" else ""
    if force_local:
        return _cmd_search_kind_local(
            query, kind=kind, top_k=args.top_k, json_mode=args.json, names=names,
            announce_local_dirs=True, cards=cards, page=page, card_ids=terms if id_mode else None,
            extra_flags=extra,
        )
    if force_team:
        return _cmd_search_kind_team(
            query, kind=kind, args=args, http=http, headers=headers, names=names,
            cards=cards, page=page, card_ids=terms if id_mode else None,
        )
    from xskill.runtime import role
    if role() == "client":
        return _cmd_search_kind_team(
            query, kind=kind, args=args, http=http, headers=headers, names=names,
            cards=cards, page=page, card_ids=terms if id_mode else None,
        )
    return _cmd_search_kind_local(
        query, kind=kind, top_k=args.top_k, json_mode=args.json, names=names,
        cards=cards, page=page, card_ids=terms if id_mode else None,
        extra_flags=extra,
    )


def _cmd_search_kind_local(
    query: str, *, kind: str, top_k: int, json_mode: bool, names: list[str],
    announce_local_dirs: bool = False, cards: bool = False, page: int = 1,
    card_ids: list[str] | None = None, extra_flags: str = "",
) -> int:
    import json as _json

    from xskill.traj_search import search_indexed_atoms

    if names:
        _write_search_output(
            'warning: --name работает только в team-поиске; локальный поиск его игнорирует',
            to_stderr=True,
        )
    if kind == "traj":
        _maybe_bootstrap_local_traj()
        return _cmd_search_traj_local(
            query, json_mode=json_mode, cards=cards, page=page,
            card_ids=card_ids, extra_flags=extra_flags,
            announce_local_dirs=announce_local_dirs, top_k=top_k,
        )
    try:
        hits = search_indexed_atoms(query, top_k=top_k)
    except Exception as search_error:
        _write_search_output(
            f"error: локальный поиск по атомам не удался ({type(search_error).__name__})",
            to_stderr=True,
        )
        return 1
    if json_mode:
        _write_search_output(_json.dumps(hits, ensure_ascii=True, indent=2))
        return 0
    from xskill.pipeline.registry import all_index_paths

    meta = {"corpus_empty": not hits and not all_index_paths()}
    _render_search_kind_hits(hits, query, kind="atom", meta=meta)
    return 0


def _cmd_search_traj_local(
    query: str, *, json_mode: bool, cards: bool, page: int,
    card_ids: list[str] | None, extra_flags: str,
    announce_local_dirs: bool, top_k: int,
) -> int:
    import json as _json

    from xskill.traj_browse import (
        CARDS_MAX,
        LIST_PAGE,
        find_query_hits,
        format_cards,
        listing_rows,
        page_slice,
        format_listing,
    )

    try:
        if card_ids:
            ordered_ids = list(card_ids)
            matches = []
        else:
            matches = find_query_hits(query)
            ordered_ids = [hit.traj_id for hit in matches]
        if cards:
            size = CARDS_MAX
            shown_ids = page_slice(ordered_ids, page, size)
            leftover = max(0, len(ordered_ids) - ((page - 1) * size + len(shown_ids)))
            text = format_cards(
                shown_ids, leftover=leftover, query=query,
                page=page, extra_flags=extra_flags,
            )
            if json_mode:
                _write_search_output(_json.dumps(
                    {"text": text, "traj_ids": shown_ids, "page": page, "total": len(ordered_ids)},
                    ensure_ascii=True, indent=2,
                ))
            else:
                _write_search_output(text)
        else:
            if card_ids:
                _write_search_output(
                    'error: при указании traj_id добавьте --cards',
                    to_stderr=True,
                )
                return 2
            size = max(1, min(int(top_k or LIST_PAGE), LIST_PAGE))
            shown = listing_rows(page_slice(matches, page, size))
            if json_mode:
                _write_search_output(_json.dumps(shown, ensure_ascii=True, indent=2))
            else:
                _write_search_output(format_listing(
                    query, shown, total=len(matches), page=page, page_size=size,
                    extra_flags=extra_flags,
                ))
    except Exception as search_error:
        _write_search_output(
            f"error: локальный поиск по траекториям не удался ({type(search_error).__name__})",
            to_stderr=True,
        )
        return 1
    if announce_local_dirs:
        _write_local_traj_md_hint(json_mode=json_mode)
    return 0


def _cmd_search_kind_team(
    query: str, *, kind: str, args, http=None, headers=None, names: list[str],
    cards: bool = False, page: int = 1, card_ids: list[str] | None = None,
) -> int:
    import json as _json
    import httpx

    if http is None:
        http, headers = _team_client_http_and_headers()
        if http is None:
            return 1
    params: dict[str, object] = {"query": query, "limit": args.top_k}
    if kind == "traj":
        params["page"] = page
        if cards:
            params["cards"] = "1"
        if card_ids:
            params["ids"] = ",".join(card_ids)
    if names:
        params["names"] = ",".join(names)
    path = (
        "/api/v1/team/atoms/search"
        if kind == "atom"
        else "/api/v1/team/trajectories/search"
    )
    label = "Atom" if kind == "atom" else 'траектория'
    try:
        resp = http.get(path, params=params, headers=headers)
    except (httpx.HTTPError, OSError) as network_error:
        _write_search_output(
            f"error: не удалось подключиться к team server ({type(network_error).__name__}): сервер, возможно, не отвечает — проверьте сеть или обратитесь к администратору",
            to_stderr=True,
        )
        return 1
    if resp.status_code == 404:
        _write_search_output(
            f"error: версия сервера слишком стара, {label}: поиск не поддерживается, попросите администратора обновить сервер",
            to_stderr=True,
        )
        return 1
    if resp.status_code != 200:
        _write_search_output(
            f"error: {label}, поиск не удался, HTTP {resp.status_code}",
            to_stderr=True,
        )
        return 1
    payload = resp.json()
    hits = payload.get("results") or []
    meta = payload.get("meta") or {}
    if args.json:
        if kind == "traj" and payload.get("text"):
            _write_search_output(_json.dumps(payload, ensure_ascii=True, indent=2))
        else:
            _write_search_output(_json.dumps(hits, ensure_ascii=True, indent=2))
        return 0
    if kind == "traj" and payload.get("text"):
        _write_search_output(str(payload["text"]))
        return 0
    if kind == "traj":
        meta = dict(meta)
        meta["extra_flags"] = ""
        _render_search_kind_hits(hits, query, kind=kind, meta=meta)
        return 0
    _render_search_kind_hits(hits, query, kind=kind, meta=meta)
    return 0


@_guard_cli_mutation
def cmd_search(args) -> int:
    """`xskill search` 部署模式自适应入口（#201）。

    只搜 skill。轨迹与 Atom 走 ``xskill traj search``、``xskill atom search``，
    不再看查询词首词。``--team`` / ``--local`` 显式覆盖 >
    team client 状态文件（已 connect → SkillHub 路径）> 本地技能库路径。
    """
    if getattr(args, "team", False):
        return cmd_search_hub(args)
    if getattr(args, "local", False):
        return _cmd_search_local(args)
    from xskill.runtime import role
    if role() == "client":
        return cmd_search_hub(args)
    return _cmd_search_local(args)


def _cmd_search_local(args, *, post=None) -> int:
    """本地技能库搜索：优先本机 daemon 语义检索，不可用时回退 BM25。

    降级必须对用户可见（stderr 警告），不静默空结果也不 traceback——
    与 server 端 skill_hub「语义不可用退化 BM25」同一契约。
    ``post`` 参数仅测试注入用。
    """
    import json as _json

    from xskill.runtime import read_status

    query = " ".join(args.terms).strip()
    if getattr(args, "download", False):
        _write_search_output(
            'warning: --download работает только в team-режиме; локальные навыки уже на этой машине, игнорируется',
            to_stderr=True,
        )

    st = read_status()
    hits: list[dict] = []
    semantic_ok = False
    if st.get("running") and st.get("port"):
        if post is None:
            import httpx

            def post(url, **kw):
                return httpx.post(url, trust_env=False, timeout=15.0, **kw)
        try:
            resp = post(
                f"http://127.0.0.1:{st['port']}/api/v1/skills/search",
                json={"query": query, "top_k": args.top_k},
            )
            if resp.status_code == 200:
                data = resp.json()
                # Совместимость с исторической пустой обёрткой индекса в виде dict (форма из #46 Bug A): приводим к list
                if isinstance(data, dict):
                    data = data.get("results", [])
                if isinstance(data, list):
                    semantic_ok = True
                    hits = [h for h in data if isinstance(h, dict)]
        except Exception as search_error:  # noqa: BLE001 — деградационный путь обязан быть накрыт
            logger.debug("local semantic search failed: %s", search_error)

    used_bm25 = False
    if not hits:
        if not st.get("running"):
            _write_search_output(
                '⚠ локальный демон не запущен (сначала `xskill serve`); этот поиск выполнен по ключевым словам BM25',
                to_stderr=True,
            )
        elif not semantic_ok:
            _write_search_output(
                '⚠ локальный семантический поиск недоступен (embedding не настроен или индекс отсутствует); этот поиск выполнен по ключевым словам BM25',
                to_stderr=True,
            )
        bm25_hits = _local_bm25_hits(query, top_k=args.top_k)
        if bm25_hits and semantic_ok:
            _write_search_output(
                '⚠ в семантическом индексе нет совпадений (индекс не построен или embedding не настроен); ниже — результаты сопоставления по ключевым словам BM25',
                to_stderr=True,
            )
        hits = bm25_hits
        used_bm25 = True

    if getattr(args, "json", False):
        _write_search_output(_json.dumps(hits, ensure_ascii=True, indent=2))
        return 0
    if not hits:
        _write_search_output('В локальной библиотеке навыков нет совпадений')
        return 0
    _render_local_search_results(hits, query, keyword_only=used_bm25)
    return 0


def _local_bm25_hits(query: str, *, top_k: int) -> list[dict]:
    """对本地 skill 的 name+description+tags 做 BM25 关键词检索。

    分词复用 skillhub 的 ``_tokenize``（ASCII 切词 + 中文 bigram），打分
    复用 skillhub 的 Lucene 风格公式 ``log(1 + (N-df+0.5)/(df+0.5))``
    （k1=1.2, b=0.75）——IDF 恒正，本地小语料（几个 skill）不会像
    BM25Okapi 那样把全部分数压成 0。"""
    import math

    from xskill.config import resolve_local_skill_dir
    from xskill.recommend.skillhub import BM25_B, BM25_K1, _tokenize
    from xskill.skill.skill import _load_skill

    skill_dir = resolve_local_skill_dir()
    entries: list[dict] = []
    if skill_dir.exists():
        for d in sorted(skill_dir.iterdir()):
            if not d.is_dir() or d.name.startswith("."):
                continue
            fm, _body, _path = _load_skill(d)
            if not fm:
                continue
            meta = fm.get("metadata", {}) or {}
            description = (fm.get("description") or "").strip()
            tags = [str(t) for t in (meta.get("tags", []) or [])]
            entries.append({
                "skill_name": d.name,
                "description": description,
                "tags": tags,
                "version": int(meta.get("version", 0) or 0),
                "text": " ".join([d.name, description, *tags]),
            })

    query_tokens = set(_tokenize(query))
    if not entries or not query_tokens:
        return []
    corpus = [_tokenize(e["text"]) for e in entries]
    doc_count = len(corpus)
    avg_doc_len = sum(len(doc) for doc in corpus) / doc_count
    if avg_doc_len == 0:
        return []
    doc_freq = {
        token: sum(1 for doc in corpus if token in doc)
        for token in query_tokens
    }
    scores: list[float] = []
    for doc in corpus:
        score = 0.0
        for token in query_tokens:
            tf = doc.count(token)
            if tf == 0 or doc_freq[token] == 0:
                continue
            idf = math.log(
                1 + (doc_count - doc_freq[token] + 0.5)
                / (doc_freq[token] + 0.5)
            )
            denominator = tf + BM25_K1 * (
                1 - BM25_B + BM25_B * len(doc) / avg_doc_len
            )
            score += idf * tf * (BM25_K1 + 1) / denominator
        scores.append(score)
    ranked = sorted(
        zip(entries, scores), key=lambda pair: pair[1], reverse=True,
    )
    out: list[dict] = []
    for entry, score in ranked[:top_k]:
        if score <= 0:
            continue
        hit = {k: v for k, v in entry.items() if k != "text"}
        hit["bm25_score"] = float(score)
        out.append(hit)
    return out


def _render_local_search_results(
    hits: list[dict], query: str, *, keyword_only: bool,
) -> None:
    """渲染本地技能库搜索结果（本机 skill，无下载步骤）。"""
    mode_label = 'BM25 (ключевые слова)' if keyword_only else 'семантика'
    output_lines = [
        f"Поиск: {query} (локальная библиотека навыков, {mode_label})",
        f"Найдено {len(hits)} навыков",
        "=" * 64,
    ]
    for index, row in enumerate(hits, start=1):
        if index > 1:
            output_lines.append("-" * 64)
        output_lines.append(
            f"[{index}/{len(hits)}] {row.get('skill_name') or '(unnamed)'}"
        )
        description = " ".join(str(row.get("description") or "").split())
        if len(description) > 180:
            description = f"{description[:177].rstrip()}..."
        output_lines.append(f"Описание: {description or '(без описания)'}")
        if row.get("similarity") is not None:
            output_lines.append(f"Совпадение: семантическое сходство {row['similarity']:.4f}")
        elif row.get("bm25_score") is not None:
            output_lines.append(f"Совпадение: BM25 {row['bm25_score']:.2f}")
    output_lines.append("=" * 64)
    _write_search_output("\n".join(output_lines))


@_guard_cli_mutation
def cmd_download(args, http=None, headers=None) -> int:
    """`xskill download <skill-id>` —— 显式下载并持久安装一个搜索结果。"""
    import json as _json
    import zipfile
    import httpx
    from xskill.config import XSKILL_HOME
    from xskill.team.client.search_slots import DownloadedSkills

    skill_id = str(args.skill_id).strip()
    if (
        not skill_id or skill_id in {".", ".."}
        or "/" in skill_id or "\\" in skill_id or "\x00" in skill_id
    ):
        _write_search_output('error: недопустимый ID навыка', to_stderr=True)
        return 2
    if http is None:
        http, headers = _team_client_http_and_headers()
        if http is None:
            return 1
    selected_agents, selection_rc = _select_download_agents(args)
    if selected_agents is None:
        return selection_rc
    try:
        metadata_response = http.get(
            f"/api/v1/team/skill_hub/entry/{skill_id}",
            headers=headers,
        )
        if metadata_response.status_code != 200:
            _write_search_output(
                f"error: навык для загрузки не найден (HTTP "
                f"{metadata_response.status_code})",
                to_stderr=True,
            )
            return 1
        result = metadata_response.json().get("result")
        if not isinstance(result, dict):
            _write_search_output(
                'error: сервер вернул некорректные метаданные навыка',
                to_stderr=True,
            )
            return 1
        bundle = http.get(
            f"/api/v1/team/skill/{skill_id}/bundle",
            headers=headers,
        )
        if bundle.status_code != 200:
            _write_search_output(
                f"error: не удалось загрузить навык (HTTP {bundle.status_code})",
                to_stderr=True,
            )
            return 1
        manager = DownloadedSkills(xskill_home=XSKILL_HOME)
        installed = manager.install(
            result, bundle.content, ecosystems=selected_agents,
            return_details=True,
        )
        output = dict(result)
        output["name"] = result.get("display_name") or skill_id
        output["path"] = str(installed["path"])
        output["installations"] = [
            dict(record) for record in installed["installations"]
        ]
    except (
        httpx.HTTPError, OSError, RuntimeError, ValueError, zipfile.BadZipFile,
    ) as download_error:
        _write_search_output(
            f"error: ошибка загрузки ({type(download_error).__name__})",
            to_stderr=True,
        )
        return 1
    if args.json:
        _write_search_output(_json.dumps(
            output, ensure_ascii=True, indent=2,
        ))
    else:
        _render_search_results([output], skill_id, heading='Загрузка')
    return 0


@_guard_cli_mutation
def cmd_upload(args, http=None, headers=None) -> int:
    """`xskill upload <dir>` —— 打包 skill 文件夹上传到 server 的 user skillhub。

    server 落盘到 ``<skillhub>/user_skill_hub/<用户目录>/<skill名>/``，之后
    团队成员可用 `xskill search` 搜到。``http``/``headers`` 仅测试注入用。
    """
    import io as _io
    import json as _json
    import zipfile as _zipfile
    import httpx
    from pathlib import Path
    from xskill.skill.frontmatter import FrontmatterError, parse_strict

    skill_dir = Path(args.path).expanduser().resolve()
    skill_md = skill_dir / "SKILL.md"
    if not skill_md.is_file():
        print(f"error: {skill_dir}: внутри нет SKILL.md — это не корректный каталог навыка",
              file=sys.stderr)
        return 2
    try:
        frontmatter, _body = parse_strict(skill_md.read_text(encoding="utf-8"))
    except (FrontmatterError, UnicodeDecodeError) as bad_skill:
        print(f"error: проверка SKILL.md не пройдена: {bad_skill}", file=sys.stderr)
        return 2

    buffer = _io.BytesIO()
    with _zipfile.ZipFile(buffer, "w", compression=_zipfile.ZIP_DEFLATED) as zf:
        for file_path in sorted(skill_dir.rglob("*")):
            rel_parts = file_path.relative_to(skill_dir).parts
            if any(part in (".git", "__pycache__") or part.startswith(".xskill_")
                   for part in rel_parts):
                continue
            if file_path.is_file():
                zf.write(file_path, file_path.relative_to(skill_dir).as_posix())
    payload = buffer.getvalue()
    if len(payload) > 20 * 1024 * 1024:
        print('error: после упаковки размер превысил 20MB — очистите каталог навыка от больших файлов',
              file=sys.stderr)
        return 2

    if http is None:
        http, headers = _team_client_http_and_headers()
        if http is None:
            return 1
    archive_name = f"{frontmatter['name']}.zip"
    try:
        resp = http.post("/api/v1/team/skill_hub/upload",
                         files={"file": (archive_name, payload, "application/zip")},
                         headers=headers)
        if resp.status_code == 404:
            print('error: версия server слишком стара, загрузка навыков не поддерживается (нужно ≥0.6.17), попросите администратора обновить сервер', file=sys.stderr)
            return 1
        if resp.status_code != 200:
            print(f"error: ошибка загрузки, HTTP {resp.status_code}: {resp.text[:300]}",
                  file=sys.stderr)
            return 1
        stored = resp.json()
    except (httpx.HTTPError, OSError) as network_error:
        print(f"error: не удалось подключиться к team server ({type(network_error).__name__}: "
              f"{network_error}): сервер, возможно, не отвечает — проверьте сеть или обратитесь к администратору",
              file=sys.stderr)
        return 1
    if args.json:
        print(_json.dumps(stored, ensure_ascii=False, indent=2))
        return 0
    print(f"uploaded: {stored['display_name']}  ({stored['skill_id']})")
    print(f"  путь на сервере: {stored['stored_path']}")
    print('  Теперь участники команды могут: xskill search '
          f"{stored['display_name']}")
    return 0


def _parse_sse_block(block: str) -> dict | None:
    import json as _json
    for line in block.splitlines():
        if line.startswith("data:"):
            payload = line[5:].strip()
            if not payload:
                continue
            try:
                parsed = _json.loads(payload)
            except _json.JSONDecodeError:
                return None
            if isinstance(parsed, dict):
                return parsed
    return None


@_guard_cli_mutation
def cmd_generate(args, http=None, headers=None) -> int:
    """`xskill generate "指令"` —— 在 team server 上即时生成或改写 skill。"""
    import httpx

    instruction = " ".join(args.instruction).strip()
    if not instruction:
        print('error: instruction не может быть пустым', file=sys.stderr)
        return 2
    names = [
        part.strip()
        for part in str(getattr(args, "name", "") or "").split(",")
        if part.strip()
    ]
    if http is None:
        http, headers = _team_client_http_and_headers()
        if http is None:
            return 1
    try:
        resp = http.post(
            "/api/v1/team/generate",
            json={"instruction": instruction, "names": names},
            headers=headers,
        )
        if resp.status_code == 404:
            print(
                'error: версия server слишком стара, generate не поддерживается, попросите администратора обновить сервер',
                file=sys.stderr,
            )
            return 1
        if resp.status_code != 200:
            print(
                f"error: не удалось отправить generate, HTTP {resp.status_code}: "
                f"{resp.text[:300]}",
                file=sys.stderr,
            )
            return 1
        job_id = resp.json().get("job_id")
        if not job_id:
            print('error: сервер не вернул job_id', file=sys.stderr)
            return 1
        print(f"generate job {job_id}", flush=True)
        stream_timeout = httpx.Timeout(None)
        with httpx.Client(
            base_url=str(http.base_url),
            timeout=stream_timeout,
            trust_env=False,
        ) as stream_http:
            with stream_http.stream(
                "GET",
                f"/api/v1/team/generate/{job_id}/events",
                headers=headers,
            ) as stream:
                if stream.status_code != 200:
                    print(
                        f"error: не удалось прочитать лог generate, HTTP {stream.status_code}",
                        file=sys.stderr,
                    )
                    return 1
                buffer = ""
                final = None
                for text in stream.iter_text():
                    buffer += text
                    while "\n\n" in buffer:
                        block, buffer = buffer.split("\n\n", 1)
                        event = _parse_sse_block(block)
                        if event is None:
                            continue
                        if event.get("type") == "log":
                            chunk = event.get("chunk") or ""
                            if chunk:
                                sys.stdout.write(chunk)
                                sys.stdout.flush()
                        elif event.get("type") == "ping":
                            status = event.get("status") or ""
                            if status == "queued":
                                print('Всё ещё в очереди, ожидание слота…', flush=True)
                            else:
                                print('Всё ещё выполняется…', flush=True)
                        elif event.get("type") == "done":
                            final = event
                if final is None and buffer.strip():
                    final = _parse_sse_block(buffer)
    except (httpx.HTTPError, OSError) as network_error:
        print(
            f"error: не удалось подключиться к team server ({type(network_error).__name__}): сервер, возможно, не отвечает — проверьте сеть или обратитесь к администратору",
            file=sys.stderr,
        )
        return 1
    if not final:
        print('error: generate завершился, но событие завершения не получено', file=sys.stderr)
        return 1
    if not final.get("ok"):
        err = final.get("error") or 'ошибка generate'
        print(f"error: {err}", file=sys.stderr)
        return 1
    skills = final.get("skill_names") or []
    pinned = final.get("pinned") or []
    if skills:
        print('generate завершён: ' + ', '.join(skills))
    else:
        print('generate завершён')
    if pinned:
        print('Закреплено в списке рекомендаций инициатора: ' + ', '.join(pinned))
    return 0


def _is_thin_team_client() -> bool:
    """已 connect 且本机没有 standalone/server 的 watch_dirs → 瘦客户端。"""
    from xskill.config import get_team_client_state_path
    return (
        get_team_client_state_path().is_file()
        and _standalone_watch_dir_count() == 0
    )


def _local_import_skill_dir():
    from xskill.config import resolve_local_skill_dir
    return resolve_local_skill_dir()


def _print_import_result(imported, *, json_mode: bool) -> None:
    import json as _json
    if json_mode:
        print(_json.dumps({
            "name": imported.name,
            "sha": imported.sha,
            "existed": imported.existed,
            "baby_overwritten": imported.baby_overwritten,
            "staging_kept": imported.staging_kept,
            "main_round_scores_cleared": imported.main_round_scores_cleared,
            "stash_path": imported.stash_path,
            "warnings": imported.warnings,
            "pinned": imported.pinned,
        }, ensure_ascii=False, indent=2))
        return
    verb = 'обновление' if imported.existed else 'импорт'
    print(f"imported: {imported.name}  ({verb} в master {imported.sha[:8]})")
    if imported.pinned:
        print('Закреплено в списке рекомендаций инициатора: ' + ', '.join(imported.pinned))
    if imported.baby_overwritten:
        print('  черновик, оставшийся в служебной ветке baby, перезаписан этим импортом')
    if imported.staging_kept:
        print(f"  canary-ветка staging осталась, продолжает сравнение с новым master (очищены UX-оценки master текущего раунда: {imported.main_round_scores_cleared} шт.)")
    if imported.stash_path:
        print(f"  несохранённые изменения скопированы в {imported.stash_path}; локальная копия заменена на импортированную версию")
    for warning in imported.warnings:
        print(f"warning: {warning}", file=sys.stderr)


@_guard_cli_mutation
def cmd_import(args, http=None, headers=None) -> int:
    """`xskill import <路径>` —— 把已有技能目录纳入自有仓，不是 upload。"""
    from pathlib import Path
    from xskill.config import XSKILL_HOME
    from xskill.skill.importer import discover_import_sources, import_skill_path

    source = Path(args.path).expanduser()
    try:
        sources = discover_import_sources(source)
    except FileNotFoundError as missing:
        print(f"error: {missing}", file=sys.stderr)
        return 2

    if _is_thin_team_client():
        return _cmd_import_team(
            args, sources, http=http, headers=headers,
        )

    home = Path.home()
    skill_dir = _local_import_skill_dir()
    try:
        results = import_skill_path(
            skill_dir, source, install=True, home_root=home,
            stash_home=XSKILL_HOME,
        )
    except (FileNotFoundError, ValueError, RuntimeError) as failed:
        print(f"error: {failed}", file=sys.stderr)
        return 1
    for imported in results:
        _print_import_result(imported, json_mode=args.json)
    return 0


def _cmd_import_team(args, sources, *, http=None, headers=None) -> int:
    import httpx
    from pathlib import Path
    from xskill.config import (
        XSKILL_HOME,
        get_team_client_history_path,
        get_team_client_state_path,
        resolve_local_skill_dir,
        resolve_team_client_skill_dir,
    )
    from xskill.skill.importer import (
        HARNESS_IMPORT_WARNING,
        ImportResult,
        is_harness_skill_path,
        maybe_stash_overwrite_dir,
        pack_import_zip,
    )
    from xskill.team.client.import_follow import follow_imported_skill
    from xskill.team.client.state import load_client_state

    if http is None:
        http, headers = _team_client_http_and_headers()
        if http is None:
            return 1
        http.timeout = 120.0

    skill_dir = resolve_team_client_skill_dir(resolve_local_skill_dir())
    home = Path.home()
    state = load_client_state(get_team_client_state_path())
    history_path = get_team_client_history_path(state.server_url)

    for source in sources:
        name = source.name
        if is_harness_skill_path(source, home_root=home):
            print(f"warning: {HARNESS_IMPORT_WARNING}", file=sys.stderr)
        stash = maybe_stash_overwrite_dir(
            source, name, home_root=XSKILL_HOME,
        )
        working = skill_dir / name
        if working.exists() and working.resolve() != source.resolve():
            extra = maybe_stash_overwrite_dir(
                working, name, home_root=XSKILL_HOME,
            )
            stash = stash or extra
        payload = pack_import_zip(source, include_git=True)
        if len(payload) > 50 * 1024 * 1024:
            print(f"error: {name}: после упаковки превысил 50MB", file=sys.stderr)
            return 2
        try:
            resp = http.post(
                "/api/v1/team/skills/import",
                files={"file": (f"{name}.zip", payload, "application/zip")},
                data={"name": name},
                headers=headers,
            )
        except (httpx.HTTPError, OSError) as network_error:
            print(f"error: не удалось подключиться к team server ({type(network_error).__name__}: "
                  f"{network_error})", file=sys.stderr)
            return 1
        if resp.status_code == 404:
            print('error: версия server слишком стара, импорт навыков не поддерживается (нужен endpoint /skills/import)',
                  file=sys.stderr)
            return 1
        if resp.status_code != 200:
            print(f"error: ошибка импорта, HTTP {resp.status_code}: {resp.text[:300]}",
                  file=sys.stderr)
            return 1
        body = resp.json()
        imported = ImportResult(
            name=body.get("name") or name,
            existed=bool(body.get("existed")),
            sha=str(body.get("sha") or ""),
            baby_overwritten=bool(body.get("baby_overwritten")),
            staging_kept=bool(body.get("staging_kept")),
            main_round_scores_cleared=int(
                body.get("main_round_scores_cleared") or 0
            ),
            stash_path=str(stash) if stash else "",
            pinned=list(body.get("pinned") or []),
        )
        if is_harness_skill_path(source, home_root=home):
            imported.warnings.append(HARNESS_IMPORT_WARNING)
        try:
            follow_imported_skill(
                http=http,
                headers=headers,
                skill_dir=skill_dir,
                name=imported.name,
                sha=imported.sha,
                home_root=home,
                history_path=history_path,
            )
        except RuntimeError as follow_error:
            print(f"error: локальная машина не догнала этот master: {follow_error}", file=sys.stderr)
            return 1
        _print_import_result(imported, json_mode=args.json)
    return 0


@_guard_cli_mutation
def cmd_read(args, xskill=None) -> int:
    """`xskill read <PATH>` —— 把 ngagent、opencode 的 db 桥接入库。"""
    del xskill
    path = getattr(args, "path", None)
    if not path:
        print('error: использование: xskill read <путь к db>', file=sys.stderr)
        return 2
    from xskill.pipeline.db_ingest import read_db_files
    try:
        summary = read_db_files(
            path,
            eco=args.eco,
            register=not args.no_register,
            recursive=args.recursive,
        )
    except (FileNotFoundError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    print(
        f"read: {len(summary['db_files'])} db-файлов → перенесено {summary['bridged']} траекторий в {summary['target_dir']}"
    )
    if not args.no_register:
        print('Зарегистрировано как watch_dir — после запуска `xskill serve` выполнится автоматическая разбивка и загрузка в базу.')
    return 0


def cmd_read_traj(args, http=None, headers=None) -> int:
    """`xskill traj read <traj_id>` —— 按行号读轨迹原文。"""
    return _cmd_read_kind(args, kind="traj", http=http, headers=headers)


def cmd_read_atom(args, http=None, headers=None) -> int:
    """`xskill atom read <atom_id>` —— 按行号读 Atom 对应的轨迹原文。

    Atom 是拆分代理的中间产物，粒度可能随版本变化。
    """
    return _cmd_read_kind(args, kind="atom", http=http, headers=headers)


def _render_read_payload(payload: dict, *, unknown_names: list[str] | None = None) -> None:
    if unknown_names:
        _write_search_output(
            'warning: нераспознанные табельные номера: ' + ', '.join(unknown_names),
            to_stderr=True,
        )
    kind = str(payload.get("kind") or "traj")
    title = payload.get("traj_id") or payload.get("atom_id") or "(unnamed)"
    lines = [
        f"Чтение: {title}",
        f"Текущие строки: L{payload.get('offset_start')}-L{payload.get('offset_end')}",
        f"Всего строк: L{payload.get('total_start')}-L{payload.get('total_end')}",
    ]
    if kind == "atom":
        if payload.get("atom_id"):
            lines.append(f"ID атома: {payload['atom_id']}")
        lines.append(f"ID траектории: {payload.get('traj_id') or '-'}")
    else:
        lines.append(f"ID траектории: {payload.get('traj_id') or '-'}")
    if payload.get("user"):
        lines.append(f"Табельный номер: {payload['user']}")
    if payload.get("truncated"):
        nxt = payload.get("offset_end")
        lines.append(f"warning: за один раз максимум 200 строк, продолжение со строки L{nxt}.")
    lines.append("=" * 64)
    text = str(payload.get("text") or "")
    if text.endswith("\n"):
        text = text[:-1]
    lines.append(text)
    lines.append("=" * 64)
    _write_search_output("\n".join(lines))


def _cmd_read_kind(args, *, kind: str, http=None, headers=None) -> int:
    from xskill.traj_read import parse_read_offsets
    from xskill.traj_search import parse_search_names

    target = str(getattr(args, "target", "") or "").strip()
    usage = "xskill atom read <atom_id>" if kind == "atom" else "xskill traj read <traj_id>"
    if not target:
        _write_search_output(f"error: использование: {usage}", to_stderr=True)
        return 2
    start, end, offset_error = parse_read_offsets(
        getattr(args, "offset_start", None),
        getattr(args, "offset_end", None),
    )
    if offset_error:
        _write_search_output(f"error: {offset_error}", to_stderr=True)
        return 2
    names = parse_search_names(getattr(args, "name", "") or "")
    force_team = getattr(args, "team", False)
    force_local = getattr(args, "local", False)
    if force_local:
        return _cmd_read_kind_local(
            target, kind=kind, offset_start=start, offset_end=end,
            json_mode=bool(getattr(args, "json", False)), names=names,
            announce_local_dirs=True,
        )
    if force_team:
        return _cmd_read_kind_team(
            target, kind=kind, args=args, offset_start=start, offset_end=end,
            http=http, headers=headers, names=names,
        )
    from xskill.runtime import role
    if role() == "client":
        return _cmd_read_kind_team(
            target, kind=kind, args=args, offset_start=start, offset_end=end,
            http=http, headers=headers, names=names,
        )
    return _cmd_read_kind_local(
        target, kind=kind, offset_start=start, offset_end=end,
        json_mode=bool(getattr(args, "json", False)), names=names,
    )


def _cmd_read_kind_local(
    target: str, *, kind: str, offset_start: int | None, offset_end: int | None,
    json_mode: bool, names: list[str],
    announce_local_dirs: bool = False,
) -> int:
    import json as _json

    from xskill.traj_read import read_atom, read_trajectory

    if names:
        _write_search_output(
            'warning: --name работает только в team-режиме, локальное чтение его игнорирует',
            to_stderr=True,
        )
    if kind == "traj":
        _maybe_bootstrap_local_traj()
    try:
        if kind == "atom":
            payload = read_atom(
                target, offset_start=offset_start, offset_end=offset_end,
            )
        else:
            payload = read_trajectory(
                target, offset_start=offset_start, offset_end=offset_end,
            )
    except Exception as read_error:
        label = "Atom" if kind == "atom" else 'траектория'
        _write_search_output(
            f"error: локально: {label}, чтение не удалось ({type(read_error).__name__})",
            to_stderr=True,
        )
        return 1
    if payload is None:
        label = "Atom" if kind == "atom" else 'траектория'
        _write_search_output(f"error: объект не найден: {label} {target}", to_stderr=True)
        return 1
    if payload["offset_start"] >= payload["total_end"] and payload["total_lines"] > 0:
        _write_search_output(
            f"error: номер строки вне общего диапазона L{payload['total_start']}-L{payload['total_end']}",
            to_stderr=True,
        )
        return 2
    if json_mode:
        _write_search_output(_json.dumps(payload, ensure_ascii=True, indent=2))
        if announce_local_dirs:
            _write_local_traj_md_hint(json_mode=True)
        return 0
    _render_read_payload(payload)
    if announce_local_dirs:
        _write_local_traj_md_hint(json_mode=False)
    return 0


def _cmd_read_kind_team(
    target: str, *, kind: str, args, offset_start: int | None, offset_end: int | None,
    http=None, headers=None, names: list[str],
) -> int:
    import json as _json
    import httpx

    if http is None:
        http, headers = _team_client_http_and_headers()
        if http is None:
            return 1
    params: dict[str, object] = (
        {"atom_id": target} if kind == "atom" else {"traj_id": target}
    )
    if offset_start is not None:
        params["offset_start"] = offset_start
    if offset_end is not None:
        params["offset_end"] = offset_end
    if names:
        params["names"] = ",".join(names)
    path = (
        "/api/v1/team/atoms/read"
        if kind == "atom"
        else "/api/v1/team/trajectories/read"
    )
    label = "Atom" if kind == "atom" else 'траектория'
    try:
        resp = http.get(path, params=params, headers=headers)
    except (httpx.HTTPError, OSError) as network_error:
        _write_search_output(
            f"error: не удалось подключиться к team server ({type(network_error).__name__}): сервер, возможно, не отвечает — проверьте сеть или обратитесь к администратору",
            to_stderr=True,
        )
        return 1
    if resp.status_code == 403:
        detail = ""
        try:
            detail = str((resp.json() or {}).get("detail") or "")
        except Exception:
            detail = ""
        if detail == "others_read_disabled":
            _write_search_output(
                'error: сервер не разрешает чтение чужих траекторий',
                to_stderr=True,
            )
        else:
            _write_search_output(f"error: {label}, чтение отклонено", to_stderr=True)
        return 1
    if resp.status_code == 404:
        detail = ""
        try:
            detail = str((resp.json() or {}).get("detail") or "")
        except Exception:
            detail = ""
        if detail == "not found":
            _write_search_output(f"error: объект не найден: {label} {target}", to_stderr=True)
        else:
            _write_search_output(
                f"error: версия сервера слишком стара, {label}: чтение не поддерживается, попросите администратора обновить сервер",
                to_stderr=True,
            )
        return 1
    if resp.status_code in (400, 422):
        _write_search_output(
            f"error: {label}, недопустимые параметры чтения",
            to_stderr=True,
        )
        return 2
    if resp.status_code != 200:
        _write_search_output(
            f"error: {label}, чтение не удалось, HTTP {resp.status_code}",
            to_stderr=True,
        )
        return 1
    body = resp.json()
    payload = body.get("result") if isinstance(body, dict) else None
    if not isinstance(payload, dict):
        _write_search_output(f"error: {label}, чтение не удалось: ответ не является объектом результата", to_stderr=True)
        return 1
    if getattr(args, "json", False):
        _write_search_output(_json.dumps(payload, ensure_ascii=True, indent=2))
        return 0
    meta = body.get("meta") or {}
    _render_read_payload(payload, unknown_names=list(meta.get("unknown_names") or []))
    return 0


@_guard_cli_mutation
def cmd_rebuild(args, _xskill) -> int:
    """`xskill rebuild [--force]` —— 用现有原始轨迹重跑蒸馏。

    默认：删除已拆 atom + index.pkl、轨迹状态翻回 discovered，让运行中的 watcher
    从头重拆重聚（删 atom 是真正触发重拆的动作——splitter 续接点取自 atom 文件，
    不读 DB offset）。``--force``：额外先清空蒸馏所得 skill（``xskill import``
    纳入的留下）、看板派生埋点和安装历史。

    换模型护栏：rebuild 的重跑是交给**正在运行的 daemon**，而 daemon 的模型是
    启动时缓存的（改 config 不重启不生效）。若 daemon 在跑且其模型 ≠ 当前 config
    模型 → 默认拒绝并提示先重启 serve，否则会静默用旧模型重生成（`--ignore-
    model-mismatch` 可强行用当前运行的模型重跑）。
    """
    from xskill.config import XSKILL_HOME
    from xskill.pipeline.registry import reset_trajectories
    from xskill.runtime import config_models, read_status

    # ── Ограждения при смене модели (до любой очистки/сброса) ──
    status = read_status()
    if status.get("running") and not args.ignore_model_mismatch:
        daemon_model = status.get("llm_model")
        config_model = config_models().get("llm_model")
        if daemon_model != config_model:
            print(
                f"✗ запущенный демон использует модель {daemon_model!r}, а в config.yaml сейчас {config_model!r}.",
                file=sys.stderr,
            )
            print(
                """  модель демона кэшируется при запуске — прямой rebuild пересоздаст всё старой моделью.
  Чтобы сменить модель, сначала начисто перезапустите: остановите serve (убедитесь, что процесс действительно завершился) → снова `xskill serve` → затем rebuild.
  Если нужно перезапустить именно текущей работающей моделью, добавьте --ignore-model-mismatch.""",
                file=sys.stderr,
            )
            return 2

    if args.force:
        from xskill.config import get_registry_db_path, get_skill_dir
        from xskill.pipeline.registry import clear_rebuild_derived_state
        from xskill.skill.repo import SkillRepo
        skill_count, kept_names = SkillRepo(get_skill_dir()).wipe_all_skills(
            db_path=get_registry_db_path(),
        )
        print(f"--force: дистиллированные навыки очищены (удалено {skill_count})")
        if kept_names:
            print(
                '--force: сохранено '
                f"{len(kept_names)} навыков, внесённых через import"
            )
        deleted_counts = clear_rebuild_derived_state()
        print(
            f"--force: производные данные дашборда очищены (recommendation_log={deleted_counts['recommendation_log']}, "
            f"atom_adoption={deleted_counts['atom_adoption']}, "
            f"canary_decision={deleted_counts['canary_decision']}, "
            f"skill_trigger_eval={deleted_counts['skill_trigger_eval']})"
        )
        install_history_path = XSKILL_HOME / "install_history.jsonl"
        if install_history_path.is_file():
            install_history_path.unlink()
            print('--force: история установок install_history.jsonl удалена')
        else:
            print('--force: история установок пуста')

    reset_trajectory_ids = reset_trajectories(eco=args.eco, traj_id=args.traj)
    print(
        f"rebuild: сброшено {len(reset_trajectory_ids)} траекторий (атомы и index.pkl удалены, разбивка начнётся заново)"
    )

    from xskill.pipeline.cold_start import ColdStartSignal
    cold_start_signal = ColdStartSignal(XSKILL_HOME)
    cold_start_signal.create(reset_trajectory_ids)
    print(
        f"cold-start: записан сигнал-снимок этой пачки траекторий; watcher выполнит flush после её обработки ({cold_start_signal.file_path})"
    )

    if read_status().get("running"):
        print('watcher работает — эти траектории будут перепущены автоматически в течение 30 с.')
    else:
        print('⚠ работающий демон не обнаружен — перезапуск случится только после запуска `xskill serve`.')
    return 0


@_guard_cli_mutation
def cmd_repair_baselines(args) -> int:
    """审计并安全重算已有 copy 安装基线。"""
    import hashlib
    import json as _json
    from pathlib import Path

    from xskill.ecosystems.install_ledger import get_default_ledger
    from xskill.ecosystems.installation import (
        CopyBaselineRepairStatus,
        repair_copy_install_baseline,
    )

    try:
        installs = get_default_ledger().list_active_install_targets(
            mode="copy", skill_name=args.skill,
        )
    except Exception as ledger_error:  # noqa: BLE001
        logger.error(
            "copy baseline repair ledger read failed error_type=%s",
            type(ledger_error).__name__,
        )
        print('error: не удалось прочитать локальную книгу установок', file=sys.stderr)
        return 1

    results: list[dict[str, str]] = []
    for install in installs:
        dest_key = install.get("dest_key")
        skill_name = install.get("skill_name")
        if not isinstance(dest_key, str) or not isinstance(skill_name, str):
            results.append({
                "skill": (
                    skill_name
                    if isinstance(skill_name, str)
                    else "<invalid>"
                ),
                "target_id": "",
                "status": CopyBaselineRepairStatus.INVALID.value,
            })
            continue
        status = repair_copy_install_baseline(
            Path(dest_key), apply=not args.dry_run,
        )
        results.append({
            "skill": skill_name,
            "target_id": hashlib.sha256(
                dest_key.encode("utf-8", errors="surrogatepass"),
            ).hexdigest()[:16],
            "status": status.value,
        })

    counts = {
        status.value: sum(
            result["status"] == status.value for result in results
        )
        for status in CopyBaselineRepairStatus
    }
    if args.json:
        print(_json.dumps(
            {
                "dry_run": bool(args.dry_run),
                "counts": counts,
                "results": results,
            },
            ensure_ascii=False,
            indent=2,
        ))
    elif not results:
        print('Подходящих активных copy-установок нет.')
    else:
        labels = {
            CopyBaselineRepairStatus.CURRENT.value: 'починка не требуется',
            CopyBaselineRepairStatus.REPAIRABLE.value: 'можно безопасно починить',
            CopyBaselineRepairStatus.REPAIRED.value: 'починено',
            CopyBaselineRepairStatus.DIVERGED.value: 'пропущено: источник и копия установки разошлись',
            CopyBaselineRepairStatus.INVALID.value: 'пропущено: некорректная идентичность или метаданные установки',
            CopyBaselineRepairStatus.CONCURRENT.value: 'пропущено: установка была заменена во время проверки',
            CopyBaselineRepairStatus.FAILED.value: 'ошибка починки: файл изменился во время проверки или недоступен для безопасного чтения',
        }
        for result in results:
            print(
                f"{result['skill']} [{result['target_id']}]: "
                f"{labels[result['status']]}"
            )

    safe_statuses = {
        CopyBaselineRepairStatus.CURRENT.value,
        CopyBaselineRepairStatus.REPAIRABLE.value,
        CopyBaselineRepairStatus.REPAIRED.value,
    }
    return 0 if all(
        result["status"] in safe_statuses for result in results
    ) else 1


# ═══════════════════════════════════════════════════════════════
# argparse
# ═══════════════════════════════════════════════════════════════


_PRIVACY_HELP_DESCRIPTION = """Управляет тем, какие локальные траектории загружаются на team server. Правила хранятся только на этой машине и не отправляются на сервер.

Режим определяет, что делать с проектами без явных правил; и на сервере, и локально есть своя настройка — действует более строгая:
  allowlist  по умолчанию ничего не загружается, только проекты, разрешённые через allow
  denylist   по умолчанию загружается всё, кроме исключённого через deny (по умолчанию на сервере)"""

_PRIVACY_HELP_EPILOG = """Пояснения:
  · Проекты сопоставляются по абсолютному пути; символьные ссылки разрешаются; в macOS и Windows регистр не учитывается.
    Правила подкаталогов имеют приоритет над правилами родительского каталога.
  · Траектории, не подлежащие загрузке, не читаются, не отправляются и не помечаются как загруженные; позднее разрешение приведёт к
    обычной загрузке в следующем проходе сканирования.
  · Если в sidecar траектории не записан рабочий каталог (сейчас Cursor и Trae его не пишут), привязать траекторию к проекту нельзя:
    в режиме allowlist она не загружается, в режиме denylist загружается. status показывает их отдельно.

examples:
  xskill privacy mode allowlist            # локальный whitelist; сервер не сможет ослабить
  cd ~/code/my-service && xskill privacy allow
  xskill privacy deny ~/code/secret-project
  xskill privacy status
"""

_PRIVACY_ORIGIN_LABEL = {
    "local": 'локальная настройка',
    "server_required": 'требуется сервером',
    "server_default": 'по умолчанию сервера',
    "server_missing": 'сервер не задал — действует denylist',
    "disconnected": 'сервер не подключён',
}

_PRIVACY_MODE_MEANING = {
    "allowlist": 'по умолчанию ничего не загружается, только разрешённые вам проекты',
    "denylist": 'по умолчанию загружается всё, кроме исключённых вами проектов',
}


def _privacy_report(state, policy, *, time_budget_seconds=None):
    from xskill.config import XSKILL_HOME
    from xskill.team.client.privacy import build_report, scan_local_trajectories
    rows, complete = scan_local_trajectories(
        XSKILL_HOME, time_budget_seconds=time_budget_seconds,
    )
    return build_report(
        policy, state.server_privacy_mode if state else None, rows,
        complete=complete, connected=state is not None,
    )


def cmd_privacy(args) -> int:
    import json as _json
    from pathlib import Path
    from xskill.config import XSKILL_HOME
    from xskill.team.client.privacy import (
        LOCAL_MODES, canonical_project_path, effective_mode, mode_origin,
        normalize_project_path, path_is_within, save_policy, scan_local_trajectories,
    )
    as_json = getattr(args, "json", False)
    try:
        from xskill.config import get_team_client_state_path
        from xskill.team.client.privacy import default_privacy_path, load_policy
        from xskill.team.client.state import load_client_state
        state_path = get_team_client_state_path()
        state = load_client_state(state_path) if state_path.is_file() else None
        policy_path = default_privacy_path()
        policy = load_policy(policy_path)
    except ValueError as exc:
        _write_search_output(f"error: {exc}", to_stderr=True)
        return 2
    server_mode = state.server_privacy_mode if state else None
    action = args.privacy_action

    def emit(payload: dict, lines: list[str]) -> None:
        if as_json:
            _write_search_output(_json.dumps(payload, ensure_ascii=False, indent=2))
            return
        for line in lines:
            _write_search_output(line)

    if action == "mode":
        if not args.target:
            effective = effective_mode(server_mode, policy.local_mode)
            emit({"local_mode": policy.local_mode, "server_mode": server_mode,
                  "mode": effective,
                  "mode_origin": mode_origin(server_mode, policy.local_mode, connected=state is not None)},
                 [f"mode: {policy.local_mode}"
                  + (' (следует серверу)' if policy.local_mode == "auto" else ' (локальная настройка)')
                  + f"  server: {server_mode or '(не подключено)' if state is None else server_mode or 'не задан'}"
                  + f"  действует: {effective}"])
            return 0
        if args.target not in LOCAL_MODES:
            _write_search_output(f"error: mode может быть только {' / '.join(LOCAL_MODES)}", to_stderr=True)
            return 2
        policy.local_mode = args.target
        save_policy(policy, policy_path)
        effective = effective_mode(server_mode, policy.local_mode)
        server_text = server_mode or ('(не подключено)' if state is None else 'не задан')
        head = (f"Mode: {policy.local_mode}(локальная настройка; сейчас у сервера {server_text}, действует {effective}"
                + (', требуется сервером' if server_mode == "allowlist" and policy.local_mode != "allowlist" else "")
                + ')')
        if policy.local_mode == "auto":
            head = f"Mode: auto (следует серверу; сейчас у сервера {server_text}, действует {effective})"
        lines = [head]
        allowed_count = sum(1 for rule in policy.projects.values() if rule.rule == "allow")
        if policy.local_mode == "allowlist":
            lines.append(f"  Проекты без разрешения больше не загружаются со следующего прохода сканирования. Уже разрешено {allowed_count} проектов — они не затронуты.")
        elif policy.local_mode == "denylist" and server_mode == "allowlist":
            lines.append('  Сервер требует whitelist, локальная настройка пока не действует; после ослабления требования сервера автоматически переключится на denylist.')
        elif effective == "denylist":
            lines.append('  Проекты без исключений загружаются по умолчанию.')
        emit({"status": "set", "local_mode": policy.local_mode, "server_mode": server_mode,
              "mode": effective}, lines)
        return 0

    if action == "status":
        report = _privacy_report(state, policy)
        if as_json:
            _write_search_output(_json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
            return 0
        server_text = report.server_mode or ('(не подключено)' if state is None else 'не задан')
        _write_search_output(f"mode: {report.mode} ({_PRIVACY_ORIGIN_LABEL[report.origin]}; сервер {server_text})  {_PRIVACY_MODE_MEANING[report.mode]}")
        _write_search_output("")
        rows = [(summary.path, summary.traj, ", ".join(summary.harnesses),
                 summary.rule or ('по умолчанию загрузка' if summary.effective == "upload" else 'по умолчанию без загрузки'))
                for summary in report.projects]
        for extra in (report.no_cwd, report.broken_sidecar):
            if extra.traj:
                rows.append((extra.path, extra.traj, ", ".join(extra.harnesses),
                             'по умолчанию загрузка' if extra.effective == "upload" else 'по умолчанию без загрузки'))
        if not rows:
            _write_search_output('(на этой машине траектории ещё не найдены)')
            return 0
        import unicodedata

        def padded(text: str, width: int) -> str:
            display_width = sum(2 if unicodedata.east_asian_width(char) in "WF" else 1 for char in text)
            return text + " " * max(0, width - display_width)

        path_width = max(len("PROJECT"), *(len(row[0]) for row in rows))
        harness_width = max(len("SOURCES"), *(len(row[2]) for row in rows))
        _write_search_output(f"{padded('PROJECT', path_width)}  {'TRAJ':>5}  {padded('SOURCES', harness_width)}  DECISION")
        for path, traj, harnesses, decision in rows:
            _write_search_output(f"{padded(path, path_width)}  {traj:>5}  {padded(harnesses, harness_width)}  {decision}")
        _write_search_output("")
        _write_search_output(f"Загружено {report.upload}, не загружено {report.skip}.")
        if report.no_cwd.traj:
            _write_search_output(f"Подсказка: {report.no_cwd.traj} траекторий не записали рабочий каталог в sidecar (Cursor / Trae и т.п.) — разрешить по проектам нельзя.")
        if report.broken_sidecar.traj:
            _write_search_output(f"Подсказка: {report.broken_sidecar.traj} траекторий с отсутствующим или повреждённым sidecar — привязать к проекту нельзя.")
        if not report.complete:
            _write_search_output('Подсказка: локальных траекторий много, список учтён не полностью из-за временного бюджета.')
        return 0

    if action == "review":
        if not sys.stdin.isatty() or not sys.stdout.isatty():
            _write_search_output('error: review требует интерактивный терминал. В скриптах используйте xskill privacy allow <path> / deny <path>.', to_stderr=True)
            return 2
        report = _privacy_report(state, policy)
        _write_search_output(f"mode: {report.mode}  Обнаружено {len(report.projects)} проектов. Для каждого введите: a=разрешить, d=исключить, Enter=без изменений, q=выход")
        _write_search_output("")
        allowed = denied = kept = 0
        for index, summary in enumerate(report.projects, start=1):
            current = summary.rule or ('по умолчанию загрузка' if summary.effective == "upload" else 'по умолчанию без загрузки')
            _write_search_output(f"[{index}/{len(report.projects)}] {summary.path}   {summary.traj} траекторий  "
                  f"{', '.join(summary.harnesses)}   текущее: {current}")
            choice = input("  > ").strip().lower()
            if choice == "q":
                break
            if choice == "a":
                policy.set_project(summary.path, "allow")
                allowed += 1
                _write_search_output("  Allowed.")
            elif choice == "d":
                policy.set_project(summary.path, "deny")
                denied += 1
                _write_search_output("  Denied.")
            else:
                kept += 1
        save_policy(policy, policy_path)
        final_report = _privacy_report(state, policy)
        _write_search_output("")
        _write_search_output(f"Готово: разрешено {allowed}, исключено {denied}, без изменений {kept}. Загружено {final_report.upload}, не загружено {final_report.skip}.")
        if final_report.no_cwd.traj:
            default_text = 'загрузка' if final_report.no_cwd.effective == "upload" else 'без загрузки'
            _write_search_output(f"Кроме того, {final_report.no_cwd.traj} траекторий не записали рабочий каталог (Cursor / Trae и т.п.) — обрабатываются по умолчанию режима ({default_text}).")
        return 0

    target_path = Path(args.target) if args.target else Path.cwd()
    shown = canonical_project_path(target_path)
    key = normalize_project_path(target_path)
    if action == "clear":
        removed, _key = policy.clear_project(target_path)
        if not removed:
            emit({"status": "not_found", "path": shown}, [f"Not found: {shown}"])
            return 1
        save_policy(policy, policy_path)
        effective = effective_mode(server_mode, policy.local_mode)
        default_text = 'без загрузки' if effective == "allowlist" else 'загрузка'
        emit({"status": "cleared", "path": shown, "mode": effective},
             [f"Cleared: {shown}", f"  возврат к значению по умолчанию режима ({effective}: {default_text})."])
        return 0

    rule = "allow" if action == "allow" else "deny"
    changed, _key = policy.set_project(target_path, rule)
    if not changed:
        emit({"status": f"already_{rule}ed", "path": shown},
             [f"Already {'allowed' if rule == 'allow' else 'denied'}: {shown}"])
        return 0
    save_policy(policy, policy_path)
    rows, _complete = scan_local_trajectories(XSKILL_HOME)
    matched = [row for row in rows if row.cwd and path_is_within(normalize_project_path(row.cwd), key)]
    no_cwd_count = sum(1 for row in rows if row.cwd is None and row.sidecar_readable)
    effective = effective_mode(server_mode, policy.local_mode)
    payload = {"status": f"{rule}ed", "path": shown, "matched": len(matched),
               "unattributed": no_cwd_count, "mode": effective}
    if rule == "allow":
        lines = [f"Allowed: {shown}",
                 f"  Траектории этого каталога и подкаталогов будут загружаться, включая уже имеющиеся {len(matched)} шт. (с следующего прохода сканирования)."]
        if not Path(shown).exists():
            lines[1] = '  Подсказка: каталога сейчас нет, правило сохранено и будет действовать для траекторий, появляющихся здесь позднее.'
        if no_cwd_count:
            lines.append(f"  Внимание: на этой машине есть ещё {no_cwd_count} траекторий без записанного рабочего каталога (Cursor / Trae и т.п.) — это правило на них не действует.")
        lines.append('  Отмена: xskill privacy deny  или  xskill privacy clear')
        emit(payload, lines)
        return 0
    lines = [f"Denied: {shown}",
             f"  Траектории этого каталога и подкаталогов не будут читаться и загружаться, включая уже имеющиеся {len(matched)} шт."]
    if not Path(shown).exists():
        lines[1] = '  Подсказка: каталога сейчас нет, правило сохранено и будет действовать для траекторий, появляющихся здесь позднее.'
    import sqlite3
    previously_uploaded: set[str] = set()
    for db_path in sorted((XSKILL_HOME / "clients").glob("*/client_state.db")):
        try:
            with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as readonly_db:
                for row in matched:
                    found = readonly_db.execute(
                        "SELECT 1 FROM trajectory_upload_state "
                        "WHERE trajectory_id=? AND uploaded_cleaned_content_hash IS NOT NULL",
                        (row.traj_id,),
                    ).fetchone()
                    if found:
                        previously_uploaded.add(row.traj_id)
        except sqlite3.Error:
            continue
    uploaded_count = len(previously_uploaded)
    payload["previously_uploaded"] = uploaded_count
    if uploaded_count:
        lines.append(f"  Внимание: {uploaded_count} из них уже загружены ранее; это правило блокирует только последующие загрузки и не удаляет копии на сервере.")
    if effective == "allowlist":
        lines.append('  В текущем режиме этот каталог и так не загружается; правило продолжит действовать после переключения сервера на denylist.')
    emit(payload, lines)
    return 0


def cmd_distill(args) -> int:
    """Prepare a standalone run or read its persistent audit, without agents."""
    import json
    import sqlite3
    import yaml

    from xskill.config import XSKILL_HOME, get_registry_db_path, get_skill_dir
    from xskill.pipeline.distillation import DistillationStore
    from xskill.runtime import role

    if role() != "standalone":
        print("error: distill is a local standalone feature; team clients/servers are unsupported", file=sys.stderr)
        return 2
    try:
        config_path = XSKILL_HOME / "config.yaml"
        config = yaml.safe_load(config_path.read_text(encoding="utf-8")) if config_path.exists() else {}
        config = config or {}
        if not isinstance(config, dict):
            raise ValueError("config.yaml must contain a mapping")
        store = DistillationStore(get_registry_db_path(xskill_home=XSKILL_HOME),
                                  get_skill_dir(config, xskill_home=XSKILL_HOME))
        if args.distill_action == "configure":
            run = store.configure(mode=args.mode, skill=args.skill,
                                  description=args.description, resume=args.resume)
            if run:
                print(f"Prepared {run['mode']} run {run['run_id']} for {run['target_skill']}; start xskill serve to run it.")
            else:
                print("Configured automatic distillation for the next standalone serve.")
        else:
            status = store.status()
            if args.json:
                print(json.dumps(status, ensure_ascii=False, indent=2))
            else:
                run = status["run"]
                print(f"mode: {status['mode']}")
                if run:
                    print(f"run: {run['run_id']}\ntarget: {run['target_skill']}\nstate: {run['state']}\nartifact: {run['artifact_state']}")
                    print(f"accepted: {status['accepted']}  skipped: {status['skipped']}  failed: {status['failed']}")
                    if run["error"]:
                        print(f"error: {run['error']}")
        return 0
    except (ValueError, RuntimeError, OSError, KeyError, sqlite3.Error, yaml.YAMLError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="xskill",
        description="xskill — distill reusable Skills from AI Agent trajectories",
    )
    # -v / --version читается единственный раз из xskill.__version__, а __version__ в
    # src/xskill/__init__.py импортируется только из _version.py, который пишет setuptools_scm
    # — то есть git tag является единственным источником правды, нигде в коде не зашито.
    p.add_argument(
        "-v", "--version",
        action="version",
        version=f"xskill {__version__}",
    )
    p.add_argument("--debug", action="store_true", help="verbose logging")
    p.add_argument("--quiet", action="store_true", help="quiet mode")
    sub = p.add_subparsers(dest="command")

    p_distill = sub.add_parser("distill", help="Configure/query one-target local distillation")
    distill_sub = p_distill.add_subparsers(dest="distill_action", required=True)
    p_configure = distill_sub.add_parser("configure", help="Prepare the next run; does not start a model")
    selection = p_configure.add_mutually_exclusive_group(required=True)
    selection.add_argument("--mode", choices=["auto", "create_one", "update_only"])
    selection.add_argument("--resume", metavar="RUN_ID")
    p_configure.add_argument("--skill")
    p_configure.add_argument("--description")
    p_distill_status = distill_sub.add_parser("status", help="Read run state from the local database")
    p_distill_status.add_argument("--json", action="store_true")

    p_serve = sub.add_parser("serve", help="Start daemon (FastAPI + watcher)")
    p_serve.add_argument("--host", default="0.0.0.0")
    p_serve.add_argument("--port", type=int, default=8000)
    p_serve.add_argument(
        "--home", type=str, default=None,
        help='[debug only] направить home сканирования экосистем в этот каталог: читать только .claude/projects/*.jsonl этого каталога + устанавливать навыки в .claude/skills/. Требует одновременно --debug. Для изолированной отладки (например /tmp/xskill-test-home).',
    )
    p_serve.add_argument(
        "--server", action="store_true",
        help='Режим team server: принимать загружаемые клиентами траектории, запускать всех агентов, предоставлять синхронизацию через /api/v1/team/*. Без этого флага — standalone (только локально).',
    )
    p_serve.add_argument(
        "--force", action="store_true",
        help='Принудительно забрать управление, когда демон уже работает (по умолчанию запуск отклоняется — защита от двух демонов, делящих registry)',
    )

    p_reg = sub.add_parser("registry", help="Manage watched directories")
    p_reg.add_argument("registry_action", choices=["add", "remove", "list"])
    p_reg.add_argument("path", nargs="?", type=str,
                       help="directory path (for add/remove)")
    p_reg.add_argument("--label", type=str, default="",
                       help="human-friendly label (for add)")

    p_search = sub.add_parser("search", help='Поиск навыка')
    p_search.add_argument(
        "terms", nargs="+", metavar="QUERY",
        help='Поисковый запрос по навыкам. Для траекторий — xskill traj search, для атомов — xskill atom search',
    )
    p_search.add_argument("--top-k", "-k", type=int, default=5,
                          help='Сколько возвращать (в поиске SkillHub максимум 10)')
    p_search.add_argument(
        "--download", action="store_true",
        help='Совместимость со старым search: скачать совпадения в 10-слотовый LRU и установить в обнаруженные harness',
    )
    p_search.add_argument("--json", action="store_true", help='JSON-вывод для машинной обработки')
    p_search_mode = p_search.add_mutually_exclusive_group()
    p_search_mode.add_argument(
        "--team", action="store_true",
        help='Принудительно искать через team SkillHub (сначала нужен xskill connect)',
    )
    p_search_mode.add_argument(
        "--local", action="store_true",
        help='Принудительно искать в локальной библиотеке навыков (семантический поиск демона; при недоступности — откат на BM25)',
    )

    p_traj = sub.add_parser("traj", help='Поиск или чтение загруженных траекторий')
    traj_sub = p_traj.add_subparsers(dest="traj_action", required=True)
    p_traj_search = traj_sub.add_parser(
        "search", help='Полнотекстовый поиск по загруженным траекториям; одна строка — одно совпадение',
    )
    p_traj_search.add_argument(
        "terms", nargs="*", metavar="QUERY",
        help='Поисковые запросы; с --cards можно сразу указывать traj_id',
    )
    p_traj_search.add_argument(
        "--top-k", "-k", type=int, default=30, help='Записей на страницу (максимум 30)',
    )
    p_traj_search.add_argument(
        "--page", type=int, default=1, help='Номер страницы, начиная с 1',
    )
    p_traj_search.add_argument(
        "--cards", action="store_true",
        help='Возвращать карточки траекторий, максимум 8 на страницу',
    )
    p_traj_search.add_argument(
        "--name", default="",
        help='Отбор по табельным номерам через запятую; только team-режим',
    )
    p_traj_search.add_argument("--json", action="store_true", help='JSON-вывод для машинной обработки')
    p_traj_search_mode = p_traj_search.add_mutually_exclusive_group()
    p_traj_search_mode.add_argument(
        "--team", action="store_true",
        help='Принудительно искать через team (сначала нужен xskill connect)',
    )
    p_traj_search_mode.add_argument(
        "--local", action="store_true",
        help='Принудительно искать в зарегистрированных на этой машине каталогах траекторий',
    )
    p_traj_read = traj_sub.add_parser(
        "read", help='Читать исходный текст загруженной траектории по номерам строк',
    )
    p_traj_read.add_argument("target", metavar="TRAJ_ID", help='ID траектории')
    p_traj_read.add_argument(
        "--offset-start", type=int, default=None,
        help='Начальный номер строки, с 1, полуоткрытый интервал',
    )
    p_traj_read.add_argument(
        "--offset-end", type=int, default=None,
        help='Конечный номер строки (не включая). Максимум 200 строк за раз',
    )
    p_traj_read.add_argument("--json", action="store_true", help='JSON-вывод для машинной обработки')
    p_traj_read.add_argument(
        "--name", default="",
        help='Отбор по табельным номерам через запятую; только team-режим. Чтение чужого требует разрешения на сервере',
    )
    p_traj_read_mode = p_traj_read.add_mutually_exclusive_group()
    p_traj_read_mode.add_argument(
        "--team", action="store_true",
        help='Принудительно читать через team (сначала нужен xskill connect)',
    )
    p_traj_read_mode.add_argument(
        "--local", action="store_true",
        help='Принудительно читать из зарегистрированных на этой машине каталогов траекторий',
    )

    p_atom = sub.add_parser(
        "atom",
        help='Поиск или чтение атомов — фрагментов, создаваемых системной разбивкой (гранулярность может меняться с версиями)',
    )
    atom_sub = p_atom.add_subparsers(dest="atom_action", required=True)
    p_atom_search = atom_sub.add_parser(
        "search",
        help='Поиск по уже созданным атомам. Атомы — фрагменты системной разбивки; гранулярность может меняться с версиями',
    )
    p_atom_search.add_argument(
        "terms", nargs="+", metavar="QUERY", help='Поисковый запрос по атомам',
    )
    p_atom_search.add_argument(
        "--top-k", "-k", type=int, default=5, help='Сколько возвращать (максимум 20)',
    )
    p_atom_search.add_argument(
        "--name", default="",
        help='Отбор по табельным номерам через запятую; только team-режим',
    )
    p_atom_search.add_argument("--json", action="store_true", help='JSON-вывод для машинной обработки')
    p_atom_search_mode = p_atom_search.add_mutually_exclusive_group()
    p_atom_search_mode.add_argument(
        "--team", action="store_true",
        help='Принудительно искать через team (сначала нужен xskill connect)',
    )
    p_atom_search_mode.add_argument(
        "--local", action="store_true",
        help='Принудительно искать по локальным атомам',
    )
    p_atom_read = atom_sub.add_parser(
        "read",
        help='Читать по номерам строк исходный траектории, соответствующий атому. Гранулярность может меняться с версиями',
    )
    p_atom_read.add_argument("target", metavar="ATOM_ID", help="Atom ID")
    p_atom_read.add_argument(
        "--offset-start", type=int, default=None,
        help='Начальный номер строки, с 1, полуоткрытый интервал, в пределах диапазона этого атома',
    )
    p_atom_read.add_argument(
        "--offset-end", type=int, default=None,
        help='Конечный номер строки (не включая). Максимум 200 строк за раз',
    )
    p_atom_read.add_argument("--json", action="store_true", help='JSON-вывод для машинной обработки')
    p_atom_read.add_argument(
        "--name", default="",
        help='Отбор по табельным номерам через запятую; только team-режим. Чтение чужого требует разрешения на сервере',
    )
    p_atom_read_mode = p_atom_read.add_mutually_exclusive_group()
    p_atom_read_mode.add_argument(
        "--team", action="store_true",
        help='Принудительно читать через team (сначала нужен xskill connect)',
    )
    p_atom_read_mode.add_argument(
        "--local", action="store_true",
        help='Принудительно читать локальные атомы',
    )

    p_download = sub.add_parser(
        "download", help='Явно скачать и постоянно установить навык по ID, возвращённому search',
    )
    p_download.add_argument("skill_id", help='ID навыка, возвращённый xskill search')
    p_download.add_argument(
        "--agent", action="append", choices=_DOWNLOAD_AGENT_CHOICES,
        default=[], metavar="AGENT",
        help='Куда устанавливать, можно повторять (например claude-code, codex, cursor)',
    )
    p_download.add_argument(
        "-y", "--yes", action="store_true",
        help='Без вопросов; если --agent не указан, автоматически выбирать обнаруженные harness',
    )
    p_download.add_argument(
        "--json", action="store_true", help='JSON-вывод для машинной обработки',
    )

    p_upload = sub.add_parser(
        "upload", help='Упаковать папку навыка и загрузить в user skillhub на team server',
    )
    p_upload.add_argument("path", type=str, help='Каталог навыка, содержащий SKILL.md')
    p_upload.add_argument("--json", action="store_true", help='JSON-вывод для машинной обработки')

    p_gen = sub.add_parser(
        "generate",
        help='Мгновенно создать или переписать навык на team server по инструкции (коммит напрямую в master)',
    )
    p_gen.add_argument(
        "instruction", nargs="+", metavar="PROMPT",
        help='Инструкция для агента-генератора',
    )
    p_gen.add_argument(
        "--name", default="",
        help='Табельные номера в приоритете чтения, через запятую; если не переданы, в промпте указывается, что доступна вся база',
    )

    p_import = sub.add_parser(
        "import", help='Внести существующий каталог навыков в собственный репозиторий (не upload)',
    )
    p_import.add_argument("path", type=str, help='Каталог навыка или родительский каталог с несколькими навыками')
    p_import.add_argument("--json", action="store_true", help='JSON-вывод для машинной обработки')

    p_init = sub.add_parser(
        "init",
        help='Локальная первичная настройка: сканирование harness, преобразование траекторий, опциональная установка /xskill-helper; подключение к команде можно пропустить',
    )
    p_init.add_argument("-y", "--yes", action="store_true",
                        help='Неинтерактивно: сканировать всё и установить helper во все найденные harness')
    p_init.add_argument("--skills-only", action="store_true", dest="skills_only",
                        help='Только установить /xskill-helper, без сканирования и преобразования траекторий')
    p_init.add_argument("--no-skill", action="store_true", dest="no_skill",
                        help='Только сканировать и преобразовывать траектории, без установки /xskill-helper')
    p_init.add_argument("--force", action="store_true",
                        help='Пересканировать и пересоздать, даже если локальный индекс уже есть')
    p_init.add_argument("--harness", action="append", default=[],
                        help='Устанавливать /xskill-helper только в эти экосистемы (можно повторять)')
    p_init.add_argument("--target-root", default=None,
                        help='[тест/изоляция] корень HOME для установки и обнаружения (по умолчанию — настоящий HOME)')

    p_conn = sub.add_parser(
        "connect", help="Join a team server as a thin client",
    )
    p_conn.add_argument(
        "address", nargs="?", default=None,
        help='Адрес сервера host:port. Если пропущен — использовать сохранённое подключение (~/.xskill/team_client.json).',
    )
    p_conn.add_argument("--token", default=None,
                        help='join token (печатается сервером при запуске `xskill serve --server`)')
    p_conn.add_argument("--label", default="",
                        help='Человекочитаемая метка этого клиента (по умолчанию — имя хоста)')
    p_conn.add_argument(
        "--use-proxy", action="store_true",
        help='Подключаться к серверу через системный прокси/переменные окружения (по умолчанию — напрямую, в обход корпоративного SWG-прокси). Нужно только если единственный путь наружу — прокси и через него доступен сервер.',
    )
    p_conn.add_argument(
        "--name", default=None, metavar="EMPLOYEE_ID",
        help='Табельный номер / ID пользователя (рекомендуется обязательно). Сервер выводит из него детерминированный client_id: одна и та же идентичность на разных устройствах и после переустановки; алгоритм рекомендаций накапливает данные между устройствами. Если на сервере выставлено allow_anonymous: false, подключение без --name будет отклонено (403).',
    )
    p_conn.add_argument(
        "--foreground", action="store_true",
        help='Запустить демон-цикл в переднем плане с блокировкой (по умолчанию передаётся системным средствам автозапуска и работает в фоне). Фоновая задача исполняет именно этот режим; можно запустить вручную для отладки.',
    )
    p_conn.add_argument(
        "--no-auto-update", action="store_true", dest="no_auto_update",
        help='Отключить проверку автообновления (по умолчанию раз в час запрашивается PyPI; при новой версии — обновление и перезапуск).',
    )
    p_conn.add_argument(
        "--no-skill", action="store_true", dest="no_skill",
        help='Только подключиться к серверу, не устанавливая руководство /xskill-helper в обнаруженные на этой машине агенты',
    )
    p_conn.add_argument(
        "--target-root", default=None,
        help='[тест/изоляция] корень HOME для установки и обнаружения (по умолчанию — настоящий HOME)',
    )
    p_conn.add_argument(
        "--privacy", choices=["allowlist", "denylist", "auto"], default=None,
        help='Задать локальный режим загрузки перед подключением (то же, что xskill privacy mode). allowlist = загружать только разрешённые проекты',
    )

    p_privacy = sub.add_parser(
        "privacy",
        help='Управлять тем, чьи локальные траектории загружаются на team server',
        description=_PRIVACY_HELP_DESCRIPTION,
        epilog=_PRIVACY_HELP_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_privacy.add_argument(
        "privacy_action",
        choices=["status", "mode", "allow", "deny", "clear", "review"],
        metavar="<command>",
        help="status | mode [allowlist|denylist|auto] | allow [path] | deny [path] | clear [path] | review",
    )
    p_privacy.add_argument("target", nargs="?", type=str,
                           help='Значение mode или путь к проекту (по умолчанию — текущий каталог)')
    p_privacy.add_argument("--json", action="store_true", help='JSON-вывод для машинной обработки')

    p_start = sub.add_parser(
        "start", help='Установить connect как фоновую службу (автозапуск + самовосстановление после сбоев)',
    )
    p_start.add_argument("--json", action="store_true", help='JSON-вывод для машинной обработки')

    p_stop = sub.add_parser("stop", help='Остановить и удалить фоновую задачу connect')
    p_stop.add_argument("--json", action="store_true", help='JSON-вывод для машинной обработки')

    p_status = sub.add_parser("status", help='Показать состояние фоновой задачи connect')

    p_update = sub.add_parser("update", help='Немедленно проверить новую версию на PyPI и обновиться (при наличии — с перезапуском)')
    p_update.add_argument(
        "--use-proxy", action="store_true",
        help='Резервное получение wheel с сервера через системный прокси/переменные окружения (по умолчанию — напрямую, в обход корпоративного SWG-прокси).',
    )
    p_status.add_argument("--json", action="store_true", help='JSON-вывод для машинной обработки')

    sub.add_parser(
        "dashboard",
        help='Напечатать ссылку входа без пароля: клик открывает дашборд сервера от вашего имени',
    )

    p_mcp = sub.add_parser(
        "mcp",
        help='MCP-сервер (stdio) для OpenCode и других агентов: навыки и коллективная память команды как инструменты',
    )
    p_mcp.add_argument(
        "--stdio", action="store_true",
        help='транспорт stdio: JSON-RPC 2.0, по одному сообщению на строку (единственный поддерживаемый)',
    )

    p_stats = sub.add_parser(
        "stats", help="Show token usage & estimated cost (Issue #43)",
    )
    p_stats.add_argument("--json", action="store_true", help='JSON-вывод для машинной обработки')
    p_stats.add_argument("--watch", action="store_true",
                         help='Полноэкранное обновление в стиле htop (каждые 2 с)')

    p_read = sub.add_parser(
        "read",
        help='Подключить db от ngagent и opencode через мост в базу',
    )
    p_read.add_argument("path", help='Файл или каталог db')
    p_read.add_argument("--eco", default="ngagent",
                        choices=sorted(SQLITE_SPEC_BY_ECO),
                        help='Экосистема, к которой относится db (по умолчанию ngagent)')
    p_read.add_argument("--recursive", "-r", action="store_true",
                        help='В режиме каталога рекурсивно искать *.db')
    p_read.add_argument("--no-register", action="store_true",
                        help='Только мост, без регистрации watch_dir (обычно не нужно)')

    p_rebuild = sub.add_parser(
        "rebuild", help='Перезапустить дистилляцию на существующих исходных траекториях (пересоздать навыки более сильной моделью)',
    )
    p_rebuild.add_argument(
        "--force", action="store_true",
        help='Сначала очистить дистиллированные навыки (внесённые через import — остаются) и разбитые атомы, затем полный перезапуск',
    )
    p_rebuild.add_argument("--eco", default=None,
                           help='Перезапускать только траектории одной экосистемы (по умолчанию — все)')
    p_rebuild.add_argument("--traj", default=None,
                           help='Перезапускать только один id траектории (для отладки)')
    p_rebuild.add_argument(
        "--ignore-model-mismatch", action="store_true",
        help='Пропустить защитный барьер «модель демона ≠ модель в config», перезапустить текущей работающей моделью',
    )

    p_repair_baselines = sub.add_parser(
        "repair-baselines",
        help='Безопасный аудит и пересчёт базовых линий исторических copy-установок',
    )
    p_repair_baselines.add_argument(
        "--skill", default=None,
        help='Обрабатывать только указанное имя навыка (по умолчанию — все активные copy-установки)',
    )
    p_repair_baselines.add_argument(
        "--dry-run", action="store_true",
        help='Только аудит и отчёт о том, что можно починить, без записи в книгу установок',
    )
    p_repair_baselines.add_argument(
        "--json", action="store_true", help='JSON-вывод для машинной обработки',
    )

    return p


def _setup_logging(debug: bool, quiet: bool, *, command: str = "") -> None:
    """配置 logging。

    - ``serve``：用 ``log_setup.configure_logging`` 拆 component 到独立文件
      （~/.xskill/logs/xskill.<component>.log）+ stdout 简略输出，方便
      tail -f 单独跟某条流水。
    - 其他短命令（``search`` / ``registry``）：保留旧 basicConfig，stdout
      only，不创建文件 handler——这些命令几秒就退，没必要落日志。
    """
    if command in ("serve", "connect"):
        # serve / connect — оба долгоиграющие демоны; пишем файловые логи в режиме file-split
        from xskill.config import get_logs_dir
        from xskill.utils.logging import configure_logging
        configure_logging(get_logs_dir(), debug=debug, quiet=quiet, stdout=True)
        return

    # Старый путь через basicConfig (короткие команды)
    if debug:
        level, fmt = logging.DEBUG, "%(asctime)s [%(name)s] %(levelname)s %(message)s"
    elif quiet:
        level, fmt = logging.WARNING, "%(message)s"
    else:
        level, fmt = logging.INFO, "%(asctime)s [%(name)s] %(message)s"
    logging.basicConfig(level=level, format=fmt, datefmt="%H:%M:%S")
    for noisy in ("httpx", "httpcore", "openai", "xskill.utils.llm", "agno"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


# ═══════════════════════════════════════════════════════════════
# main
# ═══════════════════════════════════════════════════════════════

def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    if not args.command:
        parser.print_help()
        return 1

    set_overrides(debug=args.debug, quiet=args.quiet)

    if _cli_mutates(args.command, args):
        try:
            _check_persisted_cli_management()
        except Exception as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2

    _setup_logging(args.debug, args.quiet, command=args.command)

    if args.command == "distill":
        return cmd_distill(args)

    if args.command == "registry" and args.registry_action in ("add", "remove"):
        if not args.path:
            parser.error(f"path is required for 'registry {args.registry_action}'")

    # init: первичная настройка этой машины — скан harness, конвертация траекторий, опционально установка helper; config.yaml не трогает.
    if args.command == "init":
        return cmd_init(args)

    # connect — тонкий клиент: не читает config.yaml / не требует llm.api_key / не строит фасад XSkill
    if args.command == "connect":
        return cmd_connect(args)

    # start/stop/status управляют постоянной задачей connect — тоже сторона тонкого клиента, config.yaml не трогает.
    if args.command == "start":
        return cmd_start(args)
    if args.command == "stop":
        return cmd_stop(args)
    if args.command == "status":
        return cmd_status(args)
    if args.command == "privacy":
        return cmd_privacy(args)
    if args.command == "update":
        return cmd_update(args)
    if args.command == "dashboard":
        return cmd_dashboard(args)

    # MCP-сервер — тонкий клиентский режим: не требует config.yaml / llm.api_key.
    if args.command == "mcp":
        if not getattr(args, "stdio", False):
            parser.error("для mcp требуется флаг --stdio")
        return cmd_mcp(args)

    # Поиск/скачивание/загрузка skillhub — на стороне тонкого клиента (идёт через team server), config.yaml не трогает.
    if args.command == "search":
        return cmd_search(args)
    if args.command == "traj":
        if args.traj_action == "search":
            return cmd_search_traj(args)
        if args.traj_action == "read":
            return cmd_read_traj(args)
        parser.error('для traj требуется search или read')
    if args.command == "atom":
        if args.atom_action == "search":
            return cmd_search_atom(args)
        if args.atom_action == "read":
            return cmd_read_atom(args)
        parser.error('для atom требуется search или read')
    if args.command == "download":
        return cmd_download(args)
    if args.command == "upload":
        return cmd_upload(args)
    if args.command == "generate":
        return cmd_generate(args)
    if args.command == "import":
        return cmd_import(args)

    # stats только читает registry; config.yaml / llm.api_key / фасад не нужны
    if args.command == "stats":
        return cmd_stats(args)

    # read / rebuild работают только с registry + файлами; llm.api_key / фасад не нужны —
    # повторный прогон выполняет запущенный watcher, эта команда делает лишь «сброс/мост».
    if args.command == "read":
        return cmd_read(args, None)
    if args.command == "rebuild":
        return cmd_rebuild(args, None)
    if args.command == "repair-baselines":
        return cmd_repair_baselines(args)

    # `registry list` для team-клиента: если машина — client (есть team_client.json) и нет
    # standalone-данных (watch_dirs пуст), переходим на вычисляемое представление. Стоит перед config/фасадом
    # — чисто клиентская машина без config.yaml может смотреть напрямую. Машины standalone/server (watch_dirs
    # непустые) идут старым путём и не затрагиваются (даже если здесь тоже сохранён team_client.json).
    if args.command == "registry" and args.registry_action == "list":
        from xskill.config import get_team_client_state_path
        if (get_team_client_state_path().is_file()
                and _standalone_watch_dir_count() == 0):
            return cmd_registry_list_client()

    # auto-init при первом запуске: и serve, и registry нужен config.yaml.
    # Если его нет — записываем шаблон и просим пользователя вписать key и запустить снова — дружелюбнее, чем сразу бросить traceback.
    from xskill.config import CONFIG_PATH, ensure_config_exists
    if not ensure_config_exists():
        print(
            f"\n  Created a config template at {CONFIG_PATH}\n"
            f"  Edit it — fill in llm.api_key and embedding.api_key — "
            f"then run `xskill {args.command}` again.\n",
            file=sys.stderr,
        )
        return 0

    from xskill import XSkill
    xskill = XSkill()

    handler = {
        "serve":    cmd_serve,
        "registry": cmd_registry,
    }.get(args.command)
    return handler(args, xskill) if handler else (parser.print_help() or 1)


if __name__ == "__main__":
    sys.exit(main() or 0)
