import os
import shutil
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from . import config
from .numval import as_int
from .proc import host_env, run as proc_run

# 由包管理器（uv / pnpm / npm）在依赖同步时容易因版本或 CRLF 差异被改写的锁文件；
# 更新拉取前自动还原可避免无意义的本地冲突卡死后续 git pull。
_AUTO_LOCKFILES = ("uv.lock", "pnpm-lock.yaml", "package-lock.json")


def _summarize_git_error(out):
    lines = [line.strip() for line in str(out or "").splitlines() if line.strip()]
    if not lines:
        return "git pull 失败"
    picked = [line for line in lines if any(k in line.lower() for k in ("error:", "fatal:", "aborting", "cannot", "would be overwritten"))]
    if picked:
        return " | ".join(picked[:3])[:260]
    return " | ".join(lines[-2:])[:260]


class Updater:
    def __init__(self, bus, settings=None):
        self.bus = bus
        self.settings = settings or config.settings()

    def _emit(self, project, message, level="info", data=None):
        self.bus.emit(
            {
                "project": project,
                "kind": "update",
                "level": level,
                "message": message,
                "data": data or {},
            }
        )

    def _env(self, include_github_token=False):
        # 更新钩子会跑子项目自己的脚本（其中也有 Qt 程序）；父进程带的
        # QT_QPA_PLATFORM=offscreen 会让它们 qFatal → 0xC0000409，先摘掉。
        env = host_env()
        extra = []
        candidates = [Path(r"C:\Program Files\Go\bin")]
        appdata = (os.environ.get("APPDATA") or "").strip()
        if appdata:
            candidates.append(Path(appdata) / "npm")
        for candidate in candidates:
            try:
                if candidate.is_dir():
                    extra.append(str(candidate))
            except OSError:
                continue
        if extra:
            env["PATH"] = os.pathsep.join(extra + [env.get("PATH", "")])
        env["GIT_TERMINAL_PROMPT"] = "0"
        env["GCM_INTERACTIVE"] = "never"
        # 仅在明确需要访问 GitHub Release API 的步骤（如 MaaEnd setup-workspace）才注入 Token，
        # 避免把用户 GH_TOKEN 暴露给任意第三方包管理器脚本（npm/pnpm/pip 等）。
        if include_github_token and not env.get("GH_TOKEN") and not env.get("GITHUB_TOKEN"):
            try:
                from . import project_ops

                token = project_ops._read_github_token()
                if token:
                    env["GH_TOKEN"] = token
                    env["GITHUB_TOKEN"] = token
            except Exception:
                pass
        return env

    def _run(self, cmd, cwd=None, timeout=900, include_github_token=False, max_output=4000):
        try:
            proc = proc_run(
                [str(item) for item in cmd],
                cwd=str(cwd) if cwd else None,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="ignore",
                timeout=timeout,
                env=self._env(include_github_token=include_github_token),
            )
            combined = (proc.stdout or "") + (proc.stderr or "")
            if max_output is not None and len(combined) > max_output:
                combined = combined[-max_output:]
            return proc.returncode, combined
        except subprocess.TimeoutExpired:
            return -1, "timeout after {0}s".format(timeout)
        except Exception as exc:
            return -1, str(exc)

    def _patcher(self):
        return config.load_patcher()

    def _git(self, project, args, timeout=900, max_output=4000):
        return self._run(
            ["git", "-c", "credential.helper=", "-c", "http.https://github.com/.extraheader="] + list(args),
            cwd=project,
            timeout=timeout,
            max_output=max_output,
        )

    def _head(self, project):
        code, out = self._git(project, ["rev-parse", "HEAD"], timeout=60)
        return out.strip() if code == 0 else ""

    def _changed_files(self, project, before, after):
        if not before or not after or before == after:
            return []
        # 完整保留 git diff --name-only 输出（不截断），避免大更新丢掉开头的关键依赖文件
        code, out = self._git(project, ["diff", "--name-only", before, after], timeout=120, max_output=None)
        if code != 0:
            return []
        return [line.strip() for line in out.splitlines() if line.strip()]

    def _matches(self, files, patterns):
        if not patterns:
            return True
        for name in files:
            for pattern in patterns:
                if name.startswith(pattern) or Path(name).match(pattern):
                    return True
        return False

    def _restore_dirty_lockfiles(self, key, project):
        code, out = self._git(project, ["diff", "--name-only", "--"] + list(_AUTO_LOCKFILES), timeout=60)
        if code != 0:
            return []
        allowed = set(_AUTO_LOCKFILES)
        dirty = [line.strip() for line in out.splitlines() if line.strip() in allowed]
        if not dirty:
            return []
        rc, _ = self._git(project, ["checkout", "-q", "--"] + dirty, timeout=60)
        if rc == 0:
            self._emit(key, "restored modified lockfile before pull: {0}".format(", ".join(dirty)))
            return dirty
        return []

    def _hook_command(self, key, spec, hook, project):
        cmd = [str(item).format(project=str(project), root=str(config.ROOT)) for item in hook.get("cmd", [])]
        if not cmd:
            return False, "empty command"
        label = hook.get("label", " ".join(cmd[:3]))
        self._emit(key, "update hook: {0}".format(label))
        timeout = as_int(
            hook.get("timeout_sec", 1800),
            1800,
            low=1,
            what="update_hooks.timeout_sec",
        )
        cwd = hook.get("cwd", project)
        if Path(cmd[0]).name.lower() == "pnpm.cmd" and not shutil.which(cmd[0], path=self._env().get("PATH")):
            alt = shutil.which("pnpm", path=self._env().get("PATH")) or shutil.which("pnpm.exe", path=self._env().get("PATH"))
            if alt:
                cmd[0] = alt
        is_uv = Path(cmd[0]).name.lower() in ("uv", "uv.exe")
        is_setup_workspace = is_uv and len(cmd) >= 3 and cmd[1] == "run" and cmd[2] == "setup-workspace"
        # MaaEnd 的 setup-workspace 默认在 deps/ 非空时跳过更新 MaaFramework/MXU，
        # 自动补上 --update 以免 Go/Agent 升级后因 MaaFramework.dll 过旧启动失败。
        if is_setup_workspace and "--update" not in cmd and "--clean-cache" not in cmd:
            cmd = list(cmd) + ["--update"]
        is_uv_sync = is_uv and len(cmd) >= 2 and cmd[1] == "sync"
        if is_uv_sync:
            from .project_ops import _rewrite_uv_args

            base_args = _rewrite_uv_args(cmd[2:])
            has_lock = (Path(cwd) / "uv.lock").is_file()
            if has_lock and "--frozen" not in base_args and "--locked" not in base_args:
                code, out = self._run([cmd[0], "sync", "--frozen"] + base_args, cwd=cwd, timeout=timeout)
                if code != 0:
                    self._emit(key, "uv sync --frozen failed, retrying without --frozen", level="warn")
                    code, out = self._run([cmd[0], "sync"] + base_args, cwd=cwd, timeout=timeout)
                    if code == 0:
                        self._restore_dirty_lockfiles(key, project)
            else:
                code, out = self._run([cmd[0], "sync"] + base_args, cwd=cwd, timeout=timeout)
                if code == 0 and has_lock:
                    self._restore_dirty_lockfiles(key, project)
        else:
            code, out = self._run(
                cmd, cwd=cwd, timeout=timeout, include_github_token=is_setup_workspace
            )
        if code == 0:
            self._emit(key, "update hook ok: {0}".format(label))
        else:
            self._emit(key, "update hook failed ({0}): {1}".format(code, out[-500:]), level="warn")
        return code == 0, out

    def _hook_copy_tree(self, key, spec, hook, project):
        raw_src = str(hook.get("src", ""))
        src = Path(raw_src.format(project=str(project), root=str(config.ROOT)))
        dst = Path(str(hook.get("dst", "")).format(project=str(project), root=str(config.ROOT)))
        if hook.get("only_if_missing") and dst.exists():
            return True, "already present"
        if not src.exists():
            # 兼容用户旧配置里可能残留的外部父目录拷贝钩子（如 {root}\..\BAAH\tools），
            # 或显式声明 optional: true 的拷贝步骤：缺失源目录时仅告警，不阻断更新。
            is_optional = bool(hook.get("optional", False)) or ".." in Path(raw_src.replace("\\", "/")).parts
            if is_optional:
                self._emit(key, "copy_tree source missing (optional, skipped): {0}".format(src), level="warn")
                return True, "source missing (optional)"
            self._emit(key, "copy_tree source missing: {0}".format(src), level="warn")
            return False, "source missing"
        shutil.copytree(src, dst, dirs_exist_ok=True)
        self._emit(key, "copied {0} -> {1}".format(src, dst))
        return True, "copied"

    def _hook_baah_deps(self, key, spec, project):
        req = project / "requirements.txt"
        core = project / "requirements-core.txt"
        if not req.exists():
            return False, "requirements.txt missing"
        raw = req.read_text(encoding="utf-8", errors="ignore")
        import re

        match = re.search(r"(?s)###CORE###(.*?)###CORE_END###", raw)
        if not match:
            return False, "CORE section missing"
        core.write_text(match.group(1).strip() + "\r\n", encoding="utf-8")
        python = project / spec.get("python", ".venv\\Scripts\\python.exe")
        code, out = self._run(["uv", "pip", "install", "--python", str(python), "-r", str(core)], cwd=project, timeout=1800)
        if code != 0:
            self._emit(key, "baah deps install failed: {0}".format(out[-400:]), level="warn")
        return code == 0, out

    def _update_github_release(self, key, spec, project, result):
        from . import project_ops

        repo = str(spec.get("repo") or "").strip()
        pattern = str(spec.get("release_asset_pattern") or r".*\.zip$")
        if not repo:
            result["steps"].append("no repo configured, skipped")
            return result
        self._emit(key, "pre-run update: checking latest release for {0}".format(key))
        current = project_ops.read_release_version(project)
        try:
            rel = project_ops.fetch_latest_github_release(repo, pattern, timeout=30)
        except Exception as exc:
            result["ok"] = False
            result["error"] = "检查 GitHub Release 失败：{0}".format(exc)
            self._emit(key, result["error"], level="error")
            return result
        latest = str(rel.get("tag") or "").strip()
        if current and latest and current.lstrip("vV") == latest.lstrip("vV"):
            self._emit(key, "already up to date ({0})".format(current))
            return result

        # 避免在进程占用 DLL/EXE 时覆盖导致半残
        exe_name = Path(str(spec.get("exe") or "")).name.lower()
        if exe_name:
            try:
                import psutil

                for proc in psutil.process_iter(["name", "exe"]):
                    if (proc.info.get("name") or "").lower() != exe_name:
                        continue
                    try:
                        p_exe = Path(proc.info.get("exe") or "").resolve()
                        if p_exe.parent == project.resolve():
                            result["ok"] = False
                            result["error"] = "{0} 正在运行，请先关闭后再更新".format(exe_name)
                            self._emit(key, result["error"], level="error")
                            return result
                    except (OSError, psutil.Error):
                        continue
            except Exception:
                pass

        self._emit(key, "updating {0}: {1} -> {2}".format(key, current or "unknown", latest))
        try:
            project_ops.download_and_extract_github_release(
                repo,
                pattern,
                project,
                log_cb=lambda line: self._emit(key, line),
                release_info=rel,
                expected_sha256=spec.get("asset_sha256"),
            )
        except Exception as exc:
            result["ok"] = False
            result["error"] = "下载或解压更新失败：{0}".format(exc)
            self._emit(key, result["error"], level="error")
            return result
        result["updated"] = True
        result["steps"].append("release: {0} -> {1}".format(current or "none", latest))
        self._emit(key, "updated to {0}".format(latest))
        return result

    def update_project(self, key, spec=None):
        spec = spec or (config.registry().get("projects", {}) or {}).get(key, {})
        project = config.project_dir(spec)
        result = {"project": key, "ok": True, "updated": False, "error": "", "steps": []}
        if not project.exists():
            self._emit(key, "project dir missing, skip update", level="warn")
            result["ok"] = False
            result["error"] = "项目目录不存在"
            return result
        if spec.get("install_type") == "github_release":
            return self._update_github_release(key, spec, project, result)
        if not (project / ".git").exists():
            result["steps"].append("not a git repo, skipped")
            return result

        self._emit(key, "pre-run update: fetching {0}".format(key))
        patcher = self._patcher()
        try:
            patcher.cmd_revert(config.ROOT, [key])
        except Exception as exc:
            self._emit(key, "patch revert before update failed: {0}".format(exc), level="warn")
        self._restore_dirty_lockfiles(key, project)
        before = self._head(project)
        code, out = self._git(project, ["pull", "--ff-only"], timeout=900)
        if code != 0 and "no tracking information" in out:
            branch_code, branch = self._git(project, ["rev-parse", "--abbrev-ref", "HEAD"], timeout=60)
            branch = branch.strip()
            if branch_code == 0 and branch:
                code, out = self._git(project, ["pull", "--ff-only", "origin", branch], timeout=900)
        pull_ok = code == 0
        if not pull_ok:
            summary = _summarize_git_error(out)
            result["ok"] = False
            result["error"] = summary
            self._emit(key, "git pull failed (kept local state): {0}".format(out[-300:]), level="error")
        if spec.get("update_submodules", True):
            sub_code, sub_out = self._git(project, ["submodule", "update", "--init", "--recursive"], timeout=1800)
            if sub_code != 0:
                self._emit(key, "submodule update failed: {0}".format(sub_out[-300:]), level="error")
                if result["ok"]:
                    result["ok"] = False
                    result["error"] = "子模块更新失败：{0}".format(_summarize_git_error(sub_out))
        after = self._head(project)
        result["updated"] = bool(before and after and before != after)
        changed = self._changed_files(project, before, after) if result["updated"] else []
        if changed:
            self._emit(key, "updated to {0}, {1} file(s) changed".format(after[:8], len(changed)), data={"changed": changed[:50]})
        elif pull_ok:
            self._emit(key, "already up to date ({0})".format((after or before)[:8]))

        try:
            apply_report = patcher.cmd_apply(config.ROOT, [key])
            states = [state for _, state in apply_report.get(key, [])]
            # syntax-broken 也在这里：补丁把文件写成语法错误时 cmd_apply 已经
            # 拒绝落盘（原文件保留），但必须让用户知道这次补丁没生效，
            # 否则项目会带着「旧补丁」继续跑，问题在下一次启动才炸。
            fatal = [s for s in states if str(s).startswith("error")
                     or s in ("anchor-missing", "file-missing", "syntax-broken")]
            if fatal:
                self._emit(key, "patch re-apply has issues: {0}".format(states), level="error")
                if result["ok"]:
                    result["ok"] = False
                    result["error"] = "监控补丁重打失败：{0}".format(", ".join(str(s) for s in fatal))
        except Exception as exc:
            self._emit(key, "patch re-apply failed: {0}".format(exc), level="error")
            if result["ok"]:
                result["ok"] = False
                result["error"] = "监控补丁重打异常：{0}".format(exc)

        for hook in spec.get("update_hooks", []) or []:
            when = hook.get("when", "changed")
            if when == "changed" and not result["updated"]:
                continue
            match_files = list(hook.get("match_files") or [])
            hook_cmd = [str(x) for x in (hook.get("cmd") or [])]
            if match_files and "setup-workspace" in hook_cmd:
                for extra_pat in ("agent/go-service/go.mod", "agent/go-service/go.sum"):
                    if extra_pat not in match_files:
                        match_files.append(extra_pat)
            if when == "changed" and match_files and not self._matches(changed, match_files):
                continue
            hook_type = hook.get("type", "command")
            if hook_type == "command":
                ok, _ = self._hook_command(key, spec, hook, project)
            elif hook_type == "copy_tree":
                ok, _ = self._hook_copy_tree(key, spec, hook, project)
            elif hook_type == "baah_deps":
                ok, _ = self._hook_baah_deps(key, spec, project)
            else:
                ok = False
                self._emit(key, "unknown hook type: {0}".format(hook_type), level="warn")
            label = hook.get("label", hook_type)
            result["steps"].append({label: "ok" if ok else "failed"})
            if not ok and result["ok"]:
                result["ok"] = False
                result["error"] = "更新后置步骤失败：{0}".format(label)
        return result

    def update_all_projects(self, should_stop=None):
        """并行更新所有启用的项目（不再逐个等待）。

        为什么要并行：每个项目的更新包含 git pull（可能要等远端）、子模块拉取、
        以及可能的构建钩子（MaaEnd 的 build-and-install 动辄数分钟）。串行执行时
        总耗时是所有项目之和；这些项目各自有独立的 git 工作树、独立的
        `.afk_monitor_manifest.json`，互相不写对方的文件，因此可以安全并行，
        总耗时降到最慢的那个项目。

        并发度由 `pre_run.update_concurrency` 控制：
          * 0（默认）= 不限，一次全部放出去；
          * N>0       = 最多同时 N 个（对磁盘/网络敏感的场景可调小）。

        返回值按注册表顺序排列，保证调用方看到的顺序与过去一致。
        """
        projects = [
            (key, spec)
            for key, spec in (config.registry().get("projects", {}) or {}).items()
            if spec.get("enabled", True)
        ]
        if not projects:
            return []

        workers = self._concurrency(len(projects))
        self._emit(
            "core",
            "update: updating {0} project(s) in parallel (concurrency={1})".format(
                len(projects), "unlimited" if workers >= len(projects) else workers
            ),
        )

        results = {}
        stopped = threading.Event()

        def _stop_requested():
            if should_stop is not None and should_stop():
                if not stopped.is_set():
                    stopped.set()
                    self._emit("core", "pre-run update stopped by user", level="warn")
                return True
            return False

        def _work(item):
            key, spec = item
            if stopped.is_set() or _stop_requested():
                # 返回 None 表示「本轮没有真正处理这个项目」：与旧的串行实现
                # （should_stop 后直接 break）保持一致——结果里不应出现未处理的项目。
                return key, None
            try:
                return key, self.update_project(key, spec)
            except Exception as exc:
                self._emit(key, "update crashed: {0}".format(exc), level="error")
                return key, {"project": key, "ok": False, "updated": False, "error": str(exc), "steps": [str(exc)]}

        # 先全部提交，再收集：这样即使某个项目很慢，其它项目也已经在同时跑
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="afk-update") as pool:
            futures = {pool.submit(_work, item): item[0] for item in projects}
            for future in as_completed(futures):
                key, result = future.result()
                if result is not None:
                    results[key] = result

        return [results[key] for key, _spec in projects if key in results]

    def _concurrency(self, total):
        """并发度：0 或非法值 -> 全部并行；否则限制在 1..total。"""
        try:
            value = as_int(
                (self.settings.get("pre_run") or {}).get("update_concurrency", 0),
                0,
                low=0,
                what="pre_run.update_concurrency",
            )
        except (TypeError, ValueError):
            value = 0
        if value <= 0:
            return max(1, total)
        return max(1, min(value, total))
