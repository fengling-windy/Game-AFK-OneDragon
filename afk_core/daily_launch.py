"""「每天第一次启动时自动开始一键挂机」的状态持久化与触发判定。

语义说明：
  * 仅在开启 `gui.autostart_chain_first_launch_daily`（默认 False）且实际触发
    每日首次启动自动运行时，按本地日历日期（YYYY-MM-DD）记录触发日期。
  * 因此：
      - 开关关闭时启动不会消耗当天额度；若用户当天开启开关并重启，下次启动会触发一次。
      - 当天已触发过后，同一天再次启动不再重复自动运行；次日（本地日期切换后）自动恢复。
      - 若已指定 `--autorun`、已开启「启动后自动开始一键挂机」、或任务链已在运行，不会重复触发。
      - `AFK_DRY_RUN=1` 演练模式或 `start_chain()` 返回 False 时，不消耗当天记录。

标记文件位于 `logs/daily_launch.json`（受 `config.LOGS_DIR` 控制，不纳入 Git 跟踪，
且不被 `housekeeping.cleanup_logs` 清理）。读写均带线程锁与原子落盘，损坏或不可读时
安全降级而不崩溃。
"""

import datetime
import json
import logging
import os
import threading
import time
from pathlib import Path

from . import config

log = logging.getLogger("afk.daily_launch")

_LOCK = threading.Lock()


def marker_path():
    """动态计算标记文件路径，便于测试通过 monkeypatch `config.LOGS_DIR` 隔离。"""
    return Path(config.LOGS_DIR) / "daily_launch.json"


def _coerce_timestamp(when=None):
    if when is None:
        return float(time.time())
    if isinstance(when, datetime.datetime):
        return float(when.timestamp())
    if isinstance(when, datetime.date):
        dt = datetime.datetime(when.year, when.month, when.day, 0, 0, 0)
        return float(dt.timestamp())
    return float(when)


def date_for(when=None, local=True):
    """将时间转换为 YYYY-MM-DD 字符串（默认本地时区）。"""
    if isinstance(when, datetime.date) and not isinstance(when, datetime.datetime):
        return when.strftime("%Y-%m-%d")
    ts = _coerce_timestamp(when)
    tm = time.localtime(ts) if local else time.gmtime(ts)
    return time.strftime("%Y-%m-%d", tm)


def today(local=True):
    return date_for(None, local=local)


def _read_record_unlocked():
    path = marker_path()
    try:
        # 先检查存在性，避免 config.read_text 对不存在的文件做 12 次退避重试（约 0.78s）
        if not path.exists():
            return None
        raw = config.read_text(path)
        data = json.loads(raw)
        if not isinstance(data, dict):
            log.warning(
                "daily launch marker %s is not a JSON object (got %s); ignoring",
                path,
                type(data).__name__,
            )
            return None
        return data
    except (OSError, UnicodeDecodeError, ValueError, TypeError) as exc:
        log.warning("read daily launch marker failed: %s: %s", type(exc).__name__, exc)
        return None


def load_record():
    """读取每日首次启动标记；文件不存在、损坏或不可读时返回 None。"""
    with _LOCK:
        return _read_record_unlocked()


def _record_matches_day(data, day):
    if not isinstance(data, dict):
        return False
    raw_date = data.get("date")
    return isinstance(raw_date, str) and raw_date.strip() == day


def triggered_today(when=None):
    """指定本地日期（默认今天）是否已经触发过每日首次启动自动运行。"""
    day = date_for(when)
    return _record_matches_day(load_record(), day)


def should_trigger_today(when=None):
    """指定本地日期（默认今天）是否仍可触发每日首次启动自动运行。"""
    return not triggered_today(when=when)


def _write_record_unlocked(payload):
    path = marker_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        config.write_text_atomic(
            path,
            json.dumps(payload, ensure_ascii=False, indent=2),
        )
        return True
    except (OSError, ValueError, TypeError) as exc:
        log.warning("write daily launch marker failed: %s: %s", type(exc).__name__, exc)
        return False


def mark_triggered(when=None, source="gui_startup"):
    """原子写入当天触发记录；写入失败时记录告警并返回 None，不抛异常。"""
    ts = _coerce_timestamp(when)
    payload = {
        "date": date_for(when),
        "ts": ts,
        "source": str(source or "gui_startup"),
    }
    with _LOCK:
        if not _write_record_unlocked(payload):
            return None
    return payload


def _claim_today_detail(when=None, source="gui_startup"):
    """在锁内原子判定并占领当天触发资格，返回 (claimed, previous_record, status)。"""
    day = date_for(when)
    ts = _coerce_timestamp(when)
    payload = {
        "date": day,
        "ts": ts,
        "source": str(source or "gui_startup"),
    }
    with _LOCK:
        existing = _read_record_unlocked()
        if _record_matches_day(existing, day):
            return False, existing, "already_triggered"
        if not _write_record_unlocked(payload):
            return False, existing, "write_failed"
        return True, existing, "claimed"


def claim_today(when=None, source="gui_startup"):
    """在锁内原子判定并占领当天的触发资格。

    返回 True 表示本次成功占领并完成落盘；返回 False 表示当天已触发过或落盘失败。
    """
    claimed, _previous, _status = _claim_today_detail(when=when, source=source)
    return claimed


def restore_record(record):
    """回滚到占领前的记录（用于 start_chain 返回 False 或异常时释放今日资格）。"""
    with _LOCK:
        if isinstance(record, dict):
            return _write_record_unlocked(record)
        path = marker_path()
        try:
            path.unlink(missing_ok=True)
            return True
        except OSError as exc:
            log.warning("remove daily launch marker failed: %s: %s", type(exc).__name__, exc)
            return False


def clear():
    """清除今日触发记录，使下次启动可重新触发每日首次启动自动运行。"""
    with _LOCK:
        path = marker_path()
        try:
            path.unlink(missing_ok=True)
            return True
        except OSError as exc:
            log.warning("clear daily launch marker failed: %s: %s", type(exc).__name__, exc)
            return False


def status_info(when=None):
    """返回供 GUI/CLI 展示的状态快照。"""
    data = load_record()
    day = date_for(when)
    same_day = _record_matches_day(data, day)
    raw_date = (data or {}).get("date")
    last_date = raw_date.strip() if isinstance(raw_date, str) else ""
    return {
        "triggered_today": same_day,
        "last_date": last_date,
        "last_ts": (data or {}).get("ts"),
        "source": str((data or {}).get("source") or ""),
        "today": day,
        "path": str(marker_path()),
    }


def decide_startup_autorun(settings=None, *, cli_autorun=False, is_busy=False, when=None):
    """判定 GUI 启动时应执行的自动运行模式（保证绝不重复触发）。

    返回值：
      - "cli"         : 由命令行 `--autorun` 显式触发
      - "always"      : 由设置「启动后自动开始一键挂机」触发（每次启动）
      - "daily_first" : 由设置「每天第一次启动时自动开始一键挂机」触发（每日一次）
      - None          : 本次启动不自动运行
    """
    if is_busy:
        return None
    if cli_autorun:
        return "cli"
    data = settings if isinstance(settings, dict) else {}
    if config.autostart_chain_on_launch_enabled(data):
        return "always"
    if config.autostart_first_launch_daily_enabled(data) and should_trigger_today(when=when):
        return "daily_first"
    return None


def execute_startup_autorun(
    reason,
    *,
    start_chain,
    is_busy,
    is_quitting=None,
    get_settings=None,
    log_fn=None,
    dry_run=None,
    when=None,
):
    """在延迟定时器到期后执行启动自动运行，含退出/并发/禁用/干跑/回滚保护。"""
    emit_log = log_fn or (lambda *_args, **_kwargs: None)
    if reason not in ("cli", "always", "daily_first"):
        return False
    if callable(is_quitting) and is_quitting():
        return False
    if callable(is_busy) and is_busy():
        emit_log("core", "info", "启动自动运行已跳过：任务链或项目已在运行")
        return False

    if reason != "daily_first":
        return bool(start_chain())

    current_settings = get_settings() if callable(get_settings) else config.settings()
    if not config.autostart_first_launch_daily_enabled(current_settings):
        emit_log("core", "info", "每天第一次启动自动运行已关闭，跳过本次自动运行")
        return False

    is_dry_run = (os.environ.get("AFK_DRY_RUN") == "1") if dry_run is None else bool(dry_run)
    if is_dry_run:
        if not should_trigger_today(when=when):
            emit_log("core", "info", "每天第一次启动自动运行：今日已触发过，跳过本次演练")
            return False
        emit_log("core", "info", "演练模式 (AFK_DRY_RUN=1)：不消耗今日首次启动记录")
        return bool(start_chain())

    claimed, previous, status = _claim_today_detail(when=when, source="gui_startup")
    if not claimed:
        if status == "write_failed":
            emit_log("core", "warn", "每天第一次启动自动运行：无法写入今日记录，已跳过本次自动运行")
        else:
            emit_log("core", "info", "每天第一次启动自动运行：今日已触发过，本次启动不重复运行")
        return False

    try:
        started = bool(start_chain())
    except Exception:
        restore_record(previous)
        raise

    if not started:
        restore_record(previous)
        emit_log("core", "info", "每天第一次启动自动运行未启动（任务链可能已在运行），已保留今日触发资格")
        return False
    return True
