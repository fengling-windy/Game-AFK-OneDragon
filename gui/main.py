import logging
import os
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path

import yaml

ROOT = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[1]
if not getattr(sys, "frozen", False) and str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

if __name__ == "__main__" and len(sys.argv) > 1 and sys.argv[1] == "--cli":
    if os.name == "nt" and getattr(sys, "frozen", False):
        try:
            import ctypes
            import msvcrt

            kernel32 = ctypes.windll.kernel32
            # 优先复用重定向管道/文件句柄，未重定向时再附着父控制台
            for std_id, attr in ((-11, "stdout"), (-12, "stderr")):
                cur = getattr(sys, attr, None)
                if cur is not None and not cur.closed:
                    continue
                handle = kernel32.GetStdHandle(std_id)
                if handle and handle not in (-1, 0):
                    file_type = kernel32.GetFileType(handle)
                    if file_type in (1, 3):  # FILE_TYPE_DISK / FILE_TYPE_PIPE
                        fd = msvcrt.open_osfhandle(handle, os.O_WRONLY)
                        setattr(sys, attr, open(fd, "w", encoding="utf-8", errors="replace", buffering=1))
            if (sys.stdout is None or sys.stdout.closed or sys.stderr is None or sys.stderr.closed):
                if kernel32.AttachConsole(-1):
                    if sys.stdout is None or sys.stdout.closed:
                        sys.stdout = open("CONOUT$", "w", encoding="utf-8", errors="replace", buffering=1)
                    if sys.stderr is None or sys.stderr.closed:
                        sys.stderr = open("CONOUT$", "w", encoding="utf-8", errors="replace", buffering=1)
        except Exception:
            pass
    from afk_core import cli as _afk_cli

    sys.exit(_afk_cli.main(sys.argv[2:]))

from PySide6.QtCore import QEvent, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QAction, QColor, QDesktopServices, QFont, QIcon, QKeySequence, QPainter, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QBoxLayout,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QStackedWidget,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from afk_core import config, daily_launch, doctor, idle, listval, numval, project_ops, scripts
from afk_core.chain_planner import is_run_busy, is_run_live
from afk_core.events import EventBus
from afk_core.idle import IdleWatcher
from afk_core.repair import RepairEngine
from afk_core.scheduler import Scheduler
from afk_core.supervisor import Supervisor, is_admin

from gui.modern import (
    AnimatedButton,
    AnimatedPill,
    CardBackground,
    add_shadow,
    apply_theme,
    current_theme,
    current_ui_scale,
    fade_in_widget,
    fade_in_window,
    normalize_ui_scale,
    scaled_px,
)
from gui.idle_prompt import (
    DECISION_BACKGROUND,
    DECISION_NONE,
    DECISION_STOP,
    IdlePromptDialog,
    decide_on_timeout,
)
from gui.cards import (
    STATUS_TEXT,
    _theme_status_colors,
)
from gui.advanced_panel import AdvancedPanel
from gui.live_log_columns import CORE_KEY, CORE_TITLE, MultiColumnLogBoard
from gui.nav_rail import NavRail
from gui.project_status_page import ProjectConfigPage
from gui.run_order_page import RunOrderPage
from gui.run_stage import RunStageWidget
from gui.scripts_page import ScriptsPage
from gui.settings_page import SettingsPage
from gui.widget import DesktopWidget
from gui import themes

# 深色主题的状态色（兼容旧引用；真正用的时候请用 _theme_status_colors()，
# 它会跟着当前主题走）。
STATUS_COLORS = themes.STATUS_PALETTE[themes.DEFAULT_THEME]



# 切过滤条件时最多重画多少行日志。event_buffer 上限 5000，全量重画实测
# 422ms（GUI 主线程僵住半秒），2000 行 156ms、1500 行 125ms；取 2000 作为
# 「够翻回去看」与「不卡」的折中。更早的记录仍在 event_buffer 与 events.jsonl。
LOG_RERENDER_LIMIT = 2000
LOG_BACKFILL_LIMIT = 400

# 每轮轮询最多取多少条事件、花多少毫秒在上面。历史缺陷：上限写死 500 条，
# 而 300ms 一轮只能消化 1667 条/秒——2026-11-11 MaaEnd 刷屏时实测峰值
# 14901 条/秒（`events.jsonl` 按秒统计），订阅队列（上限 5000）几秒就被灌满，
# 之后的新事件直接被丢弃：界面上看到的是几分钟前的日志，用户以为程序卡死。
# 改成「按时间预算收干」，洪峰时也不至于让 _poll 独占 GUI 主线程。
LOG_DRAIN_LIMIT = 4000
LOG_DRAIN_BUDGET_MS = 25.0
# 一轮最多往日志区画多少行。逐条 appendHtml 实测 0.05ms × 行数，批量拼一次
# "<br>".join 后 500 行约 29ms；洪峰期间只保留最近的若干行，其余仍在
# event_buffer 与 events.jsonl 里（切过滤器时能看到），并写一行提示说明跳过了多少。
LOG_RENDER_BATCH_LIMIT = 400
POLL_INTERVAL_ACTIVE_MS = 300
POLL_INTERVAL_BACKGROUND_MS = 2000


# 项目身份色（兼容旧引用；真正取色请用 _theme_project_colors() / _project_color()，
# 它们会跟着当前主题走）。
PROJECT_COLORS = themes.PROJECT_PALETTE[themes.DEFAULT_THEME]
DEFAULT_PALETTE = themes.PROJECT_FALLBACK_PALETTE[themes.DEFAULT_THEME]

LEVEL_COLORS = {
    "error": themes.status_color(themes.DEFAULT_THEME, "log_error"),
    "warn": themes.status_color(themes.DEFAULT_THEME, "log_warn"),
}

CHAIN_TEXT = {
    "idle": "空闲",
    "running": "运行中",
    "paused": "已暂停",
    "success": "全部完成",
    "failed": "有失败",
    "stopped": "已停止",
}

CHAIN_COLORS = {key: themes.chain_color(themes.DEFAULT_THEME, key) for key in CHAIN_TEXT}


def _theme_chain_colors(theme=None):
    return themes.chain_color_table(theme or current_theme())


def _theme_level_colors(theme=None):
    return themes.level_color_table(theme or current_theme())


def _theme_project_colors(custom=None, theme=None):
    """当前主题下的项目身份色表（卡片顶部色条 + 日志前缀）。

    历史缺陷：PROJECT_COLORS 是一份写死的亮色板，浅色主题的白卡/白底日志区上
    对比度只有 1.4–3.5（BetterGI #ffd54f 1.41、MaaEnd #ffb74d 1.73），色条还在
    但前缀文字基本糊进背景。改成按主题取表。

    注意 gui.project_colors 里出厂就写着那 8 个深色默认色，不能当成「用户自定义」
    直接盖掉主题色板（否则浅色主题永远是亮色）。只有和出厂默认值不同的项才算
    用户真改过，才覆盖。
    """
    name = themes.normalize_theme(theme or current_theme())
    colors = dict(themes.PROJECT_PALETTE.get(name, themes.PROJECT_PALETTE[themes.DEFAULT_THEME]))
    for key, value in (custom or {}).items():
        key, value = str(key), str(value)
        if themes.is_default_project_color(key, value):
            continue
        colors[key] = value
    return colors


def _project_color_for(key, theme=None, custom=None):
    """取单个项目的身份色；没登记过也没自定义时按名字哈希落到本主题备用板。"""
    name = themes.normalize_theme(theme or current_theme())
    override = (custom or {}).get(str(key))
    if override and not themes.is_default_project_color(key, override):
        return str(override)
    color = themes.project_color(name, key)
    if color is not None:
        return color
    return themes.project_fallback_color(name, key)


# 首选窗口尺寸。1360x900 在 1920x1080 / 125% 缩放（可用 1536x824）、
# 1366x768、1280x720 上都放不下，底部按钮会掉到屏幕外，所以要按实际可用
# 区域收敛，而不是写死。
PREFERRED_WINDOW_SIZE = (1360, 900)
# 页签区（实时日志等）与卡片区共用一个 QSplitter。卡片折行需要更高时，只能
# 从页签区借空间；算「卡片区还剩多少余量」时按这个最小值计，而不是按它当前
# 占的高度，否则它会把余量吃光、卡片区永远只放得下一行（用户看不到后两个项目）。
# 取 120 而不是 QSplitter 自己算出的 181：181 会让 1366x768 差 30px 放不下第二
# 行卡片，而日志区压到 120 仍能显示页签栏 + 过滤行 + 两行日志，比藏掉两张卡强。
SPLITTER_MIN_HEIGHT = 120


def _preferred_window_size(screen=None):
    """按屏幕可用区域算出不超过可用范围的首选窗口尺寸。"""
    from PySide6.QtGui import QGuiApplication

    width, height = PREFERRED_WINDOW_SIZE
    if screen is None:
        try:
            screen = QGuiApplication.primaryScreen()
        except Exception:
            screen = None
    if screen is None:
        return width, height
    try:
        avail = screen.availableGeometry()
    except Exception:
        return width, height
    if avail.width() <= 0 or avail.height() <= 0:
        return width, height
    # 留 2% 余量，避免窗口贴边（任务栏/Dock 吃掉几个像素就出现滚动条）
    limit_w = max(640, int(avail.width() * 0.98))
    limit_h = max(480, int(avail.height() * 0.98))
    return min(width, limit_w), min(height, limit_h)


_APP_ICON_CACHE = {}


def _find_app_icon_path():
    """查找应用图标资源（兼容源码目录与 PyInstaller 冻结目录）。"""
    candidates = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        mp = Path(meipass)
        candidates.extend([mp / "gui" / "assets" / "app_icon.png", mp / "gui" / "afk.ico"])
    here = Path(__file__).resolve().parent
    candidates.extend([
        here / "assets" / "app_icon.png",
        here / "afk.ico",
        config.ROOT / "gui" / "assets" / "app_icon.png",
        config.ROOT / "gui" / "afk.ico",
    ])
    for cand in candidates:
        if cand.is_file():
            return cand
    return None


def make_icon(theme=None):
    """应用图标：优先加载 gui/assets/app_icon.png，生成多尺寸平滑位图并缓存。"""
    norm = themes.normalize_theme(theme or current_theme())
    cached = _APP_ICON_CACHE.get(norm)
    if cached is not None:
        return cached
    icon_path = _find_app_icon_path()
    if icon_path is not None:
        src = QPixmap(str(icon_path))
        if not src.isNull():
            icon = QIcon()
            for sz in (16, 24, 32, 48, 64, 128, 256):
                icon.addPixmap(
                    src.scaled(sz, sz, Qt.KeepAspectRatio, Qt.SmoothTransformation)
                )
            _APP_ICON_CACHE[norm] = icon
            return icon
    # 兜底：资源缺失时绘制极简主题圆角占位
    token = themes.resolve(norm)
    pix = QPixmap(64, 64)
    pix.fill(Qt.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setPen(Qt.NoPen)
    painter.setBrush(QColor(token["accent"]))
    painter.drawRoundedRect(0, 0, 64, 64, 15, 15)
    painter.setPen(QColor(token["on_accent"]))
    painter.setFont(QFont("Inter", 16, QFont.Bold))
    painter.drawText(pix.rect(), Qt.AlignCenter, "AFK")
    painter.end()
    icon = QIcon(pix)
    _APP_ICON_CACHE[norm] = icon
    return icon


_SAFE_OPEN_SUFFIXES = frozenset({
    ".log", ".txt", ".md", ".json", ".jsonl",
    ".png", ".jpg", ".jpeg", ".bmp", ".webp",
    ".yaml", ".yml", ".ini", ".toml", ".cfg", ".conf", ".csv",
})


def _is_unc_path(raw):
    text = str(raw or "").strip()
    return text.startswith("\\\\") or text.startswith("//")


def _is_allowed_editable_path(path):
    """高级编辑器只允许写入 configs/ 或 logs/ 目录内的文件。"""
    try:
        resolved = Path(path).resolve(strict=False)
        allowed_roots = (
            (config.ROOT / "configs").resolve(strict=False),
            config.LOGS_DIR.resolve(strict=False),
        )
        return any(resolved.is_relative_to(root) and resolved != root for root in allowed_roots)
    except (OSError, ValueError):
        return False


def _prune_chain_entry_stale(entry, is_alive_fn):
    """清理单份运行顺序配置（profile 或旧版顶层 chain）中已删除的项目，返回被移除的键集合。"""
    if not isinstance(entry, dict):
        return set(), False
    raw_tasks = entry.get("tasks") if isinstance(entry.get("tasks"), list) else None
    order = listval.as_str_list(entry.get("order"), what="chain.order")
    blocks = listval.as_str_groups(entry.get("parallel_blocks"), what="chain.parallel_blocks")

    dropped = set()
    changed = False
    if raw_tasks is not None:
        kept_tasks = []
        for item in raw_tasks:
            if not isinstance(item, dict):
                kept_tasks.append(item)
                continue
            proj = str(item.get("project") or "")
            if is_alive_fn(proj):
                kept_tasks.append(item)
            else:
                dropped.add(str(item.get("id") or proj or ""))
        kept_ids = {str(t.get("id") or t.get("project") or "") for t in kept_tasks if isinstance(t, dict) and (t.get("id") or t.get("project"))}
        stale_order = [k for k in order if k not in kept_ids]
        new_order = [k for k in order if k in kept_ids]
        stale_blocks = [k for b in blocks for k in b if k not in kept_ids]
        new_blocks = []
        for block in blocks:
            kept = [k for k in block if k in kept_ids]
            if len(kept) >= 2:
                new_blocks.append(kept)
        dropped |= set(stale_order) | set(stale_blocks)
        if len(kept_tasks) != len(raw_tasks) or new_order != order or new_blocks != blocks:
            entry["tasks"] = kept_tasks
            entry["order"] = new_order
            entry["parallel_blocks"] = new_blocks
            changed = True
    else:
        stale_order = [k for k in order if not is_alive_fn(k)]
        new_order = [k for k in order if is_alive_fn(k)]
        stale_blocks = [k for b in blocks for k in b if not is_alive_fn(k)]
        new_blocks = []
        for block in blocks:
            kept = [k for k in block if is_alive_fn(k)]
            if len(kept) >= 2:
                new_blocks.append(kept)
        dropped |= set(stale_order) | set(stale_blocks)
        if new_order != order or new_blocks != blocks:
            entry["order"] = new_order
            entry["parallel_blocks"] = new_blocks
            changed = True
    dropped.discard("")
    return dropped, changed


def _prune_stale_chain_projects(chain_cfg, alive_projects, is_alive_fn=None):
    """在内存中的 chain 配置里递归清理所有 profile 及顶层镜像中已删除的项目。

    返回 (sorted_dropped_keys, changed)。若存在 chain.profiles，会同时把当前激活
    profile 镜像到顶层 chain.tasks/order/parallel_blocks，保持与 project_ops 一致。
    """
    if not isinstance(chain_cfg, dict):
        return [], False
    if is_alive_fn is None:
        alive = set(alive_projects or ())

        def is_alive_fn(proj_key):
            return proj_key in alive or (
                scripts.is_script_project(proj_key) and scripts.script_exists(proj_key)
            )

    dropped_all = set()
    changed = False
    raw_profiles = chain_cfg.get("profiles")
    if isinstance(raw_profiles, dict) and raw_profiles:
        for entry in raw_profiles.values():
            if isinstance(entry, dict):
                dropped, entry_changed = _prune_chain_entry_stale(entry, is_alive_fn)
                dropped_all |= dropped
                changed = changed or entry_changed

        # 同时检查顶层旧镜像是否残留已删项目，并把当前激活配置同步回顶层镜像
        active = str(chain_cfg.get("active_profile") or "").strip()
        if active not in raw_profiles or not isinstance(raw_profiles.get(active), dict):
            active = "default" if isinstance(raw_profiles.get("default"), dict) else next(
                (pid for pid, ent in raw_profiles.items() if isinstance(ent, dict)),
                "",
            )
            if active and chain_cfg.get("active_profile") != active:
                chain_cfg["active_profile"] = active
                changed = True
        active_entry = raw_profiles.get(active) if active else None
        if isinstance(active_entry, dict):
            top_probe = {
                "tasks": list(chain_cfg["tasks"]) if isinstance(chain_cfg.get("tasks"), list) else None,
                "order": chain_cfg.get("order"),
                "parallel_blocks": chain_cfg.get("parallel_blocks"),
            }
            if top_probe["tasks"] is None:
                top_probe.pop("tasks", None)
            top_dropped, top_changed = _prune_chain_entry_stale(top_probe, is_alive_fn)
            dropped_all |= top_dropped
            has_profile_tasks = isinstance(active_entry.get("tasks"), list)
            want_tasks = (
                [dict(t) for t in active_entry["tasks"] if isinstance(t, dict)]
                if has_profile_tasks
                else None
            )
            want_order = list(
                active_entry.get("order")
                or ([t["id"] for t in (want_tasks or []) if t.get("id")])
            )
            want_blocks = [list(b) for b in (active_entry.get("parallel_blocks") or [])]
            mirror_drifted = (
                (has_profile_tasks and chain_cfg.get("tasks") != want_tasks)
                or (chain_cfg.get("order") is not None and chain_cfg.get("order") != want_order)
                or (chain_cfg.get("parallel_blocks") is not None and chain_cfg.get("parallel_blocks") != want_blocks)
            )
            if changed or top_changed or mirror_drifted:
                if has_profile_tasks:
                    chain_cfg["tasks"] = want_tasks
                elif "tasks" in chain_cfg:
                    chain_cfg.pop("tasks", None)
                chain_cfg["order"] = want_order
                chain_cfg["parallel_blocks"] = want_blocks
                changed = True
    else:
        dropped, top_changed = _prune_chain_entry_stale(chain_cfg, is_alive_fn)
        dropped_all |= dropped
        changed = changed or top_changed
    return sorted(dropped_all), changed


class MainWindow(QMainWindow):
    doctor_result = Signal(list)
    # IdleWatcher 在后台线程回调，必须用 Signal 把「该弹提示框了」投递回 GUI 线程：
    # Qt 的跨线程 signal/slot 会自动排队到接收者所在线程执行，而 QTimer.singleShot
    # 在「没有事件循环的线程」里创建的定时器永远不会触发（这正是空闲挂机空转的根因）。
    idle_triggered = Signal(float)
    # Scheduler 在后台线程定时触发，必须经由 Signal 回到 GUI 主线程再读控件和启动任务链。
    schedule_triggered = Signal(str)
    # 后台任务（更新/自检）结束时把按钮恢复可用。worker 在后台线程跑，
    # 不能直接碰控件，统一用 Signal 排队回 GUI 线程。
    task_finished = Signal(str)
    # 「界面」按钮在后台线程里拉起项目窗口，成功/失败都要写一行日志。
    # 后台线程直接写 log_view 属跨线程操作控件，必须走 Signal。
    gui_log = Signal(str, str, str)

    # 拖动过程中邻居让位用的补间时长（毫秒）。160ms 是「松手归位」那种一次性
    # 过渡的合适值，但拖动时每次鼠标移动都会重启一轮，160ms 追不上手速，邻居
    # 看起来像「松手才变」；缩到 90ms 才跟手，同时保留了滑动感而非瞬移。
    DRAG_ANIM_MS = 90
    # 响应式断点：< 820px 左侧导航自动收缩为 56px 纯图标栏；< 640px 工具栏切换纵向堆叠
    COMPACT_NAV_WIDTH = 820
    MOBILE_BREAKPOINT = 640

    def __init__(self, elevate_declined=False):
        super().__init__()
        self._elevate_declined = bool(elevate_declined)
        self.settings = config.settings()
        self.auto_run_requested = "--autorun" in sys.argv
        self.start_in_tray = "--tray" in sys.argv
        self.no_widget = "--no-widget" in sys.argv
        custom_colors = (self.settings.get("gui") or {}).get("project_colors") or {}
        # 按开窗时读到的主题取色板（main() 已经在建窗口前 apply_theme 过）
        self._applied_theme = self._active_theme()
        self._applied_ui_scale = normalize_ui_scale((self.settings.get("gui") or {}).get("ui_scale", 1.0))
        self.project_colors = _theme_project_colors(custom_colors, self._applied_theme)
        self.setWindowTitle("Game-AFK-OneDragon 一键挂机")
        # 默认尺寸按屏幕可用区域收敛：写死 1360x900 在 1366x768 的笔记本上
        # 会矮出屏幕 132px（窗口底边压到任务栏以下，底部按钮点不到），
        # 1280x720/1920x1080+缩放 125% 的机器上同样越界。
        self._initial_geometry_applied = False
        # 恢复上次窗口尺寸、以及 _fit_to_screen 夹紧的 resizing 期间不要写盘
        self._geometry_restoring = False
        self.resize(*_preferred_window_size())
        self.setWindowIcon(make_icon())

        self.bus = EventBus()
        self.bus.start_server()
        self.repair = RepairEngine(self.bus, self.settings)
        self.supervisor = Supervisor(self.bus, settings=self.settings, repair=self.repair, on_change=self._on_change)
        self._registry_cache = config.registry()
        self._did_intro = False
        self._last_chain_for_completion = None
        self._last_done_today = None
        self._last_chain_busy = None
        self._ts_cache_sec = -1
        self._ts_cache_str = ""
        self._narrow_mode = False
        self._last_auto_compact = None
        # 懒加载的次级页面实例（「运行」「Script」「项目配置」「设置 + 高级设置」首屏不实例化，
        # 切页或访问对应 property 时才挂载进 stack，降低冷启动耗时与控件树体积）
        self._order_slot = None
        self._order_page_inst = None
        self._scripts_slot = None
        self._scripts_page_inst = None
        self._projects_slot = None
        self._projects_page_inst = None
        self._settings_slot = None
        self._settings_page_inst = None
        self._advanced_inst = None
        self.event_buffer = deque(maxlen=5000)
        self._skipped_since_notice = 0
        self._skip_notice_at = 0.0
        self._build_ui()
        self._build_tray()

        self.queue = self.bus.subscribe()
        self._pending_bg_ui_sync = False
        self._bg_dropped_render_events = False
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._poll)
        self.timer.start(POLL_INTERVAL_ACTIVE_MS)

        self.schedule_triggered.connect(self._start_scheduled_chain_gui)
        self.scheduler = Scheduler(config.settings, self._on_scheduled_chain, self.bus)
        self.scheduler.start()

        # 空闲自动挂机：全局无鼠标键盘输入达到 idle.minutes 时弹提示框
        self._idle_dialog = None
        # 空闲状态快照缓存（见 _idle_status_cached）：读 settings.yaml 要 4ms，
        # 不能按 300ms 轮询的节奏读。
        self._idle_status_cache = {}
        self._idle_status_at = 0.0
        self._idle_cooldown_deadline = 0.0
        self.idle_triggered.connect(self._prompt_idle)
        self.idle_watcher = IdleWatcher(
            config.settings,
            self._on_idle_trigger,
            self.bus,
            is_busy=self._chain_is_busy,
            is_done_today=self._is_done_today,
        )
        self.idle_watcher.start()

        # 桌面小组件
        self.widget = None
        # 拖动时合并落盘：moveEvent 按鼠标采样率触发，逐帧写 yaml 会有几十次磁盘写入。
        self._widget_pos_timer = QTimer(self)
        self._widget_pos_timer.setSingleShot(True)
        self._widget_pos_timer.setInterval(400)
        self._widget_pos_timer.timeout.connect(self._flush_widget_pos)
        if not self.no_widget:
            self._build_widget()

        # 窗口尺寸同样合并落盘：拖边框时 resizeEvent 每帧都触发，逐帧写 yaml
        # 会有几十次磁盘写入（与小组件拖动、数值框防抖同一套思路）。
        self._geometry_timer = QTimer(self)
        self._geometry_timer.setSingleShot(True)
        self._geometry_timer.setInterval(400)
        self._geometry_timer.timeout.connect(self._flush_window_geometry)

        self.doctor_result.connect(self._render_doctor)
        self.task_finished.connect(self._end_task)
        self.gui_log.connect(self._append_log)
        try:
            from afk_core.housekeeping import cleanup_logs

            threading.Thread(
                target=lambda: cleanup_logs(self.bus, config.settings()),
                daemon=True,
                name="afk-housekeeping",
            ).start()
        except Exception as exc:
            # 日志清理跑不起来不该拦住开窗，但要留痕：用户看到 logs/ 一直变大、
            # 报告目录越堆越多时，能从这里查到是不是清理线程没起来。
            logging.getLogger("afk.gui").warning("housekeeping thread failed: %s", exc)

        # 刚启动就自动更新全部项目（pre_run.at_startup，默认开）
        try:
            if self.supervisor.run_startup_updates():
                self._append_log("core", "info", "启动更新：正在后台更新全部项目...")
        except Exception as exc:
            # 启动更新失败以前是静默的：用户以为「已经在更新」，实际一个都没跑。
            self._append_log("core", "warn", "启动更新没能开始：{0}".format(exc))
            logging.getLogger("afk.gui").warning("startup updates failed: %s", exc)

        if self._elevate_declined:
            self._append_log(
                "core",
                "warn",
                "管理员权限请求已取消或失败，当前以普通权限运行（可在「设置 → 常规」关闭「以管理员权限运行」）",
            )
        self._schedule_startup_autorun()

    def _build_ui(self):
        central = QWidget()
        central.setObjectName("central")
        # 背景图垫在最底层：单独一个控件而不是在 central 上自绘，避免 QSS 背景
        # 与手绘图混在一起（会出现「一半黑一半图」）。见 CardBackground 注释。
        self.background = CardBackground(central)
        self.background.setGeometry(central.rect())
        self.background.lower()
        self.background.set_fill(themes.resolve(self._theme_name())["window"])
        root_layout = QHBoxLayout(central)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        # -- 左侧导航栏 --------------------------------------------------------
        # 历史：这里曾为每个带 gui 段的项目挂一个 page:XXX 导航项，点进去用
        # QWindow.fromWinId 把项目自己的窗口「抓」进本窗口。那套做法在真机上
        # 问题很多（窗口被抢走后布局错乱、跨进程输入法/焦点异常、关窗后进程
        # 残留），已整体移除。现在只保留「一键挂机」这一套编排入口，项目界面
        # 一律由卡片上的「界面」按钮用原生方式独立打开。
        self.nav = NavRail("FLC")
        self.nav.add_item("overview", "总览", icon="home")
        self.nav.add_item("order", "运行", icon="order")
        self.nav.add_item("projects", "项目", icon="status")
        self.nav.add_item("scripts", "Script", icon="terminal")
        self.nav.add_item("settings", "设置", icon="settings", bottom=True)
        self.nav.finish()
        nav_collapsed = bool((self.settings.get("gui") or {}).get("nav_collapsed", False))
        self.nav.set_user_collapsed(nav_collapsed, emit=False, animate=False)
        self.nav.apply_ui_scale(current_ui_scale(), animate=False)
        self.nav.navigate.connect(self._navigate)
        self.nav.collapsed_changed.connect(self._on_nav_collapsed_changed)
        root_layout.addWidget(self.nav)

        # -- 右侧页面堆栈 --------------------------------------------------------
        self.stack = QStackedWidget()
        root_layout.addWidget(self.stack, 1)

        overview = QWidget()
        overview.setObjectName("central")
        self._overview_page = overview
        root = QVBoxLayout(overview)
        root.setContentsMargins(16, 12, 16, 10)
        root.setSpacing(12)
        self._overview_layout = root

        header = QFrame()
        header.setObjectName("header")
        header_layout = QVBoxLayout(header)
        header_layout.setContentsMargins(16, 9, 16, 9)
        header_layout.setSpacing(6)

        top = QHBoxLayout()
        top.setSpacing(12)
        self._header_top_layout = top
        self._header_logo = None
        title = QLabel("总览")
        title.setObjectName("title")
        self._subtitle_label = None
        brand_row = QHBoxLayout()
        brand_row.setSpacing(10)
        brand_row.addWidget(title, 0, Qt.AlignVCenter)
        brand_row.addStretch(1)
        top.addLayout(brand_row, 1)

        primary_actions = QHBoxLayout()
        primary_actions.setSpacing(8)
        self.overview_profile_combo = QComboBox()
        self.overview_profile_combo.setMinimumWidth(scaled_px(124, minimum=104))
        self.overview_profile_combo.setToolTip("选择总览展示与「开始」运行的顺序配置")
        self.overview_profile_combo.currentIndexChanged.connect(self._on_overview_profile_changed)
        self.chain_pill = AnimatedPill("空闲", _theme_chain_colors()["idle"])
        self.chain_btn = AnimatedButton("开始", variant="primary")
        self.chain_btn.setObjectName("primary")
        add_shadow(self.chain_btn, alpha=105, blur=16, dy=2)
        self.pause_btn = AnimatedButton("暂停", variant="default")
        self.pause_btn.setToolTip("暂停任务链：停止当前任务，但不退出")
        self.pause_btn.hide()
        self.stop_all_btn = AnimatedButton("全部停止", variant="danger")
        self.stop_all_btn.setObjectName("danger")
        primary_actions.addWidget(self.overview_profile_combo)
        primary_actions.addWidget(self.chain_pill)
        primary_actions.addWidget(self.chain_btn)
        primary_actions.addWidget(self.pause_btn)
        primary_actions.addWidget(self.stop_all_btn)
        top.addLayout(primary_actions)
        header_layout.addLayout(top)
        root.addWidget(header)

        self.run_stage = RunStageWidget()
        self.run_stage.set_gui_probe(self._can_open_gui)
        self.run_stage.stop_requested.connect(self.stop_project)
        self.run_stage.gui_requested.connect(self.open_project_page)
        self.run_stage.logs_requested.connect(self.show_project_logs)
        self.run_stage.open_order_requested.connect(lambda: self._navigate("order"))
        root.addWidget(self.run_stage, 0)

        auto_open_logs = bool((self.settings.get("gui") or {}).get("auto_open_running_logs", True))
        self.log_board = MultiColumnLogBoard(auto_open=auto_open_logs)
        self.log_board.setMinimumHeight(SPLITTER_MIN_HEIGHT)
        self.log_board.set_column_providers(self._project_color, self._backfill_lines_for)
        self.log_board.auto_open_toggled.connect(self._toggle_auto_open_logs)
        self.log_board.rerender_requested.connect(self._rerender_log)
        self.log_board.start_requested.connect(self.start_chain)
        self._sync_log_catalog()
        self.log_board.open_column(CORE_KEY, CORE_TITLE, self._project_color(CORE_KEY))
        self._log_splitter = self.log_board
        root.addWidget(self.log_board, 1)

        self.stack.addWidget(overview)  # index 0 = 总览

        # -- 路由级懒加载占位槽（首屏只构建总览页） ----------------------------
        self._order_slot = QWidget()
        self._order_slot.setObjectName("central")
        self.stack.addWidget(self._order_slot)  # index 1 = 运行（懒加载）

        self._projects_slot = QWidget()
        self._projects_slot.setObjectName("central")
        self.stack.addWidget(self._projects_slot)  # index 2 = 项目（懒加载）

        self._scripts_slot = QWidget()
        self._scripts_slot.setObjectName("central")
        self.stack.addWidget(self._scripts_slot)  # index 3 = Script（懒加载）

        self._settings_slot = QWidget()
        self._settings_slot.setObjectName("central")
        self.stack.addWidget(self._settings_slot)  # index 4 = 设置（懒加载）

        self.nav.set_active("overview", animate=False)
        self.setCentralWidget(central)

        self._refresh_overview_profiles()
        self._update_run_stage(self.supervisor.status_snapshot())

        self.chain_btn.clicked.connect(self.start_chain)
        self.pause_btn.clicked.connect(self._toggle_pause_chain)
        self.stop_all_btn.clicked.connect(self.stop_all)

        # 全局快捷操作：Ctrl+Enter 一键挂机，Ctrl+K 跳转到总览并聚焦日志搜索
        self._sc_start = QShortcut(QKeySequence("Ctrl+Return"), self)
        self._sc_start.activated.connect(self._shortcut_start_chain)
        self._sc_start_enter = QShortcut(QKeySequence("Ctrl+Enter"), self)
        self._sc_start_enter.activated.connect(self._shortcut_start_chain)
        self._sc_search = QShortcut(QKeySequence("Ctrl+K"), self)
        self._sc_search.activated.connect(self._shortcut_focus_log_search)

    def _shortcut_start_chain(self):
        if self.chain_btn.isEnabled():
            self.start_chain()

    def _shortcut_focus_log_search(self):
        self._navigate("overview")
        board = getattr(self, "log_board", None)
        if board is not None and getattr(board, "search", None) is not None:
            board.search.setFocus()
            board.search.selectAll()

    # -- 路由级懒加载属性访问器（兼容直接取 window.order_page / projects_page / settings_page / advanced） --
    def _ensure_order_page(self):
        if self._order_page_inst is not None:
            return self._order_page_inst
        page = RunOrderPage(
            registry_getter=lambda: config.registry(),
            settings_getter=lambda: config.settings(),
            color_getter=self._project_color,
            log_fn=self._append_log,
            runs_getter=lambda: (self.supervisor.status_snapshot().get("runs") or {}),
            parent=self.stack,
        )
        page.order_changed.connect(self._on_order_changed)
        page.scripts_changed.connect(self._on_scripts_changed)
        page.chain_start_requested.connect(self.start_chain)
        page.chain_stop_requested.connect(self.stop_all)
        page.start_requested.connect(self.start_project)
        page.stop_requested.connect(self.stop_project)
        page.logs_requested.connect(self.show_project_logs)
        page.gui_requested.connect(self.open_project_page)
        self._order_page_inst = page
        self._sync_order_page_chain_state()
        if self._order_slot is not None:
            idx = self.stack.indexOf(self._order_slot)
            if idx >= 0:
                was_current = self.stack.currentWidget() is self._order_slot
                self.stack.removeWidget(self._order_slot)
                self._order_slot.deleteLater()
                self._order_slot = None
                self.stack.insertWidget(idx, page)
                if was_current:
                    self.stack.setCurrentWidget(page)
        return page

    def _ensure_scripts_page(self):
        if self._scripts_page_inst is not None:
            return self._scripts_page_inst
        page = ScriptsPage(log_fn=self._append_log, parent=self.stack)
        page.scripts_changed.connect(self._on_scripts_changed)
        page.run_requested.connect(self._run_custom_script_now)
        page.add_to_run_requested.connect(self._add_script_to_run)
        page.open_path_requested.connect(self._open_path)
        self._scripts_page_inst = page
        if self._scripts_slot is not None:
            idx = self.stack.indexOf(self._scripts_slot)
            if idx >= 0:
                was_current = self.stack.currentWidget() is self._scripts_slot
                self.stack.removeWidget(self._scripts_slot)
                self._scripts_slot.deleteLater()
                self._scripts_slot = None
                self.stack.insertWidget(idx, page)
                if was_current:
                    self.stack.setCurrentWidget(page)
        return page

    def _ensure_projects_page(self):
        if self._projects_page_inst is not None:
            return self._projects_page_inst
        page = ProjectConfigPage(
            registry_getter=lambda: config.registry(),
            color_getter=self._project_color,
            log_fn=self._append_log,
            bus=self.bus,
            parent=self.stack,
        )
        page.projects_changed.connect(self._reload_registry)
        page.open_gui_requested.connect(self.open_project_page)
        page.open_path_requested.connect(self._open_path)
        self._projects_page_inst = page
        if self._projects_slot is not None:
            idx = self.stack.indexOf(self._projects_slot)
            if idx >= 0:
                was_current = self.stack.currentWidget() is self._projects_slot
                self.stack.removeWidget(self._projects_slot)
                self._projects_slot.deleteLater()
                self._projects_slot = None
                self.stack.insertWidget(idx, page)
                if was_current:
                    self.stack.setCurrentWidget(page)
        return page

    def _ensure_advanced(self):
        if self._advanced_inst is None:
            self._advanced_inst = AdvancedPanel(
                save_text=self._save_text,
                load_text=self._load_text,
                open_path=self._open_path,
                run_doctor=self._run_doctor_task,
            )
        return self._advanced_inst

    def _ensure_settings_page(self):
        if self._settings_page_inst is not None:
            return self._settings_page_inst
        adv = self._ensure_advanced()
        page = SettingsPage(log_fn=self._append_log, advanced=adv, bus=self.bus, parent=self.stack)
        page.changed.connect(self._on_settings_changed)
        page.theme_changed.connect(self._on_theme_changed)
        page.ui_scale_changed.connect(self._on_ui_scale_changed)
        page.open_path_requested.connect(self._open_path)
        page.reset_window_size_requested.connect(self._reset_window_size)
        page.run_updates_requested.connect(self.run_updates)
        page.run_mumu_updater_requested.connect(self.run_mumu_updater)
        page.verify_patches_requested.connect(self.verify_patches)
        page.relaunch_admin_requested.connect(self.relaunch_as_admin)
        self._settings_page_inst = page
        if self._settings_slot is not None:
            idx = self.stack.indexOf(self._settings_slot)
            if idx >= 0:
                was_current = self.stack.currentWidget() is self._settings_slot
                self.stack.removeWidget(self._settings_slot)
                self._settings_slot.deleteLater()
                self._settings_slot = None
                self.stack.insertWidget(idx, page)
                if was_current:
                    self.stack.setCurrentWidget(page)
        return page

    @property
    def order_page(self):
        return self._ensure_order_page()

    @order_page.setter
    def order_page(self, value):
        self._order_page_inst = value

    @property
    def scripts_page(self):
        return self._ensure_scripts_page()

    @scripts_page.setter
    def scripts_page(self, value):
        self._scripts_page_inst = value

    @property
    def projects_page(self):
        return self._ensure_projects_page()

    @projects_page.setter
    def projects_page(self, value):
        self._projects_page_inst = value

    @property
    def advanced(self):
        self._ensure_settings_page()
        return self._advanced_inst

    @advanced.setter
    def advanced(self, value):
        self._advanced_inst = value

    @property
    def settings_page(self):
        return self._ensure_settings_page()

    @settings_page.setter
    def settings_page(self, value):
        self._settings_page_inst = value

    # 兼容直接访问旧字段的调用点
    @property
    def log_view(self):
        return self.log_board.log_view

    @property
    def cards(self):
        return self._order_page_inst.cards if self._order_page_inst is not None else {}

    @property
    def cards_host(self):
        return self._order_page_inst.cards_host if self._order_page_inst is not None else None

    @property
    def links(self):
        return self._order_page_inst.links if self._order_page_inst is not None else None

    def _navigate(self, key):
        """导航栏切换页面（总览 / 运行 / 项目 / Script / 设置）。"""
        page = None
        if key == "overview":
            page = self.stack.widget(0)
        elif key == "order":
            already_built = self._order_page_inst is not None
            page = self._ensure_order_page()
            if already_built:
                page.update_runs(self.supervisor.status_snapshot().get("runs"))
        elif key == "scripts":
            already_built = self._scripts_page_inst is not None
            page = self._ensure_scripts_page()
            if already_built:
                page.reload()
        elif key == "projects":
            already_built = self._projects_page_inst is not None
            page = self._ensure_projects_page()
            if already_built:
                page.reload()
        elif key == "settings":
            already_built = self._settings_page_inst is not None
            page = self._ensure_settings_page()
            if already_built:
                page.reload_from_disk()
        else:
            return
        if page is None:
            return
        settings_page = self._settings_page_inst
        if settings_page is not None and self.stack.currentWidget() is settings_page:
            settings_page.flush_pending()
        already_current = self.stack.currentWidget() is page
        self.stack.setCurrentWidget(page)
        self.nav.set_active(key, animate=self.isVisible())
        if not already_current:
            fade_in_widget(page, duration=150)

    def open_project_page(self, key):
        """项目卡片「界面」按钮 → 用原生方式独立打开该项目的界面窗口。

        历史：这里曾切到「项目嵌入页」，用 QWindow.fromWinId + createWindowContainer
        把项目自己的窗口抓进本窗口显示。那套嵌入在真机上有连锁问题（窗口被
        抢走后布局错乱、跨进程焦点/输入法异常、关本窗口后子进程残留），已整体
        移除。现在就是拉一个独立的进程，窗口归它自己管，跟手动双击一样。
        """
        self._open_project_gui(key)

    def _open_project_gui(self, key):
        """后台线程拉起项目的配置界面（不阻塞 UI，不嵌入）。"""
        def worker():
            try:
                ok = self.supervisor.open_project_gui(key)
            except Exception as exc:
                self.gui_log.emit(key, "error", "打开界面失败: {0}".format(exc))
                return
            if ok:
                self.gui_log.emit(key, "info", "已打开 {0} 的界面".format(key))
            else:
                self.gui_log.emit(key, "warn", "无法打开 {0} 的界面：注册表里没有配置 gui 入口".format(key))

        threading.Thread(target=worker, daemon=True, name="afk-gui-" + key).start()

    # -- 运行顺序 / 总览舞台 / 多列日志桥接 -----------------------------------
    def _registry_projects(self):
        return (self._registry_cache or config.registry()).get("projects", {}) or {}

    def _base_project_for(self, key):
        text = str(key or CORE_KEY)
        if text == CORE_KEY:
            return CORE_KEY
        entry = self.supervisor._task_entry_for(text) if hasattr(self, "supervisor") else None
        if entry is not None:
            return entry.get("project", text)
        if "#" in text:
            return text.split("#", 1)[0]
        return text

    def _can_open_gui(self, key):
        base = self._base_project_for(key)
        spec = self._registry_projects().get(base) or {}
        return bool(spec.get("gui"))

    def _task_display_info(self, task_id):
        """返回 (短显示名, 配置名)；同时兼容任务 ID（如 BAAH#2）和原始项目键。"""
        projects = self._registry_projects()
        sup = getattr(self, "supervisor", None)
        snap = {"chain_status": getattr(sup, "chain_status", "idle"), "chain_profile": getattr(sup, "_active_chain_profile", "")}
        profile_id = self._stage_profile_id(snap)
        tasks = project_ops.load_tasks(self.settings, {"projects": projects}, profile_id=profile_id)
        entry = next((t for t in tasks if t["id"] == task_id), None)
        base = entry["project"] if entry is not None else self._base_project_for(task_id)
        spec = projects.get(base) or {}
        short = project_ops.project_nav_name(base, spec)
        cfg = (entry or {}).get("config") or ""
        if not cfg:
            uses_inst = base == "MaaEnd" or any("{instance}" in str(a) for a in (spec.get("args") or []))
            cfg = str(spec.get("instance" if uses_inst else "config_name") or "")
        if task_id != base and "#" in str(task_id):
            short = "{0} #{1}".format(short, str(task_id).split("#", 1)[1])
        return short, cfg

    def _log_col_info(self, key):
        if key == CORE_KEY:
            return CORE_TITLE, self._project_color(CORE_KEY)
        short, cfg = self._task_display_info(key)
        title = "{0} ({1})".format(short, cfg) if cfg else short
        return title, self._project_color(key)

    def _status_pair(self, status):
        palette = _theme_status_colors()
        return STATUS_TEXT.get(status, status), palette.get(status, palette["pending"])

    def _sync_log_catalog(self):
        board = getattr(self, "log_board", None)
        if board is None:
            return
        projects = self._registry_projects()
        tasks = project_ops.load_tasks(self.settings, {"projects": projects})
        items = []
        seen = set()
        for task in tasks:
            tid = task["id"]
            if tid in seen:
                continue
            seen.add(tid)
            items.append((tid, self._log_col_info(tid)[0]))
        for key, spec in projects.items():
            if key in seen:
                continue
            seen.add(key)
            short = project_ops.project_nav_name(key, spec)
            items.append((key, short))
        for item in scripts.list_scripts(include_dir_scan=True):
            tk = item["task_key"]
            if tk in seen:
                continue
            seen.add(tk)
            items.append((tk, item["name"]))
        board.set_catalog(items)

    def _backfill_lines_for(self, key):
        board = getattr(self, "log_board", None)
        if board is None:
            return []
        known_cols = set(board.column_keys()) | {key}
        matched = []
        # 倒序扫描 + 早停：任务失败/停止切回系统日志时不再顺向格式化全部 5000 条事件；
        # 系统日志只回填系统事件与各项目状态/结果/错误摘要，不把已关闭任务的数千条刷屏 log 灌进来。
        for event in reversed(self.event_buffer):
            if not board.accepts(event):
                continue
            proj = str(event.get("project") or CORE_KEY)
            if key == CORE_KEY:
                if proj != CORE_KEY:
                    if proj in known_cols or event.get("kind") == "log":
                        continue
            elif proj != key:
                continue
            matched.append(event)
            if len(matched) >= LOG_BACKFILL_LIMIT:
                break
        matched.reverse()
        return [self._event_to_html(event) for event in matched]

    def _toggle_auto_open_logs(self, checked):
        def mutate(settings):
            settings.setdefault("gui", {})["auto_open_running_logs"] = bool(checked)

        if self._mutate_settings(mutate) is None:
            board = getattr(self, "log_board", None)
            if board is not None:
                want_prev = bool((self.settings.get("gui") or {}).get("auto_open_running_logs", True))
                board.auto_open_check.blockSignals(True)
                board.auto_open_check.setChecked(want_prev)
                board.auto_open_check.blockSignals(False)
            return
        self._append_log("core", "info", "项目运行时自动开启日志列: {0}".format("开" if checked else "关"))

    def _refresh_overview_profiles(self, selected_override=None):
        combo = getattr(self, "overview_profile_combo", None)
        if combo is None:
            return
        registry = {"projects": self._registry_projects()}
        active_id, _profiles = project_ops.load_chain_profiles(self.settings, registry)
        items = project_ops.list_chain_profiles(self.settings, registry)
        target = str(selected_override or "").strip() or active_id
        combo.blockSignals(True)
        combo.clear()
        for pid, name in items:
            combo.addItem(name, pid)
        idx = combo.findData(target)
        combo.setCurrentIndex(max(0, idx))
        combo.blockSignals(False)

    def _on_overview_profile_changed(self, _index):
        combo = getattr(self, "overview_profile_combo", None)
        if combo is None or not combo.isEnabled():
            return
        pid = str(combo.currentData() or "").strip()
        if not pid:
            return
        registry = {"projects": self._registry_projects()}
        cur_active, _profiles = project_ops.load_chain_profiles(self.settings, registry)
        if pid == cur_active:
            return
        try:
            _new_pid, name = project_ops.switch_chain_profile(pid, registry=registry)
        except (ValueError, OSError) as exc:
            self._append_log("core", "error", "切换运行顺序配置失败: {0}".format(exc))
            QMessageBox.warning(self, "切换配置失败", str(exc))
            self._refresh_overview_profiles()
            return
        self.settings = config.settings()
        self.supervisor.settings = self.settings
        self._sync_log_catalog()
        self._update_run_stage(self.supervisor.status_snapshot())
        if self._order_page_inst is not None:
            self._order_page_inst.reload_tasks(settings=self.settings, registry=self._registry_cache)
        if self._settings_page_inst is not None:
            self._settings_page_inst.refresh_profile_choices(self.settings)
        self._append_log("core", "info", "总览已切换运行顺序配置：{0}".format(name))

    def _on_order_changed(self):
        self.settings = config.settings()
        self.supervisor.settings = self.settings
        self._refresh_overview_profiles()
        self._sync_log_catalog()
        self._update_run_stage(self.supervisor.status_snapshot())
        if self._settings_page_inst is not None:
            self._settings_page_inst.reload_from_disk()

    def _on_scripts_changed(self):
        self.settings = config.settings()
        self.supervisor.settings = self.settings
        if self._scripts_page_inst is not None:
            self._scripts_page_inst.reload()
        if self._order_page_inst is not None:
            self._order_page_inst.reload_tasks(settings=self.settings, registry=self._registry_cache)
        self._sync_log_catalog()
        self._update_run_stage(self.supervisor.status_snapshot())

    def _add_script_to_run(self, task_key):
        registry = self._registry_cache or config.registry()
        try:
            tid = project_ops.add_task(task_key, "", settings=config.settings(), registry=registry)
        except (ValueError, OSError) as exc:
            self._append_log("core", "error", "添加本地脚本到运行列表失败: {0}".format(exc))
            QMessageBox.warning(self, "保存失败", str(exc))
            return
        name = project_ops.project_nav_name(task_key)
        self._append_log("core", "info", "已将本地脚本添加到运行列表：{0} ({1})".format(name, tid))
        self.settings = config.settings()
        self.supervisor.settings = self.settings
        if self._order_page_inst is not None:
            self._order_page_inst.reload_tasks(settings=self.settings, registry=registry)
        self._sync_log_catalog()
        self._update_run_stage(self.supervisor.status_snapshot())

    def _run_custom_script_now(self, task_key):
        self._sync_log_catalog()
        self._navigate("overview")
        self.show_project_logs(task_key)
        self.start_project(task_key)

    def _reset_window_size(self):
        def mutate(settings):
            gui_cfg = settings.setdefault("gui", {})
            gui_cfg.pop("window_size", None)

        if self._mutate_settings(mutate) is None:
            return
        self._geometry_restoring = True
        try:
            self.resize(*_preferred_window_size())
            self._fit_to_screen()
        finally:
            self._geometry_restoring = False
        self._append_log("core", "info", "已重置为默认窗口尺寸")

    def _stage_profile_id(self, snapshot=None):
        snap = snapshot or {}
        chain_status = str(snap.get("chain_status") or "idle")
        if chain_status in ("running", "paused") and snap.get("chain_profile"):
            return str(snap.get("chain_profile"))
        combo = getattr(self, "overview_profile_combo", None)
        if combo is not None:
            pid = str(combo.currentData() or "").strip()
            if pid:
                return pid
        return None

    def _update_run_stage(self, snapshot):
        stage = getattr(self, "run_stage", None)
        if stage is None:
            return
        projects = self._registry_projects()
        profile_id = self._stage_profile_id(snapshot)
        tasks = [
            t["id"]
            for t in project_ops.load_tasks(self.settings, {"projects": projects}, profile_id=profile_id)
            if t.get("enabled", True)
        ]
        runs = (snapshot or {}).get("runs") or {}
        queue = (snapshot or {}).get("chain_queue") or []
        chain_status = (snapshot or {}).get("chain_status") or "idle"
        last_round = (snapshot or {}).get("last_round")
        stage.update_stage(
            tasks=tasks,
            runs=runs,
            queue=queue,
            chain_status=chain_status,
            name_of=lambda k: self._task_display_info(k)[0],
            config_of=lambda k: self._task_display_info(k)[1],
            color_of=self._project_color,
            status_of=self._status_pair,
            last_round=last_round,
        )

    def visible_card_keys(self):
        if self._order_page_inst is not None:
            return self._order_page_inst.visible_card_keys()
        return [t["id"] for t in project_ops.load_tasks(self.settings, self._registry_cache)]

    def parallel_groups(self):
        if self._order_page_inst is not None:
            return self._order_page_inst.parallel_groups()
        return []

    def toggle_parallel(self, key):
        return self.order_page.toggle_parallel(key)

    def _reload_project_colors(self):
        custom = (self.settings.get("gui") or {}).get("project_colors") or {}
        self.project_colors = _theme_project_colors(custom, self._active_theme())
        if self._order_page_inst is not None:
            runs = (self.supervisor.status_snapshot().get("runs") or {}) if hasattr(self, "supervisor") else {}
            self._order_page_inst.refresh_theme(self._project_color, runs)

    def _on_settings_changed(self):
        self.settings = config.settings()
        self.supervisor.settings = self.settings
        self._refresh_overview_profiles()
        repair_engine = getattr(self, "repair", None)
        if repair_engine is None:
            repair_engine = getattr(self.supervisor, "repair", None)
        if repair_engine is not None:
            repair_engine.reload(self.settings)
        gui_cfg = self.settings.get("gui") or {}
        if self.widget is not None:
            want = bool(gui_cfg.get("widget_enabled", False))
            if self.widget.isVisible() != want:
                self.widget.setVisible(want)
        board = getattr(self, "log_board", None)
        if board is not None:
            want_auto = bool(gui_cfg.get("auto_open_running_logs", True))
            if board.auto_open_check.isChecked() != want_auto:
                board.auto_open_check.blockSignals(True)
                board.auto_open_check.setChecked(want_auto)
                board.auto_open_check.blockSignals(False)
        idle_cfg = self.settings.get("idle") or {}
        for action, want in (
            (getattr(self, "widget_action", None), bool(gui_cfg.get("widget_enabled", False))),
            (getattr(self, "idle_action", None), bool(idle_cfg.get("enabled", False))),
        ):
            if action is None or action.isChecked() == want:
                continue
            action.blockSignals(True)
            action.setChecked(want)
            action.blockSignals(False)
        self._reload_project_colors()
        self._sync_settings_editor()
        self._apply_theme(
            self._theme_name(),
            persist=False,
            ui_scale=normalize_ui_scale(gui_cfg.get("ui_scale", 1.0)),
        )
        self._sync_log_catalog()
        self._update_run_stage(self.supervisor.status_snapshot())
        if self._order_page_inst is not None:
            self._order_page_inst.reload_tasks(self.settings, self._registry_cache)

    def _theme_name(self):
        gui_cfg = self.settings.get("gui") or {}
        return themes.normalize_theme(gui_cfg.get("theme"))

    def _active_theme(self):
        return getattr(self, "_current_theme", None) or self._theme_name()

    def _apply_theme(self, name, persist=True, ui_scale=None):
        name = themes.normalize_theme(name)
        gui_cfg = self.settings.get("gui") or {}
        scale = normalize_ui_scale(gui_cfg.get("ui_scale", 1.0) if ui_scale is None else ui_scale)
        self._current_theme = name
        scale_changed = abs(getattr(self, "_applied_ui_scale", 1.0) - scale) > 0.005
        theme_changed = getattr(self, "_applied_theme", None) != name
        app = QApplication.instance()
        if app is not None and (theme_changed or scale_changed):
            apply_theme(app, name, ui_scale=scale)
        background = getattr(self, "background", None)
        if background is not None:
            background.set_fill(themes.resolve(name)["window"])
            background.set_image(str(gui_cfg.get("background_image") or "").strip())
            background.set_opacity(
                numval.as_int(
                    gui_cfg.get("background_opacity", 100),
                    100,
                    low=0,
                    high=100,
                    what="gui.background_opacity",
                )
            )
        self._applied_theme = name
        self._applied_ui_scale = scale

        nav = getattr(self, "nav", None)
        if (theme_changed or scale_changed) and nav is not None and hasattr(nav, "set_icon_color"):
            token = themes.resolve(name)
            nav.set_icon_color(token["nav_text"], accent=token["accent"])
        if scale_changed and nav is not None and hasattr(nav, "apply_ui_scale"):
            nav.apply_ui_scale(scale, animate=False)
        if scale_changed and getattr(self, "chain_pill", None) is not None:
            self.chain_pill.refresh_scale()

        if theme_changed:
            self.setWindowIcon(make_icon(name))
        header_logo = getattr(self, "_header_logo", None)
        if header_logo is not None:
            logo_px = max(28, int(round(36 * scale)))
            header_logo.setPixmap(make_icon(name).pixmap(logo_px, logo_px))
        if getattr(self, "tray", None) is not None:
            self.tray.setIcon(make_icon(name))
        custom_colors = (self.settings.get("gui") or {}).get("project_colors") or {}
        self.project_colors = _theme_project_colors(custom_colors, name)

        if theme_changed or scale_changed:
            self._refresh_button_variants()
            runs = {}
            try:
                runs = (self.supervisor.status_snapshot().get("runs") or {}) if hasattr(self, "supervisor") else {}
            except Exception:
                runs = {}
            if getattr(self, "run_stage", None) is not None:
                self.run_stage.refresh_theme()
                self._update_run_stage(self.supervisor.status_snapshot())
            if getattr(self, "log_board", None) is not None:
                self.log_board.refresh_theme(self._project_color)
                if self.event_buffer:
                    self._rerender_log()
            if self._order_page_inst is not None:
                self._order_page_inst.refresh_theme(self._project_color, runs)
                self._order_page_inst._sync_cards_height()
            if getattr(self, "widget", None) is not None:
                self.widget.refresh_theme()
            if self._advanced_inst is not None:
                self._advanced_inst.refresh_theme()
            if self._projects_page_inst is not None:
                self._projects_page_inst.refresh_theme()
            if self._scripts_page_inst is not None:
                self._scripts_page_inst.refresh_theme()
            if self._settings_page_inst is not None:
                self._settings_page_inst.refresh_theme()

    def _on_ui_scale_changed(self, scale):
        self.settings = config.settings()
        self._apply_theme(self._active_theme(), persist=False, ui_scale=scale)

    def _refresh_button_variants(self):
        for button in self.findChildren(AnimatedButton):
            button.set_variant(button.variant_name)

    def _on_theme_changed(self, name):
        self.settings = config.settings()
        self._apply_theme(name)

    def _build_tray(self):
        self.tray = QSystemTrayIcon(make_icon(), self)
        menu = QMenu()
        show_action = QAction("显示主窗口", self)
        show_action.triggered.connect(self._show_main_window)
        chain_action = QAction("一键挂机", self)
        chain_action.triggered.connect(self.start_chain)
        self.bg_chain_action = QAction("仅运行不占用鼠标任务", self)
        self.bg_chain_action.triggered.connect(self.start_chain_background)
        stop_action = QAction("全部停止", self)
        stop_action.triggered.connect(self.stop_all)
        self.widget_action = QAction("桌面小组件", self)
        self.widget_action.setCheckable(True)
        self.widget_action.setChecked(bool((self.settings.get("gui") or {}).get("widget_enabled", False)))
        self.widget_action.toggled.connect(self.toggle_widget)
        self.idle_action = QAction("空闲自动挂机", self)
        self.idle_action.setCheckable(True)
        self.idle_action.setChecked(bool((self.settings.get("idle") or {}).get("enabled", False)))
        self.idle_action.toggled.connect(self._toggle_idle_enabled)
        quit_action = QAction("退出", self)
        quit_action.triggered.connect(self._quit)
        menu.addAction(show_action)
        menu.addAction(chain_action)
        menu.addAction(self.bg_chain_action)
        menu.addAction(stop_action)
        menu.addSeparator()
        menu.addAction(self.widget_action)
        menu.addAction(self.idle_action)
        menu.addSeparator()
        menu.addAction(quit_action)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._tray_activated)
        self.tray.show()

    def _tray_activated(self, reason):
        if reason == QSystemTrayIcon.DoubleClick:
            self._show_main_window()

    def _open_path(self, path):
        raw = str(path or "").strip()
        if not raw:
            return
        if _is_unc_path(raw):
            QMessageBox.warning(self, "已阻止", "为防止网络凭据泄漏，不允许直接打开 UNC 网络路径：\n{0}".format(raw))
            return
        target = Path(raw)
        try:
            resolved = target.resolve(strict=False)
        except OSError:
            resolved = target
        if _is_unc_path(str(resolved)):
            QMessageBox.warning(self, "已阻止", "为防止网络凭据泄漏，不允许打开指向 UNC 的符号链接：\n{0}".format(raw))
            return
        if not resolved.exists():
            QMessageBox.warning(self, "不存在", "路径不存在: {0}".format(target))
            return
        if resolved.is_file() and resolved.suffix.lower() not in _SAFE_OPEN_SUFFIXES:
            choice = QMessageBox.question(
                self,
                "确认打开文件",
                "该文件类型可能被系统直接执行，确定要打开吗？\n\n{0}".format(resolved),
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if choice != QMessageBox.Yes:
                return
        startfile = getattr(os, "startfile", None)
        if callable(startfile):
            try:
                startfile(str(resolved))
            except OSError as exc:
                QMessageBox.warning(self, "打开失败", "{0}\n{1}".format(target, exc))
            return
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(resolved))):
            QMessageBox.warning(self, "打开失败", "无法使用系统默认程序打开：\n{0}".format(target))

    def _load_text(self, edit, path):
        """把文件内容读进编辑器（面板搬进 gui/advanced_panel.py，脏标记归它管）。"""
        advanced = self._advanced_inst or self.advanced
        if advanced is None:
            return
        advanced.load_text(edit, path)
        if advanced._settings_edit is not None and edit is advanced._settings_edit:
            advanced.mark_settings_loaded()

    def _sync_settings_editor(self):
        """设置文件在别处被改后，若高级设置已创建且编辑器未脏就跟着刷新。"""
        advanced = self._advanced_inst
        if advanced is not None:
            advanced.sync_settings_editor()

    def _save_text(self, edit, path):
        if not _is_allowed_editable_path(path):
            QMessageBox.critical(
                self,
                "保存被拒绝",
                "只允许保存 configs/ 或 logs/ 目录内的配置文件：\n\n{0}".format(path),
            )
            return
        text = edit.toPlainText()
        if str(path).lower().endswith((".yaml", ".yml")):
            try:
                parsed = yaml.safe_load(text)
            except Exception as exc:
                QMessageBox.critical(self, "YAML 校验失败", "配置未保存，请先修正语法错误：\n\n{0}".format(exc))
                return
            # 语法通过还不够：顶层必须是映射。写成 `- a` 或一整句文字都能被
            # yaml 解析成功，但存进去之后所有 settings().get(...) 立刻崩，程序
            # 打不开也改不回来（只能手工编辑文件）。
            if parsed is not None and not isinstance(parsed, dict):
                QMessageBox.critical(
                    self,
                    "YAML 校验失败",
                    "配置未保存：顶层必须是「键: 值」映射，当前读到的是{0}。".format(
                        "列表" if isinstance(parsed, list) else "单个值"
                    ),
                )
                return
            # 空内容同样要拦：把整份配置改成注释（或在「读取失败」提示上直接按
            # 保存）都会让 safe_load 得到 None，写进去之后 settings() 立刻变成空
            # 映射——运行顺序、空闲挂机、开机自启、配色全部回到默认值，界面还
            # 一本正经地显示「已保存」，用户根本不知道配置被清空了。
            if not parsed:
                QMessageBox.critical(
                    self,
                    "YAML 校验失败",
                    "配置未保存：内容为空（或只有注释），保存后整份配置会被清空，"
                    "所有设置都会回到默认值。确实要清空请直接编辑文件。",
                )
                return
        try:
            # 原子写：设置页的合并落盘、窗口尺寸保存、这里的手工编辑保存都可能
            # 撞在同一份文件上；write_text 先截断再写，另一边正读就会拿到空文件。
            config.write_text_atomic(Path(path), text)
            self._append_log("core", "info", "已保存 {0}".format(path))
            saved = Path(path)
            if saved == Path(config.SETTINGS_YAML):
                self.settings = config.settings()
                self.supervisor.settings = self.settings
                if self._settings_page_inst is not None:
                    self.settings_page.reload_from_disk()
                # 托盘勾选、桌面小组件可见性也要跟着文件走。
                self._on_settings_changed()
                # 刚写进去的就是编辑器里这一份，脏标记清掉，后续外部改动可以再同步
                advanced = self._advanced_inst
                if advanced is not None and advanced._settings_edit is not None and edit is advanced._settings_edit:
                    advanced.mark_settings_loaded()
            elif saved == Path(config.PROJECTS_YAML):
                self._reload_registry()
            elif saved == Path(config.REPAIR_YAML):
                # 「修复规则」保存后同样要让运行中的引擎看到新规则，否则只能重启
                repair_engine = getattr(self, "repair", None)
                if repair_engine is None:
                    repair_engine = getattr(self.supervisor, "repair", None)
                if repair_engine is not None:
                    repair_engine.reload()
        except Exception as exc:
            QMessageBox.critical(self, "保存失败", str(exc))

    def _drop_stale_project_keys(self, projects):
        """注册表里已删除的项目，从所有 chain.profiles 及顶层 chain.order / tasks / parallel_blocks 清掉。"""
        import copy

        alive = set(projects)

        def _is_alive(proj_key):
            return proj_key in alive or (
                scripts.is_script_project(proj_key) and scripts.script_exists(proj_key)
            )

        probe_chain = copy.deepcopy(self.settings.get("chain") or {})
        dropped_preview, has_changes = _prune_stale_chain_projects(
            probe_chain, alive, is_alive_fn=_is_alive
        )
        if not has_changes:
            return []

        dropped_actual = []

        def mutate(settings):
            chain_cfg = settings.setdefault("chain", {})
            if not isinstance(chain_cfg, dict):
                chain_cfg = {}
                settings["chain"] = chain_cfg
            dropped, _changed = _prune_stale_chain_projects(
                chain_cfg, alive, is_alive_fn=_is_alive
            )
            dropped_actual[:] = dropped

        if self._mutate_settings(mutate) is None:
            return []
        return dropped_actual or dropped_preview

    def _reload_registry(self):
        """注册表变动后刷新运行顺序页、项目配置页、日志目录与副标题。"""
        registry = config.registry()
        projects = registry.get("projects", {}) or {}
        self._registry_cache = registry
        self.supervisor.registry = registry
        self._drop_stale_project_keys(projects)
        self.settings = config.settings()
        self.supervisor.settings = self.settings

        if self._order_page_inst is not None:
            self._order_page_inst.reload_tasks(self.settings, registry)
        if self._settings_page_inst is not None:
            self._settings_page_inst.reload_from_disk()
        if self._projects_page_inst is not None:
            self._projects_page_inst.reload()

        self._sync_log_catalog()
        self._update_run_stage(self.supervisor.status_snapshot())
        label = getattr(self, "_subtitle_label", None)
        if label is not None:
            text = self._subtitle_text(registry)
            label.setText(text)
            label.setToolTip(text)
        self._append_log("core", "info", "项目注册表已重新加载：{0} 个项目".format(len(projects)))

    def _on_nav_collapsed_changed(self, collapsed):
        def mutate(settings):
            settings.setdefault("gui", {})["nav_collapsed"] = bool(collapsed)

        self._mutate_settings(mutate)

    def run_updates(self):
        from afk_core.emulator import MuMuController
        from afk_core.updater import Updater

        if not self._begin_task("update"):
            # 历史缺陷：连点「立即更新」会并发起多个更新线程（实测连点三次
            # 三个线程同时 clone，同一个 git 工作树被三个进程同时操作，报
            # 「index.lock 存在」；耗时长又看不出在干什么）。现在同一时刻
            # 只允许一个更新任务，按钮在运行期间变灰。
            return

        def worker():
            try:
                settings = config.settings()
                pre = settings.get("pre_run") or {}
                if pre.get("update_emulator", True):
                    MuMuController(self.bus, settings).update_check()
                if pre.get("update_projects", True):
                    Updater(self.bus, settings).update_all_projects()
            finally:
                self.task_finished.emit("update")

        self._append_log("core", "info", "开始手动更新（项目 + 模拟器）...")
        threading.Thread(target=worker, daemon=True, name="afk-manual-update").start()

    def run_mumu_updater(self):
        from afk_core.emulator import MuMuController

        if not self._begin_task("update"):
            return

        def worker():
            try:
                settings = config.settings()
                emu_cfg = settings.setdefault("pre_run", {}).setdefault("emulator", {})
                emu_cfg["updater_mode"] = "gui"
                MuMuController(self.bus, settings).update_check()
            finally:
                self.task_finished.emit("update")

        self._append_log("core", "info", "启动 MuMu 更新器...")
        threading.Thread(target=worker, daemon=True, name="afk-mumu-update").start()

    def _on_scheduled_chain(self, profile_id=None):
        """由 Scheduler 后台线程回调：仅通过 Signal 切回 GUI 主线程，禁止直接读 Qt 控件。"""
        self.schedule_triggered.emit(str(profile_id or "").strip())

    def _start_scheduled_chain_gui(self, profile_id=""):
        pid = str(profile_id or "").strip() or str((config.settings().get("schedule") or {}).get("profile") or "").strip() or None
        self.start_chain(profile_id=pid)

    def _schedule_startup_autorun(self):
        busy = self._chain_is_busy()
        reason = daily_launch.decide_startup_autorun(
            self.settings,
            cli_autorun=self.auto_run_requested,
            is_busy=busy,
        )
        if reason == "cli":
            self._append_log("core", "info", "--autorun 已启用，2 秒后自动开始一键挂机")
            QTimer.singleShot(2000, self, lambda: self._execute_startup_autorun("cli"))
        elif reason == "always":
            self._append_log("core", "info", "启动后自动开始一键挂机已启用，2 秒后自动开始一键挂机")
            QTimer.singleShot(2000, self, lambda: self._execute_startup_autorun("always"))
        elif reason == "daily_first":
            self._append_log("core", "info", "每天第一次启动自动运行已启用，2 秒后自动开始一键挂机")
            QTimer.singleShot(2000, self, lambda: self._execute_startup_autorun("daily_first"))
        elif (
            not busy
            and config.autostart_first_launch_daily_enabled(self.settings)
            and daily_launch.triggered_today()
        ):
            self._append_log("core", "info", "每天第一次启动自动运行：今日已触发过，本次启动不重复自动运行")

    def _execute_startup_autorun(self, reason):
        started = daily_launch.execute_startup_autorun(
            reason,
            start_chain=self.start_chain,
            is_busy=self._chain_is_busy,
            is_quitting=lambda: bool(getattr(self, "_quitting", False)),
            get_settings=config.settings,
            log_fn=self._append_log,
        )
        if reason == "daily_first" and self._settings_page_inst is not None:
            self._settings_page_inst.refresh_daily_launch_status()
        return started

    def start_chain(self, _checked=False, profile_id=None):
        self.settings = config.settings()
        self.supervisor.settings = self.settings
        self.supervisor.registry = config.registry()
        self._registry_cache = self.supervisor.registry
        self.settings = self.supervisor.settings
        pid = str(profile_id or "").strip() or None
        if pid is None:
            combo = getattr(self, "overview_profile_combo", None)
            if combo is not None:
                pid = str(combo.currentData() or "").strip() or None
        return bool(self.supervisor.run_chain(profile_id=pid))

    def start_chain_background(self, _checked=False, profile_id=None):
        self.settings = config.settings()
        self.supervisor.settings = self.settings
        self.supervisor.registry = config.registry()
        self._registry_cache = self.supervisor.registry
        self.settings = self.supervisor.settings
        pid = str(profile_id or "").strip() or None
        self.supervisor.start_chain(background_only=True, profile_id=pid)

    def start_project(self, key):
        threading.Thread(target=self.supervisor.start_project, args=(key,), daemon=True, name="afk-start-" + key).start()

    def stop_project(self, key):
        threading.Thread(target=self.supervisor.stop_project, args=(key,), daemon=True, name="afk-stop-" + key).start()

    def relaunch_as_admin(self):
        """以管理员权限重新启动当前程序并退出当前普通权限实例。"""
        if os.name != "nt":
            self._append_log("core", "info", "当前系统不支持 Windows 管理员提权重启")
            return
        if is_admin():
            self._append_log("core", "info", "当前已处于管理员权限运行")
            return
        busy = self._busy_project_keys()
        if not self._confirm_quit_with_busy(busy):
            return
        if _relaunch_as_admin():
            self._append_log("core", "info", "已请求以管理员权限重启，即将关闭当前窗口…")
            self._quit()
        else:
            self._append_log("core", "warn", "管理员提权重启已取消或失败，继续以当前权限运行")

    def stop_all(self, _checked=False):
        """在后台线程执行全部停止（kill_tree / psutil 扫描 / 落盘），避免阻塞 GUI 主线程。"""
        if getattr(self, "_stopping_all", False):
            return
        self._stopping_all = True
        if hasattr(self, "stop_all_btn"):
            self.stop_all_btn.setEnabled(False)
        self._sync_order_page_chain_state()

        def _worker():
            try:
                self.supervisor.stop_all()
            finally:
                self._stopping_all = False
                QTimer.singleShot(0, self, self._on_stop_all_done)

        threading.Thread(target=_worker, daemon=True, name="afk-stop-all").start()

    def _on_stop_all_done(self):
        if hasattr(self, "stop_all_btn"):
            self.stop_all_btn.setEnabled(True)
        self._sync_chain_controls()

    def show_project_logs(self, key):
        self._navigate("overview")
        title, color = self._log_col_info(key)
        self.log_board.open_column(
            key,
            title,
            color,
            backfill_lines=self._backfill_lines_for(key),
            focus=True,
            manual=True,
        )

    def _open_project_logs(self, key):
        """项目页「打开日志」：打开该项目本次运行自己的日志文件。

        取文件的顺序是「本地运行对象 → 状态快照 → 磁盘上最新的同名文件 →
        日志根目录」。历史缺陷：`ProjectRun.to_dict()` 没有输出 `out_log`，
        而这里只读快照的 `run["out_log"]`，于是永远取不到，每次都退到
        `glob("{key}_*.out.log")[-1]`——多次运行后碰巧也是最新那份，但语义
        并不是「你点的这张卡这一次运行」；项目从没跑过、或日志被清理过时，
        还会退成打开整个 logs 目录。
        """
        out_log = None
        # 1. 本地运行对象：最准，连刚启动还没落盘的那次也能定位。
        run = (getattr(self.supervisor, "runs", None) or {}).get(key)
        candidate = getattr(run, "out_log", None) if run is not None else None
        if candidate is not None:
            try:
                if Path(candidate).exists():
                    out_log = Path(candidate)
            except OSError as exc:
                logging.getLogger("afk.gui").debug("check run out_log failed: %s", exc)
        # 2. 状态快照（跨进程/从 state.json 恢复出来的运行）。
        if out_log is None:
            try:
                entry = (self.supervisor.status_snapshot().get("runs") or {}).get(key) or {}
                snapshot_path = entry.get("out_log")
                if snapshot_path and Path(snapshot_path).exists():
                    out_log = Path(snapshot_path)
            except Exception as exc:
                logging.getLogger("afk.gui").debug("read snapshot out_log failed: %s", exc)
        # 3. 磁盘上最新的同名日志（老版本留下的运行没有 out_log 记录）。
        if out_log is None:
            project_dir = config.PROJECT_LOGS
            if project_dir.exists():
                matches = sorted(project_dir.glob("{0}_*.out.log".format(key)))
                if matches:
                    out_log = matches[-1]
        self._open_path(out_log if out_log is not None else config.LOGS_DIR)

    def _clear_log(self):
        self.log_board.clear_all()
        self.event_buffer.clear()

    def _project_color(self, project):
        colors = getattr(self, "project_colors", None) or {}
        key = str(project)
        if key in colors:
            return colors[key]
        base = self._base_project_for(key)
        if base in colors:
            return colors[base]
        if scripts.is_script_project(base):
            return themes.project_color(self._active_theme(), "script") or _project_color_for("script", self._active_theme())
        custom = (self.settings.get("gui") or {}).get("project_colors") or {}
        return _project_color_for(base, self._active_theme(), custom)

    def _format_ts(self, ts=None):
        if not hasattr(self, "_ts_formatter"):
            from gui.log_formatter import TimestampFormatter

            self._ts_formatter = TimestampFormatter()
        return self._ts_formatter.format(ts)

    def _log_html(self, project, level, message, ts=None):
        from gui.log_formatter import format_log_html

        project_color = self._project_color(project)
        level_colors = _theme_level_colors()
        ts_str = ts if isinstance(ts, str) and ts else self._format_ts(ts)
        return format_log_html(project, level, message, project_color, level_colors, ts_str)

    def _event_to_html(self, event):
        return self._log_html(
            event.get("project", "core"),
            event.get("level", "info"),
            event.get("message", ""),
            ts=event.get("ts"),
        )

    def _append_log(self, project, level, message, autoscroll=True, emit_event=True):
        html = self._log_html(project, level, message)
        if getattr(self, "log_board", None) is not None:
            self.log_board.route_event_html(project, html)
        if emit_event:
            try:
                self.bus.emit(
                    {
                        "project": str(project),
                        "kind": "gui",
                        "level": str(level),
                        "message": str(message),
                        "origin": "gui",
                    }
                )
            except Exception as exc:
                logging.getLogger("afk.gui").warning("emit gui log event failed: %s", exc)

    def _rerender_log(self):
        if getattr(self, "log_board", None) is not None:
            self.log_board.rerender_all(
                self.event_buffer,
                self._event_to_html,
                limit=LOG_RERENDER_LIMIT,
            )

    def _subtitle_text(self, registry=None):
        if registry is None:
            registry = getattr(self, "_registry_cache", None) or config.registry()
        names = []
        for key, spec in (registry.get("projects", {}) or {}).items():
            names.append(project_ops.project_nav_name(key, spec))
        if not names:
            return "一键挂机 · 统一编排"
        return "一键挂机 · {0} 统一编排".format(" + ".join(names))

    def _is_ui_visible(self):
        """主窗口可见（未最小化/未隐藏到托盘）或桌面小组件可见时返回 True。"""
        main_visible = bool(self.isVisible() and not self.isMinimized())
        widget_visible = bool(self.widget is not None and self.widget.isVisible())
        return main_visible or widget_visible

    def _sync_poll_interval(self, trigger_now=False):
        """窗口最小化/隐藏至托盘且无桌面小组件时降频轮询，恢复可见时切回 300ms。"""
        visible = self._is_ui_visible()
        target = POLL_INTERVAL_ACTIVE_MS if visible else POLL_INTERVAL_BACKGROUND_MS
        timer = getattr(self, "timer", None)
        if timer is not None and timer.interval() != target:
            timer.setInterval(target)
        if visible and trigger_now and (self._pending_bg_ui_sync or self._bg_dropped_render_events):
            self._poll()

    def _poll(self):
        self._sync_poll_interval()
        ui_visible = self._is_ui_visible()
        board = getattr(self, "log_board", None)
        drained = 0
        skipped = 0
        rendered_count = 0
        by_project = {}
        deadline = time.monotonic() + LOG_DRAIN_BUDGET_MS / 1000.0
        while drained < LOG_DRAIN_LIMIT:
            try:
                event = self.queue.get_nowait()
            except Exception:
                break
            drained += 1
            self.event_buffer.append(event)
            if event.get("kind") == "post_action" and (event.get("data") or {}).get("action") == "exit":
                if ui_visible:
                    by_project.setdefault(CORE_KEY, []).append(
                        self._log_html("core", "info", "结束后操作：关闭 Game-AFK-OneDragon")
                    )
                QTimer.singleShot(800, self, self._quit)
                continue
            if not ui_visible:
                if event.get("origin") != "gui":
                    self._bg_dropped_render_events = True
                if drained % 128 == 0 and time.monotonic() > deadline:
                    break
                continue
            if event.get("origin") == "gui":
                continue
            if board is not None and not board.accepts(event):
                continue
            if rendered_count >= LOG_RENDER_BATCH_LIMIT:
                skipped += 1
                continue
            proj = str(event.get("project") or CORE_KEY)
            by_project.setdefault(proj, []).append(self._event_to_html(event))
            rendered_count += 1
            if drained % 128 == 0 and time.monotonic() > deadline:
                break
        if not ui_visible:
            self._pending_bg_ui_sync = True
            return
        need_log_catchup = self._bg_dropped_render_events
        self._pending_bg_ui_sync = False
        self._bg_dropped_render_events = False
        if skipped:
            self._skipped_since_notice += skipped
            now = time.monotonic()
            if now - self._skip_notice_at >= 2.0:
                by_project.setdefault(CORE_KEY, []).append(
                    self._log_html(
                        "core",
                        "warn",
                        "日志刷得太快，最近 {0} 行没有画到界面上"
                        "（完整记录见 logs/events.jsonl）".format(self._skipped_since_notice),
                    )
                )
                self._skipped_since_notice = 0
                self._skip_notice_at = now
        snapshot = self.supervisor.status_snapshot()
        runs = snapshot.get("runs") or {}
        if board is not None:
            board.sync_running_projects(
                runs,
                self._log_col_info,
                self._status_pair,
                backfill_fn=self._backfill_lines_for,
                chain_running=(snapshot.get("chain_status") == "running"),
            )
            if need_log_catchup:
                board.rerender_all(
                    self.event_buffer,
                    self._event_to_html,
                    limit=LOG_RERENDER_LIMIT,
                )
            elif by_project:
                board.append_batch(by_project)
        self._update_run_stage(snapshot)
        if self._order_page_inst is not None:
            self._order_page_inst.update_runs(runs)
        chain = snapshot["chain_status"]
        projects = self._registry_projects()
        stage_pid = self._stage_profile_id(snapshot)
        enabled_tasks = [
            t["id"]
            for t in project_ops.load_tasks(self.settings, {"projects": projects}, profile_id=stage_pid)
            if t.get("enabled", True)
        ]
        total_cnt = len(enabled_tasks)
        done_cnt = sum(
            1 for k in enabled_tasks
            if isinstance(runs.get(k), dict) and runs[k].get("status") in ("success", "success_unverified")
        )
        if chain == "running":
            pill_text = "运行中 · {0}/{1}".format(done_cnt, total_cnt) if total_cnt else "运行中"
        elif chain == "paused":
            pill_text = "已暂停 · {0}/{1}".format(done_cnt, total_cnt) if total_cnt else "已暂停"
        elif chain == "success":
            pill_text = "今日 {0}/{1}".format(done_cnt, total_cnt) if (done_cnt > 0 and total_cnt > 0) else "今日已完成"
        elif chain == "failed":
            pill_text = "今日 {0}/{1} · 有失败".format(done_cnt, total_cnt) if total_cnt else "本轮有失败"
        elif chain == "stopped":
            pill_text = "已停止 · {0}/{1}".format(done_cnt, total_cnt) if total_cnt else "已停止"
        else:
            pill_text = "队列 {0} 项".format(total_cnt) if total_cnt else CHAIN_TEXT.get(chain, chain)
        chain_colors = _theme_chain_colors()
        color = chain_colors.get(chain, chain_colors["idle"])
        self.chain_pill.set_state(pill_text, color)
        self._sync_chain_controls(snapshot)
        done_today = self._is_done_today()
        if self.widget is not None and self.widget.isVisible():
            idle_status = self._idle_status_cached()
            self.widget.tick(
                snapshot,
                idle_status,
                idle_status.get("threshold_sec") or 0,
                completed_today=done_today,
            )
        if chain != self._last_chain_for_completion or done_today != self._last_done_today:
            self._last_chain_for_completion = chain
            self._last_done_today = done_today
            if self._settings_page_inst is not None:
                try:
                    self._settings_page_inst._refresh_completion_label()
                except Exception as exc:
                    logging.getLogger("afk.gui").warning(
                        "refresh completion label failed: %s", exc
                    )

    def _toggle_pause_chain(self):
        chain = str(getattr(self.supervisor, "chain_status", "idle") or "idle")
        if chain == "paused":
            self.supervisor.resume_chain()
            self._sync_chain_controls()
            return
        if getattr(self, "_pausing_chain", False):
            return
        self._pausing_chain = True
        self.pause_btn.setEnabled(False)

        def _worker():
            try:
                self.supervisor.pause_chain()
            finally:
                self._pausing_chain = False
                QTimer.singleShot(0, self, self._on_pause_chain_done)

        threading.Thread(target=_worker, daemon=True, name="afk-pause-chain").start()

    def _on_pause_chain_done(self):
        self.pause_btn.setEnabled(True)
        self._sync_chain_controls()

    def _sync_order_page_chain_state(self, snapshot=None):
        """把当前任务链 / 单项目运行态同步到「运行」页的开始/停止按钮。"""
        page = getattr(self, "_order_page_inst", None)
        if page is None or not hasattr(page, "set_chain_state"):
            return
        if snapshot is None:
            try:
                snapshot = self.supervisor.status_snapshot()
            except Exception:
                snapshot = {}
        chain = str((snapshot or {}).get("chain_status") or "idle")
        runs = (snapshot or {}).get("runs") or {}
        has_running = any(
            isinstance(r, dict) and is_run_live(r)
            for r in runs.values()
        )
        page.set_chain_state(
            chain_status=chain,
            has_running=has_running,
            stopping=bool(getattr(self, "_stopping_all", False)),
        )

    def _sync_chain_controls(self, snapshot=None):
        """按链状态同步「开始 / 暂停·继续」按钮；状态未变时直接短路跳过属性写入。"""
        if snapshot is None:
            try:
                snapshot = self.supervisor.status_snapshot()
            except Exception as exc:
                logging.getLogger("afk.gui").debug("status snapshot failed: %s", exc)
                snapshot = {}
        self._sync_order_page_chain_state(snapshot)
        chain = str((snapshot or {}).get("chain_status") or "idle")
        state = chain if chain in ("running", "paused") else "idle"
        combo = getattr(self, "overview_profile_combo", None)
        if combo is not None:
            combo.setEnabled(state == "idle")
            if state in ("running", "paused") and snapshot.get("chain_profile"):
                idx = combo.findData(str(snapshot.get("chain_profile")))
                if idx >= 0 and combo.currentIndex() != idx:
                    combo.blockSignals(True)
                    combo.setCurrentIndex(idx)
                    combo.blockSignals(False)
            elif state == "idle" and self._last_chain_busy in ("running", "paused"):
                self._refresh_overview_profiles()
        if state == self._last_chain_busy:
            return
        self._last_chain_busy = state
        if state == "running":
            if self.chain_btn.isEnabled():
                self.chain_btn.setEnabled(False)
            if self.chain_btn.text() != "运行中…":
                self.chain_btn.setText("运行中…")
            self.chain_btn.setToolTip("任务链正在运行；可点「暂停」停止当前任务或「全部停止」结束")
            self.pause_btn.setText("暂停")
            self.pause_btn.set_variant("default")
            self.pause_btn.setToolTip("暂停任务链：停止当前任务，但不退出")
            self.pause_btn.show()
        elif state == "paused":
            if self.chain_btn.isEnabled():
                self.chain_btn.setEnabled(False)
            if self.chain_btn.text() != "已暂停":
                self.chain_btn.setText("已暂停")
            self.chain_btn.setToolTip("任务链已暂停；点「继续」恢复运行，或点「全部停止」结束")
            self.pause_btn.setText("继续")
            self.pause_btn.set_variant("primary")
            self.pause_btn.setToolTip("从暂停处继续运行任务链")
            self.pause_btn.show()
        else:
            if not self.chain_btn.isEnabled():
                self.chain_btn.setEnabled(True)
            if self.chain_btn.text() != "开始":
                self.chain_btn.setText("开始")
            self.chain_btn.setToolTip("按当前运行顺序把所有项目跑一遍")
            self.pause_btn.hide()

    def _on_change(self):
        pass

    # -- 错误报告（已移至设置 → 日志页签，按需转发） -----------------------------
    def refresh_reports(self):
        if self._settings_page_inst is not None:
            self._settings_page_inst.refresh_reports()

    def open_selected_report(self):
        if self._settings_page_inst is not None:
            self._settings_page_inst.open_selected_report()

    def run_doctor(self):
        """总览页头部「环境自检」按钮：切到设置 → 高级设置并展开「环境自检」区块。"""
        self._navigate("settings")
        self.settings_page.select_section("advanced")
        self.advanced.expand("doctor")
        self._run_doctor_task()

    def _run_doctor_task(self):
        """真正的自检任务（头部按钮与高级设置区块里的按钮共用）。"""
        if not self._begin_task("doctor"):
            return
        advanced = self.advanced
        if advanced is not None:
            advanced.expand("doctor")
            advanced.doctor_view.setPlainText("环境自检运行中...")

        def worker():
            try:
                results = doctor.run_checks()
            except Exception as exc:
                results = [{"status": "fail", "name": "doctor", "detail": str(exc)}]
            self.doctor_result.emit(results)
            self.task_finished.emit("doctor")

        threading.Thread(target=worker, daemon=True, name="afk-doctor").start()

    def _begin_task(self, kind):
        """标记一个长任务开始，期间防止重复并发触发并同步禁用对应设置页按钮。"""
        running = getattr(self, "_running_tasks", None)
        if running is None:
            running = self._running_tasks = set()
        if kind in running:
            self._append_log("core", "info", "已有同类任务在运行，忽略这次点击")
            return False
        running.add(kind)
        if self._settings_page_inst is not None:
            self._settings_page_inst.set_action_busy(kind, True)
        return True

    def _end_task(self, kind):
        running = getattr(self, "_running_tasks", None)
        if running is not None:
            running.discard(kind)
        if self._settings_page_inst is not None:
            self._settings_page_inst.set_action_busy(kind, False)

    def _chain_is_busy(self):
        """链或任一项目正在跑时，空闲检测不弹提示框。

        失败时按「不忙」放行是有意的：宁可多弹一次提示，也不能因为一次异常
        就永远不提醒。但必须留痕——否则「挂机跑着突然弹出空闲提示」这种最
        让人费解的现象，日志里一个字都没有。
        """
        try:
            return bool(self.supervisor.chain_running())
        except Exception as exc:
            logging.getLogger("afk.gui").warning("check chain busy failed: %s", exc)
            return False

    def _idle_status_cached(self):
        """空闲状态快照（限速重算）。

        `idle_watcher.status()` 每次都要读一遍 settings.yaml（get_settings 就是
        config.settings()，实测 4.3ms）。桌面小组件开着时 _poll 每 300ms 拿一次，
        光这一项就吃掉 1.4% 的主线程。

        这些字段的变化速度完全不同：空闲秒数按秒变，阈值/开关要用户去设置页改。
        所以空闲秒数每轮刷新，配置相关字段按 2 秒重算一次——用户在设置页改完
        最多两秒就能看到，而读盘次数降到原来的 1/6。
        """
        now = time.monotonic()
        snapshot = self._idle_status_cache
        if snapshot and now - self._idle_status_at < 2.0:
            try:
                idle_now = idle.idle_seconds()
            except Exception:
                idle_now = float(snapshot.get("idle_sec") or 0)
            fresh = dict(snapshot)
            fresh["idle_sec"] = round(idle_now, 1)
            fresh["idle_text"] = idle.format_idle(idle_now)
            fresh["cooldown_left_sec"] = max(0, int(self._idle_cooldown_deadline - time.time()))
            fresh["watching"] = self.idle_watcher.running()
            return fresh
        try:
            snapshot = self.idle_watcher.status()
        except Exception as exc:
            logging.getLogger("afk.gui").debug("idle status failed: %s", exc)
            snapshot = {}
        self._idle_status_cache = dict(snapshot)
        self._idle_status_at = now
        self._idle_cooldown_deadline = time.time() + float(snapshot.get("cooldown_left_sec") or 0)
        return snapshot

    def _is_done_today(self):
        """今天已成功完成过一轮链 -> 空闲时不再自动执行（可在设置里关掉此行为）。

        这个方法被 _poll（每 ~300ms）调用，因此刻意做两件事避免无谓开销：
          1. 用内存里的 self.settings，而不是 config.settings()（后者每次读 YAML 磁盘）；
          2. 完成标记按 mtime 缓存（见 completion.completed_today_cached），
             标记只在链成功时写一次，没必要每 300ms 重新解析 JSON。
        实测这样把每次调用从 ~3.6ms 降到纳秒级。
        """
        try:
            if not bool((self.settings.get("idle") or {}).get("skip_if_completed_today", True)):
                return False
            from afk_core import completion

            return bool(completion.completed_today_cached())
        except Exception as exc:
            # 判不出来时按「今天还没完成」放行（宁可多跑一轮，也不要让用户以为
            # 自动挂机坏了），但要留痕：这条静默的话，现象是「开关明明开着，
            # 却还是重复挂了一遍」，没有任何线索可查。
            logging.getLogger("afk.gui").warning("check done today failed: %s", exc)
            return False

    def _build_widget(self):
        self.widget = DesktopWidget(
            on_chain=self.start_chain,
            on_stop=self.stop_all,
            on_show=self._show_main_window,
        )
        self.widget.set_move_handler(self._on_widget_moved)
        gui_cfg = self.settings.get("gui") or {}
        saved_pos = gui_cfg.get("widget_pos")
        # 恢复位置本身也会触发 moveEvent；用标志位避免把「回填初始位置」
        # 当成用户拖动去落盘。
        self._widget_restoring = True
        try:
            self.widget.restore_position(saved_pos)
        finally:
            self._widget_restoring = False
        # 存的坐标可能已经不在任何屏上（拔掉副屏 / 改分辨率 / 改缩放比例），
        # restore_position 会回落到右上角。此时把纠正后的位置写回去，让配置
        # 自愈——否则每次启动都要重新判一次，用户也看不出为什么位置"不记住"。
        try:
            actual = self.widget.current_position()
            stored = []
            if isinstance(saved_pos, (list, tuple)) and len(saved_pos) == 2:
                try:
                    stored = [int(saved_pos[0]), int(saved_pos[1])]
                except (TypeError, ValueError):
                    stored = []
            if stored != actual:
                # 先重读磁盘再改：这份 settings 是开窗时读进内存的，整份写回会
                # 抹掉期间由 CLI / 另一进程 / 手改文件写入的内容。
                def mutate(settings, _actual=actual):
                    settings.setdefault("gui", {})["widget_pos"] = list(_actual)

                updated = self._mutate_settings(mutate)
                if updated is not None:
                    self.settings = updated
        except Exception as exc:
            logging.getLogger("afk.gui").warning("failed to heal widget position: %s", exc)
        if bool(gui_cfg.get("widget_enabled", False)):
            self.widget.show()
        self.widget.tick(self.supervisor.status_snapshot(), self.idle_watcher.status(),
                         self.idle_watcher.threshold_seconds())

    def _on_widget_moved(self, pos):
        """记录小组件位置。

        拖动过程中 moveEvent 会按鼠标采样率触发（实测一次拖动 60 帧 → 60 次回调），
        每次都整体重写 settings.yaml 会造成高频磁盘写入。这里只更新内存值，
        再用单次定时器把落盘合并到「松手后 400ms」一次。
        """
        gui_cfg = self.settings.setdefault("gui", {})
        target = [int(pos[0]), int(pos[1])]
        if list(gui_cfg.get("widget_pos") or []) == target:
            return
        gui_cfg["widget_pos"] = target
        if getattr(self, "_widget_restoring", False):
            return
        self._widget_pos_timer.start()

    def _flush_widget_pos(self):
        """把小组件位置落盘。

        同样先重读磁盘：这份 settings 是开窗时读进内存的，期间 CLI / 另一进程 /
        用户手改文件写过的内容会在这行整份写回时被抹掉（实测把 idle.minutes
        改成 77 之后拖一下小组件，文件又变回 30）。
        """
        self._widget_pos_timer.stop()
        if config.yaml_has_parse_error(config.SETTINGS_YAML):
            return
        target = list((self.settings.get("gui") or {}).get("widget_pos") or [])
        if len(target) != 2:
            return

        def mutate(settings):
            settings.setdefault("gui", {})["widget_pos"] = [int(target[0]), int(target[1])]

        try:
            self._mutate_settings(mutate)
        except Exception as exc:
            logging.getLogger("afk.gui").warning("failed to persist widget position: %s", exc)

    def toggle_widget(self, checked=None):
        if self.widget is None:
            return
        prev_visible = self.widget.isVisible()
        show = (not prev_visible) if checked is None else bool(checked)

        def mutate(settings):
            settings.setdefault("gui", {})["widget_enabled"] = show

        if self._mutate_settings(mutate) is None:
            action = getattr(self, "widget_action", None)
            if action is not None and action.isChecked() != prev_visible:
                action.blockSignals(True)
                action.setChecked(prev_visible)
                action.blockSignals(False)
            return
        self.widget.setVisible(show)
        if self._settings_page_inst is not None:
            self._settings_page_inst.reload_from_disk()
        self._append_log("core", "info", "桌面小组件: {0}".format("显示" if show else "隐藏"))

    def _show_main_window(self):
        """把主窗口调回前台（托盘恢复、空闲提示、卡片「界面」按钮都会走这里）。

        历史缺陷：无条件 showNormal()。用户把窗口最大化后最小化到托盘，再点托盘
        恢复，窗口会退回到「最大化之前的小尺寸」，看起来像被缩小了、还要重新
        最大化一次（空闲提示弹出时同样会把最大化窗口打回小窗）。这里只解除
        「最小化」这一位，最大化/全屏原样保留。
        """
        state = self.windowState()
        if state & Qt.WindowMinimized:
            self.setWindowState(state & ~Qt.WindowMinimized)
        self.show()
        self.raise_()
        self.activateWindow()

    # -- 空闲自动挂机 ----------------------------------------------------------
    def _on_idle_trigger(self, idle_sec):
        """IdleWatcher 从后台线程回调。

        这里只做「把请求投递给 GUI 线程」这一件事：不再直接碰 log_view（跨线程
        操作 Qt 控件），也不再用该线程的 QTimer（无事件循环，回调不会触发）。
        """
        try:
            self.idle_triggered.emit(float(idle_sec))
        except Exception as exc:
            # 后台线程里的信号投递失败（窗口正在析构等）不该把线程打挂，
            # 但要留痕：否则「空闲到点没弹提示」永远查不出原因。
            logging.getLogger("afk.gui").warning("idle trigger dispatch failed: %s", exc)

    def _prompt_idle(self, idle_sec):
        """在 GUI 线程真正弹提示框（由 idle_triggered 信号投递进来）。"""
        if getattr(self, "_quitting", False):
            return
        self._append_log(
            "core", "info", "空闲 {0}，弹出自动挂机提示框".format(idle.format_idle(idle_sec))
        )
        if self._chain_is_busy():
            self.idle_watcher.rearm()
            return
        if self._idle_dialog is not None and self._idle_dialog.isVisible():
            return
        dialog = IdlePromptDialog(
            idle_text=idle.format_idle(idle_sec),
            prompt_sec=self.idle_watcher.prompt_seconds(),
            parent=self,
        )
        self._idle_dialog = dialog
        self._show_main_window()
        # 必须启动倒计时：历史缺陷是这里只 exec() 不 start_countdown()，
        # 定时器从未跑起来，提示框界面上写着「30 秒后未选择将自动运行」，
        # 实际会一直卡在那里等人点按钮（用户离开电脑就永远挂不上机）。
        dialog.start_countdown()
        dialog.exec()
        self._idle_dialog = None
        if getattr(self, "_quitting", False):
            return
        decision = dialog.decision
        if decision == DECISION_NONE:
            # 兜底：exec() 若异常返回（窗口被系统强制关闭、Qt 异常等），
            # decision 会停在 NONE。这里明确按「倒计时结束」的语义处理，
            # 而不是让 NONE 隐式落进「全部任务」分支——行为一致但意图清晰。
            decision = decide_on_timeout()
        self._handle_idle_decision(decision)

    def _handle_idle_decision(self, decision):
        if decision == DECISION_STOP:
            # 用户明确拒绝：重新武装，下次离开后仍会提醒
            self.idle_watcher.rearm()
            self._append_log("core", "info", "空闲提示：用户选择停止，本次不挂机")
            return
        idle_pid = str((config.settings().get("idle") or {}).get("profile") or "").strip() or None
        if decision == DECISION_BACKGROUND:
            self._append_log("core", "info", "空闲提示：仅运行不占用鼠标任务")
            self.start_chain_background(profile_id=idle_pid)
            return
        self._append_log("core", "info", "空闲提示：开始运行全部任务")
        self.start_chain(profile_id=idle_pid)

    def _toggle_idle_enabled(self, checked):
        def mutate(settings):
            settings.setdefault("idle", {})["enabled"] = bool(checked)

        if self._mutate_settings(mutate) is None:
            action = getattr(self, "idle_action", None)
            if action is not None:
                prev = bool((self.settings.get("idle") or {}).get("enabled", False))
                action.blockSignals(True)
                action.setChecked(prev)
                action.blockSignals(False)
            return
        if checked:
            self.idle_watcher.rearm()
        if self._settings_page_inst is not None:
            self._settings_page_inst.reload_from_disk()
        self._append_log(
            "core", "info", "空闲自动挂机: {0}".format("开" if checked else "关")
        )

    def _mutate_settings(self, mutate):
        try:
            settings = config.settings()
            mutate(settings)
            config.save_yaml(config.SETTINGS_YAML, settings)
        except (ValueError, OSError) as exc:
            logging.getLogger("afk.gui").warning("save settings failed: %s", exc)
            self._append_log("core", "error", "保存设置失败: {0}".format(exc))
            return None
        self.settings = config.settings()
        self.supervisor.settings = self.settings
        self._sync_settings_editor()
        return self.settings

    def _render_doctor(self, results):
        lines = []
        summary = doctor.summary(results)
        for item in results:
            lines.append("[{0:<4}] {1:<30} {2}".format(item["status"], item["name"], item.get("detail", "")))
        lines.append("")
        lines.append("ok={ok} warn={warn} fail={fail} total={total}".format(**summary))
        advanced = self._advanced_inst
        view = advanced.doctor_view if advanced is not None else getattr(self, "doctor_view", None)
        if view is not None:
            view.setPlainText("\n".join(lines))

    def verify_patches(self):
        module = config.load_patcher()
        report_data = module.cmd_verify(config.ROOT)
        lines = []
        for project, results in report_data.items():
            lines.append("[{0}]".format(project))
            for item, state in results:
                lines.append("  {0:<55} {1}".format(item, state))
        QMessageBox.information(self, "补丁状态", "\n".join(lines) or "无补丁定义")

    def _quit(self):
        if getattr(self, "_quitting", False):
            return
        self._quitting = True
        self.timer.stop()
        # 退出时若空闲提示框正处于模态 exec()，必须先以 DECISION_STOP 关闭它，
        # 否则 QApplication.quit() 解除 exec() 后 decision==DECISION_NONE 会触发
        # decide_on_timeout() -> start_chain()，在 stop_all() 之后反而拉起新一轮挂机。
        idle_dialog = getattr(self, "_idle_dialog", None)
        if idle_dialog is not None:
            try:
                if hasattr(idle_dialog, "_choose"):
                    idle_dialog._choose(DECISION_STOP)
                else:
                    idle_dialog.reject()
            except Exception as exc:
                logging.getLogger("afk.gui").debug("close idle dialog on quit failed: %s", exc)
            self._idle_dialog = None
        # 退出前把还没落盘的小组件位置写掉（拖动后立刻关程序否则会丢）
        timer = getattr(self, "_widget_pos_timer", None)
        if timer is not None and timer.isActive():
            self._flush_widget_pos()
        # 设置页的数值框走 400ms 防抖，关窗口时同样要补一次落盘（仅已加载时处理）
        settings_page = self._settings_page_inst
        if settings_page is not None:
            try:
                settings_page.flush_pending()
            except Exception as exc:
                logging.getLogger("afk.gui").warning("flush settings on quit failed: %s", exc)
        # 窗口尺寸同理：拖完边框立刻关窗口，防抖里的那次写盘就丢了
        geo_timer = getattr(self, "_geometry_timer", None)
        if geo_timer is not None and geo_timer.isActive():
            try:
                self._flush_window_geometry()
            except Exception as exc:
                logging.getLogger("afk.gui").warning("flush window size on quit failed: %s", exc)
        if getattr(self, "scheduler", None) is not None:
            self.scheduler.stop()
        if getattr(self, "idle_watcher", None) is not None:
            self.idle_watcher.stop()
        if getattr(self, "widget", None) is not None:
            self.widget.hide()
        self.bus.unsubscribe(self.queue)
        self.supervisor.stop_all()
        self.bus.stop_server()
        self.tray.hide()
        QApplication.quit()

    def showEvent(self, ev):
        super().showEvent(ev)
        self._sync_poll_interval(trigger_now=True)
        if not self._initial_geometry_applied:
            self._initial_geometry_applied = True
            self._fit_to_screen()
        if self._did_intro:
            return
        self._did_intro = True
        fade_in_window(self, duration=280)
        if getattr(self, "run_stage", None) is not None:
            fade_in_widget(self.run_stage, duration=260, delay=100)

    def hideEvent(self, ev):
        super().hideEvent(ev)
        self._sync_poll_interval()

    def changeEvent(self, ev):
        super().changeEvent(ev)
        if ev.type() == QEvent.WindowStateChange:
            self._sync_poll_interval(trigger_now=not self.isMinimized())

    def _fit_to_screen(self):
        """首次显示时保证窗口完整落在屏幕可用区域内。

        历史缺陷：窗口尺寸写死 1360x900 且从不校正位置。在 1366x768 的笔记本上
        底边会掉出屏幕 132px（底部按钮点不到），1920x1080 + 125% 缩放的机器上
        同样越界；而小屏上窗口还会被系统贴在左上角之外。
        """
        try:
            screen = self.screen()
        except Exception:
            screen = None
        if screen is None:
            return
        try:
            avail = screen.availableGeometry()
        except Exception:
            return
        if avail.width() <= 0 or avail.height() <= 0:
            return
        # 首选尺寸要按「窗口实际所在的那块屏」重算：多显示器上主屏和当前屏
        # 可用区域可能差很多，只在 __init__ 用 primaryScreen 算一次会算错。
        # 还要扣掉标题栏/边框：resize() 设的是客户区，frameGeometry() 才是用户在
        # 屏幕上看到的那个矩形。1366x768 上边框约 30px，不扣就会「客户区刚好放得下、
        # 窗口底边还是掉出屏幕」——历史缺陷正是这么漏掉的。
        frame = self.frameGeometry()
        extra_w = max(0, frame.width() - self.width())
        extra_h = max(0, frame.height() - self.height())
        avail_w = max(0, avail.width() - extra_w)
        avail_h = max(0, avail.height() - extra_h)
        limit_w = max(640, int(avail_w * 0.98))
        limit_h = max(480, int(avail_h * 0.98))
        saved = self._saved_window_size()
        if saved is not None:
            # 用户上次调过的尺寸优先，只做「不能超出屏幕」的夹紧。
            width = min(saved[0], limit_w)
            height = min(saved[1], limit_h)
        else:
            want_w, want_h = _preferred_window_size(screen)
            width = min(max(want_w, self.width()), limit_w)
            height = min(max(want_h, self.height()), limit_h)
        if (width, height) != (self.width(), self.height()):
            # 这次 resize 是程序自己做的（夹到屏幕内），不该被当成用户调尺寸
            # 记进 settings.yaml，否则屏幕切换一次就把用户原来的偏好覆盖掉了。
            self._geometry_restoring = True
            try:
                self.resize(width, height)
            finally:
                self._geometry_restoring = False
        # resize 之后重新取一次 frameGeometry：尺寸变了，边框后的实际矩形也变了，
        # 用旧的算居中会偏出屏幕。
        frame = self.frameGeometry()
        x = avail.left() + max(0, (avail.width() - frame.width()) // 2)
        y = avail.top() + max(0, (avail.height() - frame.height()) // 2)
        # 居中之后仍要夹一次：窗口比可用区域还大时 max(0, …) 会把窗口贴到左上角，
        # 但底边照样越界，只能靠位置往上顶到可见范围内。
        x = min(x, avail.left() + max(0, avail.width() - frame.width()))
        y = min(y, avail.top() + max(0, avail.height() - frame.height()))
        self.move(x, y)

    def _saved_window_size(self):
        """上次退出时的窗口尺寸（settings.yaml 的 gui.window_size）。

        历史缺陷：窗口尺寸从不落盘，每次启动都回到首选值。用户把窗口拖成自己
        习惯的大小（比如旁边开着模拟器，只占左半屏），关掉再开又变回 1360x900，
        得重新调一遍。
        """
        gui_cfg = self.settings.get("gui") or {}
        raw = gui_cfg.get("window_size")
        if not isinstance(raw, (list, tuple)) or len(raw) != 2:
            return None
        try:
            width, height = int(raw[0]), int(raw[1])
        except (TypeError, ValueError):
            return None
        # 太小说明是坏数据/被别的程序写坏，按默认尺寸处理，别把窗口开成一个洞。
        if width < 640 or height < 480:
            return None
        return width, height

    def _on_window_resized(self):
        """尺寸变化后合并落盘（拖动边框时 resizeEvent 会连续触发）。"""
        if not self._initial_geometry_applied or self._geometry_restoring:
            return
        self._geometry_timer.start()

    def _flush_window_geometry(self):
        """把当前窗口尺寸写进 settings.yaml。

        只记客户区尺寸（self.width()/height()），不记位置：多显示器/改分辨率后
        记住的坐标很容易落到屏幕外，位置每次按当前屏幕居中更稳（桌面小组件
        的坐标有 _is_on_some_screen 校验，窗口不必再走一遍那套）。
        最大化/全屏时不记，否则下次启动会先闪一下最大化尺寸再回到普通尺寸。
        """
        self._geometry_timer.stop()
        if self.isMaximized() or self.isFullScreen() or self.isMinimized():
            return
        width, height = self.width(), self.height()
        if width < 640 or height < 480:
            return
        # 先重读磁盘再改：这份 settings 是开窗时读进内存的，期间 CLI / 另一进程 /
        # 用户手改文件都会写 settings.yaml，整份写回内存那份等于把它们一起抹掉。
        settings = config.settings()
        if config.yaml_has_parse_error(config.SETTINGS_YAML):
            return
        gui_cfg = settings.setdefault("gui", {})
        current = gui_cfg.get("window_size")
        if list(current or []) == [width, height]:
            self.settings = settings
            return
        gui_cfg["window_size"] = [width, height]
        try:
            config.save_yaml(config.SETTINGS_YAML, settings)
            self.settings = settings
        except Exception as exc:
            logging.getLogger("afk.gui").warning("failed to persist window size: %s", exc)

    def _sync_responsive_layout(self):
        """按窗口当前宽度切换桌面端 / 紧凑平板端 / 极窄移动端布局。

        1. < 820px 时左侧导航自动收缩为 56px 纯图标栏，释放 140px 横向空间；
        2. < 640px 时顶栏主操作区与工具栏改为纵向堆叠，收紧内容边距并隐藏竖向分隔线，
           保证在窄屏/分屏/移动端尺寸下所有按钮与开关完整可见、不横向溢出。
        """
        width = self.width()
        if width <= 0:
            return
        nav = getattr(self, "nav", None)
        want_auto_compact = width < self.COMPACT_NAV_WIDTH
        if want_auto_compact != getattr(self, "_last_auto_compact", None):
            initial = self._last_auto_compact is None
            self._last_auto_compact = want_auto_compact
            if nav is not None and hasattr(nav, "set_compact"):
                nav.set_compact(want_auto_compact, animate=not initial)

        narrow = width < self.MOBILE_BREAKPOINT
        if narrow != self._narrow_mode:
            self._narrow_mode = narrow
            overview_layout = getattr(self, "_overview_layout", None)
            if overview_layout is not None:
                if narrow:
                    overview_layout.setContentsMargins(10, 8, 10, 8)
                    overview_layout.setSpacing(8)
                else:
                    overview_layout.setContentsMargins(16, 12, 16, 10)
                    overview_layout.setSpacing(12)
            direction = QBoxLayout.TopToBottom if narrow else QBoxLayout.LeftToRight
            box = getattr(self, "_header_top_layout", None)
            if box is not None:
                box.setDirection(direction)

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        central = self.centralWidget()
        background = getattr(self, "background", None)
        if central is not None and background is not None:
            background.setGeometry(central.rect())
        self._sync_responsive_layout()
        self._on_window_resized()

    def _busy_project_keys(self):
        """还没跑到终态的项目键，按名字排序返回。

        关窗口会走 `_quit()` → `supervisor.stop_all()`，正在挂的项目会被直接
        杀掉（实测：伪造一个 running 的 run，`window.close()` 之后
        `run.alive` 从 True 变 False）。点右上角 × 时用户往往只是想把界面收起来，
        所以要先把这份清单拿出来问一句。
        """
        runs = getattr(getattr(self, "supervisor", None), "runs", None) or {}
        busy = []
        for key, run in runs.items():
            if run is None or getattr(run, "terminal", False):
                continue
            if is_run_busy(run):
                busy.append(str(key))
        return sorted(busy)

    def _busy_project_label(self, key):
        return self._task_display_info(key)[0]

    def _confirm_quit_with_busy(self, keys):
        """有项目在跑时问一句；纯逻辑抽出来，冒烟可以直接替换掉这个函数。"""
        chain_busy = False
        if not keys:
            # 点了「一键挂机」但项目还没真正起来（正在更新/起模拟器阶段），
            # runs 里是空的，关窗口会把整条链静默中止，同样要问一句。
            try:
                chain_busy = bool(self.supervisor.chain_running())
            except Exception as exc:
                logging.getLogger("afk.gui").debug("chain_running probe failed: %s", exc)
            if not chain_busy:
                return True
        if keys:
            names = "、".join(self._busy_project_label(k) for k in keys)
            detail = "还有 {0} 个项目在运行：\n\n{1}".format(len(keys), names)
        else:
            detail = "挂机链正在运行（项目还没有真正启动）"
        choice = QMessageBox.question(
            self,
            "退出 Game-AFK-OneDragon",
            "{0}\n\n退出会把它们一起停掉，确定退出吗？".format(detail),
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        return choice == QMessageBox.Yes

    def closeEvent(self, event):
        if (self.settings.get("gui", {}) or {}).get("minimize_to_tray", False):
            event.ignore()
            self.hide()
            self.tray.showMessage("Game-AFK-OneDragon", "已最小化到托盘", QSystemTrayIcon.Information, 2000)
            return
        # 历史缺陷：关窗口无条件 _quit()，正在挂的项目被一声不响地杀掉，
        # 尤其是 minimize_to_tray 关掉之后，用户以为只是关个界面。
        busy = self._busy_project_keys()
        if not self._confirm_quit_with_busy(busy):
            event.ignore()
            if busy:
                self._append_log(
                    "core", "info",
                    "退出已取消：{0} 个项目仍在运行".format(len(busy)),
                )
            else:
                self._append_log("core", "info", "退出已取消：挂机链仍在运行")
            return
        self._quit()


def _escape_html(text):
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _force_show(window):
    """wscript / uv venv 启动器会把 nCmdShow=SW_HIDE 沿进程链传下来，导致
    Qt 主窗口被创建成隐藏状态（"界面不出现"）；显式 ShowWindow 强制显示。
    按启动链的显示状态覆盖时机带几次重试；只看 Win32 可见性，不触碰已销毁窗口。"""
    if os.name != "nt":
        return
    try:
        import ctypes

        hwnd = int(window.winId())
        user32 = ctypes.windll.user32
    except Exception:
        return

    def _attempt():
        try:
            if not user32.IsWindowVisible(hwnd):
                user32.ShowWindow(hwnd, 1)  # SW_SHOWNORMAL
        except OSError as exc:
            logging.getLogger("afk.gui").debug("ShowWindow fallback failed: %s", exc)

    for delay in (0, 300, 1000, 3000):
        QTimer.singleShot(delay, window, _attempt)


def _relaunch_as_admin(extra_args=None):
    """通过 Windows ShellExecuteW('runas') 以管理员权限重新拉起自身。"""
    if os.name != "nt":
        return False
    raw_args = list(sys.argv[1:] if extra_args is None else extra_args)
    filtered = [str(a) for a in raw_args if str(a) not in ("--elevated-retry", "--no-elevate")]
    filtered.append("--elevated-retry")

    if getattr(sys, "frozen", False):
        target_exe = Path(sys.executable).resolve()
        cmd_args = filtered
    else:
        py_exe = Path(sys.executable).resolve()
        pyw_candidate = py_exe.with_name("pythonw.exe")
        target_exe = pyw_candidate if pyw_candidate.is_file() else py_exe
        cmd_args = [str(Path(__file__).resolve())] + filtered

    params = subprocess.list2cmdline(cmd_args)
    try:
        import ctypes

        ret = ctypes.windll.shell32.ShellExecuteW(
            None,
            "runas",
            str(target_exe),
            params,
            str(ROOT),
            1,  # SW_SHOWNORMAL
        )
        return int(ret) > 32
    except Exception as exc:
        logging.getLogger("afk.gui").warning("UAC elevation failed: %s", exc)
        return False


def _maybe_auto_elevate():
    """根据设置 `gui.run_as_admin`（默认 True）在启动 GUI 前自动提权。

    返回状态字符串：
      - "elevated"      : 已成功拉起提权进程，调用方应直接退出当前进程；
      - "declined"      : 用户取消或提权失败，继续以普通权限打开；
      - "already_admin" / "disabled" / "skip": 无需提权。
    """
    if os.name != "nt":
        return "skip"
    argv_set = set(sys.argv[1:])
    if "--cli" in argv_set or "--no-elevate" in argv_set or "--elevated-retry" in argv_set:
        return "skip"
    if (
        os.environ.get("AFK_NO_ELEVATE") == "1"
        or os.environ.get("AFK_DRY_RUN") == "1"
        or os.environ.get("QT_QPA_PLATFORM", "").lower() == "offscreen"
    ):
        return "skip"
    gui_cfg = config.settings().get("gui") or {}
    if not bool(gui_cfg.get("run_as_admin", True)):
        return "disabled"
    if is_admin():
        return "already_admin"
    return "elevated" if _relaunch_as_admin() else "declined"


def main():
    elev_state = _maybe_auto_elevate()
    if elev_state == "elevated":
        return 0
    app = QApplication(sys.argv)
    # 主题在开窗前就要生效：MainWindow 的卡片、按钮、背景底板都是按当前主题
    # 取色构造的，先建窗口再换肤会有一帧旧配色（且 AnimatedButton 的快照已定）。
    _startup_gui = config.settings().get("gui") or {}
    _startup_theme = themes.normalize_theme(_startup_gui.get("theme"))
    _startup_scale = normalize_ui_scale(_startup_gui.get("ui_scale", 1.0))
    apply_theme(app, _startup_theme, ui_scale=_startup_scale)
    app.setQuitOnLastWindowClosed(False)
    window = MainWindow(elevate_declined=(elev_state == "declined"))
    if window.start_in_tray:
        window.tray.showMessage("Game-AFK-OneDragon", "已在托盘启动，自动挂机进行中", QSystemTrayIcon.Information, 3000)
    else:
        window.show()
        _force_show(window)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
