#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""一台设备一个执行会话。

执行台是多开并行的，所以每台模拟器各自持有一个 QThread + 一个任务队列：
同一台设备上的轴按顺序跑，不同设备之间互不影响。界面只跟 DeviceSession
打交道（状态、当前轴、最近节点、队列长度），不直接碰线程。

状态用中文字符串而不是枚举，是因为它要直接显示在设备卡上。
"""

import queue

from PyQt5.QtCore import QObject, QThread, pyqtSignal

import runner

STATE_OFFLINE = "未连接"
STATE_CONNECTING = "连接中"
STATE_LOADING = "加载资源"
STATE_READY = "就绪"
STATE_RUNNING = "运行中"
STATE_ERROR = "异常"


class _Worker(QThread):
    """真正干活的线程：连一次设备、加载一次资源，然后不断从队列里取轴来跑。"""

    log = pyqtSignal(str)
    state = pyqtSignal(str)
    task = pyqtSignal(str)
    node = pyqtSignal(str, str)
    queue_size = pyqtSignal(int)
    task_done = pyqtSignal(str, bool)

    def __init__(self, base_dir, device, debug=None, parent=None):
        super().__init__(parent)
        self.base_dir = base_dir
        self.device = device
        self.debug = debug
        self._queue = queue.Queue()
        self._runner = None
        self._closing = False

    # ---------------------------------------------------------- 外部接口
    def enqueue(self, name, entry):
        if self._closing:
            return
        self._queue.put((name, entry))
        self.queue_size.emit(self._queue.qsize())

    def stop_current(self):
        target = self._runner
        if target is not None:
            target.stop()

    def shutdown(self):
        self._closing = True
        self.stop_current()
        self._queue.put(None)

    @property
    def runner(self):
        return self._runner

    # ---------------------------------------------------------- 线程主体
    def run(self):
        self.state.emit(STATE_CONNECTING)
        active = runner.Runner(
            self.base_dir,
            log=self.log.emit,
            progress=self._on_progress,
            debug=self.debug,
            tag=self.device.get("name") or self.device.get("address") or "",
        )
        self._runner = active
        try:
            active.connect(self.device)
            self.state.emit(STATE_LOADING)
            active.load_resource()
        except runner.RunnerError as exc:
            self.log.emit(str(exc))
            self.state.emit(STATE_ERROR)
            return
        self.state.emit(STATE_READY)

        while True:
            item = self._queue.get()
            if item is None:
                break
            name, entry = item
            self.queue_size.emit(self._queue.qsize())
            self.task.emit(name)
            self.state.emit(STATE_RUNNING)
            ok = False
            try:
                ok = active.run(entry)
            except runner.RunnerError as exc:
                self.log.emit(str(exc))
            self.task.emit("")
            self.task_done.emit(name, ok)
            self.state.emit(STATE_READY)

        self.state.emit(STATE_OFFLINE)

    def _on_progress(self, kind, name, text):
        if kind == "node":
            self.node.emit(name, text)


class DeviceSession(QObject):
    """界面用的门面：包住 _Worker，维护可显示的字段。"""

    changed = pyqtSignal()
    log_message = pyqtSignal(str)

    def __init__(self, device, base_dir, debug=None, parent=None):
        super().__init__(parent)
        self.device = device
        self.base_dir = base_dir
        self.debug = debug

        self.state = STATE_OFFLINE
        self.current = ""          # 正在跑的轴名
        self.node = ""             # 最近识别命中的节点
        self.node_text = ""        # 节点 focus 提示
        self.queue_len = 0
        self.done_count = 0
        self.fail_count = 0

        self._worker = None

    # ------------------------------------------------------------ 基本信息
    @property
    def address(self):
        return self.device.get("address", "")

    @property
    def name(self):
        return self.device.get("name") or self.address

    @property
    def busy(self):
        return self.state in (STATE_CONNECTING, STATE_LOADING, STATE_RUNNING)

    @property
    def runner(self):
        worker = self._worker
        return worker.runner if worker is not None else None

    # ------------------------------------------------------------ 派发
    def dispatch(self, name, entry):
        """把一条轴放进这台设备的队列；线程没起来就现在起来（会先连设备）。"""
        if self._worker is None or not self._worker.isRunning():
            self._worker = _Worker(self.base_dir, self.device, debug=self.debug)
            self._worker.log.connect(self.log_message)
            self._worker.state.connect(self._on_state)
            self._worker.task.connect(self._on_task)
            self._worker.node.connect(self._on_node)
            self._worker.queue_size.connect(self._on_queue)
            self._worker.task_done.connect(self._on_task_done)
            self._worker.finished.connect(self._on_thread_finished)
            self._worker.start()
        self._worker.enqueue(name, entry)

    def stop(self):
        """停掉当前这条轴（队列里剩下的保留）。"""
        if self._worker is not None:
            self._worker.stop_current()

    def shutdown(self):
        worker = self._worker
        if worker is None:
            return
        worker.shutdown()
        worker.wait(4000)
        self._worker = None

    # ------------------------------------------------------------ 回调
    def _on_state(self, state):
        self.state = state
        if state in (STATE_READY, STATE_OFFLINE, STATE_ERROR):
            self.current = ""
        self.changed.emit()

    def _on_task(self, name):
        self.current = name
        if name:
            self.node = ""
            self.node_text = ""
        self.changed.emit()

    def _on_node(self, name, text):
        self.node = name
        self.node_text = text
        self.changed.emit()

    def _on_queue(self, size):
        self.queue_len = size
        self.changed.emit()

    def _on_task_done(self, _name, ok):
        if ok:
            self.done_count += 1
        else:
            self.fail_count += 1
        self.changed.emit()

    def _on_thread_finished(self):
        # 线程退出（连接失败 / 主动关闭）：把 worker 清掉，下次派发会重建。
        # 只处理当前 worker，避免旧线程晚到的 finished 把新 worker 清掉。
        if self.sender() is not self._worker:
            return
        self._worker = None
        if self.state not in (STATE_ERROR, STATE_OFFLINE):
            self.state = STATE_OFFLINE
        self.changed.emit()
