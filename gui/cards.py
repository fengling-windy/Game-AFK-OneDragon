"""项目 / 任务卡片（运行顺序页用；总览页的舞台不再放卡片）。

从 gui/main.py 拆出来，免得 run_order_page 反过来 import main 造成循环依赖。
"""

from PySide6.QtCore import QPoint, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QAbstractButton,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
)

from afk_core import project_ops
from afk_core.chain_planner import is_run_busy, is_run_live
from gui import icons, themes
from gui.modern import (
    AccentBar,
    AnimatedButton,
    AnimatedPill,
    ElidedLabel,
    HoverGlowCard,
    current_theme,
    scaled_px,
)

STATUS_TEXT = {
    "success": "完成",
    "success_unverified": "完成(未校验)",
    "running": "运行中",
    "pending": "等待",
    "failed": "失败",
    "hang": "卡死",
    "stopped": "已停止",
}

# 还没收尾的状态：卡片上「启动」置灰、「停止」可点。hang（卡死）也算在跑，
# 否则卡住时反而点不到「停止」。
BUSY_STATUSES = ("pending", "running", "hang")

# 没有 pid/exit/message 可显示时的详情行文案。必须按状态给，不能统一写
# 「运行中…」，否则排队中的卡片会显示成「等待 / 运行中...」自相矛盾。
STATUS_DETAIL_FALLBACK = {
    "running": "运行中…",
    "success": "已完成",
    "success_unverified": "已完成（未校验）",
    "pending": "等待启动",
    "failed": "已失败",
    "stopped": "已停止",
    "hang": "无响应",
}


def _theme_status_colors(theme=None):
    """当前主题下的状态色表（卡片状态点、状态文字）。

    历史缺陷：STATUS_COLORS 是一份写死的深色配色，状态文字直接
    `setStyleSheet("color: ...")`。切到浅色主题后 #34d399 / #60a5fa 落在白卡上
    对比度只有 1.9 / 2.5，状态几乎看不见（7 个状态全部低于 WCAG AA 的 4.5）。
    这里按主题取表，深浅两套都由 gui/themes.py 给。
    """
    name = themes.normalize_theme(theme or current_theme())
    return themes.STATUS_PALETTE.get(name, themes.STATUS_PALETTE[themes.DEFAULT_THEME])


# apply_spec 的哨兵值：区分「没传 on_gui」和「显式传 None（这个项目没有界面入口）」
_UNSET = object()

CARDS_MIN_HEIGHT = 120


class ProjectCard(HoverGlowCard):
    # 按住卡片移动超过这么多像素才算拖拽（避免点按钮/微抖动误触发重排）
    DRAG_THRESHOLD = 6

    # 卡片被拖动、移动、松手；参数是该卡的 key / 全局坐标
    drag_started = Signal(str)
    drag_moved = Signal(str, QPoint)
    drag_finished = Signal(str)

    def __init__(
        self,
        key,
        spec,
        color,
        on_start,
        on_stop,
        on_logs,
        on_gui=None,
        on_parallel=None,
        on_unparallel=None,
        on_remove=None,
        config_options=None,
        current_config="",
        on_config_change=None,
        base_project=None,
        parent=None,
    ):
        super().__init__(parent)
        self.key = key
        self.base_project = base_project or key
        self.spec = spec
        self.color = color
        self.on_start = on_start
        self.on_stop = on_stop
        self.on_logs = on_logs
        self.on_gui = on_gui
        self.on_parallel = on_parallel
        self.on_unparallel = on_unparallel
        self.on_remove = on_remove
        self.on_config_change = on_config_change
        self._updating_config = False
        self._parallel = False
        self._parallel_pending = False
        self._press_pos = None
        self._dragging = False
        self._state_sig = None
        self.setObjectName("card")
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

        outer_h = QHBoxLayout(self)
        outer_h.setContentsMargins(0, 0, 0, 0)
        outer_h.setSpacing(0)

        # 左侧 3px 竖向品牌强调条（与导航栏/项目配置页统一视觉语言）
        accent = AccentBar(color, radius=1.5, parent=self)
        accent.setFixedWidth(scaled_px(3, minimum=3))
        accent.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Expanding)
        accent_wrap = QVBoxLayout()
        accent_wrap.setContentsMargins(0, 10, 0, 10)
        accent_wrap.addWidget(accent)
        outer_h.addLayout(accent_wrap)
        self.accent = accent

        layout = QVBoxLayout()
        layout.setContentsMargins(12, 11, 12, 11)
        layout.setSpacing(8)
        outer_h.addLayout(layout, 1)

        head = QHBoxLayout()
        head.setSpacing(6)
        display_name = str(spec.get("display_name", key))
        short_name = project_ops.project_nav_name(self.base_project, spec)
        self.name_label = ElidedLabel(short_name, min_width=72)
        self.name_label.setObjectName("cardName")
        if display_name != self.name_label.text():
            self.name_label.setToolTip(display_name)
        head.addWidget(self.name_label, 1)
        self.instance_pill = None
        if self.key != self.base_project:
            suffix = "#" + self.key.split("#", 1)[1] if "#" in self.key else self.key
            pill = QLabel(suffix)
            pill.setObjectName("configPill")
            pill.setToolTip("同一项目的第 {0} 个配置任务（任务 ID: {1}）".format(suffix.lstrip("#"), self.key))
            head.addWidget(pill)
            self.instance_pill = pill
        self.setCursor(Qt.OpenHandCursor)

        # 无框色点状态指示（去重胶囊套卡片的臃肿感）
        self._status_text = "等待"
        self._status_color = _theme_status_colors()["pending"]
        self.status_pill = AnimatedPill(
            self._status_text, self._status_color, badge_style="dot", parent=self
        )
        self.status_label = self.status_pill
        head.addWidget(self.status_pill)

        # 右上角 ⋯ 菜单按钮（收纳 界面 / 日志 / 移除）
        self.more_btn = QPushButton("")
        self.more_btn.setObjectName("iconBtn")
        self.more_btn.setCursor(Qt.PointingHandCursor)
        self.more_btn.setToolTip("更多操作（界面 / 日志 / 移除）")
        self.more_btn.clicked.connect(self._open_more_menu)
        self.close_btn = self.more_btn
        head.addWidget(self.more_btn)
        layout.addLayout(head)

        # 详情与尝试次数并排同行（空闲等待态隐藏，避免与标题栏「● 等待」重复）
        self._detail_wrap = QFrame()
        self._detail_wrap.setStyleSheet("background: transparent; border: none;")
        detail_row = QHBoxLayout(self._detail_wrap)
        detail_row.setContentsMargins(0, 0, 0, 0)
        detail_row.setSpacing(8)
        self.detail_label = ElidedLabel("", min_width=60)
        self.detail_label.setObjectName("cardDetail")
        self.attempt_label = QLabel("")
        self.attempt_label.setObjectName("cardAttempt")
        detail_row.addWidget(self.detail_label, 1)
        detail_row.addWidget(self.attempt_label, 0, Qt.AlignVCenter)
        self._detail_wrap.hide()
        layout.addWidget(self._detail_wrap)

        # 配置文件 / 实例选择行（自定义脚本卡片显示脚本类型与参数摘要而非游戏配置下拉）
        self._is_script_card = bool((spec or {}).get("_is_script") or (spec or {}).get("launch_type") == "script")
        cfg_row = QHBoxLayout()
        cfg_row.setContentsMargins(0, 0, 0, 0)
        cfg_row.setSpacing(6)
        cfg_cap = QLabel("脚本" if self._is_script_card else "配置")
        cfg_cap.setObjectName("hintLabel")
        self.config_combo = QComboBox()
        self.config_combo.setToolTip("指定本次任务运行使用的配置文件/实例")
        self.config_combo.currentIndexChanged.connect(self._on_config_selected)
        cfg_row.addWidget(cfg_cap)
        if self._is_script_card:
            self.config_combo.hide()
            script_info = (spec or {}).get("_script") or {}
            ext_label = (str(script_info.get("ext") or "").lstrip(".").upper() or "SCRIPT")
            path_short = str(script_info.get("path") or (spec or {}).get("path") or "")
            summary_text = "[{0}] {1}".format(ext_label, path_short)
            if current_config:
                summary_text += " ({0})".format(current_config)
            self._script_meta_label = ElidedLabel(summary_text, min_width=60)
            self._script_meta_label.setObjectName("cardDetail")
            self._script_meta_label.setToolTip(str(script_info.get("resolved_path") or path_short))
            cfg_row.addWidget(self._script_meta_label, 1)
        else:
            self._script_meta_label = None
            cfg_row.addWidget(self.config_combo, 1)
        layout.addLayout(cfg_row)
        self.set_config_options(config_options or [], current_config)

        # 底部左侧动态主操作按钮（启动/停止）+ 右下角常显并行操作按钮（并行后仍保留以便继续并行 3 个及以上任务）
        buttons = QHBoxLayout()
        buttons.setSpacing(6)
        self.action_btn = AnimatedButton("启动", variant="mini", parent=self)
        self.action_btn.clicked.connect(self._on_primary_action)
        self.start_btn = self.action_btn
        self.stop_btn = self.action_btn

        self.parallel_btn = AnimatedButton("并行", variant="parallel", parent=self)
        self.parallel_btn.setObjectName("parallel")
        self.parallel_btn.setCheckable(True)
        self.parallel_btn.setToolTip("与相邻任务同时运行：依次点击相邻卡片右下角「并行」（支持 3 个及以上任务）")
        self.parallel_btn.clicked.connect(self._on_parallel_btn_clicked)
        if self.on_parallel is None:
            self.parallel_btn.hide()

        self._gui_cooldown = False
        buttons.addWidget(self.action_btn)
        buttons.addStretch(1)
        buttons.addWidget(self.parallel_btn)
        layout.addLayout(buttons)
        self._refresh_more_icon()
        self._apply_enabled()

    def _refresh_more_icon(self):
        btn_sz = scaled_px(24, minimum=20)
        ic_sz = scaled_px(14, minimum=12)
        self.more_btn.setFixedSize(btn_sz, btn_sz)
        self.more_btn.setIcon(icons.make("more", themes.icon_color(current_theme(), subtle=True), ic_sz))
        self.more_btn.setIconSize(QSize(ic_sz, ic_sz))

    def _on_primary_action(self):
        if getattr(self, "_busy", False):
            if self.on_stop:
                self.on_stop(self.key)
        else:
            if self.on_start:
                self.on_start(self.key)

    def _trigger_gui(self):
        if self.on_gui is None or self._gui_cooldown:
            return
        self._gui_cooldown = True
        self.on_gui(self.key)
        QTimer.singleShot(1500, self, lambda: setattr(self, "_gui_cooldown", False))

    def _on_parallel_btn_clicked(self):
        if self.on_parallel is None:
            return
        # 还原按钮勾选态，由上层状态机决定最终选中态（避免弹出菜单或取消时视觉错位）
        self.parallel_btn.blockSignals(True)
        self.parallel_btn.setChecked(self._parallel or self._parallel_pending)
        self.parallel_btn.blockSignals(False)
        try:
            self.on_parallel(self.key, self.parallel_btn)
        except TypeError:
            self.on_parallel(self.key)

    def _open_more_menu(self):
        menu = QMenu(self)
        if self.on_gui is not None:
            act_gui = QAction("打开项目界面", menu)
            act_gui.triggered.connect(self._trigger_gui)
            menu.addAction(act_gui)
        act_logs = QAction("查看此任务日志", menu)
        act_logs.triggered.connect(lambda: self.on_logs(self.key) if self.on_logs else None)
        menu.addAction(act_logs)
        if self.on_unparallel is not None and self._parallel and self.is_enabled():
            act_unpar = QAction("取消并行", menu)
            act_unpar.triggered.connect(lambda: self.on_unparallel(self.key))
            menu.addAction(act_unpar)
        if self.on_remove is not None:
            menu.addSeparator()
            act_rm = QAction("从运行列表移除", menu)
            act_rm.triggered.connect(lambda: self.on_remove(self.key))
            menu.addAction(act_rm)
        menu.exec(self.more_btn.mapToGlobal(self.more_btn.rect().bottomLeft()))

    # -- 启用状态 -----------------------------------------------------------
    @staticmethod
    def _set_text_if_changed(label, text):
        """文本没变就不写控件（setText 会触发重排，300ms 轮询下纯属浪费）。"""
        if label.text() != text:
            label.setText(text)

    @staticmethod
    def _set_tooltip_if_changed(widget, tip):
        if widget.toolTip() != tip:
            widget.setToolTip(tip)

    @staticmethod
    def _set_enabled_if_changed(widget, enabled):
        enabled = bool(enabled)
        if widget.isEnabled() != enabled:
            widget.setEnabled(enabled)

    def _set_status_text(self, text, color):
        """写状态文字与颜色，并记住上次画的内容（没变就不碰控件）。

        _poll 每 300ms 对每张卡调一次 update_state，而 setText/setStyleSheet
        都会让 Qt 重算样式（实测 5 张卡空转 20 轮打了 100 次 setStyleSheet、
        3.0ms/轮）。缓存必须和控件内容一起改：`_apply_enabled` 也会直接写这
        个标签（写「已禁用」），漏同步缓存的话，恢复启用后 update_state 会
        以为「还是等待」而跳过写入，卡片永远停在「已禁用」（冒烟实测）。
        """
        if text == self._status_text and color == self._status_color:
            return
        self._status_text = text
        self._status_color = color
        self.status_pill.set_state(text, color)

    def _apply_enabled(self, busy=None):
        """enabled: false 时把卡片标灰、禁用启动按钮并说明原因。

        busy 传 None 表示不清楚当前有没有在跑，沿用上一次算出来的值。
        """
        enabled = bool((self.spec or {}).get("enabled", True))
        self._enabled = enabled
        self._state_sig = None
        if enabled:
            tip = ""
            if self._status_text == "已禁用":
                pending_color = _theme_status_colors()["pending"]
                self._set_status_text("等待", pending_color)
                self._set_text_if_changed(self.detail_label, "")
                self._detail_wrap.hide()
        else:
            tip = "注册表里这个项目是 enabled: false，跑链时会跳过；要启用请到「项目配置」改成 true"
            self._set_status_text("已禁用", _theme_status_colors()["pending"])
            self._set_text_if_changed(self.detail_label, "已在项目配置中禁用")
            self._set_text_if_changed(self.attempt_label, "")
            self._detail_wrap.show()
        self._set_tooltip_if_changed(self.start_btn, tip)
        self._set_enabled_if_changed(self.parallel_btn, enabled)
        self._set_tooltip_if_changed(
            self.parallel_btn,
            tip or "与相邻的项目同时运行：两张相邻的卡各点一次",
        )
        # 禁用也要留着「停止」：用户取消勾选时，之前启动的进程不会自己退出。
        self._apply_buttons(busy=busy)

    def is_enabled(self):
        return bool(getattr(self, "_enabled", True))

    # -- 启动 / 停止动态单按钮 ------------------------------------------------
    def _apply_buttons(self, busy=None):
        """未运行时显示「启动」，运行中切换为红色「停止」，不显示无意义的禁用停止按钮。"""
        if busy is None:
            busy = bool(getattr(self, "_busy", False))
        self._busy = bool(busy)
        enabled = self.is_enabled()
        if self._busy:
            self._set_text_if_changed(self.action_btn, "停止")
            if self.action_btn.variant_name != "danger":
                self.action_btn.set_variant("danger")
            self._set_enabled_if_changed(self.action_btn, True)
            self._set_tooltip_if_changed(self.action_btn, "停止此任务（会连同子进程一起结束）")
        else:
            self._set_text_if_changed(self.action_btn, "启动")
            if self.action_btn.variant_name != "mini":
                self.action_btn.set_variant("mini")
            self._set_enabled_if_changed(self.action_btn, enabled)
            self._set_tooltip_if_changed(
                self.action_btn,
                "" if enabled else "项目已在注册表禁用，请到「项目配置」开启",
            )

    # -- 并行状态 -----------------------------------------------------------
    def set_parallel(self, active, pending=False):
        """右下角常显并行按钮：并行后仍保留，支持继续与相邻任务合并为 3+ 并行或取消并行。"""
        self._parallel = bool(active)
        self._parallel_pending = bool(pending)
        self.parallel_btn.blockSignals(True)
        self.parallel_btn.setChecked(self._parallel or self._parallel_pending)
        self.parallel_btn.blockSignals(False)
        if self.on_parallel is not None:
            self.parallel_btn.show()
        else:
            self.parallel_btn.hide()
        if self._parallel_pending:
            text = "待配对…"
            tip = "请点击相邻卡片右下角「并行」完成合并（支持 3 个及以上任务并行），或再次点此取消"
        elif self._parallel:
            text = "并行"
            tip = "已在并行组中：点击可继续合并相邻任务，或移出当前并行组"
        else:
            text = "并行"
            tip = "与相邻任务同时运行：依次点击相邻卡片右下角「并行」"
        self.parallel_btn.setText(text)
        self.parallel_btn.setToolTip(tip)

    def is_parallel(self):
        return self._parallel

    def is_parallel_pending(self):
        return self._parallel_pending

    # -- 整卡拖动排序 ---------------------------------------------------------
    def _is_interactive_child(self, widget):
        cur = widget
        while cur is not None and cur is not self:
            if isinstance(cur, (QAbstractButton, QComboBox)):
                return True
            cur = cur.parentWidget()
        return False

    def mousePressEvent(self, ev):
        if ev.button() == Qt.LeftButton and not self._is_interactive_child(self.childAt(ev.position().toPoint())):
            self._press_pos = ev.globalPosition().toPoint()
            self._dragging = False
            ev.accept()
            return
        super().mousePressEvent(ev)

    def mouseMoveEvent(self, ev):
        if self._press_pos is not None:
            pos = ev.globalPosition().toPoint()
            if not self._dragging:
                if (pos - self._press_pos).manhattanLength() >= self.DRAG_THRESHOLD:
                    self._dragging = True
                    self.setCursor(Qt.ClosedHandCursor)
                    self.drag_started.emit(self.key)
            if self._dragging:
                self.drag_moved.emit(self.key, pos)
            ev.accept()
            return
        super().mouseMoveEvent(ev)

    def mouseReleaseEvent(self, ev):
        if self._press_pos is not None and ev.button() == Qt.LeftButton:
            was_dragging = self._dragging
            self._press_pos = None
            self._dragging = False
            self.setCursor(Qt.OpenHandCursor)
            if was_dragging:
                self.drag_finished.emit(self.key)
            ev.accept()
            return
        super().mouseReleaseEvent(ev)

    def hideEvent(self, ev):
        if self._dragging:
            self._press_pos = None
            self._dragging = False
            self.setCursor(Qt.OpenHandCursor)
            # 切页隐藏卡片时仅重置本地拖拽态，不触发 drag_finished 避免误落盘
        super().hideEvent(ev)

    def apply_spec(self, spec, color=None, on_gui=_UNSET):
        """注册表里这个项目的显示名/颜色/gui 入口改了之后刷新卡片。

        历史缺陷：_reload_registry 只补新增卡片、删多余卡片，已存在的卡片一律
        沿用构造时的 spec——用户在「项目注册表」里改了 display_name 再保存，
        左侧导航和副标题都变了，项目卡上的名字还是旧的，看起来像没保存成功。
        颜色同理（settings.yaml 的 gui.project_colors 改完要跟着变）；
        「界面」按钮也一样，gui 段被删掉后按钮还留着，点下去照样去拉起一个
        已经没有界面入口的进程。
        """
        self.spec = spec or {}
        display_name = str(self.spec.get("display_name", self.key))
        short = project_ops.project_nav_name(self.base_project, self.spec)
        if self.name_label.text() != short:
            self.name_label.setText(short)
        self.name_label.setToolTip(display_name if display_name != short else "")
        if on_gui is not _UNSET:
            self.on_gui = on_gui
        if color and color != self.color:
            self.color = color
            self.accent.set_color(color)
        self._apply_enabled()

    def refresh_theme(self, color, run=None):
        """就地换肤：不销毁重建 C++ 控件，直接刷新色条、位图图标、按钮变体与状态色。"""
        self.accent.setFixedWidth(scaled_px(3, minimum=3))
        self._refresh_more_icon()
        if color:
            self.color = color
            self.accent.set_color(color)
        for btn in (self.action_btn, self.parallel_btn):
            btn.set_variant(btn.variant_name)
        self._state_sig = None
        self.update_state(run)
        self.update()

    def update_state(self, run):
        status = run.get("status", "pending") if run else "pending"
        enabled = self.is_enabled()
        theme = current_theme()
        if run is None:
            sig = (theme, enabled, None)
        else:
            sig = (
                theme,
                enabled,
                status,
                run.get("alive"),
                run.get("finished_at"),
                run.get("hanging"),
                run.get("pid"),
                run.get("exit_code"),
                run.get("last_message"),
                run.get("attempt", 1),
            )
        if sig == self._state_sig:
            return
        self._state_sig = sig

        live = is_run_live(run)
        if not enabled and (run is None or not live):
            self._apply_enabled(busy=live)
            self._state_sig = sig
            return
        self._apply_buttons(busy=is_run_busy(run))
        palette = _theme_status_colors()
        color = palette.get(status, palette["pending"])
        self._set_status_text(STATUS_TEXT.get(status, status), color)
        if run is None:
            self._set_text_if_changed(self.detail_label, "")
            self._set_text_if_changed(self.attempt_label, "")
            self._detail_wrap.hide()
            return
        parts = []
        if run.get("pid"):
            parts.append("pid={0}".format(run["pid"]))
        if run.get("exit_code") is not None:
            parts.append("exit={0}".format(run["exit_code"]))
        if run.get("last_message"):
            parts.append(run["last_message"][:110])
        detail = " | ".join(parts) if parts else STATUS_DETAIL_FALLBACK.get(status, "")
        self._set_text_if_changed(self.detail_label, detail)
        self._set_text_if_changed(self.attempt_label, "尝试 {0} 次".format(run.get("attempt", 1)))
        self._detail_wrap.setVisible(bool(detail or run.get("attempt")))

    def _on_config_selected(self, _index=0):
        if self._updating_config or self.on_config_change is None:
            return
        self.on_config_change(self.key, str(self.config_combo.currentData() or ""))

    def set_config_options(self, options, current=""):
        self._updating_config = True
        self.config_combo.blockSignals(True)
        try:
            self.config_combo.clear()
            self.config_combo.addItem("默认配置", "")
            seen = {""}
            for label, val in options or []:
                val_str = str(val)
                if val_str in seen:
                    continue
                seen.add(val_str)
                self.config_combo.addItem(str(label), val_str)
            cur = str(current or "")
            if cur and cur not in seen:
                self.config_combo.addItem(cur, cur)
            idx = self.config_combo.findData(cur)
            self.config_combo.setCurrentIndex(max(0, idx))
        finally:
            self.config_combo.blockSignals(False)
            self._updating_config = False


class CardsScrollArea(QScrollArea):
    """项目卡区域的滚动容器。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._content_height = 0
        self._row_height = 0
        self._row_spacing = 0

    def set_row_metrics(self, row_height, row_spacing):
        row_height = int(row_height)
        row_spacing = int(row_spacing)
        if (row_height, row_spacing) == (self._row_height, self._row_spacing):
            return
        self._row_height = row_height
        self._row_spacing = row_spacing
        self.updateGeometry()

    def snapped_height(self, available):
        available = int(available)
        if available <= 0 or self._row_height <= 0:
            return max(CARDS_MIN_HEIGHT, available)
        step = self._row_height + self._row_spacing
        rows = max(1, (available + self._row_spacing) // step)
        snapped = rows * step - self._row_spacing
        if snapped > available:
            rows = max(1, rows - 1)
            snapped = rows * step - self._row_spacing
        return max(CARDS_MIN_HEIGHT, snapped)

    def rows_for(self, height):
        if self._row_height <= 0:
            return 0
        step = self._row_height + self._row_spacing
        if height < self._row_height:
            return 0
        return max(1, (int(height) + self._row_spacing) // step)

    def set_content_height(self, height):
        height = int(height)
        if height == self._content_height:
            return
        self._content_height = height
        self.updateGeometry()

    def content_height(self):
        return self._content_height

    def sizeHint(self):
        hint = super().sizeHint()
        if self._content_height <= 0:
            return hint
        return QSize(hint.width(), self._content_height)

    def snap_height_for(self, available):
        return self.snapped_height(available)

    def minimumSizeHint(self):
        hint = super().minimumSizeHint()
        floor = CARDS_MIN_HEIGHT
        if self._row_height > 0:
            floor = max(floor, self._row_height)
        height = max(hint.height(), floor)
        return QSize(hint.width(), height)

