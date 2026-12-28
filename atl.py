
import csv
import ctypes
import io
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import adb_diag

DLL_NAME = "PCRAutoTimeline.dll"

_NON_AXIS_FILES = {"timeline.py", "autotimeline.py"}

_EMULATOR_PROC_NAMES = ("mumuvmmheadless", "ld9boxheadless", "ldboxheadless")

_WALK_SKIP = {
    ".git", "__pycache__", "node_modules", "_internal", "site-packages",
    "build", "dist", "deps",
}

_CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

_CONNECT_RE = re.compile(
    r"(minitouch\s*\.\s*connect\s*\(\s*(['\"])127\.0\.0\.1\2\s*,\s*)(\d+)(\s*\))")

_AUTO_SECONDS_RE = re.compile(r"\((\d+),\s*[\d\.]+\)")
_AUTO_SECONDS_LIMIT = 361
_AUTO_SECONDS_FALLBACK = 90
_FRAME_PROGRESS_RE = re.compile(r"^rFrame\s*=\s*\d+")
_FRAME_LINE_RE = re.compile(
    r"^rFrame\s*=\s*(\d+)\s*,\s*lFrame\s*=\s*([-+0-9.eE]+)\s*,\s*lTime\s*=\s*([-+0-9.eE]+)")
_MAX_RECONNECT_RETRIES = 2
_ATL_CLICK_MARK = "ATL：@click"

class AtlError(RuntimeError):
    pass

class AtlNeedPid(AtlError):
    pass

@dataclass
class AtlAxis:

    name: str
    path: Path
    root: Path

    @property
    def is_atl(self):
        return True

@dataclass
class AtlRequest:

    axis: AtlAxis
    device_name: str = ""
    device_address: str = ""
    adb_path: str = ""
    pid: int = None
    port: int = 1111
    total_seconds: int = 90
    current_seconds: int = None

@dataclass
class _MinitouchService:
    adb: str
    serial: str
    port: int
    root: str
    proc: object = None
    created_forward: bool = False

_SERVICE_LOCK = threading.RLock()
_SERVICES = {}

def _axis_files(root):
    try:
        entries = list(root.iterdir())
    except OSError:
        return []
    files = []
    for path in entries:
        if not path.is_file():
            continue
        if path.suffix.lower() != ".py":
            continue
        if path.name.lower() in _NON_AXIS_FILES or path.name.startswith("_"):
            continue
        files.append(path)
    return sorted(files, key=lambda p: p.name.lower())

def _looks_like_root(folder):
    try:
        if not (folder / DLL_NAME).is_file():
            return False
    except OSError:
        return False
    return bool(_axis_files(folder))

def find_root(base_dir):
    base = Path(base_dir).resolve()
    if not base.is_dir():
        return None
    hits = []
    for dirpath, dirnames, _filenames in os.walk(base):
        current = Path(dirpath)
        try:
            depth = len(current.relative_to(base).parts)
        except ValueError:
            depth = 0
        if depth > 4:
            dirnames[:] = []
            continue
        if depth > 0 and _looks_like_root(current):
            hits.append(current)
            dirnames[:] = []
            continue
        dirnames[:] = sorted(d for d in dirnames if d not in _WALK_SKIP)
    if not hits:
        return None
    hits.sort(key=lambda p: (len(p.relative_to(base).parts), str(p).lower()))
    return hits[0]

def list_axes(base_dir):
    root = find_root(base_dir)
    if root is None:
        return []
    return [AtlAxis(name=p.stem, path=p, root=root) for p in _axis_files(root)]

def _decode_text(data):
    for encoding in ("utf-8", "gbk", "mbcs"):
        try:
            return data.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", errors="replace")

def _decode_line(data):
    return _decode_text(data).strip()

def _run_quiet(args, timeout=5, cwd=None):
    try:
        return subprocess.run(
            args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            timeout=timeout, cwd=cwd, creationflags=_CREATE_NO_WINDOW)
    except Exception:
        return None

def _system_exe(name):
    root = os.environ.get("SystemRoot", r"C:\Windows")
    candidate = Path(root) / "System32" / name
    return str(candidate) if candidate.is_file() else name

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
    result = _run_quiet([_system_exe("netstat.exe"), "-ano", "-p", "tcp"], timeout=8)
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

def _adb_forward_list(adb):
    result = _run_quiet([str(adb), "forward", "--list"], timeout=5)
    if result is None:
        return []
    entries = []
    for line in _decode_text(result.stdout).splitlines():
        parts = line.split()
        if len(parts) < 3:
            continue
        serial, mapping, remote = parts[0], parts[1], parts[2]
        if not mapping.startswith("tcp:") or not mapping[4:].isdigit():
            continue
        entries.append((serial, int(mapping[4:]), remote))
    return entries

def _adt_forward_match(entries, address):
    for serial, port, remote in entries:
        if serial == str(address) and remote.startswith("localabstract:minitouch"):
            return port
    return None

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

_IDCODE_BYTES = b"\x3c\x00\x00\x00\x89\x88\x88\x3c"
_XOR_KEY = 444444

class _FrameProbe:

    def __init__(self, pid):
        self.pid = int(pid)
        self._k32 = None
        self._handle = None
        self.matches = []
        self.baseline = {}

    def _api(self):
        if self._k32 is None:
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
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

    def _read_frame(self, match_addr):
        raw = self._read(int(match_addr) - 176, 24)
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
        chunk = 64 * 1024 * 1024
        buf = ctypes.create_string_buffer(chunk)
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

            if size < 32 * 1024 * 1024:
                continue
            offset = 0
            while offset < size:
                if stop_event is not None and stop_event.is_set():
                    break
                length = min(chunk, size - offset)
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

    def capture_baseline(self):
        self.baseline = {}
        for match in self.matches:
            info = self._read_frame(match)
            if info is not None:
                self.baseline[match] = info
        return self.baseline

    def wait_for_live(self, stop_event=None, timeout=300.0):
        deadline = time.time() + max(1.0, float(timeout))
        while time.time() < deadline:
            if stop_event is not None and stop_event.is_set():
                return None, None
            for match, base in list(self.baseline.items()):
                current = self._read_frame(match)
                if current is None or base is None:
                    continue
                if current[0] > base[0]:
                    return match, current
            time.sleep(0.02)
        return None, None

def _adb_for_device(device_address, atl_root=None, adb_path=None):
    candidates = []
    if adb_path:
        candidates.append(Path(adb_path))
    root = Path(atl_root) if atl_root else None
    if root is not None:
        candidates.extend([
            root / "minitouch" / "adb.exe",
            root / "adb.exe",
        ])
    for candidate in candidates:
        try:
            if candidate.is_file():
                return str(candidate)
        except OSError:
            continue
    return "adb"

def detect_minitouch_port(device_address, atl_root=None, adb_path=None):
    for adb in _adb_candidate_list(atl_root, adb_path):
        port = _adt_forward_match(_adb_forward_list(adb), device_address)
        if port:
            return port
    return 1111

def _adb_candidate_list(atl_root=None, adb_path=None):
    result = []
    if adb_path:
        result.append(str(adb_path))
    root = Path(atl_root) if atl_root else None
    if root is not None:
        for candidate in (root / "minitouch" / "adb.exe", root / "adb.exe"):
            if candidate.is_file():
                result.append(str(candidate))
    if not result:
        result.append("adb")
    return result

def prepare_run(axis, device, overrides=None):
    overrides = dict(overrides or {})
    device = device or {}
    address = str(device.get("address") or "")
    if "pid" in overrides:
        pid = overrides.get("pid")
        if isinstance(pid, str):
            pid = int(pid) if pid.strip().isdigit() else None
    else:
        pid = detect_pid(address)
        if pid is None:
            raise AtlNeedPid("未能自动识别模拟器内核 PID")
    port = overrides.get("port")
    if port:
        try:
            port = int(port)
        except (TypeError, ValueError):
            port = None
    if not port:
        port = detect_minitouch_port(
            address, axis.root, device.get("adb_path"))

    def _int_override(key, default):
        value = overrides.get(key)
        if value is None:
            return default
        try:
            return int(value)
        except (TypeError, ValueError):
            return default

    total_seconds = _int_override("total_seconds", 90) or 90
    current_seconds = _int_override("current_seconds", None)
    return AtlRequest(
        axis=axis,
        device_name=str(device.get("name") or ""),
        device_address=address,
        adb_path=str(device.get("adb_path") or ""),
        pid=pid,
        port=int(port or 1111),
        total_seconds=total_seconds,
        current_seconds=current_seconds,
    )

def _port_free(port):
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", int(port)))
        return True
    except OSError:
        return False

def _choose_free_port(entries, preferred=1111, log=None):
    used = {port for _serial, port, _remote in entries}
    start = int(preferred or 1111)

    def note(message):
        if log is not None:
            try:
                log(message)
            except Exception:
                pass

    for port in range(start, start + 100):
        if port in used:
            note(f"ATL：端口探测 {port}：已被 adb 转发占用，继续尝试")
            continue
        if not _port_free(port):
            note(f"ATL：端口探测 {port}：本机不可绑定（被占用），继续尝试")
            continue
        note(f"ATL：端口探测 {port}：可用")
        return port
    for port in range(1111, 1211):
        if port in used:
            note(f"ATL：端口探测 {port}：已被 adb 转发占用，继续尝试")
            continue
        if not _port_free(port):
            note(f"ATL：端口探测 {port}：本机不可绑定（被占用），继续尝试")
            continue
        note(f"ATL：端口探测 {port}：可用")
        return port
    note(f"ATL：端口探测：{start}~{start + 99} 与 1111~1210 均不可用，回退到 {start}")
    return start

def _kill_tree(pid):
    _run_quiet([_system_exe("taskkill.exe"), "/F", "/T", "/PID", str(pid)], timeout=5)

def _minitouch_dir(root):
    return Path(root) / "minitouch"

def _ensure_minitouch(request, log, force_restart=False):
    root = Path(request.axis.root)
    serial = str(request.device_address or "")
    minitouch_dir = _minitouch_dir(root)
    if not serial or not minitouch_dir.is_dir():
        return int(request.port or 1111), True

    adb = _adb_for_device(serial, root, request.adb_path)
    key = (str(root.resolve()).lower(), serial)
    logs = log or (lambda _message: None)
    logs(f"ATL：minitouch 使用 adb：{adb}")

    with _SERVICE_LOCK:
        if ":" in serial:

            _run_quiet([str(adb), "connect", serial], timeout=8)
        entries = _adb_forward_list(adb)
        existing_port = _adt_forward_match(entries, serial)
        service = _SERVICES.get(key)

        if existing_port is not None and not force_restart:
            logs(f"ATL：minitouch 端口探测：发现已有转发 tcp:{existing_port}"
                 f" → localabstract:minitouch，直接复用")
            if service is not None:
                service.port = existing_port
            return existing_port, True

        port = existing_port
        if port is None and service is not None:
            port = service.port
            logs(f"ATL：minitouch 端口探测：沿用本进程此前记录的端口 {port}")
        if port is None:
            logs("ATL：minitouch 端口探测：没有已有转发，开始寻找可用端口")
            port = _choose_free_port(entries, request.port or 1111, log=logs)

        if service is not None:
            if service.proc is not None:
                _kill_tree(service.proc.pid)
                service.proc = None
            _SERVICES.pop(key, None)
            service = None

        if force_restart and existing_port is not None:
            _run_quiet([
                adb, "-s", serial, "forward", "--remove", f"tcp:{existing_port}"
            ], timeout=5)
            entries = [item for item in entries if item[0] != serial]
            logs(f"ATL：minitouch 端口探测：已移除旧转发 tcp:{existing_port}")

        logs(f"ATL：正在启动 minitouch（端口 {port}）…")
        created_forward = False
        try:
            push = _run_quiet([
                adb, "-s", serial, "push", "x86/minitouch",
                "/data/local/tmp/minitouch",
            ], timeout=15, cwd=str(minitouch_dir))
            if push is None or push.returncode != 0:
                detail = ""
                if push is not None:
                    detail = _decode_text(push.stdout).strip()
                logs(f"ATL：推送 minitouch 失败{('：' + detail) if detail else ''}")
                return port, False
            logs("ATL：推送 minitouch 成功")
            _run_quiet([
                adb, "-s", serial, "shell", "chmod", "777",
                "/data/local/tmp/minitouch",
            ], timeout=10)
            proc = subprocess.Popen(
                [adb, "-s", serial, "shell", "/data/local/tmp/minitouch"],
                cwd=str(minitouch_dir),
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, creationflags=_CREATE_NO_WINDOW)

            time.sleep(2.0)
            forward = _run_quiet([
                adb, "-s", serial, "forward", f"tcp:{port}",
                "localabstract:minitouch",
            ], timeout=10)
            if forward is None or forward.returncode != 0:
                detail = ""
                if forward is not None:
                    detail = _decode_text(forward.stdout).strip()
                logs(f"ATL：minitouch 端口转发失败{('：' + detail) if detail else ''}")
                _kill_tree(proc.pid)
                return port, False
            created_forward = True
            _SERVICES[key] = _MinitouchService(
                adb=adb, serial=serial, port=port, root=str(root),
                proc=proc, created_forward=created_forward)
            logs(f"ATL：minitouch 端口转发成功（tcp:{port} → "
                 f"localabstract:minitouch）")
            logs(f"ATL：minitouch 已就绪（端口 {port}）")
            return port, True
        except Exception as exc:
            logs(f"ATL：启动 minitouch 失败：{type(exc).__name__}: {exc}")
            return port, False

def release_device(address=None):
    with _SERVICE_LOCK:
        keys = [key for key in _SERVICES
                if address is None or key[1] == str(address)]
        for key in keys:
            service = _SERVICES.pop(key)
            if service.proc is not None:
                try:
                    _kill_tree(service.proc.pid)
                except Exception:
                    pass
            if service.created_forward:
                _run_quiet([
                    service.adb, "-s", service.serial, "forward",
                    "--remove", f"tcp:{service.port}",
                ], timeout=5)

def is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False

def _python_exe(root):
    return Path(root) / "python38" / "python.exe"

def _rewrite_connect_port(source, port):
    new_source, count = _CONNECT_RE.subn(
        lambda m: f"{m.group(1)}{port}{m.group(4)}", source)
    return new_source, count

_HELPER_SOURCE = r'''
import json
import os
import subprocess
import sys
import threading
import time

SPEC = sys.argv[1]
DONE = SPEC + ".done"

def done(code):
    try:
        with open(DONE, "w") as fp:
            fp.write(str(code))
    except Exception:
        pass

spec = None
logf = None
try:
    with open(SPEC, "r", encoding="utf-8") as fp:
        spec = json.load(fp)
    logf = open(spec["log"], "ab", buffering=0)
    if spec.get("env"):
        for _k, _v in dict(spec["env"]).items():
            os.environ[str(_k)] = str(_v)
    if spec.get("ready"):
        try:
            with open(spec["ready"], "w") as fp:
                fp.write("1")
        except Exception:
            pass
    if spec.get("go"):
        deadline = time.time() + 180
        while not os.path.exists(spec["go"]):
            if os.path.exists(spec.get("stop", "")) or time.time() >= deadline:
                done(-1)
                sys.exit(0)
            time.sleep(0.02)
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    proc = subprocess.Popen(
        [spec["python"], "-u", spec["script"]],
        cwd=spec["cwd"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, env=env, creationflags=0x08000000)
    try:
        with open(spec["pidfile"], "w") as fp:
            fp.write(str(proc.pid))
    except Exception:
        pass
    try:
        proc.stdin.write(spec["input"].encode("ascii", "ignore"))
        proc.stdin.flush()
    except Exception:
        pass
    try:
        proc.stdin.close()
    except Exception:
        pass

    def pump():
        while True:
            chunk = proc.stdout.read1(1024)
            if not chunk:
                break
            try:
                logf.write(chunk)
            except Exception:
                pass

    reader = threading.Thread(target=pump)
    reader.daemon = True
    reader.start()
    while proc.poll() is None:
        if os.path.exists(spec["stop"]) or os.path.exists(spec.get("abort", "")):
            try:
                subprocess.call(
                    ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    creationflags=0x08000000, timeout=5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
            break
        time.sleep(0.05)
    try:
        proc.wait(timeout=5)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
    reader.join(timeout=2)
    done(proc.returncode if proc.returncode is not None else -1)
except Exception as exc:
    try:
        if logf is not None:
            logf.write(("ATL helper error: %s\n" % exc).encode("utf-8"))
    except Exception:
        pass
    done(-1)
'''

_ATL_BOOTSTRAP_SOURCE = r'''
import os
import sys
import time

sys.path.append('lib')
sys.path.append('.')

import ctypes

from clr_loader import get_coreclr
from pythonnet import set_runtime

set_runtime(get_coreclr("runtimeconfig.json"))

import clr
clr.AddReference('PCRAutoTimeline')

from PCRAutoTimeline.Interaction import Autopcr as _Autopcr
from PCRAutoTimeline.Interaction import Input
from PCRAutoTimeline.Interaction import Async as _Async
from PCRAutoTimeline.Interaction import Minitouch as minitouch
from PCRAutoTimeline.Interaction import Monitor as monitor
from PCRAutoTimeline.Interaction import Program
import System

try:
    ctypes.windll.winmm.timeBeginPeriod(1)
except Exception:
    pass

try:
    _asm = System.Reflection.Assembly.LoadFrom(
        os.path.join(os.getcwd(), "PCRAutoTimeline.dll"))
    _type = _asm.GetType("PCRAutoTimeline.Interaction.Async")
    _flags = (System.Reflection.BindingFlags.Static
              | System.Reflection.BindingFlags.NonPublic
              | System.Reflection.BindingFlags.Public)
    _start = _type.GetMethod("StartCurrent", _flags)
    if _start is not None:
        _start.Invoke(None, None)
except Exception as _exc:
    print("ATL bootstrap: 协程调度初始化失败：%s" % _exc, flush=True)

class Async:
    @staticmethod
    def Await():
        _Async.Await()

    @staticmethod
    def Start(f):
        _Async.Start(System.Action(f))

    @staticmethod
    def Exit():
        _Async.Exit()

_pid_text = str(os.environ.get("ATL_PID", "")).strip()
if _pid_text.isdigit():
    _handle = ctypes.windll.kernel32.OpenProcess(0x1F0FFF, False, int(_pid_text))
    if _handle:
        Program.hwnd = int(_handle)

_addr_file = os.environ.get("ATL_ADDR_FILE", "")

class _AutopcrProxy:
    def __init__(self, target):
        object.__setattr__(self, "_target", target)
        object.__setattr__(self, "_ready", False)

    def _wait_addr(self):
        if object.__getattribute__(self, "_ready"):
            return
        print("ATL：等待你在模拟器中手动点击「返回」解除暂停…", flush=True)
        deadline = time.time() + 600
        while not os.path.exists(_addr_file):
            if time.time() > deadline:
                raise RuntimeError("等待解除暂停超时")
            time.sleep(0.02)
        raw = ""
        for _ in range(10):
            try:
                with open(_addr_file, "r", encoding="utf-8") as fp:
                    raw = fp.read().strip()
            except OSError:
                raw = ""
            if raw:
                break
            time.sleep(0.01)
        value = int(raw, 0)
        Program.addr = value
        object.__setattr__(self, "_ready", True)
        print("ATL：已锁定实时帧地址 0x%x，开始执行时间轴" % value, flush=True)

    def __getattr__(self, name):
        target = object.__getattribute__(self, "_target")
        if name in ("setOffset", "setPrintEnabled"):
            return getattr(target, name)
        attr = getattr(target, name)
        if not callable(attr):
            return attr

        def wrapped(*args, **kwargs):
            self._wait_addr()
            return getattr(target, name)(*args, **kwargs)

        return wrapped

autopcr = _AutopcrProxy(_Autopcr)

_UI_BUTTONS = {"暂停", "SET", "AUTO", "SPEED"}

class _MinitouchProxy:
    """包装 Minitouch：角色 UB 点击时把角色名和当前逻辑帧写进日志。"""

    def __init__(self, target):
        object.__setattr__(self, "_target", target)

    def __getattr__(self, name):
        target = object.__getattribute__(self, "_target")
        attr = getattr(target, name)
        if name not in ("press", "framePress"):
            return attr

        def wrapped(*args, **kwargs):
            key = None
            if args:
                key = args[0]
            elif "name" in kwargs:
                key = kwargs.get("name")
            if isinstance(key, str) and key not in _UI_BUTTONS:
                try:
                    ltime = float(autopcr.getTime())
                    lframe = int(round((90.0 - ltime) * 60.0))
                    rframe = int(autopcr.getFrame())
                    print("ATL：%s UB @ 逻辑帧 %d（渲染帧 %d）"
                          % (key, lframe, rframe), flush=True)
                except Exception:
                    pass
            try:
                print("ATL：@click", flush=True)
            except Exception:
                pass
            return getattr(target, name)(*args, **kwargs)

        return wrapped

minitouch = _MinitouchProxy(minitouch)
'''

class _AttemptControl:

    def __init__(self, log, node, auto_detect, on_click=None):
        self.log = log
        self.node = node
        self.auto_detect = auto_detect
        self.on_click = on_click
        self.cap_val = None
        self.abort_reason = None
        self._lock = threading.Lock()
        self._prev_frame = None
        self._logical_stalled = False

    def on_line(self, raw):
        text = _decode_line(raw)
        if not text:
            return
        if text == _ATL_CLICK_MARK or text.startswith(_ATL_CLICK_MARK + " "):
            if self.on_click is not None:
                try:
                    self.on_click()
                except Exception:
                    pass
            return
        if _FRAME_PROGRESS_RE.match(text):
            match = _FRAME_LINE_RE.match(text)
            if not match:
                return
            try:
                rframe = int(match.group(1))
                lframe = float(match.group(2))
            except ValueError:
                return
            prev = self._prev_frame
            self._prev_frame = (rframe, lframe)
            if prev is None:
                return
            prev_r, prev_l = prev
            if rframe > prev_r:
                if abs(lframe - prev_l) <= 1e-4:
                    if not self._logical_stalled:
                        self._logical_stalled = True
                        try:
                            self.log(
                                f"逻辑帧停止滚动：lFrame = {match.group(2).strip()}"
                                f"（rFrame = {rframe}）")
                        except Exception:
                            pass
                elif lframe != prev_l:
                    self._logical_stalled = False
            return
        try:
            self.log(text)
        except Exception:
            pass
        if self.node is not None:
            try:
                self.node(text)
            except Exception:
                pass
        with self._lock:
            if self.abort_reason is None:
                if "10061" in text:
                    self.abort_reason = "10061"
                elif self.auto_detect and self.cap_val is None:
                    match = _AUTO_SECONDS_RE.search(text)
                    if match and int(match.group(1)) < _AUTO_SECONDS_LIMIT:
                        self.cap_val = int(match.group(1))
                        self.abort_reason = "auto"

    def get_abort(self):
        with self._lock:
            return self.abort_reason

def _write_inputs(proc, inputs):
    try:
        proc.stdin.write(inputs.encode("ascii", "ignore"))
        proc.stdin.flush()
    except Exception:
        pass
    try:
        proc.stdin.close()
    except Exception:
        pass

def _line_cut(data):
    idx_n = data.find(b"\n")
    idx_r = data.find(b"\r")
    if idx_n < 0:
        return idx_r if idx_r >= 0 else None
    if idx_r < 0:
        return idx_n
    return min(idx_n, idx_r)

def _run_direct_once(python_exe, script_path, root, inputs, ctrl, stop_event,
                     env_extra=None):
    env = os.environ.copy()
    if env_extra:
        env.update({str(k): str(v) for k, v in env_extra.items()})
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    proc = subprocess.Popen(
        [str(python_exe), "-u", str(script_path)],
        cwd=str(root), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, env=env, creationflags=_CREATE_NO_WINDOW)

    def pump():
        buf = b""
        while True:
            chunk = proc.stdout.read1(1024)
            if not chunk:
                break
            buf += chunk
            while True:
                cut = _line_cut(buf)
                if cut is None:
                    break
                line, buf = buf[:cut], buf[cut + 1:]
                if line:
                    ctrl.on_line(line)
        if buf:
            ctrl.on_line(buf)

    reader = threading.Thread(target=pump, daemon=True)
    reader.start()
    _write_inputs(proc, inputs)
    stopped = False
    aborted = None
    while proc.poll() is None:
        if stop_event.is_set():
            stopped = True
            _kill_tree(proc.pid)
            break
        reason = ctrl.get_abort()
        if reason:
            aborted = reason
            _kill_tree(proc.pid)
            break
        time.sleep(0.05)
    try:
        proc.wait(timeout=5)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
    reader.join(timeout=2)
    code = proc.returncode if proc.returncode is not None else -1
    return code, stopped, aborted

def _follow_files_once(attempt_dir, ctrl, stop_event, log_path, stop_path,
                       abort_path, done_path):
    offset = 0
    pending = b""
    stopped = False
    aborted = None
    log_error = None

    def read_done():
        try:
            text = done_path.read_text(encoding="utf-8").strip()
        except OSError:
            return None
        if not text:
            return None
        try:
            return int(text)
        except ValueError:
            return None

    def drain():
        nonlocal offset, pending, log_error
        try:
            if not log_path.is_file():
                return
            size = log_path.stat().st_size
            if size <= offset:
                return
            with open(log_path, "rb") as fp:
                fp.seek(offset)
                data = fp.read()
            offset += len(data)
            pending += data
            while True:
                cut = _line_cut(pending)
                if cut is None:
                    break
                line, pending = pending[:cut], pending[cut + 1:]
                if line:
                    ctrl.on_line(line)
        except OSError as exc:
            if log_error is None:
                log_error = exc
                try:
                    ctrl.log(f"ATL：读取脚本日志失败：{exc}")
                except Exception:
                    pass

    while True:
        drain()
        code = read_done()
        if code is not None:
            break
        if stop_event.is_set():
            stopped = True
            try:
                if not stop_path.exists():
                    stop_path.write_text("1", encoding="utf-8")
            except OSError:
                pass
        else:
            reason = ctrl.get_abort()
            if reason:
                if aborted is None:
                    aborted = reason
                try:
                    if not abort_path.exists():
                        abort_path.write_text("1", encoding="utf-8")
                except OSError:
                    pass
        time.sleep(0.05)

    drain()
    if pending:
        ctrl.on_line(pending)
    if code is None:
        code = -1
    return code, stopped, aborted

def _run_elevated_once(python_exe, script_path, root, inputs, ctrl,
                       stop_event, attempt_dir, on_ready=None, env_extra=None):
    attempt_dir.mkdir(parents=True, exist_ok=True)
    helper_path = attempt_dir / "atl_helper.py"
    helper_path.write_text(_HELPER_SOURCE, encoding="utf-8")
    log_path = attempt_dir / "out.log"
    stop_path = attempt_dir / "stop"
    abort_path = attempt_dir / "abort"
    done_path = attempt_dir / "spec.json.done"
    spec_path = attempt_dir / "spec.json"
    spec = {
        "python": str(python_exe),
        "script": str(script_path),
        "cwd": str(root),
        "input": inputs,
        "log": str(log_path),
        "pidfile": str(attempt_dir / "child.pid"),
        "stop": str(stop_path),
        "abort": str(abort_path),
        "ready": str(attempt_dir / "ready"),
        "go": str(attempt_dir / "go"),
        "env": {
            "PYTHONDONTWRITEBYTECODE": "1",
            **{str(k): str(v) for k, v in (env_extra or {}).items()},
        },
        "done": str(done_path),
    }
    spec_path.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    try:
        # 提权进程创建的文件默认归 Administrators 所有，普通权限的界面进程
        # 读不到其中的 out.log / 退出码；先把这两个文件占位建好（属主是当前用户），
        # 提权助手只做追加/写入，不改 ACL。
        log_path.touch(exist_ok=True)
        done_path.touch(exist_ok=True)
    except OSError as exc:
        ctrl.log(f"ATL 无法创建日志/退出标记文件：{exc}")
        return -1, False, None

    shell32 = ctypes.windll.shell32
    shell32.ShellExecuteW.restype = ctypes.c_void_p
    shell32.ShellExecuteW.argtypes = [
        ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_wchar_p,
        ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_int,
    ]
    params = f'"{helper_path}" "{spec_path}"'
    ret = shell32.ShellExecuteW(None, "runas", str(python_exe), params,
                                str(root), 0)
    if not ret or int(ret) <= 32:
        ctrl.log("ATL 需要管理员权限，提权被取消或失败")
        return -1, False, None
    ready_path = attempt_dir / "ready"
    go_path = attempt_dir / "go"
    deadline = time.time() + 30
    while not ready_path.exists() and time.time() < deadline:
        if stop_event.is_set():
            break
        time.sleep(0.05)
    proceed = True
    if on_ready is not None:
        try:
            proceed = on_ready()
        except Exception:
            proceed = True
    if proceed is False:
        try:
            stop_path.write_text("1", encoding="utf-8")
        except OSError:
            pass
        return -1, bool(stop_event.is_set()), None
    try:
        go_path.write_text("1", encoding="utf-8")
    except OSError:
        pass
    return _follow_files_once(
        attempt_dir, ctrl, stop_event, log_path, stop_path, abort_path,
        done_path)

def _prepare_script(axis, port, tmp_dir, log):
    script_path = Path(axis.path)
    try:
        source = script_path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        source = script_path.read_text(encoding="gbk", errors="replace")
    patched, count = _rewrite_connect_port(source, port)
    if int(port or 1111) != 1111 and not count:
        log("提示：脚本里没找到 minitouch.connect(...,1111)，端口仍按脚本内写法")

    def replace_import(match):
        indent = match.group(1)
        return (f"{indent}import sys as _atl_sys, os as _atl_os\n"
                f"{indent}_atl_sys.path.insert(0, _atl_os.environ.get('ATL_BOOT_DIR', '.'))\n"
                f"{indent}from atl_bootstrap import *")

    injected, count = re.subn(
        r"(?m)^(\s*)from\s+autotimeline\s+import\s+\*.*$",
        replace_import, patched, count=1)
    if not count:
        log("ATL 提示：脚本里没找到 from autotimeline import *，无法注入实时帧引导")
        return script_path
    (tmp_dir / "atl_bootstrap.py").write_text(
        _ATL_BOOTSTRAP_SOURCE, encoding="utf-8")
    target = tmp_dir / script_path.name
    target.write_text(injected, encoding="utf-8")
    return target

def _find_verify_resource(root):
    """从 ATL 根目录向上找 resource/image/mfd.png（会战根下的 resource）。"""
    cur = Path(root).resolve()
    for _ in range(6):
        if (cur / "resource" / "image" / "mfd.png").is_file():
            return cur / "resource"
        if cur.parent == cur:
            break
        cur = cur.parent
    return None


def _adb_capture_png(request, root):
    """ATL 核对截图：adb exec-out screencap -p -> RGB ndarray。"""
    adb = _adb_for_device(request.device_address, root, request.adb_path)
    serial = request.device_address
    if ":" in serial:
        _run_quiet([str(adb), "connect", serial], timeout=8)
    try:
        result = subprocess.run(
            [str(adb), "-s", serial, "exec-out", "screencap", "-p"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=3,
            creationflags=_CREATE_NO_WINDOW)
    except subprocess.TimeoutExpired:
        raise RuntimeError("adb 截图超时")
    if result.returncode != 0 or not result.stdout:
        raise RuntimeError("adb 截图失败")
    import verify as verify_mod
    return verify_mod.decode_png(result.stdout)


def _adb_tap_menu(request, root):
    adb = _adb_for_device(request.device_address, root, request.adb_path)
    serial = request.device_address
    if ":" in serial:
        _run_quiet([str(adb), "connect", serial], timeout=8)
    _run_quiet([str(adb), "-s", serial, "shell", "input", "tap", "1197", "34"],
               timeout=3)


def run_axis(request, log=None, node=None, stop_event=None, debug=None,
             verify=True):
    log = log or (lambda _message: None)
    stop_event = stop_event or threading.Event()
    axis = request.axis
    root = Path(axis.root)
    python_exe = _python_exe(root)
    if not python_exe.is_file():
        log(f"ATL 无法执行：找不到 {python_exe}")
        return False
    if stop_event.is_set():
        return False
    log(f"开始执行：{axis.name}（ATL）")
    adb_diag.diagnose_adb(
        log, request.device_address, request.adb_path, prefix="ATL：")
    tmp_dir = Path(tempfile.mkdtemp(prefix="maa_pcr_atl_"))
    probe = None
    verifier = None
    monitor_stop = threading.Event()
    monitor_thread = None
    try:
        port, service_ok = _ensure_minitouch(request, log, force_restart=False)
        if not service_ok:
            log(f"执行失败：{axis.name}（ATL）")
            return False
        script_path = _prepare_script(axis, port, tmp_dir, log)

        total_seconds = int(request.total_seconds or 90)
        current_seconds = (int(request.current_seconds)
                           if request.current_seconds is not None else 90)
        pid = request.pid
        if pid is None:
            pid = detect_pid(request.device_address)
        if pid is None:
            log("ATL 无法确定模拟器内核 PID，请在派发时填写 PID")
            log(f"执行失败：{axis.name}（ATL）")
            return False
        log(f"ATL：模拟器 PID：{pid}")
        addr_file = tmp_dir / "live_addr.txt"
        probe = _FrameProbe(pid)
        if not probe.open():
            log("ATL 无法打开模拟器进程内存（可能缺少管理员权限）")
            log(f"执行失败：{axis.name}（ATL）")
            return False
        log("ATL：正在扫描模拟器内存（此时保持暂停即可，不会操作屏幕）…")
        matches = probe.scan(stop_event=stop_event)
        baseline = probe.capture_baseline()
        if stop_event.is_set():
            log(f"已停止：{axis.name}（ATL）")
            return False
        log(f"ATL：扫描到 {len(matches)} 个帧结构候选（{len(baseline)} 个可读），"
            f"解除暂停后自动锁定实时帧")

        env_extra = {
            "ATL_PID": str(int(pid)),
            "ATL_ADDR_FILE": str(addr_file),
            "ATL_BOOT_DIR": str(tmp_dir),
        }

        verifier = None
        verify_failed = threading.Event()
        verify_dumper = [None]
        try:
            if not verify:
                log("核对已关闭")
            else:
                resource_root = _find_verify_resource(root)
                if resource_root is None:
                    log("核对未启用：找不到 resource/image 模板")
                else:
                    import verify as verify_mod
                    checker = verify_mod.get_checker(resource_root)

                    def _on_verify_fail(reason):
                        verify_failed.set()
                        stop_event.set()
                        log(f"核对失败：{reason}，已按菜单并停止")
                        try:
                            _adb_tap_menu(request, root)
                        except Exception as exc:      # noqa: BLE001
                            log(f"ATL 核对失败后点击菜单出错：{exc}")

                    def _capture():
                        return _adb_capture_png(request, root)

                    def _on_verify_sample(frame, expected, actual, meta):
                        if debug is None or not getattr(
                                debug, "verify_enabled", False):
                            return
                        try:
                            dumper = verify_dumper[0]
                            if dumper is None:
                                dumper = verify_mod.VerifyDebugDumper(
                                    Path(resource_root).parent / "debug" / "verify")
                                verify_dumper[0] = dumper
                            info = dict(meta or {})
                            info.setdefault("axis", axis.name)
                            info.setdefault("tag", "ATL")
                            dumper.submit(frame, expected, actual, info, bgr=False)
                        except Exception:
                            pass

                    verifier = verify_mod.AxisVerifier(
                        mode="double", checker=checker, capture=_capture,
                        on_fail=_on_verify_fail, log=log,
                        on_sample=_on_verify_sample)
                    log("核对已启用：出现双SET即按菜单并停止")
        except Exception as exc:                  # noqa: BLE001
            verifier = None
            log(f"核对未启用：{type(exc).__name__}: {exc}")

        def _on_click():
            if verifier is not None:
                verifier.notify_click()

        monitor_started = {"value": False}

        def _arm_monitor():
            if monitor_started["value"]:
                return True
            monitor_started["value"] = True

            def _monitor_live():
                addr, info = probe.wait_for_live(
                    stop_event=monitor_stop, timeout=600.0)
                if addr is None:
                    return
                try:
                    temp = addr_file.with_suffix(".tmp")
                    temp.write_text(str(int(addr)), encoding="utf-8")
                    os.replace(temp, addr_file)
                except OSError as exc:
                    log(f"ATL：写入实时帧地址失败：{exc}")
                    return
                log(f"ATL：已锁定实时帧地址 0x{int(addr):x}（帧 {info[0]}）")

            thread = threading.Thread(target=_monitor_live, daemon=True)
            thread.start()
            log("ATL：脚本已就绪，请在模拟器中手动点击「返回」解除暂停"
                "（不会自动点击屏幕）")
            return True

        pid_text = str(int(pid))
        retries = 0
        attempt = 0
        while True:
            if stop_event.is_set():
                log(f"已停止：{axis.name}（ATL）")
                return False
            attempt += 1
            log(f"ATL 参数：PID={pid_text} · minitouch={port} · "
                f"总秒数={total_seconds} · 当前={current_seconds}")
            inputs = f"{pid_text}\n{total_seconds}\n{current_seconds}\n"
            ctrl = _AttemptControl(log, node, False, on_click=_on_click)
            if is_admin():
                _arm_monitor()
                code, stopped, aborted = _run_direct_once(
                    python_exe, script_path, root, inputs, ctrl, stop_event,
                    env_extra=env_extra)
            else:
                attempt_dir = tmp_dir / f"attempt{attempt}"
                code, stopped, aborted = _run_elevated_once(
                    python_exe, script_path, root, inputs, ctrl, stop_event,
                    attempt_dir, on_ready=_arm_monitor, env_extra=env_extra)

            if stopped:
                if verify_failed.is_set():
                    log(f"执行失败：{axis.name}（ATL，核对未通过）")
                else:
                    log(f"已停止：{axis.name}（ATL）")
                return False

            if aborted == "10061":
                if retries < _MAX_RECONNECT_RETRIES:
                    retries += 1
                    log(f"检测到连接错误(10061)，重启 minitouch 并重试"
                        f"（{retries}/{_MAX_RECONNECT_RETRIES}）…")
                    new_port, ok = _ensure_minitouch(
                        request, log, force_restart=True)
                    if not ok:
                        log(f"执行失败：{axis.name}（ATL）")
                        return False
                    if new_port != port:
                        port = new_port
                        script_path = _prepare_script(axis, port, tmp_dir, log)
                    continue
                log("10061 重试次数已用完")
                log(f"执行失败：{axis.name}（ATL）")
                return False

            if code == 0:
                log(f"执行完成：{axis.name}（ATL）")
                return True
            log(f"ATL 进程退出码 {code}")
            log("ATL 提示：请确认已进入对战并停在开局暂停画面，并在提示后手动点击「返回」"
                "解除暂停；需 60 帧、关闭倍速。")
            log(f"执行失败：{axis.name}（ATL）")
            return False
    except Exception as exc:
        log(f"ATL 执行异常：{type(exc).__name__}: {exc}")
        return False
    finally:
        if verifier is not None:
            try:
                verifier.close()
            except Exception:
                pass
        monitor_stop.set()
        if monitor_thread is not None:
            monitor_thread.join(timeout=0.3)
        if probe is not None:
            probe.close()
        shutil.rmtree(tmp_dir, ignore_errors=True)
