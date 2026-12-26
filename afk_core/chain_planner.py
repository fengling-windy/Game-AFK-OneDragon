import codecs
import threading
import time
import uuid
from pathlib import Path

from . import config, scripts
from .ansi import strip_ansi

MAX_TAIL_CHUNK = 1 * 1024 * 1024


class FileTailer:
    def __init__(self, path, start_at_end=True):
        self.path = Path(path)
        self.pos = 0
        self.partial = ""
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="ignore")
        if start_at_end:
            try:
                self.pos = self.path.stat().st_size
            except OSError:
                self.pos = 0

    def read_new(self):
        try:
            size = self.path.stat().st_size
        except OSError:
            return []
        if size < self.pos:
            self.pos = 0
            self.partial = ""
            self._decoder.reset()
        if size == self.pos:
            return []
        try:
            with open(self.path, "rb") as f:
                f.seek(self.pos)
                raw = f.read(MAX_TAIL_CHUNK)
                self.pos = f.tell()
        except OSError:
            return []
        if not raw:
            return []
        data = self._decoder.decode(raw)
        if not data:
            return []
        text = self.partial + data
        lines = text.splitlines()
        self.partial = ""
        if not data.endswith(("\n", "\r")):
            self.partial = lines.pop() if lines else ""
        return [clean for clean in (strip_ansi(line) for line in lines) if clean.strip()]


class ProjectRun:
    def __init__(self, key, spec, attempt=1):
        self.key = key
        self.spec = spec
        self.attempt = attempt
        self.run_id = time.strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:6]
        self.process = None
        self.pid_create_time = None
        self.status = "pending"
        self.exit_code = None
        self.created_at = time.time()
        self.started_at = None
        self.finished_at = None
        self.hanging = False
        self.stopped = False
        self.last_message = ""
        self.report_dir = ""
        self.children = set()
        self.managed_emulator = False
        self.managed_main = False
        self.finished_by_pattern = False
        self.window_seen = False
        self.from_chain = False
        self.task_entry = None
        self.next_run = None
        self.finished_event = threading.Event()
        safe_slug = config.safe_fs_slug(key)
        self.out_log = config.PROJECT_LOGS / "{0}_{1}.out.log".format(safe_slug, self.run_id)
        self.err_log = config.PROJECT_LOGS / "{0}_{1}.err.log".format(safe_slug, self.run_id)

    @property
    def alive(self):
        return self.process is not None and self.process.poll() is None

    @property
    def terminal(self):
        return self.status in ("success", "success_unverified", "failed", "stopped", "hang")

    def to_dict(self):
        return {
            "key": self.key,
            "run_id": self.run_id,
            "attempt": self.attempt,
            "status": self.status,
            "alive": self.alive,
            "exit_code": self.exit_code,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "hanging": self.hanging,
            "stopped": self.stopped,
            "last_message": self.last_message,
            "report_dir": self.report_dir,
            "managed_emulator": self.managed_emulator,
            "managed_main": self.managed_main,
            "window_seen": self.window_seen,
            "pid": self.process.pid if self.process else None,
            "pid_create_time": self.pid_create_time,
            "out_log": str(self.out_log),
            "err_log": str(self.err_log),
        }


def is_run_live(run):
    """判断运行记录是否仍处于活跃执行态（排除已结束的 hang 等终态）。"""
    if run is None:
        return False
    if isinstance(run, dict):
        if run.get("alive") is True:
            return True
        if run.get("finished_at"):
            return False
        return run.get("status") in ("running", "hang")
    if getattr(run, "alive", False):
        return True
    if getattr(run, "finished_at", None):
        return False
    return getattr(run, "status", None) in ("running", "hang")


def is_run_busy(run):
    """判断运行记录是否尚未收尾（含启动中的 pending，排除已结束的 hang 等终态）。"""
    if run is None:
        return False
    if isinstance(run, dict):
        if run.get("alive") is True:
            return True
        if run.get("finished_at"):
            return False
        return run.get("status") in ("pending", "running", "hang")
    if getattr(run, "alive", False):
        return True
    fe = getattr(run, "finished_event", None)
    if fe is not None and fe.is_set():
        return False
    if getattr(run, "finished_at", None):
        return False
    return getattr(run, "status", None) in ("pending", "running", "hang")


def apply_chain_order(members, order):
    """按 chain.order 给组内成员排序；未列出的项目保持原相对顺序垫底。"""
    rank = {str(k): i for i, k in enumerate(order or [])}
    return sorted(members, key=lambda m: rank.get(m, len(rank)))


def merge_parallel_blocks(steps, blocks, warn=None):
    """把 ``chain.parallel_blocks`` 里的相邻步骤合并成「同时运行」的一步。"""
    if not blocks:
        return steps
    result = list(steps)
    for block in blocks:
        keys = [str(k) for k in (block or []) if isinstance(k, (str, int))]
        if len(keys) < 2:
            continue
        positions = []
        broken = False
        for key in keys:
            hits = [i for i, step in enumerate(result) if key in step.get("members", [])]
            if len(hits) != 1:
                broken = True
                break
            positions.append(hits[0])
        unique = sorted(set(positions))
        if broken:
            if warn is not None:
                warn("并行块 {0} 已忽略：有项目不在这次运行里，或不在同一步内".format(keys))
            continue
        if unique != list(range(unique[0], unique[0] + len(unique))):
            if warn is not None:
                warn("并行块 {0} 已忽略：项目之间隔着别的项目，只能把相邻的任务设为并行".format(keys))
            continue
        stolen = []
        for i in unique:
            step_members = result[i].get("members", [])
            if len(step_members) > 1:
                stolen.extend(m for m in step_members if m not in keys)
        if stolen:
            if warn is not None:
                warn(
                    "并行块 {0} 已忽略：{1} 已经在另一个并行组里".format(keys, "、".join(stolen))
                )
            continue
        merged = {
            "group": result[unique[0]].get("group"),
            "members": [m for i in unique for m in result[i].get("members", [])],
            "parallel": True,
            "merged": True,
        }
        result[unique[0] : unique[-1] + 1] = [merged]
    return result


def normalize_chain_tasks(settings, registry, profile_id=None):
    """读 settings.chain.profiles[profile_id].tasks（或回退到 chain.tasks），丢掉项目不存在的条目。"""
    chain = (settings or {}).get("chain") or {}
    raw = None
    profiles = chain.get("profiles")
    if isinstance(profiles, dict) and profiles:
        pid = str(profile_id or "").strip() or str(chain.get("active_profile") or "").strip()
        if pid not in profiles:
            pid = "default" if "default" in profiles else next(iter(profiles))
        entry = profiles.get(pid)
        if isinstance(entry, dict) and isinstance(entry.get("tasks"), list):
            raw = entry.get("tasks")
    if raw is None:
        raw = chain.get("tasks")
    if not isinstance(raw, list):
        return []
    projects = (registry or {}).get("projects", {}) or {}
    out = []
    seen = set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        project = str(item.get("project") or "")
        tid = str(item.get("id") or project)
        valid_proj = (project in projects) or (
            scripts.is_script_project(project) and scripts.script_exists(project)
        )
        if not valid_proj or tid in seen:
            continue
        seen.add(tid)
        out.append(
            {
                "id": tid,
                "project": project,
                "config": str(item.get("config") or "").strip(),
                "enabled": bool(item.get("enabled", True)),
            }
        )
    return out
