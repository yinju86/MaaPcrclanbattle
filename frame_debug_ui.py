#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""逐帧调试小窗口：显示模拟器的逻辑帧和渲染帧。

独立于打轴链路：只读内存、不控制设备、不改任何执行状态。
"""

import threading

from PyQt5.QtCore import Qt, QThread, pyqtSignal
from PyQt5.QtWidgets import (QFrame, QHBoxLayout, QLabel, QPushButton,
                             QVBoxLayout, QWidget)

import frame_probe

_WINDOW_QSS = """
QWidget#frameDebugRoot {
    background: #f5f7fa;
    color: #172033;
    font-family: "Microsoft YaHei UI";
    font-size: 13px;
}
QLabel#frameTitle {
    font-size: 15px;
    font-weight: 600;
    color: #172033;
}
QLabel#frameDevice {
    font-size: 12px;
    color: #667085;
}
QLabel#frameDetail {
    font-size: 12px;
    color: #667085;
}
QLabel#frameHint {
    font-size: 11px;
    color: #98a2b3;
}
QFrame#frameStatBox {
    background: #ffffff;
    border: 1px solid #e1e7ef;
    border-radius: 10px;
}
QLabel#frameStatValue {
    font-size: 30px;
    font-weight: 600;
    color: #172033;
    font-family: "Consolas", "Microsoft YaHei UI";
}
QLabel#frameStatLabel {
    font-size: 12px;
    color: #667085;
}
QLabel#frameStatus {
    font-size: 13px;
}
QLabel#frameStatus[tone="idle"] { color: #667085; }
QLabel#frameStatus[tone="running"] { color: #1d4ed8; }
QLabel#frameStatus[tone="success"] { color: #047857; }
QLabel#frameStatus[tone="warn"] { color: #b45309; }
QLabel#frameStatus[tone="error"] { color: #b42318; }
QPushButton#miniButton {
    background: #f8fafc;
    border: 1px solid #e4e9f0;
    border-radius: 6px;
    padding: 0 9px;
    font-size: 11px;
    color: #475467;
}
QPushButton#miniButton:hover {
    background: #ffffff;
    border-color: #98a2b3;
}
QPushButton#miniButton:pressed {
    background: #f1f5f9;
}
QToolTip {
    background: #172033;
    color: #ffffff;
    border: none;
    padding: 4px 8px;
    font-size: 12px;
}
"""

_STATUS_TONES = {
    frame_probe.STATE_SCANNING: "idle",
    frame_probe.STATE_WAITING: "running",
    frame_probe.STATE_LIVE: "success",
    frame_probe.STATE_LOGIC_STALLED: "warn",
    frame_probe.STATE_FROZEN: "warn",
    frame_probe.STATE_LOST: "error",
    frame_probe.STATE_ERROR: "error",
}


def _repolish(widget):
    style = widget.style()
    if style is not None:
        style.unpolish(widget)
        style.polish(widget)


class _MonitorThread(QThread):
    status = pyqtSignal(str, str)
    frame = pyqtSignal(int, int, float)
    pid_found = pyqtSignal(int)

    def __init__(self, address, parent=None):
        super().__init__(parent)
        self.address = address
        self.stop_event = threading.Event()

    def stop(self):
        self.stop_event.set()

    def run(self):
        monitor = frame_probe.FrameMonitor(
            self.address, stop_event=self.stop_event,
            on_status=lambda state, text: self.status.emit(state, text),
            on_frame=lambda lframe, rframe, ltime: self.frame.emit(
                lframe, rframe, ltime),
            on_pid=lambda pid: self.pid_found.emit(int(pid)))
        monitor.run()


class FrameDebugWindow(QWidget):
    """小而独立的逐帧调试窗口（独立顶层窗口，不挡主界面操作）。"""

    def __init__(self, device_name="", device_address="", parent=None):
        super().__init__(parent)
        self.device_name = str(device_name or device_address or "设备")
        self.device_address = str(device_address or "")
        self._thread = None

        self.setWindowTitle(f"逐帧调试 · {self.device_name}")
        self.setObjectName("frameDebugRoot")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setAttribute(Qt.WA_DeleteOnClose, True)
        self.setStyleSheet(_WINDOW_QSS)
        self.setFixedSize(400, 236)
        self._build_ui()
        self._start_probe()

    # ------------------------------------------------------------ 界面
    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 12)
        layout.setSpacing(7)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(8)
        title = QLabel("逐帧调试")
        title.setObjectName("frameTitle")
        self.retry_button = QPushButton("重新探测")
        self.retry_button.setObjectName("miniButton")
        self.retry_button.setFixedHeight(24)
        self.retry_button.setCursor(Qt.PointingHandCursor)
        self.retry_button.setToolTip("重新扫描模拟器内存并锁定帧地址")
        self.retry_button.clicked.connect(self._start_probe)
        header.addWidget(title)
        header.addStretch(1)
        header.addWidget(self.retry_button)
        layout.addLayout(header)

        self.device_label = QLabel(self._device_text(None))
        self.device_label.setObjectName("frameDevice")
        self.device_label.setToolTip(self.device_address)
        layout.addWidget(self.device_label)

        self.status_label = QLabel("正在准备…")
        self.status_label.setObjectName("frameStatus")
        self.status_label.setProperty("tone", "idle")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)

        stats = QHBoxLayout()
        stats.setContentsMargins(0, 0, 0, 0)
        stats.setSpacing(10)
        self.logic_value = self._add_stat(stats, "逻辑帧")
        self.render_value = self._add_stat(stats, "渲染帧")
        layout.addLayout(stats)

        self.detail_label = QLabel("lTime — s")
        self.detail_label.setObjectName("frameDetail")
        layout.addWidget(self.detail_label)

        hint = QLabel("只读模拟器内存，独立于打轴，不影响执行")
        hint.setObjectName("frameHint")
        layout.addWidget(hint)
        layout.addStretch(1)

    def _add_stat(self, layout, label):
        box = QFrame()
        box.setObjectName("frameStatBox")
        box_layout = QVBoxLayout(box)
        box_layout.setContentsMargins(12, 8, 12, 8)
        box_layout.setSpacing(1)
        value = QLabel("—")
        value.setObjectName("frameStatValue")
        value.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        name = QLabel(label)
        name.setObjectName("frameStatLabel")
        box_layout.addWidget(value)
        box_layout.addWidget(name)
        layout.addWidget(box, 1)
        return value

    def _device_text(self, pid):
        text = self.device_name
        if (self.device_address
                and self.device_address != self.device_name):
            text = f"{text}（{self.device_address}）"
        if pid is not None:
            text += f" · PID {pid}"
        return text

    # ------------------------------------------------------------ 探测线程
    def _start_probe(self):
        self._stop_thread()
        self.logic_value.setText("—")
        self.render_value.setText("—")
        self.detail_label.setText("lTime — s")
        self.device_label.setText(self._device_text(None))
        self._set_status("正在查找模拟器进程…", "idle")

        thread = _MonitorThread(self.device_address)
        thread.status.connect(self._on_status)
        thread.frame.connect(self._on_frame)
        thread.pid_found.connect(self._on_pid)
        thread.finished.connect(thread.deleteLater)
        self._thread = thread
        thread.start()

    def _stop_thread(self):
        thread = self._thread
        self._thread = None
        if thread is None:
            return
        thread.stop()
        try:
            thread.status.disconnect(self._on_status)
            thread.frame.disconnect(self._on_frame)
            thread.pid_found.disconnect(self._on_pid)
        except Exception:
            pass
        # 扫描时每 64MB 检查一次停止标记，正常百毫秒级就能收尾
        if thread.isRunning():
            thread.wait(3000)

    def _on_pid(self, pid):
        if self.sender() is not self._thread:
            return
        self.device_label.setText(self._device_text(pid))

    def _on_status(self, state, text):
        if self.sender() is not self._thread:
            return
        tone = _STATUS_TONES.get(state, "idle")
        self._set_status(text, tone)

    def _on_frame(self, lframe, rframe, ltime):
        if self.sender() is not self._thread:
            return
        self.logic_value.setText(str(lframe))
        self.render_value.setText(str(rframe))
        self.detail_label.setText(f"lTime {ltime:.2f} s")

    def _set_status(self, text, tone):
        self.status_label.setText(text)
        self.status_label.setProperty("tone", tone)
        _repolish(self.status_label)

    # ------------------------------------------------------------ 生命周期
    def closeEvent(self, event):
        self._stop_thread()
        super().closeEvent(event)
