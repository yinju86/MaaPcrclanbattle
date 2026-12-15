#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Windows 上的 VC 运行库预加载。

PyQt5 的 wheel 里带了一份很旧的 msvcp140（14.26），Qt5Core 一加载就会把它拉进进程。
MaaFramework / onnxruntime 是更新版本 MSVC 编的，复用这份旧运行库会直接
`WinError 1114 动态链接库(DLL)初始化例程失败`。

所以在 import PyQt5 之前先把新版 msvcp140 加载进来（打包后优先用安装目录里的那份），
Windows 会按模块基名复用已加载的这份，Qt 自带的旧版本就不再生效。
"""

import os
import sys


def preload_msvcp():
    if not sys.platform.startswith("win"):
        return None

    candidates = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(os.path.join(meipass, "msvcp140.dll"))
    candidates.append(
        os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "msvcp140.dll"))

    try:
        import ctypes
    except Exception:
        return None

    for path in candidates:
        if not os.path.isfile(path):
            continue
        try:
            return ctypes.WinDLL(path)
        except OSError:
            continue
    return None
