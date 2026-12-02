# -*- coding: utf-8 -*-
R"""
scrub_strings.py — 把 ok-script 包里"纯显示用途"的特征串换掉（可选，会改建 site-packages）

    .\.venv\Scripts\python.exe patch\scrub_strings.py --dry-run    # 只看会改什么
    .\.venv\Scripts\python.exe patch\scrub_strings.py             # 真改（自动备份 .orig）

只碰**显示用途**的字面量：日志前缀、关于页链接、通知的窗口类名、默认日志名。
不动 `inline_ok_requirements.py` 里的 pip 包名映射这类功能性字符串 —— 改了会坏功能。

改完必须删掉 __pycache__，否则 Python 还会加载旧 .pyc。脚本会自动删。
要回滚：把同目录的 *.orig 覆盖回去，再删 __pycache__。
"""
from __future__ import annotations

import argparse
import os
import shutil
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def site_packages() -> str:
    for path in sys.path:
        if path.endswith("site-packages") and os.path.isdir(os.path.join(path, "ok")):
            return path
    venv = os.path.join(ROOT, ".venv", "Lib", "site-packages")
    return venv


# 文件 -> [(原串, 替换)]
TARGETS = {
    "ok/__init__.py": [("ok-script init", "kit init")],
    "ok/util/logger.py": [("name='ok-script'", "name='kit'")],
    "ok/ui/qt/about/AboutTab.py": [
        ("https://github.com/ok-oldking/ok-wuthering-waves", "https://example.com"),
        ("https://ok-script.com/", "https://example.com/"),
        ("https://app.ok-script.com/", "https://example.com/"),
        ("https://ok-ww.ok-script.com/", "https://example.com/"),
        ("ok-script", "kit"),
        ("ok-wuthering-waves", "example"),
    ],
    "ok/ui/qt/shell/log_page.py": [("ok-script.log", "runtime.log")],
    "ok/notification/system.py": [
        ('"ok-script."', '"kit."'),
        ("'ok-script'", "'kit'"),
        ("ok-script.", "kit."),
    ],
    "ok/ui/overlay/win32_gdi.py": [("ok-script.", "kit.")],
    "ok/util/process.py": [("ok-script-", "kit-")],
}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    base = site_packages()
    changed, skipped = 0, 0
    for rel, pairs in TARGETS.items():
        path = os.path.join(base, rel.replace("/", os.sep))
        if not os.path.isfile(path):
            print(f"  · 跳过（不存在）{rel}")
            skipped += 1
            continue
        with open(path, "r", encoding="utf-8") as fp:
            text = fp.read()
        original = text
        for old, new in pairs:
            text = text.replace(old, new)
        if text == original:
            print(f"  · 无变化 {rel}")
            continue
        hits = sum(original.count(old) for old, _ in pairs)
        print(f"  {'[dry] ' if args.dry_run else ''}改 {rel}  ({hits} 处)")
        if args.dry_run:
            changed += 1
            continue
        backup = path + ".orig"
        if not os.path.exists(backup):
            shutil.copy2(path, backup)
        with open(path, "w", encoding="utf-8") as fp:
            fp.write(text)
        changed += 1

    if not args.dry_run and changed:
        removed = 0
        # 删掉 ok 包下的 __pycache__，否则 Python 还会加载旧 .pyc
        for base_dir, dirs, _files in os.walk(os.path.join(base, "ok")):
            if "__pycache__" in dirs:
                shutil.rmtree(os.path.join(base_dir, "__pycache__"), ignore_errors=True)
                removed += 1
        print(f"  删除 __pycache__ 目录 {removed} 个")

    print(f"\n处理 {changed} 个文件，跳过 {skipped} 个")
    if args.dry_run:
        print("这是 dry-run，没有写入。去掉 --dry-run 才会真改。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
