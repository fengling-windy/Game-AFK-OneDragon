"""Script 页：展示与管理本地自定义脚本（scripts/ 目录自动扫描 + 任意本地路径导入），支持编辑、运行与一键加入「运行」列表。"""

from pathlib import Path

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QSpinBox,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from afk_core import config, scripts
from gui import icons, themes
from gui.modern import (
    AnimatedButton,
    ElidedLabel,
    current_theme,
    enable_smooth_scroll,
    scaled_px,
)

SCRIPT_FILE_FILTER = (
    "脚本与可执行文件 (*.ps1 *.bat *.cmd *.py *.exe *.sh);;"
    "PowerShell (*.ps1);;批处理 (*.bat *.cmd);;Python (*.py);;可执行文件 (*.exe);;所有文件 (*)"
)


class ScriptMetaDialog(QDialog):
    """新建 / 导入 / 编辑本地脚本元数据弹窗。"""

    def __init__(self, mode="create", script=None, initial_path="", parent=None):
        super().__init__(parent)
        self._mode = mode
        self._script = dict(script) if isinstance(script, dict) else None
        title_map = {
            "create": "新建本地脚本",
            "import": "导入本地脚本",
            "edit": "编辑脚本属性",
        }
        self.setWindowTitle(title_map.get(mode, "脚本配置"))
        self.setMinimumWidth(scaled_px(460, minimum=380))

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(14)

        form = QFormLayout()
        form.setSpacing(10)

        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("例如：清理缓存 / 关机前备份")
        form.addRow("脚本名称", self.name_edit)

        self.ext_combo = None
        self.path_edit = None
        if mode == "create":
            self.ext_combo = QComboBox()
            self.ext_combo.addItem("PowerShell (.ps1)", ".ps1")
            self.ext_combo.addItem("批处理 (.bat)", ".bat")
            self.ext_combo.addItem("Python (.py)", ".py")
            form.addRow("脚本类型", self.ext_combo)
            hint = QLabel("将创建在 {0} 目录中，创建后可直接在右侧编辑代码。".format(config.SCRIPTS_DIR))
            hint.setObjectName("hintLabel")
            hint.setWordWrap(True)
            form.addRow("", hint)
        else:
            path_row = QHBoxLayout()
            path_row.setSpacing(6)
            self.path_edit = QLineEdit()
            self.path_edit.setPlaceholderText("选择或输入本地脚本文件路径（.ps1 / .bat / .py / .exe）")
            browse_btn = AnimatedButton("浏览…", variant="mini")
            browse_btn.clicked.connect(self._browse_file)
            path_row.addWidget(self.path_edit, 1)
            path_row.addWidget(browse_btn)
            form.addRow("脚本路径", path_row)

        self.args_edit = QLineEdit()
        self.args_edit.setPlaceholderText("可选默认命令行参数，例如：--mode fast")
        form.addRow("默认参数", self.args_edit)

        wd_row = QHBoxLayout()
        wd_row.setSpacing(6)
        self.workdir_edit = QLineEdit()
        self.workdir_edit.setPlaceholderText("留空默认使用脚本所在目录")
        wd_btn = AnimatedButton("选择…", variant="mini")
        wd_btn.clicked.connect(self._browse_workdir)
        wd_row.addWidget(self.workdir_edit, 1)
        wd_row.addWidget(wd_btn)
        form.addRow("工作目录", wd_row)

        self.timeout_spin = QSpinBox()
        self.timeout_spin.setRange(10, 86400)
        self.timeout_spin.setSuffix(" 秒")
        self.timeout_spin.setValue(600)
        form.addRow("超时时间", self.timeout_spin)

        self.admin_check = QCheckBox("需要管理员权限运行")
        form.addRow("", self.admin_check)

        self.desc_edit = QLineEdit()
        self.desc_edit.setPlaceholderText("可选备注说明")
        form.addRow("备注", self.desc_edit)

        layout.addLayout(form)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self._ok_btn = buttons.button(QDialogButtonBox.Ok)
        cancel_btn = buttons.button(QDialogButtonBox.Cancel)
        if self._ok_btn is not None:
            self._ok_btn.setText("保存" if mode == "edit" else ("创建" if mode == "create" else "添加"))
            self._ok_btn.setObjectName("primary")
        if cancel_btn is not None:
            cancel_btn.setText("取消")
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        if self._script:
            self.name_edit.setText(str(self._script.get("name") or ""))
            if self.path_edit is not None:
                self.path_edit.setText(str(self._script.get("path") or ""))
            self.args_edit.setText(str(self._script.get("args") or ""))
            self.workdir_edit.setText(str(self._script.get("workdir") or ""))
            self.timeout_spin.setValue(int(self._script.get("timeout_sec") or 600))
            self.admin_check.setChecked(bool(self._script.get("require_admin", False)))
            self.desc_edit.setText(str(self._script.get("description") or ""))
        elif initial_path and self.path_edit is not None:
            self.path_edit.setText(str(initial_path))
            if not self.name_edit.text().strip():
                self.name_edit.setText(Path(initial_path).stem)

        self.name_edit.textChanged.connect(self._sync_ok)
        if self.path_edit is not None:
            self.path_edit.textChanged.connect(self._sync_ok)
        self._sync_ok()

    def _browse_file(self):
        start_dir = str(scripts.ensure_scripts_dir())
        if self.path_edit is not None and self.path_edit.text().strip():
            cand = scripts.resolve_script_path(self.path_edit.text().strip())
            if cand.parent.exists():
                start_dir = str(cand.parent)
        path, _ = QFileDialog.getOpenFileName(self, "选择本地脚本文件", start_dir, SCRIPT_FILE_FILTER)
        if not path:
            return
        self.path_edit.setText(path)
        if not self.name_edit.text().strip():
            self.name_edit.setText(Path(path).stem)

    def _browse_workdir(self):
        start_dir = self.workdir_edit.text().strip() or str(config.ROOT)
        folder = QFileDialog.getExistingDirectory(self, "选择工作目录", start_dir)
        if folder:
            self.workdir_edit.setText(folder)

    def _sync_ok(self):
        if self._ok_btn is None:
            return
        ok = bool(self.name_edit.text().strip())
        if self.path_edit is not None:
            ok = ok and bool(self.path_edit.text().strip())
        self._ok_btn.setEnabled(ok)

    def _on_accept(self):
        if self.path_edit is not None and not self.path_edit.text().strip():
            QMessageBox.warning(self, "路径不能为空", "请选择有效的本地脚本文件。")
            return
        if not self.name_edit.text().strip():
            QMessageBox.warning(self, "名称不能为空", "请填写脚本名称。")
            return
        self.accept()

    def values(self):
        return {
            "name": self.name_edit.text().strip(),
            "ext": str(self.ext_combo.currentData() or ".ps1") if self.ext_combo is not None else "",
            "path": self.path_edit.text().strip() if self.path_edit is not None else "",
            "args": self.args_edit.text().strip(),
            "workdir": self.workdir_edit.text().strip(),
            "timeout_sec": int(self.timeout_spin.value()),
            "require_admin": bool(self.admin_check.isChecked()),
            "description": self.desc_edit.text().strip(),
        }


class ScriptsPage(QWidget):
    """左侧「Script」页：集中浏览、编辑、执行本地脚本，并可一键添加到「运行」页。"""

    scripts_changed = Signal()
    run_requested = Signal(str)
    add_to_run_requested = Signal(str)
    open_path_requested = Signal(object)

    def __init__(self, log_fn=None, parent=None):
        super().__init__(parent)
        self._log = log_fn or (lambda *a, **k: None)
        self._scripts = []
        self._current_id = ""
        self._dirty = False
        self._loading_editor = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 12, 14, 10)
        outer.setSpacing(10)

        # -- 顶部栏 -----------------------------------------------------------
        bar = QFrame()
        bar.setObjectName("header")
        bar_layout = QHBoxLayout(bar)
        bar_layout.setContentsMargins(16, 10, 16, 10)
        bar_layout.setSpacing(8)

        title = QLabel("Script")
        title.setObjectName("title")
        self.count_label = QLabel("")
        self.count_label.setObjectName("hintLabel")
        bar_layout.addWidget(title)
        bar_layout.addWidget(self.count_label)
        bar_layout.addStretch(1)

        self.open_dir_btn = AnimatedButton("打开目录", variant="mini")
        self.open_dir_btn.setToolTip("在文件资源管理器中打开本地脚本目录 scripts/")
        self.open_dir_btn.clicked.connect(self._on_open_scripts_dir)

        self.refresh_btn = AnimatedButton("刷新", variant="mini")
        self.refresh_btn.setToolTip("重新扫描本地 scripts/ 目录与已导入脚本")
        self.refresh_btn.clicked.connect(self.reload)

        self.import_btn = AnimatedButton("导入脚本", variant="mini")
        self.import_btn.setToolTip("选择本机任意路径下的 .ps1 / .bat / .py / .exe 脚本")
        self.import_btn.clicked.connect(self._on_import_script)

        self.create_btn = AnimatedButton("+ 新建", variant="primary")
        self.create_btn.setObjectName("primary")
        self.create_btn.setToolTip("在 scripts/ 目录新建本地脚本")
        self.create_btn.clicked.connect(self._on_create_script)

        bar_layout.addWidget(self.open_dir_btn)
        bar_layout.addWidget(self.refresh_btn)
        bar_layout.addWidget(self.import_btn)
        bar_layout.addWidget(self.create_btn)
        outer.addWidget(bar)

        # -- 主体左右分栏 -----------------------------------------------------
        splitter = QSplitter(Qt.Horizontal)
        splitter.setChildrenCollapsible(False)
        splitter.setHandleWidth(8)
        self.splitter = splitter

        # 左侧：搜索 + 脚本列表
        left_panel = QFrame()
        left_panel.setObjectName("section")
        left_panel.setMinimumWidth(scaled_px(240, minimum=210))
        left_layout = QVBoxLayout(left_panel)
        left_layout.setContentsMargins(12, 12, 12, 12)
        left_layout.setSpacing(8)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("搜索本地脚本…")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self._apply_filter)
        left_layout.addWidget(self.search_edit)

        self.list_widget = QListWidget()
        self.list_widget.setObjectName("scriptList")
        self.list_widget.setSpacing(4)
        self.list_widget.setAlternatingRowColors(False)
        self.list_widget.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list_widget.setTextElideMode(Qt.ElideRight)
        self.list_widget.currentItemChanged.connect(self._on_selection_changed)
        enable_smooth_scroll(self.list_widget)
        left_layout.addWidget(self.list_widget, 1)

        dir_hint = ElidedLabel("目录：scripts/", min_width=80)
        dir_hint.setObjectName("hintLabel")
        dir_hint.setToolTip(str(config.SCRIPTS_DIR))
        left_layout.addWidget(dir_hint)
        splitter.addWidget(left_panel)

        # 右侧：详情 + 操作 + 代码预览/编辑
        right_panel = QFrame()
        right_panel.setObjectName("section")
        right_layout = QVBoxLayout(right_panel)
        right_layout.setContentsMargins(16, 14, 16, 14)
        right_layout.setSpacing(10)

        # 空态引导
        self.empty_box = QWidget()
        empty_lay = QVBoxLayout(self.empty_box)
        empty_lay.setAlignment(Qt.AlignCenter)
        empty_lay.setSpacing(10)
        empty_title = QLabel("还没有本地脚本")
        empty_title.setObjectName("sectionTitle")
        empty_title.setAlignment(Qt.AlignCenter)
        empty_desc = QLabel(
            "你可以点击右上角「+ 新建」在 scripts/ 中创建脚本，\n"
            "点击「导入脚本」添加本机任意脚本，或直接将 .ps1 / .bat / .py 文件放入 scripts/ 目录。"
        )
        empty_desc.setObjectName("hintLabel")
        empty_desc.setAlignment(Qt.AlignCenter)
        empty_desc.setWordWrap(True)
        empty_actions = QHBoxLayout()
        empty_actions.setAlignment(Qt.AlignCenter)
        empty_actions.setSpacing(8)
        empty_create = AnimatedButton("+ 新建脚本", variant="primary")
        empty_create.setObjectName("primary")
        empty_create.clicked.connect(self._on_create_script)
        empty_import = AnimatedButton("导入本地脚本", variant="mini")
        empty_import.clicked.connect(self._on_import_script)
        empty_actions.addWidget(empty_create)
        empty_actions.addWidget(empty_import)
        empty_lay.addWidget(empty_title)
        empty_lay.addWidget(empty_desc)
        empty_lay.addLayout(empty_actions)
        right_layout.addWidget(self.empty_box, 1)

        # 详情容器
        self.detail_box = QWidget()
        detail_lay = QVBoxLayout(self.detail_box)
        detail_lay.setContentsMargins(0, 0, 0, 0)
        detail_lay.setSpacing(10)

        head_row = QHBoxLayout()
        head_row.setSpacing(8)
        self.detail_name = ElidedLabel("", min_width=100)
        self.detail_name.setObjectName("sectionTitle")
        self.detail_badge = QLabel("")
        self.detail_badge.setObjectName("configPill")
        self.detail_source = QLabel("")
        self.detail_source.setObjectName("hintLabel")
        head_row.addWidget(self.detail_name, 1)
        head_row.addWidget(self.detail_badge)
        head_row.addWidget(self.detail_source)
        detail_lay.addLayout(head_row)

        action_row = QHBoxLayout()
        action_row.setSpacing(8)
        self.run_btn = AnimatedButton("立即运行", variant="primary")
        self.run_btn.setObjectName("primary")
        self.run_btn.clicked.connect(self._on_run_current)

        self.add_run_btn = AnimatedButton("添加到运行", variant="mini")
        self.add_run_btn.clicked.connect(self._on_add_to_run)

        self.edit_meta_btn = AnimatedButton("编辑属性", variant="mini")
        self.edit_meta_btn.clicked.connect(self._on_edit_meta)

        self.open_loc_btn = AnimatedButton("打开位置", variant="mini")
        self.open_loc_btn.clicked.connect(self._on_open_location)

        self.delete_btn = AnimatedButton("删除", variant="danger")
        self.delete_btn.setObjectName("danger")
        self.delete_btn.clicked.connect(self._on_delete_current)

        action_row.addWidget(self.run_btn)
        action_row.addWidget(self.add_run_btn)
        action_row.addWidget(self.edit_meta_btn)
        action_row.addWidget(self.open_loc_btn)
        action_row.addStretch(1)
        action_row.addWidget(self.delete_btn)
        detail_lay.addLayout(action_row)

        self.meta_label = QLabel("")
        self.meta_label.setObjectName("hintLabel")
        self.meta_label.setWordWrap(True)
        self.meta_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        detail_lay.addWidget(self.meta_label)

        editor_head = QHBoxLayout()
        editor_head.setSpacing(8)
        self.editor_title = QLabel("脚本内容")
        self.editor_title.setObjectName("hintLabel")
        self.save_code_btn = AnimatedButton("保存内容", variant="mini")
        self.save_code_btn.setEnabled(False)
        self.save_code_btn.clicked.connect(self._on_save_code)
        editor_head.addWidget(self.editor_title)
        editor_head.addStretch(1)
        editor_head.addWidget(self.save_code_btn)
        detail_lay.addLayout(editor_head)

        self.code_edit = QPlainTextEdit()
        self.code_edit.setObjectName("codeEditor")
        mono = QFont("Cascadia Mono, Consolas, Courier New, monospace")
        mono.setStyleHint(QFont.Monospace)
        mono.setPointSize(10)
        self.code_edit.setFont(mono)
        self.code_edit.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.code_edit.textChanged.connect(self._on_code_changed)
        detail_lay.addWidget(self.code_edit, 1)

        right_layout.addWidget(self.detail_box, 1)
        splitter.addWidget(right_panel)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([scaled_px(280, minimum=230), scaled_px(760, minimum=480)])
        outer.addWidget(splitter, 1)

        self._refresh_icons()
        scripts.ensure_example_scripts(only_if_empty=True)
        self.reload()

    def _refresh_icons(self):
        ic_sz = scaled_px(14, minimum=12)
        col = themes.icon_color(current_theme())
        self.open_dir_btn.setIcon(icons.make("folder", col, ic_sz))
        self.open_dir_btn.setIconSize(QSize(ic_sz, ic_sz))
        self.refresh_btn.setIcon(icons.make("refresh", col, ic_sz))
        self.refresh_btn.setIconSize(QSize(ic_sz, ic_sz))

    def refresh_theme(self):
        self._refresh_icons()

    def _current_script(self):
        for item in self._scripts:
            if item["id"] == self._current_id:
                return item
        return None

    def reload(self, select_id=None):
        keep_id = str(select_id or self._current_id or "")
        self._scripts = scripts.list_scripts(include_dir_scan=True)
        self.count_label.setText("共 {0} 个本地脚本".format(len(self._scripts)))
        self._rebuild_list(select_id=keep_id)

    def _rebuild_list(self, select_id=""):
        needle = self.search_edit.text().strip().lower()
        self.list_widget.blockSignals(True)
        self.list_widget.clear()
        target_row = -1
        for item in self._scripts:
            if needle:
                hay = "{0} {1} {2}".format(item["name"], item["path"], item.get("description", "")).lower()
                if needle not in hay:
                    continue
            ext_tag = (item.get("ext") or "").upper().lstrip(".") or "FILE"
            status_mark = "" if item.get("exists", True) else " [缺失]"
            src_mark = " · 目录扫描" if item.get("source") == "local_dir" else ""
            text = "{0}{1}\n[{2}] {3}{4}".format(
                item["name"], status_mark, ext_tag, item["path"], src_mark
            )
            lw_item = QListWidgetItem(text)
            lw_item.setData(Qt.UserRole, item["id"])
            lw_item.setToolTip(item["resolved_path"])
            lw_item.setSizeHint(QSize(0, scaled_px(50, minimum=44)))
            self.list_widget.addItem(lw_item)
            if item["id"] == select_id:
                target_row = self.list_widget.count() - 1
        self.list_widget.blockSignals(False)

        if self.list_widget.count() == 0:
            self._current_id = ""
            self.empty_box.show()
            self.detail_box.hide()
            return

        if target_row < 0:
            target_row = 0
        self.list_widget.setCurrentRow(target_row)
        chosen = self.list_widget.currentItem()
        if chosen is not None:
            self._show_script(str(chosen.data(Qt.UserRole) or ""))

    def _apply_filter(self, _text):
        self._rebuild_list(select_id=self._current_id)

    def _on_selection_changed(self, current, _previous):
        if current is None:
            return
        sid = str(current.data(Qt.UserRole) or "")
        if sid and sid != self._current_id:
            self._show_script(sid)

    def _show_script(self, script_id):
        self._current_id = script_id
        script = self._current_script()
        if script is None:
            self.empty_box.show()
            self.detail_box.hide()
            return
        self.empty_box.hide()
        self.detail_box.show()

        self.detail_name.setText(script["name"])
        ext = (script.get("ext") or "").lstrip(".").upper() or "SCRIPT"
        self.detail_badge.setText(ext)
        src_text = "已登记脚本" if script.get("source") == "registered" else "scripts/ 自动扫描"
        if not script.get("exists", True):
            src_text += " · 文件不存在"
        self.detail_source.setText(src_text)

        meta_parts = ["路径：{0}".format(script["resolved_path"])]
        if script.get("args"):
            meta_parts.append("默认参数：{0}".format(script["args"]))
        if script.get("workdir"):
            meta_parts.append("工作目录：{0}".format(script["workdir"]))
        meta_parts.append(
            "超时：{0}s{1}".format(
                script.get("timeout_sec", 600),
                " · 需管理员权限" if script.get("require_admin") else "",
            )
        )
        if script.get("description"):
            meta_parts.append("备注：{0}".format(script["description"]))
        self.meta_label.setText("\n".join(meta_parts))

        self.run_btn.setEnabled(bool(script.get("exists", True)))
        self.add_run_btn.setEnabled(bool(script.get("exists", True)))

        self._loading_editor = True
        self._dirty = False
        try:
            content, err = scripts.read_script_content(script)
            if content is not None:
                self.code_edit.setReadOnly(False)
                self.code_edit.setPlainText(content)
                self.editor_title.setText("脚本内容（可直接编辑并保存）")
            else:
                self.code_edit.setReadOnly(True)
                self.code_edit.setPlainText(err or "")
                self.editor_title.setText("脚本内容（只读）")
            self.save_code_btn.setEnabled(False)
        finally:
            self._loading_editor = False

    def _on_code_changed(self):
        if self._loading_editor or self.code_edit.isReadOnly():
            return
        self._dirty = True
        self.save_code_btn.setEnabled(True)

    def _on_save_code(self):
        script = self._current_script()
        if script is None or self.code_edit.isReadOnly():
            return False
        try:
            scripts.write_script_content(script, self.code_edit.toPlainText())
        except Exception as exc:
            QMessageBox.warning(self, "保存失败", str(exc))
            return False
        self._dirty = False
        self.save_code_btn.setEnabled(False)
        self._log("core", "info", "已保存本地脚本内容：{0}".format(script["name"]))
        return True

    def _on_open_scripts_dir(self):
        folder = scripts.ensure_scripts_dir()
        self.open_path_requested.emit(folder)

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
        self._log("core", "info", "已新建本地脚本：{0} ({1})".format(created["name"], created["path"]))
        self.reload(select_id=created["id"])
        self.scripts_changed.emit()

    def _on_import_script(self):
        start_dir = str(scripts.ensure_scripts_dir())
        path, _ = QFileDialog.getOpenFileName(self, "选择要导入的本地脚本", start_dir, SCRIPT_FILE_FILTER)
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
        self._log("core", "info", "已导入本地脚本：{0} ({1})".format(saved["name"], saved["path"]))
        self.reload(select_id=saved["id"])
        self.scripts_changed.emit()

    def _on_edit_meta(self):
        script = self._current_script()
        if script is None:
            return
        dlg = ScriptMetaDialog(mode="edit", script=script, parent=self)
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
                script_id=script["id"],
            )
        except Exception as exc:
            QMessageBox.warning(self, "更新属性失败", str(exc))
            return
        self._log("core", "info", "已更新脚本属性：{0}".format(saved["name"]))
        self.reload(select_id=saved["id"])
        self.scripts_changed.emit()

    def _on_open_location(self):
        script = self._current_script()
        if script is None:
            return
        p = Path(script["resolved_path"])
        target = p.parent if p.parent.exists() else scripts.ensure_scripts_dir()
        self.open_path_requested.emit(target)

    def _on_run_current(self):
        script = self._current_script()
        if script is None:
            return
        if self._dirty and not self.code_edit.isReadOnly():
            if not self._on_save_code():
                return
        self.run_requested.emit(script["task_key"])

    def _on_add_to_run(self):
        script = self._current_script()
        if script is None:
            return
        self.add_to_run_requested.emit(script["task_key"])

    def _on_delete_current(self):
        script = self._current_script()
        if script is None:
            return
        file_path = Path(script["resolved_path"])
        in_scripts_dir = scripts.is_inside_scripts_dir(file_path) and file_path.is_file()
        is_registered = script.get("source") == "registered"

        box = QMessageBox(self)
        box.setWindowTitle("删除脚本")
        box.setIcon(QMessageBox.Warning)
        box.setText("确定删除本地脚本「{0}」吗？".format(script["name"]))
        btn_file = None
        if in_scripts_dir and is_registered:
            box.setInformativeText("该脚本位于 scripts/ 目录，可选择仅移除登记或同时删除脚本文件。")
            box.addButton("仅从列表移除", QMessageBox.AcceptRole)
            btn_file = box.addButton("同时删除文件", QMessageBox.DestructiveRole)
        elif in_scripts_dir and not is_registered:
            box.setInformativeText("该脚本由 scripts/ 目录自动扫描发现，删除将移除该文件。")
            btn_file = box.addButton("删除脚本文件", QMessageBox.DestructiveRole)
        else:
            box.setInformativeText("外部路径脚本仅从列表移除，不会删除磁盘上的原始文件。")
            box.addButton("从列表移除", QMessageBox.AcceptRole)
        btn_cancel = box.addButton("取消", QMessageBox.RejectRole)
        box.setDefaultButton(btn_cancel)
        box.exec()
        clicked = box.clickedButton()
        if clicked is None or clicked == btn_cancel:
            return
        delete_file = bool(btn_file is not None and clicked == btn_file)
        ok, msg = scripts.delete_script(script["id"], delete_file=delete_file)
        if not ok:
            QMessageBox.warning(self, "删除失败", msg)
            return
        self._log("core", "info", "已删除脚本 {0}（{1}）".format(script["name"], msg))
        self.reload()
        self.scripts_changed.emit()
