"""总览页的多列实时日志：每个正在运行的项目单独一列，可拖动分隔条缩放。

设计要点：
- 一列 = 一个 QPlainTextEdit（不记 Undo、最多 4000 块），项目开始运行时自动开一列
  （可在工具栏关掉「运行时自动开启」），也可以手动用下拉框开任意项目的列；
- 「core / update / emulator」这类没有独立列的来源，统一落到「系统日志」列；
- 用户亲手关掉的列，在**同一次运行**里不会被自动再开（记 run_id，下一次运行才重新开）；
- 行追加遵循「只有追加前本来就停在底部才跟着滚」，用户往上翻着读历史不被拽走。
"""

from PySide6.QtCore import QSize, QTimer, Qt, Signal
from PySide6.QtGui import QAction, QColor, QFont, QPainter, QPalette
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from afk_core.chain_planner import is_run_live
from gui import icons, themes
from gui.modern import (
    AnimatedButton,
    ElidedLabel,
    current_theme,
    current_ui_scale,
    enable_smooth_scroll,
    scaled_px,
)

CORE_KEY = "core"
CORE_TITLE = "系统日志"
LIVE_STATUSES = ("running", "hang")
RERENDER_CHUNK_SIZE = 120
RERENDER_CHUNK_DELAY_MS = 16


def _mono_font():
    font = QFont("Cascadia Mono", max(8, int(round(10 * current_ui_scale()))))
    font.setStyleHint(QFont.Monospace)
    return font


class _ColorDot(QWidget):
    """自绘日志列色点：避免用 setStyleSheet 拼接 border-radius/background。"""

    def __init__(self, color=None, parent=None):
        super().__init__(parent)
        self._color = QColor(color) if color else QColor(themes.resolve(current_theme())["nav_text"])
        self.refresh_scale()

    def refresh_scale(self):
        sz = scaled_px(8, minimum=6)
        self.setFixedSize(sz, sz)

    def set_color(self, color):
        target = QColor(color) if color else QColor(themes.resolve(current_theme())["nav_text"])
        if target != self._color:
            self._color = target
            self.update()

    def paintEvent(self, ev):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        painter.setBrush(self._color)
        painter.drawEllipse(self.rect())


class LogColumn(QFrame):
    """一列日志：标题行（色点 + 名称 + 状态 + 图标操作）+ 文本区 / 空状态引导。"""

    close_requested = Signal(str)
    start_requested = Signal()

    def __init__(self, key, title, color, parent=None):
        super().__init__(parent)
        self.key = key
        self._render_gen = 0
        self._rendering_chunks = False
        self._pending_tail = []
        self._status_color = None
        self.setObjectName("logColumn")
        self.setMinimumWidth(scaled_px(180))
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        header = QFrame()
        header.setObjectName("logColumnHeader")
        self._header = header
        head = QHBoxLayout(header)
        head.setContentsMargins(10, 6, 8, 6)
        head.setSpacing(6)
        self._dot = _ColorDot(color, parent=header)
        self.title_label = ElidedLabel(title, min_width=40, max_hint_width=200)
        self.title_label.setObjectName("stageSideTitle")
        self.status_label = QLabel("")
        self.status_label.setObjectName("hintLabel")

        self.follow_check = QPushButton("")
        self.follow_check.setObjectName("iconBtn")
        self.follow_check.setCheckable(True)
        self.follow_check.setChecked(True)
        self.follow_check.setCursor(Qt.PointingHandCursor)
        self.follow_check.setToolTip("自动跟随最新日志（高亮=开启，往上翻阅时不会被拉回）")
        self.follow_check.toggled.connect(self._sync_follow_style)

        self.clear_btn = QPushButton("")
        self.clear_btn.setObjectName("iconBtn")
        self.clear_btn.setCursor(Qt.PointingHandCursor)
        self.clear_btn.setToolTip("清空此列日志")
        self.clear_btn.clicked.connect(self.clear)

        self.close_btn = QPushButton("")
        self.close_btn.setObjectName("iconBtn")
        self.close_btn.setCursor(Qt.PointingHandCursor)
        self.close_btn.setToolTip("关闭这一列（本次运行内不会再自动打开）")
        self.close_btn.clicked.connect(lambda: self.close_requested.emit(self.key))

        head.addWidget(self._dot)
        head.addWidget(self.title_label, 1)
        head.addWidget(self.status_label)
        head.addWidget(self.follow_check)
        head.addWidget(self.clear_btn)
        head.addWidget(self.close_btn)
        outer.addWidget(header)

        self._body_stack = QStackedWidget()
        self.view = QPlainTextEdit()
        self.view.setReadOnly(True)
        self.view.setUndoRedoEnabled(False)
        self.view.setMaximumBlockCount(4000)
        self.view.setFont(_mono_font())
        enable_smooth_scroll(self.view)

        self._empty_pane = QWidget()
        empty_lay = QVBoxLayout(self._empty_pane)
        empty_lay.setAlignment(Qt.AlignCenter)
        empty_lay.setSpacing(8)
        self._empty_icon = QLabel("")
        self._empty_icon.setAlignment(Qt.AlignCenter)
        empty_txt = QLabel("开始运行后，各项目日志会在这里分栏显示")
        empty_txt.setObjectName("hintLabel")
        empty_txt.setAlignment(Qt.AlignCenter)
        empty_lay.addWidget(self._empty_icon)
        empty_lay.addWidget(empty_txt)

        self._body_stack.addWidget(self._empty_pane)
        self._body_stack.addWidget(self.view)
        self._body_stack.setCurrentWidget(self._empty_pane)
        outer.addWidget(self._body_stack, 1)

        self._refresh_icons()
        self.set_color(color)

    def _sync_follow_style(self, checked=None):
        is_on = self.follow_check.isChecked() if checked is None else bool(checked)
        self.follow_check.setProperty("active", "true" if is_on else "false")
        self.follow_check.style().unpolish(self.follow_check)
        self.follow_check.style().polish(self.follow_check)
        tok = themes.resolve(current_theme())
        ic_sz = scaled_px(14, minimum=12)
        col = tok["accent"] if is_on else themes.icon_color(current_theme(), subtle=True)
        self.follow_check.setIcon(icons.make("arrow_down", col, ic_sz))
        self.follow_check.setIconSize(QSize(ic_sz, ic_sz))

    def _refresh_icons(self):
        btn_sz = scaled_px(26, minimum=22)
        ic_sz = scaled_px(14, minimum=12)
        for btn in (self.follow_check, self.clear_btn, self.close_btn):
            btn.setFixedSize(btn_sz, btn_sz)
        subtle = themes.icon_color(current_theme(), subtle=True)
        self._sync_follow_style()
        self.clear_btn.setIcon(icons.make("trash", subtle, ic_sz))
        self.clear_btn.setIconSize(QSize(ic_sz, ic_sz))
        self.close_btn.setIcon(icons.make("close", subtle, ic_sz))
        self.close_btn.setIconSize(QSize(ic_sz, ic_sz))
        e_sz = scaled_px(28, minimum=22)
        self._empty_icon.setPixmap(icons.make("inbox", themes.resolve(current_theme())["text_dim"], e_sz).pixmap(e_sz, e_sz))

    def _sync_empty_view(self):
        has_content = not self.view.document().isEmpty()
        target = self.view if has_content else self._empty_pane
        if self._body_stack.currentWidget() is not target:
            self._body_stack.setCurrentWidget(target)

    def set_color(self, color):
        self._dot.set_color(color)

    def set_title(self, title):
        if self.title_label.text() != title:
            self.title_label.setText(title)

    def set_status(self, text, color=None):
        if self.status_label.text() != text:
            self.status_label.setText(text)
        if color != self._status_color:
            self._status_color = color
            pal = self.status_label.palette()
            resolved = color or themes.resolve(current_theme())["text_dim"]
            pal.setColor(QPalette.WindowText, QColor(resolved))
            self.status_label.setPalette(pal)

    def _at_bottom(self):
        bar = self.view.verticalScrollBar()
        return bar.value() >= bar.maximum() - 4

    def _scroll_bottom(self):
        bar = self.view.verticalScrollBar()
        bar.setValue(bar.maximum())

    def _write_html_chunk(self, lines):
        if len(lines) == 1:
            self.view.appendHtml(lines[0])
        elif lines:
            # 按段落拼：<br> 只产生一个文本块，会让 maximumBlockCount 失效
            self.view.appendHtml(
                '<p style="margin:0">' + '</p><p style="margin:0">'.join(lines) + "</p>"
            )

    def append_html_lines(self, lines, follow=True):
        lines = [line for line in lines if line]
        if not lines:
            return
        if self._rendering_chunks:
            self._pending_tail.extend(lines)
            return
        stick = follow and self.follow_check.isChecked() and self._at_bottom()
        self._write_html_chunk(lines)
        self._sync_empty_view()
        if stick:
            self._scroll_bottom()

    def set_html_lines(self, lines, follow=True, chunk_size=RERENDER_CHUNK_SIZE):
        self._render_gen += 1
        gen = self._render_gen
        self._pending_tail.clear()
        clean = [line for line in lines if line]
        chunk_size = max(50, int(chunk_size or RERENDER_CHUNK_SIZE))
        if len(clean) <= chunk_size:
            self._rendering_chunks = False
            self.view.setUpdatesEnabled(False)
            try:
                self.view.clear()
                if clean:
                    self._write_html_chunk(clean)
                if follow and self.follow_check.isChecked():
                    self._scroll_bottom()
            finally:
                self.view.setUpdatesEnabled(True)
            self._sync_empty_view()
            return

        # 超过单帧安全阈值时分片异步写入，首片立即渲染，后续按事件循环切片追赶
        self._rendering_chunks = True
        self.view.setUpdatesEnabled(False)
        try:
            self.view.clear()
            self._write_html_chunk(clean[:chunk_size])
            if follow and self.follow_check.isChecked():
                self._scroll_bottom()
        finally:
            self.view.setUpdatesEnabled(True)
        self._sync_empty_view()

        offset = [chunk_size]

        def _pump():
            if gen != self._render_gen:
                return
            start = offset[0]
            end = min(len(clean), start + chunk_size)
            self.view.setUpdatesEnabled(False)
            try:
                self._write_html_chunk(clean[start:end])
                offset[0] = end
                if offset[0] >= len(clean):
                    self._rendering_chunks = False
                    if self._pending_tail:
                        tail = list(self._pending_tail)
                        self._pending_tail.clear()
                        self._write_html_chunk(tail)
                    if follow and self.follow_check.isChecked():
                        self._scroll_bottom()
                    return
            finally:
                self.view.setUpdatesEnabled(True)
            QTimer.singleShot(RERENDER_CHUNK_DELAY_MS, self, _pump)

        QTimer.singleShot(RERENDER_CHUNK_DELAY_MS, self, _pump)

    def clear(self):
        self._render_gen += 1
        self._rendering_chunks = False
        self._pending_tail.clear()
        self.view.clear()
        self._sync_empty_view()

    def refresh_theme(self, color):
        self.setMinimumWidth(scaled_px(180))
        self._dot.refresh_scale()
        self._refresh_icons()
        self.set_color(color)
        # 按新主题重设状态文字色
        prev_color = self._status_color
        self._status_color = object()
        self.set_status(self.status_label.text(), prev_color)
        self.view.setFont(_mono_font())


class MultiColumnLogBoard(QFrame):
    """工具栏 + 横向 QSplitter（每列一个项目）。"""

    auto_open_toggled = Signal(bool)
    rerender_requested = Signal()
    columns_changed = Signal()
    start_requested = Signal()

    def __init__(self, auto_open=True, parent=None):
        super().__init__(parent)
        self.setObjectName("logCard")
        self._columns = {}
        self._catalog = []  # [(key, title)]
        self._user_closed_runs = {}
        self._manual_columns = set()
        self._core_user_closed_idle = False
        self._core_user_opened_live = False
        self._live_runs = {}
        self._live_sig = ()
        self._color_fn = None
        self._backfill_fn = None
        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 10, 12, 10)
        outer.setSpacing(8)

        bar = QHBoxLayout()
        bar.setSpacing(8)
        self._bar = bar
        title = QLabel("实时日志")
        title.setObjectName("sectionTitleCard")
        self.count_label = QLabel("")
        self.count_label.setObjectName("hintLabel")

        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索日志关键字…")
        self.search.setClearButtonEnabled(True)
        self.search.setMinimumWidth(scaled_px(160))
        self.search.setMaximumWidth(scaled_px(250))
        self._search_icon_action = self.search.addAction(
            icons.make("search", themes.icon_color(current_theme(), subtle=True), scaled_px(14, minimum=12)),
            QLineEdit.LeadingPosition,
        )
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(120)
        self._search_timer.timeout.connect(self.rerender_requested.emit)
        self.search.textChanged.connect(lambda *_: self._search_timer.start())

        self.level_combo = QComboBox()
        self.level_combo.setToolTip("按日志级别快速过滤")
        self.level_combo.addItem("全部级别", "all")
        self.level_combo.addItem("警告/错误", "warn")
        self.level_combo.addItem("仅错误", "error")
        self.level_combo.currentIndexChanged.connect(lambda *_: self.rerender_requested.emit())

        self.add_combo = QComboBox()
        self.add_combo.setMinimumWidth(scaled_px(110))
        self.add_btn = AnimatedButton("打开列", variant="mini")
        self.add_btn.clicked.connect(self._on_add_clicked)

        # 隐藏的兼容 CheckBox（保持历史调用方读写 .auto_open_check / .autoscroll_check 不变）
        self.auto_open_check = QCheckBox("运行时自动开启", self)
        self.auto_open_check.setChecked(bool(auto_open))
        self.auto_open_check.hide()
        self.auto_open_check.toggled.connect(self.auto_open_toggled.emit)

        self.autoscroll_check = QCheckBox("自动滚动", self)
        self.autoscroll_check.setChecked(True)
        self.autoscroll_check.hide()

        self.options_btn = QPushButton("")
        self.options_btn.setObjectName("iconBtn")
        self.options_btn.setCursor(Qt.PointingHandCursor)
        self.options_btn.setToolTip("日志选项（自动开启 / 自动滚动 / 清空全部）")
        self.options_btn.clicked.connect(self._open_options_menu)
        self._refresh_board_icons()

        bar.addWidget(title)
        bar.addWidget(self.count_label)
        bar.addSpacing(4)
        bar.addWidget(self.search, 1)
        bar.addWidget(self.level_combo)
        bar.addStretch(1)
        bar.addWidget(self.add_combo)
        bar.addWidget(self.add_btn)
        bar.addWidget(self.options_btn)
        outer.addLayout(bar)

        self.splitter = QSplitter(Qt.Horizontal)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.setHandleWidth(6)
        outer.addWidget(self.splitter, 1)

        self.empty_hint = QWidget()
        hint_layout = QVBoxLayout(self.empty_hint)
        hint_layout.setAlignment(Qt.AlignCenter)
        hint = QLabel("没有打开的日志列")
        hint.setObjectName("pagePlaceholder")
        hint.setAlignment(Qt.AlignCenter)
        open_core = AnimatedButton("打开系统日志", variant="mini")
        open_core.clicked.connect(lambda: self.open_column(CORE_KEY, CORE_TITLE, None, manual=True))
        hint_layout.addWidget(hint)
        hint_layout.addWidget(open_core, 0, Qt.AlignCenter)
        outer.addWidget(self.empty_hint, 1)
        self._sync_empty()

    # -- 兼容旧接口 -----------------------------------------------------------
    @property
    def log_view(self):
        """任意一列的文本区（系统日志列优先）；没有列时返回一个隐藏的占位。"""
        col = self._columns.get(CORE_KEY) or next(iter(self._columns.values()), None)
        if col is not None:
            return col.view
        if not hasattr(self, "_dummy_view"):
            self._dummy_view = QPlainTextEdit()
            self._dummy_view.setMaximumBlockCount(1)
        return self._dummy_view

    def keyword(self):
        return self.search.text().strip().lower()

    def level_filter(self):
        return self.level_combo.currentData() or "all"

    def accepts(self, event):
        lvl_filter = self.level_filter()
        if lvl_filter != "all":
            lvl = str(event.get("level", "info") or "info").lower()
            if lvl_filter == "error" and lvl != "error":
                return False
            if lvl_filter == "warn" and lvl not in ("warn", "warning", "error"):
                return False
        word = self.keyword()
        if not word:
            return True
        hay = "{0} {1} {2}".format(
            event.get("project", ""), event.get("level", ""), event.get("message", "")
        ).lower()
        return word in hay

    # -- 列管理 ---------------------------------------------------------------
    def set_column_providers(self, color_fn=None, backfill_fn=None):
        """注册按列键取色和回填最近历史的方法（打开列 Dropdown / 系统日志按钮共用）。"""
        self._color_fn = color_fn
        self._backfill_fn = backfill_fn

    def set_catalog(self, items):
        """items: [(key, title)]，供「打开列」下拉用。"""
        items = [(CORE_KEY, CORE_TITLE)] + [(k, t) for k, t in items if k != CORE_KEY]
        if items == self._catalog:
            return
        self._catalog = items
        current = self.add_combo.currentData()
        self.add_combo.blockSignals(True)
        self.add_combo.clear()
        for key, label in items:
            self.add_combo.addItem(label, key)
        idx = self.add_combo.findData(current)
        self.add_combo.setCurrentIndex(max(0, idx))
        self.add_combo.blockSignals(False)

    def column_keys(self):
        return list(self._columns.keys())

    def has_column(self, key):
        return key in self._columns

    def column(self, key):
        return self._columns.get(key)

    def _title_for(self, key):
        for k, t in self._catalog:
            if k == key:
                return t
        return CORE_TITLE if key == CORE_KEY else key

    def _sync_empty(self):
        has = bool(self._columns)
        self.splitter.setVisible(has)
        self.empty_hint.setVisible(not has)
        self.count_label.setText("{0} 列".format(len(self._columns)) if has else "")
        self.columns_changed.emit()

    def _on_add_clicked(self):
        key = self.add_combo.currentData()
        if key:
            self._user_closed_runs.pop(key, None)
            self.open_column(key, self._title_for(key), None, focus=True, manual=True)

    def open_column(self, key, title, color, backfill_lines=None, focus=False, manual=False):
        if manual:
            if key == CORE_KEY:
                self._core_user_closed_idle = False
                if self._live_runs:
                    self._core_user_opened_live = True
            else:
                self._manual_columns.add(key)
        col = self._columns.get(key)
        if col is not None:
            if focus:
                col.view.setFocus()
            return col
        if color is None and self._color_fn is not None:
            color = self._color_fn(key)
        if backfill_lines is None and self._backfill_fn is not None:
            backfill_lines = self._backfill_fn(key)
        default_dot = themes.resolve(current_theme())["nav_text"]
        col = LogColumn(key, title or self._title_for(key), color or default_dot)
        col.close_requested.connect(lambda k: self.close_column(k, user_initiated=True))
        col.start_requested.connect(self.start_requested.emit)
        self._columns[key] = col
        self.splitter.addWidget(col)
        if backfill_lines:
            col.set_html_lines(backfill_lines, follow=True)
        # 新列与老列平分宽度：先均分，用户之后拖分隔条再自己调
        count = self.splitter.count()
        self.splitter.setSizes([1000] * count)
        self._sync_empty()
        return col

    def close_column(self, key, user_initiated=False):
        col = self._columns.pop(key, None)
        self._manual_columns.discard(key)
        if user_initiated and key == CORE_KEY:
            if self._live_runs:
                self._core_user_opened_live = False
            else:
                self._core_user_closed_idle = True
        if col is None:
            return
        if user_initiated:
            run_id = self._live_runs.get(key)
            if run_id:
                self._user_closed_runs[key] = run_id
        # 立即作废正在进行的异步分片写入，避免关闭中的列继续占用主线程
        col._render_gen += 1
        col._rendering_chunks = False
        col._pending_tail.clear()
        col.setParent(None)
        col.deleteLater()
        count = self.splitter.count()
        if count:
            self.splitter.setSizes([1000] * count)
        self._sync_empty()

    def clear_all(self):
        for col in self._columns.values():
            col.clear()

    # -- 事件路由 ---------------------------------------------------------------
    def route_key(self, project):
        project = str(project or CORE_KEY)
        if project in self._columns:
            return project
        return CORE_KEY if CORE_KEY in self._columns else None

    def route_event_html(self, project, html):
        key = self.route_key(project)
        if key is None:
            return False
        self._columns[key].append_html_lines([html], follow=self.autoscroll_check.isChecked())
        return True

    def append_batch(self, by_project, follow=True):
        """by_project: {project: [html, ...]}，按列分发一整批。"""
        follow = follow and self.autoscroll_check.isChecked()
        grouped = {}
        for project, lines in by_project.items():
            key = self.route_key(project)
            if key is not None:
                grouped.setdefault(key, []).extend(lines)
        for key, lines in grouped.items():
            self._columns[key].append_html_lines(lines, follow=follow)

    def rerender_all(self, events, html_for_event, limit=2000):
        """按各列自己的来源 + 级别 + 关键字重画（倒序早停收集 + 分片异步写入，不阻塞主线程）。"""
        if not self._columns:
            return
        limit = max(1, int(limit or 2000))
        lvl_filter = self.level_filter()
        word = self.keyword()
        per_col = {key: [] for key in self._columns}
        remaining = set(per_col.keys())
        seq = events if isinstance(events, (list, tuple)) else list(events)
        for event in reversed(seq):
            if not remaining:
                break
            key = self.route_key(event.get("project"))
            if key is None or key not in remaining:
                continue
            if lvl_filter != "all":
                lvl = str(event.get("level", "info") or "info").lower()
                if lvl_filter == "error" and lvl != "error":
                    continue
                if lvl_filter == "warn" and lvl not in ("warn", "warning", "error"):
                    continue
            if word:
                hay = "{0} {1} {2}".format(
                    event.get("project", ""), event.get("level", ""), event.get("message", "")
                ).lower()
                if word not in hay:
                    continue
            bucket = per_col[key]
            bucket.append(event)
            if len(bucket) >= limit:
                remaining.discard(key)
        follow = self.autoscroll_check.isChecked()
        for key, col in self._columns.items():
            matched = per_col[key]
            matched.reverse()
            col.set_html_lines(
                [html_for_event(e) for e in matched],
                follow=follow,
            )

    # -- 运行态同步 -------------------------------------------------------------
    def sync_running_projects(self, runs, info_fn, status_fn, backfill_fn=None, chain_running=False):
        """runs: supervisor 快照里的 runs；info_fn(key)->(title,color)；status_fn(status)->(text,color)。

        自动开关规则：
        - 项目开始运行时自动打开该项目日志列；项目不再运行时自动关闭（用户手动点开的不强制关闭）；
        - 有项目任务运行时自动关闭「系统日志」（除非期间用户手动重新点开）；
        - 所有任务都结束后自动重新开启「系统日志」，非运行项目列收起。
        """
        live = {}
        for key, run in (runs or {}).items():
            if not isinstance(run, dict):
                continue
            status = run.get("status")
            is_active = is_run_live(run) or (
                status == "pending" and bool(run.get("started_at")) and not run.get("finished_at")
            )
            if is_active:
                live[key] = run.get("run_id") or ""
        live_sig = tuple(sorted(live.items()))
        if live_sig != self._live_sig:
            # 切换运行任务集合时（如空闲→单任务、并行→仅剩单任务、任务切换），重置手动留存的系统日志标记
            if live:
                self._core_user_opened_live = False
            self._live_sig = live_sig
        self._live_runs = live
        # 同一个键换了新的 run_id = 新一轮运行：之前用户关掉的记号作废
        for key in list(self._user_closed_runs):
            if live.get(key) != self._user_closed_runs[key]:
                self._user_closed_runs.pop(key, None)

        single_live = len(live) == 1
        if self.auto_open_check.isChecked() or single_live:
            for key, run_id in live.items():
                if key in self._columns or self._user_closed_runs.get(key) == run_id:
                    continue
                title, color = info_fn(key)
                lines = backfill_fn(key) if backfill_fn is not None else None
                self.open_column(key, title, color, backfill_lines=lines)
            for key in list(self._columns.keys()):
                if key == CORE_KEY or key in live or key in self._manual_columns:
                    continue
                self.close_column(key, user_initiated=False)

        if live:
            self._core_user_closed_idle = False
            if CORE_KEY in self._columns and not self._core_user_opened_live:
                self.close_column(CORE_KEY, user_initiated=False)
        elif not chain_running:
            self._core_user_opened_live = False
            if CORE_KEY not in self._columns and not self._core_user_closed_idle:
                title, color = info_fn(CORE_KEY)
                lines = backfill_fn(CORE_KEY) if backfill_fn is not None else None
                self.open_column(CORE_KEY, title, color, backfill_lines=lines)

        for key, col in self._columns.items():
            if key == CORE_KEY:
                continue
            run = (runs or {}).get(key)
            if isinstance(run, dict):
                text, color = status_fn(run.get("status", "pending"))
                col.set_status(text, color)
            else:
                col.set_status("", None)

    def _refresh_board_icons(self):
        btn_sz = scaled_px(28, minimum=24)
        ic_sz = scaled_px(15, minimum=12)
        subtle = themes.icon_color(current_theme(), subtle=True)
        self.options_btn.setFixedSize(btn_sz, btn_sz)
        self.options_btn.setIcon(icons.make("more", subtle, ic_sz))
        self.options_btn.setIconSize(QSize(ic_sz, ic_sz))
        if hasattr(self, "_search_icon_action"):
            self._search_icon_action.setIcon(icons.make("search", subtle, scaled_px(14, minimum=12)))

    def _open_options_menu(self):
        menu = QMenu(self)
        act_auto = QAction("运行时自动开启项目日志列", menu)
        act_auto.setCheckable(True)
        act_auto.setChecked(self.auto_open_check.isChecked())
        act_auto.toggled.connect(self.auto_open_check.setChecked)
        menu.addAction(act_auto)

        act_scroll = QAction("新日志自动滚动到底部", menu)
        act_scroll.setCheckable(True)
        act_scroll.setChecked(self.autoscroll_check.isChecked())
        act_scroll.toggled.connect(self.autoscroll_check.setChecked)
        menu.addAction(act_scroll)

        menu.addSeparator()
        act_clear = QAction("清空全部日志列", menu)
        act_clear.triggered.connect(self.clear_all)
        menu.addAction(act_clear)
        menu.exec(self.options_btn.mapToGlobal(self.options_btn.rect().bottomLeft()))

    def refresh_theme(self, color_fn=None):
        self._refresh_board_icons()
        for key, col in self._columns.items():
            color = color_fn(key) if color_fn is not None else None
            col.refresh_theme(color or "#8b97ad")
        for btn in (self.add_btn,):
            btn.set_variant(btn.variant_name)
