# -*- coding: utf-8 -*-
"""
hotkey.py — 全局紧急停止/暂停热键（只暂停，不反向启动）

前台输入模式下（SendInput / HID），脚本会接管鼠标和键盘，
用户需要一个随时能抢回控制权的全局急停键。
默认使用 Pause 键（VK_PAUSE=0x13），不会与 ok-script 原生 Start/Stop（F9~F12）冲突。
"""
from __future__ import annotations

import ctypes
import threading
import time
from ctypes import wintypes

__all__ = ["HOTKEY_VK", "resolve_vk", "trigger_emergency_stop", "install", "stop"]

HOTKEY_VK = {
    "PAUSE": 0x13,
    "BREAK": 0x13,
    "F9": 0x78,
    "F10": 0x79,
    "F11": 0x7A,
    "F12": 0x7B,
}

_HOTKEY_ID = 0x5348  # 'SH'
_WM_HOTKEY = 0x0312
_lock = threading.Lock()
_stop_event = threading.Event()
_thread: threading.Thread | None = None


def resolve_vk(name: str | None) -> int | None:
    key = str(name or "").strip().upper()
    if not key or key in ("DISABLED", "NONE", "OFF"):
        return None
    return HOTKEY_VK.get(key)


def _start_stop_collision(hotkey_name: str) -> bool:
    try:
        from ok import og

        basic = getattr(getattr(og, "executor", None), "basic_options", None)
        if basic is not None:
            existing = str(basic.get("Start/Stop") or "").strip().upper()
            return bool(existing and existing != "NONE" and existing == hotkey_name.strip().upper())
    except Exception:  # noqa: BLE001
        pass
    return False


def trigger_emergency_stop(on_stop=None) -> None:
    """只做安全停止：取消启动、暂停执行器、释放按住的键鼠、取消游戏置顶。"""
    if callable(on_stop):
        try:
            on_stop()
        except Exception:  # noqa: BLE001
            pass

    try:
        from ok import og

        app = getattr(og, "app", None)
        sc = getattr(app, "start_controller", None)
        if sc is not None and getattr(sc, "starting", False):
            sc.cancel_start()
        ex = getattr(og, "executor", None)
        if ex is not None and not getattr(ex, "paused", True):
            ex.pause()
    except Exception:  # noqa: BLE001
        pass

    try:
        from patch.input_hid import release_all

        release_all()
    except Exception:  # noqa: BLE001
        pass

    try:
        from patch.mask_identity import unpin_game_window

        unpin_game_window()
    except Exception:  # noqa: BLE001
        pass

    try:
        from ok.util.logger import Logger

        Logger.get_logger(__name__).warning("[hotkey] 紧急停止已触发：任务已暂停并释放键鼠")
    except Exception:  # noqa: BLE001
        pass


def stop() -> None:
    global _thread
    with _lock:
        _stop_event.set()
        _thread = None


def install(exit_event=None, settings: dict | None = None, on_stop=None) -> bool:
    """启动全局急停监听线程。返回是否成功启用。"""
    global _thread
    if settings is None:
        try:
            from patch import stealth_options

            settings = stealth_options.load()
        except Exception:  # noqa: BLE001
            settings = {}

    hotkey_name = str(settings.get("Emergency Stop Hotkey", "Pause") or "Pause").strip()
    vk = resolve_vk(hotkey_name)
    if vk is None:
        return False

    if _start_stop_collision(hotkey_name):
        try:
            from ok.util.logger import Logger

            Logger.get_logger(__name__).warning(
                f"[hotkey] 紧急停止热键 {hotkey_name} 与原生 Start/Stop 重合，建议改回 Pause"
            )
        except Exception:  # noqa: BLE001
            pass

    with _lock:
        if _thread is not None and _thread.is_alive():
            return True
        _stop_event.clear()

        def _watch() -> None:
            user32 = ctypes.windll.user32
            registered = False
            try:
                registered = bool(user32.RegisterHotKey(None, _HOTKEY_ID, 0, vk))
            except Exception:  # noqa: BLE001
                registered = False

            msg = wintypes.MSG()
            prev_down = False
            last_fire = 0.0
            try:
                while not _stop_event.is_set() and (exit_event is None or not exit_event.is_set()):
                    fired = False
                    if registered:
                        while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                            if msg.message == _WM_HOTKEY and msg.wParam == _HOTKEY_ID:
                                fired = True
                    else:
                        down = bool(user32.GetAsyncKeyState(vk) & 0x8000)
                        if down and not prev_down:
                            fired = True
                        prev_down = down

                    if fired:
                        now = time.monotonic()
                        if now - last_fire >= 0.35:
                            last_fire = now
                            trigger_emergency_stop(on_stop=on_stop)
                    time.sleep(0.06)
            finally:
                if registered:
                    try:
                        user32.UnregisterHotKey(None, _HOTKEY_ID)
                    except Exception:  # noqa: BLE001
                        pass

        _thread = threading.Thread(target=_watch, name="EmergencyHotkey", daemon=True)
        _thread.start()
        return True
