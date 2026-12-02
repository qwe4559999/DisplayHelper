# -*- coding: utf-8 -*-
"""
startup_probe.py — 启动时验证采集链真的能取到帧

为什么需要它：
    DXGI 采集"能创建"和"能出帧"是两件事。之前 dxcam 的调用参数用错，
    相机创建成功、日志也写 use DXGI capture，但每一帧都是 None ——
    表现是"游戏明明开着，却一直提示未连接 / 正在启动鸣潮"。
    这个探针在启动时抓 3 帧，把结果打进汇总行，有问题一眼就能看到。
"""
from __future__ import annotations

__all__ = ["probe_capture"]


def probe_capture(frames: int = 3) -> tuple[bool, str]:
    """返回 (是否取到帧, 说明)。游戏没开时返回 (True, '游戏未启动')。"""
    try:
        import threading
        from types import SimpleNamespace

        import win32gui
    except Exception as exc:  # noqa: BLE001
        return True, f"跳过({exc})"

    try:
        hwnd = win32gui.FindWindow("UnrealWindow", None)
        if not hwnd:
            return True, "游戏未启动"

        left, top = win32gui.ClientToScreen(hwnd, (0, 0))
        _, _, width, height = win32gui.GetClientRect(hwnd)
        if width <= 0 or height <= 0:
            return True, "窗口不可见"

        from patch.capture_dxcam import DxcamCaptureMethod

        win = SimpleNamespace(hwnd=hwnd, x=left, y=top, width=width, height=height)
        cap = DxcamCaptureMethod(win)
        cap.exit_event = threading.Event()
        got = 0
        try:
            for _ in range(max(1, frames)):
                frame = cap.get_frame()
                if frame is not None and getattr(frame, "size", 0):
                    got += 1
        finally:
            cap.close()
        return got > 0, f"{got}/{frames}"
    except Exception as exc:  # noqa: BLE001
        return False, f"异常 {exc}"
