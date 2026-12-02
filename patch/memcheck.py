# -*- coding: utf-8 -*-
R"""
memcheck.py — 统计"进程里还活着的特征串"（扫 Python 对象图，不是原始内存）

    .\.venv\Scripts\python.exe patch\memcheck.py
    .\.venv\Scripts\python.exe -OO patch\memcheck.py     # 对比 -OO

统计范围：ok / src 两个包下所有已 import 模块的
    · 模块级字符串（含 list/dict 里的元素）
    · 函数与类的 code 常量（递归进嵌套 code）

注意：这只统计"还活着的对象"。被释放的堆页里可能仍残留字节，
      那层只能靠进程隔离（L3）解决，本机无法可靠清零。
"""
from __future__ import annotations

import os
import sys
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

NEEDLES = ("ok-wuthering-waves", "ok-script", "AutoCombatTask")


def _walk_code(code, out, seen):
    if id(code) in seen:
        return
    seen.add(id(code))
    for const in code.co_consts:
        if isinstance(const, str):
            out.append(const)
        elif isinstance(const, types.CodeType):
            _walk_code(const, out, seen)


def _strings_in(value, out, depth=0):
    if depth > 3:
        return
    if isinstance(value, str):
        out.append(value)
    elif isinstance(value, (list, tuple, set, frozenset)):
        for item in value:
            _strings_in(item, out, depth + 1)
    elif isinstance(value, dict):
        for key, item in value.items():
            _strings_in(key, out, depth + 1)
            _strings_in(item, out, depth + 1)


def collect():
    consts, globals_, class_attrs = [], [], []
    seen_codes = set()
    for name, mod in list(sys.modules.items()):
        if mod is None or not (name == "ok" or name.startswith(("ok.", "src."))):
            continue
        try:
            items = list(vars(mod).items())
        except Exception:  # noqa: BLE001
            continue
        for _attr, value in items:
            if isinstance(value, str):
                globals_.append(value)
            elif isinstance(value, (list, tuple, dict)):
                _strings_in(value, globals_)
            elif isinstance(value, (types.FunctionType, classmethod, staticmethod)):
                fn = getattr(value, "__func__", value)
                if isinstance(fn, types.FunctionType):
                    _walk_code(fn.__code__, consts, seen_codes)
            elif isinstance(value, type):
                for member in vars(value).values():
                    if isinstance(member, str):
                        class_attrs.append(member)
                    fn = getattr(member, "__func__", None)
                    if isinstance(fn, types.FunctionType):
                        _walk_code(fn.__code__, consts, seen_codes)
        # 模块自身的 exec code 已随执行结束释放，函数/类里的常量才是长期存活的
    return consts, globals_, class_attrs


def main() -> int:
    try:
        from config import config  # noqa: F401
    except Exception as exc:  # noqa: BLE001
        print("import config failed:", exc)

    for name in (
        "src.scene.WWScene",
        "src.task.AutoCombatTask",
        "src.task.BaseCombatTask",
        "src.task.DailyTask",
        "ok.ui.qt.MainWindow",
        "ok.device.DeviceManager",
        "ok.ui.qt.about.AboutTab",
    ):
        try:
            __import__(name)
        except Exception:  # noqa: BLE001
            pass

    consts, globals_, class_attrs = collect()
    mods = sum(1 for n in sys.modules if n == "ok" or n.startswith(("ok.", "src.")))

    print(f"Python optimize = {sys.flags.optimize} (-OO 时为 2)")
    print(f"已加载 ok/src 模块 {mods} 个；字符串 const={len(consts)} global={len(globals_)} class={len(class_attrs)}\n")

    total = 0
    for needle in NEEDLES:
        c = sum(1 for s in consts if needle in s)
        g = sum(1 for s in globals_ if needle in s)
        k = sum(1 for s in class_attrs if needle in s)
        total += c + g + k
        print(f"{needle:<22} const={c:<4} global={g:<4} class={k:<4}")
    print(f"\n合计存活特征串: {total}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
