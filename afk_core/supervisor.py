import copy
import json
import logging
import os
import queue
import subprocess
import threading
import time
from pathlib import Path

import psutil

from . import config, configsync, monitor, notify, report, scripts
from .numval import as_float, as_int
from .listval import as_str_groups, as_str_list
from .proc import host_env, popen as proc_popen, run as proc_run
from .process_cleanup import ProcessCleaner


def is_admin():
    if os.name != "nt":
        return True
    try:
        import ctypes

        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


# cap per-cycle tail reads so a log burst cannot balloon memory; the rest is
# picked up on the next cycle (partial lines stay buffered)
from .chain_planner import (  # noqa: F401
    MAX_TAIL_CHUNK,
    FileTailer,
    ProjectRun,
    apply_chain_order,
    is_run_busy,
    merge_parallel_blocks,
    normalize_chain_tasks,
)


class Supervisor:
    # chain_status 只可能是这六种；state.json 里读到别的东西（比如被手改成数字）
    # 一律当 idle 处理，避免界面上出现无法比较的状态。
    CHAIN_STATUSES = ("idle", "running", "paused", "stopped", "success", "failed")

    def __init__(self, bus, settings=None, repair=None, on_change=None):
        self.bus = bus
        self.settings = settings or config.settings()
        self.repair = repair
        self.notifier = notify.Notifier(bus, self.settings)
        self.cleaner = ProcessCleaner
        self.on_change = on_change
        self.registry = config.registry()
        self.runs = {}
        self.chain_status = "idle"
        self._chain_thread = None
        self._chain_stop = threading.Event()
        self._chain_soft = threading.Event()
        self._chain_paused = threading.Event()
        self._chain_pause_seq = 0
        self._chain_resume = threading.Event()
        self._chain_resume.set()
        self.startup_update_started = False
        self.startup_update_done = threading.Event()
        self._post_action_timer = None
        self._orphan_runs = {}
        self._orphan_owner_pid = None
        self._orphan_owner_ct = None
        try:
            self._self_create_time = psutil.Process(os.getpid()).create_time()
        except Exception:
            self._self_create_time = None
        # per-project launch counter for the current chain: a failed project is
        # retried at the end of the chain, but never more than the configured
        # cap in total (see settings.chain.max_attempts_per_project).
        self._chain_attempts = {}
        self._chain_max_attempts = 3
        # 任务模式（settings.chain.tasks 非空）下：任务 id -> 任务条目；
        # 链队列与「当前这一步在跑哪几个」给界面的「上一个 / 当前 / 下一个」用。
        self._task_map = {}
        self._active_tasks = []
        self._task_mode = False
        self._bg_filter = False
        self._chain_queue = []
        self._active_step_members = []
        self._active_chain_profile = ""
        self._last_round = None
        self._lock = threading.RLock()
        self.bus.status_provider = self.status_snapshot
        self.bus.command_handler = self._handle_command
        self._restore_state()
        self._drain_spools()

    def _projects(self):
        return self.registry.get("projects", {})

    def _groups(self):
        return self.registry.get("groups", [])

    def _task_entry_for(self, key):
        # _task_map 仅在任务链运行期间有效，避免链结束后切到别的配置时单点启动误读上一轮账号
        chain_active = self._chain_thread is not None and self._chain_thread.is_alive()
        if chain_active:
            entry = self._task_map.get(key)
            if entry is not None:
                return entry
        for task in normalize_chain_tasks(self.settings, self.registry):
            if task["id"] == key:
                return task
        try:
            from . import project_ops

            for task in project_ops.load_tasks(self.settings, self.registry):
                if task.get("id") == key:
                    return task
        except Exception:
            pass
        return None

    def _merge_builtin_error_patterns(self, base_key, spec):
        """将内置模板的关键 error_patterns 增量合并到运行时 spec（不覆盖用户自定义项）。"""
        try:
            from . import project_ops

            tpl_key = str((spec or {}).get("template") or base_key or "").strip()
            tpl = project_ops.supported_project(tpl_key)
            default_errs = list(((tpl or {}).get("default_spec") or {}).get("error_patterns") or [])
            if not default_errs:
                return spec
            existing = list(spec.get("error_patterns") or [])
            missing = [p for p in default_errs if p not in existing]
            if not missing:
                return spec
            out = copy.deepcopy(spec)
            out["error_patterns"] = existing + missing
            return out
        except Exception:
            return spec

    def resolve_task_spec(self, task_id, task_entry=None):
        """任务 id -> (基项目键, 生效的项目规格)。

        没有任务条目（或条目没指定配置）时原样返回注册表里的规格，行为与旧版完全一致；
        指定了配置就深拷贝一份、按规格里的占位符把它落到对应参数上。
        """
        entry = task_entry if task_entry is not None else self._task_entry_for(task_id)
        base_key = entry["project"] if entry else task_id
        if scripts.is_script_project(base_key):
            extra_args = str(entry.get("config") or "").strip() if entry else ""
            spec = scripts.resolve_script_spec(base_key, extra_args=extra_args)
            if spec is not None:
                spec["_base_project"] = base_key
            return base_key, spec
        base_spec = self._projects().get(base_key)
        if base_spec is None:
            return base_key, None
        if entry is None:
            return base_key, self._merge_builtin_error_patterns(base_key, base_spec)
        spec = copy.deepcopy(base_spec)
        spec["_base_project"] = base_key
        cfg = str(entry.get("config") or "").strip()
        if cfg:
            args = [str(a) for a in (spec.get("args") or [])]
            if any("{instance}" in a for a in args):
                spec["instance"] = cfg
            elif any("{config_name}" in a for a in args):
                spec["config_name"] = cfg
            elif args and args[0] == "startOneDragon":
                spec["args"] = ["startOneDragon", cfg]
            elif spec.get("sync_files"):
                sync = [dict(item) for item in spec["sync_files"]]
                sync[0]["store"] = cfg
                spec["sync_files"] = sync
            spec["config_name"] = cfg
        return base_key, self._merge_builtin_error_patterns(base_key, spec)

    def background_group_ids(self):
        """标记 background: true 的组（不占用鼠标的任务，如云游戏/模拟器组）。

        空闲自动挂机的「仅运行不占用鼠标任务」只跑这些组。"""
        ids = []
        for group in self._groups():
            if group.get("background") and group.get("id"):
                ids.append(str(group["id"]))
        return ids

    def chain_running(self):
        """链是否正在跑；也把「手动单独启动的项目仍在运行」算作忙。"""
        if self.chain_status == "running":
            return True
        thread = self._chain_thread
        if thread is not None and thread.is_alive():
            return True
        return any(run.alive for run in self.runs.values())

    def _emit(self, project, kind, message, level="info", data=None):
        self.bus.emit(
            {
                "project": project,
                "kind": kind,
                "level": level,
                "message": message,
                "data": data or {},
            }
        )
        if self.on_change:
            try:
                self.on_change()
            except Exception as exc:
                logging.getLogger("afk.supervisor").warning("on_change callback failed: %s", exc)

    def _restore_state(self):
        # state.json 是上一次运行留下的快照，用户/杀毒/断电都可能把它写坏。
        # 恢复时不能假设结构正确：以前只判断「json.loads 成功」，于是
        #   * `"runs": [1,2,3]` → _orphan_runs 变成 list，
        #     cleanup_orphans() 里 `self._orphan_runs.keys()` 抛
        #     AttributeError: 'list' object has no attribute 'keys' ——
        #     而这发生在 start_project() 里，用户点「启动」直接炸；
        #   * `"runs": {"BAAH": "x"}` → run.get 抛 'str' has no attribute 'get'；
        #   * `"chain_status": 123` → 界面上链状态变成数字，所有比较都失效。
        # 现在逐项校验类型，任何一项不对就退回默认值并留一条 warning。
        try:
            if config.STATE_FILE.exists():
                # 用 config.read_text：原子替换的瞬间目标文件会被短暂占用，
                # 直接 read_text 会抛 PermissionError 被误判成「状态文件损坏」。
                data = json.loads(config.read_text(config.STATE_FILE))
                if not isinstance(data, dict):
                    raise ValueError("顶层不是映射（读到 {0}）".format(type(data).__name__))
                status = data.get("chain_status", "idle")
                if status == "paused":
                    # 进程重启后不存在待恢复的链线程，回到 idle 避免按钮卡在「继续」
                    self.chain_status = "idle"
                elif isinstance(status, str) and status in self.CHAIN_STATUSES:
                    self.chain_status = status
                else:
                    logging.getLogger("afk.supervisor").warning(
                        "state.json 的 chain_status 不可用（%r），按 idle 处理", status)
                    self.chain_status = "idle"
                orphans = data.get("runs", {}) or {}
                if not isinstance(orphans, dict):
                    logging.getLogger("afk.supervisor").warning(
                        "state.json 的 runs 不是映射（读到 %s），忽略残留进程记录",
                        type(orphans).__name__)
                    orphans = {}
                # 值必须是映射才有 .get；逐条过滤，坏条目只丢自己
                self._orphan_runs = {k: v for k, v in orphans.items() if isinstance(v, dict)}
                self._orphan_owner_pid = data.get("owner_pid")
                self._orphan_owner_ct = data.get("owner_create_time")
                dropped = len(orphans) - len(self._orphan_runs)
                if dropped:
                    logging.getLogger("afk.supervisor").warning(
                        "state.json 里有 %d 条残留进程记录格式不对，已忽略", dropped)
                raw_last = data.get("last_round")
                if isinstance(raw_last, dict) and isinstance(raw_last.get("tasks"), list):
                    self._last_round = copy.deepcopy(raw_last)
                elif self._orphan_runs:
                    synthesized = self._synthesize_last_round_from_runs(
                        chain_status=self.chain_status,
                        runs_map=self._orphan_runs,
                        finished_at=data.get("updated"),
                    )
                    if synthesized is not None:
                        self._last_round = synthesized
        except Exception as exc:
            logging.getLogger("afk.supervisor").warning(
                "state.json 读取失败，按全新状态启动：%s", exc)
            self.chain_status = "idle"
            self._orphan_runs = {}
        if self._last_round is None:
            self._last_round = self._fallback_last_round_from_marker()

    @staticmethod
    def _synthesize_last_round_from_runs(
        chain_status,
        runs_map,
        finished_at=None,
        started_at=None,
        profile_id="",
        profile_name="",
        ordered_keys=None,
        skipped_today=None,
    ):
        """把一轮任务执行记录汇总为结构化的上一轮运行摘要，供总览未开始时展示。"""
        runs_map = runs_map or {}
        skipped_set = {str(k) for k in (skipped_today or ()) if str(k)}
        keys = []
        seen = set()
        for k in (ordered_keys or ()):
            sk = str(k)
            if sk and sk not in seen:
                seen.add(sk)
                keys.append(sk)
        for k in runs_map.keys():
            sk = str(k)
            if sk and sk not in seen:
                seen.add(sk)
                keys.append(sk)
        for k in sorted(skipped_set):
            if k not in seen:
                seen.add(k)
                keys.append(k)

        tasks_summary = []
        earliest_start = started_at
        latest_finish = finished_at
        for k in keys:
            raw = runs_map.get(k)
            if isinstance(raw, ProjectRun):
                item = raw.to_dict()
            elif isinstance(raw, dict):
                item = raw
            else:
                item = None

            if item is not None:
                st = str(item.get("status") or "pending")
                if st in ("pending", "running"):
                    if k in skipped_set:
                        st = "success"
                    else:
                        continue
                t_start = item.get("started_at")
                t_end = item.get("finished_at")
                dur = None
                if isinstance(t_start, (int, float)) and isinstance(t_end, (int, float)) and t_end >= t_start:
                    dur = round(float(t_end - t_start), 1)
                if isinstance(t_start, (int, float)):
                    earliest_start = t_start if earliest_start is None else min(earliest_start, t_start)
                if isinstance(t_end, (int, float)):
                    latest_finish = t_end if latest_finish is None else max(latest_finish, t_end)
                tasks_summary.append(
                    {
                        "id": k,
                        "status": st,
                        "started_at": t_start,
                        "finished_at": t_end,
                        "duration_sec": dur,
                        "exit_code": item.get("exit_code"),
                        "last_message": str(item.get("last_message") or "")[:160],
                    }
                )
            elif k in skipped_set:
                tasks_summary.append(
                    {
                        "id": k,
                        "status": "success",
                        "started_at": None,
                        "finished_at": finished_at,
                        "duration_sec": None,
                        "exit_code": 0,
                        "last_message": "今日已完成（跳过）",
                    }
                )

        if not tasks_summary:
            return None

        ok_cnt = sum(1 for t in tasks_summary if t["status"] in ("success", "success_unverified"))
        fail_cnt = sum(1 for t in tasks_summary if t["status"] in ("failed", "hang"))
        stop_cnt = sum(1 for t in tasks_summary if t["status"] == "stopped")
        total = len(tasks_summary)

        norm_status = str(chain_status or "").strip()
        if norm_status not in ("success", "failed", "stopped"):
            if fail_cnt > 0:
                norm_status = "failed"
            elif stop_cnt > 0:
                norm_status = "stopped"
            elif ok_cnt == total:
                norm_status = "success"
            else:
                norm_status = "stopped"

        duration_sec = None
        if isinstance(earliest_start, (int, float)) and isinstance(latest_finish, (int, float)) and latest_finish >= earliest_start:
            duration_sec = round(float(latest_finish - earliest_start), 1)

        return {
            "status": norm_status,
            "started_at": earliest_start,
            "finished_at": latest_finish,
            "duration_sec": duration_sec,
            "profile_id": str(profile_id or ""),
            "profile_name": str(profile_name or ""),
            "tasks": tasks_summary,
            "total": total,
            "ok_count": ok_cnt,
            "failed_count": fail_cnt,
            "stopped_count": stop_cnt,
        }

    @staticmethod
    def _fallback_last_round_from_marker():
        """当 state.json 不存在或为空时，尝试从 last_chain_success.json 恢复上一轮成功记录。"""
        try:
            from . import completion

            marker = completion.load_marker()
            if not marker:
                return None
            projects = [str(p) for p in (marker.get("projects") or []) if str(p).strip()]
            ts = marker.get("ts")
            if not projects:
                return None
            tasks_summary = [
                {
                    "id": p,
                    "status": "success",
                    "started_at": None,
                    "finished_at": ts,
                    "duration_sec": None,
                    "exit_code": 0,
                    "last_message": "",
                }
                for p in projects
            ]
            return {
                "status": "success",
                "started_at": None,
                "finished_at": ts,
                "duration_sec": None,
                "profile_id": "",
                "profile_name": "",
                "tasks": tasks_summary,
                "total": len(tasks_summary),
                "ok_count": len(tasks_summary),
                "failed_count": 0,
                "stopped_count": 0,
            }
        except Exception:
            return None

    def _handle_command(self, payload):
        action = (payload or {}).get("action")
        if action == "stop":
            key = payload.get("project")
            if not key:
                return {"ok": False, "error": "project required"}
            return {"ok": bool(self.stop_project(key))}
        if action == "stop_all":
            self.stop_all()
            return {"ok": True}
        if action == "soft_stop":
            self.stop_chain_soon()
            return {"ok": True}
        if action == "open_gui":
            key = payload.get("project")
            if not key:
                return {"ok": False, "error": "project required"}
            return {"ok": bool(self.open_project_gui(key))}
        if action in ("chain", "run_chain"):
            # 空闲提示框的「立刻开始」/「仅后台任务」也走这里，方便命令行远程控制
            background = bool(payload.get("background"))
            return {"ok": bool(self.start_chain(background_only=background))}
        if action == "status":
            return {"ok": True, "status": self.status_snapshot()}
        return {"ok": False, "error": "unknown action"}

    def start_chain(self, background_only=False, on_finish=None, profile_id=None):
        """按组启动任务链；background_only=True 时只跑标记 background 的组；profile_id 可指定运行顺序配置。"""
        self.settings = config.settings()
        self.registry = config.registry()
        group_ids = None
        if background_only:
            group_ids = self.background_group_ids()
            if not group_ids:
                self._emit(
                    "core",
                    "chain",
                    "no background group configured (set background: true on a group)",
                    level="warn",
                )
                return False
        return self.run_chain(group_ids=group_ids, on_finish=on_finish, profile_id=profile_id)

    def _known_spool_project_map(self):
        """建立 spool 文件前缀（含新防碰撞 slug 与旧纯名）到真实项目/任务键的映射。"""
        mapping = {}
        known_keys = set(str(k) for k in (self._projects() or {}).keys())
        known_keys.update(str(k) for k in (self._task_map or {}).keys())
        try:
            for task in normalize_chain_tasks(self.settings, self.registry):
                if task.get("id"):
                    known_keys.add(str(task["id"]))
                if task.get("project"):
                    known_keys.add(str(task["project"]))
        except Exception:
            pass
        for k in known_keys:
            mapping[config.safe_fs_slug(k)] = k
            mapping.setdefault(k, k)
        return mapping

    def _drain_spools(self, keys=None):
        try:
            if keys is None:
                # 启动兜底：跨进程 token 已轮换，按文件名反查并强制校验事件归属（绝不传 expected_project=None）
                slug_map = self._known_spool_project_map()
                suffix = "_spool.jsonl"
                for path in sorted(config.PROJECT_LOGS.glob("*" + suffix)):
                    stem = path.name[: -len(suffix)]
                    expected = slug_map.get(stem)
                    if not expected and config.is_safe_project_key(stem):
                        expected = stem
                    if not expected:
                        logging.getLogger("afk.supervisor").warning(
                            "skipped orphan spool with unrecognized owner: %s", path.name
                        )
                        continue
                    self.bus.drain_spool(path, expected_project=expected, verify_hmac=False)
            else:
                # 同进程任务结束：强制校验归属 + 每行 HMAC 标签
                for key in keys:
                    skey = str(key)
                    slug_path = config.PROJECT_LOGS / "{0}_spool.jsonl".format(config.safe_fs_slug(skey))
                    self.bus.drain_spool(slug_path, expected_project=skey, verify_hmac=True)
        except Exception as exc:
            logging.getLogger("afk.supervisor").warning("spool drain failed: %s", exc)

    def _previous_owner_alive(self):
        """检查 state.json / event_server.json 记录的上一个监督器实例是否仍在运行。"""
        my_pid = os.getpid()
        candidates = []
        if self._orphan_owner_pid:
            candidates.append((self._orphan_owner_pid, self._orphan_owner_ct))
        try:
            srv_file = config.LOGS_DIR / "event_server.json"
            if srv_file.is_file():
                info = json.loads(srv_file.read_text(encoding="utf-8"))
                if isinstance(info, dict) and info.get("pid"):
                    candidates.append((info.get("pid"), None))
        except Exception:
            pass
        for raw_pid, expected_ct in candidates:
            try:
                pid = int(raw_pid)
            except (TypeError, ValueError):
                continue
            if pid <= 0 or pid == my_pid:
                continue
            try:
                proc = psutil.Process(pid)
                if not proc.is_running() or proc.status() == psutil.STATUS_ZOMBIE:
                    continue
                if expected_ct is not None and abs(float(proc.create_time()) - float(expected_ct)) > 2.0:
                    continue
                return pid
            except (psutil.NoSuchProcess, psutil.AccessDenied, OSError, ValueError):
                continue
        return None

    def cleanup_orphans(self, keys=None):
        # _restore_state() 已经把 state.json 里的坏条目过滤掉了，这里再兜一层：
        # cleanup_orphans 是在 start_project() 里被调用的，一旦抛异常，用户点
        # 「启动」就直接失败，没有任何界面提示。所以这里对我们自己持有的数据
        # 也只做「能处理就处理，不能就跳过」。
        if not isinstance(self._orphan_runs, dict):
            self._orphan_runs = {}
        if not self._orphan_runs:
            return
        active_owner = self._previous_owner_alive()
        if active_owner:
            self._emit(
                "core",
                "cleanup",
                "another Auto-AFK instance (pid={0}) is still active; skipping orphan cleanup".format(active_owner),
                level="warn",
            )
            return
        for key in list(self._orphan_runs.keys()) if keys is None else list(keys):
            run = self._orphan_runs.get(key)
            self._orphan_runs.pop(key, None)
            if not isinstance(run, dict) or not run:
                continue
            pid = run.get("pid")
            if run.get("status") != "running" or not pid:
                continue
            if any(r.process is not None and r.process.pid == int(pid) for r in self.runs.values()):
                continue
            try:
                proc = psutil.Process(int(pid))
                if not proc.is_running():
                    continue
                spec = (self._projects() or {}).get(key, {})
                project = config.project_dir(spec) if spec else None
                if project is None:
                    continue
                try:
                    cwd = Path(proc.cwd())
                except Exception:
                    cwd = None
                if cwd is None:
                    self._emit(
                        key,
                        "cleanup",
                        "skipped orphan pid={0}: unable to verify process cwd".format(pid),
                        level="warn",
                    )
                    continue
                try:
                    same_cwd = cwd.resolve() == project.resolve()
                except Exception:
                    same_cwd = cwd == project
                if not same_cwd:
                    continue
                expected_ct = run.get("pid_create_time")
                if expected_ct is not None:
                    try:
                        actual_ct = proc.create_time()
                    except Exception:
                        self._emit(
                            key,
                            "cleanup",
                            "skipped orphan pid={0}: unable to verify process create_time".format(pid),
                            level="warn",
                        )
                        continue
                    if abs(float(actual_ct) - float(expected_ct)) > 2.0:
                        self._emit(
                            key,
                            "cleanup",
                            "skipped orphan pid={0}: create_time mismatch (pid reused)".format(pid),
                            level="warn",
                        )
                        continue
                for child in proc.children(recursive=True):
                    try:
                        child.kill()
                    except Exception as exc:
                        logging.getLogger("afk.supervisor").debug(
                            "kill orphan child %s failed: %s", child.pid, exc)
                proc.kill()
                self._emit(key, "cleanup", "killed orphan process from previous run (pid={0})".format(pid), level="warn")
            except Exception as exc:
                self._emit(key, "cleanup", "could not clean orphan pid={0}: {1}".format(pid, exc), level="warn")

    def _persist(self):
        try:
            data = {
                "chain_status": self.chain_status,
                "owner_pid": os.getpid(),
                "owner_create_time": self._self_create_time,
                "updated": time.time(),
                "runs": {k: v.to_dict() for k, v in self.runs.items()},
                "project_status": {k: v.status for k, v in self.runs.items()},
            }
            if isinstance(self._last_round, dict):
                data["last_round"] = self._last_round
            config.STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
            # 不能直接用 write_text：这会先截断再写，而 CLI 的 status 与 GUI 的
            # 面板随时可能在读这个文件，实测并发下读到空文件 / 半截 JSON
            # （JSONDecodeError: Expecting value: line 1 column 1），然后就被
            # _restore_state 当成「状态文件损坏」按全新状态处理。
            config.write_text_atomic(
                config.STATE_FILE, json.dumps(data, ensure_ascii=False, indent=2))
        except Exception as exc:
            # 状态持久化失败不能中断监督线程，但必须留痕，否则 state.json 会悄悄停止更新
            logging.getLogger("afk.supervisor").warning("failed to persist supervisor state: %s", exc)

    def status_snapshot(self):
        with self._lock:
            runs = {k: v.to_dict() for k, v in self.runs.items()}
            pending = [k for k in self._projects() if k not in runs]
            return {
                "chain_status": self.chain_status,
                "runs": runs,
                "pending": pending,
                "event_port": self.bus.port,
                "chain_queue": list(self._chain_queue),
                "active_step_members": list(self._active_step_members),
                "chain_profile": self._active_chain_profile,
                "last_round": copy.deepcopy(self._last_round) if isinstance(self._last_round, dict) else None,
            }

    def _build_command(self, key, spec):
        if spec.get("launch_type") == "script":
            script_info = spec.get("_script") or scripts.get_script(spec.get("script_id") or key) or {
                "path": spec.get("script_path") or spec.get("path") or "",
                "args": spec.get("script_args") or "",
                "workdir": spec.get("script_workdir") or "",
            }
            return scripts.build_script_command(script_info, extra_args=spec.get("script_extra_args") or "")
        project = config.project_dir(spec)
        fmt = dict(spec)
        fmt.setdefault("instance", spec.get("instance", ""))
        fmt.setdefault("config_name", spec.get("config_name", ""))
        launch_type = spec.get("launch_type", "python")
        if launch_type == "python":
            exe = project / spec.get("python", ".venv\\Scripts\\python.exe")
        else:
            exe = project / spec.get("exe", "")
        args = [str(exe)]
        for item in spec.get("args", []) or []:
            try:
                args.append(str(item).format(**fmt))
            except Exception as exc:
                # 占位符写错（{config-name}、{configname}、花括号没配对）时静默
                # 回退成原文，等于把字面量 "{config_name}" 当参数交给子项目——
                # 界面上看起来「参数没生效」，而日志里一条线索都没有。
                logging.getLogger("afk.supervisor").warning(
                    "参数里的占位符没能展开（%s 的 %r）：%s: %s，已按原文传入",
                    key, item, type(exc).__name__, exc,
                )
                args.append(str(item))
        return args, project

    def _build_gui_command(self, key, spec):
        """GUI-mode command from the spec's `gui` block: {"args": [...]} uses the
        project venv python, {"exe": ...} runs an exe directly."""
        gui = spec.get("gui")
        if not gui:
            return None, config.project_dir(spec)
        project = config.project_dir(spec)
        fmt = dict(spec)
        if gui.get("exe"):
            exe = project / gui["exe"]
        else:
            exe = project / gui.get("python", spec.get("python", ".venv\\Scripts\\python.exe"))
        args = [str(exe)]
        for item in gui.get("args", []) or []:
            try:
                args.append(str(item).format(**fmt))
            except Exception:
                args.append(str(item))
        return args, project

    def _expand_spec_env(self, base_key, spec, project, env):
        store = config.config_dir_for(base_key, spec)
        ctx = {
            "config_dir": str(store),
            "project": str(project),
            "root": str(config.ROOT),
        }
        for k, v in (spec.get("env", {}) or {}).items():
            val = str(v)
            try:
                val = val.format(**ctx)
            except Exception:
                pass
            env[str(k)] = val

    def _build_gui_env(self, key, spec, project):
        """Environment for GUI mode: no AFK monitor injection, and no UTF-8
        mode override — project GUIs are designed for the default locale.

        PYTHONUTF8 MUST NOT be set: it flips locale.getpreferredencoding(False)
        from cp936 to utf-8, and a child's ``subprocess.run(..., text=True)``
        then decodes the launcher exe's GBK output as UTF-8, raising
        UnicodeDecodeError inside ``_readerthread`` -> empty version ->
        ZZZ shows "原始启动器 未安装". PYTHONIOENCODING is unrelated to that
        path (it only sets sys.std* encoding), so it is safe to pin to utf-8."""
        env = host_env()
        for name in list(env):
            if name.startswith("AFK_"):
                env.pop(name, None)
        for name in ("PYTHONUTF8", "PYTHONIOENCODING"):
            env.pop(name, None)
        pythonpath = []
        for extra in (spec.get("extra_pythonpath", []) or []):
            p = Path(str(extra))
            if not p.is_absolute():
                p = project / extra
            pythonpath.append(str(p))
        existing = env.get("PYTHONPATH")
        if existing:
            pythonpath.append(existing)
        if pythonpath:
            env["PYTHONPATH"] = os.pathsep.join(pythonpath)
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        # Do NOT set PYTHONUTF8 here: UTF-8 mode rewrites
        # locale.getpreferredencoding(False) to utf-8, so the project's own
        # ``subprocess.run(..., text=True)`` calls decode GBK children (e.g.
        # OneDragon-Launcher.exe --version) as UTF-8 and blow up inside
        # _readerthread. The traceback is captured by the monitor hook and
        # reported as an error event, which makes every ZZZ run fail even when
        # the one-dragon exits 0. PYTHONIOENCODING is the correct knob: it pins
        # our own stdout/stderr to utf-8 for the tailer without touching the
        # locale, so GBK children keep decoding as cp936.
        self._expand_spec_env(spec.get("_base_project") or key, spec, project, env)
        return env

    def spawn_project_gui(self, key, extra_args=None):
        """Spawn a project's own configuration GUI (not a supervised task run)
        and return the Popen handle.

        历史：这里曾支持 report_port，用 gui/gui_bootstrap.py 在项目进程内上报
        主窗口 HWND，供「把项目窗口抓进 Auto-AFK 界面」的嵌入页使用。窗口嵌入
        已整体移除，项目界面改为原生独立窗口，这套引导上报也一并删掉了。
        The spawned process is detached and owns its own window: it outlives
        Auto-AFK and is neither monitored nor cleaned up. Returns None on failure.
        """
        base_key, spec = self.resolve_task_spec(key)
        if spec is None:
            self._emit("core", "error", "unknown project: {0}".format(key), level="error")
            return None
        key = base_key
        cmd, project = self._build_gui_command(key, spec)
        if cmd is None:
            self._emit(key, "gui", "no gui entry configured for this project", level="warn")
            return None
        if extra_args:
            cmd.extend(str(a) for a in extra_args)
        gui_cfg = spec.get("gui") or {}
        is_exe_gui = bool(gui_cfg.get("exe"))
        launch_cwd = Path(cmd[0]).resolve().parent if is_exe_gui else project
        if not launch_cwd.exists():
            launch_cwd = project
        try:
            configsync.ensure_links(base_key, spec)
            configsync.sync_in(base_key, spec)
        except Exception as exc:
            self._emit(key, "gui", "GUI 启动前配置同步警告：{0}".format(exc), level="warn")
        env = self._build_gui_env(key, spec, project)
        # 绝不能使用 proc_popen()：proc.hidden_kwargs() 会注入
        # STARTF_USESHOWWINDOW + wShowWindow=SW_HIDE(0)，导致 Qt（三月七小助手）
        # 与 WPF（BetterGI）的主窗口在首次 Show 时被 Windows 隐藏（Visible=False）。
        # 这里直接使用 subprocess.Popen 并显式指定 SW_SHOWNORMAL(1)：
        # - Python 脚本入口保留 CREATE_NO_WINDOW 隐藏控制台黑框；
        # - 原生 GUI exe 入口（BetterGI.exe / mxu.exe）不需要 CREATE_NO_WINDOW。
        popen_kwargs = {
            "cwd": str(launch_cwd),
            "env": env,
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
        }
        if os.name == "nt":
            if not is_exe_gui:
                popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            try:
                si = subprocess.STARTUPINFO()
                si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                si.wShowWindow = 1  # SW_SHOWNORMAL
                popen_kwargs["startupinfo"] = si
            except Exception:
                pass
        try:
            proc = subprocess.Popen(cmd, **popen_kwargs)
        except Exception as exc:
            self._emit(key, "error", "failed to open GUI: {0}".format(exc), level="error")
            return None
        self._emit(key, "gui", "project GUI opened")
        return proc

    def open_project_gui(self, key):
        return self.spawn_project_gui(key) is not None

    def _build_env(self, key, run, project):
        # 子项目里也有 Qt 程序（三月七是 PyQt、MuMu 前端是 Qt5）。父进程若带着
        # QT_QPA_PLATFORM=offscreen（冒烟脚本会设），它们会 qFatal → 0xC0000409。
        env = host_env()
        env["AFK_MONITOR"] = "1"
        env["AFK_PROJECT"] = key
        env["AFK_RUN_ID"] = run.run_id
        env["AFK_EVENT_HOST"] = self.bus.host
        env["AFK_EVENT_PORT"] = str(self.bus.port)
        # 仅下发派生的项目级受限令牌（不可用于 /command、/status 或跨项目伪造），绝不下发主控 token
        proj_token = self.bus.issue_project_token(key)
        env["AFK_EVENT_PROJECT_TOKEN"] = proj_token
        env["AFK_EVENT_TOKEN"] = proj_token
        safe_spool_name = "{0}_spool.jsonl".format(config.safe_fs_slug(key))
        spool_path = (config.PROJECT_LOGS.resolve() / safe_spool_name).resolve()
        if spool_path.is_relative_to(config.PROJECT_LOGS.resolve()):
            env["AFK_EVENT_SPOOL"] = str(spool_path)
        else:
            env.pop("AFK_EVENT_SPOOL", None)
        env["AFK_HEARTBEAT_SEC"] = str(self.settings.get("heartbeat_sec", 20))
        mon_cfg = self.settings.get("monitor") or {}
        env["AFK_INPUT_GUARD"] = "1" if bool(mon_cfg.get("input_guard", True)) else "0"
        env["AFK_INPUT_TIMEOUT_SEC"] = str(
            as_float(mon_cfg.get("input_timeout_sec", 0), 0.0, low=0, what="monitor.input_timeout_sec")
        )
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        env.pop("PYTHONUTF8", None)
        pythonpath = [str(config.MONITOR_KIT), str(project)]
        for extra in (run.spec.get("extra_pythonpath", []) or []):
            extra_path = Path(str(extra))
            if not extra_path.is_absolute():
                extra_path = project / extra
            pythonpath.append(str(extra_path))
        existing = env.get("PYTHONPATH")
        if existing:
            pythonpath.append(existing)
        env["PYTHONPATH"] = os.pathsep.join(pythonpath)
        for k, v in (self.registry.get("env", {}) or {}).items():
            env[str(k)] = str(v)
        self._expand_spec_env(run.spec.get("_base_project") or key, run.spec, project, env)
        return env

    def _prepare_maa_launch(self, key, base_key, spec, project):
        """MAA 无命令行 --config 参数，启动前按配置名同步 gui.new.json / gui.json 的 Current，
        并检查 StartUpSettings.RunDirectly，未开启时在日志给出明确提示。"""
        if base_key != "MAA" and str(spec.get("template") or "") != "MAA":
            return
        wanted = str(spec.get("config_name") or "").strip()
        cfg_dir = project / "config"
        switched_to = None
        for fname in ("gui.new.json", "gui.json"):
            path = cfg_dir / fname
            if not path.is_file():
                continue
            try:
                data = json.loads(path.read_text(encoding="utf-8-sig"))
            except Exception as exc:
                self._emit(key, "config", "读取 {0} 失败：{1}".format(fname, exc), level="warn")
                continue
            if not isinstance(data, dict):
                continue
            cfgs = data.get("Configurations")
            if wanted and isinstance(cfgs, dict) and wanted in cfgs:
                cur = str(data.get("Current") or "")
                if cur != wanted:
                    data["Current"] = wanted
                    try:
                        config.write_text_atomic(path, json.dumps(data, ensure_ascii=False, indent=2))
                        switched_to = wanted
                    except Exception as exc:
                        self._emit(key, "config", "切换 MAA 配置失败（{0}）：{1}".format(fname, exc), level="warn")
            if fname == "gui.new.json" and isinstance(cfgs, dict):
                active_name = switched_to or str(data.get("Current") or "Default")
                entry = cfgs.get(active_name) if isinstance(cfgs.get(active_name), dict) else None
                startup = ((entry or {}).get("Gui") or {}).get("StartUpSettings") or {}
                if isinstance(startup, dict) and startup.get("RunDirectly") is False:
                    self._emit(
                        key,
                        "config",
                        "MAA 配置「{0}」未开启「启动后直接运行」(RunDirectly=false)，"
                        "请在 MAA 设置 → 启动设置 中勾选，否则启动后不会自动执行任务".format(active_name),
                        level="warn",
                    )
        if switched_to:
            self._emit(key, "config", "MAA 已切换当前配置为：{0}".format(switched_to))

    def start_project(self, key, attempt=1, task_entry=None, from_chain=False):
        if from_chain and (self._chain_stop.is_set() or self._chain_paused.is_set()):
            return None
        resolved_entry = task_entry if task_entry is not None else self._task_entry_for(key)
        base_key, spec = self.resolve_task_spec(key, resolved_entry)
        if spec is None:
            self._emit("core", "error", "unknown project: {0}".format(key), level="error")
            return None
        if not spec.get("enabled", True):
            self._emit(key, "status", "project disabled, skipped", level="warn")
            return None
        already_busy = None
        with self._lock:
            if from_chain and (self._chain_stop.is_set() or self._chain_paused.is_set()):
                return None
            current = self.runs.get(key)
            if current is not None and is_run_busy(current):
                already_busy = current
            else:
                self.cleanup_orphans([key])
                self._drain_spools([key])
                run = ProjectRun(key, spec, attempt)
                run.from_chain = bool(from_chain)
                run.task_entry = dict(resolved_entry) if isinstance(resolved_entry, dict) else None
                self.runs[key] = run
        if already_busy is not None:
            self._emit(key, "status", "already running", level="warn")
            return already_busy

        if spec.get("launch_type") == "script":
            script_file = scripts.resolve_script_path(spec.get("script_path") or spec.get("path") or "")
            if not script_file.is_file():
                run.status = "failed"
                run.exit_code = -4
                run.finished_at = time.time()
                run.last_message = "自定义脚本文件不存在：{0}".format(script_file)
                run.finished_event.set()
                self._emit(key, "error", run.last_message, level="error")
                self._persist()
                return run
            sync_results = []
        else:
            try:
                configsync.ensure_links(base_key, spec)
                sync_results = configsync.sync_in(base_key, spec)
            except Exception as exc:
                # 配置同步（建 junction / 拷配置）会碰项目目录。项目目录不存在、
                # 盘没插、路径写错时这里会抛 FileNotFoundError——原来是裸调用，
                # 异常直接把 afk-start-<key> 线程打死：没有事件、没有日志、卡片永远
                # 停在「等待 / 等待启动」，用户点「启动」后界面毫无反应，也看不到
                # 任何原因（只能在 stderr 里看到 traceback）。这里转成一次失败的
                # run + 明确错误信息，卡片会显示「已失败」并带上原因。
                run.status = "failed"
                run.exit_code = -4
                run.finished_at = time.time()
                run.last_message = "配置同步失败：{0}".format(exc)
                run.finished_event.set()
                self._emit(key, "error", run.last_message, level="error")
                self._persist()
                return run
        if sync_results:
            self._emit(key, "config", "; ".join(sync_results))

        if spec.get("require_admin") and not is_admin():
            run.status = "failed"
            run.exit_code = -2
            run.finished_at = time.time()
            run.last_message = "需要管理员权限：请在「设置 → 常规」开启「以管理员权限运行」后重启，或使用 Game-AFK-OneDragon-Admin.bat 启动"
            run.finished_event.set()
            self._emit(key, "error", run.last_message, level="error")
            self._persist()
            return run

        try:
            cmd, project = self._build_command(key, spec)
            self._prepare_maa_launch(key, base_key, spec, project)
        except Exception as exc:
            run.status = "failed"
            run.exit_code = -4
            run.finished_at = time.time()
            run.last_message = "启动命令构建失败：{0}".format(exc)
            run.finished_event.set()
            self._emit(key, "error", run.last_message, level="error")
            self._persist()
            return run
        # manage_emulator 是项目级开关，pre_run.emulator.manage 是全局总闸：
        # 关掉全局就不再接管模拟器生命周期（用户可以自己手动开 MuMu）。
        emu_global = bool(((self.settings.get("pre_run") or {}).get("emulator") or {}).get("manage", True))
        if spec.get("manage_emulator") and emu_global:
            from .emulator import MuMuController

            try:
                controller = MuMuController(self.bus, self.settings)
                result = controller.ensure_running()
                # launch_requested：启动指令已经发出去但 ready 超时（started=False）。
                # 模拟器这时会自己慢慢起来，如果不记成「我们管理的」，失败返回时
                # 就没人关它，下一轮又走「already running」分支继续报 adb 连不上。
                launched = bool(result.get("launch_requested"))
                run.managed_emulator = bool(result.get("started") or launched)
                # main_started 用 emulator 自己记的「主程序是不是我拉起的」，
                # 超时路径同样可靠，不要用 launched 推导（否则会关掉用户手动开的窗口）
                run.managed_main = bool(result.get("main_started"))
                if not result.get("ready"):
                    run.status = "failed"
                    run.exit_code = -3
                    run.finished_at = time.time()
                    # 卡片上直接显示这句话，必须是人能看懂、能照着排查的中文；
                    # 原来的 "MuMu emulator not ready" 既不说是哪个模拟器、也不说怎么办。
                    run.last_message = (
                        "MuMu 模拟器没有在 {0} 秒内就绪（进程没起来或 Android 没启动完成）："
                        "请确认 pre_run.emulator.main_exe / device_exe 路径正确，"
                        "或手动打开一次 MuMu 看是否卡在启动界面"
                    ).format(
                        as_int(
                            ((self.settings.get("pre_run") or {}).get("emulator") or {}).get(
                                "ready_timeout_sec", 240
                            ),
                            240,
                            low=1,
                            what="pre_run.emulator.ready_timeout_sec",
                        )
                    )
                    run.finished_event.set()
                    self._emit(key, "error", run.last_message, level="error")
                    self._abandon_emulator(controller, run, key)
                    self._persist()
                    return run
                if result.get("adb_ok") is False:
                    # 模拟器进程起来了但 adb 连不上：子项目（BAAH）进去就会卡在
                    # 「adb 与模拟器连接」这一步，用户只看到子项目自己的报错，
                    # 看不出根因在模拟器/adb。这里提前判失败并说清原因与排查项。
                    run.status = "failed"
                    run.exit_code = -3
                    run.finished_at = time.time()
                    run.last_message = (
                        "MuMu 已启动但 adb 连不上 127.0.0.1:{0}：请检查模拟器是否卡在启动界面、"
                        "adb 端口是否被别的实例占用，或 pre_run.emulator.adb_port 是否与实际端口一致"
                    ).format(controller.adb_port())
                    run.finished_event.set()
                    self._emit(key, "error", run.last_message, level="error")
                    self._abandon_emulator(controller, run, key)
                    self._persist()
                    return run
            except Exception as exc:
                # 模拟器准备阶段自己出错（MuMuManager 返回怪字段、adb 可执行文件缺失、
                # 端口读不出来……）时不能只 warn 一句就继续：子项目照样被拉起来，
                # 进去必然卡在「adb 与模拟器连接」，用户看到的就是「模拟器启动一直
                # 报错」，而真正的异常只躺在日志里一条 warn。这里直接判失败并说清原因。
                if run.status == "pending":
                    run.status = "failed"
                    run.exit_code = -3
                    run.finished_at = time.time()
                    run.last_message = "模拟器准备失败：{0}".format(exc)
                run.finished_event.set()
                self._emit(key, "error", run.last_message or "emulator setup failed: {0}".format(exc), level="error")
                self._persist()
                return run
        if run.stopped or (run.from_chain and (self._chain_stop.is_set() or self._chain_paused.is_set())):
            run.stopped = True
            run.status = "stopped"
            run.exit_code = -5
            run.finished_at = time.time()
            run.last_message = "启动前已取消"
            run.finished_event.set()
            self._emit(key, "status", "cancelled before process launch", level="warn")
            if run.managed_emulator:
                from .emulator import MuMuController

                self._abandon_emulator(MuMuController(self.bus, self.settings), run, key)
            self._persist()
            return run
        env = self._build_env(key, run, project)
        flags = 0
        if os.name == "nt":
            flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        run.started_at = time.time()
        out_handle = None
        err_handle = None
        try:
            out_handle = open(run.out_log, "wb")
            err_handle = open(run.err_log, "wb")
            run.process = proc_popen(
                cmd,
                cwd=str(project),
                env=env,
                stdout=out_handle,
                stderr=err_handle,
                stdin=subprocess.DEVNULL,
                creationflags=flags,
            )
        except Exception as exc:
            run.status = "failed"
            run.exit_code = -1
            run.finished_at = time.time()
            run.last_message = "failed to start: {0}".format(exc)
            self._emit(key, "error", "failed to start: {0}".format(exc), level="error")
            if run.managed_emulator:
                from .emulator import MuMuController

                self._abandon_emulator(MuMuController(self.bus, self.settings), run, key)
            run.finished_event.set()
            self._persist()
            return run
        finally:
            for handle in (out_handle, err_handle):
                if handle is not None:
                    try:
                        handle.close()
                    except Exception as exc:
                        # 日志句柄关不掉 = 下一次同名日志被占用，子进程的
                        # stdout 也接不上。留一行便于排查「日志文件不更新」。
                        logging.getLogger("afk.supervisor").debug("close log handle failed: %s", exc)
        try:
            run.pid_create_time = psutil.Process(run.process.pid).create_time()
        except Exception:
            run.pid_create_time = None
        if run.stopped or (run.from_chain and (self._chain_stop.is_set() or self._chain_paused.is_set())):
            run.stopped = True
            self.kill_tree(run.process)
            run.status = "stopped"
            run.finished_at = time.time()
            run.last_message = "启动过程中已停止"
            self._emit(key, "status", "stopped during process launch", level="warn")
            if run.managed_emulator:
                from .emulator import MuMuController

                self._abandon_emulator(MuMuController(self.bus, self.settings), run, key)
            run.finished_event.set()
            self._persist()
            return run
        run.status = "running"
        self._emit(key, "status", "started pid={0} attempt={1}".format(run.process.pid, attempt), data={"cmd": cmd})
        self._persist()

        watcher = monitor.RunWatcher(key, run.run_id, spec)
        threading.Thread(target=self._supervise, args=(run, watcher), daemon=True, name="afk-supervise-" + key).start()
        return run

    def _level_for_line(self, line):
        upper = line.upper()
        if "TRACEBACK (MOST RECENT CALL LAST)" in upper:
            return "error"
        if "[WARN" in upper or "[WRN]" in upper or "[ERR]" in upper or " WARN " in upper or "警告" in line:
            return "warn"
        return "info"

    def _resolve_log_path(self, project, pattern):
        path = Path(pattern)
        if not path.is_absolute():
            path = project / pattern
        if "*" in str(path) or "?" in str(path):
            try:
                matches = sorted(
                    path.parent.glob(path.name),
                    key=lambda item: item.stat().st_mtime if item.exists() else 0,
                )
            except OSError:
                return None
            return matches[-1] if matches else None
        return path if path.exists() else None

    def _supervise(self, run, watcher):
        """顶层异常兜底，确保任何未预期异常都不会导致 finished_event 永不置位。"""
        try:
            self._supervise_impl(run, watcher)
        except Exception as exc:
            logging.getLogger("afk.supervisor").exception("supervise crashed for %s: %s", run.key, exc)
            if not run.terminal:
                run.status = "stopped" if run.stopped else "failed"
            if not run.finished_at:
                run.finished_at = time.time()
            if not run.last_message:
                run.last_message = "监控线程异常：{0}".format(exc)
            try:
                if run.alive:
                    self.kill_tree(run.process)
                if run.children:
                    ProcessCleaner.kill_tracked_children(run.children)
            except Exception:
                pass
            try:
                self._emit(run.key, "error", "supervise crashed: {0}".format(exc), level="error")
            except Exception:
                pass
            try:
                self._persist()
            except Exception:
                pass
        finally:
            run.finished_event.set()

    def _supervise_impl(self, run, watcher):
        key = run.key
        spec = run.spec
        hang_timeout = as_float(
            spec.get("hang_timeout", self.settings.get("hang_timeout_sec", 1800)),
            1800,
            low=0,
            what="{0}.hang_timeout".format(key),
        )
        stdout_tailer = FileTailer(run.out_log, start_at_end=False)
        stderr_tailer = FileTailer(run.err_log, start_at_end=False)
        project_dir = config.project_dir(spec)
        extra_tailers = []
        stream_extra_logs = bool(spec.get("stream_log_files", False))
        now_mono = time.monotonic()
        for rel in spec.get("log_files", []) or []:
            resolved = self._resolve_log_path(project_dir, rel)
            extra_tailers.append(
                {
                    "pattern": rel,
                    "resolved": resolved,
                    "tailer": FileTailer(resolved, start_at_end=True) if resolved else None,
                    "last_probe": now_mono,
                }
            )
        window_keywords = [str(k) for k in (spec.get("window_keywords") or []) if str(k).strip()]
        window_absent_sec = as_float(
            spec.get("window_absent_sec", 15),
            15.0,
            low=1.0,
            what="{0}.window_absent_sec".format(key),
        )
        window_finish = bool(spec.get("window_finish", False))
        window_absent_since = None
        hang_warned = False
        q = self.bus.subscribe()
        iterations = 0

        def drain(count_activity=True, create_from_start=False):
            for line in stdout_tailer.read_new():
                watcher.feed_text(line, count_activity=count_activity)
                self.bus.emit(
                    {
                        "project": key,
                        "run_id": run.run_id,
                        "kind": "log",
                        "level": self._level_for_line(line),
                        "message": line[:2000],
                        "data": {"source": "stdout"},
                    }
                )
            for line in stderr_tailer.read_new():
                watcher.feed_text(line, count_activity=count_activity)
                self.bus.emit(
                    {
                        "project": key,
                        "run_id": run.run_id,
                        "kind": "log",
                        "level": self._level_for_line(line),
                        "message": line[:2000],
                        "data": {"source": "stderr"},
                    }
                )
            now_mono = time.monotonic()
            for entry in extra_tailers:
                # B1: 对通配符日志路径重探测做 4s 节流，平时仅高频读已打开句柄；
                # 进程退出后 (create_from_start=True) 或尚未命中任何文件时立即探测。
                need_probe = (
                    create_from_start
                    or entry["tailer"] is None
                    or (now_mono - entry.get("last_probe", 0.0)) >= 4.0
                )
                if need_probe:
                    entry["last_probe"] = now_mono
                    resolved = self._resolve_log_path(project_dir, entry["pattern"])
                    if resolved != entry["resolved"]:
                        entry["resolved"] = resolved
                        # 运行期间新出现或轮转切换出的日志文件属于本次运行，必须从头读取，
                        # 避免 4s 探测节流窗口内漏掉早期错误或完成标记。
                        entry["tailer"] = FileTailer(resolved, start_at_end=False) if resolved else None
                if entry["tailer"] is not None:
                    new_lines = entry["tailer"].read_new()
                    if new_lines:
                        watcher.feed_text("\n".join(new_lines), count_activity=count_activity)
                        if stream_extra_logs:
                            fname = entry["resolved"].name if entry["resolved"] is not None else "log_file"
                            for line in new_lines:
                                self.bus.emit(
                                    {
                                        "project": key,
                                        "run_id": run.run_id,
                                        "kind": "log",
                                        "level": self._level_for_line(line),
                                        "message": line[:2000],
                                        "data": {"source": "log_file", "file": fname},
                                    }
                                )

        def window_seen_now():
            return bool(window_keywords) and self._window_titles_contain(window_keywords)

        def check_window_absent():
            # YukinoChan-style debounce: the game window appeared once during this
            # run and has now been continuously absent for window_absent_sec.
            nonlocal window_absent_since
            if not window_keywords:
                return False
            if window_seen_now():
                run.window_seen = True
                window_absent_since = None
                return False
            if not run.window_seen:
                return False
            if window_absent_since is None:
                window_absent_since = time.monotonic()
                return False
            return time.monotonic() - window_absent_since >= window_absent_sec

        def grace_then_kill(seconds, message, level="warn"):
            # wait before killing but keep draining logs/events so the GUI stays live
            if seconds > 0:
                self._emit(key, "status", message, level=level)
                deadline = time.monotonic() + seconds
                while run.alive and not run.stopped and time.monotonic() < deadline:
                    time.sleep(0.5)
                    drain()
            if run.alive:
                self.kill_tree(run.process)

        try:
            while run.alive:
                drained = 0
                try:
                    event = q.get(timeout=1.0)
                    watcher.feed(event)
                    drained += 1
                except queue.Empty:
                    pass
                while drained < 500:
                    try:
                        watcher.feed(q.get_nowait())
                        drained += 1
                    except queue.Empty:
                        break
                iterations += 1
                drain()
                if run.stopped:
                    self.kill_tree(run.process)
                    if run.children:
                        ProcessCleaner.kill_tracked_children(run.children)
                    break
                if iterations <= 30 or iterations % 5 == 0:
                    self._track_children(run)

                if window_finish and check_window_absent():
                    run.finished_by_pattern = True
                    watcher.finish_hit = True
                    self._emit(
                        key,
                        "status",
                        "game window gone for {0:.0f}s, treating run as finished".format(window_absent_sec),
                    )
                    win_delay = as_float(
                        spec.get("stop_on_finish_delay_sec", 5),
                        5.0,
                        low=0,
                        what="{0}.stop_on_finish_delay_sec".format(key),
                    )
                    grace_then_kill(
                        win_delay,
                        "waiting {0:.0f}s before stopping (window finished)".format(win_delay),
                    )
                    break
                if spec.get("stop_on_error") and watcher.error_messages and run.alive:
                    delay = as_float(
                        spec.get("stop_on_error_delay_sec", 10),
                        10.0,
                        low=0,
                        what="{0}.stop_on_error_delay_sec".format(key),
                    )
                    grace_then_kill(delay, "error pattern detected, waiting {0:.0f}s before stopping".format(delay))
                    break
                if spec.get("stop_on_finish") and watcher.finish_hit and run.alive:
                    run.finished_by_pattern = True
                    delay = as_float(
                        spec.get("stop_on_finish_delay_sec", 5),
                        5.0,
                        low=0,
                        what="{0}.stop_on_finish_delay_sec".format(key),
                    )
                    grace_then_kill(delay, "finish marker detected, waiting {0:.0f}s before stopping".format(delay))
                    break
                hang_seconds = watcher.hang_seconds()
                if (
                    not hang_warned
                    and run.alive
                    and hang_timeout > 0
                    and hang_seconds >= hang_timeout * 5.0 / 6.0
                    and hang_seconds < hang_timeout
                ):
                    hang_warned = True
                    self._emit(
                        key,
                        "hang",
                        "no activity for {0:.0f}s (warning threshold {1:.0f}s), capturing screenshot".format(
                            hang_seconds, hang_timeout * 5.0 / 6.0
                        ),
                        level="warn",
                    )
                    report.take_screenshot(
                        config.PROJECT_LOGS / "{0}_{1}_hangwarn.png".format(config.safe_fs_slug(key), run.run_id)
                    )
                if hang_timeout > 0 and hang_seconds > hang_timeout:
                    run.hanging = True
                    self._emit(key, "hang", "no activity for {0}s, killing process tree".format(int(hang_seconds)), level="error")
                    report.take_screenshot(
                        config.PROJECT_LOGS / "{0}_{1}_hang.png".format(config.safe_fs_slug(key), run.run_id)
                    )
                    self.kill_tree(run.process)
                    if run.children:
                        ProcessCleaner.kill_tracked_children(run.children)
                    break
            try:
                run.exit_code = run.process.wait(timeout=30)
            except Exception:
                self.kill_tree(run.process)
                if run.children:
                    ProcessCleaner.kill_tracked_children(run.children)
                try:
                    run.exit_code = run.process.poll()
                except Exception:
                    run.exit_code = None
        finally:
            self.bus.unsubscribe(q)

        time.sleep(0.5)
        # R08: 最终判定前排空本任务暂存到磁盘的 spool 事件（如断连期间落盘的完成/错误信号）
        self._drain_spools([key])
        for event in self.bus.project_events(key, run.run_id):
            watcher.feed(event)
        drain(count_activity=False, create_from_start=True)

        # launcher fast-exit protection (YukinoChan): the process exited but the
        # game window it launched is still up -> wait for the window to close
        # before judging the result, so a fast-exiting launcher is not a failure.
        if (
            window_keywords
            and run.window_seen
            and not run.stopped
            and not run.hanging
            and window_seen_now()
        ):
            self._emit(key, "status", "process exited but game window is still up, waiting for it to close", level="warn")
            wait_deadline = time.monotonic() + as_float(
                spec.get("window_exit_wait_sec", hang_timeout or 1800),
                hang_timeout or 1800,
                low=0,
                what="{0}.window_exit_wait_sec".format(key),
            )
            absent_since = None
            while time.monotonic() < wait_deadline:
                if run.stopped or (run.from_chain and self._chain_stop.is_set()):
                    self._emit(key, "status", "stop requested while waiting for game window to close", level="warn")
                    break
                time.sleep(1.0)
                drain(count_activity=False)
                if window_seen_now():
                    absent_since = None
                    continue
                if absent_since is None:
                    absent_since = time.monotonic()
                elif time.monotonic() - absent_since >= window_absent_sec:
                    watcher.finish_hit = True
                    if window_finish:
                        run.finished_by_pattern = True
                    self._emit(key, "status", "game window closed, resuming result judgment")
                    break
            drain(count_activity=False, create_from_start=True)

        run.finished_at = time.time()
        runtime = (run.finished_at - run.started_at) if run.started_at else None
        if run.finished_by_pattern:
            run.exit_code = 0
        run.status = watcher.classify(
            run.exit_code,
            stopped=run.stopped and not run.finished_by_pattern,
            hang=run.hanging,
            require_finish=bool(spec.get("require_finish", False)),
            min_runtime_sec=as_float(
                spec.get("min_runtime_sec", 0),
                0.0,
                low=0,
                what="{0}.min_runtime_sec".format(key),
            ),
            runtime=runtime,
            allow_nonzero_on_finish=bool(spec.get("allow_nonzero_on_finish", False)),
        )
        run.last_message = (watcher.error_text(500) or "").replace("\n", " ")[:500]
        if run.status in ("success", "success_unverified"):
            try:
                from . import completion

                completion.mark_task_success(key, spec=spec, task_entry=run.task_entry)
            except Exception as exc:
                logging.getLogger("afk.supervisor").warning(
                    "failed to mark task success for %s: %s", key, exc
                )
        self._emit(
            key,
            "result",
            "run finished: {0} (exit={1}, {2:.0f}s)".format(run.status, run.exit_code, runtime or 0),
            level="info" if run.status in ("success", "success_unverified") else "error",
            data={
                "status": run.status,
                "exit_code": run.exit_code,
                "attempt": run.attempt,
                "fail_reason": watcher.fail_reason,
                "warn_count": watcher.warn_count(),
            },
        )
        self._record_duration(key, run, runtime)
        self._cleanup_processes(run)
        emu_cfg = ((self.settings.get("pre_run") or {}).get("emulator") or {})
        if run.managed_emulator and emu_cfg.get("close_after_run", True):
            other_emu = self._other_active_emulator_run(run)
            if other_emu is not None:
                # 另有活跃任务仍在使用同一受管模拟器：将收尾关闭职责移交给对方，避免提前关掉模拟器
                if not other_emu.managed_emulator:
                    other_emu.managed_emulator = True
                    other_emu.managed_main = bool(other_emu.managed_main or run.managed_main)
                self._emit(
                    key,
                    "status",
                    "skipping emulator shutdown: {0} is still using the emulator".format(other_emu.key),
                )
            else:
                from .emulator import MuMuController

                try:
                    MuMuController(self.bus, self.settings).stop(close_main=run.managed_main)
                except Exception as exc:
                    self._emit(key, "error", "emulator shutdown failed: {0}".format(exc), level="warn")

        try:
            out = configsync.sync_out(spec.get("_base_project") or key, spec)
            if out:
                self._emit(key, "config", "; ".join(out))
        except Exception as exc:
            logging.getLogger("afk.supervisor").warning("config sync-out failed for %s: %s", key, exc)

        if watcher.warn_count():
            self._emit(
                key,
                "warn",
                "completed with {0} task-level warning(s), first: {1}".format(
                    watcher.warn_count(), watcher.warn_messages[0][:300]
                ),
                level="warn",
                data={"warnings": watcher.warn_messages[-20:]},
            )
            if spec.get("report_on_warn") and run.status == "success":
                report_dir = self._make_report(key, "completed with warnings", run, watcher, None)
                run.report_dir = str(report_dir)
                self._emit(key, "report", "warning report saved: {0}".format(report_dir), level="warn")

        if run.status in ("failed", "hang") and not run.stopped and self.repair is not None:
            error_text = watcher.error_text()
            try:
                outcome = self.repair.handle_failure(key, run, error_text)
            except Exception as exc:
                outcome = {"fixed": False, "attempts": [], "reason": "repair engine error: {0}".format(exc)}
            max_retry = as_int(
                spec.get("retry", 0), 0, low=0, what="{0}.retry".format(key)
            )
            in_chain = run.from_chain and self.chain_status == "running"
            chain_budget = (not in_chain) or self._chain_attempts.get(key, 0) < self._chain_max_attempts
            if outcome.get("fixed") and run.attempt <= max_retry and chain_budget:
                # the in-process retry also spends the chain-wide launch budget,
                # so max_attempts_per_project holds no matter which layer retries
                if in_chain:
                    self._chain_attempts[key] = self._chain_attempts.get(key, 0) + 1
                self._emit(key, "repair", "repair reported success, retrying ({0}/{1})".format(run.attempt, max_retry))
                self._persist()
                retry_delay = as_float(
                    (self.settings.get("repair") or {}).get("retry_delay_sec", 5),
                    5.0,
                    low=0,
                    what="repair.retry_delay_sec",
                )
                delay_end = time.monotonic() + retry_delay
                while time.monotonic() < delay_end:
                    if run.stopped or (run.from_chain and (self._chain_stop.is_set() or self._chain_paused.is_set())):
                        break
                    time.sleep(min(0.2, max(0.0, delay_end - time.monotonic())))
                if run.stopped or (run.from_chain and (self._chain_stop.is_set() or self._chain_paused.is_set())):
                    self._emit(key, "repair", "retry cancelled by stop/pause request", level="warn")
                    run.finished_event.set()
                    self._persist()
                    return
                try:
                    run.next_run = self.start_project(
                        key,
                        attempt=run.attempt + 1,
                        task_entry=run.task_entry,
                        from_chain=run.from_chain,
                    )
                finally:
                    run.finished_event.set()
                return
            reason = "unrecoverable failure: {0}".format(outcome.get("reason", "unknown"))
            report_dir = self._make_report(key, reason, run, watcher, outcome.get("attempts"))
            run.report_dir = str(report_dir)
            self._emit(key, "report", "error report saved: {0}".format(report_dir), level="error")

        if run.status == "success":
            self.notifier.send_async(
                "Game-AFK-OneDragon: {0} 完成".format(key),
                "{0} 任务完成 (尝试 {1})".format(key, run.attempt),
                key="success_" + key,
            )
        elif run.status in ("failed", "hang"):
            self.notifier.send_async(
                "Game-AFK-OneDragon: {0} 失败".format(key),
                run.last_message or "任务失败，请查看错误报告",
                key="fail_" + key + "_" + str(run.exit_code),
            )

        run.finished_event.set()
        self._persist()

    def _other_active_emulator_run(self, exclude_run):
        """检查是否还有其他处于活跃/启动中的任务依赖受管模拟器。"""
        with self._lock:
            runs_snapshot = list(self.runs.values())
        for other in runs_snapshot:
            if other is exclude_run:
                continue
            if not (other.spec or {}).get("manage_emulator"):
                continue
            if is_run_busy(other):
                return other
        return None

    def _abandon_emulator(self, controller, run, key):
        """启动阶段就失败时，把「我们刚拉起来的模拟器」关掉。

        真实事故：`ensure_running()` 把模拟器启动起来但没 ready（或 adb 连不上）
        时，`start_project` 直接失败返回，没人执行收尾里的
        `MuMuController.stop()`——模拟器就这么挂在后台。下一次启动它会走
        「已在运行」那条分支，重试轮里反复出现 adb 10061 的报错，用户看到的就是
        「模拟器启动一直报错」。这里按收尾同样的条件（我们启动的 + close_after_run）
        补上关闭动作。
        """
        if not run.managed_emulator:
            return
        emu_cfg = (self.settings.get("pre_run") or {}).get("emulator") or {}
        if not emu_cfg.get("close_after_run", True):
            return
        other_emu = self._other_active_emulator_run(run)
        if other_emu is not None:
            if not other_emu.managed_emulator:
                other_emu.managed_emulator = True
                other_emu.managed_main = bool(other_emu.managed_main or run.managed_main)
            self._emit(
                key,
                "status",
                "skipping emulator shutdown: {0} is still using the emulator".format(other_emu.key),
            )
            return
        try:
            controller.stop(close_main=run.managed_main)
        except Exception as exc:
            self._emit(key, "error", "emulator shutdown failed: {0}".format(exc), level="warn")

    def _make_report(self, key, reason, run, watcher, repair_attempts):
        error_text = watcher.error_text() if watcher else ""
        signature = report.error_signature(error_text or reason)
        # 历史写法是 `float(settings.get("report_dedupe_hours", 20) or 0)`：
        # 写成 "20" 能过，写成 "二十" 就抛，而这里在 _make_report 里——异常会
        # 让「生成失败报告」这一步整个失败，最需要线索的时候恰好没有报告。
        raw_hours = self.settings.get("report_dedupe_hours", 20)
        hours = 0.0 if not raw_hours else as_float(
            raw_hours, 20.0, low=0, what="report_dedupe_hours"
        )
        recent = report.find_recent(signature, hours) if hours > 0 else None
        if recent:
            self._emit(key, "report", "same error signature within {0:.0f}h, reusing report: {1}".format(hours, recent), level="warn")
            return recent
        return str(report.create_report(key, reason, run, watcher, self.bus, repair_attempts))

    def _track_children(self, run):
        if not run.process or run.process.poll() is not None:
            return
        try:
            parent = psutil.Process(run.process.pid)
            for child in parent.children(recursive=True):
                try:
                    run.children.add((child.pid, child.create_time()))
                except (psutil.Error, OSError):
                    continue
        except Exception as exc:
            # 记不到子进程 → 项目退出后这些进程不会被清理，下一次链会撞上
            # 「上一次的残留还在跑」。这里必须留痕，否则现场只剩「莫名占用」。
            logging.getLogger("afk.supervisor").debug(
                "track children of %s failed: %s: %s", run.key, type(exc).__name__, exc)

    def _active_other_pids(self, exclude_run):
        """收集当前其他在跑任务的进程树 PID，避免 cleanup_processes 跨项目误杀。"""
        from .process_cleanup import ProcessCleaner

        return ProcessCleaner.active_other_pids(self.runs, exclude_run)

    def _cleanup_processes(self, run):
        from .process_cleanup import ProcessCleaner

        return ProcessCleaner.cleanup_run_processes(run, self.runs, emit_fn=self._emit)

    def kill_tree(self, process):
        from .process_cleanup import ProcessCleaner

        return ProcessCleaner.kill_tree(process)

    def _window_titles_contain(self, keywords):
        """Match visible top-level window titles against keywords (case-insensitive)."""
        from .process_cleanup import ProcessCleaner

        return ProcessCleaner.window_titles_contain(keywords)

    def _record_duration(self, key, run, runtime):
        if runtime is None or runtime <= 0:
            return
        try:
            entry = {
                "ts": time.time(),
                "project": key,
                "run_id": run.run_id,
                "attempt": run.attempt,
                "status": run.status,
                "runtime_sec": round(float(runtime), 1),
            }
            config.DURATIONS_FILE.parent.mkdir(parents=True, exist_ok=True)
            with config.DURATIONS_LOCK:
                with open(config.DURATIONS_FILE, "a", encoding="utf-8") as f:
                    f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except Exception as exc:
            logging.getLogger("afk.supervisor").warning("failed to record run duration: %s", exc)

    def stop_chain_soon(self):
        """Soft stop (YukinoChan-style): running projects finish on their own,
        no new groups are started. Contrast with stop_all which kills everything."""
        self._chain_soft.set()
        self._emit(
            "core",
            "chain",
            "soft stop requested: running projects will finish, no new groups will start",
            level="warn",
        )

    def stop_project(self, key):
        with self._lock:
            run = self.runs.get(key)
        if run is None:
            return False
        if not run.alive and run.finished_event.is_set():
            return False
        run.stopped = True
        self._emit(key, "status", "stop requested", level="warn")
        if run.process is not None:
            self.kill_tree(run.process)
        if run.children:
            ProcessCleaner.kill_tracked_children(run.children)
        return True

    def pause_chain(self):
        """暂停任务链：立即停止当前正在运行的任务，但保留链进度与队列，不退出。"""
        chain_alive = self._chain_thread is not None and self._chain_thread.is_alive()
        if self.chain_status != "running" and not chain_alive:
            return False
        if self._chain_paused.is_set():
            return True
        with self._lock:
            self._chain_pause_seq += 1
        self._chain_paused.set()
        self._chain_resume.clear()
        self.chain_status = "paused"
        stopped = 0
        for key in list(self.runs.keys()):
            if self.stop_project(key):
                stopped += 1
        self._emit(
            "core",
            "chain",
            "chain paused: stopped {0} current task(s), waiting to resume".format(stopped),
            level="warn",
        )
        self._persist()
        return True

    def resume_chain(self):
        """从暂停态恢复任务链继续运行。"""
        if not self._chain_paused.is_set() and self.chain_status != "paused":
            return False
        self._chain_paused.clear()
        self.chain_status = "running"
        self._chain_resume.set()
        self._emit("core", "chain", "chain resumed", level="info")
        self._persist()
        return True

    def _wait_if_paused(self):
        """若链处于暂停态则阻塞等待恢复或全部停止；返回是否曾暂停。"""
        if not self._chain_paused.is_set():
            return False
        while self._chain_paused.is_set() and not self._chain_stop.is_set():
            self._chain_resume.wait(0.2)
        return True

    def stop_all(self):
        """停掉挂机链与所有在跑的项目；返回真正停掉的项目数。

        历史缺陷：这里无条件把 chain_status 写成 "stopped" 并落盘。空闲时点
        「全部停止」（或关窗口走 _quit）会把界面上的「空闲」改成一个从没发生
        过的「已停止」，state.json 里也留下 stopped，下次开窗读回来还是「已
        停止」——用户以为上次是异常中断的。而且整个过程一条日志都没有，点了
        看不出任何反应。
        """
        chain_work = self.chain_status in ("running", "paused") or (
            self._chain_thread is not None and self._chain_thread.is_alive()
        )
        alive = [
            key
            for key, run in self.runs.items()
            if run.alive or not run.finished_event.is_set()
        ]
        pending_action = self._post_action_timer is not None
        if not chain_work and not alive and not pending_action:
            # 什么都不用做，但也别让这次点击彻底无声（否则用户会连点）。
            self._emit("core", "status", "stop all: nothing running", level="info")
            return 0
        # 计划中的关机/睡眠/退出也要一起取消——只取消挂起的定时任务时不必
        # 把链状态写成 stopped（链早就正常结束了）。
        if pending_action:
            self.cancel_post_action()
        if not chain_work and not alive:
            return 0
        self._chain_stop.set()
        self._chain_paused.clear()
        self._chain_resume.set()
        self.chain_status = "stopped"
        stopped = 0
        for key in list(self.runs.keys()):
            if self.stop_project(key):
                stopped += 1
        self._emit(
            "core",
            "status",
            "stop all: {0} project(s) stopping".format(stopped),
            level="warn",
        )
        self._persist()
        return stopped

    def run_startup_updates(self):
        """Update all projects once, right after Auto-AFK starts
        (pre_run.enabled + pre_run.at_startup + pre_run.update_projects).
        The chain's own pre-run skips project updates when this has run."""
        pre_run = self.settings.get("pre_run") or {}
        if not pre_run.get("enabled", True):
            return False
        if not pre_run.get("at_startup", True):
            return False
        if not pre_run.get("update_projects", True):
            return False
        if self.startup_update_started:
            return True
        self.startup_update_started = True

        def _worker():
            try:
                from .updater import Updater

                self._emit("core", "chain", "startup updates: updating all projects")
                Updater(self.bus, self.settings).update_all_projects(
                    should_stop=self._chain_stop.is_set
                )
                self._emit("core", "chain", "startup updates finished")
            except Exception as exc:
                self._emit("core", "chain", "startup updates failed: {0}".format(exc), level="error")
            finally:
                self.startup_update_done.set()

        threading.Thread(target=_worker, daemon=True, name="afk-startup-update").start()
        return True

    def run_chain(self, group_ids=None, on_finish=None, profile_id=None):
        if os.environ.get("AFK_DRY_RUN") == "1":
            self._emit("core", "chain", "dry run: chain start skipped (AFK_DRY_RUN=1)", level="warn")
            return True
        with self._lock:
            if self._chain_thread is not None and self._chain_thread.is_alive():
                already_running = True
            else:
                already_running = False
                self._chain_stop.clear()
                self._chain_soft.clear()
                self._chain_paused.clear()
                self._chain_resume.set()
                self._chain_thread = threading.Thread(
                    target=self._chain_worker,
                    args=(group_ids, on_finish, profile_id),
                    daemon=True,
                    name="afk-chain",
                )
                self._chain_thread.start()
        if already_running:
            self._emit("core", "status", "chain already running", level="warn")
            return False
        return True

    def _chain_plan(self, groups, chain_order, only_keys=None, parallel_blocks=None, skip_keys=None):
        """Build the executable step list for one round.

        only_keys=None -> every enabled member (first round); otherwise only the
        listed keys, so a retry round touches exactly the projects that failed.
        skip_keys -> keys to omit (e.g. tasks already completed today).

        每步是 ``{"group": 组, "members": [...], "parallel": bool}``。默认沿用
        分组自己的 ``parallel``；``chain.parallel_blocks``（总览里点「并行」
        连起来的相邻卡片）会在建好步骤后把相邻步骤合成一步并强制并行。
        """
        skip_set = set(skip_keys or ())
        steps = []
        if self._task_mode:
            allowed = None
            if self._bg_filter:
                allowed = {m for g in groups for m in (g.get("members") or [])}
            source_tasks = (
                list(self._active_tasks)
                if self._active_tasks
                else normalize_chain_tasks(self.settings, self.registry)
            )
            for task in source_tasks:
                tid, base = task["id"], task["project"]
                if not task.get("enabled", True):
                    continue
                if not scripts.is_script_project(base) and not self._projects().get(base, {}).get("enabled", True):
                    continue
                if allowed is not None and base not in allowed:
                    continue
                if only_keys is not None and tid not in only_keys:
                    continue
                if tid in skip_set:
                    continue
                steps.append({"group": {"id": tid}, "members": [tid], "parallel": False, "merged": False})
            if parallel_blocks:
                active_members = {m for s in steps for m in s.get("members", [])}
                effective_blocks = (
                    [b for b in parallel_blocks if all(str(k) in active_members for k in (b or []))]
                    if (only_keys is not None or skip_set)
                    else parallel_blocks
                )
                steps = merge_parallel_blocks(
                    steps,
                    effective_blocks,
                    warn=lambda text: self._emit("core", "chain", text, level="warn"),
                )
            return steps
        for group in groups:
            members = [
                m
                for m in group.get("members", [])
                if self._projects().get(m, {}).get("enabled", True)
                and (only_keys is None or m in only_keys)
                and m not in skip_set
            ]
            if not members:
                continue
            if chain_order:
                members = apply_chain_order(members, chain_order)
            steps.append(
                {
                    "group": group,
                    "members": members,
                    "parallel": bool(group.get("parallel", True)),
                    "merged": False,
                }
            )
        if parallel_blocks:
            active_members = {m for s in steps for m in s.get("members", [])}
            effective_blocks = (
                [b for b in parallel_blocks if all(str(k) in active_members for k in (b or []))]
                if (only_keys is not None or skip_set)
                else parallel_blocks
            )
            merged = merge_parallel_blocks(
                steps,
                effective_blocks,
                warn=lambda text: self._emit("core", "chain", text, level="warn"),
            )
            # 合并会把原本分属不同分组的项目塞进同一步，顺序也可能和分组表
            # 不同；重排 members 让 chain.order 仍然生效。
            for step in merged:
                if step.get("merged") and chain_order:
                    step["members"] = apply_chain_order(step["members"], chain_order)
            return merged
        return steps

    def _writable_config_targets(self, member):
        """解析该任务运行期间会写入的项目内共享配置文件集合，用于阻止并发写冲突（如双开三月七共用 userdata/config.yaml）。"""
        targets = set()
        try:
            base_key, spec = self.resolve_task_spec(member, self._task_map.get(member))
            if not spec or spec.get("launch_type") == "script":
                return targets
            project = config.project_dir(spec)
            for entry in spec.get("sync_files", []) or []:
                raw = str((entry or {}).get("path") or "").strip()
                if raw:
                    if os.name != "nt" and ":" not in raw:
                        raw = raw.replace("\\", "/")
                    p = Path(raw)
                    full = p if p.is_absolute() else (project / p)
                    targets.add(str(full.resolve(strict=False)).lower())
            if base_key == "MAA" or str(spec.get("template") or "") == "MAA":
                for fname in ("gui.new.json", "gui.json"):
                    targets.add(str((project / "config" / fname).resolve(strict=False)).lower())
            emu_cfg = (self.settings.get("pre_run") or {}).get("emulator") or {}
            if spec.get("manage_emulator") and bool(emu_cfg.get("manage", True)):
                vmindex = str(emu_cfg.get("vmindex", 0)).strip() or "0"
                targets.add("emulator:mumu:{0}".format(vmindex))
        except Exception:
            pass
        return targets

    def _split_conflict_free_waves(self, members):
        """将并行成员拆分为无共享写配置冲突的波次；互不冲突的成员仍保持真正并行。"""
        waves = []
        wave_targets = []
        for m in members:
            m_targets = self._writable_config_targets(m)
            placed = False
            for idx, existing_targets in enumerate(wave_targets):
                if not (m_targets & existing_targets):
                    waves[idx].append(m)
                    existing_targets.update(m_targets)
                    placed = True
                    break
            if not placed:
                waves.append([m])
                wave_targets.append(set(m_targets))
        return waves

    def _wait_runs_settled(self, members, timeout=180.0):
        """等待指定成员的监控线程完成收尾（finished_event 置位），并在收到全部停止信号时立即退出。"""
        deadline = time.monotonic() + max(0.0, float(timeout))
        while time.monotonic() < deadline:
            if self._chain_stop.is_set():
                return False
            with self._lock:
                runs = [self.runs.get(m) for m in (members or ())]
            if all(r is None or r.finished_event.is_set() for r in runs):
                return True
            time.sleep(0.1)
        return False

    def _launch_and_wait(self, members, parallel):
        """Launch the members and block until they settle (or the chain stops).

        返回 True 表示因暂停信号提前退出，False 表示正常完成或因停止信号退出。
        """
        with self._lock:
            start_pause_seq = self._chain_pause_seq
        if parallel and len(members) > 1:
            waves = self._split_conflict_free_waves(members)
            if len(waves) > 1:
                self._emit(
                    "core",
                    "chain",
                    "shared writable config conflict detected; serializing waves: {0}".format(waves),
                    level="warn",
                )
        else:
            waves = [list(members)] if parallel else [[m] for m in members]

        for wave in waves:
            if self._chain_stop.is_set():
                return False
            if self._chain_paused.is_set() or self._chain_pause_seq != start_pause_seq:
                return True
            if not parallel and self._chain_soft.is_set():
                return False
            launched = []
            for member in wave:
                if self._chain_stop.is_set():
                    return False
                if self._chain_paused.is_set() or self._chain_pause_seq != start_pause_seq:
                    return True
                self._chain_attempts[member] = self._chain_attempts.get(member, 0) + 1
                started = self.start_project(
                    member,
                    attempt=self._chain_attempts.get(member, 1),
                    task_entry=self._task_map.get(member),
                    from_chain=True,
                )
                if started is not None:
                    launched.append(member)
            if not launched:
                continue
            while True:
                if self._chain_stop.is_set():
                    return False
                if self._chain_paused.is_set() or self._chain_pause_seq != start_pause_seq:
                    return True
                with self._lock:
                    runs = [self.runs.get(m) for m in launched]
                # 等待当前波次成员彻底结束（含进程内自动修复重试与错误报告生成，避免与链重试轮竞态）
                if all(r is None or (r.terminal and r.finished_event.is_set()) for r in runs):
                    break
                time.sleep(0.2)
        return False

    def _chain_worker(self, group_ids, on_finish, profile_id=None):
        """顶层异常兜底，确保任务链线程异常退出时不会永久滞留在 running 状态。"""
        try:
            self._chain_worker_impl(group_ids, on_finish, profile_id=profile_id)
        except Exception as exc:
            logging.getLogger("afk.supervisor").exception("chain worker crashed: %s", exc)
            self._active_step_members = []
            if self.chain_status in ("running", "paused"):
                self.chain_status = "failed"
            try:
                self._emit("core", "chain", "chain worker crashed: {0}".format(exc), level="error")
            except Exception:
                pass
            try:
                self._persist()
            except Exception:
                pass
            if on_finish:
                try:
                    on_finish(self.chain_status)
                except Exception as cb_exc:
                    logging.getLogger("afk.supervisor").warning("on_finish callback failed: %s", cb_exc)

    def _chain_worker_impl(self, group_ids, on_finish, profile_id=None):
        from . import project_ops

        resolved_pid, profile_data = project_ops.resolve_chain_profile(
            self.settings, self.registry, profile_id=profile_id
        )
        chain_started_at = time.time()
        self._active_chain_profile = resolved_pid
        profile_name = profile_data.get("name") or resolved_pid
        groups = self._groups()
        if group_ids:
            groups = [g for g in groups if g.get("id") in group_ids]
        self.chain_status = "running"
        self._emit(
            "core",
            "chain",
            "chain started (配置: {0}): {1}".format(profile_name, [g.get("id") for g in groups]),
        )
        self._persist()
        self.cleanup_orphans()
        if self.repair is not None and hasattr(self.repair, "reset"):
            self.repair.reset()

        pre_run = self.settings.get("pre_run") or {}
        if pre_run.get("enabled", True):
            from .updater import Updater

            updater = Updater(self.bus, self.settings)
            self._emit("core", "chain", "pre-run updates started")
            if pre_run.get("update_emulator", True):
                from .emulator import MuMuController

                MuMuController(self.bus, self.settings).update_check()
            if self.startup_update_started and pre_run.get("at_startup", True):
                # projects were already updated right after startup; just wait
                # for that run to finish instead of updating everything again
                self._emit("core", "chain", "projects updated at startup, waiting for it to finish")
                while not self.startup_update_done.wait(timeout=2.0):
                    if self._chain_stop.is_set():
                        break
            elif pre_run.get("update_projects", True) and not self._chain_stop.is_set():
                updater.update_all_projects(should_stop=self._chain_stop.is_set)
            self._emit("core", "chain", "pre-run updates finished")
            if self._chain_stop.is_set():
                self.chain_status = "stopped"
                self._persist()
                if on_finish:
                    try:
                        on_finish(self.chain_status)
                    except Exception as exc:
                        logging.getLogger("afk.supervisor").warning("on_finish callback failed: %s", exc)
                return
        chain_cfg = self.settings.get("chain") or {}
        has_profiles = isinstance(chain_cfg.get("profiles"), dict) and bool(chain_cfg.get("profiles"))
        if has_profiles or profile_id:
            chain_order = list(profile_data.get("order") or [])
            parallel_blocks = [list(b) for b in (profile_data.get("parallel_blocks") or [])]
        else:
            # chain.order 写成 3 时旧代码直接 TypeError（'int' object is not iterable），
            # 整条链起不来；写成 "A,B" 则迭代出字符列表，一个项目都匹配不上。
            raw_order = chain_cfg.get("order")
            chain_order = as_str_list(raw_order, what="chain.order")
            if raw_order is not None and not isinstance(raw_order, (list, tuple)):
                self._emit(
                    "core",
                    "chain",
                    "chain.order 不是列表（读到 {0}：{1!r}），已按 {2} 处理".format(
                        type(raw_order).__name__, raw_order, chain_order or "默认顺序"
                    ),
                    level="warn",
                )
            # 总览里点「并行」把相邻卡片连起来后写在这里，形如 [["A","B"],["C","D"]]；
            # 每一块里的项目会合并成「同时启动、一起等完」的一步。
            raw_blocks = chain_cfg.get("parallel_blocks")
            parallel_blocks = as_str_groups(raw_blocks, what="chain.parallel_blocks")
            if raw_blocks is not None and not isinstance(raw_blocks, list):
                self._emit(
                    "core",
                    "chain",
                    "chain.parallel_blocks 不是列表（读到 {0}），已忽略".format(
                        type(raw_blocks).__name__
                    ),
                    level="warn",
                )

        # A failing project no longer aborts the whole chain: it is skipped so the
        # remaining projects still run, and retried once every project has had its
        # turn. Each project is launched at most max_attempts_per_project times in
        # total across all rounds (the accounting is on launches, not on the
        # in-process retry counter, which stays independent).
        continue_on_failure = bool(chain_cfg.get("continue_on_failure", True))
        retry_failed_at_end = bool(chain_cfg.get("retry_failed_at_end", True))
        skip_completed_today = bool(chain_cfg.get("skip_completed_today", True))
        cap = as_int(
            chain_cfg.get("max_attempts_per_project", 3),
            3,
            low=1,
            what="chain.max_attempts_per_project",
        )
        self._chain_attempts = {}
        self._chain_max_attempts = cap
        # 任务模式：按选定配置的 tasks 跑（同项目可多条、各用各的配置）；
        # 若该配置明确存在且为空列表，直接提示并结束，避免误跑全部分组。
        if has_profiles or profile_id:
            tasks = [dict(t) for t in (profile_data.get("tasks") or [])]
        else:
            tasks = normalize_chain_tasks(self.settings, self.registry, profile_id=resolved_pid)
            if not tasks and profile_data.get("tasks"):
                tasks = [dict(t) for t in (profile_data.get("tasks") or [])]
        if (has_profiles or profile_id) and not [t for t in tasks if t.get("enabled", True)]:
            self._emit("core", "chain", "运行顺序配置「{0}」里没有启用的任务".format(profile_name), level="warn")
            self.chain_status = "idle"
            self._chain_queue = []
            self._active_step_members = []
            self._task_map = {}
            self._active_tasks = []
            self._persist()
            if on_finish:
                try:
                    on_finish(self.chain_status)
                except Exception as exc:
                    logging.getLogger("afk.supervisor").warning("on_finish callback failed: %s", exc)
            return
        self._task_mode = bool(tasks)
        self._active_tasks = list(tasks)
        self._task_map = {t["id"]: t for t in tasks}
        self._bg_filter = bool(group_ids)
        if self._task_mode:
            chain_order = [t["id"] for t in tasks]
        self._chain_queue = []
        self._active_step_members = []

        from . import completion

        def _comp_key(tid):
            entry = self._task_map.get(tid)
            _, sp = self.resolve_task_spec(tid, entry)
            return completion.task_completion_key(tid, spec=sp, task_entry=entry)

        done_today = completion.completed_tasks_today() if skip_completed_today else set()
        skipped_today = []
        round_planned_order = []
        overall_ok = True
        aborted = False
        failed_keys = []
        for round_index in range(1, cap + 1):
            if self._chain_stop.is_set() or self._chain_soft.is_set():
                break
            if round_index == 1:
                all_planned = [
                    m
                    for step in self._chain_plan(groups, chain_order, None, parallel_blocks)
                    for m in (step.get("members") or [])
                ]
                round_planned_order = list(all_planned)
                if done_today:
                    skipped_today = [m for m in all_planned if _comp_key(m) in done_today]
                    if skipped_today:
                        self._emit(
                            "core",
                            "chain",
                            "skipping task(s) already completed today: {0}".format(skipped_today),
                        )
                plan = self._chain_plan(
                    groups, chain_order, None, parallel_blocks, skip_keys=skipped_today
                )
                self._chain_queue = [m for step in plan for m in (step.get("members") or [])]
            else:
                if not retry_failed_at_end:
                    break
                if skip_completed_today:
                    done_now = completion.completed_tasks_today()
                    failed_keys = [
                        k
                        for k in failed_keys
                        if _comp_key(k) not in done_now
                        and not (
                            self.runs.get(k) is not None
                            and self.runs[k].status in ("success", "success_unverified")
                        )
                    ]
                if not failed_keys:
                    break
                plan = self._chain_plan(groups, chain_order, failed_keys, parallel_blocks)
                if not plan:
                    break
                self._emit(
                    "core",
                    "chain",
                    "retry round {0}/{1}: re-running the project(s) that failed: {2}".format(
                        round_index - 1, cap - 1, failed_keys
                    ),
                )
            if not plan:
                break
            round_failed = []
            for step in plan:
                group = step.get("group") or {}
                members = step.get("members") or []
                if self._chain_stop.is_set() or self._chain_soft.is_set() or aborted:
                    break
                runnable = [m for m in members if self._chain_attempts.get(m, 0) < cap]
                capped = [m for m in members if m not in runnable]
                if capped:
                    round_failed.extend(capped)
                    self._emit(
                        "core",
                        "chain",
                        "attempt cap reached ({0} run(s) each), not retrying: {1}".format(cap, capped),
                        level="warn",
                    )
                if not runnable:
                    continue
                parallel = bool(step.get("parallel", True))
                label = group.get("id") or "并行块"
                pending_members = list(runnable)
                while pending_members:
                    self._wait_if_paused()
                    if self._chain_stop.is_set() or self._chain_soft.is_set() or aborted:
                        break
                    self._emit(
                        "core",
                        "chain",
                        "group {0} started: {1} (parallel={2})".format(label, pending_members, parallel),
                    )
                    self._active_step_members = list(pending_members)
                    try:
                        paused_exit = bool(self._launch_and_wait(pending_members, parallel))
                    finally:
                        self._active_step_members = []
                    if self._chain_stop.is_set():
                        break
                    if paused_exit or self._chain_paused.is_set():
                        # 先等待被暂停中止的监控线程彻底收尾（含进程退出、模拟器关闭、配置回写），
                        # 避免用户迅速点击「继续」时与正在退出的旧线程竞态。
                        self._wait_runs_settled(pending_members)
                        if self._chain_stop.is_set():
                            break
                        # 暂停中止了当前任务：过滤已成功成员，仅对未完成成员回退计数并等待「继续」后续跑
                        remaining = []
                        for m in pending_members:
                            with self._lock:
                                run_obj = self.runs.get(m)
                            if run_obj is not None and run_obj.status in ("success", "success_unverified"):
                                continue
                            if self._chain_attempts.get(m, 0) > 0:
                                self._chain_attempts[m] -= 1
                            remaining.append(m)
                        pending_members = remaining
                        self._wait_if_paused()
                        if self._chain_stop.is_set() or self._chain_soft.is_set():
                            break
                        self._wait_runs_settled(pending_members)
                        if self._chain_stop.is_set() or self._chain_soft.is_set():
                            break
                        continue
                    break
                if self._chain_stop.is_set() or self._chain_soft.is_set() or aborted:
                    break
                failed = [
                    m
                    for m in runnable
                    if (self.runs.get(m) is None or self.runs[m].status not in ("success", "success_unverified"))
                ]
                if failed:
                    round_failed.extend(failed)
                    self._emit("core", "chain", "group {0} finished with failures: {1}".format(group.get("id"), failed), level="error")
                    if not continue_on_failure and not group.get("continue_on_failure", False):
                        self._emit(
                            "core",
                            "chain",
                            "chain aborted: group {0} failed and continue_on_failure is off".format(group.get("id")),
                            level="warn",
                        )
                        aborted = True
                        break
                else:
                    self._emit("core", "chain", "group {0} finished ok".format(group.get("id")))
            failed_keys = round_failed
            if self._chain_stop.is_set() or self._chain_soft.is_set() or aborted:
                break
            if not failed_keys:
                break
            if all(self._chain_attempts.get(m, 0) >= cap for m in failed_keys):
                self._emit(
                    "core",
                    "chain",
                    "giving up on {0}: attempt cap of {1} run(s) each was reached".format(failed_keys, cap),
                    level="error",
                )
                break
        else:
            if failed_keys:
                self._emit(
                    "core",
                    "chain",
                    "giving up on {0}: attempt cap of {1} run(s) each was reached".format(failed_keys, cap),
                    level="error",
                )
        stopped = self._chain_stop.is_set() or self._chain_soft.is_set()
        # 先算出结果，但**暂不公布** chain_status：它在本次收尾（写完成标记、持久化、
        # 后置动作、on_finish）全部做完后才赋值，作为「整条链彻底结束」的唯一信号。
        # 否则任何「看到终态就去读完成标记 / 切换数据目录」的代码都会踩到中间窗口
        # （实测：测试在此时 restore() 隔离目录，会让完成标记写进用户真实 logs）。
        if stopped or aborted:
            final_status = "stopped" if stopped else "failed"
            overall_ok = False
        elif not round_planned_order:
            # 没有任何可执行任务时不得误判为整链成功、不得写入今日完成标记或触发后置关机
            self._emit("core", "chain", "no enabled tasks matched for this run; leaving chain idle", level="warn")
            final_status = "idle"
            overall_ok = False
        else:
            overall_ok = not failed_keys
            final_status = "success" if overall_ok else "failed"
        if final_status == "success" and not group_ids:
            try:
                completed_list = sorted(
                    set(done_today)
                    | {
                        _comp_key(key)
                        for key in round_planned_order
                        if (
                            key in skipped_today
                            or (
                                self.runs.get(key) is not None
                                and self.runs[key].status in ("success", "success_unverified")
                            )
                        )
                    }
                )
                if completed_list:
                    completion.mark_chain_success(projects=completed_list)
            except Exception as exc:
                self._emit(
                    "core",
                    "idle",
                    "failed to record daily completion: {0}".format(exc),
                    level="warn",
                )
            else:
                self._emit("core", "idle", "today's chain completed; idle auto-run will skip")
        round_runs = {k: self.runs[k] for k in round_planned_order if k in self.runs}
        if not round_runs and self.runs:
            round_runs = dict(self.runs)
        round_summary = self._synthesize_last_round_from_runs(
            chain_status=final_status,
            runs_map=round_runs,
            finished_at=time.time(),
            started_at=chain_started_at,
            profile_id=resolved_pid,
            profile_name=profile_name,
            ordered_keys=round_planned_order,
            skipped_today=skipped_today,
        )
        if round_summary is not None:
            with self._lock:
                self._last_round = round_summary
        self._task_map = {}
        self._active_tasks = []
        self.chain_status = final_status
        self._emit(
            "core",
            "chain",
            "chain finished: {0}".format(self.chain_status),
            level="info" if overall_ok else "error",
        )
        self._persist()
        if overall_ok and not self._chain_stop.is_set() and not self._chain_soft.is_set():
            self._schedule_post_action()
        if on_finish:
            try:
                on_finish(self.chain_status)
            except Exception as exc:
                logging.getLogger("afk.supervisor").warning("on_finish callback failed: %s", exc)

    def _schedule_post_action(self):
        action = (self.settings.get("post_actions") or {}).get("after_all", "none")
        if action in (None, "", "none"):
            return
        delay = as_float(
            (self.settings.get("post_actions") or {}).get("delay_sec", 60),
            60.0,
            low=0,
            what="post_actions.delay_sec",
        )
        self.cancel_post_action()
        timer = threading.Timer(delay, self._run_post_action, args=(action,))
        timer.daemon = True
        with self._lock:
            if self._post_action_timer is not None:
                self._post_action_timer.cancel()
            self._post_action_timer = timer
            timer.start()
        self._emit("core", "post_action", "post action '{0}' scheduled in {1}s".format(action, int(delay)))

    def cancel_post_action(self):
        cancelled = False
        with self._lock:
            if self._post_action_timer is not None:
                self._post_action_timer.cancel()
                self._post_action_timer = None
                cancelled = True
        if cancelled:
            self._emit("core", "post_action", "post action cancelled", level="warn")

    def _run_post_action(self, action):
        try:
            if action == "shutdown":
                proc_run(["shutdown", "/s", "/t", "0"], capture_output=True)
            elif action == "sleep":
                proc_run(["powershell", "-NoProfile", "-Command", "rundll32.exe powrprof.dll,SetSuspendState 0,1,0"], capture_output=True)
            elif action == "hibernate":
                proc_run(["shutdown", "/h"], capture_output=True)
            elif action == "exit":
                # 关闭 Auto-AFK 本身：GUI 侧监听该事件后退出
                self._emit("core", "post_action", "post action executed: exit", data={"action": "exit"})
                return
            self._emit("core", "post_action", "post action executed: {0}".format(action))
        except Exception as exc:
            self._emit("core", "post_action", "post action failed: {0}".format(exc), level="error")
