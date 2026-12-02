# -*- coding: utf-8 -*-
R"""
audit.py — 自查：现在这台机器上还剩下哪些可被扫到的痕迹

只读，不改任何东西。跑法：

    .\.venv\Scripts\python.exe patch\audit.py
    或者双击 审计.bat

输出分三块：
    [进程]   正在跑的 OK-WW 进程 / 命令行 / 窗口标题
    [磁盘]   安装路径、日志名、临时文件、快捷方式、任务计划根目录
    [内存]   会出现在 Python 堆里的特征串（只报告存在性，不扫描进程）
"""
from __future__ import annotations

import glob
import json
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
RESULTS = []
IDENTITY_PATH = os.path.join(ROOT, "configs", "identity.json")


def add(area: str, item: str, value: str, level: str, advice: str = "") -> None:
    RESULTS.append((area, item, value, level, advice))


def effective_identity() -> dict:
    """运行时真正生效的身份（patch 改写后的值），不是 config.py 里的静态值。"""
    try:
        with open(IDENTITY_PATH, encoding="utf-8") as fp:
            data = json.load(fp)
        if isinstance(data, dict) and data.get("title") and data.get("tag"):
            return data
    except (OSError, ValueError):
        pass
    return {}


def check_process() -> None:
    title = effective_identity().get("title") or "（未生成，首次启动后才有）"
    add("进程", "窗口标题（生效值）", title, "低", "由 configs/identity.json 决定，已持久化")

    try:
        import psutil
    except Exception:  # noqa: BLE001
        return

    running = []
    for proc in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            cmd = " ".join(proc.info["cmdline"] or [])
        except (psutil.AccessDenied, psutil.NoSuchProcess):
            continue
        if ("main.py" in cmd or "launcher.py" in cmd) and "audit.py" not in cmd:
            running.append((proc.info["pid"], proc.info["name"], cmd))

    if running:
        for pid, name, cmd in running:
            add("进程", f"运行中的实例 pid={pid}", f"{name}: {cmd}", "中",
                "命令行里的脚本文件名和目录路径是可见的")
    else:
        add("进程", "运行中的实例", "没有（当前只有审计进程）", "—", "")

    # 真实检查顶层窗口类名/标题里是否暴露 ok-script / OK-WW
    try:
        import win32gui

        exposed = []

        def _enum_cb(hwnd, _param):
            try:
                cname = win32gui.GetClassName(hwnd) or ""
                wtitle = win32gui.GetWindowText(hwnd) or ""
            except Exception:  # noqa: BLE001
                return True
            if "ok-script" in cname.lower() or "ok-ww" in wtitle.lower():
                exposed.append(f"{cname}:{wtitle}")
            return True

        win32gui.EnumWindows(_enum_cb, None)
        add("进程", "暴露窗口类名/标题", "、".join(exposed) if exposed else "无",
            "高" if exposed else "低", "应确保 Win32GdiOverlay 类名与窗口标题均已伪装")
    except Exception:  # noqa: BLE001
        pass

    add("进程", "审计进程", sys.executable, "低", "审计本身不留痕")


def _grep_own_files(needle: str) -> bool:
    """粗略判断特征串是否出现在本项目源码里（不读内存）。"""
    exts = (".py", ".json", ".txt", ".yml", ".md")
    for base, dirs, files in os.walk(ROOT):
        dirs[:] = [d for d in dirs if d not in (".venv", "__pycache__", "assets", "ok_templates", "logs")]
        for name in files:
            if not name.endswith(exts):
                continue
            try:
                with open(os.path.join(base, name), "r", encoding="utf-8", errors="ignore") as fp:
                    if needle in fp.read():
                        return True
            except OSError:
                continue
    return False


def check_memory() -> None:
    """扫 Python 对象图（不是原始内存），统计还活着的特征串。"""
    try:
        from patch.memcheck import NEEDLES, collect

        # 先按真实启动流程打一遍补丁，否则量到的是"没打过补丁"的 config
        try:
            from config import config as app_config
            from patch.mask_identity import early

            early(app_config, {})
        except Exception:  # noqa: BLE001
            pass

        for name in ("src.scene.WWScene", "src.task.AutoCombatTask", "ok.ui.qt.MainWindow"):
            try:
                __import__(name)
            except Exception:  # noqa: BLE001
                pass
        consts, globals_, class_attrs = collect()
        hits, total = [], 0
        for needle in NEEDLES:
            n = (sum(1 for s in consts if needle in s)
                 + sum(1 for s in globals_ if needle in s)
                 + sum(1 for s in class_attrs if needle in s))
            total += n
            if n:
                hits.append(f"{needle}×{n}")
        level = "高" if total > 10 else ("中" if total else "低")
        add("内存", "存活的特征串", "、".join(hits) if hits else "无", level,
            "已用 scrub_strings.py 降噪；剩下的多是模块/类名，要清零只能重命名整个工程")
    except Exception as exc:  # noqa: BLE001
        add("内存", "存活的特征串", f"扫描失败: {exc!r}", "—", "")


def check_disk() -> None:
    folder = os.path.basename(ROOT)
    add("磁盘", "安装目录", f"{ROOT}  (文件夹名 {folder})", "中" if "ok" in folder.lower() else "低",
        "改目录名能去掉一层指纹，但要同步改快捷方式/脚本")

    tag = effective_identity().get("tag")
    log_dir = os.path.join(ROOT, "logs")
    leaked_logs = sorted(glob.glob(os.path.join(log_dir, "ok-script*.log"))
                         + glob.glob(os.path.join(log_dir, "ok-ww*.log")))
    if leaked_logs:
        names = [os.path.basename(p) for p in leaked_logs[:4]]
        more = f" 等共 {len(leaked_logs)} 个" if len(leaked_logs) > 4 else ""
        add("磁盘", "日志文件", f"存在未伪装日志: {', '.join(names)}{more}", "高",
            "ok-script 升级可能绕过了日志名替换，需清理旧日志并确认 mask_identity.early() 的 logger 钩子生效")
    elif tag:
        add("磁盘", "日志文件", f"logs/{tag}.log", "低", "已按身份持久化且无 ok-script/ok-ww 残留")
    else:
        add("磁盘", "日志文件", "logs/ok-ww.log（首次启动后才会改名）", "中", "")

    leftovers = glob.glob(os.path.join(tempfile.gettempdir(), "ok-script-*"))
    add("磁盘", "%TEMP% 残留", f"{len(leftovers)} 个", "高" if leftovers else "低",
        "有残留说明还有旧版本在跑，或互斥体补丁没生效")

    desktop = os.path.join(os.path.expanduser("~"), "Desktop")
    start_menu = os.path.join(os.environ.get("APPDATA", ""), r"Microsoft\Windows\Start Menu\Programs")
    lnks = []
    for folder_path in (desktop, start_menu):
        for name in ("ok-ww.lnk", "OK-WW.lnk"):
            path = os.path.join(folder_path, name)
            if os.path.exists(path):
                lnks.append(path)
    add("磁盘", "桌面/开始菜单快捷方式", "、".join(lnks) if lnks else "无", "高" if lnks else "低",
        ".lnk 会把安装路径和管理员权限写进文件")

    title = effective_identity().get("title")
    if title:
        exists = _task_folder_exists(title)
        add("磁盘", "任务计划根目录", f"\\{title}  {'存在' if exists else '不存在'}", "低",
            "ok-script 拿窗口标题当任务计划根名")


def _task_folder_exists(name: str) -> bool:
    try:
        import win32com.client

        service = win32com.client.Dispatch("Schedule.Service")
        service.Connect()
        service.GetFolder("\\" + name)
        return True
    except Exception:  # noqa: BLE001
        return False


def check_runtime() -> None:
    cfg_path = os.path.join(ROOT, "configs", "Stealth.json")
    stealth = {}
    try:
        with open(cfg_path, encoding="utf-8") as fp:
            stealth = json.load(fp)
    except (OSError, ValueError):
        pass

    method = stealth.get("Capture Method", "DXGI")
    effective = method
    note = "DXGI 才代表不对游戏窗口建 WGC 会话"
    try:
        from patch.capture_dxcam import color_probe

        sane, diff, _detail = color_probe()
        if method == "DXGI" and not sane:
            effective = "DesktopBitBlt"
            note = f"HDR 检测到色差 {diff:.1f}，运行时会切到 DesktopBitBlt（GDI 桌面抓取）"
        elif method == "DXGI":
            note = "SDR，DXGI 可用"
    except Exception:  # noqa: BLE001
        pass
    add("运行", "采集方式", effective if effective == method else f"{method} → {effective}",
        "低", note)

    add("运行", "HID 配置",
        f"{stealth.get('HID Port', 'AUTO')} / require={stealth.get('Require HID Device', False)}",
        "低", "")

    try:
        import dxcam  # noqa: F401

        add("运行", "dxcam", "已安装", "低", "")
    except Exception:  # noqa: BLE001
        add("运行", "dxcam", "未安装", "中", "采集会退回 WGC")


def check_side_effects() -> None:
    try:
        raw = subprocess.run(["powercfg", "/requests"], capture_output=True, timeout=8).stdout
        output = raw.decode("oem", errors="replace")
        hits = [line.strip() for line in output.splitlines()
                if "okww" in line.lower() or "python" in line.lower()]
        add("系统", "电源请求", "、".join(hits) if hits else "无", "高" if hits else "低",
            "有说明 prevent_sleeping 补丁没生效")
    except Exception:  # noqa: BLE001
        add("系统", "电源请求", "查询失败（需要管理员）", "—", "")


def main() -> int:
    check_process()
    check_memory()
    check_disk()
    check_runtime()
    check_side_effects()

    print(f"审计根目录: {ROOT}\n")
    w_area = max(len(r[0]) for r in RESULTS) + 2
    w_item = max(len(r[1]) for r in RESULTS) + 2
    w_val = min(56, max(len(r[2]) for r in RESULTS) + 2)
    print(f"{'区域'.ljust(w_area)}{'项目'.ljust(w_item)}{'现状'.ljust(w_val)}风险")
    print("-" * (w_area + w_item + w_val + 6))
    for area, item, value, level, _ in RESULTS:
        shown = value if len(value) <= w_val - 2 else value[: w_val - 5] + "..."
        print(f"{area.ljust(w_area)}{item.ljust(w_item)}{shown.ljust(w_val)}{level}")

    advice = [(i, a) for _, i, v, lv, a in RESULTS if a and lv in ("高", "中")]
    if advice:
        print("\n建议：")
        for item, text in advice:
            print(f"  · {item}: {text}")

    high = sum(1 for *_, lv, _a in RESULTS if lv == "高")
    print(f"\n高风险项: {high} / {len(RESULTS)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

