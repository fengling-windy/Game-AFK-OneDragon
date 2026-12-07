"""进程树清理、孤儿回收与窗口标题探测（拆分自 afk_core/supervisor.py）。"""

import logging
import os

import psutil

log = logging.getLogger("afk.supervisor")


class ProcessCleaner:
    """负责单任务残留进程回收、进程树强杀及 Windows 顶层窗口标题探测。"""

    @staticmethod
    def active_other_pids(runs, exclude_run):
        """收集当前其他在跑任务的进程树 PID，避免按进程名清理时跨项目误杀。"""
        protected = set()
        for other in list((runs or {}).values()):
            if other is exclude_run or not other.alive or other.process is None:
                continue
            try:
                root = psutil.Process(other.process.pid)
                protected.add(root.pid)
                for child in root.children(recursive=True):
                    protected.add(child.pid)
            except (psutil.Error, OSError):
                continue
        return protected

    @classmethod
    def cleanup_run_processes(cls, run, runs, emit_fn=None):
        """回收已结束任务的残留子进程与配置的 cleanup_processes。"""
        killed = []
        if run.process is not None:
            try:
                dead_pid = run.process.pid
                for proc in psutil.process_iter(["pid", "ppid", "create_time"]):
                    try:
                        if proc.info.get("ppid") == dead_pid:
                            run.children.add((proc.info["pid"], proc.info.get("create_time")))
                    except (psutil.Error, KeyError) as exc:
                        log.debug("scan child pid failed: %s", exc)
                        continue
            except Exception as exc:
                log.debug("enumerate pids of %s failed: %s: %s", run.key, type(exc).__name__, exc)

        for entry in list(run.children):
            if isinstance(entry, tuple) and len(entry) == 2:
                pid, expected_ct = entry
            else:
                pid, expected_ct = int(entry), None
            try:
                proc = psutil.Process(pid)
                if not proc.is_running() or proc.status() == psutil.STATUS_ZOMBIE:
                    continue
                if expected_ct is not None and abs(proc.create_time() - expected_ct) > 1.0:
                    log.debug(
                        "skip reused pid %s (expected ct=%s, actual=%s)",
                        pid,
                        expected_ct,
                        proc.create_time(),
                    )
                    continue
                for child in proc.children(recursive=True):
                    try:
                        child.kill()
                    except Exception as exc:
                        log.debug("kill leftover child %s failed: %s", child.pid, exc)
                proc.kill()
                killed.append(pid)
            except (psutil.NoSuchProcess, psutil.AccessDenied, OSError) as exc:
                log.debug("kill tracked pid %s failed: %s", pid, exc)
                continue

        run.children.clear()

        cleanup_names = run.spec.get("cleanup_processes", []) or []
        if cleanup_names:
            protected_pids = cls.active_other_pids(runs, run)
            for name in cleanup_names:
                target = str(name).lower()
                for proc in psutil.process_iter(["name", "pid"]):
                    try:
                        pid = proc.info.get("pid")
                        if pid in protected_pids:
                            continue
                        pname = (proc.info.get("name") or "").lower()
                        if pname == target:
                            proc.kill()
                            killed.append(pid)
                    except (psutil.NoSuchProcess, psutil.AccessDenied, OSError) as exc:
                        log.debug("kill process %s failed: %s", target, exc)
                        continue

        if killed and emit_fn is not None:
            emit_fn(run.key, "cleanup", "cleaned leftover processes: {0}".format(sorted(set(killed))))
        return killed

    @staticmethod
    def kill_tree(process):
        """递归强杀指定 Popen 进程及其全部子进程。"""
        if process is None:
            return
        try:
            parent = psutil.Process(process.pid)
            if not parent.is_running():
                return
            children = parent.children(recursive=True)
            for child in children:
                try:
                    child.kill()
                except Exception as exc:
                    log.debug("kill child %s failed: %s", child.pid, exc)
            try:
                parent.kill()
            except Exception as exc:
                log.debug("kill parent %s failed: %s", process.pid, exc)
        except Exception:
            try:
                process.kill()
            except Exception as exc:
                log.debug("kill tree %s failed: %s", getattr(process, "pid", "?"), exc)

    @staticmethod
    def window_titles_contain(keywords):
        """Match visible top-level window titles against keywords (case-insensitive)."""
        if not keywords or os.name != "nt":
            return False
        try:
            import ctypes
            from ctypes import wintypes
        except Exception:
            return False
        needles = [str(k).lower() for k in keywords if str(k).strip()]
        if not needles:
            return False
        user32 = ctypes.windll.user32
        enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        hits = []

        def _callback(hwnd, lparam):
            try:
                if user32.IsWindowVisible(hwnd):
                    length = user32.GetWindowTextLengthW(hwnd)
                    if length > 0:
                        buf = ctypes.create_unicode_buffer(length + 1)
                        user32.GetWindowTextW(hwnd, buf, length + 1)
                        title = (buf.value or "").lower()
                        if any(needle in title for needle in needles):
                            hits.append(title)
            except Exception as exc:
                log.debug("window title probe failed: %s: %s", type(exc).__name__, exc)
            return True

        try:
            user32.EnumWindows(enum_proc(_callback), 0)
        except Exception:
            return False
        return bool(hits)
