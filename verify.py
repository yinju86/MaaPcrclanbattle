#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""打轴核对：用现有素材识别战斗画面的 SET / AUTO 状态，并异步去抖检测。

- 开关 SET 轴：每行开关点击执行完后延时 1s 截图，对比该行预期状态
  （5 个号位 SET + auto）；任何一个不符 → 按菜单并中止当前轴。
- ATL / 单 UB 轴：任意点击后延时 1s 截图，5 个号位里同时出现 2 个及以上
  SET（mfd.png 命中）即视为异常 → 按菜单并中止。
- 只要这 1s 窗口内又有人点击，就把检测时间继续往后延 1s（去抖）。
- 核对调试（VerifyDebugDumper）：把每一次核对的截图加上 ROI 框与打分标注，
  保存到 debug/verify，方便回看核对到底看到了什么。

识别只依赖 numpy + PyQt5（发布包自带），不依赖 cv2 / PIL。
"""

import queue
import re
import threading
import time
from pathlib import Path

import numpy as np

# 号位 ROI 沿用单 UB 判断 mfd.png 的位置：头像右上角
SET_ROIS = tuple((200 + 160 * n, 505, 50, 50) for n in range(1, 6))
# AUTO 按钮 ROI 沿用开场节点判断 auto.png / autoo.png 的位置
AUTO_ROI = (1170, 510, 100, 100)

# 实测（战斗 2 倍速/特效帧）mfd 有徽标时分数 0.567~0.983，无徽标时最高 0.215；
# 取 0.40 留出两侧余量，避免光效/动画把徽标分数压到 0.6 左右时误判成没开。
SET_THRESHOLD = 0.40
AUTO_THRESHOLD = 0.70
MATCH_THRESHOLD = SET_THRESHOLD   # 兼容旧引用
DEBOUNCE_SECONDS = 1.0
# 首次检测不符时隔这么久复核一次，避免点击在 UB 动画里排队导致误判
CONFIRM_SECONDS = 0.5


def qimage_to_array(image):
    """QImage -> RGB uint8 ndarray（H, W, 3）。"""
    from PyQt5.QtGui import QImage

    image = image.convertToFormat(QImage.Format_RGB888)
    width, height = image.width(), image.height()
    stride = image.bytesPerLine()
    ptr = image.constBits()
    ptr.setsize(height * stride)
    data = np.frombuffer(ptr, dtype=np.uint8).reshape((height, stride))
    return data[:, :width * 3].reshape((height, width, 3)).copy()


def decode_png(data):
    """把 PNG 字节解码成 RGB uint8 ndarray（ATL 用 adb 截图时用）。"""
    from PyQt5.QtGui import QImage

    image = QImage()
    if not image.loadFromData(bytes(data), "PNG"):
        raise RuntimeError("无法解码截图 PNG")
    return qimage_to_array(image)


def _load_gray_template(path):
    from PyQt5.QtGui import QImage

    image = QImage(str(path))
    if image.isNull():
        raise RuntimeError(f"无法读取模板：{path}")
    return qimage_to_array(image).astype(np.float32).mean(axis=2)


def _gray_frame(frame):
    arr = np.asarray(frame)
    if arr.ndim == 2:
        return arr.astype(np.float32)
    if arr.shape[2] >= 3:
        # Maa 给的是 BGR，模板是 RGB；这里取三通道均值，顺序不影响结果
        return arr[..., :3].astype(np.float32).mean(axis=2)
    return arr[..., 0].astype(np.float32)


def _best_ncc(region, template):
    """在 region 里滑动模板，返回归一化互相关系数最大值。"""
    th, tw = template.shape
    if region.shape[0] < th or region.shape[1] < tw:
        return -1.0
    tpl = template - template.mean()
    tpl_norm = float(np.sqrt((tpl * tpl).sum()))
    if tpl_norm < 1e-6:
        return -1.0
    windows = np.lib.stride_tricks.sliding_window_view(region, (th, tw))
    windows = np.ascontiguousarray(windows, dtype=np.float32)
    centered = windows - windows.mean(axis=(2, 3), keepdims=True)
    numerators = (centered * tpl).sum(axis=(2, 3))
    denominators = np.sqrt((centered * centered).sum(axis=(2, 3))) * tpl_norm
    scores = numerators / (denominators + 1e-6)
    return float(scores.max())


class StateChecker:
    """读战斗画面：5 个号位 SET 状态 + AUTO 开关状态。"""

    def __init__(self, image_dir):
        self.image_dir = Path(image_dir)
        self.templates = {
            name: _load_gray_template(self.image_dir / f"{name}.png")
            for name in ("mfd", "auto", "autoo")
        }

    def detect(self, frame):
        gray = _gray_frame(frame)
        if gray.shape[0] < 720 or gray.shape[1] < 1280:
            raise RuntimeError(
                f"画面尺寸不是 1280×720：{gray.shape[1]}×{gray.shape[0]}")
        set_states = []
        set_scores = []
        for x, y, width, height in SET_ROIS:
            region = gray[y:y + height, x:x + width]
            score = _best_ncc(region, self.templates["mfd"])
            set_scores.append(round(score, 3))
            set_states.append(score >= SET_THRESHOLD)
        x, y, width, height = AUTO_ROI
        region = gray[y:y + height, x:x + width]
        auto_on = _best_ncc(region, self.templates["auto"])
        auto_off = _best_ncc(region, self.templates["autoo"])
        if auto_on >= auto_off and auto_on >= AUTO_THRESHOLD:
            auto = True
        elif auto_off > auto_on and auto_off >= AUTO_THRESHOLD:
            auto = False
        else:
            auto = None
        return {
            "set": tuple(set_states),
            "auto": auto,
            "set_scores": tuple(set_scores),
            "auto_scores": (round(auto_on, 3), round(auto_off, 3)),
        }

    def check_expected(self, frame, expected_state):
        """返回 (是否通过, 不符说明, 实际状态)。expected_state 为 6 个 bool。"""
        actual = self.detect(frame)
        problems = []
        for slot, (want, got) in enumerate(
                zip(expected_state[:5], actual["set"]), 1):
            if bool(want) != bool(got):
                problems.append(
                    f"{slot}号位SET预期{'开' if want else '关'}"
                    f"实际{'开' if got else '关'}")
        want_auto = bool(expected_state[5])
        if actual["auto"] is None:
            problems.append(f"AUTO预期{'开' if want_auto else '关'}但未识别到按钮")
        elif actual["auto"] != want_auto:
            problems.append(
                f"AUTO预期{'开' if want_auto else '关'}"
                f"实际{'开' if actual['auto'] else '关'}")
        detail = "；".join(problems)
        if detail:
            scores = actual["set_scores"]
            auto_scores = actual["auto_scores"]
            detail += (f"（SET分 {','.join(f'{v:.2f}' for v in scores)}；"
                       f"AUTO分 {auto_scores[0]:.2f}/{auto_scores[1]:.2f}）")
        return (not problems), detail, actual

    def check_double_set(self, frame):
        """出现 2 个及以上号位 SET 即异常。返回 (是否通过, 说明, 实际状态)。"""
        actual = self.detect(frame)
        slots = [slot for slot, value in enumerate(actual["set"], 1) if value]
        if len(slots) >= 2:
            return False, (
                "出现双SET（" + "、".join(f"{slot}号位" for slot in slots) + " 为开"
                + f"，SET分 {','.join(f'{v:.2f}' for v in actual['set_scores'])}）"
            ), actual
        return True, "", actual


_ON_COLOR = (34, 197, 94)      # 检测到开（绿）
_OFF_COLOR = (148, 163, 184)   # 未检测到（灰）
_BAD_COLOR = (239, 68, 68)     # 与期望不符（红）
_WARN_COLOR = (251, 191, 36)   # 状态读不出来（黄）
_PILL_BG = (0, 0, 0, 176)


def _state_text(status):
    """[6 个 bool] -> 'OXOOO auto关'，与 pipeline.restore_status 的写法一致。"""
    if not status:
        return ""
    head = "".join("O" if x else "X" for x in status[:5])
    if len(status) > 5:
        return head + " auto" + ("开" if status[5] else "关")
    return head


def _frame_to_qimage(frame, bgr=True):
    """核对帧（BGR 或 RGB ndarray）-> RGB QImage 副本。"""
    from PyQt5.QtGui import QImage

    arr = np.asarray(frame)
    if arr.ndim == 2:
        arr = np.repeat(arr[:, :, None], 3, axis=2)
    arr = arr[:, :, :3]
    if bgr:
        arr = arr[:, :, ::-1]
    arr = np.ascontiguousarray(arr, dtype=np.uint8)
    height, width = arr.shape[0], arr.shape[1]
    image = QImage(arr.data, width, height, width * 3, QImage.Format_RGB888)
    return image.copy()


def annotate_frame(frame, expected, actual, meta=None, bgr=True):
    """在核对截图上画出 ROI 框与打分，保存用；返回 QImage。

    expected 为 6 个 bool（开关SET 轴的期望状态），单UB/双SET 核对传 None。
    meta 可带 axis / row / mode / ok / confirm / stamp。
    """
    from PyQt5.QtCore import Qt
    from PyQt5.QtGui import QColor, QFont, QImage, QPainter, QPen

    meta = dict(meta or {})
    image = _frame_to_qimage(frame, bgr=bgr)
    width, height = image.width(), image.height()
    if not isinstance(image, QImage):
        return image
    painter = QPainter(image)
    try:
        painter.setRenderHint(QPainter.Antialiasing, True)
        font = QFont("Microsoft YaHei UI")
        font.setPixelSize(13)
        painter.setFont(font)
        metrics = painter.fontMetrics()

        def pill(x, y, text, color):
            text_w = metrics.horizontalAdvance(text) + 10
            text_h = metrics.height() + 4
            x = int(max(0, min(x, width - text_w)))
            y = int(max(0, min(y, height - text_h)))
            painter.fillRect(x, y, text_w, text_h, QColor(*_PILL_BG))
            painter.setPen(QPen(QColor(*color), 1))
            painter.drawText(x + 5, y + metrics.ascent() + 2, text)
            return text_w, text_h

        set_states = tuple(actual.get("set") or ())
        set_scores = tuple(actual.get("set_scores") or ())
        for index, (x, y, roi_w, roi_h) in enumerate(SET_ROIS):
            slot = index + 1
            on = bool(set_states[index]) if index < len(set_states) else False
            score = set_scores[index] if index < len(set_scores) else -1.0
            want = None if expected is None else bool(expected[index])
            mismatch = want is not None and want != on
            if mismatch:
                color = _BAD_COLOR
            elif on:
                color = _ON_COLOR
            else:
                color = _OFF_COLOR
            painter.setPen(QPen(QColor(*color), 3 if mismatch else 2))
            painter.setBrush(Qt.NoBrush)
            painter.drawRect(x, y, roi_w - 1, roi_h - 1)
            text = f"{slot}号 {'开' if on else '关'} {score:.2f}"
            if mismatch:
                text += f" 期望{'开' if want else '关'}"
            elif want is not None:
                text += " ok"
            pill(x - 2, y - metrics.height() - 6, text, color)

        ax, ay, aw, ah = AUTO_ROI
        auto = actual.get("auto")
        auto_scores = tuple(actual.get("auto_scores") or (0.0, 0.0))
        want_auto = None if expected is None else bool(expected[5])
        mismatch = False
        if auto is None:
            auto_label = "未识别"
            color = _BAD_COLOR if (want_auto is not None) else _WARN_COLOR
            mismatch = want_auto is not None
        else:
            mismatch = want_auto is not None and want_auto != auto
            color = _BAD_COLOR if mismatch else (_ON_COLOR if auto else _OFF_COLOR)
            auto_label = "开" if auto else "关"
        painter.setPen(QPen(QColor(*color), 3 if mismatch else 2))
        painter.setBrush(Qt.NoBrush)
        painter.drawRect(ax, ay, aw - 1, ah - 1)
        auto_text = (f"AUTO {auto_label} on {auto_scores[0]:.2f} "
                     f"off {auto_scores[1]:.2f}")
        if mismatch:
            auto_text += f" 期望{'开' if want_auto else '关'}"
        tw = metrics.horizontalAdvance(auto_text) + 10
        pill(width - tw - 4, ay - metrics.height() - 6, auto_text, color)

        # 顶部信息条：轴名 / 时间 / 行号 / 期望 / 结论
        parts = []
        axis = str(meta.get("axis") or "")
        if axis:
            parts.append(axis)
        stamp = meta.get("stamp")
        if stamp:
            local = time.localtime(stamp)
            millis = int((stamp - int(stamp)) * 1000)
            parts.append(f"{time.strftime('%H:%M:%S', local)}.{millis:03d}")
        mode = meta.get("mode") or ""
        if mode == "set":
            row = meta.get("row")
            row_text = f"第{row + 1}行" if isinstance(row, int) else "第?行"
            parts.append(f"开关SET {row_text}")
            if expected is not None:
                parts.append("期望 " + _state_text(expected))
        elif mode == "double":
            parts.append("单UB 双SET核对")
        ok = meta.get("ok")
        if ok is not None:
            verdict = "核对通过" if ok else "状态不符"
            if meta.get("confirm"):
                verdict += "（复核）"
            parts.append(verdict)
        title = " | ".join(parts)
        if title:
            painter.fillRect(0, 0, width, 24, QColor(0, 0, 0, 178))
            t_color = (255, 255, 255) if ok is None or ok else (255, 160, 160)
            painter.setPen(QPen(QColor(*t_color), 1))
            painter.drawText(8, 17, title)
    finally:
        painter.end()
    return image


def _sanitize_name(text, fallback="x"):
    cleaned = re.sub(r'[\\/:*?"<>|\s]+', "_", str(text or "")).strip("_")
    return cleaned[:60] or fallback


class VerifyDebugDumper:
    """核对调试：后台线程把每次核对的截图加 ROI 与打分标注后写到 debug/verify。"""

    def __init__(self, out_dir):
        self.out_dir = Path(out_dir)
        self._queue = queue.Queue()
        self._thread = None

    def submit(self, frame, expected, actual, meta=None, bgr=True):
        try:
            frame = np.array(frame, copy=True)
        except Exception:
            return
        info = dict(meta or {})
        info.setdefault("stamp", time.time())
        info["bgr"] = bool(bgr)
        self._ensure_thread()
        self._queue.put((frame, expected, actual, info))

    def _ensure_thread(self):
        if self._thread is not None and self._thread.is_alive():
            return
        self._thread = threading.Thread(
            target=self._run, name="verify-debug-dump", daemon=True)
        self._thread.start()

    def _run(self):
        while True:
            frame, expected, actual, meta = self._queue.get()
            try:
                self._save(frame, expected, actual, meta)
            except Exception:
                pass

    def _save(self, frame, expected, actual, meta):
        self.out_dir.mkdir(parents=True, exist_ok=True)
        image = annotate_frame(
            frame, expected, actual, meta, bgr=bool(meta.get("bgr", True)))
        stamp = float(meta.get("stamp") or time.time())
        local = time.localtime(stamp)
        millis = int((stamp - int(stamp)) * 1000)
        stamp_text = f"{time.strftime('%H%M%S', local)}-{millis:03d}"
        mode = meta.get("mode") or "set"
        row = meta.get("row")
        if mode == "set" and isinstance(row, int):
            label = f"第{row + 1}行"
        else:
            label = "双SET"
        result = "通过" if meta.get("ok") else "不符"
        if meta.get("confirm"):
            result += "复核"
        parts = [
            _sanitize_name(meta.get("tag"), ""),
            _sanitize_name(meta.get("axis"), "axis"),
            label,
            result,
            stamp_text,
        ]
        name = "_".join(part for part in parts if part)
        path = self.out_dir / f"{name}.png"
        index = 2
        while path.exists():
            path = self.out_dir / f"{name}-{index}.png"
            index += 1
        if not image.save(str(path), "PNG"):
            raise RuntimeError("核对截图保存失败")
        return path


_CHECKERS = {}
_CHECKERS_LOCK = threading.Lock()


def get_checker(resource_dir):
    key = str(Path(resource_dir).resolve())
    with _CHECKERS_LOCK:
        checker = _CHECKERS.get(key)
        if checker is None:
            checker = StateChecker(Path(resource_dir) / "image")
            _CHECKERS[key] = checker
        return checker


class AxisVerifier:
    """后台核对线程：点击 → 去抖 1s → 截图检测 → 有问题回调 on_fail。"""

    def __init__(self, mode, checker, capture, on_fail, log=None,
                 plan=None, debounce=DEBOUNCE_SECONDS, on_sample=None):
        self.mode = mode                      # "set" / "double"
        self.checker = checker
        self._capture = capture
        self._on_fail = on_fail
        self._log = log or (lambda _message: None)
        self._on_sample = on_sample          # 核对调试：每次核对都回调（可空）
        self._plan = plan or {}
        self.debounce = float(debounce)
        self._row_by_node = {}
        self._start_row_by_node = {}
        self._done_row_by_node = {}
        self._last_row_fallback = None
        self._click_nodes = set(self._plan.get("click_nodes") or [])
        if self.mode == "set":
            step = self._plan.get("step") or ""
            rows = self._plan.get("rows") or []
            for row in rows:
                index = row.get("index")
                clicks = row.get("click_nodes") or []
                for node in clicks:
                    self._row_by_node[node] = index
                    self._click_nodes.add(node)
                if not clicks or not step:
                    continue
                # MaaFramework 4.5.6 只会给带 focus 的节点发通知：
                # - 点击节点 c{k}_{i} 没 focus，收不到；
                # - 同行 tpc_i 有 focus，在点击前发出（用于开始点击/顺延旧检测）；
                # - 下一行 tc_{i+1} 有 focus，最后一次点击完马上开始轮询它，
                #   用它作为“这一行点击完成”的触发点，再延时 1s 检测。
                self._start_row_by_node[f"{step}tpc_{index}"] = index
                if index + 1 < len(rows):
                    self._done_row_by_node[f"{step}tc_{index + 1}"] = index
                else:
                    self._last_row_fallback = index
        self._triggered_rows = set()
        self._confirm_row = None
        self._cond = threading.Condition()
        self._deadline = None
        self._pending_row = None
        self._closed = False
        self._failed = False
        self._thread = threading.Thread(
            target=self._run, name="axis-verify", daemon=True)
        self._thread.start()

    # ---------------------------------------------------------- 外部接口
    def notify_node(self, name):
        """Maa 通知到达时调用。

        - SET 模式：
          * tpc_i（开始点击本行）→ 若之前挂起的检测还没到点，说明 1s 内又有
            点击，把旧检测取消，等本行点击完再重新计时；
          * 下一行 tc_{i+1}（点击完成后的轮询节点）→ 首次出现时安排 1s 后检测；
          * 点击节点名 → 只把已有挂起检测往后延。
        - 双 SET 模式：只认 Click 节点名（避免 DoNothing/等待节点误触发）。
        """
        if self.mode != "set":
            if not self._click_nodes or name in self._click_nodes:
                self.notify_click()
            return
        with self._cond:
            if self._closed or self._failed:
                return
            start_row = self._start_row_by_node.get(name)
            if start_row is not None:
                # 新的一行开始点击：取消尚未触发的旧检测（顺延到本行点击完）
                if self._pending_row is not None:
                    self._deadline = None
                    self._pending_row = None
                    self._confirm_row = None
                    self._cond.notify()
                if start_row == self._last_row_fallback:
                    # 最后一行后面没有带 focus 的 tc 节点，按 tpc 时刻兜底
                    if start_row not in self._triggered_rows:
                        self._triggered_rows.add(start_row)
                        self._pending_row = start_row
                        self._deadline = time.monotonic() + self.debounce + 0.2
                        self._cond.notify()
                return
            done_row = self._done_row_by_node.get(name)
            if done_row is not None:
                if done_row in self._triggered_rows:
                    return
                self._triggered_rows.add(done_row)
                self._pending_row = done_row
                self._confirm_row = None
                self._deadline = time.monotonic() + self.debounce
                self._cond.notify()
                return
            if name in self._row_by_node:
                if self._pending_row is None or self._confirm_row is not None:
                    return
                self._deadline = time.monotonic() + self.debounce
                self._cond.notify()

    def notify_click(self):
        """任意点击：有挂起的检测就把它往后延 1s；双 SET 模式则触发检测。"""
        with self._cond:
            if self._closed or self._failed:
                return
            if self.mode == "set" and self._pending_row is None:
                return
            self._deadline = time.monotonic() + self.debounce
            self._cond.notify()

    def cancel(self):
        """取消挂起、还没触发的检测（任务结束/用户停止时用）。"""
        with self._cond:
            self._deadline = None
            if self.mode == "set":
                self._pending_row = None
            self._cond.notify_all()

    def close(self):
        with self._cond:
            self._closed = True
            self._deadline = None
            self._cond.notify_all()
        if threading.current_thread() is not self._thread:
            self._thread.join(timeout=2.0)

    # ---------------------------------------------------------- 线程主体
    def _run(self):
        while True:
            with self._cond:
                while True:
                    if self._closed:
                        return
                    if self._failed or self._deadline is None:
                        self._cond.wait(0.2)
                        continue
                    now = time.monotonic()
                    if now < self._deadline:
                        self._cond.wait(self._deadline - now)
                        continue
                    row = self._pending_row
                    confirm = self._confirm_row == row
                    self._deadline = None
                    if self.mode == "set":
                        self._pending_row = None
                    break
            self._check(row, confirm)

    def _check(self, row, confirm=False):
        with self._cond:
            if self._closed or self._failed:
                return
        try:
            frame = self._capture()
        except Exception as exc:              # noqa: BLE001
            self._log(f"核对截图失败：{exc}")
            return
        try:
            if self.mode == "set":
                rows = self._plan.get("rows") or []
                if row is None or not (0 <= row < len(rows)):
                    return
                expected = rows[row].get("state") or [False] * 6
                ok, detail, actual = self.checker.check_expected(frame, expected)
                self._emit_sample(frame, expected, actual, {
                    "mode": "set", "row": row, "ok": ok, "detail": detail,
                    "confirm": confirm})
                if not ok:
                    if not confirm:
                        # 首次不符先不按菜单，隔 0.5s 复核一次
                        # （点击可能排在 UB 动画后面，状态显示会晚一点）
                        with self._cond:
                            if self._closed or self._failed:
                                return
                            self._pending_row = row
                            self._confirm_row = row
                            self._deadline = time.monotonic() + CONFIRM_SECONDS
                            self._cond.notify()
                        return
                    self._fail(f"第{row + 1}行状态不符：{detail}")
                else:
                    with self._cond:
                        self._confirm_row = None
            else:
                ok, detail, actual = self.checker.check_double_set(frame)
                self._emit_sample(frame, None, actual, {
                    "mode": "double", "row": None, "ok": ok, "detail": detail,
                    "confirm": False})
                if not ok:
                    self._fail(detail)
        except Exception as exc:              # noqa: BLE001
            self._log(f"核对异常：{type(exc).__name__}: {exc}")

    def _emit_sample(self, frame, expected, actual, meta):
        """核对调试回调：失败不能影响核对本身。"""
        callback = self._on_sample
        if callback is None:
            return
        try:
            callback(frame, expected, actual, meta)
        except Exception:
            pass

    def _fail(self, reason):
        with self._cond:
            if self._failed or self._closed:
                return
            self._failed = True
        try:
            self._on_fail(reason)
        except Exception as exc:              # noqa: BLE001
            self._log(f"核对失败处理出错：{type(exc).__name__}: {exc}")
