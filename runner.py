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
import os
import queue
import re
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import adb_diag

# 连接设备一般一两秒，给足余量防止模拟器启动慢
CONNECT_TIMEOUT = 60
# 加载 resource：OCR 模型 20MB 左右，冷启动要几秒
RESOURCE_TIMEOUT = 180
# 单次任务默认不设上限（一整套轴可能跑一两分钟，尾刀更久），由调用方按需传
TASK_TIMEOUT = 0


class RunnerError(RuntimeError):
    """执行链路上的可预期错误，界面/命令行直接显示这句话。"""


class DebugOptions:
    """两种调试模式的共享开关。

    - enabled：点击调试，执行轴时保存识别截图到 debug/clicks；
    - verify_enabled：核对调试，每次核对都保存带 ROI 框与打分的截图到 debug/verify。

    主界面每次打开都新建一个（默认关闭、不落盘），所有设备会话共用同一个实例，
    所以界面上勾一下对所有已经连着的设备立即生效，不用重连。
    """

    def __init__(self):
        self.enabled = False
        self.verify_enabled = False


_DEBUG_OCR_RE = re.compile(
    r"已\s*识别\s*(\d+\s*[:：]\s*\d+)"
    r"(?:\s*[,，]\s*等待\s*(\d+)\s*号位?\s*ub)?", re.IGNORECASE)
_DEBUG_UB_DONE_RE = re.compile(r"已\s*(?:自动)?\s*ub", re.IGNORECASE)


def _sanitize_filename_part(text, fallback):
    cleaned = re.sub(r'[\\/:*?"<>|\s]+', "_", str(text or "")).strip("_")
    return cleaned or fallback


def _debug_seconds_label(text):
    value = re.sub(r"\s+", "", str(text or "")).replace("：", ":")
    if ":" in value:
        left, right = value.split(":", 1)
        if left.isdigit() and right.isdigit():
            return f"{int(left)}{int(right):02d}"
    digits = re.sub(r"\D", "", value)
    return digits or "0"


class _DebugDumper:
    """调试模式截图：后台线程把帧写进 debug/clicks，不显示、不刷日志。"""

    def __init__(self, out_dir):
        self.out_dir = Path(out_dir)
        self._queue = queue.Queue()
        self._thread = None

    def submit(self, frame, stamp, axis, seconds, slot):
        self._ensure_thread()
        self._queue.put((stamp, frame, axis, seconds, slot))

    def _ensure_thread(self):
        if self._thread is not None and self._thread.is_alive():
            return
        self._thread = threading.Thread(
            target=self._run, name="maa-debug-dump", daemon=True)
        self._thread.start()

    def _run(self):
        while True:
            stamp, frame, axis, seconds, slot = self._queue.get()
            try:
                self._save(frame, stamp, axis, seconds, slot)
            except Exception:
                pass

    def _save(self, frame, stamp, axis, seconds, slot):
        self.out_dir.mkdir(parents=True, exist_ok=True)
        local = time.localtime(stamp)
        millis = int((stamp - int(stamp)) * 1000)
        axis_part = _sanitize_filename_part(axis, "axis")
        seconds_part = _debug_seconds_label(seconds)
        slot_text = "ub"
        if slot is not None and str(slot).strip():
            slot_text = f"{str(slot).strip()}ub"
        stamp_part = f"{time.strftime('%H%M%S', local)}-{millis:03d}"
        name = f"{axis_part}_{seconds_part}_{slot_text}_{stamp_part}.png"
        path = self.out_dir / name
        index = 2
        while path.exists():
            path = self.out_dir / (
                f"{axis_part}_{seconds_part}_{slot_text}_{stamp_part}-{index}.png")
            index += 1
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


def strip_qt_env_for_children():
    """永久摘掉 PyInstaller 注入的 Qt 环境变量，避免 MaaFramework 等原生模块
    之后启动 MuMuManager.exe 时继承，导致 Qt 平台插件初始化弹窗。

    调用时机：GUI 创建完 QApplication 并固定了 Qt 自身的 libraryPaths 之后，
    或 CLI 启动时（CLI 不需要 Qt）。本函数是幂等的。
    """
    for key in ("QT_PLUGIN_PATH", "QML2_IMPORT_PATH",
                "QT_QPA_PLATFORM_PLUGIN_PATH"):
        os.environ.pop(key, None)
    meipass = getattr(sys, "_MEIPASS", None)
    if not meipass:
        return
    try:
        meipass_norm = os.path.normcase(os.path.normpath(meipass))
        current = os.environ.get("PATH", "")
        parts = current.split(os.pathsep) if current else []
        cleaned = []
        for part in parts:
            if not part:
                continue
            norm = os.path.normcase(os.path.normpath(part))
            if norm == meipass_norm or norm.startswith(meipass_norm + os.sep):
                continue
            cleaned.append(part)
        if len(cleaned) != len(parts):
            os.environ["PATH"] = os.pathsep.join(cleaned)
    except Exception:
        pass


@contextmanager
def _clean_qt_env_for_child():
    """临时清掉打包时 PyInstaller 注入的 Qt 环境变量。

    PyInstaller 的 PyQt5 runtime hook 会把 QT_PLUGIN_PATH / QML2_IMPORT_PATH 指向
    打包目录里的 Qt 插件，并把自己的 _internal 塞到 PATH 最前面。
    MaaToolkit 扫描设备时会自动调用系统里装的 MuMuManager.exe（Qt 应用），
    子进程继承这些变量后会去加载我们的 Qt 插件，导致 MuMuManager 报
    "no Qt platform plugin could be initialized"。这里只在扫描期间摘掉，
    扫描完立刻恢复，本进程自己的 Qt 不受影响。
    """
    saved = {}
    for key in ("QT_PLUGIN_PATH", "QML2_IMPORT_PATH",
                "QT_QPA_PLATFORM_PLUGIN_PATH"):
        if key in os.environ:
            saved[key] = os.environ.pop(key)

    saved_path = None
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        try:
            meipass_norm = os.path.normcase(os.path.normpath(meipass))
            current = os.environ.get("PATH", "")
            parts = current.split(os.pathsep) if current else []
            cleaned = []
            for part in parts:
                if not part:
                    continue
                norm = os.path.normcase(os.path.normpath(part))
                if norm == meipass_norm or norm.startswith(meipass_norm + os.sep):
                    continue
                cleaned.append(part)
            if len(cleaned) != len(parts):
                saved_path = current
                os.environ["PATH"] = os.pathsep.join(cleaned)
        except Exception:
            pass

    try:
        yield
    finally:
        for key, value in saved.items():
            os.environ[key] = value
        if saved_path is not None:
            os.environ["PATH"] = saved_path


def _focus_value_text(value):
    """把 focus 里的单条内容转成一行文字（支持字符串/列表/content 对象）。"""
    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (list, tuple)):
        parts = [_focus_value_text(item) for item in value]
        return " / ".join(part for part in parts if part)
    if isinstance(value, dict):
        if "content" in value:
            return _focus_value_text(value.get("content"))
        for key in ("start", "end"):
            if key in value:
                text = _focus_value_text(value.get(key))
                if text:
                    return text
    return ""


def _focus_text(focus, event=None):
    """把节点 focus 压成一行提示。

    MaaFramework 的 focus 是事件表：{"Node.Recognition.Succeeded": "提示", ...}，
    每条消息的值可以是字符串，也可以是带 content / display 的对象；旧脚本里
    还可能是 {"start": ..., "end": ...}。兼容这些写法。
    """
    if not focus or isinstance(focus, bool):
        return ""
    if isinstance(focus, str):
        return focus.strip()
    if isinstance(focus, (list, tuple)):
        return _focus_value_text(focus)
    if isinstance(focus, dict):
        if event and event in focus:
            return _focus_value_text(focus[event])
        for key in ("start", "end"):
            if key in focus:
                text = _focus_value_text(focus[key])
                if text:
                    return text
        if "content" in focus:
            return _focus_value_text(focus)
    return ""


def _load_legacy_focus_tips(resource_dir):
    """读取旧脚本里的 focus:true + focus_tip（MaaFramework 会丢弃 focus_tip）。

    MaaFramework 解析 pipeline 时不认识 focus_tip，旧脚本的提示文字不会进入
    node_data / 通知；这里直接从磁盘上的 JSON 抽出节点名 -> 提示的映射，
    让所有既有脚本不用重新生成也能显示提示。
    """
    tips = {}
    pipeline_dir = Path(resource_dir) / "pipeline"
    if not pipeline_dir.is_dir():
        return tips
    try:
        files = sorted(pipeline_dir.rglob("*.json"))
    except OSError:
        return tips
    for fp in files:
        try:
            data = json.loads(fp.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(data, dict):
            continue
        for name, node in data.items():
            if not isinstance(node, dict) or "focus_tip" not in node:
                continue
            text = _focus_value_text(node.get("focus_tip"))
            if text:
                tips[name] = text
    return tips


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
        self._legacy_focus_tips = {}
        self._last_focus_text = ""
        self._dumper = None
        self._verify_dumper = None
        self._task_name = ""
        self._debug_capture = None
        self._debug_lock = threading.Lock()
        self._verifier = None
        self._verify_failed = False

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
                owner._reset_debug_capture()
                if noti_type == NotificationType.Starting:
                    owner._last_focus_text = ""
                    log(f"开始执行：{entry}")
                    self._progress("task", entry, "start")
                elif noti_type == NotificationType.Succeeded:
                    owner._cancel_verifier()
                    log(f"执行完成：{entry}")
                    self._progress("task", entry, "succeeded")
                elif noti_type == NotificationType.Failed:
                    owner._cancel_verifier()
                    log(f"执行失败：{entry}（画面没对上，或设备中途断开）")
                    self._progress("task", entry, "failed")

            def _focus(self, name, text):
                text = (text or "").strip()
                if text and text != owner._last_focus_text:
                    log(f"提示：{text}")
                    owner._last_focus_text = text
                self._progress("node", name, text)

            def on_node_recognition(self, noti_type, detail):
                # 每识别命中一个节点就报一次，界面上就是「实时进度」
                name = getattr(detail, "name", "")
                if name:
                    # Starting/Failed 也通知核对：用来判断点击完成后开始轮询下一节点
                    owner._notify_verifier_node(name)
                if noti_type != NotificationType.Succeeded:
                    if owner._debug_enabled():
                        text = _focus_text(getattr(detail, "focus", None),
                                           "Node.Recognition.Succeeded")
                        if not text and name:
                            text = owner._legacy_focus_tips.get(name, "")
                        owner._debug_on_recognition(noti_type, name, text)
                    return
                text = _focus_text(getattr(detail, "focus", None),
                                   "Node.Recognition.Succeeded")
                if not text and name:
                    text = owner._legacy_focus_tips.get(name, "")
                owner._debug_on_recognition(noti_type, name, text)
                if name:
                    owner._current_node = name
                    owner._notify_verifier_node(name)
                self._focus(name, text)

            def on_node_action(self, noti_type, detail):
                if noti_type != NotificationType.Starting:
                    return
                name = getattr(detail, "name", "") or owner._current_node
                if name:
                    owner._current_node = name
                    owner._notify_verifier_node(name)
                text = _focus_text(getattr(detail, "focus", None),
                                   "Node.Action.Starting")
                if text:
                    self._focus(name, text)

            def on_controller_action(self, noti_type, detail):
                action = str(getattr(detail, "action", "") or "")
                if action.lower() == "click" and noti_type == NotificationType.Starting:
                    owner._notify_verifier_click(owner._current_node)
                # 只提示连接环节，点击/滑动太密，会把日志刷没
                if action.lower() == "connect":
                    log(f"设备连接：{noti_type.name}")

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
    def _debug_enabled(self):
        debug = self._debug
        return bool(debug is not None and getattr(debug, "enabled", False))

    def _reset_debug_capture(self):
        with self._debug_lock:
            self._debug_capture = None

    def _debug_frame(self):
        controller = self._controller
        if controller is None:
            return None
        try:
            frame = controller.cached_image
            if frame is None or getattr(frame, "size", 0) == 0:
                return None
            return frame.copy()
        except Exception:
            return None

    def _debug_slot_from_node(self, node_name):
        if not node_name or self._resource is None:
            return ""
        try:
            data = self._resource.get_node_data(node_name)
        except Exception:
            return ""
        if not isinstance(data, dict):
            return ""
        target = data.get("target")
        if isinstance(target, (list, tuple)) and target:
            try:
                x = float(target[0])
            except (TypeError, ValueError):
                return ""
            n = int(round((x - 140.0) / 160.0))
            if 1 <= n <= 5 and abs(x - (140 + n * 160)) <= 5:
                return str(n)
        return ""

    def _debug_slot_after(self, node_name):
        if not node_name or self._resource is None:
            return ""
        try:
            data = self._resource.get_node_data(node_name)
        except Exception:
            return ""
        if not isinstance(data, dict):
            return ""
        for nxt in data.get("next") or []:
            slot = self._debug_slot_from_node(nxt)
            if slot:
                return slot
        return ""

    def _debug_submit(self, frame, state, stamp):
        if frame is None:
            return
        dumper = self._dumper
        if dumper is None:
            dumper = _DebugDumper(self.base_dir / "debug" / "clicks")
            self._dumper = dumper
        dumper.submit(frame, stamp, state.get("axis", ""),
                      state.get("seconds", ""), state.get("slot", ""))

    def _debug_on_recognition(self, noti_type, name, text):
        if not self._debug_enabled():
            if self._debug_capture is not None:
                self._debug_capture = None
            return
        type_name = getattr(noti_type, "name", "")
        if type_name not in ("Failed", "Succeeded"):
            return
        stamp = time.time()
        text = (text or "").strip()
        with self._debug_lock:
            active = self._debug_capture
            if active is None:
                if type_name != "Succeeded":
                    return
                match = _DEBUG_OCR_RE.search(text)
                if not match:
                    return
                slot_from_text = (match.group(2) or "").strip()
                slot = slot_from_text or self._debug_slot_after(name)
                active = {
                    "axis": self._task_name or "",
                    "seconds": match.group(1).strip(),
                    "slot": slot,
                    "start_node": name or "",
                    "stop_on_next": bool(slot_from_text),
                }
                self._debug_capture = active
                self._debug_submit(self._debug_frame(), active, stamp)
                return
            self._debug_submit(self._debug_frame(), active, stamp)
            if type_name == "Succeeded":
                if active.get("stop_on_next"):
                    stop = (name or "") != active.get("start_node", "")
                else:
                    stop = bool(_DEBUG_UB_DONE_RE.search(text))
                if stop:
                    self._debug_capture = None

    # ------------------------------------------------------------ 打轴核对
    def _start_verifier(self, verify_plan):
        self._cancel_verifier()
        self._verify_failed = False
        if not isinstance(verify_plan, dict) or not verify_plan:
            return
        kind = verify_plan.get("kind")
        if kind not in ("set", "ub"):
            return
        try:
            import verify as verify_mod

            checker = verify_mod.get_checker(self.base_dir / "resource")
        except Exception as exc:              # noqa: BLE001
            self._log(f"核对未启用：{exc}")
            return
        if kind == "set":
            mode = "set"
            count = len(verify_plan.get("rows") or [])
            self._log(f"核对已启用：开关SET 逐行状态对比（{count} 行）")
        else:
            mode = "double"
            self._log("核对已启用：出现双SET即按菜单并停止")
        self._verifier = verify_mod.AxisVerifier(
            mode=mode,
            checker=checker,
            capture=self._verify_capture,
            on_fail=self._verify_fail,
            log=self._log,
            plan=verify_plan,
            on_sample=self._verify_sample,
        )

    def _cancel_verifier(self):
        verifier = self._verifier
        if verifier is not None:
            try:
                verifier.cancel()
            except Exception:
                pass

    def _close_verifier(self):
        verifier = self._verifier
        self._verifier = None
        if verifier is not None:
            try:
                verifier.close()
            except Exception:
                pass

    def _notify_verifier_node(self, name):
        verifier = self._verifier
        if verifier is not None:
            try:
                verifier.notify_node(name)
            except Exception:
                pass

    def _notify_verifier_click(self, node_name=None):
        verifier = self._verifier
        if verifier is not None:
            try:
                if node_name:
                    verifier.notify_node(node_name)
                else:
                    verifier.notify_click()
            except Exception:
                pass

    def _verify_capture(self, timeout=3.0):
        """核对用截图：走当前控制器，1ms 轮询尽快拿帧。"""
        controller = self._controller
        if controller is None:
            raise RunnerError("还没连接设备，核对截不到画面。")
        job = controller.post_screencap()
        deadline = time.monotonic() + timeout
        while not job.done:
            if time.monotonic() > deadline:
                raise RunnerError(f"核对截图超时（{timeout} 秒）")
            time.sleep(0.001)
        if not job.succeeded:
            raise RunnerError("核对截图失败：设备可能已经断开。")
        return job.get()

    def _verify_sample(self, frame, expected, actual, meta):
        """核对调试：勾选「核对调试」时把每次核对的截图标注后存盘。"""
        debug = self._debug
        if debug is None or not getattr(debug, "verify_enabled", False):
            return
        try:
            import verify as verify_mod

            dumper = self._verify_dumper
            if dumper is None:
                dumper = verify_mod.VerifyDebugDumper(
                    self.base_dir / "debug" / "verify")
                self._verify_dumper = dumper
            info = dict(meta or {})
            info.setdefault("axis", self._task_name)
            info.setdefault("tag", self.tag)
            dumper.submit(frame, expected, actual, info, bgr=True)
        except Exception:
            pass

    def _verify_fail(self, reason):
        self._verify_failed = True
        self._log(f"核对失败：{reason}，已按菜单并停止")
        controller = self._controller
        if controller is not None:
            try:
                job = controller.post_click(1197, 34)
                deadline = time.monotonic() + 2.0
                while not job.done and time.monotonic() < deadline:
                    time.sleep(0.002)
            except Exception:
                pass
        tasker = self._tasker
        if tasker is not None:
            try:
                tasker.post_stop()
            except Exception:
                pass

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
            with _clean_qt_env_for_child():
                found = Toolkit.find_adb_devices()
        except Exception as exc:
            raise RunnerError(f"扫描设备失败：{exc}") from exc

        devices = []
        seen = set()
        for item in found:
            address = str(item.address or "")
            if address in seen:
                continue
            seen.add(address)
            devices.append({
                "name": item.name,
                "address": address,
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
        name = device.get("name") or device.get("address") or ""
        address = str(device.get("address") or "")
        self._log(f"连接设备：{name}")
        adb_diag.diagnose_adb(
            self._log, address, device.get("adb_path") or "")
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

        started = time.monotonic()
        try:
            job = controller.post_connection()
            self._wait(job, CONNECT_TIMEOUT, "连接设备")
        except Exception:
            elapsed_ms = (time.monotonic() - started) * 1000.0
            self._log(
                f"设备连接结果：失败（{name}，耗时 {elapsed_ms:.0f} ms）")
            raise
        elapsed_ms = (time.monotonic() - started) * 1000.0
        if not job.succeeded:
            self._log(
                f"设备连接结果：失败（{name}，耗时 {elapsed_ms:.0f} ms）")
            raise RunnerError(
                f"连接 {device.get('address')} 失败：模拟器没启动、ADB 端口不对，"
                "或设备被别的程序占用。")
        self._controller = controller
        self._log(
            f"设备连接结果：成功（{name}，耗时 {elapsed_ms:.0f} ms）")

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
        self._legacy_focus_tips = _load_legacy_focus_tips(path)

    # ------------------------------------------------------------ 执行
    def run(self, entry, timeout=TASK_TIMEOUT, name=None, pipeline_override=None,
            verify_plan=None):
        """执行一条脚本入口，阻塞到结束。返回是否成功。

        pipeline_override：派发时按余刀剩余时间重建的节点覆盖（可选）。
        verify_plan：打轴核对计划（可选，见 pipeline.verification_plan）。
        """
        if self._resource is None or self._controller is None:
            raise RunnerError("还没连设备或没加载资源，不能执行。")

        from maa.tasker import Tasker

        if pipeline_override:
            try:
                applied = self._resource.override_pipeline(pipeline_override)
            except Exception as exc:                  # noqa: BLE001
                raise RunnerError(f"应用余刀剩余时间失败：{exc}") from exc
            if not applied:
                raise RunnerError("应用余刀剩余时间失败：pipeline 覆盖被拒绝。")

        self._task_name = str(name or entry or "")
        self._reset_debug_capture()
        self._stop.clear()
        self._verify_failed = False
        tasker = Tasker(notification_handler=self._handler())
        if not tasker.bind(self._resource, self._controller):
            raise RunnerError("任务器绑定失败。")
        if not tasker.inited:
            raise RunnerError("任务器初始化失败：检查资源与控制器是否都就绪。")
        self._tasker = tasker
        self._start_verifier(verify_plan)

        job = None
        try:
            job = tasker.post_task(entry)
            self._wait(job, timeout, f"执行 {entry}")
        finally:
            self._tasker = None
            self._close_verifier()
        return bool(job is not None and job.succeeded) and not self._verify_failed

    def stop(self):
        """请求停止当前任务（可以在另一个线程里调）。"""
        self._stop.set()
        self._cancel_verifier()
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

    def measure_screencap(self, samples=3, timeout=5):
        """连续截几张图测耗时，返回 (中位耗时 ms, 各次耗时 ms 列表)。

        走的是和正式执行同一条 post_screencap 路径（同样的截图方式/配置），
        所以能代表这台模拟器在打轴时的实际截图延迟。只用于界面显示与
        派发前检测，不保存图片。
        """
        if self._controller is None:
            raise RunnerError("还没连接设备，检测不了截图耗时。")
        count = max(1, int(samples))
        times = []
        for _ in range(count):
            started = time.perf_counter()
            job = self._controller.post_screencap()
            # 专用 1ms 轮询：通用 _wait 的 50ms 间隔会把误差加进耗时里
            deadline = time.monotonic() + timeout
            while not job.done:
                if time.monotonic() > deadline:
                    raise RunnerError(f"截图超时（{timeout} 秒）")
                time.sleep(0.001)
            elapsed = (time.perf_counter() - started) * 1000.0
            if not job.succeeded:
                raise RunnerError("截图失败：设备可能已经断开。")
            times.append(elapsed)
        ordered = sorted(times)
        median = ordered[len(ordered) // 2]
        return median, times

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
        self._close_verifier()
        self._tasker = None
        self._controller = None
        self._resource = None
