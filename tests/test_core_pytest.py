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


def test_configsync_restore_does_not_overwrite_with_fresh_corrupt_backup(tmp_path, monkeypatch):
    from afk_core import config, configsync

    proj_dir = tmp_path / "proj"
    store_dir = tmp_path / "store"
    proj_dir.mkdir()
    store_dir.mkdir()
    (store_dir / "config.json").write_text('{"good": true}', encoding="utf-8")
    (proj_dir / "config.json").write_text("{corrupt", encoding="utf-8")

    spec = {"path": str(proj_dir), "config_dir": str(store_dir), "sync_files": [{"path": "config.json"}]}
    monkeypatch.setattr(config, "project_dir", lambda _s: proj_dir)
    monkeypatch.setattr(config, "config_dir_for", lambda _k, _s: store_dir)

    results = configsync.restore("Demo", spec)
    assert any("restored" in r for r in results)
    assert (proj_dir / "config.json").read_text(encoding="utf-8") == '{"good": true}'


def test_reinstall_rejects_unsupported_without_deleting_dir(tmp_path, monkeypatch):
    from afk_core import config

    proj_dir = tmp_path / "CustomUnsupported"
    proj_dir.mkdir()
    marker = proj_dir / "keep.txt"
    marker.write_text("precious", encoding="utf-8")
    spec = {"path": str(proj_dir)}
    monkeypatch.setattr(config, "project_dir", lambda _s: proj_dir)

    ok, msg = project_ops.reinstall_project("CustomUnsupported", spec=spec)
    assert ok is False
    assert "不支持" in msg
    assert marker.exists()


def test_idle_watcher_rearms_across_midnight(monkeypatch):
    from afk_core import idle as idle_mod

    monkeypatch.setattr(idle_mod, "idle_seconds", lambda: 9999.0)
    day = ["2026-12-04"]
    done = [True]
    triggered = []

    watcher = idle_mod.IdleWatcher(
        get_settings=lambda: {"idle": {"enabled": True, "threshold_min": 5, "cooldown_min": 10}},
        on_trigger=lambda sec: triggered.append(sec),
        is_done_today=lambda: done[0],
    )
    monkeypatch.setattr(watcher, "_today_str", lambda: day[0])

    watcher._tick()
    assert watcher._armed is False
    assert triggered == []

    # 跨天且仍持续空闲、今天尚未完成 -> 自动重新武装并触发
    day[0] = "2026-12-05"
    done[0] = False
    watcher._tick()
    assert len(triggered) == 1


def test_monitor_hang_seconds_uses_monotonic(monkeypatch):
    import time
    from afk_core import monitor

    now = [1000.0]
    monkeypatch.setattr(time, "monotonic", lambda: now[0])
    w = monitor.RunWatcher("Demo", "r1", {})
    now[0] = 1012.5
    assert abs(w.hang_seconds() - 12.5) < 1e-6


def test_patcher_revert_drops_uses_sha256(tmp_path):
    import importlib.util
    from pathlib import Path

    patcher_path = Path(__file__).resolve().parents[1] / "monitor_kit" / "patcher.py"
    s = importlib.util.spec_from_file_location("test_afk_patcher", patcher_path)
    mod = importlib.util.module_from_spec(s)
    s.loader.exec_module(mod)

    kit_dir = tmp_path / "kit"
    (kit_dir / "patches").mkdir(parents=True)
    (kit_dir / "patches" / "hook.py").write_text("# injected python hook\n", encoding="utf-8")
    proj_dir = tmp_path / "proj"
    proj_dir.mkdir()
    spec = {"drops": [{"src": "hook.py", "dst": "sub/hook.py"}]}

    res = []
    mod._apply_drops(proj_dir, spec, kit_dir, dry_run=False, results=res)
    assert (proj_dir / "sub" / "hook.py").exists()

    # 用户修改后不会被误删
    (proj_dir / "sub" / "hook.py").write_text("# user edited\n", encoding="utf-8")
    res_skip = []
    mod._revert_drops(proj_dir, spec, res_skip)
    assert ("sub/hook.py", "skip-foreign") in res_skip
    assert (proj_dir / "sub" / "hook.py").exists()

    # 还原为补丁原样后可正常卸载
    (proj_dir / "sub" / "hook.py").write_text("# injected python hook\n", encoding="utf-8")
    res_rm = []
    mod._revert_drops(proj_dir, spec, res_rm)
    assert ("sub/hook.py", "removed") in res_rm
    assert not (proj_dir / "sub" / "hook.py").exists()


def test_emulator_suppress_update_prompt_no_redundant_backup(tmp_path, monkeypatch):
    import json
    from afk_core import config
    from afk_core.emulator import MuMuController

    cfg_dir = tmp_path / "core_cfg"
    cfg_dir.mkdir()
    monkeypatch.setattr(config, "CORE_CONFIG_DIR", cfg_dir)

    updater_cfg = tmp_path / "nxupdater.json"
    updater_cfg.write_text(
        json.dumps({"nxupdater": {"version": {"reminder": "1.2.3", "force": "", "skip": ""}}}),
        encoding="utf-8",
    )
    settings = {
        "pre_run": {
            "emulator": {
                "suppress_prompt": True,
                "updater_config": str(updater_cfg),
            }
        }
    }
    ctrl = MuMuController(bus=None, settings=settings)
    assert ctrl.suppress_update_prompt() is True
    backups = list((cfg_dir / "backups" / "mumu").glob("*"))
    assert len(backups) == 1

    # 第二次调用无需改动，不应再次堆积备份
    assert ctrl.suppress_update_prompt() is False
    backups_after = list((cfg_dir / "backups" / "mumu").glob("*"))
    assert len(backups_after) == 1


def test_repair_clear_cache_reports_failure_when_dir_persists(tmp_path, monkeypatch):
    import shutil
    from afk_core import config
    from afk_core.repair import RepairEngine

    proj_dir = tmp_path / "proj"
    cache_dir = proj_dir / "cache"
    cache_dir.mkdir(parents=True)
    (cache_dir / "a.tmp").write_text("x", encoding="utf-8")

    monkeypatch.setattr(config, "registry", lambda: {"projects": {"Demo": {"path": str(proj_dir), "cache_dir": "cache"}}})
    monkeypatch.setattr(config, "project_dir", lambda _s: proj_dir)
    monkeypatch.setattr(config, "repair_rules", lambda: {"rules": []})
    monkeypatch.setattr(shutil, "rmtree", lambda p, onerror=None: None)

    eng = RepairEngine(bus=types.SimpleNamespace(emit=lambda *_a, **_k: None), settings={})
    ok, detail = eng._action_clear_cache("Demo", {}, None)
    assert ok is False
    assert "failed to clear" in detail
