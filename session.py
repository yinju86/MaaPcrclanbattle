#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""一台设备一个执行会话。

执行台是多开并行的：每台模拟器各自持有一个 QThread，同一台设备同一时间
只跑一条轴，不排队（运行中再派发会被拒绝）；不同设备互不影响。界面只跟
DeviceSession 打交道（状态、当前轴、最近节点、完成/失败计数），不碰线程。

状态用中文字符串而不是枚举，是因为它要直接显示在设备卡上。
"""

import queue
import threading

from PyQt5.QtCore import QObject, QThread, pyqtSignal

import atl
import runner

STATE_OFFLINE = "未连接"
STATE_CONNECTING = "连接中"
STATE_LOADING = "加载资源"
STATE_READY = "就绪"
STATE_RUNNING = "运行中"
STATE_ERROR = "异常"


class _Worker(QThread):
    """真正干活的线程：一次执行一条轴，Maa 轴才按需连设备、加载资源。"""

    log = pyqtSignal(str)
    state = pyqtSignal(str)
    task = pyqtSignal(str)
    node = pyqtSignal(str, str)
    task_done = pyqtSignal(str, bool)

    def __init__(self, base_dir, device, debug=None, parent=None):
        super().__init__(parent)
        self.base_dir = base_dir
        self.device = device
        self.debug = debug
        self._queue = queue.Queue()
        self._runner = None
        self._atl_stop = None
        self._closing = False

    # ---------------------------------------------------------- 外部接口
    def enqueue(self, name, entry, request=None, pipeline_override=None,
                verify_plan=None, verify=True):
        if self._closing:
            return
        self._queue.put((name, entry, request, pipeline_override, verify_plan,
                         verify))

    def stop_current(self):
        target = self._runner
        if target is not None:
            target.stop()
        event = self._atl_stop
        if event is not None:
            event.set()

    def shutdown(self):
        self._closing = True
        self.stop_current()
        self._queue.put(None)

    @property
    def runner(self):
        return self._runner

    # ---------------------------------------------------------- 线程主体
    def _ensure_maa(self):
        """第一次接到 Maa 轴时才连设备、加载资源。"""
        if self._runner is not None:
            return
        self.state.emit(STATE_CONNECTING)
        active = runner.Runner(
            self.base_dir,
            log=self.log.emit,
            progress=self._on_progress,
            debug=self.debug,
            tag=self.device.get("name") or self.device.get("address") or "",
        )
        self._runner = active
        active.connect(self.device)
        self.state.emit(STATE_LOADING)
        active.load_resource()

    def _run_atl(self, request, verify=True):
        event = threading.Event()
        self._atl_stop = event
        tag = "ATL"

        def node(name, text):
            self.node.emit(name or tag, text or "")

        try:
            return atl.run_axis(request, log=self.log.emit, node=node,
                                stop_event=event, debug=self.debug,
                                verify=verify)
        except Exception as exc:              # noqa: BLE001
            self.log.emit(f"ATL 执行异常：{type(exc).__name__}: {exc}")
            return False
        finally:
            self._atl_stop = None

    def run(self):
        while True:
            item = self._queue.get()
            if item is None:
                break
            name, entry, request, pipeline_override, verify_plan, verify = item

            if isinstance(entry, atl.AtlAxis):
                self.task.emit(name)
                self.state.emit(STATE_RUNNING)
                ok = self._run_atl(request, verify=verify)
                self.task.emit("")
                self.task_done.emit(name, ok)
                self.state.emit(STATE_READY)
                continue

            try:
                self._ensure_maa()
            except runner.RunnerError as exc:
                self.log.emit(str(exc))
                self.task.emit(name)
                self.task_done.emit(name, False)
                self.task.emit("")
                self.state.emit(STATE_ERROR)
                return
            self.task.emit(name)
            self.state.emit(STATE_RUNNING)
            ok = False
            try:
                ok = self._runner.run(
                    entry, name=name, pipeline_override=pipeline_override,
                    verify_plan=verify_plan)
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
        self.done_count = 0
        self.fail_count = 0
        self.shot_ms = None        # 最近一次实测截图耗时（中位数，ms）
        self.shot_samples = ()     # 各次样本（ms），悬停/详情用

        self.atl_overrides = {}
        self._worker = None
        self._dispatch_pending = False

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
    def dispatch(self, name, entry, request=None, pipeline_override=None,
                 verify_plan=None, verify=True):
        """直接派发一条轴；这台设备正在连接/运行则拒绝（不排队）。"""
        if self.busy or self.current or self._dispatch_pending:
            return False
        self._dispatch_pending = True
        if isinstance(entry, atl.AtlAxis) and request is None:
            request = atl.prepare_run(entry, self.device, self.atl_overrides)
        if self._worker is None or not self._worker.isRunning():
            self._worker = _Worker(self.base_dir, self.device, debug=self.debug)
            self._worker.log.connect(self.log_message)
            self._worker.state.connect(self._on_state)
            self._worker.task.connect(self._on_task)
            self._worker.node.connect(self._on_node)
            self._worker.task_done.connect(self._on_task_done)
            self._worker.finished.connect(self._on_thread_finished)
            self._worker.start()
        self._worker.enqueue(name, entry, request, pipeline_override, verify_plan,
                             verify)
        return True

    # ------------------------------------------------------------ 截图耗时
    def probe_screencap(self, samples=3, log=None):
        """实测当前设备的截图耗时，更新并返回 (中位 ms, 各次 ms 列表)。

        已连着（且资源已加载）就直接复用现有控制器；还没连接时临时建一个
        只连接、不加载资源的 Runner，测完即关，不影响后面派发时的正常连接。
        失败抛 runner.RunnerError。
        """
        target = self.runner
        temp = None
        if target is None or not target.ready:
            temp = runner.Runner(self.base_dir, log=log or (lambda _message: None),
                                 tag=self.name)
            try:
                temp.connect(self.device)
            except Exception:
                temp.close()
                raise
            target = temp
        try:
            median_ms, samples_ms = target.measure_screencap(samples=samples)
        finally:
            if temp is not None:
                temp.close()
        self.shot_ms = int(round(median_ms))
        self.shot_samples = tuple(int(round(value)) for value in samples_ms)
        self.changed.emit()
        return self.shot_ms, self.shot_samples

    def stop(self):
        """停掉当前这条轴。"""
        if self._worker is not None:
            self._worker.stop_current()

    def shutdown(self):
        self._dispatch_pending = False
        worker = self._worker
        if worker is not None:
            worker.shutdown()
            worker.wait(4000)
            self._worker = None
        try:
            atl.release_device(self.device.get("address", ""))
        except Exception:
            pass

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
        # 只有当前节点带 focus 提示时才更新；后续无 focus 的执行节点不要清空
        # 上一条提示，否则提示会在节点链瞬间闪过，界面上看起来像没有提示。
        if text and str(text).strip():
            self.node_text = str(text).strip()
        self.changed.emit()

    def _on_task_done(self, _name, ok):
        self._dispatch_pending = False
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
        self._dispatch_pending = False
        self._worker = None
        if self.state not in (STATE_ERROR, STATE_OFFLINE):
            self.state = STATE_OFFLINE
        self.changed.emit()
