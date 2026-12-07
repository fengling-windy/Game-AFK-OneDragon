"""左侧导航栏：Material Design 3（Gemini App 风格）左对齐变形胶囊与滑动指示条。"""

from PySide6.QtCore import QEasingCurve, QEvent, QPointF, QRectF, QSize, Qt, QTimer, QVariantAnimation, Signal
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from gui import icons, themes
from gui.modern import current_theme, current_ui_scale, md3_emphasized_decelerate, md3_standard, scaled_px


def _mix_color(a, b, t):
    t = max(0.0, min(1.0, float(t)))
    return QColor(
        int(a.red() + (b.red() - a.red()) * t),
        int(a.green() + (b.green() - a.green()) * t),
        int(a.blue() + (b.blue() - a.blue()) * t),
    )


class _FadingLabel(QLabel):
    """支持纯透明度的左侧品牌标题：收起动画时随进度丝滑淡出、不压扁换行。"""

    def __init__(self, text="", parent=None):
        super().__init__(text, parent)
        self._opacity = 1.0

    def set_opacity(self, alpha):
        val = max(0.0, min(1.0, float(alpha)))
        if abs(val - self._opacity) > 0.005:
            self._opacity = val
            self.update()

    def minimumSizeHint(self):
        hint = super().minimumSizeHint()
        return QSize(0, hint.height())

    def paintEvent(self, ev):
        if self._opacity <= 0.01:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.TextAntialiasing)
        painter.setOpacity(self._opacity)
        painter.setFont(self.font())
        painter.setPen(self.palette().color(self.foregroundRole()))
        text = self.fontMetrics().elidedText(self.text(), Qt.ElideRight, max(0, self.width() - 2))
        painter.drawText(self.rect(), int(Qt.AlignLeft | Qt.AlignVCenter), text)


def _nav_icon_box_size(scale=None):
    sc = float(scale if scale is not None else current_ui_scale())
    return max(30, int(round(34 * sc)))


def _paint_nav_icon_hover_box(painter, rect, level, pressed=False):
    """收起/展开导航栏按钮共用的圆角浅色透明悬浮框。"""
    if level <= 0.01:
        return
    is_dark = current_theme() == "dark"
    if is_dark:
        bg = QColor(255, 255, 255, int((46 if pressed else 28) * level))
        border = QColor(255, 255, 255, int((76 if pressed else 52) * level))
    else:
        bg = QColor(255, 255, 255, int((230 if pressed else 185) * level))
        border = QColor(15, 23, 42, int((56 if pressed else 38) * level))
    radius = float(scaled_px(6, minimum=5))
    painter.setPen(QPen(border, 1.0))
    painter.setBrush(bg)
    painter.drawRoundedRect(QRectF(rect).adjusted(0.5, 0.5, -0.5, -0.5), radius, radius)


class _CollapseButton(QPushButton):
    """右侧导航收起按钮：支持随抽屉宽度平滑淡入/淡出，避免动画途中跳闪。"""

    def __init__(self, parent=None):
        super().__init__("", parent)
        self.setObjectName("navCollapseBtn")
        self.setCursor(Qt.PointingHandCursor)
        self._opacity = 1.0
        self._hover = 0.0
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(150)
        self._anim.setEasingCurve(md3_standard())
        self._anim.valueChanged.connect(self._on_hover)

    def _on_hover(self, v):
        self._hover = float(v)
        self.update()

    def set_opacity(self, alpha):
        val = max(0.0, min(1.0, float(alpha)))
        if abs(val - self._opacity) > 0.005:
            self._opacity = val
            self.update()

    def enterEvent(self, ev):
        if self.isEnabled():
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

    def mousePressEvent(self, ev):
        super().mousePressEvent(ev)
        self.update()

    def mouseReleaseEvent(self, ev):
        super().mouseReleaseEvent(ev)
        self.update()

    def paintEvent(self, ev):
        if self._opacity <= 0.01:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setOpacity(self._opacity)
        pressed = self.isDown()
        level = 1.0 if pressed else self._hover
        _paint_nav_icon_hover_box(painter, self.rect(), level, pressed=pressed)
        icon = self.icon()
        if not icon.isNull():
            sz = self.iconSize()
            pix = icon.pixmap(sz)
            pw = pix.width() / max(1.0, pix.devicePixelRatio())
            ph = pix.height() / max(1.0, pix.devicePixelRatio())
            painter.drawPixmap(int(round((self.width() - pw) * 0.5)), int(round((self.height() - ph) * 0.5)), pix)


class NavItem(QPushButton):
    """Material Design 3 导航项：图标固定左对齐锚点 + 全圆角变形胶囊 + 涟漪 + 文字渐显。"""

    ICON_SIZE = 18
    BASE_PILL_W = 44
    BASE_PILL_H = 40
    HOVER_MS = 160
    RIPPLE_MS = 380

    def __init__(self, key, label, parent=None):
        super().__init__("", parent)
        self.key = key
        self.setObjectName("navItem")
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self._scale = current_ui_scale()
        self._pill_w = max(36, int(round(self.BASE_PILL_W * self._scale)))
        self._pill_h = max(34, int(round(self.BASE_PILL_H * self._scale)))
        self.setFixedHeight(self._pill_h)

        self._dot = None
        self._icon_name = ""
        self._compact = False
        self._expand_progress = 1.0
        self._hover = 0.0
        self._ripple = -1.0
        self._ripple_center = QPointF()
        self._icon_color = themes.icon_color(current_theme())
        self._full_label = str(label)
        self._text_drawn = str(label)
        self.setToolTip(self._full_label)

        self._anim_hover = QVariantAnimation(self)
        self._anim_hover.setDuration(self.HOVER_MS)
        self._anim_hover.setEasingCurve(md3_standard())
        self._anim_hover.valueChanged.connect(self._on_hover_value)

        self._anim_ripple = QVariantAnimation(self)
        self._anim_ripple.setDuration(self.RIPPLE_MS)
        self._anim_ripple.setEasingCurve(md3_emphasized_decelerate())
        self._anim_ripple.valueChanged.connect(self._on_ripple_value)

    def _on_hover_value(self, value):
        self._hover = float(value)
        self.update()

    def _on_ripple_value(self, value):
        self._ripple = float(value)
        if self._ripple >= 0.99:
            self._ripple = -1.0
        self.update()

    def apply_ui_scale(self, scale):
        self._scale = float(scale)
        self._pill_w = max(36, int(round(self.BASE_PILL_W * self._scale)))
        self._pill_h = max(34, int(round(self.BASE_PILL_H * self._scale)))
        self.setFixedHeight(self._pill_h)
        if self._icon_name:
            self.set_icon(self._icon_name, self._icon_color)
        self.update()

    def set_expand_progress(self, progress):
        """动画帧同步：0.0=纯图标紧凑态，1.0=完整展开态（图标锚点始终左对齐不动）。"""
        val = max(0.0, min(1.0, float(progress)))
        if abs(val - self._expand_progress) > 0.002:
            self._expand_progress = val
            self.update()

    def enterEvent(self, ev):
        if self.isEnabled():
            self._anim_hover.stop()
            self._anim_hover.setStartValue(self._hover)
            self._anim_hover.setEndValue(1.0)
            self._anim_hover.start()
        super().enterEvent(ev)

    def leaveEvent(self, ev):
        self._anim_hover.stop()
        self._anim_hover.setStartValue(self._hover)
        self._anim_hover.setEndValue(0.0)
        self._anim_hover.start()
        super().leaveEvent(ev)

    def mousePressEvent(self, ev):
        if ev.button() == Qt.LeftButton and self.isEnabled():
            self._ripple_center = QPointF(ev.position())
            self._anim_ripple.stop()
            self._anim_ripple.setStartValue(0.0)
            self._anim_ripple.setEndValue(1.0)
            self._anim_ripple.start()
        super().mousePressEvent(ev)

    def set_compact(self, compact):
        compact = bool(compact)
        self._compact = compact
        self.set_expand_progress(0.0 if compact else 1.0)

    def setText(self, text):
        self._full_label = str(text)
        self._text_drawn = self._full_label
        self.setToolTip(self._full_label)
        self.update()

    def text(self):
        return self._full_label

    def display_text(self):
        return self._text_drawn

    def set_icon(self, name, color=None):
        self._icon_name = str(name or "")
        self._icon_color = str(color or themes.icon_color(current_theme()))
        self.update()

    def set_icon_color(self, color):
        if not self._icon_name:
            return
        self.set_icon(self._icon_name, color)

    def icon_center_x(self):
        """图标中心 X 坐标：始终固定在左侧 _pill_w/2，收缩或展开永不偏移。"""
        return self._pill_w * 0.5

    def minimumSizeHint(self):
        return QSize(self._pill_w, self._pill_h)

    def set_dot(self, color):
        target = QColor(color) if color else None
        if target != self._dot:
            self._dot = target
            self.update()

    def paintEvent(self, ev):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setRenderHint(QPainter.TextAntialiasing)
        tok = themes.resolve(current_theme())
        checked = self.isChecked()
        progress = self._expand_progress

        w = float(self.width())
        h = float(self.height())
        pill_w = max(float(self._pill_w), min(w, self._pill_w + (w - self._pill_w) * progress))
        # 全圆角胶囊：与背后滑动指示胶囊保持完全一致的像素几何
        pill_rect = QRectF(0.5, 0.5, max(1.0, pill_w - 1.0), max(1.0, h - 1.0))
        radius = pill_rect.height() * 0.5
        pill_path = QPainterPath()
        pill_path.addRoundedRect(pill_rect, radius, radius)

        if not checked and self._hover > 0.01:
            hover_bg = QColor(tok["nav_checked_bg"])
            hover_bg.setAlpha(int(165 * self._hover))
            painter.setPen(Qt.NoPen)
            painter.setBrush(hover_bg)
            painter.drawPath(pill_path)

        # MD3 涟漪（裁剪在当前变形胶囊内）
        if 0.0 <= self._ripple < 1.0:
            r_col = QColor(tok["accent"])
            r_col.setAlpha(int(72 * (1.0 - self._ripple) ** 1.4))
            painter.save()
            painter.setClipPath(pill_path)
            painter.setPen(Qt.NoPen)
            painter.setBrush(r_col)
            max_r = max(pill_w, h) * 0.95
            painter.drawEllipse(self._ripple_center, 4.0 + self._ripple * max_r, 4.0 + self._ripple * max_r)
            painter.restore()

        # 0) 选中态左侧 3px 强调色竖条（与项目配置页标题竖条统一视觉语言）
        if checked:
            bar_h = max(14.0, h * 0.46)
            bar_y = (h - bar_h) * 0.5
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(tok["accent"]))
            painter.drawRoundedRect(QRectF(1.0, bar_y, 3.0, bar_h), 1.5, 1.5)

        # 1) 图标：严格锚定左侧 icon_center_x = _pill_w * 0.5（彻底消除缩放右偏/晃动）
        icon_px = max(15, int(round(self.ICON_SIZE * self._scale)))
        if self._icon_name:
            ic_color = tok["accent_hover"] if checked else self._icon_color
            pix = icons.make(self._icon_name, ic_color, icon_px).pixmap(icon_px, icon_px)
            pw = pix.width() / max(1.0, pix.devicePixelRatio())
            ph = pix.height() / max(1.0, pix.devicePixelRatio())
            ix = self.icon_center_x() - pw * 0.5
            iy = (h - ph) * 0.5
            painter.drawPixmap(int(round(ix)), int(round(iy)), pix)

        # 2) 文字：从固定左起偏移向右平滑渐显，绝不挤占图标锚点
        label_alpha = max(0.0, min(1.0, (progress - 0.14) / 0.62))
        text_x = float(self._pill_w) + 6.0
        right_pad = 22.0 if (self._dot is not None and self._dot.alpha()) else 10.0
        avail_w = int(pill_w - text_x - right_pad)
        if label_alpha > 0.01 and avail_w > 8 and self._full_label:
            font = QFont(self.font())
            font.setPixelSize(max(11, int(round(14 * self._scale))))
            font.setWeight(QFont.Bold if checked else QFont.DemiBold)
            painter.setFont(font)
            fm = painter.fontMetrics()
            shown = fm.elidedText(self._full_label, Qt.ElideRight, avail_w)
            self._text_drawn = shown
            if checked:
                t_col = QColor(tok["nav_text_checked"])
            else:
                t_col = _mix_color(QColor(tok["nav_text"]), QColor(tok["nav_text_hover"]), self._hover)
            t_col.setAlphaF(label_alpha)
            painter.setPen(t_col)
            painter.drawText(QRectF(text_x, 0.0, float(avail_w), h), int(Qt.AlignLeft | Qt.AlignVCenter), shown)
        elif label_alpha <= 0.01:
            self._text_drawn = ""

        # 3) 状态点：位置随 expand_progress 在紧凑角标与展开右端间平滑插值
        if self._dot is not None and self._dot.alpha():
            painter.setPen(Qt.NoPen)
            painter.setBrush(self._dot)
            compact_dx = float(self._pill_w) - 9.0
            compact_dy = 10.0
            full_dx = pill_w - 14.0
            full_dy = h * 0.5
            dot_x = compact_dx + (full_dx - compact_dx) * progress
            dot_y = compact_dy + (full_dy - compact_dy) * progress
            painter.drawEllipse(QPointF(dot_x, dot_y), 3.6, 3.6)


class _NavIndicator(QWidget):
    """当前选中项背后滑动的 MD3 Tonal 激活胶囊（无外露竖条杂边）。"""

    def __init__(self, parent):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self._color = QColor(themes.resolve(themes.DEFAULT_THEME)["accent"])
        self._expand_progress = 1.0
        self.hide()

    def set_color(self, color):
        self._color = QColor(str(color or themes.resolve(themes.DEFAULT_THEME)["accent"]))
        self.update()

    def set_expand_progress(self, progress):
        val = max(0.0, min(1.0, float(progress)))
        if abs(val - self._expand_progress) > 0.002:
            self._expand_progress = val
            self.update()

    def paintEvent(self, ev):
        if self.width() <= 2 or self.height() <= 2:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        tok = themes.resolve(current_theme())
        rect = QRectF(0.5, 0.5, max(1.0, float(self.width()) - 1.0), max(1.0, float(self.height()) - 1.0))
        radius = rect.height() * 0.5
        path = QPainterPath()
        path.addRoundedRect(rect, radius, radius)

        accent = QColor(self._color)
        base_bg = QColor(tok["nav_checked_bg"])
        is_dark = current_theme() == "dark"
        mix_ratio = (0.14 if self._expand_progress > 0.5 else 0.20) if is_dark else 0.04
        fill = _mix_color(base_bg, accent, mix_ratio)
        painter.setPen(Qt.NoPen)
        painter.setBrush(fill)
        painter.drawPath(path)

        if is_dark:
            border = QColor(accent)
            border.setAlpha(46)
            painter.setPen(QPen(border, 1.0))
            painter.setBrush(Qt.NoBrush)
            painter.drawPath(path)


class _BrandLogoButton(QPushButton):
    """左侧固定的品牌图标按钮：任何宽度下都保持与下方 NavItem 图标同轴左对齐；收缩后悬停渐显展开图标。"""

    def __init__(self, parent=None):
        super().__init__("", parent)
        self.setObjectName("navLogoBtn")
        self._compact = False
        self._hover = 0.0
        self._icon_px = 32
        self._pixmap = None
        self._expand_icon = QIcon()
        self.setFixedSize(scaled_px(44, minimum=36), scaled_px(40, minimum=32))
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(170)
        self._anim.setEasingCurve(md3_standard())
        self._anim.valueChanged.connect(self._on_hover_step)
        self.refresh_assets()

    def _on_hover_step(self, value):
        self._hover = float(value)
        self.update()

    def refresh_assets(self, scale=None):
        scale = float(scale if scale is not None else current_ui_scale())
        self._scale = scale
        btn_w = max(36, int(round(NavItem.BASE_PILL_W * scale)))
        btn_h = max(34, int(round(NavItem.BASE_PILL_H * scale)))
        self._icon_px = max(26, int(round(32 * scale)))
        self._expand_icon_px = max(16, int(round(20 * scale)))
        self.setFixedSize(btn_w, btn_h)
        from gui.main import make_icon

        self._pixmap = make_icon().pixmap(self._icon_px, self._icon_px)
        col = themes.icon_color(current_theme(), subtle=False)
        self._expand_icon = icons.make("sidebar_expand", col, self._expand_icon_px)
        self.update()

    def set_compact(self, compact):
        compact = bool(compact)
        self._compact = compact
        if compact:
            self.setCursor(Qt.PointingHandCursor)
            self.setToolTip("点击展开导航栏")
        else:
            self._anim.stop()
            self._hover = 0.0
            self.setCursor(Qt.ArrowCursor)
            self.setToolTip("")
        self.update()

    def enterEvent(self, ev):
        if self._compact:
            self._anim.stop()
            self._anim.setStartValue(self._hover)
            self._anim.setEndValue(1.0)
            self._anim.start()
        super().enterEvent(ev)

    def leaveEvent(self, ev):
        if self._compact or self._hover > 0.0:
            self._anim.stop()
            self._anim.setStartValue(self._hover)
            self._anim.setEndValue(0.0)
            self._anim.start()
        super().leaveEvent(ev)

    def mousePressEvent(self, ev):
        super().mousePressEvent(ev)
        self.update()

    def mouseReleaseEvent(self, ev):
        super().mouseReleaseEvent(ev)
        self.update()

    def paintEvent(self, ev):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        pressed = self._compact and self.isDown()
        level = (1.0 if pressed else self._hover) if self._compact else 0.0
        if self._pixmap is not None and not self._pixmap.isNull():
            logo_alpha = max(0.0, 1.0 - level)
            if logo_alpha > 0.01:
                painter.save()
                painter.setOpacity(logo_alpha)
                pw = self._pixmap.width() / max(1.0, self._pixmap.devicePixelRatio())
                ph = self._pixmap.height() / max(1.0, self._pixmap.devicePixelRatio())
                x = (self.width() - pw) * 0.5
                y = (self.height() - ph) * 0.5
                painter.drawPixmap(int(round(x)), int(round(y)), self._pixmap)
                painter.restore()

        if level > 0.01:
            box_sz = float(_nav_icon_box_size(getattr(self, "_scale", None)))
            box_rect = QRectF(
                (self.width() - box_sz) * 0.5,
                (self.height() - box_sz) * 0.5,
                box_sz,
                box_sz,
            )
            _paint_nav_icon_hover_box(painter, box_rect, level, pressed=pressed)

            exp_sz = int(getattr(self, "_expand_icon_px", max(16, int(round(20 * current_ui_scale())))))
            pix = self._expand_icon.pixmap(exp_sz, exp_sz)
            painter.setOpacity(min(1.0, level))
            pw = pix.width() / max(1.0, pix.devicePixelRatio())
            ph = pix.height() / max(1.0, pix.devicePixelRatio())
            painter.drawPixmap(int(round((self.width() - pw) * 0.5)), int(round((self.height() - ph) * 0.5)), pix)


class NavRail(QWidget):
    """Material Design 3 左侧导航抽屉：图标恒定左对齐 + 平滑变形胶囊 + 底部设置。"""

    EXPANDED_WIDTH = 216
    COMPACT_WIDTH = 64
    BASE_H_MARGIN = 10
    EXPAND_ANIM_MS = 280
    COLLAPSE_ANIM_MS = 230

    navigate = Signal(str)
    collapsed_changed = Signal(bool)

    def __init__(self, title="OneDragon", parent=None):
        super().__init__(parent)
        self.setObjectName("sidebar")
        self._ui_scale = current_ui_scale()
        self.setFixedWidth(self._expanded_width())
        self._items = {}
        self._bottom_items = []
        self._bottom_divider = None
        self._sections = []
        self._compact = False
        self._user_collapsed = False
        self._auto_compact = False
        self._indicator_y = 0.0
        self._finished = False
        self._icon_color = themes.icon_color(current_theme())
        self._stretch_index = 0

        self._width_anim = QVariantAnimation(self)
        self._width_anim.setDuration(self.EXPAND_ANIM_MS)
        self._width_anim.setEasingCurve(md3_emphasized_decelerate())
        self._width_anim.valueChanged.connect(self._on_width_step)
        self._width_anim.finished.connect(self._on_width_finished)

        h_margin = self._h_margin()
        root = QVBoxLayout(self)
        root.setContentsMargins(h_margin, 14, h_margin, 14)
        root.setSpacing(6)
        self._root_layout = root

        # 品牌行：Logo 永远紧贴左缘，与下面所有 NavItem 图标同轴（x = h_margin + pill_w/2）
        brand = QHBoxLayout()
        brand.setContentsMargins(0, 0, 0, 0)
        brand.setSpacing(6)
        self._brand_layout = brand

        logo_btn = _BrandLogoButton(self)
        logo_btn.clicked.connect(self._on_logo_clicked)
        self._logo_btn = logo_btn

        brand_label = _FadingLabel(title, self)
        brand_label.setObjectName("navBrand")
        brand_label.setToolTip("Game-AFK-OneDragon")
        brand_label.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self._brand_label = brand_label

        collapse_btn = _CollapseButton(self)
        collapse_btn.setFixedSize(
            max(30, int(round(34 * self._ui_scale))),
            max(30, int(round(34 * self._ui_scale))),
        )
        collapse_btn.setToolTip("收起导航栏")
        collapse_btn.clicked.connect(self.toggle_collapsed)
        self._collapse_btn = collapse_btn

        brand.addWidget(logo_btn, 0, Qt.AlignLeft | Qt.AlignVCenter)
        brand.addWidget(brand_label, 1, Qt.AlignVCenter)
        brand.addWidget(collapse_btn, 0, Qt.AlignVCenter)
        root.addLayout(brand)
        root.addSpacing(8)

        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._group.buttonClicked.connect(lambda btn: self.navigate.emit(btn.key))
        self._anim = None

        self._scroll = QScrollArea()
        self._scroll.setObjectName("navScroll")
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self._list = QWidget()
        self._list.setObjectName("navList")
        self._list_layout = QVBoxLayout(self._list)
        self._list_layout.setContentsMargins(0, 0, 0, 0)
        self._list_layout.setSpacing(5)
        self._scroll.setWidget(self._list)
        self._scroll.viewport().installEventFilter(self)
        root.addWidget(self._scroll, 1)
        self._indicator = _NavIndicator(self._list)
        self._refresh_collapse_button()

    def _h_margin(self):
        return max(8, int(round(self.BASE_H_MARGIN * self._ui_scale)))

    def _compact_width(self):
        pill_w = max(36, int(round(NavItem.BASE_PILL_W * self._ui_scale)))
        return self._h_margin() * 2 + pill_w

    def _expanded_width(self):
        return max(self._compact_width() + 110, int(round(self.EXPANDED_WIDTH * self._ui_scale)))

    def _on_logo_clicked(self):
        if self._compact:
            self.toggle_collapsed()

    def _layout(self):
        return self._list_layout

    def add_item(self, key, label, section=False, icon="", bottom=False):
        layout = self._layout()
        if section:
            cap = QLabel(label)
            cap.setObjectName("navSection")
            self._sections.append(cap)
            layout.addSpacing(8)
            layout.addWidget(cap)
            cap.setVisible(not self._compact)
            return
        item = NavItem(key, label)
        item.apply_ui_scale(self._ui_scale)
        if icon:
            item.set_icon(icon, self._icon_color)
        if self._compact:
            item.set_compact(True)
        self._items[key] = item
        self._group.addButton(item)
        if self._finished:
            anchor = self._bottom_divider or self._items.get("settings") if key.startswith("page:") else None
            index = self._index_of(anchor) if anchor is not None else -1
            if index < 0:
                index = self._stretch_index
            layout.insertWidget(index, item)
            self._stretch_index = self._find_stretch_index()
            if getattr(self, "_indicator", None) is not None:
                self._indicator.lower()
            if self._group.checkedButton() is item:
                self._move_indicator(float(item.y()))
        elif bottom:
            self._bottom_items.append(item)
        else:
            layout.addWidget(item)
            if getattr(self, "_indicator", None) is not None:
                self._indicator.lower()

    def _find_stretch_index(self):
        layout = self._layout()
        for idx in range(layout.count()):
            entry = layout.itemAt(idx)
            if entry is not None and entry.spacerItem() is not None:
                return idx
        return max(0, layout.count() - 1)

    def finish(self):
        layout = self._layout()
        layout.addStretch(1)
        self._stretch_index = layout.count() - 1
        if self._bottom_items:
            divider = QFrame()
            divider.setObjectName("navDivider")
            divider.setFixedHeight(scaled_px(1, minimum=1))
            self._bottom_divider = divider
            layout.addWidget(divider)
            for item in self._bottom_items:
                layout.addWidget(item)
        self._finished = True
        active = self._group.checkedButton()
        if active is not None:
            self._indicator_y = float(active.y())
            self._move_indicator(self._indicator_y)
        QTimer.singleShot(0, self._snap_indicator_to_active)

    def _index_of(self, item):
        if item is None:
            return -1
        layout = self._layout()
        for index in range(layout.count()):
            entry = layout.itemAt(index)
            if entry is not None and entry.widget() is item:
                return index
        return -1

    def remove_item(self, key):
        item = self._items.pop(key, None)
        if item is None:
            return
        was_checked = self._group.checkedButton() is item
        self._group.removeButton(item)
        self._layout().removeWidget(item)
        item.setParent(None)
        item.deleteLater()
        if self._finished:
            self._stretch_index = self._find_stretch_index()
        if was_checked:
            self._indicator.hide()
            self._stop_indicator_anim()

    def item_keys(self):
        return list(self._items.keys())

    def set_icon_color(self, color, accent=None):
        self._icon_color = str(color or themes.icon_color(current_theme()))
        for item in self._items.values():
            item.set_icon_color(self._icon_color)
        indicator = getattr(self, "_indicator", None)
        if indicator is not None and accent:
            indicator.set_color(accent)
        logo_btn = getattr(self, "_logo_btn", None)
        if logo_btn is not None:
            logo_btn.refresh_assets(self._ui_scale)
        self._refresh_collapse_button()

    def set_active(self, key, animate=True):
        item = self._items.get(key)
        if item is None:
            return
        item.setChecked(True)
        for it in self._items.values():
            it.update()
        y = float(item.y())
        if animate and self._finished:
            self._animate_indicator_to(y)
        else:
            self._move_indicator(y)
        self._ensure_item_visible(item)

    def _ensure_item_visible(self, item):
        if item is None:
            return
        try:
            self._scroll.ensureWidgetVisible(item, 0, 8)
        except RuntimeError:
            return

    def active_key(self):
        checked = self._group.checkedButton()
        for key, item in self._items.items():
            if item is checked:
                return key
        return None

    def item_for_key(self, key):
        return self._items.get(key)

    def _indicator_width(self, item):
        if item is None:
            return 0
        w = item.width()
        if w <= 0:
            return item._pill_w
        return max(
            item._pill_w,
            min(w, int(round(item._pill_w + (w - item._pill_w) * item._expand_progress))),
        )

    def _move_indicator(self, y):
        self._indicator_y = y
        item = self._group.checkedButton()
        if item is None:
            self._indicator.hide()
            return
        pill_h = item.height() if item.height() > 0 else item._pill_h
        pill_w = self._indicator_width(item)
        self._indicator.setGeometry(item.x(), int(round(y)), pill_w, pill_h)
        self._indicator.set_expand_progress(item._expand_progress)
        self._indicator.lower()
        if not self._indicator.isVisible():
            self._indicator.show()

    def _animate_indicator_to(self, y):
        if abs(y - self._indicator_y) < 0.5:
            self._move_indicator(y)
            return
        self._stop_indicator_anim()
        anim = QVariantAnimation(self)
        anim.setDuration(260)
        anim.setEasingCurve(md3_emphasized_decelerate())
        anim.setStartValue(self._indicator_y)
        anim.setEndValue(y)
        anim.valueChanged.connect(lambda v: self._move_indicator(float(v)))
        anim.finished.connect(anim.deleteLater)
        anim.finished.connect(self._snap_indicator_to_active)
        self._anim = anim
        anim.start()

    def _stop_indicator_anim(self):
        anim = self._anim
        self._anim = None
        if anim is not None:
            anim.stop()
            anim.deleteLater()

    def _clear_indicator_anim(self):
        self._anim = None

    def _snap_indicator_to_active(self):
        self._clear_indicator_anim()
        active = self._group.checkedButton()
        if active is None:
            return
        self._move_indicator(float(active.y()))

    def is_compact(self):
        return self._compact

    def is_user_collapsed(self):
        return self._user_collapsed

    def _refresh_collapse_button(self):
        btn = getattr(self, "_collapse_btn", None)
        if btn is None:
            return
        scale = float(getattr(self, "_ui_scale", 1.0))
        btn_w = max(30, int(round(34 * scale)))
        btn_h = max(30, int(round(34 * scale)))
        icon_sz = max(16, int(round(20 * scale)))
        btn.setFixedSize(btn_w, btn_h)
        col = themes.icon_color(current_theme(), subtle=False)
        btn.setIcon(icons.make("sidebar_collapse", col, icon_sz))
        btn.setIconSize(QSize(icon_sz, icon_sz))
        btn.setToolTip("收起导航栏")

    def toggle_collapsed(self):
        """用户点击收起/展开按钮或 Logo 时切换折叠态（总能即时响应用户意图）并发出持久化信号。"""
        target = not self._compact
        if not target:
            self._auto_compact = False
        self.set_user_collapsed(target, emit=True, animate=True)

    def set_user_collapsed(self, collapsed, emit=False, animate=True):
        collapsed = bool(collapsed)
        changed = collapsed != self._user_collapsed
        self._user_collapsed = collapsed
        self._apply_compact_state(animate=animate)
        if emit and changed:
            self.collapsed_changed.emit(self._user_collapsed)

    def set_compact(self, compact, animate=True):
        self._auto_compact = bool(compact)
        self._apply_compact_state(animate=animate)

    def apply_ui_scale(self, scale, animate=False):
        self._ui_scale = float(scale)
        h_margin = self._h_margin()
        self._root_layout.setContentsMargins(h_margin, 14, h_margin, 14)
        for item in self._items.values():
            item.apply_ui_scale(self._ui_scale)
        logo_btn = getattr(self, "_logo_btn", None)
        if logo_btn is not None:
            logo_btn.refresh_assets(self._ui_scale)
        self._refresh_collapse_button()
        self._apply_visual_progress(0.0 if self._compact else 1.0, settled=True)
        if not animate:
            self._width_anim.stop()
            self.setFixedWidth(self._compact_width() if self._compact else self._expanded_width())
        QTimer.singleShot(0, self._snap_indicator_to_active)

    def _apply_visual_progress(self, progress, settled=False):
        p = max(0.0, min(1.0, float(progress)))
        brand_alpha = max(0.0, min(1.0, (p - 0.15) / 0.65))
        if self._brand_label is not None:
            self._brand_label.set_opacity(brand_alpha)
        self._collapse_btn.set_opacity(brand_alpha)
        for item in self._items.values():
            item.set_expand_progress(p)
        indicator = getattr(self, "_indicator", None)
        if indicator is not None:
            indicator.set_expand_progress(p)
            active = self._group.checkedButton()
            if active is not None:
                self._move_indicator(self._indicator_y)
        if settled:
            compact = p < 0.5
            if self._brand_label is not None:
                self._brand_label.setVisible(not compact)
            self._collapse_btn.setVisible(not compact)
            self._logo_btn.set_compact(compact)
            for cap in self._sections:
                cap.setVisible(not compact)

    def _apply_compact_state(self, animate=True):
        compact = self._user_collapsed or self._auto_compact
        self._refresh_collapse_button()
        if compact == self._compact:
            return
        self._compact = compact
        target_w = self._compact_width() if compact else self._expanded_width()
        can_animate = bool(animate and self.isVisible())

        if not can_animate:
            self._width_anim.stop()
            self.setFixedWidth(target_w)
            self._apply_visual_progress(0.0 if compact else 1.0, settled=True)
            active = self._group.checkedButton()
            if active is not None:
                self._indicator_y = float(active.y())
                self._move_indicator(self._indicator_y)
            QTimer.singleShot(0, self._snap_indicator_to_active)
            return

        self._width_anim.stop()
        if compact:
            # 收起：使用 MD3 标准缓动；Logo 切为悬停可展开，区块小标题先收起
            self._logo_btn.set_compact(True)
            for cap in self._sections:
                cap.setVisible(False)
            self._width_anim.setDuration(self.COLLAPSE_ANIM_MS)
            self._width_anim.setEasingCurve(md3_standard())
        else:
            # 展开：使用 MD3 Emphasized Decelerate；收起按钮随宽度淡入，不发生挤扁跳变
            self._logo_btn.set_compact(False)
            if self._brand_label is not None:
                self._brand_label.setVisible(True)
            self._collapse_btn.setVisible(True)
            self._width_anim.setDuration(self.EXPAND_ANIM_MS)
            self._width_anim.setEasingCurve(md3_emphasized_decelerate())
        self._width_anim.setStartValue(float(self.width()))
        self._width_anim.setEndValue(float(target_w))
        self._width_anim.start()

    def _on_width_step(self, value):
        cw = self._compact_width()
        ew = self._expanded_width()
        w = max(cw, min(ew, int(round(float(value)))))
        self.setFixedWidth(w)
        span = max(1, ew - cw)
        progress = (w - cw) / float(span)
        self._apply_visual_progress(progress, settled=False)
        active = self._group.checkedButton()
        if active is not None:
            self._indicator_y = float(active.y())
            self._move_indicator(self._indicator_y)

    def _on_width_finished(self):
        self.setFixedWidth(self._compact_width() if self._compact else self._expanded_width())
        self._apply_visual_progress(0.0 if self._compact else 1.0, settled=True)
        QTimer.singleShot(0, self._snap_indicator_to_active)

    def eventFilter(self, obj, ev):
        scroll = getattr(self, "_scroll", None)
        if scroll is not None and obj is scroll.viewport() and ev.type() == QEvent.Resize:
            QTimer.singleShot(0, self._snap_indicator_to_active)
        return super().eventFilter(obj, ev)

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        active = self._group.checkedButton()
        if active is not None:
            self._indicator_y = float(active.y())
            self._move_indicator(self._indicator_y)
        QTimer.singleShot(0, self._snap_indicator_to_active)
