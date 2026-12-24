#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""执行台：以「跑轴」为核心的主界面。

界面按主流程分成三栏：

- 左栏：设备列表，选一台设备当派发目标；
- 中栏：按 BOSS 分组的轴库 + 固定的派发操作栏；
- 右栏：所选设备的执行详情、日志和调试入口。

轴生成、分享码解码这些低频操作收进顶栏按钮，打开原来的生成窗口。
设备会话、执行器都在 session.py / runner.py，这里只负责展示和派发。
"""

import json
import re
from pathlib import Path

import dll_guard

dll_guard.preload_msvcp()   # 先于 PyQt5：见 dll_guard 的说明

from PyQt5.QtCore import (QEvent, QPoint, QRect, QSize, Qt, QThread, QTimer,
                          QUrl, pyqtSignal)
from PyQt5.QtGui import (QColor, QDesktopServices, QFontMetrics, QImage, QIntValidator,
                         QPixmap, QTextCharFormat, QTextCursor)
from PyQt5.QtWidgets import (QAbstractItemView, QApplication, QButtonGroup, QCheckBox,
                             QComboBox, QFrame, QHBoxLayout, QInputDialog, QLabel,
                             QLayout, QLineEdit, QListWidget, QListWidgetItem,
                             QMessageBox, QPlainTextEdit, QPushButton, QScrollArea,
                             QSizePolicy, QSplitter, QStackedWidget, QVBoxLayout,
                             QWidget)

import atl
import pipeline
import runner
import session as session_mod

# 轴名开头一般是 BOSS 编号：D4 34067W / D1浮城-开关set-42302w / E5-xxx
# 只取字母后的第一位 1~5（如 D252506w 属于 D2、D434616w 属于 D4）
_BOSS_RE = re.compile(r"^\s*(?:通用版)?\s*(?:\d{5})?\s*[A-Za-z]*?([1-5])")
_BOSS_ORDER = ("D1", "D2", "D3", "D4", "D5", "其他")

# 派发前截图耗时检测：取 3 次中位数，超过阈值弹确认框（避免影响打轴时机）
SHOT_SAMPLES = 3
SHOT_MS_WARN = 200

_QSS = """
QWidget#cockpitRoot {
    background: #f5f7fa;
    color: #172033;
    font-family: "Microsoft YaHei UI";
    font-size: 13px;
}
QFrame#topBar {
    background: #ffffff;
    border: none;
    border-bottom: 1px solid #e4e9f0;
}
QLabel#appTitle {
    font-size: 18px;
    font-weight: 600;
    color: #172033;
}
QLabel#appSummary {
    font-size: 12px;
    color: #667085;
}
QFrame#panel {
    background: #ffffff;
    border: 1px solid #e1e7ef;
    border-radius: 10px;
}
QLabel#sectionTitle {
    font-size: 14px;
    font-weight: 600;
    color: #172033;
}
QLabel#sectionHint {
    font-size: 11px;
    color: #98a2b3;
}
QLabel#countBadge {
    background: #f2f4f7;
    color: #667085;
    border-radius: 9px;
    padding: 0 8px;
    font-size: 11px;
}
QPushButton {
    background: #ffffff;
    color: #344054;
    border: 1px solid #cbd5e1;
    border-radius: 6px;
    padding: 0 12px;
    font-size: 12px;
}
QPushButton:hover {
    background: #f8fafc;
    border-color: #98a2b3;
}
QPushButton:pressed {
    background: #f1f5f9;
}
QPushButton:disabled {
    background: #f8fafc;
    color: #98a2b3;
    border-color: #e4e9f0;
}
QPushButton#dangerButton {
    color: #b42318;
    border-color: #f0b4b4;
    background: #ffffff;
}
QPushButton#dangerButton:hover {
    background: #fff5f5;
    border-color: #e89595;
}
QPushButton#dangerButton:disabled {
    color: #98a2b3;
    border-color: #e4e9f0;
    background: #f8fafc;
}
QPushButton#compactButton, QPushButton#miniButton {
    padding: 0 9px;
    font-size: 11px;
    color: #475467;
}
QPushButton#miniButton {
    background: #f8fafc;
    border-color: #e4e9f0;
}
QPushButton#bossChip {
    background: transparent;
    border: none;
    border-radius: 13px;
    padding: 0 10px;
    color: #667085;
    font-size: 12px;
}
QPushButton#bossChip:hover {
    background: #f2f4f7;
    color: #344054;
}
QPushButton#bossChip:checked {
    background: #eef4ff;
    color: #285fbd;
    font-weight: 600;
}
QPushButton#primaryButton {
    background: #356fe0;
    border: 1px solid #356fe0;
    color: #ffffff;
    font-size: 13px;
    font-weight: 600;
}
QPushButton#primaryButton:hover {
    background: #2b5fcc;
    border-color: #2b5fcc;
}
QPushButton#primaryButton:pressed {
    background: #244fae;
}
QPushButton#primaryButton:disabled {
    background: #c7d5f5;
    border-color: #c7d5f5;
    color: #ffffff;
}
QPushButton#stopButton {
    background: transparent;
    border: 1px solid #f0b4b4;
    border-radius: 5px;
    padding: 0 6px;
    color: #b42318;
    font-size: 11px;
}
QPushButton#stopButton:hover {
    background: #fff5f5;
    border-color: #e89595;
}
QPushButton#deviceStopButton {
    background: #ffffff;
    border: 1px solid #f0b4b4;
    color: #b42318;
    font-weight: 600;
}
QPushButton#deviceStopButton:hover {
    background: #fff5f5;
    border-color: #e89595;
}
QPushButton#deviceStopButton:disabled {
    background: #f8fafc;
    border-color: #e9edf3;
    color: #98a2b3;
}
QLineEdit#searchBox, QLineEdit#lineEdit, QComboBox#debugCombo {
    background: #f9fafb;
    border: 1px solid #dde3ec;
    border-radius: 6px;
    padding: 0 10px;
    color: #172033;
    font-size: 12px;
    selection-background-color: #b5d4f4;
}
QLineEdit#searchBox:focus, QLineEdit#lineEdit:focus, QComboBox#debugCombo:focus {
    background: #ffffff;
    border-color: #85afff;
}
QComboBox#debugCombo::drop-down {
    border: none;
    width: 22px;
}
QComboBox#debugCombo QAbstractItemView {
    background: #ffffff;
    border: 1px solid #dde3ec;
    selection-background-color: #eef4ff;
    selection-color: #285fbd;
    outline: 0;
}
QListWidget#deviceList, QListWidget#axisList {
    background: transparent;
    border: none;
    outline: 0;
}
QListWidget#deviceList::item, QListWidget#axisList::item {
    background: transparent;
    border: none;
}
QListWidget#axisList::item:hover {
    background: #f8fafc;
    border-radius: 6px;
}
QListWidget#axisList::item:selected {
    background: #eef4ff;
    color: #285fbd;
    border-radius: 6px;
}
QFrame#deviceCard {
    background: #ffffff;
    border: 1px solid #e7ebf1;
    border-radius: 8px;
}
QFrame#deviceCard:hover {
    border-color: #c7d3e6;
}
QFrame#deviceCard[selected="true"] {
    background: #eef4ff;
    border: 1px solid #85afff;
}
QFrame#cardAccent {
    background: transparent;
    border: none;
}
QFrame#cardAccent[selected="true"] {
    background: #356fe0;
    border-top-left-radius: 7px;
    border-bottom-left-radius: 7px;
}
QLabel#deviceName {
    font-size: 13px;
    font-weight: 600;
    color: #172033;
}
QLabel#deviceTask {
    font-size: 12px;
    color: #344054;
}
QLabel#deviceMeta {
    font-size: 11px;
    color: #667085;
}
QLabel#deviceMeta[alert="true"] {
    color: #b42318;
    font-weight: 600;
}
QLabel#statusDot {
    background: #98a2b3;
    border-radius: 4px;
}
QLabel#statusDot[tone="running"] {
    background: #356fe0;
}
QLabel#statusDot[tone="success"] {
    background: #3b8a2a;
}
QLabel#statusDot[tone="error"] {
    background: #d92d20;
}
QLabel#stateBadge {
    border-radius: 10px;
    padding: 0 7px;
    font-size: 11px;
    font-weight: 600;
    background: #f2f4f7;
    color: #667085;
}
QLabel#stateBadge[tone="running"] {
    background: #e6f1fb;
    color: #185fa5;
}
QLabel#stateBadge[tone="success"] {
    background: #eaf3de;
    color: #3b6d11;
}
QLabel#stateBadge[tone="error"] {
    background: #fcebeb;
    color: #a32d2d;
}
QFrame#dispatchBar {
    background: #f8fafc;
    border: 1px solid #e9edf3;
    border-radius: 9px;
}
QLabel#dispatchHint {
    font-size: 11px;
    color: #667085;
}
QLabel#fieldLabel {
    font-size: 11px;
    color: #98a2b3;
}
QLabel#fieldLabel, QLabel#statLabel {
    font-size: 11px;
    color: #667085;
}
QLabel#detailDeviceName {
    font-size: 15px;
    font-weight: 600;
    color: #172033;
}
QLabel#detailValue {
    font-size: 14px;
    font-weight: 600;
    color: #172033;
}
QFrame#nodeCard {
    background: #f8fafc;
    border: none;
    border-radius: 8px;
}
QLabel#nodeName {
    font-size: 13px;
    font-weight: 600;
    color: #172033;
}
QLabel#nodeText {
    font-size: 12px;
    font-weight: 500;
    color: #344054;
    padding-top: 2px;
}
QFrame#statBox {
    background: #f8fafc;
    border: none;
    border-radius: 7px;
}
QLabel#statValue {
    font-size: 16px;
    font-weight: 600;
    color: #172033;
}
QLabel#statValue[alert="true"] {
    color: #b42318;
}
QFrame#segmentBar {
    background: #f2f4f7;
    border: none;
    border-radius: 8px;
}
QPushButton#segmentButton {
    background: transparent;
    border: none;
    border-radius: 6px;
    padding: 0 8px;
    color: #667085;
    font-size: 12px;
}
QPushButton#segmentButton:hover {
    color: #344054;
}
QPushButton#segmentButton:checked {
    background: #ffffff;
    color: #285fbd;
    border: 1px solid #dde3ec;
    font-weight: 600;
}
QPlainTextEdit#logView, QPlainTextEdit#nodeView {
    background: #f8fafc;
    border: 1px solid #e9edf3;
    border-radius: 8px;
    padding: 8px;
    color: #344054;
    font-family: "Consolas";
    font-size: 12px;
    selection-background-color: #b5d4f4;
}
QScrollArea#debugScroll {
    background: transparent;
    border: none;
}
QCheckBox {
    color: #475467;
    font-size: 12px;
    spacing: 6px;
}
QToolTip {
    background: #172033;
    color: #ffffff;
    border: none;
    padding: 4px 8px;
    font-size: 12px;
}
QScrollBar:vertical {
    background: transparent;
    width: 8px;
    margin: 0;
}
QScrollBar::handle:vertical {
    background: #d0d7e2;
    min-height: 28px;
    border-radius: 4px;
}
QScrollBar::handle:vertical:hover {
    background: #98a2b3;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0;
}
QScrollBar:horizontal {
    background: transparent;
    height: 8px;
    margin: 0;
}
QScrollBar::handle:horizontal {
    background: #d0d7e2;
    min-width: 28px;
    border-radius: 4px;
}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {
    width: 0;
}
QLabel#emptyTitle {
    font-size: 13px;
    font-weight: 600;
    color: #475467;
}
QLabel#emptySubtitle {
    font-size: 12px;
    color: #98a2b3;
}
QLabel#statusLabel {
    font-size: 11px;
    color: #667085;
}
"""


def boss_group(name):
    """按 BOSS 编号分组：只认 D1~D5，认不出来归到「其他」。"""
    match = _BOSS_RE.match(name or "")
    return f"D{match.group(1)}" if match else "其他"


_AXIS_KIND_LABELS = {"set": "开关SET", "ub": "单UB", "atl": "ATL"}
_AXIS_KIND_ALIASES = {
    "set": ("开关", "开关set", "set"),
    "ub": ("单ub", "单次ub", "ub"),
    "atl": ("atl",),
}


def _axis_kind_label(kind):
    return _AXIS_KIND_LABELS.get(kind or "", "")


def _axis_kind_matches(kind, query):
    if not kind or not query:
        return False
    aliases = _AXIS_KIND_ALIASES.get(kind, ())
    return any(query in alias or alias in query for alias in aliases)


def _maa_axis_kind(base_dir, entry):
    """从生成的 pipeline 判断 Maa 轴是开关SET还是单UB；判断不了返回空串。"""
    text = str(entry or "").strip()
    stepname = text[:-5] if text.endswith("entry") else text
    if not stepname:
        return ""
    path = Path(base_dir) / "resource" / "pipeline" / f"{stepname}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return ""
    if not isinstance(data, dict):
        return ""
    if f"{stepname}tc_0" in data or f"{stepname}p" in data:
        return "set"
    if f"{stepname}0" in data or f"{stepname}0done" in data:
        return "ub"
    keys = list(data.keys())
    if any(key.startswith(stepname + "tc_") for key in keys):
        return "set"
    if any(key.startswith(stepname) and key[len(stepname):].isdigit()
           for key in keys):
        return "ub"
    return ""


def _repolish(widget):
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)
    widget.update()


def _state_tone(state):
    if state in (session_mod.STATE_RUNNING, session_mod.STATE_CONNECTING,
                 session_mod.STATE_LOADING):
        return "running"
    if state == session_mod.STATE_READY:
        return "success"
    if state == session_mod.STATE_ERROR:
        return "error"
    return "idle"


class _FlowLayout(QLayout):
    """横向排不下就自动换行的布局，给 BOSS 筛选标签用。"""

    def __init__(self, parent=None, h_spacing=6, v_spacing=6):
        super().__init__(parent)
        self._items = []
        self._h_spacing = h_spacing
        self._v_spacing = v_spacing
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item):
        self._items.append(item)

    def count(self):
        return len(self._items)

    def itemAt(self, index):
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index):
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def expandingDirections(self):
        return Qt.Orientations(Qt.Orientation(0))

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._do_layout(QRect(0, 0, width, 0), True)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._do_layout(rect, False)

    def sizeHint(self):
        return self.minimumSize()

    def minimumSize(self):
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        margins = self.contentsMargins()
        return size + QSize(margins.left() + margins.right(),
                            margins.top() + margins.bottom())

    def _do_layout(self, rect, test_only):
        margins = self.contentsMargins()
        area = rect.adjusted(margins.left(), margins.top(),
                             -margins.right(), -margins.bottom())
        x = area.x()
        y = area.y()
        line_height = 0
        for item in self._items:
            hint = item.sizeHint()
            next_x = x + hint.width() + self._h_spacing
            if next_x - self._h_spacing > area.right() + 1 and line_height > 0:
                x = area.x()
                y += line_height + self._v_spacing
                next_x = x + hint.width() + self._h_spacing
                line_height = 0
            if not test_only:
                item.setGeometry(QRect(QPoint(x, y), hint))
            x = next_x
            line_height = max(line_height, hint.height())
        return y + line_height - area.y()


class _ElidedLabel(QLabel):
    """单行省略显示，完整内容放进悬停提示，避免长轴名撑乱布局。"""

    def __init__(self, text="", parent=None):
        super().__init__(parent)
        self._full_text = ""
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.setTextFormat(Qt.PlainText)
        self.setText(text)

    def setText(self, text):
        self._full_text = "" if text is None else str(text)
        self.setToolTip(self._full_text)
        self._update_elided()

    def fullText(self):
        return self._full_text

    def _update_elided(self):
        width = self.contentsRect().width()
        if width <= 0:
            super().setText(self._full_text)
            return
        metrics = QFontMetrics(self.font())
        super().setText(metrics.elidedText(self._full_text, Qt.ElideRight, width))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._update_elided()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.FontChange:
            self._update_elided()


class _HintLabel(QLabel):
    """多行提示文本：完整显示 focus 指导语，内容过长时自动换行。"""

    def __init__(self, text="", parent=None):
        super().__init__(parent)
        self._full_text = ""
        self.setTextFormat(Qt.PlainText)
        self.setWordWrap(True)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)
        self.setText(text)

    def setText(self, text):
        self._full_text = "" if text is None else str(text)
        self.setToolTip(self._full_text)
        super().setText(self._full_text)

    def fullText(self):
        return self._full_text


class _EmptyState(QWidget):
    """列表为空时的居中提示。"""

    def __init__(self, title, subtitle, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(6)
        layout.addStretch(1)
        self.title_label = QLabel(title)
        self.title_label.setObjectName("emptyTitle")
        self.title_label.setAlignment(Qt.AlignCenter)
        self.title_label.setWordWrap(True)
        self.subtitle_label = QLabel(subtitle)
        self.subtitle_label.setObjectName("emptySubtitle")
        self.subtitle_label.setAlignment(Qt.AlignCenter)
        self.subtitle_label.setWordWrap(True)
        layout.addWidget(self.title_label)
        layout.addWidget(self.subtitle_label)
        layout.addStretch(1)

    def set_text(self, title, subtitle):
        self.title_label.setText(title)
        self.subtitle_label.setText(subtitle)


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
        self.setObjectName("imageLabel")
        self.setStyleSheet(
            "QLabel#imageLabel { background:#1e1f22; color:#98a2b3;"
            " border-radius:8px; font-size:12px; }")
        self.setMinimumSize(200, 180)
        self.setAlignment(Qt.AlignCenter)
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
    """一台设备一张紧凑的卡：状态、当前轴、完成/失败统计和停止按钮。"""

    stop_clicked = pyqtSignal()
    clicked = pyqtSignal()

    def __init__(self, session, parent=None):
        super().__init__(parent)
        self.session = session
        self.setObjectName("deviceCard")
        self.setProperty("selected", "false")
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedHeight(88)

        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self.accent = QFrame()
        self.accent.setObjectName("cardAccent")
        self.accent.setProperty("selected", "false")
        self.accent.setFixedWidth(3)
        self.accent.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        outer.addWidget(self.accent)

        content = QWidget()
        content.setObjectName("deviceCardContent")
        grid = QVBoxLayout(content)
        grid.setContentsMargins(11, 8, 11, 8)
        grid.setSpacing(2)
        outer.addWidget(content, 1)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(6)
        self.status_dot = QLabel()
        self.status_dot.setObjectName("statusDot")
        self.status_dot.setFixedSize(8, 8)
        self.status_dot.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.name_label = _ElidedLabel(session.name)
        self.name_label.setObjectName("deviceName")
        self.name_label.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.state_label = QLabel(session.state)
        self.state_label.setObjectName("stateBadge")
        self.state_label.setAlignment(Qt.AlignCenter)
        self.state_label.setFixedHeight(20)
        self.state_label.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.state_label.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        top.addWidget(self.status_dot)
        top.addWidget(self.name_label, 1)
        top.addWidget(self.state_label)
        grid.addLayout(top)

        task_row = QHBoxLayout()
        task_row.setContentsMargins(0, 0, 0, 0)
        task_row.setSpacing(6)
        self.task_label = _ElidedLabel("")
        self.task_label.setObjectName("deviceTask")
        self.task_label.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        task_row.addWidget(self.task_label, 1)
        self.stop_button = QPushButton("停止")
        self.stop_button.setObjectName("stopButton")
        self.stop_button.setFixedSize(42, 22)
        self.stop_button.setCursor(Qt.PointingHandCursor)
        self.stop_button.clicked.connect(self.stop_clicked)
        task_row.addWidget(self.stop_button)
        grid.addLayout(task_row)

        self.queue_label = _ElidedLabel("")
        self.queue_label.setObjectName("deviceMeta")
        self.queue_label.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        grid.addWidget(self.queue_label)

        self.refresh()

    def set_selected(self, selected):
        value = "true" if selected else "false"
        self.setProperty("selected", value)
        self.accent.setProperty("selected", value)
        _repolish(self)
        _repolish(self.accent)

    def refresh(self):
        s = self.session
        self.name_label.setText(s.name)
        self.name_label.setToolTip(f"{s.name}\nADB：{s.address}")
        self.state_label.setText(s.state)
        tone = _state_tone(s.state)
        self.status_dot.setProperty("tone", tone)
        self.state_label.setProperty("tone", tone)
        _repolish(self.status_dot)
        _repolish(self.state_label)

        if s.current:
            self.task_label.setText(s.current)
        elif s.state == session_mod.STATE_READY:
            self.task_label.setText("空闲 · 等待派发")
        elif s.state == session_mod.STATE_ERROR:
            self.task_label.setText("连接或执行异常")
        else:
            self.task_label.setText("尚未连接")

        if s.shot_ms is None:
            shot_text = "截图 —"
            shot_tip = "未检测（派发前自动检测）"
            slow = False
        else:
            slow = s.shot_ms > SHOT_MS_WARN
            shot_text = f"截图 {s.shot_ms}ms" + ("（偏慢）" if slow else "")
            samples = " / ".join(str(v) for v in s.shot_samples)
            shot_tip = (f"{s.shot_ms}ms（{len(s.shot_samples)} 次：{samples} ms）"
                        if samples else f"{s.shot_ms}ms")
            if slow:
                shot_tip += f"\n超过提示阈值 {SHOT_MS_WARN}ms"
        self.queue_label.setText(shot_text)
        self.queue_label.setProperty("alert", "true" if slow else "false")
        _repolish(self.queue_label)
        self.stop_button.setVisible(bool(s.current))
        self.setToolTip(f"ADB：{s.address}\n截图耗时：{shot_tip}")

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.clicked.emit()
            event.accept()
            return
        super().mousePressEvent(event)


class CockpitWindow(QWidget):
    def __init__(self, base_dir=None, generator_factory=None, parent=None):
        super().__init__(parent)
        self.base_dir = Path(base_dir) if base_dir else Path.cwd()
        self.generator_factory = generator_factory
        self._generator_window = None
        self._scan_thread = None
        self._cards = {}
        self._sessions = []
        self._axis_tasks = []
        self._selected_axis = None
        self._boss_filter = "全部"
        self._chip_group = None
        self._has_scanned = False
        # 调试模式的共享开关：每次启动新建（默认关闭、不保存上次状态）
        self.debug_options = runner.DebugOptions()

        self.setObjectName("cockpitRoot")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setWindowTitle("MaaPcrclanbattle 执行台")
        self.resize(1200, 780)
        self.setMinimumSize(1040, 660)
        self.setStyleSheet(_QSS)
        self._build_ui()

        self._shot_timer = QTimer(self)
        self._shot_timer.setInterval(1000)
        self._shot_timer.timeout.connect(self._auto_shot)

        QTimer.singleShot(0, self.reload_axes)
        QTimer.singleShot(0, self.scan_devices)

    # ============================================================ 界面骨架
    def _build_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(self._build_top_bar())

        body = QWidget()
        body.setObjectName("body")
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(16, 16, 16, 10)
        body_layout.setSpacing(10)

        self.splitter = QSplitter(Qt.Horizontal)
        self.splitter.setObjectName("mainSplitter")
        self.splitter.setHandleWidth(10)
        self.splitter.setChildrenCollapsible(False)
        self.device_panel = self._build_device_panel()
        self.axis_panel = self._build_axis_panel()
        self.detail_panel = self._build_detail_panel()
        self.device_panel.setMinimumWidth(210)
        self.axis_panel.setMinimumWidth(380)
        self.detail_panel.setMinimumWidth(300)
        self.splitter.addWidget(self.device_panel)
        self.splitter.addWidget(self.axis_panel)
        self.splitter.addWidget(self.detail_panel)
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setStretchFactor(2, 1)
        self.splitter.setSizes([216, 466, 466])
        body_layout.addWidget(self.splitter, 1)
        body_layout.addLayout(self._build_status_bar())

        outer.addWidget(body, 1)

    def _build_top_bar(self):
        bar = QFrame()
        bar.setObjectName("topBar")
        bar.setFixedHeight(64)
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(20, 0, 20, 0)
        layout.setSpacing(8)

        title_box = QVBoxLayout()
        title_box.setContentsMargins(0, 0, 0, 0)
        title_box.setSpacing(1)
        title = QLabel("跑轴执行台")
        title.setObjectName("appTitle")
        self.summary_label = QLabel("正在准备执行台…")
        self.summary_label.setObjectName("appSummary")
        title_box.addWidget(title)
        title_box.addWidget(self.summary_label)
        layout.addLayout(title_box)
        layout.addStretch(1)

        self.generator_button = QPushButton("轴生成 / 分享码")
        self.generator_button.setFixedHeight(32)
        self.generator_button.setCursor(Qt.PointingHandCursor)
        self.generator_button.clicked.connect(self.open_generator)
        layout.addWidget(self.generator_button)

        self.scan_button = QPushButton("扫描设备")
        self.scan_button.setFixedHeight(32)
        self.scan_button.setCursor(Qt.PointingHandCursor)
        self.scan_button.clicked.connect(self.scan_devices)
        layout.addWidget(self.scan_button)

        layout.addSpacing(6)
        self.stop_all_button = QPushButton("全部停止")
        self.stop_all_button.setObjectName("dangerButton")
        self.stop_all_button.setFixedHeight(32)
        self.stop_all_button.setCursor(Qt.PointingHandCursor)
        self.stop_all_button.clicked.connect(self.stop_all)
        layout.addWidget(self.stop_all_button)
        return bar

    def _build_device_panel(self):
        panel = QFrame()
        panel.setObjectName("panel")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(8)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        title = QLabel("设备")
        title.setObjectName("sectionTitle")
        self.device_count_badge = QLabel("0")
        self.device_count_badge.setObjectName("countBadge")
        self.device_count_badge.setAlignment(Qt.AlignCenter)
        self.device_count_badge.setFixedHeight(20)
        self.device_count_badge.setMinimumWidth(30)
        header.addWidget(title)
        header.addStretch(1)
        header.addWidget(self.device_count_badge)
        layout.addLayout(header)

        hint = QLabel("多开并行 · 各自执行（不排队）")
        hint.setObjectName("sectionHint")
        layout.addWidget(hint)

        self.device_list = QListWidget()
        self.device_list.setObjectName("deviceList")
        self.device_list.setSelectionMode(QListWidget.SingleSelection)
        self.device_list.setSpacing(8)
        self.device_list.setFrameShape(QFrame.NoFrame)
        self.device_list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.device_list.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.device_list.currentRowChanged.connect(self._on_device_selected)
        layout.addWidget(self.device_list, 1)

        self.device_empty = _EmptyState(
            "未发现设备", "启动模拟器后，点右上角「扫描设备」")
        layout.addWidget(self.device_empty, 1)
        self.device_list.setVisible(False)
        return panel

    def _build_axis_panel(self):
        panel = QFrame()
        panel.setObjectName("panel")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(8)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        title = QLabel("轴库")
        title.setObjectName("sectionTitle")
        self.axis_count_badge = QLabel("0")
        self.axis_count_badge.setObjectName("countBadge")
        self.axis_count_badge.setAlignment(Qt.AlignCenter)
        self.axis_count_badge.setFixedHeight(20)
        self.axis_count_badge.setMinimumWidth(30)
        self.reload_button = QPushButton("刷新")
        self.reload_button.setObjectName("compactButton")
        self.reload_button.setFixedHeight(28)
        self.reload_button.setCursor(Qt.PointingHandCursor)
        self.reload_button.clicked.connect(self.reload_axes)
        header.addWidget(title)
        header.addWidget(self.axis_count_badge)
        header.addStretch(1)
        header.addWidget(self.reload_button)
        layout.addLayout(header)

        hint = QLabel("按 BOSS 分组 · 双击轴可直接派发")
        hint.setObjectName("sectionHint")
        layout.addWidget(hint)

        self.search_box = QLineEdit()
        self.search_box.setObjectName("searchBox")
        self.search_box.setPlaceholderText("搜索轴名")
        self.search_box.setClearButtonEnabled(True)
        self.search_box.setFixedHeight(34)
        self.search_box.textChanged.connect(self._filter_axes)
        layout.addWidget(self.search_box)

        self.chip_host = QWidget()
        self.chip_host.setObjectName("chipHost")
        self.chip_layout = _FlowLayout(self.chip_host, 6, 6)
        layout.addWidget(self.chip_host)

        self.axis_list = QListWidget()
        self.axis_list.setObjectName("axisList")
        self.axis_list.setSelectionMode(QListWidget.SingleSelection)
        self.axis_list.setFrameShape(QFrame.NoFrame)
        self.axis_list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.axis_list.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.axis_list.setTextElideMode(Qt.ElideRight)
        self.axis_list.setMouseTracking(True)
        self.axis_list.currentItemChanged.connect(self._on_axis_selection_changed)
        self.axis_list.itemDoubleClicked.connect(self._on_axis_double_clicked)
        layout.addWidget(self.axis_list, 1)

        self.axis_empty = _EmptyState(
            "还没有轴", "点击右上角「轴生成 / 分享码」生成后会自动出现在这里")
        layout.addWidget(self.axis_empty, 1)
        self.axis_list.setVisible(False)

        bar = QFrame()
        bar.setObjectName("dispatchBar")
        bar_layout = QVBoxLayout(bar)
        bar_layout.setContentsMargins(10, 8, 10, 10)
        bar_layout.setSpacing(6)
        self.dispatch_hint = _ElidedLabel("选择一条轴后派发")
        self.dispatch_hint.setObjectName("dispatchHint")
        self.dispatch_button = QPushButton("请选择设备与轴")
        self.dispatch_button.setObjectName("primaryButton")
        self.dispatch_button.setFixedHeight(40)
        self.dispatch_button.setCursor(Qt.PointingHandCursor)
        self.dispatch_button.setEnabled(False)
        self.dispatch_button.clicked.connect(self.dispatch_selected)

        remaining_row = QHBoxLayout()
        remaining_row.setContentsMargins(0, 0, 0, 0)
        remaining_row.setSpacing(6)
        self.remaining_check = QCheckBox("余刀")
        self.remaining_check.setToolTip(
            "勾选后按所填秒数派发：原生轴（开关SET / 单UB）整体平移时间点，"
            "ATL 轴作为战斗秒数传入；90 秒 = 完整 1:30 轴，非 90 秒派发前会二次确认")
        self.remaining_input = QLineEdit("90")
        self.remaining_input.setFixedWidth(46)
        self.remaining_input.setAlignment(Qt.AlignCenter)
        self.remaining_input.setValidator(QIntValidator(21, 90))
        self.remaining_input.setEnabled(False)
        self.remaining_input.setToolTip("余刀剩余时间（秒），范围 21~90")
        self.remaining_check.toggled.connect(self.remaining_input.setEnabled)
        remaining_unit = QLabel("秒")
        remaining_unit.setObjectName("sectionHint")
        remaining_row.addWidget(self.remaining_check)
        remaining_row.addWidget(self.remaining_input)
        remaining_row.addWidget(remaining_unit)
        remaining_row.addStretch(1)
        bar_layout.addLayout(remaining_row)
        bar_layout.addWidget(self.dispatch_hint)
        bar_layout.addWidget(self.dispatch_button)
        layout.addWidget(bar)
        return panel

    def _build_detail_panel(self):
        panel = QFrame()
        panel.setObjectName("panel")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(8)
        self.detail_device_name = _ElidedLabel("未选择设备")
        self.detail_device_name.setObjectName("detailDeviceName")
        self.detail_state_badge = QLabel("")
        self.detail_state_badge.setObjectName("stateBadge")
        self.detail_state_badge.setAlignment(Qt.AlignCenter)
        self.detail_state_badge.setFixedHeight(20)
        self.detail_state_badge.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.detail_state_badge.setVisible(False)
        header.addWidget(self.detail_device_name, 1)
        header.addWidget(self.detail_state_badge)
        layout.addLayout(header)

        task_label = QLabel("当前轴")
        task_label.setObjectName("fieldLabel")
        layout.addWidget(task_label)
        self.detail_task_label = _ElidedLabel("—")
        self.detail_task_label.setObjectName("detailValue")
        layout.addWidget(self.detail_task_label)

        node_card = QFrame()
        node_card.setObjectName("nodeCard")
        node_layout = QVBoxLayout(node_card)
        node_layout.setContentsMargins(12, 10, 12, 10)
        node_layout.setSpacing(3)
        node_title = QLabel("最近节点")
        node_title.setObjectName("fieldLabel")
        self.detail_node_label = _ElidedLabel("—")
        self.detail_node_label.setObjectName("nodeName")
        self.detail_node_text_label = _HintLabel("")
        self.detail_node_text_label.setObjectName("nodeText")
        node_layout.addWidget(node_title)
        node_layout.addWidget(self.detail_node_label)
        node_layout.addWidget(self.detail_node_text_label)
        layout.addWidget(node_card)

        stats = QHBoxLayout()
        stats.setContentsMargins(0, 0, 0, 0)
        stats.setSpacing(8)
        self.detail_done_value = self._add_stat(stats, "完成")
        self.detail_fail_value = self._add_stat(stats, "失败")
        self.detail_shot_value = self._add_stat(stats, "截图(ms)")
        self.detail_shot_value.setText("—")
        layout.addLayout(stats)

        self.device_stop_button = QPushButton("停止当前设备")
        self.device_stop_button.setObjectName("deviceStopButton")
        self.device_stop_button.setFixedHeight(32)
        self.device_stop_button.setCursor(Qt.PointingHandCursor)
        self.device_stop_button.setEnabled(False)
        self.device_stop_button.clicked.connect(self._stop_current_device)
        layout.addWidget(self.device_stop_button)

        segment = QFrame()
        segment.setObjectName("segmentBar")
        segment_layout = QHBoxLayout(segment)
        segment_layout.setContentsMargins(3, 3, 3, 3)
        segment_layout.setSpacing(2)
        self.log_tab_button = QPushButton("日志")
        self.log_tab_button.setObjectName("segmentButton")
        self.log_tab_button.setCheckable(True)
        self.log_tab_button.setChecked(True)
        self.log_tab_button.setFixedHeight(28)
        self.log_tab_button.setCursor(Qt.PointingHandCursor)
        self.debug_tab_button = QPushButton("调试")
        self.debug_tab_button.setObjectName("segmentButton")
        self.debug_tab_button.setCheckable(True)
        self.debug_tab_button.setFixedHeight(28)
        self.debug_tab_button.setCursor(Qt.PointingHandCursor)
        self._detail_tab_group = QButtonGroup(self)
        self._detail_tab_group.setExclusive(True)
        self._detail_tab_group.addButton(self.log_tab_button)
        self._detail_tab_group.addButton(self.debug_tab_button)
        self.log_tab_button.clicked.connect(lambda: self._set_detail_tab(0))
        self.debug_tab_button.clicked.connect(lambda: self._set_detail_tab(1))
        segment_layout.addWidget(self.log_tab_button, 1)
        segment_layout.addWidget(self.debug_tab_button, 1)
        layout.addWidget(segment)

        self.detail_stack = QStackedWidget()
        self.detail_stack.setObjectName("detailStack")
        self.detail_stack.addWidget(self._build_log_page())
        self.detail_stack.addWidget(self._build_debug_page())
        layout.addWidget(self.detail_stack, 1)
        return panel

    def _add_stat(self, layout, label):
        box = QFrame()
        box.setObjectName("statBox")
        box_layout = QVBoxLayout(box)
        box_layout.setContentsMargins(8, 5, 8, 6)
        box_layout.setSpacing(0)
        value = QLabel("0")
        value.setObjectName("statValue")
        name = QLabel(label)
        name.setObjectName("statLabel")
        box_layout.addWidget(value)
        box_layout.addWidget(name)
        layout.addWidget(box, 1)
        return value

    def _build_log_page(self):
        page = QWidget()
        page.setObjectName("subPage")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        title = QLabel("运行日志")
        title.setObjectName("sectionHint")
        clear_button = QPushButton("清空")
        clear_button.setObjectName("miniButton")
        clear_button.setFixedHeight(24)
        clear_button.setCursor(Qt.PointingHandCursor)
        clear_button.clicked.connect(lambda: self.log_view.clear())
        row.addWidget(title)
        row.addStretch(1)
        row.addWidget(clear_button)
        layout.addLayout(row)

        self.log_view = QPlainTextEdit()
        self.log_view.setObjectName("logView")
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(3000)
        self.log_view.setPlaceholderText("运行日志会显示在这里")
        layout.addWidget(self.log_view, 1)
        return page

    def _build_debug_page(self):
        scroll = QScrollArea()
        scroll.setObjectName("debugScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.viewport().setStyleSheet("background: transparent;")

        page = QWidget()
        page.setObjectName("debugPage")
        page.setAutoFillBackground(False)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 2, 0)
        layout.setSpacing(8)

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        label = QLabel("设备")
        label.setObjectName("fieldLabel")
        self.debug_box = QComboBox()
        self.debug_box.setObjectName("debugCombo")
        self.debug_box.setFixedHeight(30)
        self.debug_box.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.debug_box.setSizeAdjustPolicy(
            QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.debug_box.setMinimumContentsLength(6)
        self.debug_box.setMinimumWidth(0)
        row.addWidget(label)
        row.addWidget(self.debug_box, 1)
        layout.addLayout(row)

        shot_row = QHBoxLayout()
        shot_row.setContentsMargins(0, 0, 0, 0)
        shot_row.setSpacing(8)
        self.shot_button = QPushButton("截图")
        self.shot_button.setObjectName("compactButton")
        self.shot_button.setFixedHeight(28)
        self.shot_button.setCursor(Qt.PointingHandCursor)
        self.shot_button.clicked.connect(self.take_shot)
        self.auto_shot_box = QCheckBox("每秒刷新")
        self.auto_shot_box.toggled.connect(self._toggle_auto_shot)
        self.open_dir_button = QPushButton("截图目录")
        self.open_dir_button.setObjectName("compactButton")
        self.open_dir_button.setFixedHeight(28)
        self.open_dir_button.setCursor(Qt.PointingHandCursor)
        self.open_dir_button.setToolTip("打开 debug/clicks（调试模式保存的截图）")
        self.open_dir_button.clicked.connect(self.open_click_dir)
        shot_row.addWidget(self.shot_button)
        shot_row.addWidget(self.auto_shot_box)
        shot_row.addStretch(1)
        shot_row.addWidget(self.open_dir_button)
        layout.addLayout(shot_row)

        self.debug_mode_box = QCheckBox("调试模式")
        self.debug_mode_box.setChecked(False)
        self.debug_mode_box.setToolTip(
            "手动勾选后，执行轴时从 OCR 识别开始持续保存截图，"
            "直到识别 UB 成功的那一帧；默认关闭，每次启动都会重置为关闭")
        self.debug_mode_box.toggled.connect(self._on_debug_mode_toggled)
        layout.addWidget(self.debug_mode_box)

        self.shot_label = _ImageLabel()
        self.shot_label.clicked.connect(self.click_device)
        layout.addWidget(self.shot_label)

        self.debug_hint = QLabel("点画面 = 点设备（会按原图坐标换算）；执行中的设备请先停止再调试。")
        self.debug_hint.setObjectName("sectionHint")
        self.debug_hint.setWordWrap(True)
        layout.addWidget(self.debug_hint)

        node_title = QLabel("节点定义")
        node_title.setObjectName("fieldLabel")
        layout.addWidget(node_title)

        node_row = QHBoxLayout()
        node_row.setContentsMargins(0, 0, 0, 0)
        node_row.setSpacing(6)
        self.node_box = QLineEdit()
        self.node_box.setObjectName("lineEdit")
        self.node_box.setPlaceholderText("pipeline 节点名，例如 34067Wtc_0")
        self.node_box.setFixedHeight(30)
        self.node_box.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.node_box.setMinimumWidth(0)
        node_button = QPushButton("查看定义")
        node_button.setObjectName("compactButton")
        node_button.setFixedHeight(30)
        node_button.setCursor(Qt.PointingHandCursor)
        node_button.clicked.connect(self.show_node_data)
        node_row.addWidget(self.node_box, 1)
        node_row.addWidget(node_button)
        layout.addLayout(node_row)

        self.node_view = QPlainTextEdit()
        self.node_view.setObjectName("nodeView")
        self.node_view.setReadOnly(True)
        self.node_view.setMaximumHeight(110)
        self.node_view.setPlaceholderText("节点的 pipeline 定义（JSON）")
        layout.addWidget(self.node_view)

        scroll.setWidget(page)
        return scroll

    def _build_status_bar(self):
        row = QHBoxLayout()
        row.setContentsMargins(2, 0, 2, 0)
        row.setSpacing(6)
        self.status_dot = QLabel()
        self.status_dot.setObjectName("statusDot")
        self.status_dot.setFixedSize(8, 8)
        self.status_dot.setProperty("tone", "idle")
        self.status_label = QLabel("正在准备执行台…")
        self.status_label.setObjectName("statusLabel")
        status_hint = QLabel("选择设备 → 选择轴 → 派发")
        status_hint.setObjectName("sectionHint")
        row.addWidget(self.status_dot)
        row.addWidget(self.status_label, 1)
        row.addWidget(status_hint)
        return row

    # ============================================================ 公共小工具
    def _set_status(self, text, tone="idle"):
        self.status_label.setText(text)
        self.status_dot.setProperty("tone", tone)
        _repolish(self.status_dot)

    def _refresh_summary(self):
        if not self._has_scanned:
            self.summary_label.setText("正在准备执行台…")
            return
        sessions = self._sessions
        if not sessions:
            self.summary_label.setText("未发现设备")
            return
        running = sum(1 for s in sessions if s.state == session_mod.STATE_RUNNING)
        errors = sum(1 for s in sessions if s.state == session_mod.STATE_ERROR)
        parts = [f"{len(sessions)} 台设备", f"{running} 台运行中"]
        if errors:
            parts.append(f"{errors} 台异常")
        self.summary_label.setText(" · ".join(parts))

    def _set_detail_tab(self, index):
        self.detail_stack.setCurrentIndex(index)
        self.log_tab_button.setChecked(index == 0)
        self.debug_tab_button.setChecked(index == 1)

    # ============================================================ 设备
    def scan_devices(self):
        if self._scan_thread is not None and self._scan_thread.isRunning():
            return
        self.scan_button.setEnabled(False)
        self._set_status("正在扫描 ADB 设备…", "idle")
        self._scan_thread = _ScanThread(self.base_dir, self)
        self._scan_thread.done.connect(self._on_scanned)
        self._scan_thread.start()

    def _on_scanned(self, devices, error):
        self.scan_button.setEnabled(True)
        self._has_scanned = True
        if error:
            self._set_status(f"扫描失败：{error}", "error")
            self.append_log(None, f"扫描设备失败：{error}")
            self._refresh_summary()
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
        self._refresh_summary()
        if devices:
            self._set_status(f"设备扫描完成，找到 {len(devices)} 台设备", "success")
        else:
            self._set_status("没有找到 ADB 设备：先启动模拟器再点「扫描设备」", "idle")
            self.append_log(None, "没有找到 ADB 设备。确认模拟器已启动、ADB 没被其他程序占用。")

    def _rebuild_device_area(self):
        self.device_list.blockSignals(True)
        self.device_list.clear()
        self.debug_box.clear()
        self._cards.clear()

        for row, sess in enumerate(self._sessions):
            card = DeviceCard(sess, self)
            card.stop_clicked.connect(sess.stop)
            card.clicked.connect(lambda r=row: self.device_list.setCurrentRow(r))
            item = QListWidgetItem()
            item.setSizeHint(QSize(0, 88))
            self.device_list.addItem(item)
            self.device_list.setItemWidget(item, card)
            self._cards[sess.address] = card
            self.debug_box.addItem(f"{sess.name}（{sess.address}）", sess.address)
        self.device_count_badge.setText(str(len(self._sessions)))
        self.device_list.blockSignals(False)

        has_devices = bool(self._sessions)
        self.device_list.setVisible(has_devices)
        self.device_empty.setVisible(not has_devices)
        if has_devices:
            self.device_list.setCurrentRow(0)
        else:
            self.device_list.setCurrentRow(-1)
            self._on_device_selected(-1)
        self._refresh_summary()

    def _on_device_selected(self, row):
        for index, sess in enumerate(self._sessions):
            card = self._cards.get(sess.address)
            if card is not None:
                card.set_selected(index == row)
        if 0 <= row < len(self._sessions):
            self.debug_box.setCurrentIndex(row)
        self._update_detail_panel()
        self._update_dispatch_state()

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

    def _stop_current_device(self):
        sess = self.current_session()
        if sess is not None:
            sess.stop()

    def _update_detail_panel(self):
        s = self.current_session()
        if s is None:
            self.detail_device_name.setText("未选择设备")
            self.detail_state_badge.setVisible(False)
            self.detail_task_label.setText("—")
            self.detail_node_label.setText("—")
            self.detail_node_text_label.setText("")
            self.detail_done_value.setText("0")
            self.detail_fail_value.setText("0")
            self.detail_fail_value.setProperty("alert", "false")
            _repolish(self.detail_fail_value)
            self.detail_shot_value.setText("—")
            self.detail_shot_value.setProperty("alert", "false")
            _repolish(self.detail_shot_value)
            self.device_stop_button.setEnabled(False)
            return

        self.detail_device_name.setText(s.name)
        self.detail_state_badge.setVisible(True)
        self.detail_state_badge.setText(s.state)
        tone = _state_tone(s.state)
        self.detail_state_badge.setProperty("tone", tone)
        _repolish(self.detail_state_badge)
        self.detail_task_label.setText(s.current or "—")
        self.detail_node_label.setText(s.node or "—")
        self.detail_node_text_label.setText(s.node_text or "")
        self.detail_done_value.setText(str(s.done_count))
        self.detail_fail_value.setText(str(s.fail_count))
        self.detail_fail_value.setProperty(
            "alert", "true" if s.fail_count else "false")
        _repolish(self.detail_fail_value)
        self.detail_shot_value.setText(
            str(s.shot_ms) if s.shot_ms is not None else "—")
        self.detail_shot_value.setProperty(
            "alert",
            "true" if (s.shot_ms is not None and s.shot_ms > SHOT_MS_WARN)
            else "false")
        _repolish(self.detail_shot_value)
        self.device_stop_button.setEnabled(bool(s.current))

    # ============================================================ 轴列表
    def _rebuild_boss_chips(self, bosses):
        if self._chip_group is not None:
            self._chip_group.deleteLater()
        while self.chip_layout.count():
            item = self.chip_layout.takeAt(0)
            widget = item.widget() if item is not None else None
            if widget is not None:
                widget.deleteLater()

        self._chip_group = QButtonGroup(self)
        self._chip_group.setExclusive(True)
        for boss in bosses:
            chip = QPushButton(boss)
            chip.setObjectName("bossChip")
            chip.setCheckable(True)
            chip.setChecked(boss == self._boss_filter)
            chip.setFixedHeight(26)
            chip.setCursor(Qt.PointingHandCursor)
            chip.clicked.connect(lambda _checked, value=boss: self._set_boss_filter(value))
            self._chip_group.addButton(chip)
            self.chip_layout.addWidget(chip)
        self.chip_host.updateGeometry()

    def _set_boss_filter(self, boss):
        self._boss_filter = boss
        self._filter_axes(self.search_box.text())
        self.axis_list.scrollToTop()

    def reload_axes(self):
        tasks = list(runner.load_tasks(self.base_dir))
        tasks.extend((axis.name, axis) for axis in atl.list_axes(self.base_dir))
        self._axis_tasks = list(tasks)

        groups = {}
        for name, entry in tasks:
            groups.setdefault(boss_group(name), []).append((name, entry))
        bosses = [boss for boss in _BOSS_ORDER if boss in groups]
        if self._boss_filter not in ("全部",) + _BOSS_ORDER:
            self._boss_filter = "全部"
        self._rebuild_boss_chips(["全部"] + list(_BOSS_ORDER))

        selected_name = self._selected_axis[0] if self._selected_axis else ""
        self.axis_list.blockSignals(True)
        self.axis_list.clear()
        for boss in bosses:
            header = QListWidgetItem(f"{boss} · {len(groups[boss])} 条")
            header.setFlags(Qt.ItemIsEnabled)
            header.setData(Qt.UserRole + 2, boss)
            header.setData(Qt.UserRole + 3, True)
            header.setSizeHint(QSize(0, 30))
            header.setForeground(QColor("#667085"))
            self.axis_list.addItem(header)
            for name, entry in sorted(groups[boss], key=lambda pair: pair[0].lower()):
                is_atl = isinstance(entry, atl.AtlAxis)
                kind = "atl" if is_atl else _maa_axis_kind(self.base_dir, entry)
                kind_label = _axis_kind_label(kind)
                display = f"{name}  · {kind_label}" if kind_label else name
                child = QListWidgetItem(display)
                child.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                child.setData(Qt.UserRole, entry)
                child.setData(Qt.UserRole + 1, name)
                child.setData(Qt.UserRole + 2, boss)
                child.setData(Qt.UserRole + 4, kind)
                child.setSizeHint(QSize(0, 40))
                if is_atl:
                    child.setToolTip(f"类型：ATL\nATL 轴：{entry.path}")
                elif kind_label:
                    child.setToolTip(f"类型：{kind_label}\n{name}")
                else:
                    child.setToolTip(name)
                self.axis_list.addItem(child)
                if name == selected_name:
                    self.axis_list.setCurrentItem(child)

        restored = self.axis_list.currentItem()
        if restored is not None and restored.data(Qt.UserRole + 1):
            self._selected_axis = (
                restored.data(Qt.UserRole + 1), restored.data(Qt.UserRole))
        else:
            self._selected_axis = None
        self.axis_list.blockSignals(False)

        self._filter_axes(self.search_box.text())
        self._set_status(f"轴库已更新，共 {len(tasks)} 条", "idle")

    def _filter_axes(self, text):
        query = (text or "").strip().lower()
        filter_boss = self._boss_filter
        visible_bosses = set()
        visible_count = 0

        for index in range(self.axis_list.count()):
            item = self.axis_list.item(index)
            if item.data(Qt.UserRole + 3):
                continue
            boss = item.data(Qt.UserRole + 2) or "其他"
            name = item.data(Qt.UserRole + 1) or ""
            kind = item.data(Qt.UserRole + 4) or ""
            match_boss = filter_boss == "全部" or boss == filter_boss
            match_text = (not query or query in name.lower()
                          or _axis_kind_matches(kind, query))
            if match_boss and match_text:
                visible_bosses.add(boss)
                visible_count += 1

        for index in range(self.axis_list.count()):
            item = self.axis_list.item(index)
            boss = item.data(Qt.UserRole + 2) or "其他"
            if item.data(Qt.UserRole + 3):
                item.setHidden(boss not in visible_bosses)
            else:
                name = item.data(Qt.UserRole + 1) or ""
                kind = item.data(Qt.UserRole + 4) or ""
                match_boss = filter_boss == "全部" or boss == filter_boss
                match_text = (not query or query in name.lower()
                              or _axis_kind_matches(kind, query))
                item.setHidden(not (match_boss and match_text))

        current = self.axis_list.currentItem()
        if current is not None and current.isHidden():
            self.axis_list.setCurrentItem(None)

        total = len(self._axis_tasks)
        filtering = bool(query) or filter_boss != "全部"
        self.axis_count_badge.setText(
            f"{visible_count}/{total}" if filtering else str(total))

        if total == 0:
            self.axis_empty.set_text(
                "还没有轴", "点击右上角「轴生成 / 分享码」生成后会自动出现在这里")
            self.axis_empty.setVisible(True)
            self.axis_list.setVisible(False)
        elif visible_count == 0:
            self.axis_empty.set_text("没有匹配的轴", "换个关键词，或切换到「全部」BOSS")
            self.axis_empty.setVisible(True)
            self.axis_list.setVisible(False)
        else:
            self.axis_empty.setVisible(False)
            self.axis_list.setVisible(True)
        self._update_dispatch_state()

    def _on_axis_selection_changed(self, current, _previous):
        if current is not None and current.data(Qt.UserRole + 1):
            self._selected_axis = (
                current.data(Qt.UserRole + 1), current.data(Qt.UserRole))
        else:
            self._selected_axis = None
        self._update_dispatch_state()

    def _on_axis_double_clicked(self, item):
        if item is not None and item.data(Qt.UserRole + 1):
            self.dispatch_selected()

    def _update_dispatch_state(self):
        sess = self.current_session()
        axis = self._selected_axis
        if axis and sess and (sess.busy or sess.current):
            self.dispatch_hint.setText(f"已选：{axis[0]}")
            self.dispatch_button.setText("设备运行中（不排队）")
            self.dispatch_button.setEnabled(False)
        elif axis and sess:
            self.dispatch_hint.setText(f"已选：{axis[0]}")
            self.dispatch_button.setText(f"派发至 {sess.name}")
            self.dispatch_button.setEnabled(True)
        elif axis:
            self.dispatch_hint.setText(f"已选：{axis[0]}")
            self.dispatch_button.setText("先选择左侧设备")
            self.dispatch_button.setEnabled(False)
        else:
            self.dispatch_hint.setText("选择一条轴后派发")
            self.dispatch_button.setText(
                "请选择要派发的轴" if sess else "请选择设备与轴")
            self.dispatch_button.setEnabled(False)

    def _probe_before_dispatch(self, sess, is_atl=False):
        """派发前实测截图耗时，结果写入设备卡/详情。

        原生轴（Maa 截图识别）失败或过慢会被拦下；ATL 轴走内存帧、不依赖
        截图，检测结果只作展示，失败/过慢不阻止派发。
        """
        self._set_status(f"{sess.name}：正在检测截图耗时…", "idle")
        self.dispatch_button.setEnabled(False)
        QApplication.processEvents()
        error = None
        median = None
        samples = ()
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            median, samples = sess.probe_screencap(
                samples=SHOT_SAMPLES,
                log=lambda message: self.append_log(sess, message))
        except runner.RunnerError as exc:
            error = ("失败", str(exc))
        except Exception as exc:              # noqa: BLE001
            error = ("异常", f"{type(exc).__name__}: {exc}")
        finally:
            QApplication.restoreOverrideCursor()
            self._update_dispatch_state()

        if error is not None:
            kind, detail = error
            self.append_log(sess, f"派发前截图检测{kind}：{detail}")
            if is_atl:
                self.append_log(sess, "ATL 轴不依赖截图，继续派发")
                self._set_status(f"{sess.name} 截图检测{kind}（ATL 继续）", "idle")
                return True
            self._set_status(f"{sess.name} 截图检测{kind}，未派发", "error")
            QMessageBox.warning(
                self, "派发前检测",
                f"{sess.name} 截图检测{kind}：\n{detail}\n\n本次未派发。")
            return False

        sample_text = " / ".join(str(value) for value in samples)
        self.append_log(
            sess, f"截图耗时：{median}ms（{len(samples)} 次：{sample_text} ms）")
        if not is_atl and median > SHOT_MS_WARN:
            self.append_log(
                sess, f"截图耗时偏慢：{median}ms（阈值 {SHOT_MS_WARN}ms）")
            self._set_status(
                f"{sess.name} 截图耗时 {median}ms（偏慢，仅标红不拦截）", "idle")
            return True
        self._set_status(f"{sess.name} 截图耗时 {median}ms，准备派发", "idle")
        return True

    def dispatch_selected(self):
        item = self.axis_list.currentItem()
        if item is None or not item.data(Qt.UserRole + 1):
            QMessageBox.information(self, "执行台", "先在轴库里选一条具体的轴。")
            return
        sess = self.current_session()
        if sess is None:
            QMessageBox.information(self, "执行台", "先在左侧选一台设备，再派发。")
            return

        name = item.data(Qt.UserRole + 1)
        entry = item.data(Qt.UserRole)
        if sess.busy or sess.current:
            self.append_log(sess, f"设备正在运行中，未排队：{name}")
            self._set_status(f"{sess.name} 正在运行，等当前轴结束再派发", "running")
            return
        remaining_seconds = None
        remaining_label = ""
        if self.remaining_check.isChecked():
            text = self.remaining_input.text().strip()
            if not text.isdigit() or not 21 <= int(text) <= 90:
                QMessageBox.warning(
                    self, "余刀剩余时间",
                    "余刀剩余时间请填写 21~90 之间的秒数（90 = 完整 1:30）")
                return
            remaining_seconds = int(text)
            if remaining_seconds != 90:
                reply = QMessageBox.question(
                    self, "确认余刀剩余时间",
                    f"当前余刀剩余时间为 {remaining_seconds} 秒（不是 90 秒）。\n"
                    f"将按该时间处理后再派发，确定继续吗？",
                    QMessageBox.Yes | QMessageBox.No,
                    QMessageBox.No)
                if reply != QMessageBox.Yes:
                    return
            remaining_label = f"余刀剩余时间 {remaining_seconds} 秒"

        is_atl = isinstance(entry, atl.AtlAxis)
        if not self._probe_before_dispatch(sess, is_atl=is_atl):
            return

        if is_atl:
            def _atl_overrides():
                overrides = dict(sess.atl_overrides)
                if remaining_seconds is not None:
                    overrides["total_seconds"] = 90
                    overrides["current_seconds"] = remaining_seconds
                return overrides

            try:
                request = atl.prepare_run(entry, sess.device, _atl_overrides())
            except atl.AtlNeedPid:
                preset = ""
                if sess.atl_overrides.get("pid") is not None:
                    preset = str(sess.atl_overrides.get("pid"))
                value, accepted = QInputDialog.getText(
                    self, "ATL 轴",
                    f"{name}\n\n未能自动识别模拟器内核 PID，请填写该设备对应的\n"
                    f"模拟器内核进程 PID（留空则由 ATL 自动探测）：",
                    text=preset)
                if not accepted:
                    return
                value = value.strip()
                if value and not value.isdigit():
                    QMessageBox.warning(self, "ATL 轴", "PID 应为纯数字，或留空。")
                    return
                sess.atl_overrides["pid"] = int(value) if value else None
                try:
                    request = atl.prepare_run(entry, sess.device, _atl_overrides())
                except atl.AtlError as exc:
                    self.append_log(sess, f"ATL 轴无法启动：{exc}")
                    self._set_status("ATL 轴无法启动", "error")
                    return
            except atl.AtlError as exc:
                self.append_log(sess, f"ATL 轴无法启动：{exc}")
                self._set_status("ATL 轴无法启动", "error")
                return
            started = sess.dispatch(name, entry, request=request)
        else:
            pipeline_override = None
            verify_plan = None
            kind = _maa_axis_kind(self.base_dir, entry)
            if kind in ("set", "ub"):
                try:
                    if remaining_seconds is not None:
                        target = pipeline.normalize_remaining(str(remaining_seconds))
                    else:
                        target = pipeline.remaining_default(
                            self.base_dir, name, entry)
                    pipeline_override = pipeline.runtime_override(
                        self.base_dir, name, entry, target)
                    verify_plan = pipeline.verification_plan(
                        self.base_dir, name, entry, target,
                        nodes=pipeline_override)
                except ValueError as exc:
                    QMessageBox.warning(self, "余刀剩余时间", str(exc))
                    return
                except Exception as exc:              # noqa: BLE001
                    self.append_log(sess, f"应用余刀剩余时间失败：{exc}")
                    self._set_status("应用余刀剩余时间失败", "error")
                    return
            started = sess.dispatch(
                name, entry, pipeline_override=pipeline_override,
                verify_plan=verify_plan)
        if not started:
            self.append_log(sess, f"设备正在运行中，未排队：{name}")
            self._set_status(f"{sess.name} 正在运行，等当前轴结束再派发", "running")
            return
        self._set_detail_tab(0)
        suffix_parts = []
        if isinstance(entry, atl.AtlAxis):
            suffix_parts.append("ATL")
        if remaining_label:
            suffix_parts.append(remaining_label)
        suffix = f"（{'，'.join(suffix_parts)}）" if suffix_parts else ""
        self.append_log(sess, f"已派发：{name}{suffix}")

    def _on_debug_mode_toggled(self, checked):
        self.debug_options.enabled = bool(checked)
        target = self.base_dir / "debug" / "clicks"
        if checked:
            self.append_log(None, f"调试模式已开启：执行轴时保存识别截图到 {target}")
            self._set_status(f"调试模式已开启：识别截图 → {target}", "running")
        else:
            self.append_log(None, "调试模式已关闭")
            self._set_status("调试模式已关闭", "idle")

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
        self._update_detail_panel()
        self._refresh_summary()
        self._update_dispatch_state()

    _LOG_COLORS = (
        "#1d4ed8", "#b45309", "#047857", "#7c3aed",
        "#be123c", "#0e7490", "#4d7c0f", "#9a3412",
    )

    def _session_log_color(self, sess):
        if sess is None:
            return "#475467"
        try:
            index = self._sessions.index(sess)
        except ValueError:
            index = abs(sum(ord(ch) for ch in str(sess.address))) % 997
        return self._LOG_COLORS[index % len(self._LOG_COLORS)]

    def append_log(self, sess, message):
        prefix = f"[{sess.name}] " if sess is not None else ""
        text = prefix + message
        cursor = self.log_view.textCursor()
        cursor.movePosition(QTextCursor.End)
        fmt = QTextCharFormat()
        fmt.setForeground(QColor(self._session_log_color(sess)))
        if self.log_view.document().characterCount() > 1:
            cursor.insertBlock()
        cursor.insertText(text, fmt)
        self.log_view.setTextCursor(cursor)
        self.log_view.ensureCursorVisible()

    def stop_all(self):
        active = [s for s in self._sessions if s.current]
        if not active:
            self.append_log(None, "当前没有在跑的轴")
            return
        answer = QMessageBox.question(
            self, "全部停止",
            f"确定停止正在运行的 {len(active)} 台设备？\n执行台不排队，只停止当前正在执行的轴。",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer != QMessageBox.Yes:
            return
        for sess in active:
            sess.stop()
        self.append_log(None, f"已请求停止 {len(active)} 台设备")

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
