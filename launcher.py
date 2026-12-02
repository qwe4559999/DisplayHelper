# -*- coding: utf-8 -*-
"""
launcher.py — 静默预检引导器 & 独立恢复控制台入口

用法：
    --start     默认静默预检 → 按配置临时关闭 ReShade → 拉起主程序 → 健康检查；
                不强制自动启动游戏（严格遵循「基本设置 -> 启动软件时自动启动游戏」）。
                仅在预检异常或主程序启动期早退时才弹出独立恢复窗口。
    --console   直接打开独立恢复/配置窗口（不自动退出）。
"""
from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

CREATE_NO_WINDOW = 0x08000000
DETACHED_PROCESS = 0x00000008
BOOT_LOG_PATH = os.path.join(ROOT, "logs", "stealth-boot.log")
HEALTH_GRACE_SEC = 2.4


def _is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:  # noqa: BLE001
        return False


def _relaunch_elevated(argv: list[str]) -> bool:
    """用 UAC 重新拉起自己并完整保留命令行参数（如 --start / --console）。"""
    try:
        script = os.path.abspath(__file__)
        params = subprocess.list2cmdline([script, *argv])
        rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", sys.executable, params, ROOT, 1)
        return int(rc) > 32
    except Exception:  # noqa: BLE001
        return False


def _read_boot_log_tail(max_lines: int = 80) -> str:
    try:
        with open(BOOT_LOG_PATH, "r", encoding="utf-8", errors="replace") as fp:
            lines = fp.read().splitlines()
        return "\n".join(lines[-max_lines:]).strip()
    except OSError:
        return ""


def _disable_reshade_auto() -> tuple[bool, str]:
    """以自动托管身份关闭 ReShade（记录 owned 状态，便于退出时只恢复本程序关闭的 DLL）。"""
    from patch import reshade

    try:
        return reshade.disable(auto=True)
    except TypeError:
        return reshade.disable()


def _restore_reshade_if_owned() -> None:
    """若预检刚关闭了 ReShade 但主程序未能拉起，立即按归属恢复。"""
    try:
        from patch import reshade

        fn = getattr(reshade, "restore_on_exit", None)
        if callable(fn):
            fn()
    except Exception:  # noqa: BLE001
        pass


def _preflight_check() -> tuple[bool, str]:
    """启动前预检：入口文件、可选 ReShade 清理、强制 HID 检查。"""
    entry = os.path.join(ROOT, "stealth_main.py")
    if not os.path.isfile(entry):
        return False, f"找不到主入口文件：{entry}"

    try:
        from patch import stealth_options

        settings = stealth_options.load()
    except Exception as exc:  # noqa: BLE001
        return False, f"加载运行配置失败：{exc}"

    if settings.get("Disable ReShade", True):
        try:
            from patch import reshade

            ok, msg = _disable_reshade_auto()
            if not ok and reshade.game_running():
                return False, f"ReShade 仍处于启用状态且游戏正在运行：{msg}"
        except Exception as exc:  # noqa: BLE001
            return False, f"ReShade 预检异常：{exc}"

    if settings.get("HID Input", True) and settings.get("Require HID Device", False):
        try:
            from patch.input_hid import HidDevice

            port = settings.get("HID Port", "AUTO")
            port_arg = None if port == "AUTO" else port
            probe_fn = getattr(HidDevice, "probe_status", None)
            if callable(probe_fn):
                info = probe_fn(port_arg)
                if not info.get("connected"):
                    return False, f"已开启强制 HID，但未检测到设备：{info.get('detail') or '无可用串口'}"
        except Exception as exc:  # noqa: BLE001
            return False, f"HID 预检异常：{exc}"

    return True, ""


def _spawn_main_silent() -> tuple[bool, str]:
    """静默拉起主程序并做启动期健康检查，避免盲目退出掩盖崩溃。"""
    os.makedirs(os.path.dirname(BOOT_LOG_PATH), exist_ok=True)
    env = dict(os.environ)
    # 绝不硬编码 OKWW_AUTOSTART=1，避免绕过用户的「启动软件时自动启动游戏」开关
    env.pop("OKWW_AUTOSTART", None)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONDONTWRITEBYTECODE"] = "1"

    try:
        with open(BOOT_LOG_PATH, "w", encoding="utf-8", errors="replace") as boot_log:
            proc = subprocess.Popen(
                [sys.executable, "-OO", "stealth_main.py"],
                cwd=ROOT,
                env=env,
                close_fds=True,
                stdin=subprocess.DEVNULL,
                stdout=boot_log,
                stderr=subprocess.STDOUT,
                creationflags=DETACHED_PROCESS | CREATE_NO_WINDOW,
            )
    except Exception as exc:  # noqa: BLE001
        _restore_reshade_if_owned()
        return False, f"无法启动主进程：{exc}"

    deadline = time.monotonic() + HEALTH_GRACE_SEC
    while time.monotonic() < deadline:
        rc = proc.poll()
        if rc is not None:
            _restore_reshade_if_owned()
            tail = _read_boot_log_tail()
            detail = f"主程序在启动阶段异常退出（exit={rc}）。"
            if tail:
                detail += "\n\n最近启动日志：\n" + tail
            return False, detail
        time.sleep(0.15)
    return True, ""


def main() -> int:
    argv = list(sys.argv[1:])
    if os.name == "nt" and not _is_admin() and "--no-elevate" not in argv:
        if _relaunch_elevated(argv):
            return 0

    force_console = "--console" in argv or "--repair" in argv
    auto_start = "--start" in argv and not force_console

    if auto_start:
        ok, notice = _preflight_check()
        if ok:
            started, err = _spawn_main_silent()
            if started:
                return 0
            from patch.console_host import standalone_main

            return standalone_main(auto_start=False, boot_error=err)

        from patch.console_host import standalone_main

        return standalone_main(auto_start=False, preflight_notice=notice)

    from patch.console_host import standalone_main

    return standalone_main(auto_start=False)


if __name__ == "__main__":
    raise SystemExit(main())
