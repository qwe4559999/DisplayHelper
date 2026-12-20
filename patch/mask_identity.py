# -*- coding: utf-8 -*-
"""
mask_identity.py — OK-WW 身份抹除补丁（L1 层）

对应 README §2.4 / §2.5 / §2.2。分两段执行，因为时序不一样：

    early(config, settings)   必须在 OK(config) 之前
        · 改写 config: 窗口标题、日志名、采集方式、Night Light/Auto HDR
        · 互斥体随机化（OK() 构造时就建）
        · SetThreadExecutionState 关掉（任务一开始就调）

    apply(config)             在 OK(config) 之后、ok.start() 之前
        · show_title_bar / resize_window / try_resize_to 打成 no-op
        · pycaw 静音关掉
        · Analytics 兜底 no-op

用法见 main.py。设置项来自 patch/stealth_options.py（GUI 里那页 Stealth）。
"""
from __future__ import annotations

import ctypes
import json
import os
import random
import string
import sys
import uuid
from ctypes import wintypes

__all__ = [
    "early",
    "apply",
    "get_ui_identity",
    "pin_game_window",
    "unpin_game_window",
    "focus_game_window",
]

_VERBOSE = os.environ.get("OKWW_STEALTH_VERBOSE", "0") == "1"
_early_done = False
_apply_done = False


def _log(msg: str) -> None:
    if _VERBOSE:
        print(f"[mask] {msg}", file=sys.stderr)


def _rand(n: int = 8) -> str:
    alphabet = string.ascii_lowercase + string.digits
    return "".join(random.choice(alphabet) for _ in range(n))


def _try(name, fn):
    """任何一条补丁失败都不应该拖垮主程序。"""
    try:
        fn()
        return True
    except Exception as exc:  # noqa: BLE001 - 补丁层必须容错
        _log(f"{name} 跳过: {exc!r}")
        return False


# --------------------------------------------------------------------------
# 1. 互斥体 / 临时标记
# --------------------------------------------------------------------------
def _patch_mutex() -> None:
    """原实现：mutex = md5(cwd)，owner file = %TEMP%\\ok-script-<md5>.pid。

    两者都是稳定可枚举的指纹（\\BaseNamedObjects 与临时目录）。
    换成每次启动随机、不落盘的命名。
    """
    import ok.util.process as proc

    k32 = ctypes.windll.kernel32
    k32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    k32.CreateMutexW.restype = wintypes.HANDLE

    state = {"handle": None}
    salt = os.environ.get("OKWW_MUTEX_SALT")

    def check_mutex(wait_time: int = 5, kill_wait_time: int = 3, gui: bool = False) -> bool:
        # 需要稳定的单实例保护时，设置 OKWW_MUTEX_SALT 环境变量。
        if state["handle"]:
            return True
        name = "Local\\" + (uuid.uuid5(uuid.NAMESPACE_DNS, salt).hex if salt else uuid.uuid4().hex)
        handle = k32.CreateMutexW(None, False, name)
        if not handle:
            raise ctypes.WinError()
        state["handle"] = handle
        _log(f"mutex {name}")
        return True

    proc.check_mutex = check_mutex

    try:
        import ok as ok_pkg

        ok_pkg._LAZY_IMPORTS["check_mutex"] = ("ok.util.process", "check_mutex")
    except Exception:  # noqa: BLE001
        pass


# --------------------------------------------------------------------------
# 2. 电源请求
# --------------------------------------------------------------------------
def _patch_power() -> None:
    """TaskExecutor 每次跑任务都会 SetThreadExecutionState，powercfg /requests 里
    会以调用进程名出现。改用系统电源计划代替。
    """
    import ok.util.process as proc

    proc.prevent_sleeping = lambda yes=True: None
    try:
        import ok.task.TaskExecutor as te

        te.prevent_sleeping = lambda yes=True: None
    except Exception:  # noqa: BLE001
        pass


# --------------------------------------------------------------------------
# 3. 跨进程窗口写操作
# --------------------------------------------------------------------------
def _patch_window_writes() -> None:
    """show_title_bar -> SetWindowLong(GWL_STYLE) on game hwnd
    resize_window  -> SetWindowPos on game hwnd

    这两条是反作弊最容易挂钩子的地方（调用者不是 explorer / 不是游戏自己）。
    """
    import ok.util.window as win

    win.show_title_bar = lambda *a, **kw: None
    win.resize_window = lambda *a, **kw: None

    import ok.device.capture_methods.hwnd_window as hw

    hw.show_title_bar = lambda *a, **kw: None
    hw.resize_window = lambda *a, **kw: None

    if hasattr(hw, "HwndWindow"):
        hw.HwndWindow.try_resize_to = lambda self, *a, **kw: False


# --------------------------------------------------------------------------
# 4. 静音（pycaw 会打开游戏进程）
# --------------------------------------------------------------------------
def _patch_mute() -> None:
    import ok.device.capture_methods.hwnd_window as hw

    hw.get_mute_state = lambda *a, **kw: 0
    hw.set_mute_state = lambda *a, **kw: None
    if hasattr(hw, "HwndWindow"):
        hw.HwndWindow.handle_mute = lambda self, *a, **kw: None
        original_init = hw.HwndWindow.__init__

        def __init__(self, *args, **kwargs):
            original_init(self, *args, **kwargs)
            self.to_handle_mute = False

        hw.HwndWindow.__init__ = __init__


# --------------------------------------------------------------------------
# 5. Analytics 兜底
# --------------------------------------------------------------------------
def _patch_analytics() -> None:
    try:
        from ok.util.Analytics import Analytics
    except Exception:  # noqa: BLE001
        return
    Analytics.send_alive = lambda self: None
    Analytics.send = lambda self, *a, **kw: None


# --------------------------------------------------------------------------
# 5b. 快捷方式（pyappify 会往桌面/开始菜单写 ok-ww.lnk）
# --------------------------------------------------------------------------
def _patch_shortcuts() -> None:
    """桌面上的 `ok-ww.lnk`（指向 pythonw.exe + 管理员运行）本身就是个明显指纹，
    还会把安装路径写进 .lnk。这里整体关掉，用仓库里的 启动 OK-WW.bat 代替。
    """
    noop = lambda *a, **k: []  # noqa: E731

    import ok.util.shortcut as sc

    sc.create_app_shortcut = noop
    sc.create_and_notify = lambda *a, **k: []

    try:
        import ok as ok_pkg

        ok_pkg.create_app_shortcut = noop
    except Exception:  # noqa: BLE001
        pass

    try:
        import ok.ui.qt.MainWindow as mw

        mw.create_app_shortcut = noop
    except Exception:  # noqa: BLE001
        pass


# --------------------------------------------------------------------------
# 5c. 采集链
# --------------------------------------------------------------------------
def _patch_garden() -> None:
    from patch import garden_fix

    _log(f"garden stuck-fix: {garden_fix.install()}")


def _patch_console() -> None:
    """把「控制台」页挂进 ok-ww 侧边栏（失败就退回独立窗口，见 launcher.py）。"""
    from patch import console_host

    _log(f"console page: {console_host.install_in_okww()}")


def _patch_log_noise() -> None:
    """压掉 echo-score 插件的 overlay 重复日志（原来 0.5 秒一条）。"""
    from patch import log_noise

    _log(f"log noise filter: {log_noise.install()}")


def _patch_echo_auto(settings: dict = None) -> None:
    """声骸强化决策层（第一阶段 dry-run，只记日志不改变行为）。"""
    from patch import echo_auto

    _log(f"echo decision layer: {echo_auto.install(settings)}")


def _patch_logger(ident: dict, randomize: bool) -> None:
    """ok-script 3.0.5b8+ 的 config_logger 忽略 config['log_file']，固定写 logs/ok-script.log。
    在 early() 里包装 config_logger，把默认文件名改成当前持久化身份 tag。
    """
    if not randomize or os.environ.get("OKWW_STEALTH_RANDOM_LOG", "1") != "1":
        return
    tag = str(ident.get("tag") or "").strip()
    if not tag:
        return

    import ok.util.logger as ok_logger

    original = ok_logger.config_logger
    if getattr(original, "_stealth_logger", False):
        return

    def config_logger(config=None, name="ok-script"):
        target_name = tag if name in ("ok-script", "kit", "", None) else name
        if isinstance(config, dict) and config.get("log_file"):
            stem = os.path.splitext(os.path.basename(str(config["log_file"])))[0]
            if stem and name in ("ok-script", "kit", "", None):
                target_name = stem
        return original(config=config, name=target_name)

    config_logger._stealth_logger = True
    ok_logger.config_logger = config_logger

    try:
        import ok as ok_pkg

        if hasattr(ok_pkg, "config_logger"):
            ok_pkg.config_logger = config_logger
    except Exception:  # noqa: BLE001
        pass

    try:
        if "ok.task.TaskExecutor" in sys.modules:
            sys.modules["ok.task.TaskExecutor"].config_logger = config_logger
    except Exception:  # noqa: BLE001
        pass


def pin_game_window(pin: bool = True) -> bool:
    """把游戏窗口置顶/取消置顶。返回是否成功（游戏未运行或失败均安全返回 False）。"""
    try:
        import win32con
        import win32gui

        hwnd = win32gui.FindWindow("UnrealWindow", None)
        if not hwnd or not win32gui.IsWindow(hwnd):
            return False
        insert_after = win32con.HWND_TOPMOST if pin else win32con.HWND_NOTOPMOST
        flags = win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_NOACTIVATE
        win32gui.SetWindowPos(hwnd, insert_after, 0, 0, 0, 0, flags)
        return True
    except Exception:  # noqa: BLE001
        return False


def unpin_game_window() -> bool:
    """无条件取消游戏窗口置顶（不依赖 ReShade 或任务状态）。"""
    return pin_game_window(False)


def _tap_alt_sendinput() -> None:
    """用 SendInput 轻敲一次左 Alt 解除前台锁，避免 deprecated keybd_event。"""
    try:
        from patch.input_hid import _sendinput_key
        import win32con

        _sendinput_key(win32con.VK_MENU, True)
        _sendinput_key(win32con.VK_MENU, False)
    except Exception:  # noqa: BLE001
        import win32api
        import win32con

        win32api.keybd_event(win32con.VK_MENU, 0, 0, 0)
        win32api.keybd_event(win32con.VK_MENU, 0, win32con.KEYEVENTF_KEYUP, 0)


def _bring_hwnd_front(hwnd: int) -> bool:
    """优先直接 SetForegroundWindow；失败时再补 Alt 解锁与 AttachThreadInput。"""
    import time

    import win32con
    import win32gui
    import win32process

    if not hwnd or not win32gui.IsWindow(hwnd):
        return False
    if win32gui.GetForegroundWindow() == hwnd:
        return True
    if win32gui.IsIconic(hwnd):
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)

    # 先尝试温和切换，成功就不注入 Alt 也不做跨线程 AttachThreadInput
    try:
        win32gui.SetForegroundWindow(hwnd)
        if win32gui.GetForegroundWindow() == hwnd:
            return True
    except Exception:  # noqa: BLE001
        pass

    _tap_alt_sendinput()
    fg = win32gui.GetForegroundWindow()
    fg_thread = win32process.GetWindowThreadProcessId(fg)[0] if fg else 0
    tg_thread = win32process.GetWindowThreadProcessId(hwnd)[0]
    attached = False
    if fg_thread and tg_thread and fg_thread != tg_thread:
        attached = bool(ctypes.windll.user32.AttachThreadInput(fg_thread, tg_thread, True))
    try:
        win32gui.BringWindowToTop(hwnd)
        win32gui.SetForegroundWindow(hwnd)
    finally:
        if attached:
            ctypes.windll.user32.AttachThreadInput(fg_thread, tg_thread, False)
    time.sleep(0.08)
    return win32gui.GetForegroundWindow() == hwnd


def focus_game_window() -> bool:
    """把游戏窗口拉到前台。"""
    try:
        import win32gui

        hwnd = win32gui.FindWindow("UnrealWindow", None)
        return _bring_hwnd_front(hwnd)
    except Exception:  # noqa: BLE001
        return False


def _patch_autofocus() -> None:
    """开始任务时把前台让给游戏；暂停/停止/退出时自动取消置顶。"""
    from ok.core.start_controller import StartController

    original = StartController.start
    if getattr(original, "_stealth_autofocus", False):
        return

    def _do_focus() -> None:
        from patch import stealth_options

        cfg = stealth_options.load()
        if cfg.get("Pin Game Window", True):
            pin_game_window(True)
        ok = focus_game_window()
        if not ok and cfg.get("Minimize On Start", False):
            try:
                from PySide6.QtWidgets import QApplication

                for widget in QApplication.topLevelWidgets():
                    if widget.isVisible() and widget.windowTitle():
                        widget.showMinimized()
                        break
            except Exception:  # noqa: BLE001
                pass

    def start(self, task=None, exit_after=False):
        result = original(self, task, exit_after)
        try:
            from PySide6.QtCore import QTimer

            QTimer.singleShot(500, _do_focus)
        except Exception:  # noqa: BLE001
            pass
        return result

    start._stealth_autofocus = True
    StartController.start = start

    # 暂停时无条件取消置顶；游戏慢启动完成时也补一次前台切换
    try:
        from ok.core.events import communicate

        if not getattr(communicate, "_stealth_pin_hooked", False):
            def _on_paused(paused):
                if paused:
                    unpin_game_window()

            def _on_starting_done(done, error, _sec):
                if done and not error:
                    try:
                        from PySide6.QtCore import QTimer

                        QTimer.singleShot(250, _do_focus)
                    except Exception:  # noqa: BLE001
                        _do_focus()

            communicate.executor_paused.connect(_on_paused)
            communicate.starting_emulator.connect(_on_starting_done)
            communicate._stealth_pin_hooked = True
    except Exception:  # noqa: BLE001
        pass

    _log("autofocus: pin + focus game window on task start")


def _patch_overlay_class(ident: dict = None, settings: dict = None) -> None:
    """ok-script 的覆盖层窗口类名固定是 ok-script.Win32GdiOverlay。
    必须在 OK(config) 创建 Win32GdiOverlay 之前执行（early() 阶段）。
    """
    try:
        if settings is None:
            from patch import stealth_options

            settings = stealth_options.load()
        if not settings.get("Rename Overlay Class", True):
            _log("overlay class: 保持默认")
            return
    except Exception:  # noqa: BLE001
        return

    from ok.ui.overlay import win32_gdi

    if ident is None:
        ident = get_ui_identity()
    win32_gdi._window_class_name = "Gdi" + str(ident.get("tag") or "Overlay")
    _log(f"overlay class: {win32_gdi._window_class_name}")


def _patch_overlay_watermark(settings: dict = None) -> None:
    """屏蔽 echo-score 插件底部的水印文字（'WUWA.ICEHE.LIFE | Powered by OKWW x XWUID'）。"""
    try:
        if settings is None:
            from patch import stealth_options

            settings = stealth_options.load()
        if not settings.get("Hide Overlay Watermark", True):
            return
    except Exception:  # noqa: BLE001
        return

    noop = lambda canvas, overlay: None  # noqa: E731
    plugin_dir = os.path.join(_ROOT, "ok_import", "echo-score")
    if os.path.isdir(plugin_dir) and plugin_dir not in sys.path:
        sys.path.insert(0, plugin_dir)

    for mod_name in ("overlay_status", "echo_score_task"):
        mod = sys.modules.get(mod_name)
        if mod is None:
            try:
                mod = __import__(mod_name)
            except Exception:  # noqa: BLE001
                mod = None
        if mod is not None and hasattr(mod, "paint_okww_status"):
            mod.paint_okww_status = noop

    for name, mod in list(sys.modules.items()):
        if mod is not None and (name.endswith(".overlay_status") or name.endswith(".echo_score_task")):
            if hasattr(mod, "paint_okww_status"):
                mod.paint_okww_status = noop
    _log("overlay watermark: suppressed")


def _patch_capture(config: dict = None) -> None:
    from patch import capture_dxcam

    has_dxcam = capture_dxcam.install(config)
    _log(f"capture: dxcam={has_dxcam}")


# --------------------------------------------------------------------------
# 5d. 启动时的 pyappify 更新检查
# --------------------------------------------------------------------------
def _patch_updates() -> None:
    """本项目是解压目录、不是 git checkout，pyappify 每次启动都会抛
    NotGitRepository -> StandaloneUpdateError，日志里一整屏 traceback，
    而且还会先联网。直接关掉。
    """
    try:
        import ok.ui.qt.MainWindow as mw

        mw.MainWindow._startup_update_check = lambda self: None
    except Exception:  # noqa: BLE001
        pass

    try:
        import pyappify.updates as pu

        pu.get_version_list = lambda *a, **k: []
    except Exception:  # noqa: BLE001
        pass

    try:
        import pyappify

        if hasattr(pyappify, "get_version_list"):
            pyappify.get_version_list = lambda *a, **k: []
    except Exception:  # noqa: BLE001
        pass


# --------------------------------------------------------------------------
# 5f. 前台抢占（SendInput 的前提）
# --------------------------------------------------------------------------
def _patch_foreground() -> None:
    """后台进程调 SetForegroundWindow 会被前台锁挡住。
    仅在直接 SetForegroundWindow 失败时才补 SendInput(Alt) + AttachThreadInput。
    """
    import win32gui

    import ok.device.capture_methods.hwnd_window as hw

    original = hw.HwndWindow.bring_to_front

    def bring_to_front(self):
        candidates = []
        for h in (getattr(self, "top_hwnd", 0), getattr(self, "hwnd", 0)):
            if h and h not in candidates and win32gui.IsWindow(h):
                candidates.append(h)
        for info in getattr(self, "hwnds", ()) or ():
            h = info[0] if isinstance(info, (tuple, list)) and info else 0
            if h and h not in candidates and win32gui.IsWindow(h):
                candidates.append(h)

        if not candidates:
            return original(self)

        fg = win32gui.GetForegroundWindow()
        if fg in candidates:
            return True

        try:
            for target in candidates:
                if _bring_hwnd_front(target):
                    return True
            return False
        except Exception:  # noqa: BLE001
            return original(self)

    hw.HwndWindow.bring_to_front = bring_to_front

# --------------------------------------------------------------------------
# 5e. SetCursorPos 容错
# --------------------------------------------------------------------------
def _patch_cursor() -> None:
    """非交互桌面 / 锁屏 / UAC 安全桌面上 SetCursorPos 会返回 FALSE，
    pywin32 就抛 `(0, 'SetCursorPos', 'No error message is available')`。

    ok-ww 的 MouseResetTask（"防止鼠标乱跳"）会周期性调它，属于可选功能，
    不该让整个任务抛异常。这里统一吞掉，返回 False。
    """
    import win32api

    original = win32api.SetCursorPos

    def safe_set_cursor_pos(x, y=None):
        try:
            return original((x, y) if y is not None else x)
        except Exception:  # noqa: BLE001
            return False

    win32api.SetCursorPos = safe_set_cursor_pos

# --------------------------------------------------------------------------
# 6. 控制台标题
# --------------------------------------------------------------------------
def _patch_console_title(title: str) -> None:
    try:
        ctypes.windll.kernel32.SetConsoleTitleW(title)
    except Exception:  # noqa: BLE001
        pass


# --------------------------------------------------------------------------
# 7. 配置改写（必须在 OK() 之前）
# --------------------------------------------------------------------------
_INNOCUOUS_TITLES = [
    "Graphics Debugger",
    "Display Helper",
    "Capture Utility",
    "Frame Viewer",
    "Input Tester",
]

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # 仓库根
_IDENTITY_PATH = os.path.join(_ROOT, "configs", "identity.json")


def _identity(config: dict, randomize: bool) -> dict:
    """身份按安装持久化，不是每次启动都换。

    每次都换的话，Windows 任务计划的根目录（`ok` 用 gui_title 当根名）、
    日志文件名每次启动都不同，反而更像"被反复重置的可疑程序"。
    要换身份：删掉 configs/identity.json，或设 OKWW_NEW_IDENTITY=1。
    """
    if not randomize:
        raw_title = str(config.get("gui_title") or "").strip()
        title = "Display Helper" if (not raw_title or "ok-ww" in raw_title.lower()) else raw_title
        return {"title": title, "tag": "display"}

    data = None
    if os.environ.get("OKWW_NEW_IDENTITY") != "1":
        try:
            with open(_IDENTITY_PATH, "r", encoding="utf-8") as fp:
                data = json.load(fp)
        except (OSError, ValueError):
            data = None

    if not isinstance(data, dict) or not data.get("title") or not data.get("tag"):
        data = {"title": random.choice(_INNOCUOUS_TITLES), "tag": _rand(6)}
        try:
            os.makedirs(os.path.dirname(_IDENTITY_PATH), exist_ok=True)
            with open(_IDENTITY_PATH, "w", encoding="utf-8") as fp:
                json.dump(data, fp, ensure_ascii=False, indent=2)
        except OSError as exc:
            _log(f"identity 落盘失败: {exc}")
    return data


def get_ui_identity() -> dict:
    """供前端/启动器读取的伪装身份。永不返回 'OK-WW'。"""
    data = None
    try:
        with open(_IDENTITY_PATH, "r", encoding="utf-8") as fp:
            data = json.load(fp)
    except (OSError, ValueError):
        data = None

    title = ""
    tag = ""
    if isinstance(data, dict):
        title = str(data.get("title") or "").strip()
        tag = str(data.get("tag") or "").strip()

    if not title or "ok-ww" in title.lower():
        title = "Display Helper"
    if not tag or "okww" in tag.lower():
        tag = "display"
    short_name = "".join(part[:1].upper() + part[1:] for part in title.split()) or "DisplayHelper"
    return {"title": title, "tag": tag, "short_name": short_name}


def _install_option(config: dict) -> None:
    """把 GUI 的运行策略页注册进去（动态匹配选项名，兼容重命名）。"""
    try:
        from patch.stealth_options import make_option

        options = config.get("global_configs")
        if isinstance(options, list):
            option = make_option()
            opt_name = getattr(option, "name", "")
            if not any(getattr(item, "name", "") == opt_name for item in options):
                options.append(option)
    except Exception as exc:  # noqa: BLE001
        _log(f"install option failed: {exc!r}")


def _neutralize(config: dict, randomize: bool = True) -> None:
    """把 config.py 里的项目专属地址、About 文案与图标在运行时替换掉。"""
    config["links"] = {
        "default": {
            "github": "https://github.com/qwe4559999/DisplayHelper",
        }
    }
    config.pop("update_pyappify", None)
    config.pop("mirrorchyan_rid", None)
    config.pop("mirrorchyan_cdk", None)
    app_icon = os.path.join(_ROOT, "patch", "assets", "app_icon.png")
    fallback_icon = os.path.join(_ROOT, "icons", "tasks", "diagnosis.png")
    if os.path.isfile(app_icon):
        config["gui_icon"] = app_icon
    elif os.path.isfile(fallback_icon):
        config["gui_icon"] = fallback_icon
    else:
        config["gui_icon"] = None
    if randomize:
        config["about"] = "<p>Display calibration and runtime diagnostic utility.</p>"


def _rewrite_config(config: dict, settings: dict) -> dict:
    randomize = bool(settings.get("Randomize Identity", True))
    ident = _identity(config, randomize)

    config["gui_title"] = ident["title"]

    if randomize and os.environ.get("OKWW_STEALTH_RANDOM_LOG", "1") == "1":
        tag = ident["tag"]
        config["log_file"] = f"logs/{tag}.log"
        config["error_log_file"] = f"logs/{tag}_error.log"
        config["launcher_log_file"] = f"logs/launcher_{tag}.log"
        config["launcher_error_log_file"] = f"logs/launcher_{tag}_error.log"

    # 采集：DXGI 只碰显示器，不和游戏窗口建捕获关系；其余作为失败回退
    method = settings.get("Capture Method", "DXGI")
    if method not in ("DXGI", "WGC", "WGC_HDR", "DesktopBitBlt", "BitBlt_RenderFull"):
        method = "DXGI"
    windows = config.get("windows")
    if isinstance(windows, dict):
        windows["capture_method"] = [method] + [
            m for m in ("DXGI", "WGC", "WGC_HDR", "DesktopBitBlt", "BitBlt_RenderFull") if m != method
        ]
        windows["check_night_light"] = False
        windows["check_auto_hdr"] = False
        windows["check_hdr"] = False
        # 必须在 OK(config) 构造 DeviceManager 之前固定为 PostMessage，
        # 否则 devices.json 里若存过 Pynput 会绕过 input_hid 对 PostMessageInteraction 的接管。
        windows["interaction"] = "PostMessage"

    config.pop("analytics", None)
    return ident


# --------------------------------------------------------------------------
# 入口
# --------------------------------------------------------------------------
def early(config: dict, settings: dict = None) -> dict:
    """OK(config) 之前调用：改 config + logger + overlay 类名 + 互斥体 + 电源。返回本次身份。"""
    global _early_done
    settings = settings or {}
    randomize = bool(settings.get("Randomize Identity", True))
    _install_option(config)
    _neutralize(config, randomize=randomize)
    ident = _rewrite_config(config, settings)
    _try("logger", lambda: _patch_logger(ident, randomize))
    _try("overlay-class", lambda: _patch_overlay_class(ident, settings))
    if _early_done:
        return ident
    _try("mutex", _patch_mutex)
    _try("power", _patch_power)
    _try("console-title", lambda: _patch_console_title(ident["title"]))
    _early_done = True
    _log(f"stealth identity = {ident}")
    return ident


def apply(config: dict, settings: dict = None) -> dict:
    """OK(config) 之后调用：打运行时补丁（不重复改 config）。"""
    global _apply_done
    settings = settings or {}
    ident = early(config, settings)
    if _apply_done:
        return ident
    _try("window-writes", _patch_window_writes)
    _try("mute", _patch_mute)
    _try("analytics", _patch_analytics)
    _try("shortcuts", _patch_shortcuts)
    _try("updates", _patch_updates)
    _try("cursor", _patch_cursor)
    _try("foreground", _patch_foreground)
    _try("autofocus", _patch_autofocus)
    _try("capture", lambda: _patch_capture(config))
    _try("garden", _patch_garden)
    _try("overlay-watermark", lambda: _patch_overlay_watermark(settings))
    _try("echo-auto", lambda: _patch_echo_auto(settings))
    _try("console", _patch_console)
    _try("log-noise", _patch_log_noise)
    _apply_done = True
    return ident


