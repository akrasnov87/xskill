#!/usr/bin/env bash
#
# relocate_xskill.sh —— онлайн-перенос ~/.xskill в другое место (по умолчанию /home/xskill) через symlink,
# чтобы процессы незаметно продолжали читать и писать в новое место. Процессы xskill не останавливаем.
#
# Контекст (жёсткие ограничения, видимые из кода):
#   - XSKILL_HOME жёстко зашит в config.py = Path.home()/".xskill", env-переключателя нет,
#     поэтому перенаправлять можно только на уровне файловой системы через symlink.
#   - sqlite для registry/atom и прочих — все короткие соединения (открыл-использовал-закрыл), в момент переключения почти не заняты.
#   - логи — постоянные RotatingFileHandler, долго держат открытыми logs/*.log.
#
# Два пути миграции (скрипт определяет сам):
#   ① та же ФС → `mv` (rename). inode не меняется, даже постоянные дескрипторы логов автоматически идут за новым местом,
#     риск близок к нулю. Единственное окно: несколько микросекунд между mv и ln, когда ~/.xskill отсутствует (watcher самолечится).
#   ② другая ФС → только копирование rsync. Старые дескрипторы логов продолжат писать в старое место до перезапуска процессов;
#     и во время копирования watcher всё ещё пишет → есть гонка. Два прохода rsync сужают окно; после рекомендуется перезапуск процессов.
#
# Использование:
#   scripts/relocate_xskill.sh                 # dry-run: только печать плана и возможности
#   scripts/relocate_xskill.sh --apply         # реальное выполнение
#   SRC=/root/.xskill DST=/data/xskill scripts/relocate_xskill.sh --apply
#
set -euo pipefail

SRC="${SRC:-$HOME/.xskill}"
DST="${DST:-/home/xskill}"
APPLY=0
[[ "${1:-}" == "--apply" ]] && APPLY=1

die() { echo "ERROR: $*" >&2; exit 1; }
note() { echo "  - $*"; }

# ── предварительные проверки (при проблеме сразу throw, без fallback) ──────────────────────
[[ -e "$SRC" ]] || die "源不存在: $SRC"
[[ -L "$SRC" ]] && die "源已是 symlink，疑似已迁移过: $SRC -> $(readlink "$SRC")"
[[ -d "$SRC" ]] || die "源不是目录: $SRC"
if [[ -e "$DST" ]]; then
    [[ -d "$DST" && -z "$(ls -A "$DST" 2>/dev/null)" ]] \
        || die "目标已存在且非空，请先清理: $DST"
fi

# ── определение той же/другой ФС (сравнение device id) ─────────────────────────────────
DST_PARENT="$(dirname "$DST")"
mkdir -p "$DST_PARENT"
SRC_DEV="$(stat -c %d "$SRC")"
DST_DEV="$(stat -c %d "$DST_PARENT")"
if [[ "$SRC_DEV" == "$DST_DEV" ]]; then
    MODE="same-fs (mv/rename，inode 不变，最安全)"
    METHOD="mv"
else
    MODE="cross-fs (rsync 拷贝，旧句柄需重启才脱钩)"
    METHOD="rsync"
fi

SRC_SIZE="$(du -sh "$SRC" 2>/dev/null | cut -f1)"
echo "================================================================"
echo "  xskill 在线迁移计划"
echo "================================================================"
note "源 SRC      : $SRC  (~$SRC_SIZE)"
note "目标 DST    : $DST"
note "文件系统    : $MODE"
note "迁移方式    : $METHOD"
note "在跑的进程  :"
pgrep -af "xskill" | sed 's/^/      /' || echo "      (未发现 xskill 进程)"
echo "================================================================"

if [[ "$APPLY" -ne 1 ]]; then
    echo "（dry-run。确认无误后加 --apply 执行）"
    if [[ "$METHOD" == "rsync" ]]; then
        echo
        echo "⚠ 跨文件系统提醒：rsync 完成、symlink 切换后，进程里常驻的日志 fd"
        echo "  仍写在旧位置(${SRC}.bak.*)。要让日志也归位，需在低峰期重启 xskill。"
    fi
    exit 0
fi

# ── реальное выполнение ───────────────────────────────────────────────────────
TS="$(date +%Y%m%d-%H%M%S)"

if [[ "$METHOD" == "mv" ]]; then
    echo ">> 同 fs：原子 rename"
    # rename не меняет inode → все уже открытые дескрипторы продолжают работать и идут за новым местом.
    mv "$SRC" "$DST"
    ln -s "$DST" "$SRC"          # окно в несколько микросекунд; watcher самолечится на следующем scan
    echo ">> 完成：$SRC -> $(readlink "$SRC")"
else
    echo ">> 跨 fs：两遍 rsync 压窄竞态窗口"
    command -v rsync >/dev/null || die "需要 rsync，请先安装"
    # первый проход: массовый (процессы всё ещё пишут, расхождения допустимы)
    rsync -aHAX --delete "$SRC"/ "$DST"/
    # сброс WAL sqlite на диск: сливаем -wal в основную БД, чтобы второй проход скопировал согласованный основной файл
    for db in "$SRC"/*.db; do
        [[ -e "$db" ]] || continue
        sqlite3 "$db" "PRAGMA wal_checkpoint(TRUNCATE);" >/dev/null 2>&1 || true
    done
    # второй проход: инкрементальный (быстрый, добирает только записи после первого прохода)
    rsync -aHAX --delete "$SRC"/ "$DST"/
    # атомарное переключение: старому каталогу даём имя бэкапа → сразу создаём symlink
    mv "$SRC" "${SRC}.bak.${TS}"
    ln -s "$DST" "$SRC"
    echo ">> 完成：$SRC -> $(readlink "$SRC")"
    echo ">> 旧数据已备份到 ${SRC}.bak.${TS}（确认新位置无误后再删）"
    echo "⚠ 进程内常驻日志 fd 仍指向备份目录，低峰期重启 xskill 后日志归位。"
fi

# ── проверка ───────────────────────────────────────────────────────────────────
echo ">> 验证:"
note "symlink : $SRC -> $(readlink "$SRC")"
note "registry: $(ls -l "$DST/registry.db" 2>/dev/null || echo '缺失!')"
if command -v sqlite3 >/dev/null; then
    INTEG="$(sqlite3 "$DST/registry.db" "PRAGMA integrity_check;" 2>&1 | head -1)"
    note "db 完整性: $INTEG"
fi
echo "完成。"
