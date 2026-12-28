#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""逐帧调试探针：不依赖 ATL，直读模拟器内存里的逻辑帧 / 渲染帧。

和打轴执行链路完全无关：只读内存、不注入、不操作设备，也不加载
PCRAutoTimeline.dll。帧结构的定位参数沿用 atl.py 里验证过的写法：

- 在已提交可读的内存区域（>=32MB）里扫 8 字节特征
  ``3C 00 00 00 89 88 88 3C``；
- 命中点往前 176 字节是结构体：+0 是 int32 ``rFrame ^ 444444``，
  +20 是 float ``lTime``（战斗剩余逻辑秒数）；
- 逻辑帧由剩余秒换算：``lFrame = round((90 - lTime) * 60)``。

FrameMonitor 把整套流程串起来：扫一次内存 -> 轮流采样候选、等哪个的
rFrame 开始动就锁定哪个 -> 按 poll_interval 轮询读数并报告状态。
界面在 frame_debug_ui.py，也可以在没有界面的环境里单独跑这个模块。
"""

import csv
import ctypes
import io
import math
import os
import struct
import subprocess
import threading
import time
from pathlib import Path

_EMULATOR_PROC_NAMES = ("mumuvmmheadless", "ld9boxheadless", "ldboxheadless")
_CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

FRAME_MATCH_OFFSET = 176
_IDCODE_BYTES = b"\x3c\x00\x00\x00\x89\x88\x88\x3c"
_XOR_KEY = 444444
_MIN_REGION_SIZE = 32 * 1024 * 1024
_SCAN_CHUNK = 64 * 1024 * 1024
_BATTLE_SECONDS = 90.0
_LTIME_MIN = -1.0
_LTIME_MAX = 95.0

STATE_SCANNING = "scanning"
STATE_WAITING = "waiting"
STATE_LIVE = "live"
STATE_LOGIC_STALLED = "logic_stalled"
STATE_FROZEN = "frozen"
STATE_LOST = "lost"
STATE_ERROR = "error"


# ---------------------------------------------------------------- 进程定位
def _system_exe(name):
    root = os.environ.get("SystemRoot", r"C:\Windows")
    candidate = Path(root) / "System32" / name
    return str(candidate) if candidate.is_file() else name


def _decode_text(data):
    for encoding in ("utf-8", "gbk", "mbcs"):
        try:
            return data.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", errors="replace")


def _run_quiet(args, timeout=5, cwd=None):
    try:
        return subprocess.run(
            args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            timeout=timeout, cwd=cwd, creationflags=_CREATE_NO_WINDOW)
    except Exception:
        return None


def _list_processes():
    result = _run_quiet([_system_exe("tasklist.exe"), "/FO", "CSV", "/NH"])
    if result is None:
        return []
    text = _decode_text(result.stdout)
    processes = []
    for row in csv.reader(io.StringIO(text)):
        if len(row) < 2:
            continue
        try:
            pid = int(row[1].strip())
        except ValueError:
            continue
        name = row[0].strip().lower()
        if name:
            processes.append((pid, name))
    return processes


def _address_port(address):
    text = str(address or "").strip()
    if not text:
        return None
    if ":" in text:
        tail = text.rsplit(":", 1)[1].strip()
        if tail.isdigit():
            return int(tail)
        return None
    if text.startswith("emulator-"):
        tail = text.split("-", 1)[1]
        if tail.isdigit():
            return int(tail) + 1
        return None
    if text.isdigit():
        return int(text)
    return None


def _listening_pids(port):
    if not port:
        return set()
    result = _run_quiet([_system_exe("netstat.exe"), "-ano", "-p", "tcp"],
                        timeout=8)
    if result is None:
        return set()
    pids = set()
    for line in _decode_text(result.stdout).splitlines():
        parts = line.split()
        if len(parts) < 4 or not parts[0].upper().startswith("TCP"):
            continue
        local, foreign, pid_text = parts[1], parts[2], parts[-1]
        if ":" not in local:
            continue
        if not local.rsplit(":", 1)[1].isdigit():
            continue
        if int(local.rsplit(":", 1)[1]) != port:
            continue
        if foreign.rsplit(":", 1)[-1] != "0":
            continue
        if pid_text.isdigit():
            pids.add(int(pid_text))
    return pids


def detect_pid(device_address):
    """按设备地址（ADB 端口）从模拟器内核进程里挑出 PID，多开时对端口。"""
    processes = _list_processes()
    candidates = [
        pid for pid, name in processes
        if any(key in name for key in _EMULATOR_PROC_NAMES)
    ]
    if not candidates:
        return None
    port = _address_port(device_address)
    if port:
        owners = _listening_pids(port)
        hit = [pid for pid in candidates if pid in owners]
        if len(hit) == 1:
            return hit[0]
    if len(candidates) == 1:
        return candidates[0]
    return None


# ---------------------------------------------------------------- 帧读取
def frames_from_ltime(ltime):
    """剩余逻辑秒 -> 逻辑帧（战斗总长 90 秒、每秒 60 逻辑帧）。"""
    return int(round((_BATTLE_SECONDS - float(ltime)) * 60.0))


def _is_plausible(info):
    if info is None:
        return False
    try:
        frame, ltime = info
    except (TypeError, ValueError):
        return False
    if not isinstance(ltime, (int, float)) or not math.isfinite(ltime):
        return False
    if not (_LTIME_MIN <= float(ltime) <= _LTIME_MAX):
        return False
    try:
        frame = int(frame)
    except (TypeError, ValueError):
        return False
    return 0 <= frame <= 0x7FFFFFFF


class _Mbi(ctypes.Structure):
    _fields_ = [
        ("BaseAddress", ctypes.c_void_p),
        ("AllocationBase", ctypes.c_void_p),
        ("AllocationProtect", ctypes.c_ulong),
        ("PartitionId", ctypes.c_ushort),
        ("RegionSize", ctypes.c_size_t),
        ("State", ctypes.c_ulong),
        ("Protect", ctypes.c_ulong),
        ("Type", ctypes.c_ulong),
    ]


class FrameProbe:
    """只读打开模拟器进程，扫描帧结构并读 (rFrame, lTime)。"""

    def __init__(self, pid):
        self.pid = int(pid)
        self._k32 = None
        self._handle = None
        self.matches = []

    def _api(self):
        if self._k32 is None:
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.OpenProcess.argtypes = [
                ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
            k32.OpenProcess.restype = ctypes.c_void_p
            k32.VirtualQueryEx.argtypes = [
                ctypes.c_void_p, ctypes.c_void_p,
                ctypes.POINTER(_Mbi), ctypes.c_size_t,
            ]
            k32.VirtualQueryEx.restype = ctypes.c_size_t
            k32.ReadProcessMemory.argtypes = [
                ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t),
            ]
            k32.ReadProcessMemory.restype = ctypes.c_int
            k32.CloseHandle.argtypes = [ctypes.c_void_p]
            k32.CloseHandle.restype = ctypes.c_int
            self._k32 = k32
        return self._k32

    def open(self):
        k32 = self._api()
        handle = k32.OpenProcess(0x0400 | 0x0010, False, self.pid)
        self._handle = handle or None
        return self._handle is not None

    def close(self):
        if self._handle:
            try:
                self._api().CloseHandle(self._handle)
            except Exception:
                pass
            self._handle = None

    def _read(self, address, size):
        if not self._handle:
            return None
        buf = ctypes.create_string_buffer(size)
        got = ctypes.c_size_t(0)
        ok = self._api().ReadProcessMemory(
            self._handle, ctypes.c_void_p(address), buf, size,
            ctypes.byref(got))
        if not ok or got.value < size:
            return None
        return buf.raw[:size]

    def read_frame(self, match_addr):
        """读候选地址的 (rFrame, lTime)；读不到返回 None。"""
        raw = self._read(int(match_addr) - FRAME_MATCH_OFFSET, 24)
        if raw is None:
            return None
        frame = struct.unpack_from("<i", raw, 0)[0] ^ _XOR_KEY
        ltime = struct.unpack_from("<f", raw, 20)[0]
        return frame, ltime

    def scan(self, stop_event=None):
        if not self._handle:
            return []
        k32 = self._api()
        pattern = _IDCODE_BYTES
        buf = ctypes.create_string_buffer(_SCAN_CHUNK)
        read = ctypes.c_size_t(0)
        found = []
        address = 0
        while address < 0xFFFFFFFF:
            if stop_event is not None and stop_event.is_set():
                break
            mbi = _Mbi()
            ok = k32.VirtualQueryEx(
                self._handle, ctypes.c_void_p(address),
                ctypes.byref(mbi), ctypes.sizeof(mbi))
            if not ok:
                break
            base = mbi.BaseAddress or 0
            size = mbi.RegionSize
            if size <= 0:
                break
            address = base + size
            if mbi.State != 0x1000:
                continue
            prot = mbi.Protect & 0xff
            if prot in (0, 1, 8, 0x10) or (mbi.Protect & 0x100):
                continue
            if size < _MIN_REGION_SIZE:
                continue
            offset = 0
            while offset < size:
                if stop_event is not None and stop_event.is_set():
                    break
                length = min(_SCAN_CHUNK, size - offset)
                ok = k32.ReadProcessMemory(
                    self._handle, ctypes.c_void_p(base + offset),
                    buf, length, ctypes.byref(read))
                if ok and read.value:
                    data = buf.raw[:read.value]
                    pos = data.find(pattern)
                    while pos != -1:
                        found.append(base + offset + pos)
                        pos = data.find(pattern, pos + 1)
                offset += length
        self.matches = found
        return found


# ---------------------------------------------------------------- 探测流程
class FrameMonitor:
    """一次逐帧探测会话，阻塞运行（放在线程里用）。

    回调都在调用线程里触发：
    - on_status(state, text)：状态变化时触发（去重）
    - on_frame(lframe, rframe, ltime)：锁定后每拍触发
    - on_pid(pid)：确定模拟器进程 PID 后触发一次
    """

    def __init__(self, address="", pid=None, stop_event=None,
                 on_status=None, on_frame=None, on_pid=None, probe=None,
                 poll_interval=0.03, rescan_interval=2.5):
        self.address = str(address or "")
        self.pid = int(pid) if pid is not None else None
        self.stop_event = stop_event or threading.Event()
        self.on_status = on_status
        self.on_frame = on_frame
        self.on_pid = on_pid
        self.probe = probe
        self.poll_interval = max(0.01, float(poll_interval))
        # 未进战斗时扫到的候选都还是旧的/空的；进入战斗后帧结构才会出现。
        # 等待期间如果没有「像战斗中」的候选，就每隔这么久自动重扫一次。
        self.rescan_interval = max(0.05, float(rescan_interval))
        self._last_status = None

    def _emit_status(self, state, text):
        key = (state, text)
        if key == self._last_status:
            return
        self._last_status = key
        if self.on_status is not None:
            self.on_status(state, text)

    def _emit_frame(self, lframe, rframe, ltime):
        if self.on_frame is not None:
            self.on_frame(int(lframe), int(rframe), float(ltime))

    def run(self):
        stop = self.stop_event
        probe = self.probe
        try:
            if probe is None:
                pid = self.pid
                if pid is None:
                    self._emit_status(STATE_SCANNING, "正在查找模拟器进程…")
                    pid = detect_pid(self.address)
                if pid is None:
                    self._emit_status(
                        STATE_ERROR,
                        "找不到模拟器进程（确认模拟器已启动；多开时先在左侧选中设备）")
                    return
                self.pid = int(pid)
                if self.on_pid is not None:
                    self.on_pid(self.pid)
                probe = FrameProbe(self.pid)
            elif self.pid is not None and self.on_pid is not None:
                self.on_pid(self.pid)
            if not probe.open():
                self._emit_status(
                    STATE_ERROR,
                    f"无法打开模拟器进程内存（PID {self.pid}，可能需要管理员权限）")
                return
            try:
                self._run_probe(probe, stop)
            finally:
                try:
                    probe.close()
                except Exception:
                    pass
        except Exception as exc:                  # noqa: BLE001
            self._emit_status(
                STATE_ERROR, f"探针异常：{type(exc).__name__}: {exc}")

    def _run_probe(self, probe, stop):
        self._emit_status(STATE_SCANNING, "正在扫描模拟器内存…")
        matches = probe.scan(stop_event=stop)
        if stop.is_set():
            return
        if not matches:
            self._emit_status(
                STATE_ERROR, "没有找到帧结构特征（请确认游戏已进入战斗后重试）")
            return
        candidates = {}
        for match in matches:
            info = probe.read_frame(match)
            if _is_plausible(info):
                candidates[match] = info
        if not candidates:
            self._emit_status(
                STATE_ERROR,
                f"扫描到 {len(matches)} 处特征，但没有可用候选"
                f"（请进入战斗后点「重新探测」）")
            return
        self._emit_status(
            STATE_WAITING,
            f"已扫描 {len(matches)} 处特征、{len(candidates)} 个候选，"
            f"等待帧计数变化…")
        locked = self._wait_for_live(probe, candidates, stop)
        if locked is None or stop.is_set():
            return
        self._poll_locked(probe, locked, stop)

    @staticmethod
    def _has_battle_signal(candidates):
        # 战斗中候选的 lTime 是正数（剩余秒数）；菜单里那些误命中的候选
        # lTime 基本是 0 或垃圾小数，借此判断是否已经扫到对的目标。
        for info in candidates.values():
            if _is_plausible(info) and float(info[1]) > 0.5:
                return True
        return False

    def _wait_for_live(self, probe, candidates, stop):
        prev = dict(candidates)
        moved = {match: 0 for match in candidates}
        ltime_moved = set()
        next_rescan = time.monotonic() + self.rescan_interval
        while not stop.is_set():
            if stop.wait(self.poll_interval):
                break
            current = {}
            for match in list(candidates):
                info = probe.read_frame(match)
                if _is_plausible(info):
                    current[match] = info
            if not current:
                self._emit_status(
                    STATE_LOST, "候选地址已不可读，请点「重新探测」")
                return None
            live = []
            for match, info in current.items():
                old = prev.get(match)
                if old is not None:
                    if info[0] > old[0]:
                        moved[match] += 1
                        live.append(match)
                    if abs(info[1] - old[1]) > 1e-4:
                        ltime_moved.add(match)
                        if match not in live:
                            moved[match] += 1
                            live.append(match)
                prev[match] = info
            if live:
                return self._pick_live(live, current, moved, ltime_moved)

            # 挂着等的时候如果还没进战斗，帧结构可能尚未出现/还是旧值；
            # 隔一会儿自动重扫，进战斗后就能锁上新的候选，不用手动点。
            if (not self._has_battle_signal(current)
                    and time.monotonic() >= next_rescan):
                matches = probe.scan(stop_event=stop)
                if stop.is_set():
                    return None
                if matches:
                    for match in matches:
                        if match in candidates:
                            continue
                        info = probe.read_frame(match)
                        if _is_plausible(info):
                            candidates[match] = info
                            prev[match] = info
                            moved[match] = 0
                self._emit_status(
                    STATE_WAITING,
                    f"已扫描 {len(matches or [])} 处特征、"
                    f"{len(candidates)} 个候选，等待帧计数变化…")
                next_rescan = time.monotonic() + self.rescan_interval
        return None

    @staticmethod
    def _pick_live(live, current, moved, ltime_moved):
        def rank(match):
            info = current.get(match) or (0, 0.0)
            in_battle = 1 if 0.0 <= float(info[1]) <= _BATTLE_SECONDS + 0.5 else 0
            return (1 if match in ltime_moved else 0,
                    in_battle, moved.get(match, 0), -int(match))
        return max(live, key=rank)

    def _poll_locked(self, probe, locked, stop):
        now = time.monotonic()
        last_r_change = last_l_change = now
        last_good = now
        last_frame = None
        self._emit_status(STATE_LIVE, "实时")
        while not stop.is_set():
            now = time.monotonic()
            info = probe.read_frame(locked)
            if not _is_plausible(info):
                if now - last_good >= 1.0:
                    self._emit_status(
                        STATE_LOST, "帧地址已失效，请点「重新探测」")
                    return
            else:
                last_good = now
                rframe, ltime = int(info[0]), float(info[1])
                lframe = frames_from_ltime(ltime)
                if last_frame is not None:
                    if rframe != last_frame[0]:
                        last_r_change = now
                    if lframe != last_frame[1]:
                        last_l_change = now
                last_frame = (rframe, lframe)
                self._emit_frame(lframe, rframe, ltime)
                if now - last_r_change >= 0.45:
                    self._emit_status(
                        STATE_FROZEN, "帧数无变化（暂停或已结束战斗）")
                elif now - last_l_change >= 0.25:
                    self._emit_status(
                        STATE_LOGIC_STALLED, "逻辑帧停滞（暂停或逻辑卡顿）")
                else:
                    self._emit_status(STATE_LIVE, "实时")
            if stop.wait(self.poll_interval):
                break
