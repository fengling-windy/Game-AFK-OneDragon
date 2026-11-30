"""Auto-AFK GUI 现代主题与动效组件。

包含：
- APP_QSS_TEMPLATE / build_qss / apply_palette: 主题化 QSS 与基础调色板
  （颜色抽进 gui/themes.py 的设计令牌，深色/浅色共用同一份模板）
- AnimatedButton: 悬停/按压颜色过渡 + 点击涟漪 + 按压下沉
- SmoothScroller / enable_smooth_scroll: 滚轮平滑滚动（缓动动画）
- AnimatedTabBar / AnimatedTabWidget: Tab 切换滑动指示条 + 页面淡入
- StatusDot: 状态点呼吸脉冲
- AnimatedPill: 状态胶囊颜色渐变
- HoverGlowCard: 卡片悬停边框过渡
- CardBackground: 卡片背景（可选自定义背景图，带不透明度）
- fade_in_widget / fade_in_window: 淡入工具
"""

import logging
import math
import re
import time
from pathlib import Path

from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QObject,
    QParallelAnimationGroup,
    QPoint,
    QPointF,
    QPropertyAnimation,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTimer,
    QVariantAnimation,
)
from PySide6.QtGui import (
    QColor,
    QLinearGradient,
    QFont,
    QPainter,
    QPainterPath,
    QPalette,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QGraphicsOpacityEffect,
    QFrame,
    QLabel,
    QLayout,
    QPushButton,
    QSizePolicy,
    QTabBar,
    QTabWidget,
    QWidget,
    QWidgetItem,
)

from gui import themes
from gui.spring import compute_tab_slots, pick_tab_drop_index, spring_step


class ElidedLabel(QLabel):
    """文本过长时用省略号裁掉显示，但不把窗口最小宽度一起顶出去。

    真实缺陷（2026-11-06 实测）：在「项目注册表」里给某个 project 写了长
    display_name，三处标签的最小宽度一起爆掉——
        项目卡标题 QLabel#cardName   minimumSizeHint 1232px
        头部副标题 QLabel#subtitle    minimumSizeHint 1409px
        左侧导航项 QPushButton#navItem minimumSizeHint 1176px
    叠加后 MainWindow.minimumSizeHint().width() 变成 1927px：1920 的屏幕都
    放不下，窗口被 Qt 强行拉宽，右侧一整截跑到屏幕外，按钮点不到。
    QLabel 的 minimumSizeHint 默认等于整段文字宽度，所以只能靠自己把它压住：
    minimumSizeHint 只报一个下限宽度，实际显示时按当前宽度裁。完整文本留在
    tooltip / full_text() 里。
    """

    def __init__(self, text="", min_width=56, max_hint_width=260, parent=None):
        super().__init__(parent)
        self._full_text = str(text)
        self._min_width = int(min_width)
        # sizeHint 的上限：想让标签「尽量显示完整、放不下才裁」，sizeHint 就得
        # 报完整文本的宽度；但对卡片标题这类被放进 FlowLayout 的控件，sizeHint
        # 一大就等于告诉布局「这张卡必须这么宽」，折行算法会把整屏挤成一张卡。
        # 所以给一个上限，既能让副标题这种长文本拿到足够宽度，又不会反噬布局。
        self._max_hint_width = int(max_hint_width) or 0
        # 调用方显式设过的 tooltip（例如注册表里的完整 display_name）。
        # 显式设过就优先用；设成空串表示「交回给自动省略逻辑」。
        self._explicit_tooltip = ""
        super().setText(self._full_text)

    def setToolTip(self, text):
        self._explicit_tooltip = str(text or "")
        self._apply_elide()

    def setText(self, text):
        self._full_text = str(text)
        self._apply_elide()

    def text(self):
        return self._full_text

    def full_text(self):
        return self._full_text

    def display_text(self):
        """屏幕上真正画出来的那段（可能带省略号）。测试用它判断有没有裁。"""
        return QLabel.text(self)

    def _apply_elide(self):
        width = self.width()
        if width <= 0 or not self._full_text:
            QLabel.setText(self, self._full_text)
            return
        metrics = self.fontMetrics()
        shown = metrics.elidedText(self._full_text, Qt.ElideRight, max(0, width - 2))
        QLabel.setText(self, shown)
        # tooltip 优先用调用方显式给的那段（注册表里的完整 display_name）；被裁掉
        # 又没人给过，就把完整文本补上，否则用户没法看到全名。
        tip = self._explicit_tooltip
        if not tip and shown != self._full_text:
            tip = self._full_text
        QLabel.setToolTip(self, tip)

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self._apply_elide()

    def minimumSizeHint(self):
        return QSize(self._min_width, super().minimumSizeHint().height())

    def sizeHint(self):
        hint = super().sizeHint()
        if self._max_hint_width > 0 and hint.width() > self._max_hint_width:
            return QSize(self._max_hint_width, hint.height())
        return hint


class FlowLayout(QLayout):
    """自动换行的流式布局（Qt 官方 FlowLayout 示例的等价实现）。

    存在的理由：总览页把 5 个项目卡横排在一个 QHBoxLayout 里，每张卡
    minimumSizeHint 约 264px，合计把 MainWindow 的最小宽度顶到 1592px
    —— 1366/1440 宽的笔记本上窗口撑出屏幕，w.resize(1360, 900) 会被 Qt
    直接拉回 1592。改用本布局后卡片按可用宽度自动折行，最小宽度回落到
    单张卡的宽度。
    """


    # 卡片宽度上限 = sizeHint 宽 × 这个系数（见 _do_layout 里的说明）。
    # 1.05 而不是 1.15：用户反馈「卡片始终保持小型，而不是变成长条」，
    # 实测 1.15 时 838px 宽下每张 359px（sizeHint 312），1.05 时 337px，
    # 两者都不裁字，取更接近 sizeHint 的那档。
    MAX_CELL_SCALE = 1.05

    def __init__(self, parent=None, margin=0, h_spacing=12, v_spacing=12, vertical_center=False):
        super().__init__(parent)
        self._items = []
        self._h_spacing = int(h_spacing)
        self._v_spacing = int(v_spacing)
        self._vertical_center = bool(vertical_center)
        self.setContentsMargins(margin, margin, margin, margin)
        # 拖动排序时的弹簧物理状态：每张卡记录 (x, y, vx, vy, tx, ty, w, h)，
        # 统一由 60fps 定时器步进并支持飞行途中无缝重定向（保留速度连续性）。
        self._springs = {}
        self._spring_timer = QTimer(self)
        self._spring_timer.setInterval(16)
        self._spring_timer.timeout.connect(self._tick_springs)
        self._last_tick = 0.0
        self._anim_ms = 160
        self._animate_next = False
        self._floating = None
        self._slot_rects = []
        self._floating_slot_rect = None
        self._anim_step_hook = None
        self._column_groups = None

    def set_column_groups(self, groups):
        """设置列分组 ``[[w1, w2], [w3], ...]``；同一列内的并行卡片将上下竖排堆叠。"""
        if not groups:
            self._column_groups = None
            return
        self._column_groups = [[w for w in g if w is not None] for g in groups if g]

    # -- QLayout 要求的接口 ------------------------------------------------
    def addItem(self, item):
        self._items.append(item)

    def count(self):
        return len(self._items)

    def itemAt(self, index):
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index):
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def insertItem(self, index, item):
        """插到指定位置（拖动改顺序时用；QLayout 默认只提供 addItem）。"""
        index = max(0, min(int(index), len(self._items)))
        self._items.insert(index, item)

    def clear_items(self):
        """清空内部列表（只清列表，不销毁控件：重排序时控件要复用）。"""
        self._items = []

    def expandingDirections(self):
        return Qt.Orientations(Qt.Orientation(0))

    def hasHeightForWidth(self):
        return True

    def v_spacing(self):
        return self._v_spacing

    def heightForWidth(self, width):
        return self._do_layout(QRectF(0, 0, width, 0), test_only=True)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._do_layout(QRectF(rect), test_only=False)

    def sizeHint(self):
        return self.minimumSize()

    def minimumSize(self):
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        margins = self.contentsMargins()
        return size + QSize(
            margins.left() + margins.right(), margins.top() + margins.bottom()
        )

    # -- 拖动中的「浮起」控件 ------------------------------------------------
    def set_floating(self, widget):
        """拖动期间让某个控件脱离排版、由外部手动定位（跟随光标）。

        为什么需要：拖动排序如果只重排顺序，被拖的那张卡还是钉在格子里，
        用户手拖半天只看到邻居在动，卡片「粘」在原位——完全没有拖动感。
        浮起之后布局跳过它的 geometry，由调用方按光标位置 move()，其余卡片
        照常按新顺序滑动让位。
        """
        self._floating = widget

    def clear_floating(self):
        self._floating = None

    def floating(self):
        return self._floating

    # -- 折行计算与弹簧重排 -------------------------------------------------
    def slot_rects(self):
        return list(self._slot_rects)

    def floating_slot_rect(self):
        return self._floating_slot_rect

    def set_anim_step_hook(self, hook):
        self._anim_step_hook = hook

    def animate_next_layout(self, ms=None):
        """让下一次布局用弹簧动画平滑移动到目标槽位。"""
        self._animate_next = True
        if ms is not None:
            self._anim_ms = int(ms)

    def inject_velocity(self, widget, vx, vy):
        st = self._springs.get(widget)
        if st is not None:
            st["vx"] = float(vx)
            st["vy"] = float(vy)

    def stop_animations(self):
        """立刻把所有在跑的弹簧动画停掉并让卡片落到最终位置。"""
        if self._spring_timer.isActive():
            self._spring_timer.stop()
        for widget, st in list(self._springs.items()):
            rect = QRect(int(round(st["tx"])), int(round(st["ty"])), st["w"], st["h"])
            try:
                widget.setGeometry(rect)
            except RuntimeError:
                pass
        self._springs.clear()

    def running_animations(self):
        """正在弹簧运动中的卡片数。"""
        return len(self._springs)

    def _tick_springs(self):
        now = time.monotonic()
        dt = (now - self._last_tick) if self._last_tick > 0 else 0.016
        self._last_tick = now
        finished = []
        for widget, st in list(self._springs.items()):
            if widget is self._floating:
                finished.append(widget)
                continue
            x, vx, sx = spring_step(st["x"], st["vx"], st["tx"], dt)
            y, vy, sy = spring_step(st["y"], st["vy"], st["ty"], dt)
            if sx and sy:
                rect = QRect(int(round(st["tx"])), int(round(st["ty"])), st["w"], st["h"])
                finished.append(widget)
            else:
                st["x"], st["vx"] = x, vx
                st["y"], st["vy"] = y, vy
                rect = QRect(int(round(x)), int(round(y)), st["w"], st["h"])
            try:
                if widget.geometry() != rect:
                    widget.setGeometry(rect)
            except RuntimeError:
                finished.append(widget)
        for widget in finished:
            self._springs.pop(widget, None)
        hook = self._anim_step_hook
        if hook is not None:
            try:
                hook()
            except Exception as exc:
                logging.getLogger("afk.gui").warning("spring hook failed: %s", exc)
        if not self._springs and self._spring_timer.isActive():
            self._spring_timer.stop()

    def _place(self, item, target):
        """把 item 的控件放到 target；需要补间时走速度连续的弹簧动画。"""
        widget = item.widget()
        if widget is None:
            item.setGeometry(target)
            return
        existing = self._springs.get(widget)
        if not self._animate_next and existing is None:
            item.setGeometry(target)
            return
        if existing is not None:
            existing["tx"] = float(target.x())
            existing["ty"] = float(target.y())
            existing["w"] = target.width()
            existing["h"] = target.height()
            if not self._spring_timer.isActive():
                self._last_tick = time.monotonic()
                self._spring_timer.start()
            return
        current = widget.geometry()
        if current.width() <= 0 or current.height() <= 0 or current == target:
            item.setGeometry(target)
            return
        self._springs[widget] = {
            "x": float(current.x()),
            "y": float(current.y()),
            "vx": 0.0,
            "vy": 0.0,
            "tx": float(target.x()),
            "ty": float(target.y()),
            "w": target.width(),
            "h": target.height(),
        }
        if not self._spring_timer.isActive():
            self._last_tick = time.monotonic()
            self._spring_timer.start()

    def _do_layout(self, rect, test_only):
        margins = self.contentsMargins()
        effective = rect.adjusted(
            margins.left(), margins.top(), -margins.right(), -margins.bottom()
        )

        floating = self._floating if not test_only else None
        visible = []
        widest = 0
        min_widest = 0
        for item in self._items:
            widget = item.widget()
            if widget is not None and widget.isHidden():
                continue
            # 拖动中的卡片仍然保留在占位计算里，避免拖动期间剩余卡片行宽/居中位置
            # 跳变、松手后与原位重排错位。
            hint = item.sizeHint()
            min_size = item.minimumSize()
            width = max(hint.width(), min_size.width())
            height = max(hint.height(), min_size.height())
            visible.append((item, width, height))
            widest = max(widest, width)
            min_widest = max(min_widest, min_size.width())

        if not visible:
            if not test_only:
                self._slot_rects = []
                self._floating_slot_rect = None
            return margins.top() + margins.bottom()

        max_cell = max(float(widest) * self.MAX_CELL_SCALE, float(widest) + 24.0)
        if self._column_groups:
            planned, total_h = self._plan_column_layout(effective, visible, widest, min_widest, max_cell)
        else:
            planned, total_h = self._plan_flat_layout(effective, visible, widest, min_widest, max_cell)

        v_offset = (
            (effective.height() - total_h) / 2.0
            if (self._vertical_center and not test_only and effective.height() > total_h)
            else 0.0
        )

        slot_rects = []
        floating_slot = None
        for item, x, item_y, cell, height in planned:
            target = QRectF(x, effective.y() + v_offset + item_y, cell, height).toAlignedRect()
            if not test_only:
                slot_rects.append(target)
                widget = item.widget()
                if widget is not None and widget is floating:
                    floating_slot = target
                    self._springs.pop(widget, None)
                else:
                    self._place(item, target)

        if not test_only:
            self._slot_rects = slot_rects
            self._floating_slot_rect = floating_slot
            self._animate_next = False
            hook = self._anim_step_hook
            if hook is not None and (self._springs or floating is not None):
                try:
                    hook()
                except Exception as exc:
                    logging.getLogger("afk.gui").warning("anim hook failed: %s", exc)
        return total_h + margins.top() + margins.bottom()

    def _compute_grid_cell(self, effective_width, item_count, widest, min_widest, max_cell):
        per_row = max(
            1,
            min(
                item_count,
                int((effective_width + self._h_spacing) // (max_cell + self._h_spacing)),
            ),
        )
        if per_row > 2 and item_count % per_row == 1:
            per_row -= 1
        cell = (effective_width - (per_row - 1) * self._h_spacing) / per_row
        if per_row == 1 and effective_width < widest:
            floor_w = float(max(120, min_widest))
            cell = max(floor_w, float(effective_width))
        else:
            cell = max(min(cell, max_cell), float(widest))
        return per_row, cell

    def _plan_flat_layout(self, effective, visible, widest, min_widest, max_cell):
        per_row, cell = self._compute_grid_cell(
            effective.width(), len(visible), widest, min_widest, max_cell
        )
        y_rel = 0.0
        row_height = 0.0
        placed = 0
        planned = []
        for item, _width, height in visible:
            column = placed % per_row
            if placed and column == 0:
                y_rel += row_height + self._v_spacing
                row_height = 0.0
            in_row = min(per_row, len(visible) - (placed - column))
            row_width = in_row * cell + max(0, in_row - 1) * self._h_spacing
            offset = max(0.0, (effective.width() - row_width) / 2.0)
            x = effective.x() + offset + column * (cell + self._h_spacing)
            planned.append((item, x, y_rel, cell, height))
            row_height = max(row_height, height)
            placed += 1
        return planned, y_rel + row_height

    def _plan_column_layout(self, effective, visible, widest, min_widest, max_cell):
        """按执行步骤分列布局：同列并行卡片上下堆叠，步骤列从左到右（超宽自动折行）。"""
        by_widget = {}
        vis_index = {}
        for idx, (item, width, height) in enumerate(visible):
            w = item.widget()
            if w is not None:
                by_widget[id(w)] = (idx, item, width, height)
                vis_index[id(w)] = idx

        columns = []
        used = set()
        for group in self._column_groups or []:
            col = []
            for w in group:
                entry = by_widget.get(id(w))
                if entry is not None and id(w) not in used:
                    used.add(id(w))
                    col.append(entry)
            if col:
                columns.append(col)
        for idx, (item, width, height) in enumerate(visible):
            w = item.widget()
            wid = id(w) if w is not None else -idx - 1
            if wid not in used:
                used.add(wid)
                columns.append([(idx, item, width, height)])

        if not columns:
            return [], 0.0

        per_row, cell = self._compute_grid_cell(
            effective.width(), len(columns), widest, min_widest, max_cell
        )
        visual_rows = [
            columns[i : i + per_row] for i in range(0, len(columns), per_row)
        ]

        y_rel = 0.0
        placed_by_vis = [None] * len(visible)
        for r_idx, row_cols in enumerate(visual_rows):
            col_heights = [
                sum(entry[3] for entry in col) + max(0, len(col) - 1) * self._v_spacing
                for col in row_cols
            ]
            row_h = max(col_heights) if col_heights else 0.0
            in_row = len(row_cols)
            row_width = in_row * cell + max(0, in_row - 1) * self._h_spacing
            offset = max(0.0, (effective.width() - row_width) / 2.0)

            for c_idx, col in enumerate(row_cols):
                x = effective.x() + offset + c_idx * (cell + self._h_spacing)
                col_h = col_heights[c_idx]
                card_y = y_rel + max(0.0, (row_h - col_h) * 0.5)
                for idx, item, _w, h in col:
                    placed_by_vis[idx] = (item, x, card_y, cell, h)
                    card_y += h + self._v_spacing

            y_rel += row_h
            if r_idx < len(visual_rows) - 1:
                y_rel += self._v_spacing

        return [p for p in placed_by_vis if p is not None], y_rel


class FlowHost(QWidget):
    """承载 FlowLayout 的容器：把「当前宽度下需要几行」的高度报给父布局。

    为什么需要它：FlowLayout 直接 addLayout 进 QVBoxLayout 时，父布局只按
    sizeHint（单张卡的高度）分配空间，折行后的第二行会被画到下面的控件上面
    （实测 1062 宽时第二行项目卡压住了实时日志的页签）。QWidget 的
    heightForWidth 只有在容器自己身上才被父布局稳定采纳，所以外面套一层。

    高度不写死成两行：宽窗口下只要一行，硬撑着两行的高度会白占屏幕。
    sizeHint / minimumSizeHint 都按当前宽度算，窗口从宽变窄时布局会跟着
    要求更多高度（这也让 MainWindow 的最小高度在窄窗口下自然抬高，
    而不是让内容重叠）。
    """

    def __init__(self, h_spacing=12, v_spacing=12, vertical_center=False, parent=None):
        super().__init__(parent)
        self._flow = FlowLayout(
            self, h_spacing=h_spacing, v_spacing=v_spacing, vertical_center=vertical_center
        )
        self._syncing = False
        self._min_height = 0
        # 尺寸变化后的回调（MainWindow 用它把浮在上面的并行连线层一起跟上）。
        # 为什么不能只靠父窗口手算：卡片区在 QScrollArea 里，滚动条出现/消失
        # 会让本控件宽度自己变（实测 1360x900 下从 1122 变到 1136），而这条
        # 路径不经过 MainWindow 的 resizeEvent——没有任何外部调用点。
        self._resize_hook = None
        # 纵向 Fixed + 自己按当前宽度算高度（见 sync_height）：不用 heightForWidth。
        # 早期版本走 heightForWidth，Qt 在窗口首轮布局前会用 QWidget 默认宽度
        # (640) 问一次 sizeHint，5 张卡被算成 5 行 848px，于是主窗口最小高度
        # 抬到 1165，show() 时窗口从 900 直接撑到 1165（1080p 屏贴着任务栏，
        # 1366x768 屏直接超出屏幕）。
        policy = QSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        policy.setHeightForWidth(False)
        self.setSizePolicy(policy)

    def flow(self):
        return self._flow

    def _rows_height(self, width=None):
        width = int(width if width is not None else self.width())
        if width <= 0 and self.parentWidget() is not None:
            width = int(self.parentWidget().width())
        if width <= 0:
            return self._single_row_height()
        height = self._flow.heightForWidth(width)
        if height <= 0:
            height = self._flow.minimumSize().height()
        return int(height)

    def _single_row_height(self):
        """单行时的高度（一行里最高的那张卡）。"""
        tallest = 0
        for index in range(self._flow.count()):
            item = self._flow.itemAt(index)
            if item is None:
                continue
            tallest = max(tallest, int(item.minimumSize().height()))
        if tallest <= 0:
            return 0
        margins = self._flow.contentsMargins()
        return int(tallest + margins.top() + margins.bottom())

    def hasHeightForWidth(self):
        return False

    def set_resize_hook(self, hook):
        """注册「本控件尺寸变了」的回调（可以是 None）。"""
        self._resize_hook = hook

    def v_spacing(self):
        """行间距（取自内部 FlowLayout），供滚动区做整行吸附。"""
        return self._flow.v_spacing()

    def single_row_height(self):
        """单行时的高度（一行里最高的那张卡），供滚动区做整行吸附。"""
        return self._single_row_height()

    def rows_height_for(self, width):
        """给定容器宽度时该项目卡区域应有的高度（折成几行就有多高）。"""
        return self._rows_height(width)

    def sync_height(self, width=None, min_height=None):
        """按宽度钉住自身高度（折成几行就多高，且不低于可选的视口最小高度）。"""
        if min_height is not None:
            self._min_height = max(0, int(min_height))
        rows_h = self._rows_height(width)
        target = max(rows_h, self._min_height)
        if target <= 0:
            return 0
        if self.minimumHeight() != target or self.maximumHeight() != target:
            self.setFixedHeight(target)
            self.updateGeometry()
            self.relayout(animate=False)
        return target

    def sizeHint(self):
        # 首轮布局前宽度是不可信的（QWidget 默认 640），按当前 width() 算折行只会
        # 把 5 张卡算成竖排、把窗口最小高度顶到 1165。这里统一报「一行」，
        # 真实高度由 sync_height 在窗口 resize 之后钉死。
        return QSize(self._flow.minimumSize().width(), self._single_row_height())

    def minimumSizeHint(self):
        return QSize(self._flow.minimumSize().width(), self._single_row_height())

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        # 宽度变了折行数就可能变：自己把高度钉到「当前宽度需要几行」。
        # 放在 resizeEvent 里而不是交给布局求解，是因为布局求解阶段拿不到可信
        # 宽度（见 sizeHint 注释）；setFixedHeight 会再触发一次 resizeEvent，
        # 用 _syncing 兜住避免递归。
        if not self._syncing:
            self._syncing = True
            try:
                self.sync_height(self.width())
            finally:
                self._syncing = False
        self.updateGeometry()
        # 宽度/高度变了就把浮层一起跟上：连线层不在布局里，靠外部在
        # resizeEvent 里手算漏掉了「滚动条出现/消失」这条路（卡片区宽度自己变，
        # 主窗口根本没收到 resize），于是最右列的卡片超出连线层、弧线画不出来。
        hook = self._resize_hook
        if hook is not None:
            try:
                hook()
            except Exception as exc:
                logging.getLogger("afk.gui").warning("resize hook failed: %s", exc)

    # -- 顺序调整（卡片拖动排序）------------------------------------------
    def insert_widget(self, index, widget):
        """把控件插到指定序号（拖动改运行顺序用）。

        QLayout 只有 addWidget（追加），没有 insertWidget；这里自己把 QWidgetItem
        插进内部列表，位置就直接决定了 FlowLayout 的排布顺序。

        历史缺陷（2026-11-23 实测）：这里原先调 `self.addChildWidget(widget)`，
        而 addChildWidget 是 QLayout 的方法——FlowHost 是 QWidget，没有它，
        拖动第一步就抛 `AttributeError: 'FlowHost' object has no attribute
        'addChildWidget'`。上层 `_on_card_drag_moved` 先 removeWidget 再调这里，
        于是卡片被摘下来就再也没插回去：一次都没拖动成功过，松手后布局里
        少一张卡、剩下的挤成一坨（用户截图里第三张被压住一半、右侧溢出）。
        真正需要的只是「把这个控件的 QWidgetItem 放进内部列表」——控件本身
        已经是本宿主的子控件（由 addWidget / setParent 保证）。
        """
        item = QWidgetItem(widget)
        if widget.parentWidget() is not self:
            widget.setParent(self)
        if index < 0 or index > self._flow.count():
            index = self._flow.count()
        self._flow.insertItem(index, item)
        widget.show()
        self.updateGeometry()
        return index

    # -- 拖动中的浮起、同步重排与落位占位槽 ---------------------------------
    def slot_rects(self):
        return self._flow.slot_rects()

    def set_anim_step_hook(self, hook):
        self._flow.set_anim_step_hook(hook)

    def relayout(self, animate=False):
        if animate:
            self._flow.animate_next_layout()
        self._flow.invalidate()
        if self.width() > 0 and self.height() > 0:
            self._flow.setGeometry(self.rect())
        self._flow.activate()
        self.updateGeometry()
        self.update()

    def animate_next_layout(self, ms=None):
        """让下一次布局用弹簧动画移动卡片（拖动排序时用）。"""
        self._flow.animate_next_layout(ms)

    def running_animations(self):
        """在跑弹簧动画的卡片数。"""
        return self._flow.running_animations()

    def set_floating(self, widget):
        """拖动期间让某个卡片脱离排版、跟随光标，同时保留目标空槽。"""
        self._flow.set_floating(widget)
        self.relayout(animate=False)
        hook = self._flow._anim_step_hook
        if hook is not None:
            hook()

    def clear_floating(self, animate=True):
        """松手后恢复卡片归属，并同步触发一次带弹簧动画的重排。"""
        self._flow.clear_floating()
        self.relayout(animate=animate)
        hook = self._flow._anim_step_hook
        if hook is not None:
            hook()

    def floating(self):
        return self._flow.floating()

    def floating_slot_rect(self):
        return self._flow.floating_slot_rect()

    def paintEvent(self, ev):
        super().paintEvent(ev)
        if self._flow.floating() is None:
            return
        slot = self._flow.floating_slot_rect()
        if slot is None or not slot.isValid():
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        rect = QRectF(slot).adjusted(1.5, 1.5, -1.5, -1.5)
        col = QColor(accent_color())
        fill = QColor(col)
        fill.setAlpha(20)
        border = QColor(col)
        border.setAlpha(135)
        path = QPainterPath()
        path.addRoundedRect(rect, 11.5, 11.5)
        painter.fillPath(path, fill)
        pen = QPen(border, 1.5, Qt.DashLine)
        painter.setPen(pen)
        painter.drawPath(path)

    def index_of(self, widget):
        """控件在流式顺序里的序号（-1 表示不在里面）。"""
        for index in range(self._flow.count()):
            item = self._flow.itemAt(index)
            if item is not None and item.widget() is widget:
                return index
        return -1

    def ordered_widgets(self):
        """按当前排布顺序列出控件（隐藏的也算，顺序即运行顺序）。"""
        out = []
        for index in range(self._flow.count()):
            item = self._flow.itemAt(index)
            if item is not None and item.widget() is not None:
                out.append(item.widget())
        return out

    def set_order(self, widgets):
        """按给定顺序重排控件（未列出的保持在尾部原顺序）。"""
        self._apply_order_only(widgets)
        self.relayout(animate=False)

    def _apply_order_only(self, widgets):
        wanted = [w for w in widgets if w is not None]
        pool = set(id(w) for w in wanted)
        rest = [w for w in self.ordered_widgets() if id(w) not in pool]
        order = wanted + rest
        items = [self._flow.itemAt(i) for i in range(self._flow.count())]
        by_widget = {}
        for item in items:
            if item is not None and item.widget() is not None:
                by_widget[id(item.widget())] = item
        rebuilt = [by_widget[id(w)] for w in order if id(w) in by_widget]
        for item in items:
            if item is not None and item not in rebuilt:
                rebuilt.append(item)
        self._flow.clear_items()
        for item in rebuilt:
            self._flow.addItem(item)

    def set_column_groups(self, groups, animate=False):
        """更新并行分列组并重新布局。"""
        self._flow.set_column_groups(groups)
        self.relayout(animate=animate)

    def set_order_and_columns(self, widgets, column_groups, animate=True):
        """在单次重排里同步更新列表顺序与并行列分组（拖动中不损耗动画帧）。"""
        self._apply_order_only(widgets)
        self._flow.set_column_groups(column_groups)
        self.relayout(animate=animate)


class ParallelLinks(QWidget):
    """在执行步骤之间画顺序箭头，在上下并行的卡片之间画发光连线。

    为什么单独一层：卡片自己是 QFrame（HoverGlowCard 还有发光 paintEvent），
    在卡片上画跨卡片的线会被卡片边界裁掉。这里用一张与卡片容器等大的透明
    覆盖层，鼠标事件穿透（WA_TransparentForMouseEvents），只在 paintEvent 里
    按当前卡片几何画连线与箭头——卡片被拖到别处、窗口变窄折行，都会实时跟着走。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setAutoFillBackground(False)
        self._groups = []          # [[QWidget, QWidget, ...], ...] 并行上下连线组
        self._steps = []           # [[QWidget, ...], ...] 有序步骤列（列间画箭头）
        # 默认色只作兜底：main.py 建完就 set_color(links_color()) 覆盖。
        self._color = QColor(themes.resolve(_current_theme)["accent"])
        self._active = None        # 正在编辑（还没成为正式一组）的那一组，画虚线
        self._flow = 0.0           # 流动光效相位（0..1），有组时由 _tick 推进
        from PySide6.QtCore import QTimer

        self._timer = QTimer(self)
        self._timer.setInterval(self.FLOW_INTERVAL_MS)
        self._timer.timeout.connect(self._tick)

    def set_color(self, color):
        self._color = QColor(color)
        self.update()

    def set_steps(self, steps):
        """steps: 按执行顺序排列的步骤列 ``[[w1, w2], [w3], ...]``，相邻列之间画顺序箭头。"""
        self._steps = [
            [w for w in col if w is not None]
            for col in (steps or [])
            if any(w is not None for w in col)
        ]
        self.update()

    def set_groups(self, groups, active=None):
        """groups: 每个并行组一个卡片列表（同列上下堆叠的两张或多张）。"""
        self._groups = [[w for w in group if w is not None] for group in (groups or [])]
        self._active = [w for w in (active or []) if w is not None]
        self._sync_flow_timer()
        self.update()

    # -- 流动光效 ---------------------------------------------------------------
    # 有并行组时让虚线「跑」起来（只改 dashOffset 与一颗流动光点的位置）。
    # 没组就停表，空转时一个定时器都不留。
    FLOW_INTERVAL_MS = 40
    FLOW_SPEED = 0.012      # 每 tick 前进的相位（1.0 = 跑完整条线）

    def _sync_flow_timer(self):
        wanted = bool(self._groups) and self.isVisible()
        if wanted and not self._timer.isActive():
            self._timer.start(self.FLOW_INTERVAL_MS)
        elif not wanted and self._timer.isActive():
            self._timer.stop()

    def showEvent(self, ev):
        super().showEvent(ev)
        self._sync_flow_timer()

    def hideEvent(self, ev):
        self._timer.stop()
        super().hideEvent(ev)

    def _tick(self):
        self._flow = (self._flow + self.FLOW_SPEED) % 1.0
        self.update()

    def _widget_rect(self, widget):
        """若卡片正在拖拽浮起，连线与箭头锚定在它所占目标虚线槽位，避免追随光标拖拽断裂。"""
        parent = self.parentWidget()
        if parent is not None and hasattr(parent, "floating") and parent.floating() is widget:
            slot = parent.floating_slot_rect() if hasattr(parent, "floating_slot_rect") else None
            if slot is not None and slot.isValid():
                return QRectF(slot)
        return QRectF(widget.geometry())

    def _centers(self):
        """返回 [(widget, QRectF)] —— 用卡片在覆盖层坐标系里的几何。"""
        out = []
        for group in self._groups:
            for widget in group:
                if widget is None:
                    continue
                out.append((widget, self._widget_rect(widget)))
        return out

    def paintEvent(self, ev):
        if not self._groups and len(self._steps) < 2:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        if len(self._steps) >= 2:
            self._draw_step_arrows(painter)
        for group in self._groups:
            rects = [self._widget_rect(w) for w in group if w is not None]
            if len(rects) < 2:
                continue
            is_active = bool(self._active) and all(w in self._active for w in group)
            for first, second in zip(rects, rects[1:]):
                self._draw_link(painter, first, second, is_active)

    def _draw_arrowhead(self, painter, tip, ux, uy, color, size=7.5):
        """沿单位方向 (ux, uy) 在 tip 处画一个紧凑清晰的实心箭头。"""
        nx, ny = -uy, ux
        base_x = tip.x() - ux * size
        base_y = tip.y() - uy * size
        wing = size * 0.56
        poly = QPainterPath(tip)
        poly.lineTo(QPointF(base_x + nx * wing, base_y + ny * wing))
        poly.lineTo(QPointF(tip.x() - ux * (size * 0.72), tip.y() - uy * (size * 0.72)))
        poly.lineTo(QPointF(base_x - nx * wing, base_y - ny * wing))
        poly.closeSubpath()
        painter.setPen(Qt.NoPen)
        painter.setBrush(color)
        painter.drawPath(poly)

    def _draw_step_arrows(self, painter):
        """在相邻步骤列之间画有序箭头（支持 1→1、并行汇聚 N→1、并行分叉 1→N 与折行）。"""
        token = themes.resolve(_current_theme)
        arrow_col = _mix(QColor(token["text_muted"]), QColor(self._color), 0.45)
        arrow_col.setAlpha(220)
        glow_col = QColor(self._color)
        glow_col.setAlpha(45)

        for prev_col, next_col in zip(self._steps, self._steps[1:]):
            prev_rects = [self._widget_rect(w) for w in prev_col if w is not None and not w.isHidden()]
            next_rects = [self._widget_rect(w) for w in next_col if w is not None and not w.isHidden()]
            if not prev_rects or not next_rects:
                continue

            prev_max_r = max(r.right() for r in prev_rects)
            next_min_l = min(r.left() for r in next_rects)
            same_row = next_min_l >= prev_max_r - 8.0

            if same_row:
                gap_mid_x = (prev_max_r + next_min_l) * 0.5
                prev_ys = [r.center().y() for r in prev_rects]
                next_ys = [r.center().y() for r in next_rects]

                if len(prev_rects) == 1 and len(next_rects) == 1:
                    r0, r1 = prev_rects[0], next_rects[0]
                    start = QPointF(r0.right() + 5.0, r0.center().y())
                    end = QPointF(r1.left() - 5.0, r1.center().y())
                    path = QPainterPath(start)
                    if abs(end.y() - start.y()) < 2.0:
                        path.lineTo(end)
                    else:
                        h = max(14.0, abs(end.x() - start.x()) * 0.5)
                        path.cubicTo(
                            QPointF(start.x() + h, start.y()),
                            QPointF(end.x() - h, end.y()),
                            end,
                        )
                    self._stroke_arrow_path(painter, path, arrow_col, glow_col)
                    self._draw_arrowhead(painter, end, 1.0, 0.0, arrow_col)
                else:
                    hub_y = (sum(prev_ys) / len(prev_ys) + sum(next_ys) / len(next_ys)) * 0.5
                    hub = QPointF(gap_mid_x, hub_y)
                    for r in prev_rects:
                        start = QPointF(r.right() + 5.0, r.center().y())
                        path = QPainterPath(start)
                        h = max(10.0, abs(hub.x() - start.x()) * 0.55)
                        path.cubicTo(
                            QPointF(start.x() + h, start.y()),
                            QPointF(hub.x() - h, hub.y()),
                            hub,
                        )
                        self._stroke_arrow_path(painter, path, arrow_col, glow_col)
                    for r in next_rects:
                        end = QPointF(r.left() - 5.0, r.center().y())
                        path = QPainterPath(hub)
                        h = max(10.0, abs(end.x() - hub.x()) * 0.55)
                        path.cubicTo(
                            QPointF(hub.x() + h, hub.y()),
                            QPointF(end.x() - h, end.y()),
                            end,
                        )
                        self._stroke_arrow_path(painter, path, arrow_col, glow_col)
                        self._draw_arrowhead(painter, end, 1.0, 0.0, arrow_col)
                    painter.setPen(Qt.NoPen)
                    painter.setBrush(arrow_col)
                    painter.drawEllipse(hub, 2.5, 2.5)
            else:
                # 折行衔接：从前一步右缘绕到下一行首卡左缘
                src = prev_rects[-1]
                dst = next_rects[0]
                start = QPointF(src.right() + 4.0, src.center().y())
                end = QPointF(dst.left() - 5.0, dst.center().y())
                mid_y = (src.bottom() + dst.top()) * 0.5
                path = QPainterPath(start)
                path.cubicTo(
                    QPointF(start.x() + 22.0, start.y()),
                    QPointF(start.x() + 22.0, mid_y),
                    QPointF((start.x() + end.x()) * 0.5, mid_y),
                )
                path.cubicTo(
                    QPointF(end.x() - 26.0, mid_y),
                    QPointF(end.x() - 26.0, end.y()),
                    end,
                )
                self._stroke_arrow_path(painter, path, arrow_col, glow_col, dashed=True)
                self._draw_arrowhead(painter, end, 1.0, 0.0, arrow_col)

    def _stroke_arrow_path(self, painter, path, arrow_col, glow_col, dashed=False):
        painter.setBrush(Qt.NoBrush)
        glow_pen = QPen(glow_col, 4.5)
        glow_pen.setCapStyle(Qt.RoundCap)
        painter.setPen(glow_pen)
        painter.drawPath(path)
        pen = QPen(arrow_col, 1.8)
        pen.setCapStyle(Qt.RoundCap)
        if dashed:
            pen.setStyle(Qt.DashLine)
        painter.setPen(pen)
        painter.drawPath(path)

    # -- 连线几何：支持上下并行（底缘→顶缘）与横向兜底 -------------------------
    LINK_INSET = 6.0
    LINK_INSET_RATIO = 0.02

    @classmethod
    def _link_inset(cls, left, right):
        base = min(float(left.width()), float(right.width())) * cls.LINK_INSET_RATIO
        return max(3.0, min(cls.LINK_INSET, base))

    @classmethod
    def _link_path(cls, left, right):
        """生成相邻两张并行卡的发光连线路径：上下堆叠时连接底缘与顶缘，否则左右连接。"""
        dx_c = right.center().x() - left.center().x()
        dy_c = right.center().y() - left.center().y()
        if abs(dy_c) >= abs(dx_c):
            top_r, bot_r = (left, right) if dy_c >= 0 else (right, left)
            inset = max(3.0, min(cls.LINK_INSET, min(top_r.height(), bot_r.height()) * 0.03))
            start = QPointF(top_r.center().x(), top_r.bottom() - inset)
            end = QPointF(bot_r.center().x(), bot_r.top() + inset)
            path = QPainterPath(start)
            dy = end.y() - start.y()
            dx = end.x() - start.x()
            if abs(dx) < 4.0:
                span = max(16.0, abs(dy))
                handle = span * 0.5
                path.cubicTo(
                    QPointF(start.x(), start.y() + handle),
                    QPointF(end.x(), end.y() - handle),
                    end,
                )
            else:
                handle = max(14.0, abs(dy) * 0.5)
                path.cubicTo(
                    QPointF(start.x(), start.y() + handle),
                    QPointF(end.x(), end.y() - handle),
                    end,
                )
            return path

        inset = cls._link_inset(left, right)
        start = QPointF(left.right() - inset, left.center().y())
        end = QPointF(right.left() + inset, right.center().y())
        path = QPainterPath(start)
        dx = end.x() - start.x()
        dy = end.y() - start.y()
        same_row = abs(dy) < 4.0
        if same_row:
            span = max(24.0, abs(dx))
            handle = span * 0.5
            path.cubicTo(
                QPointF(start.x() + handle, start.y()),
                QPointF(end.x() - handle, end.y()),
                end,
            )
        else:
            handle = max(28.0, min(abs(dx) * 0.6, 90.0))
            drop = max(18.0, abs(dy) * 0.5)
            path.cubicTo(
                QPointF(start.x() + handle, start.y()),
                QPointF(end.x() - handle, end.y() - drop if dy > 0 else end.y() + drop),
                end,
            )
        return path

    def _draw_link(self, painter, left, right, dashed):
        """相邻两张卡片之间的连线：中间对中间，外发光 + 流动能量段 + 端点接口。"""
        color = QColor(self._color)
        path = self._link_path(left, right)
        total = max(1.0, path.length())

        painter.setBrush(Qt.NoBrush)
        # 1) 外发光：粗、极淡，铺一层柔和的底
        glow = QColor(color)
        glow.setAlpha(30 if dashed else 52)
        pen = QPen(glow, 13.0)
        pen.setCapStyle(Qt.RoundCap)
        painter.setPen(pen)
        painter.drawPath(path)
        # 2) 中层光晕
        halo = QColor(color)
        halo.setAlpha(60 if dashed else 96)
        pen = QPen(halo, 5.6)
        pen.setCapStyle(Qt.RoundCap)
        painter.setPen(pen)
        painter.drawPath(path)
        # 3) 芯线：亮色细线 + 更亮的白芯，两层叠出「通电」的观感
        core = QColor(color)
        core.setAlpha(210 if dashed else 235)
        if dashed:
            pen = QPen(core, 1.4)
            pen.setStyle(Qt.CustomDashLine)
            pen.setDashPattern([3.0, 5.0])
            pen.setDashOffset(-self._flow * 16.0)
        else:
            pen = QPen(core, 1.5)
            pen.setStyle(Qt.SolidLine)
        pen.setCapStyle(Qt.RoundCap)
        painter.setPen(pen)
        painter.drawPath(path)
        inner = QColor(color).lighter(150)
        inner.setAlpha(150 if dashed else 210)
        pen = QPen(inner, 0.7)
        pen.setCapStyle(Qt.RoundCap)
        painter.setPen(pen)
        painter.drawPath(path)

        # 4) 流动能量段：一小段亮线沿路径跑（比单颗光点更像「数据在流」）
        painter.setPen(Qt.NoPen)
        if not dashed:
            span = min(0.30, 26.0 / total)
            head = self._flow
            tail = (head - span) % 1.0
            seg = QPainterPath(path.pointAtPercent(tail))
            steps = 10
            for step in range(1, steps + 1):
                pct = (tail + span * step / steps) % 1.0
                seg.lineTo(path.pointAtPercent(pct))
            trail = QColor(color).lighter(135)
            trail.setAlpha(70)
            pen = QPen(trail, 6.0)
            pen.setCapStyle(Qt.RoundCap)
            painter.setPen(pen)
            painter.drawPath(seg)
            pen = QPen(QColor(255, 255, 255, 200), 1.6)
            pen.setCapStyle(Qt.RoundCap)
            painter.setPen(pen)
            painter.drawPath(seg)
            painter.setPen(Qt.NoPen)

        # 5) 端点接口：外环 + 内环 + 亮芯，像一根线插进卡片上的插口
        for point in (path.pointAtPercent(0.0), path.pointAtPercent(1.0)):
            ring = QColor(color)
            ring.setAlpha(70 if dashed else 110)
            painter.setBrush(ring)
            painter.drawEllipse(point, 5.4, 5.4)
            ring.setAlpha(160 if dashed else 210)
            painter.setBrush(ring)
            painter.drawEllipse(point, 3.4, 3.4)
            painter.setBrush(QColor(255, 255, 255, 200 if not dashed else 130))
            painter.drawEllipse(point, 1.4, 1.4)

        # 6) 中央能量核：卡片缝隙只有二十来像素，一条横线在 1x 下几乎看不出
        #    是「连着」。在中点叠一个会呼吸的菱形核 + 十字光，一眼能认出这里有
        #    连接，而且比单纯的圆点更像仪表盘上的联锁指示。
        #    半径必须小于缝隙的一半，否则光晕会把两侧端点吃掉（第一版 7.2px
        #    时整条线糊成一个圆斑）。
        mid = path.pointAtPercent(0.5)
        pulse = 0.5 + 0.5 * math.sin(self._flow * 2.0 * math.pi)
        halo_alpha = int((40 if dashed else 80) * (0.55 + 0.45 * pulse))
        core_halo = QColor(color)
        core_halo.setAlpha(halo_alpha)
        painter.setBrush(core_halo)
        painter.drawEllipse(mid, 3.8 + 0.9 * pulse, 3.8 + 0.9 * pulse)
        # 菱形核：正方形旋转 45°，边长随呼吸略变
        side = 2.8 + 0.6 * pulse
        painter.save()
        painter.translate(mid)
        painter.rotate(45.0)
        painter.setBrush(QColor(color) if not dashed else QColor(color).darker(115))
        painter.drawRoundedRect(QRectF(-side / 2.0, -side / 2.0, side, side), 0.6, 0.6)
        painter.restore()
        painter.setBrush(QColor(255, 255, 255, 190 if not dashed else 120))
        painter.drawEllipse(mid, 1.0, 1.0)


APP_QSS_TEMPLATE = """
* {
    font-family: "Inter", "SF Pro Display", "Segoe UI Variable Display", "Segoe UI", "PingFang SC", "Microsoft YaHei UI", sans-serif;
    font-size: 13px;
    font-weight: 500;
    outline: none;
}
QMainWindow {
    background: $window;
}
/* 页面容器单独设透明：主窗口底板下垫了一层 CardBackground（可在设置里换成
   自定义背景图），容器若继续不透明会把图整片盖住，用户以为背景设置没生效。 */
QWidget#central {
    background: transparent;
}
QFrame#header {
    background: $panel;
    border: 1px solid $border;
    border-radius: 14px;
}
QFrame#logCard {
    background: $panel;
    border: 1px solid $border;
    border-radius: 12px;
}
QFrame#toolbarDivider {
    background: $border;
    min-width: 1px;
    max-width: 1px;
    margin-top: 4px;
    margin-bottom: 4px;
}
QFrame#navDivider {
    background: $border;
    min-height: 1px;
    max-height: 1px;
    margin: 6px 6px;
}
QPushButton#navCollapseBtn {
    background: transparent;
    border: 1px solid transparent;
    border-radius: 7px;
    padding: 0px;
}
QPushButton#navCollapseBtn:hover {
    background: $overlay_nav;
    border-color: $control_border;
}
QPushButton#navCollapseBtn:pressed {
    background: $nav_checked_bg;
}
QPushButton#navLogoBtn {
    background: transparent;
    border: none;
    border-radius: 9px;
    padding: 0px;
}
QLabel#title {
    font-size: 20px;
    font-weight: 700;
    letter-spacing: -0.3px;
    color: $text_strong;
}
QLabel#subtitle {
    font-size: 13px;
    font-weight: 500;
    color: $text_muted;
}
QLabel#sectionTitle {
    color: $text_muted;
    font-size: 12px;
    font-weight: 700;
    letter-spacing: 0.4px;
    padding-left: 2px;
}
QFrame#card {
    background: $card;
    border: 1px solid $card_border;
    border-radius: 12px;
}
QLabel#cardName {
    font-size: 15px;
    font-weight: 700;
    letter-spacing: -0.1px;
    color: $text_strong;
}
QLabel#cardStatus {
    font-size: 13px;
    font-weight: 700;
}
QLabel#cardDetail {
    color: $text_muted;
    font-size: 12px;
    font-weight: 500;
}
QLabel#cardAttempt {
    color: $text_dim;
    font-size: 12px;
    font-weight: 500;
}
QLabel#cardGrip {
    background: transparent;
    padding: 0px;
}
QPushButton#cardClose {
    padding: 0px;
    border: none;
    background: transparent;
}
QPushButton#parallel {
    padding: 4px 10px;
    font-size: 12px;
    font-weight: 600;
    border-radius: 6px;
}
QPushButton {
    background: $control_bg;
    color: $text_control;
    border: 1px solid $control_border;
    border-radius: 8px;
    padding: 6px 13px;
    font-size: 13px;
    font-weight: 600;
}
QPushButton:hover {
    background: $control_bg_hover;
    border-color: $control_border_hover;
}
QPushButton:pressed {
    background: $control_bg_press;
}
QPushButton:disabled {
    color: $text_disabled;
    background: $disabled_bg;
}
QPushButton#primary {
    background: $accent;
    border: 1px solid $accent;
    color: $on_accent;
    font-weight: 700;
    padding: 6px 18px;
}
QPushButton#primary:hover {
    background: $accent_hover;
    border-color: $accent_hover;
}
QPushButton#danger {
    background: $danger_bg;
    border: 1px solid $danger_border;
    color: $danger_text;
    font-weight: 600;
}
QPushButton#danger:hover {
    background: $danger_bg_hover;
}
QPushButton#mini {
    padding: 4px 9px;
    font-size: 12px;
    font-weight: 600;
    border-radius: 6px;
}
/* 页签条那一行的底色不能用 QSS 给（Qt 的 QTabWidget 本体不画背景，QTabBar 也
   被设成透明的，写 background 全部无效）：设了自定义背景图后，页签之间的空隙与
   页签右侧的空白会把图片露出来，未选中的灰字直接压在图上。改由
   AnimatedTabWidget.paintEvent 填一条 $window 色的底。 */
QTabWidget::pane {
    border: 1px solid $border;
    border-radius: 12px;
    background: $panel;
    top: -1px;
}
QTabBar {
    background: transparent;
}
QTabBar::tab {
    background: transparent;
    color: $text_muted;
    padding: 8px 15px;
    margin-right: 4px;
    border-radius: 8px;
    font-size: 13px;
    font-weight: 600;
}
QTabBar::tab:hover {
    color: $text_control;
    background: $overlay_subtle;
}
QTabBar::tab:selected {
    color: $text_strong;
    font-weight: 700;
}
QPlainTextEdit, QTextEdit {
    background: $input_bg_deep;
    border: 1px solid $border;
    border-radius: 9px;
    color: $text;
    selection-background-color: $selection;
    padding: 7px 9px;
    font-size: 13px;
    font-weight: 500;
}
QLineEdit {
    background: $input_bg;
    border: 1px solid $input_border;
    border-radius: 8px;
    padding: 5px 10px;
    color: $text_control;
    selection-background-color: $selection;
    font-size: 13px;
    font-weight: 500;
}
QLineEdit:hover {
    border-color: $input_border_hover;
}
QLineEdit:focus {
    border-color: $accent_soft;
}
/* 空闲提示框的倒计时条：默认样式是纯蓝色实心方块，与圆角主题不搭 */
QProgressBar {
    background: $input_bg;
    border: 1px solid $input_border;
    border-radius: 4px;
    color: $text_control;
    text-align: center;
    font-size: 12px;
    font-weight: 600;
}
QProgressBar::chunk {
    background: $accent;
    border-radius: 3px;
}
QListWidget {
    background: $input_bg_deep;
    border: 1px solid $border;
    border-radius: 9px;
    color: $text_control;
    padding: 4px;
    font-size: 13px;
}
QListWidget::item {
    padding: 7px 10px;
    border-radius: 6px;
}
QListWidget::item:hover {
    background: $overlay_subtle;
}
QListWidget::item:selected {
    background: $selection;
    color: $on_selection;
}
QComboBox, QTimeEdit {
    background: $input_bg;
    border: 1px solid $input_border;
    border-radius: 8px;
    padding: 4px 10px;
    color: $text_control;
    min-width: 76px;
    font-size: 13px;
    font-weight: 500;
}
QComboBox:hover, QTimeEdit:hover {
    border-color: $input_border_hover;
}
QComboBox:focus, QTimeEdit:focus {
    border-color: $accent_soft;
}
/* 只给 QComboBox 画下拉箭头。QTimeEdit 是 QAbstractSpinBox 的子类，它的右侧是
 * 「上/下」一对堆叠按钮，用 ::down-arrow 一个 chevron 去套它，上面那个按钮仍由
 * Qt 默认绘制成实心三角，两个形状挤在一起还越出圆角（实测见 header 的定时启动框）。
 * QTimeEdit 的按钮在下面按 QSpinBox 的方式统一处理。 */
QComboBox::drop-down {
    subcontrol-origin: border;
    subcontrol-position: center right;
    width: 20px;
    background: transparent;
    border: none;
    border-left: 1px solid $input_border;
}
QComboBox::down-arrow {
    image: url("__ASSET_DIR__/chevron.svg");
    width: 9px;
    height: 6px;
}
QComboBox QAbstractItemView {
    background: $card;
    border: 1px solid $control_border;
    border-radius: 12px;
    padding: 6px;
    color: $text_control;
    selection-background-color: $selection;
    selection-color: $on_selection;
    outline: none;
    font-size: 13px;
}
QComboBox QAbstractItemView::item {
    min-height: 28px;
    padding: 5px 12px;
    border-radius: 8px;
}
QComboBox QAbstractItemView::item:hover {
    background: $overlay_nav;
}
QComboBox QAbstractItemView::item:selected {
    background: $selection;
    color: $on_selection;
}
QCheckBox {
    color: $text_control;
    font-size: 13px;
    font-weight: 500;
    spacing: 6px;
}
QCheckBox::indicator {
    width: 15px;
    height: 15px;
    border-radius: 4px;
    border: 1px solid $input_border_hover;
    background: $input_bg;
}
QCheckBox::indicator:hover {
    border-color: $accent_soft;
}
QCheckBox::indicator:checked {
    background: $accent;
    border-color: $accent;
}
QSplitter::handle {
    background: transparent;
    height: 6px;
}
QSplitter::handle:horizontal {
    width: 6px;
    height: auto;
}
QSplitter::handle:horizontal:hover {
    background: $control_border_hover;
    border-radius: 3px;
}
/* 顶部子导航条（项目配置 / 设置共用）：独立圆角方框间隔 + 可拖动重排 */
QFrame#subNavBar {
    background: $panel;
    border: 1px solid $border;
    border-radius: 12px;
}
QPushButton#subNavTab {
    background-color: $control_bg;
    border: 1px solid $control_border;
    border-radius: 8px;
    padding: 6px 14px;
    min-height: 22px;
    color: $nav_text;
    font-size: 13px;
    font-weight: 600;
}
QPushButton#subNavTab:hover {
    background-color: $control_bg_hover;
    border-color: $control_border_hover;
    color: $nav_text_hover;
}
QPushButton#subNavTab:checked {
    background-color: $nav_checked_bg;
    border-color: $accent;
    color: $nav_text_checked;
    font-weight: 700;
}
QPushButton#subNavTab:checked:hover {
    background-color: $nav_checked_bg;
    border-color: $accent_hover;
    color: $nav_text_checked;
}
QPushButton#subNavTab[dragging="true"] {
    border-style: solid;
    border-color: $accent_hover;
    background-color: $selection;
    color: $on_selection;
}
/* 总览「上一个 / 当前 / 下一个」舞台 */
QFrame#stageHeroCard {
    background: $card;
    border: 1px solid $card_border;
    border-radius: 14px;
}
QFrame#stageSideCard {
    background: $panel;
    border: 1px solid $border;
    border-radius: 12px;
}
QLabel#stageBadge {
    color: $text_dim;
    font-size: 11px;
    font-weight: 700;
    letter-spacing: 0.6px;
}
QLabel#stageHeroTitle {
    color: $text_strong;
    font-size: 19px;
    font-weight: 700;
    letter-spacing: -0.3px;
}
QLabel#stageSideTitle {
    color: $text_control;
    font-size: 14px;
    font-weight: 700;
}
QLabel#stageArrow {
    color: $text_dim;
    font-size: 20px;
    font-weight: 700;
}
QLabel#configPill {
    color: $text_muted;
    background: $overlay_subtle;
    border-radius: 6px;
    padding: 2px 8px;
    font-size: 11px;
    font-weight: 600;
}
/* 多列实时日志 */
QFrame#logColumn {
    background: $input_bg_deep;
    border: 1px solid $border;
    border-radius: 10px;
}
QFrame#logColumnHeader {
    background: transparent;
    border: none;
    border-bottom: 1px solid $border;
}
QFrame#logColumn QPlainTextEdit {
    border: none;
    border-radius: 0px;
    background: transparent;
}
QScrollBar:vertical {
    background: transparent;
    width: 9px;
    margin: 2px;
}
QScrollBar::handle:vertical {
    background: $scroll_handle;
    border-radius: 4px;
    min-height: 28px;
}
QScrollBar::handle:vertical:hover {
    background: $scroll_handle_hover;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {
    height: 0;
    background: transparent;
}
QScrollBar:horizontal {
    background: transparent;
    height: 9px;
    margin: 2px;
}
QScrollBar::handle:horizontal {
    background: $scroll_handle;
    border-radius: 4px;
    min-width: 28px;
}
QScrollBar::handle:horizontal:hover {
    background: $scroll_handle_hover;
}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal,
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {
    width: 0;
    background: transparent;
}
QToolTip {
    background: $tooltip_bg;
    color: $tooltip_text;
    border: 1px solid $input_border_hover;
    padding: 5px 9px;
    border-radius: 6px;
    font-size: 12px;
    font-weight: 500;
}
QDialog, QMessageBox {
    background: $panel;
    color: $text;
}
QMessageBox QLabel {
    color: $text;
    font-size: 14px;
    font-weight: 500;
}
QMenu {
    background: $card;
    border: 1px solid $control_border;
    border-radius: 10px;
    padding: 5px;
}
QMenu::item {
    color: $text_control;
    padding: 6px 22px 6px 12px;
    border-radius: 6px;
    font-size: 13px;
    font-weight: 500;
}
QMenu::item:selected {
    background: $selection;
    color: $on_selection;
}
QWidget#sidebar {
    background: $sidebar_bg;
    border-right: 1px solid $border;
}
QLabel#navBrand {
    font-size: 16px;
    font-weight: 700;
    letter-spacing: -0.2px;
    color: $text_strong;
}
QLabel#navSubBrand {
    font-size: 11px;
    font-weight: 600;
    color: $text_dim;
}
QLabel#navSection {
    color: $text_dim;
    font-size: 12px;
    font-weight: 700;
    letter-spacing: 0.3px;
    padding-left: 8px;
}
QPushButton#navItem {
    background: transparent;
    border: none;
    border-radius: 8px;
    padding: 8px 12px 8px 16px;
    text-align: left;
    color: $nav_text;
    font-size: 14px;
    font-weight: 600;
}
QPushButton#navItem:hover {
    background: $overlay_nav;
    color: $nav_text_hover;
}
QPushButton#navItem:checked {
    background: $nav_checked_bg;
    color: $nav_text_checked;
    font-weight: 700;
}
QWidget#pageBar {
    background: $panel;
    border: 1px solid $border;
    border-radius: 12px;
}
QLabel#pageTitle {
    font-size: 16px;
    font-weight: 700;
    letter-spacing: -0.2px;
    color: $text_strong;
}
QLabel#pageState {
    font-size: 13px;
    font-weight: 500;
    color: $text_muted;
}
QLabel#pagePlaceholder {
    color: $text_placeholder;
    font-size: 15px;
    font-weight: 600;
}
QLabel#sectionTitleCard {
    color: $section_title;
    font-size: 15px;
    font-weight: 700;
    letter-spacing: -0.1px;
}
QLabel#hintLabel {
    color: $text_dim;
    font-size: 12px;
    font-weight: 500;
}
QLabel#projectHeroTitle {
    color: $text_strong;
    font-size: 18px;
    font-weight: 800;
    letter-spacing: -0.2px;
}
QLabel#projectBadge {
    color: $text_strong;
    background: $overlay_subtle;
    border: 1px solid $control_border;
    border-radius: 6px;
    padding: 2px 9px;
    font-size: 12px;
    font-weight: 700;
}
QLabel#projectMetaKey {
    color: $text;
    font-size: 13px;
    font-weight: 700;
}
QLabel#projectMetaVal {
    color: $text_strong;
    font-size: 14px;
    font-weight: 800;
}
QSpinBox {
    background: $input_bg;
    border: 1px solid $input_border;
    border-radius: 8px;
    padding: 4px 10px;
    color: $text_control;
    min-width: 84px;
    font-size: 13px;
    font-weight: 500;
}
QSpinBox:hover {
    border-color: $input_border_hover;
}
QSpinBox:focus {
    border-color: $accent_soft;
}
/* Qt 默认绘制 QSpinBox / QTimeEdit 的上下按钮和 QComboBox 的箭头时，会画成浅色立体块，
 * 在深色圆角输入框里像两个突兀的小方块越出边界（实测见 tools/ui_widget_probe.py）。
 * 这里把按钮背景设为透明，箭头改用 SVG 资源——CSS 三角形边框技巧在 QSS 里
 * 不生效（只会画出小方块），必须走 image。
 * QTimeEdit 也在这组里：它是 QAbstractSpinBox 的子类，右侧同样是上下两个按钮。 */
QSpinBox::up-button, QTimeEdit::up-button {
    subcontrol-origin: border;
    subcontrol-position: top right;
    width: 16px;
    background: transparent;
    border: none;
}
QSpinBox::down-button, QTimeEdit::down-button {
    subcontrol-origin: border;
    subcontrol-position: bottom right;
    width: 16px;
    background: transparent;
    border: none;
}
QSpinBox::up-button:hover, QSpinBox::down-button:hover,
QTimeEdit::up-button:hover, QTimeEdit::down-button:hover {
    background: $overlay_hover;
}
QSpinBox::up-arrow, QTimeEdit::up-arrow {
    image: url("__ASSET_DIR__/arrow_up.svg");
    width: 8px;
    height: 5px;
}
QSpinBox::down-arrow, QTimeEdit::down-arrow {
    image: url("__ASSET_DIR__/arrow_down.svg");
    width: 8px;
    height: 5px;
}
"""


# 箭头图标目录。QSS 的 url() 用绝对路径最稳（相对路径依赖进程工作目录），
# 且必须 as_posix：Windows 反斜杠在 QSS 里会被当成转义符。
ASSET_DIR = (Path(__file__).resolve().parent / "assets").as_posix()

# 按主题名缓存编译后的 QSS 字符串：避免切换主题或重复查询时对 40+ 个设计令牌
# 反复排序并全量扫描 400 行模板。
_QSS_CACHE = {}
UI_SCALE_MIN = 0.80
UI_SCALE_MAX = 1.50
_current_ui_scale = 1.0


def normalize_ui_scale(value, default=1.0):
    """夹紧并规范化 UI 缩放倍率（默认 1.0，范围 0.80 ~ 1.50）。"""
    try:
        v = float(value)
    except (TypeError, ValueError):
        return float(default)
    if math.isnan(v) or math.isinf(v):
        return float(default)
    return round(max(UI_SCALE_MIN, min(UI_SCALE_MAX, v)), 2)


def current_ui_scale():
    return float(_current_ui_scale)


def scale_qss_metrics(qss_text, scale):
    """按倍率缩放 QSS 中的字号、内边距、最小宽高、圆角与勾选框尺寸，保留 1px 细线。"""
    scale = normalize_ui_scale(scale)
    if abs(scale - 1.0) < 0.01:
        return qss_text

    def _scale_px(val, floor=1):
        v = float(val)
        if v <= 0:
            return "0px"
        return "{0}px".format(max(int(floor), int(round(v * scale))))

    def _repl_font(m):
        return "{0}{1}".format(m.group(1), _scale_px(m.group(2), floor=9))

    def _repl_dim(m):
        v = float(m.group(2))
        if v <= 2.0:
            return m.group(0)
        return "{0}{1}".format(m.group(1), _scale_px(v, floor=2))

    def _repl_padding(m):
        body = re.sub(
            r"(\d+(?:\.\d+)?)px",
            lambda pm: _scale_px(pm.group(1), floor=0),
            m.group(2),
        )
        return m.group(1) + body

    def _repl_radius(m):
        v = float(m.group(2))
        scaled = max(2.0, round(v * scale, 1))
        txt = "{0:g}px".format(scaled)
        return m.group(1) + txt

    def _repl_checkbox_indicator(m):
        block = m.group(1)
        block = re.sub(
            r"(width:\s*|height:\s*)(\d+(?:\.\d+)?)px",
            lambda im: im.group(1) + _scale_px(im.group(2), floor=10),
            block,
        )
        return "QCheckBox::indicator {" + block + "}"

    out = re.sub(r"(font-size:\s*)(\d+(?:\.\d+)?)px", _repl_font, qss_text)
    out = re.sub(
        r"((?:min|max)-(?:width|height):\s*|spacing:\s*)(\d+(?:\.\d+)?)px",
        _repl_dim,
        out,
    )
    out = re.sub(r"(padding(?:-(?:top|right|bottom|left))?:\s*)([^;]+)", _repl_padding, out)
    out = re.sub(r"(border-radius:\s*)(\d+(?:\.\d+)?)px", _repl_radius, out)
    out = re.sub(r"QCheckBox::indicator\s*\{([^}]*)\}", _repl_checkbox_indicator, out)
    return out


def build_qss(theme=None, ui_scale=None):
    """按主题与 UI 缩放倍率把令牌替换成真实颜色和度量，返回可直接 setStyleSheet 的 QSS。"""
    norm = themes.normalize_theme(theme)
    scale = normalize_ui_scale(_current_ui_scale if ui_scale is None else ui_scale)
    cache_key = (norm, scale)
    cached = _QSS_CACHE.get(cache_key)
    if cached is not None:
        return cached
    tokens = themes.resolve(norm)
    text = APP_QSS_TEMPLATE.replace("__ASSET_DIR__", ASSET_DIR)
    # 必须按令牌名长度倒序替换：$control_bg 是 $control_bg_hover 的前缀，
    # 先换短的会把后者变成 "#242f42_hover"（Qt 报 Unknown color name，
    # 整条声明被丢掉，表现为按钮悬停色失效）。
    for name in sorted(tokens, key=len, reverse=True):
        text = text.replace("$" + name, tokens[name])
    text = scale_qss_metrics(text, scale)
    _QSS_CACHE[cache_key] = text
    return text


# 深色 QSS，供不关心主题的调用方（历史代码、探针）沿用
APP_QSS = build_qss(themes.DEFAULT_THEME)


def apply_palette(app, theme=None):
    """给未被 QSS 覆盖的原生部分（对话框、菜单、编辑选中态）铺一层主题色。"""
    tokens = themes.resolve(theme)
    pal = QPalette()
    pal.setColor(QPalette.Window, QColor(tokens["window"]))
    pal.setColor(QPalette.WindowText, QColor(tokens["text_strong"]))
    pal.setColor(QPalette.Base, QColor(tokens["input_bg_deep"]))
    pal.setColor(QPalette.AlternateBase, QColor(tokens["panel"]))
    pal.setColor(QPalette.Text, QColor(tokens["text"]))
    pal.setColor(QPalette.Button, QColor(tokens["control_bg"]))
    pal.setColor(QPalette.ButtonText, QColor(tokens["text_control"]))
    pal.setColor(QPalette.Highlight, QColor(tokens["selection"]))
    pal.setColor(QPalette.HighlightedText, QColor(tokens["on_selection"]))
    pal.setColor(QPalette.ToolTipBase, QColor(tokens["tooltip_bg"]))
    pal.setColor(QPalette.ToolTipText, QColor(tokens["tooltip_text"]))
    pal.setColor(QPalette.PlaceholderText, QColor(tokens["text_dim"]))
    app.setPalette(pal)



def _mix(a, b, t):
    t = max(0.0, min(1.0, t))
    return QColor(
        int(a.red() + (b.red() - a.red()) * t),
        int(a.green() + (b.green() - a.green()) * t),
        int(a.blue() + (b.blue() - a.blue()) * t),
    )


def md3_emphasized_decelerate():
    """Material Design 3 Emphasized Decelerate cubic-bezier(0.05, 0.7, 0.1, 1.0)：入场/弹出/展开。"""
    curve = QEasingCurve(QEasingCurve.BezierSpline)
    curve.addCubicBezierSegment(QPointF(0.05, 0.7), QPointF(0.1, 1.0), QPointF(1.0, 1.0))
    return curve


def md3_emphasized_accelerate():
    """Material Design 3 Emphasized Accelerate cubic-bezier(0.3, 0.0, 0.8, 0.15)：退场。"""
    curve = QEasingCurve(QEasingCurve.BezierSpline)
    curve.addCubicBezierSegment(QPointF(0.3, 0.0), QPointF(0.8, 0.15), QPointF(1.0, 1.0))
    return curve


def md3_standard():
    """Material Design 3 Standard cubic-bezier(0.2, 0.0, 0.0, 1.0)：悬停/收起/状态层过渡。"""
    curve = QEasingCurve(QEasingCurve.BezierSpline)
    curve.addCubicBezierSegment(QPointF(0.2, 0.0), QPointF(0.0, 1.0), QPointF(1.0, 1.0))
    return curve


class ComboPopoverAnimator(QObject):
    """Gemini App / Material Design 3 风格下拉框 Popover（纯位移 + 淡入，零重排闪烁）。

    修复下拉框二次加载/闪烁/卡顿的三个根源：
    1. 关闭 Qt 内置 `Qt.UI_AnimateCombo` 卷帘效果，避免与自定义动画打架；
    2. 在 popup 尚未 show 之前的 Resize/Move 以及 Hide 时预先把 opacity 归 0，
       防止 ShowEvent 之前原生窗口先闪一帧不透明画面；
    3. 保持 popup 尺寸不变（仅做 pos + windowOpacity），避免高度缩放迫使 QListView
       重排及滚动条闪现（即“二次加载”视觉顿挫）。
    """

    POPUP_MS = 175
    SLIDE_OFFSET = 8

    @staticmethod
    def _is_combo_popup(obj):
        if not isinstance(obj, QWidget):
            return False
        if obj.inherits("QComboBoxPrivateContainer"):
            return True
        from PySide6.QtWidgets import QComboBox

        return isinstance(obj.parent(), QComboBox) and bool(obj.windowFlags() & Qt.Popup)

    def eventFilter(self, obj, ev):
        etype = ev.type()
        if etype in (QEvent.Resize, QEvent.Move, QEvent.Show, QEvent.Hide) and self._is_combo_popup(obj):
            if etype in (QEvent.Resize, QEvent.Move):
                if not obj.isVisible():
                    try:
                        obj.setWindowOpacity(0.0)
                    except RuntimeError:
                        pass
            elif etype == QEvent.Show:
                self._animate_open(obj)
            elif etype == QEvent.Hide:
                self._stop_popup_anim(obj, restore_opacity=False)
                try:
                    obj.setWindowOpacity(0.0)
                except RuntimeError:
                    pass
        return False

    def _stop_popup_anim(self, popup, restore_opacity=True):
        prev = getattr(popup, "_afk_pop_anim", None)
        if prev is not None:
            popup._afk_pop_anim = None
            try:
                prev.stop()
                prev.deleteLater()
            except RuntimeError:
                pass
        if restore_opacity:
            try:
                popup.setWindowOpacity(1.0)
            except RuntimeError:
                pass

    def _animate_open(self, popup):
        if getattr(popup, "_afk_pop_anim", None) is not None:
            return
        final_rect = QRect(popup.geometry())
        if final_rect.width() <= 0 or final_rect.height() <= 0:
            try:
                popup.setWindowOpacity(1.0)
            except RuntimeError:
                pass
            return

        from PySide6.QtWidgets import QComboBox

        anchor = popup.parent()
        opening_down = True
        if isinstance(anchor, QComboBox):
            anchor_top = anchor.mapToGlobal(QPoint(0, 0)).y()
            opening_down = final_rect.center().y() >= anchor_top
            gap = 4 if opening_down else -4
            shifted = final_rect.translated(0, gap)
            screen = popup.screen() or anchor.screen()
            if screen is not None:
                avail = screen.availableGeometry()
                if avail.contains(shifted):
                    final_rect = shifted

        final_pos = final_rect.topLeft()
        start_pos = QPoint(
            final_pos.x(),
            final_pos.y() - self.SLIDE_OFFSET if opening_down else final_pos.y() + self.SLIDE_OFFSET,
        )

        group = QParallelAnimationGroup(popup)
        pos_anim = QPropertyAnimation(popup, b"pos", group)
        pos_anim.setDuration(self.POPUP_MS)
        pos_anim.setEasingCurve(md3_emphasized_decelerate())
        pos_anim.setStartValue(start_pos)
        pos_anim.setEndValue(final_pos)

        op_anim = QPropertyAnimation(popup, b"windowOpacity", group)
        op_anim.setDuration(max(125, self.POPUP_MS - 25))
        op_anim.setEasingCurve(md3_emphasized_decelerate())
        op_anim.setStartValue(0.0)
        op_anim.setEndValue(1.0)

        group.addAnimation(pos_anim)
        group.addAnimation(op_anim)

        def _cleanup():
            if getattr(popup, "_afk_pop_anim", None) is group:
                popup._afk_pop_anim = None
            try:
                if popup.isVisible():
                    popup.setWindowOpacity(1.0)
            except RuntimeError:
                pass
            group.deleteLater()

        group.finished.connect(_cleanup)
        popup._afk_pop_anim = group
        popup.setWindowOpacity(0.0)
        popup.move(start_pos)
        group.start()


def install_combo_animator(app):
    """幂等地给 QApplication 安装 Gemini 风格下拉框 Popover 动画拦截器。"""
    if app is None:
        return None
    from PySide6.QtWidgets import QApplication

    QApplication.setEffectEnabled(Qt.UI_AnimateCombo, False)
    existing = getattr(app, "_afk_combo_animator", None)
    if existing is None:
        existing = ComboPopoverAnimator(app)
        app._afk_combo_animator = existing
        app.installEventFilter(existing)
    return existing


def fade_in_widget(widget, duration=210, delay=0):
    """淡入一个控件；动画结束后移除效果，避免常驻开销。"""
    prev = getattr(widget, "_afk_fade_anim", None)
    if prev is not None:
        try:
            prev.stop()
            prev.deleteLater()
        except RuntimeError:
            pass
        widget._afk_fade_anim = None

    effect = QGraphicsOpacityEffect(widget)
    effect.setOpacity(0.0)
    widget.setGraphicsEffect(effect)
    anim = QPropertyAnimation(effect, b"opacity", widget)
    anim.setDuration(duration)
    anim.setStartValue(0.0)
    anim.setEndValue(1.0)
    anim.setEasingCurve(md3_emphasized_decelerate())
    widget._afk_fade_anim = anim

    def _cleanup():
        if getattr(widget, "_afk_fade_anim", None) is anim:
            widget._afk_fade_anim = None
            widget.setGraphicsEffect(None)
        anim.stop()
        anim.deleteLater()

    anim.finished.connect(_cleanup)
    if delay > 0:
        from PySide6.QtCore import QTimer

        QTimer.singleShot(delay, anim.start)
    else:
        anim.start()
    return anim


def fade_in_window(window, duration=260):
    """窗口整体淡入（MD3 Emphasized Decelerate）。"""
    anim = QPropertyAnimation(window, b"windowOpacity", window)
    anim.setDuration(duration)
    anim.setStartValue(0.0)
    anim.setEndValue(1.0)
    anim.setEasingCurve(md3_emphasized_decelerate())
    window.setWindowOpacity(0.0)
    anim.start()
    return anim


def add_shadow(widget, color=None, alpha=110, blur=18, dy=3):
    """给控件加柔和投影（用于主按钮，增加层次感）。

    默认色取当前主题的 accent：浅色主题下深色的 #4c8dff 投影会糊成一片。
    """
    from PySide6.QtWidgets import QGraphicsDropShadowEffect

    if color is None:
        color = accent_color()
    effect = QGraphicsDropShadowEffect(widget)
    shadow_color = QColor(str(color)) if isinstance(color, str) else QColor(color)
    shadow_color.setAlpha(alpha)
    effect.setColor(shadow_color)
    effect.setBlurRadius(blur)
    effect.setOffset(0, dy)
    widget.setGraphicsEffect(effect)
    return effect


# ---------------------------------------------------------------------------
# 按钮：颜色过渡 + 涟漪 + 按压下沉
# ---------------------------------------------------------------------------

# 按钮配色按主题给（gui/themes.py 的 BUTTONS）。这里保留深色默认表的别名，
# 老调用方/探针读 _BUTTON_VARIANTS 仍然拿到深色那一套。
_BUTTON_VARIANTS = themes.BUTTONS[themes.DEFAULT_THEME]

# 当前进程生效的主题。AnimatedButton 的颜色是构造时抓的快照，切换主题后
# 新建的按钮要用新表，所以记在模块级状态里，由 apply_theme() 更新。
_current_theme = themes.DEFAULT_THEME


def current_theme():
    return _current_theme


def accent_color():
    """当前主题的强调色（手绘部分用：焦点环、发光、连线）。

    QSS 里的 $accent 由 build_qss 替换，但 paintEvent 里手绘的颜色拿不到 QSS，
    历史上这些地方直接写死 ACCENT="#4c8dff"，切到浅色主题就会画出一层深色
    光晕。统一从这里取。
    """
    return themes.resolve(_current_theme)["accent"]


def links_color():
    """并行连线的颜色：比强调色更亮一档，深色背景上才看得清。"""
    return themes.resolve(_current_theme)["accent_hover"]


def apply_theme(app, theme, ui_scale=None):
    """切换全局主题与 UI 缩放倍率：记状态 + 重设 QSS 与调色板。"""
    global _current_theme, _current_ui_scale
    _current_theme = themes.normalize_theme(theme)
    if ui_scale is not None:
        _current_ui_scale = normalize_ui_scale(ui_scale)
    if app is not None:
        base_font = app.font()
        base_font.setPixelSize(max(10, int(round(13 * _current_ui_scale))))
        app.setFont(base_font)
        app.setStyleSheet(build_qss(_current_theme, _current_ui_scale))
        apply_palette(app, _current_theme)
        install_combo_animator(app)
    return _current_theme


def button_spec(variant):
    """按当前主题取按钮配色；未知 variant 回退 default。"""
    table = themes.button_variants(_current_theme)
    return table.get(variant) or table["default"]


class AnimatedButton(QPushButton):
    """自绘按钮：悬停/按压颜色过渡，点击涟漪扩散 + 轻微下沉。

    背景、边框、涟漪全部代码绘制（覆盖 QSS 底色）；尺寸 hint 仍来自
    QSS 的 padding/font-size 规则，调用方保持原有 objectName 设置即可。
    """

    HOVER_MS = 140
    PRESS_IN_MS = 70
    PRESS_OUT_MS = 200
    RIPPLE_MS = 450

    def __init__(self, text="", variant="default", parent=None):
        super().__init__(text, parent)
        self._variant_name = variant
        self._variant = button_spec(variant)
        self._colors = self._parse_spec_colors(self._variant)
        self._hover = 0.0
        self._press = 0.0
        self._ripple_center = QPointF()
        self._ripple = -1.0  # <0 表示无涟漪
        self.setCursor(Qt.PointingHandCursor)

        self._anim_hover = self._make_anim(self.HOVER_MS, self._set_hover)
        self._anim_press = self._make_anim(self.PRESS_IN_MS, self._set_press)
        self._anim_ripple = self._make_anim(self.RIPPLE_MS, self._set_ripple)

    @staticmethod
    def _parse_spec_colors(spec):
        """预解析 QColor 对象，避免悬停/涟漪 60fps 动画每帧解析 6 次十六进制字符串。"""
        return {
            "bg": QColor(spec["bg"]),
            "bg_hover": QColor(spec["bg_hover"]),
            "bg_press": QColor(spec["bg_press"]),
            "border": QColor(spec["border"]),
            "border_hover": QColor(spec["border_hover"]),
            "ripple": QColor(spec["ripple"]),
        }

    def set_variant(self, variant):
        """换一套配色（主题切换后由界面调用，避免重建整个控件）。"""
        spec = button_spec(variant)
        if spec is not self._variant or variant != self._variant_name:
            self._variant = spec
            self._variant_name = variant
            self._colors = self._parse_spec_colors(spec)
            self.update()

    @property
    def variant_name(self):
        return self._variant_name

    def _make_anim(self, duration, setter):
        anim = QVariantAnimation(self)
        anim.setDuration(duration)
        anim.setEasingCurve(md3_standard())
        anim.valueChanged.connect(lambda v: setter(float(v)))
        return anim

    def _run(self, anim, start, end, duration=None, easing=None):
        if end == start:
            return
        anim.stop()
        anim.setStartValue(start)
        anim.setEndValue(end)
        if duration is not None:
            anim.setDuration(duration)
        if easing is not None:
            anim.setEasingCurve(easing)
        anim.start()

    def _set_hover(self, v):
        self._hover = v
        self.update()

    def _set_press(self, v):
        self._press = v
        self.update()

    def _set_ripple(self, v):
        self._ripple = v
        self.update()

    def enterEvent(self, ev):
        if self.isEnabled():
            self._run(self._anim_hover, self._hover, 1.0)
        super().enterEvent(ev)

    def leaveEvent(self, ev):
        self._run(self._anim_hover, self._hover, 0.0)
        super().leaveEvent(ev)

    def mousePressEvent(self, ev):
        if ev.button() == Qt.LeftButton and self.isEnabled():
            self._ripple_center = QPointF(ev.position())
            self._run(self._anim_ripple, 0.0, 1.0)
            self._run(self._anim_press, self._press, 1.0)
        super().mousePressEvent(ev)

    def mouseReleaseEvent(self, ev):
        self._run(
            self._anim_press, self._press, 0.0,
            duration=self.PRESS_OUT_MS, easing=QEasingCurve.OutBack,
        )
        super().mouseReleaseEvent(ev)

    def changeEvent(self, ev):
        if ev.type() == QEvent.EnabledChange:
            if not self.isEnabled():
                self._run(self._anim_hover, self._hover, 0.0)
                self._run(self._anim_press, self._press, 0.0)
            self.update()
        super().changeEvent(ev)

    def paintEvent(self, ev):
        from PySide6.QtWidgets import QStyle, QStyleOptionButton

        spec = self._variant
        w, h = self.width(), self.height()
        radius = spec["radius"]

        if not self.isEnabled():
            token = themes.resolve(_current_theme)
            bg = QColor(token["disabled_bg"])
            border = QColor(token["disabled_border"])
        else:
            colors = self._colors
            bg = _mix(colors["bg"], colors["bg_hover"], self._hover)
            border = _mix(colors["border"], colors["border_hover"], self._hover)
            if self._press > 0:
                bg = _mix(bg, colors["bg_press"], self._press)
                border = _mix(border, colors["bg_press"], self._press * 0.6)

        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)

        path = QPainterPath()
        path.addRoundedRect(QRectF(0.5, 0.5, w - 1.0, h - 1.0), radius, radius)

        if spec["gradient"] > 0 and self.isEnabled():
            grad = QLinearGradient(0, 0, 0, h)
            grad.setColorAt(0.0, bg.lighter(100 + int(spec["gradient"] * 100)))
            grad.setColorAt(1.0, bg.darker(100 + int(spec["gradient"] * 100)))
            painter.fillPath(path, grad)
        else:
            painter.fillPath(path, bg)
        painter.setPen(QPen(border, 1.0))
        painter.drawPath(path)

        # Linear / Apple 风格微高光：上边缘一条极淡的内侧高光，让扁平控件具备细腻质感
        if self.isEnabled() and self._press < 0.5 and h >= 20:
            sheen = QColor(255, 255, 255, 36 if self._variant_name == "primary" else 14)
            painter.setPen(QPen(sheen, 0.8))
            inset_x = max(2.5, radius * 0.65)
            painter.drawLine(QPointF(inset_x, 1.4), QPointF(max(inset_x, w - inset_x), 1.4))

        if self.hasFocus() and self.isEnabled():
            ring = QPainterPath()
            ring.addRoundedRect(QRectF(1.5, 1.5, w - 3.0, h - 3.0), radius, radius)
            focus_color = QColor(accent_color())
            focus_color.setAlpha(150)
            painter.setPen(QPen(focus_color, 1.4))
            painter.drawPath(ring)

        if 0.0 <= self._ripple < 1.0 and self.isEnabled():
            p = self._ripple
            max_r = 0.75 * (w * w + h * h) ** 0.5
            radius_r = 4.0 + p * max_r
            alpha = int(95 * (1.0 - p) ** 1.5)
            if alpha > 0:
                ripple_color = QColor(self._colors["ripple"])
                ripple_color.setAlpha(alpha)
                painter.save()
                painter.setClipPath(path)
                painter.setPen(Qt.NoPen)
                painter.setBrush(ripple_color)
                painter.drawEllipse(self._ripple_center, radius_r, radius_r)
                painter.restore()

        opt = QStyleOptionButton()
        self.initStyleOption(opt)
        painter.save()
        if self._press > 0:
            painter.translate(0.0, self._press)
        self.style().drawControl(QStyle.CE_PushButtonLabel, opt, painter, self)
        painter.restore()


# ---------------------------------------------------------------------------
# 平滑滚动
# ---------------------------------------------------------------------------

class SmoothScroller(QObject):
    """给 QAbstractScrollArea 装上带缓动的滚轮滚动。

    拦截 viewport 的 Wheel 事件，用 QPropertyAnimation 缓动滚动条；
    连续滚动时目标值累加、动画从当前位置继续，不会跳变。
    """

    def __init__(self, area, duration=260, notches=3.0, parent=None):
        super().__init__(area if parent is None else parent)
        self._area = area
        self._duration = duration
        self._notches = float(notches)
        self._targets = {}
        self._anims = {}
        area.viewport().installEventFilter(self)

    def eventFilter(self, watched, ev):
        if ev.type() != QEvent.Wheel:
            return False
        delta = ev.angleDelta()
        vertical = abs(delta.y()) >= abs(delta.x())
        raw = delta.y() if vertical else delta.x()
        if vertical:
            bar = self._area.verticalScrollBar()
        else:
            bar = self._area.horizontalScrollBar()
        if raw == 0 or bar is None or bar.maximum() <= bar.minimum():
            return False
        step = max(bar.singleStep(), 1) * self._notches
        anim = self._anims.get(bar)
        if anim is None:
            anim = QPropertyAnimation(bar, b"value", bar)
            anim.setEasingCurve(md3_emphasized_decelerate())
            self._anims[bar] = anim
        # 动画未在跑时以滚动条当前真实位置为起点（否则用户手拖滑块或程序切顶后，
        # 下一次滚轮会跳回上一次滚轮留下的旧 _targets）；连续快速滚轮期间动画仍在
        # Running，此时继续从 _targets 累加目标位置，手感顺滑不吞步长。
        if anim.state() == QPropertyAnimation.Running:
            base = self._targets.get(bar, bar.value())
        else:
            base = bar.value()
        target = int(round(base - (raw / 120.0) * step))
        target = max(bar.minimum(), min(bar.maximum(), target))
        self._targets[bar] = target
        anim.stop()
        anim.setStartValue(bar.value())
        anim.setEndValue(target)
        anim.setDuration(max(120, min(420, int(self._duration * (1.0 + abs(target - bar.value()) / max(step, 1) * 0.25)))))
        anim.start()
        return True


def enable_smooth_scroll(area):
    """给滚动区域挂平滑滚动；列表控件再切换到像素级滚动。"""
    SmoothScroller(area)
    if isinstance(area, QAbstractItemView):
        area.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        area.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)


# ---------------------------------------------------------------------------
# Tab：滑动指示条 + 页面淡入
# ---------------------------------------------------------------------------

class AnimatedTabBar(QTabBar):
    """切换 Tab 时指示条从旧位置滑到新位置。"""

    SLIDE_MS = 280

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setDrawBase(False)
        self._indicator = QRectF()
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(self.SLIDE_MS)
        self._anim.setEasingCurve(md3_emphasized_decelerate())
        self._anim.valueChanged.connect(self._on_value)
        self.currentChanged.connect(self._slide_to_current)

    def _on_value(self, value):
        self._indicator = QRectF(value)
        self.update()

    def _snap(self):
        index = self.currentIndex()
        self._anim.stop()
        if 0 <= index < self.count():
            self._indicator = QRectF(self.tabRect(index))
        self.update()

    def _slide_to_current(self, index):
        if index < 0 or self.count() == 0:
            return
        rect = QRectF(self.tabRect(index))
        if rect.isNull():
            return
        if not self._indicator.isValid():
            self._indicator = rect
            self.update()
            return
        self._anim.stop()
        self._anim.setStartValue(self._indicator)
        self._anim.setEndValue(rect)
        self._anim.start()

    def showEvent(self, ev):
        super().showEvent(ev)
        self._snap()

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self._snap()

    def tabInserted(self, index):
        super().tabInserted(index)
        self._snap()

    def tabRemoved(self, index):
        super().tabRemoved(index)
        self._snap()

    def paintEvent(self, ev):
        super().paintEvent(ev)
        index = self.currentIndex()
        if index < 0 or not self._indicator.isValid() or self._indicator.isNull():
            return
        if self._indicator.bottom() > self.height():
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        tab = self._indicator
        bar_w = tab.width() * 0.62
        bar_rect = QRectF(
            tab.center().x() - bar_w / 2.0,
            self.height() - 3.5,
            bar_w,
            3.0,
        )
        glow = QColor(accent_color())
        glow.setAlpha(70)
        painter.setPen(Qt.NoPen)
        painter.setBrush(glow)
        painter.drawRoundedRect(
            QRectF(bar_rect.left(), bar_rect.top() - 1.5, bar_rect.width(), bar_rect.height() + 1.5),
            2.0, 2.0,
        )
        painter.setBrush(QColor(accent_color()))
        painter.drawRoundedRect(bar_rect, 1.5, 1.5)


class AnimatedTabWidget(QTabWidget):
    """AnimatedTabBar + 页面切换淡入。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setTabBar(AnimatedTabBar())
        self.currentChanged.connect(self._fade_current)

    def paintEvent(self, ev):
        """自己给页签条那一行铺底色。

        为什么不在 QSS 里写 QTabWidget { background: ... }：Qt 的 QTabWidget 本体
        不绘制背景，QTabBar 又被上面那条规则设成 transparent，于是页签之间的空隙
        和页签右侧的空白完全透明——没设背景图时露出主窗口的 $window 尚可，设了
        自定义背景图之后那块图片直接透出来，未选中页签的灰字压在彩色图上读不出。
        实测四种 QSS 写法（QTabWidget / QTabBar / QTabWidget::tab-bar / ::pane）
        都改不动这块像素，只能自绘。
        """
        bar = self.tabBar()
        if bar is not None and bar.isVisible():
            height = bar.geometry().height()
            if height > 0:
                # 必须先铺底，再交给父类把页签和页面画上去（顺序反了字就没了）。
                painter = QPainter(self)
                painter.fillRect(
                    0,
                    bar.geometry().top(),
                    self.width(),
                    height,
                    QColor(themes.resolve(_current_theme)["window"]),
                )
                painter.end()
        super().paintEvent(ev)

    def _fade_current(self, index):
        page = self.widget(index)
        if page is not None:
            fade_in_widget(page, duration=180)


# ---------------------------------------------------------------------------
# 状态点：呼吸脉冲
# ---------------------------------------------------------------------------

class StatusDot(QWidget):
    """运行中/卡死时呼吸脉冲的状态点。"""

    TICK_MS = 33

    def __init__(self, color=None, pulse=False, period=1.6, parent=None):
        super().__init__(parent)
        self.setFixedSize(16, 16)
        # 默认色按当前主题的「等待」取。写死 #7d879c（深色主题的 pending）在
        # 浅色卡片上对比度只有 3.61，淡到看不清；调用方通常都会显式传色，
        # 这层兜底不该把深色值带进浅色主题。
        self._color = QColor(str(color or themes.status_color(_current_theme, "pending")))
        self._pulse = bool(pulse)
        self._period = float(period)
        self._t0 = time.monotonic()
        self._phase = 0.0
        self._timer = None

    def _ensure_timer(self):
        if self._timer is None:
            from PySide6.QtCore import QTimer

            self._timer = QTimer(self)
            self._timer.setInterval(self.TICK_MS)
            self._timer.timeout.connect(self._tick)
        return self._timer

    def _tick(self):
        elapsed = (time.monotonic() - self._t0) % self._period
        self._phase = 0.5 - 0.5 * math.cos(2.0 * math.pi * elapsed / self._period)
        self.update()

    def set_state(self, color, pulse, period=None):
        target = QColor(str(color))
        pulse = bool(pulse)
        changed = target != self._color or pulse != self._pulse
        self._color = target
        self._pulse = pulse
        if period is not None:
            self._period = float(period)
        timer = self._ensure_timer()
        if self._pulse:
            if self.isVisible() and (changed or not timer.isActive()):
                self._t0 = time.monotonic()
                timer.start()
        else:
            timer.stop()
            self._phase = 0.0
        # 状态没变就不用重画：脉冲态本身每 33ms 自己 update；静止态本来就不动。
        # 300ms 轮询下每张卡每轮都会调到这里，无条件 update 等于 5 张卡 ×
        # 每轮一次无效重绘（实测空转 20 轮 100 次）。
        if changed:
            self.update()

    def showEvent(self, ev):
        super().showEvent(ev)
        if self._pulse:
            timer = self._ensure_timer()
            if not timer.isActive():
                self._t0 = time.monotonic()
                timer.start()

    def hideEvent(self, ev):
        if self._timer is not None and self._timer.isActive():
            self._timer.stop()
        super().hideEvent(ev)

    def paintEvent(self, ev):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        center = QPointF(self.width() / 2.0, self.height() / 2.0)
        color = QColor(self._color)

        halo = QColor(color)
        halo.setAlpha(46)
        painter.setBrush(halo)
        painter.drawEllipse(center, 7.5, 7.5)

        if self._pulse and self._phase > 0.01:
            ring = QColor(color)
            ring.setAlpha(int(150 * (1.0 - self._phase)))
            painter.setBrush(ring)
            ring_r = 4.0 + self._phase * 5.0
            painter.drawEllipse(center, ring_r, ring_r)

        painter.setBrush(color)
        painter.drawEllipse(center, 3.6, 3.6)

        core = QColor("#ffffff")
        core.setAlpha(110)
        painter.setBrush(core)
        painter.drawEllipse(QPointF(center.x() - 1.0, center.y() - 1.2), 1.1, 1.1)


# ---------------------------------------------------------------------------
# 状态胶囊：颜色渐变
# ---------------------------------------------------------------------------

class AnimatedPill(QWidget):
    """背景/边框/文字颜色平滑过渡的状态胶囊（替代 QLabel#pill）。"""

    def __init__(self, text="", color=None, parent=None):
        super().__init__(parent)
        self._text = str(text)
        # 同 StatusDot：默认「等待」色跟当前主题走，别把深色主题的值带进浅色。
        color = color or themes.status_color(_current_theme, "pending")
        self._cur = QColor(str(color))
        self._target = QColor(str(color))
        self.refresh_scale()
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(300)
        self._anim.setEasingCurve(md3_emphasized_decelerate())
        self._anim.valueChanged.connect(self._on_value)

    def refresh_scale(self):
        font = QFont("Microsoft YaHei UI")
        font.setPixelSize(max(10, int(round(13 * _current_ui_scale))))
        font.setWeight(QFont.Bold)
        self.setFont(font)
        self.updateGeometry()
        self.update()

    def _on_value(self, value):
        self._cur = QColor(value)
        self.update()

    def set_state(self, text, color):
        text = str(text)
        text_changed = text != self._text
        self._text = text
        target = QColor(str(color))
        if text_changed:
            # 只有文字变了才需要让布局重算 sizeHint；配色变了不影响尺寸。
            # 300ms 轮询下胶囊每轮都会被 set_state 一次，无条件 updateGeometry
            # 会把整条布局链都标脏（实测空转 20 轮白打 20 次布局失效）。
            self.updateGeometry()
        if target == self._target:
            # 状态未变（如 300ms 轮询重复设置）：不打断进行中的过渡动画
            if text_changed:
                self.update()
            return
        self._target = target
        self._anim.stop()
        self._anim.setStartValue(QColor(self._cur))
        self._anim.setEndValue(target)
        self._anim.start()
        self.update()

    def sizeHint(self):
        fm = self.fontMetrics()
        return QSize(fm.horizontalAdvance(self._text) + 30, fm.height() + 12)

    def paintEvent(self, ev):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        radius = rect.height() / 2.0

        bg = QColor(self._cur)
        bg.setAlpha(36)
        border = QColor(self._cur)
        border.setAlpha(120)
        path = QPainterPath()
        path.addRoundedRect(rect, radius, radius)
        painter.fillPath(path, bg)
        painter.setPen(QPen(border, 1.0))
        painter.drawPath(path)

        painter.setPen(QColor(self._cur))
        painter.setFont(self.font())
        painter.drawText(self.rect(), Qt.AlignCenter, self._text)


# ---------------------------------------------------------------------------
# 卡片：悬停边框过渡
# ---------------------------------------------------------------------------

class SubNavBar(QFrame):
    """顶部子导航条：独立方框标签（支持横向拖动 + 弹簧物理动画重排）+ 右侧可选控件槽。

    「项目配置」页（每个项目一个方框标签 + 安装下拉）与「设置」页（分组标签）共用。
    标签太多放不下时整条横向可滚动，不会把窗口最小宽度顶出去。
    """

    from PySide6.QtCore import Signal as _Signal

    current_changed = _Signal(str)
    order_changed = _Signal(list)

    DRAG_THRESHOLD = 6

    def __init__(self, draggable=True, parent=None):
        super().__init__(parent)
        from PySide6.QtWidgets import QButtonGroup, QHBoxLayout, QScrollArea

        self.setObjectName("subNavBar")
        self._draggable = bool(draggable)
        self._drag_btn = None
        self._settling_btn = None
        self._drag_press_global = None
        self._drag_grab_x = 0
        self._dragging = False
        self._tab_springs = {}
        self._spring_last_tick = 0.0
        self._spring_timer = QTimer(self)
        self._spring_timer.setInterval(16)
        self._spring_timer.timeout.connect(self._tick_tab_springs)

        outer = QHBoxLayout(self)
        outer.setContentsMargins(10, 7, 10, 7)
        outer.setSpacing(8)
        self._scroll = QScrollArea()
        self._scroll.setFrameShape(QFrame.NoFrame)
        self._scroll.setWidgetResizable(True)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        self._scroll.setFixedHeight(max(34, int(round(40 * _current_ui_scale))))
        holder = QWidget()
        holder.setObjectName("subNavHolder")
        holder.setStyleSheet("QWidget#subNavHolder { background: transparent; }")
        self._holder = holder
        self._tabs_layout = QHBoxLayout(holder)
        self._tabs_layout.setContentsMargins(0, 1, 0, 1)
        self._tabs_layout.setSpacing(6)
        self._tabs_layout.addStretch(1)
        self._scroll.setWidget(holder)
        outer.addWidget(self._scroll, 1)
        self._trail = QHBoxLayout()
        self._trail.setSpacing(8)
        outer.addLayout(self._trail)
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._tabs = {}
        self._tab_order = []
        self._group.buttonClicked.connect(lambda btn: self.current_changed.emit(btn.property("tabKey")))
        self._wheel = SmoothScroller(self._scroll, notches=2.0)
        self._scroll.viewport().installEventFilter(self)

    def refresh_scale(self):
        self._scroll.setFixedHeight(max(34, int(round(40 * _current_ui_scale))))
        if not self._dragging and not self._tab_springs:
            self._tabs_layout.invalidate()
            self._tabs_layout.activate()

    def _repolish_tab(self, btn):
        style = btn.style()
        if style is not None:
            style.unpolish(btn)
            style.polish(btn)
        btn.update()

    def _tab_slot_geometry(self):
        widths = [max(24, self._tabs[k].width(), self._tabs[k].sizeHint().width()) for k in self._tab_order]
        spacing = float(self._tabs_layout.spacing())
        left = float(self._tabs_layout.contentsMargins().left())
        return widths, compute_tab_slots(widths, spacing=spacing, left_margin=left), spacing, left

    def _spring_to_slots(self, exclude_btn=None):
        if not self._tab_order:
            return
        _widths, slots, _spacing, _left = self._tab_slot_geometry()
        for idx, key in enumerate(self._tab_order):
            btn = self._tabs.get(key)
            if btn is None or btn is exclude_btn:
                continue
            target_x = float(slots[idx][0])
            existing = self._tab_springs.get(btn)
            if existing is not None:
                existing["tx"] = target_x
                existing["y"] = int(btn.y())
            else:
                cur_x = float(btn.x())
                if abs(cur_x - target_x) < 0.5:
                    continue
                self._tab_springs[btn] = {
                    "x": cur_x,
                    "vx": 0.0,
                    "tx": target_x,
                    "y": int(btn.y()),
                }
        if self._tab_springs and not self._spring_timer.isActive():
            self._spring_last_tick = time.monotonic()
            self._spring_timer.start()

    def _tick_tab_springs(self):
        now = time.monotonic()
        dt = (now - self._spring_last_tick) if self._spring_last_tick > 0 else 0.016
        self._spring_last_tick = now
        finished = []
        for btn, st in list(self._tab_springs.items()):
            if btn is self._drag_btn and self._dragging:
                continue
            nx, vx, settled = spring_step(st["x"], st["vx"], st["tx"], dt)
            try:
                if settled:
                    btn.move(int(round(st["tx"])), st["y"])
                    finished.append(btn)
                else:
                    st["x"] = nx
                    st["vx"] = vx
                    btn.move(int(round(nx)), st["y"])
            except RuntimeError:
                finished.append(btn)
        for btn in finished:
            self._tab_springs.pop(btn, None)
        if self._settling_btn is not None:
            try:
                self._settling_btn.raise_()
            except RuntimeError:
                self._settling_btn = None
        if not self._tab_springs and self._spring_timer.isActive():
            self._spring_timer.stop()
            self._settling_btn = None
            if not self._dragging:
                self._sync_layout_order()
                self._tabs_layout.setEnabled(True)
                self._tabs_layout.activate()

    def _stop_tab_springs(self):
        if self._spring_timer.isActive():
            self._spring_timer.stop()
        self._tab_springs.clear()
        self._settling_btn = None
        self._tabs_layout.setEnabled(True)

    def _sync_layout_order(self):
        if not self._tab_order:
            return
        for key in self._tab_order:
            btn = self._tabs.get(key)
            if btn is not None:
                self._tabs_layout.removeWidget(btn)
        for idx, key in enumerate(self._tab_order):
            btn = self._tabs.get(key)
            if btn is not None:
                self._tabs_layout.insertWidget(idx, btn)

    def eventFilter(self, obj, ev):
        # 鼠标滚轮在这条横向栏上用来横向滚动
        if obj is self._scroll.viewport() and ev.type() == QEvent.Wheel:
            bar = self._scroll.horizontalScrollBar()
            if bar.maximum() > 0:
                bar.setValue(bar.value() - ev.angleDelta().y())
                return True
            return super().eventFilter(obj, ev)

        if self._draggable and isinstance(obj, QPushButton) and obj.property("tabKey") in self._tabs:
            etype = ev.type()
            if etype == QEvent.MouseButtonPress and ev.button() == Qt.LeftButton:
                self._drag_btn = obj
                self._drag_press_global = ev.globalPosition().toPoint()
                self._drag_grab_x = self._holder.mapFromGlobal(self._drag_press_global).x() - obj.x()
                self._dragging = False
            elif etype == QEvent.MouseMove and self._drag_btn is obj and self._drag_press_global is not None:
                cur_global = ev.globalPosition().toPoint()
                if not self._dragging:
                    if abs(cur_global.x() - self._drag_press_global.x()) >= self.DRAG_THRESHOLD:
                        self._dragging = True
                        self._settling_btn = None
                        self._tabs_layout.setEnabled(False)
                        obj.setProperty("dragging", True)
                        self._repolish_tab(obj)
                        obj.setCursor(Qt.ClosedHandCursor)
                        add_shadow(obj, color=QColor("#0f172a"), alpha=52, blur=16, dy=4)
                        obj.raise_()
                if self._dragging and len(self._tab_order) > 1:
                    x_holder = self._holder.mapFromGlobal(cur_global).x()
                    max_x = max(0, self._holder.width() - obj.width())
                    new_x = max(0, min(x_holder - self._drag_grab_x, max_x))
                    obj.move(new_x, obj.y())
                    obj.raise_()

                    key = obj.property("tabKey")
                    cur_idx = self._tab_order.index(key)
                    widths, _slots, spacing, left = self._tab_slot_geometry()
                    drag_center_x = float(new_x) + obj.width() * 0.5
                    target_idx = pick_tab_drop_index(
                        drag_center_x,
                        widths,
                        cur_idx,
                        spacing=spacing,
                        left_margin=left,
                        hysteresis=6.0,
                    )
                    if target_idx != cur_idx:
                        self._tab_order.pop(cur_idx)
                        self._tab_order.insert(target_idx, key)
                        self._spring_to_slots(exclude_btn=obj)
                        obj.raise_()
                    return True
            elif etype == QEvent.MouseButtonRelease and self._drag_btn is obj:
                was_dragging = self._dragging
                self._drag_btn = None
                self._drag_press_global = None
                self._dragging = False
                obj.setProperty("dragging", False)
                self._repolish_tab(obj)
                obj.setCursor(Qt.PointingHandCursor)
                if was_dragging:
                    obj.setGraphicsEffect(None)
                    obj.setDown(False)
                    self._settling_btn = obj
                    self._sync_layout_order()
                    self._spring_to_slots(exclude_btn=None)
                    obj.raise_()
                    if not self._tab_springs:
                        self._settling_btn = None
                        self._tabs_layout.setEnabled(True)
                        self._tabs_layout.activate()
                    self.order_changed.emit(self.tab_keys())
                    return True
        return super().eventFilter(obj, ev)

    def add_trailing(self, widget):
        self._trail.addWidget(widget)

    def clear_tabs(self):
        self._stop_tab_springs()
        for btn in list(self._tabs.values()):
            btn.removeEventFilter(self)
            self._group.removeButton(btn)
            self._tabs_layout.removeWidget(btn)
            btn.setParent(None)
            btn.deleteLater()
        self._tabs = {}
        self._tab_order = []

    def add_tab(self, key, label, icon=None, tooltip=""):
        btn = QPushButton(label)
        btn.setObjectName("subNavTab")
        btn.setCheckable(True)
        btn.setCursor(Qt.PointingHandCursor)
        btn.setProperty("tabKey", key)
        btn.setProperty("dragging", False)
        if tooltip:
            btn.setToolTip(tooltip)
        if icon is not None:
            btn.setIcon(icon)
        btn.installEventFilter(self)
        self._group.addButton(btn)
        self._tabs_layout.insertWidget(self._tabs_layout.count() - 1, btn)
        self._tabs[key] = btn
        self._tab_order.append(key)
        return btn

    def apply_order(self, keys):
        """按给定顺序重排已有标签（未知键忽略，未提及的键追加在尾部）。"""
        if not keys or not self._tab_order:
            return
        wanted = [k for k in keys if k in self._tabs]
        seen = set(wanted)
        final_order = wanted + [k for k in self._tab_order if k not in seen]
        if final_order == self._tab_order:
            return
        self._stop_tab_springs()
        self._tab_order = final_order
        self._sync_layout_order()

    def tab_keys(self):
        return list(self._tab_order)

    def set_tab_icon(self, key, icon):
        btn = self._tabs.get(key)
        if btn is not None:
            btn.setIcon(icon)

    def current_key(self):
        btn = self._group.checkedButton()
        return btn.property("tabKey") if btn is not None else None

    def set_current(self, key, emit=False):
        btn = self._tabs.get(key)
        if btn is None:
            return False
        btn.setChecked(True)
        self._scroll.ensureWidgetVisible(btn, 24, 0)
        if emit:
            self.current_changed.emit(key)
        return True


class HoverGlowCard(QFrame):
    """悬停时边框与表面微光平滑过渡的卡片容器（Linear / Apple 极简卡片质感）。"""

    HOVER_MS = 190

    def __init__(self, parent=None):
        super().__init__(parent)
        self._hover = 0.0
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(self.HOVER_MS)
        self._anim.setEasingCurve(md3_standard())
        self._anim.valueChanged.connect(self._set_hover)

    def _set_hover(self, v):
        self._hover = float(v)
        self.update()

    def enterEvent(self, ev):
        self._anim.stop()
        self._anim.setStartValue(self._hover)
        self._anim.setEndValue(1.0)
        self._anim.start()
        super().enterEvent(ev)

    def leaveEvent(self, ev):
        self._anim.stop()
        self._anim.setStartValue(self._hover)
        self._anim.setEndValue(0.0)
        self._anim.start()
        super().leaveEvent(ev)

    def paintEvent(self, ev):
        super().paintEvent(ev)
        if self._hover <= 0.01:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = QPainterPath()
        path.addRoundedRect(rect, 11.5, 11.5)

        token = themes.resolve(_current_theme)
        # 极轻微的表面提亮叠层（模拟 Apple/Linear 悬停时的微妙层级抬升）
        tint = QColor(accent_color())
        tint.setAlpha(int(10 * self._hover))
        painter.fillPath(path, tint)

        border = _mix(QColor(token["card_border"]), QColor(accent_color()), self._hover * 0.68)
        painter.setPen(QPen(border, 1.15))
        painter.drawPath(path)

        highlight = QColor(token["text_strong"])
        highlight.setAlpha(int(12 * self._hover))
        top = QPainterPath()
        top.addRoundedRect(QRectF(rect.left() + 12.0, rect.top() + 0.5, max(0.0, rect.width() - 24.0), 1.2), 0.6, 0.6)
        painter.setPen(Qt.NoPen)
        painter.setBrush(highlight)
        painter.drawPath(top)


class CardBackground(QWidget):
    """界面背景：纯色（QSS 的 $window）之上可选铺一张自定义背景图。

    缓存按当前窗口尺寸等比缩放后的 QPixmap：避免每次子控件局部重绘（如 30fps
    呼吸点、按钮悬停）都在 paintEvent 里对原图做一次 CPU 双线性 SmoothTransformation。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WA_NoSystemBackground, True)
        self._pixmap = None
        self._scaled_pixmap = None
        self._scaled_key = None
        self._opacity = 100
        self._fill = QColor(themes.DARK["window"])

    def set_image(self, path):
        """设置背景图路径；空/不存在/解码失败都按「没有背景图」处理。"""
        self._pixmap = None
        self._scaled_pixmap = None
        self._scaled_key = None
        text = str(path or "").strip()
        if text:
            candidate = Path(text)
            if not candidate.is_absolute():
                candidate = Path(__file__).resolve().parents[1] / text
            if candidate.is_file():
                pix = QPixmap(str(candidate))
                if not pix.isNull():
                    self._pixmap = pix
        self.update()

    def image_path_loaded(self):
        return self._pixmap is not None

    def set_opacity(self, percent):
        try:
            val = max(0, min(100, int(percent)))
        except (TypeError, ValueError):
            val = 100
        if val != self._opacity:
            self._opacity = val
            self.update()

    def set_fill(self, color):
        target = QColor(color)
        if target != self._fill:
            self._fill = target
            self.update()

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self._scaled_pixmap = None
        self._scaled_key = None

    def _ensure_scaled(self):
        size = self.size()
        if self._pixmap is None or size.width() <= 0 or size.height() <= 0:
            return None
        key = (self._pixmap.cacheKey(), size.width(), size.height())
        if self._scaled_key != key or self._scaled_pixmap is None:
            self._scaled_pixmap = self._pixmap.scaled(
                size, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation
            )
            self._scaled_key = key
        return self._scaled_pixmap

    def paintEvent(self, ev):
        painter = QPainter(self)
        painter.fillRect(self.rect(), self._fill)
        if self._pixmap is None or self._opacity <= 0:
            return
        scaled = self._ensure_scaled()
        if scaled is None:
            return
        painter.setOpacity(self._opacity / 100.0)
        x = (scaled.width() - self.width()) // 2
        y = (scaled.height() - self.height()) // 2
        painter.drawPixmap(-x, -y, scaled)

