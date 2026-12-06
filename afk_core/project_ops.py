"""项目生命周期操作：安装 / 重装 / 删除 / 配置发现 / 任务清单读写。

GUI 的「项目配置」页与「运行顺序」页只做展示，真正的磁盘与注册表改动都在这里，
这样可以脱离 Qt 单独测试。所有会碰用户配置的操作都遵守同一条底线：
**configs/<项目> 里的用户配置永远不被删除**（删除源码前先摘掉 junction）。
"""

import copy
import json
import logging
import os
import shutil
import stat
import subprocess
from pathlib import Path

from . import config, listval
from .proc import host_env

log = logging.getLogger("afk.project_ops")


# 支持安装的项目（顺序即下拉框顺序）。default_spec 与 configs/core/afk_projects.yaml
# 里的出厂条目一致，只在注册表里没有该项目时用来补一条。
SUPPORTED_PROJECTS = [
    {
        "key": "March7thAssistant",
        "display_name": "三月七小助手（崩坏：星穹铁道 / 云游戏）",
        "repo": "moesnow/March7thAssistant",
        "clone_url": "https://github.com/moesnow/March7thAssistant.git",
        "clone_args": ["--recurse-submodules"],
        "build_script": "setup/30_build_m7a.ps1",
        "default_spec": {
            "display_name": "三月七小助手（崩坏：星穹铁道 / 云游戏）",
            "repo": "moesnow/March7thAssistant",
            "enabled": True,
            "launch_type": "python",
            "path": "March7thAssistant",
            "python": ".venv\\Scripts\\python.exe",
            "args": ["main.py"],
            "gui": {"args": ["app.py"]},
            "retry": 1,
            "hang_timeout": 900,
            "require_admin": True,
            "require_finish": True,
            "allow_nonzero_on_finish": True,
            "min_runtime_sec": 120,
            "config_dir": "configs\\March7thAssistant",
            "env": {"M7A_DATA_DIR": "{config_dir}\\userdata"},
            "links": [],
            "sync_files": [{"path": "{config_dir}\\userdata\\config.yaml", "store": "config.yaml"}],
            "success_patterns": ["停止运行"],
            "error_patterns": ["发生错误", "Traceback \\(most recent call last\\)"],
            "finish_patterns": ["停止运行"],
        },
    },
    {
        "key": "BAAH",
        "display_name": "BAAH（蔚蓝档案 / MuMu 模拟器 ADB）",
        "repo": "BlueArchiveArisHelper/BAAH",
        "clone_url": "https://github.com/BlueArchiveArisHelper/BAAH.git",
        "clone_args": [],
        "build_script": "setup/31_build_baah.ps1",
        "default_spec": {
            "display_name": "BAAH（蔚蓝档案 / MuMu 模拟器 ADB）",
            "repo": "BlueArchiveArisHelper/BAAH",
            "enabled": True,
            "launch_type": "python",
            "path": "BAAH",
            "python": ".venv\\Scripts\\python.exe",
            "args": ["jsoneditor.py", "{config_name}"],
            "gui": {"args": ["jsoneditor.py"], "web": True},
            "retry": 1,
            "hang_timeout": 900,
            "require_admin": True,
            "require_finish": True,
            "min_runtime_sec": 60,
            "manage_emulator": True,
            "config_dir": "configs\\BAAH",
            "links": [
                {"link": "BAAH_CONFIGS", "store": "."},
                {"link": "LOG", "store": "LOG"},
            ],
            "sync_files": [],
            "success_patterns": ["所有任务结束"],
            "error_patterns": ["运行出错", "Traceback \\(most recent call last\\)"],
            "finish_patterns": ["所有任务结束"],
        },
    },
    {
        "key": "MaaEnd",
        "display_name": "MaaEnd（明日方舟：终末地 / 独占前台）",
        "repo": "MaaEnd/MaaEnd",
        "clone_url": "https://github.com/MaaEnd/MaaEnd.git",
        "clone_args": ["--recursive", "-b", "v2"],
        "build_script": "setup/32_build_maaend.ps1",
        "default_spec": {
            "display_name": "MaaEnd（明日方舟：终末地 / 独占前台）",
            "repo": "MaaEnd/MaaEnd",
            "enabled": True,
            "launch_type": "exe",
            "path": "MaaEnd",
            "exe": "install\\mxu.exe",
            "args": ["--autostart", "-i", "{instance}", "--quit-after-run"],
            "gui": {"exe": "install\\mxu.exe"},
            "instance": "全套日常",
            "retry": 1,
            "hang_timeout": 900,
            "require_finish": True,
            "min_runtime_sec": 60,
            "stop_on_error": True,
            "stop_on_error_delay_sec": 15,
            "report_on_warn": True,
            "config_dir": "configs\\MaaEnd",
            "links": [
                {"link": "install\\config", "store": "mxu\\config"},
                {"link": "install\\debug", "store": "mxu\\debug"},
                {"link": "install\\cache", "store": "mxu\\cache"},
            ],
            "sync_files": [],
            "log_files": ["install\\debug\\maafw.log"],
            "success_patterns": [],
            "error_patterns": ["go-service panicked", "FATAL:", "分辨率不符合要求"],
            "finish_patterns": ["Tasker::run_task\\] \\| leave"],
        },
    },
    {
        "key": "ZenlessZoneZero-OneDragon",
        "display_name": "绝区零一条龙（PC 客户端）",
        "repo": "OneDragon-Anything/ZenlessZoneZero-OneDragon",
        "clone_url": "https://github.com/OneDragon-Anything/ZenlessZoneZero-OneDragon.git",
        "clone_args": [],
        "build_script": None,
        "default_spec": {
            "display_name": "绝区零一条龙（PC 客户端）",
            "repo": "OneDragon-Anything/ZenlessZoneZero-OneDragon",
            "enabled": True,
            "launch_type": "python",
            "path": "ZenlessZoneZero-OneDragon",
            "python": ".venv\\Scripts\\python.exe",
            "args": ["src\\zzz_od\\application\\zzz_application_launcher.py", "--close-game"],
            "gui": {"args": ["src\\zzz_od\\gui\\app.py"]},
            "extra_pythonpath": ["src"],
            "retry": 1,
            "hang_timeout": 900,
            "require_finish": True,
            "min_runtime_sec": 120,
            "config_dir": "ZenlessZoneZero-OneDragon\\config",
            "sync_files": [],
            "success_patterns": ["one dragon finished success=True"],
            "error_patterns": ["Traceback \\(most recent call last\\)", "运行失败", "初始化超时"],
            "finish_patterns": ["one dragon finished success="],
        },
    },
    {
        "key": "BetterGI",
        "display_name": "BetterGI（原神 / 更好的原神）",
        "repo": "babalae/better-genshin-impact",
        "clone_url": "https://github.com/babalae/better-genshin-impact.git",
        "clone_args": ["--depth", "1"],
        "build_script": "setup/33_build_bettergi.ps1",
        "default_spec": {
            "display_name": "BetterGI（原神 / 更好的原神）",
            "repo": "babalae/better-genshin-impact",
            "enabled": True,
            "launch_type": "exe",
            "path": "BetterGI",
            "exe": "publish\\BetterGI.exe",
            "args": ["startOneDragon"],
            "gui": {"exe": "publish\\BetterGI.exe"},
            "retry": 1,
            "hang_timeout": 900,
            "require_finish": True,
            "min_runtime_sec": 120,
            "stop_on_finish": True,
            "report_on_warn": True,
            "require_admin": True,
            "window_keywords": ["原神", "Genshin Impact", "GenshinImpact", "YuanShen"],
            "window_finish": True,
            "window_absent_sec": 20,
            "config_dir": "configs\\BetterGI",
            "links": [
                {"link": "publish\\User", "store": "User"},
                {"link": "publish\\log", "store": "log"},
            ],
            "sync_files": [],
            "log_files": ["publish\\log\\better-genshin-impact*.log"],
            "success_patterns": ["一条龙和配置组任务结束"],
            "error_patterns": ["UnHandle Exception \\[FATAL\\]", "\\[FTL\\]", "一条龙任务将被取消"],
            "finish_patterns": ["一条龙和配置组任务结束"],
        },
    },
    {
        "key": "OK-AzurPromilia",
        "display_name": "OK-AzurPromilia（蓝色星原：旅谣 / ok-ap）",
        "repo": "longer-sausage/OK-AzurPromilia",
        "clone_url": "https://github.com/longer-sausage/OK-AzurPromilia.git",
        "clone_args": [],
        "build_script": None,
        "uv_args": ["--python", "3.12"],
        "default_spec": {
            "display_name": "OK-AzurPromilia（蓝色星原：旅谣 / ok-ap）",
            "repo": "longer-sausage/OK-AzurPromilia",
            "enabled": True,
            "launch_type": "python",
            "path": "OK-AzurPromilia",
            "python": ".venv\\Scripts\\python.exe",
            "args": ["main.py", "-t", "{config_name}", "-e"],
            "config_name": "1",
            "gui": {"args": ["main.py"]},
            "retry": 1,
            "hang_timeout": 900,
            "require_admin": True,
            "require_finish": False,
            "min_runtime_sec": 30,
            "window_keywords": ["蓝色星原", "AzurPromilia", "Azur Promilia"],
            "config_dir": "configs\\OK-AzurPromilia",
            "links": [
                {"link": "configs", "store": "configs"},
                {"link": "logs", "store": "logs"},
            ],
            "sync_files": [],
            "log_files": ["logs\\ok-script*.log", "logs\\*.log"],
            "update_hooks": [{"label": "同步依赖 (uv sync)", "cmd": ["uv", "sync", "--python", "3.12"]}],
            "success_patterns": ["task finished", "任务完成", "All tasks completed"],
            "error_patterns": ["Traceback \\(most recent call last\\)", "CRITICAL", "ERROR.*Task failed", "start game failed"],
            "finish_patterns": ["task finished", "任务完成", "exit after task"],
        },
    },
]

# OK-AzurPromilia src/config.py 中的 1-based onetime_tasks 业务任务编号
OK_AP_TASKS = [
    ("1 - 日常一条龙 (DailyTask)", "1"),
    ("2 - 家园日常 (HomeDailyTask)", "2"),
    ("3 - 委托日常 (CommissionDailyTask)", "3"),
    ("4 - 奖励领取 (ClaimDailyTask)", "4"),
    ("5 - 自动叠叠乐 (AutoJengaTask)", "5"),
    ("6 - 自动音游 (AutoRhythmTask)", "6"),
    ("7 - 宝箱解锁 (TreasureUnlockTask)", "7"),
]

SUPPORTED_BY_KEY = {item["key"]: item for item in SUPPORTED_PROJECTS}


def supported_project(key):
    return SUPPORTED_BY_KEY.get(str(key))


def _projects(registry=None):
    registry = registry if registry is not None else config.registry()
    return registry.get("projects", {}) or {}


def is_project_installed(key, registry=None):
    """注册表里有它，并且项目目录真的在盘上。"""
    spec = _projects(registry).get(str(key))
    if not spec:
        return False
    try:
        return config.project_dir(spec).exists()
    except OSError:
        return False


def project_nav_name(key, spec=None):
    """返回标签栏 / 任务卡片展示用的项目短名（优先取自定义 nav_name）。"""
    spec = spec or {}
    custom = str(spec.get("nav_name") or "").strip()
    if custom:
        return custom
    display = str(spec.get("display_name") or key).strip()
    return display.split("（")[0].strip() or str(key)


def count_installed_copies(template_key, registry=None):
    """统计属于指定模板项目且磁盘目录已存在的已安装副本数。"""
    template_key = str(template_key)
    item = supported_project(template_key)
    repo = item["repo"] if item else None
    count = 0
    for key, spec in _projects(registry).items():
        if not isinstance(spec, dict):
            continue
        matched = (
            key == template_key
            or str(spec.get("template") or "") == template_key
            or (repo and str(spec.get("repo") or "") == repo)
        )
        if not matched:
            continue
        try:
            if config.project_dir(spec).exists():
                count += 1
        except OSError:
            pass
    return count


_INVALID_FOLDER_CHARS = set('<>:"/\\|?*')


def validate_folder_name(name):
    """校验用户自定义项目文件夹名称（单个目录名，不含路径分隔符与非法字符）。"""
    text = str(name or "").strip()
    if not text:
        return False, "", "文件夹名称不能为空"
    if text in (".", ".."):
        return False, "", "不能使用 . 或 .. 作为文件夹名称"
    if any(ch in _INVALID_FOLDER_CHARS or ord(ch) < 32 for ch in text):
        return False, "", '不能包含 / \\ : * ? " < > | 等非法字符'
    if text.endswith("."):
        return False, "", "文件夹名称不能以点号结尾"
    return True, text, ""


def next_install_folder(template_key, registry=None):
    """为已安装项目的下一次安装生成默认目录名：「原名称(n)」，n 为第几个。"""
    template_key = str(template_key)
    item = supported_project(template_key) or {}
    default_path = str((item.get("default_spec") or {}).get("path") or template_key)
    base_name = Path(default_path.replace("\\", "/")).name or template_key
    projects = _projects(registry)
    used_keys = set(projects.keys())
    used_paths = set()
    for spec in projects.values():
        if isinstance(spec, dict) and spec.get("path"):
            used_paths.add(str(spec["path"]).replace("\\", "/").strip("/").lower())
    n = max(2, count_installed_copies(template_key, registry) + 1)
    while True:
        cand = "{0}({1})".format(base_name, n)
        if (
            cand not in used_keys
            and cand.lower() not in used_paths
            and not (config.ROOT / cand).exists()
        ):
            return cand, n
        n += 1


# -- 配置发现 -----------------------------------------------------------------
def _base_key(key, spec):
    return str(
        (spec or {}).get("_base_project")
        or (spec or {}).get("base")
        or (spec or {}).get("template")
        or key
    )


def discover_project_configs(key, spec=None):
    """返回 [(显示名, 取值)]：这个项目当前有哪些可选的配置。

    取值就是写进任务 config 字段、最终传给子项目的东西：
    MaaEnd = 实例名；BAAH / M7A = 配置文件名；BetterGI = 一条龙配置名。
    """
    spec = spec or _projects().get(str(key)) or {}
    base = _base_key(key, spec)
    store = config.config_dir_for(base, spec)
    found = []

    def _add(label, value=None):
        value = label if value is None else value
        if value and all(value != item[1] for item in found):
            found.append((str(label), str(value)))

    try:
        if base == "MaaEnd":
            candidates = [
                store / "mxu" / "config" / "mxu-MaaEnd.json",
                store / "mxu-MaaEnd.json",
            ]
            for path in candidates:
                if path.is_file():
                    data = json.loads(path.read_text(encoding="utf-8-sig"))
                    for inst in data.get("instances") or []:
                        if isinstance(inst, dict) and inst.get("name"):
                            _add(inst["name"])
                    break
            if not found:
                for pattern in ("*.json", "*.yaml", "*.yml"):
                    for item in sorted(store.glob(pattern)):
                        if item.name != "mxu-MaaEnd.json":
                            _add(item.stem)
        elif base == "BAAH":
            for item in sorted(store.glob("*.json")):
                _add(item.name)
        elif base == "BetterGI":
            for item in sorted((store / "User" / "OneDragon").glob("*.json")):
                _add(item.stem)
            for item in sorted(store.glob("*.json")):
                _add(item.stem)
        elif base == "March7thAssistant":
            for pattern in ("*.yaml", "*.yml"):
                for item in sorted(store.glob(pattern)):
                    _add(item.name)
        elif base == "OK-AzurPromilia":
            for label, val in OK_AP_TASKS:
                _add(label, val)
            for pattern in ("*.json", "*.yaml", "*.yml"):
                for item in sorted(store.glob(pattern)):
                    _add(item.name)
        else:
            for pattern in ("*.yml", "*.yaml", "*.json"):
                for item in sorted(store.glob(pattern)):
                    _add(item.name)
    except Exception as exc:
        log.warning("discover configs for %s failed: %s: %s", key, type(exc).__name__, exc)
    for name in (spec.get("config_name"), spec.get("instance")):
        if name:
            _add(name)
    return found


# -- 任务清单（chain.tasks） --------------------------------------------------
def _task_id_for(project, existing_ids):
    if project not in existing_ids:
        return project
    n = 2
    while "{0}#{1}".format(project, n) in existing_ids:
        n += 1
    return "{0}#{1}".format(project, n)


def load_tasks(settings=None, registry=None):
    """读出任务清单；settings 里还没有 chain.tasks 时按 chain.order 合成默认清单。"""
    settings = settings if settings is not None else config.settings()
    projects = _projects(registry)
    chain = settings.get("chain") or {}
    raw = chain.get("tasks")
    tasks = []
    if isinstance(raw, list) and raw:
        seen = set()
        for item in raw:
            if not isinstance(item, dict):
                continue
            project = str(item.get("project") or "")
            if project not in projects:
                continue
            tid = str(item.get("id") or "") or _task_id_for(project, seen)
            if tid in seen:
                tid = _task_id_for(project, seen)
            seen.add(tid)
            tasks.append({
                "id": tid,
                "project": project,
                "config": str(item.get("config") or ""),
                "enabled": bool(item.get("enabled", True)),
            })
        return tasks
    raw_order = listval.as_str_list(chain.get("order"), what="chain.order")
    order = [k for k in raw_order if k in projects]
    order += [k for k in projects if k not in order]
    hidden = set(
        listval.as_str_list(
            (settings.get("gui") or {}).get("hidden_projects"),
            what="gui.hidden_projects",
        )
    )
    for key in order:
        if key in hidden:
            continue
        tasks.append({"id": key, "project": key, "config": "", "enabled": True})
    return tasks


def save_tasks(tasks, registry=None):
    """把任务清单写回 settings.yaml（chain.tasks + chain.order），并清掉失效的并行块。"""
    projects = _projects(registry)
    clean = []
    for item in tasks:
        if str(item.get("project")) not in projects:
            continue
        clean.append({
            "id": str(item["id"]),
            "project": str(item["project"]),
            "config": str(item.get("config") or ""),
            "enabled": bool(item.get("enabled", True)),
        })
    ids = [t["id"] for t in clean]

    def mutate(settings):
        chain = settings.setdefault("chain", {})
        if not isinstance(chain, dict):
            chain = {}
            settings["chain"] = chain
        first_migration = not (isinstance(chain.get("tasks"), list) and chain.get("tasks"))
        chain["tasks"] = clean
        chain["order"] = ids
        blocks = []
        for block in chain.get("parallel_blocks") or []:
            if isinstance(block, (list, tuple)):
                kept = [str(k) for k in block if str(k) in ids]
                if len(kept) >= 2:
                    blocks.append(kept)
        if first_migration:
            # 从旧「分组」模式迁到任务模式：分组里本来就并行的成员保持并行
            used = {k for b in blocks for k in b}
            for group in (registry or config.registry()).get("groups") or []:
                members = [m for m in (group.get("members") or []) if m in ids]
                if group.get("parallel") and len(members) >= 2 and not (set(members) & used):
                    blocks.append(members)
                    used |= set(members)
        chain["parallel_blocks"] = blocks

    settings = config.settings()
    mutate(settings)
    config.save_yaml(config.SETTINGS_YAML, settings)
    return clean


def add_task(project, cfg="", settings=None, registry=None):
    tasks = load_tasks(settings, registry)
    tid = _task_id_for(project, {t["id"] for t in tasks})
    tasks.append({"id": tid, "project": project, "config": cfg or "", "enabled": True})
    save_tasks(tasks, registry)
    return tid


# -- 删除 / 安装 / 重装 ------------------------------------------------------
def _onerror(func, path, exc_info):
    try:
        os.chmod(path, stat.S_IWRITE)
        func(path)
    except Exception as exc:
        log.debug("rmtree retry failed for %s: %s", path, exc)


def _is_link(path):
    from . import configsync

    return configsync._is_link(Path(path))


def safe_remove_project_dir(project_dir, spec=None):
    """删除项目源码目录，但绝不碰 configs/<项目> 里的用户配置。

    项目里的 links（如 BAAH_CONFIGS、publish\\User）是指向 configs/ 的 junction：
    直接 rmtree 在部分 Python/Windows 组合下会顺着 junction 把用户配置一起删掉，
    所以先逐个摘链接（只摘链接本身，不碰目标）。
    """
    project_dir = Path(project_dir)
    if not project_dir.exists():
        return True
    for link in (spec or {}).get("links", []) or []:
        link_path = project_dir / link["link"]
        try:
            if link_path.exists() and _is_link(link_path):
                try:
                    os.unlink(link_path)
                except (OSError, PermissionError):
                    os.rmdir(link_path)
        except OSError as exc:
            log.warning("unlink %s failed: %s", link_path, exc)
    shutil.rmtree(project_dir, onerror=_onerror)
    return not project_dir.exists()


def delete_project(key, delete_files=False, bus=None):
    """从注册表与 settings 里摘掉项目；delete_files=True 时同时删源码目录。"""
    registry_data = config.load_yaml(config.PROJECTS_YAML, {}) or {}
    projects = registry_data.get("projects") or {}
    spec = copy.deepcopy(_projects().get(key) or {})
    projects.pop(key, None)
    for group in registry_data.get("groups") or []:
        if isinstance(group, dict) and isinstance(group.get("members"), list):
            group["members"] = [m for m in group["members"] if m != key]
    config.save_yaml(config.PROJECTS_YAML, registry_data)

    settings = config.settings()
    chain = settings.get("chain") or {}
    if isinstance(chain.get("tasks"), list):
        dropped = {t.get("id") for t in chain["tasks"] if isinstance(t, dict) and t.get("project") == key}
        chain["tasks"] = [t for t in chain["tasks"] if not (isinstance(t, dict) and t.get("project") == key)]
        chain["order"] = [k for k in (chain.get("order") or []) if k not in dropped]
        chain["parallel_blocks"] = [
            b for b in (chain.get("parallel_blocks") or [])
            if isinstance(b, list) and len([k for k in b if k not in dropped]) >= 2
        ]
        chain["parallel_blocks"] = [[k for k in b if k not in dropped] for b in chain["parallel_blocks"]]
    else:
        chain["order"] = [k for k in (chain.get("order") or []) if k != key]
        chain["parallel_blocks"] = [
            [k for k in b if k != key]
            for b in (chain.get("parallel_blocks") or [])
            if isinstance(b, list) and len([k for k in b if k != key]) >= 2
        ]
    settings["chain"] = chain
    gui = settings.setdefault("gui", {})
    gui["hidden_projects"] = [k for k in (gui.get("hidden_projects") or []) if k != key]
    config.save_yaml(config.SETTINGS_YAML, settings)

    removed = None
    if delete_files and spec:
        removed = safe_remove_project_dir(config.project_dir(spec), spec)
    if bus is not None:
        bus.emit({"project": "core", "kind": "project", "level": "info",
                  "message": "project removed: {0}{1}".format(key, " (files deleted)" if removed else "")})
    return True


def _stream(cmd, cwd, log_cb, timeout=3600):
    """跑子进程并把每一行输出实时交给 log_cb；返回退出码。"""
    try:
        proc = subprocess.Popen(
            [str(c) for c in cmd],
            cwd=str(cwd) if cwd else None,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=host_env(),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
        )
    except Exception as exc:
        log_cb("无法启动 {0}: {1}".format(cmd[0], exc))
        return -1
    try:
        for line in proc.stdout:
            line = line.rstrip()
            if line:
                log_cb(line)
        return proc.wait(timeout=timeout)
    except Exception as exc:
        proc.kill()
        log_cb("执行超时或中断: {0}".format(exc))
        return -1


def _ensure_spec(item, reg_key=None, target_folder=None):
    data = config.load_yaml(config.PROJECTS_YAML, {}) or {}
    projects = data.setdefault("projects", {})
    key = reg_key or item["key"]
    if key not in projects:
        spec = copy.deepcopy(item["default_spec"])
        if target_folder:
            spec["path"] = target_folder
            if target_folder != item["key"]:
                spec["template"] = item["key"]
                spec["nav_name"] = target_folder
                raw_dn = str(spec.get("display_name") or item["key"])
                if "（" in raw_dn:
                    spec["display_name"] = "{0}（{1}".format(target_folder, raw_dn.split("（", 1)[1])
                else:
                    spec["display_name"] = target_folder
                orig_cfg_dir = str(spec.get("config_dir") or "")
                prefix = item["key"] + "\\"
                prefix_slash = item["key"] + "/"
                if orig_cfg_dir.startswith(prefix):
                    spec["config_dir"] = target_folder + "\\" + orig_cfg_dir[len(prefix):]
                elif orig_cfg_dir.startswith(prefix_slash):
                    spec["config_dir"] = target_folder + "/" + orig_cfg_dir[len(prefix_slash):]
                else:
                    spec["config_dir"] = "configs\\{0}".format(target_folder)
        projects[key] = spec
        config.save_yaml(config.PROJECTS_YAML, data)
        return True
    return False


def _resolve_uv_python(version):
    """绕开 %APPDATA%\\uv\\python 下的版本别名 <JUNCTION> 装入点，避免 Windows os error 448。"""
    if os.name != "nt":
        return version
    raw = str(version or "").strip()
    if not raw or Path(raw).is_absolute():
        return raw
    base = os.environ.get("UV_PYTHON_INSTALL_DIR") or (
        str(Path(os.environ["APPDATA"]) / "uv" / "python") if os.environ.get("APPDATA") else ""
    )
    if not base:
        return raw
    base_dir = Path(base)
    if not base_dir.is_dir():
        return raw
    prefix = "cpython-{0}.".format(raw)
    try:
        candidates = sorted(
            (p for p in base_dir.iterdir() if p.is_dir() and p.name.startswith(prefix) and not _is_link(p)),
            key=lambda p: p.name,
            reverse=True,
        )
    except OSError:
        return raw
    for cand in candidates:
        exe = cand / "python.exe"
        if exe.is_file():
            return str(exe)
    return raw


def _rewrite_uv_args(uv_args):
    args = list(uv_args or [])
    out = []
    i = 0
    while i < len(args):
        if args[i] in ("--python", "-p") and i + 1 < len(args):
            out.append(args[i])
            out.append(_resolve_uv_python(args[i + 1]))
            i += 2
        else:
            out.append(args[i])
            i += 1
    return out


def _rollback_spec(reg_key):
    data = config.load_yaml(config.PROJECTS_YAML, {}) or {}
    projects = data.get("projects")
    if isinstance(projects, dict) and reg_key in projects:
        projects.pop(reg_key, None)
        config.save_yaml(config.PROJECTS_YAML, data)


def install_project(key, bus=None, log_cb=None, target_folder=None, instance_key=None):
    """克隆 + 构建 + 打监测补丁 + 建配置链接。支持多次安装到自定义文件夹。返回 (ok, message)。"""
    log_cb = log_cb or (lambda text: None)
    item = supported_project(key)
    if item is None:
        return False, "不支持安装的项目：{0}".format(key)

    clean_folder = None
    if target_folder is not None:
        ok, clean_folder, err = validate_folder_name(target_folder)
        if not ok:
            return False, err
    reg_key = str(instance_key or clean_folder or key)

    spec_added = _ensure_spec(item, reg_key=reg_key, target_folder=clean_folder)
    if spec_added:
        log_cb("已把 {0} 写入项目注册表".format(reg_key))
    spec = _projects().get(reg_key) or item["default_spec"]
    project_dir = config.project_dir(spec)
    has_git = (project_dir / ".git").exists()
    has_worktree = project_dir.exists() and any(p.name != ".git" for p in project_dir.iterdir())
    if has_git and not has_worktree:
        log_cb("检测到上次克隆中断残留的空 .git 目录，正在清理并重新克隆")
        shutil.rmtree(project_dir, ignore_errors=True)
        has_git = False
    if project_dir.exists() and not has_git and has_worktree:
        log_cb("目录已存在且不是 git 仓库，跳过克隆：{0}".format(project_dir))
    elif not has_git:
        log_cb("git clone {0}".format(item["clone_url"]))
        code = _stream(["git", "clone"] + list(item["clone_args"]) + [item["clone_url"], str(project_dir)],
                       config.ROOT, log_cb)
        if code != 0:
            if spec_added:
                _rollback_spec(reg_key)
            return False, "git clone 失败（退出码 {0}）".format(code)
    else:
        log_cb("源码已存在，跳过克隆")

    script = item.get("build_script")
    if script:
        script_path = config.ROOT / script
        log_cb("运行构建脚本 {0}".format(script))
        code = _stream(
            [
                "powershell",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                script_path,
                "-ProjectDir",
                str(project_dir),
                "-ProjectKey",
                reg_key,
            ],
            config.ROOT,
            log_cb,
        )
        if code != 0:
            if spec_added:
                _rollback_spec(reg_key)
            return False, "构建失败（退出码 {0}）".format(code)
    elif spec.get("launch_type", "python") == "python":
        rewritten = _rewrite_uv_args(item.get("uv_args"))
        has_lock = (project_dir / "uv.lock").is_file()
        if has_lock and "--frozen" not in rewritten and "--locked" not in rewritten:
            uv_cmd = ["uv", "sync", "--frozen"] + rewritten
            log_cb(" ".join(uv_cmd))
            code = _stream(uv_cmd, project_dir, log_cb)
            if code != 0:
                log_cb("uv sync --frozen 失败，尝试普通 uv sync…")
                uv_cmd = ["uv", "sync"] + rewritten
                log_cb(" ".join(uv_cmd))
                code = _stream(uv_cmd, project_dir, log_cb)
        else:
            uv_cmd = ["uv", "sync"] + rewritten
            log_cb(" ".join(uv_cmd))
            code = _stream(uv_cmd, project_dir, log_cb)
        if code != 0:
            if spec_added:
                _rollback_spec(reg_key)
            return False, "uv sync 失败（退出码 {0}）".format(code)

    try:
        import importlib.util

        s = importlib.util.spec_from_file_location("afk_patcher", config.MONITOR_KIT / "patcher.py")
        module = importlib.util.module_from_spec(s)
        s.loader.exec_module(module)
        module.cmd_apply(config.ROOT, [reg_key])
        log_cb("监测补丁已应用")
    except Exception as exc:
        log_cb("监测补丁应用出现问题：{0}".format(exc))
    try:
        from . import configsync

        for line in configsync.ensure_links(reg_key, spec):
            log_cb(line)
    except Exception as exc:
        log_cb("配置链接建立失败：{0}".format(exc))
    if bus is not None:
        bus.emit({"project": reg_key, "kind": "project", "level": "info", "message": "project installed"})
    return True, "安装完成"


def reinstall_project(key, spec=None, bus=None, log_cb=None):
    """删源码（保留 configs/<项目>）再装一遍。"""
    log_cb = log_cb or (lambda text: None)
    spec = spec or _projects().get(key) or {}
    template_key = str(spec.get("template") or key)
    if supported_project(template_key) is None:
        return False, "不支持重装的项目：{0}".format(key)
    raw_path = spec.get("path")
    target_folder = None
    if raw_path:
        ok_folder, clean_folder, _ = validate_folder_name(raw_path)
        if ok_folder:
            target_folder = clean_folder
    try:
        import importlib.util

        s = importlib.util.spec_from_file_location("afk_patcher", config.MONITOR_KIT / "patcher.py")
        module = importlib.util.module_from_spec(s)
        s.loader.exec_module(module)
        module.cmd_revert(config.ROOT, [key])
    except Exception as exc:
        log_cb("回滚监测补丁失败（忽略）：{0}".format(exc))
    if spec:
        log_cb("删除旧源码（用户配置保留在 configs/）")
        if not safe_remove_project_dir(config.project_dir(spec), spec):
            return False, "旧源码目录没能删干净，请关闭占用它的程序后重试"
    return install_project(
        template_key,
        bus=bus,
        log_cb=log_cb,
        target_folder=target_folder,
        instance_key=key,
    )
