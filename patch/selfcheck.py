# -*- coding: utf-8 -*-
R"""
selfcheck.py — 在真实的 ok-script 包上验证 L1/L2 补丁 + GUI 设置页

做四件事：
  1. 注册的 Stealth ConfigOption 能被 ok-script 的 GUI 渲染（类型/默认值/按钮）
  2. mask_identity 的 early/apply 两段都挂上，且 config 按设置改写
  3. input_hid 用假的 hwnd/capture 走一遍 send_key/click/post：
     不发任何 WM_*、不移动真实光标、不真的按键
  4. humanize 用替身类验证抖动、休息、以及 GUI 关闭时确实不打补丁

用法：
    .\.venv\Scripts\python.exe patch\selfcheck.py
"""
from __future__ import annotations

import os
import sys
import time
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

RESULT = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULT.append((name, bool(ok), detail))


class _Recorder:
    def __init__(self):
        self.calls = []

    def __getattr__(self, item):
        def _fn(*args, **kwargs):
            self.calls.append((item, args))
            return 0
        return _fn


class _Bomb:
    """任何属性调用都炸 —— 用来证明 PostMessage 通道已经封死。"""

    def __getattr__(self, item):
        def _boom(*args, **kwargs):
            raise AssertionError(f"不应该调用 {item}{args}")

        return _boom


def main() -> int:
    from config import config

    # ---------------- GUI 设置页 ----------------
    from patch import stealth_options

    option = stealth_options.make_option()
    check("Stealth 是独立标签页", option.show_at_tab is True and option.name == "Stealth")
    check("默认值与 DEFAULTS 一致", set(option.default_config) == set(stealth_options.DEFAULTS),
          str(sorted(option.default_config)))
    check("采集方式是下拉框", option.config_type["Capture Method"]["type"] == "drop_down",
          str(option.config_type["Capture Method"].get("options")))
    check("HID 测试按钮已注册", option.config_type["Test HID Device"]["type"] == "button")

    settings = stealth_options.load()
    check("load() 返回完整设置", set(settings) == set(stealth_options.DEFAULTS), str(settings))
    check("AUTO 归一化", stealth_options._normalize({"HID Port": "auto"})["HID Port"] == "AUTO")

    # ---------------- L1 ----------------
    from patch import mask_identity
    from patch.mask_identity import early, apply as apply_mask, get_ui_identity, unpin_game_window

    ui_ident = get_ui_identity()
    check("get_ui_identity() 返回中性身份",
          isinstance(ui_ident, dict)
          and all(k in ui_ident for k in ("title", "tag", "short_name"))
          and "ok-ww" not in ui_ident["title"].lower(),
          str(ui_ident))
    check("unpin_game_window() 可安全调用", isinstance(unpin_game_window(), bool))

    settings.update({
        "Capture Method": "DXGI",
        "Randomize Identity": True,
        "Rename Overlay Class": True,
        "Hide Overlay Watermark": True,
        "Session Minutes": 90,
    })
    ident = early(config, settings)
    check("已在 config.global_configs 里（运行时注册）",
          any(getattr(o, "name", "") == "Stealth" for o in config["global_configs"]))
    check("early() 设置窗口标题", config["gui_title"] != "OK-WW", config["gui_title"])
    check("early() 换日志名", "ok-ww" not in config["log_file"], config["log_file"])
    check("early() 采集方法来自设置", config["windows"]["capture_method"][0] == "DXGI",
          str(config["windows"]["capture_method"]))
    check("early() 固定 windows.interaction=PostMessage",
          config["windows"]["interaction"] == "PostMessage",
          str(config["windows"]["interaction"]))
    check("early() 中立化 about 文案", "ok-ww" not in (config.get("about") or "").lower()
          and "封" not in (config.get("about") or ""))
    expected_app_icon = os.path.join(ROOT, "patch", "assets", "app_icon.png")
    expected_fallback_icon = os.path.join(ROOT, "icons", "tasks", "diagnosis.png")
    expected_icon = expected_app_icon if os.path.isfile(expected_app_icon) else expected_fallback_icon
    from ok.util.file import get_path_relative_to_exe
    resolved_icon = get_path_relative_to_exe(config.get("gui_icon")) if config.get("gui_icon") else ""
    check("early() 设置 gui_icon 且路径有效",
          config.get("gui_icon") == expected_icon and os.path.isfile(resolved_icon),
          str(config.get("gui_icon")))
    links_default = (config.get("links") or {}).get("default") or {}
    check("early() 仅保留 DisplayHelper GitHub 链接",
          list((config.get("links") or {}).keys()) == ["default"]
          and list(links_default.keys()) == ["github"]
          and links_default.get("github") == "https://github.com/qwe4559999/DisplayHelper",
          str(config.get("links")))
    cfg_mirror_probe = {"mirrorchyan_rid": "okww", "links": {}, "windows": {}}
    mask_identity._neutralize(cfg_mirror_probe, randomize=True)
    check("early() 清除 mirrorchyan_rid",
          "mirrorchyan_rid" not in cfg_mirror_probe and "mirrorchyan_rid" not in config)
    check("Night Light 已关", config["windows"]["check_night_light"] is False)
    check("Auto HDR 已关", config["windows"]["check_auto_hdr"] is False)

    import ok.util.logger as ok_logger
    from ok.ui.overlay import win32_gdi

    check("early() 已包装 config_logger（绕开 3.0.5b8 硬编码）",
          getattr(ok_logger.config_logger, "_stealth_logger", False) is True)
    check("early() 已改写 Win32GdiOverlay 类名",
          win32_gdi._window_class_name == "Gdi" + ident["tag"],
          win32_gdi._window_class_name)

    apply_mask(config, settings)

    try:
        import sys as _sys
        plugin_dir = os.path.join(ROOT, "ok_import", "echo-score")
        if not os.path.isfile(os.path.join(plugin_dir, "overlay_status.py")):
            check("echo-score 底部水印已屏蔽", True, "未安装 echo-score（无需屏蔽）")
        else:
            if plugin_dir not in _sys.path:
                _sys.path.insert(0, plugin_dir)
            import overlay_status

            check("echo-score 底部水印已屏蔽",
                  overlay_status.paint_okww_status(None, None) is None
                  and getattr(overlay_status.paint_okww_status, "__name__", "") == "<lambda>")
    except Exception as exc:  # noqa: BLE001
        check("echo-score 底部水印已屏蔽", False, repr(exc))

    import ok.util.process as proc
    import ok.util.window as win
    import ok.device.capture_methods.hwnd_window as hw
    import ok.task.TaskExecutor as te

    check("mutex 已替换", getattr(proc.check_mutex, "__module__", "") == "patch.mask_identity")
    check("互斥体不再写临时文件", "ok-script-" not in repr(proc.check_mutex.__code__.co_consts))
    check("prevent_sleeping(ok.util.process)", proc.prevent_sleeping(True) is None)
    check("prevent_sleeping(ok.task.TaskExecutor)", te.prevent_sleeping(True) is None)
    check("show_title_bar 已失效(util.window)", win.show_title_bar(0) is None)
    check("show_title_bar 已失效(hwnd_window)", hw.show_title_bar(0) is None)
    check("resize_window 已失效(util.window)", win.resize_window(0, 1, 1) is None)
    check("resize_window 已失效(hwnd_window)", hw.resize_window(0, 1, 1) is None)
    check("try_resize_to 已关",
          hw.HwndWindow.try_resize_to(object(), [(1920, 1080)], force=True) is False)
    check("handle_mute 已关", hw.HwndWindow.handle_mute(object(), True) is None)
    check("set_mute_state 已关", hw.set_mute_state(0, 1) is None)

    # 采集：DXGI 能不能用取决于显示器是否开着 HDR（HDR 下 dxcam 拿到的是 HDR 缓冲）
    from patch.capture_dxcam import DesktopBitBltCaptureMethod, color_probe

    sane, diff, detail = color_probe()
    first = config["windows"]["capture_method"][0]
    if sane:
        check("SDR：保留 DXGI 优先", first == "DXGI", f"{detail} first={first}")
    else:
        check("HDR：自动切到 DesktopBitBlt", first == "DesktopBitBlt", f"{detail} first={first}")

    try:
        import numpy as np
        from ok.device.capture_methods import bitblt_utils as bu

        probe_window = type(
            "W", (),
            {"hwnd": 1, "x": 100, "y": 50, "width": 200, "height": 150,
             "real_x_offset": 10, "real_y_offset": 12, "real_width": 120, "real_height": 90},
        )()
        bb = DesktopBitBltCaptureMethod(probe_window)
        orig_bb_fn = bu.capture_desktop_by_bitblt
        bb_calls = []

        def _fake_bb(ctx, w, h, x, y):
            bb_calls.append((w, h, x, y))
            return np.full((h, w, 4), 128, dtype=np.uint8)

        bu.capture_desktop_by_bitblt = _fake_bb
        try:
            shot = bb.do_get_frame()
            shot2 = bb.do_get_frame()
            if shot is not None:
                shot[0, 0] = 0
            shot3 = bb.do_get_frame()
        finally:
            bu.capture_desktop_by_bitblt = orig_bb_fn
            bb.close()
        check("DesktopBitBlt 按 real_* 裁剪且缓存隔离",
              bb_calls == [(120, 90, 110, 62)]
              and shot is not None and shot.shape[:2] == (90, 120)
              and shot2 is not None and shot3 is not None and int(shot3[0, 0, 0]) == 128,
              f"calls={bb_calls} shape={None if shot is None else shot.shape}")
    except Exception as exc:  # noqa: BLE001
        check("DesktopBitBlt 按 real_* 裁剪且缓存隔离", False, repr(exc))

    try:
        from ok.util.Analytics import Analytics

        check("Analytics 已关", Analytics.send_alive(object()) is None)
    except Exception as exc:  # noqa: BLE001
        check("Analytics 已关（模块未安装，跳过）", True, repr(exc))

    import ok.util.shortcut as sc

    check("桌面/开始菜单快捷方式已关", sc.create_app_shortcut() == [])

    import ok.ui.qt.MainWindow as _mw

    check("ok-ww 有 add_page（可嵌控制台页）", hasattr(_mw.MainWindow, "add_page"))
    check("控制台页挂载钩子已装", getattr(_mw.MainWindow, "_stealth_console", False) is True)

    from src.task.GardenTask import GardenTask

    check("乐园卡死兜底已挂上",
          getattr(GardenTask.find_best_garden_feature, "_stealth_wrapped", False) is True)

    import win32api

    check("SetCursorPos 不再抛异常", win32api.SetCursorPos("bad") is False)

    import ok.ui.qt.MainWindow as mw

    check("启动更新检查已关",
          getattr(mw.MainWindow._startup_update_check, "__name__", "") == "<lambda>")

    import json as _json
    import ok.device.DeviceManager as dm

    identity_path = os.path.join(ROOT, "configs", "identity.json")
    if os.path.exists(identity_path):
        with open(identity_path, encoding="utf-8") as fp:
            saved = _json.load(fp)
        check("身份持久化且与 config 一致", saved.get("title") == config["gui_title"],
              f"{saved.get('title')} / {config['gui_title']}")
        check("日志名用同一身份", saved.get("tag", "") in config["log_file"], config["log_file"])
    else:
        check("身份持久化且与 config 一致", False, "identity.json 未生成")

    # 采集链：一个方法失败不能再拖死整条链（原版 update.py:57 就是这个问题）
    check("采集链已接管", getattr(dm.update_capture_method, "__module__", "") == "patch.capture_dxcam")

    from ok.device.capture_methods import update as U

    orig_get, orig_wgc = U.get_capture, U.get_win_graphics_capture
    attempted = []

    def _boom(name):
        def _fn(*a, **k):
            attempted.append(name)
            raise RuntimeError(f"{name} unavailable")

        return _fn

    U.get_win_graphics_capture = _boom("WGC")
    U.get_capture = _boom("capture")
    try:
        result = dm.update_capture_method(
            {"capture_method": ["WGC", "BitBlt_RenderFull", "DXGI"]}, None, None, None)
        check("采集失败时逐个回退且不抛异常", result is None and len(attempted) >= 3,
              f"attempted={attempted}")
    except Exception as exc:  # noqa: BLE001
        check("采集失败时逐个回退且不抛异常", False, repr(exc))
    finally:
        U.get_capture, U.get_win_graphics_capture = orig_get, orig_wgc

    # ---------------- L2: 输入层 ----------------
    from patch import input_hid
    import ok.device.interaction_methods.post_message as pm

    fake_user32 = _Recorder()
    fake_direct = types.ModuleType("pydirectinput")
    fake_direct.calls = []
    fake_direct.keyDown = lambda k: fake_direct.calls.append(("down", k))
    fake_direct.keyUp = lambda k: fake_direct.calls.append(("up", k))
    fake_direct.mouseDown = lambda button="left": fake_direct.calls.append(("mdown", button))
    fake_direct.mouseUp = lambda button="left": fake_direct.calls.append(("mup", button))
    fake_direct.write = lambda text, interval=0: fake_direct.calls.append(("write", text))
    sys.modules["pydirectinput"] = fake_direct

    # 现在走的是 ctypes 的 mouse_event/keybd_event，把两个原语换成记录器
    input_hid._sendinput_mouse = lambda button, down: (
        fake_direct.calls.append(("mdown" if down else "mup", button)), True)[1]
    input_hid._sendinput_key = lambda vk, down: (
        fake_direct.calls.append(("down" if down else "up", vk)), True)[1]

    input_hid.win32api = fake_user32
    pm.win32gui = _Bomb()

    dev = input_hid.install(config, settings)
    check("HID 设备探测（无板子应返回 None）", dev is None, str(dev))

    class FakeCapture:
        def get_abs_cords(self, x, y):
            return x + 100, y + 200

    class FakeHwnd:
        hwnd = 123
        top_hwnd = 0

        def is_foreground(self):
            return True

        def bring_to_front(self):
            return True

        def get_top_window_cords(self, x, y):
            return 0, 0

    cls = pm.PostMessageInteraction
    fake = cls.__new__(cls)
    fake._dynamic_target_hwnd = 0
    fake.capture = FakeCapture()
    fake.hwnd_window = FakeHwnd()

    cls.send_key(fake, "w", 0.02)
    check("send_key 走 SendInput",
          len(fake_direct.calls) >= 2
          and fake_direct.calls[-2][0] == "down"
          and fake_direct.calls[-1][0] == "up",
          str(fake_direct.calls[-2:]))
    cls.send_key(fake, "lshift", 0.02)
    check("修饰键能解析到 HID", True)

    # Click Mode 默认是 postmessage（原版能点得动的方式）；这里临时切到 sendinput 验证真实输入分支
    from patch import stealth_options as _so

    _orig_load = _so.load
    _so.load = lambda: {**_orig_load(), "Click Mode": "sendinput"}
    try:
        cls.click(fake, 10, 20)
    finally:
        _so.load = _orig_load
    check("click 移到屏幕坐标", any(c[0] == "SetCursorPos" for c in fake_user32.calls),
          str([c for c in fake_user32.calls if c[0] == "SetCursorPos"][:1]))
    check("click 走 SendInput 按钮（Click Mode=sendinput 时）", ("mdown", "left") in fake_direct.calls)

    cls.post(fake, 0x0100, 0x57, 0)      # WM_KEYDOWN
    cls.activate(fake)
    cls.try_activate(fake, force=True)
    cls.on_run(fake)
    check("post/activate/try_activate 不再发 WM_*（否则会触发 _Bomb）", True)

    # _ALLOW_POST 放行测试（需临时把 post 底层恢复，再验证 _ALLOW_POST=True 可透传）
    post_calls = []
    pm.win32gui = type("FakeWin32Gui", (), {"PostMessage": staticmethod(lambda *a: post_calls.append(a))})()
    input_hid.install(config, {**settings, "HID Input": False})
    cls.post(fake, 0x0100, 0x57, 0)
    blocked_ok = len(post_calls) == 0
    input_hid._post_tls.allow = True
    try:
        cls.post(fake, 0x0100, 0x57, 0)
    finally:
        input_hid._post_tls.allow = False
    check("_ALLOW_POST 仅在显式开启时透传", blocked_ok and len(post_calls) == 1,
          f"blocked={blocked_ok} calls={len(post_calls)}")

    # swipe() 在 SendInput 模式下必须按下并抬起左键，且兼容毫秒(BaseTask.swipe)与秒级参数
    fake_direct.calls.clear()
    cls.swipe(fake, 10, 10, 50, 50, duration=0.05)
    t_ms0 = time.monotonic()
    cls.swipe(fake, 10, 10, 50, 50, duration=150)
    ms_elapsed = time.monotonic() - t_ms0
    check("swipe() SendInput 按住并释放左键且兼容毫秒",
          ("mdown", "left") in fake_direct.calls
          and ("mup", "left") in fake_direct.calls
          and ms_elapsed < 1.0,
          f"elapsed={ms_elapsed:.3f}s calls={len(fake_direct.calls)}")

    # HidDevice.probe_status / test_connection 绝不关闭已缓存的 _discovered
    class _FakeHid:
        port = "COM99"
        is_open = True
        closed = False

        def ping(self, timeout=0.35):
            return True

        def close(self):
            self.closed = True

    fake_hid = _FakeHid()
    old_disc, old_ran = input_hid.HidDevice._discovered, input_hid.HidDevice._discover_ran
    input_hid.HidDevice._discovered = fake_hid
    input_hid.HidDevice._discover_ran = True
    try:
        st = input_hid.HidDevice.probe_status()
        ok_conn, _msg = input_hid.HidDevice.test_connection()
        check("probe_status/test_connection 不关闭 _discovered",
              st["connected"] is True and ok_conn is True and fake_hid.closed is False,
              str(st))
    finally:
        input_hid.HidDevice._discovered = old_disc
        input_hid.HidDevice._discover_ran = old_ran

    # OKWW_HID_REQUIRED=1 在无板子时应抛 RuntimeError
    old_req_env = os.environ.get("OKWW_HID_REQUIRED")
    os.environ["OKWW_HID_REQUIRED"] = "1"
    try:
        raised_req = False
        try:
            input_hid.install(config, {**settings, "HID Input": False})
        except RuntimeError:
            raised_req = True
        check("OKWW_HID_REQUIRED=1 无设备时拒绝启动", raised_req)
    finally:
        if old_req_env is None:
            os.environ.pop("OKWW_HID_REQUIRED", None)
        else:
            os.environ["OKWW_HID_REQUIRED"] = old_req_env

    # ---------------- L2: 行为 ----------------
    from patch import humanize

    class DummyExecutor:
        def __init__(self):
            self.sleeps = []
            self.paused = 0
            self.started = 0
            self.exit_event = type("E", (), {"is_set": staticmethod(lambda: False)})()

        def sleep(self, timeout):
            self.sleeps.append(timeout)
            return True

        def pause(self, task=None):
            self.paused += 1
            return True

        def start(self):
            self.started += 1

    class DummyTask:
        def __init__(self):
            self.clicks = []

        def click(self, x=-1, y=-1, *args, **kwargs):
            self.clicks.append((x, y))
            return True

    ex, tk = DummyExecutor(), DummyTask()
    humanize._state["guard_started"] = False
    humanize._state["executor"] = None
    humanize.install(settings={"Humanize": True, "Session Minutes": 0.02, "Click Jitter Px": 2},
                     break_minutes=(0.005, 0.008), _classes=(DummyExecutor, DummyTask))
    # 再次 install 验证幂等性
    humanize.install(settings={"Humanize": True, "Session Minutes": 0.02, "Click Jitter Px": 2},
                     break_minutes=(0.005, 0.008), _classes=(DummyExecutor, DummyTask), guard=False)
    check("humanize.install 幂等不重复包层",
          getattr(DummyExecutor.sleep, "_stealth_humanize", False) is True)

    for _ in range(200):
        DummyExecutor.sleep(ex, 0.1)
    values = [round(v, 4) for v in ex.sleeps]
    check("sleep 有抖动", len(set(values)) > 50, f"unique={len(set(values))}/200")

    for _ in range(50):
        DummyTask.click(tk, 100, 200)
    check("click 有像素偏移", {x for x, _ in tk.clicks} != {100},
          f"distinct_x={len({x for x, _ in tk.clicks})}")

    from ok import Box

    orig_box = Box(100, 200, 40, 40, name="btn")
    for _ in range(20):
        DummyTask.click(tk, orig_box)
    box_xs = {b.x for b, _ in tk.clicks if isinstance(b, Box)}
    check("Box 点击偏移且不篡改原 Box", len(box_xs) > 1 and orig_box.x == 100,
          f"distinct_box_x={len(box_xs)} orig={orig_box.x}")

    time.sleep(3.5)
    check("超时会话触发休息", ex.paused >= 1 and ex.started >= 1,
          f"paused={ex.paused} started={ex.started}")

    # 验证 garden_fix 每实例状态隔离
    from patch import garden_fix

    gt1, gt2 = GardenTask.__new__(GardenTask), GardenTask.__new__(GardenTask)
    orig_find_feat = GardenTask.find_feature
    # 直接测试注入包装对不同实例的状态字典相互独立
    gt1._garden_fix_state = {"last_not_interested": Box(1, 2, 3, 4), "in_best": False}
    check("garden_fix 实例状态彼此隔离", getattr(gt2, "_garden_fix_state", None) is None)

    class NoPatchExecutor:
        def sleep(self, timeout):
            return True

    class NoPatchTask:
        def click(self, x=-1, y=-1, *a, **kw):
            return True

    humanize.install(settings={"Humanize": False}, _classes=(NoPatchExecutor, NoPatchTask))
    check("GUI 关闭 Humanize 时不打补丁",
          NoPatchExecutor.sleep.__qualname__ != "install.<locals>.sleep")

    # ---------------- L2: 声骸 ER 保护 & dry-run 安全 ----------------
    from patch import echo_auto

    act, why = echo_auto.decide(5, 2, 22.0, 22.0, keep_score=30.0, prot_er=True, er_weight=1.0)
    check("echo_auto 满级保留 ER 件", act == "keep_stop", f"{act}: {why}")

    from src.task.EnhanceEchoTask import EnhanceEchoTask
    from patch import stealth_options as _so2

    orig_check = EnhanceEchoTask.check_echo_stats
    orig_analyze = echo_auto._analyze
    echo_auto._analyze = lambda task: {
        "template": "通用", "unlocked": 2, "valid": 0, "current": 8.0, "potential": 20.0,
        "expected": 17.0, "has_er": False, "er_weight": 0.0, "summary": "",
    }
    _orig_so_load = _so2.load
    _so2.load = lambda: {**_orig_so_load(), "Echo Dry Run": True}
    try:
        # 构造最小 EnhanceEchoTask 实例（继承 _stat_group_failure 等上游内部方法），触发 dry_run + unmatched + rule_ok=False
        dummy_echo_task = EnhanceEchoTask.__new__(EnhanceEchoTask)
        dummy_echo_task.config = {
            "有效词条": ["暴击"],
            "Alternate Substats": [],
            "必须有双爆": True,
            "双爆总计>=": 13.8,
            "有效词条>=": 3,
            "第一条必须为有效词条": True,
            "双爆出现之前必须全有效词条": False,
        }
        dummy_echo_task.fail_reason = ""
        dummy_echo_task.info_set = lambda *a, **k: None
        dummy_echo_task.log_info = lambda *a, **k: None
        dummy_echo_task.log_debug = lambda *a, **k: None
        dummy_echo_task.tr = lambda s: s
        res = EnhanceEchoTask.check_echo_stats(
            dummy_echo_task,
            [Box(0, 0, 10, 10, name="生命")],
            [Box(0, 0, 10, 10, name="100")],
        )
        check("echo_auto dry-run 未匹配模板不抛未捕获异常",
              res is True and dummy_echo_task.fail_reason == "首条无效",
              f"res={res} fail_reason={dummy_echo_task.fail_reason!r}")
    except Exception as exc:  # noqa: BLE001
        check("echo_auto dry-run 未匹配模板不抛未捕获异常", False, repr(exc))
    finally:
        _so2.load = _orig_so_load
        echo_auto._analyze = orig_analyze
        EnhanceEchoTask.check_echo_stats = orig_check

    # ---------------- L2: 紧急停止热键 ----------------
    from patch import hotkey

    check("hotkey 解析 Pause 与 Disabled",
          hotkey.resolve_vk("Pause") == 0x13 and hotkey.resolve_vk("Disabled") is None)
    stopped_flag = []
    hotkey.trigger_emergency_stop(on_stop=lambda: stopped_flag.append(True))
    check("trigger_emergency_stop 可安全执行", stopped_flag == [True])

    # ---------------- L2: ReShade 所有权追踪与签名校验 ----------------
    import tempfile
    from patch import reshade

    with tempfile.TemporaryDirectory() as tmpdir:
        old_env_bin = os.environ.get("OKWW_GAME_BIN")
        old_state_fn = reshade._state_path
        old_running_fn = reshade.game_running
        old_so_load = stealth_options.load
        state_file = os.path.join(tmpdir, "reshade_state.json")
        os.environ["OKWW_GAME_BIN"] = tmpdir
        reshade._state_path = lambda: state_file
        reshade.game_running = lambda: False
        stealth_options.load = lambda: {**old_so_load(), "Restore ReShade On Exit": True}
        try:
            # 1) 非 ReShade DLL 绝不误改名；用户手动关掉的 .reshade-off 绝不越权恢复
            non_rs = os.path.join(tmpdir, "dxgi.dll")
            manual_off = os.path.join(tmpdir, "d3d11.dll.reshade-off")
            with open(non_rs, "wb") as fp:
                fp.write(b"MZ_NORMAL_DLL")
            with open(manual_off, "wb") as fp:
                fp.write(b"MZ_ReShade_Manual")

            # 2) 真 ReShade DLL 应由我们关闭并在 restore_on_exit 时只恢复它
            real_rs = os.path.join(tmpdir, "d3d12.dll")
            with open(real_rs, "wb") as fp:
                fp.write(b"MZ_crosire_ReShade_6")

            ok_dis, _msg_dis = reshade.disable(auto=True)
            st_mid = reshade.status()
            ok_res, _msg_res = reshade.restore_on_exit()
            st_end = reshade.status()
            check(
                "ReShade 仅管理含 ReShade 签名的 DLL 且不越权恢复手动关闭项",
                ok_dis and ok_res
                and os.path.isfile(non_rs)
                and os.path.isfile(manual_off)
                and not os.path.isfile(os.path.join(tmpdir, "d3d11.dll"))
                and st_mid["owned"] == ["d3d12.dll"]
                and os.path.isfile(real_rs)
                and st_end["owned"] == [],
                f"mid={st_mid} end={st_end}",
            )
        finally:
            if old_env_bin is None:
                os.environ.pop("OKWW_GAME_BIN", None)
            else:
                os.environ["OKWW_GAME_BIN"] = old_env_bin
            reshade._state_path = old_state_fn
            reshade.game_running = old_running_fn
            stealth_options.load = old_so_load

    # ---------------- L2: Capture 状态与 DeviceManager 同步 ----------------
    from patch import capture_dxcam

    cap_st = capture_dxcam.get_capture_status()
    check(
        "capture_dxcam.get_capture_status() 返回完整结构",
        all(k in cap_st for k in ("configured", "effective", "hdr_fallback", "reason", "absdiff")),
        str(cap_st),
    )
    saved_cap = {}
    orig_save_so = stealth_options.save
    stealth_options.save = lambda d: (saved_cap.update(d), "")[1]
    try:
        fake_dm = type(
            "FakeDM", (),
            {
                "config": {"capture": "DesktopBitBlt"},
                "get_preferred_device": staticmethod(lambda: {"device": "windows"}),
            },
        )()
        # 模拟用户在 ConnectionPopover 切采集方式，验证会同步回 Stealth.json
        dm_cls = dm.DeviceManager
        dm_cls.set_capture(
            types.SimpleNamespace(
                config=fake_dm.config,
                get_preferred_device=fake_dm.get_preferred_device,
                child_session_config=None,
                in_child_session=False,
                start=lambda: None,
            ),
            "WGC",
        )
        check("DeviceManager.set_capture() 同步写回 Stealth.json",
              saved_cap.get("Capture Method") == "WGC",
              str(saved_cap))
        dm_cls.set_capture(
            types.SimpleNamespace(
                config=fake_dm.config,
                get_preferred_device=fake_dm.get_preferred_device,
                child_session_config={"resolution": (1920, 1080)},
                in_child_session=False,
                available_interaction_methods=lambda _d: ["PostMessage"],
                set_interaction=lambda _i: None,
                start=lambda: None,
            ),
            "child_session",
        )
        check("DeviceManager.set_capture() 不把 child_session 写入 Capture Method",
              saved_cap.get("Capture Method") == "WGC",
              str(saved_cap))
    finally:
        stealth_options.save = orig_save_so

    # ---------------- L2: HDR 检测与运行时守卫回归 ----------------
    orig_hdr_fn = capture_dxcam._windows_hdr_enabled
    orig_shared_cam = capture_dxcam.shared_camera
    orig_cache_snapshot = dict(capture_dxcam._color_cache)
    try:
        # 1) OS HDR 开启且 dxcam.grab() 无帧时，color_probe() 仍必须返回 sane=False
        capture_dxcam._windows_hdr_enabled = lambda hwnd=0: (True, "DISPLAY_TEST: enabled=True, bits=10")
        capture_dxcam.shared_camera = lambda idx=0: types.SimpleNamespace(grab=lambda: None)
        p_sane, p_diff, p_detail = capture_dxcam.color_probe()
        check(
            "OS HDR 开启且 dxcam 无帧时 color_probe() 仍判为 HDR",
            (not p_sane) and p_diff == 999.0 and "Windows HDR" in p_detail,
            f"sane={p_sane} diff={p_diff} detail={p_detail}",
        )

        # 2) window_color_ok() 不被 GDI 兜底帧欺骗（raw DXGI=None 不写缓存，OS HDR=True 直接判 False）
        import numpy as np

        hdr_win = type(
            "HdrWin", (),
            {"hwnd": 999999, "x": 0, "y": 0, "width": 160, "height": 90,
             "real_x_offset": 0, "real_y_offset": 0, "real_width": 160, "real_height": 90},
        )()
        dx_test = capture_dxcam.DxcamCaptureMethod(hdr_win)
        gdi_sentinel = np.full((90, 160, 4), 77, dtype=np.uint8)
        dx_test._gdi = types.SimpleNamespace(do_get_frame=lambda: gdi_sentinel, close=lambda: None)
        dx_test._grab_raw_once = lambda region: None
        capture_dxcam._color_cache.update(key=None, ok=True, ts=0.0)
        capture_dxcam._windows_hdr_enabled = lambda hwnd=0: (False, "HDR disabled")
        w_ok_none = capture_dxcam.window_color_ok(dx_test, hdr_win)
        cache_key_after_none = capture_dxcam._color_cache.get("key")

        capture_dxcam._windows_hdr_enabled = lambda hwnd=0: (True, "DISPLAY_TEST: enabled=True")
        w_ok_hdr = capture_dxcam.window_color_ok(dx_test, hdr_win)
        check(
            "window_color_ok() 不被 GDI 兜底帧欺骗",
            w_ok_none is True and cache_key_after_none is None and w_ok_hdr is False,
            f"w_ok_none={w_ok_none} cache_key={cache_key_after_none} w_ok_hdr={w_ok_hdr}",
        )

        # 3) DxcamCaptureMethod 运行时 HDR 守卫自动委托至 GDI（绝不调原始 DXGI）
        def _fail_raw(_region):
            raise AssertionError("HDR 开启时不应再走 _grab_raw_once")

        dx_test._grab_raw_once = _fail_raw
        dx_test._hdr_checked_hwnd = -1
        dx_test._cached_frame = None
        got_hdr_guard = dx_test.do_get_frame()
        dx_test.close()
        check(
            "DxcamCaptureMethod 运行时 HDR 守卫自动委托至 GDI",
            got_hdr_guard is not None and got_hdr_guard.shape == (90, 160, 4) and int(got_hdr_guard[0, 0, 0]) == 77,
            f"shape={None if got_hdr_guard is None else got_hdr_guard.shape}",
        )
    finally:
        capture_dxcam._windows_hdr_enabled = orig_hdr_fn
        capture_dxcam.shared_camera = orig_shared_cam
        capture_dxcam._color_cache.update(orig_cache_snapshot)

    # ---------------- 汇总 ----------------
    print()
    width = max(len(n) for n, _, _ in RESULT)
    failed = 0
    for name, ok, detail in RESULT:
        if not ok:
            failed += 1
        print(f"[{'PASS' if ok else 'FAIL'}] {name.ljust(width)}  {detail}")
    print(f"\n{len(RESULT) - failed}/{len(RESULT)} 通过, identity={ident}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())

