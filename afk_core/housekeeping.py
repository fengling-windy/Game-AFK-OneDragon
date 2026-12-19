from contextlib import nullcontext
import logging
import os
import shutil
import time

from . import config
from .numval import as_float, as_int

log = logging.getLogger("afk.housekeeping")

PROJECT_LOG_MAX_BYTES = 5 * 1024 * 1024
PROJECT_LOG_KEEP_BYTES = 2 * 1024 * 1024


def _emit(bus, message, level="info"):
    if bus is None:
        return
    try:
        bus.emit({"project": "core", "kind": "housekeeping", "level": level, "message": message, "data": {}})
    except Exception as exc:
        log.warning("housekeeping emit failed: %s", exc)


def _older_than(path, cutoff):
    try:
        return path.stat().st_mtime < cutoff
    except OSError:
        return False


def _known_project_names():
    names = {"core", "update", "emulator"}
    for base in list(names):
        names.add(config.safe_fs_slug(base))
    try:
        reg = config.registry() or {}
        for k in (reg.get("projects") or {}).keys():
            key_str = str(k)
            names.add(key_str)
            names.add(config.safe_fs_slug(key_str))
    except Exception:
        pass
    try:
        from . import scripts as _scripts

        for item in _scripts.list_scripts() or []:
            sid = str(item.get("id") or "").strip()
            if sid:
                task_key = "script:" + sid
                names.add(task_key)
                names.add(config.safe_fs_slug(task_key))
    except Exception:
        pass
    return names


def _is_rolling_project_log(path, known_projects=None):
    # 优先按已注册项目集合识别滚动日志（支持含下划线的项目名如 my_game.log）；
    # 未命中集合时回退原有规则：单次运行文件为 "<project>_<runid>.out.log" 等。
    if path.suffix != ".log":
        return False
    if known_projects is not None and path.stem in known_projects:
        return True
    return "_" not in path.stem


def _keep_tail(path, keep_bytes):
    """把文件内容换成「尾部 keep_bytes 字节，从一个整行开始」，返回是否真的截了。"""
    try:
        size = path.stat().st_size
    except OSError:
        return False
    if size <= keep_bytes or keep_bytes <= 0:
        return False
    try:
        with open(path, "r+b") as f:
            f.seek(0, os.SEEK_END)
            actual_size = f.tell()
            if actual_size <= keep_bytes:
                return False
            f.seek(-keep_bytes, os.SEEK_END)
            tail = f.read(keep_bytes)
            newline = tail.find(b"\n")
            if newline >= 0:
                tail = tail[newline + 1:]
            if not tail:
                return False
            f.seek(0)
            f.write(tail)
            f.truncate(len(tail))
    except OSError:
        return False
    return True


def cleanup_logs(bus=None, settings=None):
    cfg = ((settings or config.settings()).get("housekeeping") or {})
    if not cfg.get("enabled", True):
        return {"enabled": False}
    now = time.time()
    log_cutoff = now - as_float(
        cfg.get("log_days", 14),
        14.0,
        low=0,
        what="housekeeping.log_days",
    ) * 86400
    report_cutoff = now - as_float(
        cfg.get("report_days", 30),
        30.0,
        low=0,
        what="housekeeping.report_days",
    ) * 86400
    removed = 0

    known_projects = _known_project_names()
    bus_io_lock = bus.io_lock if (bus is not None and hasattr(bus, "io_lock")) else nullcontext

    if config.PROJECT_LOGS.exists():
        for path in config.PROJECT_LOGS.iterdir():
            if not path.is_file() or _is_rolling_project_log(path, known_projects):
                continue
            if _older_than(path, log_cutoff):
                try:
                    path.unlink()
                    removed += 1
                except OSError as exc:
                    # 文件被别的进程占着（正在写的日志）删不掉是常态，
                    # 但只删得掉一半会让「保留天数」越来越不准。
                    log.debug("remove old project log %s failed: %s", path.name, exc)

        for path in config.PROJECT_LOGS.glob("*.log"):
            if not _is_rolling_project_log(path, known_projects):
                continue
            try:
                if path.stat().st_size > PROJECT_LOG_MAX_BYTES:
                    with bus_io_lock():
                        if bus is not None and hasattr(bus, "close_handles_locked"):
                            bus.close_handles_locked()
                        truncated = _keep_tail(path, PROJECT_LOG_KEEP_BYTES)
                    if truncated:
                        _emit(bus, "project log truncated: {0}".format(path.name))
            except OSError as exc:
                # 截断失败会让这份日志无限长下去，至少留下一条线索
                log.debug("project log truncation failed: %s: %s", path.name, exc)

    max_bytes = as_int(
        as_float(cfg.get("events_max_mb", 50), 50.0, low=0, what="housekeeping.events_max_mb")
        * 1024
        * 1024,
        50 * 1024 * 1024,
        low=0,
    )
    try:
        events = config.EVENTS_FILE
        if events.exists() and events.stat().st_size > max_bytes:
            with bus_io_lock():
                if bus is not None and hasattr(bus, "close_handles_locked"):
                    bus.close_handles_locked()
                truncated = _keep_tail(events, max_bytes // 2)
            if truncated:
                _emit(bus, "events.jsonl truncated to last {0} MB".format(max_bytes // 2 // 1024 // 1024))
    except OSError as exc:
        log.warning("events.jsonl truncation failed: %s", exc)

    durations_max = as_int(
        as_float(
            cfg.get("durations_max_mb", 1), 1.0, low=0, what="housekeeping.durations_max_mb"
        )
        * 1024
        * 1024,
        1 * 1024 * 1024,
        low=0,
    )
    try:
        durations = config.DURATIONS_FILE
        if durations.exists() and durations.stat().st_size > durations_max:
            with config.DURATIONS_LOCK:
                truncated = _keep_tail(durations, durations_max // 2)
            if truncated:
                _emit(bus, "durations.jsonl truncated")
    except OSError as exc:
        log.warning("durations.jsonl truncation failed: %s", exc)

    # 旧版本用 os.replace 截断 events.jsonl，失败时会把 .tmp 留在 logs/ 里。
    # 现在改成原地重写，这些残留没有用处了，顺手清掉（只清自己的命名，别乱删）。
    for name in ("events.jsonl.tmp", "durations.jsonl.tmp"):
        stale = config.LOGS_DIR / name
        try:
            if stale.exists():
                stale.unlink()
        except OSError as exc:
            # 残留清不掉不致命，但会是 logs 目录长期带着垃圾的信号
            log.debug("remove stale %s failed: %s", name, exc)

    if config.REPORTS_DIR.exists():
        for path in config.REPORTS_DIR.iterdir():
            if path.is_dir() and _older_than(path, report_cutoff):
                shutil.rmtree(path, ignore_errors=True)
                if not path.exists():
                    removed += 1

    if removed:
        _emit(bus, "housekeeping removed {0} old item(s)".format(removed))
    return {"removed": removed}
