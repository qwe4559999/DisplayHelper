# -*- coding: utf-8 -*-
"""
capture_dxcam.py — DXGI 桌面复制采集 + 捕获链容错

两个问题一起解决：

1. ok-script 自带的 `DesktopDuplicationCaptureMethod` 依赖 `d3dshot`，
   而 d3dshot 在 Python 3.13 上装不上（构建失败）。
   这里用 `dxcam`（同样是 D3D11 Desktop Duplication，纯 ctypes 实现）替代：
   只复制显示器，**不对游戏窗口建 WGC 捕获会话**。

2. `ok/device/capture_methods/update.py:57` 的 `update_capture_method` 用一个
   大 try 包住整个循环：只要第一个方法抛异常（比如 DXGI 缺 d3dshot），
   后面的 WGC / BitBlt 全都不会尝试，直接返回 None，界面显示
   "cant find a usable windows capture"。

   这里重写成逐个方法 try，失败就 `continue`，保证回退链真的能回退。

用法：`mask_identity.apply()` 已经调用 `install()`，不需要单独接。
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import threading
import time

from ok.device.capture_methods.base import BaseWindowsCaptureMethod

__all__ = ["DxcamCaptureMethod", "DesktopBitBltCaptureMethod", "get_capture_status", "install"]

_capture_status = {
    "configured": "DXGI",
    "effective": "DXGI",
    "hdr_fallback": False,
    "reason": "",
    "absdiff": 0.0,
}


def get_capture_status() -> dict:
    """返回当前采集模式与 HDR 自动回退原因，供 UI 展示和状态同步。"""
    return dict(_capture_status)


def _logger():
    from ok.util.logger import Logger

    return Logger.get_logger("capture_dxcam")


def _ctypes_windows_hdr_enabled(hwnd: int = 0) -> tuple[bool, str]:
    """独立 ctypes 回退：通过 QueryDisplayConfig 查询显示器高级色彩/HDR 状态。"""
    import sys

    if sys.platform != "win32":
        return False, "not Windows"

    class _LUID(ctypes.Structure):
        _fields_ = [("LowPart", wintypes.DWORD), ("HighPart", wintypes.LONG)]

    class _RATIONAL(ctypes.Structure):
        _fields_ = [("Numerator", ctypes.c_uint32), ("Denominator", ctypes.c_uint32)]

    class _2DREGION(ctypes.Structure):
        _fields_ = [("cx", ctypes.c_uint32), ("cy", ctypes.c_uint32)]

    class _SIGNAL(ctypes.Structure):
        _fields_ = [
            ("pixelRate", ctypes.c_uint64),
            ("hSyncFreq", _RATIONAL),
            ("vSyncFreq", _RATIONAL),
            ("activeSize", _2DREGION),
            ("totalSize", _2DREGION),
            ("videoStandard", ctypes.c_uint32),
            ("scanLineOrdering", ctypes.c_uint32),
        ]

    class _SOURCE_MODE(ctypes.Structure):
        _fields_ = [
            ("width", ctypes.c_uint32),
            ("height", ctypes.c_uint32),
            ("pixelFormat", ctypes.c_uint32),
            ("x", wintypes.LONG),
            ("y", wintypes.LONG),
        ]

    class _MODE_UNION(ctypes.Union):
        _fields_ = [("targetMode", _SIGNAL), ("sourceMode", _SOURCE_MODE)]

    class _MODE_INFO(ctypes.Structure):
        _fields_ = [("infoType", ctypes.c_uint32), ("id", ctypes.c_uint32), ("adapterId", _LUID), ("u", _MODE_UNION)]

    class _PATH_SOURCE(ctypes.Structure):
        _fields_ = [
            ("adapterId", _LUID),
            ("id", ctypes.c_uint32),
            ("modeInfoIdx", ctypes.c_uint32),
            ("statusFlags", ctypes.c_uint32),
        ]

    class _PATH_TARGET(ctypes.Structure):
        _fields_ = [
            ("adapterId", _LUID),
            ("id", ctypes.c_uint32),
            ("modeInfoIdx", ctypes.c_uint32),
            ("outputTechnology", ctypes.c_uint32),
            ("rotation", ctypes.c_uint32),
            ("scaling", ctypes.c_uint32),
            ("refreshRate", _RATIONAL),
            ("scanLineOrdering", ctypes.c_uint32),
            ("targetAvailable", wintypes.BOOL),
            ("statusFlags", ctypes.c_uint32),
        ]

    class _PATH_INFO(ctypes.Structure):
        _fields_ = [("sourceInfo", _PATH_SOURCE), ("targetInfo", _PATH_TARGET), ("flags", ctypes.c_uint32)]

    class _DEV_HDR(ctypes.Structure):
        _fields_ = [
            ("type", ctypes.c_uint32),
            ("size", ctypes.c_uint32),
            ("adapterId", _LUID),
            ("id", ctypes.c_uint32),
        ]

    class _SRC_NAME(ctypes.Structure):
        _fields_ = [("header", _DEV_HDR), ("viewGdiDeviceName", ctypes.c_wchar * 32)]

    class _ADV_COLOR(ctypes.Structure):
        _fields_ = [
            ("header", _DEV_HDR),
            ("value", ctypes.c_uint32),
            ("colorEncoding", ctypes.c_uint32),
            ("bitsPerColorChannel", ctypes.c_uint32),
        ]

    class _MONINFO(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("rcMonitor", wintypes.RECT),
            ("rcWork", wintypes.RECT),
            ("dwFlags", wintypes.DWORD),
            ("szDevice", ctypes.c_wchar * 32),
        ]

    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        target_dev = ""
        if hwnd:
            mon = user32.MonitorFromWindow(wintypes.HWND(hwnd), 2)
            if mon:
                mi = _MONINFO()
                mi.cbSize = ctypes.sizeof(_MONINFO)
                if user32.GetMonitorInfoW(mon, ctypes.byref(mi)):
                    target_dev = (mi.szDevice or "").lower()

        p_cnt = ctypes.c_uint32(0)
        m_cnt = ctypes.c_uint32(0)
        if user32.GetDisplayConfigBufferSizes(2, ctypes.byref(p_cnt), ctypes.byref(m_cnt)) != 0:
            return False, "GetDisplayConfigBufferSizes failed"
        paths = (_PATH_INFO * p_cnt.value)()
        modes = (_MODE_INFO * m_cnt.value)()
        if user32.QueryDisplayConfig(2, ctypes.byref(p_cnt), paths, ctypes.byref(m_cnt), modes, None) != 0:
            return False, "QueryDisplayConfig failed"

        enabled_details = []
        for idx in range(p_cnt.value):
            p = paths[idx]
            sname = ""
            sn = _SRC_NAME()
            sn.header.type = 1
            sn.header.size = ctypes.sizeof(_SRC_NAME)
            sn.header.adapterId = p.sourceInfo.adapterId
            sn.header.id = p.sourceInfo.id
            if user32.DisplayConfigGetDeviceInfo(ctypes.byref(sn)) == 0:
                sname = sn.viewGdiDeviceName or ""
            if target_dev and sname.lower() != target_dev:
                continue

            ac = _ADV_COLOR()
            ac.header.type = 9
            ac.header.size = ctypes.sizeof(_ADV_COLOR)
            ac.header.adapterId = p.targetInfo.adapterId
            ac.header.id = p.targetInfo.id
            if user32.DisplayConfigGetDeviceInfo(ctypes.byref(ac)) == 0 and (ac.value & 0x2):
                enabled_details.append(f"{sname or p.targetInfo.id}: enabled=True, bits={ac.bitsPerColorChannel}")

        if enabled_details:
            return True, "; ".join(enabled_details)
        return False, "HDR disabled"
    except Exception as exc:  # noqa: BLE001
        return False, f"ctypes hdr check failed: {exc}"


def _windows_hdr_enabled(hwnd: int = 0) -> tuple[bool, str]:
    """查询 Windows DisplayConfig 是否开启 HDR，不受桌面静态/黑屏/无帧影响。"""
    try:
        from ok.util import gpu_driver_settings as gds

        fn = getattr(gds, "_windows_hdr_enabled_state", None)
        if callable(fn):
            enabled, detail = fn(hwnd or None)
            return bool(enabled), str(detail or "")
    except Exception:  # noqa: BLE001
        pass
    return _ctypes_windows_hdr_enabled(hwnd)


# dxcam 0.3.0 里同一个 output 的 DuplicatorManager 是共享的：
# **任何**一个 DXCamera.release() 都会把这块屏幕的复制会话拆掉，
# 之后所有相机 grab 一律抛 "has been released" / 返回 None。
# 所以我们全程不 release，只复用同一个相机实例。
_SHARED_CAMERAS: dict[int, object] = {}


def shared_camera(output_idx: int = 0):
    cam = _SHARED_CAMERAS.get(output_idx)
    if cam is None:
        import dxcam

        cam = dxcam.create(output_idx=output_idx, output_color="BGR")
        _SHARED_CAMERAS[output_idx] = cam
    return cam


class DxcamCaptureMethod(BaseWindowsCaptureMethod):
    """显示器级桌面复制。只用 hwnd 算区域，不对窗口建捕获会话。"""

    name = "Desktop Duplication (dxcam)"
    short_description = "display-level capture, no WGC session on the game window"
    description = (
        "\nDirect3D Desktop Duplication via dxcam."
        "\nCaptures the monitor region where the game window sits,"
        "\nso no Windows.Graphics.Capture session is attached to the game."
    )

    def __init__(self, hwnd_window):
        super().__init__(hwnd_window)
        import dxcam

        self._dxcam = dxcam
        # D3D11 的 immediate context 不是线程安全的：ok-script 会在 A 线程建采集、
        # 在 B 线程取帧（start_controller / TaskExecutor 各一个线程）。
        # 相机按线程区分，否则 grab 会静默返回 None。
        self._cameras = {}
        self._gdi = None
        self._fallback_warned = 0.0
        self._hdr_warned = 0.0
        self._hdr_checked_ts = 0.0
        self._hdr_checked_hwnd = -1
        self._hdr_active = False
        # 多个消费者（主循环 + echo-score 插件的评分循环）会同时调 get_frame()。
        # DXCamera 不是并发安全的，两边抢同一帧会让主循环拿到 None / 旧帧，
        # 表现为"选敌失败""一直点同一个按钮"。加锁 + 12ms 帧缓存：
        # 同一时刻只有一个人真正 grab，其余人直接复用刚抓到的那一帧。
        self._frame_lock = threading.RLock()
        self._cached_frame = None
        self._cached_ts = 0.0
        self._cache_ttl = 0.012

    # ---- 内部 ----
    def _camera(self, index: int):
        import threading

        key = (index, threading.get_ident())
        cam = self._cameras.get(key)
        if cam is None:
            for old_key, _old in list(self._cameras.items()):
                if old_key[1] != key[1]:
                    # 不 release：release 会拆掉整个 output 的复制会话
                    self._cameras.pop(old_key, None)
            cam = self._dxcam.create(output_idx=index, output_color="BGR")
            self._cameras[key] = cam
        return cam

    def _gdi_method(self):
        if self._gdi is None:
            self._gdi = DesktopBitBltCaptureMethod(self.hwnd_window)
        return self._gdi

    def _drop_camera(self, index: int) -> None:
        """丢弃当前线程的相机引用。不 release —— 会把共享会话拆掉。"""
        import threading

        self._cameras.pop((index, threading.get_ident()), None)

    def _grab(self, cam, region):
        try:
            frame = cam.grab(region=region)
            self._last_grab_exc = None
        except Exception as exc:  # noqa: BLE001 - 区域越界或 duplicator 失效
            self._last_grab_exc = exc
            return None
        return frame if (frame is not None and getattr(frame, "size", 0)) else None

    def _warn_fallback(self, why: str) -> None:
        now = time.time()
        if now - self._fallback_warned > 30:
            self._fallback_warned = now
            try:
                _logger().warning(f"DXGI 取不到帧（{why}），临时改用 GDI 抓屏")
            except Exception:  # noqa: BLE001
                pass

    def _region(self):
        win = self.hwnd_window
        if win is None:
            return None
        left = int(getattr(win, "x", 0)) + int(getattr(win, "real_x_offset", 0) or 0)
        top = int(getattr(win, "y", 0)) + int(getattr(win, "real_y_offset", 0) or 0)
        width = int(getattr(win, "real_width", 0) or getattr(win, "width", 0))
        height = int(getattr(win, "real_height", 0) or getattr(win, "height", 0))
        if width <= 0 or height <= 0:
            return None
        return left, top, left + width, top + height

    def _pick_output(self, region) -> int:
        cx = (region[0] + region[2]) // 2
        cy = (region[1] + region[3]) // 2
        try:
            import win32api

            rects = [win32api.GetMonitorInfo(m[0])["Monitor"] for m in win32api.EnumDisplayMonitors()]
            rects.sort(key=lambda r: (r[0], r[1]))
            for i, (left, top, right, bottom) in enumerate(rects):
                if left <= cx < right and top <= cy < bottom:
                    return i
        except Exception:  # noqa: BLE001 - 失败就用主屏
            pass
        return 0

    # ---- 对外 ----
    def _hdr_guard_enabled(self, hwnd: int) -> bool:
        now = time.monotonic()
        if self._hdr_checked_hwnd != hwnd or (now - self._hdr_checked_ts) >= 5.0:
            hdr_on, detail = _windows_hdr_enabled(hwnd)
            self._hdr_checked_hwnd = hwnd
            self._hdr_checked_ts = now
            self._hdr_active = bool(hdr_on)
            if hdr_on and (now - self._hdr_warned) > 30.0:
                self._hdr_warned = now
                try:
                    _logger().warning(
                        f"运行时检测到 Windows HDR 已开启（{detail}），DXGI 自动改用 GDI 抓屏"
                    )
                except Exception:  # noqa: BLE001
                    pass
        return self._hdr_active

    def _grab_raw_once(self, region):
        output_idx = self._pick_output(region)
        cam = self._camera(output_idx)

        # dxcam 在静态画面（DWM 未提交新帧）时正常返回 None，不要因此销毁重建相机；
        # 仅在抛出异常（duplicator 丢失）时才重建相机。
        self._last_grab_exc = None
        for _ in range(2):
            frame = self._grab(cam, region)
            if frame is not None:
                return frame
            if self._last_grab_exc is not None:
                break
            time.sleep(0.005)

        if self._last_grab_exc is not None:
            self._drop_camera(output_idx)
            cam = self._camera(output_idx)
            for _ in range(2):
                frame = self._grab(cam, region)
                if frame is not None:
                    return frame
                time.sleep(0.008)

            # 退路一：整屏抓再裁，避免多屏坐标把 grab 搞挂
            full = None
            for _ in range(2):
                try:
                    full = cam.grab()
                except Exception:  # noqa: BLE001
                    full = None
                if full is not None:
                    break
                time.sleep(0.008)
            if full is not None:
                left, top, right, bottom = region
                h, w = full.shape[:2]
                left, top = max(0, min(left, w - 1)), max(0, min(top, h - 1))
                right, bottom = max(left + 1, min(right, w)), max(top + 1, min(bottom, h))
                cropped = full[top:bottom, left:right]
                if cropped is not None and getattr(cropped, "size", 0):
                    return cropped
        return None

    def do_get_frame(self):
        now = time.time()
        with self._frame_lock:
            if self._cached_frame is not None and now - self._cached_ts < self._cache_ttl:
                return self._cached_frame.copy()
            frame = self._do_get_frame_once()
            if frame is not None:
                self._cached_frame, self._cached_ts = frame.copy(), time.time()
                return frame
            return None

    def _do_get_frame_once(self):
        win = self.hwnd_window
        if win is None or not win.hwnd:
            return None
        region = self._region()
        if region is None:
            return None

        if self._hdr_guard_enabled(int(getattr(win, "hwnd", 0) or 0)):
            try:
                return self._gdi_method().do_get_frame()
            except Exception:  # noqa: BLE001
                return None

        raw = self._grab_raw_once(region)
        if raw is not None:
            return raw

        # 退路二：GDI 抓屏（静态界面或 DXGI 暂未出新帧时直接用 GDI 补位）
        if self._last_grab_exc is not None:
            self._warn_fallback("DXGI 异常")
        try:
            return self._gdi_method().do_get_frame()
        except Exception:  # noqa: BLE001
            return None

    def close(self):
        # 只丢引用，不 release：dxcam 的 DuplicatorManager 是整块屏幕共享的，
        # release 一次会让会话失效，连带把 ok-ww 正在用的相机打死。
        with self._frame_lock:
            self._cameras.clear()
            self._cached_frame = None
            if self._gdi is not None:
                try:
                    self._gdi.close()
                except Exception:  # noqa: BLE001
                    pass
                self._gdi = None


class DesktopBitBltCaptureMethod(BaseWindowsCaptureMethod):
    """屏幕级 GDI BitBlt：从桌面 DC 抓窗口所在的那块矩形。

    为什么需要它：显示器开 HDR 时，Desktop Duplication 拿到的是 HDR 缓冲
    （SDR 白点被抬到 ~2.5 倍），dxcam 直接除 255 会整片偏色、模板全废。
    而 GDI 这条路拿到的是 Windows 已经 tone-map 好的 SDR 像素 —— 和
    PIL ImageGrab 同一条路，颜色天然和模板一致。

    和 WGC 的区别：不创建任何 DWM 捕获会话，也不碰游戏窗口句柄，
    只按屏幕坐标读一块像素 —— 截图/录屏工具都是这么干的。
    """

    name = "Desktop BitBlt (SDR)"
    short_description = "screen-level GDI capture, SDR colors, no capture session"
    description = (
        "\nBitBlt from the desktop DC over the game window rectangle."
        "\nReturns tone-mapped SDR pixels, so it stays correct with HDR enabled."
        "\nNo Windows.Graphics.Capture session is created."
    )

    def __init__(self, hwnd_window):
        super().__init__(hwnd_window)
        from ok.device.capture_methods.bitblt_utils import BitBltCtxDummy

        self._ctx = BitBltCtxDummy()
        # GDI 的 ctx（DC + 位图）是共享对象，主循环和 echo-score 插件的评分线程会同时
        # 调 get_frame()。并发 SelectObject 会直接打崩 ctx，报
        # "Select bitmap object failed" / "'NoneType' object has no attribute 'GetBitmapBits'"。
        # 加锁 + 帧缓存，和 DXGI 那条路一致。
        self._frame_lock = threading.RLock()
        self._cached_frame = None
        self._cached_ts = 0.0
        self._cache_ttl = 0.012

    def do_get_frame(self):
        now = time.time()
        with self._frame_lock:
            if self._cached_frame is not None and now - self._cached_ts < self._cache_ttl:
                return self._cached_frame.copy()
            frame = self._do_get_frame_once()
            if frame is not None:
                self._cached_frame, self._cached_ts = frame.copy(), time.time()
                return frame
            return None

    def _do_get_frame_once(self):
        win = self.hwnd_window
        if win is None or not getattr(win, "hwnd", 0):
            return None
        width = int(getattr(win, "real_width", 0) or getattr(win, "width", 0))
        height = int(getattr(win, "real_height", 0) or getattr(win, "height", 0))
        if width <= 0 or height <= 0:
            return None
        x = int(getattr(win, "x", 0)) + int(getattr(win, "real_x_offset", 0) or 0)
        y = int(getattr(win, "y", 0)) + int(getattr(win, "real_y_offset", 0) or 0)

        from ok.device.capture_methods.bitblt_utils import capture_desktop_by_bitblt

        return capture_desktop_by_bitblt(self._ctx, width, height, x, y)

    def close(self):
        with self._frame_lock:
            self._cached_frame = None
            try:
                from ok.device.capture_methods.bitblt_utils import clean_up_desktop_bitblt

                clean_up_desktop_bitblt(self._ctx)
            except Exception:  # noqa: BLE001
                pass


# --------------------------------------------------------------------------
# 用真实窗口校验 DXGI 颜色（HDR 机器上 dxcam 拿到的是 HDR 缓冲）
# --------------------------------------------------------------------------
_color_cache = {"key": None, "ok": True, "ts": 0.0}


def window_color_ok(method, hwnd_window, threshold: float = 12.0, ttl: float = 30.0) -> bool:
    """拿一帧原始 DXGI（绝不用 GDI 兜底帧）和同区域 GDI 对比，并优先校验 OS HDR 状态。"""
    import time

    if hwnd_window is None or not getattr(hwnd_window, "hwnd", 0):
        return True

    hwnd_val = int(getattr(hwnd_window, "hwnd", 0) or 0)
    hdr_on, hdr_detail = _windows_hdr_enabled(hwnd_val)
    if hdr_on:
        _logger().warning(f"检测到 Windows HDR 已开启（{hdr_detail}），跳过 DXGI")
        _color_cache.update(
            key=(hwnd_val, int(getattr(hwnd_window, "width", 0)), int(getattr(hwnd_window, "height", 0))),
            ok=False,
            ts=time.time(),
        )
        return False

    key = (hwnd_val, int(getattr(hwnd_window, "width", 0)), int(getattr(hwnd_window, "height", 0)))
    now = time.time()
    if _color_cache["key"] == key and now - _color_cache["ts"] < ttl:
        return _color_cache["ok"]

    try:
        import numpy as np
        from PIL import ImageGrab

        region = method._region() if hasattr(method, "_region") else None
        if hasattr(method, "_grab_raw_once") and region is not None:
            frame = method._grab_raw_once(region)
        else:
            frame = method.do_get_frame()

        # 原始 DXGI 未吐出帧时不要把 None 或 GDI 兜底帧误缓存为 ok=True
        if frame is None:
            return True

        if region is not None:
            left, top, right, bottom = region
        else:
            left = int(getattr(hwnd_window, "x", 0))
            top = int(getattr(hwnd_window, "y", 0))
            right = left + int(getattr(hwnd_window, "width", 0))
            bottom = top + int(getattr(hwnd_window, "height", 0))
        ref = np.array(ImageGrab.grab(bbox=(left, top, right, bottom), all_screens=True))[:, :, ::-1].astype(np.int16)
        got = frame[:, :, :3].astype(np.int16)
        h = min(got.shape[0], ref.shape[0])
        w = min(got.shape[1], ref.shape[1])
        ok = True
        if h > 20 and w > 20:
            diff = float(np.abs(got[:h:4, :w:4] - ref[:h:4, :w:4]).mean())
            ok = diff <= threshold
            if not ok:
                _logger().warning(
                    f"DXGI 帧与 GDI 相差 {diff:.1f}（HDR/色彩管理），跳过 DXGI")
        _color_cache.update(key=key, ok=ok, ts=now)
        return ok
    except Exception as exc:  # noqa: BLE001
        _logger().debug(f"window_color_ok skipped: {exc}")
        return True

# --------------------------------------------------------------------------
# 容错的 update_capture_method
# --------------------------------------------------------------------------
def _canonical_method(capture_obj) -> str | None:
    if capture_obj is None:
        return None
    name = type(capture_obj).__name__
    if name in ("DxcamCaptureMethod", "DesktopDuplicationCaptureMethod"):
        return "DXGI"
    if name == "DesktopBitBltCaptureMethod":
        return "DesktopBitBlt"
    if name == "WindowsGraphicsCaptureMethod":
        return "WGC"
    if name == "WindowsGraphicsCaptureHDRMethod":
        return "WGC_HDR"
    if name == "BitBltCaptureMethod":
        return "BitBlt_RenderFull"
    if name == "ForegroundBitBltCaptureMethod":
        return "ForegroundBitBlt"
    return None


def _sync_devices_capture(method_name: str) -> None:
    """将生效的采集方式同步到 DeviceManager.config，避免 ConnectionPopover 显示陈旧值。"""
    if not method_name:
        return
    try:
        from ok import og

        dm = getattr(og, "device_manager", None)
        if dm is None:
            return
        preferred = dm.get_preferred_device()
        if preferred is not None and preferred.get("device") != "windows":
            return
        if dm.config.get("capture") != method_name:
            dm.config["capture"] = method_name
    except Exception:  # noqa: BLE001
        pass


def _make_update(capture_cls, bitblt_cls=None):
    def update_capture_method(config, capture_method, hwnd, exit_event=None, selected_method=None):
        from ok.device.capture_methods import update as U

        preferences = list(config.get("capture_method") or [])
        if selected_method and selected_method in preferences:
            preferences = [selected_method] + [m for m in preferences if m != selected_method]

        logger = _logger()
        chosen = None
        for method_name in preferences:
            try:
                if method_name == "WGC":
                    if m := U.get_win_graphics_capture(capture_method, hwnd, exit_event):
                        logger.info("use WGC capture")
                        chosen = m
                        break
                elif method_name == "WGC_HDR":
                    if m := U.get_win_graphics_capture(capture_method, hwnd, exit_event, hdr=True):
                        logger.info("use WGC_HDR capture")
                        chosen = m
                        break
                elif method_name in ("BitBlt", "BitBlt_RenderFull"):
                    U.bitblt.render_full = method_name == "BitBlt_RenderFull"
                    logger.info(f"use {method_name} capture render_full: {U.bitblt.render_full}")
                    if m := U.get_capture(capture_method, U.BitBltCaptureMethod, hwnd, exit_event):
                        chosen = m
                        break
                elif method_name in ("ForegroundBitBlt", "Foreground BitBlt", "Foreground",
                                     "LosslessScaling", "Lossless Scaling"):
                    if m := U.get_capture(capture_method, U.ForegroundBitBltCaptureMethod, hwnd, exit_event):
                        chosen = m
                        break
                elif method_name in ("DesktopBitBlt", "Desktop BitBlt"):
                    if bitblt_cls is not None and (
                            m := U.get_capture(capture_method, bitblt_cls, hwnd, exit_event)):
                        logger.info("use DesktopBitBlt capture (GDI, SDR)")
                        chosen = m
                        break
                elif method_name == "DXGI":
                    # 先试 dxcam 版（不依赖 d3dshot）
                    if m := U.get_capture(capture_method, capture_cls, hwnd, exit_event):
                        if window_color_ok(m, hwnd):
                            logger.info("use DXGI capture (dxcam)")
                            chosen = m
                            break
                        _capture_status["hdr_fallback"] = True
                        _capture_status["reason"] = "游戏窗口色彩与 GDI 不符（HDR/色彩管理），已改用 DesktopBitBlt"
                        m.close()
                    if m := U.get_capture(capture_method, U.DesktopDuplicationCaptureMethod, hwnd, exit_event):
                        logger.info("use DXGI capture (d3dshot)")
                        chosen = m
                        break
            except Exception as exc:  # noqa: BLE001 - 关键：不让一个方法拖死整条链
                logger.warning(f"capture method {method_name} unavailable, trying next: {exc}")
                continue

        if chosen is None:
            logger.error("cant find a usable windows capture")
            return None

        actual = _canonical_method(chosen)
        if actual:
            _capture_status["effective"] = actual
            _sync_devices_capture(actual)
        return chosen

    return update_capture_method


# --------------------------------------------------------------------------
# 色彩自检：HDR / 色彩管理下 DXGI 帧和 GDI 截图对不上
# --------------------------------------------------------------------------
def color_probe(tolerance: float = 8.0, stride: int = 8):
    """先查 Windows OS HDR 状态，再全屏抽样对比 DXGI 帧与 GDI 截图。返回 (ok, diff, detail)。

    显示器开 HDR 时，Desktop Duplication 拿到的是 HDR 缓冲（SDR 白点被抬到 ~2.5x），
    即使当时桌面静态无帧或画面偏暗也必须判定为 HDR 并切换到 DesktopBitBlt。
    """
    hdr_on, hdr_detail = _windows_hdr_enabled(0)
    if hdr_on:
        return False, 999.0, f"Windows HDR 已开启 ({hdr_detail})"

    try:
        import dxcam
        import numpy as np
        from PIL import ImageGrab
    except Exception as exc:  # noqa: BLE001
        return False, 999.0, repr(exc)

    cam = None
    try:
        # 先抓 GDI，再抓 DXGI，尽量贴近同一帧
        ref = np.array(ImageGrab.grab(all_screens=True))[:, :, ::-1].astype(np.int16)
        cam = shared_camera()
        frame = None
        # 多给几次机会：刚启动时 duplicator 可能还没出第一帧。
        # 拿不到帧只说明"这次没读到"，不能据此把 DXGI 永久降级
        # （DXGI 方法本身带 GDI 兜底，留着更安全）。
        for _ in range(3):
            for _ in range(5):
                frame = cam.grab()
                if frame is not None:
                    break
                time.sleep(0.02)
            if frame is not None:
                break
        if frame is None:
            return True, 0.0, "dxcam 暂时没有帧（保留 DXGI，方法内部走 GDI 兜底）"

        h = min(frame.shape[0], ref.shape[0])
        w = min(frame.shape[1], ref.shape[1])
        sample = frame[:h:stride, :w:stride].astype(np.int16)
        base = ref[:h:stride, :w:stride]
        diff = float(np.abs(sample - base).mean())
        return diff <= tolerance, diff, f"absdiff={diff:.1f}"
    except Exception as exc:  # noqa: BLE001
        return False, 999.0, repr(exc)
    finally:
        # 绝对不要 release：会把共享的 DuplicatorManager 拆掉，
        # 导致 ok-ww 正在用的那个相机整段失效（表现为永远 frame is None）。
        pass


# --------------------------------------------------------------------------
# 安装
# --------------------------------------------------------------------------
def _apply(update) -> None:
    from ok.device.capture_methods import update as U

    U.update_capture_method = update

    import ok.device.capture as cap

    if hasattr(cap, "update_capture_method"):
        cap.update_capture_method = update

    import ok.device.DeviceManager as dm

    dm.update_capture_method = update

    # 包装 DeviceManager.set_capture：用户在顶部弹出菜单切换采集方式时同步回 Stealth.json
    cls = dm.DeviceManager
    if not getattr(cls.set_capture, "_stealth_capture_sync", False):
        orig_set_capture = cls.set_capture

        def set_capture(self, capture):
            result = orig_set_capture(self, capture)
            preferred = self.get_preferred_device()
            cap_name = str(capture)
            if (preferred is None or preferred.get("device") == "windows") and cap_name in (
                "DXGI", "DesktopBitBlt", "WGC", "WGC_HDR", "BitBlt_RenderFull"
            ):
                _capture_status["configured"] = cap_name
                if cap_name != "DXGI":
                    _capture_status["hdr_fallback"] = False
                    _capture_status["reason"] = ""
                try:
                    from patch import stealth_options

                    stealth_options.save({"Capture Method": cap_name})
                except Exception:  # noqa: BLE001
                    pass
            return result

        set_capture._stealth_capture_sync = True
        cls.set_capture = set_capture


def install(config: dict = None) -> bool:
    """替换采集方法选择逻辑。返回 True 表示这次真的在用 DXGI(dxcam)。"""
    try:
        import dxcam  # noqa: F401

        update = _make_update(DxcamCaptureMethod, DesktopBitBltCaptureMethod)
        has_dxcam = True
    except Exception as exc:  # noqa: BLE001 - 没有 dxcam 也要装容错回退
        _logger().warning(f"dxcam 不可用，只保留容错回退链: {exc}")

        class _Unavailable:
            def __init__(self, *a, **k):
                raise RuntimeError("dxcam not installed")

        update = _make_update(_Unavailable, DesktopBitBltCaptureMethod)
        has_dxcam = False

    _apply(update)

    configured = "DXGI"
    if isinstance(config, dict):
        prefs = (config.get("windows") or {}).get("capture_method") or []
        if prefs:
            configured = str(prefs[0])

    sane, diff, detail = (True, 0.0, "skipped")
    if has_dxcam and configured == "DXGI":
        sane, diff, detail = color_probe()

    effective = configured
    hdr_fallback = False
    reason = ""

    if configured == "DXGI" and not has_dxcam:
        effective = "DesktopBitBlt"
        reason = "未安装 dxcam，自动使用 DesktopBitBlt"
    elif has_dxcam and not sane and isinstance(config, dict):
        windows = config.get("windows")
        if isinstance(windows, dict):
            preferences = list(windows.get("capture_method") or [])
            if preferences and preferences[0] == "DXGI":
                windows["capture_method"] = ["DesktopBitBlt", "WGC", "WGC_HDR", "BitBlt_RenderFull", "DXGI"]
                effective = "DesktopBitBlt"
                hdr_fallback = True
                reason = (
                    "检测到 Windows HDR 已开启，DXGI 已自动回退至 DesktopBitBlt"
                    if "Windows HDR" in str(detail)
                    else f"检测到 HDR/色彩管理（{detail}），DXGI 色彩失真，已自动改用 DesktopBitBlt"
                )
                _logger().warning(
                    f"DXGI 帧色彩与 GDI 不符（{detail}），多半是显示器开了 HDR/色彩管理；"
                    "本次启动改用 DesktopBitBlt（GDI 桌面抓取，颜色是 tone-map 好的 SDR）。"
                )

    _capture_status.update(
        configured=configured,
        effective=effective,
        hdr_fallback=hdr_fallback,
        reason=reason,
        absdiff=float(diff),
    )
    # 启动时让 Stealth.json 决定的生效采集方式覆盖陈旧的 devices.json['capture']
    _sync_devices_capture(effective)

    return has_dxcam and sane

