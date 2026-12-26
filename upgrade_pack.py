#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生成「最小升级包」：从固定基线版本（v5.1.0）升到本次发布版本。

由 CI 的 release job 调用（见 .github/workflows/install.yml）：

    python upgrade_pack.py --new-dir install \
        --baseline .github/upgrade/manifest-v5.1.0.json \
        --tag v5.2.0 --out-dir assets

做三件事：

1. 给新安装目录算一份全量清单 `manifest-<tag>.json`（相对路径 → md5 / 大小），
   随 Release 一起上传；以后换基线版本时直接拿它当 `--baseline` 用；
2. 跟基线清单逐个文件比 md5：新增 / 变化的文件打进升级 zip（保持安装目录同构的
   相对路径，解压到程序目录覆盖即可）；基线有而新版没有的文件记进 upgrade.json
   的 deleted_files；
3. 在 zip 根目录附带 upgrade.json（机器可读的文件清单）与 升级说明.txt（给人看的）。

升级包里只有发布产物：安装目录本身不含运行时用户数据（在线轴缓存.json、
自动保存的分享码.txt、附魔包/、debug/、config/ 等），所以覆盖升级不会动到它们。
"""

import argparse
import datetime
import hashlib
import json
import sys
import zipfile
from pathlib import Path

APP_NAME = "MaaPcrclanbattle"
_README_NAME = "升级说明.txt"


def _file_md5(path):
    digest = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


# 不属于发布内容的运行时产物：CI 冒烟测试会在 install/ 里生成 debug/maa.log 与
# config/maa_option.json，每次构建内容都不同；用户目录里还有这些个人数据。
# 算清单和打升级包时一律跳过。
_EXCLUDED_TOP_DIRS = {"debug", "config", "__pycache__", ".git"}
_EXCLUDED_FILES = {
    "在线轴缓存.json", "自动保存的分享码.txt", "不自动获取的轴.txt", "ai_config.json",
}


def _is_release_file(rel):
    parts = rel.split("/")
    if parts[0] in _EXCLUDED_TOP_DIRS or "__pycache__" in parts:
        return False
    if len(parts) == 1 and parts[0] in _EXCLUDED_FILES:
        return False
    return True


def build_manifest(root):
    """目录里发布文件（含隐藏目录，如 .workbuddy/skills）的相对路径 → md5 / 大小。"""
    root = Path(root)
    files = {}
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        if not _is_release_file(rel):
            continue
        files[rel] = {"md5": _file_md5(path), "size": path.stat().st_size}
    return files


def load_baseline(path):
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    files = data.get("files") or {}
    version = data.get("version") or "v5.1.0"
    return version, files


def _readme_text(base_version, tag, changed, deleted):
    lines = [
        f"{APP_NAME} 升级包：{base_version} → {tag}",
        "",
        "用法：把本压缩包里的所有文件解压到程序目录（generator.exe 所在文件夹），",
        "提示重名时选择「全部替换 / 覆盖」。升级完成后重新打开程序即可。",
        "",
        "在线轴缓存.json、自动保存的分享码.txt、附魔包/、debug/、config/ 等用户数据",
        "不在升级包里，不会被改动。",
        "",
        f"本次覆盖 {len(changed)} 个文件" + (f"，另有 {len(deleted)} 个旧文件不再需要" if deleted else "") + "。",
    ]
    if deleted:
        lines.append("可以手动删除以下旧文件（删除前请确认里面没有你自己放的东西）：")
        lines.extend(f"  {p}" for p in deleted)
    return "\r\n".join(lines) + "\r\n"


def make_upgrade(new_dir, baseline_path, tag, out_dir):
    new_dir = Path(new_dir)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    new_files = build_manifest(new_dir)

    # 1. 全量清单（每个 release 都出，供以后换基线 / 对比用）
    manifest_path = out_dir / f"manifest-{tag}.json"
    with open(manifest_path, "w", encoding="utf-8") as f:
        json.dump({
            "name": APP_NAME,
            "version": tag,
            "files": new_files,
        }, f, ensure_ascii=False, indent=1, sort_keys=True)
    print(f"[manifest] {manifest_path}（{len(new_files)} 个文件）")

    # 2. 跟基线比 md5
    base_version, base_files = load_baseline(baseline_path)
    if tag == base_version:
        print(f"[upgrade] 本次发布就是基线 {base_version}，不需要升级包，跳过。")
        return manifest_path, None

    changed = sorted(
        p for p, info in new_files.items()
        if p not in base_files or base_files[p].get("md5") != info["md5"]
    )
    deleted = sorted(p for p in base_files if p not in new_files)
    if not changed and not deleted:
        print(f"[upgrade] 与基线 {base_version} 完全一致，无需升级包，跳过。")
        return manifest_path, None

    zip_name = f"{APP_NAME}-upgrade-{base_version}-to-{tag}.zip"
    zip_path = out_dir / zip_name
    upgrade_meta = {
        "name": APP_NAME,
        "from_version": base_version,
        "to_version": tag,
        "created_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "note": "解压覆盖到程序目录（generator.exe 所在文件夹）即可，用户数据不受影响",
        "changed_files": [
            {"path": p, "md5": new_files[p]["md5"], "size": new_files[p]["size"]}
            for p in changed
        ],
        "deleted_files": deleted,
    }

    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for rel in changed:
            src = new_dir / rel
            # 用源文件的 mtime，解压后时间戳与发布包一致
            info = zipfile.ZipInfo.from_file(src, arcname=rel)
            info.compress_type = zipfile.ZIP_DEFLATED
            with open(src, "rb") as f:
                zf.writestr(info, f.read())
        zf.writestr("upgrade.json",
                    json.dumps(upgrade_meta, ensure_ascii=False, indent=2))
        # 记事本打开需要 BOM 才不乱码（Win10 1809 之前的旧版记事本）
        zf.writestr(_README_NAME,
                    _readme_text(base_version, tag, changed, deleted).encode("utf-8-sig"))

    size_mb = zip_path.stat().st_size / 1048576
    print(f"[upgrade] {zip_path}（{size_mb:.1f} MB）：覆盖 {len(changed)} 个文件"
          + (f"，删除 {len(deleted)} 个" if deleted else ""))
    for rel in changed:
        print(f"    ~ {rel}  ({new_files[rel]['size'] / 1024:.0f} KB)")
    for rel in deleted:
        print(f"    - {rel}")
    return manifest_path, zip_path


def main(argv=None):
    parser = argparse.ArgumentParser(description="生成最小升级包（固定基线 → 本次发布）")
    parser.add_argument("--new-dir", required=True, help="新版本的安装目录（含 generator.exe）")
    parser.add_argument("--baseline", required=True, help="基线清单路径（manifest-v5.1.0.json）")
    parser.add_argument("--tag", required=True, help="本次发布的版本号，如 v5.3.0")
    parser.add_argument("--out-dir", default=".", help="输出目录，默认当前目录")
    args = parser.parse_args(argv)
    make_upgrade(args.new_dir, args.baseline, args.tag, args.out_dir)
    return 0


if __name__ == "__main__":
    sys.exit(main())
