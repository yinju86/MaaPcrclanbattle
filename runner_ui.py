#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""脚本运行面板：MFAWPF 界面部分的替代品。

只做四件事：选设备 → 选脚本 → 执行 → 看日志。设备扫描和执行都放在子线程里，
避免扫 ADB / 加载 OCR 模型时窗口假死。
"""

import time
from pathlib import Path

from PyQt5.QtCore import QThread, pyqtSignal, QTimer
from PyQt5.QtWidgets import (QComboBox, QDialog, QHBoxLayout, QLabel,
                             QMessageBox, QPlainTextEdit, QPushButton,
                             QVBoxLayout)

import runner


class _ScanWorker(QThread):
    """扫描 ADB 设备。Toolkit 在首次调用时才会初始化，这里也一并完成。"""

    done = pyqtSignal(list, str)   # devices, 错误信息

    def __init__(self, base_dir, parent=None):
        super().__init__(parent)
        self.base_dir = base_dir

    def run(self):
        try:
            devices = runner.Runner(self.base_dir).list_devices()
            self.done.emit(devices, "")
        except Exception as exc:
            self.done.emit([], str(exc))


class _RunWorker(QThread):
    """连接设备 → 加载资源 → 跑一条脚本。"""

    log = pyqtSignal(str)
    done = pyqtSignal(bool, str)   # 是否成功, 错误信息

    def __init__(self, base_dir, device, entry, parent=None):
        super().__init__(parent)
        self.base_dir = base_dir
        self.device = device
        self.entry = entry
        self._runner = None

    def run(self):
        ok = False
        error = ""
        self._runner = runner.Runner(self.base_dir, log=self.log.emit)
        try:
            self._runner.connect(self.device)
            self._runner.load_resource()
            ok = self._runner.run(self.entry)
        except runner.RunnerError as exc:
            error = str(exc)
        except Exception as exc:                 # noqa: BLE001
            error = f"{type(exc).__name__}: {exc}"
        finally:
            self._runner = None
        self.done.emit(ok, error)

    def request_stop(self):
        target = self._runner
        if target is not None:
            target.stop()


class RunnerDialog(QDialog):
    """菜单「脚本运行」打开的窗口。"""

    def __init__(self, base_dir=None, parent=None):
        super().__init__(parent)
        self.base_dir = Path(base_dir) if base_dir else Path.cwd()
        self._scan_worker = None
        self._run_worker = None

        self.setWindowTitle("脚本运行")
        self.resize(760, 520)
        self._build_ui()
        QTimer.singleShot(0, self.reload_devices)
        QTimer.singleShot(0, self.reload_tasks)

    # ------------------------------------------------------------ 界面
    def _build_ui(self):
        outer = QVBoxLayout(self)

        row1 = QHBoxLayout()
        row1.addWidget(QLabel("设备："))
        self.device_box = QComboBox()
        self.device_box.setMinimumWidth(320)
        row1.addWidget(self.device_box, 1)
        self.scan_button = QPushButton("刷新设备")
        self.scan_button.clicked.connect(self.reload_devices)
        row1.addWidget(self.scan_button)
        outer.addLayout(row1)

        row2 = QHBoxLayout()
        row2.addWidget(QLabel("脚本："))
        self.task_box = QComboBox()
        self.task_box.setMinimumWidth(320)
        row2.addWidget(self.task_box, 1)
        self.task_button = QPushButton("刷新脚本")
        self.task_button.clicked.connect(self.reload_tasks)
        row2.addWidget(self.task_button)
        outer.addLayout(row2)

        tip = QLabel("执行前请先选好人物、停在预备挑战界面（或暂停界面）。"
                     "本工具只负责点 SET / UB，不负责选人。")
        tip.setWordWrap(True)
        outer.addWidget(tip)

        row3 = QHBoxLayout()
        self.start_button = QPushButton("开始执行")
        self.start_button.clicked.connect(self.start_run)
        self.stop_button = QPushButton("停止")
        self.stop_button.setEnabled(False)
        self.stop_button.clicked.connect(self.stop_run)
        self.status_label = QLabel("")
        row3.addWidget(self.start_button)
        row3.addWidget(self.stop_button)
        row3.addWidget(self.status_label, 1)
        outer.addLayout(row3)

        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setPlaceholderText("执行日志会显示在这里")
        outer.addWidget(self.log_view, 1)

    # ------------------------------------------------------------ 数据
    def reload_devices(self):
        if self._scan_worker is not None and self._scan_worker.isRunning():
            return
        self.device_box.clear()
        self.device_box.addItem("正在扫描 ADB 设备…", None)
        self.scan_button.setEnabled(False)
        self._scan_worker = _ScanWorker(self.base_dir, self)
        self._scan_worker.done.connect(self._on_devices)
        self._scan_worker.start()

    def _on_devices(self, devices, error):
        self.scan_button.setEnabled(True)
        self.device_box.clear()
        if error:
            self.device_box.addItem(f"扫描失败：{error}", None)
            self.append_log(f"扫描设备失败：{error}")
            return
        if not devices:
            self.device_box.addItem("没有找到 ADB 设备，先启动模拟器再刷新", None)
            self.append_log("没有找到 ADB 设备。确认模拟器已启动、ADB 没有被别的程序占用。")
            return
        for device in devices:
            label = f"{device.get('name') or device.get('address')}（{device.get('address')}）"
            self.device_box.addItem(label, device)
        self.append_log(f"找到 {len(devices)} 台设备。")

    def reload_tasks(self):
        self.task_box.clear()
        tasks = runner.load_tasks(self.base_dir)
        if not tasks:
            self.task_box.addItem("还没有生成过脚本", None)
            return
        for name, entry in tasks:
            self.task_box.addItem(name, entry)

    def append_log(self, message):
        stamp = time.strftime("%H:%M:%S")
        self.log_view.appendPlainText(f"[{stamp}] {message}")

    # ------------------------------------------------------------ 执行
    def start_run(self):
        device = self.device_box.currentData()
        entry = self.task_box.currentData()
        if not device:
            QMessageBox.information(self, "脚本运行", "先选一台设备（没有就启动模拟器后刷新）。")
            return
        if not entry:
            QMessageBox.information(self, "脚本运行", "先选一条脚本（用「生成脚本」生成）。")
            return

        self.start_button.setEnabled(False)
        self.stop_button.setEnabled(True)
        self.scan_button.setEnabled(False)
        self.status_label.setText("执行中…")
        self.log_view.clear()
        self.append_log(f"目标：{self.task_box.currentText()} / {entry}")

        self._run_worker = _RunWorker(self.base_dir, device, entry, self)
        self._run_worker.log.connect(self.append_log)
        self._run_worker.done.connect(self._on_run_done)
        self._run_worker.start()

    def stop_run(self):
        if self._run_worker is not None:
            self._run_worker.request_stop()
            self.status_label.setText("正在停止…")

    def _on_run_done(self, ok, error):
        self.start_button.setEnabled(True)
        self.stop_button.setEnabled(False)
        self.scan_button.setEnabled(True)
        if error:
            self.status_label.setText("失败")
            self.append_log(f"失败：{error}")
        elif ok:
            self.status_label.setText("完成")
            self.append_log("执行完成。")
        else:
            self.status_label.setText("未成功")
            self.append_log("任务没有成功结束（识别没命中或中途被停止）。")

    def closeEvent(self, event):
        worker = self._run_worker
        if worker is not None and worker.isRunning():
            answer = QMessageBox.question(
                self, "脚本运行", "任务还在执行，确定要关闭并停止吗？",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if answer != QMessageBox.Yes:
                event.ignore()
                return
            worker.request_stop()
            worker.wait(5000)
        super().closeEvent(event)
