"""本地自定义脚本管理：扫描 scripts/ 目录、读写 configs/core/scripts.yaml，并生成 Supervisor 可运行规格。"""

import hashlib
import logging
import os
import re
import shlex
import shutil
import sys
from pathlib import Path

from . import config
from .numval import as_int

log = logging.getLogger("afk.scripts")

SCRIPT_PREFIX = "script__"
SCRIPT_EXTS = (".ps1", ".bat", ".cmd", ".py", ".exe", ".sh")
TEXT_SCRIPT_EXTS = {".ps1", ".bat", ".cmd", ".py", ".sh", ".txt", ".yaml", ".yml", ".json"}

DEFAULT_TEMPLATES = {
    ".ps1": (
        "# 自定义 PowerShell 脚本\n"
        "$ErrorActionPreference = 'Stop'\n"
        "Write-Host '[Script] 开始执行...'\n"
        "# 在此编写你的逻辑\n"
        "Write-Host '[Script] 执行完成'\n"
    ),
    ".bat": (
        "@echo off\n"
        "chcp 65001 >nul\n"
        "echo [Script] 开始执行...\n"
        "rem 在此编写你的命令\n"
        "echo [Script] 执行完成\n"
    ),
    ".py": (
        "# -*- coding: utf-8 -*-\n"
        "\"\"\"自定义 Python 脚本。\"\"\"\n\n"
        "def main():\n"
        "    print('[Script] 开始执行...')\n"
        "    # 在此编写你的逻辑\n"
        "    print('[Script] 执行完成')\n\n"
        "if __name__ == '__main__':\n"
        "    main()\n"
    ),
}

BUILTIN_EXAMPLE_SCRIPTS = (
    {
        "id": "send_notification",
        "filename": "send_notification.ps1",
        "name": "发送通知",
        "args": '-Title "FLC 挂机通知" -Message "挂机任务已执行完成"',
        "timeout_sec": 60,
        "require_admin": False,
        "description": "发送 Windows 系统桌面通知（支持 -Title 与 -Message 参数自定义标题和正文）",
        "content": (
            "# 示例脚本：发送 Windows 系统桌面通知\n"
            "# 用法示例（可在「运行」的附加参数中覆盖）：\n"
            "#   -Title \"挂机完成\" -Message \"今日所有日常任务已全部完成\"\n"
            "param(\n"
            "    [string]$Title = \"FLC 挂机通知\",\n"
            "    [string]$Message = \"挂机任务已执行完成\"\n"
            ")\n\n"
            "$ErrorActionPreference = \"Stop\"\n"
            "Write-Host \"[Notify] 准备发送通知：$Title - $Message\"\n\n"
            "$sent = $false\n"
            "try {\n"
            "    # 优先尝试 Windows 10/11 原生 Toast 通知（Windows PowerShell 5.1 可用）\n"
            "    [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null\n"
            "    [Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null\n"
            "    $escTitle = [System.Security.SecurityElement]::Escape($Title)\n"
            "    $escMsg = [System.Security.SecurityElement]::Escape($Message)\n"
            "    $xmlStr = \"<toast><visual><binding template='ToastText02'><text id='1'>$escTitle</text><text id='2'>$escMsg</text></binding></visual></toast>\"\n"
            "    $xml = New-Object Windows.Data.Xml.Dom.XmlDocument\n"
            "    $xml.LoadXml($xmlStr)\n"
            "    $toast = New-Object Windows.UI.Notifications.ToastNotification $xml\n"
            "    $appId = \"{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe\"\n"
            "    [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($appId).Show($toast)\n"
            "    $sent = $true\n"
            "    Write-Host \"[Notify] 已通过系统 Toast 发送通知\"\n"
            "} catch {\n"
            "    # 兼容 PowerShell 7 (pwsh) 或禁用 WinRT 的环境：回退到系统托盘气泡通知\n"
            "    try {\n"
            "        Add-Type -AssemblyName System.Windows.Forms\n"
            "        Add-Type -AssemblyName System.Drawing\n"
            "        $ni = New-Object System.Windows.Forms.NotifyIcon\n"
            "        $ni.Icon = [System.Drawing.SystemIcons]::Information\n"
            "        $ni.BalloonTipIcon = [System.Windows.Forms.ToolTipIcon]::Info\n"
            "        $ni.BalloonTipTitle = $Title\n"
            "        $ni.BalloonTipText = $Message\n"
            "        $ni.Visible = $true\n"
            "        $ni.ShowBalloonTip(5000)\n"
            "        Start-Sleep -Seconds 2\n"
            "        $ni.Dispose()\n"
            "        $sent = $true\n"
            "        Write-Host \"[Notify] 已通过系统气泡发送通知\"\n"
            "    } catch {\n"
            "        Write-Warning \"[Notify] 桌面通知发送失败：$($_.Exception.Message)\"\n"
            "    }\n"
            "}\n\n"
            "if (-not $sent) {\n"
            "    exit 1\n"
            "}\n"
        ),
    },
    {
        "id": "shutdown_pc",
        "filename": "shutdown_pc.ps1",
        "name": "关机",
        "args": "-DelaySeconds 60",
        "timeout_sec": 60,
        "require_admin": False,
        "description": "倒计时关闭计算机（默认 60 秒后关机；可加 -DelaySeconds 0 立即关机或 -DryRun 仅演练）",
        "content": (
            "# 示例脚本：挂机结束后定时关机\n"
            "# 用法示例：\n"
            "#   -DelaySeconds 60          60 秒后关机（默认，留出取消时间）\n"
            "#   -DelaySeconds 0 -Force    立即强制关机\n"
            "#   -DryRun                   仅打印命令不真正关机（测试用）\n"
            "# 如已触发倒计时需要取消，请在终端运行：shutdown /a\n"
            "param(\n"
            "    [int]$DelaySeconds = 60,\n"
            "    [string]$Comment = \"FLC 挂机任务已完成，计算机即将关机\",\n"
            "    [switch]$Force,\n"
            "    [switch]$DryRun\n"
            ")\n\n"
            "$ErrorActionPreference = \"Stop\"\n"
            "if ($DelaySeconds -lt 0) { $DelaySeconds = 0 }\n\n"
            "$cmdArgs = @(\"/s\", \"/t\", \"$DelaySeconds\")\n"
            "if ($Force) { $cmdArgs += \"/f\" }\n"
            "if ($Comment) { $cmdArgs += @(\"/c\", $Comment) }\n\n"
            "Write-Host \"[Shutdown] 执行参数：shutdown.exe $($cmdArgs -join ' ')\"\n"
            "if ($DryRun) {\n"
            "    Write-Host \"[Shutdown] DryRun 演练模式：未实际触发关机\"\n"
            "    exit 0\n"
            "}\n\n"
            "Write-Host \"[Shutdown] 将在 $DelaySeconds 秒后关机（如需取消请执行：shutdown /a）\"\n"
            "& shutdown.exe @cmdArgs\n"
            "if ($LASTEXITCODE -ne 0) {\n"
            "    throw \"shutdown.exe 返回错误码：$LASTEXITCODE\"\n"
            "}\n"
        ),
    },
    {
        "id": "launch_app",
        "filename": "launch_app.ps1",
        "name": "启动某程序",
        "args": '-Target "notepad.exe"',
        "timeout_sec": 300,
        "require_admin": False,
        "description": "启动指定本地程序或文件（将 -Target 修改为目标 exe 路径即可，可选 -Arguments / -Wait）",
        "content": (
            "# 示例脚本：启动指定本地程序\n"
            "# 用法示例（直接改下面默认值，或在脚本/运行参数里传入）：\n"
            "#   -Target \"C:\\Program Files\\MyApp\\MyApp.exe\" -Arguments \"--minimized\"\n"
            "#   -Target \"notepad.exe\" -Wait\n"
            "param(\n"
            "    [string]$Target = \"notepad.exe\",\n"
            "    [string]$Arguments = \"\",\n"
            "    [string]$WorkingDirectory = \"\",\n"
            "    [switch]$Wait\n"
            ")\n\n"
            "$ErrorActionPreference = \"Stop\"\n"
            "if ([string]::IsNullOrWhiteSpace($Target)) {\n"
            "    throw \"请通过 -Target 指定要启动的程序路径或命令\"\n"
            "}\n\n"
            "$resolved = $Target\n"
            "if (-not (Test-Path -LiteralPath $Target)) {\n"
            "    $cmd = Get-Command $Target -ErrorAction SilentlyContinue\n"
            "    if (-not $cmd) {\n"
            "        throw \"未找到目标程序：$Target\"\n"
            "    }\n"
            "    $resolved = $cmd.Source\n"
            "}\n\n"
            "$startParams = @{ FilePath = $resolved }\n"
            "if (-not [string]::IsNullOrWhiteSpace($Arguments)) {\n"
            "    $startParams[\"ArgumentList\"] = $Arguments\n"
            "}\n"
            "if (-not [string]::IsNullOrWhiteSpace($WorkingDirectory)) {\n"
            "    $startParams[\"WorkingDirectory\"] = $WorkingDirectory\n"
            "} elseif (Test-Path -LiteralPath $resolved -PathType Leaf) {\n"
            "    $parentDir = Split-Path -Parent $resolved\n"
            "    if ($parentDir -and (Test-Path -LiteralPath $parentDir)) {\n"
            "        $startParams[\"WorkingDirectory\"] = $parentDir\n"
            "    }\n"
            "}\n"
            "if ($Wait) {\n"
            "    $startParams[\"Wait\"] = $true\n"
            "}\n\n"
            "Write-Host \"[Launch] 正在启动：$resolved\"\n"
            "Start-Process @startParams\n"
            "Write-Host \"[Launch] 启动指令已发出\"\n"
        ),
    },
)


def is_script_project(key):
    return str(key or "").startswith(SCRIPT_PREFIX)


def script_id_from_key(key):
    text = str(key or "")
    if text.startswith(SCRIPT_PREFIX):
        return text[len(SCRIPT_PREFIX):]
    return text


def script_task_key(script_id):
    sid = str(script_id or "").strip()
    if sid.startswith(SCRIPT_PREFIX):
        return sid
    return SCRIPT_PREFIX + sid


def ensure_scripts_dir():
    config.SCRIPTS_DIR.mkdir(parents=True, exist_ok=True)
    return config.SCRIPTS_DIR


def _slugify(text, fallback="script"):
    """生成纯 ASCII 安全标识符（满足 events.py ^[A-Za-z0-9._-]+$ 与 Windows 文件名约束）。"""
    raw = str(text or "").strip()
    cleaned = re.sub(r"[^0-9A-Za-z_-]+", "_", raw).strip("_")
    if cleaned:
        return cleaned[:40]
    if raw:
        digest = hashlib.sha1(raw.encode("utf-8", errors="ignore")).hexdigest()[:8]
        return "{0}_{1}".format(fallback, digest)
    return fallback


def _normalize_store_path(raw_path):
    """仓库内的脚本存相对路径（便于便携版迁移），外部路径保留原样。"""
    text = str(raw_path or "").strip()
    if not text:
        return ""
    p = Path(text)
    if p.is_absolute():
        try:
            rel = p.resolve(strict=False).relative_to(config.ROOT.resolve(strict=False))
            return str(rel)
        except Exception:
            return str(p)
    return text


def resolve_script_path(raw_path):
    text = str(raw_path or "").strip()
    if not text:
        return Path("")
    p = Path(text)
    if p.is_absolute():
        return p
    return config.ROOT / p


def _path_key(path_obj):
    try:
        return os.path.normcase(str(path_obj.resolve(strict=False)))
    except OSError:
        return os.path.normcase(str(path_obj))


def _load_registered_raw():
    data = config.load_yaml(config.SCRIPTS_YAML, {}) or {}
    items = data.get("scripts")
    if not isinstance(items, list):
        return []
    out = []
    seen_ids = set()
    for entry in items:
        if not isinstance(entry, dict):
            continue
        sid = _slugify(entry.get("id") or "")
        raw_path = str(entry.get("path") or "").strip()
        if not raw_path:
            continue
        name = str(entry.get("name") or "").strip() or Path(raw_path).stem
        if not entry.get("id"):
            sid = _slugify(name)
        if sid in seen_ids:
            continue
        seen_ids.add(sid)
        resolved = resolve_script_path(raw_path)
        ext = resolved.suffix.lower()
        out.append({
            "id": sid,
            "task_key": script_task_key(sid),
            "name": name,
            "path": _normalize_store_path(raw_path),
            "resolved_path": str(resolved),
            "ext": ext,
            "args": str(entry.get("args") or "").strip(),
            "workdir": str(entry.get("workdir") or "").strip(),
            "timeout_sec": as_int(entry.get("timeout_sec", 600), 600, low=10, what="script.timeout_sec"),
            "require_admin": bool(entry.get("require_admin", False)),
            "description": str(entry.get("description") or "").strip(),
            "source": "registered",
            "exists": resolved.is_file(),
        })
    return out


def _save_registered_raw(items):
    serializable = []
    for item in items:
        serializable.append({
            "id": str(item["id"]),
            "name": str(item["name"]),
            "path": _normalize_store_path(item["path"]),
            "args": str(item.get("args") or "").strip(),
            "workdir": str(item.get("workdir") or "").strip(),
            "timeout_sec": as_int(item.get("timeout_sec", 600), 600, low=10, what="script.timeout_sec"),
            "require_admin": bool(item.get("require_admin", False)),
            "description": str(item.get("description") or "").strip(),
        })
    config.save_yaml(config.SCRIPTS_YAML, {"scripts": serializable})


def _local_dir_id(rel_path, existing_ids):
    stem = _slugify(rel_path.stem)
    cand = stem
    if cand not in existing_ids:
        return cand
    digest = hashlib.sha1(str(rel_path).encode("utf-8", errors="ignore")).hexdigest()[:6]
    return "{0}_{1}".format(stem, digest)


def list_scripts(include_dir_scan=True):
    """返回全部本地脚本列表（configs/core/scripts.yaml 已登记 + scripts/ 目录自动扫描）。"""
    registered = _load_registered_raw()
    results = list(registered)
    seen_ids = {item["id"] for item in results}
    seen_paths = {_path_key(Path(item["resolved_path"])) for item in results}

    if include_dir_scan and config.SCRIPTS_DIR.is_dir():
        try:
            entries = sorted(config.SCRIPTS_DIR.rglob("*"), key=lambda p: str(p).lower())
        except OSError:
            entries = []
        for path in entries:
            if not path.is_file():
                continue
            if path.name.startswith(".") or "__pycache__" in path.parts:
                continue
            ext = path.suffix.lower()
            if ext not in SCRIPT_EXTS:
                continue
            pkey = _path_key(path)
            if pkey in seen_paths:
                continue
            try:
                rel = path.relative_to(config.ROOT)
            except ValueError:
                rel = path
            sid = _local_dir_id(rel, seen_ids)
            seen_ids.add(sid)
            seen_paths.add(pkey)
            results.append({
                "id": sid,
                "task_key": script_task_key(sid),
                "name": path.stem,
                "path": str(rel),
                "resolved_path": str(path),
                "ext": ext,
                "args": "",
                "workdir": "",
                "timeout_sec": 600,
                "require_admin": False,
                "description": "",
                "source": "local_dir",
                "exists": True,
            })
    return results


def get_script(key_or_id):
    sid = script_id_from_key(key_or_id)
    if not sid:
        return None
    for item in list_scripts(include_dir_scan=True):
        if item["id"] == sid:
            return item
    return None


def script_exists(key_or_id):
    return get_script(key_or_id) is not None


def save_script(
    name,
    path,
    args="",
    workdir="",
    timeout_sec=600,
    require_admin=False,
    description="",
    script_id=None,
):
    """登记或更新一条本地脚本配置，返回保存后的脚本字典。"""
    clean_path = _normalize_store_path(path)
    if not clean_path:
        raise ValueError("脚本文件路径不能为空")
    clean_name = str(name or "").strip() or Path(clean_path).stem
    items = _load_registered_raw()
    target_id = str(script_id or "").strip()

    if target_id:
        for item in items:
            if item["id"] == target_id:
                item.update({
                    "name": clean_name,
                    "path": clean_path,
                    "args": str(args or "").strip(),
                    "workdir": str(workdir or "").strip(),
                    "timeout_sec": as_int(timeout_sec, 600, low=10, what="script.timeout_sec"),
                    "require_admin": bool(require_admin),
                    "description": str(description or "").strip(),
                })
                _save_registered_raw(items)
                return get_script(target_id)

    # 若按路径已登记且未显式指定新 id，直接复用已有条目
    norm_key = _path_key(resolve_script_path(clean_path))
    if not target_id:
        for item in items:
            if _path_key(Path(item["resolved_path"])) == norm_key:
                item.update({
                    "name": clean_name,
                    "path": clean_path,
                    "args": str(args or "").strip(),
                    "workdir": str(workdir or "").strip(),
                    "timeout_sec": as_int(timeout_sec, 600, low=10, what="script.timeout_sec"),
                    "require_admin": bool(require_admin),
                    "description": str(description or "").strip(),
                })
                _save_registered_raw(items)
                return get_script(item["id"])

    existing_ids = {item["id"] for item in list_scripts(include_dir_scan=True)}
    if target_id and target_id not in {item["id"] for item in items}:
        new_id = target_id
    else:
        base_id = _slugify(clean_name)
        new_id = base_id
        n = 2
        while new_id in existing_ids:
            new_id = "{0}_{1}".format(base_id, n)
            n += 1

    items.append({
        "id": new_id,
        "name": clean_name,
        "path": clean_path,
        "args": str(args or "").strip(),
        "workdir": str(workdir or "").strip(),
        "timeout_sec": as_int(timeout_sec, 600, low=10, what="script.timeout_sec"),
        "require_admin": bool(require_admin),
        "description": str(description or "").strip(),
    })
    _save_registered_raw(items)
    return get_script(new_id)


def create_local_script(
    name,
    ext=".ps1",
    content=None,
    args="",
    workdir="",
    timeout_sec=600,
    require_admin=False,
    description="",
):
    """在 scripts/ 目录下新建脚本文件并登记到 configs/core/scripts.yaml。"""
    clean_name = str(name or "").strip()
    if not clean_name:
        raise ValueError("脚本名称不能为空")
    ext = str(ext or ".ps1").strip().lower()
    if not ext.startswith("."):
        ext = "." + ext
    if ext not in (".ps1", ".bat", ".cmd", ".py", ".sh"):
        raise ValueError("不支持新建的脚本类型：{0}".format(ext))
    ensure_scripts_dir()
    stem = _slugify(clean_name)
    file_path = config.SCRIPTS_DIR / (stem + ext)
    idx = 2
    while file_path.exists():
        file_path = config.SCRIPTS_DIR / ("{0}_{1}{2}".format(stem, idx, ext))
        idx += 1
    body = DEFAULT_TEMPLATES.get(ext, "") if content is None else str(content)
    enc = "utf-8-sig" if ext == ".ps1" else "utf-8"
    file_path.write_text(body, encoding=enc)
    return save_script(
        name=clean_name,
        path=str(file_path),
        args=args,
        workdir=workdir,
        timeout_sec=timeout_sec,
        require_admin=require_admin,
        description=description,
    )


def ensure_example_scripts(only_if_empty=True):
    """在 scripts/ 目录下生成内置示例脚本（发送通知、关机、启动某程序）并登记到 scripts.yaml。"""
    if only_if_empty:
        if config.SCRIPTS_YAML.is_file():
            return []
        if config.SCRIPTS_DIR.is_dir():
            has_any = any(
                p.is_file() and p.suffix.lower() in SCRIPT_EXTS
                for p in config.SCRIPTS_DIR.rglob("*")
            )
            if has_any:
                return []
    ensure_scripts_dir()
    created = []
    existing_ids = {item["id"] for item in _load_registered_raw()}
    for tpl in BUILTIN_EXAMPLE_SCRIPTS:
        file_path = config.SCRIPTS_DIR / tpl["filename"]
        if not file_path.exists():
            enc = "utf-8-sig" if file_path.suffix.lower() == ".ps1" else "utf-8"
            file_path.write_text(tpl["content"], encoding=enc)
        if tpl["id"] not in existing_ids:
            saved = save_script(
                name=tpl["name"],
                path=str(file_path),
                args=tpl.get("args", ""),
                workdir="",
                timeout_sec=tpl.get("timeout_sec", 600),
                require_admin=bool(tpl.get("require_admin", False)),
                description=tpl.get("description", ""),
                script_id=tpl["id"],
            )
            if saved:
                created.append(saved)
    return created


def is_inside_scripts_dir(path_obj):
    try:
        resolved = Path(path_obj).resolve(strict=False)
        root = config.SCRIPTS_DIR.resolve(strict=False)
        return resolved.is_relative_to(root) and resolved != root
    except OSError:
        return False


def delete_script(script_id, delete_file=False):
    """移除脚本配置；仅当文件位于 scripts/ 目录内且 delete_file=True 时才删除物理文件。"""
    sid = script_id_from_key(script_id)
    current = get_script(sid)
    if current is None:
        return False, "未找到脚本：{0}".format(sid)
    items = _load_registered_raw()
    new_items = [item for item in items if item["id"] != sid]
    if len(new_items) != len(items):
        _save_registered_raw(new_items)
    file_deleted = False
    file_path = Path(current["resolved_path"])
    if delete_file and file_path.is_file():
        if is_inside_scripts_dir(file_path):
            try:
                file_path.unlink()
                file_deleted = True
            except OSError as exc:
                return False, "删除脚本文件失败：{0}".format(exc)
        else:
            log.info("skip deleting external script file outside scripts/: %s", file_path)
    return True, "已删除{0}".format("（含本地脚本文件）" if file_deleted else "")


def is_text_script(script):
    ext = str((script or {}).get("ext") or "").lower()
    return ext in TEXT_SCRIPT_EXTS


def read_script_content(script, max_bytes=512 * 1024):
    path = Path(str((script or {}).get("resolved_path") or ""))
    if not path.is_file():
        return None, "脚本文件不存在：{0}".format(path)
    if not is_text_script(script):
        return None, "该文件为可执行二进制文件，不支持文本预览。"
    try:
        size = path.stat().st_size
        if size > max_bytes:
            return None, "文件体积较大（{0:.1f} KB），请使用外部编辑器查看。".format(size / 1024.0)
        raw = path.read_bytes()
        for enc in ("utf-8-sig", "utf-8", "gb18030"):
            try:
                return raw.decode(enc), ""
            except UnicodeDecodeError:
                continue
        return raw.decode("utf-8", errors="replace"), ""
    except OSError as exc:
        return None, "读取脚本失败：{0}".format(exc)


def write_script_content(script, text):
    path = Path(str((script or {}).get("resolved_path") or ""))
    if not path:
        raise ValueError("脚本路径无效")
    if not is_text_script(script):
        raise ValueError("二进制脚本不支持文本保存")
    path.parent.mkdir(parents=True, exist_ok=True)
    enc = "utf-8-sig" if path.suffix.lower() == ".ps1" else "utf-8"
    path.write_text(str(text or ""), encoding=enc)
    return True


def _split_args(raw_args):
    text = str(raw_args or "").strip()
    if not text:
        return []
    try:
        tokens = shlex.split(text, posix=(os.name != "nt"))
    except ValueError:
        return text.split()
    if os.name == "nt":
        cleaned = []
        for tok in tokens:
            if len(tok) >= 2 and tok[0] == tok[-1] and tok[0] in ('"', "'"):
                cleaned.append(tok[1:-1])
            else:
                cleaned.append(tok)
        return cleaned
    return tokens


def _resolve_python_exe():
    if os.name == "nt":
        venv_py = config.ROOT / ".venv" / "Scripts" / "python.exe"
        if venv_py.is_file():
            return str(venv_py)
        if not getattr(sys, "frozen", False) and sys.executable:
            return sys.executable
        return shutil.which("python") or shutil.which("py") or "python"
    return sys.executable or shutil.which("python3") or "python3"


def _resolve_powershell_exe():
    if os.name == "nt":
        return shutil.which("pwsh.exe") or shutil.which("powershell.exe") or "powershell.exe"
    return shutil.which("pwsh") or "pwsh"


def build_script_command(script, extra_args=""):
    """根据脚本后缀与附加参数构造 (cmd_list, workdir_path)。"""
    script_path = resolve_script_path(script.get("path") or script.get("resolved_path") or "")
    ext = script_path.suffix.lower()
    combined_args = _split_args(script.get("args")) + _split_args(extra_args)

    raw_workdir = str(script.get("workdir") or "").strip()
    if raw_workdir:
        wd = Path(raw_workdir)
        workdir = wd if wd.is_absolute() else (config.ROOT / wd)
    else:
        workdir = script_path.parent if script_path.parent.exists() else config.ROOT

    if ext == ".py":
        cmd = [_resolve_python_exe(), str(script_path)] + combined_args
    elif ext == ".ps1":
        cmd = [
            _resolve_powershell_exe(),
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(script_path),
        ] + combined_args
    elif ext in (".bat", ".cmd"):
        for part in [str(script_path)] + list(combined_args):
            if any(ch in part for ch in '&|<>^%!\r\n'):
                raise ValueError("批处理脚本路径或参数包含不安全的 cmd 元字符：{0!r}".format(part))
        cmd = ["cmd.exe", "/c", str(script_path)] + combined_args
    elif ext == ".sh":
        cmd = ["bash", str(script_path)] + combined_args
    else:
        cmd = [str(script_path)] + combined_args
    return cmd, workdir


def resolve_script_spec(key_or_id, extra_args=""):
    """构造可供 Supervisor 监督执行的标准 spec；找不到脚本返回 None。"""
    script = get_script(key_or_id)
    if script is None:
        return None
    name = script["name"]
    return {
        "display_name": name,
        "nav_name": name,
        "enabled": True,
        "launch_type": "script",
        "path": script["path"],
        "script_id": script["id"],
        "script_path": script["resolved_path"],
        "script_args": script.get("args", ""),
        "script_extra_args": str(extra_args or "").strip(),
        "script_workdir": script.get("workdir", ""),
        "retry": 0,
        "hang_timeout": as_int(script.get("timeout_sec", 600), 600, low=10, what="script.timeout_sec"),
        "require_admin": bool(script.get("require_admin", False)),
        "require_finish": False,
        "min_runtime_sec": 0,
        "manage_emulator": False,
        "sync_files": [],
        "links": [],
        "_is_script": True,
        "_script": dict(script),
    }
