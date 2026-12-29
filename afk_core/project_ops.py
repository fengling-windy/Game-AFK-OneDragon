"""项目生命周期操作：安装 / 重装 / 删除 / 配置发现 / 任务清单读写。

GUI 的「项目配置」页与「运行顺序」页只做展示，真正的磁盘与注册表改动都在这里，
这样可以脱离 Qt 单独测试。所有会碰用户配置的操作都遵守同一条底线：
**configs/<项目> 里的用户配置永远不被删除**（删除源码前先摘掉 junction）。
"""

import ast
import copy
import hashlib
import hmac
import json
import logging
import os
import re
import shutil
import stat
import subprocess
import tempfile
import threading
import urllib.request
import zipfile
from pathlib import Path
from urllib.parse import urlparse

from . import config, listval, scripts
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
            "error_patterns": [
                "go-service panicked",
                "FATAL:",
                "failed to initialize MAA framework",
                "failed to find symbol",
                "任务启动失败",
                "resolution check failed",
                "分辨率不符合要求",
                "任务已强制停止",
            ],
            "warn_patterns": ["Tasker\\.Task\\.Failed"],
            "finish_patterns": ["Tasker::run_task\\] \\| leave"],
            "update_hooks": [
                {
                    "type": "command",
                    "label": "setup-workspace",
                    "when": "changed",
                    "match_files": [
                        "tools/setup/",
                        "pyproject.toml",
                        "uv.lock",
                        "agent/go-service/go.mod",
                        "agent/go-service/go.sum",
                    ],
                    "cmd": ["uv", "run", "setup-workspace", "--update"],
                    "timeout_sec": 3600,
                },
                {
                    "type": "command",
                    "label": "pnpm install",
                    "when": "changed",
                    "match_files": ["package.json", "pnpm-lock.yaml"],
                    "cmd": ["pnpm.cmd", "install"],
                    "timeout_sec": 1800,
                },
                {
                    "type": "command",
                    "label": "build-and-install",
                    "when": "changed",
                    "match_files": ["agent/", "tools/setup/", "pyproject.toml", "uv.lock"],
                    "cmd": ["uv", "run", "build-and-install"],
                    "timeout_sec": 3600,
                },
            ],
        },
    },
    {
        "key": "ZenlessZoneZero-OneDragon",
        "display_name": "绝区零一条龙（PC 客户端）",
        "repo": "OneDragon-Anything/ZenlessZoneZero-OneDragon",
        "clone_url": "https://github.com/OneDragon-Anything/ZenlessZoneZero-OneDragon.git",
        "clone_args": [],
        "build_script": "setup/34_build_zzz.ps1",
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
    {
        "key": "MAA",
        "display_name": "MAA（明日方舟小助手 / 模拟器 ADB）",
        "repo": "MaaAssistantArknights/MaaAssistantArknights",
        "install_type": "github_release",
        "release_asset_pattern": r"^MAA-.*-win-x64\.zip$",
        "clone_url": "",
        "clone_args": [],
        "build_script": None,
        "default_spec": {
            "display_name": "MAA（明日方舟小助手 / 模拟器 ADB）",
            "nav_name": "明日方舟 (MAA)",
            "repo": "MaaAssistantArknights/MaaAssistantArknights",
            "install_type": "github_release",
            "release_asset_pattern": r"^MAA-.*-win-x64\.zip$",
            "enabled": True,
            "launch_type": "exe",
            "path": "MAA",
            "exe": "MAA.exe",
            "args": [],
            "gui": {"exe": "MAA.exe", "args": ["--skip-startup-auto-run"]},
            "config_name": "Default",
            "retry": 1,
            "hang_timeout": 900,
            "require_finish": True,
            "min_runtime_sec": 30,
            "stop_on_finish": True,
            "stop_on_finish_delay_sec": 15,
            "stop_on_error": True,
            "stop_on_error_delay_sec": 10,
            "manage_emulator": False,
            "stream_log_files": True,
            "config_dir": "configs\\MAA",
            "links": [
                {"link": "config", "store": "config"},
                {"link": "debug", "store": "debug"},
            ],
            "sync_files": [],
            "log_files": ["debug\\gui.log"],
            "success_patterns": [
                "任务已全部完成",
                "All tasks completed",
                "Shutdown called by .CheckAfterCompleted.",
            ],
            "error_patterns": [
                "游戏掉线，停止任务",
                "连接失败",
                "未检测到.*(设备|模拟器)",
                "ADB.*失败",
                "Adb.*failed",
                "Failed to connect",
                "Unhandled exception",
                "\\[FTL\\]",
            ],
            "warn_patterns": [
                "任务出错:",
                "可用干员不足",
            ],
            "finish_patterns": [
                "任务已全部完成",
                "All tasks completed",
                "Shutdown called by .CheckAfterCompleted.",
            ],
        },
    },
]

# OK-AzurPromilia src/config.py 常见 onetime_tasks 类的中文名称映射
_OK_AP_TASK_LABELS = {
    "DailyTask": "日常一条龙",
    "HomeDailyTask": "家园日常",
    "CommissionDailyTask": "委托日常",
    "ClaimDailyTask": "奖励领取",
    "HomeOrderTask": "家园订单",
    "RunRouteTask": "自动跑图",
    "AutoJengaTask": "自动叠叠乐",
    "AutoRhythmTask": "自动音游",
    "TreasureUnlockTask": "宝箱解锁",
}

# OK-AzurPromilia 未安装或无法解析 src/config.py 时的静态兜底列表
OK_AP_TASKS = [
    ("1 - 日常一条龙 (DailyTask)", "1"),
    ("2 - 家园日常 (HomeDailyTask)", "2"),
    ("3 - 委托日常 (CommissionDailyTask)", "3"),
    ("4 - 奖励领取 (ClaimDailyTask)", "4"),
    ("5 - 家园订单 (HomeOrderTask)", "5"),
    ("6 - 自动跑图 (RunRouteTask)", "6"),
]


def _extract_ok_ap_task_name(project_dir, module_name, class_name):
    """尝试从任务模块源码 AST 中静态提取 self.name 字符串，不执行第三方代码。"""
    if not module_name:
        return ""
    mod_file = Path(project_dir).joinpath(*module_name.split(".")).with_suffix(".py")
    if not mod_file.is_file():
        return ""
    try:
        tree = ast.parse(mod_file.read_text(encoding="utf-8-sig", errors="ignore"), filename=str(mod_file))
    except (OSError, SyntaxError):
        return ""
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == class_name:
            for sub in ast.walk(node):
                if isinstance(sub, ast.Assign):
                    for target in sub.targets:
                        if (
                            isinstance(target, ast.Attribute)
                            and isinstance(target.value, ast.Name)
                            and target.value.id == "self"
                            and target.attr == "name"
                            and isinstance(sub.value, ast.Constant)
                            and isinstance(sub.value.value, str)
                            and sub.value.value.strip()
                        ):
                            return sub.value.value.strip()
    return ""


def discover_ok_ap_tasks(project_dir, include_test=False):
    """静态解析 OK-AzurPromilia/src/config.py 中的 onetime_tasks 1-based 任务编号。"""
    cfg_path = Path(project_dir) / "src" / "config.py"
    if not cfg_path.is_file():
        return []
    try:
        tree = ast.parse(cfg_path.read_text(encoding="utf-8-sig", errors="ignore"), filename=str(cfg_path))
    except (OSError, SyntaxError) as exc:
        log.warning("parse OK-AzurPromilia config.py failed: %s", exc)
        return []

    raw_entries = None
    for node in ast.walk(tree):
        if not isinstance(node, ast.Dict):
            continue
        for k_node, v_node in zip(node.keys, node.values, strict=False):
            if (
                isinstance(k_node, ast.Constant)
                and k_node.value == "onetime_tasks"
                and isinstance(v_node, (ast.List, ast.Tuple))
            ):
                raw_entries = v_node.elts
                break
        if raw_entries is not None:
            break

    if not raw_entries:
        return []

    tasks = []
    for idx, elt in enumerate(raw_entries, start=1):
        if not isinstance(elt, (ast.List, ast.Tuple)) or len(elt.elts) < 2:
            continue
        mod_node, cls_node = elt.elts[0], elt.elts[1]
        if not (
            isinstance(mod_node, ast.Constant)
            and isinstance(mod_node.value, str)
            and isinstance(cls_node, ast.Constant)
            and isinstance(cls_node.value, str)
        ):
            continue
        mod_name = mod_node.value.strip()
        cls_name = cls_node.value.strip()
        if not cls_name:
            continue
        if not include_test and (".test." in mod_name.lower() or cls_name.startswith("Test")):
            continue
        cn_name = _OK_AP_TASK_LABELS.get(cls_name) or _extract_ok_ap_task_name(project_dir, mod_name, cls_name)
        if cn_name and cn_name != cls_name:
            label = "{0} - {1} ({2})".format(idx, cn_name, cls_name)
        else:
            label = "{0} - {1}".format(idx, cls_name)
        tasks.append((label, str(idx)))
    return tasks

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
    if scripts.is_script_project(key):
        entry = scripts.get_script(key)
        if entry and entry.get("name"):
            return str(entry["name"])
        return scripts.script_id_from_key(key)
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


_INVALID_FOLDER_CHARS = config.INVALID_FILENAME_CHARS
_WIN_RESERVED_NAMES = config.WIN_RESERVED_NAMES


def validate_folder_name(name):
    """校验用户自定义项目文件夹名称（单个目录名，不含路径分隔符、非法字符与 Windows 保留设备名）。"""
    text = str(name or "").strip()
    if not text:
        return False, "", "文件夹名称不能为空"
    if text in (".", ".."):
        return False, "", "不能使用 . 或 .. 作为文件夹名称"
    if any(ch in _INVALID_FOLDER_CHARS or ord(ch) < 32 for ch in text):
        return False, "", '不能包含 / \\ : * ? " < > | 等非法字符'
    if text.endswith("."):
        return False, "", "文件夹名称不能以点号结尾"
    if config.is_reserved_win_name(text):
        base = text.split(".", 1)[0].rstrip(" ").upper()
        return False, "", "不能使用 Windows 保留设备名：{0}".format(base)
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
            dynamic_tasks = []
            try:
                if spec.get("path"):
                    dynamic_tasks = discover_ok_ap_tasks(config.project_dir(spec))
            except OSError:
                dynamic_tasks = []
            for label, val in (dynamic_tasks or OK_AP_TASKS):
                _add(label, val)
            for pattern in ("*.json", "*.yaml", "*.yml"):
                for item in sorted(store.glob(pattern)):
                    _add(item.name)
        elif base == "MAA":
            project_dir = None
            try:
                if spec.get("path"):
                    project_dir = config.project_dir(spec)
            except OSError:
                project_dir = None
            candidates = [
                store / "config" / "gui.new.json",
                store / "gui.new.json",
                store / "config" / "gui.json",
                store / "gui.json",
            ]
            if project_dir is not None:
                candidates.extend([
                    project_dir / "config" / "gui.new.json",
                    project_dir / "config" / "gui.json",
                ])
            for path in candidates:
                if not path.is_file():
                    continue
                try:
                    data = json.loads(path.read_text(encoding="utf-8-sig"))
                except (OSError, ValueError):
                    continue
                cfgs = data.get("Configurations")
                if isinstance(cfgs, dict) and cfgs:
                    for cfg_name in cfgs.keys():
                        _add(cfg_name)
                    break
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


# -- 任务清单与多运行顺序配置（chain.profiles / chain.tasks） -----------------
DEFAULT_CHAIN_PROFILE_ID = "default"
DEFAULT_CHAIN_PROFILE_NAME = "默认"


def _is_valid_task_project(project_key, projects):
    if project_key in (projects or {}):
        return True
    if scripts.is_script_project(project_key):
        return scripts.script_exists(project_key)
    return False


def _task_id_for(project, existing_ids):
    if project not in existing_ids:
        return project
    n = 2
    while "{0}#{1}".format(project, n) in existing_ids:
        n += 1
    return "{0}#{1}".format(project, n)


def _clean_task_list(raw, projects):
    tasks = []
    if not isinstance(raw, list):
        return tasks
    seen = set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        project = str(item.get("project") or "")
        if not _is_valid_task_project(project, projects):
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


def _clean_parallel_blocks(raw_blocks, valid_ids):
    id_set = set(valid_ids or ())
    blocks = []
    for block in listval.as_str_groups(raw_blocks, what="chain.parallel_blocks"):
        kept = [str(k) for k in block if str(k) in id_set]
        if len(kept) >= 2:
            blocks.append(kept)
    return blocks


def _synthesize_legacy_tasks(settings, projects):
    chain = (settings or {}).get("chain") or {}
    raw = chain.get("tasks")
    if isinstance(raw, list) and raw:
        return _clean_task_list(raw, projects)
    raw_order = listval.as_str_list(chain.get("order"), what="chain.order")
    order = [k for k in raw_order if k in projects]
    order += [k for k in projects if k not in order]
    hidden = set(
        listval.as_str_list(
            ((settings or {}).get("gui") or {}).get("hidden_projects"),
            what="gui.hidden_projects",
        )
    )
    return [
        {"id": key, "project": key, "config": "", "enabled": True}
        for key in order
        if key not in hidden
    ]


def load_chain_profiles(settings=None, registry=None):
    """读出全部运行顺序配置，返回 (active_id, profiles_dict)。

    兼容旧配置：若 settings.chain.profiles 尚未建立，则自动按现有 chain.tasks/order/parallel_blocks
    合成 default（默认顺序）配置。
    """
    settings = settings if settings is not None else config.settings()
    projects = _projects(registry)
    chain = (settings or {}).get("chain") or {}
    raw_profiles = chain.get("profiles")
    profiles = {}
    if isinstance(raw_profiles, dict) and raw_profiles:
        for raw_pid, entry in raw_profiles.items():
            pid = str(raw_pid or "").strip()
            if not pid or not isinstance(entry, dict):
                continue
            name = str(entry.get("name") or "").strip() or (
                DEFAULT_CHAIN_PROFILE_NAME if pid == DEFAULT_CHAIN_PROFILE_ID else pid
            )
            if pid == DEFAULT_CHAIN_PROFILE_ID and name == "默认顺序":
                name = DEFAULT_CHAIN_PROFILE_NAME
            if isinstance(entry.get("tasks"), list):
                tasks = _clean_task_list(entry.get("tasks"), projects)
            else:
                raw_order = listval.as_str_list(entry.get("order"), what="chain.profiles.order")
                tasks = [
                    {"id": k, "project": k, "config": "", "enabled": True}
                    for k in raw_order
                    if k in projects
                ]
            ids = [t["id"] for t in tasks]
            blocks = _clean_parallel_blocks(entry.get("parallel_blocks"), ids)
            profiles[pid] = {
                "id": pid,
                "name": name,
                "tasks": tasks,
                "order": ids,
                "parallel_blocks": blocks,
            }
    if not profiles:
        tasks = _synthesize_legacy_tasks(settings, projects)
        ids = [t["id"] for t in tasks]
        blocks = _clean_parallel_blocks(chain.get("parallel_blocks"), ids)
        profiles[DEFAULT_CHAIN_PROFILE_ID] = {
            "id": DEFAULT_CHAIN_PROFILE_ID,
            "name": DEFAULT_CHAIN_PROFILE_NAME,
            "tasks": tasks,
            "order": ids,
            "parallel_blocks": blocks,
        }
    active = str(chain.get("active_profile") or "").strip()
    if active not in profiles:
        active = DEFAULT_CHAIN_PROFILE_ID if DEFAULT_CHAIN_PROFILE_ID in profiles else next(iter(profiles))
    return active, profiles


def list_chain_profiles(settings=None, registry=None):
    """返回 [(profile_id, display_name), ...]，默认顺序排在最前。"""
    _active, profiles = load_chain_profiles(settings, registry)
    ordered = []
    if DEFAULT_CHAIN_PROFILE_ID in profiles:
        ordered.append((DEFAULT_CHAIN_PROFILE_ID, profiles[DEFAULT_CHAIN_PROFILE_ID]["name"]))
    for pid, entry in profiles.items():
        if pid != DEFAULT_CHAIN_PROFILE_ID:
            ordered.append((pid, entry["name"]))
    return ordered


def resolve_chain_profile(settings=None, registry=None, profile_id=None):
    """按 profile_id 解析配置；未指定或已删除时自动回退到当前激活配置。返回 (resolved_id, profile_dict)。"""
    active, profiles = load_chain_profiles(settings, registry)
    wanted = str(profile_id or "").strip()
    if wanted and wanted in profiles:
        return wanted, profiles[wanted]
    return active, profiles[active]


def _ensure_profiles_in_settings(settings, registry=None):
    """在内存中的 settings['chain'] 补齐 profiles 结构并返回 (chain, active_id)。"""
    active, profiles = load_chain_profiles(settings, registry)
    chain = settings.setdefault("chain", {})
    if not isinstance(chain, dict):
        chain = {}
        settings["chain"] = chain
    stored = {}
    for pid, entry in profiles.items():
        stored[pid] = {
            "name": entry["name"],
            "tasks": list(entry["tasks"]),
            "order": list(entry["order"]),
            "parallel_blocks": [list(b) for b in entry["parallel_blocks"]],
        }
    chain["profiles"] = stored
    chain["active_profile"] = active
    return chain, active


def _mirror_active_profile(chain):
    profiles = chain.get("profiles") or {}
    active = str(chain.get("active_profile") or "")
    if active not in profiles and profiles:
        active = next(iter(profiles))
        chain["active_profile"] = active
    entry = profiles.get(active)
    if isinstance(entry, dict):
        chain["tasks"] = list(entry.get("tasks") or [])
        chain["order"] = list(entry.get("order") or [t["id"] for t in chain["tasks"] if isinstance(t, dict)])
        chain["parallel_blocks"] = [list(b) for b in (entry.get("parallel_blocks") or [])]


def load_tasks(settings=None, registry=None, profile_id=None):
    """读出指定配置（默认当前激活配置）的任务清单。"""
    _pid, prof = resolve_chain_profile(settings, registry, profile_id=profile_id)
    return [dict(t) for t in prof["tasks"]]


def load_parallel_blocks(settings=None, registry=None, profile_id=None):
    """读出指定配置（默认当前激活配置）的并行块列表。"""
    _pid, prof = resolve_chain_profile(settings, registry, profile_id=profile_id)
    return [list(b) for b in prof["parallel_blocks"]]


def save_tasks(tasks, registry=None, profile_id=None, parallel_blocks=None):
    """把任务清单写回指定配置（默认当前激活配置），并同步镜像顶层 chain.tasks/order/parallel_blocks。"""
    projects = _projects(registry)
    clean = _clean_task_list(tasks, projects)
    ids = [t["id"] for t in clean]

    settings = config.settings()
    first_migration = not (
        isinstance((settings.get("chain") or {}).get("tasks"), list)
        and (settings.get("chain") or {}).get("tasks")
    ) and not isinstance((settings.get("chain") or {}).get("profiles"), dict)
    chain, active = _ensure_profiles_in_settings(settings, registry)
    target_pid = str(profile_id or "").strip() or active
    if target_pid not in chain["profiles"]:
        target_pid = active
    entry = chain["profiles"][target_pid]
    entry["tasks"] = clean
    entry["order"] = ids
    raw_blocks = parallel_blocks if parallel_blocks is not None else entry.get("parallel_blocks")
    blocks = _clean_parallel_blocks(raw_blocks, ids)
    if first_migration and target_pid == DEFAULT_CHAIN_PROFILE_ID:
        used = {k for b in blocks for k in b}
        for group in (registry or config.registry()).get("groups") or []:
            members = [m for m in (group.get("members") or []) if m in ids]
            if group.get("parallel") and len(members) >= 2 and not (set(members) & used):
                blocks.append(members)
                used |= set(members)
    entry["parallel_blocks"] = blocks
    _mirror_active_profile(chain)
    config.save_yaml(config.SETTINGS_YAML, settings)
    return clean


def save_parallel_blocks(blocks, registry=None, profile_id=None):
    """把并行块写回指定配置（默认当前激活配置），并同步顶层镜像。"""
    settings = config.settings()
    chain, active = _ensure_profiles_in_settings(settings, registry)
    target_pid = str(profile_id or "").strip() or active
    if target_pid not in chain["profiles"]:
        target_pid = active
    entry = chain["profiles"][target_pid]
    ids = [t["id"] for t in (entry.get("tasks") or []) if isinstance(t, dict) and t.get("id")]
    entry["parallel_blocks"] = _clean_parallel_blocks(blocks, ids)
    _mirror_active_profile(chain)
    config.save_yaml(config.SETTINGS_YAML, settings)
    return [list(b) for b in entry["parallel_blocks"]]


def switch_chain_profile(profile_id, registry=None):
    """切换当前激活的运行顺序配置并同步顶层 chain.tasks/order/parallel_blocks。"""
    settings = config.settings()
    chain, active = _ensure_profiles_in_settings(settings, registry)
    pid = str(profile_id or "").strip()
    if pid not in chain["profiles"]:
        return active, chain["profiles"][active]["name"]
    chain["active_profile"] = pid
    _mirror_active_profile(chain)
    config.save_yaml(config.SETTINGS_YAML, settings)
    return pid, chain["profiles"][pid]["name"]


def create_chain_profile(name, clone_from=None, registry=None, activate=True):
    """新建一个运行顺序配置（可复制已有配置或空白起步），返回 (new_id, display_name)。"""
    display = str(name or "").strip()
    if not display:
        raise ValueError("配置名称不能为空")
    settings = config.settings()
    chain, active = _ensure_profiles_in_settings(settings, registry)
    existing = set(chain["profiles"].keys())
    idx = 1
    while "profile_{0}".format(idx) in existing:
        idx += 1
    new_pid = "profile_{0}".format(idx)
    if clone_from:
        src_pid = str(clone_from).strip()
        src = chain["profiles"].get(src_pid) or chain["profiles"].get(active) or {}
        tasks = [dict(t) for t in (src.get("tasks") or [])]
        order = list(src.get("order") or [t["id"] for t in tasks])
        blocks = [list(b) for b in (src.get("parallel_blocks") or [])]
    else:
        tasks, order, blocks = [], [], []
    chain["profiles"][new_pid] = {
        "name": display,
        "tasks": tasks,
        "order": order,
        "parallel_blocks": blocks,
    }
    if activate:
        chain["active_profile"] = new_pid
    _mirror_active_profile(chain)
    config.save_yaml(config.SETTINGS_YAML, settings)
    return new_pid, display


def rename_chain_profile(profile_id, new_name, registry=None):
    display = str(new_name or "").strip()
    if not display:
        raise ValueError("配置名称不能为空")
    settings = config.settings()
    chain, _active = _ensure_profiles_in_settings(settings, registry)
    pid = str(profile_id or "").strip()
    if pid not in chain["profiles"]:
        raise KeyError("未找到运行顺序配置：{0}".format(pid))
    chain["profiles"][pid]["name"] = display
    config.save_yaml(config.SETTINGS_YAML, settings)
    return pid, display


def delete_chain_profile(profile_id, registry=None):
    """删除运行顺序配置（至少保留 1 份），并清理定时/空闲中指向它的失效引用。"""
    settings = config.settings()
    chain, active = _ensure_profiles_in_settings(settings, registry)
    pid = str(profile_id or "").strip()
    if pid not in chain["profiles"]:
        return False, "配置不存在", active
    if len(chain["profiles"]) <= 1:
        return False, "至少需要保留一个运行顺序配置", active
    removed_name = chain["profiles"][pid].get("name") or pid
    chain["profiles"].pop(pid, None)
    if active == pid:
        new_active = (
            DEFAULT_CHAIN_PROFILE_ID
            if DEFAULT_CHAIN_PROFILE_ID in chain["profiles"]
            else next(iter(chain["profiles"]))
        )
        chain["active_profile"] = new_active
    else:
        new_active = active
    _mirror_active_profile(chain)
    for sec_key in ("schedule", "idle"):
        sec = settings.get(sec_key)
        if isinstance(sec, dict) and str(sec.get("profile") or "").strip() == pid:
            sec["profile"] = ""
    config.save_yaml(config.SETTINGS_YAML, settings)
    return True, removed_name, new_active


def add_task(project, cfg="", settings=None, registry=None, profile_id=None):
    tasks = load_tasks(settings, registry, profile_id=profile_id)
    tid = _task_id_for(project, {t["id"] for t in tasks})
    tasks.append({"id": tid, "project": project, "config": cfg or "", "enabled": True})
    save_tasks(tasks, registry, profile_id=profile_id)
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


def _preserve_embedded_config(project_dir, spec=None, key=None):
    """若项目配置目录位于源码目录内部（如 ZenlessZoneZero-OneDragon/config），
    删除源码前将其完整备份到 configs/<项目>/ 下，避免用户配置随源码一同被删。

    返回 (ok, backup_dir_or_None, original_rel_path_or_None)。
    """
    spec = spec or {}
    target_res = Path(project_dir).resolve(strict=False)
    proj_name = str(key or spec.get("template") or Path(project_dir).name or "project").strip()
    cfg_dir = config.config_dir_for(proj_name, spec)
    if not cfg_dir.exists() or _is_link(cfg_dir):
        return True, None, None
    try:
        cfg_res = cfg_dir.resolve(strict=False)
    except OSError:
        return False, None, None
    if not cfg_res.is_relative_to(target_res):
        return True, None, None
    try:
        rel_inside = cfg_res.relative_to(target_res)
    except ValueError:
        return True, None, None

    safe_root = config.ROOT / "configs" / config.safe_fs_slug(proj_name)
    dest = safe_root / (rel_inside.name or "config")
    if dest.exists():
        import time as _time

        dest = safe_root / "{0}_backup_{1}".format(rel_inside.name or "config", _time.strftime("%Y%m%d_%H%M%S"))
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(cfg_res, dest, dirs_exist_ok=False)
        # 确认备份目录已落地且包含内容（源目录非空时备份也须非空）
        if any(cfg_res.iterdir()) and not any(dest.iterdir()):
            log.error("embedded config backup appears empty: %s -> %s", cfg_res, dest)
            return False, None, None
        log.info("preserved embedded config %s -> %s", cfg_res, dest)
        return True, dest, rel_inside
    except Exception as exc:
        log.error("failed to preserve embedded config %s -> %s: %s", cfg_res, dest, exc)
        return False, None, None


def safe_remove_project_dir(project_dir, spec=None, key=None):
    """删除项目源码目录，但绝不碰 configs/<项目> 里的用户配置；
    若配置目录内嵌在源码树中（如绝区零一条龙），先备份到 configs/ 并校验通过后再删。
    """
    project_dir = Path(project_dir)
    try:
        root_res = config.ROOT.resolve()
        configs_res = (config.ROOT / "configs").resolve(strict=False)
        target_res = project_dir.resolve(strict=False)
        protected = {
            root_res,
            configs_res,
            config.LOGS_DIR.resolve(strict=False),
            config.MONITOR_KIT.resolve(strict=False),
        }
        if (
            not target_res.is_relative_to(root_res)
            or target_res in protected
            or target_res.is_relative_to(configs_res)
        ):
            log.error("refused to remove out-of-bounds or protected dir: %s", target_res)
            return False
    except (OSError, ValueError) as exc:
        log.error("refused to remove dir %s (resolve failed): %s", project_dir, exc)
        return False
    if not project_dir.exists() and not _is_link(project_dir):
        return True
    ok_backup, _backup_dir, _rel_inside = _preserve_embedded_config(project_dir, spec=spec, key=key)
    if not ok_backup:
        log.error("aborted removing %s because embedded config could not be preserved", project_dir)
        return False
    for link in (spec or {}).get("links", []) or []:
        link_path = project_dir / link["link"]
        try:
            lp_parent = link_path.parent.resolve(strict=False)
            if not lp_parent.is_relative_to(target_res):
                log.warning("skip out-of-bounds link %s", link_path)
                continue
            if _is_link(link_path):
                try:
                    os.unlink(link_path)
                except (OSError, PermissionError):
                    os.rmdir(link_path)
        except OSError as exc:
            log.warning("unlink %s failed: %s", link_path, exc)
    from . import configsync

    _removed_links, failed_links = configsync.unlink_links_in_tree(project_dir)
    if failed_links:
        log.error(
            "aborted removing %s because link/junction could not be unlinked safely: %s",
            project_dir,
            ", ".join(str(p) for p in failed_links),
        )
        return False
    if project_dir.exists():
        shutil.rmtree(project_dir, onerror=_onerror)
    return not project_dir.exists() and not _is_link(project_dir)


def delete_project(key, delete_files=False, bus=None):
    """从注册表与 settings 里摘掉项目；delete_files=True 时先安全备份内嵌配置并删源码目录。"""
    registry_data = config.load_yaml(config.PROJECTS_YAML, {}) or {}
    projects = registry_data.get("projects") or {}
    spec = copy.deepcopy(_projects().get(key) or {})
    removed = None
    if delete_files and spec:
        removed = safe_remove_project_dir(config.project_dir(spec), spec, key=key)
        if not removed:
            # 源码删除或内嵌配置备份失败时中止，不提前破坏注册表与 settings
            return False
    projects.pop(key, None)
    for group in registry_data.get("groups") or []:
        if isinstance(group, dict) and isinstance(group.get("members"), list):
            group["members"] = [m for m in group["members"] if m != key]
    config.save_yaml(config.PROJECTS_YAML, registry_data)

    settings = config.settings()
    chain = settings.get("chain") or {}
    if isinstance(chain.get("profiles"), dict):
        for entry in chain["profiles"].values():
            if not isinstance(entry, dict):
                continue
            if isinstance(entry.get("tasks"), list):
                dropped = {
                    t.get("id") for t in entry["tasks"]
                    if isinstance(t, dict) and t.get("project") == key
                }
                entry["tasks"] = [
                    t for t in entry["tasks"]
                    if not (isinstance(t, dict) and t.get("project") == key)
                ]
                entry["order"] = [k for k in (entry.get("order") or []) if k not in dropped]
                entry["parallel_blocks"] = [
                    [k for k in b if k not in dropped]
                    for b in (entry.get("parallel_blocks") or [])
                    if isinstance(b, list) and len([k for k in b if k not in dropped]) >= 2
                ]
        _mirror_active_profile(chain)
    elif isinstance(chain.get("tasks"), list):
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

    if bus is not None:
        bus.emit({"project": "core", "kind": "project", "level": "info",
                  "message": "project removed: {0}{1}".format(key, " (files deleted)" if removed else "")})
    return True


def _stream(cmd, cwd, log_cb, timeout=3600):
    """跑子进程并把每一行输出实时交给 log_cb；严格执行 timeout 截止时间，返回退出码。"""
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

    def _reader():
        try:
            if proc.stdout is None:
                return
            for line in proc.stdout:
                line = line.rstrip()
                if line:
                    log_cb(line)
        except Exception:
            pass

    reader_thread = threading.Thread(target=_reader, daemon=True, name="afk-stream-reader")
    reader_thread.start()
    try:
        code = proc.wait(timeout=timeout)
        reader_thread.join(timeout=5.0)
        return code
    except Exception as exc:
        try:
            proc.kill()
        except Exception:
            pass
        try:
            proc.wait(timeout=5.0)
        except Exception:
            pass
        reader_thread.join(timeout=2.0)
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


_RELEASE_VERSION_FILE = ".afk_release_version"


def _read_github_token():
    """读取可用的 ASCII GitHub Token（忽略中文占位说明），用于提升 API 限额。"""
    candidates = [os.environ.get("GITHUB_TOKEN", ""), os.environ.get("GH_TOKEN", "")]
    token_file = config.CORE_CONFIG_DIR / "github_token.txt"
    if token_file.is_file():
        try:
            for line in token_file.read_text(encoding="utf-8", errors="ignore").splitlines():
                line = line.strip()
                if line and not line.startswith("#"):
                    candidates.append(line)
                    break
        except OSError:
            pass
    for raw in candidates:
        tok = str(raw or "").strip()
        if not tok or len(tok) < 16 or any(ch.isspace() for ch in tok):
            continue
        try:
            tok.encode("ascii")
        except UnicodeEncodeError:
            continue
        return tok
    return ""


def read_release_version(project_dir):
    """读取预编译发行版项目（如 MAA）的本地版本号。"""
    path = Path(project_dir)
    if not path.is_dir():
        return ""
    marker = path / _RELEASE_VERSION_FILE
    marker_ver = ""
    marker_mtime = -1.0
    if marker.is_file():
        try:
            marker_ver = marker.read_text(encoding="utf-8", errors="ignore").strip()
            marker_mtime = marker.stat().st_mtime
        except OSError:
            pass
    gui_ver = ""
    gui_mtime = -1.0
    gui_new = path / "config" / "gui.new.json"
    if gui_new.is_file():
        try:
            data = json.loads(gui_new.read_text(encoding="utf-8-sig"))
            upd = data.get("Update")
            if isinstance(upd, dict):
                gui_ver = str(upd.get("Name") or "").strip()
                gui_mtime = gui_new.stat().st_mtime
        except (OSError, ValueError):
            pass
    if marker_ver and gui_ver:
        return marker_ver if marker_mtime >= gui_mtime else gui_ver
    return gui_ver or marker_ver


_SHA256_HEX_RE = re.compile(r"^[0-9a-fA-F]{64}$")
MAX_RELEASE_DOWNLOAD_BYTES = 2 * 1024 ** 3  # 2 GiB
MAX_EXTRACT_BYTES = 4 * 1024 ** 3           # 4 GiB
MAX_EXTRACT_ENTRIES = 20000
_MAX_CHECKSUM_BYTES = 1024 * 1024           # 1 MiB


def _parse_sha256_digest(raw):
    """解析 GitHub API digest（如 'sha256:...'）或 64 位十六进制 SHA-256。"""
    text = str(raw or "").strip()
    if not text:
        return ""
    if text.lower().startswith("sha256:"):
        text = text.split(":", 1)[1].strip()
    return text.lower() if _SHA256_HEX_RE.match(text) else ""


def _find_release_checksum_url(assets, asset_name):
    """在同 Release 资产中寻找与目标资产配套的 SHA-256 校验和文件下载链接。"""
    target_low = str(asset_name or "").lower()
    exact_names = {
        target_low + ".sha256",
        target_low + ".sha256sum",
        target_low + ".sha256.txt",
    }
    generic_names = {"sha256sums", "sha256sums.txt", "checksums.txt", "sha256.txt"}
    generic_url = ""
    for asset in assets or ():
        name = str(asset.get("name") or "").strip()
        url = str(asset.get("browser_download_url") or "").strip()
        if not name or not url:
            continue
        low = name.lower()
        if low in exact_names:
            return url
        if not generic_url and low in generic_names:
            generic_url = url
    return generic_url


_GITHUB_REPO_RE = re.compile(r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$")
_TRUSTED_RELEASE_HOSTS = frozenset({
    "api.github.com",
    "github.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
    "codeload.github.com",
})


def _is_trusted_release_url(url):
    try:
        parsed = urlparse(str(url or "").strip())
        if parsed.scheme.lower() != "https":
            return False
        host = (parsed.hostname or "").lower()
        return host in _TRUSTED_RELEASE_HOSTS or host.endswith(".githubusercontent.com")
    except Exception:
        return False


class _SafeHttpsRedirectHandler(urllib.request.HTTPRedirectHandler):
    """防止跨站重定向泄漏 Authorization 头，并拒绝降级到非 HTTPS 链接。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new_parsed = urlparse(str(newurl or ""))
        if new_parsed.scheme.lower() != "https":
            raise urllib.error.HTTPError(
                newurl, code, "refused non-HTTPS redirect", headers, fp
            )
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is not None:
            old_host = (urlparse(req.full_url).hostname or "").lower()
            new_host = (new_parsed.hostname or "").lower()
            if old_host != new_host:
                for hdr in ("Authorization", "authorization"):
                    new_req.headers.pop(hdr, None)
                    new_req.unredirected_hdrs.pop(hdr, None)
        return new_req


_GITHUB_OPENER = urllib.request.build_opener(_SafeHttpsRedirectHandler)


def _fetch_expected_sha256_from_url(checksum_url, asset_name, headers, timeout=30):
    """从 Release 配套校验和文本中提取指定资产的 SHA-256；失败或未命中返回空串。"""
    if not _is_trusted_release_url(checksum_url):
        return ""
    try:
        req = urllib.request.Request(checksum_url, headers=headers)
        with _GITHUB_OPENER.open(req, timeout=timeout) as resp:
            raw = resp.read(_MAX_CHECKSUM_BYTES + 1)
        if len(raw) > _MAX_CHECKSUM_BYTES:
            return ""
        text = raw.decode("utf-8", errors="ignore")
    except Exception as exc:
        log.debug("fetch checksum file %s failed: %s", checksum_url, exc)
        return ""
    target_low = str(asset_name or "").lower()
    lines = [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.strip().startswith("#")]
    if len(lines) == 1:
        parts = lines[0].split()
        if len(parts) == 1:
            return _parse_sha256_digest(parts[0])
    for line in lines:
        parts = line.split()
        if len(parts) < 2:
            continue
        cand_hash = _parse_sha256_digest(parts[0])
        if not cand_hash:
            continue
        fname = parts[-1].lstrip("*").replace("\\", "/").rsplit("/", 1)[-1].lower()
        if fname == target_low:
            return cand_hash
    return ""


def fetch_latest_github_release(repo, asset_pattern, timeout=30):
    """查询 GitHub 最新 Release 及匹配正则的资产下载地址。"""
    repo_clean = str(repo or "").strip().strip("/")
    if not repo_clean or not _GITHUB_REPO_RE.match(repo_clean) or ".." in repo_clean:
        raise ValueError("非法的 GitHub 仓库标识：{0!r}".format(repo))
    url = "https://api.github.com/repos/{0}/releases/latest".format(repo_clean)
    headers = {
        "User-Agent": "Game-AFK-OneDragon",
        "Accept": "application/vnd.github+json",
    }
    tok = _read_github_token()
    if tok:
        headers["Authorization"] = "Bearer " + tok
    req = urllib.request.Request(url, headers=headers)
    with _GITHUB_OPENER.open(req, timeout=timeout) as resp:
        payload = json.loads(resp.read().decode("utf-8", errors="replace"))
    tag = str(payload.get("tag_name") or "").strip()
    if not tag:
        raise RuntimeError("GitHub Release 响应中缺少 tag_name")
    pat = re.compile(str(asset_pattern or r".*\.zip$"), re.IGNORECASE)
    assets = payload.get("assets") or []
    for asset in assets:
        name = str(asset.get("name") or "")
        if pat.search(name):
            return {
                "tag": tag,
                "asset_name": name,
                "download_url": str(asset.get("browser_download_url") or ""),
                "size": int(asset.get("size") or 0),
                "asset_sha256": _parse_sha256_digest(asset.get("digest")),
                "checksum_url": _find_release_checksum_url(assets, name),
            }
    raise RuntimeError("在 {0} {1} 中未找到匹配 {2} 的发布资产".format(repo_clean, tag, asset_pattern))


def _safe_extract_zip(
    zip_path,
    target_dir,
    preserve_dirs=("config", "debug", "data"),
    max_extract_bytes=MAX_EXTRACT_BYTES,
    max_entries=MAX_EXTRACT_ENTRIES,
):
    target = Path(target_dir)
    target.mkdir(parents=True, exist_ok=True)
    target_resolved = target.resolve()
    preserve = {str(p).lower() for p in (preserve_dirs or ())}

    with zipfile.ZipFile(zip_path, "r") as zf:
        infos = [info for info in zf.infolist() if info.filename and not info.filename.startswith("__MACOSX/")]
        if len(infos) > int(max_entries):
            raise RuntimeError("压缩包条目过多（{0} > {1}），已中止解压".format(len(infos), max_entries))
        declared_total = sum(max(0, int(info.file_size)) for info in infos)
        if declared_total > int(max_extract_bytes):
            raise RuntimeError(
                "压缩包声明解压体积超出上限（{0} > {1} 字节），已中止解压".format(declared_total, max_extract_bytes)
            )
        top_names = set()
        for info in infos:
            parts = [p for p in info.filename.replace("\\", "/").split("/") if p and p != "."]
            if parts:
                top_names.add(parts[0])
        strip_prefix = ""
        if len(top_names) == 1:
            sole = next(iter(top_names))
            if all(
                info.filename.replace("\\", "/").startswith(sole + "/")
                or info.filename.replace("\\", "/").rstrip("/") == sole
                for info in infos
            ):
                strip_prefix = sole + "/"

        written = 0
        for info in infos:
            # 拒绝 Unix 符号链接条目，避免符号链接穿越写到目标目录外
            if ((info.external_attr >> 16) & 0o170000) == 0o120000:
                continue
            rel = info.filename.replace("\\", "/")
            if strip_prefix:
                if rel.rstrip("/") == strip_prefix.rstrip("/"):
                    continue
                if rel.startswith(strip_prefix):
                    rel = rel[len(strip_prefix):]
            if rel.startswith("/") or re.match(r"^[A-Za-z]:", rel):
                continue
            parts = [p for p in rel.split("/") if p and p != "."]
            if not parts or any(p == ".." or ":" in p for p in parts):
                continue
            top_dir = parts[0].lower()
            dest = target.joinpath(*parts)
            try:
                dest_resolved = dest.resolve(strict=False)
                if not dest_resolved.is_relative_to(target_resolved) or dest_resolved == target_resolved:
                    continue
            except OSError:
                continue
            if top_dir in preserve and (target / parts[0]).exists():
                continue
            if info.is_dir():
                dest.mkdir(parents=True, exist_ok=True)
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as src, open(dest, "wb") as dst:
                while True:
                    chunk = src.read(1024 * 1024)
                    if not chunk:
                        break
                    written += len(chunk)
                    if written > int(max_extract_bytes):
                        raise RuntimeError(
                            "压缩包实际解压体积超出上限（>{0} 字节），疑似 Zip Bomb，已中止".format(max_extract_bytes)
                        )
                    dst.write(chunk)


_RELEASE_SHA256_FILE = ".afk_release_sha256"


def _load_recorded_release_sha256(target_dir):
    """读取目标目录中记录的上次安装 Release 哈希（JSON: tag / asset_name / sha256）。"""
    path = Path(target_dir) / _RELEASE_SHA256_FILE
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and _parse_sha256_digest(data.get("sha256")):
            return data
    except (OSError, ValueError):
        pass
    return None


def _save_recorded_release_sha256(target_dir, tag, asset_name, sha256_hex):
    try:
        path = Path(target_dir) / _RELEASE_SHA256_FILE
        payload = {"tag": str(tag), "asset_name": str(asset_name), "sha256": str(sha256_hex).lower()}
        config.write_text_atomic(path, json.dumps(payload, ensure_ascii=False, indent=2))
    except OSError as exc:
        log.debug("save release sha256 record failed: %s", exc)


def download_and_extract_github_release(
    repo,
    asset_pattern,
    target_dir,
    preserve_dirs=("config", "debug", "data"),
    log_cb=None,
    release_info=None,
    expected_sha256=None,
    max_download_bytes=MAX_RELEASE_DOWNLOAD_BYTES,
    require_checksum=False,
):
    """下载并解压 GitHub 最新 Release 压缩包，升级时自动保留用户配置/日志目录。"""
    log_cb = log_cb or (lambda _text: None)
    info = release_info or fetch_latest_github_release(repo, asset_pattern)
    tag = info["tag"]
    asset_name = info["asset_name"]
    url = str(info.get("download_url") or "").strip()
    total = int(info.get("size") or 0)
    if not url:
        raise RuntimeError("发布资产 {0} 缺少下载链接".format(asset_name))
    if not url.lower().startswith("https://"):
        raise RuntimeError("拒绝非 HTTPS 下载链接：{0}".format(url))
    if total > int(max_download_bytes):
        raise RuntimeError("发布资产体积超出上限（{0} > {1} 字节），已中止下载".format(total, max_download_bytes))

    log_cb("正在下载 {0} ({1}{2})".format(
        asset_name,
        tag,
        ", {0:.1f} MB".format(total / 1048576.0) if total > 0 else "",
    ))
    headers = {"User-Agent": "Game-AFK-OneDragon"}
    tok = _read_github_token()
    if tok:
        headers["Authorization"] = "Bearer " + tok

    tmp_fd, tmp_name = tempfile.mkstemp(prefix="afk_rel_", suffix=".zip")
    os.close(tmp_fd)
    tmp_path = Path(tmp_name)
    try:
        req = urllib.request.Request(url, headers=headers)
        hasher = hashlib.sha256()
        with _GITHUB_OPENER.open(req, timeout=1800) as resp, open(tmp_path, "wb") as out_f:
            if total <= 0:
                try:
                    total = int(resp.headers.get("Content-Length") or 0)
                except (TypeError, ValueError):
                    total = 0
            if total > int(max_download_bytes):
                raise RuntimeError(
                    "发布资产响应体积超出上限（{0} > {1} 字节），已中止下载".format(total, max_download_bytes)
                )
            downloaded = 0
            next_pct = 10
            while True:
                chunk = resp.read(1024 * 1024)
                if not chunk:
                    break
                downloaded += len(chunk)
                if downloaded > int(max_download_bytes):
                    raise RuntimeError(
                        "发布资产下载体积超出上限（>{0} 字节），已中止下载".format(max_download_bytes)
                    )
                hasher.update(chunk)
                out_f.write(chunk)
                if total > 0:
                    pct = int(downloaded * 100 / total)
                    if pct >= next_pct:
                        log_cb("下载进度：{0}% ({1:.1f}/{2:.1f} MB)".format(
                            min(100, pct), downloaded / 1048576.0, total / 1048576.0
                        ))
                        while next_pct <= pct:
                            next_pct += 10
        got_sha256 = hasher.hexdigest().lower()
        want_sha256 = (
            _parse_sha256_digest(expected_sha256)
            or _parse_sha256_digest((info or {}).get("asset_sha256"))
        )
        if not want_sha256 and (info or {}).get("checksum_url"):
            want_sha256 = _fetch_expected_sha256_from_url(info["checksum_url"], asset_name, headers)
        if want_sha256:
            if not hmac.compare_digest(got_sha256, want_sha256):
                raise RuntimeError(
                    "发布资产 SHA-256 校验失败：{0}（期望 {1}，实际 {2}）".format(
                        asset_name, want_sha256, got_sha256
                    )
                )
            log_cb("SHA-256 完整性校验通过：{0}".format(got_sha256[:16] + "…"))
        else:
            strict_cfg = bool(
                require_checksum
                or ((config.settings().get("security") or {}).get("require_release_checksum", False))
            )
            if strict_cfg:
                raise RuntimeError(
                    "严格校验模式已开启，但上游发布资产 {0} ({1}) 未提供 SHA-256 摘要，已拒绝安装".format(
                        asset_name, tag
                    )
                )
            prev_rec = _load_recorded_release_sha256(target_dir)
            if prev_rec and str(prev_rec.get("tag") or "") == str(tag):
                prev_hash = _parse_sha256_digest(prev_rec.get("sha256"))
                if prev_hash and not hmac.compare_digest(got_sha256, prev_hash):
                    raise RuntimeError(
                        "检测到同版本 {0} 发布资产 SHA-256 与历史记录不一致（历史 {1}，本次 {2}），疑似上游资产被静默替换，已中止".format(
                            tag, prev_hash, got_sha256
                        )
                    )
            log.warning("release asset %s (%s) has no upstream sha256; computed=%s", asset_name, tag, got_sha256)
            log_cb("提示：上游未提供 SHA-256 摘要，已记录本地 TOFU 摘要 SHA-256={0}".format(got_sha256))
        log_cb("正在解压到 {0} ...".format(target_dir))
        _safe_extract_zip(tmp_path, target_dir, preserve_dirs=preserve_dirs)
        marker = Path(target_dir) / _RELEASE_VERSION_FILE
        marker.write_text(tag + "\n", encoding="utf-8")
        _save_recorded_release_sha256(target_dir, tag, asset_name, got_sha256)
        log_cb("已安装版本 {0}".format(tag))
        return tag
    finally:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass


def install_project(key, bus=None, log_cb=None, target_folder=None, instance_key=None):
    """克隆/下载预编译发行包 + 构建 + 打监测补丁 + 建配置链接。支持多次安装到自定义文件夹。返回 (ok, message)。"""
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

    if item.get("install_type") == "github_release":
        exe_rel = spec.get("exe") or ""
        exe_path = (project_dir / exe_rel) if exe_rel else None
        if exe_path is not None and exe_path.is_file():
            log_cb("检测到已有可执行文件，跳过下载：{0}".format(exe_path))
        else:
            try:
                download_and_extract_github_release(
                    item.get("repo") or spec.get("repo"),
                    item.get("release_asset_pattern") or spec.get("release_asset_pattern") or r".*\.zip$",
                    project_dir,
                    log_cb=log_cb,
                    expected_sha256=spec.get("asset_sha256") or item.get("asset_sha256"),
                )
            except Exception as exc:
                if spec_added:
                    _rollback_spec(reg_key)
                return False, "下载或解压失败：{0}".format(exc)
    else:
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
        module = config.load_patcher()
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
        ok_folder, clean_folder, folder_err = validate_folder_name(raw_path)
        if not ok_folder:
            return False, "项目路径不安全，拒绝重装：{0}".format(folder_err or raw_path)
        target_folder = clean_folder
    try:
        module = config.load_patcher()
        module.cmd_revert(config.ROOT, [key])
    except Exception as exc:
        log_cb("回滚监测补丁失败（忽略）：{0}".format(exc))
    preserved_backup = None
    preserved_rel = None
    if spec:
        log_cb("删除旧源码（用户配置保留在 configs/）")
        pdir = config.project_dir(spec)
        ok_bk, preserved_backup, preserved_rel = _preserve_embedded_config(pdir, spec=spec, key=key)
        if not ok_bk:
            return False, "无法安全备份源码目录内的用户配置，已中止重装"
        if preserved_backup is not None:
            log_cb("已备份内嵌配置至：{0}".format(preserved_backup))
        if not safe_remove_project_dir(pdir, spec, key=key):
            return False, "旧源码目录没能删干净，请关闭占用它的程序后重试"
    ok_inst, msg_inst = install_project(
        template_key,
        bus=bus,
        log_cb=log_cb,
        target_folder=target_folder,
        instance_key=key,
    )
    if ok_inst and preserved_backup is not None and preserved_rel is not None:
        try:
            new_spec = _projects().get(key) or spec
            new_dst = config.project_dir(new_spec) / preserved_rel
            shutil.copytree(preserved_backup, new_dst, dirs_exist_ok=True)
            log_cb("已将备份配置恢复至：{0}".format(new_dst))
        except Exception as exc:
            log_cb("恢复备份配置失败（备份仍保留在 {0}）：{1}".format(preserved_backup, exc))
    return ok_inst, msg_inst
