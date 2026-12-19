"""实时日志 HTML 格式化工具（拆分自 gui/main.py）。

职责：
- 统一 HTML 转义与秒级时间戳格式化缓存；
- 为 error / warn 级别日志行渲染左侧 2px 语义边线标记，提升扫描效率。
"""

import html
import re
import time

_SAFE_COLOR_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")


def _safe_color(color, fallback="#94a3b8"):
    text = str(color or "").strip()
    return text if _SAFE_COLOR_RE.match(text) else fallback


def escape_html(text):
    return html.escape(str(text), quote=True)


def format_log_html(project, level, message, project_color, level_colors, ts_str):
    """生成单行日志 HTML，对 error / warn 行添加左侧语义边线。"""
    p_col = _safe_color(project_color)
    lvl = str(level or "info").lower()
    if lvl == "error":
        message_color = _safe_color(level_colors.get("error"), "#ef4444")
        accent_prefix = '<span style="color:{0};font-weight:700">▏</span>'.format(message_color)
    elif lvl == "warn":
        message_color = _safe_color(level_colors.get("warn"), "#f59e0b")
        accent_prefix = '<span style="color:{0};font-weight:700">▏</span>'.format(message_color)
    else:
        message_color = p_col
        accent_prefix = ""
    return (
        '{0}<span style="color:{1}">[{2}] [{3}]</span> '
        '<span style="color:{4}">{5}</span>'
    ).format(
        accent_prefix,
        p_col,
        escape_html(ts_str),
        escape_html(project),
        message_color,
        escape_html(message),
    )


class TimestampFormatter:
    """秒级时间戳缓存器：同一秒内的高频日志复用格式化字符串。"""

    def __init__(self):
        self._sec = -1
        self._text = ""

    def format(self, ts=None):
        raw = time.time() if ts is None else float(ts)
        sec = int(raw)
        if sec != self._sec:
            self._sec = sec
            self._text = time.strftime("%H:%M:%S", time.localtime(sec))
        return self._text
