#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""自带的 Maa 执行器：替代 MFAWPF。

原来「连设备 → 加载资源 → 跑脚本 → 看日志」这四件事由 MFAWPF.exe 完成，
安装包里因此要多带一个 58MB 的 WPF 程序，还要求用户自己装 .NET 8 桌面运行库。
这一层其实只是 MaaFramework 的薄封装，本模块用官方 Python 绑定（maafw）
直接实现：

- 界面：cockpit_ui.py（执行台，多开并行）
- 命令行：cli.py 的 `run` 子命令

本模块不 import PyQt5，也不在导入时就 import maa —— 只有真要跑的时候才加载，
加载失败（缺 DLL / 缺 VC 运行库）能给出人话提示，而不是把整个程序拖崩。
"""

import json
import queue
import re
import threading
import time
from pathlib import Path

# 连接设备一般一两秒，给足余量防止模拟器启动慢
CONNECT_TIMEOUT = 60
# 加载 resource：OCR 模型 20MB 左右，冷启动要几秒
RESOURCE_TIMEOUT = 180
# 单次任务默认不设上限（一整套轴可能跑一两分钟，尾刀更久），由调用方按需传
TASK_TIMEOUT = 0


class RunnerError(RuntimeError):
    """执行链路上的可预期错误，界面/命令行直接显示这句话。"""


class DebugOptions:
    """调试模式的共享开关。

    主界面每次打开都新建一个（默认关闭、不落盘），所有设备会话共用同一个实例，
    所以界面上勾一下对所有已经连着的设备立即生效，不用重连。
    """

    def __init__(self):
        self.enabled = False


class _ClickDumper:
    """把每次点击前的那一帧存成 PNG。

    写盘（PNG 编码 + 落盘）放在后台线程：通知回调里只做一次数组拷贝，
    不能因为开调试模式就多花几十毫秒，把出刀时序拖慢。
    """

    def __init__(self, out_dir, tag=""):
        self.out_dir = Path(out_dir)
        self.tag = tag or "device"
        self._queue = queue.Queue()
        self._thread = None

    def submit(self, frame, node, param, log):
        self._ensure_thread()
        self._queue.put((time.time(), frame, node or "", dict(param or {}), log))

    def _ensure_thread(self):
        if self._thread is not None and self._thread.is_alive():
            return
        self._thread = threading.Thread(
            target=self._run, name="maa-click-dump", daemon=True)
        self._thread.start()

    def _run(self):
        while True:
            stamp, frame, node, param, log = self._queue.get()
            try:
                path = self._save(frame, stamp, node, param)
                detail = f"节点 {node or '?'}"
                if "x" in param and "y" in param:
                    detail += f"，点击 ({param['x']}, {param['y']})"
                log(f"[调试] 点击前帧：{path.name}（{detail}）")
            except Exception as exc:              # noqa: BLE001
                try:
                    log(f"[调试] 保存点击前帧失败：{exc}")
                except Exception:
                    pass

    def _save(self, frame, stamp, node, param):
        self.out_dir.mkdir(parents=True, exist_ok=True)
        local = time.localtime(stamp)
        millis = int((stamp - int(stamp)) * 1000)
        safe_node = re.sub(r'[\\/:*?"<>|\s]+', "_", node) or "node"
        coord = ""
        if "x" in param and "y" in param:
            coord = f"_x{param['x']}_y{param['y']}"
        name = (time.strftime("%Y%m%d-%H%M%S", local)
                + f"-{millis:03d}_{self.tag}_{safe_node}{coord}.png")
        path = self.out_dir / name
        _write_png(frame, path)
        return path


def _write_png(frame, path):
    """把 MaaFramework 给的 BGR numpy 帧写成 PNG（无头环境也能用）。"""
    image = _ndarray_to_qimage(frame)
    if not image.save(str(path), "PNG"):
        raise RuntimeError("QImage.save 返回失败")


def _ndarray_to_qimage(frame):
    from PyQt5.QtGui import QImage

    if frame.ndim == 2:
        frame = frame[:, :, None]
    height, width, channels = frame.shape[0], frame.shape[1], frame.shape[2]
    if channels == 1:
        image = QImage(frame.data, width, height, frame.strides[0],
                       QImage.Format_Grayscale8)
    else:
        image = QImage(frame.data, width, height, frame.strides[0],
                       QImage.Format_RGB888).rgbSwapped()
    return image.copy()


def load_tasks(base_dir=None):
    """读 interface.json 的 task 列表，返回 [(显示名, entry), ...]。

    脚本生成器每生成一条轴就会往这里登记一条，所以列表就是「已生成的脚本」。
    """
    base = Path(base_dir) if base_dir else Path.cwd()
    path = base / "interface.json"
    if not path.is_file():
        return []
    try:
        with open(path, "r", encoding="utf-8") as fp:
            data = json.load(fp)
    except Exception:
        return []

    tasks = []
    for task in data.get("task") or []:
        if not isinstance(task, dict):
            continue
        name = str(task.get("name") or "").strip()
        entry = str(task.get("entry") or "").strip()
        if name and entry:
            tasks.append((name, entry))
    return tasks


def _focus_text(focus):
    """把节点 focus 压成一行提示。

    MaaFramework 里 focus 一般是 {"start": "...", "end": "..."}，
    优先用开头那句（正是执行前想看到的东西）。
    """
    if not focus:
        return ""
    if isinstance(focus, dict):
        for key in ("start", "end"):
            value = focus.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return ""
    if isinstance(focus, (list, tuple)):
        parts = [str(x).strip() for x in focus if str(x).strip()]
        return " / ".join(parts)
    return str(focus).strip()


class Runner:
    """一条执行链路：设备 → 控制器 → 资源 → 任务器。

    典型用法（见 session._Worker.run）：

        r = Runner(base_dir)
        device = r.list_devices()[0]
        r.connect(device)
        r.load_resource()
        r.run(entry)
    """

    def __init__(self, base_dir=None, log=None, progress=None,
                 debug=None, tag=""):
        self.base_dir = Path(base_dir).resolve() if base_dir else Path.cwd()
        self._log_cb = log or (lambda _message: None)
        # progress(kind, name, text)：界面上的「实时进度」用，kind 见 _emit_progress
        self._progress_cb = progress or (lambda _kind, _name, _text: None)
        # 调试模式共享开关（DebugOptions），None 表示不启用
        self._debug = debug
        # 存点击前帧时用作文件名前缀，区分多开时的设备
        self.tag = re.sub(r'[\\/:*?"<>|\s]+', "_", str(tag or "")) or "device"
        self._current_node = ""
        self._dumper = None

        self._notification = None
        self._resource = None
        self._controller = None
        self._tasker = None
        self._toolkit_inited = False
        self._stop = threading.Event()

    # ------------------------------------------------------------ 日志
    def _log(self, message):
        try:
            self._log_cb(message)
        except Exception:
            # 日志回调是界面/命令行提供的，出问题不能影响执行
            pass

    def log(self, message):
        self._log(message)

    def _emit_progress(self, kind, name, text=""):
        try:
            self._progress_cb(kind, name, text)
        except Exception:
            pass

    # -------------------------------------------------------- 框架加载
    def _binding(self):
        """延迟加载 maafw，并把「缺库」翻译成人话。"""
        import dll_guard

        dll_guard.preload_msvcp()
        try:
            import maa  # noqa: F401  仅用于确认包在
            from maa.notification_handler import (  # noqa: F401
                NotificationHandler, NotificationType)
            from maa.controller import AdbController  # noqa: F401
            from maa.tasker import Tasker  # noqa: F401
            from maa.resource import Resource  # noqa: F401
            from maa.toolkit import Toolkit  # noqa: F401

            # 在这里就把 native 拉起来：加载失败要现在报，别等用户点了「开始执行」
            from maa.library import Library

            Library.framework()
            Library.toolkit()
        except Exception as exc:  # pragma: no cover - 只在环境不完整时触发
            cause = getattr(exc, "__cause__", None)
            detail = f"{type(exc).__name__}: {exc}"
            if cause:
                detail += f"（底层：{type(cause).__name__}: {cause}）"
            raise RunnerError(
                "加载 MaaFramework 失败，无法执行脚本。\n"
                "源码运行请先 pip install -r assets/requirements.txt；"
                "如果用的是发布包，多半是缺少 VC++ 运行库。\n"
                f"原始错误：{detail}"
            ) from exc
        return maa

    def _handler(self):
        """通知回调：把任务开始/成功/失败转成日志。"""
        if self._notification is not None:
            return self._notification

        from maa.notification_handler import NotificationHandler, NotificationType

        log = self._log
        progress = self._emit_progress
        owner = self

        class Handler(NotificationHandler):
            def on_tasker_task(self, noti_type, detail):
                entry = getattr(detail, "entry", "")
                if noti_type == NotificationType.Starting:
                    log(f"开始执行：{entry}")
                    self._progress("task", entry, "start")
                elif noti_type == NotificationType.Succeeded:
                    log(f"执行完成：{entry}")
                    self._progress("task", entry, "succeeded")
                elif noti_type == NotificationType.Failed:
                    log(f"执行失败：{entry}（画面没对上，或设备中途断开）")
                    self._progress("task", entry, "failed")

            def on_node_recognition(self, noti_type, detail):
                # 每识别命中一个节点就报一次，界面上就是「实时进度」
                if noti_type != NotificationType.Succeeded:
                    return
                name = getattr(detail, "name", "")
                if name:
                    owner._current_node = name
                self._progress(
                    "node",
                    name,
                    _focus_text(getattr(detail, "focus", None)),
                )

            def on_node_action(self, noti_type, detail):
                if noti_type == NotificationType.Starting:
                    owner._current_node = getattr(detail, "name", "") or owner._current_node

            def on_controller_action(self, noti_type, detail):
                action = getattr(detail, "action", "")
                # 只提示连接环节，点击/滑动太密，会把日志刷没
                if action == "connect":
                    log(f"设备连接：{noti_type.name}")
                    return
                if noti_type == NotificationType.Starting:
                    owner._maybe_dump_click(action, getattr(detail, "param", None))

            def on_unknown_notification(self, msg, details):
                if msg.startswith("Controller"):
                    log(f"{msg} {details}")

            def _progress(self, kind, name, text):
                try:
                    progress(kind, name, text)
                except Exception:
                    pass

        self._notification = Handler()
        return self._notification

    # ------------------------------------------------------------ 调试模式
    def _maybe_dump_click(self, action, param):
        """调试模式：点击刚要发出去时，把控制器缓存的上一帧拷一份存盘。

        控制器缓存的就是触发这次点击的那次截图（识别→点击之间不会重新截屏），
        也就是「执行点击的前一帧」。开关关闭时这里只做一次布尔判断。
        """
        if action != "click":
            return
        debug = self._debug
        if debug is None or not getattr(debug, "enabled", False):
            return
        controller = self._controller
        if controller is None:
            return
        try:
            frame = controller.cached_image
            if frame is None or getattr(frame, "size", 0) == 0:
                return
            frame = frame.copy()
        except Exception:
            return
        dumper = self._dumper
        if dumper is None:
            dumper = _ClickDumper(self.base_dir / "debug" / "clicks", self.tag)
            self._dumper = dumper
        dumper.submit(frame, self._current_node, param, self._log)

    def _ensure_toolkit(self):
        if self._toolkit_inited:
            return
        from maa.toolkit import Toolkit

        Toolkit.init_option(self.base_dir)
        self._toolkit_inited = True

    # ------------------------------------------------------------ 设备
    def list_devices(self):
        """扫描 ADB 设备，返回字典列表（界面/命令行共用）。"""
        self._binding()
        self._ensure_toolkit()
        from maa.toolkit import Toolkit

        try:
            found = Toolkit.find_adb_devices()
        except Exception as exc:
            raise RunnerError(f"扫描设备失败：{exc}") from exc

        devices = []
        for item in found:
            devices.append({
                "name": item.name,
                "address": item.address,
                "adb_path": str(item.adb_path),
                "screencap_methods": item.screencap_methods,
                "input_methods": item.input_methods,
                "config": item.config,
            })
        return devices

    def connect(self, device):
        """连接一台设备，建好控制器。"""
        self._binding()
        from maa.controller import AdbController

        self.close()
        self._log(f"连接设备：{device.get('name') or device.get('address')}")
        try:
            controller = AdbController(
                adb_path=device["adb_path"],
                address=device["address"],
                screencap_methods=device.get("screencap_methods", 0),
                input_methods=device.get("input_methods", 0),
                config=device.get("config") or {},
                notification_handler=self._handler(),
            )
        except Exception as exc:
            raise RunnerError(f"创建控制器失败：{exc}") from exc

        job = controller.post_connection()
        self._wait(job, CONNECT_TIMEOUT, "连接设备")
        if not job.succeeded:
            raise RunnerError(
                f"连接 {device.get('address')} 失败：模拟器没启动、ADB 端口不对，"
                "或设备被别的程序占用。")
        self._controller = controller

    # ------------------------------------------------------------ 资源
    def load_resource(self):
        """加载 resource 目录（pipeline + 图片 + OCR 模型）。"""
        self._binding()
        from maa.resource import Resource

        path = self.base_dir / "resource"
        if not (path / "pipeline").is_dir():
            raise RunnerError(f"找不到脚本目录：{path / 'pipeline'}")

        self._log("加载资源（首次会比较慢）…")
        resource = Resource(notification_handler=self._handler())
        job = resource.post_bundle(path)
        self._wait(job, RESOURCE_TIMEOUT, "加载资源")
        if not job.succeeded:
            raise RunnerError("加载 resource 失败：检查 resource/pipeline 下的脚本是否完整。")
        self._resource = resource

    # ------------------------------------------------------------ 执行
    def run(self, entry, timeout=TASK_TIMEOUT):
        """执行一条脚本入口，阻塞到结束。返回是否成功。"""
        if self._resource is None or self._controller is None:
            raise RunnerError("还没连设备或没加载资源，不能执行。")

        from maa.tasker import Tasker

        self._stop.clear()
        tasker = Tasker(notification_handler=self._handler())
        if not tasker.bind(self._resource, self._controller):
            raise RunnerError("任务器绑定失败。")
        if not tasker.inited:
            raise RunnerError("任务器初始化失败：检查资源与控制器是否都就绪。")
        self._tasker = tasker

        job = tasker.post_task(entry)
        try:
            self._wait(job, timeout, f"执行 {entry}")
        finally:
            self._tasker = None
        return bool(job.succeeded)

    def stop(self):
        """请求停止当前任务（可以在另一个线程里调）。"""
        self._stop.set()
        tasker = self._tasker
        if tasker is not None:
            try:
                tasker.post_stop()
                self._log("已请求停止，等当前动作结束…")
            except Exception:
                pass

    # ------------------------------------------------------------ 调试
    @property
    def ready(self):
        return self._resource is not None and self._controller is not None

    def screencap(self):
        """截一张当前画面（BGR ndarray），调试面板用。"""
        if self._controller is None:
            raise RunnerError("还没连接设备，截不到画面。")
        job = self._controller.post_screencap()
        self._wait(job, 10, "截图", cancellable=False)
        if not job.succeeded:
            raise RunnerError("截图失败：设备可能已经断开。")
        return job.get()

    def click(self, x, y):
        """在设备画面上点一下，调试面板用。"""
        if self._controller is None:
            raise RunnerError("还没连接设备，点不了。")
        job = self._controller.post_click(int(x), int(y))
        self._wait(job, 10, "点击", cancellable=False)
        return bool(job.succeeded)

    def node_data(self, name):
        """取某条 pipeline 节点的定义（dict），调试面板用。"""
        if self._resource is None:
            raise RunnerError("还没加载资源，查不到节点。")
        return self._resource.get_node_data(name)

    def _wait(self, job, timeout, what, cancellable=True):
        deadline = time.monotonic() + timeout if timeout else None
        while not job.done:
            if cancellable and self._stop.is_set():
                raise RunnerError(f"{what}已停止")
            if deadline is not None and time.monotonic() > deadline:
                raise RunnerError(f"{what}超时（{timeout} 秒）")
            time.sleep(0.05)

    def close(self):
        self._tasker = None
        self._controller = None
        self._resource = None
