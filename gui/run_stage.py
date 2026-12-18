"""总览页的「上一个 ← 当前运行 → 下一个」舞台（Linear / Apple 风格三卡片）。

- 当前运行是视觉焦点（更大、顶部强调条、呼吸状态点），左右两张是弱化的侧卡；
- 并行时中间卡片里并排列出所有正在跑的任务；
- update_stage 用签名比对，300ms 轮询在状态没变时一个控件都不写；
- 窄于 720px 时箭头隐藏、三卡改为纵向堆叠。
"""

import math
import time

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QBoxLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from afk_core.chain_planner import is_run_live
from gui import icons, themes
from gui.modern import (
    AccentBar,
    AnimatedButton,
    ElidedLabel,
    HoverGlowCard,
    StatusDot,
    current_theme,
    links_color,
    scaled_px,
    set_label_color,
)


class _StageArrow(QWidget):
    """舞台三卡之间的矢量连接箭头（与运行顺序页步骤箭头保持同一视觉语言）。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.refresh_scale()

    def refresh_scale(self):
        self.setFixedSize(scaled_px(24, minimum=18), scaled_px(20, minimum=16))
        self.update()

    def paintEvent(self, ev):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        tok = themes.resolve(current_theme())
        base = QColor(tok["text_muted"])
        accent = QColor(links_color())
        col = QColor(
            int(base.red() * 0.65 + accent.red() * 0.35),
            int(base.green() * 0.65 + accent.green() * 0.35),
            int(base.blue() * 0.65 + accent.blue() * 0.35),
            210,
        )
        cy = self.height() * 0.5
        x0 = 2.0
        x1 = float(self.width()) - 3.0
        pen = QPen(col, 1.7)
        pen.setCapStyle(Qt.RoundCap)
        painter.setPen(pen)
        painter.drawLine(QPointF(x0, cy), QPointF(x1 - 4.0, cy))

        size = 6.5
        tip = QPointF(x1, cy)
        poly = QPainterPath(tip)
        poly.lineTo(QPointF(x1 - size, cy - size * 0.52))
        poly.lineTo(QPointF(x1 - size * 0.72, cy))
        poly.lineTo(QPointF(x1 - size, cy + size * 0.52))
        poly.closeSubpath()
        painter.setPen(Qt.NoPen)
        painter.setBrush(col)
        painter.drawPath(poly)

class _StageProgressBar(QWidget):
    """按任务节点分段的红绿进度条：正常/完成为绿色，出错/卡死为红色，运行中带单向流光能量波。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("stageProgress")
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self._nodes = []  # [(title, state), ...]  state in ok/error/running/hang/stopped/pending
        self._phase = 0.42
        self._anim_timer = QTimer(self)
        self._anim_timer.setInterval(33)
        self._anim_timer.timeout.connect(self._advance_anim)
        self.refresh_scale()

    def refresh_scale(self):
        self.setFixedHeight(scaled_px(7, minimum=6))
        self.update()

    def _has_active_node(self):
        return any(state in ("running", "hang") for _, state in self._nodes)

    def _sync_anim(self):
        if self._has_active_node() and self.isVisible():
            if not self._anim_timer.isActive():
                self._anim_timer.start()
        else:
            if self._anim_timer.isActive():
                self._anim_timer.stop()

    def _advance_anim(self):
        self._phase = (self._phase + 0.017) % 1.0
        self.update()

    def showEvent(self, ev):
        super().showEvent(ev)
        self._sync_anim()

    def hideEvent(self, ev):
        if self._anim_timer.isActive():
            self._anim_timer.stop()
        super().hideEvent(ev)

    def set_nodes(self, nodes, tooltip=""):
        nodes = list(nodes or [])
        if nodes == self._nodes and tooltip == self.toolTip():
            return
        self._nodes = nodes
        self.setToolTip(tooltip)
        self._sync_anim()
        self.update()

    def _draw_solid_capsule(self, painter, rect, radius, base, is_dark):
        grad = QLinearGradient(rect.left(), 0.0, rect.right(), 0.0)
        left_col = QColor(base).darker(108 if is_dark else 104)
        right_col = QColor(base).lighter(108 if is_dark else 112)
        grad.setColorAt(0.0, left_col)
        grad.setColorAt(1.0, right_col)
        painter.setPen(Qt.NoPen)
        painter.setBrush(grad)
        painter.drawRoundedRect(rect, radius, radius)

        # 顶部 1.5px 微高光带，增加立体质感
        clip = QPainterPath()
        clip.addRoundedRect(rect, radius, radius)
        painter.save()
        painter.setClipPath(clip)
        sheen = QColor(255, 255, 255, 38 if is_dark else 52)
        painter.setBrush(sheen)
        painter.drawRect(QRectF(rect.left(), rect.top(), rect.width(), max(1.2, rect.height() * 0.28)))
        painter.restore()

    def paintEvent(self, ev):
        count = len(self._nodes)
        if count <= 0:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)

        theme = current_theme()
        is_dark = theme == "dark"
        tok = themes.resolve(theme)
        green = QColor(themes.status_color(theme, "success"))
        red = QColor(themes.status_color(theme, "failed"))
        green_hi = QColor("#6ee7b7") if is_dark else QColor("#34d399")
        red_hi = QColor("#fca5a5") if is_dark else QColor("#f87171")
        track = QColor(255, 255, 255, 24) if is_dark else QColor(15, 23, 42, 24)
        stopped_col = QColor(tok["text_disabled"])
        stopped_col.setAlpha(150 if is_dark else 160)

        w = float(self.width())
        h = float(self.height())
        gap = float(scaled_px(5, minimum=4)) if count > 1 else 0.0
        total_gap = gap * (count - 1)
        seg_w = max(6.0, (w - total_gap) / count)
        radius = min(h * 0.5, seg_w * 0.5)

        for idx, (_, state) in enumerate(self._nodes):
            x = idx * (seg_w + gap)
            rect = QRectF(x, 0.0, seg_w, h)
            if state == "ok":
                self._draw_solid_capsule(painter, rect, radius, green, is_dark)
            elif state == "error":
                self._draw_solid_capsule(painter, rect, radius, red, is_dark)
            elif state in ("running", "hang"):
                base = red if state == "hang" else green
                hi = red_hi if state == "hang" else green_hi

                # 1) 呼吸底槽 + 精致描边：始终清楚标明当前活跃节点
                breath = 0.5 + 0.5 * math.sin(self._phase * math.tau)
                bed = QColor(base)
                bed.setAlpha(int((54 if is_dark else 42) + 22 * breath))
                border = QColor(base)
                border.setAlpha(int((115 if is_dark else 95) + 45 * breath))
                painter.setPen(QPen(border, 0.9))
                painter.setBrush(bed)
                painter.drawRoundedRect(rect.adjusted(0.45, 0.45, -0.45, -0.45), radius, radius)

                # 2) 单向丝滑流光能量波（缓入缓出持续向右滑过，无往返生硬感）
                clip = QPainterPath()
                clip.addRoundedRect(rect, radius, radius)
                painter.save()
                painter.setClipPath(clip)
                painter.setPen(Qt.NoPen)

                t = self._phase
                # 平滑缓动：中段流畅推进，进出端自然柔和
                eased = t * t * (3.0 - 2.0 * t)
                wave_w = max(h * 2.6, seg_w * 0.62)
                center_x = x - wave_w * 0.45 + (seg_w + wave_w * 0.9) * eased
                left_x = center_x - wave_w * 0.5
                right_x = center_x + wave_w * 0.5

                wave = QLinearGradient(left_x, 0.0, right_x, 0.0)
                c0 = QColor(base)
                c0.setAlpha(0)
                c1 = QColor(base)
                c1.setAlpha(190 if is_dark else 205)
                c2 = QColor(hi)
                c2.setAlpha(255)
                c3 = QColor(base)
                c3.setAlpha(215 if is_dark else 225)
                c4 = QColor(base)
                c4.setAlpha(0)
                wave.setColorAt(0.0, c0)
                wave.setColorAt(0.28, c1)
                wave.setColorAt(0.62, c2)
                wave.setColorAt(0.84, c3)
                wave.setColorAt(1.0, c4)
                painter.setBrush(wave)
                painter.drawRoundedRect(QRectF(left_x, 0.0, wave_w, h), radius, radius)

                # 3) 前沿高光核，强化前进方向感
                core_w = max(h * 1.1, wave_w * 0.22)
                core_x = center_x + wave_w * 0.08 - core_w * 0.5
                core = QLinearGradient(core_x, 0.0, core_x + core_w, 0.0)
                core.setColorAt(0.0, QColor(255, 255, 255, 0))
                core.setColorAt(0.55, QColor(255, 255, 255, 160 if is_dark else 175))
                core.setColorAt(1.0, QColor(255, 255, 255, 0))
                painter.setBrush(core)
                painter.drawRoundedRect(QRectF(core_x, 0.0, core_w, h), radius, radius)
                painter.restore()
            elif state == "stopped":
                painter.setPen(Qt.NoPen)
                painter.setBrush(stopped_col)
                painter.drawRoundedRect(rect, radius, radius)
            else:
                painter.setPen(Qt.NoPen)
                painter.setBrush(track)
                painter.drawRoundedRect(rect, radius, radius)


LIVE = ("running", "hang")
TERMINAL = ("success", "success_unverified", "failed", "stopped", "hang")
NARROW_WIDTH = 720


def _fmt_elapsed(seconds):
    seconds = max(0, int(seconds))
    h, rest = divmod(seconds, 3600)
    m, s = divmod(rest, 60)
    return "{0}:{1:02d}:{2:02d}".format(h, m, s) if h else "{0:02d}:{1:02d}".format(m, s)


def _fmt_duration_short(seconds):
    if seconds is None:
        return ""
    try:
        sec = max(0, int(round(float(seconds))))
    except (TypeError, ValueError):
        return ""
    if sec < 60:
        return "{0}秒".format(sec)
    m, s = divmod(sec, 60)
    if m < 60:
        return "{0}分{1:02d}秒".format(m, s) if s else "{0}分钟".format(m)
    h, m = divmod(m, 60)
    return "{0}时{1:02d}分".format(h, m)


def _fmt_round_time(ts):
    if not isinstance(ts, (int, float)) or ts <= 0:
        return ""
    try:
        lt = time.localtime(ts)
        now = time.localtime()
        today_ymd = (now.tm_year, now.tm_mon, now.tm_mday)
        item_ymd = (lt.tm_year, lt.tm_mon, lt.tm_mday)
        if item_ymd == today_ymd:
            return time.strftime("今天 %H:%M", lt)
        yest = time.localtime(time.time() - 86400)
        if item_ymd == (yest.tm_year, yest.tm_mon, yest.tm_mday):
            return time.strftime("昨天 %H:%M", lt)
        if lt.tm_year == now.tm_year:
            return time.strftime("%m-%d %H:%M", lt)
        return time.strftime("%Y-%m-%d %H:%M", lt)
    except (OSError, OverflowError, ValueError):
        return ""


class _SideCard(QFrame):
    """上一个 / 下一个：弱化的信息卡。"""

    def __init__(self, badge, empty_text, parent=None):
        super().__init__(parent)
        self.setObjectName("stageSideCard")
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self._default_badge = badge
        self._empty_text = empty_text
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 11, 14, 11)
        layout.setSpacing(5)
        top = QHBoxLayout()
        top.setSpacing(6)
        self.badge = QLabel(badge)
        self.badge.setObjectName("stageBadge")
        self.status = QLabel("")
        self.status.setObjectName("hintLabel")
        top.addWidget(self.badge)
        top.addStretch(1)
        top.addWidget(self.status)
        layout.addLayout(top)
        title_row = QHBoxLayout()
        title_row.setSpacing(7)
        self.bar = AccentBar(None, radius=1.5, parent=self)
        self.bar.setFixedSize(scaled_px(3, minimum=2), scaled_px(16, minimum=12))
        self.empty_icon = QLabel("")
        self.empty_icon.setFixedSize(scaled_px(16, minimum=12), scaled_px(16, minimum=12))
        self.empty_icon.setAlignment(Qt.AlignCenter)
        self.title = ElidedLabel("", min_width=40, max_hint_width=240)
        self.title.setObjectName("stageSideTitle")
        self.config = QLabel("")
        self.config.setObjectName("configPill")
        self.config.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        title_row.addWidget(self.bar)
        title_row.addWidget(self.empty_icon)
        title_row.addWidget(self.title, 1)
        title_row.addWidget(self.config, 0, Qt.AlignVCenter)
        layout.addLayout(title_row)
        self.detail = ElidedLabel("", min_width=40, max_hint_width=300)
        self.detail.setObjectName("cardDetail")
        layout.addWidget(self.detail)
        self.footer = QHBoxLayout()
        self.footer.setContentsMargins(0, 0, 0, 0)
        layout.addLayout(self.footer)
        self._sig = object()
        self._refresh_empty_icon()
        self.set_info(None)

    def _refresh_empty_icon(self):
        sz = scaled_px(14, minimum=12)
        self.empty_icon.setFixedSize(sz + 2, sz + 2)
        col = themes.resolve(current_theme())["text_dim"]
        self.empty_icon.setPixmap(icons.make("inbox", col, sz).pixmap(sz, sz))

    def set_info(
        self,
        info,
        empty_override=None,
        empty_status=None,
        empty_status_color=None,
        badge_override=None,
        tooltip="",
    ):
        """info=None 表示空状态；empty_override 可按上下文（如重启后今日已完成）定制提示文案。"""
        badge_text = badge_override or self._default_badge
        tip_text = str(tooltip or "")
        sig = (
            tuple(sorted(info.items())) if info else None,
            empty_override,
            empty_status,
            empty_status_color,
            badge_text,
            tip_text,
        )
        if sig == self._sig:
            return
        self._sig = sig
        self.badge.setText(badge_text)
        self.setToolTip(tip_text)
        if not info:
            self.bar.hide()
            self.empty_icon.show()
            self.title.setText(empty_override or self._empty_text)
            set_label_color(self.title, themes.resolve(current_theme())["text_dim"])
            self.bar.set_color(None)
            self.config.hide()
            self.status.setText(empty_status or "")
            set_label_color(self.status, empty_status_color or None)
            self.detail.setText("")
            return
        self.empty_icon.hide()
        self.bar.show()
        set_label_color(self.title, None)
        self.title.setText(info["title"])
        self.bar.set_color(info["color"])
        cfg = info.get("config") or ""
        self.config.setText(cfg)
        self.config.setVisible(bool(cfg))
        self.status.setText(info.get("status_text", ""))
        set_label_color(self.status, info.get("status_color") or None)
        self.detail.setText(info.get("detail", ""))


class _RunRow(QWidget):
    """当前运行卡片里的一行（一个正在跑的任务）。"""

    def __init__(self, key, parent=None):
        super().__init__(parent)
        self.key = key
        self.started_at = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        top = QHBoxLayout()
        top.setSpacing(8)
        self.dot = StatusDot()
        self.title = ElidedLabel("", min_width=60, max_hint_width=360)
        self.title.setObjectName("stageHeroTitle")
        self.config = QLabel("")
        self.config.setObjectName("configPill")
        self.status = QLabel("")
        self.status.setObjectName("cardStatus")
        self.elapsed = QLabel("")
        self.elapsed.setObjectName("stageHeroTimer")
        top.addWidget(self.dot)
        top.addWidget(self.title, 1)
        top.addWidget(self.config)
        top.addWidget(self.status)
        top.addWidget(self.elapsed)
        layout.addLayout(top)
        self.detail = ElidedLabel("", min_width=60, max_hint_width=600)
        self.detail.setObjectName("cardDetail")
        layout.addWidget(self.detail)
        actions = QHBoxLayout()
        actions.setSpacing(6)
        self.stop_btn = AnimatedButton("停止", variant="danger")
        self.gui_btn = AnimatedButton("界面", variant="mini")
        self.log_btn = AnimatedButton("日志列", variant="mini")
        actions.addWidget(self.stop_btn)
        actions.addWidget(self.gui_btn)
        actions.addWidget(self.log_btn)
        actions.addStretch(1)
        layout.addLayout(actions)

    def tick_elapsed(self):
        if self.started_at:
            self.elapsed.setText(_fmt_elapsed(time.time() - self.started_at))


class RunStageWidget(QWidget):
    stop_requested = Signal(str)
    gui_requested = Signal(str)
    logs_requested = Signal(str)
    open_order_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._rows = {}
        self._sig = None
        self._narrow = False
        self._can_gui = lambda key: False

        # 三卡片进度表常驻展示（运行态聚焦中央主卡，空闲/完成/暂停/停止态不收缩）
        outer = QBoxLayout(QBoxLayout.LeftToRight, self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(10)
        self._outer = outer

        self.prev_card = _SideCard("上一个任务", "今天还没有完成的任务")
        self.prev_card.setProperty("dimmed", "false")
        self.arrow_left = _StageArrow(self)

        self.hero = HoverGlowCard()
        self.hero.setObjectName("stageHeroCard")
        self.hero.setProperty("active", "false")
        self.hero.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        hero_layout = QVBoxLayout(self.hero)
        hero_layout.setContentsMargins(18, 13, 18, 13)
        hero_layout.setSpacing(8)
        head = QHBoxLayout()
        self.hero_badge = QLabel("当前运行")
        self.hero_badge.setObjectName("stageBadge")
        self.hero_count = QLabel("")
        self.hero_count.setObjectName("hintLabel")
        self.hero_progress_text = QLabel("")
        self.hero_progress_text.setObjectName("monoMeta")
        head.addWidget(self.hero_badge)
        head.addStretch(1)
        head.addWidget(self.hero_count)
        head.addWidget(self.hero_progress_text)
        hero_layout.addLayout(head)

        self.progress = _StageProgressBar(self)
        hero_layout.addWidget(self.progress)

        self.rows_layout = QVBoxLayout()
        self.rows_layout.setSpacing(12)
        hero_layout.addLayout(self.rows_layout)
        self.idle_title = QLabel("空闲待命")
        self.idle_title.setObjectName("stageHeroTitle")
        self.idle_detail = QLabel("")
        self.idle_detail.setObjectName("cardDetail")
        self.idle_detail.setWordWrap(True)
        self.idle_btn = AnimatedButton("前往运行页", variant="mini")
        self.idle_btn.clicked.connect(self.open_order_requested.emit)
        hero_layout.addWidget(self.idle_title)
        hero_layout.addWidget(self.idle_detail)
        hero_layout.addWidget(self.idle_btn, 0, Qt.AlignLeft)

        self.arrow_right = _StageArrow(self)
        self.next_card = _SideCard("下一个任务", "队列暂无待办任务")
        self.next_card.setProperty("dimmed", "false")
        self.order_btn = AnimatedButton("调整顺序", variant="mini")
        self.order_btn.clicked.connect(self.open_order_requested.emit)
        self.next_card.footer.addWidget(self.order_btn)
        self.next_card.footer.addStretch(1)

        outer.addWidget(self.prev_card, 2)
        outer.addWidget(self.arrow_left)
        outer.addWidget(self.hero, 5)
        outer.addWidget(self.arrow_right)
        outer.addWidget(self.next_card, 2)

        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._tick)

    def set_gui_probe(self, fn):
        self._can_gui = fn

    def _tick(self):
        for row in self._rows.values():
            row.tick_elapsed()

    def showEvent(self, ev):
        super().showEvent(ev)
        if self._rows and not self._timer.isActive():
            self._timer.start()

    def hideEvent(self, ev):
        self._timer.stop()
        super().hideEvent(ev)

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        narrow = self.width() < NARROW_WIDTH
        if narrow != self._narrow:
            self._narrow = narrow
            self._outer.setDirection(QBoxLayout.TopToBottom if narrow else QBoxLayout.LeftToRight)
            self.arrow_left.setVisible(not narrow)
            self.arrow_right.setVisible(not narrow)

    def _make_row(self, key):
        row = _RunRow(key)
        row.stop_btn.clicked.connect(lambda: self.stop_requested.emit(key))
        row.gui_btn.clicked.connect(lambda: self.gui_requested.emit(key))
        row.log_btn.clicked.connect(lambda: self.logs_requested.emit(key))
        self.rows_layout.addWidget(row)
        return row

    def update_stage(
        self,
        tasks,
        runs,
        queue,
        chain_status,
        name_of,
        config_of,
        color_of,
        status_of,
        last_round=None,
    ):
        """
        tasks: 任务 id 列表（运行顺序里启用的，按顺序）
        runs: 快照里的 runs
        queue: 链队列（id 列表）；链没在跑时为空
        name_of/config_of/color_of(key) 取显示名 / 配置 / 颜色；status_of(status)->(文字, 颜色)
        last_round: 上一轮运行摘要（未开始时在「上一个任务」处展示）
        """
        runs = runs or {}
        running = [k for k, r in runs.items() if isinstance(r, dict) and is_run_live(r)]
        finished = sorted(
            (k for k, r in runs.items()
             if isinstance(r, dict) and r.get("status") in TERMINAL and not is_run_live(r)
             and r.get("finished_at")),
            key=lambda k: runs[k].get("finished_at") or 0,
        )
        prev_key = finished[-1] if finished else None
        base = list(queue) if (queue and chain_status == "running") else list(tasks)
        upcoming = [
            k for k in base
            if k not in running and (k not in runs or runs[k].get("status") == "pending")
        ]
        next_key = upcoming[0] if upcoming else None
        not_started = (not running) and (chain_status not in ("running", "paused"))

        def _snap(key):
            r = runs.get(key) or {}
            return (
                key,
                r.get("status"),
                r.get("alive"),
                r.get("hanging"),
                r.get("finished_at"),
                r.get("pid"),
                r.get("last_message"),
                r.get("attempt"),
                r.get("started_at"),
                r.get("exit_code"),
            )

        def _round_sig(rd):
            if not isinstance(rd, dict):
                return None
            t_list = rd.get("tasks") if isinstance(rd.get("tasks"), list) else []
            return (
                rd.get("status"),
                rd.get("finished_at"),
                rd.get("duration_sec"),
                rd.get("profile_name"),
                rd.get("total"),
                rd.get("ok_count"),
                rd.get("failed_count"),
                rd.get("stopped_count"),
                tuple(
                    (
                        t.get("id"),
                        name_of(t.get("id")) if t.get("id") else "",
                        t.get("status"),
                        t.get("duration_sec"),
                        t.get("last_message"),
                    )
                    for t in t_list
                    if isinstance(t, dict)
                ),
            )

        sig = (
            tuple(_snap(k) for k in running),
            _snap(prev_key) if prev_key else None,
            next_key,
            len(upcoming),
            tuple(base).__len__(),
            chain_status,
            _round_sig(last_round) if not_started else None,
            tuple(
                (
                    k,
                    (runs.get(k) or {}).get("status"),
                    is_run_live(runs.get(k)),
                    bool((runs.get(k) or {}).get("hanging")),
                    name_of(k),
                )
                for k in tasks
            ),
            tuple((k, name_of(k), config_of(k)) for k in ([prev_key, next_key] + running) if k),
            tuple(color_of(k) for k in ([prev_key, next_key] + running) if k),
        )
        if sig == self._sig:
            return
        self._sig = sig

        # -- 左 / 右 ---------------------------------------------------------
        def _side(key, with_status):
            if not key:
                return None
            r = runs.get(key) or {}
            text, color = status_of(r.get("status", "pending")) if with_status else ("待运行", None)
            detail = (r.get("last_message") or "") if with_status else ""
            if with_status and r.get("exit_code") is not None and not detail:
                detail = "exit={0}".format(r["exit_code"])
            return {
                "title": name_of(key), "config": config_of(key), "color": color_of(key),
                "status_text": text, "status_color": color, "detail": detail,
            }

        def _build_last_round_card(rd):
            if not isinstance(rd, dict):
                return None, ""
            t_list = [t for t in (rd.get("tasks") or []) if isinstance(t, dict) and t.get("id")]
            if not t_list:
                return None, ""
            total = int(rd.get("total") or len(t_list))
            ok_cnt = int(
                rd.get("ok_count")
                if rd.get("ok_count") is not None
                else sum(1 for t in t_list if t.get("status") in ("success", "success_unverified"))
            )
            fail_cnt = int(
                rd.get("failed_count")
                if rd.get("failed_count") is not None
                else sum(1 for t in t_list if t.get("status") in ("failed", "hang"))
            )
            r_status = str(rd.get("status") or "")
            if r_status not in ("success", "failed", "stopped"):
                r_status = "failed" if fail_cnt > 0 else ("success" if ok_cnt == total else "stopped")
            if r_status == "success":
                st_text, st_col = "全部完成", status_of("success")[1]
            elif r_status == "failed":
                st_text, st_col = "有失败", status_of("failed")[1]
            else:
                st_text, st_col = "已停止", status_of("stopped")[1]

            dur_txt = _fmt_duration_short(rd.get("duration_sec"))
            if r_status == "success":
                title_txt = (
                    "完成 {0}/{1} · {2}".format(ok_cnt, total, dur_txt)
                    if dur_txt
                    else "完成 {0}/{1} 个任务".format(ok_cnt, total)
                )
            elif r_status == "failed":
                if ok_cnt == 0:
                    title_txt = "失败 {0}/{1} 个任务".format(fail_cnt, total)
                else:
                    title_txt = "完成 {0}/{1} · 失败 {2}".format(ok_cnt, total, fail_cnt)
            else:
                title_txt = "已停止 · 完成 {0}/{1}".format(ok_cnt, total)

            time_txt = _fmt_round_time(rd.get("finished_at") or rd.get("started_at"))
            prof_name = str(rd.get("profile_name") or "").strip()

            sym_map = {
                "success": "✓",
                "success_unverified": "✓",
                "failed": "✗",
                "hang": "✗",
                "stopped": "■",
            }
            item_parts = []
            tip_head = "上一轮运行：{0}".format(st_text)
            if time_txt:
                tip_head += "（{0}）".format(time_txt)
            if prof_name:
                tip_head += " · 配置：{0}".format(prof_name)
            if dur_txt:
                tip_head += " · 耗时 {0}".format(dur_txt)
            tip_lines = [tip_head]
            for idx, item in enumerate(t_list, 1):
                tid = str(item.get("id"))
                t_name = name_of(tid)
                t_st = str(item.get("status") or "pending")
                sym = sym_map.get(t_st, "·")
                item_parts.append("{0} {1}".format(t_name, sym))
                t_label = status_of(t_st)[0]
                t_dur = _fmt_duration_short(item.get("duration_sec"))
                t_msg = str(item.get("last_message") or "").strip()
                line = "{0}. {1}：{2}".format(idx, t_name, t_label)
                if t_dur:
                    line += "（{0}）".format(t_dur)
                if t_msg:
                    line += " - {0}".format(t_msg)
                tip_lines.append(line)

            if len(t_list) == 1 and t_list[0].get("status") in ("failed", "hang") and t_list[0].get("last_message"):
                detail_txt = "{0} · {1}".format(item_parts[0], str(t_list[0]["last_message"]).strip())
            else:
                detail_txt = " · ".join(item_parts)

            status_display = "{0} · {1}".format(st_text, time_txt) if time_txt else st_text
            return (
                {
                    "title": title_txt,
                    "config": "",
                    "color": st_col,
                    "status_text": status_display,
                    "status_color": st_col,
                    "detail": detail_txt,
                },
                "\n".join(tip_lines),
            )

        if not_started:
            effective_round = last_round
            if not (isinstance(effective_round, dict) and effective_round.get("tasks")) and finished:
                t_items = []
                for k in finished:
                    r = runs.get(k) or {}
                    t_start = r.get("started_at")
                    t_end = r.get("finished_at")
                    t_dur = (
                        round(float(t_end - t_start), 1)
                        if isinstance(t_start, (int, float)) and isinstance(t_end, (int, float)) and t_end >= t_start
                        else None
                    )
                    t_items.append(
                        {
                            "id": k,
                            "status": r.get("status") or "stopped",
                            "started_at": t_start,
                            "finished_at": t_end,
                            "duration_sec": t_dur,
                            "last_message": r.get("last_message") or "",
                        }
                    )
                effective_round = {
                    "status": chain_status if chain_status in ("success", "failed", "stopped") else "",
                    "finished_at": max((x.get("finished_at") or 0 for x in t_items), default=None),
                    "tasks": t_items,
                }
            round_info, round_tip = _build_last_round_card(effective_round)
            if round_info is not None:
                self.prev_card.set_info(
                    round_info,
                    badge_override="上一轮运行",
                    tooltip=round_tip,
                )
            elif chain_status == "success":
                ok_text, ok_col = status_of("success")
                self.prev_card.set_info(
                    None,
                    empty_override="今日任务链已全部完成",
                    empty_status=ok_text,
                    empty_status_color=ok_col,
                )
            else:
                self.prev_card.set_info(None)
        else:
            prev_info = _side(prev_key, True)
            self.prev_card.set_info(prev_info)
        nxt = _side(next_key, False)
        if nxt is not None:
            if chain_status == "success" and not running:
                nxt["status_text"] = "下一轮"
                nxt["detail"] = "下一轮从 {0} 开始".format(nxt["title"])
            else:
                nxt["detail"] = "队列中还有 {0} 个任务".format(len(upcoming))
        self.next_card.set_info(nxt)

        # -- 中间 ------------------------------------------------------------
        for key in [k for k in self._rows if k not in running]:
            row = self._rows.pop(key)
            row.setParent(None)
            row.deleteLater()
        for key in running:
            row = self._rows.get(key)
            if row is None:
                row = self._make_row(key)
                self._rows[key] = row
            r = runs[key]
            display_st = "hang" if (r.get("status") == "hang" or r.get("hanging")) else r.get("status", "running")
            text, color = status_of(display_st)
            row.title.setText(name_of(key))
            cfg = config_of(key)
            row.config.setText(cfg)
            row.config.setVisible(bool(cfg))
            row.status.setText(text)
            set_label_color(row.status, color)
            row.dot.set_state(color, pulse=True, period=1.1 if display_st == "hang" else 1.6)
            parts = []
            if r.get("pid"):
                parts.append("pid={0}".format(r["pid"]))
            if r.get("attempt") and r.get("attempt") > 1:
                parts.append("第 {0} 次尝试".format(r["attempt"]))
            if r.get("last_message"):
                parts.append(str(r["last_message"])[:120])
            row.detail.setText(" | ".join(parts) or "运行中…")
            row.started_at = r.get("started_at")
            row.gui_btn.setVisible(bool(self._can_gui(key)))
            row.tick_elapsed()
        busy = bool(running)
        dim_val = "true" if busy else "false"
        for side_card in (self.prev_card, self.next_card):
            if side_card.property("dimmed") != dim_val:
                side_card.setProperty("dimmed", dim_val)
                side_card.style().unpolish(side_card)
                side_card.style().polish(side_card)
        active_val = "true" if busy else "false"
        if self.hero.property("active") != active_val:
            self.hero.setProperty("active", active_val)
            self.hero.style().unpolish(self.hero)
            self.hero.style().polish(self.hero)
        total_tasks = len(tasks)
        done_cnt = sum(
            1 for k in tasks
            if isinstance(runs.get(k), dict) and runs[k].get("status") in ("success", "success_unverified")
        )
        err_cnt = sum(
            1 for k in tasks
            if isinstance(runs.get(k), dict) and runs[k].get("status") in ("failed", "hang")
        )
        restored_success = chain_status == "success" and done_cnt == 0 and err_cnt == 0
        self.progress.setVisible(total_tasks > 0)
        if total_tasks > 0:
            nodes = []
            tip_lines = []
            for idx, k in enumerate(tasks, 1):
                title = name_of(k)
                r = runs.get(k) if isinstance(runs.get(k), dict) else None
                raw_st = (r.get("status") if r else None) or "pending"
                if restored_success:
                    seg_state = "ok"
                    st_label = status_of("success")[0]
                elif raw_st in ("success", "success_unverified"):
                    seg_state = "ok"
                    st_label = status_of(raw_st)[0]
                elif raw_st == "failed":
                    seg_state = "error"
                    st_label = status_of("failed")[0]
                elif raw_st == "hang":
                    seg_state = "hang" if is_run_live(r) else "error"
                    st_label = status_of("hang")[0]
                elif raw_st == "running":
                    is_hanging_live = bool(r and r.get("hanging"))
                    seg_state = "hang" if is_hanging_live else "running"
                    st_label = status_of("hang" if is_hanging_live else "running")[0]
                elif raw_st == "stopped":
                    seg_state = "stopped"
                    st_label = status_of("stopped")[0]
                else:
                    seg_state = "pending"
                    st_label = status_of("pending")[0]
                nodes.append((title, seg_state))
                tip_lines.append("{0}. {1}：{2}".format(idx, title, st_label))
            self.progress.set_nodes(nodes, "\n".join(tip_lines))
            if restored_success:
                self.hero_progress_text.setText("今日已完成")
            elif err_cnt > 0:
                self.hero_progress_text.setText("完成 {0}/{1} · 异常 {2}".format(done_cnt, total_tasks, err_cnt))
            else:
                self.hero_progress_text.setText("已完成 {0}/{1}".format(done_cnt, total_tasks))
        else:
            self.progress.set_nodes([], "")
            self.hero_progress_text.setText("")

        self.idle_title.setVisible(not busy)
        self.idle_detail.setVisible(not busy)
        self.idle_btn.setVisible(not busy)
        self.hero_count.setText("{0} 个并行".format(len(running)) if len(running) > 1 else "")
        if not busy:
            if chain_status == "paused":
                self.idle_title.setText("已暂停")
                self.idle_detail.setText("当前任务已停止，点右上角「继续」恢复运行，或点「全部停止」结束本轮。")
            elif chain_status == "success":
                self.idle_title.setText("全部完成")
                self.idle_detail.setText(
                    "队列里共有 {0} 个任务，点「开始」按顺序重新运行。".format(len(tasks))
                    if tasks else "运行列表里还没有任务，先去添加。"
                )
            elif chain_status == "failed":
                self.idle_title.setText("本轮有失败")
                self.idle_detail.setText(
                    "队列里共有 {0} 个任务，点「开始」按顺序重新运行。".format(len(tasks))
                    if tasks else "运行列表里还没有任务，先去添加。"
                )
            elif chain_status == "stopped":
                self.idle_title.setText("已停止")
                self.idle_detail.setText(
                    "队列里共有 {0} 个任务，点「开始」按顺序开始。".format(len(tasks))
                    if tasks else "运行列表里还没有任务，先去添加。"
                )
            else:
                self.idle_title.setText("空闲待命")
                self.idle_detail.setText(
                    "队列里共有 {0} 个任务，点「开始」按顺序开始。".format(len(tasks))
                    if tasks else "运行列表里还没有任务，先去添加。"
                )
            self._timer.stop()
        elif self.isVisible() and not self._timer.isActive():
            self._timer.start()

    def refresh_theme(self):
        self._sig = None
        self.prev_card._refresh_empty_icon()
        self.next_card._refresh_empty_icon()
        self.arrow_left.refresh_scale()
        self.arrow_right.refresh_scale()
        self.progress.refresh_scale()
        buttons = [self.idle_btn, self.order_btn]
        for row in self._rows.values():
            buttons += [row.stop_btn, row.gui_btn, row.log_btn]
        for btn in buttons:
            btn.set_variant(btn.variant_name)
