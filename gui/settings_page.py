"""设置页：顶部子导航分组（常规与外观 / 自动化与任务链 / 更新与模拟器 / 修复与通知 / 日志与维护 / 高级设置）。

所有修改即时（或 400ms 防抖后）写回 settings.yaml 并通过 changed 信号通知主窗口刷新运行态。
"""

import json
import logging
import os
import platform
import re
import sys
import threading
from pathlib import Path

from PySide6.QtCore import Qt, QTime, QTimer, QUrl, Signal, qVersion
from PySide6.QtGui import QColor, QDesktopServices, QFont
from PySide6.QtWidgets import (
    QAbstractItemView,
    QBoxLayout,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QTimeEdit,
    QVBoxLayout,
    QWidget,
)

from afk_core import autostart, config, daily_launch, listval, numval, project_ops, report, supervisor
from gui import icons, themes
from gui.modern import (
    AnimatedButton,
    AnimatedPill,
    HoverGlowCard,
    SegmentedControl,
    SubNavBar,
    ToggleSwitch,
    current_theme,
    current_ui_scale,
    enable_smooth_scroll,
    normalize_ui_scale,
    scaled_px,
    set_label_color,
)

_LOG = logging.getLogger("afk.gui")

UI_SCALE_SEGMENTS = [
    (0.90, "90%"),
    (1.00, "100%"),
    (1.10, "110%"),
    (1.25, "125%"),
    (1.50, "150%"),
]
UI_SCALE_OPTIONS = [(lbl, val) for val, lbl in UI_SCALE_SEGMENTS]

POST_ACTION_LABELS = [
    ("none", "无操作"),
    ("shutdown", "关机"),
    ("sleep", "睡眠"),
    ("hibernate", "休眠"),
    ("exit", "关闭程序"),
]

AUTOSTART_MODES = [
    (autostart.MODE_TRAY, autostart.MODE_LABELS[autostart.MODE_TRAY]),
    (autostart.MODE_ADMIN, autostart.MODE_LABELS[autostart.MODE_ADMIN]),
]

WEEK_DAYS = [
    ("mon", "周一"),
    ("tue", "周二"),
    ("wed", "周三"),
    ("thu", "周四"),
    ("fri", "周五"),
    ("sat", "周六"),
    ("sun", "周日"),
]

EMU_UPDATER_MODES = [
    ("none", "不更新 (none)"),
    ("gui", "打开更新器界面 (gui)"),
    ("cli", "后台检查 (cli)"),
]

NOTIFY_PROVIDERS = [
    "serverchan",
    "pushplus",
    "bark",
    "telegram",
    "discord",
    "dingtalk",
    "wecom",
    "feishu",
    "qmsg",
    "smtp",
]


def _as_int(value, default, low=None, high=None, what=""):
    return numval.as_int(value, default, low=low, high=high, what=what)


def _mono_font():
    font = QFont("Cascadia Mono", max(8, int(round(10 * current_ui_scale()))))
    font.setStyleHint(QFont.Monospace)
    return font


def _parse_hhmm(raw):
    try:
        hour, minute = [int(x) for x in str(raw).split(":")[:2]]
        if 0 <= hour <= 23 and 0 <= minute <= 59:
            return QTime(hour, minute)
    except (TypeError, ValueError) as exc:
        _LOG.debug("invalid hh:mm %r, fallback to 04:00: %s", raw, exc)
    return QTime(4, 0)


def _setting_row(title, desc="", control=None):
    """现代设置行：左侧标题+灰说明，右侧控件。"""
    wrap = QWidget()
    row = QHBoxLayout(wrap)
    row.setContentsMargins(0, 3, 0, 3)
    row.setSpacing(12)
    text_col = QVBoxLayout()
    text_col.setContentsMargins(0, 0, 0, 0)
    text_col.setSpacing(2)
    t_lbl = QLabel(title)
    t_lbl.setObjectName("projectMetaKey")
    text_col.addWidget(t_lbl)
    if desc:
        d_lbl = QLabel(desc)
        d_lbl.setObjectName("hintLabel")
        d_lbl.setWordWrap(True)
        text_col.addWidget(d_lbl)
    row.addLayout(text_col, 1)
    if control is not None:
        if isinstance(control, QWidget):
            row.addWidget(control, 0, Qt.AlignVCenter)
        else:
            row.addLayout(control)
    return wrap


def _toggle_row(title, desc="", checked=False):
    sw = ToggleSwitch(checked=checked)
    return _setting_row(title, desc, sw), sw


class _SectionCard(HoverGlowCard):
    def __init__(self, title, hint="", parent=None):
        super().__init__(parent)
        self.setObjectName("card")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 15, 18, 15)
        outer.setSpacing(8)
        cap = QLabel(title)
        cap.setObjectName("sectionTitleCard")
        outer.addWidget(cap)
        if hint:
            hint_label = QLabel(hint)
            hint_label.setObjectName("hintLabel")
            hint_label.setWordWrap(True)
            outer.addWidget(hint_label)
        self.body = QVBoxLayout()
        self.body.setSpacing(8)
        outer.addLayout(self.body)


class SettingsPage(QWidget):
    """分标签页展示、编辑并防抖落盘所有 Auto-AFK 配置。"""

    changed = Signal()
    theme_changed = Signal(str)
    ui_scale_changed = Signal(float)
    open_path_requested = Signal(object)
    reset_window_size_requested = Signal()
    run_updates_requested = Signal()
    run_mumu_updater_requested = Signal()
    verify_patches_requested = Signal()
    relaunch_admin_requested = Signal()
    _notify_test_done = Signal(bool, str)
    _cleanup_done = Signal(str)

    REPO_URL = "https://github.com/fengling-windy/Game-AFK-OneDragon"

    def __init__(self, log_fn=None, registry=None, advanced=None, bus=None, parent=None):
        super().__init__(parent)
        self._log = log_fn or (lambda *a, **k: None)
        self.advanced = advanced
        self._bus = bus
        self._registry_injected = registry is not None
        self._registry = registry if registry is not None else config.registry()
        self._settings_snapshot = config.settings()
        self._loading = True

        self._pending_timer = QTimer(self)
        self._pending_timer.setSingleShot(True)
        self._pending_timer.setInterval(400)
        self._pending_timer.timeout.connect(self._flush_pending_save)
        self._pending_saves = []
        self._tab_layouts = {}
        self._tab_contents = []
        self._responsive_rows = []
        self._stacked_mode = False

        self._notify_test_done.connect(self._on_notify_test_done)
        self._cleanup_done.connect(self._on_cleanup_done)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 12, 14, 10)
        outer.setSpacing(10)

        self.sub_nav = SubNavBar()
        self.sub_nav.current_changed.connect(self.select_section)
        self.sub_nav.order_changed.connect(self._save_tab_order)
        outer.addWidget(self.sub_nav)

        self.pages = QStackedWidget()
        outer.addWidget(self.pages, 1)

        self._build_tabs()
        self._populate_from_settings(self._settings_snapshot)
        saved_order = ((self._settings_snapshot.get("gui") or {}).get("settings_tab_order") or [])
        if saved_order and set(self._tab_layouts.keys()).issubset(set(saved_order)):
            self.sub_nav.apply_order(saved_order)
        self.sub_nav.set_current("general", emit=False)
        self.pages.setCurrentIndex(0)
        self._loading = False

    def _make_tab(self, key, label, icon_name):
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        enable_smooth_scroll(scroll)
        inner = QWidget()
        inner.setObjectName("central")
        outer_h = QHBoxLayout(inner)
        outer_h.setContentsMargins(2, 2, 8, 8)
        outer_h.setSpacing(0)

        content = QWidget()
        content.setObjectName("central")
        content.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        if key != "advanced":
            content.setMaximumWidth(scaled_px(880))
            self._tab_contents.append(content)
        vbox = QVBoxLayout(content)
        vbox.setContentsMargins(0, 0, 0, 0)
        vbox.setSpacing(10)

        outer_h.addWidget(content, 100 if key != "advanced" else 1)
        if key != "advanced":
            outer_h.addStretch(1)
        scroll.setWidget(inner)
        idx = self.pages.addWidget(scroll)
        self._tab_layouts[key] = (idx, vbox)
        self.sub_nav.add_tab(
            key,
            label,
            icon=icons.make(icon_name, themes.icon_color(current_theme(), subtle=True), 14),
        )
        return vbox

    def _build_tabs(self):
        rows = []
        rows.extend(self._build_general_tab(self._make_tab("general", "常规", "sliders")))
        rows.extend(self._build_run_tab(self._make_tab("run", "运行", "play")))
        rows.extend(self._build_emulator_tab(self._make_tab("emulator", "模拟器", "refresh")))
        rows.extend(self._build_logs_tab(self._make_tab("logs", "日志", "file")))
        rows.extend(self._build_other_tab(self._make_tab("other", "其他", "shield")))
        self._build_advanced_tab(self._make_tab("advanced", "高级", "terminal"))
        self._build_about_tab(self._make_tab("about", "关于", "info"))
        self._responsive_rows = tuple(rows)

    def _build_general_tab(self, gen):
        # 1. 常规与外观
        self.appearance_card = _SectionCard(
            "外观",
            "主题决定整套界面配色；背景图只作用在主窗口底板上，卡片与日志区保持可读性。",
        )
        self.theme_seg = SegmentedControl(
            [("dark", "深色"), ("light", "浅色")],
            current=themes.DEFAULT_THEME,
        )
        self.theme_seg.valueChanged.connect(self._save_appearance)
        self.appearance_card.body.addWidget(
            _setting_row("界面主题", "在深色与浅色配色方案之间即时切换", self.theme_seg)
        )

        self.ui_scale_seg = SegmentedControl(UI_SCALE_SEGMENTS, current=1.00)
        self.ui_scale_seg.valueChanged.connect(self._save_appearance)
        self.appearance_card.body.addWidget(
            _setting_row("界面缩放", "调整文字与控件整体比例，立即生效", self.ui_scale_seg)
        )

        bg_row = QHBoxLayout()
        bg_row.setContentsMargins(0, 0, 0, 0)
        bg_row.setSpacing(6)
        self.bg_edit = QLineEdit()
        self.bg_edit.setPlaceholderText("未设置")
        self.bg_edit.setMinimumWidth(scaled_px(220, minimum=160))
        self.bg_edit.editingFinished.connect(self._save_appearance)
        bg_pick = AnimatedButton("选择…", variant="mini")
        bg_pick.clicked.connect(self._pick_background)
        bg_clear = AnimatedButton("清除", variant="mini")
        bg_clear.clicked.connect(self._clear_background)
        bg_row.addWidget(self.bg_edit, 1)
        bg_row.addWidget(bg_pick)
        bg_row.addWidget(bg_clear)
        self.appearance_card.body.addWidget(
            _setting_row("自定义背景图", "为主窗口铺设背景图，可填相对路径；卡片保持高可读性", bg_row)
        )

        op_row = QHBoxLayout()
        op_row.setContentsMargins(0, 0, 0, 0)
        op_row.setSpacing(10)
        self.bg_opacity = QSlider(Qt.Horizontal)
        self.bg_opacity.setRange(0, 100)
        self.bg_opacity.setSingleStep(5)
        self.bg_opacity.setPageStep(10)
        self.bg_opacity.setFixedWidth(scaled_px(180, minimum=130))
        self.bg_opacity.setToolTip("拖动调节背景图不透明度（推荐 20% – 60%）")
        self.bg_opacity_val = QLabel("100%")
        self.bg_opacity_val.setObjectName("monoMeta")
        self.bg_opacity_val.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.bg_opacity_val.setFixedWidth(scaled_px(40, minimum=34))
        self.bg_opacity.valueChanged.connect(self._on_bg_opacity_changed)
        op_row.addWidget(self.bg_opacity)
        op_row.addWidget(self.bg_opacity_val)
        self.appearance_card.body.addWidget(
            _setting_row("背景不透明度", "数值越低背景越柔和，推荐 20% – 60%", op_row)
        )
        gen.addWidget(self.appearance_card)

        self.window_card = _SectionCard(
            "窗口、托盘与小组件",
            "控制管理员权限启动、窗口关闭行为、启动联动、实时日志列自动展开与桌面小组件。",
        )
        r_admin, self.run_as_admin_check = _toggle_row(
            "以管理员权限运行",
            "启动程序时自动请求管理员权限，确保星铁/蔚蓝档案等游戏挂机正常运行",
            checked=True,
        )
        self.relaunch_admin_btn = AnimatedButton("立即以管理员重启", variant="mini")
        self.relaunch_admin_btn.clicked.connect(self.relaunch_admin_requested.emit)
        self._admin_status_row = _setting_row(
            "当前权限状态",
            "当前以普通权限运行；开启上方开关后下次启动将自动提权，也可直接重启",
            self.relaunch_admin_btn,
        )
        self._admin_status_row.setVisible(os.name == "nt" and not supervisor.is_admin())

        r_tray, self.minimize_to_tray_check = _toggle_row(
            "关闭窗口时最小化到系统托盘",
            "点击右上角关闭按钮时不退出后台挂机任务",
        )
        r_auto, self.autostart_chain_check = _toggle_row(
            "启动后自动开始一键挂机",
            "程序打开后自动按运行顺序依次执行已启用任务",
        )
        r_daily_auto, self.autostart_daily_first_check = _toggle_row(
            "每天第一次启动时自动开始一键挂机",
            "按本地日期仅在每天首次触发时自动运行一次，同一天再次打开不再重复启动；开启后若今日尚未触发则在下次启动生效",
        )
        self.autostart_daily_first_check.setToolTip(
            "每个自然日首次触发自动运行时记录当天日期，同日再次启动不会重复运行，次日自动恢复。"
            "若上方「启动后自动开始一键挂机」已开启或使用 --autorun 启动，不会重复启动任务链。"
        )
        self._daily_launch_status_wrap = QWidget()
        daily_status_row = QHBoxLayout(self._daily_launch_status_wrap)
        daily_status_row.setContentsMargins(0, 0, 0, 2)
        daily_status_row.setSpacing(8)
        self.daily_launch_status_label = QLabel("")
        self.daily_launch_status_label.setObjectName("hintLabel")
        self.daily_launch_status_label.setWordWrap(True)
        self.clear_daily_launch_btn = AnimatedButton("重置今日记录", variant="mini")
        self.clear_daily_launch_btn.setToolTip("清除今日首次启动自动运行记录，下次启动将再次自动运行")
        self.clear_daily_launch_btn.clicked.connect(self._clear_daily_launch)
        daily_status_row.addWidget(self.daily_launch_status_label, 1)
        daily_status_row.addWidget(self.clear_daily_launch_btn)
        self._daily_launch_status_wrap.hide()
        r_wid, self.widget_check = _toggle_row(
            "显示桌面悬浮小组件",
            "在桌面角落常驻精简的运行进度与控制条",
        )
        r_log, self.auto_open_logs_check = _toggle_row(
            "项目运行时自动打开日志列",
            "总览页自动为运行中的项目分栏展示实时输出",
        )
        self.run_as_admin_check.toggled.connect(self._save_window_gui)
        self.window_card.body.addWidget(r_admin)
        self.window_card.body.addWidget(self._admin_status_row)
        for row_w, sw in (
            (r_tray, self.minimize_to_tray_check),
            (r_auto, self.autostart_chain_check),
            (r_daily_auto, self.autostart_daily_first_check),
            (r_wid, self.widget_check),
            (r_log, self.auto_open_logs_check),
        ):
            sw.toggled.connect(self._save_window_gui)
            self.window_card.body.addWidget(row_w)
            if sw is self.autostart_daily_first_check:
                self.window_card.body.addWidget(self._daily_launch_status_wrap)

        win_sep = QFrame()
        win_sep.setFrameShape(QFrame.HLine)
        win_sep.setObjectName("sectionDivider")
        self.window_card.body.addWidget(win_sep)

        self.reset_win_btn = AnimatedButton("重置窗口默认尺寸", variant="mini")
        self.reset_win_btn.clicked.connect(self.reset_window_size_requested.emit)
        self.window_card.body.addWidget(
            _setting_row("窗口尺寸", "恢复主窗口为推荐的默认宽高与居中位置", self.reset_win_btn)
        )
        gen.addWidget(self.window_card)

        self.autostart_card = _SectionCard(
            "开机启动",
            "随 Windows 当前用户登录自动启动，无需管理员权限。",
        )
        r_boot, self.autostart_check = _toggle_row(
            "开机自动启动",
            "关闭后将自动移除当前用户的开机启动项",
        )
        self.autostart_check.toggled.connect(self._save_autostart)
        self.autostart_card.body.addWidget(r_boot)

        self.autostart_mode = QComboBox()
        for value, label in AUTOSTART_MODES:
            self.autostart_mode.addItem(label, value)
        self.autostart_mode.currentIndexChanged.connect(self._save_autostart)
        self._autostart_mode_wrap = _setting_row(
            "启动方式",
            "选择开机启动时的窗口形态与权限级别",
            self.autostart_mode,
        )
        self._autostart_mode_wrap.hide()
        self.autostart_card.body.addWidget(self._autostart_mode_wrap)

        self.autostart_hint = AnimatedPill(
            "未启用",
            themes.status_color(current_theme(), "pending"),
            badge_style="dot",
            parent=self.autostart_card,
        )
        hint_row = QHBoxLayout()
        hint_row.setContentsMargins(0, 2, 0, 0)
        hint_row.addWidget(self.autostart_hint)
        hint_row.addStretch(1)
        self.autostart_card.body.addLayout(hint_row)
        gen.addWidget(self.autostart_card)
        gen.addStretch(1)
        return (bg_row, daily_status_row)

    def _build_run_tab(self, auto_tab):
        # 2. 运行（定时、空闲、任务链、结束后操作、运行前更新）

        self.schedule_card = _SectionCard(
            "定时启动",
            "到达设定时间且星期匹配时自动触发「一键挂机」，同一天只触发一次。",
        )
        r_sched, self.sched_enabled_check = _toggle_row("启用定时启动", "在指定时间自动开始挂机任务链")
        self.sched_enabled_check.toggled.connect(self._save_schedule)
        self.schedule_card.body.addWidget(r_sched)

        sched_row = QHBoxLayout()
        sched_row.setSpacing(10)
        self.sched_time_edit = QTimeEdit()
        self.sched_time_edit.setDisplayFormat("HH:mm")
        self.sched_time_edit.timeChanged.connect(
            lambda _t: self._queue_save("schedule", self._save_schedule)
        )
        sched_row.addWidget(QLabel("触发时间"))
        sched_row.addWidget(self.sched_time_edit)
        sched_row.addSpacing(12)
        sched_row.addWidget(QLabel("运行顺序配置"))
        self.sched_profile_combo = QComboBox()
        self.sched_profile_combo.setMinimumWidth(scaled_px(150, minimum=120))
        self.sched_profile_combo.setToolTip("指定定时启动时要运行的顺序配置；选「跟随当前选定顺序」则运行总览当前选中的配置")
        self.sched_profile_combo.currentIndexChanged.connect(self._save_schedule)
        sched_row.addWidget(self.sched_profile_combo)
        sched_row.addStretch(1)
        self.schedule_card.body.addLayout(sched_row)

        days_row = QHBoxLayout()
        days_row.setSpacing(8)
        self.sched_day_checks = {}
        for day_key, day_label in WEEK_DAYS:
            chk = QCheckBox(day_label)
            chk.toggled.connect(self._save_schedule)
            self.sched_day_checks[day_key] = chk
            days_row.addWidget(chk)
        days_row.addStretch(1)
        self.schedule_card.body.addLayout(days_row)
        auto_tab.addWidget(self.schedule_card)

        self.idle_card = _SectionCard(
            "空闲自动挂机",
            "电脑连续无鼠标/键盘输入达到设定分钟数后，弹出提示框；倒计时结束仍未选择则自动运行全部任务。",
        )
        r_idle, self.idle_check = _toggle_row("启用空闲自动挂机", "检测键鼠空闲并在倒计时后自动启动任务链")
        self.idle_check.toggled.connect(self._save_idle)
        self.idle_card.body.addWidget(r_idle)

        idle_row = QHBoxLayout()
        idle_row.setSpacing(8)
        self.idle_minutes = QSpinBox()
        self.idle_minutes.setRange(1, 1440)
        self.idle_minutes.setSuffix(" 分钟无操作后提示")
        self.idle_minutes.valueChanged.connect(lambda _v: self._queue_save("idle", self._save_idle))
        self.idle_prompt = QSpinBox()
        self.idle_prompt.setRange(5, 600)
        self.idle_prompt.setSuffix(" 秒后自动执行")
        self.idle_prompt.valueChanged.connect(lambda _v: self._queue_save("idle", self._save_idle))
        self.idle_cooldown = QSpinBox()
        self.idle_cooldown.setRange(0, 1440)
        self.idle_cooldown.setSuffix(" 分钟冷却")
        self.idle_cooldown.valueChanged.connect(lambda _v: self._queue_save("idle", self._save_idle))
        idle_row.addWidget(self.idle_minutes)
        idle_row.addWidget(self.idle_prompt)
        idle_row.addWidget(self.idle_cooldown)
        idle_row.addStretch(1)
        self.idle_card.body.addLayout(idle_row)

        idle_prof_row = QHBoxLayout()
        idle_prof_row.setSpacing(10)
        idle_prof_row.addWidget(QLabel("运行顺序配置"))
        self.idle_profile_combo = QComboBox()
        self.idle_profile_combo.setMinimumWidth(scaled_px(160, minimum=120))
        self.idle_profile_combo.setToolTip("指定空闲自动挂机时要运行的顺序配置；选「跟随当前选定顺序」则运行总览当前选中的配置")
        self.idle_profile_combo.currentIndexChanged.connect(self._save_idle)
        idle_prof_row.addWidget(self.idle_profile_combo)
        idle_prof_row.addStretch(1)
        self.idle_card.body.addLayout(idle_prof_row)

        r_skip, self.idle_skip_check = _toggle_row("今天已正常完成则不再自动执行", "避免同一天内重复触发空闲挂机")
        self.idle_skip_check.toggled.connect(self._save_idle)
        self.idle_card.body.addWidget(r_skip)

        self.idle_hint = QLabel("")
        self.idle_hint.setObjectName("hintLabel")
        self.idle_hint.setWordWrap(True)
        self.idle_card.body.addWidget(self.idle_hint)

        done_row = QHBoxLayout()
        done_row.setSpacing(8)
        self.completion_label = QLabel("")
        self.completion_label.setObjectName("hintLabel")
        self.clear_completion_btn = AnimatedButton("今天还没完成（恢复自动挂机）", variant="mini")
        self.clear_completion_btn.clicked.connect(self._clear_completion)
        done_row.addWidget(self.completion_label, 1)
        done_row.addWidget(self.clear_completion_btn)
        self.idle_card.body.addLayout(done_row)
        auto_tab.addWidget(self.idle_card)

        self.chain_card = _SectionCard(
            "任务链容错与全局超时",
            "控制单个任务失败后是否继续执行后续任务、是否在本轮结尾重试以及全局无输出卡死超时。",
        )
        r_cont, self.chain_continue_check = _toggle_row(
            "单个任务失败后继续运行后续任务", "对应配置项 continue_on_failure"
        )
        self.chain_continue_check.toggled.connect(self._save_chain_policy)
        r_retry, self.chain_retry_end_check = _toggle_row(
            "所有任务走完后重试本轮失败的任务", "对应配置项 retry_failed_at_end"
        )
        self.chain_retry_end_check.toggled.connect(self._save_chain_policy)
        self.chain_card.body.addWidget(r_cont)
        self.chain_card.body.addWidget(r_retry)

        chain_row = QHBoxLayout()
        chain_row.setSpacing(10)
        self.chain_max_attempts = QSpinBox()
        self.chain_max_attempts.setRange(1, 10)
        self.chain_max_attempts.setPrefix("单任务最多尝试 ")
        self.chain_max_attempts.setSuffix(" 次")
        self.chain_max_attempts.valueChanged.connect(
            lambda _v: self._queue_save("chain_policy", self._save_chain_policy)
        )
        self.hang_timeout_spin = QSpinBox()
        self.hang_timeout_spin.setRange(60, 14400)
        self.hang_timeout_spin.setPrefix("全局默认卡死超时 ")
        self.hang_timeout_spin.setSuffix(" 秒")
        self.hang_timeout_spin.valueChanged.connect(
            lambda _v: self._queue_save("chain_policy", self._save_chain_policy)
        )
        chain_row.addWidget(self.chain_max_attempts)
        chain_row.addWidget(self.hang_timeout_spin)
        chain_row.addStretch(1)
        self.chain_card.body.addLayout(chain_row)

        r_input_guard, self.input_guard_check = _toggle_row(
            "拦截子项目阻塞式 input() 提示",
            "挂机期间防止第三方脚本因等待回车而卡死（对应 monitor.input_guard，关闭后保留原交互）",
            checked=True,
        )
        self.input_guard_check.toggled.connect(self._save_chain_policy)
        self.chain_card.body.addWidget(r_input_guard)

        input_to_row = QHBoxLayout()
        input_to_row.setSpacing(10)
        self.input_timeout_spin = QSpinBox()
        self.input_timeout_spin.setRange(0, 600)
        self.input_timeout_spin.setPrefix("input() 等待超时 ")
        self.input_timeout_spin.setSuffix(" 秒（0 = 立即返回）")
        self.input_timeout_spin.setToolTip("设为 0 时无人值守立即跳过阻塞输入；设为正数可等待人工输入后再超时放行")
        self.input_timeout_spin.valueChanged.connect(
            lambda _v: self._queue_save("chain_policy", self._save_chain_policy)
        )
        input_to_row.addWidget(self.input_timeout_spin)
        input_to_row.addStretch(1)
        self.chain_card.body.addLayout(input_to_row)
        auto_tab.addWidget(self.chain_card)

        self.post_card = _SectionCard(
            "所有运行结束后的操作",
            "「一键挂机」全部成功结束并经过延迟后执行；手动停止或存在失败任务时不会触发。",
        )
        post_row = QHBoxLayout()
        post_row.setSpacing(8)
        self.post_combo = QComboBox()
        for value, label in POST_ACTION_LABELS:
            self.post_combo.addItem(label, value)
        self.post_combo.currentIndexChanged.connect(self._save_post_action)
        self.post_delay = QSpinBox()
        self.post_delay.setRange(0, 86400)
        self.post_delay.setSuffix(" 秒后执行")
        self.post_delay.valueChanged.connect(
            lambda _v: self._queue_save("post_delay", self._save_post_action)
        )
        post_row.addWidget(QLabel("操作:"))
        post_row.addWidget(self.post_combo)
        post_row.addSpacing(8)
        post_row.addWidget(self.post_delay)
        post_row.addStretch(1)
        self.post_card.body.addLayout(post_row)
        auto_tab.addWidget(self.post_card)

        self.pre_run_card = _SectionCard(
            "运行前与启动更新",
            "控制启动 Game-AFK-OneDragon 时或每次运行前是否自动拉取项目代码及检查 MuMu 更新。",
        )
        r_pre1, self.pre_run_enabled_check = _toggle_row("任务链开始前执行运行前更新", "对应配置项 pre_run.enabled")
        r_pre2, self.pre_run_startup_check = _toggle_row("程序启动后后台更新已启用项目", "对应配置项 pre_run.at_startup")
        r_pre3, self.pre_run_projects_check = _toggle_row("更新挂机项目仓库与依赖", "对应配置项 pre_run.update_projects")
        r_pre4, self.pre_run_emulator_check = _toggle_row("更新 MuMu 模拟器", "对应配置项 pre_run.update_emulator")
        for row_w, sw in (
            (r_pre1, self.pre_run_enabled_check),
            (r_pre2, self.pre_run_startup_check),
            (r_pre3, self.pre_run_projects_check),
            (r_pre4, self.pre_run_emulator_check),
        ):
            sw.toggled.connect(self._save_pre_run)
            self.pre_run_card.body.addWidget(row_w)

        conc_row = QHBoxLayout()
        conc_row.setSpacing(8)
        conc_cap = QLabel("项目并行更新并发数")
        conc_cap.setObjectName("hintLabel")
        self.pre_run_concurrency = QSpinBox()
        self.pre_run_concurrency.setRange(0, 16)
        self.pre_run_concurrency.setSpecialValueText("不限（全部并发）")
        self.pre_run_concurrency.setSuffix(" 个")
        self.pre_run_concurrency.valueChanged.connect(
            lambda _v: self._queue_save("pre_run", self._save_pre_run)
        )
        conc_row.addWidget(conc_cap)
        conc_row.addWidget(self.pre_run_concurrency)
        conc_row.addStretch(1)
        self.pre_run_card.body.addLayout(conc_row)

        upd_actions_row = QHBoxLayout()
        upd_actions_row.setSpacing(8)
        self.update_all_btn = AnimatedButton("立即更新全部项目", variant="primary")
        self.update_all_btn.setObjectName("primary")
        self.update_all_btn.clicked.connect(self.run_updates_requested.emit)
        upd_actions_row.addWidget(self.update_all_btn)
        upd_actions_row.addStretch(1)
        self.pre_run_card.body.addLayout(upd_actions_row)
        auto_tab.addWidget(self.pre_run_card)
        auto_tab.addStretch(1)
        return (sched_row, days_row, idle_row, done_row, chain_row, post_row, upd_actions_row)

    def _build_emulator_tab(self, upd_tab):
        # 3. 模拟器

        self.emulator_card = _SectionCard(
            "MuMu 模拟器托管",
            "配置依赖模拟器项目（如 BAAH）的实例索引、ADB 端口、窗口行为与可执行文件路径。",
        )
        emu_checks_row = QHBoxLayout()
        emu_checks_row.setSpacing(12)
        self.emu_enabled_check = QCheckBox("启用模拟器")
        self.emu_manage_check = QCheckBox("由 Game-AFK-OneDragon 托管启停")
        self.emu_close_after_check = QCheckBox("任务结束后关闭")
        self.emu_minimize_check = QCheckBox("启动后最小化窗口")
        for chk in (
            self.emu_enabled_check,
            self.emu_manage_check,
            self.emu_close_after_check,
            self.emu_minimize_check,
        ):
            chk.toggled.connect(self._save_emulator)
            emu_checks_row.addWidget(chk)
        emu_checks_row.addStretch(1)
        self.emulator_card.body.addLayout(emu_checks_row)

        emu_num_row = QHBoxLayout()
        emu_num_row.setSpacing(8)
        self.emu_vmindex_spin = QSpinBox()
        self.emu_vmindex_spin.setRange(0, 32)
        self.emu_vmindex_spin.setPrefix("实例 vmindex: ")
        self.emu_adb_port_spin = QSpinBox()
        self.emu_adb_port_spin.setRange(1024, 65535)
        self.emu_adb_port_spin.setPrefix("ADB 端口: ")
        self.emu_ready_timeout_spin = QSpinBox()
        self.emu_ready_timeout_spin.setRange(30, 900)
        self.emu_ready_timeout_spin.setPrefix("就绪超时 ")
        self.emu_ready_timeout_spin.setSuffix(" 秒")
        for spin in (self.emu_vmindex_spin, self.emu_adb_port_spin, self.emu_ready_timeout_spin):
            spin.valueChanged.connect(lambda _v: self._queue_save("emulator", self._save_emulator))
            emu_num_row.addWidget(spin)
        self.emu_updater_combo = QComboBox()
        for val, lbl in EMU_UPDATER_MODES:
            self.emu_updater_combo.addItem(lbl, val)
        self.emu_updater_combo.currentIndexChanged.connect(self._save_emulator)
        emu_num_row.addWidget(self.emu_updater_combo)
        emu_num_row.addStretch(1)
        self.emulator_card.body.addLayout(emu_num_row)

        self.emu_main_edit, emu_main_row = self._make_exe_row("主程序 main_exe", "如 E:\\MuMuPlayer\\nx_main\\MuMuNxMain.exe")
        self.emu_device_edit, emu_dev_row = self._make_exe_row("设备进程 device_exe", "如 MuMuNxDevice.exe")
        self.emu_manager_edit, emu_mgr_row = self._make_exe_row("命令行 MuMuManager", "如 MuMuManager.exe")
        for row in (emu_main_row, emu_dev_row, emu_mgr_row):
            self.emulator_card.body.addLayout(row)
        emu_actions_row = QHBoxLayout()
        emu_actions_row.setSpacing(8)
        self.update_mumu_btn = AnimatedButton("更新 MuMu 模拟器")
        self.update_mumu_btn.clicked.connect(self.run_mumu_updater_requested.emit)
        emu_actions_row.addWidget(self.update_mumu_btn)
        emu_actions_row.addStretch(1)
        self.emulator_card.body.addLayout(emu_actions_row)
        upd_tab.addWidget(self.emulator_card)
        upd_tab.addStretch(1)
        return (emu_checks_row, emu_num_row, emu_main_row, emu_dev_row, emu_mgr_row, emu_actions_row)

    def _build_other_tab(self, rn_tab):
        # 5. 其他（自动修复与通知推送）

        self.repair_card = _SectionCard(
            "自动修复引擎",
            "挂机项目识别到已知错误特征时，按 repair_rules.yaml 自动执行修复与重跑。",
        )
        r_rep1, self.repair_enabled_check = _toggle_row("启用自动修复", "匹配错误规则后自动执行修复动作")
        self.repair_enabled_check.toggled.connect(self._save_repair)
        r_rep2, self.repair_unsafe_check = _toggle_row(
            "允许自动执行非安全修复步骤", "包含清理缓存或重建虚拟环境等操作（auto_unsafe）"
        )
        self.repair_unsafe_check.toggled.connect(self._save_repair)
        self.repair_card.body.addWidget(r_rep1)
        self.repair_card.body.addWidget(r_rep2)

        repair_row = QHBoxLayout()
        repair_row.setSpacing(8)
        self.repair_rounds_spin = QSpinBox()
        self.repair_rounds_spin.setRange(0, 10)
        self.repair_rounds_spin.setPrefix("最多修复 ")
        self.repair_rounds_spin.setSuffix(" 轮")
        self.repair_rounds_spin.valueChanged.connect(lambda _v: self._queue_save("repair", self._save_repair))
        self.repair_delay_spin = QSpinBox()
        self.repair_delay_spin.setRange(0, 300)
        self.repair_delay_spin.setPrefix("重试等待 ")
        self.repair_delay_spin.setSuffix(" 秒")
        self.repair_delay_spin.valueChanged.connect(lambda _v: self._queue_save("repair", self._save_repair))
        repair_row.addWidget(self.repair_rounds_spin)
        repair_row.addWidget(self.repair_delay_spin)
        repair_row.addStretch(1)
        self.repair_card.body.addLayout(repair_row)
        rn_tab.addWidget(self.repair_card)

        self.notify_card = _SectionCard(
            "通知推送 (onepush / 系统 Toast)",
            "挂机完成或发生严重失败时推送提醒。onepush 参数填标准 JSON 对象（如 {\"key\": \"...\"}）。",
        )
        notify_top = QHBoxLayout()
        notify_top.setSpacing(10)
        self.notify_enabled_check = QCheckBox("启用通知")
        self.notify_enabled_check.toggled.connect(self._save_notifications)
        self.notify_toast_check = QCheckBox("Windows 系统弹窗通知")
        self.notify_toast_check.toggled.connect(self._save_notifications)
        self.notify_dedupe_spin = QSpinBox()
        self.notify_dedupe_spin.setRange(0, 3600)
        self.notify_dedupe_spin.setPrefix("同事件去重 ")
        self.notify_dedupe_spin.setSuffix(" 秒")
        self.notify_dedupe_spin.valueChanged.connect(
            lambda _v: self._queue_save("notifications", self._save_notifications)
        )
        notify_top.addWidget(self.notify_enabled_check)
        notify_top.addWidget(self.notify_toast_check)
        notify_top.addWidget(self.notify_dedupe_spin)
        notify_top.addStretch(1)
        self.notify_card.body.addLayout(notify_top)

        prov_row = QHBoxLayout()
        prov_row.setSpacing(8)
        prov_cap = QLabel("推送通道 (provider)")
        prov_cap.setObjectName("hintLabel")
        self.notify_provider_combo = QComboBox()
        self.notify_provider_combo.setEditable(True)
        for prov in NOTIFY_PROVIDERS:
            self.notify_provider_combo.addItem(prov, prov)
        self.notify_provider_combo.currentTextChanged.connect(
            lambda _t: self._queue_save("notifications", self._save_notifications)
        )
        prov_row.addWidget(prov_cap)
        prov_row.addWidget(self.notify_provider_combo)
        prov_row.addStretch(1)
        self.notify_card.body.addLayout(prov_row)

        params_cap = QLabel("推送参数 JSON (notifications.params)")
        params_cap.setObjectName("hintLabel")
        self.notify_card.body.addWidget(params_cap)
        self.notify_params_edit = QPlainTextEdit()
        self.notify_params_edit.setFixedHeight(scaled_px(96, minimum=72))
        self.notify_params_edit.setFont(_mono_font())
        self.notify_params_edit.setPlaceholderText("{}")
        self.notify_card.body.addWidget(self.notify_params_edit)

        notify_actions = QHBoxLayout()
        notify_actions.setSpacing(8)
        self.notify_save_params_btn = AnimatedButton("保存推送参数", variant="primary")
        self.notify_save_params_btn.setObjectName("primary")
        self.notify_save_params_btn.clicked.connect(self._save_notify_params)
        self.notify_test_btn = AnimatedButton("发送测试通知")
        self.notify_test_btn.clicked.connect(self._on_notify_test_clicked)
        self.notify_status_label = QLabel("")
        self.notify_status_label.setObjectName("hintLabel")
        notify_actions.addWidget(self.notify_save_params_btn)
        notify_actions.addWidget(self.notify_test_btn)
        notify_actions.addWidget(self.notify_status_label, 1)
        self.notify_card.body.addLayout(notify_actions)
        rn_tab.addWidget(self.notify_card)
        rn_tab.addStretch(1)
        return (notify_top,)

    def _build_logs_tab(self, maint_tab):
        # 4. 日志（日志清理、报告目录与耗时统计）

        self.housekeeping_card = _SectionCard(
            "日志与错误报告自动清理",
            "启动 Game-AFK-OneDragon 时自动清理超过保留天数的项目运行日志与错误报告，并控制 events.jsonl 最大体积。",
        )
        r_hk, self.hk_enabled_check = _toggle_row("启用启动自动清理", "按下方保留周期自动清理旧日志与报告")
        self.hk_enabled_check.toggled.connect(self._save_housekeeping)
        self.housekeeping_card.body.addWidget(r_hk)

        hk_row = QHBoxLayout()
        hk_row.setSpacing(8)
        self.hk_log_days_spin = QSpinBox()
        self.hk_log_days_spin.setRange(1, 365)
        self.hk_log_days_spin.setPrefix("运行日志保留 ")
        self.hk_log_days_spin.setSuffix(" 天")
        self.hk_report_days_spin = QSpinBox()
        self.hk_report_days_spin.setRange(1, 365)
        self.hk_report_days_spin.setPrefix("错误报告保留 ")
        self.hk_report_days_spin.setSuffix(" 天")
        self.hk_events_mb_spin = QSpinBox()
        self.hk_events_mb_spin.setRange(5, 1024)
        self.hk_events_mb_spin.setPrefix("事件流上限 ")
        self.hk_events_mb_spin.setSuffix(" MB")
        self.report_dedupe_spin = QSpinBox()
        self.report_dedupe_spin.setRange(0, 168)
        self.report_dedupe_spin.setPrefix("同类报告去重 ")
        self.report_dedupe_spin.setSuffix(" 小时")
        for spin in (
            self.hk_log_days_spin,
            self.hk_report_days_spin,
            self.hk_events_mb_spin,
            self.report_dedupe_spin,
        ):
            spin.valueChanged.connect(lambda _v: self._queue_save("housekeeping", self._save_housekeeping))
            hk_row.addWidget(spin)
        hk_row.addStretch(1)
        self.housekeeping_card.body.addLayout(hk_row)
        maint_tab.addWidget(self.housekeeping_card)

        self.maint_actions_card = _SectionCard(
            "快捷维护",
            "手动立即运行一次日志清理，或快速打开日志与用户配置目录。",
        )
        maint_row = QHBoxLayout()
        maint_row.setSpacing(8)
        self.cleanup_now_btn = AnimatedButton("立即清理日志", variant="primary")
        self.cleanup_now_btn.setObjectName("primary")
        self.cleanup_now_btn.clicked.connect(self._on_cleanup_now_clicked)
        self.verify_patches_btn = AnimatedButton("校验监测补丁")
        self.verify_patches_btn.clicked.connect(self.verify_patches_requested.emit)
        self.open_logs_dir_btn = AnimatedButton("打开日志目录")
        self.open_logs_dir_btn.clicked.connect(lambda: self.open_path_requested.emit(config.LOGS_DIR))
        self.open_configs_dir_btn = AnimatedButton("打开配置目录")
        self.open_configs_dir_btn.clicked.connect(lambda: self.open_path_requested.emit(config.ROOT / "configs"))
        self.maint_status_label = QLabel("")
        self.maint_status_label.setObjectName("hintLabel")
        maint_row.addWidget(self.cleanup_now_btn)
        maint_row.addWidget(self.verify_patches_btn)
        maint_row.addWidget(self.open_logs_dir_btn)
        maint_row.addWidget(self.open_configs_dir_btn)
        maint_row.addWidget(self.maint_status_label, 1)
        self.maint_actions_card.body.addLayout(maint_row)
        maint_tab.addWidget(self.maint_actions_card)

        self._reports_loaded = False
        self._reports_mtime = None
        self.reports_card = _SectionCard(
            "错误报告",
            "项目异常退出时会生成诊断报告（退出码、现场截图与日志尾部）；双击条目即可打开报告目录。",
        )
        rep_row = QHBoxLayout()
        rep_row.setSpacing(8)
        self.reports_refresh_btn = AnimatedButton("刷新", variant="mini")
        self.reports_refresh_btn.clicked.connect(self.refresh_reports)
        self.reports_open_btn = AnimatedButton("打开选中报告", variant="mini")
        self.reports_open_btn.clicked.connect(self.open_selected_report)
        self.reports_dir_btn = AnimatedButton("打开报告目录", variant="mini")
        self.reports_dir_btn.clicked.connect(lambda: self.open_path_requested.emit(config.REPORTS_DIR))
        rep_row.addWidget(self.reports_refresh_btn)
        rep_row.addWidget(self.reports_open_btn)
        rep_row.addWidget(self.reports_dir_btn)
        rep_row.addStretch(1)
        self.reports_card.body.addLayout(rep_row)
        self.report_list = QListWidget()
        self.report_list.setMinimumHeight(scaled_px(160, minimum=130))
        self.report_list.setUniformItemSizes(True)
        enable_smooth_scroll(self.report_list)
        self.report_list.itemDoubleClicked.connect(lambda _item: self.open_selected_report())
        self.reports_card.body.addWidget(self.report_list)
        maint_tab.addWidget(self.reports_card)

        self.stats_card = _SectionCard(
            "历史运行耗时统计",
            "来自 logs/durations.jsonl，帮助评估各项目合适的卡死超时 (hang_timeout)。",
        )
        stats_head = QHBoxLayout()
        stats_head.setSpacing(8)
        self.stats_refresh_btn = AnimatedButton("刷新统计", variant="mini")
        self.stats_refresh_btn.clicked.connect(self._refresh_stats)
        stats_head.addWidget(self.stats_refresh_btn)
        stats_head.addStretch(1)
        self.stats_card.body.addLayout(stats_head)
        self.stats_empty_label = QLabel("")
        self.stats_empty_label.setObjectName("hintLabel")
        self.stats_empty_label.setWordWrap(True)
        self.stats_empty_label.hide()
        self.stats_card.body.addWidget(self.stats_empty_label)

        self.stats_table = QTableWidget(0, 6)
        self.stats_table.setObjectName("statsTable")
        self.stats_table.setHorizontalHeaderLabels(["项目", "运行次数", "平均耗时", "最长耗时", "上次耗时", "上次状态"])
        self.stats_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.stats_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.stats_table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.stats_table.setAlternatingRowColors(False)
        self.stats_table.setShowGrid(False)
        self.stats_table.setFocusPolicy(Qt.NoFocus)
        self.stats_table.verticalHeader().setVisible(False)
        self.stats_table.verticalHeader().setDefaultSectionSize(scaled_px(32, minimum=26))
        hdr = self.stats_table.horizontalHeader()
        hdr.setHighlightSections(False)
        hdr.setStretchLastSection(False)
        hdr.setSectionResizeMode(0, QHeaderView.Stretch)
        for col_idx in range(1, 6):
            hdr.setSectionResizeMode(col_idx, QHeaderView.ResizeToContents)
        self.stats_table.setMinimumHeight(scaled_px(180, minimum=140))
        enable_smooth_scroll(self.stats_table)
        self.stats_view = self.stats_table
        self.stats_card.body.addWidget(self.stats_table)
        maint_tab.addWidget(self.stats_card)
        maint_tab.addStretch(1)
        return (hk_row, maint_row)

    def _build_advanced_tab(self, adv_tab):
        # 6. 高级设置
        if self.advanced is not None:
            adv_tab.addWidget(self.advanced)
        else:
            empty_adv = QLabel("未挂载高级设置面板")
            empty_adv.setObjectName("hintLabel")
            adv_tab.addWidget(empty_adv)
        adv_tab.addStretch(1)

    @staticmethod
    def _read_app_version():
        toml_path = config.ROOT / "pyproject.toml"
        if toml_path.is_file():
            try:
                text = toml_path.read_text(encoding="utf-8", errors="ignore")
                m = re.search(r'^version\s*=\s*"([^"]+)"', text, flags=re.M)
                if m:
                    return m.group(1).strip()
            except OSError as exc:
                _LOG.debug("read pyproject.toml version failed: %s", exc)
        return "2.5.2"

    def _build_about_tab(self, parent_layout):
        version = self._read_app_version()
        self.about_app_card = _SectionCard(
            "关于 Game-AFK-OneDragon",
            "面向多游戏自动化脚本的统一桌面编排器：调度、实时监控、自动修复、错误取证与一键挂机。",
        )
        hero = QHBoxLayout()
        hero.setSpacing(14)
        self._about_logo = QLabel()
        logo_sz = scaled_px(48, minimum=36)
        self._about_logo.setFixedSize(logo_sz, logo_sz)
        self._refresh_about_logo()
        hero.addWidget(self._about_logo, 0, Qt.AlignTop)

        info_col = QVBoxLayout()
        info_col.setSpacing(4)
        title_row = QHBoxLayout()
        title_row.setSpacing(8)
        name_lbl = QLabel("Game-AFK-OneDragon")
        name_lbl.setObjectName("stageHeroTitle")
        ver_pill = QLabel("v" + version)
        ver_pill.setObjectName("configPill")
        lic_pill = QLabel("GPL-3.0")
        lic_pill.setObjectName("configPill")
        author_pill = QLabel("作者：fengling-windy")
        author_pill.setObjectName("configPill")
        for w in (name_lbl, ver_pill, lic_pill, author_pill):
            title_row.addWidget(w)
        title_row.addStretch(1)
        info_col.addLayout(title_row)

        desc_lbl = QLabel(
            "开源协议：GNU General Public License v3.0 (GPL-3.0)。"
            "支持串行 / 上下并行任务流、同项目多配置、自检诊断与错误报告打包。"
        )
        desc_lbl.setObjectName("cardDetail")
        desc_lbl.setWordWrap(True)
        info_col.addWidget(desc_lbl)
        hero.addLayout(info_col, 1)
        self.about_app_card.body.addLayout(hero)

        link_row = QHBoxLayout()
        link_row.setSpacing(8)
        repo_btn = AnimatedButton("GitHub 仓库", variant="primary")
        repo_btn.setObjectName("primary")
        repo_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(self.REPO_URL)))
        rel_btn = AnimatedButton("Releases 发布页")
        rel_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(self.REPO_URL + "/releases")))
        iss_btn = AnimatedButton("反馈 Issues")
        iss_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(self.REPO_URL + "/issues")))
        lic_btn = AnimatedButton("查看 LICENSE")
        lic_btn.clicked.connect(lambda: self.open_path_requested.emit(config.ROOT / "LICENSE"))
        notices_btn = AnimatedButton("第三方致谢")
        notices_btn.clicked.connect(lambda: self.open_path_requested.emit(config.ROOT / "THIRD_PARTY_NOTICES.md"))
        for b in (repo_btn, rel_btn, iss_btn, lic_btn, notices_btn):
            link_row.addWidget(b)
        link_row.addStretch(1)
        self.about_app_card.body.addLayout(link_row)
        parent_layout.addWidget(self.about_app_card)

        self.about_env_card = _SectionCard(
            "运行环境与路径",
            "排查问题或反馈 Bug 时可对照以下本地环境信息。",
        )
        try:
            import PySide6

            pyside_ver = getattr(PySide6, "__version__", "-")
        except Exception:
            pyside_ver = "-"
        env_grid = QGridLayout()
        env_grid.setHorizontalSpacing(14)
        env_grid.setVerticalSpacing(6)
        env_grid.setColumnStretch(1, 1)
        env_rows = [
            ("应用版本", version),
            ("Python 版本", sys.version.split()[0]),
            ("GUI 框架", "PySide6 {0} / Qt {1}".format(pyside_ver, qVersion())),
            ("操作系统", platform.platform()),
            ("安装目录", str(config.ROOT)),
            ("配置目录", str(config.ROOT / "configs")),
        ]
        for r_idx, (cap_text, val_text) in enumerate(env_rows):
            cap = QLabel(cap_text)
            cap.setObjectName("hintLabel")
            cap.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            cap.setFixedWidth(scaled_px(96, minimum=76))
            val = QLabel(val_text)
            val.setObjectName("cardDetail")
            val.setTextInteractionFlags(Qt.TextSelectableByMouse)
            val.setWordWrap(True)
            env_grid.addWidget(cap, r_idx, 0)
            env_grid.addWidget(val, r_idx, 1)
        self.about_env_card.body.addLayout(env_grid)
        parent_layout.addWidget(self.about_env_card)

        self.about_credits_card = _SectionCard(
            "支持的上游开源项目与致谢",
            "各挂机项目按其原作者协议独立下载与运行，不包含在 Game-AFK-OneDragon 发行包源码中。",
        )
        for item in project_ops.SUPPORTED_PROJECTS:
            row = QHBoxLayout()
            row.setSpacing(8)
            dot = QLabel("●")
            dot.setObjectName("hintLabel")
            set_label_color(dot, themes.project_fallback_color(current_theme(), item["key"]))
            name_lbl = QLabel(str(item["display_name"]))
            name_lbl.setObjectName("cardDetail")
            repo_link = AnimatedButton(item["repo"], variant="mini")
            url = "https://github.com/" + str(item["repo"]).strip("/")
            repo_link.clicked.connect(lambda _=False, u=url: QDesktopServices.openUrl(QUrl(u)))
            row.addWidget(dot)
            row.addWidget(name_lbl, 1)
            row.addWidget(repo_link)
            self.about_credits_card.body.addLayout(row)
        ack = QLabel("部分完成判定与耗时统计思路借鉴自 Anigame-script-manager (GPL-3.0)。")
        ack.setObjectName("hintLabel")
        ack.setWordWrap(True)
        self.about_credits_card.body.addWidget(ack)
        parent_layout.addWidget(self.about_credits_card)
        parent_layout.addStretch(1)

    def _refresh_about_logo(self):
        lbl = getattr(self, "_about_logo", None)
        if lbl is None:
            return
        try:
            from gui.main import make_icon

            logo_sz = scaled_px(48, minimum=36)
            lbl.setPixmap(make_icon().pixmap(logo_sz, logo_sz))
        except Exception as exc:
            _LOG.debug("refresh about logo skipped: %s", exc)

    def _save_tab_order(self, order):
        if self._loading:
            return
        cleaned = [str(k) for k in (order or []) if k]

        def _write():
            settings = config.settings()
            gui_cfg = settings.setdefault("gui", {})
            if list(gui_cfg.get("settings_tab_order") or []) == cleaned:
                return
            gui_cfg["settings_tab_order"] = cleaned
            config.save_yaml(config.SETTINGS_YAML, settings)

        # 仅延迟静默持久化标签顺序，避免在松手动画帧内触发全量主题与页面重载造成卡顿
        self._queue_save("tab_order", _write)

    def set_action_busy(self, kind, busy):
        """任务运行期间禁用设置的对应动作按钮，防止并发触发。"""
        if kind == "update":
            for btn in (getattr(self, "update_all_btn", None), getattr(self, "update_mumu_btn", None)):
                if btn is not None:
                    btn.setEnabled(not busy)

    def _make_exe_row(self, label, placeholder):
        row = QHBoxLayout()
        row.setSpacing(8)
        cap = QLabel(label)
        cap.setObjectName("hintLabel")
        cap.setMinimumWidth(120)
        edit = QLineEdit()
        edit.setPlaceholderText(placeholder)
        edit.editingFinished.connect(self._save_emulator)
        pick = AnimatedButton("选择…", variant="mini")
        pick.clicked.connect(lambda _=False, e=edit: self._pick_exe(e))
        row.addWidget(cap)
        row.addWidget(edit, 1)
        row.addWidget(pick)
        return edit, row

    def _pick_exe(self, edit):
        path, _ = QFileDialog.getOpenFileName(
            self, "选择可执行文件", str(config.ROOT), "可执行文件 (*.exe);;所有文件 (*)"
        )
        if not path:
            return
        edit.setText(path)
        self._save_emulator()

    # -- 导航与响应式 ---------------------------------------------------------
    def select_section(self, key):
        entry = self._tab_layouts.get(key)
        if entry is None:
            return
        idx, _box = entry
        self.pages.setCurrentIndex(idx)
        self.sub_nav.set_current(key, emit=False)
        if key == "general":
            self.refresh_daily_launch_status()
        elif key == "logs":
            self._refresh_stats()
            self.maybe_refresh_reports()

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        narrow = self.width() > 0 and self.width() < 560
        if narrow != self._stacked_mode:
            self._stacked_mode = narrow
            direction = QBoxLayout.TopToBottom if narrow else QBoxLayout.LeftToRight
            for row in self._responsive_rows:
                row.setDirection(direction)

    def refresh_theme(self):
        theme = current_theme()
        icon_map = {
            "general": "sliders",
            "run": "play",
            "emulator": "refresh",
            "logs": "file",
            "other": "shield",
            "advanced": "terminal",
            "about": "info",
        }
        col = themes.icon_color(theme, subtle=True)
        for key, icon_name in icon_map.items():
            self.sub_nav.set_tab_icon(key, icons.make(icon_name, col, 14))
        self.sub_nav.refresh_scale()
        mono = QFont("Cascadia Mono", max(8, int(round(10 * current_ui_scale()))))
        mono.setStyleHint(QFont.Monospace)
        if getattr(self, "notify_params_edit", None) is not None:
            self.notify_params_edit.setFont(mono)
        if getattr(self, "stats_table", None) is not None:
            self.stats_table.verticalHeader().setDefaultSectionSize(scaled_px(32, minimum=26))
            self._refresh_stats()
        self._refresh_about_logo()
        for content in getattr(self, "_tab_contents", ()):
            content.setMaximumWidth(scaled_px(880))
        if hasattr(self, "bg_opacity"):
            self.bg_opacity.setFixedWidth(scaled_px(180, minimum=130))
        if hasattr(self, "bg_opacity_val"):
            self.bg_opacity_val.setFixedWidth(scaled_px(40, minimum=34))
        for sw in self.findChildren(ToggleSwitch):
            sw._update_fixed_size()
            sw.update()
        self._refresh_autostart_hint()
        for btn in self.findChildren(AnimatedButton):
            btn.set_variant(btn.variant_name)

    def refresh_profile_choices(self, settings=None):
        """刷新「定时启动」与「空闲自动挂机」里的运行顺序配置下拉选项。"""
        settings = settings if settings is not None else config.settings()
        profiles = project_ops.list_chain_profiles(settings)
        sched_wanted = str((settings.get("schedule") or {}).get("profile") or "").strip()
        idle_wanted = str((settings.get("idle") or {}).get("profile") or "").strip()
        for combo, wanted in (
            (getattr(self, "sched_profile_combo", None), sched_wanted),
            (getattr(self, "idle_profile_combo", None), idle_wanted),
        ):
            if combo is None:
                continue
            combo.blockSignals(True)
            combo.clear()
            combo.addItem("跟随当前选定顺序", "")
            for pid, name in profiles:
                combo.addItem(name, pid)
            idx = combo.findData(wanted)
            combo.setCurrentIndex(idx if idx >= 0 else 0)
            combo.blockSignals(False)

    # -- 数据填充 -------------------------------------------------------------
    def _populate_from_settings(self, settings):
        self._load_appearance(settings)
        gui_cfg = settings.get("gui") or {}
        self.run_as_admin_check.setChecked(bool(gui_cfg.get("run_as_admin", True)))
        self.minimize_to_tray_check.setChecked(bool(gui_cfg.get("minimize_to_tray", False)))
        self.autostart_chain_check.setChecked(config.autostart_chain_on_launch_enabled(settings))
        self.autostart_daily_first_check.setChecked(config.autostart_first_launch_daily_enabled(settings))
        self.refresh_daily_launch_status()
        self.widget_check.setChecked(bool(gui_cfg.get("widget_enabled", False)))
        self.auto_open_logs_check.setChecked(bool(gui_cfg.get("auto_open_running_logs", True)))

        auto_info = autostart.status()
        mode = str(auto_info.get("mode") or autostart.MODE_TRAY)
        mode_idx = self.autostart_mode.findData(mode)
        self.autostart_mode.setCurrentIndex(mode_idx if mode_idx >= 0 else 0)
        self.autostart_check.setChecked(bool(auto_info.get("enabled")))
        self._refresh_autostart_hint(auto_info)

        sched_cfg = settings.get("schedule") or {}
        self.sched_enabled_check.setChecked(bool(sched_cfg.get("enabled", False)))
        self.sched_time_edit.setTime(_parse_hhmm(sched_cfg.get("time", "04:00")))
        active_days = set(
            listval.as_str_list(sched_cfg.get("days"), what="schedule.days")
            or [d for d, _ in WEEK_DAYS]
        )
        for day_key, chk in self.sched_day_checks.items():
            chk.setChecked(day_key in active_days)

        idle_cfg = settings.get("idle") or {}
        self.idle_check.setChecked(bool(idle_cfg.get("enabled", False)))
        self.idle_minutes.setValue(_as_int(idle_cfg.get("minutes", 30), 30, 1, 1440, what="idle.minutes"))
        self.idle_prompt.setValue(_as_int(idle_cfg.get("prompt_sec", 30), 30, 5, 600, what="idle.prompt_sec"))
        self.idle_cooldown.setValue(_as_int(idle_cfg.get("cooldown_min", 30), 30, 0, 1440, what="idle.cooldown_min"))
        self.idle_skip_check.setChecked(bool(idle_cfg.get("skip_if_completed_today", True)))
        self.refresh_profile_choices(settings)
        self._refresh_idle_hint()
        self._refresh_completion_label()

        chain_cfg = settings.get("chain") or {}
        self.chain_continue_check.setChecked(bool(chain_cfg.get("continue_on_failure", True)))
        self.chain_retry_end_check.setChecked(bool(chain_cfg.get("retry_failed_at_end", True)))
        self.chain_max_attempts.setValue(
            _as_int(chain_cfg.get("max_attempts_per_project", 3), 3, 1, 10, what="chain.max_attempts_per_project")
        )
        self.hang_timeout_spin.setValue(
            _as_int(settings.get("hang_timeout_sec", 1800), 1800, 60, 14400, what="hang_timeout_sec")
        )
        mon_cfg = settings.get("monitor") or {}
        self.input_guard_check.setChecked(bool(mon_cfg.get("input_guard", True)))
        self.input_timeout_spin.setValue(
            _as_int(mon_cfg.get("input_timeout_sec", 0), 0, 0, 600, what="monitor.input_timeout_sec")
        )

        post_cfg = settings.get("post_actions") or {}
        p_idx = self.post_combo.findData(str(post_cfg.get("after_all", "none")))
        self.post_combo.setCurrentIndex(p_idx if p_idx >= 0 else 0)
        self.post_delay.setValue(
            _as_int(post_cfg.get("delay_sec", 60), 60, 0, 86400, what="post_actions.delay_sec")
        )

        pre_cfg = settings.get("pre_run") or {}
        self.pre_run_enabled_check.setChecked(bool(pre_cfg.get("enabled", True)))
        self.pre_run_startup_check.setChecked(bool(pre_cfg.get("at_startup", True)))
        self.pre_run_projects_check.setChecked(bool(pre_cfg.get("update_projects", True)))
        self.pre_run_emulator_check.setChecked(bool(pre_cfg.get("update_emulator", True)))
        self.pre_run_concurrency.setValue(
            _as_int(pre_cfg.get("update_concurrency", 0), 0, 0, 16, what="pre_run.update_concurrency")
        )

        emu_cfg = pre_cfg.get("emulator") or {}
        self.emu_enabled_check.setChecked(bool(emu_cfg.get("enabled", True)))
        self.emu_manage_check.setChecked(bool(emu_cfg.get("manage", True)))
        self.emu_close_after_check.setChecked(bool(emu_cfg.get("close_after_run", True)))
        self.emu_minimize_check.setChecked(bool(emu_cfg.get("minimize_window", True)))
        self.emu_vmindex_spin.setValue(_as_int(emu_cfg.get("vmindex", 0), 0, 0, 32, what="emulator.vmindex"))
        self.emu_adb_port_spin.setValue(_as_int(emu_cfg.get("adb_port", 16384), 16384, 1024, 65535, what="emulator.adb_port"))
        self.emu_ready_timeout_spin.setValue(
            _as_int(emu_cfg.get("ready_timeout_sec", 240), 240, 30, 900, what="emulator.ready_timeout_sec")
        )
        u_idx = self.emu_updater_combo.findData(str(emu_cfg.get("updater_mode", "none")))
        self.emu_updater_combo.setCurrentIndex(u_idx if u_idx >= 0 else 0)
        self.emu_main_edit.setText(str(emu_cfg.get("main_exe") or ""))
        self.emu_device_edit.setText(str(emu_cfg.get("device_exe") or ""))
        self.emu_manager_edit.setText(str(emu_cfg.get("manager_exe") or ""))

        rep_cfg = settings.get("repair") or {}
        self.repair_enabled_check.setChecked(bool(rep_cfg.get("enabled", True)))
        self.repair_unsafe_check.setChecked(bool(rep_cfg.get("auto_unsafe", False)))
        self.repair_rounds_spin.setValue(_as_int(rep_cfg.get("max_rounds", 2), 2, 0, 10, what="repair.max_rounds"))
        self.repair_delay_spin.setValue(_as_int(rep_cfg.get("retry_delay_sec", 5), 5, 0, 300, what="repair.retry_delay_sec"))

        notif_cfg = settings.get("notifications") or {}
        self.notify_enabled_check.setChecked(bool(notif_cfg.get("enabled", False)))
        self.notify_toast_check.setChecked(bool(notif_cfg.get("toast", True)))
        self.notify_dedupe_spin.setValue(
            _as_int(notif_cfg.get("dedupe_sec", 30), 30, 0, 3600, what="notifications.dedupe_sec")
        )
        provider = str(notif_cfg.get("provider") or "serverchan")
        self.notify_provider_combo.setEditText(provider)
        params = notif_cfg.get("params") or {}
        try:
            self.notify_params_edit.setPlainText(json.dumps(params, ensure_ascii=False, indent=2))
        except Exception:
            self.notify_params_edit.setPlainText("{}")

        hk_cfg = settings.get("housekeeping") or {}
        self.hk_enabled_check.setChecked(bool(hk_cfg.get("enabled", True)))
        self.hk_log_days_spin.setValue(_as_int(hk_cfg.get("log_days", 14), 14, 1, 365, what="housekeeping.log_days"))
        self.hk_report_days_spin.setValue(_as_int(hk_cfg.get("report_days", 30), 30, 1, 365, what="housekeeping.report_days"))
        self.hk_events_mb_spin.setValue(_as_int(hk_cfg.get("events_max_mb", 50), 50, 5, 1024, what="housekeeping.events_max_mb"))
        self.report_dedupe_spin.setValue(
            _as_int(settings.get("report_dedupe_hours", 20), 20, 0, 168, what="report_dedupe_hours")
        )
        saved_order = list(gui_cfg.get("settings_tab_order") or [])
        if saved_order and set(self._tab_layouts.keys()).issubset(set(saved_order)):
            self.sub_nav.apply_order(saved_order)
        self._refresh_stats()

    # -- 防抖保存公共引擎 -----------------------------------------------------
    def _mutate_settings(self, mutate):
        try:
            settings = config.settings()
            mutate(settings)
            config.save_yaml(config.SETTINGS_YAML, settings)
        except (ValueError, OSError) as exc:
            _LOG.warning("save settings failed: %s", exc)
            self._log("core", "error", "保存设置失败: {0}".format(exc))
            if self.isVisible():
                QMessageBox.warning(self, "保存设置失败", str(exc))
            return None
        self.changed.emit()
        return settings

    def _queue_save(self, key, writer):
        if self._loading:
            return
        for index, (existing, _writer) in enumerate(self._pending_saves):
            if existing == key:
                self._pending_saves[index] = (key, writer)
                break
        else:
            self._pending_saves.append((key, writer))
        self._pending_timer.start()

    def _flush_pending_save(self):
        pending = self._pending_saves
        self._pending_saves = []
        for _key, writer in pending:
            try:
                writer()
            except Exception as exc:
                self._log("core", "error", "保存设置失败: {0}".format(exc))

    def flush_pending(self):
        if self._pending_saves:
            self._pending_timer.stop()
            self._flush_pending_save()

    # -- 各分组保存回调 -------------------------------------------------------
    def _load_appearance(self, settings=None):
        if settings is None:
            settings = config.settings()
        gui_cfg = settings.get("gui") or {}
        theme = themes.normalize_theme(gui_cfg.get("theme"))
        self.theme_seg.setValue(theme if theme in ("dark", "light") else themes.DEFAULT_THEME)

        ui_scale = normalize_ui_scale(gui_cfg.get("ui_scale", 1.0))
        nearest = min(
            (val for val, _lbl in UI_SCALE_SEGMENTS),
            key=lambda v: abs(v - ui_scale),
        )
        self.ui_scale_seg.setValue(nearest)

        self.bg_edit.setText(str(gui_cfg.get("background_image") or ""))
        opacity = _as_int(gui_cfg.get("background_opacity", 100), 100, 0, 100, what="gui.background_opacity")
        self.bg_opacity.blockSignals(True)
        self.bg_opacity.setValue(opacity)
        self.bg_opacity.blockSignals(False)
        self.bg_opacity_val.setText("{0}%".format(opacity))

    def _on_bg_opacity_changed(self, value):
        self.bg_opacity_val.setText("{0}%".format(int(value)))
        self._queue_save("appearance", self._save_appearance)

    def _save_appearance(self, *_):
        if self._loading:
            return
        theme = str(self.theme_seg.value() or themes.DEFAULT_THEME)
        ui_scale = normalize_ui_scale(self.ui_scale_seg.value())
        image = self.bg_edit.text().strip()
        opacity = int(self.bg_opacity.value())

        def mutate(settings):
            gui_cfg = settings.setdefault("gui", {})
            gui_cfg["theme"] = theme
            gui_cfg["ui_scale"] = ui_scale
            gui_cfg["background_image"] = image
            gui_cfg["background_opacity"] = opacity

        if self._mutate_settings(mutate) is None:
            return
        self.theme_changed.emit(theme)
        self.ui_scale_changed.emit(ui_scale)
        self._log(
            "core", "info",
            "外观已保存：主题 {0}，UI 大小 {1}%，背景图 {2}（不透明度 {3}%）".format(
                themes.THEME_LABELS.get(theme, theme), int(round(ui_scale * 100)), image or "无", opacity
            ),
        )

    def _pick_background(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "选择背景图", str(config.ROOT), "图片 (*.png *.jpg *.jpeg *.bmp *.webp)"
        )
        if path:
            self.bg_edit.setText(path)
            self._save_appearance()

    def _clear_background(self):
        self.bg_edit.setText("")
        self._save_appearance()

    def _save_window_gui(self, *_):
        if self._loading:
            return
        run_admin = bool(self.run_as_admin_check.isChecked())
        m2t = bool(self.minimize_to_tray_check.isChecked())
        chain_launch = bool(self.autostart_chain_check.isChecked())
        daily_first_launch = bool(self.autostart_daily_first_check.isChecked())
        widget_on = bool(self.widget_check.isChecked())
        auto_logs = bool(self.auto_open_logs_check.isChecked())

        def mutate(settings):
            gui_cfg = settings.setdefault("gui", {})
            gui_cfg["run_as_admin"] = run_admin
            gui_cfg["minimize_to_tray"] = m2t
            gui_cfg["autostart_chain_on_launch"] = chain_launch
            gui_cfg["autostart_chain_first_launch_daily"] = daily_first_launch
            gui_cfg["widget_enabled"] = widget_on
            gui_cfg["auto_open_running_logs"] = auto_logs

        if self._mutate_settings(mutate) is None:
            return
        self.refresh_daily_launch_status()

    def _save_autostart(self, *_):
        if self._loading:
            return
        enabled = bool(self.autostart_check.isChecked())
        mode = str(self.autostart_mode.currentData() or autostart.MODE_TRAY)
        result = autostart.apply(enabled, mode)
        if not result.get("ok"):
            self._log("core", "error", "开机启动设置失败: {0}".format(result.get("error", "")))
        else:
            self._log(
                "core", "info",
                "开机启动 {0}（{1}）".format("已启用" if enabled else "已关闭", autostart.MODE_LABELS.get(mode, mode)),
            )

        def mutate(settings):
            idle_cfg = settings.setdefault("idle", {})
            idle_cfg["autostart"] = enabled
            idle_cfg["autostart_mode"] = mode

        self._mutate_settings(mutate)
        self._refresh_autostart_hint()

    def _save_schedule(self, *_):
        if self._loading:
            return
        enabled = bool(self.sched_enabled_check.isChecked())
        when = self.sched_time_edit.time().toString("HH:mm")
        days = [k for k, _lbl in WEEK_DAYS if self.sched_day_checks[k].isChecked()]
        prof = str(self.sched_profile_combo.currentData() or "").strip()
        prof_label = self.sched_profile_combo.currentText() or "跟随当前选定顺序"

        def mutate(settings):
            sched = settings.setdefault("schedule", {})
            sched["enabled"] = enabled
            sched["time"] = when
            sched["days"] = days
            sched["profile"] = prof

        if self._mutate_settings(mutate) is None:
            return
        self._log(
            "core",
            "info",
            "定时启动: {0} {1}（{2}天，顺序：{3}）".format("开" if enabled else "关", when, len(days), prof_label),
        )

    def _save_idle(self, *_):
        if self._loading:
            return
        enabled = bool(self.idle_check.isChecked())
        minutes = int(self.idle_minutes.value())
        prompt_sec = int(self.idle_prompt.value())
        cooldown = int(self.idle_cooldown.value())
        skip_done = bool(self.idle_skip_check.isChecked())
        prof = str(self.idle_profile_combo.currentData() or "").strip()
        prof_label = self.idle_profile_combo.currentText() or "跟随当前选定顺序"

        def mutate(settings):
            idle_cfg = settings.setdefault("idle", {})
            idle_cfg["enabled"] = enabled
            idle_cfg["minutes"] = minutes
            idle_cfg["prompt_sec"] = prompt_sec
            idle_cfg["cooldown_min"] = cooldown
            idle_cfg["skip_if_completed_today"] = skip_done
            idle_cfg["profile"] = prof

        if self._mutate_settings(mutate) is None:
            return
        self._refresh_idle_hint()
        self._log(
            "core", "info",
            "空闲自动挂机 {0}：{1} 分钟无操作，提示 {2} 秒，冷却 {3} 分钟（顺序：{4}）".format(
                "开" if enabled else "关", minutes, prompt_sec, cooldown, prof_label
            ),
        )

    def _save_chain_policy(self, *_):
        if self._loading:
            return
        cont = bool(self.chain_continue_check.isChecked())
        retry_end = bool(self.chain_retry_end_check.isChecked())
        max_att = int(self.chain_max_attempts.value())
        hang_sec = int(self.hang_timeout_spin.value())
        input_guard = bool(self.input_guard_check.isChecked())
        input_timeout = int(self.input_timeout_spin.value())

        def mutate(settings):
            chain = settings.setdefault("chain", {})
            chain["continue_on_failure"] = cont
            chain["retry_failed_at_end"] = retry_end
            chain["max_attempts_per_project"] = max_att
            settings["hang_timeout_sec"] = hang_sec
            mon = settings.setdefault("monitor", {})
            mon["input_guard"] = input_guard
            mon["input_timeout_sec"] = input_timeout

        self._mutate_settings(mutate)

    def _save_post_action(self, *_):
        if self._loading:
            return
        action = self.post_combo.currentData() or "none"
        delay = int(self.post_delay.value())

        def mutate(settings):
            post = settings.setdefault("post_actions", {})
            post["after_all"] = action
            post["delay_sec"] = delay

        if self._mutate_settings(mutate) is None:
            return
        self._log("core", "info", "结束后操作: {0}（延迟 {1} 秒）".format(action, delay))

    def _save_pre_run(self, *_):
        if self._loading:
            return
        enabled = bool(self.pre_run_enabled_check.isChecked())
        at_startup = bool(self.pre_run_startup_check.isChecked())
        upd_proj = bool(self.pre_run_projects_check.isChecked())
        upd_emu = bool(self.pre_run_emulator_check.isChecked())
        conc = int(self.pre_run_concurrency.value())

        def mutate(settings):
            pre = settings.setdefault("pre_run", {})
            pre["enabled"] = enabled
            pre["at_startup"] = at_startup
            pre["update_projects"] = upd_proj
            pre["update_emulator"] = upd_emu
            pre["update_concurrency"] = conc

        self._mutate_settings(mutate)

    def _save_emulator(self, *_):
        if self._loading:
            return
        enabled = bool(self.emu_enabled_check.isChecked())
        manage = bool(self.emu_manage_check.isChecked())
        close_after = bool(self.emu_close_after_check.isChecked())
        minimize = bool(self.emu_minimize_check.isChecked())
        vmindex = int(self.emu_vmindex_spin.value())
        adb_port = int(self.emu_adb_port_spin.value())
        ready_sec = int(self.emu_ready_timeout_spin.value())
        upd_mode = str(self.emu_updater_combo.currentData() or "none")
        main_exe = self.emu_main_edit.text().strip()
        dev_exe = self.emu_device_edit.text().strip()
        mgr_exe = self.emu_manager_edit.text().strip()

        def mutate(settings):
            emu = settings.setdefault("pre_run", {}).setdefault("emulator", {})
            emu["enabled"] = enabled
            emu["manage"] = manage
            emu["close_after_run"] = close_after
            emu["minimize_window"] = minimize
            emu["vmindex"] = vmindex
            emu["adb_port"] = adb_port
            emu["ready_timeout_sec"] = ready_sec
            emu["updater_mode"] = upd_mode
            emu["main_exe"] = main_exe
            emu["device_exe"] = dev_exe
            emu["manager_exe"] = mgr_exe

        self._mutate_settings(mutate)

    def _save_repair(self, *_):
        if self._loading:
            return
        enabled = bool(self.repair_enabled_check.isChecked())
        unsafe = bool(self.repair_unsafe_check.isChecked())
        rounds = int(self.repair_rounds_spin.value())
        delay = int(self.repair_delay_spin.value())

        def mutate(settings):
            rep = settings.setdefault("repair", {})
            rep["enabled"] = enabled
            rep["auto_unsafe"] = unsafe
            rep["max_rounds"] = rounds
            rep["retry_delay_sec"] = delay

        self._mutate_settings(mutate)

    def _save_notifications(self, *_):
        if self._loading:
            return
        enabled = bool(self.notify_enabled_check.isChecked())
        toast = bool(self.notify_toast_check.isChecked())
        dedupe = int(self.notify_dedupe_spin.value())
        provider = self.notify_provider_combo.currentText().strip()

        def mutate(settings):
            n = settings.setdefault("notifications", {})
            n["enabled"] = enabled
            n["toast"] = toast
            n["dedupe_sec"] = dedupe
            n["provider"] = provider

        self._mutate_settings(mutate)

    def _save_notify_params(self):
        raw = self.notify_params_edit.toPlainText().strip() or "{}"
        try:
            parsed = json.loads(raw)
        except Exception as exc:
            self.notify_status_label.setText("JSON 格式错误: {0}".format(exc))
            return False
        if not isinstance(parsed, dict):
            self.notify_status_label.setText("推送参数必须是 JSON 对象（{...}）")
            return False

        def mutate(settings):
            n = settings.setdefault("notifications", {})
            n["enabled"] = bool(self.notify_enabled_check.isChecked())
            n["toast"] = bool(self.notify_toast_check.isChecked())
            n["dedupe_sec"] = int(self.notify_dedupe_spin.value())
            n["provider"] = self.notify_provider_combo.currentText().strip()
            n["params"] = parsed

        if self._mutate_settings(mutate) is None:
            self.notify_status_label.setText("保存推送参数失败，请检查配置文件")
            return False
        self.notify_status_label.setText("推送参数已保存")
        self._log("core", "info", "通知推送参数已保存")
        return True

    def _on_notify_test_clicked(self):
        if not self._save_notify_params():
            return
        self.notify_test_btn.setEnabled(False)
        self.notify_status_label.setText("正在发送测试通知…")

        def worker():
            try:
                from afk_core import notify
                from afk_core.events import EventBus

                bus = self._bus or EventBus()
                cfg = config.settings()
                # 测试按钮即点即测，临时允许 enabled=True 发送一次
                test_cfg = dict(cfg)
                notif = dict(cfg.get("notifications") or {})
                notif["enabled"] = True
                test_cfg["notifications"] = notif
                sent = notify.Notifier(bus, test_cfg).send(
                    "Game-AFK-OneDragon 测试通知", "这是一条来自设置页的测试推送"
                )
                msg = "测试通知已发送" if sent else "未启用 Toast 且未配置有效推送通道"
                self._notify_test_done.emit(bool(sent), msg)
            except Exception as exc:
                self._notify_test_done.emit(False, "发送失败: {0}".format(exc))

        threading.Thread(target=worker, daemon=True, name="afk-notify-test").start()

    def _on_notify_test_done(self, ok, msg):
        self.notify_test_btn.setEnabled(True)
        self.notify_status_label.setText(msg)
        self._log("core", "info" if ok else "warn", msg)

    def _save_housekeeping(self, *_):
        if self._loading:
            return
        enabled = bool(self.hk_enabled_check.isChecked())
        log_days = int(self.hk_log_days_spin.value())
        rep_days = int(self.hk_report_days_spin.value())
        events_mb = int(self.hk_events_mb_spin.value())
        dedupe_h = int(self.report_dedupe_spin.value())

        def mutate(settings):
            hk = settings.setdefault("housekeeping", {})
            hk["enabled"] = enabled
            hk["log_days"] = log_days
            hk["report_days"] = rep_days
            hk["events_max_mb"] = events_mb
            settings["report_dedupe_hours"] = dedupe_h

        self._mutate_settings(mutate)

    def _on_cleanup_now_clicked(self):
        self.cleanup_now_btn.setEnabled(False)
        self.maint_status_label.setText("正在清理过期日志与报告…")

        def worker():
            try:
                from afk_core import housekeeping

                cfg = config.settings()
                # 手动立即清理不受 housekeeping.enabled=false 限制
                run_cfg = dict(cfg)
                hk = dict(cfg.get("housekeeping") or {})
                hk["enabled"] = True
                run_cfg["housekeeping"] = hk
                res = housekeeping.cleanup_logs(self._bus, run_cfg) or {}
                self._cleanup_done.emit(
                    "清理完成：移除过期日志/报告 {0} 项".format(res.get("removed", 0))
                )
            except Exception as exc:
                self._cleanup_done.emit("清理失败: {0}".format(exc))

        threading.Thread(target=worker, daemon=True, name="afk-cleanup-now").start()

    def _on_cleanup_done(self, msg):
        self.cleanup_now_btn.setEnabled(True)
        self.maint_status_label.setText(msg)
        self._log("core", "info", msg)

    @staticmethod
    def _format_duration_sec(sec):
        val = max(0.0, float(sec or 0.0))
        if val >= 3600:
            h = int(val // 3600)
            m = int((val % 3600) // 60)
            s = int(round(val % 60))
            return "{0}h {1}m {2}s".format(h, m, s)
        if val >= 60:
            m = int(val // 60)
            s = val % 60
            return "{0}m {1:.1f}s".format(m, s)
        return "{0:.1f}s".format(val)

    def _refresh_stats(self):
        status_map = {
            "success": ("成功", "success"),
            "success_unverified": ("完成(未校验)", "success_unverified"),
            "failed": ("失败", "failed"),
            "hang": ("卡死", "hang"),
            "stopped": ("已停止", "stopped"),
            "running": ("运行中", "running"),
        }
        try:
            stats = report.duration_stats()
        except Exception as exc:
            self.stats_table.setRowCount(0)
            self.stats_table.hide()
            self.stats_empty_label.setText("读取统计失败：{0}".format(exc))
            self.stats_empty_label.show()
            return
        if not stats:
            self.stats_table.setRowCount(0)
            self.stats_table.hide()
            self.stats_empty_label.setText("暂无历史运行记录（logs/durations.jsonl 为空）。")
            self.stats_empty_label.show()
            return
        self.stats_empty_label.hide()
        self.stats_table.show()
        projects = (config.registry().get("projects") or {})
        theme_name = current_theme()
        self.stats_table.setRowCount(len(stats))
        for row_idx, (proj, info) in enumerate(stats.items()):
            spec = projects.get(proj) or {}
            disp = project_ops.project_nav_name(proj, spec) if spec else proj
            raw_status = str(info.get("last_status") or "")
            st_label, st_key = status_map.get(raw_status, (raw_status or "-", "pending"))
            cells = [
                (disp, Qt.AlignLeft | Qt.AlignVCenter, proj if disp != proj else ""),
                (str(info.get("runs", 0)), Qt.AlignCenter, ""),
                (self._format_duration_sec(info.get("avg_sec", 0)), Qt.AlignRight | Qt.AlignVCenter, "{0:.1f}s".format(float(info.get("avg_sec", 0)))),
                (self._format_duration_sec(info.get("max_sec", 0)), Qt.AlignRight | Qt.AlignVCenter, "{0:.1f}s".format(float(info.get("max_sec", 0)))),
                (self._format_duration_sec(info.get("last_sec", 0)), Qt.AlignRight | Qt.AlignVCenter, "{0:.1f}s".format(float(info.get("last_sec", 0)))),
                (st_label, Qt.AlignCenter, raw_status),
            ]
            for col_idx, (text, align, tip) in enumerate(cells):
                item = QTableWidgetItem(text)
                item.setTextAlignment(int(align))
                if tip:
                    item.setToolTip(tip)
                if col_idx == 5:
                    item.setForeground(QColor(themes.status_color(theme_name, st_key)))
                self.stats_table.setItem(row_idx, col_idx, item)
        row_h = self.stats_table.verticalHeader().defaultSectionSize()
        hdr_h = max(30, self.stats_table.horizontalHeader().sizeHint().height())
        desired_h = min(scaled_px(360, minimum=260), max(scaled_px(160, minimum=130), hdr_h + row_h * len(stats) + 12))
        self.stats_table.setMinimumHeight(desired_h)
        self.stats_table.setMaximumHeight(scaled_px(420, minimum=320))

    # -- 状态提示与外部重载 ---------------------------------------------------
    def refresh_daily_launch_status(self):
        wrap = getattr(self, "_daily_launch_status_wrap", None)
        lbl = getattr(self, "daily_launch_status_label", None)
        btn = getattr(self, "clear_daily_launch_btn", None)
        if wrap is None or lbl is None or btn is None:
            return
        try:
            info = daily_launch.status_info()
            triggered = bool(info.get("triggered_today"))
            daily_on = bool(self.autostart_daily_first_check.isChecked())
            always_on = bool(self.autostart_chain_check.isChecked())
            wrap.setVisible(daily_on or triggered)
            if triggered:
                text = "今日首次启动自动运行：已触发（{0}），今日再次启动不再重复运行".format(
                    info.get("last_date") or info.get("today") or ""
                )
            else:
                text = "今日首次启动自动运行：今日尚未触发（下次启动将自动运行）"
            if daily_on and always_on:
                text += "；当前已开启「启动后自动开始一键挂机」，每次启动均会运行"
            lbl.setText(text)
            btn.setEnabled(triggered)
        except Exception as exc:
            wrap.setVisible(True)
            lbl.setText("今日首次启动状态：读取失败 {0}".format(exc))
            btn.setEnabled(False)

    def _clear_daily_launch(self):
        try:
            if daily_launch.clear():
                self._log("core", "info", "已重置今日首次启动自动运行记录，下次启动将再次自动运行")
            else:
                self._log("core", "warn", "重置今日首次启动自动运行记录失败")
        except Exception as exc:
            self._log("core", "error", "重置今日首次启动自动运行记录失败: {0}".format(exc))
        self.refresh_daily_launch_status()

    def _refresh_completion_label(self):
        try:
            from afk_core import completion

            info = completion.completion_info()
            if info.get("completed_today"):
                self.completion_label.setText("今日状态：已完成（空闲时不再自动执行）")
                self.clear_completion_btn.setEnabled(True)
            else:
                self.completion_label.setText("今日状态：未完成")
                self.clear_completion_btn.setEnabled(False)
        except Exception as exc:
            self.completion_label.setText("今日状态：读取失败 {0}".format(exc))

    def _clear_completion(self):
        try:
            from afk_core import completion

            completion.clear()
            self._log("core", "info", "已清除今日完成标记，空闲时会再次自动挂机")
        except Exception as exc:
            self._log("core", "error", "清除今日完成标记失败: {0}".format(exc))
        self._refresh_completion_label()

    def _refresh_idle_hint(self):
        try:
            from afk_core import idle as idle_mod

            support = "支持" if idle_mod.supported() else "当前系统不支持空闲检测"
            self.idle_hint.setText(
                "空闲检测：{0}；阈值最小 60 秒。保存后立即生效，无需重启。".format(support)
            )
        except Exception as exc:
            self.idle_hint.setText("空闲检测不可用: {0}".format(exc))

    def _refresh_autostart_hint(self, info=None):
        if info is None:
            info = autostart.status()
        enabled = bool(info.get("enabled")) and bool(info.get("supported"))
        self._autostart_mode_wrap.setVisible(bool(self.autostart_check.isChecked()))
        run_key = str(info.get("run_key") or "")
        cmd = str(info.get("command") or "")
        theme = current_theme()
        if not info.get("supported"):
            self.autostart_hint.set_state("当前系统不支持开机启动", themes.status_color(theme, "pending"))
            self.autostart_hint.setToolTip("")
            return
        if enabled:
            mode = str(info.get("mode") or self.autostart_mode.currentData() or autostart.MODE_TRAY)
            mode_lbl = autostart.MODE_LABELS.get(mode, mode)
            self.autostart_hint.set_state(
                "已启用 · {0}".format(mode_lbl), themes.status_color(theme, "success")
            )
            self.autostart_hint.setToolTip("注册表位置：{0}\n启动命令：{1}".format(run_key, cmd))
        else:
            self.autostart_hint.set_state("未启用", themes.status_color(theme, "pending"))
            self.autostart_hint.setToolTip("启用后将写入注册表：{0}".format(run_key) if run_key else "")

    def _reports_dir_mtime(self):
        try:
            return config.REPORTS_DIR.stat().st_mtime_ns
        except OSError:
            return None

    def refresh_reports(self):
        """扫描 logs/reports 目录并刷新错误报告列表。"""
        lst = getattr(self, "report_list", None)
        if lst is None:
            return
        selected = None
        current = lst.currentItem()
        if current is not None:
            selected = current.data(Qt.UserRole)
        reports = report.list_reports(limit=200)
        lst.setUpdatesEnabled(False)
        try:
            lst.clear()
            for item in reports:
                entry = "{0}  [{1}] {2}".format(
                    item["name"], item.get("project", ""), item.get("reason", "")
                )
                list_item = QListWidgetItem(entry)
                list_item.setData(Qt.UserRole, item["dir"])
                lst.addItem(list_item)
            self._reports_loaded = True
            self._reports_mtime = self._reports_dir_mtime()
            if lst.count() == 0:
                placeholder = QListWidgetItem("（还没有错误报告：项目异常退出时才会生成）")
                placeholder.setFlags(Qt.NoItemFlags)
                placeholder.setData(Qt.UserRole, None)
                lst.addItem(placeholder)
            elif selected:
                for row in range(lst.count()):
                    if lst.item(row).data(Qt.UserRole) == selected:
                        lst.setCurrentRow(row)
                        break
        finally:
            lst.setUpdatesEnabled(True)

    def maybe_refresh_reports(self):
        if getattr(self, "_reports_loaded", False) and self._reports_mtime == self._reports_dir_mtime():
            return
        self.refresh_reports()

    def open_selected_report(self):
        lst = getattr(self, "report_list", None)
        if lst is None:
            return
        item = lst.currentItem()
        if item is None:
            return
        path = item.data(Qt.UserRole)
        if path:
            self.open_path_requested.emit(Path(path))

    def reload_from_disk(self):
        """只读一次 settings.yaml 刷新全部分组控件。"""
        self.flush_pending()
        self._loading = True
        try:
            settings = config.settings()
            self._settings_snapshot = settings
            self._populate_from_settings(settings)
            if self.sub_nav.current_key() == "logs":
                self.maybe_refresh_reports()
            advanced = self.advanced
            if advanced is not None:
                advanced.sync_settings_editor()
        finally:
            self._loading = False
