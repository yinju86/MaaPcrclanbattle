#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""执行台：以「跑轴」为核心的主界面。

和 MFAWPF 那套「任务队列 + 一堆通用设置」不同，这里只放这个项目真正要用的东西：

- 左边：多开模拟器的设备卡（各自独立的队列，可以同时跑）+ 按 BOSS 分组的轴列表
- 右边：实时进度（每台设备一眼看到跑到哪个节点）、日志、调试（截图 / 点击 / 查节点）

轴生成、分享码解码这些低频操作收进「轴生成 / 分享码…」按钮，打开原来的生成窗口，
不再占主界面。
"""

import json
import re
from pathlib import Path

import dll_guard

dll_guard.preload_msvcp()   # 先于 PyQt5：见 dll_guard 的说明

from PyQt5.QtCore import QSize, Qt, QThread, QTimer, QUrl, pyqtSignal
from PyQt5.QtGui import QDesktopServices, QImage, QPixmap
from PyQt5.QtWidgets import (QCheckBox, QComboBox, QFrame, QGridLayout,
                             QHBoxLayout, QHeaderView, QLabel, QLineEdit,
                             QListWidget, QListWidgetItem, QMessageBox,
                             QPlainTextEdit, QPushButton, QSplitter,
                             QTabWidget, QTableWidget, QTableWidgetItem,
                             QTreeWidget, QTreeWidgetItem, QVBoxLayout,
                             QWidget)

import runner
import session as session_mod

# 轴名开头一般是 BOSS 编号：D4 34067W / D1浮城-开关set-42302w / E5-xxx
_BOSS_RE = re.compile(r"^\s*(?:\d{5})?\s*([A-Za-z]{1,2}\d{1,2})")

_CARD_QSS = """
#deviceCard {
    border: 1px solid #c9ced6;
    border-radius: 6px;
    background: #fafbfc;
}
#deviceCard[selected="true"] {
    border: 2px solid #2f6fdd;
    background: #f2f6ff;
}
"""


def boss_group(name):
    """按 BOSS 编号分组：取轴名开头的 D4 / E5 之类；认不出来就归到「未分组」。"""
    match = _BOSS_RE.match(name or "")
    return match.group(1).upper() if match else "未分组"


class _ScanThread(QThread):
    done = pyqtSignal(list, str)

    def __init__(self, base_dir, parent=None):
        super().__init__(parent)
        self.base_dir = base_dir

    def run(self):
        try:
            devices = runner.Runner(self.base_dir).list_devices()
            self.done.emit(devices, "")
        except Exception as exc:                  # noqa: BLE001
            self.done.emit([], str(exc))


class _ImageLabel(QLabel):
    """按比例缩放的截图，点一下换算回原始坐标。"""

    clicked = pyqtSignal(int, int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(320, 180)
        self.setAlignment(Qt.AlignCenter)
        self.setStyleSheet("background:#1e1f22; color:#aaa;")
        self.setText("还没有截图")
        self._image_size = (0, 0)

    def set_frame(self, pixmap, size):
        self._image_size = size
        self.setPixmap(pixmap)

    def mousePressEvent(self, event):
        if self._image_size == (0, 0) or self.pixmap().isNull():
            return
        area = self.contentsRect()
        shown = self.pixmap().size()
        offset_x = area.x() + (area.width() - shown.width()) // 2
        offset_y = area.y() + (area.height() - shown.height()) // 2
        x = (event.x() - offset_x) * self._image_size[0] / max(shown.width(), 1)
        y = (event.y() - offset_y) * self._image_size[1] / max(shown.height(), 1)
        if 0 <= x < self._image_size[0] and 0 <= y < self._image_size[1]:
            self.clicked.emit(int(x), int(y))


class DeviceCard(QFrame):
    """一台设备一张卡：状态、当前轴、最近节点、队列、停止按钮。"""

    stop_clicked = pyqtSignal()

    def __init__(self, session, parent=None):
        super().__init__(parent)
        self.session = session
        self.setObjectName("deviceCard")

        grid = QGridLayout(self)
        grid.setContentsMargins(10, 6, 10, 6)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(2)

        self.name_label = QLabel(session.name)
        self.name_label.setStyleSheet("font-weight:600;")
        self.addr_label = QLabel(session.address)
        self.addr_label.setStyleSheet("color:#777; font-size:11px;")
        self.state_label = QLabel(session.state)
        self.state_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        grid.addWidget(self.name_label, 0, 0)
        grid.addWidget(self.addr_label, 0, 1)
        grid.addWidget(self.state_label, 0, 2)

        self.task_label = QLabel("")
        grid.addWidget(self.task_label, 1, 0, 1, 3)

        self.node_label = QLabel("")
        self.node_label.setWordWrap(False)
        self.node_label.setStyleSheet("color:#3a3f47; font-size:11px;")
        grid.addWidget(self.node_label, 2, 0, 1, 3)

        self.queue_label = QLabel("")
        self.queue_label.setStyleSheet("color:#777; font-size:11px;")
        grid.addWidget(self.queue_label, 3, 0, 1, 2)

        self.stop_button = QPushButton("停止")
        self.stop_button.setFixedSize(56, 24)
        self.stop_button.clicked.connect(self.stop_clicked)
        grid.addWidget(self.stop_button, 3, 2, Qt.AlignRight)

        grid.setColumnStretch(0, 0)
        grid.setColumnStretch(1, 1)
        grid.setColumnMinimumWidth(0, 96)
        self.refresh()

    def refresh(self):
        s = self.session
        self.state_label.setText(s.state)
        color = {
            session_mod.STATE_RUNNING: "#b45309",
            session_mod.STATE_READY: "#15803d",
            session_mod.STATE_ERROR: "#b91c1c",
        }.get(s.state, "#6b7280")
        self.state_label.setStyleSheet(f"color:{color}; font-weight:600;")

        self.task_label.setText(f"当前：{s.current}" if s.current else "当前：—")
        if s.node:
            text = f"节点：{s.node}"
            if s.node_text:
                text += f"　{s.node_text}"
            self.node_label.setText(text)
        else:
            self.node_label.setText("")
        bits = []
        if s.queue_len:
            bits.append(f"排队 {s.queue_len}")
        bits.append(f"完成 {s.done_count} / 失败 {s.fail_count}")
        self.queue_label.setText("　".join(bits))
        self.stop_button.setEnabled(s.current != "")


class CockpitWindow(QWidget):
    def __init__(self, base_dir=None, generator_factory=None, parent=None):
        super().__init__(parent)
        self.base_dir = Path(base_dir) if base_dir else Path.cwd()
        self.generator_factory = generator_factory
        self._generator_window = None
        self._scan_thread = None
        self._cards = {}
        self._rows = {}
        self._sessions = []
        # 调试模式的共享开关：每次启动新建（默认关闭、不保存上次状态）
        self.debug_options = runner.DebugOptions()

        self.setWindowTitle("MaaPcrclanbattle 执行台")
        self.resize(1180, 760)
        self.setStyleSheet(_CARD_QSS)
        self._build_ui()

        self._shot_timer = QTimer(self)
        self._shot_timer.setInterval(1000)
        self._shot_timer.timeout.connect(self._auto_shot)

        QTimer.singleShot(0, self.reload_axes)
        QTimer.singleShot(0, self.scan_devices)

    # ============================================================ 界面骨架
    def _build_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(10, 10, 10, 10)
        outer.setSpacing(8)

        bar = QHBoxLayout()
        title = QLabel("执行台")
        title.setStyleSheet("font-size:16px; font-weight:600;")
        bar.addWidget(title)
        bar.addStretch(1)
        # 调试模式：默认关闭，每次打开都重置；开启后每次点击前的那一帧存到 debug/clicks
        self.debug_mode_box = QCheckBox("调试模式（存点击前帧）")
        self.debug_mode_box.setChecked(False)
        self.debug_mode_box.setToolTip(
            "开启后，每次点击发出前的画面会存到 debug/clicks/；"
            "默认关闭，每次启动都会重置为关闭")
        self.debug_mode_box.toggled.connect(self._on_debug_mode_toggled)
        bar.addWidget(self.debug_mode_box)
        self.scan_button = QPushButton("扫描设备")
        self.scan_button.clicked.connect(self.scan_devices)
        self.stop_all_button = QPushButton("全部停止")
        self.stop_all_button.clicked.connect(self.stop_all)
        self.generator_button = QPushButton("轴生成 / 分享码…")
        self.generator_button.clicked.connect(self.open_generator)
        bar.addWidget(self.scan_button)
        bar.addWidget(self.stop_all_button)
        bar.addWidget(self.generator_button)
        outer.addLayout(bar)

        splitter = QSplitter(Qt.Horizontal)
        splitter.addWidget(self._build_left())
        splitter.addWidget(self._build_right())
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 4)
        outer.addWidget(splitter, 1)

        self.status_label = QLabel("启动中…")
        self.status_label.setStyleSheet("color:#666;")
        outer.addWidget(self.status_label)

    def _build_left(self):
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 8, 0)
        layout.setSpacing(6)

        layout.addWidget(QLabel("设备（多开并行，各自排队）"))
        self.device_list = QListWidget()
        self.device_list.setSelectionMode(QListWidget.SingleSelection)
        self.device_list.setSpacing(4)
        self.device_list.setMinimumHeight(250)
        self.device_list.currentRowChanged.connect(self._on_device_selected)
        layout.addWidget(self.device_list, 3)

        layout.addWidget(QLabel("轴（按 BOSS 分组）"))
        self.search_box = QLineEdit()
        self.search_box.setPlaceholderText("搜索轴名…")
        self.search_box.textChanged.connect(self._filter_axes)
        layout.addWidget(self.search_box)

        self.axis_tree = QTreeWidget()
        self.axis_tree.setHeaderHidden(True)
        self.axis_tree.itemDoubleClicked.connect(lambda *_: self.dispatch_selected())
        layout.addWidget(self.axis_tree, 4)

        row = QHBoxLayout()
        self.dispatch_button = QPushButton("派发到选中设备")
        self.dispatch_button.clicked.connect(self.dispatch_selected)
        self.reload_button = QPushButton("刷新轴")
        self.reload_button.clicked.connect(self.reload_axes)
        row.addWidget(self.dispatch_button, 1)
        row.addWidget(self.reload_button)
        layout.addLayout(row)
        return panel

    def _build_right(self):
        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_progress_tab(), "实时进度")
        self.tabs.addTab(self._build_log_tab(), "日志")
        self.tabs.addTab(self._build_debug_tab(), "调试")
        return self.tabs

    def _build_progress_tab(self):
        self.progress_table = QTableWidget(0, 5)
        self.progress_table.setHorizontalHeaderLabels(
            ["设备", "状态", "当前轴", "最近节点", "队列"])
        self.progress_table.verticalHeader().setVisible(False)
        self.progress_table.setEditTriggers(QTableWidget.NoEditTriggers)
        header = self.progress_table.horizontalHeader()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.Interactive)
        header.setSectionResizeMode(1, QHeaderView.Interactive)
        header.setSectionResizeMode(2, QHeaderView.Interactive)
        header.setSectionResizeMode(3, QHeaderView.Stretch)
        header.setSectionResizeMode(4, QHeaderView.ResizeToContents)
        self.progress_table.setColumnWidth(0, 120)
        self.progress_table.setColumnWidth(1, 76)
        self.progress_table.setColumnWidth(2, 190)
        self.progress_table.setStyleSheet(
            "QTableWidget::item { padding: 2px 8px; }")
        return self.progress_table

    def _build_log_tab(self):
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(3000)
        self.log_view.setPlaceholderText("运行日志")
        layout.addWidget(self.log_view, 1)
        row = QHBoxLayout()
        clear = QPushButton("清空日志")
        clear.clicked.connect(self.log_view.clear)
        row.addStretch(1)
        row.addWidget(clear)
        layout.addLayout(row)
        return panel

    def _build_debug_tab(self):
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)

        row = QHBoxLayout()
        row.addWidget(QLabel("设备："))
        self.debug_box = QComboBox()
        row.addWidget(self.debug_box, 1)
        self.shot_button = QPushButton("截图")
        self.shot_button.clicked.connect(self.take_shot)
        row.addWidget(self.shot_button)
        self.auto_shot_box = QCheckBox("每秒刷新")
        self.auto_shot_box.toggled.connect(self._toggle_auto_shot)
        row.addWidget(self.auto_shot_box)
        self.open_dir_button = QPushButton("点击帧目录")
        self.open_dir_button.setToolTip("打开 debug/clicks（调试模式保存的点击前帧）")
        self.open_dir_button.clicked.connect(self.open_click_dir)
        row.addWidget(self.open_dir_button)
        layout.addLayout(row)

        self.shot_label = _ImageLabel()
        self.shot_label.clicked.connect(self.click_device)
        layout.addWidget(self.shot_label, 3)

        self.debug_hint = QLabel("点画面 = 点设备（会按原图坐标换算）；执行中的设备请先停止再调试。")
        self.debug_hint.setWordWrap(True)
        self.debug_hint.setStyleSheet("color:#666;")
        layout.addWidget(self.debug_hint)

        node_row = QHBoxLayout()
        node_row.addWidget(QLabel("节点："))
        self.node_box = QLineEdit()
        self.node_box.setPlaceholderText("pipeline 节点名，例如 34067Wtc_0")
        node_row.addWidget(self.node_box, 1)
        node_button = QPushButton("查看定义")
        node_button.clicked.connect(self.show_node_data)
        node_row.addWidget(node_button)
        layout.addLayout(node_row)

        self.node_view = QPlainTextEdit()
        self.node_view.setReadOnly(True)
        self.node_view.setMaximumHeight(160)
        self.node_view.setPlaceholderText("节点的 pipeline 定义（JSON）")
        layout.addWidget(self.node_view, 1)
        return panel

    # ============================================================ 设备
    def scan_devices(self):
        if self._scan_thread is not None and self._scan_thread.isRunning():
            return
        self.scan_button.setEnabled(False)
        self.status_label.setText("正在扫描 ADB 设备…")
        self._scan_thread = _ScanThread(self.base_dir, self)
        self._scan_thread.done.connect(self._on_scanned)
        self._scan_thread.start()

    def _on_scanned(self, devices, error):
        self.scan_button.setEnabled(True)
        if error:
            self.status_label.setText(f"扫描失败：{error}")
            self.append_log(None, f"扫描设备失败：{error}")
            return

        existing = {s.address: s for s in self._sessions}
        new_sessions = []
        for device in devices:
            found = existing.pop(device["address"], None)
            if found is None:
                found = session_mod.DeviceSession(
                    device, self.base_dir, debug=self.debug_options, parent=self)
                found.changed.connect(self._on_session_changed)
                found.log_message.connect(
                    lambda message, sess=found: self.append_log(sess, message))
            else:
                found.device = device
            new_sessions.append(found)

        for leftover in existing.values():
            leftover.shutdown()

        self._sessions = new_sessions
        self._rebuild_device_area()
        if devices:
            self.status_label.setText(f"找到 {len(devices)} 台设备")
        else:
            self.status_label.setText("没有找到 ADB 设备：先启动模拟器再点「扫描设备」")
            self.append_log(None, "没有找到 ADB 设备。确认模拟器已启动、ADB 没被其他程序占用。")

    def _rebuild_device_area(self):
        self.device_list.clear()
        self.debug_box.clear()
        self._cards.clear()

        for row, sess in enumerate(self._sessions):
            card = DeviceCard(sess, self)
            card.stop_clicked.connect(sess.stop)
            item = QListWidgetItem()
            item.setSizeHint(QSize(0, 116))
            self.device_list.addItem(item)
            self.device_list.setItemWidget(item, card)
            self._cards[sess.address] = card
            self.debug_box.addItem(f"{sess.name}（{sess.address}）", sess.address)

        self.progress_table.setRowCount(len(self._sessions))
        self._rows = {}
        for row, sess in enumerate(self._sessions):
            self._rows[sess.address] = row
            for col in range(5):
                self.progress_table.setItem(row, col, QTableWidgetItem(""))
        if self._sessions:
            self.device_list.setCurrentRow(0)
        self._refresh_progress()

    def _on_device_selected(self, row):
        for index, sess in enumerate(self._sessions):
            card = self._cards.get(sess.address)
            if card is None:
                continue
            card.setProperty("selected", "true" if index == row else "false")
            card.style().unpolish(card)
            card.style().polish(card)
        if 0 <= row < len(self._sessions):
            self.debug_box.setCurrentIndex(row)

    def current_session(self):
        row = self.device_list.currentRow()
        if 0 <= row < len(self._sessions):
            return self._sessions[row]
        return None

    def debug_session(self):
        address = self.debug_box.currentData()
        for sess in self._sessions:
            if sess.address == address:
                return sess
        return self.current_session()

    # ============================================================ 轴列表
    def reload_axes(self):
        tasks = runner.load_tasks(self.base_dir)
        self.axis_tree.clear()

        groups = {}
        for name, entry in tasks:
            groups.setdefault(boss_group(name), []).append((name, entry))

        for boss in sorted(groups, key=lambda key: (key == "未分组", key)):
            root = QTreeWidgetItem([f"{boss}（{len(groups[boss])}）"])
            root.setFlags(root.flags() & ~Qt.ItemIsSelectable)
            for name, entry in sorted(groups[boss], key=lambda pair: pair[0].lower()):
                child = QTreeWidgetItem([name])
                child.setData(0, Qt.UserRole, entry)
                child.setData(0, Qt.UserRole + 1, name)
                root.addChild(child)
            self.axis_tree.addTopLevelItem(root)
            root.setExpanded(boss != "未分组")

        self._filter_axes(self.search_box.text())
        self.status_label.setText(f"共 {len(tasks)} 条轴")

    def _filter_axes(self, text):
        text = (text or "").strip().lower()
        for index in range(self.axis_tree.topLevelItemCount()):
            root = self.axis_tree.topLevelItem(index)
            visible_children = 0
            for child_index in range(root.childCount()):
                child = root.child(child_index)
                match = not text or text in child.text(0).lower()
                child.setHidden(not match)
                visible_children += int(match)
            root.setHidden(visible_children == 0)
            if text and visible_children:
                root.setExpanded(True)

    def dispatch_selected(self):
        item = self.axis_tree.currentItem()
        if item is None or item.childCount():
            QMessageBox.information(self, "执行台", "在下面选一条具体的轴（展开分组里那一行）。")
            return
        sess = self.current_session()
        if sess is None:
            QMessageBox.information(self, "执行台", "先在左上角点一台设备，再派发。")
            return

        name = item.data(0, Qt.UserRole + 1)
        entry = item.data(0, Qt.UserRole)
        sess.dispatch(name, entry)
        self.tabs.setCurrentIndex(0)
        self.append_log(sess, f"已派发：{name}")

    def _on_debug_mode_toggled(self, checked):
        self.debug_options.enabled = bool(checked)
        target = self.base_dir / "debug" / "clicks"
        if checked:
            self.append_log(None, f"调试模式已开启：每次点击前的一帧会存到 {target}")
            self.status_label.setText(f"调试模式：开（点击前帧 → {target}）")
        else:
            self.append_log(None, "调试模式已关闭")
            self.status_label.setText("调试模式：关")

    def open_click_dir(self):
        target = self.base_dir / "debug" / "clicks"
        target.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))

    # ============================================================ 进度/日志
    def _on_session_changed(self):
        sess = self.sender()
        if not isinstance(sess, session_mod.DeviceSession):
            return
        card = self._cards.get(sess.address)
        if card is not None:
            card.refresh()
        self._refresh_progress()

    def _refresh_progress(self):
        for sess in self._sessions:
            row = self._rows.get(sess.address)
            if row is None:
                continue
            values = [
                sess.name,
                sess.state,
                sess.current or "—",
                f"{sess.node} {sess.node_text}".strip() or "—",
                str(sess.queue_len) if sess.queue_len else "",
            ]
            for col, value in enumerate(values):
                item = self.progress_table.item(row, col)
                if item is not None and item.text() != value:
                    item.setText(value)

    def append_log(self, sess, message):
        prefix = f"[{sess.name}] " if sess is not None else ""
        self.log_view.appendPlainText(prefix + message)

    def stop_all(self):
        stopped = 0
        for sess in self._sessions:
            if sess.current:
                sess.stop()
                stopped += 1
        self.append_log(None, f"已请求停止 {stopped} 台设备" if stopped else "当前没有在跑的轴")

    # ============================================================ 调试
    def _toggle_auto_shot(self, enabled):
        if enabled:
            self._shot_timer.start()
            self.take_shot()
        else:
            self._shot_timer.stop()

    def _auto_shot(self):
        sess = self.debug_session()
        if sess is None or sess.busy:
            return
        self.take_shot(silent=True)

    def take_shot(self, silent=False):
        sess = self.debug_session()
        if sess is None:
            if not silent:
                self.debug_hint.setText("先扫描设备。")
            return
        if sess.busy:
            if not silent:
                self.debug_hint.setText("这台设备正在跑轴，先停止再截图/点击。")
            return
        target = sess.runner
        if target is None or not target.ready:
            if not silent:
                self.debug_hint.setText("这台设备还没连接：派发一条轴，等它连上再来调试。")
            return

        try:
            frame = target.screencap()
        except runner.RunnerError as exc:
            self.debug_hint.setText(str(exc))
            return

        if frame is None or getattr(frame, "size", 0) == 0:
            if not silent:
                self.debug_hint.setText("截图是空的。")
            return

        height, width = frame.shape[0], frame.shape[1]
        image = QImage(frame.data, width, height, frame.strides[0],
                       QImage.Format_RGB888).rgbSwapped().copy()
        pixmap = QPixmap.fromImage(image)
        scaled = pixmap.scaled(self.shot_label.size(), Qt.KeepAspectRatio,
                               Qt.SmoothTransformation)
        self.shot_label.set_frame(scaled, (width, height))
        if not silent:
            self.debug_hint.setText(f"{sess.name}：{width}×{height}，点画面可直接点击设备。")

    def click_device(self, x, y):
        sess = self.debug_session()
        if sess is None or sess.busy:
            return
        target = sess.runner
        if target is None or not target.ready:
            return
        try:
            target.click(x, y)
            self.debug_hint.setText(f"已点击 ({x}, {y})")
        except runner.RunnerError as exc:
            self.debug_hint.setText(str(exc))

    def show_node_data(self):
        sess = self.debug_session()
        name = self.node_box.text().strip()
        if not name:
            return
        if sess is None or sess.runner is None:
            self.node_view.setPlainText("还没有已连接的设备。")
            return
        try:
            data = sess.runner.node_data(name)
        except runner.RunnerError as exc:
            self.node_view.setPlainText(str(exc))
            return
        self.node_view.setPlainText(
            json.dumps(data, ensure_ascii=False, indent=2) if data else "没有这条节点。")

    # ============================================================ 生成窗口
    def open_generator(self):
        if self.generator_factory is None:
            QMessageBox.information(self, "执行台", "生成窗口没有配置。")
            return
        window = self._generator_window
        if window is not None:
            window.show()
            window.raise_()
            window.activateWindow()
            return
        window = self.generator_factory()
        window.setAttribute(Qt.WA_DeleteOnClose, True)
        window.destroyed.connect(self._on_generator_closed)
        self._generator_window = window
        window.show()

    def _on_generator_closed(self, *_args):
        self._generator_window = None
        self.reload_axes()

    def closeEvent(self, event):
        for sess in self._sessions:
            sess.shutdown()
        window = self._generator_window
        if window is not None:
            window.close()
        super().closeEvent(event)
