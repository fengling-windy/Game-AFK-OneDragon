import base64
import os
import subprocess
import sys
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ROOT = Path(__file__).resolve().parents[1]


def create_icon():
    """从 gui/assets/app_icon.png 生成多尺寸圆角 gui/afk.ico（若已存在且无源文件则直接复用）。"""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    target = ROOT / "gui" / "afk.ico"
    src_png = ROOT / "gui" / "assets" / "app_icon.png"
    if not src_png.is_file():
        if target.is_file():
            print("icon reused:", target)
            return str(target)
        print("icon source missing:", src_png)
        return ""
    try:
        import struct
        from PySide6.QtCore import QBuffer, QIODevice, QRectF, Qt
        from PySide6.QtGui import QImage, QPainter, QPainterPath
        from PySide6.QtWidgets import QApplication

        QApplication.instance() or QApplication([])
        img = QImage(str(src_png))
        if img.isNull():
            return str(target) if target.is_file() else ""
        side = min(img.width(), img.height())
        sq = img.copy((img.width() - side) // 2, (img.height() - side) // 2, side, side)
        blobs = []
        for sz in (16, 24, 32, 48, 64, 128, 256):
            out = QImage(sz, sz, QImage.Format_ARGB32)
            out.fill(Qt.transparent)
            scaled = sq.scaled(sz, sz, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
            painter = QPainter(out)
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setRenderHint(QPainter.SmoothPixmapTransform)
            path = QPainterPath()
            r = sz * 0.22
            path.addRoundedRect(QRectF(0, 0, sz, sz), r, r)
            painter.setClipPath(path)
            painter.drawImage(0, 0, scaled)
            painter.end()
            buf = QBuffer()
            buf.open(QIODevice.WriteOnly)
            out.save(buf, "PNG")
            blobs.append((sz, bytes(buf.data())))
        header = struct.pack("<HHH", 0, 1, len(blobs))
        offset = 6 + 16 * len(blobs)
        entries = []
        for sz, data in blobs:
            w = 0 if sz >= 256 else sz
            h = 0 if sz >= 256 else sz
            entries.append(struct.pack("<BBBBHHII", w, h, 0, 0, 1, 32, len(data), offset))
            offset += len(data)
        target.write_bytes(header + b"".join(entries) + b"".join(d for _, d in blobs))
        print("icon created:", target)
        return str(target)
    except Exception as exc:
        print("icon creation skipped:", exc)
        if target.is_file():
            return str(target)
    return ""


def run_ps(command):
    encoded = base64.b64encode(command.encode("utf-16-le")).decode()
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    try:
        if proc.stdout.strip():
            print(proc.stdout.strip()[:4000])
    except Exception:
        pass
    if proc.returncode != 0:
        try:
            print(proc.stderr.strip()[:2000])
        except Exception:
            pass


def create_shortcuts(icon_path):
    desktop = os.path.join(os.environ.get("USERPROFILE", ""), "Desktop")
    lines = [
        "$ws = New-Object -ComObject WScript.Shell",
        "function New-AfkShortcut([string]$path, [string]$target, [string]$arguments, [string]$desc, [string]$icon) {",
        "  $lnk = $ws.CreateShortcut($path)",
        "  $lnk.TargetPath = $target",
        "  if ($arguments) { $lnk.Arguments = $arguments }",
        "  $lnk.WorkingDirectory = '{root}'".format(root=ROOT),
        "  $lnk.Description = $desc",
        "  if ($icon -and (Test-Path $icon)) { $lnk.IconLocation = $icon }",
        "  $lnk.Save()",
        "  Write-Host ('created: ' + $path)",
        "}",
    ]
    admin_exe = ROOT / "Game-AFK-OneDragon-Admin.exe"
    admin_vbs = ROOT / "tools" / "launch_admin.vbs"
    if admin_exe.is_file():
        target_path = str(admin_exe)
        target_args = ""
    else:
        target_path = r"$env:SystemRoot\System32\wscript.exe"
        target_args = '"{0}"'.format(admin_vbs)
    icon = icon_path or ""
    targets = [
        ("{0}\\Game-AFK-OneDragon(管理员).lnk".format(ROOT), "Game-AFK-OneDragon 管理员模式启动"),
    ]
    if desktop and os.path.isdir(desktop):
        targets += [
            ("{0}\\Game-AFK-OneDragon(管理员).lnk".format(desktop), "Game-AFK-OneDragon 管理员模式启动"),
        ]
    for path, desc in targets:
        t_expr = (
            '"{0}"'.format(target_path)
            if target_path.startswith("$env:")
            else "'{0}'".format(target_path.replace("'", "''"))
        )
        lines.append(
            "New-AfkShortcut '{}' {} '{}' '{}' '{}'".format(
                path.replace("'", "''"),
                t_expr,
                target_args.replace("'", "''"),
                desc,
                icon.replace("'", "''"),
            )
        )
    run_ps("\r\n".join(lines))


def main():
    icon = create_icon()
    create_shortcuts(icon)
    return 0


if __name__ == "__main__":
    sys.exit(main())
