import hashlib
import hmac
import json
import logging
import math
import os
import queue
import secrets
import threading
import time
import uuid
from collections import OrderedDict, deque
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import config

_MAX_BODY_BYTES = 1024 * 1024  # 1 MiB
_MAX_PROJECT_INDEX = 64
_MAX_PROJECT_FHS = 32
_MAX_IMPORTED_SPOOLS = 5
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})
_LOOPBACK_ADDRS = frozenset({"127.0.0.1", "::1", "::ffff:127.0.0.1"})


def _is_safe_project_name(project):
    return config.is_safe_project_name(project)


def _is_valid_event_project(project):
    """统一校验事件所属项目键：与 registry 准入规则一致，支持合法中文/含空格/括号项目名与 script: 键。"""
    if not isinstance(project, str):
        return False
    if config.is_safe_project_key(project):
        return True
    # 兼容自定义脚本任务键（如 script:send_notification）
    if project.startswith("script:") and config.is_safe_project_key(project[len("script:"):]):
        return True
    return False


def _safe_project_log_path(project):
    """校验 project 名称合法性并返回受限在 PROJECT_LOGS 内的防碰撞日志路径；非法返回 None。"""
    if not _is_valid_event_project(project):
        return None
    slug = config.safe_fs_slug(project)
    try:
        base_str = os.path.normpath(os.path.realpath(str(config.PROJECT_LOGS)))
        norm_path = os.path.normpath(os.path.join(base_str, "{0}.log".format(slug)))
        if not norm_path.startswith(base_str + os.sep):
            return None
        base = Path(base_str).resolve()
        candidate = Path(norm_path).resolve()
        if not candidate.is_relative_to(base) or candidate == base:
            return None
        return candidate
    except (OSError, ValueError):
        return None


class EventBus:
    def __init__(self, maxlen=30000):
        self._maxlen = maxlen
        self._events = deque(maxlen=maxlen)
        self._project_maxlen = min(maxlen, 10000)
        self._project_index = OrderedDict()
        self._lock = threading.Lock()
        self._io_lock = threading.Lock()
        self._subs = []
        self._counter = 0
        self._server = None
        self._host = "127.0.0.1"
        self._port = 0
        self._token = ""
        self._wrote_server_info = False
        self._jsonl_fh = None
        self._project_fhs = OrderedDict()
        self.status_provider = None
        self.command_handler = None
        config.PROJECT_LOGS.mkdir(parents=True, exist_ok=True)
        self._jsonl = config.EVENTS_FILE
        self._counter = self._restore_counter()

    def _restore_counter(self):
        try:
            if not self._jsonl.exists():
                return 0
            size = self._jsonl.stat().st_size
            with open(self._jsonl, "rb") as f:
                if size > 65536:
                    f.seek(-65536, os.SEEK_END)
                    raw = f.read()
                    # 丢弃从中间截断的首行残片
                    nl = raw.find(b"\n")
                    if nl >= 0:
                        raw = raw[nl + 1:]
                else:
                    raw = f.read()
            max_id = 0
            for line in raw.decode("utf-8", errors="replace").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    item = json.loads(line)
                except (json.JSONDecodeError, ValueError):
                    continue
                if isinstance(item, dict):
                    ev_id = item.get("id")
                    if isinstance(ev_id, int) and not isinstance(ev_id, bool) and ev_id > max_id:
                        max_id = ev_id
            return max_id
        except OSError as exc:
            logging.getLogger("afk.events").debug("restore event counter failed: %s", exc)
            return 0

    def emit(self, event):
        with self._lock:
            self._counter += 1
            event = dict(event)
            # 强制由总线分配单调 id，禁止外部/子进程注入伪造 id 污染 RunWatcher._max_event_id
            event["id"] = self._counter
            raw_ts = event.get("ts")
            if (
                not isinstance(raw_ts, (int, float))
                or isinstance(raw_ts, bool)
                or not math.isfinite(raw_ts)
            ):
                event["ts"] = time.time()
            self._events.append(event)
            project = event.get("project")
            if project and _is_valid_event_project(project):
                bucket = self._project_index.get(project)
                if bucket is None:
                    while len(self._project_index) >= _MAX_PROJECT_INDEX:
                        self._project_index.popitem(last=False)
                    bucket = deque(maxlen=self._project_maxlen)
                    self._project_index[project] = bucket
                else:
                    self._project_index.move_to_end(project)
                bucket.append(event)
            # 在锁内有序投递到非阻塞内存队列，避免多线程并发导致订阅者乱序丢事件
            for q in self._subs:
                try:
                    q.put_nowait(event)
                except queue.Full:
                    logging.getLogger("afk.events").debug(
                        "subscriber queue full, dropped event id=%s", event.get("id")
                    )
        # 释放主锁后再做磁盘 I/O，避免高频落盘阻塞 history() / HTTP 查询
        with self._io_lock:
            self._persist_event(event)
        return event

    def _persist_event(self, event):
        try:
            if self._jsonl_fh is None:
                self._jsonl_fh = open(self._jsonl, "a", encoding="utf-8", buffering=1)
            self._jsonl_fh.write(json.dumps(event, ensure_ascii=False) + "\n")
        except OSError as exc:
            logging.getLogger("afk.events").debug("write events jsonl failed: %s", exc)
            self._close_jsonl()
        project = event.get("project")
        if not project or event.get("kind") == "heartbeat":
            return
        log_path = _safe_project_log_path(project)
        if log_path is None:
            logging.getLogger("afk.events").warning(
                "rejected unsafe project log name: %r", project
            )
            return
        try:
            fh = self._project_fhs.get(project)
            if fh is None:
                while len(self._project_fhs) >= _MAX_PROJECT_FHS:
                    old_proj, old_fh = self._project_fhs.popitem(last=False)
                    try:
                        old_fh.close()
                    except OSError as exc:
                        logging.getLogger("afk.events").debug(
                            "evict project log %s failed: %s", old_proj, exc
                        )
                base_str = os.path.normpath(os.path.realpath(str(config.PROJECT_LOGS)))
                full_path = os.path.normpath(os.path.realpath(str(log_path)))
                if not full_path.startswith(base_str + os.sep):
                    return
                fh = open(full_path, "a", encoding="utf-8", buffering=1)
                self._project_fhs[project] = fh
            else:
                self._project_fhs.move_to_end(project)
            ts = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(event.get("ts", time.time())))
            fh.write(
                "[{0}] [{1}] [{2}] {3}\n".format(
                    ts,
                    str(event.get("level", "info")).upper(),
                    event.get("kind", "log"),
                    event.get("message", ""),
                )
            )
        except OSError as exc:
            logging.getLogger("afk.events").debug("write project log %s failed: %s", project, exc)
            self._close_project_log(project)

    def _close_jsonl(self):
        try:
            if self._jsonl_fh is not None:
                self._jsonl_fh.close()
        except OSError as exc:
            logging.getLogger("afk.events").debug("close events jsonl failed: %s", exc)
        self._jsonl_fh = None

    def _close_project_log(self, project):
        fh = self._project_fhs.pop(project, None)
        try:
            if fh is not None:
                fh.close()
        except OSError as exc:
            logging.getLogger("afk.events").debug("close project log %s failed: %s", project, exc)

    @contextmanager
    def io_lock(self):
        """供 housekeeping 等外部维护任务在截断日志文件时与 EventBus 落盘互斥。"""
        with self._io_lock:
            yield

    def close_handles_locked(self):
        """在已持有 _io_lock 的前提下关闭所有已打开的日志文件句柄。"""
        self._close_jsonl()
        for project in list(self._project_fhs):
            self._close_project_log(project)

    def close_handles(self):
        with self._io_lock:
            self.close_handles_locked()

    def subscribe(self):
        q = queue.Queue(maxsize=5000)
        with self._lock:
            self._subs.append(q)
        return q

    def unsubscribe(self, q):
        with self._lock:
            if q in self._subs:
                self._subs.remove(q)

    def history(self, since=0, project=None):
        with self._lock:
            source = self._project_index.get(project) if project else self._events
            if not source:
                return []
            if since:
                # id 单调递增：从尾部逆向截断，只扫描新增区间而非全量 30,000 条
                tail = []
                for e in reversed(source):
                    if e.get("id", 0) <= since:
                        break
                    tail.append(e)
                tail.reverse()
                return tail
            return list(source)

    def project_events(self, project, run_id=None):
        with self._lock:
            bucket = self._project_index.get(project)
            if not bucket:
                return []
            items = list(bucket)
        if run_id:
            return [e for e in items if e.get("run_id") == run_id]
        return items

    def _rotate_imported_spools(self, spool_path):
        """保留同类 spool 最近 _MAX_IMPORTED_SPOOLS 个 .imported 归档，防止无限堆积。"""
        try:
            sp = Path(spool_path)
            parent = sp.parent
            if not parent.is_dir():
                return
            prefix = sp.name + "."
            matches = sorted(
                (p for p in parent.iterdir() if p.is_file() and (p.name == sp.name + ".imported" or (p.name.startswith(prefix) and p.name.endswith(".imported")))),
                key=lambda p: p.stat().st_mtime_ns,
                reverse=True,
            )
            for old in matches[_MAX_IMPORTED_SPOOLS:]:
                try:
                    old.unlink(missing_ok=True)
                except OSError:
                    pass
        except OSError:
            pass

    def drain_spool(self, path, expected_project=None, verify_hmac=False):
        expected = str(expected_project or "").strip()
        if not expected:
            logging.getLogger("afk.events").warning(
                "refused to drain spool %s without expected_project ownership constraint", path
            )
            return 0
        proj_token = self.issue_project_token(expected) if self._token else ""
        if verify_hmac and not proj_token:
            logging.getLogger("afk.events").warning(
                "refused to drain spool %s with verify_hmac=True when bus token is unavailable",
                path,
            )
            return 0
        sp = Path(path)
        imported = sp.with_name(
            "{0}.{1}_{2}.imported".format(sp.name, time.time_ns(), uuid.uuid4().hex[:6])
        )
        # 先原子改名再读取，避免先读后改名窗口丢弃并发追加行
        try:
            os.replace(sp, imported)
        except FileNotFoundError:
            return 0
        except OSError as exc:
            logging.getLogger("afk.events").debug("drain spool %s failed: %s", sp, exc)
            return 0
        config.restrict_file_permissions(imported)
        self._rotate_imported_spools(sp)
        max_spool_bytes = 32 * 1024 * 1024
        count = 0
        read_bytes = 0
        try:
            f = open(imported, "r", encoding="utf-8", errors="replace")
        except OSError as exc:
            logging.getLogger("afk.events").debug("open imported spool %s failed: %s", imported, exc)
            return 0
        with f:
            for line in f:
                read_bytes += len(line.encode("utf-8", errors="ignore"))
                if read_bytes > max_spool_bytes:
                    logging.getLogger("afk.events").warning(
                        "stopped draining oversized spool %s (>32 MiB)", imported
                    )
                    break
                line = line.strip()
                if not line:
                    continue
                try:
                    parsed = json.loads(line)
                    if not isinstance(parsed, dict):
                        continue
                    if "t" in parsed and "raw" in parsed and isinstance(parsed.get("raw"), str):
                        tag = str(parsed.get("t") or "")
                        raw_payload = parsed["raw"]
                        if verify_hmac:
                            expect_tag = hmac.new(
                                proj_token.encode("utf-8"),
                                raw_payload.encode("utf-8"),
                                hashlib.sha256,
                            ).hexdigest()[:16]
                            if not hmac.compare_digest(tag, expect_tag):
                                logging.getLogger("afk.events").warning(
                                    "dropped tampered spool event (HMAC mismatch) in %s spool", expected
                                )
                                continue
                        ev = json.loads(raw_payload)
                    else:
                        if verify_hmac:
                            logging.getLogger("afk.events").warning(
                                "dropped unsigned spool event in %s spool", expected
                            )
                            continue
                        ev = parsed
                    if not isinstance(ev, dict):
                        continue
                    if str(ev.get("project") or "").strip() != expected:
                        logging.getLogger("afk.events").warning(
                            "dropped forged spool event for %r inside %s spool",
                            ev.get("project"),
                            expected,
                        )
                        continue
                    self.emit(ev)
                    count += 1
                except (json.JSONDecodeError, TypeError, ValueError) as exc:
                    logging.getLogger("afk.events").debug("skip malformed spool line: %s", exc)
                    continue
        return count

    @property
    def port(self):
        return self._port

    @property
    def host(self):
        return self._host

    @property
    def token(self):
        return self._token

    def _is_authorized(self, provided):
        expected = self._token or ""
        if not expected or not isinstance(provided, str):
            return False
        return hmac.compare_digest(provided, expected)

    def issue_project_token(self, project):
        """派生仅限单个项目写自己事件桶的作用域令牌（绝不暴露主控 token）。"""
        proj = str(project or "").strip()
        if not proj or not self._token:
            return ""
        return hmac.new(
            self._token.encode("utf-8"),
            ("project:" + proj).encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()[:32]

    def _is_project_authorized(self, project, provided):
        if not isinstance(provided, str) or not provided:
            return False
        expected = self.issue_project_token(project)
        if not expected:
            return False
        return hmac.compare_digest(provided, expected)

    def start_server(self, host=None):
        if host is None:
            try:
                host = ((config.settings().get("event") or {}).get("host") or "").strip() or "127.0.0.1"
            except Exception as exc:
                logging.getLogger("afk.events").debug("read event.host failed: %s", exc)
                host = "127.0.0.1"
        else:
            host = str(host or "").strip() or "127.0.0.1"
        if host.lower() not in _LOOPBACK_HOSTS:
            logging.getLogger("afk.events").warning(
                "event.host=%r 非回环地址，已强制回落到 127.0.0.1", host
            )
            host = "127.0.0.1"
        bus = self

        class Handler(BaseHTTPRequestHandler):
            timeout = 10

            def log_message(self, *args):
                pass

            def _send(self, code, payload):
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _is_loopback_client(self):
                try:
                    addr = str(self.client_address[0] or "")
                except Exception:
                    return False
                return addr in _LOOPBACK_ADDRS

            def _require_loopback(self):
                if not self._is_loopback_client():
                    self._send(403, {"error": "loopback required"})
                    return False
                return True

            def _require_auth(self):
                if not self._require_loopback():
                    return False
                if not bus._is_authorized(self.headers.get("X-AFK-Token", "")):
                    self._send(403, {"error": "forbidden"})
                    return False
                return True

            def do_GET(self):
                parsed = urlparse(self.path)
                path = parsed.path
                if path == "/health":
                    self._send(200, {"ok": True})
                elif path == "/status":
                    if not self._require_auth():
                        return
                    provider = bus.status_provider
                    if provider is None:
                        self._send(503, {"error": "status unavailable"})
                    else:
                        try:
                            self._send(200, provider())
                        except Exception as exc:
                            self._send(500, {"error": str(exc)})
                elif path == "/events":
                    if not self._require_loopback():
                        return
                    qs = parse_qs(parsed.query)
                    try:
                        since = int((qs.get("since") or ["0"])[0])
                    except (ValueError, IndexError):
                        since = 0
                    req_project = str((qs.get("project") or [""])[0] or "").strip() or None
                    master_ok = bus._is_authorized(self.headers.get("X-AFK-Token", ""))
                    if not master_ok:
                        proj_tok = self.headers.get("X-AFK-Project-Token") or self.headers.get("X-AFK-Token", "")
                        if not req_project or not bus._is_project_authorized(req_project, proj_tok):
                            self._send(403, {"error": "forbidden"})
                            return
                    self._send(200, {"events": bus.history(since, project=req_project)})
                else:
                    self._send(404, {"error": "not found"})

            def do_POST(self):
                if not self._require_loopback():
                    return
                parsed = urlparse(self.path)
                path = parsed.path
                raw_len = self.headers.get("Content-Length", "0")
                try:
                    length = int(raw_len)
                except (TypeError, ValueError):
                    self._send(400, {"error": "invalid content-length"})
                    return
                if length < 0:
                    self._send(400, {"error": "invalid content-length"})
                    return
                if length > _MAX_BODY_BYTES:
                    self._send(413, {"error": "payload too large"})
                    return

                master_ok = bus._is_authorized(self.headers.get("X-AFK-Token", ""))
                if path == "/command":
                    if not master_ok:
                        self._send(403, {"error": "forbidden"})
                        return
                elif path == "/event":
                    if not master_ok and not (
                        self.headers.get("X-AFK-Project-Token") or self.headers.get("X-AFK-Token")
                    ):
                        self._send(403, {"error": "forbidden"})
                        return
                else:
                    self._send(404, {"error": "not found"})
                    return

                raw = self.rfile.read(length) if length else b"{}"
                try:
                    event = json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
                    self._send(400, {"error": "bad json"})
                    return
                if not isinstance(event, dict):
                    self._send(400, {"error": "json object required"})
                    return
                if path == "/command":
                    handler = bus.command_handler
                    if handler is None:
                        self._send(503, {"error": "commands unavailable"})
                        return
                    try:
                        result = handler(event)
                    except Exception as exc:
                        self._send(500, {"error": str(exc)})
                        return
                    self._send(200, result if isinstance(result, dict) else {"ok": bool(result)})
                elif path == "/event":
                    if not master_ok:
                        proj = str(event.get("project") or "").strip()
                        proj_tok = self.headers.get("X-AFK-Project-Token") or self.headers.get("X-AFK-Token", "")
                        if not proj or not bus._is_project_authorized(proj, proj_tok):
                            self._send(403, {"error": "forbidden for project"})
                            return
                    bus.emit(event)
                    self._send(200, {"ok": True})

        server = ThreadingHTTPServer((host, 0), Handler)
        server.daemon_threads = True
        self._host = host
        self._port = server.server_address[1]
        self._server = server
        self._token = secrets.token_hex(16)
        self._server_thread = threading.Thread(
            target=server.serve_forever, daemon=True, name="afk-event-server"
        )
        self._server_thread.start()
        self._write_server_info(host)
        return self._port

    def _server_info_path(self):
        return config.LOGS_DIR / "event_server.json"

    def _write_server_info(self, host):
        try:
            info = {"port": self._port, "pid": os.getpid(), "token": self._token, "host": host, "ts": time.time()}
            target = self._server_info_path()
            config.write_text_atomic(target, json.dumps(info))
            config.restrict_file_permissions(target)
            self._wrote_server_info = True
        except Exception as exc:
            logging.getLogger("afk.events").warning("failed to write event server info: %s", exc)

    def stop_server(self):
        server = self._server
        thread = getattr(self, "_server_thread", None)
        wrote_info = getattr(self, "_wrote_server_info", False)
        my_token = self._token
        self._server = None
        self._server_thread = None
        self._wrote_server_info = False
        if server is not None:
            try:
                server.shutdown()
            except Exception as exc:
                logging.getLogger("afk.events").warning("event server shutdown failed: %s", exc)
            finally:
                try:
                    server.server_close()
                except Exception as exc:
                    logging.getLogger("afk.events").debug("event server close failed: %s", exc)
        if thread is not None and thread.is_alive():
            try:
                thread.join(timeout=2.0)
            except Exception:
                pass
        self.close_handles()
        # S06: 仅当本实例真正启动并登记了服务、且磁盘登记仍归属本实例时才删除 event_server.json
        if wrote_info:
            try:
                target = self._server_info_path()
                if target.is_file():
                    raw = json.loads(target.read_text(encoding="utf-8"))
                    if (
                        isinstance(raw, dict)
                        and raw.get("pid") == os.getpid()
                        and (not my_token or raw.get("token") == my_token)
                    ):
                        target.unlink(missing_ok=True)
            except OSError as exc:
                logging.getLogger("afk.events").debug("remove event server info failed: %s", exc)
            except Exception:
                pass
