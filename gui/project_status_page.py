"""项目配置页：顶部项目标签导航 + 安装支持项目 + 单项目环境检测/重装/删除/界面入口/参数编辑。"""

import copy
import html
import os
import re
import shlex
import shutil
import subprocess
import threading
from pathlib import Path

from PySide6.QtCore import QEvent, Qt, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QFont, QFontMetrics, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from afk_core import config, doctor, project_ops
from gui import icons, themes
from gui.modern import (
    AccentBar,
    AnimatedButton,
    ElidedLabel,
    HoverGlowCard,
    SubNavBar,
    current_theme,
    current_ui_scale,
    enable_smooth_scroll,
    scaled_px,
    set_label_color,
)

# 这些键不重复展示：display_name 已经在标题上、args 太长单独一行、
# 其余的 patterns/env/gui 之类属于实现细节，注册表页里能看到全文。
HIDDEN_KEYS = {
    "display_name",
    "base",
    "enabled",
    "args",
    "success_patterns",
    "error_patterns",
    "links",
    "sync_files",
    "env",
    "gui",
    "reserved",
}

# 参数名给人看的中文标签；没有的就直接用键名。
KEY_LABELS = {
    "launch_type": "启动方式",
    "path": "目录",
    "python": "解释器",
    "exe": "可执行文件",
    "config_dir": "配置目录",
    "config_name": "配置文件",
    "instance": "实例",
    "retry": "重试次数",
    "hang_timeout": "卡死超时(秒)",
    "require_admin": "需要管理员",
    "require_finish": "要求完成标记",
    "min_runtime_sec": "最短运行(秒)",
    "repo": "仓库",
    "version": "版本",
    "description": "说明",
    "extra_pythonpath": "额外 PYTHONPATH",
    "finish_patterns": "完成标记",
    "warn_patterns": "告警标记",
    "log_files": "外部日志",
    "manage_emulator": "接管模拟器",
    "report_on_warn": "告警即算失败",
    "stop_on_error": "出错就停止",
    "stop_on_error_delay_sec": "出错停止延迟(秒)",
    "stop_on_finish": "完成后停止进程",
    "update_submodules": "更新子模块",
    "update_hooks": "更新步骤",
    "window_absent_sec": "窗口消失(秒)",
    "window_finish": "等窗口结束",
    "window_keywords": "窗口标题",
}


def read_version(project_dir):
    """读子项目的 git 版本号（describe 优先，退化到短 hash）。"""
    path = Path(project_dir)
    if not path.is_dir():
        return ""
    for args in (
        ["git", "describe", "--tags", "--always", "--dirty"],
        ["git", "rev-parse", "--short", "HEAD"],
    ):
        try:
            out = subprocess.run(
                args,
                cwd=str(path),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=4,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, subprocess.SubprocessError):
            return ""
        text = (out.stdout or "").strip()
        if out.returncode == 0 and text:
            return text
    return ""


def _dot_icon(color, size=10):
    pix = QPixmap(size, size)
    pix.fill(Qt.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setPen(Qt.NoPen)
    painter.setBrush(QColor(color))
    painter.drawEllipse(1, 1, size - 2, size - 2)
    painter.end()
    return QIcon(pix)


def _repo_url(repo):
    text = str(repo or "").strip()
    if not text:
        return ""
    if text.startswith("http"):
        return text
    return "https://github.com/" + text.strip("/")


def _format_launch_args(args):
    """把启动参数列表拼成适合单行编辑的字符串（保留占位符与 Windows 反斜杠）。"""
    parts = []
    for item in args or []:
        text = str(item)
        if not text or any(ch.isspace() for ch in text):
            escaped = text.replace('"', '\\"')
            parts.append('"{0}"'.format(escaped))
        else:
            parts.append(text)
    return " ".join(parts)


def _parse_launch_args(raw_text):
    """用非 POSIX 分词解析单行启动参数，不吞掉 Windows 反斜杠。"""
    text = str(raw_text or "").strip()
    if not text:
        return []
    tokens = shlex.split(text, posix=False)
    cleaned = []
    for tok in tokens:
        if len(tok) >= 2 and tok[0] == tok[-1] and tok[0] in ('"', "'"):
            cleaned.append(tok[1:-1])
        else:
            cleaned.append(tok)
    return cleaned


def _rel_or_abs(path_str, base_dir):
    """若路径位于 base_dir 内则返回相对路径，否则保留用户输入的路径。"""
    text = str(path_str or "").strip()
    if not text:
        return ""
    norm = text.replace("\\", "/") if os.name != "nt" and ":" not in text else text
    p = Path(norm)
    if not p.is_absolute() or not base_dir:
        return text
    try:
        return str(p.resolve().relative_to(Path(base_dir).resolve()))
    except (OSError, ValueError):
        return text


_DOCTOR_LINE_RE = re.compile(r"^\[(ok|warn|fail)\s*\]\s+(\S+)(?:\s+(.*))?$", re.I)


def _classify_log_line(line):
    """按内容语义识别项目配置页日志行类别：'ok' / 'warn' / 'fail' / 'info' / 'plain'。"""
    text = str(line or "").strip()
    low = text.lower()
    if not text:
        return "plain"
    if (
        text.startswith("[失败]")
        or text.startswith("[fail")
        or "traceback" in low
        or "fatal" in low
        or "失败" in text
        or "错误" in text
        or re.search(r"\berror\b", low)
    ):
        return "fail"
    if (
        text.startswith("[warn")
        or "告警" in text
        or "警告" in text
        or "跳过" in text
        or "已是最新版本" in text
        or "无需更新" in text
    ):
        return "warn"
    if (
        text.startswith("[完成]")
        or text.startswith("[ok")
        or "已更新至最新" in text
        or "安装完成" in text
        or "已应用" in text
        or "passed" in low
        or re.search(r"\bsuccess\b", low)
    ):
        return "ok"
    if (
        text.startswith(("开始", "正在", "步骤：", "git clone", "uv sync", "运行构建"))
        or "Checking" in text
    ):
        return "info"
    return "plain"


def _format_log_html(line, theme=None):
    """把项目配置页单行输出渲染为适配当前主题的彩色 HTML。"""
    text = str(line or "")
    norm = themes.normalize_theme(theme or current_theme())
    status_pal = themes.STATUS_PALETTE.get(norm, themes.STATUS_PALETTE[themes.DEFAULT_THEME])
    tok = themes.resolve(norm)

    m = _DOCTOR_LINE_RE.match(text.strip())
    if m:
        kind = m.group(1).lower()
        name = m.group(2)
        detail = (m.group(3) or "").strip()
        color_key = {"ok": "success", "warn": "log_warn", "fail": "log_error"}.get(kind, "pending")
        tag_col = status_pal[color_key]
        detail_col = status_pal["log_error"] if kind == "fail" else (status_pal["log_warn"] if kind == "warn" else tok["text"])
        tag_html = '<span style="color:{0};font-weight:700;">[{1}]</span>'.format(
            tag_col, html.escape(kind.ljust(4))
        )
        name_html = '<span style="color:{0};font-weight:700;">{1}</span>'.format(
            tok["text_strong"], html.escape(name)
        )
        detail_html = (
            ' <span style="color:{0};">{1}</span>'.format(detail_col, html.escape(detail))
            if detail
            else ""
        )
        return tag_html + " " + name_html + detail_html

    level = _classify_log_line(text)
    escaped = html.escape(text)
    if level == "ok":
        return '<span style="color:{0};font-weight:700;">{1}</span>'.format(status_pal["success"], escaped)
    if level == "warn":
        return '<span style="color:{0};font-weight:600;">{1}</span>'.format(status_pal["log_warn"], escaped)
    if level == "fail":
        return '<span style="color:{0};font-weight:700;">{1}</span>'.format(status_pal["log_error"], escaped)
    if level == "info":
        return '<span style="color:{0};font-weight:600;">{1}</span>'.format(status_pal["running"], escaped)
    return '<span style="color:{0};">{1}</span>'.format(tok["text_control"], escaped)


class _ProjectBlock(QFrame):
    """一个项目的汇总块（兼容保留）。"""

    def __init__(self, key, spec, color, parent=None):
        super().__init__(parent)
        self.key = key
        self.spec = spec or {}
        self.setObjectName("card")
        self._caps = []
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)

        head = QHBoxLayout()
        head.setSpacing(10)
        bar = AccentBar(color, radius=2.0, parent=self)
        bar.setFixedSize(scaled_px(4, minimum=3), scaled_px(18, minimum=14))
        head.addWidget(bar)
        name = str(self.spec.get("display_name", key))
        title = ElidedLabel(name, min_width=80, max_hint_width=520)
        title.setObjectName("sectionTitleCard")
        title.setToolTip(name)
        head.addWidget(title, 1)
        self.state_label = QLabel("")
        self.state_label.setObjectName("hintLabel")
        self.state_label.setMinimumWidth(48)
        head.addWidget(self.state_label)
        self.repo_btn = AnimatedButton("打开仓库", variant="mini")
        self.repo_btn.setIcon(icons.make("file", themes.icon_color(current_theme(), subtle=True), 12))
        self.repo_btn.clicked.connect(self._open_repo)
        head.addWidget(self.repo_btn)
        layout.addLayout(head)
        self.repo_btn.setVisible(bool(self.spec.get("repo")))

        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(5)
        grid.setColumnStretch(1, 1)
        layout.addLayout(grid)
        self.grid = grid
        self._rows = 0

        args = self.spec.get("args") or []
        if args:
            self._add_row("启动参数", " ".join(str(a) for a in args))
        for key_name, value in self.spec.items():
            if key_name in HIDDEN_KEYS:
                continue
            label = KEY_LABELS.get(key_name, key_name)
            self._add_row(label, self._format(value, key_name))
        if not hasattr(self, "_version_label"):
            self._add_row(KEY_LABELS["version"], "未知")

    @staticmethod
    def _format(value, key_name=""):
        if isinstance(value, bool):
            return "是" if value else "否"
        if isinstance(value, (list, tuple)):
            labels = [
                str(item.get("label") or item.get("type") or "")
                for item in value
                if isinstance(item, dict)
            ]
            if labels and len(labels) == len(value):
                return " → ".join(labels)
            return ", ".join(str(v) for v in value)
        if isinstance(value, dict):
            return " / ".join("{0}: {1}".format(k, v) for k, v in value.items())
        return str(value)

    def _add_row(self, label, value):
        cap = QLabel(label)
        cap.setObjectName("hintLabel")
        cap.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        text = ElidedLabel(str(value), min_width=60, max_hint_width=760)
        text.setObjectName("cardDetail")
        text.setToolTip(str(value))
        self.grid.addWidget(cap, self._rows, 0)
        self.grid.addWidget(text, self._rows, 1)
        self._rows += 1
        self._caps.append(cap)
        if label == KEY_LABELS["version"]:
            self._version_label = text

    def set_version(self, text):
        if not hasattr(self, "_version_label"):
            return
        if not text:
            if self._version_label.text() not in ("", "未知"):
                return
            text = "未知"
        self._version_label.setText(text)
        self._version_label.setToolTip(text)

    def align_caps(self, width):
        width = int(width)
        if width <= 0:
            return
        for cap in self._caps:
            cap.setFixedWidth(width)

    def cap_width_hint(self):
        if not self._caps:
            return 0
        font = self._caps[0].font()
        fm = QFontMetrics(font)
        return max(fm.horizontalAdvance(cap.text()) for cap in self._caps)

    def set_state(self, enabled):
        self.state_label.setText("已启用" if enabled else "已禁用")

    def _open_repo(self):
        url = _repo_url(self.spec.get("repo"))
        if url:
            QDesktopServices.openUrl(QUrl(url))


class _MultiInstallDialog(QDialog):
    """已安装项目再次安装确认框：支持提示确认与自定义项目文件夹名称（默认 原名称(n)）。"""

    def __init__(self, template_key, display_short, installed_count, default_folder, existing_names, parent=None):
        super().__init__(parent)
        self.setWindowTitle("再次安装确认")
        self.setModal(True)
        self.setMinimumWidth(460)
        self._existing = {str(k).strip().lower() for k in (existing_names or ()) if str(k).strip()}

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(12)

        msg = QLabel(
            "「{0}」当前已安装（已存在 {1} 个副本），确定要再次安装一个独立副本吗？\n"
            "新副本将保存到下方指定的项目文件夹，并拥有独立的配置目录。".format(
                display_short, max(1, int(installed_count))
            )
        )
        msg.setWordWrap(True)
        root.addWidget(msg)

        row = QHBoxLayout()
        row.setSpacing(10)
        cap = QLabel("项目文件夹名称")
        cap.setObjectName("projectMetaKey")
        self.folder_edit = QLineEdit(str(default_folder))
        self.folder_edit.setPlaceholderText("例如 {0}(2)".format(template_key))
        self.folder_edit.textChanged.connect(self._validate)
        row.addWidget(cap)
        row.addWidget(self.folder_edit, 1)
        root.addLayout(row)

        self.hint_label = QLabel("")
        self.hint_label.setObjectName("hintLabel")
        self.hint_label.setWordWrap(True)
        root.addWidget(self.hint_label)

        btns = QHBoxLayout()
        btns.addStretch(1)
        self.cancel_btn = AnimatedButton("取消")
        self.cancel_btn.clicked.connect(self.reject)
        self.confirm_btn = AnimatedButton("确认安装", variant="primary")
        self.confirm_btn.setObjectName("primary")
        self.confirm_btn.clicked.connect(self.accept)
        btns.addWidget(self.cancel_btn)
        btns.addWidget(self.confirm_btn)
        root.addLayout(btns)

        self._validate()
        self.folder_edit.selectAll()
        self.folder_edit.setFocus()

    def folder_name(self):
        return self.folder_edit.text().strip()

    def _validate(self):
        ok, clean, err = project_ops.validate_folder_name(self.folder_edit.text())
        if ok and clean.lower() in self._existing:
            ok, err = False, "名称或目录「{0}」已被其他已注册项目占用，请更换".format(clean)
        elif ok:
            target = config.ROOT / clean
            if target.exists():
                try:
                    non_empty = any(target.iterdir())
                except OSError:
                    non_empty = True
                if non_empty:
                    ok, err = False, "目录「{0}」已存在且非空，请指定其他文件夹名称".format(clean)
        self.confirm_btn.setEnabled(ok)
        if ok:
            self.hint_label.setText(
                "将克隆到 {0}，配置目录 configs\\{1}".format(config.ROOT / clean, clean)
            )
            set_label_color(self.hint_label, None)
        else:
            self.hint_label.setText(err)
            set_label_color(self.hint_label, themes.status_color(current_theme(), "failed"))


class ProjectConfigPage(QWidget):
    """项目配置页：顶部项目标签栏 + 安装支持项目 + 详情操作与参数编辑。"""

    version_ready = Signal(str, str)
    projects_changed = Signal()
    open_gui_requested = Signal(str)
    open_path_requested = Signal(object)
    _op_line = Signal(str)
    _op_done = Signal(str, bool, str)
    _doctor_ready = Signal(str, list)

    def __init__(self, registry_getter=None, color_getter=None, log_fn=None, bus=None, parent=None):
        super().__init__(parent)
        self._registry_getter = registry_getter or config.registry
        self._color_getter = color_getter or (
            lambda key: themes.project_fallback_color(current_theme(), key)
        )
        self._log = log_fn or (lambda *a, **k: None)
        self._bus = bus

        self._version_cache = {}
        self._scan_pending = []
        self._scan_lock = threading.Lock()
        self._scan_inflight = set()
        self._version_thread = None

        self._current_key = ""
        self._op_busy = False
        self._loading_form = False
        self._rendered_snapshot = None
        self._output_lines = []

        self.version_ready.connect(self._apply_version)
        self._op_line.connect(self._append_op_line)
        self._op_done.connect(self._on_op_done)
        self._doctor_ready.connect(self._render_project_doctor)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 12, 14, 10)
        outer.setSpacing(10)

        self._build_top_bar(outer)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        enable_smooth_scroll(scroll)
        inner = QWidget()
        inner.setObjectName("central")
        body = QVBoxLayout(inner)
        body.setContentsMargins(2, 2, 6, 8)
        body.setSpacing(12)

        self._empty_label = QLabel("当前没有已注册项目，可在右上角下拉框选择并安装支持的项目。")
        self._empty_label.setObjectName("pagePlaceholder")
        self._empty_label.setAlignment(Qt.AlignCenter)
        body.addWidget(self._empty_label)

        self._build_hero_card(body)
        self._build_meta_card(body)
        self._build_output_card(body)

        body.addStretch(1)
        scroll.setWidget(inner)
        self._scroll = scroll
        outer.addWidget(scroll, 1)

        self.reload()

    def _build_top_bar(self, outer):
        """顶部项目子导航栏 + 右侧安装控制区。"""
        self.sub_nav = SubNavBar(editable=True)
        self.sub_nav.current_changed.connect(self.select_project)
        self.sub_nav.order_changed.connect(self._save_tab_order)
        self.sub_nav.tab_renamed.connect(self._on_nav_name_renamed)

        self.install_combo = QComboBox()
        self.install_combo.setMinimumWidth(scaled_px(190, minimum=150))
        self.install_combo.setToolTip("选择要安装的受支持项目")
        self.install_combo.currentIndexChanged.connect(lambda *_: self._sync_install_button())

        self.install_btn = AnimatedButton("安装项目", variant="primary")
        self.install_btn.setObjectName("primary")
        self.install_btn.clicked.connect(self._on_install_clicked)

        self.sub_nav.add_trailing(self.install_combo)
        self.sub_nav.add_trailing(self.install_btn)
        outer.addWidget(self.sub_nav)

    def _build_hero_card(self, body):
        """Card 1: 概览信息与快捷操作按钮。"""
        self.hero_card = HoverGlowCard()
        self.hero_card.setObjectName("card")
        hero_layout = QVBoxLayout(self.hero_card)
        hero_layout.setContentsMargins(18, 14, 18, 14)
        hero_layout.setSpacing(10)

        hero_top = QHBoxLayout()
        hero_top.setSpacing(10)
        self.accent_bar = AccentBar(None, radius=2.0, parent=self.hero_card)
        self.accent_bar.setFixedSize(scaled_px(4, minimum=3), scaled_px(24, minimum=18))
        self.title_label = ElidedLabel("", min_width=80, max_hint_width=460)
        self.title_label.setObjectName("projectHeroTitle")
        self.title_label.setCursor(Qt.IBeamCursor)
        self.title_label.installEventFilter(self)
        self.title_edit = QLineEdit()
        self.title_edit.setPlaceholderText("输入项目名称（回车保存，Esc 取消）")
        self.title_edit.hide()
        self.title_edit.installEventFilter(self)
        self.title_edit.returnPressed.connect(lambda: self._finish_title_edit(commit=True))

        self.update_btn = AnimatedButton("检测更新", variant="mini")
        self.update_btn.setToolTip("拉取最新代码更新并刷新当前版本号")
        self.update_btn.clicked.connect(self._on_update_clicked)
        self.version_pill = QLabel("版本：未知")
        self.version_pill.setObjectName("projectBadge")
        self.repo_btn = AnimatedButton("Github 仓库", variant="mini")
        self.repo_btn.clicked.connect(self._open_repo)
        hero_top.addWidget(self.accent_bar)
        hero_top.addWidget(self.title_label, 1)
        hero_top.addWidget(self.title_edit, 1)
        hero_top.addWidget(self.update_btn)
        hero_top.addWidget(self.version_pill)
        hero_top.addWidget(self.repo_btn)
        hero_layout.addLayout(hero_top)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.gui_btn = AnimatedButton("启动GUI", variant="primary")
        self.gui_btn.setObjectName("primary")
        self.gui_btn.clicked.connect(lambda: self.open_gui_requested.emit(self._current_key) if self._current_key else None)
        self.delete_btn = AnimatedButton("删除项目", variant="danger")
        self.delete_btn.setObjectName("danger")
        self.delete_btn.clicked.connect(self._on_delete_clicked)
        actions.addWidget(self.gui_btn)
        actions.addStretch(1)
        actions.addWidget(self.delete_btn)
        hero_layout.addLayout(actions)
        body.addWidget(self.hero_card)

    def _build_meta_card(self, body):
        """Card 2: 核心参数表单与运行配置区。"""
        self.meta_card = HoverGlowCard()
        self.meta_card.setObjectName("card")
        meta_layout = QVBoxLayout(self.meta_card)
        meta_layout.setContentsMargins(18, 14, 18, 14)
        meta_layout.setSpacing(10)

        meta_cap = QLabel("核心参数与配置")
        meta_cap.setObjectName("sectionTitleCard")
        meta_layout.addWidget(meta_cap)

        self._meta_grid = QGridLayout()
        self._meta_grid.setHorizontalSpacing(14)
        self._meta_grid.setVerticalSpacing(7)
        self._meta_grid.setColumnStretch(1, 1)
        self._meta_values = {}
        self._meta_caps = []
        self._open_project_dir_btn = AnimatedButton("打开目录", variant="mini")
        self._open_project_dir_btn.clicked.connect(lambda: self._emit_dir("project"))
        self._browse_config_dir_btn = AnimatedButton("选择…", variant="mini")
        self._browse_config_dir_btn.clicked.connect(self._browse_config_dir)
        self._open_config_dir_btn = AnimatedButton("打开配置", variant="mini")
        self._open_config_dir_btn.clicked.connect(lambda: self._emit_dir("config"))
        self._browse_runner_btn = AnimatedButton("选择…", variant="mini")
        self._browse_runner_btn.clicked.connect(self._browse_runner)
        self._refresh_configs_btn = AnimatedButton("读取新配置", variant="mini")
        self._refresh_configs_btn.setToolTip("重新扫描当前配置目录，读取新加入的配置文件")
        self._refresh_configs_btn.clicked.connect(lambda: self._reload_discovered_configs(log_feedback=True))
        self._import_config_btn = AnimatedButton("导入配置…", variant="mini")
        self._import_config_btn.setToolTip("从外部选择配置文件并复制到当前配置目录")
        self._import_config_btn.clicked.connect(self._import_config_file)

        self.config_dir_edit = QLineEdit()
        self.config_dir_edit.setPlaceholderText("留空使用默认配置目录 configs/<项目>")
        self.config_dir_edit.textChanged.connect(self._on_config_dir_edited)
        self.runner_edit = QLineEdit()
        self.runner_edit.setPlaceholderText("例如 .venv\\Scripts\\python.exe 或可执行文件路径")
        self.args_edit = QLineEdit()
        self.args_edit.setPlaceholderText("空格分隔启动参数，例如 main.py {config_name}")

        cfg_dir_actions = QWidget()
        cfg_dir_box = QHBoxLayout(cfg_dir_actions)
        cfg_dir_box.setContentsMargins(0, 0, 0, 0)
        cfg_dir_box.setSpacing(6)
        cfg_dir_box.addWidget(self._browse_config_dir_btn)
        cfg_dir_box.addWidget(self._open_config_dir_btn)

        cfg_list_actions = QWidget()
        cfg_list_box = QHBoxLayout(cfg_list_actions)
        cfg_list_box.setContentsMargins(0, 0, 0, 0)
        cfg_list_box.setSpacing(6)
        cfg_list_box.addWidget(self._refresh_configs_btn)
        cfg_list_box.addWidget(self._import_config_btn)

        meta_rows = [
            ("path", "项目目录", None, self._open_project_dir_btn),
            ("config_dir", "配置目录", self.config_dir_edit, cfg_dir_actions),
            ("runner", "启动程序", self.runner_edit, self._browse_runner_btn),
            ("args", "启动参数", self.args_edit, None),
            ("configs", "配置列表", None, cfg_list_actions),
        ]
        for r_idx, (field, label, editor, extra_widget) in enumerate(meta_rows):
            cap = QLabel(label)
            cap.setObjectName("projectMetaKey")
            cap.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            if editor is not None:
                val = editor
            else:
                val = ElidedLabel("", min_width=60, max_hint_width=760)
                val.setObjectName("projectMetaVal")
            self._meta_grid.addWidget(cap, r_idx, 0)
            self._meta_grid.addWidget(val, r_idx, 1)
            if extra_widget is not None:
                self._meta_grid.addWidget(extra_widget, r_idx, 2)
            self._meta_caps.append(cap)
            self._meta_values[field] = val
        self._sync_meta_cap_widths()
        meta_layout.addLayout(self._meta_grid)

        sep = QFrame()
        sep.setFrameShape(QFrame.HLine)
        sep.setObjectName("toolbarDivider")
        meta_layout.addWidget(sep)

        edit_cap = QLabel("运行配置")
        edit_cap.setObjectName("projectMetaKey")
        meta_layout.addWidget(edit_cap)

        form_row1 = QHBoxLayout()
        form_row1.setSpacing(10)
        self.enabled_check = QCheckBox("启用此项目")
        self.retry_spin = QSpinBox()
        self.retry_spin.setRange(0, 10)
        self.retry_spin.setPrefix("重试 ")
        self.retry_spin.setSuffix(" 次")
        self.hang_spin = QSpinBox()
        self.hang_spin.setRange(60, 14400)
        self.hang_spin.setPrefix("卡死超时 ")
        self.hang_spin.setSuffix(" 秒")
        self.min_runtime_spin = QSpinBox()
        self.min_runtime_spin.setRange(0, 3600)
        self.min_runtime_spin.setPrefix("最短运行 ")
        self.min_runtime_spin.setSuffix(" 秒")
        form_row1.addWidget(self.enabled_check)
        form_row1.addWidget(self.retry_spin)
        form_row1.addWidget(self.hang_spin)
        form_row1.addWidget(self.min_runtime_spin)
        form_row1.addStretch(1)
        meta_layout.addLayout(form_row1)

        form_row2 = QHBoxLayout()
        form_row2.setSpacing(12)
        self.admin_check = QCheckBox("需要管理员权限")
        self.finish_check = QCheckBox("要求完成标记")
        self.emu_check = QCheckBox("接管模拟器")
        self.stop_err_check = QCheckBox("出错即停止")
        self.win_finish_check = QCheckBox("等窗口结束")
        for chk in (self.admin_check, self.finish_check, self.emu_check, self.stop_err_check, self.win_finish_check):
            form_row2.addWidget(chk)
        form_row2.addStretch(1)
        meta_layout.addLayout(form_row2)

        form_row3 = QHBoxLayout()
        form_row3.setSpacing(8)
        self.default_cfg_cap = QLabel("默认配置文件 / 实例")
        self.default_cfg_cap.setObjectName("projectMetaKey")
        self.default_cfg_combo = QComboBox()
        self.default_cfg_combo.setEditable(True)
        self.default_cfg_combo.setMinimumWidth(scaled_px(200, minimum=160))
        self.save_params_btn = AnimatedButton("保存参数", variant="primary")
        self.save_params_btn.setObjectName("primary")
        self.save_params_btn.clicked.connect(self._save_params)
        form_row3.addWidget(self.default_cfg_cap)
        form_row3.addWidget(self.default_cfg_combo)
        form_row3.addStretch(1)
        form_row3.addWidget(self.save_params_btn)
        meta_layout.addLayout(form_row3)
        body.addWidget(self.meta_card)

    def _build_output_card(self, body):
        """Card 3: 诊断 / 安装 / 更新输出面板。"""
        self.output_card = HoverGlowCard()
        self.output_card.setObjectName("card")
        out_layout = QVBoxLayout(self.output_card)
        out_layout.setContentsMargins(18, 14, 18, 14)
        out_layout.setSpacing(8)
        out_head = QHBoxLayout()
        out_head.setSpacing(8)
        self.output_title = QLabel("环境检测 / 操作输出")
        self.output_title.setObjectName("sectionTitleCard")
        self.output_summary = QLabel("")
        self.output_summary.setObjectName("hintLabel")
        self.clear_output_btn = AnimatedButton("清空", variant="mini")
        out_head.addWidget(self.output_title)
        out_head.addWidget(self.output_summary, 1)
        out_head.addWidget(self.clear_output_btn)
        out_layout.addLayout(out_head)

        self.output_view = QPlainTextEdit()
        self.output_view.setReadOnly(True)
        self.output_view.setUndoRedoEnabled(False)
        self.output_view.setMaximumBlockCount(2000)
        self.output_view.setMinimumHeight(scaled_px(180, minimum=140))
        self._apply_output_font()
        enable_smooth_scroll(self.output_view)
        self.clear_output_btn.clicked.connect(self._clear_output)
        out_layout.addWidget(self.output_view)
        body.addWidget(self.output_card)

    def _sync_meta_cap_widths(self):
        if not self._meta_caps:
            return
        scale = current_ui_scale()
        font = QFont(self._meta_caps[0].font())
        font.setPixelSize(max(10, int(round(13 * scale))))
        font.setWeight(QFont.Bold)
        fm = QFontMetrics(font)
        cap_w = max(fm.horizontalAdvance(c.text()) for c in self._meta_caps) + int(round(16 * scale))
        for cap in self._meta_caps:
            cap.setFixedWidth(cap_w)

    def _apply_output_font(self):
        mono = QFont("Cascadia Mono", max(8, int(round(10 * current_ui_scale()))))
        mono.setStyleHint(QFont.Monospace)
        self.output_view.setFont(mono)

    def _clear_output(self):
        self._output_lines = []
        self.output_view.clear()

    def _set_output_lines(self, lines):
        raw = [str(x) for x in (lines or []) if str(x) != ""]
        self._output_lines = raw[-2000:]
        self.output_view.clear()
        if self._output_lines:
            theme = current_theme()
            html_lines = [_format_log_html(line, theme) for line in self._output_lines]
            self.output_view.appendHtml(
                '<p style="margin:0">' + '</p><p style="margin:0">'.join(html_lines) + "</p>"
            )

    def _rerender_output(self):
        if not self._output_lines:
            return
        theme = current_theme()
        html_lines = [_format_log_html(line, theme) for line in self._output_lines]
        self.output_view.setUpdatesEnabled(False)
        try:
            self.output_view.clear()
            self.output_view.appendHtml(
                '<p style="margin:0">' + '</p><p style="margin:0">'.join(html_lines) + "</p>"
            )
        finally:
            self.output_view.setUpdatesEnabled(True)

    # -- 数据与导航同步 -------------------------------------------------------
    def _projects(self):
        return (self._registry_getter() or {}).get("projects", {}) or {}

    def _project_path(self, key, spec):
        path = (spec or {}).get("path")
        if not path:
            return ""
        return str(config.ROOT / str(path))

    def _populate_install_combo(self, registry):
        cur = self.install_combo.currentData()
        self.install_combo.blockSignals(True)
        self.install_combo.clear()
        for item in project_ops.SUPPORTED_PROJECTS:
            k = item["key"]
            short = str(item["display_name"]).split("（")[0]
            cnt = project_ops.count_installed_copies(k, registry)
            if cnt > 1:
                label = "{0}（已安装 {1} 份）".format(short, cnt)
            elif cnt == 1:
                label = "{0}（已安装）".format(short)
            else:
                label = "{0}（{1}）".format(short, k)
            self.install_combo.addItem(label, k)
        idx = self.install_combo.findData(cur)
        self.install_combo.setCurrentIndex(max(0, idx))
        self.install_combo.blockSignals(False)
        self._sync_install_button(registry)

    def _sync_install_button(self, registry=None):
        registry = registry if registry is not None else self._registry_getter()
        key = str(self.install_combo.currentData() or "")
        cnt = project_ops.count_installed_copies(key, registry) if key else 0
        if cnt > 0:
            self.install_btn.setText("再次安装")
            self.install_btn.setEnabled(bool(key) and not self._op_busy)
            self.install_btn.setToolTip(
                "{0} 已安装 {1} 份；点击确认并可自定义文件夹再安装新副本".format(key, cnt)
            )
        else:
            self.install_btn.setText("安装项目")
            self.install_btn.setEnabled(bool(key) and not self._op_busy)
            self.install_btn.setToolTip("克隆并构建安装 {0}".format(key))

    def reload(self, force_versions=False):
        registry = self._registry_getter() or {}
        projects = registry.get("projects", {}) or {}
        theme = current_theme()
        colors = tuple((k, str(self._color_getter(k))) for k in projects)
        snap = (copy.deepcopy(projects), theme, colors)

        self._populate_install_combo(registry)

        if (
            not force_versions
            and self._rendered_snapshot == snap
            and set(self.sub_nav.tab_keys()) == set(projects.keys())
        ):
            self._start_version_scan(projects, force=False)
            if self._current_key in projects:
                self._sync_install_button(registry)
                return

        self._rendered_snapshot = snap
        self.sub_nav.clear_tabs()
        for key, spec in projects.items():
            short = project_ops.project_nav_name(key, spec)
            self.sub_nav.add_tab(
                key,
                short,
                icon=_dot_icon(self._color_getter(key)),
                tooltip="{0}\n（双击可编辑导航栏名称，拖动可排序）".format(str((spec or {}).get("display_name", key))),
            )
        saved_order = list((config.settings().get("gui") or {}).get("project_tab_order") or [])
        if saved_order:
            self.sub_nav.apply_order(saved_order)

        has = bool(projects)
        self._empty_label.setVisible(not has)
        self.hero_card.setVisible(has)
        self.meta_card.setVisible(has)
        self.output_card.setVisible(has)

        if has:
            ordered = self.sub_nav.tab_keys()
            first_key = ordered[0] if ordered else next(iter(projects))
            target = self._current_key if self._current_key in projects else first_key
            self.sub_nav.set_current(target, emit=False)
            self.select_project(target)
        else:
            self._current_key = ""
        self._start_version_scan(projects, force=force_versions)

    def _save_tab_order(self, order):
        settings = config.settings()
        gui_cfg = settings.setdefault("gui", {})
        gui_cfg["project_tab_order"] = [str(k) for k in (order or []) if k]
        config.save_yaml(config.SETTINGS_YAML, settings)

    def select_project(self, key):
        projects = self._projects()
        spec = projects.get(key)
        if spec is None:
            return
        self._current_key = key
        self.sub_nav.set_current(key, emit=False)
        spec = spec or {}
        color = self._color_getter(key)
        registry = self._registry_getter() or {}
        installed = project_ops.is_project_installed(key, registry)
        enabled = bool(spec.get("enabled", True))

        self.accent_bar.set_color(color)
        name = str(spec.get("display_name", key))
        self._finish_title_edit(commit=False)
        self.title_label.setText(name)
        self.title_label.setToolTip("{0}\n（双击可编辑项目名称）".format(name))

        pdir = self._project_path(key, spec)
        cached_ver = self._version_cache.get(pdir) or str(spec.get("version") or "")
        ver_text = cached_ver or "未知"
        self.version_pill.setText("版本：" + ver_text)

        repo = str(spec.get("repo") or "").strip()
        url = _repo_url(repo)
        self.repo_btn.setVisible(bool(url))
        self.repo_btn.setText("Github 仓库")
        self.repo_btn.setToolTip(url)

        has_gui = bool(spec.get("gui"))
        self.gui_btn.setEnabled(has_gui and installed and not self._op_busy)
        self.gui_btn.setToolTip(
            "独立打开 {0} 的原配置界面".format(key)
            if (has_gui and installed)
            else ("项目目录不存在，请先安装" if not installed else "注册表未配置 gui 入口")
        )
        self.update_btn.setEnabled(installed and not self._op_busy)
        self.delete_btn.setEnabled(not self._op_busy)

        # -- 元数据网格 -------------------------------------------------------
        cfg_dir = config.config_dir_for(key, spec)
        runner = str(spec.get("exe") or spec.get("python") or "")
        args_text = _format_launch_args(spec.get("args") or [])
        discovered = project_ops.discover_project_configs(key, spec)
        cfg_summary = "、".join(lbl for lbl, _v in discovered) if discovered else "未发现（使用默认配置）"

        self._loading_form = True
        try:
            path_lbl = self._meta_values["path"]
            path_lbl.setText(pdir or "未填写")
            path_lbl.setToolTip(pdir or "未填写")
            cfg_list_lbl = self._meta_values["configs"]
            cfg_list_lbl.setText(cfg_summary)
            cfg_list_lbl.setToolTip(cfg_summary)

            cfg_dir_display = str(spec.get("config_dir") or cfg_dir)
            self.config_dir_edit.setText(cfg_dir_display)
            self.config_dir_edit.setToolTip(str(cfg_dir))
            self.runner_edit.setText(runner)
            self.runner_edit.setToolTip(runner or "未配置启动程序")
            self.args_edit.setText(args_text)
            self.args_edit.setToolTip(args_text or "未配置启动参数")

            self._open_project_dir_btn.setEnabled(bool(pdir) and Path(pdir).exists())
            self._open_config_dir_btn.setEnabled(cfg_dir.exists())

            # -- 可编辑运行配置 ------------------------------------------------
            self.enabled_check.setChecked(enabled)
            self.retry_spin.setValue(int(spec.get("retry", 1) or 0))
            self.hang_spin.setValue(max(60, int(spec.get("hang_timeout", 900) or 900)))
            self.min_runtime_spin.setValue(max(0, int(spec.get("min_runtime_sec", 0) or 0)))
            self.admin_check.setChecked(bool(spec.get("require_admin", False)))
            self.finish_check.setChecked(bool(spec.get("require_finish", False)))
            self.emu_check.setChecked(bool(spec.get("manage_emulator", False)))
            self.stop_err_check.setChecked(bool(spec.get("stop_on_error", False)))
            self.win_finish_check.setChecked(bool(spec.get("window_finish", False)))

            base_key = project_ops._base_key(key, spec)
            uses_instance = base_key == "MaaEnd" or any("{instance}" in str(a) for a in (spec.get("args") or []))
            cur_cfg = str(spec.get("instance" if uses_instance else "config_name") or "")
            self.default_cfg_cap.setText("默认实例" if uses_instance else "默认配置文件")
            self._fill_default_cfg_combo(discovered, cur_cfg)
        finally:
            self._loading_form = False

    def refresh_theme(self):
        self._rendered_snapshot = None
        self.sub_nav.refresh_scale()
        self._sync_meta_cap_widths()
        self._apply_output_font()
        self._rerender_output()
        for btn in (
            self.install_btn,
            self.repo_btn,
            self.gui_btn,
            self.update_btn,
            self.delete_btn,
            self._open_project_dir_btn,
            self._browse_config_dir_btn,
            self._open_config_dir_btn,
            self._browse_runner_btn,
            self._refresh_configs_btn,
            self._import_config_btn,
            self.save_params_btn,
            self.clear_output_btn,
        ):
            btn.set_variant(btn.variant_name)
        self.reload()

    # -- 操作与后台任务 -------------------------------------------------------
    def _effective_config_dir(self, key, spec=None):
        spec = spec if spec is not None else (self._projects().get(key) or {})
        raw = self.config_dir_edit.text().strip() if hasattr(self, "config_dir_edit") else ""
        if raw:
            temp = dict(spec)
            temp["config_dir"] = raw
            return config.config_dir_for(key, temp)
        return config.config_dir_for(key, spec)

    def _on_config_dir_edited(self):
        if self._loading_form or not self._current_key:
            return
        cfg_dir = self._effective_config_dir(self._current_key)
        self.config_dir_edit.setToolTip(str(cfg_dir))
        self._open_config_dir_btn.setEnabled(cfg_dir.exists())

    def _fill_default_cfg_combo(self, discovered, selected=None):
        cur = selected if selected is not None else self.default_cfg_combo.currentText().strip()
        self.default_cfg_combo.blockSignals(True)
        self.default_cfg_combo.clear()
        self.default_cfg_combo.addItem("", "")
        for _lbl, val in discovered:
            self.default_cfg_combo.addItem(val, val)
        if cur and self.default_cfg_combo.findData(cur) < 0:
            self.default_cfg_combo.addItem(cur, cur)
        self.default_cfg_combo.setEditText(cur)
        self.default_cfg_combo.blockSignals(False)

    def _reload_discovered_configs(self, log_feedback=False, select_name=None):
        key = self._current_key
        if not key:
            return []
        spec = dict(self._projects().get(key) or {})
        raw_dir = self.config_dir_edit.text().strip()
        if raw_dir:
            spec["config_dir"] = raw_dir
        else:
            spec.pop("config_dir", None)
        cfg_dir = config.config_dir_for(key, spec)
        discovered = project_ops.discover_project_configs(key, spec)
        cfg_summary = "、".join(lbl for lbl, _v in discovered) if discovered else "未发现（使用默认配置）"
        lbl = self._meta_values["configs"]
        lbl.setText(cfg_summary)
        lbl.setToolTip(cfg_summary)
        self._open_config_dir_btn.setEnabled(cfg_dir.exists())
        self._fill_default_cfg_combo(discovered, selected=select_name)
        if log_feedback:
            if not cfg_dir.exists():
                msg = "[warn] {0:<26} 配置目录不存在：{1}".format(key, cfg_dir)
                self.output_summary.setText("配置目录不存在")
            elif discovered:
                msg = "[ok  ] {0:<26} 已读取 {1} 个配置：{2}".format(
                    key, len(discovered), "、".join(x[0] for x in discovered[:8])
                )
                self.output_summary.setText("已读取 {0} 个配置".format(len(discovered)))
            else:
                msg = "[warn] {0:<26} 目录中未发现新配置：{1}".format(key, cfg_dir)
                self.output_summary.setText("未发现新配置")
            self._append_op_line(msg)
        return discovered

    def _browse_config_dir(self):
        key = self._current_key
        if not key:
            return
        cur_dir = self._effective_config_dir(key)
        start = str(cur_dir if cur_dir.exists() else config.ROOT)
        picked = QFileDialog.getExistingDirectory(self, "选择配置目录", start)
        if not picked:
            return
        self.config_dir_edit.setText(_rel_or_abs(picked, config.ROOT))
        self._reload_discovered_configs(log_feedback=True)

    def _browse_runner(self):
        key = self._current_key
        if not key:
            return
        spec = self._projects().get(key) or {}
        pdir = self._project_path(key, spec)
        cur_raw = self.runner_edit.text().strip()
        start_dir = pdir if (pdir and Path(pdir).exists()) else str(config.ROOT)
        if cur_raw:
            cand = Path(cur_raw.replace("\\", "/") if os.name != "nt" and ":" not in cur_raw else cur_raw)
            if not cand.is_absolute() and pdir:
                cand = Path(pdir) / cand
            if cand.exists():
                start_dir = str(cand.parent if cand.is_file() else cand)
        picked, _ = QFileDialog.getOpenFileName(
            self,
            "选择解释器或启动程序",
            start_dir,
            "可执行文件 / 脚本 (*.exe *.bat *.cmd *.py);;所有文件 (*)",
        )
        if not picked:
            return
        self.runner_edit.setText(_rel_or_abs(picked, pdir))

    def _import_config_file(self):
        key = self._current_key
        if not key or self._op_busy:
            return
        spec = dict(self._projects().get(key) or {})
        cfg_dir = self._effective_config_dir(key, spec)
        picked, _ = QFileDialog.getOpenFileName(
            self,
            "导入新配置文件",
            str(cfg_dir if cfg_dir.exists() else config.ROOT),
            "配置文件 (*.json *.yaml *.yml);;所有文件 (*)",
        )
        if not picked:
            return
        src = Path(picked)
        base = str(spec.get("_base_project") or spec.get("base") or key)
        target_dir = cfg_dir
        if base == "BetterGI":
            onedragon = cfg_dir / "User" / "OneDragon"
            if onedragon.exists() or not list(cfg_dir.glob("*.json")):
                target_dir = onedragon
        try:
            target_dir.mkdir(parents=True, exist_ok=True)
            dest = target_dir / src.name
            if dest.exists() and dest.resolve() != src.resolve():
                ans = QMessageBox.question(
                    self,
                    "覆盖确认",
                    "配置目录中已存在「{0}」，是否覆盖？".format(dest.name),
                    QMessageBox.Yes | QMessageBox.No,
                    QMessageBox.No,
                )
                if ans != QMessageBox.Yes:
                    return
            if not dest.exists() or dest.resolve() != src.resolve():
                shutil.copy2(str(src), str(dest))
        except Exception as exc:
            QMessageBox.critical(self, "导入配置失败", str(exc))
            return
        chosen = dest.stem if base == "BetterGI" else dest.name
        self._reload_discovered_configs(log_feedback=True, select_name=chosen)
        self._log("core", "info", "已导入配置 {0} -> {1}".format(key, dest.name))

    def _emit_dir(self, kind):
        spec = self._projects().get(self._current_key) or {}
        if kind == "project":
            pdir = self._project_path(self._current_key, spec)
            if pdir:
                self.open_path_requested.emit(Path(pdir))
        else:
            self.open_path_requested.emit(self._effective_config_dir(self._current_key, spec))

    def _open_repo(self):
        spec = self._projects().get(self._current_key) or {}
        url = _repo_url(spec.get("repo"))
        if url:
            QDesktopServices.openUrl(QUrl(url))

    def eventFilter(self, obj, ev):
        if obj is getattr(self, "title_label", None):
            if ev.type() == QEvent.MouseButtonDblClick and ev.button() == Qt.LeftButton:
                self._begin_title_edit()
                return True
        elif obj is getattr(self, "title_edit", None):
            if ev.type() == QEvent.KeyPress and ev.key() == Qt.Key_Escape:
                self._finish_title_edit(commit=False)
                return True
            if ev.type() == QEvent.FocusOut:
                self._finish_title_edit(commit=True)
                return False
        return super().eventFilter(obj, ev)

    def _begin_title_edit(self):
        if not self._current_key or self._op_busy:
            return
        self.title_edit.setText(self.title_label.full_text())
        self.title_label.hide()
        self.title_edit.show()
        self.title_edit.selectAll()
        self.title_edit.setFocus()

    def _finish_title_edit(self, commit=False):
        edit = getattr(self, "title_edit", None)
        if edit is None or not edit.isVisible():
            return
        new_text = edit.text().strip()
        edit.hide()
        self.title_label.show()
        if not commit or not self._current_key:
            return
        self._persist_project_field(self._current_key, "display_name", new_text or self._current_key)

    def _on_nav_name_renamed(self, key, new_text):
        if not key or self._op_busy:
            return
        self._persist_project_field(key, "nav_name", new_text)

    def _persist_project_field(self, key, field, value):
        try:
            data = config.load_yaml(config.PROJECTS_YAML, {}) or {}
            spec = (data.get("projects") or {}).get(key)
            if not isinstance(spec, dict):
                return
            if field == "nav_name" and not value:
                if "nav_name" not in spec:
                    return
                spec.pop("nav_name", None)
            else:
                if spec.get(field) == value:
                    return
                spec[field] = value
            config.save_yaml(config.PROJECTS_YAML, data)
        except Exception as exc:
            QMessageBox.critical(self, "保存名称失败", str(exc))
            return
        self._rendered_snapshot = None
        self.reload()
        self._log("core", "info", "已更新 {0} 的 {1}".format(key, "项目名称" if field == "display_name" else "导航栏名称"))
        self.projects_changed.emit()

    def _save_params(self):
        key = self._current_key
        if not key or self._loading_form:
            return
        try:
            args_list = _parse_launch_args(self.args_edit.text())
        except ValueError as exc:
            QMessageBox.warning(self, "启动参数格式错误", "请检查引号是否配对：\n{0}".format(exc))
            return

        try:
            data = config.load_yaml(config.PROJECTS_YAML, {}) or {}
        except Exception as exc:
            QMessageBox.critical(self, "读取失败", str(exc))
            return
        projects = data.setdefault("projects", {})
        spec = projects.get(key)
        if not isinstance(spec, dict):
            QMessageBox.warning(self, "未找到项目", "afk_projects.yaml 中没有 {0}".format(key))
            return

        raw_cfg_dir = self.config_dir_edit.text().strip()
        default_dir = config.config_dir_for(key, {k: v for k, v in spec.items() if k != "config_dir"})
        if not raw_cfg_dir:
            spec.pop("config_dir", None)
        else:
            eff_dir = self._effective_config_dir(key, spec)
            try:
                same_as_default = eff_dir.resolve() == default_dir.resolve()
            except OSError:
                same_as_default = str(eff_dir) == str(default_dir)
            if same_as_default and "config_dir" not in spec:
                spec.pop("config_dir", None)
            else:
                spec["config_dir"] = _rel_or_abs(raw_cfg_dir, config.ROOT)

        runner_val = self.runner_edit.text().strip()
        use_exe = spec.get("launch_type") == "exe" or ("exe" in spec and "python" not in spec)
        runner_field = "exe" if use_exe else "python"
        other_field = "python" if runner_field == "exe" else "exe"
        pdir_str = self._project_path(key, spec)
        if runner_val:
            spec[runner_field] = _rel_or_abs(runner_val, pdir_str) if pdir_str else runner_val
            spec.pop(other_field, None)
        else:
            spec.pop(runner_field, None)

        if args_list:
            spec["args"] = args_list
        else:
            spec.pop("args", None)

        spec["enabled"] = bool(self.enabled_check.isChecked())
        spec["retry"] = int(self.retry_spin.value())
        spec["hang_timeout"] = int(self.hang_spin.value())
        spec["min_runtime_sec"] = int(self.min_runtime_spin.value())
        for field, chk in (
            ("require_admin", self.admin_check),
            ("require_finish", self.finish_check),
            ("manage_emulator", self.emu_check),
            ("stop_on_error", self.stop_err_check),
            ("window_finish", self.win_finish_check),
        ):
            val = bool(chk.isChecked())
            if val:
                spec[field] = True
            elif field in spec:
                spec[field] = False

        base_key = project_ops._base_key(key, spec)
        uses_instance = base_key == "MaaEnd" or any("{instance}" in str(a) for a in (spec.get("args") or []))
        cfg_field = "instance" if uses_instance else "config_name"
        cfg_val = self.default_cfg_combo.currentText().strip()
        if cfg_val:
            spec[cfg_field] = cfg_val
        else:
            spec.pop(cfg_field, None)

        try:
            config.save_yaml(config.PROJECTS_YAML, data)
        except Exception as exc:
            QMessageBox.critical(self, "保存失败", str(exc))
            return
        self._rendered_snapshot = None
        self.reload()
        self._log("core", "info", "已保存 {0} 的项目参数".format(key))
        self.projects_changed.emit()

    def _set_op_busy(self, busy):
        self._op_busy = bool(busy)
        for btn in (
            self.update_btn,
            self.delete_btn,
            self.save_params_btn,
            self._import_config_btn,
            self._refresh_configs_btn,
        ):
            btn.setEnabled(not busy)
        if self._current_key:
            spec = self._projects().get(self._current_key) or {}
            installed = project_ops.is_project_installed(self._current_key, self._registry_getter())
            self.gui_btn.setEnabled(bool(spec.get("gui")) and installed and not busy)
            self.update_btn.setEnabled(installed and not busy)
        self._sync_install_button()

    def _append_op_line(self, text):
        if not text:
            return
        line = str(text)
        self._output_lines.append(line)
        if len(self._output_lines) > 2000:
            self._output_lines = self._output_lines[-2000:]
        self.output_view.appendHtml(_format_log_html(line, current_theme()))

    def _on_op_done(self, kind, ok, summary):
        self._set_op_busy(False)
        self.output_summary.setText(summary)
        self._append_op_line("[{0}] {1}".format("完成" if ok else "失败", summary))
        self._log("core", "info" if ok else "error", summary)
        self._rendered_snapshot = None
        self.reload(force_versions=True)
        if kind in ("install",):
            self.projects_changed.emit()

    def _on_install_clicked(self):
        if self._op_busy:
            return
        key = str(self.install_combo.currentData() or "")
        if not key:
            return
        registry = self._registry_getter() or {}
        installed_cnt = project_ops.count_installed_copies(key, registry)
        target_folder = None
        reg_key = key
        if installed_cnt > 0:
            item = project_ops.supported_project(key) or {}
            short = str(item.get("display_name") or key).split("（")[0]
            default_folder, _n = project_ops.next_install_folder(key, registry)
            projects = (registry.get("projects") or {})
            existing_names = set(projects.keys())
            for spec in projects.values():
                if isinstance(spec, dict) and spec.get("path"):
                    existing_names.add(Path(str(spec["path"]).replace("\\", "/")).name)
            dlg = _MultiInstallDialog(
                key, short, installed_cnt, default_folder, existing_names, parent=self
            )
            if dlg.exec() != QDialog.Accepted:
                return
            target_folder = dlg.folder_name()
            reg_key = target_folder

        self._set_op_busy(True)
        self._current_key = reg_key
        self.output_title.setText("安装项目：{0}".format(reg_key))
        self.output_summary.setText("正在安装…")
        self._set_output_lines(["开始安装 {0}...".format(reg_key)])

        def worker():
            try:
                ok, msg = project_ops.install_project(
                    key,
                    bus=self._bus,
                    log_cb=self._op_line.emit,
                    target_folder=target_folder,
                    instance_key=reg_key if target_folder else None,
                )
            except Exception as exc:
                ok, msg = False, str(exc)
            self._op_done.emit("install", bool(ok), "{0} {1}".format(reg_key, msg))

        threading.Thread(target=worker, daemon=True, name="afk-install-" + reg_key).start()

    def _on_delete_clicked(self):
        key = self._current_key
        if not key or self._op_busy:
            return
        box = QMessageBox(self)
        box.setWindowTitle("删除项目")
        box.setIcon(QMessageBox.Warning)
        box.setText("确定删除项目「{0}」吗？".format(key))
        box.setInformativeText("用户配置（configs/{0}）不会被删除；你可以选择是否同时删除本地源码目录。".format(key))
        btn_reg = box.addButton("仅从配置中移除", QMessageBox.AcceptRole)
        btn_files = box.addButton("同时删除源码目录", QMessageBox.DestructiveRole)
        btn_cancel = box.addButton("取消", QMessageBox.RejectRole)
        box.setDefaultButton(btn_cancel)
        box.exec()
        clicked = box.clickedButton()
        if clicked == btn_cancel or clicked is None:
            return
        delete_files = clicked == btn_files
        try:
            project_ops.delete_project(key, delete_files=delete_files, bus=self._bus)
        except Exception as exc:
            QMessageBox.critical(self, "删除失败", str(exc))
            return
        self._current_key = ""
        self._rendered_snapshot = None
        self.output_summary.setText("已删除 {0}".format(key))
        self._log(
            "core",
            "info",
            "已删除项目 {0}{1}".format(key, "（并清理源码目录）" if delete_files else ""),
        )
        self.reload()
        self.projects_changed.emit()

    def _on_update_clicked(self):
        key = self._current_key
        if not key or self._op_busy:
            return
        spec = copy.deepcopy(self._projects().get(key) or {})
        self._set_op_busy(True)
        self.output_title.setText("更新版本：{0}".format(key))
        self.output_summary.setText("正在检查并拉取更新…")
        self._set_output_lines(["开始更新版本 {0}...".format(key)])

        def worker():
            try:
                from afk_core.events import EventBus
                from afk_core.updater import Updater

                bus = self._bus or EventBus()
                res = Updater(bus, config.settings()).update_project(key, spec)
                updated = bool((res or {}).get("updated"))
                steps = (res or {}).get("steps") or []
                for step in steps:
                    self._op_line.emit("步骤：{0}".format(step))
                msg = "已更新至最新" if updated else "已是最新版本（或无需更新）"
                ok = True
            except Exception as exc:
                ok, msg = False, "更新失败：{0}".format(exc)
            self._op_done.emit("update", ok, "{0} {1}".format(key, msg))

        threading.Thread(target=worker, daemon=True, name="afk-update-" + key).start()

    def _on_doctor_clicked(self):
        key = self._current_key
        if not key or self._op_busy:
            return
        spec = copy.deepcopy(self._projects().get(key) or {})
        self._set_op_busy(True)
        self.output_title.setText("环境检测：{0}".format(key))
        self.output_summary.setText("正在检测…")
        self._set_output_lines(["正在对 {0} 执行环境检测...".format(key)])

        def worker():
            try:
                results = doctor.run_project_checks(key, spec)
            except Exception as exc:
                results = [{"status": "fail", "name": key, "detail": str(exc)}]
            self._doctor_ready.emit(key, results)

        threading.Thread(target=worker, daemon=True, name="afk-doctor-" + key).start()

    def _render_project_doctor(self, key, results):
        self._set_op_busy(False)
        lines = []
        summary = doctor.summary(results)
        for item in results:
            lines.append(
                "[{0:<4}] {1:<26} {2}".format(
                    item.get("status", "ok"),
                    item.get("name", ""),
                    item.get("detail", ""),
                )
            )
        text = "通过 {ok} · 告警 {warn} · 失败 {fail}（共 {total} 项）".format(**summary)
        self.output_title.setText("环境检测：{0}".format(key))
        self.output_summary.setText(text)
        self._set_output_lines(lines)

    # -- 后台 git 版本扫描 ----------------------------------------------------
    def _start_version_scan(self, projects, force=False):
        targets = []
        with self._scan_lock:
            for key, spec in projects.items():
                spec = spec or {}
                path = self._project_path(key, spec)
                if not path:
                    continue
                if not force and (path in self._version_cache or path in self._scan_inflight):
                    continue
                targets.append((key, path))
            if targets:
                self._scan_pending.extend(t for t in targets if t not in self._scan_pending)
                self._scan_inflight.update(path for _key, path in targets)
        if not targets:
            return
        if self._version_thread is not None and self._version_thread.is_alive():
            return
        self._version_thread = threading.Thread(
            target=self._version_worker, daemon=True, name="afk-versions"
        )
        self._version_thread.start()

    def _version_worker(self):
        while True:
            with self._scan_lock:
                if not self._scan_pending:
                    return
                key, path = self._scan_pending.pop(0)
            try:
                version = read_version(path)
            except Exception:
                version = ""
            with self._scan_lock:
                self._version_cache[path] = version
                self._scan_inflight.discard(path)
            self.version_ready.emit(key, version)

    def _apply_version(self, key, version):
        if key != self._current_key:
            return
        spec = self._projects().get(key) or {}
        text = version or str(spec.get("version") or "") or "未知"
        self.version_pill.setText("版本：" + text)
        lbl = self._meta_values.get("version")
        if lbl is not None:
            lbl.setText(text)
            lbl.setToolTip(text)


ProjectStatusPage = ProjectConfigPage
