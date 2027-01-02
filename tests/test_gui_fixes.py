"""Unit tests for GUI bug fixes (C2, H6, H7, H8, H9, H10).

Designed to run in headless environments without PySide6 installed by providing
lightweight Qt stub modules in an isolated import context.
"""

import ast
import importlib
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from typing import ClassVar
from unittest import mock

import yaml

from afk_core import config, emulator

REPO_ROOT = Path(__file__).resolve().parents[1]


class _FakeSignal:
    def __init__(self, *args):
        self._name = None

    def __set_name__(self, owner, name):
        self._name = name

    def __get__(self, obj, owner=None):
        if obj is None:
            return self
        store = obj.__dict__.setdefault("_fake_signals", {})
        bound = store.get(self._name)
        if bound is None:
            bound = _BoundFakeSignal()
            store[self._name] = bound
        return bound


class _BoundFakeSignal:
    def __init__(self):
        self.slots = []
        self.emitted = []

    def connect(self, fn):
        self.slots.append(fn)

    def emit(self, *args):
        self.emitted.append(args)
        for fn in list(self.slots):
            fn(*args)


class _DummyQtMeta(type):
    def __getattr__(cls, name):
        return name


class _DummyQtBase(metaclass=_DummyQtMeta):
    def __init__(self, *args, **kwargs):
        pass

    def __getattr__(self, name):
        return lambda *a, **k: None


def _make_qt_stub_modules():
    """Create minimal PySide6 stub modules sufficient to import gui/* in WSL."""

    class _QMessageBox(_DummyQtBase):
        Yes = 1
        No = 0
        Question = 2
        Warning = 3
        Critical = 4
        Information = 5
        AcceptRole = 6
        DestructiveRole = 7
        RejectRole = 8
        warnings: ClassVar[list] = []
        criticals: ClassVar[list] = []
        questions_return = Yes

        @classmethod
        def reset(cls):
            cls.warnings = []
            cls.criticals = []
            cls.questions_return = cls.Yes

        @classmethod
        def warning(cls, parent, title, text, *args):
            cls.warnings.append((title, text))
            return cls.Yes

        @classmethod
        def critical(cls, parent, title, text, *args):
            cls.criticals.append((title, text))
            return cls.Yes

        @classmethod
        def question(cls, parent, title, text, *args):
            return cls.questions_return

        def exec(self):
            return self.Yes

    class _QDesktopServices:
        opened_urls: ClassVar[list] = []
        return_value = True

        @classmethod
        def reset(cls):
            cls.opened_urls = []
            cls.return_value = True

        @classmethod
        def openUrl(cls, url):
            cls.opened_urls.append(url)
            return cls.return_value

    class _QUrl:
        def __init__(self, value=""):
            self.value = str(value)

        @classmethod
        def fromLocalFile(cls, path):
            return cls("file://" + str(path))

    class _QApplication(_DummyQtBase):
        quit_calls = 0

        @classmethod
        def reset(cls):
            cls.quit_calls = 0

        @classmethod
        def quit(cls):
            cls.quit_calls += 1

        @classmethod
        def instance(cls):
            return None

    def _qt_module(mod_name, overrides=None):
        mod = types.ModuleType(mod_name)
        overrides = dict(overrides or {})

        def __getattr__(name):
            if name in overrides:
                return overrides[name]
            cls = type(name, (_DummyQtBase,), {})
            setattr(mod, name, cls)
            return cls

        for k, v in overrides.items():
            setattr(mod, k, v)
        mod.__getattr__ = __getattr__
        return mod

    pyside6 = types.ModuleType("PySide6")
    qt_core = _qt_module(
        "PySide6.QtCore",
        {
            "Signal": _FakeSignal,
            "QUrl": _QUrl,
            "qVersion": lambda: "6.0.0-stub",
        },
    )
    qt_gui = _qt_module(
        "PySide6.QtGui",
        {
            "QDesktopServices": _QDesktopServices,
        },
    )
    qt_widgets = _qt_module(
        "PySide6.QtWidgets",
        {
            "QMessageBox": _QMessageBox,
            "QApplication": _QApplication,
        },
    )
    pyside6.QtCore = qt_core
    pyside6.QtGui = qt_gui
    pyside6.QtWidgets = qt_widgets
    return {
        "PySide6": pyside6,
        "PySide6.QtCore": qt_core,
        "PySide6.QtGui": qt_gui,
        "PySide6.QtWidgets": qt_widgets,
    }


def _import_gui_modules():
    """Import owned GUI modules using PySide6 stubs (or real PySide6 if absent)."""
    stubs = _make_qt_stub_modules()
    saved_gui = {k: v for k, v in sys.modules.items() if k == "gui" or k.startswith("gui.")}
    for k in list(saved_gui):
        sys.modules.pop(k, None)
    patcher = mock.patch.dict(sys.modules, stubs)
    patcher.start()
    try:
        mods = {
            "main": importlib.import_module("gui.main"),
            "settings_page": importlib.import_module("gui.settings_page"),
            "project_status_page": importlib.import_module("gui.project_status_page"),
            "run_order_page": importlib.import_module("gui.run_order_page"),
            "stubs": stubs,
        }
        return mods, patcher, saved_gui
    except Exception:
        patcher.stop()
        sys.modules.update(saved_gui)
        raise


class _GuiStubTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._mods, cls._qt_patcher, cls._saved_gui = _import_gui_modules()
        cls.gui_main = cls._mods["main"]
        cls.gui_settings = cls._mods["settings_page"]
        cls.gui_projects = cls._mods["project_status_page"]
        cls.gui_run_order = cls._mods["run_order_page"]
        cls.QMessageBox = cls._mods["stubs"]["PySide6.QtWidgets"].QMessageBox
        cls.QApplication = cls._mods["stubs"]["PySide6.QtWidgets"].QApplication
        cls.QDesktopServices = cls._mods["stubs"]["PySide6.QtGui"].QDesktopServices

    @classmethod
    def tearDownClass(cls):
        for k in list(sys.modules):
            if k == "gui" or k.startswith("gui."):
                sys.modules.pop(k, None)
        cls._qt_patcher.stop()
        sys.modules.update(cls._saved_gui)

    def setUp(self):
        self.QMessageBox.reset()
        self.QApplication.reset()
        self.QDesktopServices.reset()


class _FakeWidgetValue:
    def __init__(self, value=None, text="", data=None, checked=False):
        self._value = value
        self._text = text
        self._data = data
        self._checked = checked
        self._blocked = False

    def isChecked(self):
        return self._checked

    def setChecked(self, v):
        self._checked = bool(v)

    def blockSignals(self, flag):
        self._blocked = bool(flag)

    def text(self):
        return self._text

    def setText(self, t):
        self._text = str(t)

    def toPlainText(self):
        return self._text

    def value(self):
        return self._value

    def currentData(self):
        return self._data

    def currentText(self):
        return self._text


class FixC2ReinstallTest(_GuiStubTestCase):
    """C2: _on_reinstall_clicked uses _op_line/_op_done and _on_op_done emits projects_changed."""

    def test_ast_has_no_stale_op_signal_names(self):
        source = (REPO_ROOT / "gui" / "project_status_page.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        bad_attrs = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr in ("op_line", "op_finished"):
                bad_attrs.append((node.lineno, node.attr))
        self.assertEqual(bad_attrs, [])

    def _make_page_stub(self):
        page = self.gui_projects.ProjectConfigPage.__new__(self.gui_projects.ProjectConfigPage)
        page._op_busy = False
        page._bus = None
        page._current_key = "BAAH"
        page._rendered_snapshot = object()
        page._projects = lambda: {"BAAH": {"path": "BAAH"}}
        page._set_op_busy = mock.Mock()
        page.output_title = _FakeWidgetValue()
        page.output_summary = _FakeWidgetValue()
        page._set_output_lines = mock.Mock()
        page._append_op_line = mock.Mock()
        page._log = mock.Mock()
        page.reload = mock.Mock()
        page._op_done.connect(page._on_op_done)
        return page

    def test_reinstall_success_emits_op_line_op_done_and_projects_changed(self):
        page = self._make_page_stub()

        def fake_reinstall(key, spec=None, bus=None, log_cb=None):
            self.assertEqual(key, "BAAH")
            log_cb("step 1")
            return True, "重装成功"

        class SyncThread:
            def __init__(self, target=None, **kwargs):
                self._target = target

            def start(self):
                self._target()

        with (
            mock.patch.object(self.gui_projects.project_ops, "reinstall_project", side_effect=fake_reinstall),
            mock.patch.object(self.gui_projects.threading, "Thread", SyncThread),
        ):
            page._on_reinstall_clicked("BAAH")

        self.assertEqual(page._op_line.emitted, [("step 1",)])
        self.assertEqual(page._op_done.emitted, [("reinstall", True, "BAAH 重装成功")])
        self.assertEqual(page.projects_changed.emitted, [()])
        page._set_op_busy.assert_any_call(True)
        page._set_op_busy.assert_any_call(False)
        page.reload.assert_called_once_with(force_versions=True)

    def test_reinstall_exception_still_unlocks_ui(self):
        page = self._make_page_stub()

        class SyncThread:
            def __init__(self, target=None, **kwargs):
                self._target = target

            def start(self):
                self._target()

        with (
            mock.patch.object(
                self.gui_projects.project_ops,
                "reinstall_project",
                side_effect=RuntimeError("disk full"),
            ),
            mock.patch.object(self.gui_projects.threading, "Thread", SyncThread),
        ):
            page._on_reinstall_clicked("BAAH")

        self.assertEqual(len(page._op_done.emitted), 1)
        kind, ok, summary = page._op_done.emitted[0]
        self.assertEqual(kind, "reinstall")
        self.assertFalse(ok)
        self.assertIn("disk full", summary)
        page._set_op_busy.assert_any_call(False)


class FixH6QuitDuringIdlePromptTest(_GuiStubTestCase):
    """H6: _quit() while IdlePromptDialog.exec() is open never starts a new chain."""

    def _make_window_stub(self):
        win = self.gui_main.MainWindow.__new__(self.gui_main.MainWindow)
        win._quitting = False
        win._idle_dialog = None
        win._settings_page_inst = None
        win._widget_pos_timer = None
        win._geometry_timer = None
        win.widget = None
        win.scheduler = mock.Mock()
        win.idle_watcher = mock.Mock()
        win.idle_watcher.prompt_seconds.return_value = 30
        win.timer = mock.Mock()
        win.bus = mock.Mock()
        win.queue = object()
        win.supervisor = mock.Mock()
        win.tray = mock.Mock()
        win._append_log = mock.Mock()
        win._show_main_window = mock.Mock()
        win._chain_is_busy = mock.Mock(return_value=False)
        win.start_chain = mock.Mock()
        win.start_chain_background = mock.Mock()
        return win

    def test_quit_during_modal_idle_dialog_closes_dialog_and_never_starts_chain(self):
        win = self._make_window_stub()
        chosen = []

        class FakeIdleDialog:
            def __init__(self, **kwargs):
                self.decision = self.gui_main_none

            gui_main_none = self.gui_main.DECISION_NONE

            def start_countdown(self):
                pass

            def _choose(self, decision):
                chosen.append(decision)
                self.decision = decision

            def exec(self):
                # Simulate tray Quit / post_action exit firing while exec() is blocked
                win._quit()
                return 0

        with mock.patch.object(self.gui_main, "IdlePromptDialog", FakeIdleDialog):
            win._prompt_idle(1800)

        self.assertEqual(chosen, [self.gui_main.DECISION_STOP])
        self.assertIsNone(win._idle_dialog)
        win.supervisor.stop_all.assert_called_once()
        win.start_chain.assert_not_called()
        win.start_chain_background.assert_not_called()
        self.assertEqual(self.QApplication.quit_calls, 1)

    def test_prompt_idle_bails_when_dialog_exits_with_none_during_quit(self):
        win = self._make_window_stub()

        class StubDialogWithoutChoose:
            def __init__(self, **kwargs):
                self.decision = self.gui_main_none
                self.rejected = False

            gui_main_none = self.gui_main.DECISION_NONE

            def start_countdown(self):
                pass

            def reject(self):
                self.rejected = True
                # Leave decision == DECISION_NONE to test _prompt_idle's _quitting guard

            def exec(self):
                win._quit()
                return 0

        with mock.patch.object(self.gui_main, "IdlePromptDialog", StubDialogWithoutChoose):
            win._prompt_idle(1800)

        win.start_chain.assert_not_called()
        win.start_chain_background.assert_not_called()

    def test_prompt_idle_ignored_if_already_quitting(self):
        win = self._make_window_stub()
        win._quitting = True
        with mock.patch.object(self.gui_main, "IdlePromptDialog") as dlg_cls:
            win._prompt_idle(1800)
        dlg_cls.assert_not_called()
        win.start_chain.assert_not_called()


class FixH7SaveErrorHandlingTest(_GuiStubTestCase):
    """H7: ValueError/OSError from save_yaml / project_ops.save_* handled safely in Qt slots."""

    def test_main_mutate_settings_handles_value_and_os_error(self):
        win = self.gui_main.MainWindow.__new__(self.gui_main.MainWindow)
        win.settings = {"gui": {"widget_enabled": False, "auto_open_running_logs": True}, "idle": {"enabled": False}}
        win.supervisor = mock.Mock()
        win._sync_settings_editor = mock.Mock()
        win._append_log = mock.Mock()
        win._settings_page_inst = None

        for exc in (ValueError("corrupted YAML"), PermissionError("locked")):
            with (
                mock.patch.object(config, "settings", return_value={"gui": {}}),
                mock.patch.object(config, "save_yaml", side_effect=exc),
            ):
                res = win._mutate_settings(lambda s: s.setdefault("gui", {}).__setitem__("x", 1))
            self.assertIsNone(res)
            win._sync_settings_editor.assert_not_called()

    def test_main_toggle_widget_reverts_action_on_save_failure(self):
        win = self.gui_main.MainWindow.__new__(self.gui_main.MainWindow)
        win.settings = {"gui": {"widget_enabled": False}}
        win.widget = mock.Mock()
        win.widget.isVisible.return_value = False
        win.widget_action = _FakeWidgetValue(checked=True)
        win._settings_page_inst = None
        win._append_log = mock.Mock()
        win._mutate_settings = mock.Mock(return_value=None)

        win.toggle_widget(True)
        win.widget.setVisible.assert_not_called()
        self.assertFalse(win.widget_action.isChecked())

    def test_main_overview_profile_and_add_script_catch_save_error(self):
        win = self.gui_main.MainWindow.__new__(self.gui_main.MainWindow)
        win.settings = {}
        win._registry_cache = {"projects": {}}
        win._registry_projects = dict
        win.overview_profile_combo = _FakeWidgetValue(data="profile_1")
        win.overview_profile_combo.isEnabled = lambda: True
        win._refresh_overview_profiles = mock.Mock()
        win._append_log = mock.Mock()

        with (
            mock.patch.object(self.gui_main.project_ops, "load_chain_profiles", return_value=("default", {})),
            mock.patch.object(self.gui_main.project_ops, "switch_chain_profile", side_effect=ValueError("bad yaml")),
        ):
            win._on_overview_profile_changed(1)

        win._refresh_overview_profiles.assert_called_once()
        self.assertEqual(len(self.QMessageBox.warnings), 1)

        with mock.patch.object(self.gui_main.project_ops, "add_task", side_effect=OSError("disk readonly")):
            win._add_script_to_run("script:demo")
        self.assertEqual(len(self.QMessageBox.warnings), 2)

    def test_settings_page_mutate_catches_error_skips_changed_and_warns_if_visible(self):
        page = self.gui_settings.SettingsPage.__new__(self.gui_settings.SettingsPage)
        page._loading = False
        page._log = mock.Mock()
        page.isVisible = lambda: True
        page.theme_seg = _FakeWidgetValue(value="dark")
        page.ui_scale_seg = _FakeWidgetValue(value=1.0)
        page.bg_edit = _FakeWidgetValue(text="")
        page.bg_opacity = _FakeWidgetValue(value=80)
        page.notify_params_edit = _FakeWidgetValue(text='{"key": "v"}')
        page.notify_enabled_check = _FakeWidgetValue(checked=True)
        page.notify_toast_check = _FakeWidgetValue(checked=True)
        page.notify_dedupe_spin = _FakeWidgetValue(value=30)
        page.notify_provider_combo = _FakeWidgetValue(text="serverchan")
        page.notify_status_label = _FakeWidgetValue(text="")

        with (
            mock.patch.object(config, "settings", return_value={}),
            mock.patch.object(config, "save_yaml", side_effect=ValueError("parse error")),
        ):
            page._save_appearance()
            ok = page._save_notify_params()

        self.assertFalse(ok)
        self.assertEqual(page.changed.emitted, [])
        self.assertEqual(page.theme_changed.emitted, [])
        self.assertIn("失败", page.notify_status_label.text())
        self.assertEqual(len(self.QMessageBox.warnings), 2)

    def test_project_status_save_tab_order_catches_save_error(self):
        page = self.gui_projects.ProjectConfigPage.__new__(self.gui_projects.ProjectConfigPage)
        page._log = mock.Mock()
        page.isVisible = lambda: True

        with (
            mock.patch.object(config, "settings", return_value={}),
            mock.patch.object(config, "save_yaml", side_effect=OSError("access denied")),
        ):
            page._save_tab_order(["BAAH", "MAA"])

        page._log.assert_called_once()
        self.assertEqual(len(self.QMessageBox.warnings), 1)

    def test_run_order_page_slots_catch_save_errors_without_emitting_order_changed(self):
        page = self.gui_run_order.RunOrderPage.__new__(self.gui_run_order.RunOrderPage)
        page._log = mock.Mock()
        page._registry_getter = lambda: {"projects": {"BAAH": {}, "MAA": {}}}
        page._settings_getter = dict
        page._runs_getter = dict
        page._active_profile_id = "default"
        page._tasks = [{"id": "BAAH", "project": "BAAH", "config": "a.json", "enabled": True}]
        page._parallel_blocks = []
        page._parallel_pending = None
        page.cards = {"BAAH": mock.Mock()}
        page.profile_combo = _FakeWidgetValue(data="profile_1")
        page._refresh_profile_combo = mock.Mock()
        page.reload_tasks = mock.Mock()
        page.cards_host = mock.Mock()
        page.cards_host._flow = mock.Mock()
        page.links = mock.Mock()
        page._drag_widgets = list
        page.visible_card_keys = lambda: ["BAAH"]

        with mock.patch.object(self.gui_run_order.project_ops, "switch_chain_profile", side_effect=ValueError("bad")):
            page._on_profile_selected(1)
        page._refresh_profile_combo.assert_called_once()

        with mock.patch.object(self.gui_run_order.project_ops, "save_tasks", side_effect=OSError("readonly")):
            page._on_config_change("BAAH", "b.json")
        self.assertEqual(page._tasks[0]["config"], "a.json")

        with mock.patch.object(self.gui_run_order.project_ops, "save_tasks", side_effect=ValueError("bad")):
            page.remove_task("BAAH")
        self.assertIn("BAAH", page.cards)
        self.assertEqual(len(page._tasks), 1)

        with mock.patch.object(self.gui_run_order.project_ops, "save_parallel_blocks", side_effect=OSError("locked")):
            self.assertFalse(page._write_parallel_blocks("test"))

        with mock.patch.object(self.gui_run_order.project_ops, "save_tasks", side_effect=OSError("locked")):
            page._on_card_drag_finished("BAAH")

        self.assertEqual(page.order_changed.emitted, [])
        self.assertEqual(len(self.QMessageBox.warnings), 5)


class FixH8OpenPathTest(_GuiStubTestCase):
    """H8: MainWindow._open_path catches OSError on os.startfile and falls back on non-Windows."""

    def _make_window(self):
        return self.gui_main.MainWindow.__new__(self.gui_main.MainWindow)

    def test_startfile_oserror_warns_instead_of_raising(self):
        win = self._make_window()
        with tempfile.TemporaryDirectory() as tmp:
            sample = Path(tmp) / "test.log"
            sample.write_text("ok", encoding="utf-8")
            with mock.patch.object(os, "startfile", side_effect=OSError("No app associated"), create=True):
                win._open_path(sample)
        self.assertEqual(len(self.QMessageBox.warnings), 1)
        self.assertEqual(self.QMessageBox.warnings[0][0], "打开失败")
        self.assertIn("No app associated", self.QMessageBox.warnings[0][1])

    def test_non_windows_fallback_uses_qdesktopservices(self):
        win = self._make_window()
        with tempfile.TemporaryDirectory() as tmp:
            sample = Path(tmp) / "test.log"
            sample.write_text("ok", encoding="utf-8")
            # Ensure os.startfile is absent (standard on Linux/macOS)
            orig = getattr(os, "startfile", None)
            if orig is not None:
                delattr(os, "startfile")
            try:
                win._open_path(sample)
            finally:
                if orig is not None:
                    os.startfile = orig
        self.assertEqual(len(self.QDesktopServices.opened_urls), 1)
        self.assertEqual(self.QMessageBox.warnings, [])

        # When openUrl returns False, warn the user
        self.QDesktopServices.reset()
        self.QDesktopServices.return_value = False
        with tempfile.TemporaryDirectory() as tmp:
            sample = Path(tmp) / "test2.log"
            sample.write_text("ok", encoding="utf-8")
            win._open_path(sample)
        self.assertEqual(len(self.QMessageBox.warnings), 1)
        self.assertEqual(self.QMessageBox.warnings[0][0], "打开失败")


class FixH9EmulatorPathsClearTest(_GuiStubTestCase):
    """H9: Clearing main_exe/device_exe/manager_exe in SettingsPage persists empty values."""

    def test_clearing_emulator_exe_paths_persists_and_enables_autodetect(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings_path = Path(tmp) / "settings.yaml"
            initial = {
                "pre_run": {
                    "emulator": {
                        "enabled": True,
                        "manage": True,
                        "close_after_run": True,
                        "minimize_window": True,
                        "vmindex": 0,
                        "adb_port": 16384,
                        "ready_timeout_sec": 240,
                        "updater_mode": "none",
                        "main_exe": r"E:\OldMuMu\nx_main\MuMuNxMain.exe",
                        "device_exe": r"E:\OldMuMu\MuMuNxDevice.exe",
                        "manager_exe": r"E:\OldMuMu\nx_main\MuMuManager.exe",
                    }
                }
            }
            settings_path.write_text(yaml.safe_dump(initial), encoding="utf-8")

            page = self.gui_settings.SettingsPage.__new__(self.gui_settings.SettingsPage)
            page._loading = False
            page._log = mock.Mock()
            page.isVisible = lambda: False
            page.emu_enabled_check = _FakeWidgetValue(checked=True)
            page.emu_manage_check = _FakeWidgetValue(checked=True)
            page.emu_close_after_check = _FakeWidgetValue(checked=True)
            page.emu_minimize_check = _FakeWidgetValue(checked=True)
            page.emu_vmindex_spin = _FakeWidgetValue(value=0)
            page.emu_adb_port_spin = _FakeWidgetValue(value=16384)
            page.emu_ready_timeout_spin = _FakeWidgetValue(value=240)
            page.emu_updater_combo = _FakeWidgetValue(data="none")
            # User clears all three paths
            page.emu_main_edit = _FakeWidgetValue(text="   ")
            page.emu_device_edit = _FakeWidgetValue(text="")
            page.emu_manager_edit = _FakeWidgetValue(text="")

            with mock.patch.object(config, "SETTINGS_YAML", settings_path):
                config.invalidate_cache()
                page._save_emulator()
                reloaded = config.settings()
                config.invalidate_cache()

            emu_cfg = reloaded["pre_run"]["emulator"]
            self.assertEqual(emu_cfg["main_exe"], "")
            self.assertEqual(emu_cfg["device_exe"], "")
            self.assertEqual(emu_cfg["manager_exe"], "")

            # Confirm resolve_emulator_cfg now triggers auto-detection for blank values
            fake_root = Path(tmp) / "MuMuAuto"
            (fake_root / "nx_main").mkdir(parents=True)
            (fake_root / "nx_main" / "MuMuNxMain.exe").write_text("", encoding="utf-8")
            (fake_root / "nx_main" / "MuMuManager.exe").write_text("", encoding="utf-8")
            with mock.patch.object(emulator, "_detect_mumu_root", return_value=fake_root):
                resolved = emulator.resolve_emulator_cfg(emu_cfg)
            self.assertEqual(resolved["main_exe"], str(fake_root / "nx_main" / "MuMuNxMain.exe"))
            self.assertEqual(resolved["manager_exe"], str(fake_root / "nx_main" / "MuMuManager.exe"))


class FixH10StaleProfilesCleanupTest(_GuiStubTestCase):
    """H10: _drop_stale_project_keys prunes all chain.profiles and mirrors active profile."""

    def test_prunes_active_and_inactive_profiles_and_mirrors_top_level(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings_path = Path(tmp) / "settings.yaml"
            initial = {
                "chain": {
                    "active_profile": "default",
                    "tasks": [
                        {"id": "BAAH", "project": "BAAH", "config": "", "enabled": True},
                        {"id": "BAAH#2", "project": "BAAH", "config": "alt.json", "enabled": True},
                        {"id": "OldGame", "project": "OldGame", "config": "", "enabled": True},
                    ],
                    "order": ["BAAH", "BAAH#2", "OldGame"],
                    "parallel_blocks": [["BAAH", "BAAH#2", "OldGame"]],
                    "profiles": {
                        "default": {
                            "name": "默认",
                            "tasks": [
                                {"id": "BAAH", "project": "BAAH", "config": "", "enabled": True},
                                {"id": "BAAH#2", "project": "BAAH", "config": "alt.json", "enabled": True},
                                {"id": "OldGame", "project": "OldGame", "config": "", "enabled": True},
                            ],
                            "order": ["BAAH", "BAAH#2", "OldGame"],
                            "parallel_blocks": [["BAAH", "BAAH#2", "OldGame"]],
                        },
                        "night": {
                            "name": "晚间",
                            "tasks": [
                                {"id": "MAA", "project": "MAA", "config": "", "enabled": True},
                                {"id": "GhostOnlyInNight", "project": "GhostOnlyInNight", "config": "", "enabled": True},
                            ],
                            "order": ["MAA", "GhostOnlyInNight"],
                            "parallel_blocks": [["MAA", "GhostOnlyInNight"]],
                        },
                    },
                }
            }
            settings_path.write_text(yaml.safe_dump(initial, allow_unicode=True), encoding="utf-8")

            win = self.gui_main.MainWindow.__new__(self.gui_main.MainWindow)
            win.supervisor = mock.Mock()
            win._sync_settings_editor = mock.Mock()
            win._append_log = mock.Mock()

            with mock.patch.object(config, "SETTINGS_YAML", settings_path):
                config.invalidate_cache()
                win.settings = config.settings()
                dropped = win._drop_stale_project_keys({"BAAH": {}, "MAA": {}})
                saved = config.settings()
                config.invalidate_cache()

            self.assertEqual(dropped, ["GhostOnlyInNight", "OldGame"])
            profiles = saved["chain"]["profiles"]
            self.assertEqual([t["id"] for t in profiles["default"]["tasks"]], ["BAAH", "BAAH#2"])
            self.assertEqual(profiles["default"]["order"], ["BAAH", "BAAH#2"])
            self.assertEqual(profiles["default"]["parallel_blocks"], [["BAAH", "BAAH#2"]])
            self.assertEqual([t["id"] for t in profiles["night"]["tasks"]], ["MAA"])
            self.assertEqual(profiles["night"]["order"], ["MAA"])
            self.assertEqual(profiles["night"]["parallel_blocks"], [])
            # Top-level mirror matches pruned active profile
            self.assertEqual(saved["chain"]["tasks"], profiles["default"]["tasks"])
            self.assertEqual(saved["chain"]["order"], ["BAAH", "BAAH#2"])
            self.assertEqual(saved["chain"]["parallel_blocks"], [["BAAH", "BAAH#2"]])

    def test_prunes_inactive_profile_even_when_active_profile_clean(self):
        chain_cfg = {
            "active_profile": "default",
            "tasks": [{"id": "BAAH", "project": "BAAH", "config": "", "enabled": True}],
            "order": ["BAAH"],
            "parallel_blocks": [],
            "profiles": {
                "default": {
                    "name": "默认",
                    "tasks": [{"id": "BAAH", "project": "BAAH", "config": "", "enabled": True}],
                    "order": ["BAAH"],
                    "parallel_blocks": [],
                },
                "weekend": {
                    "name": "周末",
                    "tasks": [{"id": "DeletedProj", "project": "DeletedProj", "config": "", "enabled": True}],
                    "order": ["DeletedProj"],
                    "parallel_blocks": [],
                },
            },
        }
        dropped, changed = self.gui_main._prune_stale_chain_projects(
            chain_cfg, {"BAAH"}, is_alive_fn=lambda k: k in {"BAAH"}
        )
        self.assertTrue(changed)
        self.assertEqual(dropped, ["DeletedProj"])
        self.assertEqual(chain_cfg["profiles"]["weekend"]["tasks"], [])
        self.assertEqual(chain_cfg["profiles"]["weekend"]["order"], [])

    def test_legacy_no_profiles_still_pruned_and_noop_when_clean(self):
        chain_cfg = {
            "order": ["BAAH", "Dead"],
            "parallel_blocks": [["BAAH", "Dead"]],
        }
        dropped, changed = self.gui_main._prune_stale_chain_projects(
            chain_cfg, {"BAAH"}, is_alive_fn=lambda k: k in {"BAAH"}
        )
        self.assertTrue(changed)
        self.assertEqual(dropped, ["Dead"])
        self.assertEqual(chain_cfg["order"], ["BAAH"])
        self.assertEqual(chain_cfg["parallel_blocks"], [])

        # Second pass is a pure no-op
        dropped2, changed2 = self.gui_main._prune_stale_chain_projects(
            chain_cfg, {"BAAH"}, is_alive_fn=lambda k: k in {"BAAH"}
        )
        self.assertFalse(changed2)
        self.assertEqual(dropped2, [])


class SettingsDescriptionsSimplifiedTest(_GuiStubTestCase):
    """Settings page simplifies static descriptions and omits empty hint labels."""

    def test_setting_row_omits_hint_label_and_vbox_when_desc_blank(self):
        created_labels = []
        created_vboxes = []
        created_hboxes = []

        class _RecordedLabel(_DummyQtBase):
            def __init__(self, text="", *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.text = text
                self.object_name = ""
                created_labels.append(self)

            def setObjectName(self, name):
                self.object_name = name

        class _RecordedVBox(_DummyQtBase):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.added_widgets = []
                created_vboxes.append(self)

            def addWidget(self, widget, *args, **kwargs):
                self.added_widgets.append(widget)

        class _RecordedHBox(_DummyQtBase):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.added_widgets = []
                self.added_layouts = []
                created_hboxes.append(self)

            def addWidget(self, widget, *args, **kwargs):
                self.added_widgets.append(widget)

            def addLayout(self, layout, *args, **kwargs):
                self.added_layouts.append(layout)

        ctrl = self.gui_settings.QWidget()
        with (
            mock.patch.object(self.gui_settings, "QLabel", _RecordedLabel),
            mock.patch.object(self.gui_settings, "QVBoxLayout", _RecordedVBox),
            mock.patch.object(self.gui_settings, "QHBoxLayout", _RecordedHBox),
        ):
            for blank_desc in ("", "   ", None):
                created_labels.clear()
                created_vboxes.clear()
                created_hboxes.clear()
                self.gui_settings._setting_row("界面主题", blank_desc, control=ctrl)
                self.assertEqual(len(created_labels), 1)
                self.assertEqual(created_labels[0].text, "界面主题")
                self.assertEqual(created_labels[0].object_name, "projectMetaKey")
                self.assertEqual(created_vboxes, [])
                self.assertEqual(created_hboxes[0].added_layouts, [])
                self.assertIn(created_labels[0], created_hboxes[0].added_widgets)

            created_labels.clear()
            created_vboxes.clear()
            created_hboxes.clear()
            self.gui_settings._setting_row("以管理员权限运行", "  简短功能简介  ", control=ctrl)
            self.assertEqual(len(created_labels), 2)
            self.assertEqual(created_labels[1].text, "简短功能简介")
            self.assertEqual(created_labels[1].object_name, "hintLabel")
            self.assertEqual(len(created_vboxes), 1)
            self.assertEqual(created_hboxes[0].added_layouts, [created_vboxes[0]])

    def test_section_card_omits_hint_label_when_hint_blank(self):
        created_labels = []
        created_vboxes = []

        class _RecordedLabel(_DummyQtBase):
            def __init__(self, text="", *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.text = text
                self.object_name = ""
                created_labels.append(self)

            def setObjectName(self, name):
                self.object_name = name

        class _RecordedVBox(_DummyQtBase):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.added_widgets = []
                created_vboxes.append(self)

            def addWidget(self, widget, *args, **kwargs):
                self.added_widgets.append(widget)

        with (
            mock.patch.object(self.gui_settings.HoverGlowCard, "__init__", lambda self, parent=None: None),
            mock.patch.object(self.gui_settings, "QLabel", _RecordedLabel),
            mock.patch.object(self.gui_settings, "QVBoxLayout", _RecordedVBox),
        ):
            for blank_hint in ("", "   ", None):
                created_labels.clear()
                created_vboxes.clear()
                self.gui_settings._SectionCard("外观", blank_hint)
                self.assertEqual(len(created_labels), 1)
                self.assertEqual(created_labels[0].text, "外观")
                self.assertEqual(created_labels[0].object_name, "sectionTitleCard")
                self.assertFalse(any(lbl.object_name == "hintLabel" for lbl in created_labels))

            created_labels.clear()
            created_vboxes.clear()
            self.gui_settings._SectionCard("定时启动", "  到达设定时间与星期时自动运行。  ")
            self.assertEqual(len(created_labels), 2)
            self.assertEqual(created_labels[1].text, "到达设定时间与星期时自动运行。")
            self.assertEqual(created_labels[1].object_name, "hintLabel")

    def test_settings_page_descriptions_free_of_verbose_filler_and_config_leaks(self):
        source = (REPO_ROOT / "gui" / "settings_page.py").read_text(encoding="utf-8")
        for forbidden_raw in (
            "卡片保持高可读性",
            "卡片与日志区保持可读性",
            "对应配置",
            "notifications.params",
            "repair_rules.yaml",
            "durations.jsonl",
            "events.jsonl",
            "hang_timeout)",
            "（auto_unsafe）",
        ):
            self.assertNotIn(forbidden_raw, source)

        tree = ast.parse(source)
        ui_text_calls = {"_SectionCard", "_setting_row", "_toggle_row", "_make_exe_row", "QLabel"}
        forbidden_ui_tokens = (
            "对应配置",
            "可读性",
            "continue_on_failure",
            "retry_failed_at_end",
            "monitor.input_guard",
            "pre_run.",
            "main_exe",
            "device_exe",
            "notifications.params",
            "auto_unsafe",
            "hang_timeout",
            "repair_rules.yaml",
            "durations.jsonl",
            "events.jsonl",
            "(provider)",
        )
        leaked = []
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.id if isinstance(func, ast.Name) else (func.attr if isinstance(func, ast.Attribute) else "")
            if name not in ui_text_calls:
                continue
            for arg in list(node.args) + [kw.value for kw in node.keywords]:
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    for token in forbidden_ui_tokens:
                        if token in arg.value:
                            leaked.append((node.lineno, name, token, arg.value))
        self.assertEqual(leaked, [])

        # Confirm major feature summaries and dynamic status updaters remain intact
        for expected in (
            "每天首次启动时自动运行一次，同日再次打开不重复触发",
            "到达设定时间与星期时自动运行，每天仅触发一次。",
            "识别到已知错误时自动尝试修复并重跑。",
            "def refresh_daily_launch_status",
            "def _refresh_completion_label",
            "def _refresh_idle_hint",
            "def _refresh_autostart_hint",
        ):
            self.assertIn(expected, source)


if __name__ == "__main__":
    unittest.main()
