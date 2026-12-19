"""进程树清理、孤儿回收与窗口标题探测（拆分自 afk_core/supervisor.py）。"""

import logging
import os
from pathlib import Path

import psutil

from . import config

log = logging.getLogger("afk.supervisor")

# 通用系统/解释器/工具进程名：按名清理时必须位于当前项目目录内，防止误杀用户自己运行的同类程序
_GENERIC_PROCESS_NAMES = frozenset({
    "python.exe",
    "pythonw.exe",
    "node.exe",
    "cmd.exe",
    "powershell.exe",
    "pwsh.exe",
    "conhost.exe",
    "adb.exe",
    "aria2c.exe",
    "java.exe",
    "javaw.exe",
    "go.exe",
    "git.exe",
    "bash.exe",
    "sh.exe",
})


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
            protected_pids.add(os.getpid())
            try:
                current_user = (psutil.Process().username() or "").lower()
            except Exception:
                current_user = ""
            proj_dir = None
            try:
                raw_proj = getattr(run, "project", None) or (config.project_dir(run.spec) if run.spec else None)
                if raw_proj:
                    proj_dir = Path(raw_proj).resolve()
            except OSError:
                proj_dir = None
            run_started = None
            for attr in ("started_at", "pid_create_time", "created_at", "wall_started", "started"):
                val = getattr(run, attr, None)
                if isinstance(val, (int, float)) and val > 0:
                    run_started = float(val)
                    break

            target_set = {str(name).lower() for name in cleanup_names if str(name).strip()}
            if target_set:
                for proc in psutil.process_iter(["name", "pid", "exe", "username", "create_time"]):
                    try:
                        pid = proc.info.get("pid")
                        if pid in protected_pids:
                            continue
                        pname = (proc.info.get("name") or "").lower()
                        if pname not in target_set:
                            continue
                        is_generic = pname in _GENERIC_PROCESS_NAMES
                        if current_user:
                            p_user = (proc.info.get("username") or "").lower()
                            if p_user and p_user != current_user:
                                continue
                        in_project = False
                        exe_raw = proc.info.get("exe") or ""
                        if exe_raw and proj_dir is not None:
                            try:
                                in_project = Path(exe_raw).resolve().is_relative_to(proj_dir)
                            except (OSError, ValueError):
                                in_project = False
                        if is_generic and not in_project:
                            log.debug("skip generic cleanup process %s (pid=%s) outside project dir", pname, pid)
                            continue
                        if not in_project:
                            if run_started is None:
                                log.debug("skip external cleanup process %s (pid=%s): no run start baseline", pname, pid)
                                continue
                            p_ct = proc.info.get("create_time")
                            if not isinstance(p_ct, (int, float)) or p_ct < run_started - 5.0:
                                log.debug("skip pre-existing process %s (pid=%s) started before run", pname, pid)
                                continue
                        proc.kill()
                        killed.append(pid)
                    except (psutil.NoSuchProcess, psutil.AccessDenied, OSError) as exc:
                        log.debug("kill process failed: %s", exc)
                        continue

        if killed and emit_fn is not None:
            emit_fn(run.key, "cleanup", "cleaned leftover processes: {0}".format(sorted(set(killed))))
        return killed

    @classmethod
    def kill_tracked_children(cls, entries):
        """按 (pid, expected_ct) 校验创建时间后强杀残留子进程（防止 PID 复用误杀），Windows 兜底 taskkill。"""
        self_pid = os.getpid()
        killed = []
        for entry in list(entries or ()):
            if isinstance(entry, tuple) and len(entry) == 2:
                raw_pid, expected_ct = entry
            else:
                raw_pid, expected_ct = entry, None
            try:
                pid = int(raw_pid)
            except (TypeError, ValueError):
                continue
            if pid <= 0 or pid == self_pid:
                continue
            still_running = False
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
                        if child.pid != self_pid:
                            child.kill()
                    except Exception as exc:
                        log.debug("kill child %s failed: %s", child.pid, exc)
                proc.kill()
                killed.append(pid)
                try:
                    proc.wait(timeout=1.0)
                except Exception:
                    still_running = proc.is_running()
            except psutil.NoSuchProcess:
                continue
            except Exception as exc:
                log.debug("kill tracked pid %s failed: %s", pid, exc)
                still_running = True
            if still_running and os.name == "nt":
                cls._taskkill_pid(pid)
        return killed

    @classmethod
    def kill_pids(cls, pids):
        """兼容纯 PID 或 (pid, create_time) 元组集合的强杀入口。"""
        return cls.kill_tracked_children(pids)

    @staticmethod
    def _taskkill_pid(pid):
        """Windows 兜底：psutil 强杀失败或权限受限时调用 taskkill /T /F。"""
        if os.name != "nt":
            return
        try:
            import subprocess

            kwargs = {
                "stdout": subprocess.DEVNULL,
                "stderr": subprocess.DEVNULL,
                "timeout": 10,
            }
            if hasattr(subprocess, "CREATE_NO_WINDOW"):
                kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
            subprocess.run(["taskkill", "/PID", str(int(pid)), "/T", "/F"], **kwargs)
        except Exception as exc:
            log.debug("taskkill %s failed: %s", pid, exc)

    @staticmethod
    def kill_tree(process):
        """递归强杀指定 Popen 进程及其全部子进程；Windows 下 psutil 未彻底结束时用 taskkill 兜底。"""
        if process is None:
            return
        pid = getattr(process, "pid", None)
        need_fallback = False
        try:
            parent = psutil.Process(pid)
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
                log.debug("kill parent %s failed: %s", pid, exc)
                need_fallback = True
            try:
                parent.wait(timeout=2.0)
            except Exception:
                if parent.is_running():
                    need_fallback = True
        except psutil.NoSuchProcess:
            return
        except Exception:
            try:
                process.kill()
            except Exception as exc:
                log.debug("kill tree %s failed: %s", pid or "?", exc)
                need_fallback = True
        if need_fallback and pid and os.name == "nt":
            ProcessCleaner._taskkill_pid(pid)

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
        user32.EnumWindows.argtypes = [enum_proc, wintypes.LPARAM]
        user32.EnumWindows.restype = wintypes.BOOL
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.IsWindowVisible.restype = wintypes.BOOL
        user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        user32.GetWindowTextLengthW.restype = ctypes.c_int
        user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowTextW.restype = ctypes.c_int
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
