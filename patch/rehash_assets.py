# -*- coding: utf-8 -*-
"""
rehash_assets.py — 资源重编码，改掉文件哈希（README §2.4）

黑名单是按哈希走的：模板 PNG 上万个、echo.onnx、i18n 的 .mo 都是稳定指纹。
PNG 重编码是无损的（像素完全一致），模板匹配不受影响，但字节与哈希全变。

用法（在 ok-ww 根目录下）：

    python patch/rehash_assets.py --root . --backup
    python patch/rehash_assets.py --root . --dry-run

参数：
    --root      ok-ww 根目录（含 assets/ 与 main.py）
    --backup    先把原文件备份到 assets_backup/（推荐）
    --dry-run   只统计，不写
"""
from __future__ import annotations

import argparse
import hashlib
import os
import random
import shutil
import sys

TARGET_DIRS = ("assets/templates", "ok_templates", "assets/coco_feature")
MODEL_FILES = ("assets/echo_model/echo.onnx",)
ICO_FILES = ("icons/icon.png",)


def _sha1(path: str) -> str:
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _reencode_png(path: str, dry: bool) -> bool:
    try:
        from PIL import Image
    except ImportError:
        print("需要 Pillow：pip install pillow", file=sys.stderr)
        return False

    before = _sha1(path)
    if dry:
        return True
    with Image.open(path) as im:
        im.load()
        fmt = im.format or "PNG"
        # 只在 PNG 上动手；JPEG 模板重存会掉像素精度
        if fmt.upper() != "PNG":
            return False
        out = path + ".tmp"
        # compress_level 随机化 -> 字节流不同，像素完全一致
        try:
            im.save(out, format="PNG", optimize=False,
                    compress_level=random.randint(1, 9))
        except Exception:
            try:
                os.unlink(out)
            except OSError:
                pass
            return False
    os.replace(out, path)
    after = _sha1(path)
    if before == after:  # 极小概率编码器给出同样字节
        print(f"  ! 哈希未变 {path}")
    return True


def _rehash_onnx(path: str, dry: bool) -> bool:
    if not os.path.isfile(path):
        return False
    if dry:
        return True
    try:
        import onnx
    except ImportError:
        print(f"  · 跳过 {path}（未装 onnx，pip install onnx 后可重存元数据）")
        return False
    try:
        model = onnx.load(path)
        model.doc_string = "converted"
        model.model_version = 1
        # 加一条无影响的元数据，改变序列化字节
        entry = model.metadata_props.add()
        entry.key = "build"
        entry.value = hashlib.sha1(str(random.random()).encode()).hexdigest()[:8]
        onnx.save(model, path)
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"  ! onnx 重存失败 {path}: {exc}")
        return False


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=".")
    ap.add_argument("--backup", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    root = os.path.abspath(args.root)
    if not os.path.isdir(os.path.join(root, "assets")):
        print(f"{root} 看起来不是 ok-ww 根目录（缺 assets/）", file=sys.stderr)
        return 2

    total = changed = 0
    for rel in TARGET_DIRS:
        folder = os.path.join(root, rel)
        if not os.path.isdir(folder):
            continue
        if args.backup and not args.dry_run:
            dst = os.path.join(root, "assets_backup", rel.replace("/", "_"))
            if not os.path.isdir(dst):
                shutil.copytree(folder, dst)
                print(f"备份 -> {dst}")
        for name in os.listdir(folder):
            if not name.lower().endswith(".png"):
                continue
            total += 1
            if _reencode_png(os.path.join(folder, name), args.dry_run):
                changed += 1

    for rel in MODEL_FILES:
        if _rehash_onnx(os.path.join(root, rel), args.dry_run):
            changed += 1

    for rel in ICO_FILES:
        path = os.path.join(root, rel)
        if os.path.isfile(path) and _reencode_png(path, args.dry_run):
            changed += 1

    print(f"模板 {total} 个 PNG，处理 {changed} 个（dry_run={args.dry_run}）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
