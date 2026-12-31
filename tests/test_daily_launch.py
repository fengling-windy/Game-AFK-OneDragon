import ast
import datetime
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml

from afk_core import config, daily_launch

REPO_ROOT = Path(__file__).resolve().parents[1]


class DailyLaunchConfigTest(unittest.TestCase):
    def test_defaults_are_false(self):
        self.assertFalse(config.DEFAULT_AUTOSTART_CHAIN_ON_LAUNCH)
        self.assertFalse(config.DEFAULT_AUTOSTART_FIRST_LAUNCH_DAILY)
        self.assertFalse(config.autostart_chain_on_launch_enabled({}))
        self.assertFalse(config.autostart_first_launch_daily_enabled({}))
        self.assertFalse(config.autostart_first_launch_daily_enabled({"gui": {}}))
        self.assertFalse(config.autostart_first_launch_daily_enabled({"gui": None}))

    def test_explicit_and_string_boolean_values(self):
        self.assertTrue(
            config.autostart_first_launch_daily_enabled(
                {"gui": {"autostart_chain_first_launch_daily": True}}
            )
        )
        self.assertFalse(
            config.autostart_first_launch_daily_enabled(
                {"gui": {"autostart_chain_first_launch_daily": False}}
            )
        )
        for truthy in ("true", "True", "1", "yes", "ON", 1):
            self.assertTrue(
                config.autostart_first_launch_daily_enabled(
                    {"gui": {"autostart_chain_first_launch_daily": truthy}}
                ),
                msg=f"expected True for {truthy!r}",
            )
        for falsy in ("false", "False", "0", "no", "off", "", 0, None):
            self.assertFalse(
                config.autostart_first_launch_daily_enabled(
                    {"gui": {"autostart_chain_first_launch_daily": falsy}}
                ),
                msg=f"expected False for {falsy!r}",
            )

    def test_malformed_gui_section_handled_safely(self):
        self.assertFalse(config.autostart_first_launch_daily_enabled({"gui": True}))
        self.assertFalse(config.autostart_first_launch_daily_enabled({"gui": ["bad"]}))
        self.assertFalse(config.autostart_first_launch_daily_enabled("not-a-dict"))

    def test_settings_yaml_backward_compatibility(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings_path = Path(tmp) / "settings.yaml"
            settings_path.write_text(
                yaml.safe_dump({"gui": {"theme": "dark", "autostart_chain_on_launch": False}}),
                encoding="utf-8",
            )
            with mock.patch.object(config, "SETTINGS_YAML", settings_path):
                config.invalidate_cache()
                loaded = config.settings()
                self.assertFalse(config.autostart_first_launch_daily_enabled(loaded))
                loaded.setdefault("gui", {})["autostart_chain_first_launch_daily"] = True
                config.save_yaml(settings_path, loaded)
                reloaded = config.settings()
                self.assertTrue(config.autostart_first_launch_daily_enabled(reloaded))
                config.invalidate_cache()


class DailyLaunchPersistenceTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.logs_dir = Path(self._tmp.name) / "logs"
        self._patcher = mock.patch.object(config, "LOGS_DIR", self.logs_dir)
        self._patcher.start()

    def tearDown(self):
        self._patcher.stop()
        self._tmp.cleanup()

    def test_missing_state_file_is_eligible_without_crashing(self):
        self.assertFalse(daily_launch.marker_path().exists())
        self.assertIsNone(daily_launch.load_record())
        self.assertFalse(daily_launch.triggered_today())
        self.assertTrue(daily_launch.should_trigger_today())
        info = daily_launch.status_info()
        self.assertFalse(info["triggered_today"])
        self.assertEqual(info["last_date"], "")

    def test_first_launch_same_day_repeat_and_next_day_rollover(self):
        day1_morning = datetime.datetime(2026, 12, 29, 8, 30, 0)
        day1_evening = datetime.datetime(2026, 12, 29, 21, 15, 0)
        day2_morning = datetime.datetime(2026, 12, 30, 0, 5, 0)

        self.assertTrue(daily_launch.should_trigger_today(when=day1_morning))
        self.assertTrue(daily_launch.claim_today(when=day1_morning, source="gui_startup"))
        self.assertTrue(daily_launch.marker_path().exists())

        # Same calendar day later launch must NOT trigger again
        self.assertTrue(daily_launch.triggered_today(when=day1_evening))
        self.assertFalse(daily_launch.should_trigger_today(when=day1_evening))
        self.assertFalse(daily_launch.claim_today(when=day1_evening, source="gui_startup"))

        # No leftover atomic .tmp files
        tmp_files = list(self.logs_dir.glob("*.tmp"))
        self.assertEqual(tmp_files, [])

        # Next calendar day triggers again and updates persisted date
        self.assertFalse(daily_launch.triggered_today(when=day2_morning))
        self.assertTrue(daily_launch.should_trigger_today(when=day2_morning))
        self.assertTrue(daily_launch.claim_today(when=day2_morning, source="gui_startup"))
        self.assertEqual(daily_launch.load_record()["date"], "2026-12-30")
        self.assertFalse(daily_launch.claim_today(when=day2_morning, source="gui_startup"))

    def test_clear_rearms_same_day(self):
        day1 = datetime.date(2026, 12, 29)
        self.assertTrue(daily_launch.claim_today(when=day1))
        self.assertFalse(daily_launch.should_trigger_today(when=day1))
        self.assertTrue(daily_launch.clear())
        self.assertFalse(daily_launch.marker_path().exists())
        self.assertTrue(daily_launch.should_trigger_today(when=day1))
        self.assertTrue(daily_launch.claim_today(when=day1))

    def test_corrupt_state_files_handled_safely_and_healed(self):
        day1 = datetime.date(2026, 12, 29)
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        path = daily_launch.marker_path()

        bad_payloads = [
            b"",
            b"{not valid json",
            b"[]",
            b'"2026-12-29"',
            b"null",
            b"12345",
            b'{"date": 20261229}',
            b'{"date": null}',
            b"\xff\xfe\xfd",
        ]
        for raw in bad_payloads:
            path.write_bytes(raw)
            self.assertFalse(
                daily_launch.triggered_today(when=day1),
                msg=f"corrupt payload {raw!r} should not match today",
            )
            self.assertTrue(daily_launch.should_trigger_today(when=day1))

        # Claiming overwrites the corrupt file with clean JSON
        self.assertTrue(daily_launch.claim_today(when=day1))
        parsed = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(parsed["date"], "2026-12-29")
        self.assertTrue(daily_launch.triggered_today(when=day1))

    def test_unreadable_and_unwritable_state_files_never_crash(self):
        day1 = datetime.date(2026, 12, 29)
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        daily_launch.marker_path().write_text('{"date": "2026-12-29"}', encoding="utf-8")

        with mock.patch.object(config, "read_text", side_effect=PermissionError("denied")):
            self.assertIsNone(daily_launch.load_record())
            self.assertFalse(daily_launch.triggered_today(when=day1))

        daily_launch.clear()
        with mock.patch.object(config, "write_text_atomic", side_effect=OSError("read-only")):
            self.assertIsNone(daily_launch.mark_triggered(when=day1))
            self.assertFalse(daily_launch.claim_today(when=day1))


class StartupAutorunDecisionAndExecutionTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.logs_dir = Path(self._tmp.name) / "logs"
        self._patcher = mock.patch.object(config, "LOGS_DIR", self.logs_dir)
        self._patcher.start()
        self.day1 = datetime.datetime(2026, 12, 29, 9, 0, 0)
        self.day1_later = datetime.datetime(2026, 12, 29, 15, 0, 0)
        self.day2 = datetime.datetime(2026, 12, 30, 9, 0, 0)

    def tearDown(self):
        self._patcher.stop()
        self._tmp.cleanup()

    def test_disabled_option_never_triggers_or_writes_marker(self):
        cfg = {"gui": {"autostart_chain_on_launch": False, "autostart_chain_first_launch_daily": False}}
        reason = daily_launch.decide_startup_autorun(cfg, cli_autorun=False, is_busy=False, when=self.day1)
        self.assertIsNone(reason)
        self.assertFalse(daily_launch.marker_path().exists())

    def test_off_on_first_launch_then_enabled_triggers_on_next_launch_same_day(self):
        cfg_off = {"gui": {"autostart_chain_first_launch_daily": False}}
        cfg_on = {"gui": {"autostart_chain_first_launch_daily": True}}

        # Launch 1 with option OFF -> does not trigger and does not consume today
        self.assertIsNone(daily_launch.decide_startup_autorun(cfg_off, when=self.day1))
        self.assertFalse(daily_launch.marker_path().exists())

        # Launch 2 same day after enabling -> triggers once
        reason2 = daily_launch.decide_startup_autorun(cfg_on, when=self.day1_later)
        self.assertEqual(reason2, "daily_first")
        calls = []
        started = daily_launch.execute_startup_autorun(
            reason2,
            start_chain=lambda: (calls.append("start"), True)[1],
            is_busy=lambda: False,
            get_settings=lambda: cfg_on,
            dry_run=False,
            when=self.day1_later,
        )
        self.assertTrue(started)
        self.assertEqual(len(calls), 1)

        # Launch 3 same day -> does NOT trigger again
        self.assertIsNone(daily_launch.decide_startup_autorun(cfg_on, when=self.day1_later))

        # Next day -> triggers again
        self.assertEqual(daily_launch.decide_startup_autorun(cfg_on, when=self.day2), "daily_first")

    def test_cli_autorun_and_always_on_take_precedence_without_double_start(self):
        cfg_daily = {"gui": {"autostart_chain_first_launch_daily": True}}
        self.assertEqual(
            daily_launch.decide_startup_autorun(cfg_daily, cli_autorun=True, when=self.day1),
            "cli",
        )
        calls = []
        self.assertTrue(
            daily_launch.execute_startup_autorun(
                "cli",
                start_chain=lambda: (calls.append("cli"), True)[1],
                is_busy=lambda: False,
                get_settings=lambda: cfg_daily,
                dry_run=False,
                when=self.day1,
            )
        )
        self.assertEqual(calls, ["cli"])
        self.assertFalse(daily_launch.marker_path().exists())

        cfg_both = {
            "gui": {
                "autostart_chain_on_launch": True,
                "autostart_chain_first_launch_daily": True,
            }
        }
        self.assertEqual(
            daily_launch.decide_startup_autorun(cfg_both, cli_autorun=False, when=self.day1),
            "always",
        )

    def test_busy_quitting_and_disabled_during_delay_guards(self):
        cfg_on = {"gui": {"autostart_chain_first_launch_daily": True}}
        cfg_off = {"gui": {"autostart_chain_first_launch_daily": False}}

        # Busy at decision time
        self.assertIsNone(daily_launch.decide_startup_autorun(cfg_on, is_busy=True, when=self.day1))

        # Busy when delayed callback fires
        calls = []
        self.assertFalse(
            daily_launch.execute_startup_autorun(
                "daily_first",
                start_chain=lambda: (calls.append("start"), True)[1],
                is_busy=lambda: True,
                get_settings=lambda: cfg_on,
                dry_run=False,
                when=self.day1,
            )
        )
        self.assertEqual(calls, [])
        self.assertFalse(daily_launch.triggered_today(when=self.day1))

        # Quitting when delayed callback fires
        self.assertFalse(
            daily_launch.execute_startup_autorun(
                "daily_first",
                start_chain=lambda: (calls.append("start"), True)[1],
                is_busy=lambda: False,
                is_quitting=lambda: True,
                get_settings=lambda: cfg_on,
                dry_run=False,
                when=self.day1,
            )
        )
        self.assertEqual(calls, [])
        self.assertFalse(daily_launch.triggered_today(when=self.day1))

        # Option turned off during 2s delay
        self.assertFalse(
            daily_launch.execute_startup_autorun(
                "daily_first",
                start_chain=lambda: (calls.append("start"), True)[1],
                is_busy=lambda: False,
                get_settings=lambda: cfg_off,
                dry_run=False,
                when=self.day1,
            )
        )
        self.assertEqual(calls, [])
        self.assertFalse(daily_launch.triggered_today(when=self.day1))

    def test_dry_run_does_not_consume_daily_marker(self):
        cfg_on = {"gui": {"autostart_chain_first_launch_daily": True}}
        calls = []
        started = daily_launch.execute_startup_autorun(
            "daily_first",
            start_chain=lambda: (calls.append("dry"), True)[1],
            is_busy=lambda: False,
            get_settings=lambda: cfg_on,
            dry_run=True,
            when=self.day1,
        )
        self.assertTrue(started)
        self.assertEqual(calls, ["dry"])
        self.assertFalse(daily_launch.triggered_today(when=self.day1))

    def test_failed_start_chain_rolls_back_marker(self):
        cfg_on = {"gui": {"autostart_chain_first_launch_daily": True}}
        yesterday = datetime.datetime(2026, 12, 28, 9, 0, 0)
        daily_launch.mark_triggered(when=yesterday, source="gui_startup")

        # start_chain returns False -> previous day record restored
        started = daily_launch.execute_startup_autorun(
            "daily_first",
            start_chain=lambda: False,
            is_busy=lambda: False,
            get_settings=lambda: cfg_on,
            dry_run=False,
            when=self.day1,
        )
        self.assertFalse(started)
        self.assertFalse(daily_launch.triggered_today(when=self.day1))
        self.assertEqual(daily_launch.load_record()["date"], "2026-12-28")

        # start_chain raises -> previous day record restored
        def boom():
            raise RuntimeError("chain failed")

        with self.assertRaises(RuntimeError):
            daily_launch.execute_startup_autorun(
                "daily_first",
                start_chain=boom,
                is_busy=lambda: False,
                get_settings=lambda: cfg_on,
                dry_run=False,
                when=self.day1,
            )
        self.assertFalse(daily_launch.triggered_today(when=self.day1))
        self.assertEqual(daily_launch.load_record()["date"], "2026-12-28")

    def test_second_concurrent_instance_skips_when_already_claimed(self):
        cfg_on = {"gui": {"autostart_chain_first_launch_daily": True}}
        # Simulate another instance claiming today during the 2s delay
        self.assertTrue(daily_launch.claim_today(when=self.day1))
        calls = []
        started = daily_launch.execute_startup_autorun(
            "daily_first",
            start_chain=lambda: (calls.append("start"), True)[1],
            is_busy=lambda: False,
            get_settings=lambda: cfg_on,
            dry_run=False,
            when=self.day1,
        )
        self.assertFalse(started)
        self.assertEqual(calls, [])


class GuiAndPackagingWiringTest(unittest.TestCase):
    def test_settings_page_wires_daily_first_launch_option(self):
        src = (REPO_ROOT / "gui" / "settings_page.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        methods = {
            node.name
            for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef)
        }
        self.assertIn("refresh_daily_launch_status", methods)
        self.assertIn("_clear_daily_launch", methods)
        self.assertIn("autostart_chain_first_launch_daily", src)
        self.assertIn("autostart_daily_first_check", src)

    def test_main_window_wires_startup_autorun_and_qtimer_receiver(self):
        src = (REPO_ROOT / "gui" / "main.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        methods = {
            node.name
            for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef)
        }
        self.assertIn("_schedule_startup_autorun", methods)
        self.assertIn("_execute_startup_autorun", methods)
        self.assertIn("QTimer.singleShot(2000, self,", src)
        self.assertIn("daily_launch.decide_startup_autorun", src)
        self.assertIn("daily_launch.execute_startup_autorun", src)

    def test_pyinstaller_spec_includes_daily_launch_module(self):
        spec_src = (REPO_ROOT / "packaging" / "Game-AFK-OneDragon.spec").read_text(encoding="utf-8")
        self.assertIn('"afk_core.daily_launch"', spec_src)

    def test_frozen_main_does_not_prepend_root_to_sys_path(self):
        src = (REPO_ROOT / "gui" / "main.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        matched = False
        for node in tree.body:
            if not isinstance(node, ast.If):
                continue
            body_src = ast.get_source_segment(src, node) or ""
            if "sys.path.insert(0, str(ROOT))" in body_src:
                test_src = ast.get_source_segment(src, node.test) or ""
                self.assertIn('not getattr(sys, "frozen", False)', test_src)
                matched = True
                break
        self.assertTrue(matched, "expected guarded sys.path.insert(0, str(ROOT)) in gui/main.py")


if __name__ == "__main__":
    unittest.main()
