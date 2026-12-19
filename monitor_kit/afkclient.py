import atexit
import hashlib
import hmac
import http.client
import json
import os
import queue
import threading
import time


def _now():
    return time.time()


def _parse_int(raw, default=0):
    try:
        return int(raw or default)
    except (TypeError, ValueError):
        return default


def _parse_float(raw, default):
    try:
        val = float(raw)
        return val if val > 0 else default
    except (TypeError, ValueError):
        return default


class AfkClient:
    """异步、非阻塞的事件客户端。

    emit() 只做轻量序列化和入队（有界队列），由后台守护线程复用 HTTP 连接发送。
    连续发送失败达到阈值后进入短熔断窗口，期间直接落盘到 spool，避免拖慢子脚本。
    """

    _SENTINEL = object()

    def __init__(self, project=None, run_id=None, max_queue=2048):
        self.project = project or os.environ.get("AFK_PROJECT", "unknown")
        self.run_id = run_id or os.environ.get("AFK_RUN_ID", "")
        raw_host = (os.environ.get("AFK_EVENT_HOST") or "").strip().lower()
        self.host = raw_host if raw_host in ("127.0.0.1", "::1", "localhost") else "127.0.0.1"
        self.port = _parse_int(os.environ.get("AFK_EVENT_PORT", "0"), 0)
        self.project_token = os.environ.get("AFK_EVENT_PROJECT_TOKEN", "")
        self.token = os.environ.get("AFK_EVENT_TOKEN", "")
        self.spool = os.environ.get("AFK_EVENT_SPOOL", "")
        self._timeout = _parse_float(os.environ.get("AFK_EVENT_TIMEOUT", "1.5"), 1.5)
        self._fail_threshold = 3
        self._circuit_cooldown = 15.0

        self._lock = threading.Lock()
        self._conn_lock = threading.Lock()
        self._spool_lock = threading.Lock()
        self._seq = 0
        self._closed = False
        self._queue = queue.Queue(maxsize=max(16, int(max_queue)))
        self._worker = None
        self._conn = None
        self._consecutive_failures = 0
        self._circuit_open_until = 0.0

        if self.port or self.spool:
            self._start_worker()
            atexit.register(self.close)

    def _start_worker(self):
        with self._lock:
            if self._worker is not None and self._worker.is_alive():
                return
            t = threading.Thread(
                target=self._run_worker,
                daemon=True,
                name="afk-client-sender",
            )
            self._worker = t
            t.start()

    def emit(self, kind, message="", level="info", data=None):
        with self._lock:
            self._seq += 1
            seq = self._seq
            closed = self._closed
        event = {
            "ts": _now(),
            "seq": seq,
            "project": self.project,
            "run_id": self.run_id,
            "kind": kind,
            "level": level,
            "message": str(message)[:4000],
        }
        if data is not None:
            event["data"] = data
        try:
            payload = json.dumps(event, ensure_ascii=False)
        except (TypeError, ValueError):
            event["data"] = {"repr": repr(data)[:2000]}
            payload = json.dumps(event, ensure_ascii=False)

        if not self.port and not self.spool:
            return event

        if closed:
            if self.spool:
                self._spool_write(payload)
            return event

        try:
            self._queue.put_nowait(payload)
        except queue.Full:
            # 队列已满时不阻塞调用方，有 spool 则直接降级落盘
            if self.spool:
                self._spool_write(payload)
        return event

    def flush(self, timeout=2.0):
        """等待队列中的事件尽量发送完成，超时则把剩余事件落盘到 spool。"""
        deadline = time.monotonic() + max(0.0, float(timeout))
        while not self._queue.empty() and time.monotonic() < deadline:
            time.sleep(0.01)
        if not self._queue.empty() and self.spool:
            self._drain_to_spool()

    def close(self, timeout=2.0):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            worker = self._worker
        try:
            atexit.unregister(self.close)
        except Exception:
            pass
        if worker is not None and worker.is_alive():
            try:
                self._queue.put_nowait(self._SENTINEL)
            except queue.Full:
                pass
            worker.join(timeout=max(0.0, float(timeout)))
        if self.spool:
            self._drain_to_spool()
        self._close_conn()

    def _drain_to_spool(self):
        while True:
            try:
                item = self._queue.get_nowait()
            except queue.Empty:
                break
            if item is self._SENTINEL:
                continue
            self._spool_write(item)

    def _run_worker(self):
        try:
            while True:
                item = self._queue.get()
                if item is self._SENTINEL:
                    break
                self._deliver(item)
        finally:
            self._close_conn()

    def _deliver(self, payload):
        with self._conn_lock:
            if self.port:
                now = time.monotonic()
                if now >= self._circuit_open_until:
                    if self._post_locked(payload):
                        self._consecutive_failures = 0
                        self._circuit_open_until = 0.0
                        return
                    self._consecutive_failures += 1
                    if self._consecutive_failures >= self._fail_threshold:
                        self._circuit_open_until = now + self._circuit_cooldown
        if self.spool:
            self._spool_write(payload)

    def _close_conn_locked(self):
        conn = self._conn
        self._conn = None
        if conn is not None:
            try:
                conn.close()
            except OSError:
                pass

    def _close_conn(self):
        with self._conn_lock:
            self._close_conn_locked()

    def _post_locked(self, payload):
        body = payload.encode("utf-8")
        headers = {
            "Content-Type": "application/json; charset=utf-8",
            "Content-Length": str(len(body)),
        }
        if self.project_token:
            headers["X-AFK-Project-Token"] = self.project_token
        elif self.token:
            headers["X-AFK-Token"] = self.token
        for attempt in range(2):
            try:
                if self._conn is None:
                    self._conn = http.client.HTTPConnection(
                        self.host, self.port, timeout=self._timeout
                    )
                self._conn.request("POST", "/event", body=body, headers=headers)
                resp = self._conn.getresponse()
                resp.read()
                if 200 <= resp.status < 300:
                    return True
                return False
            except (http.client.HTTPException, OSError):
                self._close_conn_locked()
                if attempt == 0:
                    continue
                return False
        return False

    def _post(self, payload):
        with self._conn_lock:
            return self._post_locked(payload)

    def _spool_write(self, payload):
        if not self.spool:
            return
        tok = self.project_token or self.token
        if tok:
            tag = hmac.new(tok.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()[:16]
            line = json.dumps({"t": tag, "raw": payload}, ensure_ascii=False)
        else:
            line = payload
        with self._spool_lock:
            try:
                parent = os.path.dirname(self.spool)
                if parent:
                    os.makedirs(parent, exist_ok=True)
                with open(self.spool, "a", encoding="utf-8") as f:
                    f.write(line + "\n")
            except OSError:
                pass


_client = None
_client_lock = threading.Lock()


def get_client(project=None):
    global _client
    old = None
    with _client_lock:
        if _client is None or (project and _client.project != project):
            old = _client
            _client = AfkClient(project)
        current = _client
    if old is not None:
        old.close(timeout=0.5)
    return current
