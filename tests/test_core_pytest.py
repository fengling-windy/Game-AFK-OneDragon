"""核心模块与新拆分组件的 pytest 单元测试套件。"""

import types

from afk_core import listval, numval, project_ops, report
from gui.log_formatter import TimestampFormatter, escape_html, format_log_html


def test_escape_html_and_semantic_accent():
    assert escape_html("<tag>&val") == "&lt;tag&gt;&amp;val"
    colors = {"error": "#ef4444", "warn": "#f59e0b"}

    info_html = format_log_html("core", "info", "ready", "#3b82f6", colors, "12:00:00")
    assert "▏" not in info_html
    assert "[12:00:00] [core]" in info_html

    warn_html = format_log_html("BAAH", "warn", "slow", "#22c55e", colors, "12:00:01")
    assert "▏" in warn_html
    assert "#f59e0b" in warn_html

    err_html = format_log_html("MaaEnd", "error", "boom <1>", "#f97316", colors, "12:00:02")
    assert "▏" in err_html
    assert "#ef4444" in err_html
    assert "boom &lt;1&gt;" in err_html


def test_timestamp_formatter_caches_same_second():
    fmt = TimestampFormatter()
    a = fmt.format(1700000000.1)
    b = fmt.format(1700000000.9)
    c = fmt.format(1700000001.2)
    assert a == b
    assert a != c


def test_listval_and_numval_basics():
    assert listval.as_str_list("a, b") == ["a, b"]
    assert listval.as_str_list(["a", None, " b "]) == ["a", "b"]
    assert numval.as_int("42", default=0) == 42
    assert numval.as_int("bad", default=7) == 7


def test_project_ops_is_link_safe(tmp_path):
    assert project_ops._is_link(tmp_path) is False


def test_report_sanitizes_bearer_and_webhooks():
    raw = "Authorization: Bearer secret_tok_123 https://user:pass@oapi.dingtalk.com/robot/send?access_token=abc123456"
    cleaned = report._sanitize_text(raw)
    assert "secret_tok_123" not in cleaned
    assert "pass@" not in cleaned
    assert "abc123456" not in cleaned


def test_process_cleanup_safe_helpers():
    from afk_core.process_cleanup import ProcessCleaner

    ProcessCleaner.kill_tree(None)
    dummy_run = types.SimpleNamespace(alive=False, process=None)
    assert ProcessCleaner.active_other_pids({"a": dummy_run}, exclude_run=None) == set()
    assert ProcessCleaner.window_titles_contain([]) is False


def test_themes_chain_states_includes_paused():
    from gui import themes

    for tname in ("dark", "light"):
        table = themes.chain_color_table(tname)
        assert "paused" in table and table["paused"].startswith("#")
