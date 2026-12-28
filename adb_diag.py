#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ADB 连接诊断日志：把 ADB 路径、TCP 端口探测、adb connect、get-state 结果写进日志。

原生轴连接（runner.py）和 ATL 轴执行（atl.py）都会调用，纯标准库实现，
不依赖 MaaFramework / PyQt。
"""

import os
import shutil
import socket
import subprocess
import time
from pathlib import Path

_CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def _decode_text(data):
    if not data:
        return ""
    for encoding in ("utf-8", "gbk", "mbcs"):
        try:
            return data.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", errors="replace")


def _run_adb(args, timeout=5):
    try:
        return subprocess.run(
            [str(item) for item in args],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            timeout=timeout, creationflags=_CREATE_NO_WINDOW)
    except Exception:
        return None


def parse_host_port(address):
    """把设备地址拆成 (host, port)；USB 序列号等非 TCP 地址返回 (None, None)。"""
    text = str(address or "").strip()
    if not text:
        return None, None
    if ":" in text:
        host, _, port_text = text.rpartition(":")
        if port_text.isdigit():
            return (host or "127.0.0.1"), int(port_text)
        return None, None
    if text.startswith("emulator-"):
        tail = text.split("-", 1)[1]
        if tail.isdigit():
            return "127.0.0.1", int(tail) + 1
    return None, None


def _resolve_adb(adb_path):
    text = str(adb_path or "").strip()
    if not text:
        found = shutil.which("adb")
        if found:
            return found, f"未提供，使用 PATH 中的 {found}"
        return None, "未提供，PATH 中也没有 adb"
    path = Path(text)
    if path.is_file():
        return str(path), f"{text}（存在）"
    if path.suffix.lower() == ".exe" or os.sep in text:
        return text, f"{text}（不存在）"
    found = shutil.which(text)
    if found:
        return found, f"{text}（{found}）"
    return text, f"{text}（未找到）"


def _connect_ok(returncode, output):
    low = output.lower()
    failed = ("cannot" in low or "failed" in low or "unable" in low
              or "error" in low or "拒绝" in output or "失败" in output)
    connected = ("connected" in low or "已连接" in output)
    return returncode == 0 and not failed and connected


def diagnose_adb(log, address, adb_path="", prefix="", connect_timeout=6.0):
    """逐项检查 ADB 路径 / 端口 / 连接 / 设备状态并写日志，返回结果字典。

    只做检查和记录，不抛出异常、不改变原有流程。
    """
    result = {"tcp_ok": None, "connect_ok": None, "state": None}
    if log is None:
        log = lambda _message: None

    def emit(message):
        try:
            log(f"{prefix}{message}")
        except Exception:
            pass

    adb_exe, path_text = _resolve_adb(adb_path)
    emit(f"ADB 路径：{path_text}")

    addr = str(address or "").strip()
    if not addr:
        emit("ADB 地址：未提供")
        return result
    emit(f"ADB 地址：{addr}")

    host, port = parse_host_port(addr)
    if port:
        started = time.perf_counter()
        try:
            with socket.create_connection((host, port), timeout=1.2):
                pass
            elapsed_ms = (time.perf_counter() - started) * 1000.0
            result["tcp_ok"] = True
            emit(f"端口探测 {host}:{port}：可连接（{elapsed_ms:.0f} ms）")
        except OSError as exc:
            result["tcp_ok"] = False
            emit(f"端口探测 {host}:{port}：失败（{exc}）")
    else:
        emit("端口探测：非 TCP 地址，跳过")

    if not adb_exe:
        return result

    if ":" in addr:
        started = time.perf_counter()
        proc = _run_adb([adb_exe, "connect", addr], timeout=connect_timeout)
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        if proc is None:
            result["connect_ok"] = False
            emit(f"adb connect {addr}：失败（执行超时或无法启动 adb）")
        else:
            out = _decode_text(proc.stdout).strip()
            last = out.splitlines()[-1].strip() if out else ""
            ok = _connect_ok(proc.returncode, out)
            result["connect_ok"] = ok
            detail = last or f"退出码 {proc.returncode}"
            emit(f"adb connect {addr}：{'成功' if ok else '失败'}"
                 f"（{detail}，{elapsed_ms:.0f} ms）")

    started = time.perf_counter()
    proc = _run_adb([adb_exe, "-s", addr, "get-state"], timeout=5)
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    if proc is None:
        emit(f"adb get-state {addr}：失败（执行超时或无法启动 adb）")
        return result
    out = _decode_text(proc.stdout).strip()
    state = out.splitlines()[-1].strip() if out else ""
    ok = proc.returncode == 0 and state == "device"
    result["state"] = state if ok else None
    if ok:
        emit(f"adb get-state {addr}：device（{elapsed_ms:.0f} ms）")
    else:
        detail = state or f"退出码 {proc.returncode}"
        emit(f"adb get-state {addr}：未就绪（{detail}，{elapsed_ms:.0f} ms）")
    return result
