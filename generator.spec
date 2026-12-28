# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置。

和原来 `pyinstaller --onefile` 的差别只有三点：

1. 把 maafw 自带的 native 库（maa/bin）和 ADB 用的 MaaAgentBinary 一起收进来 ——
   以前这两份是从 MaaFramework / MFAWPF 的 release 包里拷到安装目录的。
2. 补 msvcp140.dll：MaaFramework、onnxruntime 都是 C++ 编译的，干净机器上
   没装 VC++ 运行库会直接报「应用程序无法正常启动」。
3. 打成目录而不是单文件：native 有 70MB，单文件每次启动都要解压一遍，
   而发布包本来就是一个文件夹。
"""

import os
from pathlib import Path

import maa  # 打包机上的 maafw，用来定位 bin 与 MaaAgentBinary

ROOT = Path(SPECPATH).resolve()
MAA_PKG = Path(maa.__file__).resolve().parent
AGENT_DIR = MAA_PKG.parent / "MaaAgentBinary"

datas = []
if (MAA_PKG / "bin").is_dir():
    datas.append((str(MAA_PKG / "bin"), "maa/bin"))
else:
    raise SystemExit("找不到 maa/bin：先 pip install maafw==4.5.6")

if AGENT_DIR.is_dir():
    datas.append((str(AGENT_DIR), "MaaAgentBinary"))
else:
    raise SystemExit("找不到 MaaAgentBinary：先 pip install maafw==4.5.6")

# VC++ 运行库（vcruntime140 由 CPython 自带，msvcp140 不会自动收）
system32 = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
for dll in ("msvcp140.dll", "msvcp140_1.dll", "msvcp140_2.dll"):
    path = system32 / dll
    if path.is_file():
        datas.append((str(path), "."))

a = Analysis(
    ["generator.py"],
    pathex=[str(ROOT)],
    binaries=[],
    datas=datas,
    hiddenimports=["verify", "frame_probe", "frame_debug_ui", "adb_diag"],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "cryptography", "zstandard"],
    noarchive=False,
)
pyz = PYZ(a.pure)

# PyQt5 的 wheel 里自带一份很旧的 VC 运行库（14.26），PyInstaller 会把它收进
# _internal/PyQt5/Qt5/bin。Qt5Core 会优先加载同级那份，而 MaaFramework、onnxruntime
# 是更高版本的 MSVC 编的，复用到旧 msvcp140 上会直接 "DLL 初始化例程失败"(1114)。
# 这里只丢掉 PyQt5 自带的那份，改由安装目录根上的新版本统一提供。
_VC_DLLS = {
    "msvcp140.dll", "msvcp140_1.dll", "msvcp140_2.dll",
    "concrt140.dll", "vcruntime140.dll", "vcruntime140_1.dll",
}
a.binaries = [
    entry for entry in a.binaries
    if not (os.path.basename(entry[0]).lower() in _VC_DLLS
            and "pyqt5" in entry[0].lower())
]

# Qt 的多语言翻译用不上，5MB 左右；界面只有中文一种
a.datas = [
    entry for entry in a.datas
    if "qt5/translations" not in "/".join(str(x) for x in entry[:2]).lower().replace("\\", "/")
]

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="generator",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    icon=str(ROOT / "assets" / "resource" / "kyouka.ico"),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="generator",
)
