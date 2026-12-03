# -*- coding: utf-8 -*-
"""
stealth_options.py — 运行策略配置（单一数据源）

通过 ok-script 的 ConfigOption 注册为侧边栏独立页（configs/Stealth.json），
同时支持独立恢复窗口直接挂载同一套 ConfigSection，彻底消除双份表单漂移。

修改后需重启主程序生效。
"""
from __future__ import annotations

import json
import os
import threading

__all__ = [
    "DEFAULTS",
    "DESCRIPTIONS",
    "DISPLAY_LABELS",
    "DISPLAY_NAME",
    "apply_chinese_labels",
    "make_option",
    "make_standalone_settings_widget",
    "load",
    "save",
]

DISPLAY_NAME = "运行策略"
DISPLAY_LABELS = {
    "HID Input": "启用 USB HID 硬件输入",
    "HID Port": "HID 串口号",
    "Require HID Device": "强制要求 HID 设备",
    "Test HID Device": "HID 设备探测",
    "Click Mode": "点击投递模式",
    "Emergency Stop Hotkey": "全局紧急停止热键",
    "Humanize": "启用拟人行为抖动",
    "Session Minutes": "单次连续运行上限（分钟）",
    "Click Jitter Px": "点击坐标偏移半径（像素）",
    "Capture Method": "画面采集方式",
    "Disable ReShade": "启动前自动关闭 ReShade",
    "Restore ReShade On Exit": "退出时自动恢复 ReShade",
    "Pin Game Window": "任务启动时置顶游戏窗口",
    "Minimize On Start": "置顶失败时自动最小化主窗口",
    "Randomize Identity": "启用持久化中性窗口身份",
    "Rename Overlay Class": "使用中性覆盖层窗口类名",
    "Hide Overlay Watermark": "隐藏画面底部插件水印",
}
_OPTION_NAME = "Stealth"
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_CONFIG_REL_PATH = os.path.join(_ROOT, "configs", f"{_OPTION_NAME}.json")

CAPTURE_METHODS = ("DXGI", "DesktopBitBlt", "WGC", "WGC_HDR", "BitBlt_RenderFull")
CLICK_MODES = ("sendinput", "postmessage")
HOTKEY_OPTIONS = ("Pause", "F12", "F10", "Disabled")

DEFAULTS = {
    "HID Input": True,
    "HID Port": "AUTO",
    "Require HID Device": False,
    "Capture Method": "DXGI",
    "Click Mode": "sendinput",
    "Emergency Stop Hotkey": "Pause",
    "Disable ReShade": True,
    "Restore ReShade On Exit": True,
    "Echo Dry Run": True,
    "Echo Keep Score": 30.0,
    "Echo Settle Ms": 300,
    "Echo Protect ER": True,
    "Echo Expect Ratio": 0.78,
    "Humanize": True,
    "Session Minutes": 90,
    "Click Jitter Px": 2,
    "Randomize Identity": True,
    "Pin Game Window": True,
    "Rename Overlay Class": True,
    "Hide Overlay Watermark": True,
    "Minimize On Start": False,
}

DESCRIPTIONS = {
    "HID Input": "优先通过 USB HID 硬件或 SendInput 投递输入；关闭后仅保留基础回退模式。",
    "HID Port": "HID 串口号（例如 COM5）；填写 AUTO 时自动扫描并探测设备。",
    "Require HID Device": "开启后未检测到硬件板时拒绝启动，避免静默回退到软件输入。",
    "Capture Method": "DXGI 仅采集桌面合成帧；WGC / BitBlt 会对目标窗口建立捕获会话。",
    "Click Mode": "sendinput=前台真实输入队列（推荐，需窗口置前）；postmessage=后台窗口消息。此项修改后实时生效。",
    "Emergency Stop Hotkey": "全局紧急暂停/恢复热键（修改后重启生效），前台输入模式下可一键夺回键鼠控制权。",
    "Disable ReShade": "启动前通过 PE 特征检测游戏目录中的 ReShade 代理 DLL（d3d12/dxgi/d3d11）并临时改名，避免画质滤镜影响识别。",
    "Restore ReShade On Exit": "主程序退出时仅恢复由本程序自动关闭的 ReShade 代理（不影响你手动禁用的 DLL；游戏运行中自动跳过）。",
    "Echo Dry Run": "仅记录评分建议，不接管或改变原有强化留弃行为。",
    "Echo Keep Score": "满级后低于此分值建议弃置（50 分制：40+极品 / 35+优秀 / 30+良好 / 20+及格）。",
    "Echo Settle Ms": "读取词条前的稳定等待时间（毫秒），适当调高可减少动画滚动造成的 OCR 误读。",
    "Echo Protect ER": "含『共鸣效率』副词条且模板看重充能的声骸优先保留，满足硬性循环阈值。",
    "Echo Expect Ratio": "期望分折算系数（0.50–1.00），用于将理论上限折算为更贴近实际期望的分值。",
    "Humanize": "为等待间隔添加随机抖动、点击坐标微偏移，并在超长运行时自动休息。",
    "Session Minutes": "单次连续运行上限（分钟），达到后自动暂停休息；设为 0 表示不限制。",
    "Click Jitter Px": "点击坐标随机偏移半径（像素），0 表示关闭偏移。",
    "Randomize Identity": "使用持久化中性窗口标题与独立日志标识。",
    "Pin Game Window": "开始任务时将目标窗口置顶并切到前台（SendInput 生效的前提）。",
    "Rename Overlay Class": "使用中性覆盖层窗口类名；如叠加框异常不显示，可临时关闭排查。",
    "Hide Overlay Watermark": "隐藏游戏画面底部的第三方插件状态水印。",
    "Minimize On Start": "兜底选项：置顶或切前台失败时自动最小化主窗口以归还焦点。",
}

_GROUP_INPUT = "输入与行为"
_GROUP_CAPTURE = "画面与窗口"
_GROUP_IDENTITY = "身份与显示"
_GROUP_ECHO = "声骸强化策略"


# --------------------------------------------------------------------------
# 读取 / 落盘
# --------------------------------------------------------------------------
def _migrate(values: dict) -> bool:
    """把 50 分制修正前的旧默认值（45/60）迁到新默认值（30/35）。返回是否改动。"""
    try:
        keep = float(values.get("Echo Keep Score", 0))
        stop = float(values.get("Echo Stop Score", 0))
    except (TypeError, ValueError):
        return False
    if abs(keep - 45.0) < 1e-6 and abs(stop - 60.0) < 1e-6:
        values["Echo Keep Score"] = 30.0
        values.pop("Echo Stop Score", None)
        return True
    return False


def _read_disk_raw() -> dict:
    try:
        with open(_CONFIG_REL_PATH, "r", encoding="utf-8") as fp:
            data = json.load(fp)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def load() -> dict:
    """按优先级取配置：GUI 内存值 -> configs/Stealth.json -> 默认值。"""
    values = dict(DEFAULTS)

    try:  # OK() 构造完之后 global_config 才存在
        from ok import og

        if getattr(og, "global_config", None) is not None:
            cfg = og.global_config.get_config(_OPTION_NAME)
            for key in DEFAULTS:
                if key in cfg:
                    values[key] = cfg[key]
            _migrate(values)
            return _normalize(values)
    except Exception:  # noqa: BLE001
        pass

    data = _read_disk_raw()
    if data:
        for key in DEFAULTS:
            if key in data:
                values[key] = data[key]
        if _migrate(values):
            try:
                save(values)
            except Exception:  # noqa: BLE001
                pass
    return _normalize(values)


def save(values: dict) -> str:
    """增量合并写回 configs/Stealth.json（保留未传入的已有项，不静默重置）。"""
    merged = dict(DEFAULTS)
    existing = _read_disk_raw()
    for key in DEFAULTS:
        if key in existing:
            merged[key] = existing[key]
    for key, val in (values or {}).items():
        if key in DEFAULTS:
            merged[key] = val
    merged = _normalize(merged)

    os.makedirs(os.path.dirname(_CONFIG_REL_PATH), exist_ok=True)
    tmp_path = _CONFIG_REL_PATH + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as fp:
        json.dump(merged, fp, ensure_ascii=False, indent=2)
    os.replace(tmp_path, _CONFIG_REL_PATH)

    # 同步内存中的 global_config（如已初始化）
    try:
        from ok import og

        if getattr(og, "global_config", None) is not None:
            cfg = og.global_config.get_config(_OPTION_NAME)
            for key, val in merged.items():
                if cfg.get(key) != val:
                    cfg[key] = val
    except Exception:  # noqa: BLE001
        pass
    return _CONFIG_REL_PATH


def _normalize(values: dict) -> dict:
    out = dict(values)
    port = str(out.get("HID Port") or "AUTO").strip()
    out["HID Port"] = "AUTO" if port.upper() in ("", "AUTO", "NONE") else port.upper()

    try:
        out["Session Minutes"] = max(0, min(1440, int(out.get("Session Minutes", 90))))
    except (TypeError, ValueError):
        out["Session Minutes"] = 90

    try:
        out["Click Jitter Px"] = max(0, min(10, int(out.get("Click Jitter Px", 2))))
    except (TypeError, ValueError):
        out["Click Jitter Px"] = 2

    if out.get("Click Mode") not in CLICK_MODES:
        out["Click Mode"] = "sendinput"

    if out.get("Capture Method") not in CAPTURE_METHODS:
        out["Capture Method"] = "DXGI"

    hotkey = str(out.get("Emergency Stop Hotkey") or "Pause").strip()
    out["Emergency Stop Hotkey"] = hotkey if hotkey in HOTKEY_OPTIONS else "Pause"

    for key, low, high, default in (
        ("Echo Keep Score", 0.0, 50.0, 30.0),
        ("Echo Expect Ratio", 0.50, 1.00, 0.78),
    ):
        try:
            value = float(out.get(key, default))
        except (TypeError, ValueError):
            value = default
        out[key] = round(max(low, min(high, value)), 2)

    try:
        out["Echo Settle Ms"] = max(0, min(3000, int(float(out.get("Echo Settle Ms", 300)))))
    except (TypeError, ValueError):
        out["Echo Settle Ms"] = 300

    for bool_key in (
        "HID Input",
        "Require HID Device",
        "Disable ReShade",
        "Restore ReShade On Exit",
        "Echo Dry Run",
        "Echo Protect ER",
        "Humanize",
        "Randomize Identity",
        "Pin Game Window",
        "Rename Overlay Class",
        "Hide Overlay Watermark",
        "Minimize On Start",
    ):
        out[bool_key] = bool(out.get(bool_key, DEFAULTS[bool_key]))
    return out


# --------------------------------------------------------------------------
# GUI 里的「探测 HID 设备」按钮（非阻塞后台线程 + Kit Toast/Dialog）
# --------------------------------------------------------------------------
_hid_test_lock = threading.Lock()
_hid_test_running = False
_hid_bridge = None


def _run_hid_test_sync() -> tuple[bool, str]:
    """安全探测 HID：绝不关闭全局复用的 HidDevice._discovered。"""
    from patch.input_hid import HidDevice

    settings = load()
    port = settings.get("HID Port", "AUTO")
    port_arg = None if port == "AUTO" else port

    test_fn = getattr(HidDevice, "test_connection", None)
    if callable(test_fn):
        return test_fn(port_arg)

    probe_fn = getattr(HidDevice, "probe_status", None)
    if callable(probe_fn):
        info = probe_fn(port_arg)
        return bool(info.get("connected")), str(info.get("detail") or info.get("mode") or "探测完成")

    # 兼容尚未更新的 input_hid：只读检查，绝不 close() 已缓存实例
    cached = getattr(HidDevice, "_discovered", None)
    if cached is not None and not getattr(cached, "_closed", False):
        return True, f"HID 设备已在线：{getattr(cached, 'port', '未知端口')}"
    ports = HidDevice.candidate_ports()
    if ports:
        return False, f"检测到候选串口（{'、'.join(ports)}），未发现已连接的活跃 HID 会话。"
    return False, "未检测到可用串口，请确认硬件已插入并安装对应驱动。"


def _show_hid_result_ui(ok: bool, text: str) -> None:
    try:
        from PySide6.QtWidgets import QApplication

        from ok.ui.qt.kit import show_toast

        app = QApplication.instance()
        win = app.activeWindow() if app is not None else None
        if win is None and app is not None:
            for top in app.topLevelWidgets():
                if top.isVisible():
                    win = top
                    break
        if win is not None:
            show_toast(
                win,
                text,
                title="HID 设备探测",
                tone="success" if ok else "warning",
                duration=4500,
            )
            return
    except Exception:  # noqa: BLE001
        pass
    print(f"[strategy] HID 探测：{'OK' if ok else 'WARN'} - {text}", flush=True)


def _get_hid_bridge():
    global _hid_bridge
    if _hid_bridge is not None:
        return _hid_bridge
    from PySide6.QtCore import QObject, Signal

    class _HidBridge(QObject):
        finished = Signal(bool, str)

    bridge = _HidBridge()
    bridge.finished.connect(_show_hid_result_ui)
    _hid_bridge = bridge
    return bridge


def _test_hid(checked=False):
    """异步触发 HID 探测，绝不阻塞 Qt 主线程。"""
    global _hid_test_running
    try:
        from PySide6.QtWidgets import QApplication

        has_qt = QApplication.instance() is not None
    except Exception:  # noqa: BLE001
        has_qt = False

    if not has_qt:
        ok, text = _run_hid_test_sync()
        print(f"[strategy] {text}")
        return text

    with _hid_test_lock:
        if _hid_test_running:
            _show_hid_result_ui(False, "正在探测 HID 设备，请稍候…")
            return "running"
        _hid_test_running = True

    bridge = _get_hid_bridge()

    def _worker():
        global _hid_test_running
        try:
            ok, text = _run_hid_test_sync()
        except Exception as exc:  # noqa: BLE001
            ok, text = False, f"探测异常：{exc}"
        finally:
            with _hid_test_lock:
                _hid_test_running = False
        try:
            bridge.finished.emit(ok, text)
        except Exception:  # noqa: BLE001
            pass

    threading.Thread(target=_worker, name="HidProbeWorker", daemon=True).start()
    return "started"


# --------------------------------------------------------------------------
# 注册到 GUI
# --------------------------------------------------------------------------
def make_option():
    from ok import ConfigOption

    return ConfigOption(
        _OPTION_NAME,
        dict(DEFAULTS),
        description="输入通道、画面采集与身份显示配置（Click Mode 实时生效；其余项重启后生效；声骸强化参数已整合至「声骸工坊」）",
        config_description=DESCRIPTIONS,
        config_type={
            # ---- 输入与行为 ----
            "HID Input": {
                "group": _GROUP_INPUT,
                "sub_configs": {True: ["HID Port", "Require HID Device"]},
            },
            "HID Port": {"type": "line_edit", "group": _GROUP_INPUT},
            "Require HID Device": {"group": _GROUP_INPUT},
            "Test HID Device": {
                "type": "button",
                "group": _GROUP_INPUT,
                "buttons": [{"text": "探测 HID 设备", "callback": _test_hid}],
            },
            "Click Mode": {
                "type": "drop_down",
                "options": list(CLICK_MODES),
                "group": _GROUP_INPUT,
            },
            "Emergency Stop Hotkey": {
                "type": "drop_down",
                "options": list(HOTKEY_OPTIONS),
                "group": _GROUP_INPUT,
            },
            "Humanize": {
                "group": _GROUP_INPUT,
                "sub_configs": {True: ["Session Minutes", "Click Jitter Px"]},
            },
            "Session Minutes": {"min": 0, "max": 1440, "step": 10, "group": _GROUP_INPUT},
            "Click Jitter Px": {"min": 0, "max": 10, "step": 1, "group": _GROUP_INPUT},
            # ---- 画面与窗口 ----
            "Capture Method": {
                "type": "drop_down",
                "options": list(CAPTURE_METHODS),
                "group": _GROUP_CAPTURE,
            },
            "Disable ReShade": {"group": _GROUP_CAPTURE},
            "Restore ReShade On Exit": {"group": _GROUP_CAPTURE},
            "Pin Game Window": {"group": _GROUP_CAPTURE},
            "Minimize On Start": {"group": _GROUP_CAPTURE},
            # ---- 身份与显示 ----
            "Randomize Identity": {"group": _GROUP_IDENTITY},
            "Rename Overlay Class": {"group": _GROUP_IDENTITY},
            "Hide Overlay Watermark": {"group": _GROUP_IDENTITY},
            # ---- 声骸强化策略（已统一移至「声骸工坊 -> 强化策略」，此处隐藏避免重复设置）----
            "Echo Dry Run": {"group": _GROUP_ECHO, "hidden": True},
            "Echo Keep Score": {"min": 0.0, "max": 50.0, "step": 0.5, "group": _GROUP_ECHO, "hidden": True},
            "Echo Settle Ms": {"min": 0, "max": 3000, "step": 50, "group": _GROUP_ECHO, "hidden": True},
            "Echo Protect ER": {"group": _GROUP_ECHO, "hidden": True},
            "Echo Expect Ratio": {"min": 0.50, "max": 1.00, "step": 0.02, "group": _GROUP_ECHO, "hidden": True},
        },
        show_at_tab=True,
    )


def apply_chinese_labels(tab) -> None:
    """将运行策略页中各设置项的英文内部键名替换为清晰的中文展示标题（不影响 JSON 键名）。"""
    try:
        if hasattr(tab, "section") and hasattr(tab.section, "title_label"):
            tab.section.title_label.setText(DISPLAY_NAME)
        widgets = getattr(tab, "config_widget_by_key", None) or {}
        for key, widget in widgets.items():
            zh = DISPLAY_LABELS.get(key)
            if zh and hasattr(widget, "title_label"):
                widget.title_label.setText(zh)
    except Exception:  # noqa: BLE001
        pass


def make_standalone_settings_widget(parent=None):
    """独立模式下复用原生 GlobalConfigTab/ConfigSection，保证与主窗口设置页 100% 一致。"""
    from ok.util.config import Config
    from ok.ui.qt.kit import show_toast
    from ok.ui.qt.settings.GlobalConfigTab import GlobalConfigTab

    option = make_option()
    cfg = Config(_OPTION_NAME, dict(DEFAULTS), folder=os.path.join(_ROOT, "configs"))
    tab = GlobalConfigTab(cfg, option, parent=parent)
    apply_chinese_labels(tab)

    notified = {"shown": False}

    def _on_changed(_value=None):
        if notified["shown"]:
            return
        notified["shown"] = True
        try:
            win = tab.window()
            if win is not None and win.isVisible():
                show_toast(win, "配置已自动保存，重启主程序后生效。", title=DISPLAY_NAME, tone="accent", duration=3200)
        except Exception:  # noqa: BLE001
            pass

    for editor in tab.config_widget_by_key.values():
        sig = getattr(editor, "value_changed", None)
        if sig is not None:
            sig.connect(_on_changed)
    return tab
