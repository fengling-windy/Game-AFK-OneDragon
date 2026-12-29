# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置：构建单文件独立版 Game-AFK-OneDragon.exe（--onefile 模式，不依赖外部文件）。"""

from pathlib import Path
try:
    from PyInstaller.utils.hooks import collect_submodules
except ImportError:  # pragma: no cover
    def collect_submodules(_name):
        return []

ROOT = Path(SPECPATH).resolve().parent
ICON_PATH = ROOT / "gui" / "afk.ico"
ASSETS_DIR = ROOT / "gui" / "assets"
MONITOR_KIT_DIR = ROOT / "monitor_kit"

datas = []
if ASSETS_DIR.is_dir():
    datas.append((str(ASSETS_DIR), "gui/assets"))
if ICON_PATH.is_file():
    datas.append((str(ICON_PATH), "gui"))
if MONITOR_KIT_DIR.is_dir():
    for item in MONITOR_KIT_DIR.rglob("*"):
        if item.is_file() and "__pycache__" not in item.parts and item.suffix != ".pyc":
            rel_parent = item.relative_to(ROOT).parent.as_posix()
            datas.append((str(item), rel_parent))

hiddenimports = [
    "afk_core",
    "afk_core.ansi",
    "afk_core.autostart",
    "afk_core.chain_planner",
    "afk_core.cli",
    "afk_core.completion",
    "afk_core.config",
    "afk_core.configsync",
    "afk_core.daily_launch",
    "afk_core.doctor",
    "afk_core.emulator",
    "afk_core.events",
    "afk_core.housekeeping",
    "afk_core.idle",
    "afk_core.listval",
    "afk_core.monitor",
    "afk_core.notify",
    "afk_core.numval",
    "afk_core.proc",
    "afk_core.process_cleanup",
    "afk_core.project_ops",
    "afk_core.repair",
    "afk_core.report",
    "afk_core.scheduler",
    "afk_core.scripts",
    "afk_core.supervisor",
    "afk_core.updater",
    "gui",
    "gui.advanced_panel",
    "gui.cards",
    "gui.components",
    "gui.components.flow",
    "gui.icons",
    "gui.idle_prompt",
    "gui.live_log_columns",
    "gui.log_formatter",
    "gui.main",
    "gui.modern",
    "gui.nav_rail",
    "gui.project_status_page",
    "gui.run_order_page",
    "gui.run_stage",
    "gui.scripts_page",
    "gui.settings_page",
    "gui.spring",
    "gui.style",
    "gui.style.qss",
    "gui.themes",
    "gui.widget",
    "yaml",
    "psutil",
    "mss",
    "winotify",
    "onepush",
] + collect_submodules("onepush.providers")

excludes = [
    "PySide6.Qt3DAnimation",
    "PySide6.Qt3DCore",
    "PySide6.Qt3DExtras",
    "PySide6.Qt3DInput",
    "PySide6.Qt3DLogic",
    "PySide6.Qt3DRender",
    "PySide6.QtCharts",
    "PySide6.QtDataVisualization",
    "PySide6.QtMultimedia",
    "PySide6.QtMultimediaWidgets",
    "PySide6.QtOpenGL",
    "PySide6.QtOpenGLWidgets",
    "PySide6.QtPdf",
    "PySide6.QtPositioning",
    "PySide6.QtPrintSupport",
    "PySide6.QtQml",
    "PySide6.QtQuick",
    "PySide6.QtQuick3D",
    "PySide6.QtQuickWidgets",
    "PySide6.QtSensors",
    "PySide6.QtSerialPort",
    "PySide6.QtSql",
    "PySide6.QtTest",
    "PySide6.QtTextToSpeech",
    "PySide6.QtWebChannel",
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineQuick",
    "PySide6.QtWebEngineWidgets",
    "tkinter",
]

a = Analysis(
    [str(ROOT / "gui" / "main.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
)
pyz = PYZ(a.pure)

exe_kwargs = {}
if ICON_PATH.is_file():
    exe_kwargs["icon"] = str(ICON_PATH)
version_file = Path(SPECPATH) / "version_info.txt"
if version_file.is_file():
    exe_kwargs["version"] = str(version_file)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="Game-AFK-OneDragon",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    **exe_kwargs,
)
