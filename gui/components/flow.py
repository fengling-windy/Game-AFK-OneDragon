"""流式卡片布局与并行连线组件（拆分自 gui/modern.py）。"""

import logging
import math
import time

from PySide6.QtCore import (
    QPointF,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTimer,
)
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QLayout, QSizePolicy, QWidget, QWidgetItem

from gui import themes
from gui.spring import spring_step
from gui.style.qss import accent_color, current_theme


def _mix(a, b, t):
    t = max(0.0, min(1.0, t))
    return QColor(
        int(a.red() + (b.red() - a.red()) * t),
        int(a.green() + (b.green() - a.green()) * t),
        int(a.blue() + (b.blue() - a.blue()) * t),
    )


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
        self._floating_widgets = []
        self._floating_set = set()
        self._slot_rects = []
        self._floating_slot_rect = None
        self._floating_slot_rects = {}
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

    # -- 拖动中的「浮起」控件（支持单卡或整个并行组作为整体浮起） ---------------
    def set_floating(self, widget):
        """拖动期间让单张卡或并行组所有卡片脱离排版、由外部手动定位（跟随光标）。"""
        if widget is None:
            self.clear_floating()
            return
        if isinstance(widget, (list, tuple, set)):
            widgets = [w for w in widget if w is not None]
        else:
            widgets = [widget]
        self._floating_widgets = widgets
        self._floating_set = set(widgets)
        self._floating = widgets[0] if widgets else None

    def clear_floating(self):
        self._floating = None
        self._floating_widgets = []
        self._floating_set = set()
        self._floating_slot_rect = None
        self._floating_slot_rects = {}

    def floating(self):
        return self._floating

    def floating_widgets(self):
        return list(self._floating_widgets)

    def is_floating(self, widget):
        return widget in self._floating_set

    # -- 折行计算与弹簧重排 -------------------------------------------------
    def slot_rects(self):
        return list(self._slot_rects)

    def floating_slot_rect(self, widget=None):
        if widget is not None:
            return self._floating_slot_rects.get(widget)
        return self._floating_slot_rect

    def floating_slot_rects(self):
        return [
            self._floating_slot_rects[w]
            for w in self._floating_widgets
            if w in self._floating_slot_rects
        ]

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
            if widget in self._floating_set:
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

        floating_set = self._floating_set if not test_only else set()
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
                self._floating_slot_rects = {}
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
        floating_slots = {}
        for item, x, item_y, cell, height in planned:
            target = QRectF(x, effective.y() + v_offset + item_y, cell, height).toAlignedRect()
            if not test_only:
                slot_rects.append(target)
                widget = item.widget()
                if widget is not None and widget in floating_set:
                    floating_slots[widget] = target
                    if floating_slot is None:
                        floating_slot = target
                    self._springs.pop(widget, None)
                else:
                    self._place(item, target)

        if not test_only:
            self._slot_rects = slot_rects
            self._floating_slot_rect = floating_slot
            self._floating_slot_rects = floating_slots
            self._animate_next = False
            hook = self._anim_step_hook
            if hook is not None and (self._springs or floating_set):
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
                card_y = y_rel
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

    def floating_widgets(self):
        return self._flow.floating_widgets()

    def is_floating(self, widget):
        return self._flow.is_floating(widget)

    def floating_slot_rect(self, widget=None):
        return self._flow.floating_slot_rect(widget)

    def paintEvent(self, ev):
        super().paintEvent(ev)
        slots = [r for r in self._flow.floating_slot_rects() if r is not None and r.isValid()]
        if not slots:
            return
        union = QRect(slots[0])
        for r in slots[1:]:
            union = union.united(r)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        pad = 6.0 if len(slots) >= 2 else -1.5
        rect = QRectF(union).adjusted(-pad, -pad, pad, pad)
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
        self._color = QColor(themes.resolve(current_theme())["accent"])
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

    def _widget_rect(self, widget, follow_floating=False):
        """卡片几何：箭头锚定在目标虚线槽位；整体拖拽并行组时外框跟随浮动卡片移动。"""
        parent = self.parentWidget()
        if (
            not follow_floating
            and parent is not None
            and hasattr(parent, "is_floating")
            and parent.is_floating(widget)
        ):
            slot = parent.floating_slot_rect(widget) if hasattr(parent, "floating_slot_rect") else None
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
        parent = self.parentWidget()
        for group in self._groups:
            valid = [w for w in group if w is not None]
            if len(valid) < 2:
                continue
            group_floating = (
                parent is not None
                and hasattr(parent, "is_floating")
                and all(parent.is_floating(w) for w in valid)
            )
            rects = [self._widget_rect(w, follow_floating=group_floating) for w in valid]
            is_active = bool(self._active) and any(w in self._active for w in valid)
            self._draw_parallel_group(painter, rects, is_active or group_floating)
        if len(self._steps) >= 2:
            self._draw_step_arrows(painter)

    def _draw_parallel_group(self, painter, rects, is_active):
        """用柔和的圆角蓝色框线包住同一并行组卡片（不绘制「并行」文字角标）。"""
        left = min(r.left() for r in rects)
        top = min(r.top() for r in rects)
        right = max(r.right() for r in rects)
        bottom = max(r.bottom() for r in rects)
        pad = 7.0
        box = QRectF(left - pad, top - pad, (right - left) + pad * 2, (bottom - top) + pad * 2)

        color = QColor(self._color)
        dark = current_theme() == "dark"
        # 柔和底色仅画在卡片外围间隙，扣除卡片区域，避免把白卡片染成淡蓝底
        box_path = QPainterPath()
        box_path.addRoundedRect(box, 12.0, 12.0)
        cards_path = QPainterPath()
        for r in rects:
            cards_path.addRoundedRect(r, 10.0, 10.0)
        ring_path = box_path.subtracted(cards_path)

        fill = QColor(color)
        fill.setAlpha((26 if is_active else 16) if dark else (24 if is_active else 14))
        painter.setPen(Qt.NoPen)
        painter.setBrush(fill)
        painter.drawPath(ring_path)

        border = QColor(color)
        border.setAlpha((210 if is_active else 145) if dark else (185 if is_active else 130))
        pen = QPen(border, 1.8 if is_active else 1.4)
        pen.setStyle(Qt.SolidLine)
        pen.setCapStyle(Qt.RoundCap)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        painter.drawRoundedRect(box, 12.0, 12.0)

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
        token = themes.resolve(current_theme())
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
                        mid_x = (start.x() + end.x()) * 0.5
                        path.lineTo(QPointF(mid_x, start.y()))
                        path.lineTo(QPointF(mid_x, end.y()))
                        path.lineTo(end)
                    self._stroke_arrow_path(painter, path, arrow_col, glow_col)
                    self._draw_arrowhead(painter, end, 1.0, 0.0, arrow_col)
                else:
                    # 正交总线汇合/分叉：各源卡水平伸出 -> 中间竖直总线合并 -> 水平箭头指向目标卡
                    all_ys = prev_ys + next_ys
                    min_y = min(all_ys)
                    max_y = max(all_ys)
                    bus_path = QPainterPath()
                    for r in prev_rects:
                        y = r.center().y()
                        bus_path.moveTo(QPointF(r.right() + 5.0, y))
                        bus_path.lineTo(QPointF(gap_mid_x, y))
                    if max_y - min_y > 1.0:
                        bus_path.moveTo(QPointF(gap_mid_x, min_y))
                        bus_path.lineTo(QPointF(gap_mid_x, max_y))
                    for r in next_rects:
                        y = r.center().y()
                        end = QPointF(r.left() - 5.0, y)
                        bus_path.moveTo(QPointF(gap_mid_x, y))
                        bus_path.lineTo(end)
                    self._stroke_arrow_path(painter, bus_path, arrow_col, glow_col)
                    for r in next_rects:
                        end = QPointF(r.left() - 5.0, r.center().y())
                        self._draw_arrowhead(painter, end, 1.0, 0.0, arrow_col)
            else:
                # 折行时不画跨画布斜向虚线，改为下一行首卡左侧的短导入箭头，保持网格清爽
                dst = next_rects[0]
                end = QPointF(dst.left() - 5.0, dst.center().y())
                start = QPointF(max(4.0, end.x() - 16.0), end.y())
                if end.x() - start.x() >= 6.0:
                    path = QPainterPath(start)
                    path.lineTo(end)
                    self._stroke_arrow_path(painter, path, arrow_col, glow_col, dashed=True)
                    self._draw_arrowhead(painter, end, 1.0, 0.0, arrow_col, size=6.5)

    def _stroke_arrow_path(self, painter, path, arrow_col, glow_col, dashed=False):
        painter.setBrush(Qt.NoBrush)
        glow_pen = QPen(glow_col, 4.5)
        glow_pen.setCapStyle(Qt.RoundCap)
        glow_pen.setJoinStyle(Qt.RoundJoin)
        painter.setPen(glow_pen)
        painter.drawPath(path)
        pen = QPen(arrow_col, 1.8)
        pen.setCapStyle(Qt.RoundCap)
        pen.setJoinStyle(Qt.RoundJoin)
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

