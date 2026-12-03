"""实时日志 HTML 格式化工具（拆分自 gui/main.py）。

职责：
- 统一 HTML 转义与秒级时间戳格式化缓存；
- 为 error / warn 级别日志行渲染左侧 2px 语义边线标记，提升扫描效率。
"""

import time


def escape_html(text):
    return (
        str(text)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def format_log_html(project, level, message, project_color, level_colors, ts_str):
    """生成单行日志 HTML，对 error / warn 行添加左侧语义边线。"""
    lvl = str(level or "info").lower()
    if lvl == "error":
        message_color = level_colors["error"]
        accent_prefix = '<span style="color:{0};font-weight:700">▏</span>'.format(message_color)
    elif lvl == "warn":
        message_color = level_colors["warn"]
        accent_prefix = '<span style="color:{0};font-weight:700">▏</span>'.format(message_color)
    else:
        message_color = project_color
        accent_prefix = ""
    return (
        '{0}<span style="color:{1}">[{2}] [{3}]</span> '
        '<span style="color:{4}">{5}</span>'
    ).format(
        accent_prefix,
        project_color,
        ts_str,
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
