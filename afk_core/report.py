import hashlib
import json
import logging
import os
import re
import time
from pathlib import Path

from . import config
from .ansi import strip_ansi

log = logging.getLogger("afk.report")

MASK = re.compile(
    r"(?:password|passwd|pwd|secret|token|cookie|api_?key|access_?key|private_?key|"
    r"authorization|auth_?token|credential|sendkey|sckey|webhook|bot_?url|endpoint|chat_?id)",
    re.IGNORECASE,
)
_URL_CRED_RE = re.compile(r"(https?://)([^\s/:@]+:[^\s@]+)@", re.IGNORECASE)
_TEXT_SECRET_RE = re.compile(
    r"((?:X-AFK-(?:Project-)?Token|Authorization)\s*[:=]\s*(?:(?:Bearer|Basic)\s+)?\S+"
    r"|(?:Bearer|Basic)\s+[A-Za-z0-9._\-+/=]{8,}"
    r"|https?://[^\s/:@]+:[^\s@]+@"
    r"|hooks\.slack\.com/services/[^\s'\"<>]+"
    r"|sctapi\.ftqq\.com/SCT[A-Za-z0-9]+"
    r"|(?:access_token|webhook_key|bot_token|sendkey|sckey|key)=[^\s&'\"#]+"
    r"|(?:password|passwd|secret|token|api_?key|sendkey)\s*[:=]\s*['\"]?[^\s'\",;]{4,}['\"]?"
    r"|github_pat_[A-Za-z0-9_]{20,}"
    r"|gh[pousr]_[A-Za-z0-9]{16,}"
    r"|SCT[0-9A-Za-z]{16,})",
    re.IGNORECASE,
)


def _redact_url_credentials(text):
    if not text:
        return ""
    return _URL_CRED_RE.sub(r"\1***@", text)


def _sanitize_text(text):
    if not text:
        return ""
    return _TEXT_SECRET_RE.sub("***", _redact_url_credentials(text))


def sanitize_text(text):
    """公开文本脱敏入口：清理 URL 凭据、各类 Token、Webhook 与 SendKey。"""
    return _sanitize_text(str(text or ""))


def _mask_value(value):
    if isinstance(value, str):
        return _sanitize_text(value)
    return value


def _mask(value, key=""):
    key_str = str(key)
    if MASK.search(key_str):
        return "***"
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if key_str.lower() == "notifications" and str(k).lower() == "params":
                out[k] = "***"
            else:
                out[k] = _mask(v, k)
        return out
    if isinstance(value, list):
        return [_mask(v, key) for v in value]
    return _mask_value(value)


def error_signature(text):
    # 先抹掉 ANSI 颜色：同一条错误带上 \x1b[31m 和不带颜色必须是同一个签名，
    # 否则 find_recent() 的去重失效，同一错误在几小时内会重复生成报告。
    normalized = re.sub(r"\s+", " ", strip_ansi(text or "").strip().lower())
    # 先归一化十六进制地址再归一化十进制数字，避免 \d+ 把 0x... 的前缀 0 提前替换成 N
    normalized = re.sub(r"0x[0-9a-f]+", "H", normalized)
    normalized = re.sub(r"\d+", "N", normalized)
    return hashlib.sha1(normalized.encode("utf-8", errors="ignore")).hexdigest()[:16]


def find_recent(signature, hours=20):
    if not signature or hours <= 0:
        return None
    try:
        if not config.ERROR_INDEX.exists():
            return None
        cutoff = time.time() - float(hours) * 3600
        with open(config.ERROR_INDEX, "r", encoding="utf-8") as f:
            lines = f.readlines()[-500:]
        for line in reversed(lines):
            try:
                entry = json.loads(line)
            except (json.JSONDecodeError, ValueError) as exc:
                logging.getLogger("afk.report").debug("skip malformed error index line: %s", exc)
                continue
            # 坏行可能是数组/字符串：直接跳过，不能让后面的好记录一起被放弃
            if not isinstance(entry, dict):
                continue
            if entry.get("signature") == signature and _safe_float(entry.get("ts")) >= cutoff:
                return entry.get("dir")
    except Exception:
        return None
    return None


def take_screenshot(target: Path):
    try:
        import mss

        target.parent.mkdir(parents=True, exist_ok=True)
        mss_cls = getattr(mss, "MSS", None) or mss.mss
        with mss_cls() as sct:
            monitor = sct.monitors[0]
            shot = sct.grab(monitor)
            mss.tools.to_png(shot.rgb, shot.size, output=str(target))
        return True
    except Exception:
        return False


def _tail(path: Path, lines=200, max_bytes=262144):
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            read_size = min(size, max(4096, int(max_bytes)))
            if read_size > 0:
                f.seek(-read_size, os.SEEK_END)
            raw = f.read(read_size).decode("utf-8", errors="ignore")
        # 子项目输出带 ANSI 颜色（MaaEnd 的 [ERR] 行就是 \x1b[31m…\x1b[0m），
        # 原样写进报告的话用户看到的是 `[31m` 这种垃圾，而且颜色码会混进
        # error_signature() 的关键字，让同一条错误算成两种、去重失效。
        tail_lines = raw.splitlines(keepends=True)[-lines:]
        return _sanitize_text(strip_ansi("".join(tail_lines)))
    except Exception:
        return ""


def create_report(project, reason, run, watcher, bus, repair_log=None, extra=None):
    now = time.time()
    ts = time.strftime("%Y%m%d_%H%M%S", time.localtime(now))
    ms = int((now - int(now)) * 1000)
    safe_project = config.safe_fs_slug(project, default="project")
    base_dir = config.REPORTS_DIR.resolve()
    report_dir = (base_dir / "{0}_{1:03d}_{2}".format(ts, ms, safe_project)).resolve()
    if not report_dir.is_relative_to(base_dir) or report_dir == base_dir:
        report_dir = base_dir / "{0}_{1:03d}_project".format(ts, ms)
    report_dir.mkdir(parents=True, exist_ok=True)

    events = []
    if run is not None:
        events = bus.project_events(project, run.run_id)
    events_text = "\n".join(_sanitize_text(json.dumps(e, ensure_ascii=False)) for e in events[-400:])
    (report_dir / "events.jsonl").write_text(events_text, encoding="utf-8")

    display_events = [
        e for e in events
        if e.get("kind") != "heartbeat" and str(e.get("message", "")).strip()
    ]

    error_text = _sanitize_text(watcher.error_text() if watcher else "")
    (report_dir / "error.txt").write_text(error_text, encoding="utf-8")

    if run is not None:
        stdout_tail = _tail(Path(run.out_log))
        stderr_tail = _tail(Path(run.err_log))
        (report_dir / "stdout_tail.txt").write_text(stdout_tail, encoding="utf-8")
        (report_dir / "stderr_tail.txt").write_text(stderr_tail, encoding="utf-8")

    spec = (config.registry().get("projects", {}) or {}).get(project, {})
    snapshot = {
        "project": project,
        "reason": reason,
        "spec": spec,
        "settings": config.settings(),
        "time": ts,
    }
    if extra:
        snapshot["extra"] = extra
    snap_path = report_dir / "snapshot.json"
    snap_path.write_text(
        json.dumps(_mask(snapshot), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    config.restrict_file_permissions(snap_path)

    if repair_log:
        rep_path = report_dir / "repair_attempts.json"
        rep_path.write_text(
            json.dumps(_mask(repair_log), ensure_ascii=False, indent=2), encoding="utf-8"
        )
        config.restrict_file_permissions(rep_path)

    take_screenshot(report_dir / "screenshot.png")

    signature = error_signature(error_text or reason)
    summary_lines = [
        "# Game-AFK-OneDragon error report",
        "",
        "- project: {0}".format(project),
        "- reason: {0}".format(_sanitize_text(reason)),
        "- signature: {0}".format(signature),
        "- time: {0}".format(time.strftime("%Y-%m-%d %H:%M:%S")),
        "- run_id: {0}".format(getattr(run, "run_id", "")),
        "- exit_code: {0}".format(getattr(run, "exit_code", None)),
        "",
        "## last events",
        "",
        "```",
        "\n".join(_sanitize_text(e.get("message", "")[:500]) for e in display_events[-30:]),
        "```",
        "",
        "## error tail",
        "",
        "```",
        _sanitize_text(error_text[-4000:]),
        "```",
    ]
    md_path = report_dir / "report.md"
    md_path.write_text("\n".join(summary_lines), encoding="utf-8")
    config.restrict_file_permissions(md_path)

    index_entry = {
        "ts": time.time(),
        "project": project,
        "reason": reason,
        "signature": signature,
        "dir": str(report_dir),
        "run_id": getattr(run, "run_id", ""),
        "exit_code": getattr(run, "exit_code", None),
        "repair_attempts": len(repair_log or []),
    }
    try:
        with open(config.ERROR_INDEX, "a", encoding="utf-8") as f:
            f.write(json.dumps(index_entry, ensure_ascii=False) + "\n")
    except Exception as exc:
        log.warning("failed to write error index: %s", exc)
    return report_dir


# 按 snapshot.json 的 (mtime_ns, size) 缓存解析过的报告摘要元数据。
# 报告列表最多展示 200 条，未加缓存时每次刷新需要逐个打开并 json.loads 200 份文件；
# 命中缓存后仅需 stat，耗时从数十毫秒降到约 1ms，且外部手工修改文件后因 mtime 变化自动失效。
_SNAPSHOT_META_CACHE = {}
_SNAPSHOT_META_MAX = 512


def list_reports(limit=100):
    if not config.REPORTS_DIR.exists():
        return []
    items = []
    for path in sorted(config.REPORTS_DIR.iterdir(), reverse=True):
        if not path.is_dir():
            continue
        entry = {"dir": str(path), "name": path.name}
        index = path / "snapshot.json"
        try:
            st = index.stat()
        except OSError:
            st = None
        if st is not None:
            cache_key = str(index)
            stamp = (st.st_mtime_ns, st.st_size)
            cached = _SNAPSHOT_META_CACHE.get(cache_key)
            if cached is not None and cached[0] == stamp:
                entry["project"] = cached[1]
                entry["reason"] = cached[2]
            else:
                try:
                    snap = json.loads(index.read_text(encoding="utf-8"))
                    proj = snap.get("project") if isinstance(snap, dict) else None
                    rsn = snap.get("reason") if isinstance(snap, dict) else None
                    entry["project"] = proj
                    entry["reason"] = rsn
                    if len(_SNAPSHOT_META_CACHE) >= _SNAPSHOT_META_MAX:
                        _SNAPSHOT_META_CACHE.clear()
                    _SNAPSHOT_META_CACHE[cache_key] = (stamp, proj, rsn)
                except Exception as exc:
                    # 报告目录里的 snapshot.json 可能被手工改坏或写到一半断电；
                    # 坏一个不能让「报告列表」整个空掉，但要知道它坏了。
                    log.warning("read report snapshot failed: %s: %s: %s",
                                index, type(exc).__name__, exc)
        items.append(entry)
        if len(items) >= limit:
            break
    return items


def _safe_float(value, default=0.0):
    """durations.jsonl 是外部可写的文本文件，数值字段什么形状都可能出现。

    历史缺陷（2026-11-06）：`duration_stats` 直接 `float(i.get("runtime_sec") or 0)`，
    一行 `{"runtime_sec": "abc"}` 就让 `afk_core.cli stats` 与 GUI 统计页抛
    `ValueError: could not convert string to float: 'abc'` 整块打不开。
    """
    if value is None:
        return default
    if isinstance(value, bool):
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def duration_stats(limit=500):
    """Per-project run duration stats from logs/durations.jsonl.

    Borrowed from YukinoChan: recorded durations help tune hang_timeout values
    instead of guessing them.
    """
    entries = []
    try:
        if config.DURATIONS_FILE.exists():
            with open(config.DURATIONS_FILE, "r", encoding="utf-8") as f:
                for line in f.readlines()[-max(1, int(limit)):]:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        entry = json.loads(line)
                    except (json.JSONDecodeError, ValueError) as exc:
                        logging.getLogger("afk.report").debug("skip malformed duration line: %s", exc)
                        continue
                    # 条目可能是数组/字符串/数字，只有映射才有 project/runtime_sec
                    if isinstance(entry, dict):
                        entries.append(entry)
    except OSError:
        return {}
    by_project = {}
    for entry in entries:
        by_project.setdefault(str(entry.get("project")), []).append(entry)
    result = {}
    for project, items in by_project.items():
        durs = [_safe_float(i.get("runtime_sec")) for i in items]
        result[project] = {
            "runs": len(durs),
            "avg_sec": round(sum(durs) / len(durs), 1),
            "max_sec": round(max(durs), 1),
            "last_sec": durs[-1],
            "last_status": items[-1].get("status"),
            "last_ts": items[-1].get("ts"),
        }
    return result
