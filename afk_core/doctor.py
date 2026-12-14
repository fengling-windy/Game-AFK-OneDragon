import importlib.util
import logging
import os
import re
import shutil
from pathlib import Path

from . import config
from .proc import run as proc_run

log = logging.getLogger("afk.doctor")

TOOLS = [
    ("git", ["git", "--version"]),
    ("uv", ["uv", "--version"]),
    ("node", ["node", "--version"]),
    ("pnpm", ["pnpm", "--version"]),
    ("go", ["go", "version"]),
    ("adb", ["adb", "version"]),
]

FALLBACK_PATHS = {
    "go": [
        Path(r"C:\Program Files\Go\bin\go.exe"),
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Go" / "bin" / "go.exe",
    ],
    "pnpm": [
        Path(os.environ.get("APPDATA", "")) / "npm" / "pnpm.cmd",
    ],
    "dotnet": [
        Path(r"C:\Program Files\dotnet\dotnet.exe"),
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "dotnet" / "dotnet.exe",
    ],
}


def _project_base_key(key, spec=None):
    spec = spec or {}
    return str(
        spec.get("_base_project")
        or spec.get("base")
        or spec.get("template")
        or key
    )


def _admin_check(for_project=False):
    if os.name != "nt":
        geteuid = getattr(os, "geteuid", None)
        if callable(geteuid) and geteuid() == 0:
            detail = "以 root 运行（非 Windows 平台）" if for_project else "running as root (non-Windows)"
        else:
            detail = "非 Windows 平台（无需 UAC 提权）" if for_project else "non-Windows platform (UAC check N/A)"
        return {"group": "runtime", "name": "admin", "status": "ok", "detail": detail}
    try:
        from .supervisor import is_admin

        elevated = is_admin()
    except Exception:
        elevated = False
    if for_project:
        detail = (
            "已提权"
            if elevated
            else "未提权：该项目需要管理员权限（请在「设置 → 常规」开启「以管理员权限运行」后重启，或用 Game-AFK-OneDragon-Admin.bat 启动）"
        )
    else:
        detail = (
            "running elevated"
            if elevated
            else "not elevated; March7thAssistant/BAAH require admin (enable 'Run as admin' in Settings or use Game-AFK-OneDragon-Admin.bat)"
        )
    return {"group": "runtime", "name": "admin", "status": "ok" if elevated else "warn", "detail": detail}


def _bettergi_required_dotnet_major(project_dir=None):
    if project_dir is not None:
        csproj = Path(project_dir) / "BetterGenshinImpact" / "BetterGenshinImpact.csproj"
        if csproj.is_file():
            try:
                raw = csproj.read_text(encoding="utf-8-sig", errors="ignore")
                m = re.search(r"<TargetFramework>\s*net(\d+)\.", raw)
                if m:
                    return m.group(1)
            except OSError:
                pass
    return "10"


def _dotnet_sdk_check(project_dir=None):
    major = _bettergi_required_dotnet_major(project_dir)
    dotnet = _resolve_tool("dotnet", "dotnet")
    if not dotnet:
        return {
            "group": "tools",
            "name": "dotnet",
            "status": "warn",
            "detail": "未找到 dotnet（BetterGI 需要 .NET {0} SDK，可通过 Microsoft.DotNet.SDK.{0} 安装）".format(major),
        }
    try:
        proc = proc_run([dotnet, "--list-sdks"], capture_output=True, text=True, encoding="utf-8", errors="ignore", timeout=30)
        sdks = [line.strip() for line in (proc.stdout or "").splitlines() if line.strip()]
        matched = [line for line in sdks if line.startswith(major + ".")]
        if matched:
            return {
                "group": "tools",
                "name": "dotnet",
                "status": "ok",
                "detail": ".NET SDK " + matched[-1],
                "path": dotnet,
            }
        installed = ", ".join(s.split()[0] for s in sdks[:4]) if sdks else "none"
        return {
            "group": "tools",
            "name": "dotnet",
            "status": "warn",
            "detail": "未检测到 .NET {0} SDK（当前已安装 SDK: {1}；BetterGI 构建需要 Microsoft.DotNet.SDK.{0}）".format(major, installed),
            "path": dotnet,
        }
    except Exception as exc:
        return {
            "group": "tools",
            "name": "dotnet",
            "status": "warn",
            "detail": "{0} (检查 .NET {1} SDK 失败: {2})".format(dotnet, major, exc),
            "path": dotnet,
        }


def _resolve_tool(name, exe):
    found = shutil.which(exe)
    if found:
        return found
    for candidate in FALLBACK_PATHS.get(name, []):
        try:
            if candidate.exists():
                return str(candidate)
        except OSError:
            continue
    return None


def _find_genshin(config_store=None):
    import json as _json

    candidates = []
    # doctor.game_exe 是用户显式指定的路径，优先级最高：置顶后下面的候选
    # 依次回退，这样非默认安装位置不需要改代码。
    override = str(((config.settings().get("doctor") or {}).get("game_exe") or "")).strip()
    if override:
        candidates.append(Path(override))
    config_paths = []
    if config_store is not None:
        config_paths.append(Path(config_store) / "User" / "config.json")
    default_cfg = config.ROOT / "configs" / "BetterGI" / "User" / "config.json"
    if default_cfg not in config_paths:
        config_paths.append(default_cfg)
    for config_path in config_paths:
        if config_path.exists():
            try:
                data = _json.loads(config_path.read_text(encoding="utf-8-sig"))
                install_path = (data.get("genshinStartConfig") or {}).get("installPath") or ""
                if install_path:
                    candidates.append(Path(str(install_path)))
            except Exception as exc:
                log.warning("read BetterGI config for genshin path failed: %s: %s",
                            type(exc).__name__, exc)
    candidates += [
        Path(r"C:\Program Files\Genshin Impact\Genshin Impact Game\YuanShen.exe"),
        Path(r"C:\Program Files\Genshin Impact\Genshin Impact Game\GenshinImpact.exe"),
        Path(r"D:\Program Files\Genshin Impact\Genshin Impact Game\YuanShen.exe"),
        Path(r"D:\miHoYo Launcher\games\Genshin Impact Game\YuanShen.exe"),
        Path(r"E:\miHoYo Launcher\games\Genshin Impact Game\YuanShen.exe"),
        Path(r"E:\Genshin Impact\Genshin Impact Game\YuanShen.exe"),
    ]
    for candidate in candidates:
        try:
            if candidate.is_file():
                return str(candidate)
            if candidate.is_dir() and (candidate / "YuanShen.exe").is_file():
                return str(candidate / "YuanShen.exe")
        except OSError:
            continue
    return ""


def _tool_check(name, cmd):
    path = _resolve_tool(name, cmd[0])
    if not path:
        return {"name": name, "status": "fail", "detail": "not found on PATH"}
    try:
        proc = proc_run([path] + cmd[1:], capture_output=True, text=True, encoding="utf-8", errors="ignore", timeout=30)
        first = (proc.stdout or proc.stderr).strip().splitlines()
        detail = first[0] if first else ""
        return {"name": name, "status": "ok", "detail": detail, "path": path}
    except Exception as exc:
        return {"name": name, "status": "warn", "detail": str(exc), "path": path}


def _venv_check(project_dir, python_rel):
    python = project_dir / python_rel
    if not python.exists():
        return {"status": "fail", "detail": "venv python missing: {0}".format(python)}
    try:
        proc = proc_run([str(python), "-c", "import sys; print(sys.version.split()[0])"], capture_output=True, text=True, encoding="utf-8", errors="ignore", timeout=60)
        if proc.returncode == 0:
            return {"status": "ok", "detail": "python " + proc.stdout.strip()}
        return {"status": "fail", "detail": proc.stderr.strip()[-300:]}
    except Exception as exc:
        return {"status": "fail", "detail": str(exc)}


def _patch_check(project, patcher=None, root=None, base_key=None, project_dir=None):
    try:
        module = patcher
        if module is None:
            spec = importlib.util.spec_from_file_location("afk_patcher", config.MONITOR_KIT / "patcher.py")
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
        patches_map = getattr(module, "PATCHES", {}) or {}
        patch_key = project if project in patches_map else (base_key if base_key in patches_map else None)
        patch_def = patches_map.get(patch_key) if patch_key else None
        if not patch_def or (not patch_def.get("blocks") and not patch_def.get("drops")):
            return {"status": "ok", "detail": "log-based monitoring (no source patch needed)"}
        if patch_key == project and project_dir is None:
            report = module.cmd_verify(root or config.ROOT, [patch_key])
            states = [(item, state) for item, state in report.get(patch_key, [])]
        else:
            target_dir = Path(project_dir) if project_dir is not None else ((root or config.ROOT) / patch_def["path"])
            if not target_dir.exists():
                return {"status": "warn", "detail": "missing"}
            states = []
            for block in patch_def.get("blocks", []):
                path = target_dir / block["file"]
                if not path.exists():
                    states.append((block["file"], "file-missing"))
                    continue
                text = module._read(path)
                state = module.verify_block(text, block)
                if state == "ok":
                    broken = module._syntax_error(path, text)
                    if broken:
                        states.append((block["file"] + ":" + block["id"] + " (" + broken + ")", "syntax-broken"))
                        continue
                states.append((block["file"] + ":" + block["id"], state))
            manifest = module._load_manifest(target_dir)
            kit_dir = config.MONITOR_KIT
            for drop in patch_def.get("drops", []):
                dst = target_dir / drop["dst"]
                src = kit_dir / "patches" / drop["src"]
                if not dst.exists():
                    states.append((drop["dst"], "drop-missing"))
                elif manifest.get("drops", {}).get(drop["dst"]) == module._sha256(src):
                    states.append((drop["dst"], "ok"))
                else:
                    states.append((drop["dst"], "drop-drifted"))
        if not states:
            return {"status": "ok", "detail": "log-based monitoring (no source patch needed)"}
        # syntax-broken：补丁块都在位，但打完补丁的源文件编译不过。2026-11-06
        # 那次 BAAH 起不来就是这个状态，而旧检查只看标记在不在、报的是 ok，
        # 体检完全没提示。项目直接起不来，必须报 fail 并把行号带出来。
        broken = [(item, state) for item, state in states if state == "syntax-broken"]
        if broken:
            return {
                "status": "fail",
                "detail": "源文件语法已损坏，项目起不来：" + "; ".join(item for item, _ in broken),
            }
        if all(state == "ok" for _, state in states):
            return {"status": "ok", "detail": "{0}/{0} blocks ok".format(len(states))}
        return {"status": "warn", "detail": ", ".join(sorted({s for _, s in states}))}
    except Exception as exc:
        return {"status": "warn", "detail": str(exc)}


def _project_specific_checks(key, spec, project_dir, store, include_genshin=True):
    """按项目模板（兼容多副本如 BAAH(2) / MaaEnd(2) / BetterGI(2)）执行专属检查。"""
    base = _project_base_key(key, spec)
    results = []
    if base == "BAAH":
        adb = project_dir / "tools" / "adb" / "adb.exe"
        aria = project_dir / "tools" / "aria2" / "aria2c.exe"
        results.append({
            "group": "project",
            "name": key + ":tools",
            "status": "ok" if adb.exists() and aria.exists() else "fail",
            "detail": "adb={0} aria2={1}".format(adb.exists(), aria.exists()),
        })
    elif base == "MaaEnd":
        mxu = project_dir / "install" / "mxu.exe"
        results.append({
            "group": "maaend",
            "name": key + ":install",
            "status": "ok" if mxu.exists() else "fail",
            "detail": str(mxu),
        })
    elif base == "BetterGI":
        if include_genshin:
            genshin = _find_genshin(store)
            results.append({
                "group": "runtime",
                "name": "genshin:install",
                "status": "ok" if genshin else "warn",
                "detail": genshin or "未找到原神客户端（请安装或在 BetterGI 里设置路径）",
            })
        tasks = 0
        one_dragon = store / "User" / "OneDragon"
        if one_dragon.exists():
            import json as _json

            for item_path in one_dragon.glob("*.json"):
                try:
                    data = _json.loads(item_path.read_text(encoding="utf-8-sig"))
                    tasks = max(tasks, sum(1 for v in (data.get("TaskEnabledList") or {}).values() if v))
                except (OSError, ValueError, TypeError, AttributeError) as exc:
                    logging.getLogger("afk.doctor").debug("read one_dragon config %s failed: %s", item_path, exc)
                    continue
        results.append({
            "group": "project",
            "name": key + ":tasks",
            "status": "ok" if tasks > 0 else "warn",
            "detail": "enabled one-dragon tasks: {0}".format(tasks),
        })
    elif base == "OK-AzurPromilia":
        main_py = project_dir / "main.py"
        cfg_py = project_dir / "src" / "config.py"
        results.append({
            "group": "project",
            "name": key + ":entry",
            "status": "ok" if (main_py.is_file() and cfg_py.is_file()) else "fail",
            "detail": "main.py={0} src/config.py={1}".format(main_py.is_file(), cfg_py.is_file()),
        })
    elif base == "MAA":
        gui_new = project_dir / "config" / "gui.new.json"
        gui_old = project_dir / "config" / "gui.json"
        if gui_new.is_file():
            try:
                import json as _json

                mdata = _json.loads(gui_new.read_text(encoding="utf-8-sig"))
                cur_name = str(spec.get("config_name") or mdata.get("Current") or "Default")
                cfgs = mdata.get("Configurations") or {}
                entry = cfgs.get(cur_name) or cfgs.get(mdata.get("Current") or "Default") or {}
                gui_sec = (entry.get("Gui") or {}) if isinstance(entry, dict) else {}
                startup = gui_sec.get("StartUpSettings") or {}
                run_directly = bool(startup.get("RunDirectly", False))
                post_actions = str(gui_sec.get("PostActions") or "")
                results.append({
                    "group": "project",
                    "name": key + ":autorun",
                    "status": "ok" if run_directly else "warn",
                    "detail": (
                        "配置「{0}」已开启启动后直接运行".format(cur_name)
                        if run_directly
                        else "配置「{0}」未开启「启动后直接运行」(StartUpSettings.RunDirectly)，请在 MAA 设置→启动设置中勾选".format(cur_name)
                    ),
                })
                has_exit = "ExitSelf" in post_actions or bool(spec.get("stop_on_finish", False))
                results.append({
                    "group": "project",
                    "name": key + ":post_actions",
                    "status": "ok" if has_exit else "warn",
                    "detail": "PostActions={0} (stop_on_finish={1})".format(post_actions or "None", bool(spec.get("stop_on_finish", False))),
                })
            except Exception as exc:
                results.append({
                    "group": "project",
                    "name": key + ":gui_config",
                    "status": "warn",
                    "detail": "读取 gui.new.json 失败：{0}".format(exc),
                })
        else:
            results.append({
                "group": "project",
                "name": key + ":gui_config",
                "status": "warn",
                "detail": "尚未生成 config/gui.new.json（请先点击「打开界面」完成首次配置）" if not gui_old.is_file() else "检测到旧版 gui.json，建议打开一次 MAA 界面迁移配置",
            })
    return results


def run_checks():
    results = []
    results.append(_admin_check(for_project=False))
    for name, cmd in TOOLS:
        item = _tool_check(name, cmd)
        item["group"] = "tools"
        results.append(item)

    genshin_checked = False
    for key, spec in (config.registry().get("projects", {}) or {}).items():
        base = _project_base_key(key, spec)
        project_dir = config.project_dir(spec)
        results.append(
            {
                "group": "project",
                "name": key + ":source",
                "status": "ok" if project_dir.exists() else "fail",
                "detail": str(project_dir) if project_dir.exists() else "missing: {0}".format(project_dir),
            }
        )
        if spec.get("launch_type", "python") == "python":
            item = _venv_check(project_dir, spec.get("python", ".venv\\Scripts\\python.exe"))
            item.update({"group": "project", "name": key + ":venv"})
            results.append(item)
        exe = project_dir / spec.get("exe", "")
        if spec.get("launch_type") == "exe":
            results.append(
                {
                    "group": "project",
                    "name": key + ":exe",
                    "status": "ok" if exe.exists() else "fail",
                    "detail": str(exe),
                }
            )
        item = _patch_check(key, base_key=base, project_dir=project_dir)
        item.update({"group": "project", "name": key + ":patches"})
        results.append(item)
        store = config.config_dir_for(key, spec)
        results.append(
            {
                "group": "project",
                "name": key + ":config",
                "status": "ok" if store.exists() else "warn",
                "detail": str(store),
            }
        )
        results.extend(_project_specific_checks(key, spec, project_dir, store, include_genshin=not genshin_checked))
        if base == "BetterGI":
            genshin_checked = True

    from .emulator import resolve_emulator_cfg

    emu_cfg = resolve_emulator_cfg((config.settings().get("pre_run") or {}).get("emulator") or {})
    device_raw = str(emu_cfg.get("device_exe") or "").strip()
    manager_raw = str(emu_cfg.get("manager_exe") or "").strip()
    device_ok = bool(device_raw) and Path(device_raw).is_file()
    manager_ok = bool(manager_raw) and Path(manager_raw).is_file()
    # doctor.emulator_exe 是用户显式指定的模拟器主程序，用于 device_exe/manager_exe
    # 都没配（或装在非默认位置）时给出可用信号，否则这条检查永远 warn。
    emu_override = str(((config.settings().get("doctor") or {}).get("emulator_exe") or "")).strip()
    emu_override_ok = bool(emu_override) and Path(emu_override).is_file()
    emu_ok = (device_ok and manager_ok) or emu_override_ok
    results.append(
        {
            "group": "runtime",
            "name": "emulator:tools",
            "status": "ok" if emu_ok else "warn",
            "detail": "device={0} manager={1} emulator_exe={2}".format(
                device_ok, manager_ok, emu_override_ok
            ),
        }
    )
    try:
        from .emulator import MuMuController

        controller = MuMuController(None, config.settings())
        running = controller.is_running()
        results.append(
            {
                "group": "runtime",
                "name": "emulator:state",
                "status": "ok" if running else "warn",
                "detail": "running={0} version={1}".format(running, controller.version() or "unknown"),
            }
        )
    except Exception as exc:
        results.append({"group": "runtime", "name": "emulator:state", "status": "warn", "detail": str(exc)})

    emulator_names = [n.lower() for n in (config.settings().get("doctor", {}) or {}).get("emulator_processes", ["mumuplayer", "nemuplayer", "dnplayer", "lmdplayer"])]
    try:
        import psutil

        running = []
        for proc in psutil.process_iter(["name"]):
            try:
                pname = (proc.info.get("name") or "").lower()
                if any(token in pname for token in emulator_names):
                    running.append(proc.info.get("name"))
            except (psutil.Error, AttributeError) as exc:
                logging.getLogger("afk.doctor").debug("inspect emulator process failed: %s", exc)
                continue
        results.append(
            {
                "group": "runtime",
                "name": "emulator",
                "status": "ok" if running else "warn",
                "detail": ", ".join(sorted(set(running))) if running else "no known emulator process detected",
            }
        )
    except Exception as exc:
        results.append({"group": "runtime", "name": "emulator", "status": "warn", "detail": str(exc)})

    game_tokens = [t.lower() for t in (config.settings().get("doctor", {}) or {}).get("game_processes", ["endfield", "starrail", "bluearchive", "arknights", "azurpromilia"])]
    try:
        import psutil

        found = []
        for proc in psutil.process_iter(["name"]):
            try:
                pname = (proc.info.get("name") or "").lower()
                if any(token in pname for token in game_tokens):
                    found.append(proc.info.get("name"))
            except (psutil.Error, AttributeError) as exc:
                logging.getLogger("afk.doctor").debug("inspect game process failed: %s", exc)
                continue
        results.append(
            {
                "group": "runtime",
                "name": "games",
                "status": "ok" if found else "warn",
                "detail": ", ".join(sorted(set(found))) if found else "no known game process detected",
            }
        )
    except Exception as exc:
        results.append({"group": "runtime", "name": "games", "status": "warn", "detail": str(exc)})

    return results


def run_project_checks(key, spec=None):
    """只针对单个项目的环境检测（项目配置页「环境检测」按钮用）。"""
    registry_projects = config.registry().get("projects", {}) or {}
    spec = spec or registry_projects.get(key)
    results = []
    if not spec:
        return [{"group": "project", "name": key + ":registry", "status": "fail",
                 "detail": "注册表里没有这个项目"}]
    launch_type = spec.get("launch_type", "python")
    base = _project_base_key(key, spec)
    project_dir = config.project_dir(spec)

    if spec.get("require_admin"):
        results.append(_admin_check(for_project=True))

    needed = [] if spec.get("install_type") == "github_release" else ["git"]
    if launch_type == "python" or base == "MaaEnd":
        needed.append("uv")
    if base == "MaaEnd":
        needed += ["go", "pnpm"]
    if base == "BAAH":
        needed.append("adb")
    tool_cmds = dict(TOOLS)
    for name in needed:
        cmd = tool_cmds.get(name)
        if cmd is None:
            continue
        item = _tool_check(name, cmd)
        item["group"] = "tools"
        results.append(item)
    if base == "BetterGI":
        results.append(_dotnet_sdk_check(project_dir))

    results.append({
        "group": "project", "name": key + ":source",
        "status": "ok" if project_dir.exists() else "fail",
        "detail": str(project_dir) if project_dir.exists() else "missing: {0}".format(project_dir),
    })
    if launch_type == "python":
        item = _venv_check(project_dir, spec.get("python", ".venv\\Scripts\\python.exe"))
        item.update({"group": "project", "name": key + ":venv"})
        results.append(item)
    elif launch_type == "exe":
        exe = project_dir / spec.get("exe", "")
        results.append({
            "group": "project", "name": key + ":exe",
            "status": "ok" if exe.exists() else "fail", "detail": str(exe),
        })
    item = _patch_check(key, base_key=base, project_dir=project_dir)
    item.update({"group": "project", "name": key + ":patches"})
    results.append(item)
    store = config.config_dir_for(key, spec)
    results.append({
        "group": "project", "name": key + ":config",
        "status": "ok" if store.exists() else "warn", "detail": str(store),
    })
    results.extend(_project_specific_checks(key, spec, project_dir, store, include_genshin=True))
    if spec.get("manage_emulator"):
        from .emulator import resolve_emulator_cfg

        emu_cfg = resolve_emulator_cfg((config.settings().get("pre_run") or {}).get("emulator") or {})
        device_raw = str(emu_cfg.get("device_exe") or "").strip()
        manager_raw = str(emu_cfg.get("manager_exe") or "").strip()
        device_ok = bool(device_raw) and Path(device_raw).is_file()
        manager_ok = bool(manager_raw) and Path(manager_raw).is_file()
        ok = device_ok and manager_ok
        results.append({
            "group": "runtime", "name": "emulator:tools",
            "status": "ok" if ok else "warn",
            "detail": "device={0} manager={1}".format(device_ok, manager_ok),
        })
    return results


def summary(results):
    ok = sum(1 for r in results if r["status"] == "ok")
    warn = sum(1 for r in results if r["status"] == "warn")
    fail = sum(1 for r in results if r["status"] == "fail")
    return {"ok": ok, "warn": warn, "fail": fail, "total": len(results)}
