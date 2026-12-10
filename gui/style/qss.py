"""主题化 QSS 模板、DPI/UI 缩放与调色板管理（拆分自 gui/modern.py）。"""

import math
import re
from pathlib import Path

from PySide6.QtGui import QColor, QPalette

from gui import themes


APP_QSS_TEMPLATE = """
* {
    font-family: "Segoe UI Variable", "Segoe UI Variable Display", "Microsoft YaHei UI", "Segoe UI", "PingFang SC", sans-serif;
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
    border: none;
    border-radius: 10px;
}
QFrame#toolbarDivider {
    background: $border;
    min-width: 1px;
    max-width: 1px;
    margin-top: 4px;
    margin-bottom: 4px;
}
QFrame#sectionDivider {
    background: $border;
    border: none;
    min-height: 1px;
    max-height: 1px;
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
    border-radius: 6px;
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
    border-radius: 6px;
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
    border-radius: 10px;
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
    border-radius: 6px;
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
QPushButton#primary:disabled {
    background: $disabled_bg;
    border-color: $disabled_border;
    color: $text_muted;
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
QPushButton#danger:disabled {
    background: $disabled_bg;
    border-color: $disabled_border;
    color: $text_disabled;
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
    border-radius: 10px;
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
    border-radius: 6px;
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
    border-radius: 6px;
    color: $text;
    selection-background-color: $selection;
    padding: 7px 9px;
    font-size: 13px;
    font-weight: 500;
}
QLineEdit {
    background: $input_bg;
    border: 1px solid $input_border;
    border-radius: 6px;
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
    border-radius: 6px;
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
    border-radius: 6px;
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
    border-radius: 10px;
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
    border-radius: 6px;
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
    width: 16px;
    height: 16px;
    border-radius: 4px;
    border: 1.5px solid $input_border_hover;
    background: $input_bg;
}
QCheckBox::indicator:hover {
    border-color: $accent_soft;
}
QCheckBox[kbFocus="true"]::indicator {
    border: 2px solid $accent;
}
QPushButton[kbFocus="true"], QComboBox[kbFocus="true"] {
    border: 2px solid $accent;
}
QCheckBox::indicator:checked {
    background: $accent;
    border-color: $accent;
    image: url("__ASSET_DIR__/check.svg");
}
QSlider::groove:horizontal {
    height: 4px;
    background: $control_border;
    border-radius: 2px;
}
QSlider::sub-page:horizontal {
    background: $accent;
    border-radius: 2px;
}
QSlider::handle:horizontal {
    background: $on_accent;
    border: 2px solid $accent;
    width: 14px;
    height: 14px;
    margin: -6px 0px;
    border-radius: 8px;
}
QSlider::handle:horizontal:hover {
    background: $accent_hover;
    border-color: $accent_hover;
}
QFrame#parallelGroup {
    background: $overlay_subtle;
    border: 1px dashed $control_border;
    border-radius: 10px;
}
QPushButton#iconBtn {
    background: transparent;
    border: 1px solid transparent;
    border-radius: 6px;
    padding: 0px;
}
QPushButton#iconBtn:hover {
    background: $overlay_hover;
    border-color: $control_border;
}
QPushButton#iconBtn:pressed {
    background: $control_bg_press;
}
QPushButton#iconBtn[active="true"] {
    background: $nav_checked_bg;
    border-color: $accent;
    color: $accent;
}
QPushButton#ghostBtn {
    background: transparent;
    color: $text_muted;
    border: 1px solid transparent;
    border-radius: 6px;
    padding: 5px 10px;
    font-size: 13px;
    font-weight: 600;
}
QPushButton#ghostBtn:hover {
    background: $overlay_hover;
    color: $text_strong;
}
QFrame#dangerCard {
    background: $card;
    border: 1px solid $danger_border;
    border-radius: 10px;
}
QLabel#monoMeta {
    font-family: "Cascadia Mono", "Consolas", "Segoe UI Variable", "Microsoft YaHei UI", monospace;
    font-size: 12px;
    color: $text_muted;
}
QFrame#segmentedWrap {
    background: $input_bg;
    border: 1px solid $control_border;
    border-radius: 6px;
    padding: 2px;
}
QPushButton#segmentedBtn {
    background: transparent;
    border: none;
    border-radius: 4px;
    padding: 4px 10px;
    font-size: 12px;
    font-weight: 600;
    color: $text_muted;
}
QPushButton#segmentedBtn:hover {
    color: $text_strong;
    background: $overlay_subtle;
}
QPushButton#segmentedBtn:checked {
    background: $accent;
    color: $on_accent;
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
QScrollArea, QScrollArea > QWidget > QWidget, QScrollArea#navScroll, QScrollArea#subNavScroll, QWidget#navList, QWidget#subNavHolder {
    background: transparent;
    border: none;
}
QFrame#subNavBar {
    background: $panel;
    border: 1px solid $border;
    border-radius: 10px;
}
QListWidget#scriptList {
    background: $input_bg;
    border: 1px solid $border;
    border-radius: 8px;
    padding: 4px;
    outline: none;
}
QListWidget#scriptList::item {
    border-radius: 6px;
    padding: 8px 10px;
    color: $text;
}
QListWidget#scriptList::item:hover {
    background: $overlay_hover;
}
QListWidget#scriptList::item:selected {
    background: $nav_checked_bg;
    color: $nav_text_checked;
    border: 1px solid $control_border_hover;
}
QTableWidget#statsTable {
    background: $input_bg;
    color: $text;
    border: 1px solid $border;
    border-radius: 8px;
    padding: 2px;
    gridline-color: $border;
    selection-background-color: $nav_checked_bg;
    selection-color: $text;
}
QTableWidget#statsTable::item {
    padding: 4px 6px;
    border-bottom: 1px solid $border;
}
QTableWidget#statsTable::item:selected {
    background: $nav_checked_bg;
    color: $text;
}
QTableWidget#statsTable QHeaderView::section {
    background: $panel;
    color: $text_muted;
    border: none;
    border-bottom: 1px solid $border;
    padding: 5px 6px;
    font-weight: 600;
    font-size: 12px;
}
QTableWidget#statsTable QTableCornerButton::section {
    background: $panel;
    border: none;
}
QPlainTextEdit#codeEditor {
    background: $input_bg_deep;
    color: $text;
    border: 1px solid $border;
    border-radius: 8px;
    padding: 8px 10px;
    selection-background-color: $selection;
    selection-color: $on_selection;
}
QPushButton#subNavTab {
    background-color: $control_bg;
    border: 1px solid $control_border;
    border-radius: 6px;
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
QLineEdit#subNavInlineEdit {
    background-color: $input_bg;
    color: $text;
    border: 1.5px solid $accent;
    border-radius: 6px;
    padding: 2px 10px;
    min-height: 0px;
    font-size: 13px;
    font-weight: 600;
    selection-background-color: $selection;
    selection-color: $on_selection;
}
/* 总览「上一个 / 当前 / 下一个」舞台 */
QFrame#stageHeroCard {
    background: $card;
    border: 1px solid $card_border;
    border-radius: 14px;
}
QFrame#stageHeroCard[active="true"] {
    border-top: 2px solid $accent;
}
QFrame#stageReadyBar {
    background: $panel;
    border: 1px solid $border;
    border-radius: 10px;
}
QFrame#stageSideCard {
    background: $panel;
    border: 1px solid $border;
    border-radius: 10px;
}
QFrame#stageSideCard[dimmed="true"] {
    background: $window;
    border-color: $disabled_border;
}
QLabel#stageBadge {
    color: $text_dim;
    font-size: 12px;
    font-weight: 700;
    letter-spacing: 0.6px;
}
QLabel#stageHeroTitle {
    color: $text_strong;
    font-size: 20px;
    font-weight: 700;
    letter-spacing: -0.3px;
}
QLabel#stageHeroTimer {
    color: $text_strong;
    font-family: "Cascadia Mono", "Consolas", "SF Mono", monospace;
    font-size: 15px;
    font-weight: 700;
}
QLabel#stageReadyTitle {
    color: $text_strong;
    font-size: 15px;
    font-weight: 700;
}
QLabel#stageSideTitle {
    color: $text_control;
    font-size: 13px;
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
    font-size: 12px;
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
    font-size: 13px;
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
    font-size: 14px;
    font-weight: 700;
    letter-spacing: -0.2px;
    color: $text_strong;
}
QLabel#navSubBrand {
    font-size: 12px;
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
    border-radius: 6px;
    padding: 8px 12px 8px 16px;
    text-align: left;
    color: $nav_text;
    font-size: 13px;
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
    border-radius: 10px;
}
QLabel#pageTitle {
    font-size: 15px;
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
QLabel#hintLabel[status="error"] {
    color: $danger_text;
}
QLabel#hintLabel[status="ok"] {
    color: $accent;
}
QLabel#projectHeroTitle {
    color: $text_strong;
    font-size: 20px;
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
    font-size: 13px;
    font-weight: 800;
}
QSpinBox {
    background: $input_bg;
    border: 1px solid $input_border;
    border-radius: 6px;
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


# 箭头/对勾图标目录。QSS 的 url() 用绝对路径最稳（相对路径依赖进程工作目录），
# 且必须 as_posix：Windows 反斜杠在 QSS 里会被当成转义符。
import sys as _sys
_meipass = getattr(_sys, "_MEIPASS", None)
ASSET_DIR = (
    (Path(_meipass) / "gui" / "assets").as_posix()
    if _meipass and (Path(_meipass) / "gui" / "assets").is_dir()
    else (Path(__file__).resolve().parents[1] / "assets").as_posix()
)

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



# 按钮配色按主题给（gui/themes.py 的 BUTTONS）。这里保留深色默认表的别名，
# 老调用方/探针读 _BUTTON_VARIANTS 仍然拿到深色那一套。
_BUTTON_VARIANTS = themes.BUTTONS[themes.DEFAULT_THEME]

# 当前进程生效的主题。AnimatedButton 的颜色是构造时抓的快照，切换主题后
# 新建的按钮要用新表，所以记在模块级状态里，由 apply_theme() 更新。
_current_theme = themes.DEFAULT_THEME


def current_theme():
    return _current_theme


def scaled_px(px, minimum=1):
    """按当前 UI 缩放倍率折算逻辑像素尺寸，保证缩放后下限不小于 minimum。"""
    return max(int(minimum), int(round(float(px) * _current_ui_scale)))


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
        from gui.modern import install_combo_animator, install_keyboard_focus_tracker
        install_combo_animator(app)
        install_keyboard_focus_tracker(app)
    return _current_theme


def button_spec(variant):
    """按当前主题取按钮配色；未知 variant 回退 default。"""
    table = themes.button_variants(_current_theme)
    return table.get(variant) or table["default"]

