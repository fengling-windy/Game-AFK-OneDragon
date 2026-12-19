from collections import OrderedDict
import logging
import threading
import time

from .numval import as_float

log = logging.getLogger("afk.notify")
_MAX_DEDUPE_KEYS = 512


class Notifier:
    def __init__(self, bus, settings=None):
        self.bus = bus
        self.settings = settings or {}
        self._lock = threading.Lock()
        self._last = OrderedDict()

    def _cfg(self):
        return (self.settings.get("notifications") or {})

    def send_async(self, title, content, level="info", key=None):
        """在后台守护线程异步发送通知，不阻塞任务监控或链编排线程。"""
        t = threading.Thread(
            target=self.send,
            args=(title, content, level, key),
            daemon=True,
            name="afk-notify",
        )
        t.start()
        return t

    def send(self, title, content, level="info", key=None):
        cfg = self._cfg()
        if not cfg.get("enabled"):
            return False
        if key:
            with self._lock:
                now = time.time()
                last = self._last.get(key, 0)
                if now - last < as_float(
                    cfg.get("dedupe_sec", 30),
                    30.0,
                    low=0,
                    what="notifications.dedupe_sec",
                ):
                    return False
                self._last[key] = now
                self._last.move_to_end(key)
                while len(self._last) > _MAX_DEDUPE_KEYS:
                    self._last.popitem(last=False)
        sent = False
        provider = cfg.get("provider")
        params = dict(cfg.get("params") or {})
        if provider:
            try:
                from onepush import notify as onepush_notify

                resp = onepush_notify(provider, title=title, content=content, **params)
                sent = resp is not None
            except Exception as exc:
                from . import report as _report

                self.bus.emit(
                    {
                        "project": "core",
                        "kind": "notify",
                        "level": "warn",
                        "message": "onepush failed: {0}".format(_report.sanitize_text(str(exc))),
                    }
                )
        if cfg.get("toast", True):
            try:
                from winotify import Notification

                toast = Notification(app_id="Game-AFK-OneDragon", title=title, msg=content[:500], duration="short")
                toast.show()
                sent = True
            except Exception as exc:
                log.warning("winotify toast failed: %s", exc)
        self.bus.emit(
            {
                "project": "core",
                "kind": "notify",
                "level": "info",
                "message": "{0}: {1}".format(title, content[:200]),
                "data": {"sent": sent, "provider": provider},
            }
        )
        return sent
