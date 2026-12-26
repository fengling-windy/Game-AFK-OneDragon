import logging
import re
import shutil
import threading
from pathlib import Path
from urllib.parse import urlparse

from . import config
from .numval import as_int
from .proc import host_env, popen as proc_popen, run as proc_run

_LOG = logging.getLogger("afk.repair")

# 可信 PyPI 镜像主机白名单，防止配置篡改指向不可信源
_TRUSTED_MIRROR_HOSTS = frozenset({
    "pypi.org",
    "files.pythonhosted.org",
    "pypi.tuna.tsinghua.edu.cn",
    "mirrors.aliyun.com",
    "pypi.mirrors.ustc.edu.cn",
    "mirrors.cloud.tencent.com",
    "mirror.sjtu.edu.cn",
})
_DEFAULT_MIRROR = "https://pypi.tuna.tsinghua.edu.cn/simple"

# 常见 Python 导入名 → PyPI 包名映射（解决 `ModuleNotFoundError: No module named 'cv2'` 等直接装不上的问题）
IMPORT_TO_PYPI = {
    "cv2": "opencv-python",
    "PIL": "Pillow",
    "yaml": "PyYAML",
    "win32api": "pywin32",
    "win32con": "pywin32",
    "win32gui": "pywin32",
    "win32process": "pywin32",
    "win32com": "pywin32",
    "pywintypes": "pywin32",
    "bs4": "beautifulsoup4",
    "sklearn": "scikit-learn",
    "Crypto": "pycryptodome",
    "skimage": "scikit-image",
    "dotenv": "python-dotenv",
    "dateutil": "python-dateutil",
    "serial": "pyserial",
    "usb": "pyusb",
    "wx": "wxPython",
    "fitz": "PyMuPDF",
    "docx": "python-docx",
    "pptx": "python-pptx",
    "nacl": "PyNaCl",
    "gi": "PyGObject",
}

# 日志动态捕获的包名必须命中此白名单才允许无审批自动安装；其他未知包强制走人工审批（防依赖混淆）
TRUSTED_DYNAMIC_PACKAGES = frozenset(
    {v.lower() for v in IMPORT_TO_PYPI.values()}
    | {
        "requests",
        "urllib3",
        "certifi",
        "charset-normalizer",
        "idna",
        "numpy",
        "scipy",
        "matplotlib",
        "psutil",
        "pydantic",
        "loguru",
        "colorama",
        "tqdm",
        "aiohttp",
        "httpx",
        "websockets",
        "cryptography",
        "onnxruntime",
        "onnxruntime-directml",
        "onnxruntime-gpu",
        "rapidocr-onnxruntime",
        "cnocr",
        "adbutils",
        "uiautomator2",
        "mss",
        "pynput",
        "keyboard",
        "mouse",
        "pygetwindow",
        "pyautogui",
        "packaging",
        "typing-extensions",
        "rich",
        "click",
        "toml",
        "tomli",
        "orjson",
        "lxml",
        "pyside6",
        "pyqt5",
        "pyqt6",
    }
)

# 允许 PEP 508 基础包名、extras 和单段版本约束，禁止以 '-' 开头的 CLI 参数注入或空白字符
_SAFE_PACKAGE_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9._-]*(\[[A-Za-z0-9._,-]+\])?([<>=!~]{1,2}[A-Za-z0-9.*+_,-]+)?$"
)


def _base_package_name(spec):
    """提取 PEP 508 包规约的基础包名（去除 extras 与版本约束并归一化下划线为短横线）。"""
    base = re.split(r"[\[<>=!~]", str(spec or "").strip(), maxsplit=1)[0].strip()
    return base.replace("_", "-").lower()


def _is_trusted_mirror(url):
    try:
        parsed = urlparse(str(url or "").strip())
        return parsed.scheme == "https" and (parsed.hostname or "").lower() in _TRUSTED_MIRROR_HOSTS
    except Exception:
        return False


def _normalize_pip_package(raw):
    """将捕获的模块名/包名标准化为合法的 PyPI 包规约；不合法返回 None。"""
    pkg = (raw or "").strip()
    if not pkg or pkg.startswith("-"):
        return None
    # 仅在没有版本约束符号时做导入名 → PyPI 映射（保留 onnxruntime-directml==1.24.4 等显式规约）
    if not any(ch in pkg for ch in "<>=!~["):
        top = pkg.split(".", 1)[0]
        if top in IMPORT_TO_PYPI:
            pkg = IMPORT_TO_PYPI[top]
        elif "." in pkg:
            pkg = top
    if not _SAFE_PACKAGE_RE.match(pkg):
        return None
    return pkg


class RepairEngine:
    def __init__(self, bus, settings=None, approve=None, patcher=None, patcher_root=None):
        self.bus = bus
        self.settings = settings or {}
        self.rules = []
        self._compiled_rules = []
        self.approve = approve
        self._lock = threading.RLock()
        self.attempt_counts = {}
        # 补丁模块与它使用的 root 是注入点：正常运行时都是 None（现加载 +
        # config.ROOT），测试可以传自己的模块与临时根目录，避免为了造故障去改
        # config.MONITOR_KIT / config.ROOT 这种真实交付路径上的全局量。
        self.patcher = patcher
        self.patcher_root = patcher_root
        self._local = threading.local()
        self.reload()

    def reset(self):
        with self._lock:
            self.attempt_counts = {}

    def _compile_rules(self, rules):
        compiled = []
        for idx, rule in enumerate(rules or []):
            if not isinstance(rule, dict):
                continue
            match = rule.get("match")
            if not isinstance(match, str) or not match:
                continue
            rule_id = rule.get("id") or "rule#{0}".format(idx)
            try:
                regex = re.compile(match, re.IGNORECASE | re.MULTILINE)
            except re.error as exc:
                _LOG.warning("忽略非法自愈规则正则 %s (%r): %s", rule_id, match, exc)
                continue
            compiled.append((rule, regex))
        return compiled

    def reload(self, settings=None):
        """重新读取 settings 与 repair_rules.yaml，并预编译正则隔离无效规则。"""
        if settings is not None:
            self.settings = settings
        raw_rules = (config.repair_rules() or {}).get("rules", [])
        self.rules = raw_rules if isinstance(raw_rules, list) else []
        self._compiled_rules = self._compile_rules(self.rules)
        with self._lock:
            self.attempt_counts = {}
        return self.rules

    def _emit(self, project, message, level="warn", data=None):
        self.bus.emit(
            {
                "project": project,
                "kind": "repair",
                "level": level,
                "message": message,
                "data": data or {},
            }
        )

    def handle_failure(self, project, run, text):
        attempts = []
        if not self.settings.get("repair", {}).get("enabled", True):
            return {"fixed": False, "attempts": attempts, "reason": "repair disabled"}
        max_rounds = as_int(
            (self.settings.get("repair") or {}).get("max_rounds", 2),
            2,
            low=0,
            what="repair.max_rounds",
        )
        auto_unsafe = bool(self.settings.get("repair", {}).get("auto_unsafe", False))
        text = text or ""
        compiled_rules = self._compiled_rules
        # 兼容外部测试直接给 engine.rules 赋值而未调用 reload() 的场景
        if self.rules and not compiled_rules:
            compiled_rules = self._compile_rules(self.rules)
        run_spec = getattr(run, "spec", None)
        base_project = (
            str(run_spec.get("_base_project") or "").strip()
            if isinstance(run_spec, dict)
            else ""
        ) or project
        prev_spec = getattr(self._local, "spec", None)
        prev_base = getattr(self._local, "base_project", None)
        self._local.spec = run_spec if isinstance(run_spec, dict) else None
        self._local.base_project = base_project
        try:
            for rule, regex in compiled_rules:
                match = rule.get("match") or ""
                if rule.get("project") and rule["project"] not in ("*", project, base_project):
                    continue
                m = regex.search(text)
                if not m:
                    continue
                rule_id = rule.get("id", match[:40])
                max_attempts = as_int(
                    rule.get("max_attempts", 1),
                    1,
                    low=1,
                    what="repair_rules.{0}.max_attempts".format(rule_id),
                )
                key = (project, rule_id)
                with self._lock:
                    used = self.attempt_counts.get(key, 0)
                    if used >= max_attempts:
                        exhausted = True
                    else:
                        exhausted = False
                        self.attempt_counts[key] = used + 1
                if exhausted:
                    self._emit(project, "repair rule {0} exhausted ({1}/{2})".format(rule_id, used, max_attempts))
                    continue
                self._emit(project, "repair rule matched: {0}".format(rule_id), data={"rule": rule_id, "groups": list(m.groups())})
                rule_ok = True
                for action in rule.get("actions", []):
                    safe = bool(action.get("safe", False))
                    # 日志动态捕获的 pip 包（含 $ 占位符）若不在可信白名单内，强制降级为需审批动作
                    raw_pip_spec = action.get("package") or action.get("value")
                    if (
                        safe
                        and action.get("type") == "pip_install"
                        and isinstance(raw_pip_spec, str)
                        and "$" in raw_pip_spec
                    ):
                        captured = _normalize_pip_package(self._capture_value(action, m, project=base_project))
                        if not captured or _base_package_name(captured) not in TRUSTED_DYNAMIC_PACKAGES:
                            safe = False
                    if not safe and not auto_unsafe:
                        if self.approve is None or not self.approve(project, rule_id, action):
                            attempts.append({"rule": rule_id, "action": action.get("type"), "status": "skipped-unsafe"})
                            self._emit(project, "unsafe action skipped (approval required): {0}".format(action.get("type")))
                            rule_ok = False
                            continue
                    result = self._run_action(base_project, action, m)
                    attempts.append({"rule": rule_id, "action": action.get("type"), "status": "ok" if result[0] else "failed", "detail": result[1]})
                    self._emit(
                        project,
                        "repair action {0}: {1}".format(action.get("type"), "ok" if result[0] else "failed"),
                        level="warn" if result[0] else "error",
                        data={"detail": result[1]},
                    )
                    if not result[0]:
                        rule_ok = False
                if rule_ok:
                    return {"fixed": True, "attempts": attempts, "reason": rule_id, "max_rounds": max_rounds}
            return {"fixed": False, "attempts": attempts, "reason": "no repair rule matched"}
        finally:
            self._local.spec = prev_spec
            self._local.base_project = prev_base

    def _run_action(self, project, action, match):
        action_type = action.get("type")
        handler = getattr(self, "_action_" + action_type, None)
        if handler is None:
            return False, "unknown action type: {0}".format(action_type)
        try:
            return handler(project, action, match)
        except Exception as exc:
            return False, "action error: {0}".format(exc)

    def _effective_spec(self, project):
        active_spec = getattr(self._local, "spec", None)
        active_base = getattr(self._local, "base_project", None)
        if isinstance(active_spec, dict) and (project == active_base or active_spec.get("_base_project") == project):
            return active_spec
        projects = config.registry().get("projects", {}) or {}
        if project in projects and isinstance(projects[project], dict):
            return projects[project]
        if active_base and active_base in projects and isinstance(projects[active_base], dict):
            return projects[active_base]
        return {}

    def _project_path(self, project):
        spec = self._effective_spec(project)
        raw_path = str((spec or {}).get("path") or "").strip()
        if not raw_path:
            raise ValueError("unknown project path for repair target: {0!r}".format(project))
        return config.project_dir(spec)

    def _venv_python(self, project):
        spec = self._effective_spec(project)
        python = spec.get("python", ".venv\\Scripts\\python.exe")
        return self._project_path(project) / python

    def _expand_templates(self, value, project=None):
        if not isinstance(value, str):
            return value
        out = value.replace("{root}", str(config.ROOT))
        if project and "{project}" in out:
            out = out.replace("{project}", str(self._project_path(project)))
        return out

    def _capture_value(self, action, match, default="", project=None):
        pattern = action.get("package") or action.get("value") or default
        if match and isinstance(pattern, str) and "$" in pattern:
            template = re.sub(r"\$(\d+)", r"\\g<\1>", pattern)
            try:
                return self._expand_templates(match.expand(template), project)
            except Exception:
                return self._expand_templates(pattern, project)
        if isinstance(pattern, str):
            return self._expand_templates(pattern, project)
        return default

    def _action_pip_install(self, project, action, match):
        raw_package = self._capture_value(action, match, project=project)
        if not raw_package:
            return False, "no package captured"
        package = _normalize_pip_package(raw_package)
        if not package:
            return False, "invalid package name: {0!r}".format(raw_package)
        python = self._venv_python(project)
        if not python.exists():
            return False, "venv python missing: {0}".format(python)
        is_dynamic = isinstance(action.get("package"), str) and "$" in action.get("package")
        extra_flags = ["--no-deps"] if (is_dynamic and not action.get("with_deps", False)) else []
        cmd = ["uv", "pip", "install", "--python", str(python)] + extra_flags + ["--", package]
        proc = proc_run(cmd, capture_output=True, text=True, encoding="utf-8", errors="ignore", timeout=600)
        if proc.returncode != 0:
            raw_mirror = action.get("mirror", _DEFAULT_MIRROR)
            mirror = raw_mirror if _is_trusted_mirror(raw_mirror) else _DEFAULT_MIRROR
            if mirror != raw_mirror:
                _LOG.warning("untrusted pip mirror %r rejected; falling back to %s", raw_mirror, _DEFAULT_MIRROR)
            cmd = ["uv", "pip", "install", "--python", str(python), "-i", mirror] + extra_flags + ["--", package]
            proc2 = proc_run(cmd, capture_output=True, text=True, encoding="utf-8", errors="ignore", timeout=600)
            if proc2.returncode == 0:
                return True, "installed {0} (mirror={1})".format(package, mirror)
            return False, "{0}\n{1}".format(proc.stderr[-500:], proc2.stderr[-500:])
        return True, "installed {0}".format(package)

    def _action_submodule_update(self, project, action, match):
        cwd = self._project_path(project)
        proc = proc_run(["git", "submodule", "update", "--init", "--recursive"], cwd=str(cwd), capture_output=True, text=True, encoding="utf-8", errors="ignore", timeout=1800)
        return proc.returncode == 0, proc.stdout[-500:] + proc.stderr[-500:]

    def _action_adb_restart(self, project, action, match):
        proc_run(["adb", "kill-server"], capture_output=True, text=True, encoding="utf-8", errors="ignore", timeout=60)
        proc = proc_run(["adb", "start-server"], capture_output=True, text=True, encoding="utf-8", errors="ignore", timeout=60)
        return proc.returncode == 0, proc.stderr[-300:]

    def _action_start_process(self, project, action, match):
        target = self._capture_value(action, match, project=project)
        if not target:
            return False, "no path configured"
        path = Path(target)
        if not path.exists():
            return False, "path not found: {0}".format(path)
        proc_popen([str(path)], close_fds=True, env=host_env())
        return True, "started {0}".format(path)

    def _action_run_script(self, project, action, match):
        script = self._capture_value(action, match, project=project)
        if not script:
            return False, "no script configured"
        path = Path(script)
        if not path.exists():
            return False, "script not found: {0}".format(path)
        proc = proc_run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(path)], capture_output=True, text=True, encoding="utf-8", errors="ignore", timeout=3600)
        return proc.returncode == 0, (proc.stdout[-500:] + proc.stderr[-500:])

    def _action_restore_config(self, project, action, match):
        from . import configsync

        spec = (config.registry().get("projects", {}) or {}).get(project, {})
        results = configsync.restore(project, spec)
        return True, "; ".join(results) if results else "nothing to restore"

    def _action_rerun(self, project, action, match):
        return True, "rerun requested"

    def _action_git_pull(self, project, action, match):
        cwd = self._project_path(project)
        proc = proc_run(["git", "pull", "--ff-only"], cwd=str(cwd), capture_output=True, text=True, encoding="utf-8", errors="ignore", timeout=900)
        if proc.returncode != 0:
            return False, proc.stderr[-500:]
        sub = proc_run(["git", "submodule", "update", "--init", "--recursive"], cwd=str(cwd), capture_output=True, text=True, encoding="utf-8", errors="ignore", timeout=1800)
        return sub.returncode == 0, (proc.stdout[-300:] + sub.stderr[-300:])

    def _action_clear_cache(self, project, action, match):
        spec = (config.registry().get("projects", {}) or {}).get(project, {})
        target = self._capture_value(action, match, spec.get("cache_dir", ""), project=project)
        if not target:
            return False, "no cache dir configured"
        project_dir = self._project_path(project).resolve()
        raw_path = Path(target)
        path = (project_dir / raw_path).resolve() if not raw_path.is_absolute() else raw_path.resolve()
        if path == project_dir or project_dir not in path.parents:
            return False, "refused to clear cache outside project dir: {0}".format(path)
        if not path.exists():
            return True, "cache dir absent"
        errors = []

        def _onerror(func, target_path, exc_info):
            errors.append("{0}: {1}".format(target_path, exc_info[1]))

        shutil.rmtree(path, onerror=_onerror)
        if path.exists():
            detail = errors[0] if errors else "directory still exists"
            return False, "failed to clear {0}: {1}".format(path, detail)
        return True, "cleared {0}".format(path)

    def _patcher(self):
        if self.patcher is not None:
            return self.patcher
        return config.load_patcher()

    def _patch_root(self):
        return Path(self.patcher_root) if self.patcher_root is not None else config.ROOT

    def _git(self, project, args, timeout=120):
        return proc_run(
            ["git", "-c", "credential.helper=", "-c", "http.https://github.com/.extraheader="] + list(args),
            cwd=str(project),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
            timeout=timeout,
        )

    @staticmethod
    def _compile_error(path):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            return "read failed: {0}".format(exc)
        try:
            compile(text, str(path), "exec")
        except SyntaxError as exc:
            return "{0}: {1} (line {2})".format(type(exc).__name__, exc.msg, exc.lineno)
        except ValueError as exc:
            return str(exc)
        return None

    def _broken_marked_files(self, project):
        """找出「被补丁改过、而且现在编译不过」的 py 文件。

        只认 git 里已跟踪、且内容里带 AFK-MONITOR 标记的文件：前者保证
        `git checkout --` 能把它换回上游原样，后者保证这确实是我们的补丁
        造成的（不是用户自己写坏的、也不是上游自己坏的）。
        """
        proc = self._git(project, ["status", "--porcelain"])
        if proc.returncode != 0:
            return [], "git status failed: {0}".format((proc.stderr or "").strip()[:200])
        broken = []
        for line in (proc.stdout or "").splitlines():
            if len(line) < 4:
                continue
            code = line[:2]
            # 只处理「已跟踪且被修改」，未跟踪(??)/删除(D) 都跳过
            if code.strip() != "M":
                continue
            rel = line[3:].strip().strip('"')
            if not rel.lower().endswith(".py"):
                continue
            path = project / rel
            if not path.exists():
                continue
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if "AFK-MONITOR" not in text:
                continue
            error = self._compile_error(path)
            if error:
                broken.append((rel, error))
        return broken, ""

    def _action_restore_patch_source(self, project, action, match):
        """把被补丁写坏的源文件换回上游原样，再按当前定义重打补丁。

        历史缺陷：2026-11-06 那次 `BAAH/main.py` 落成「打好补丁的内容 + 一段
        残留旧尾巴」→ `IndentationError: unexpected indent`，项目再也起不来。
        修复引擎 10 条规则一条都匹配不上（全是 pip / git / adb 类动作），只能
        记成 `unrecoverable failure: no repair rule matched`，用户得自己进项目
        目录 `git checkout -- main.py`。语法故障恰恰是补丁引擎自己造成的，
        应该能自愈。

        为什么不能只 revert 补丁块：损坏形态是「正确内容 + 额外追加的垃圾」，
        删掉标记块垃圾还在，文件依然编译不过。只有 git checkout 能把文件拉回
        上游原样，然后再 apply 一次就是干净的补丁态。
        """
        spec = (config.registry().get("projects", {}) or {}).get(project, {})
        project_dir = config.project_dir(spec) if spec else None
        try:
            module = self._patcher()
        except Exception as exc:
            return False, "补丁模块加载失败：{0}".format(exc)
        # 正常运行时优先采用注册表 spec["path"]（支持多实例/自定义目录）；
        # 仅在测试显式注入 patcher_root 或注册表无记录时回退到补丁定义的相对路径。
        patch_spec = (getattr(module, "PATCHES", {}) or {}).get(project) or {}
        if (self.patcher_root is not None or project_dir is None) and patch_spec.get("path"):
            project_dir = self._patch_root() / patch_spec["path"]
        if project_dir is None or not Path(project_dir).exists():
            return False, "找不到项目目录：{0}".format(project_dir)
        project_dir = Path(project_dir)
        if not (project_dir / ".git").exists():
            return False, "项目目录不是 git 仓库，无法还原源文件：{0}".format(project_dir)
        broken, error = self._broken_marked_files(project_dir)
        if error:
            return False, error
        if not broken:
            return False, "没有找到被补丁写坏（编译不过且带 AFK-MONITOR 标记）的 py 文件"
        restored = []
        for rel, _detail in broken:
            proc = self._git(project_dir, ["checkout", "--", rel])
            if proc.returncode != 0:
                return False, "git checkout -- {0} 失败：{1}".format(rel, (proc.stderr or "").strip()[:300])
            still = self._compile_error(project_dir / rel)
            if still:
                return False, "{0} 还原到上游后仍编译不过（上游自己就是坏的）：{1}".format(rel, still)
            restored.append(rel)
        try:
            applied = module.cmd_apply(self._patch_root(), [project]).get(project, [])
        except Exception as exc:
            return False, "还原成功但重新打补丁失败：{0}".format(exc)
        problems = [
            (item, state)
            for item, state in applied
            if str(state).startswith("error") or state in ("anchor-missing", "file-missing", "syntax-broken")
        ]
        if problems:
            return False, "还原成功但重新打补丁有问题：{0}".format(problems)
        return True, "restored {0} and re-applied patches".format(", ".join(restored))
