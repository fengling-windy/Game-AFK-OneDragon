"""运行顺序页：可拖动重排任务卡片、设置相邻并行组、为同项目指定不同配置并添加多条任务。"""

from PySide6.QtCore import QEvent, QPoint, QSize, Qt, Signal
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from afk_core import config, project_ops, scripts
from afk_core.chain_planner import is_run_busy
from gui import icons, themes
from gui.cards import CARDS_MIN_HEIGHT, CardsScrollArea, ProjectCard
from gui.scripts_page import SCRIPT_FILE_FILTER, ScriptMetaDialog
from gui.modern import (
    AnimatedButton,
    FlowHost,
    ParallelLinks,
    add_shadow,
    current_theme,
    enable_smooth_scroll,
    links_color,
    scaled_px,
)
from gui.spring import pick_drag_slot


class _AddTaskDialog(QDialog):
    """添加运行任务弹窗：支持添加已安装的游戏项目或本地自定义脚本。"""

    def __init__(self, projects, parent=None):
        super().__init__(parent)
        self.setWindowTitle("添加")
        self.setMinimumWidth(scaled_px(420, minimum=360))
        self._projects = projects or {}
        self._scripts = []
        self.scripts_modified = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(14)

        type_row = QHBoxLayout()
        type_row.setSpacing(8)
        type_lbl = QLabel("任务类型")
        self.type_combo = QComboBox()
        self.type_combo.addItem("游戏项目", "project")
        self.type_combo.addItem("自定义脚本", "script")
        self.type_combo.currentIndexChanged.connect(self._sync_mode)
        type_row.addWidget(type_lbl)
        type_row.addWidget(self.type_combo, 1)
        layout.addLayout(type_row)

        # -- 游戏项目面板 -----------------------------------------------------
        self._project_panel = QWidget()
        proj_form = QFormLayout(self._project_panel)
        proj_form.setContentsMargins(0, 0, 0, 0)
        proj_form.setSpacing(10)
        self.project_combo = QComboBox()
        for key, spec in self._projects.items():
            short = project_ops.project_nav_name(key, spec)
            self.project_combo.addItem(short, key)
        self.project_combo.currentIndexChanged.connect(self._refresh_configs)

        self.config_combo = QComboBox()
        proj_form.addRow("选择项目", self.project_combo)
        proj_form.addRow("配置 / 实例", self.config_combo)
        layout.addWidget(self._project_panel)

        # -- 自定义脚本面板 ---------------------------------------------------
        self._script_panel = QWidget()
        script_form = QFormLayout(self._script_panel)
        script_form.setContentsMargins(0, 0, 0, 0)
        script_form.setSpacing(10)

        script_pick_row = QHBoxLayout()
        script_pick_row.setSpacing(6)
        self.script_combo = QComboBox()
        self.script_combo.currentIndexChanged.connect(self._sync_ok)
        self.import_script_btn = AnimatedButton("导入…", variant="mini")
        self.import_script_btn.setToolTip("选择本地脚本文件（.ps1 / .bat / .py / .exe）")
        self.import_script_btn.clicked.connect(self._on_import_script)
        self.create_script_btn = AnimatedButton("新建…", variant="mini")
        self.create_script_btn.setToolTip("在 scripts/ 目录新建本地脚本")
        self.create_script_btn.clicked.connect(self._on_create_script)
        script_pick_row.addWidget(self.script_combo, 1)
        script_pick_row.addWidget(self.import_script_btn)
        script_pick_row.addWidget(self.create_script_btn)
        script_form.addRow("选择脚本", script_pick_row)

        self.script_args_edit = QLineEdit()
        self.script_args_edit.setPlaceholderText("可选：本次运行附加命令行参数")
        script_form.addRow("附加参数", self.script_args_edit)

        self.script_hint = QLabel("")
        self.script_hint.setObjectName("hintLabel")
        self.script_hint.setWordWrap(True)
        script_form.addRow("", self.script_hint)
        layout.addWidget(self._script_panel)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self._ok_btn = buttons.button(QDialogButtonBox.Ok)
        cancel_btn = buttons.button(QDialogButtonBox.Cancel)
        if self._ok_btn is not None:
            self._ok_btn.setText("添加")
            self._ok_btn.setObjectName("primary")
        if cancel_btn is not None:
            cancel_btn.setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self._refresh_configs()
        self._refresh_scripts()
        if not self._projects:
            self.type_combo.setCurrentIndex(1)
        self._sync_mode()

    def _refresh_configs(self):
        proj = str(self.project_combo.currentData() or "")
        spec = self._projects.get(proj) or {}
        self.config_combo.clear()
        self.config_combo.addItem("默认配置", "")
        if proj:
            for label, val in project_ops.discover_project_configs(proj, spec):
                self.config_combo.addItem(label, val)

    def _refresh_scripts(self, select_key=""):
        self._scripts = scripts.list_scripts(include_dir_scan=True)
        self.script_combo.blockSignals(True)
        self.script_combo.clear()
        for item in self._scripts:
            ext = (item.get("ext") or "").upper().lstrip(".") or "FILE"
            label = "{0}  [{1}]".format(item["name"], ext)
            self.script_combo.addItem(label, item["task_key"])
        if select_key:
            idx = self.script_combo.findData(select_key)
            if idx >= 0:
                self.script_combo.setCurrentIndex(idx)
        self.script_combo.blockSignals(False)
        if self._scripts:
            self.script_hint.setText("脚本同时展示在左侧「Script」栏目中，可随时查看或编辑内容。")
        else:
            self.script_hint.setText("当前暂无本地脚本，请点击「导入…」选择本地脚本或「新建…」创建。")
        self._sync_ok()

    def _on_import_script(self):
        from PySide6.QtWidgets import QFileDialog

        start_dir = str(scripts.ensure_scripts_dir())
        path, _ = QFileDialog.getOpenFileName(self, "选择本地脚本文件", start_dir, SCRIPT_FILE_FILTER)
        if not path:
            return
        dlg = ScriptMetaDialog(mode="import", initial_path=path, parent=self)
        if dlg.exec() != QDialog.Accepted:
            return
        vals = dlg.values()
        try:
            saved = scripts.save_script(
                name=vals["name"],
                path=vals["path"],
                args=vals["args"],
                workdir=vals["workdir"],
                timeout_sec=vals["timeout_sec"],
                require_admin=vals["require_admin"],
                description=vals["description"],
            )
        except Exception as exc:
            QMessageBox.warning(self, "导入脚本失败", str(exc))
            return
        self.scripts_modified = True
        self._refresh_scripts(select_key=saved["task_key"])

    def _on_create_script(self):
        dlg = ScriptMetaDialog(mode="create", parent=self)
        if dlg.exec() != QDialog.Accepted:
            return
        vals = dlg.values()
        try:
            created = scripts.create_local_script(
                name=vals["name"],
                ext=vals["ext"] or ".ps1",
                args=vals["args"],
                workdir=vals["workdir"],
                timeout_sec=vals["timeout_sec"],
                require_admin=vals["require_admin"],
                description=vals["description"],
            )
        except Exception as exc:
            QMessageBox.warning(self, "新建脚本失败", str(exc))
            return
        self.scripts_modified = True
        self._refresh_scripts(select_key=created["task_key"])

    def _sync_mode(self):
        mode = str(self.type_combo.currentData() or "project")
        self._project_panel.setVisible(mode == "project")
        self._script_panel.setVisible(mode == "script")
        self._sync_ok()

    def _sync_ok(self):
        if self._ok_btn is None:
            return
        mode = str(self.type_combo.currentData() or "project")
        if mode == "script":
            self._ok_btn.setEnabled(bool(self.script_combo.currentData()))
        else:
            self._ok_btn.setEnabled(bool(self.project_combo.currentData()))

    def selection(self):
        mode = str(self.type_combo.currentData() or "project")
        if mode == "script":
            return (
                str(self.script_combo.currentData() or ""),
                self.script_args_edit.text().strip(),
            )
        return (
            str(self.project_combo.currentData() or ""),
            str(self.config_combo.currentData() or ""),
        )


class _NewProfileDialog(QDialog):
    """新建运行顺序配置弹窗：输入配置名并选择从当前配置复制或空白起步。"""

    def __init__(self, current_name="", parent=None):
        super().__init__(parent)
        self.setWindowTitle("新建运行顺序配置")
        self.setMinimumWidth(scaled_px(360))

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(14)

        form = QFormLayout()
        form.setSpacing(10)
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("例如：晚间挂机 / 周末全清")
        self.mode_combo = QComboBox()
        clone_label = (
            "复制「{0}」的任务与并行设置".format(current_name)
            if current_name
            else "复制当前配置的任务与并行设置"
        )
        self.mode_combo.addItem(clone_label, "clone")
        self.mode_combo.addItem("空白配置（自行添加任务）", "empty")
        form.addRow("配置名称", self.name_edit)
        form.addRow("初始内容", self.mode_combo)
        layout.addLayout(form)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self._ok_btn = buttons.button(QDialogButtonBox.Ok)
        cancel_btn = buttons.button(QDialogButtonBox.Cancel)
        if self._ok_btn is not None:
            self._ok_btn.setText("创建")
            self._ok_btn.setObjectName("primary")
            self._ok_btn.setEnabled(False)
        if cancel_btn is not None:
            cancel_btn.setText("取消")
        self.name_edit.textChanged.connect(self._sync_ok)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _sync_ok(self, text):
        if self._ok_btn is not None:
            self._ok_btn.setEnabled(bool(str(text or "").strip()))

    def values(self):
        return self.name_edit.text().strip(), str(self.mode_combo.currentData() or "clone")


class RunOrderPage(QWidget):
    """独立「运行顺序」页：支持同项目多配置任务与并行连线。"""

    order_changed = Signal()
    scripts_changed = Signal()
    chain_start_requested = Signal()
    chain_stop_requested = Signal()
    start_requested = Signal(str)
    stop_requested = Signal(str)
    logs_requested = Signal(str)
    gui_requested = Signal(str)

    DRAG_ANIM_MS = 90

    def __init__(
        self,
        registry_getter=None,
        settings_getter=None,
        color_getter=None,
        log_fn=None,
        runs_getter=None,
        parent=None,
    ):
        super().__init__(parent)
        self._registry_getter = registry_getter or config.registry
        self._settings_getter = settings_getter or config.settings
        self._color_getter = color_getter or (
            lambda key: themes.project_fallback_color(current_theme(), key)
        )
        self._log = log_fn or (lambda *a, **k: None)
        self._runs_getter = runs_getter or (lambda: {})
        self.cards = {}
        self._tasks = []
        self._parallel_blocks = []
        self._parallel_pending = None
        self._active_profile_id = project_ops.DEFAULT_CHAIN_PROFILE_ID
        self._profiles_cache = []
        self._drag_key = None
        self._drag_grab = None
        self._drag_group_keys = []
        self._drag_rel_offsets = {}
        self._chain_busy = False
        self._chain_stopping = False
        self._chain_btn_sig = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 12, 14, 10)
        outer.setSpacing(10)

        bar = QFrame()
        bar.setObjectName("header")
        bar_layout = QHBoxLayout(bar)
        bar_layout.setContentsMargins(16, 10, 16, 10)
        bar_layout.setSpacing(10)

        title = QLabel("运行")
        title.setObjectName("title")
        self.help_btn = QPushButton("")
        self.help_btn.setObjectName("iconBtn")
        self.help_btn.setCursor(Qt.PointingHandCursor)
        self.help_btn.setToolTip(
            "操作说明：\n"
            "• 顶部可新建并切换多套运行配置（可在总览、定时启动、空闲挂机里分别指定）\n"
            "• 点击「+ 添加」可添加游戏项目或本地自定义脚本，点击「开始 / 停止」可直接控制整条任务链\n"
            "• 按住卡片空白区域拖动即可调整执行顺序（已并行的卡片会作为整体一起拖动，不会被拆开）\n"
            "• 点击卡片右下角「并行」可让相邻任务同时运行（支持 3 个及以上任务并行，再次点击可继续合并或取消）\n"
            "• 箭头指示先后步骤顺序"
        )
        bar_layout.addWidget(title)
        bar_layout.addWidget(self.help_btn)
        bar_layout.addStretch(1)

        self.profile_combo = QComboBox()
        self.profile_combo.setMinimumWidth(scaled_px(136, minimum=110))
        self.profile_combo.setToolTip("切换当前编辑与运行的配置")
        self.profile_combo.currentIndexChanged.connect(self._on_profile_selected)
        self.new_profile_btn = AnimatedButton("+ 新建", variant="mini")
        self.new_profile_btn.clicked.connect(self._on_new_profile)
        self.profile_more_btn = QPushButton("")
        self.profile_more_btn.setObjectName("iconBtn")
        self.profile_more_btn.setCursor(Qt.PointingHandCursor)
        self.profile_more_btn.setToolTip("重命名、复制或删除当前配置")
        self.profile_more_btn.clicked.connect(self._open_profile_menu)
        self._refresh_help_icon()
        bar_layout.addWidget(self.profile_combo)
        bar_layout.addWidget(self.new_profile_btn)
        bar_layout.addWidget(self.profile_more_btn)
        bar_layout.addSpacing(4)

        self.add_task_btn = AnimatedButton("+ 添加", variant="default")
        self.add_task_btn.clicked.connect(self._on_add_task)
        bar_layout.addWidget(self.add_task_btn)

        self.chain_toggle_btn = AnimatedButton("开始", variant="primary")
        self.chain_toggle_btn.setObjectName("primary")
        self.chain_toggle_btn.setToolTip("按当前运行配置开始一键挂机")
        add_shadow(self.chain_toggle_btn, alpha=95, blur=14, dy=2)
        self.chain_toggle_btn.clicked.connect(self._on_chain_toggle_clicked)
        bar_layout.addWidget(self.chain_toggle_btn)
        outer.addWidget(bar)

        self.cards_host = FlowHost(h_spacing=58, v_spacing=22, vertical_center=True)
        self.cards_host.flow().setContentsMargins(16, 24, 16, 24)
        self.cards_host.setObjectName("central")
        self.links = ParallelLinks(self.cards_host)
        self.links.set_color(links_color())
        self.cards_host.set_anim_step_hook(self.links.update)
        self.cards_host.set_resize_hook(lambda: self.links.setGeometry(self.cards_host.rect()))

        self.cards_scroll = CardsScrollArea()
        self.cards_scroll.setObjectName("cardsScroll")
        self.cards_scroll.setWidgetResizable(True)
        self.cards_scroll.setFrameShape(QFrame.NoFrame)
        self.cards_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.cards_scroll.setMinimumHeight(CARDS_MIN_HEIGHT)
        self.cards_scroll.setWidget(self.cards_host)
        self.cards_scroll.viewport().installEventFilter(self)
        enable_smooth_scroll(self.cards_scroll)
        outer.addWidget(self.cards_scroll, 1)

        self.reload_tasks()

    def _refresh_help_icon(self):
        btn_sz = scaled_px(26, minimum=22)
        ic_sz = scaled_px(15, minimum=12)
        col = themes.icon_color(current_theme(), subtle=True)
        self.help_btn.setFixedSize(btn_sz, btn_sz)
        self.help_btn.setIcon(icons.make("help", col, ic_sz))
        self.help_btn.setIconSize(QSize(ic_sz, ic_sz))
        if hasattr(self, "profile_more_btn"):
            self.profile_more_btn.setFixedSize(btn_sz, btn_sz)
            self.profile_more_btn.setIcon(icons.make("more", col, ic_sz))
            self.profile_more_btn.setIconSize(QSize(ic_sz, ic_sz))

    # -- 运行顺序配置（Profile）管理 ------------------------------------------
    def _refresh_profile_combo(self, settings=None, registry=None):
        settings = settings if settings is not None else self._settings_getter()
        registry = registry if registry is not None else self._registry_getter()
        active_id, _profiles = project_ops.load_chain_profiles(settings, registry)
        items = project_ops.list_chain_profiles(settings, registry)
        self._active_profile_id = active_id
        self._profiles_cache = list(items)
        self.profile_combo.blockSignals(True)
        self.profile_combo.clear()
        for pid, name in items:
            self.profile_combo.addItem(name, pid)
        idx = self.profile_combo.findData(active_id)
        self.profile_combo.setCurrentIndex(max(0, idx))
        self.profile_combo.blockSignals(False)

    def _current_profile_name(self):
        for pid, name in self._profiles_cache:
            if pid == self._active_profile_id:
                return name
        return project_ops.DEFAULT_CHAIN_PROFILE_NAME

    def _on_profile_selected(self, _index):
        pid = str(self.profile_combo.currentData() or "").strip()
        if not pid or pid == self._active_profile_id:
            return
        registry = self._registry_getter() or {}
        try:
            new_pid, name = project_ops.switch_chain_profile(pid, registry=registry)
        except (ValueError, OSError) as exc:
            self._log("core", "error", "切换运行顺序配置失败: {0}".format(exc))
            QMessageBox.warning(self, "切换配置失败", str(exc))
            self._refresh_profile_combo(registry=registry)
            return
        self._active_profile_id = new_pid
        self.reload_tasks(settings=config.settings(), registry=registry)
        self._log("core", "info", "已切换运行顺序配置：{0}".format(name))
        self.order_changed.emit()

    def _on_new_profile(self):
        dlg = _NewProfileDialog(current_name=self._current_profile_name(), parent=self)
        if dlg.exec() != QDialog.Accepted:
            return
        name, mode = dlg.values()
        if not name:
            return
        registry = self._registry_getter() or {}
        clone_from = self._active_profile_id if mode == "clone" else None
        try:
            pid, display = project_ops.create_chain_profile(
                name, clone_from=clone_from, registry=registry, activate=True
            )
        except Exception as exc:
            QMessageBox.warning(self, "新建配置失败", str(exc))
            return
        self._active_profile_id = pid
        self.reload_tasks(settings=config.settings(), registry=registry)
        self._log("core", "info", "已新建并切换到运行顺序配置：{0}".format(display))
        self.order_changed.emit()

    def _open_profile_menu(self):
        menu = QMenu(self)
        act_rename = QAction("重命名当前配置", menu)
        act_rename.triggered.connect(self._on_rename_profile)
        menu.addAction(act_rename)

        act_clone = QAction("复制当前配置", menu)
        act_clone.triggered.connect(self._on_clone_profile)
        menu.addAction(act_clone)

        menu.addSeparator()
        act_delete = QAction("删除当前配置", menu)
        act_delete.setEnabled(len(self._profiles_cache) > 1)
        act_delete.triggered.connect(self._on_delete_profile)
        menu.addAction(act_delete)
        menu.exec(self.profile_more_btn.mapToGlobal(self.profile_more_btn.rect().bottomLeft()))

    def _on_rename_profile(self):
        cur = self._current_profile_name()
        text, ok = QInputDialog.getText(self, "重命名运行顺序配置", "新的配置名称：", text=cur)
        if not ok:
            return
        new_name = str(text or "").strip()
        if not new_name or new_name == cur:
            return
        registry = self._registry_getter() or {}
        try:
            project_ops.rename_chain_profile(self._active_profile_id, new_name, registry=registry)
        except Exception as exc:
            QMessageBox.warning(self, "重命名失败", str(exc))
            return
        self._refresh_profile_combo(settings=config.settings(), registry=registry)
        self._log("core", "info", "运行顺序配置已重命名：{0} → {1}".format(cur, new_name))
        self.order_changed.emit()

    def _on_clone_profile(self):
        cur = self._current_profile_name()
        text, ok = QInputDialog.getText(
            self, "复制运行顺序配置", "新配置名称：", text="{0} 副本".format(cur)
        )
        if not ok:
            return
        new_name = str(text or "").strip()
        if not new_name:
            return
        registry = self._registry_getter() or {}
        try:
            pid, display = project_ops.create_chain_profile(
                new_name, clone_from=self._active_profile_id, registry=registry, activate=True
            )
        except Exception as exc:
            QMessageBox.warning(self, "复制失败", str(exc))
            return
        self._active_profile_id = pid
        self.reload_tasks(settings=config.settings(), registry=registry)
        self._log("core", "info", "已复制运行顺序配置：{0}".format(display))
        self.order_changed.emit()

    def _on_delete_profile(self):
        if len(self._profiles_cache) <= 1:
            return
        cur = self._current_profile_name()
        ret = QMessageBox.question(
            self,
            "删除运行顺序配置",
            "确定要删除运行顺序配置「{0}」吗？\n（定时启动或空闲挂机若指向此配置，将自动改回「跟随当前选定顺序」。）".format(cur),
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if ret != QMessageBox.Yes:
            return
        registry = self._registry_getter() or {}
        try:
            ok, info, new_active = project_ops.delete_chain_profile(self._active_profile_id, registry=registry)
        except (ValueError, OSError) as exc:
            self._log("core", "error", "删除运行顺序配置失败: {0}".format(exc))
            QMessageBox.warning(self, "删除失败", str(exc))
            return
        if not ok:
            QMessageBox.warning(self, "删除失败", info)
            return
        self._active_profile_id = new_active
        self.reload_tasks(settings=config.settings(), registry=registry)
        self._log("core", "info", "已删除运行顺序配置：{0}".format(info))
        self.order_changed.emit()

    # -- 数据与控件构建 -------------------------------------------------------
    def _populate_add_combos(self, registry=None):
        self.add_task_btn.setEnabled(True)

    def _make_card(self, task, spec, config_options):
        tid = task["id"]
        proj = task["project"]
        card = ProjectCard(
            tid,
            spec,
            self._color_getter(proj),
            self.start_requested.emit,
            self.stop_requested.emit,
            self.logs_requested.emit,
            on_gui=self.gui_requested.emit if (spec or {}).get("gui") else None,
            on_parallel=self.toggle_parallel,
            on_unparallel=self.unparallel_task,
            on_remove=self.remove_task,
            config_options=config_options,
            current_config=task.get("config", ""),
            on_config_change=self._on_config_change,
            base_project=proj,
            parent=self.cards_host,
        )
        card.drag_started.connect(self._on_card_drag_started)
        card.drag_moved.connect(self._on_card_drag_moved)
        card.drag_finished.connect(self._on_card_drag_finished)
        return card

    def reload_tasks(self, settings=None, registry=None):
        settings = settings if settings is not None else self._settings_getter()
        registry = registry if registry is not None else self._registry_getter()
        projects = (registry or {}).get("projects", {}) or {}
        self._refresh_profile_combo(settings=settings, registry=registry)
        tasks = project_ops.load_tasks(settings, registry, profile_id=self._active_profile_id)
        self._tasks = list(tasks)
        self._parallel_blocks = project_ops.load_parallel_blocks(
            settings, registry, profile_id=self._active_profile_id
        )
        self._parallel_pending = None
        self._populate_add_combos(registry=registry)

        flow = self.cards_host.flow()
        for card in list(self.cards.values()):
            flow.removeWidget(card)
            card.setParent(None)
            card.deleteLater()
        self.cards = {}

        cfg_cache = {}
        for task in tasks:
            proj = task["project"]
            if scripts.is_script_project(proj):
                spec = scripts.resolve_script_spec(proj, extra_args=task.get("config", "")) or {
                    "display_name": project_ops.project_nav_name(proj),
                    "nav_name": project_ops.project_nav_name(proj),
                    "launch_type": "script",
                    "_is_script": True,
                }
                cfg_opts = []
            else:
                spec = projects.get(proj) or {}
                if proj not in cfg_cache:
                    cfg_cache[proj] = project_ops.discover_project_configs(proj, spec)
                cfg_opts = cfg_cache[proj]
            card = self._make_card(task, spec, cfg_opts)
            self.cards[task["id"]] = card
            flow.addWidget(card)

        self._prune_parallel_blocks(persist=False)
        self._sync_parallel_state()
        self._sync_cards_height()
        runs = self._runs_getter() or {}
        if runs:
            self.update_runs(runs)

    # -- 任务增删 / 配置切换 --------------------------------------------------
    def _on_add_task(self):
        registry = self._registry_getter() or {}
        projects = registry.get("projects", {}) or {}
        dlg = _AddTaskDialog(projects, parent=self)
        accepted = dlg.exec() == QDialog.Accepted
        if dlg.scripts_modified:
            self.scripts_changed.emit()
        if not accepted:
            return
        proj, cfg = dlg.selection()
        if not proj:
            return
        settings = self._settings_getter()
        try:
            tid = project_ops.add_task(
                proj, cfg, settings=settings, registry=registry, profile_id=self._active_profile_id
            )
        except (ValueError, OSError) as exc:
            self._log("core", "error", "添加任务失败: {0}".format(exc))
            QMessageBox.warning(self, "添加任务失败", str(exc))
            return
        self.reload_tasks(settings=self._settings_getter(), registry=registry)
        name_show = project_ops.project_nav_name(proj, projects.get(proj))
        suffix = ""
        if cfg:
            suffix = "（参数：{0}）".format(cfg) if scripts.is_script_project(proj) else "（配置：{0}）".format(cfg)
        self._log("core", "info", "已添加任务 {0}{1}".format(name_show if tid == proj else tid, suffix))
        self.order_changed.emit()

    def _on_config_change(self, task_id, cfg):
        target_task = None
        prev_cfg = ""
        for task in self._tasks:
            if task["id"] == task_id:
                if task.get("config", "") == cfg:
                    return
                prev_cfg = task.get("config", "")
                task["config"] = cfg
                target_task = task
                break
        if target_task is None:
            return
        try:
            project_ops.save_tasks(
                self._tasks, self._registry_getter(), profile_id=self._active_profile_id
            )
        except (ValueError, OSError) as exc:
            target_task["config"] = prev_cfg
            self._log("core", "error", "保存任务配置失败: {0}".format(exc))
            QMessageBox.warning(self, "保存失败", "保存任务配置失败：\n{0}".format(exc))
            self.reload_tasks()
            return
        self._log(
            "core",
            "info",
            "任务 {0} 配置已设为：{1}".format(task_id, cfg or "默认配置"),
        )
        self.order_changed.emit()

    def remove_task(self, task_id):
        card = self.cards.get(task_id)
        if card is None:
            return
        new_tasks = [t for t in self._tasks if t["id"] != task_id]
        new_blocks = [b for b in self._parallel_blocks if task_id not in b]
        try:
            project_ops.save_tasks(
                new_tasks,
                self._registry_getter(),
                profile_id=self._active_profile_id,
                parallel_blocks=new_blocks,
            )
        except (ValueError, OSError) as exc:
            self._log("core", "error", "移除任务失败: {0}".format(exc))
            QMessageBox.warning(self, "保存失败", "移除任务失败：\n{0}".format(exc))
            return
        self.cards.pop(task_id, None)
        self._tasks = new_tasks
        self._parallel_blocks = new_blocks
        if self._parallel_pending == task_id:
            self._parallel_pending = None
        self.cards_host.flow().removeWidget(card)
        card.setParent(None)
        card.deleteLater()
        self._sync_parallel_state()
        self._sync_cards_height()

        run = (self._runs_getter() or {}).get(task_id)
        if is_run_busy(run):
            self._log("core", "warn", "任务 {0} 仍在运行中，已从运行顺序列表移除".format(task_id))
        else:
            self._log("core", "info", "已从运行顺序移除任务 {0}".format(task_id))
        self.order_changed.emit()

    # -- 并行分组 -------------------------------------------------------------
    def visible_card_keys(self):
        return [w.key for w in self.cards_host.ordered_widgets() if hasattr(w, "key")]

    def _step_index_map(self, order_keys=None):
        """返回 {task_key: step_col_index}，用于按步骤列判定并行组/单卡之间的相邻关系。"""
        visible = list(order_keys) if order_keys is not None else self.visible_card_keys()
        groups = self.parallel_groups(order_keys=visible)
        group_by_head = {}
        in_group = set()
        for g in groups:
            if len(g) >= 2:
                group_by_head[g[0]] = g
                in_group.update(g)
        idx_map = {}
        step_idx = 0
        for k in visible:
            if k in in_group:
                if k in group_by_head:
                    for m in group_by_head[k]:
                        idx_map[m] = step_idx
                    step_idx += 1
            else:
                idx_map[k] = step_idx
                step_idx += 1
        return idx_map

    def _adjacent_pair(self, first, second):
        idx_map = self._step_index_map()
        if first in idx_map and second in idx_map:
            return abs(idx_map[first] - idx_map[second]) == 1
        return False

    def parallel_groups(self, order_keys=None):
        visible = list(order_keys) if order_keys is not None else self.visible_card_keys()
        visible_set = set(visible)
        groups = []
        claimed = set()
        for block in self._parallel_blocks:
            members = [k for k in block if k in self.cards]
            if len(members) < 2 or not all(k in visible_set for k in members):
                continue
            indices = sorted(visible.index(k) for k in members)
            if indices != list(range(indices[0], indices[0] + len(indices))):
                continue
            if claimed & set(members):
                continue
            claimed |= set(members)
            groups.append(sorted(members, key=visible.index))
        return groups

    def _build_step_columns(self, order_widgets=None):
        """把当前有序卡片按并行组归并为步骤列：并行卡同列上下排，串行卡各占一列。"""
        widgets = (
            list(order_widgets)
            if order_widgets is not None
            else [w for w in self.cards_host.ordered_widgets() if hasattr(w, "key")]
        )
        keys = [w.key for w in widgets]
        groups = self.parallel_groups(order_keys=keys)
        group_by_head = {}
        in_group = set()
        for g in groups:
            if len(g) >= 2:
                group_by_head[g[0]] = g
                in_group.update(g)
        by_key = {w.key: w for w in widgets}
        steps = []
        for w in widgets:
            k = w.key
            if k in in_group:
                if k in group_by_head:
                    cols = [by_key[m] for m in group_by_head[k] if m in by_key]
                    if cols:
                        steps.append(cols)
            else:
                steps.append([w])
        return steps, groups

    def _write_parallel_blocks(self, log_text=None):
        blocks = [list(b) for b in self._parallel_blocks if len(b) >= 2]
        try:
            project_ops.save_parallel_blocks(
                blocks, registry=self._registry_getter(), profile_id=self._active_profile_id
            )
        except (ValueError, OSError) as exc:
            self._log("core", "error", "保存并行设置失败: {0}".format(exc))
            QMessageBox.warning(self, "保存失败", "保存并行设置失败：\n{0}".format(exc))
            return False
        if log_text:
            self._log("core", "info", log_text)
        self.order_changed.emit()
        return True

    def _prune_parallel_blocks(self, persist=True):
        blocks = self.parallel_groups()
        kept = {tuple(sorted(g)) for g in blocks}
        before = [list(b) for b in self._parallel_blocks]
        dropped = [b for b in before if tuple(sorted(b)) not in kept]
        if not dropped:
            return
        self._parallel_blocks = [list(g) for g in blocks]
        if persist:
            if not self._write_parallel_blocks():
                self._parallel_blocks = before
                return
            self._log(
                "core",
                "warn",
                "并行组已取消：{0} 里的任务不再相邻".format(
                    "、".join("+".join(b) for b in dropped)
                ),
            )

    def _block_containing(self, key):
        for block in self._parallel_blocks:
            if key in block:
                return block
        return None

    def start_parallel_pairing(self, key):
        """显式进入待配对态（供已并行卡片继续合并第 3 个及更多相邻任务）。"""
        self._prune_parallel_blocks()
        self._parallel_pending = key
        self._sync_parallel_state()

    def unparallel_task(self, key):
        """将单个任务移出其所在并行组；若原组剩余 >=2 个任务，自动把移出项挪到组后以保持其余成员继续并行。"""
        self._prune_parallel_blocks()
        block = self._block_containing(key)
        if block is None:
            return
        tasks_before = list(self._tasks)
        blocks_before = [list(b) for b in self._parallel_blocks]
        visible = self.visible_card_keys()
        block.remove(key)
        reordered_widgets = None
        if len(block) < 2:
            self._parallel_blocks = [b for b in self._parallel_blocks if b is not block]
        elif key in visible:
            # 将移出的任务放到剩余并行成员之后，确保剩余并行组在顺序列表中依然连续
            remaining_indices = [visible.index(m) for m in block if m in visible]
            if remaining_indices:
                new_keys = [k for k in visible if k != key]
                last_member = max((m for m in block if m in new_keys), key=lambda m: new_keys.index(m))
                insert_at = new_keys.index(last_member) + 1
                new_keys.insert(insert_at, key)
                reordered_widgets = [self.cards[k] for k in new_keys if k in self.cards]
                by_id = {t["id"]: t for t in self._tasks}
                new_tasks = [by_id[k] for k in new_keys if k in by_id] + [
                    t for t in self._tasks if t["id"] not in set(new_keys)
                ]
                try:
                    project_ops.save_tasks(
                        new_tasks, self._registry_getter(), profile_id=self._active_profile_id
                    )
                except (ValueError, OSError) as exc:
                    self._tasks = tasks_before
                    self._parallel_blocks = blocks_before
                    self._log("core", "error", "取消并行保存顺序失败: {0}".format(exc))
                    QMessageBox.warning(self, "保存失败", "取消并行失败：\n{0}".format(exc))
                    return
                self._tasks = new_tasks
                self.cards_host.set_order(reordered_widgets)
        self._parallel_pending = None
        if not self._write_parallel_blocks(log_text="取消并行：{0}".format(key)):
            self._tasks = tasks_before
            self._parallel_blocks = blocks_before
            self.reload_tasks()
            return
        self._prune_parallel_blocks()
        self._sync_parallel_state(animate=True)
        self._sync_cards_height()

    def toggle_parallel(self, key, anchor_widget=None):
        self._prune_parallel_blocks()
        pending = self._parallel_pending

        if pending is not None and pending != key:
            idx_map = self._step_index_map()
            if pending in idx_map and key in idx_map and idx_map[pending] == idx_map[key]:
                self._parallel_pending = None
                self._sync_parallel_state()
                self._log("core", "info", "{0} 与 {1} 已在同一并行组中".format(pending, key))
                return
            if not self._adjacent_pair(pending, key):
                self._log(
                    "core",
                    "warn",
                    "只能把相邻步骤的任务设为并行：{0} 和 {1} 之间隔着别的步骤".format(pending, key),
                )
                self._parallel_pending = None
                self._sync_parallel_state()
                return
            blocks_before = [list(b) for b in self._parallel_blocks]
            matched = [b for b in self._parallel_blocks if pending in b or key in b]
            visible = self.visible_card_keys()
            if not matched:
                merged = sorted(
                    [pending, key],
                    key=lambda k: visible.index(k) if k in visible else 999,
                )
                self._parallel_blocks.append(merged)
            else:
                merged_set = {pending, key}
                for block in matched:
                    merged_set.update(block)
                merged = sorted(
                    merged_set,
                    key=lambda k: visible.index(k) if k in visible else 999,
                )
                first_idx = self._parallel_blocks.index(matched[0])
                matched_ids = {id(b) for b in matched}
                self._parallel_blocks = [
                    b for b in self._parallel_blocks if id(b) not in matched_ids
                ]
                self._parallel_blocks.insert(first_idx, merged)
            self._parallel_pending = None
            if not self._write_parallel_blocks(
                log_text="并行：{0} 将上下合并同时运行".format(" + ".join(merged))
            ):
                self._parallel_blocks = blocks_before
                self._sync_parallel_state(animate=False)
                return
            self._sync_parallel_state(animate=True)
            self._sync_cards_height()
            return

        if pending is None:
            block = self._block_containing(key)
            if block is not None:
                if anchor_widget is not None:
                    menu = QMenu(self)
                    act_add = QAction("继续与相邻任务并行", menu)
                    act_add.triggered.connect(lambda: self.start_parallel_pairing(key))
                    menu.addAction(act_add)
                    act_cancel = QAction("取消此任务并行", menu)
                    act_cancel.triggered.connect(lambda: self.unparallel_task(key))
                    menu.addAction(act_cancel)
                    menu.exec(anchor_widget.mapToGlobal(anchor_widget.rect().bottomLeft()))
                    return
                self.unparallel_task(key)
                return
            self._parallel_pending = key
            self._sync_parallel_state()
            return

        self._parallel_pending = None
        self._sync_parallel_state()

    def _sync_parallel_state(self, animate=False, order_widgets=None, apply_layout=True):
        steps, groups = self._build_step_columns(order_widgets=order_widgets)
        member_of = {}
        for block in groups:
            for key in block:
                member_of[key] = block
        for key, card in self.cards.items():
            card.set_parallel(key in member_of, pending=(self._parallel_pending == key))
        if apply_layout:
            if order_widgets is not None:
                self.cards_host.set_order_and_columns(order_widgets, steps, animate=animate)
            else:
                self.cards_host.set_column_groups(steps, animate=animate)
        self.links.setGeometry(self.cards_host.rect())
        widgets = [[self.cards.get(k) for k in block] for block in groups]
        active = [self.cards[self._parallel_pending]] if self._parallel_pending in self.cards else []
        self.links.set_steps(steps)
        self.links.set_groups(widgets, active=active)
        self.links.raise_()

    # -- 拖动排序（并行组视为整体，不可被其他卡片拆开） ------------------------
    def _drag_widgets(self):
        return [self.cards[k] for k in self._drag_group_keys if k in self.cards]

    def _on_card_drag_started(self, key):
        self._drag_key = key
        card = self.cards.get(key)
        if card is None:
            return
        self._drag_grab = None
        # 若被拖卡片属于并行组，整组作为一个整体一起浮起与移动
        group_keys = [key]
        for grp in self.parallel_groups():
            if key in grp:
                group_keys = list(grp)
                break
        self._drag_group_keys = group_keys
        drag_widgets = self._drag_widgets()
        origin = card.pos()
        self._drag_rel_offsets = {w: w.pos() - origin for w in drag_widgets}
        shadow_color, shadow_alpha = themes.drag_shadow_spec(current_theme())
        for w in drag_widgets:
            add_shadow(w, color=shadow_color, alpha=shadow_alpha, blur=24, dy=8)
        self.cards_host.set_floating(drag_widgets)
        self.links.raise_()
        for w in drag_widgets:
            w.raise_()
        self.links.update()

    def _grab_offset(self, card, pos):
        if self._drag_grab is not None:
            return self._drag_grab
        local = card.mapFromParent(pos)
        local.setX(max(0, min(local.x(), max(0, card.width() - 1))))
        local.setY(max(0, min(local.y(), max(0, card.height() - 1))))
        self._drag_grab = local
        return local

    def _on_card_drag_moved(self, key, global_pos):
        moving = self.cards.get(key)
        if moving is None:
            return
        drag_widgets = self._drag_widgets() or [moving]
        pos = self.cards_host.mapFromGlobal(global_pos)
        grab = self._grab_offset(moving, pos)

        # 按整组边界夹紧在容器内，保持并行卡片之间的相对竖直偏移
        min_dx = min((self._drag_rel_offsets.get(w, QPoint(0, 0)).x() for w in drag_widgets), default=0)
        min_dy = min((self._drag_rel_offsets.get(w, QPoint(0, 0)).y() for w in drag_widgets), default=0)
        max_rx = max((self._drag_rel_offsets.get(w, QPoint(0, 0)).x() + w.width() for w in drag_widgets), default=moving.width())
        max_by = max((self._drag_rel_offsets.get(w, QPoint(0, 0)).y() + w.height() for w in drag_widgets), default=moving.height())

        x_low = -min_dx
        x_high = max(x_low, self.cards_host.width() - max_rx)
        y_low = -min_dy
        y_high = max(y_low, self.cards_host.height() - max_by)

        x = max(x_low, min(pos.x() - grab.x(), x_high))
        y = max(y_low, min(pos.y() - grab.y(), y_high))
        moved = False
        for w in drag_widgets:
            off = self._drag_rel_offsets.get(w, QPoint(0, 0))
            target_pt = QPoint(x + off.x(), y + off.y())
            if w.pos() != target_pt:
                w.move(target_pt)
                moved = True
        if moved:
            self.links.raise_()
            for w in drag_widgets:
                w.raise_()
            self.links.update()
        else:
            for w in drag_widgets:
                w.raise_()

        # 以「步骤列（并行组整体或单卡）」为单位计算落点，防止别的卡片插入拆散并行组
        order = [w for w in self.cards_host.ordered_widgets() if hasattr(w, "key")]
        slots = self.cards_host.slot_rects()
        if not order or len(slots) != len(order):
            return
        slot_by_widget = dict(zip(order, slots, strict=True))
        steps, _groups = self._build_step_columns(order_widgets=order)
        if len(steps) < 2:
            return
        raw_unit_rects = []
        cur_unit_idx = -1
        for u_idx, unit in enumerate(steps):
            u_slots = [slot_by_widget[w] for w in unit if w in slot_by_widget]
            if not u_slots:
                return
            rect = u_slots[0]
            for r in u_slots[1:]:
                rect = rect.united(r)
            raw_unit_rects.append(rect)
            if moving in unit:
                cur_unit_idx = u_idx
        if cur_unit_idx < 0:
            return

        # 同一视觉行内的单卡列与多卡并行高列统一垂直跨度，避免高度差引起水平换位偏移
        row_buckets = []
        for idx, rect in enumerate(raw_unit_rects):
            placed = False
            for bucket in row_buckets:
                if abs(rect.top() - raw_unit_rects[bucket[0]].top()) <= 24:
                    bucket.append(idx)
                    placed = True
                    break
            if not placed:
                row_buckets.append([idx])
        unit_rects = [None] * len(raw_unit_rects)
        for bucket in row_buckets:
            row_top = min(raw_unit_rects[i].top() for i in bucket)
            row_bottom = max(raw_unit_rects[i].bottom() for i in bucket)
            for i in bucket:
                r = raw_unit_rects[i]
                unit_rects[i] = type(r)(r.left(), row_top, r.width(), max(1, row_bottom - row_top + 1))

        center = moving.geometry().center()
        target_unit_idx = pick_drag_slot(
            center.x(), center.y(), unit_rects, current_slot=cur_unit_idx, hysteresis=8.0
        )
        if cur_unit_idx == target_unit_idx:
            return
        moving_unit = steps.pop(cur_unit_idx)
        steps.insert(max(0, min(target_unit_idx, len(steps))), moving_unit)
        new_order = [w for u in steps for w in u]
        self.cards_host.animate_next_layout()
        self._sync_parallel_state(animate=True, order_widgets=new_order, apply_layout=True)
        self.links.raise_()
        for w in drag_widgets:
            w.raise_()
        self.links.update()

    def _on_card_drag_finished(self, key):
        for w in self._drag_widgets():
            w.setGraphicsEffect(None)
        card = self.cards.get(key)
        if card is not None:
            card.setGraphicsEffect(None)
        self._drag_grab = None
        self._drag_key = None
        self._drag_group_keys = []
        self._drag_rel_offsets = {}

        keys = self.visible_card_keys()
        by_id = {t["id"]: t for t in self._tasks}
        new_tasks = [by_id[k] for k in keys if k in by_id] + [
            t for t in self._tasks if t["id"] not in set(keys)
        ]
        self.cards_host._flow.clear_floating()
        try:
            project_ops.save_tasks(
                new_tasks, self._registry_getter(), profile_id=self._active_profile_id
            )
        except (ValueError, OSError) as exc:
            self._log("core", "error", "保存运行顺序失败: {0}".format(exc))
            QMessageBox.warning(self, "保存失败", "保存运行顺序失败：\n{0}".format(exc))
            self.reload_tasks()
            return
        self._tasks = new_tasks
        self._prune_parallel_blocks()
        self._sync_parallel_state(animate=True)
        self._sync_cards_height()
        self.links.update()
        self._log("core", "info", "运行顺序已更新：{0}".format(" → ".join(keys)))
        self.order_changed.emit()

    # -- 运行态 / 换肤 / 高度同步 ---------------------------------------------
    def _on_chain_toggle_clicked(self):
        if self._chain_stopping:
            return
        if self._chain_busy:
            self.chain_stop_requested.emit()
        else:
            self.chain_start_requested.emit()

    def set_chain_state(self, chain_status="idle", has_running=False, stopping=False):
        """同步顶栏「开始 / 停止」主按钮及配置选择框状态。"""
        busy = str(chain_status or "idle") in ("running", "paused") or bool(has_running)
        stopping = bool(stopping)
        self._chain_busy = busy
        self._chain_stopping = stopping
        sig = (busy, stopping)
        if sig == self._chain_btn_sig:
            return
        self._chain_btn_sig = sig
        if hasattr(self, "profile_combo"):
            self.profile_combo.setEnabled(not busy and not stopping)
        btn = getattr(self, "chain_toggle_btn", None)
        if btn is None:
            return
        if stopping:
            want_text, want_variant, want_enabled = "停止中…", "danger", False
            tip = "正在停止当前运行的任务…"
        elif busy:
            want_text, want_variant, want_enabled = "停止", "danger", True
            tip = "停止当前正在运行的任务链与任务"
        else:
            want_text, want_variant, want_enabled = "开始", "primary", True
            tip = "按当前运行配置开始一键挂机"
        btn.setEnabled(want_enabled)
        btn.setText(want_text)
        btn.setToolTip(tip)
        if btn.objectName() != want_variant:
            btn.setObjectName(want_variant)
            btn.style().unpolish(btn)
            btn.style().polish(btn)
        btn.set_variant(want_variant)

    def update_runs(self, runs):
        runs = runs or {}
        for tid, card in self.cards.items():
            card.update_state(runs.get(tid))

    def refresh_theme(self, color_getter=None, runs=None):
        if color_getter is not None:
            self._color_getter = color_getter
        self._refresh_help_icon()
        self.links.set_color(links_color())
        self.add_task_btn.set_variant(self.add_task_btn.variant_name)
        if hasattr(self, "chain_toggle_btn"):
            self.chain_toggle_btn.set_variant(self.chain_toggle_btn.variant_name)
        if hasattr(self, "new_profile_btn"):
            self.new_profile_btn.set_variant(self.new_profile_btn.variant_name)
        runs = runs if runs is not None else (self._runs_getter() or {})
        for tid, card in self.cards.items():
            card.refresh_theme(self._color_getter(card.base_project), runs.get(tid))
        self._sync_parallel_state()

    def _sync_cards_height(self):
        vp = self.cards_scroll.viewport()
        vp_w = vp.width() if vp is not None else 0
        vp_h = vp.height() if vp is not None else 0
        width = vp_w if vp_w > 0 else self.cards_host.width()
        if width <= 0:
            width = max(360, self.width() - 36)
        min_h = max(0, vp_h - 4)
        self.cards_host.sync_height(width, min_height=min_h)
        self.links.setGeometry(self.cards_host.rect())
        desired = self.cards_host.rows_height_for(width)
        if desired > 0 and self.cards_scroll.content_height() != desired:
            self.cards_scroll.set_content_height(desired)

    def eventFilter(self, obj, ev):
        if obj is self.cards_scroll.viewport() and ev.type() == QEvent.Resize:
            self._sync_cards_height()
        return super().eventFilter(obj, ev)

    def showEvent(self, ev):
        super().showEvent(ev)
        self._sync_cards_height()

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self._sync_cards_height()
