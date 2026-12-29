import os
import stat
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

import yaml

from afk_core import config, configsync, monitor, project_ops, supervisor
from afk_core.chain_planner import ProjectRun
from afk_core.events import EventBus


class _IsolatedEnvMixin:
    """将 config 路径隔离到临时目录，确保测试不触碰真实 logs/ 或 configs/。"""

    def _enter_temp_env(self):
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        logs = root / "logs"
        proj_logs = logs / "projects"
        core_cfg = root / "configs" / "core"
        proj_logs.mkdir(parents=True, exist_ok=True)
        core_cfg.mkdir(parents=True, exist_ok=True)
        self._patches = [
            mock.patch.object(config, "ROOT", root),
            mock.patch.object(config, "CORE_CONFIG_DIR", core_cfg),
            mock.patch.object(config, "LOGS_DIR", logs),
            mock.patch.object(config, "PROJECT_LOGS", proj_logs),
            mock.patch.object(config, "REPORTS_DIR", logs / "reports"),
            mock.patch.object(config, "STATE_FILE", logs / "state.json"),
            mock.patch.object(config, "EVENTS_FILE", logs / "events.jsonl"),
            mock.patch.object(config, "ERROR_INDEX", logs / "errors.jsonl"),
            mock.patch.object(config, "DURATIONS_FILE", logs / "durations.jsonl"),
            mock.patch.object(config, "SETTINGS_YAML", core_cfg / "settings.yaml"),
            mock.patch.object(config, "PROJECTS_YAML", core_cfg / "afk_projects.yaml"),
        ]
        for p in self._patches:
            p.start()
        config.invalidate_cache()
        config._YAML_PARSE_ERRORS.clear()
        return root

    def _exit_temp_env(self):
        for p in reversed(getattr(self, "_patches", ())):
            p.stop()
        config.invalidate_cache()
        config._YAML_PARSE_ERRORS.clear()
        tmp = getattr(self, "_tmp", None)
        if tmp is not None:
            tmp.cleanup()


class JunctionSafetyC1Test(_IsolatedEnvMixin, unittest.TestCase):
    def setUp(self):
        self.root = self._enter_temp_env()

    def tearDown(self):
        self._exit_temp_env()

    def test_is_link_falls_back_to_reparse_point_on_py311(self):
        target = self.root / "fake_junction"
        target.mkdir()

        mount_stat = types.SimpleNamespace(
            st_mode=stat.S_IFDIR,
            st_reparse_tag=0xA0000003,  # IO_REPARSE_TAG_MOUNT_POINT
            st_file_attributes=0x0400,
        )
        attr_only_stat = types.SimpleNamespace(
            st_mode=stat.S_IFDIR,
            st_file_attributes=getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400),
        )
        cloud_stat = types.SimpleNamespace(
            st_mode=stat.S_IFDIR,
            st_reparse_tag=0x9000001A,  # OneDrive cloud placeholder
            st_file_attributes=0x0400,
        )
        normal_stat = types.SimpleNamespace(
            st_mode=stat.S_IFDIR,
            st_reparse_tag=0,
            st_file_attributes=0x10,
        )

        with mock.patch.object(os.path, "isjunction", None, create=True):
            with mock.patch.object(os, "lstat", return_value=mount_stat):
                self.assertTrue(configsync._is_link(target))
            with mock.patch.object(os, "lstat", return_value=attr_only_stat):
                self.assertTrue(configsync._is_link(target))
            with mock.patch.object(os, "lstat", return_value=cloud_stat):
                self.assertFalse(configsync._is_link(target))
            with mock.patch.object(os, "lstat", return_value=normal_stat):
                self.assertFalse(configsync._is_link(target))
            with mock.patch.object(os, "lstat", side_effect=OSError("access denied")):
                self.assertFalse(configsync._is_link(target))

    def test_safe_remove_project_dir_preserves_configs_via_legacy_links(self):
        # 模拟项目目录中存在不在 spec["links"] 里的历史联接/符号链接（如 M7A 旧版 config/settings）
        cfg_dir = self.root / "configs" / "DemoProj"
        cfg_dir.mkdir(parents=True)
        sentinel = cfg_dir / "user_secret.yaml"
        sentinel.write_text("keep: true\n", encoding="utf-8")

        proj_dir = self.root / "DemoProj"
        (proj_dir / "nested").mkdir(parents=True)
        (proj_dir / "main.py").write_text("print('hi')\n", encoding="utf-8")
        legacy_link = proj_dir / "legacy_config"
        nested_link = proj_dir / "nested" / "sub_cfg"
        os.symlink(cfg_dir, legacy_link, target_is_directory=True)
        os.symlink(cfg_dir, nested_link, target_is_directory=True)

        ok = project_ops.safe_remove_project_dir(proj_dir, spec={"links": []}, key="DemoProj")
        self.assertTrue(ok)
        self.assertFalse(proj_dir.exists())
        self.assertTrue(sentinel.is_file())
        self.assertEqual(sentinel.read_text(encoding="utf-8"), "keep: true\n")

    def test_safe_remove_project_dir_aborts_if_link_unlink_fails(self):
        cfg_dir = self.root / "configs" / "DemoProj"
        cfg_dir.mkdir(parents=True)
        sentinel = cfg_dir / "config.yaml"
        sentinel.write_text("safe: 1\n", encoding="utf-8")

        proj_dir = self.root / "DemoProj"
        proj_dir.mkdir()
        link = proj_dir / "config"
        os.symlink(cfg_dir, link, target_is_directory=True)

        with (
            mock.patch.object(configsync, "_unlink_link_entry", return_value=False),
            mock.patch("shutil.rmtree") as mock_rmtree,
        ):
            ok = project_ops.safe_remove_project_dir(proj_dir, spec={"links": []}, key="DemoProj")
            self.assertFalse(ok)
            mock_rmtree.assert_not_called()
        self.assertTrue(sentinel.is_file())


class ConfigCacheH2Test(_IsolatedEnvMixin, unittest.TestCase):
    def setUp(self):
        self.root = self._enter_temp_env()

    def tearDown(self):
        self._exit_temp_env()

    def test_transient_load_error_is_not_cached_and_recovers(self):
        config.SETTINGS_YAML.write_text(yaml.safe_dump({"gui": {"theme": "dark"}}), encoding="utf-8")
        config.invalidate_cache()

        real_open = open
        calls = {"n": 0}

        def flaky_open(path, *args, **kwargs):
            if Path(path) == config.SETTINGS_YAML and calls["n"] < 12:
                calls["n"] += 1
                raise PermissionError("transient lock")
            return real_open(path, *args, **kwargs)

        with (
            mock.patch("builtins.open", side_effect=flaky_open),
            mock.patch("afk_core.config.time.sleep"),
        ):
            first = config.settings()
        self.assertEqual(first, {})
        self.assertTrue(config.yaml_has_parse_error(config.SETTINGS_YAML))

        # 锁释放后（文件 mtime/size 未变），再次读取必须重新读盘并恢复正常配置且解除 save_yaml 限制
        second = config.settings()
        self.assertEqual(second.get("gui", {}).get("theme"), "dark")
        self.assertFalse(config.yaml_has_parse_error(config.SETTINGS_YAML))
        config.save_yaml(config.SETTINGS_YAML, second)

    def test_stale_inflight_read_does_not_overwrite_cache_after_invalidation(self):
        config.SETTINGS_YAML.write_text(yaml.safe_dump({"gui": {"theme": "old"}}), encoding="utf-8")
        config.invalidate_cache()

        started = threading.Event()
        release = threading.Event()
        real_load = config._load_settings
        first_call = {"done": False}

        def slow_first_load():
            if not first_call["done"]:
                first_call["done"] = True
                data = real_load()
                started.set()
                release.wait(timeout=5.0)
                return data
            return real_load()

        out = {}

        def reader():
            out["stale"] = config.settings()

        with mock.patch.object(config, "_load_settings", side_effect=slow_first_load):
            t = threading.Thread(target=reader)
            t.start()
            self.assertTrue(started.wait(timeout=5.0))
            # 模拟同一 mtime 刻度 + 相同字节长度的写入（"old" -> "new"）
            st_before = os.stat(config.SETTINGS_YAML)
            config.SETTINGS_YAML.write_text(yaml.safe_dump({"gui": {"theme": "new"}}), encoding="utf-8")
            os.utime(config.SETTINGS_YAML, ns=(st_before.st_atime_ns, st_before.st_mtime_ns))
            config.invalidate_cache()
            release.set()
            t.join(timeout=5.0)

        self.assertEqual(out["stale"]["gui"]["theme"], "old")
        # 缓存不能被过期的 "old" 污染
        fresh = config.settings()
        self.assertEqual(fresh["gui"]["theme"], "new")


class SupervisorCoreFixesTest(_IsolatedEnvMixin, unittest.TestCase):
    def setUp(self):
        self.root = self._enter_temp_env()
        self.proj_dir = self.root / "Demo"
        self.proj_dir.mkdir(parents=True)
        self.bus = EventBus()

    def tearDown(self):
        self.bus.close_handles()
        self._exit_temp_env()

    def _make_supervisor(self, projects=None, settings=None, groups=None):
        reg = {
            "projects": projects or {},
            "groups": groups or [],
            "reserved": [],
        }
        cfg = settings if settings is not None else {
            "pre_run": {"enabled": False, "emulator": {"manage": True, "vmindex": 0, "close_after_run": True}},
            "chain": {"skip_completed_today": False, "retry_failed_at_end": False},
        }
        config.save_yaml(config.PROJECTS_YAML, reg)
        config.save_yaml(config.SETTINGS_YAML, cfg)
        return supervisor.Supervisor(self.bus, settings=cfg)

    def test_h1_start_project_blocks_duplicate_launch_during_pending(self):
        spec = {
            "enabled": True,
            "launch_type": "python",
            "path": str(self.proj_dir),
            "python": sys.executable,
            "args": ["-c", "print('ok')"],
            "manage_emulator": True,
        }
        sup = self._make_supervisor(projects={"Demo": spec})
        entered_emu = threading.Event()
        allow_emu = threading.Event()
        popen_calls = []

        class SlowEmu:
            def __init__(self, bus, settings):
                pass

            def ensure_running(self):
                entered_emu.set()
                allow_emu.wait(timeout=5.0)
                return {
                    "started": False,
                    "ready": True,
                    "adb_ok": True,
                    "main_started": False,
                    "launch_requested": False,
                }

        class DummyProc:
            pid = os.getpid()

            def poll(self):
                return 0

            def wait(self, timeout=None):
                return 0

        def fake_popen(*args, **kwargs):
            popen_calls.append(args)
            return DummyProc()

        first_holder = {}

        def first_start():
            first_holder["run"] = sup.start_project("Demo")

        with mock.patch("afk_core.emulator.MuMuController", SlowEmu), mock.patch.object(
            supervisor, "proc_popen", side_effect=fake_popen
        ), mock.patch.object(sup, "_supervise"):
            t = threading.Thread(target=first_start)
            t.start()
            self.assertTrue(entered_emu.wait(timeout=5.0))
            # 此时第一个 run 仍处于 pending 且 process is None
            second_run = sup.start_project("Demo")
            self.assertIs(second_run, sup.runs["Demo"])
            self.assertEqual(second_run.status, "pending")
            allow_emu.set()
            t.join(timeout=5.0)

        self.assertIs(first_holder["run"], second_run)
        self.assertEqual(len(popen_calls), 1)

    def test_h1_in_process_retry_not_blocked_when_finished_at_set(self):
        spec = {
            "enabled": True,
            "launch_type": "python",
            "path": str(self.proj_dir),
            "python": sys.executable,
            "args": ["-c", "print('ok')"],
        }
        sup = self._make_supervisor(projects={"Demo": spec})
        old_run = ProjectRun("Demo", spec, attempt=1)
        old_run.status = "failed"
        old_run.finished_at = time.time()
        # 模拟进程内重试窗口：finished_at 已设，但 finished_event 尚未置位
        sup.runs["Demo"] = old_run

        class DummyProc:
            pid = os.getpid()

            def poll(self):
                return 0

            def wait(self, timeout=None):
                return 0

        with mock.patch.object(supervisor, "proc_popen", return_value=DummyProc()), mock.patch.object(
            sup, "_supervise"
        ):
            new_run = sup.start_project("Demo", attempt=2)
        self.assertIsNotNone(new_run)
        self.assertIsNot(new_run, old_run)
        self.assertEqual(new_run.attempt, 2)

    def test_h3_pause_resume_waits_for_dying_supervise_before_relaunch(self):
        spec = {
            "enabled": True,
            "launch_type": "python",
            "path": str(self.proj_dir),
            "python": sys.executable,
            "args": ["-c", "print('ok')"],
        }
        sup = self._make_supervisor(
            projects={"Demo": spec},
            groups=[{"id": "g1", "members": ["Demo"], "parallel": False}],
        )
        timeline = []
        first_run_started = threading.Event()
        allow_first_settle = threading.Event()
        second_run_started = threading.Event()
        launch_count = {"n": 0}

        def fake_start_project(key, attempt=1, task_entry=None, from_chain=False):
            launch_count["n"] += 1
            n = launch_count["n"]
            run = ProjectRun(key, spec, attempt=attempt)
            sup.runs[key] = run
            if n == 1:
                timeline.append("launch-1")
                first_run_started.set()

                def _slow_cleanup():
                    allow_first_settle.wait(timeout=5.0)
                    run.status = "stopped"
                    run.finished_at = time.time()
                    timeline.append("settled-1")
                    run.finished_event.set()

                threading.Thread(target=_slow_cleanup, daemon=True).start()
                return run
            timeline.append("launch-2")
            run.status = "success"
            run.finished_at = time.time()
            run.finished_event.set()
            second_run_started.set()
            return run

        done = threading.Event()
        with mock.patch.object(sup, "start_project", side_effect=fake_start_project):
            sup.run_chain(on_finish=lambda _s: done.set())
            self.assertTrue(first_run_started.wait(timeout=5.0))
            sup.pause_chain()
            # 立即恢复：此时第一次运行尚未收尾（finished_event 未置位）
            sup.resume_chain()
            time.sleep(0.25)
            # 在第一次收尾完成前，绝不能启动第二次运行
            self.assertFalse(second_run_started.is_set())
            allow_first_settle.set()
            self.assertTrue(done.wait(timeout=5.0))

        self.assertEqual(timeline, ["launch-1", "settled-1", "launch-2"])
        self.assertEqual(sup.chain_status, "success")

    def test_h3_wait_runs_settled_unblocks_on_stop_all(self):
        sup = self._make_supervisor()
        stuck = ProjectRun("Demo", {}, attempt=1)
        sup.runs["Demo"] = stuck

        def _stop_soon():
            time.sleep(0.15)
            sup._chain_stop.set()

        threading.Thread(target=_stop_soon, daemon=True).start()
        t0 = time.monotonic()
        settled = sup._wait_runs_settled(["Demo"], timeout=30.0)
        elapsed = time.monotonic() - t0
        self.assertFalse(settled)
        self.assertLess(elapsed, 2.0)

    def test_h4_rotating_log_file_read_from_start_during_live_run(self):
        log_dir = self.proj_dir / "logs"
        log_dir.mkdir(parents=True)
        old_log = log_dir / "app_20261228.log"
        old_log.write_text("OLD_FINISH_MARKER\n", encoding="utf-8")
        # 让旧文件 mtime 早于后续新文件
        os.utime(old_log, (1700000000, 1700000000))

        spec = {
            "enabled": True,
            "launch_type": "python",
            "path": str(self.proj_dir),
            "log_files": ["logs/app_*.log"],
            "finish_patterns": ["NEW_FINISH_MARKER"],
            "error_patterns": ["OLD_FINISH_MARKER"],
            "require_finish": True,
        }
        sup = self._make_supervisor(projects={"Demo": spec})
        run = ProjectRun("Demo", spec, attempt=1)
        run.started_at = time.time()

        class FakeProc:
            def __init__(self):
                self.pid = os.getpid()
                self._alive = True

            def poll(self):
                return None if self._alive else 0

            def wait(self, timeout=None):
                return 0

        proc = FakeProc()
        run.process = proc
        watcher = monitor.RunWatcher("Demo", run.run_id, spec)

        # 缩短测试等待：直接将时间推进测试 live probe 分支
        orig_mono = time.monotonic
        offset = {"sec": 0.0}

        def fast_mono():
            return orig_mono() + offset["sec"]

        def _drive():
            time.sleep(0.2)
            new_log = log_dir / "app_20261229.log"
            new_log.write_text("early line\nNEW_FINISH_MARKER\n", encoding="utf-8")
            # 跨过 4s 探测节流窗口，触发进程存活期间的 live probe（create_from_start=False）
            offset["sec"] = 10.0
            time.sleep(1.3)
            proc._alive = False

        threading.Thread(target=_drive, daemon=True).start()
        with mock.patch("afk_core.supervisor.time.monotonic", side_effect=fast_mono):
            sup._supervise(run, watcher)

        self.assertTrue(watcher.finish_hit)
        self.assertEqual(watcher.error_messages, [])
        self.assertEqual(run.status, "success")

    def test_h5_parallel_emulator_tasks_serialized_and_non_emu_stays_parallel(self):
        projects = {
            "BAAH1": {"enabled": True, "path": str(self.proj_dir), "manage_emulator": True},
            "BAAH2": {"enabled": True, "path": str(self.proj_dir), "manage_emulator": True},
            "M7A": {"enabled": True, "path": str(self.proj_dir), "manage_emulator": False},
        }
        sup = self._make_supervisor(projects=projects)
        waves = sup._split_conflict_free_waves(["BAAH1", "M7A", "BAAH2"])
        self.assertEqual(waves, [["BAAH1", "M7A"], ["BAAH2"]])

    def test_h5_supervise_skips_emulator_stop_and_transfers_ownership_when_other_active(self):
        spec_a = {"enabled": True, "path": str(self.proj_dir), "manage_emulator": True}
        spec_b = {"enabled": True, "path": str(self.proj_dir), "manage_emulator": True}
        sup = self._make_supervisor(projects={"A": spec_a, "B": spec_b})

        run_a = ProjectRun("A", spec_a, attempt=1)
        run_a.managed_emulator = True
        run_a.managed_main = True
        run_a.started_at = time.time()

        run_b = ProjectRun("B", spec_b, attempt=1)
        run_b.status = "running"
        run_b.managed_emulator = False
        run_b.managed_main = False

        class DoneProc:
            pid = os.getpid()

            def poll(self):
                return 0

            def wait(self, timeout=None):
                return 0

        run_a.process = DoneProc()
        sup.runs["A"] = run_a
        sup.runs["B"] = run_b

        stop_calls = []

        class SpyEmu:
            def __init__(self, bus, settings):
                pass

            def stop(self, close_main=None):
                stop_calls.append(close_main)
                return True

        watcher = monitor.RunWatcher("A", run_a.run_id, spec_a)
        with mock.patch("afk_core.emulator.MuMuController", SpyEmu):
            sup._supervise(run_a, watcher)

        # B 仍在活跃：不应停掉模拟器，且应把托管权移交给 B
        self.assertEqual(stop_calls, [])
        self.assertTrue(run_b.managed_emulator)
        self.assertTrue(run_b.managed_main)

        # B 结束时没有其他活跃模拟器任务：必须正常关闭模拟器并附带 close_main=True
        run_b.process = DoneProc()
        run_b.started_at = time.time()
        watcher_b = monitor.RunWatcher("B", run_b.run_id, spec_b)
        with mock.patch("afk_core.emulator.MuMuController", SpyEmu):
            sup._supervise(run_b, watcher_b)
        self.assertEqual(stop_calls, [True])

    def test_h5_abandon_emulator_on_popen_failure_and_post_popen_cancel(self):
        spec = {
            "enabled": True,
            "launch_type": "python",
            "path": str(self.proj_dir),
            "python": sys.executable,
            "args": ["-c", "print('ok')"],
            "manage_emulator": True,
        }
        sup = self._make_supervisor(projects={"Demo": spec})
        stop_calls = []

        class SpyEmu:
            def __init__(self, bus, settings):
                pass

            def ensure_running(self):
                return {
                    "started": True,
                    "ready": True,
                    "adb_ok": True,
                    "main_started": True,
                    "launch_requested": True,
                }

            def stop(self, close_main=None):
                stop_calls.append(close_main)
                return True

        # 场景 1：proc_popen 抛出异常 -> 必须清理刚拉起的模拟器
        with mock.patch("afk_core.emulator.MuMuController", SpyEmu), mock.patch.object(
            supervisor, "proc_popen", side_effect=OSError("spawn failed")
        ):
            run1 = sup.start_project("Demo")
        self.assertEqual(run1.status, "failed")
        self.assertTrue(run1.finished_event.is_set())
        self.assertEqual(stop_calls, [True])

        # 场景 2：proc_popen 刚返回后即收到停止信号 -> 杀进程并清理模拟器
        stop_calls.clear()

        class DummyProc:
            pid = os.getpid()

            def poll(self):
                return None

        def popen_then_stop(*args, **kwargs):
            sup.runs["Demo"].stopped = True
            return DummyProc()

        with mock.patch("afk_core.emulator.MuMuController", SpyEmu), mock.patch.object(
            supervisor, "proc_popen", side_effect=popen_then_stop
        ), mock.patch.object(sup, "kill_tree") as mock_kill:
            run2 = sup.start_project("Demo")
        self.assertEqual(run2.status, "stopped")
        self.assertTrue(run2.finished_event.is_set())
        mock_kill.assert_called_once()
        self.assertEqual(stop_calls, [True])


if __name__ == "__main__":
    unittest.main()
