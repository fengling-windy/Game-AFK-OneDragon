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
    Signal,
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
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QTabBar,
    QTabWidget,
    QWidget,
)

from gui import themes
from gui.spring import compute_tab_slots, pick_tab_drop_index, spring_step

_LOG = logging.getLogger("afk.gui")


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
        self.updateGeometry()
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
        full_w = self.fontMetrics().horizontalAdvance(self._full_text) + 6 if self._full_text else self._min_width
        w = max(self._min_width, full_w)
        if self._max_hint_width > 0:
            w = min(w, self._max_hint_width)
        return QSize(w, hint.height())



from gui.components.flow import FlowHost, FlowLayout, ParallelLinks  # noqa: F401
from gui.style.qss import (  # noqa: F401
    APP_QSS,
    APP_QSS_TEMPLATE,
    ASSET_DIR,
    UI_SCALE_MAX,
    UI_SCALE_MIN,
    _BUTTON_VARIANTS,
    accent_color,
    apply_palette,
    apply_theme,
    build_qss,
    button_spec,
    current_theme,
    current_ui_scale,
    links_color,
    normalize_ui_scale,
    scale_qss_metrics,
    scaled_px,
)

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
                    except RuntimeError as exc:
                        _LOG.debug("combo popup pre-show opacity skipped: %s", exc)
            elif etype == QEvent.Show:
                self._animate_open(obj)
            elif etype == QEvent.Hide:
                self._stop_popup_anim(obj, restore_opacity=False)
                try:
                    obj.setWindowOpacity(0.0)
                except RuntimeError as exc:
                    _LOG.debug("combo popup hide opacity skipped: %s", exc)
        return False

    def _stop_popup_anim(self, popup, restore_opacity=True):
        prev = getattr(popup, "_afk_pop_anim", None)
        if prev is not None:
            popup._afk_pop_anim = None
            try:
                prev.stop()
                prev.deleteLater()
            except RuntimeError as exc:
                _LOG.debug("combo popup prev anim stop skipped: %s", exc)
        if restore_opacity:
            try:
                popup.setWindowOpacity(1.0)
            except RuntimeError as exc:
                _LOG.debug("combo popup restore opacity skipped: %s", exc)

    def _animate_open(self, popup):
        if getattr(popup, "_afk_pop_anim", None) is not None:
            return
        final_rect = QRect(popup.geometry())
        if final_rect.width() <= 0 or final_rect.height() <= 0:
            try:
                popup.setWindowOpacity(1.0)
            except RuntimeError as exc:
                _LOG.debug("combo popup empty rect opacity skipped: %s", exc)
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
            except RuntimeError as exc:
                _LOG.debug("combo popup finish opacity skipped: %s", exc)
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


class KeyboardFocusTracker(QObject):
    """区分键盘 Tab 聚焦与鼠标点击：仅在键盘聚焦时点亮 kbFocus 属性，避免鼠标点完残留蓝框。"""

    def eventFilter(self, obj, ev):
        etype = ev.type()
        if etype in (QEvent.FocusIn, QEvent.FocusOut):
            from PySide6.QtWidgets import QCheckBox, QComboBox

            if isinstance(obj, (QPushButton, QCheckBox, QComboBox)):
                want = (
                    etype == QEvent.FocusIn
                    and ev.reason() in (Qt.TabFocusReason, Qt.BacktabFocusReason)
                )
                if bool(obj.property("kbFocus")) != want:
                    obj.setProperty("kbFocus", want)
                    style = obj.style()
                    if style is not None:
                        style.unpolish(obj)
                        style.polish(obj)
        return False


def install_keyboard_focus_tracker(app):
    """幂等地给 QApplication 安装纯键盘焦点环追踪器。"""
    if app is None:
        return None
    existing = getattr(app, "_afk_kb_focus_tracker", None)
    if existing is None:
        existing = KeyboardFocusTracker(app)
        app._afk_kb_focus_tracker = existing
        app.installEventFilter(existing)
    return existing


def fade_in_widget(widget, duration=210, delay=0):
    """淡入一个控件；动画结束后移除效果，避免常驻开销。"""
    prev = getattr(widget, "_afk_fade_anim", None)
    if prev is not None:
        try:
            prev.stop()
            prev.deleteLater()
        except RuntimeError as exc:
            _LOG.debug("fade_in_widget prev stop skipped: %s", exc)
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
            widget.update()
        anim.stop()
        anim.deleteLater()

    anim.finished.connect(_cleanup)
    if delay > 0:
        from PySide6.QtCore import QTimer

        def _start_if_current():
            if getattr(widget, "_afk_fade_anim", None) is anim:
                anim.start()

        QTimer.singleShot(delay, anim, _start_if_current)
    else:
        anim.start()
    return anim


def fade_in_window(window, duration=260):
    """窗口整体淡入（MD3 Emphasized Decelerate）。"""
    prev = getattr(window, "_afk_window_fade_anim", None)
    if prev is not None:
        try:
            prev.stop()
            prev.deleteLater()
        except RuntimeError as exc:
            logging.getLogger("afk.gui").debug("fade_in_window prev stop skipped: %s", exc)
        window._afk_window_fade_anim = None

    anim = QPropertyAnimation(window, b"windowOpacity", window)
    anim.setDuration(duration)
    anim.setStartValue(0.0)
    anim.setEndValue(1.0)
    anim.setEasingCurve(md3_emphasized_decelerate())
    window._afk_window_fade_anim = anim

    def _clear_ref():
        if getattr(window, "_afk_window_fade_anim", None) is anim:
            window._afk_window_fade_anim = None

    anim.finished.connect(_clear_ref)
    window.setWindowOpacity(0.0)
    anim.start(QPropertyAnimation.DeleteWhenStopped)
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
            token = themes.resolve(current_theme())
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
                    QColor(themes.resolve(current_theme())["window"]),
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

class AccentBar(QWidget):
    """自绘圆角色条（用于卡片顶条、舞台侧条、项目配置色条，替代运行时 setStyleSheet）。"""

    def __init__(self, color=None, radius=1.5, parent=None):
        super().__init__(parent)
        self._color = QColor(str(color)) if color and color != "transparent" else None
        self._radius = float(radius)

    def set_color(self, color):
        target = QColor(str(color)) if color and color != "transparent" else None
        if target != self._color:
            self._color = target
            self.update()

    def paintEvent(self, ev):
        if self._color is None or not self._color.isValid():
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        painter.setBrush(self._color)
        r = min(self._radius, self.width() / 2.0, self.height() / 2.0)
        painter.drawRoundedRect(QRectF(self.rect()), r, r)


def set_label_color(label, color=None):
    """通过 QPalette 设置/复位 QLabel 前景色，避免运行时拼接 setStyleSheet。"""
    marker = color or ""
    if getattr(label, "_afk_palette_color", None) == marker:
        return
    label._afk_palette_color = marker
    if marker:
        pal = label.palette()
        pal.setColor(QPalette.WindowText, QColor(str(marker)))
        label.setPalette(pal)
    else:
        label.setPalette(QPalette())


class StatusDot(QWidget):
    """运行中/卡死时呼吸脉冲的状态点。"""

    TICK_MS = 33

    def __init__(self, color=None, pulse=False, period=1.6, parent=None):
        super().__init__(parent)
        sz = scaled_px(16, minimum=12)
        self.setFixedSize(sz, sz)
        # 默认色按当前主题的「等待」取。写死 #7d879c（深色主题的 pending）在
        # 浅色卡片上对比度只有 3.61，淡到看不清；调用方通常都会显式传色，
        # 这层兜底不该把深色值带进浅色主题。
        self._color = QColor(str(color or themes.status_color(current_theme(), "pending")))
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
    """背景/边框/文字颜色平滑过渡的状态胶囊或无边框圆点状态标签。"""

    def text(self):
        return self._text

    def __init__(self, text="", color=None, parent=None, badge_style="pill"):
        super().__init__(parent)
        self._text = str(text)
        self._badge_style = badge_style
        # 同 StatusDot：默认「等待」色跟当前主题走，别把深色主题的值带进浅色。
        color = color or themes.status_color(current_theme(), "pending")
        self._cur = QColor(str(color))
        self._target = QColor(str(color))
        self.refresh_scale()
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(260)
        self._anim.setEasingCurve(md3_emphasized_decelerate())
        self._anim.valueChanged.connect(self._on_value)

    def refresh_scale(self):
        font = QFont("Microsoft YaHei UI")
        px = 12 if self._badge_style == "dot" else 13
        font.setPixelSize(max(10, int(round(px * current_ui_scale()))))
        font.setWeight(QFont.DemiBold if self._badge_style == "dot" else QFont.Bold)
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
            self.updateGeometry()
        if target == self._target:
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
        if self._badge_style == "dot":
            return QSize(fm.horizontalAdvance(self._text) + 18, fm.height() + 6)
        return QSize(fm.horizontalAdvance(self._text) + 28, fm.height() + 10)

    def paintEvent(self, ev):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        if self._badge_style == "dot":
            h = float(self.height())
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(self._cur))
            painter.drawEllipse(QPointF(5.5, h * 0.5), 3.6, 3.6)
            painter.setPen(QColor(self._cur))
            painter.setFont(self.font())
            painter.drawText(
                QRectF(14.0, 0.0, max(0.0, float(self.width()) - 14.0), h),
                int(Qt.AlignLeft | Qt.AlignVCenter),
                self._text,
            )
            return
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
    tab_renamed = _Signal(str, str)

    DRAG_THRESHOLD = 6

    def __init__(self, draggable=True, editable=False, parent=None):
        super().__init__(parent)
        from PySide6.QtWidgets import QButtonGroup, QHBoxLayout, QScrollArea

        self.setObjectName("subNavBar")
        self._draggable = bool(draggable)
        self._editable = bool(editable)
        self._inline_edit = None
        self._inline_key = None
        self._inline_btn = None
        self._scroll_guard = False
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
        self._scroll.setObjectName("subNavScroll")
        self._scroll.setFrameShape(QFrame.NoFrame)
        self._scroll.setWidgetResizable(True)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._scroll.setFixedHeight(scaled_px(40, minimum=34))
        holder = QWidget()
        holder.setObjectName("subNavHolder")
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
        self._scroll.horizontalScrollBar().valueChanged.connect(self._on_scroll_value_changed)

    def _on_scroll_value_changed(self, _value):
        if self._scroll_guard:
            return
        if self._inline_edit is not None:
            self._finish_inline_rename(commit=True)

    def resizeEvent(self, ev):
        if self._inline_edit is not None:
            self._finish_inline_rename(commit=True)
        super().resizeEvent(ev)

    def refresh_scale(self):
        self._scroll.setFixedHeight(max(34, int(round(40 * current_ui_scale()))))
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

        if isinstance(obj, QPushButton) and obj.property("tabKey") in self._tabs:
            etype = ev.type()
            if self._editable and etype == QEvent.MouseButtonDblClick and ev.button() == Qt.LeftButton:
                self._drag_btn = None
                self._drag_press_global = None
                self._dragging = False
                self._begin_inline_rename(obj)
                return True
            if self._draggable:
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
                        order_snapshot = self.tab_keys()
                        QTimer.singleShot(0, self, lambda s=order_snapshot: self.order_changed.emit(s))
                        return True
        if self._inline_edit is not None and obj is self._inline_edit:
            if ev.type() == QEvent.KeyPress and ev.key() == Qt.Key_Escape:
                self._finish_inline_rename(commit=False)
                return True
            if ev.type() == QEvent.FocusOut:
                self._finish_inline_rename(commit=True)
                return False
        return super().eventFilter(obj, ev)

    def _begin_inline_rename(self, btn):
        """在被双击的标签槽位内原地替换为输入框编辑名称，自动推移相邻标签避免遮挡。"""
        from PySide6.QtGui import QFontMetrics
        from PySide6.QtWidgets import QLineEdit, QSizePolicy

        self._finish_inline_rename(commit=False)
        self._stop_tab_springs()
        key = btn.property("tabKey")
        if key not in self._tabs:
            return
        idx = self._tabs_layout.indexOf(btn)
        if idx < 0:
            return

        edit = QLineEdit(btn.text(), self._holder)
        edit.setObjectName("subNavInlineEdit")
        edit.setFont(btn.font())
        edit.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)

        btn_h = max(btn.height(), btn.sizeHint().height(), scaled_px(30, minimum=26))
        min_w = max(btn.width(), btn.sizeHint().width(), scaled_px(76, minimum=64))
        max_w = max(min_w, scaled_px(260, minimum=200))

        def _fit_width(text):
            if self._inline_edit is not edit:
                return
            fm = QFontMetrics(edit.font())
            text_w = fm.horizontalAdvance(text or " ") + scaled_px(28, minimum=22)
            target_w = max(min_w, min(text_w, max_w))
            edit.setFixedSize(target_w, btn_h)
            self._tabs_layout.invalidate()
            self._tabs_layout.activate()
            self._scroll_guard = True
            try:
                self._scroll.ensureWidgetVisible(edit, 16, 0)
            finally:
                self._scroll_guard = False

        self._inline_edit = edit
        self._inline_key = key
        self._inline_btn = btn

        btn.hide()
        self._tabs_layout.insertWidget(idx, edit)
        edit.textChanged.connect(_fit_width)
        edit.selectAll()
        edit.installEventFilter(self)
        edit.returnPressed.connect(lambda: self._finish_inline_rename(commit=True))
        _fit_width(btn.text())
        edit.show()
        edit.setFocus()

    def _finish_inline_rename(self, commit=False):
        edit = self._inline_edit
        key = self._inline_key
        btn = self._inline_btn
        if edit is None:
            return
        self._inline_edit = None
        self._inline_key = None
        self._inline_btn = None
        new_text = edit.text().strip()
        edit.removeEventFilter(self)
        self._tabs_layout.removeWidget(edit)
        edit.hide()
        edit.deleteLater()
        if btn is not None:
            try:
                btn.show()
            except RuntimeError:
                pass
        self._tabs_layout.invalidate()
        self._tabs_layout.activate()
        if commit and key is not None:
            self.tab_renamed.emit(key, new_text)

    def add_trailing(self, widget):
        self._trail.addWidget(widget)

    def clear_tabs(self):
        self._finish_inline_rename(commit=False)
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

        token = themes.resolve(current_theme())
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
        """设置背景图路径；空/UNC/不存在/解码失败都按「没有背景图」处理。"""
        self._pixmap = None
        self._scaled_pixmap = None
        self._scaled_key = None
        text = str(path or "").strip()
        if text and not text.startswith("\\\\") and not text.startswith("//"):
            candidate = Path(text)
            if not candidate.is_absolute():
                from afk_core import config as _cfg

                candidate = _cfg.ROOT / text
            try:
                resolved = candidate.resolve(strict=False)
                resolved_str = str(resolved)
                if resolved_str.startswith("\\\\") or resolved_str.startswith("//"):
                    resolved = None
            except OSError:
                resolved = None
            if resolved is not None and resolved.is_file():
                pix = QPixmap(str(resolved))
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


class ToggleSwitch(QWidget):
    """现代胶囊拨动开关（兼容 QCheckBox 的 isChecked/setChecked/toggled 接口）。"""

    toggled = Signal(bool)

    def __init__(self, checked=False, parent=None):
        super().__init__(parent)
        self._checked = bool(checked)
        self._pos = 1.0 if self._checked else 0.0
        self._hover = False
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.TabFocus)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(160)
        self._anim.setEasingCurve(md3_emphasized_decelerate())
        self._anim.valueChanged.connect(self._on_pos)
        self._update_fixed_size()

    def _update_fixed_size(self):
        w = max(36, scaled_px(40))
        h = max(20, scaled_px(22))
        self.setFixedSize(w, h)

    def _on_pos(self, val):
        self._pos = float(val)
        self.update()

    def isChecked(self):
        return self._checked

    def setChecked(self, state):
        state = bool(state)
        if state == self._checked:
            return
        self._checked = state
        self._anim.stop()
        if not self.isVisible():
            self._pos = 1.0 if state else 0.0
        else:
            self._anim.setStartValue(self._pos)
            self._anim.setEndValue(1.0 if state else 0.0)
            self._anim.start()
        self.toggled.emit(state)
        self.update()

    def enterEvent(self, ev):
        self._hover = True
        self.update()
        super().enterEvent(ev)

    def leaveEvent(self, ev):
        self._hover = False
        self.update()
        super().leaveEvent(ev)

    def mouseReleaseEvent(self, ev):
        if ev.button() == Qt.LeftButton and self.isEnabled() and self.rect().contains(ev.position().toPoint()):
            self.setChecked(not self._checked)
            ev.accept()
            return
        super().mouseReleaseEvent(ev)

    def keyPressEvent(self, ev):
        if ev.key() in (Qt.Key_Space, Qt.Key_Return, Qt.Key_Enter) and self.isEnabled():
            self.setChecked(not self._checked)
            ev.accept()
            return
        super().keyPressEvent(ev)

    def paintEvent(self, ev):
        tok = themes.resolve(current_theme())
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        w = float(self.width())
        h = float(self.height())
        r = h * 0.5
        rect = QRectF(0.75, 0.75, w - 1.5, h - 1.5)

        is_dark = current_theme() == "dark"
        off_bg = QColor(tok["control_bg"] if is_dark else tok["window"])
        on_bg = QColor(tok["accent_hover"] if self._hover else tok["accent"])
        track_col = _mix(off_bg, on_bg, self._pos)
        border_off = QColor(tok["text_muted"] if self._hover else tok["control_border_hover"])
        border_col = _mix(border_off, on_bg, self._pos)

        if not self.isEnabled():
            track_col.setAlpha(120)
            border_col.setAlpha(120)

        painter.setPen(QPen(border_col, 1.4))
        painter.setBrush(track_col)
        painter.drawRoundedRect(rect, r - 0.75, r - 0.75)

        margin = 3.0
        knob_d = h - margin * 2.0
        knob_x = margin + (w - margin * 2.0 - knob_d) * self._pos
        knob_off = QColor(tok["text_control"] if is_dark else tok["text_muted"])
        knob_col = _mix(knob_off, QColor(tok["on_accent"]), self._pos)
        if not self.isEnabled():
            knob_col.setAlpha(140)
        painter.setPen(Qt.NoPen)
        painter.setBrush(knob_col)
        painter.drawEllipse(QRectF(knob_x, margin, knob_d, knob_d))


class SegmentedControl(QFrame):
    """横向分段选择器（用于 UI 缩放等有限枚举选项）。"""

    valueChanged = Signal(object)

    def __init__(self, options, current=None, parent=None):
        super().__init__(parent)
        self.setObjectName("segmentedWrap")
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(2, 2, 2, 2)
        lay.setSpacing(2)
        self._buttons = []
        self._value = current
        for val, label in options:
            btn = QPushButton(str(label))
            btn.setObjectName("segmentedBtn")
            btn.setCheckable(True)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setFocusPolicy(Qt.NoFocus)
            btn.clicked.connect(lambda _checked=False, v=val: self._select(v, emit=True))
            lay.addWidget(btn)
            self._buttons.append((val, btn))
        if current is not None:
            self.setValue(current)

    def value(self):
        return self._value

    def _select(self, val, emit=False):
        changed = val != self._value
        self._value = val
        for v, btn in self._buttons:
            btn.blockSignals(True)
            btn.setChecked(v == val)
            btn.blockSignals(False)
        if emit and changed:
            self.valueChanged.emit(val)

    def setValue(self, val):
        self._select(val, emit=False)


