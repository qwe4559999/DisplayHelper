# -*- coding: utf-8 -*-
"""
input_hid.py — 把 OK-WW 的 PostMessage 输入层换成"真 USB HID"

为什么必须换（README §2.1）：PostMessage 投递的 WM_KEYDOWN 不产生线程按键状态，
不产生 WM_INPUT，还会伪造 WM_ACTIVATE。任何一条都足以被 ACE 定性。

替换后的链路：

    ok-ww  ->  COM/TTL  ->  Arduino Pro Micro (ATmega32u4)  ->  USB HID  ->  游戏
                                                                  ↑
                                                    游戏看到的是真键盘真鼠标

没有板子时自动降级：HID -> SendInput(pydirectinput) -> 原始 PostMessage（最后兜底）。

用法：

    from config import config
    from patch.input_hid import install
    install(config, port="COM5")     # port=None 时自动探测

固件：patch/arduino_hid/arduino_hid.ino
注意：HID 和 SendInput 都要求游戏在前台。要后台 24h 挂机又不想被抓，
      只能上双机架构（README §4），本机没有第三条路。
"""
from __future__ import annotations

import ctypes
import os
import random
import threading
import time
from ctypes import wintypes
from typing import Optional

import win32api
import win32con
import win32file

_last_bg_warn = 0.0
_fg_ok_until = 0.0
_last_post_warn = 0.0
_last_path_log = 0.0
_last_key_log = 0.0
_ALLOW_POST = [False]   # 兼容旧引用；实际并发安全状态走 _post_tls
_post_tls = threading.local()
_state_lock = threading.Lock()
_held_keys: set[int] = set()
_held_buttons: set[str] = set()
_active_dev: list[Optional["HidDevice"]] = [None]

__all__ = ["install", "HidDevice", "VK_TO_HID", "release_all"]


def _post_allowed() -> bool:
    return bool(getattr(_post_tls, "allow", False) or _ALLOW_POST[0])

# --------------------------------------------------------------------------
# VK -> HID usage id
# --------------------------------------------------------------------------
VK_TO_HID = {
    0x41: 0x04, 0x42: 0x05, 0x43: 0x06, 0x44: 0x07, 0x45: 0x08,
    0x46: 0x09, 0x47: 0x0A, 0x48: 0x0B, 0x49: 0x0C, 0x4A: 0x0D,
    0x4B: 0x0E, 0x4C: 0x0F, 0x4D: 0x10, 0x4E: 0x11, 0x4F: 0x12,
    0x50: 0x13, 0x51: 0x14, 0x52: 0x15, 0x53: 0x16, 0x54: 0x17,
    0x55: 0x18, 0x56: 0x19, 0x57: 0x1A, 0x58: 0x1B, 0x59: 0x1C,
    0x5A: 0x1D,
    0x31: 0x1E, 0x32: 0x1F, 0x33: 0x20, 0x34: 0x21, 0x35: 0x22,
    0x36: 0x23, 0x37: 0x24, 0x38: 0x25, 0x39: 0x26, 0x30: 0x27,
    0x0D: 0x28,  # ENTER
    0x1B: 0x29,  # ESC
    0x08: 0x2A,  # BACKSPACE
    0x09: 0x2B,  # TAB
    0x20: 0x2C,  # SPACE
    0xBD: 0x2D, 0xBB: 0x2E, 0xDB: 0x2F, 0xDD: 0x30, 0xDC: 0x31,
    0xBA: 0x33, 0xDE: 0x34, 0xBC: 0x36, 0xBE: 0x37, 0xBF: 0x38,
    0xC0: 0x35, 0xE2: 0x64,
    0x70: 0x3A, 0x71: 0x3B, 0x72: 0x3C, 0x73: 0x3D, 0x74: 0x3E,
    0x75: 0x3F, 0x76: 0x40, 0x77: 0x41, 0x78: 0x42, 0x79: 0x43,
    0x7A: 0x44, 0x7B: 0x45,
    0x25: 0x50, 0x26: 0x52, 0x27: 0x4F, 0x28: 0x51,  # 左 上 右 下
    0x24: 0x4A, 0x23: 0x4D, 0x21: 0x4B, 0x22: 0x4E,
    0x2D: 0x49, 0x2E: 0x4C,
    0xA0: 0xE1,  # LSHIFT
    0xA1: 0xE5,  # RSHIFT
    0xA2: 0xE0,  # LCTRL
    0xA3: 0xE4,  # RCTRL
    0xA4: 0xE2,  # LALT
    0xA5: 0xE6,  # RALT
    0x5B: 0xE3,  # LWIN
}

BUTTON_MASK = {"left": 0x01, "right": 0x02, "middle": 0x04}


# --------------------------------------------------------------------------
# 串口设备
# --------------------------------------------------------------------------
class HidDevice:
    """通过串口驱动一块 Pro Micro（真 USB HID）。"""

    def __init__(self, port: str, baud: int = 115200):
        self.port = port
        self.baud = baud
        self._h = None
        self._io_lock = threading.RLock()
        self._open()

    @property
    def is_open(self) -> bool:
        return self._h is not None

    # ---- 底层 ----
    def _open(self) -> None:
        path = self.port if self.port.startswith("\\\\.\\") else f"\\\\.\\{self.port}"
        handle = win32file.CreateFile(
            path,
            win32con.GENERIC_READ | win32con.GENERIC_WRITE,
            0, None, win32con.OPEN_EXISTING, 0, None,
        )
        try:
            dcb = win32file.GetCommState(handle)
            dcb.BaudRate = self.baud
            dcb.ByteSize = 8
            dcb.Parity = win32con.NOPARITY
            dcb.StopBits = win32con.ONESTOPBIT
            win32file.SetCommState(handle, dcb)
            win32file.SetupComm(handle, 4096, 4096)
            # (ReadInterval, ReadTotalMult, ReadTotalConst, WriteTotalMult, WriteTotalConst)
            win32file.SetCommTimeouts(handle, (50, 0, 120, 0, 200))
        except Exception:
            win32file.CloseHandle(handle)
            raise
        self._h = handle

    def close(self) -> None:
        with self._io_lock:
            if self._h:
                try:
                    win32file.CloseHandle(self._h)
                finally:
                    self._h = None
            if HidDevice._discovered is self:
                HidDevice._discovered = None
                HidDevice._discover_ran = False

    def _write(self, line: str) -> None:
        with self._io_lock:
            if not self._h:
                raise OSError("hid device closed")
            win32file.WriteFile(self._h, (line + "\n").encode("ascii", "ignore"))

    def _read(self, size: int = 32) -> bytes:
        with self._io_lock:
            if not self._h:
                return b""
            try:
                _, data = win32file.ReadFile(self._h, size)
                return data
            except Exception:
                return b""

    # ---- 协议 ----
    def ping(self, timeout: float = 0.35) -> bool:
        with self._io_lock:
            try:
                self._write("PING")
            except Exception:
                return False
            deadline = time.time() + timeout
            buf = b""
            while time.time() < deadline:
                buf += self._read()
                if b"OK" in buf:
                    return True
                time.sleep(0.01)
            return False

    def key(self, usage: int, down: bool) -> None:
        self._write(f"{'KD' if down else 'KU'} {usage}")

    def tap(self, usage: int, hold: float) -> None:
        self.key(usage, True)
        time.sleep(hold)
        self.key(usage, False)

    def move_rel(self, dx: int, dy: int) -> None:
        self._write(f"MD {int(dx)} {int(dy)}")

    def button(self, mask: int, down: bool) -> None:
        self._write(f"{'BD' if down else 'BU'} {mask}")

    def wheel(self, delta: int) -> None:
        self._write(f"WH {int(delta)}")

    def text(self, s: str) -> None:
        self._write("TXT " + s.replace("\n", " "))

    # ---- 发现 ----
    @staticmethod
    def candidate_ports():
        env = os.environ.get("OKWW_HID_PORT")
        if env:
            return [env.strip().upper()]
        ports = []
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DEVICEMAP\SERIALCOMM") as key:
                for i in range(winreg.QueryInfoKey(key)[1]):
                    _, value, _ = winreg.EnumValue(key, i)
                    if isinstance(value, str) and value.upper().startswith("COM"):
                        ports.append(value.upper())
        except OSError:
            pass
        # 常见 usbser 口排在前面
        return sorted(set(ports), key=lambda p: int(p[3:]) if p[3:].isdigit() else 999)

    _discovered = None
    _discover_ran = False

    @classmethod
    def discover(cls, port: Optional[str] = None, baud: int = 115200,
                 deadline: float = 2.5) -> Optional["HidDevice"]:
        """扫串口找 HID 板。

        有些 COM 口（虚拟串口、被占用、蓝牙串口）打开时会卡住好几秒，
        8 个口就能拖出一分钟。这里给整个扫描加硬超时：超时直接返回 None，
        调用方退回 SendInput，绝不阻塞启动。
        """
        if port is None and cls._discover_ran and cls._discovered is not None and cls._discovered.is_open:
            return cls._discovered
        if port is None and cls._discover_ran and cls._discovered is None:
            return None

        result = {"dev": None}

        def scan():
            for candidate in ([port] if port else cls.candidate_ports()):
                try:
                    dev = cls(candidate, baud)
                except Exception:
                    continue
                if dev.ping():
                    result["dev"] = dev
                    return
                dev.close()

        worker = threading.Thread(target=scan, name="HidDiscover", daemon=True)
        worker.start()
        worker.join(deadline)

        if port is None and not worker.is_alive():
            cls._discovered = result["dev"]
            cls._discover_ran = True
        return result["dev"]

    @classmethod
    def probe_status(cls, port: Optional[str] = None, baud: int = 115200) -> dict:
        """非破坏性探测 HID 设备状态：绝不关闭正在使用的 _discovered 句柄。"""
        norm_port = None
        if port and str(port).strip().upper() not in ("", "AUTO", "NONE"):
            norm_port = str(port).strip().upper()

        active = cls._discovered
        if active is not None and active.is_open and (norm_port is None or active.port == norm_port):
            if active.ping():
                return {
                    "connected": True,
                    "port": active.port,
                    "mode": "HID",
                    "detail": f"HID 设备已连接：{active.port}",
                }
            return {
                "connected": False,
                "port": active.port,
                "mode": "SendInput",
                "detail": f"HID 设备无响应：{active.port}",
            }

        ports = [norm_port] if norm_port else cls.candidate_ports()
        if not ports:
            return {
                "connected": False,
                "port": None,
                "mode": "SendInput",
                "detail": "没有找到任何串口。插上 HID 板后确认设备管理器里出现 COM 口，或安装 CH340 驱动。",
            }

        result: dict[str, Optional[str]] = {"port": None}

        def _probe():
            for candidate in ports:
                try:
                    dev = cls(candidate, baud)
                except Exception:
                    continue
                try:
                    if dev.ping():
                        result["port"] = dev.port
                        return
                finally:
                    dev.close()

        worker = threading.Thread(target=_probe, name="HidProbe", daemon=True)
        worker.start()
        worker.join(2.5)

        if result["port"]:
            return {
                "connected": True,
                "port": result["port"],
                "mode": "HID",
                "detail": f"HID 设备已连接：{result['port']}",
            }
        return {
            "connected": False,
            "port": None,
            "mode": "SendInput",
            "detail": "找到串口但没有响应 PING：\n" + "、".join(ports) + "\n\n检查固件是否烧录、波特率是否 115200。",
        }

    @classmethod
    def test_connection(cls, port: Optional[str] = None, baud: int = 115200) -> tuple[bool, str]:
        """供 GUI 测试按钮调用：返回 (是否连通, 说明文本)，绝不关闭缓存设备。"""
        status = cls.probe_status(port=port, baud=baud)
        return bool(status["connected"]), str(status["detail"])


# --------------------------------------------------------------------------
# 输入层（真 SendInput 结构体 + 硬件扫描码 + 扩展键标志）
# --------------------------------------------------------------------------
_INPUT_MOUSE = 0
_INPUT_KEYBOARD = 1
_KEYEVENTF_EXTENDEDKEY = 0x0001
_KEYEVENTF_KEYUP = 0x0002
_KEYEVENTF_UNICODE = 0x0004
_MOUSEEVENTF_LEFTDOWN = 0x0002
_MOUSEEVENTF_LEFTUP = 0x0004
_MOUSEEVENTF_RIGHTDOWN = 0x0008
_MOUSEEVENTF_RIGHTUP = 0x0010
_MOUSEEVENTF_MIDDLEDOWN = 0x0020
_MOUSEEVENTF_MIDDLEUP = 0x0040
_MOUSEEVENTF_WHEEL = 0x0800

_EXTENDED_VKS = {
    0x21, 0x22, 0x23, 0x24,        # PgUp, PgDn, End, Home
    0x25, 0x26, 0x27, 0x28,        # Left, Up, Right, Down
    0x2D, 0x2E,                    # Insert, Delete
    0x5B, 0x5C, 0x5D,              # LWin, RWin, Apps
    0x6F, 0x90, 0xA3, 0xA5,        # Numpad /, NumLock, RCtrl, RAlt
}

_ULONG_PTR = ctypes.c_size_t


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", _ULONG_PTR),
    ]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", _ULONG_PTR),
    ]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", _MOUSEINPUT),
        ("ki", _KEYBDINPUT),
        ("hi", _HARDWAREINPUT),
    ]


class _INPUT(ctypes.Structure):
    _fields_ = [
        ("type", wintypes.DWORD),
        ("union", _INPUT_UNION),
    ]


def _send_input_struct(inp: _INPUT) -> bool:
    sent = ctypes.windll.user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))
    return bool(sent == 1)


def _sendinput_mouse(button: str, down: bool) -> bool:
    """使用 user32.SendInput(MOUSEINPUT) 发送鼠标按下/抬起。"""
    try:
        pairs = {
            "left": (_MOUSEEVENTF_LEFTDOWN, _MOUSEEVENTF_LEFTUP),
            "right": (_MOUSEEVENTF_RIGHTDOWN, _MOUSEEVENTF_RIGHTUP),
            "middle": (_MOUSEEVENTF_MIDDLEDOWN, _MOUSEEVENTF_MIDDLEUP),
        }
        pair = pairs.get(str(button).lower())
        if pair is None:
            return False
        inp = _INPUT(type=_INPUT_MOUSE)
        inp.union.mi = _MOUSEINPUT(0, 0, 0, pair[0] if down else pair[1], 0, 0)
        return _send_input_struct(inp)
    except Exception:  # noqa: BLE001
        return False


def _sendinput_wheel(scroll_amount: int) -> bool:
    try:
        delta = ctypes.c_uint32(120 * int(scroll_amount)).value
        inp = _INPUT(type=_INPUT_MOUSE)
        inp.union.mi = _MOUSEINPUT(0, 0, delta, _MOUSEEVENTF_WHEEL, 0, 0)
        return _send_input_struct(inp)
    except Exception:  # noqa: BLE001
        return False


def _sendinput_key(vk: int, down: bool) -> bool:
    """使用 user32.SendInput(KEYBDINPUT) 发送带硬件扫描码和扩展键标志的按键。"""
    try:
        vk_int = int(vk)
        scan = int(ctypes.windll.user32.MapVirtualKeyW(vk_int, 0)) & 0xFFFF
        flags = 0 if down else _KEYEVENTF_KEYUP
        if vk_int in _EXTENDED_VKS:
            flags |= _KEYEVENTF_EXTENDEDKEY
        inp = _INPUT(type=_INPUT_KEYBOARD)
        inp.union.ki = _KEYBDINPUT(vk_int, scan, flags, 0, 0)
        return _send_input_struct(inp)
    except Exception:  # noqa: BLE001
        return False


def _sendinput_unicode(ch: str, down: bool) -> bool:
    try:
        code = ord(ch)
        flags = _KEYEVENTF_UNICODE | (0 if down else _KEYEVENTF_KEYUP)
        inp = _INPUT(type=_INPUT_KEYBOARD)
        inp.union.ki = _KEYBDINPUT(0, code, flags, 0, 0)
        return _send_input_struct(inp)
    except Exception:  # noqa: BLE001
        return False


def _track_key(vk: Optional[int], down: bool) -> None:
    if vk is None:
        return
    with _state_lock:
        if down:
            _held_keys.add(int(vk))
        else:
            _held_keys.discard(int(vk))


def _track_button(button: str, down: bool) -> None:
    btn = str(button).lower()
    with _state_lock:
        if down:
            _held_buttons.add(btn)
        else:
            _held_buttons.discard(btn)


def release_all() -> None:
    """释放当前所有仍处于按下状态的键和鼠标键（用于紧急停止与退出清理）。"""
    with _state_lock:
        keys = list(_held_keys)
        buttons = list(_held_buttons)
        _held_keys.clear()
        _held_buttons.clear()
        dev = _active_dev[0]

    for vk in keys:
        usage = VK_TO_HID.get(vk)
        if dev is not None and dev.is_open and usage is not None:
            try:
                dev.key(usage, False)
                continue
            except Exception:  # noqa: BLE001
                pass
        _sendinput_key(vk, False)

    for btn in buttons:
        mask = BUTTON_MASK.get(btn, 0x01)
        if dev is not None and dev.is_open:
            try:
                dev.button(mask, False)
                continue
            except Exception:  # noqa: BLE001
                pass
        _sendinput_mouse(btn, False)


def _vk_of(key) -> Optional[int]:
    from ok.device.interaction_methods.keys import vk_key_dict

    name = str(key)
    vk = vk_key_dict.get(name.upper())
    if vk is not None:
        return vk
    if len(name) == 1:
        try:
            vk = win32api.VkKeyScan(name)
            if vk != -1:
                return vk & 0xFF
        except Exception:
            return None
    return None


def _fallback_send_key(self, key: str, down_time: float = 0.01) -> bool:
    """没有板子时用 SendInput（走真实输入队列，比 PostMessage 强得多）。"""
    vk = _vk_of(key)
    if vk is None:
        return False
    if not _sendinput_key(vk, True):
        return False
    _track_key(vk, True)
    try:
        time.sleep(down_time)
    finally:
        _sendinput_key(vk, False)
        _track_key(vk, False)
    return True


def _hid_move_to(dev: HidDevice, sx: int, sy: int) -> None:
    """HID 模式尽量通过相对移动逼近目标坐标，避免直接调用 SetCursorPos。"""
    try:
        cx, cy = win32api.GetCursorPos()
    except Exception:  # noqa: BLE001
        return
    for _ in range(14):
        dx = int(sx) - int(cx)
        dy = int(sy) - int(cy)
        if abs(dx) <= 2 and abs(dy) <= 2:
            return
        step_x = max(-127, min(127, int(round(dx * 0.7)) if abs(dx) > 4 else dx))
        step_y = max(-127, min(127, int(round(dy * 0.7)) if abs(dy) > 4 else dy))
        if step_x == 0 and dx != 0:
            step_x = 1 if dx > 0 else -1
        if step_y == 0 and dy != 0:
            step_y = 1 if dy > 0 else -1
        dev.move_rel(step_x, step_y)
        time.sleep(0.004)
        try:
            nx, ny = win32api.GetCursorPos()
        except Exception:  # noqa: BLE001
            return
        if (nx, ny) == (cx, cy):
            # L3 双机场景下 HID 移动的是远端主机光标，本机光标不会变化，立即返回
            return
        cx, cy = nx, ny


def install(config: dict, settings: dict = None, port: Optional[str] = None, baud: int = 115200,
            jitter: tuple = (0.010, 0.045), require_device: bool = False) -> Optional[HidDevice]:
    """打好输入层补丁。返回已连接的 HID 设备（或 None）。

    settings 来自 patch/stealth_options.py：
        HID Input           False = 跳过硬件探测，直接用 SendInput
        HID Port            'AUTO' 或 'COM5'（环境变量 OKWW_HID_PORT 优先级更高）
        Require HID Device  没板子就抛异常（环境变量 OKWW_HID_REQUIRED=1 优先级更高）
    """
    settings = settings or {}
    env_port = os.environ.get("OKWW_HID_PORT", "").strip()
    env_required = os.environ.get("OKWW_HID_REQUIRED", "").strip().lower() in ("1", "true", "yes")

    if not settings.get("HID Input", True):
        dev = None
    else:
        if port is None:
            raw_port = env_port or settings.get("HID Port", "AUTO")
            port = None if str(raw_port).strip().upper() in ("", "AUTO", "NONE") else str(raw_port).strip()
        dev = HidDevice.discover(port, baud)

    require_device = require_device or env_required or bool(settings.get("Require HID Device", False))
    if dev is None and require_device:
        raise RuntimeError(
            "未找到 HID 设备。检查：板子是否烧了 arduino_hid.ino / 串口是否被占用 / 设置 OKWW_HID_PORT 或 GUI 的 HID Port"
        )

    with _state_lock:
        _active_dev[0] = dev

    import ok.device.interaction_methods.post_message as pm

    cls = pm.PostMessageInteraction

    # 原始方法只在首次安装时保存一次，避免重复 install() 造成多层套娃
    if not hasattr(cls, "_stealth_orig"):
        cls._stealth_orig = {
            "send_key": cls.send_key,
            "send_key_down": cls.send_key_down,
            "send_key_up": cls.send_key_up,
            "post": cls.post,
            "click": cls.click,
            "move": cls.move,
            "mouse_down": getattr(cls, "mouse_down", None),
            "mouse_up": getattr(cls, "mouse_up", None),
            "on_destroy": getattr(cls, "on_destroy", None),
        }
    _orig = cls._stealth_orig

    # ---------- 工具 ----------
    def _screen_xy(self, x, y):
        try:
            return tuple(int(v) for v in self.capture.get_abs_cords(x, y))
        except Exception:
            try:
                left, top = self.hwnd_window.get_top_window_cords(0, 0)
                return int(x) + left, int(y) + top
            except Exception:
                return int(x), int(y)

    def _ensure_foreground(self) -> bool:
        """SendInput 只在目标窗口位于前台时才有效。抢不到前台就别点，免得点到别处。"""
        global _last_bg_warn, _fg_ok_until
        try:
            if time.time() < _fg_ok_until:
                return True
            if self.hwnd_window.is_foreground():
                _fg_ok_until = time.time() + 2.0
                return True
            # 尝试两次（一次常常不够：游戏从后台切回来要一点时间）
            for _ in range(2):
                self.hwnd_window.bring_to_front()
                time.sleep(0.12)
                if self.hwnd_window.is_foreground():
                    _fg_ok_until = time.time() + 2.0
                    return True
            now = time.time()
            if now - _last_bg_warn > 10:
                _last_bg_warn = now
                from ok.util.logger import Logger

                Logger.get_logger(__name__).warning(
                    "游戏窗口不在前台，点击已跳过（SendInput 需要窗口在前台，手动点一下游戏窗口即可）")
            return False
        except Exception:
            return True

    def _cursor(sx: int, sy: int) -> None:
        if dev is not None and dev.is_open:
            _hid_move_to(dev, sx, sy)
        else:
            win32api.SetCursorPos((sx, sy))

    def _under_game(self, x, y) -> bool:
        """光标下（或该点下）是不是游戏窗口。鼠标点击不需要前台，只需要点对窗口。"""
        try:
            import win32gui

            target = getattr(self.hwnd_window, "hwnd", 0) or getattr(self.hwnd_window, "top_hwnd", 0)
            if not target:
                return False
            if x == -1 or y == -1:
                sx, sy = win32api.GetCursorPos()
            else:
                sx, sy = _screen_xy(self, x, y)
            hwnd = win32gui.WindowFromPoint((int(sx), int(sy)))
            for _ in range(8):
                if not hwnd:
                    return False
                if hwnd == target:
                    return True
                parent = win32gui.GetParent(hwnd)
                if not parent:
                    break
                hwnd = parent
            return False
        except Exception:  # noqa: BLE001
            return False

    # ---------- 键盘 ----------
    def send_key(self, key, down_time=0.01):
        self.try_activate()
        vk = _vk_of(key)
        usage = VK_TO_HID.get(vk) if vk is not None else None
        # 按住时长做人类化抖动：同一按键每次 15~60ms，而不是恒定 10ms
        base = max(0.015, down_time)
        hold = base * random.uniform(0.9, 1.8) if jitter else base
        if dev is not None and dev.is_open and usage is not None:
            _track_key(vk, True)
            try:
                dev.tap(usage, min(hold, 0.12))
            finally:
                _track_key(vk, False)
            return
        if _fallback_send_key(self, key, down_time):
            return
        _post_tls.allow = True
        try:
            _orig["send_key"](self, key, down_time)
        finally:
            _post_tls.allow = False

    def send_key_down(self, key, activate=True):
        if activate:
            self.try_activate()
        vk = _vk_of(key)
        usage = VK_TO_HID.get(vk) if vk is not None else None
        if dev is not None and dev.is_open and usage is not None:
            dev.key(usage, True)
            _track_key(vk, True)
            return
        if vk is not None and _sendinput_key(vk, True):
            _track_key(vk, True)
            return
        _post_tls.allow = True
        try:
            _orig["send_key_down"](self, key, activate)
        finally:
            _post_tls.allow = False

    def send_key_up(self, key):
        vk = _vk_of(key)
        usage = VK_TO_HID.get(vk) if vk is not None else None
        if dev is not None and dev.is_open and usage is not None:
            dev.key(usage, False)
            _track_key(vk, False)
            return
        if vk is not None and _sendinput_key(vk, False):
            _track_key(vk, False)
            return
        _post_tls.allow = True
        try:
            _orig["send_key_up"](self, key)
        finally:
            _post_tls.allow = False

    # ---------- 鼠标 ----------
    def move(self, x, y, down_btn=0):
        if _post_allowed() and _orig.get("move"):
            return _orig["move"](self, x, y, down_btn)
        sx, sy = _screen_xy(self, x, y)
        _cursor(sx, sy)
        return win32api.MAKELONG(int(x), int(y))

    def _click_mode(self) -> str:
        try:
            from patch import stealth_options

            return str(stealth_options.load().get("Click Mode", "sendinput")).lower()
        except Exception:  # noqa: BLE001
            return "sendinput"

    def click(self, x=-1, y=-1, move_back=False, name=None, down_time=0.01, move=True, key="left"):
        global _last_path_log
        if _click_mode(self) == "postmessage":
            now = time.time()
            if now - _last_path_log > 10:
                _last_path_log = now
                try:
                    from ok.util.logger import Logger

                    Logger.get_logger(__name__).info("[input] 点击走 PostMessage（Click Mode）")
                except Exception:  # noqa: BLE001
                    pass
            _post_tls.allow = True
            try:
                return _orig["click"](self, x, y, move_back=move_back, name=name,
                                      down_time=down_time, move=move, key=key)
            except Exception:  # noqa: BLE001
                return None
            finally:
                _post_tls.allow = False

        if not _ensure_foreground(self):
            if not _under_game(self, x, y):
                global _last_post_warn
                now = time.time()
                if now - _last_post_warn > 30:
                    _last_post_warn = now
                    try:
                        from ok.util.logger import Logger

                        Logger.get_logger(__name__).warning(
                            "游戏窗口不在前台、光标也不在游戏上，本次点击降级为 PostMessage")
                    except Exception:  # noqa: BLE001
                        pass
                _post_tls.allow = True
                try:
                    return _orig["click"](self, x, y, move_back=move_back, name=name,
                                          down_time=down_time, move=move, key=key)
                except Exception:  # noqa: BLE001
                    return None
                finally:
                    _post_tls.allow = False
        if x != -1 and y != -1:
            _cursor(*_screen_xy(self, x, y))
            if move:
                time.sleep(random.uniform(0.012, 0.045))
        mask = BUTTON_MASK.get(key, 0x01)
        if dev is not None and dev.is_open:
            _track_button(key, True)
            try:
                dev.button(mask, True)
                time.sleep(max(0.02, down_time + random.uniform(0, 0.03)))
                dev.button(mask, False)
            finally:
                _track_button(key, False)
            return
        if _sendinput_mouse(key, True):
            _track_button(key, True)
            try:
                time.sleep(max(0.02, down_time))
            finally:
                _sendinput_mouse(key, False)
                _track_button(key, False)
            return
        _post_tls.allow = True
        try:
            _orig["click"](self, x, y, move_back=move_back, name=name,
                           down_time=down_time, move=move, key=key)
        finally:
            _post_tls.allow = False

    def mouse_down(self, x=-1, y=-1, name=None, key="left"):
        if x != -1 and y != -1:
            _cursor(*_screen_xy(self, x, y))
        if dev is not None and dev.is_open:
            dev.button(BUTTON_MASK.get(key, 0x01), True)
            _track_button(key, True)
            return
        if _sendinput_mouse(key, True):
            _track_button(key, True)
            return
        orig_down = _orig.get("mouse_down")
        if orig_down is not None:
            _post_tls.allow = True
            try:
                orig_down(self, x, y, name=name, key=key)
            except Exception:  # noqa: BLE001
                pass
            finally:
                _post_tls.allow = False

    def mouse_up(self, key="left"):
        if dev is not None and dev.is_open:
            dev.button(BUTTON_MASK.get(key, 0x01), False)
            _track_button(key, False)
            return
        if _sendinput_mouse(key, False):
            _track_button(key, False)
            return
        orig_up = _orig.get("mouse_up")
        if orig_up is not None:
            _post_tls.allow = True
            try:
                orig_up(self, key)
            except Exception:  # noqa: BLE001
                pass
            finally:
                _post_tls.allow = False

    def swipe(self, x1, y1, x2, y2, duration=500, settle_time=0):
        # BaseTask.swipe() 传入毫秒 (int(seconds * 1000))，兼容 <=10 的秒级直传
        raw_dur = float(duration)
        dur_sec = raw_dur / 1000.0 if raw_dur > 10.0 else raw_dur
        dur_sec = max(0.02, min(dur_sec, 10.0))

        sx1, sy1 = _screen_xy(self, x1, y1)
        sx2, sy2 = _screen_xy(self, x2, y2)
        _cursor(sx1, sy1)
        time.sleep(0.08)
        pressed = False
        try:
            if dev is not None and dev.is_open:
                dev.button(0x01, True)
                pressed = True
            elif _sendinput_mouse("left", True):
                pressed = True
            _track_button("left", pressed)

            steps = max(8, min(120, int(dur_sec * 40)))
            step_sleep = max(0.005, dur_sec / steps)
            for i in range(1, steps + 1):
                t = i / steps
                _cursor(int(sx1 + (sx2 - sx1) * t), int(sy1 + (sy2 - sy1) * t))
                time.sleep(step_sleep)
            if settle_time > 0:
                time.sleep(settle_time)
        finally:
            if pressed:
                if dev is not None and dev.is_open:
                    dev.button(0x01, False)
                else:
                    _sendinput_mouse("left", False)
                _track_button("left", False)

    def scroll(self, x, y, scroll_amount):
        if x != -1 and y != -1:
            _cursor(*_screen_xy(self, x, y))
        if dev is not None and dev.is_open:
            dev.wheel(scroll_amount)
            return
        _sendinput_wheel(scroll_amount)

    def input_text(self, text, activate=True):
        if activate:
            self.try_activate()
        if dev is not None and dev.is_open:
            dev.text(text)
            return
        for ch in str(text or ""):
            _sendinput_unicode(ch, True)
            _sendinput_unicode(ch, False)
            time.sleep(0.01)

    # ---------- 激活 / 消息 / 销毁 ----------
    def try_activate(self, force=False):
        # 真激活，不再伪造 WM_ACTIVATE
        try:
            if force or not self.hwnd_window.is_foreground():
                self.hwnd_window.bring_to_front()
        except Exception:
            pass

    def on_run(self):
        # 切到前台再开始，避免第一条输入打空
        self.try_activate()

    def activate(self, hwnd=None):
        self.try_activate()

    def deactivate(self, hwnd=None):
        pass

    def post(self, message, wParam=0, lParam=0, hwnd=None):
        # 默认彻底封死 PostMessage；仅显式开启 _ALLOW_POST / _post_tls.allow 时放行
        if _post_allowed():
            return _orig["post"](self, message, wParam, lParam, hwnd=hwnd)
        return

    def on_destroy(self):
        release_all()
        if dev is not None and dev.is_open:
            try:
                dev.close()
            except Exception:  # noqa: BLE001
                pass
        orig_destroy = _orig.get("on_destroy")
        if orig_destroy is not None:
            try:
                orig_destroy(self)
            except Exception:  # noqa: BLE001
                pass

    # ---------- 挂载 ----------
    for name, fn in (
        ("send_key", send_key),
        ("send_key_down", send_key_down),
        ("send_key_up", send_key_up),
        ("click", click),
        ("move", move),
        ("mouse_down", mouse_down),
        ("mouse_up", mouse_up),
        ("swipe", swipe),
        ("scroll", scroll),
        ("input_text", input_text),
        ("try_activate", try_activate),
        ("activate", activate),
        ("deactivate", deactivate),
        ("post", post),
        ("on_run", on_run),
        ("on_destroy", on_destroy),
    ):
        setattr(cls, name, fn)

    # 强制对齐 DeviceManager，防止此前被 PynputInteraction 抢占
    config.setdefault("windows", {})
    if isinstance(config["windows"], dict):
        config["windows"]["interaction"] = "PostMessage"  # 名字保持不变，实现已被替换
    try:
        from ok import og

        dm = getattr(og, "device_manager", None)
        if dm is not None:
            dm.win_interaction_class = cls
            if dm.interaction is not None and not isinstance(dm.interaction, cls):
                dm.interaction = cls(dm.capture_method, dm.hwnd_window)
    except Exception:  # noqa: BLE001
        pass

    print(f"[hid] 输入层已接管：{'HID ' + dev.port if dev else 'SendInput 降级'}", flush=True)
    return dev
