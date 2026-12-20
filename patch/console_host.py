# -*- coding: utf-8 -*-
"""
console_host.py — 主窗口运行时挂载（运行概览 / 声骸搭配 / 运行策略 / 顶部连接弹窗）与独立恢复窗口宿主

A（默认）：嵌入主窗口侧边栏
    - 「运行概览」挂载在 SECTION_RUN（运行）
    - 「声骸搭配」挂载在 SECTION_GAME（游戏）
    - 「运行策略」复用原生 GlobalConfigTab 并自动重命名侧边栏与页标题，双向同步顶部连接栏
    - 运行时修正顶部 `ConnectionPopover` 与 `ConnectionPill`：准确展示采集/输入模式并同步 Stealth.json
    - 修正 `diagnostics.export_logs`：过滤历史未脱敏日志文件并使用中性压缩包名

B（独立恢复 / 配置模式）：独立 KitWindow（无边框 + Win11 Mica + NavigationView）
    - 窗口标题、ApplicationName 与图标全部继承中性伪装身份
    - 记住并恢复窗口几何（configs/console_window.json）
    - 内置「运行概览」与「运行策略」两页，零独立弹窗漂移
"""
from __future__ import annotations

import json
import os
import sys
import zipfile
from pathlib import Path

__all__ = [
    "get_ui_identity",
    "install_in_okww",
    "patch_about_tab",
    "patch_connection_ui",
    "patch_log_page",
    "standalone_main",
]

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
IDENTITY_PATH = os.path.join(ROOT, "configs", "identity.json")
GEOMETRY_PATH = os.path.join(ROOT, "configs", "console_window.json")
RELEASE_LATEST_URL = "https://github.com/qwe4559999/DisplayHelper/releases/latest"


def get_ui_identity() -> dict:
    """获取中性显示身份，优先调用 mask_identity.get_ui_identity()，永不回退到特征词。"""
    try:
        from patch import mask_identity

        getter = getattr(mask_identity, "get_ui_identity", None)
        if callable(getter):
            info = getter()
            if isinstance(info, dict) and info.get("title"):
                return {
                    "title": str(info["title"]),
                    "tag": str(info.get("tag") or "helper"),
                    "short_name": str(info.get("short_name") or info["title"]),
                }
    except Exception:  # noqa: BLE001
        pass

    try:
        with open(IDENTITY_PATH, "r", encoding="utf-8") as fp:
            data = json.load(fp)
        if isinstance(data, dict) and data.get("title"):
            title = str(data["title"]).strip()
            if title and "ok-ww" not in title.lower() and "okww" not in title.lower():
                return {
                    "title": title,
                    "tag": str(data.get("tag") or "helper"),
                    "short_name": title,
                }
    except (OSError, ValueError):
        pass

    return {"title": "Display Helper", "tag": "helper", "short_name": "Display Helper"}


def _neutral_icon():
    """加载自定义矢量渲染图标（优先 .ico/.png），缺失时回退到中性矢量图标。"""
    from PySide6.QtGui import QIcon

    for filename in ("app_icon.ico", "app_icon.png"):
        candidate = os.path.join(ROOT, "patch", "assets", filename)
        if os.path.isfile(candidate):
            icon = QIcon(candidate)
            if not icon.isNull():
                return icon
    try:
        from ok.ui.qt.kit.icons import icon as kit_icon

        return kit_icon("monitor", "accent", 1.9)
    except Exception:  # noqa: BLE001
        return QIcon()


def _unpin_game_window() -> None:
    """无条件取消目标窗口置顶（不依赖 ReShade 或游戏运行状态）。"""
    try:
        from patch import mask_identity

        unpin = getattr(mask_identity, "unpin_game_window", None)
        if callable(unpin):
            unpin()
        else:
            mask_identity.pin_game_window(False)
    except Exception:  # noqa: BLE001
        pass


def _cleanup_on_exit(controller=None) -> None:
    """应用退出清理：无条件取消置顶、停掉控制器，再按归属安全恢复 ReShade。"""
    _unpin_game_window()
    if controller is not None:
        try:
            controller.shutdown()
        except Exception:  # noqa: BLE001
            pass

    try:
        from patch import reshade

        restore_fn = getattr(reshade, "restore_on_exit", None)
        if callable(restore_fn):
            restore_fn()
            return

        from patch import stealth_options

        if not stealth_options.load().get("Restore ReShade On Exit", True):
            return
        if reshade.game_running():
            return
        try:
            reshade.enable(only_owned=True)
        except TypeError:
            reshade.enable()
    except Exception:  # noqa: BLE001
        pass


def _capture_status_info() -> dict:
    """安全读取 capture_dxcam.get_capture_status()，兼容旧版本。"""
    try:
        from patch import capture_dxcam

        fn = getattr(capture_dxcam, "get_capture_status", None)
        if callable(fn):
            info = fn()
            if isinstance(info, dict):
                return info
    except Exception:  # noqa: BLE001
        pass
    return {"configured": "", "effective": "", "hdr_fallback": False, "reason": ""}


def _active_input_summary() -> tuple[str, str, bool]:
    """返回 (chip_label, click_mode, hid_connected)，绝不关闭缓存的 HidDevice。"""
    from patch import stealth_options

    settings = stealth_options.load()
    click_mode = str(settings.get("Click Mode", "sendinput")).lower()
    if click_mode == "postmessage":
        return "PostMessage", "postmessage", False

    hid_port = None
    hid_connected = False
    if settings.get("HID Input", True):
        try:
            from patch.input_hid import HidDevice

            cached = getattr(HidDevice, "_discovered", None)
            if cached is not None and getattr(cached, "is_open", False):
                hid_connected = True
                hid_port = getattr(cached, "port", None)
        except Exception:  # noqa: BLE001
            pass

    if hid_connected:
        return f"HID {hid_port}" if hid_port else "HID", "sendinput", True
    return "SendInput", "sendinput", False


def _capture_option_meta(name: str, cap_info: dict) -> tuple[str, str, str | None]:
    """返回 (title, description, badge) —— 准确反映隐蔽策略与 HDR 回退状态。"""
    hdr_fallback = bool(cap_info.get("hdr_fallback"))
    reason = str(cap_info.get("reason") or "")

    if name == "DXGI":
        if hdr_fallback:
            desc = "桌面合成采集（SDR 首选；当前检测到 HDR 色差，运行时已自动回退至 DesktopBitBlt）"
            return "DXGI", desc, "SDR 首选"
        return "DXGI", "桌面合成采集，不对目标窗口建立捕获会话（SDR 首选）", "推荐"
    if name == "DesktopBitBlt":
        if hdr_fallback:
            extra = f"（{reason}）" if reason else ""
            return "DesktopBitBlt", f"GDI 桌面拷贝，不建窗口捕获会话；HDR 环境下已自动启用{extra}", "HDR 回退"
        return "DesktopBitBlt", "GDI 桌面拷贝，不对目标窗口建立捕获会话（HDR 兼容 / 备用）", "无会话备用"
    if name == "WGC":
        return "WGC", "Windows 图形捕获（会对目标窗口建立捕获会话，支持普通 HDR）", None
    if name == "WGC_HDR":
        return "WGC_HDR", "WGC HDR 捕获（会对目标窗口建立捕获会话，仅 AutoHDR 场景使用）", None
    if name == "BitBlt_RenderFull":
        return "BitBlt_RenderFull", "窗口级 BitBlt 捕获（会对目标窗口建立捕获会话，仅作兼容备用）", None
    return name, "", None


def _resolve_active_log_file() -> Path:
    """解析当前真实生效的运行日志路径，避免原生 LogPage 盯着不存在的 logs/ok-script.log。"""
    try:
        from ok import og

        cfg = getattr(og, "config", None) or {}
        rel = cfg.get("log_file")
        if rel:
            p = Path(rel)
            return p if p.is_absolute() else (Path(ROOT) / p)
    except Exception:  # noqa: BLE001
        pass

    ident = get_ui_identity()
    tag = str(ident.get("tag") or "").strip()
    if tag and tag != "helper":
        candidate = Path(ROOT) / "logs" / f"{tag}.log"
        if candidate.exists() or not (Path(ROOT) / "logs" / "ok-script.log").exists():
            return candidate
    return Path.cwd() / "logs" / "ok-script.log"


def patch_log_page() -> bool:
    """运行时修正 ok-script LogPage：自动跟踪伪装日志文件（logs/{tag}.log），适配 3.0.5b8 与 3.0.15b2。"""
    try:
        from ok.ui.qt.shell import log_page as lp_mod
    except Exception:  # noqa: BLE001
        return False

    cls = lp_mod.LogPage
    if getattr(cls, "_stealth_patched", False):
        return True

    orig_init = cls.__init__
    orig_poll = cls.poll

    def _patched_init(self, log_file=None, parent=None):
        resolved = log_file if log_file is not None else _resolve_active_log_file()
        orig_init(self, log_file=resolved, parent=parent)

    def _patched_poll(self):
        if not self._paused and not self.log_file.exists():
            resolved = _resolve_active_log_file()
            if resolved != self.log_file and resolved.exists():
                self.log_file = resolved
            elif not self.log_file.exists():
                self.status_label.setText(f"等待日志文件生成：{self.log_file.name}")
                return
        return orig_poll(self)

    cls.__init__ = _patched_init
    cls.poll = _patched_poll
    cls._stealth_patched = True
    return True


def _sanitize_about_tab_instance(about_tab, main_window=None) -> None:
    """清理 AboutTab 中的失效上游更新卡、MirrorChyan 卡与 Other Projects 泄露列表，并替换为真实更新入口。"""
    if about_tab is None or getattr(about_tab, "_stealth_sanitized", False):
        return
    try:
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget

        from ok.ui.qt.kit import Button, Label

        sections = list(getattr(about_tab, "sections", None) or [])
        update_card = getattr(about_tab, "update_card", None)
        mirror_card = getattr(about_tab, "mirrorchyan_card", None)
        other_titles = {"other projects", "其他项目", "其它项目"}
        update_titles = {"app update", "应用更新", "软件更新"}
        mirror_titles = {"mirrorchyan", "mirror酱"}

        replaced_update_section = None
        for sec in sections:
            widget = getattr(sec, "widget", None)
            title_lbl = getattr(sec, "titleLabel", None)
            title_low = (title_lbl.text() if title_lbl is not None else "").strip().lower()
            w_cls = type(widget).__name__.lower() if widget is not None else ""

            is_update = (
                (update_card is not None and widget is update_card)
                or "updatecard" in w_cls
                or title_low in update_titles
            )
            is_mirror = (
                (mirror_card is not None and widget is mirror_card)
                or "mirror" in w_cls
                or title_low in mirror_titles
            )
            is_other = title_low in other_titles or (
                widget is not None
                and any(
                    type(child).__name__ == "ProjectCard"
                    for child in widget.findChildren(QWidget)
                )
            )

            if is_update:
                sec.hide()
                if replaced_update_section is None:
                    replaced_update_section = sec
            elif is_mirror or is_other:
                sec.hide()

        # 在原“应用更新”位置插入真实有效的更新引导卡片（指向运行概览更新工具与 GitHub Releases）
        layout = getattr(about_tab, "vBoxLayout", None)
        if layout is not None and hasattr(about_tab, "_add_section"):
            guide = QWidget(about_tab)
            g_lay = QVBoxLayout(guide)
            g_lay.setContentsMargins(0, 0, 0, 0)
            g_lay.setSpacing(10)
            g_lay.addWidget(
                Label(
                    "上游任务与素材热更新请在「运行概览 → 更新上游」中执行；"
                    "软件本体与运行环境升级请前往 GitHub Releases 获取最新安装包。",
                    "secondary",
                    guide,
                    word_wrap=True,
                )
            )
            btn_row = QHBoxLayout()
            btn_row.setContentsMargins(0, 0, 0, 0)
            btn_row.setSpacing(8)

            def _open_overview_updater():
                mw = main_window or about_tab.window()
                page = getattr(mw, "stealth_console_page", None)
                if page is not None and hasattr(mw, "switch_to"):
                    mw.switch_to(page)
                    if hasattr(page, "_open_update_dialog"):
                        page._open_update_dialog()

            btn_upstream = Button("前往更新上游", icon="download", variant="primary", size="small", parent=guide)
            btn_upstream.clicked.connect(_open_overview_updater)
            btn_row.addWidget(btn_upstream)

            btn_release = Button("打开本体 Releases", icon="link", variant="secondary", size="small", parent=guide)
            btn_release.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(RELEASE_LATEST_URL)))
            btn_row.addWidget(btn_release)
            btn_row.addStretch(1)
            g_lay.addLayout(btn_row)

            new_sec = about_tab._add_section("版本与更新", guide, card=True)
            if replaced_update_section is not None:
                idx = layout.indexOf(replaced_update_section)
                if idx >= 0:
                    layout.removeWidget(new_sec)
                    layout.insertWidget(idx, new_sec)

        about_tab._stealth_sanitized = True
    except Exception:  # noqa: BLE001
        pass


def patch_about_tab() -> bool:
    """运行时修补 ok-script AboutTab：屏蔽失效的 pyappify 更新卡与泄露的 Other Projects 列表。"""
    try:
        from ok.ui.qt.about import AboutTab as about_mod
    except Exception:  # noqa: BLE001
        return False

    cls = about_mod.AboutTab
    if getattr(cls, "_stealth_patched", False):
        return True

    orig_init = cls.__init__
    cls._other_projects = staticmethod(lambda config: [])

    def _patched_init(self, *args, **kwargs):
        orig_init(self, *args, **kwargs)
        _sanitize_about_tab_instance(self)

    cls.__init__ = _patched_init
    cls._stealth_patched = True
    return True


def _patch_diagnostics_export() -> None:
    """修正导出日志：使用中性压缩包名并过滤残留的旧版特征日志文件。"""
    try:
        from ok.ui.qt.shell import diagnostics
    except Exception:  # noqa: BLE001
        return
    if getattr(diagnostics.export_logs, "_stealth_patched", False):
        return

    def _safe_export_logs() -> None:
        from ok import og
        from ok.ui.qt.util.Alert import alert_error
        from ok.util.explorer import reveal_in_explorer
        from ok.util.file import get_downloads_folder

        ident = get_ui_identity()
        app_name = ident["title"] or og.config.get("gui_title") or "Display Helper"
        downloads_path = Path(get_downloads_folder())
        zip_path = downloads_path / f"{app_name}-log.zip"
        try:
            downloads_path.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as archive:
                for folder in ("screenshots", "logs"):
                    source_dir = Path.cwd() / folder
                    if not source_dir.is_dir():
                        continue
                    for file_path in source_dir.rglob("*"):
                        if not file_path.is_file():
                            continue
                        low_name = file_path.name.lower()
                        if folder == "logs" and (low_name.startswith("ok-script") or low_name.startswith("ok-ww")):
                            continue
                        archive.write(file_path, file_path.relative_to(Path.cwd()))
            reveal_in_explorer(zip_path)
        except Exception as exc:  # noqa: BLE001
            alert_error(f"导出失败: {exc}", tray=True)

    _safe_export_logs._stealth_patched = True
    diagnostics.export_logs = _safe_export_logs


def patch_connection_ui() -> bool:
    """运行时修正顶部 ConnectionPopover 与 ConnectionPill，使采集/交互展示与实际补丁 100% 一致。"""
    try:
        from ok.ui.qt.shell import connection, run_bar
    except Exception:  # noqa: BLE001
        return False

    _patch_diagnostics_export()

    if not getattr(connection, "_stealth_patched", False):
        orig_capture_options = connection.capture_options
        orig_interaction_options = connection.interaction_options

        def _capture_options(device_manager, device: dict):
            if device.get("device") != "windows":
                return orig_capture_options(device_manager, device)
            methods = device_manager.windows_capture_config.get("capture_method", [])
            if not methods:
                return orig_capture_options(device_manager, device)
            if hasattr(device_manager, "available_capture_methods"):
                try:
                    avail = device_manager.available_capture_methods(device)
                    names = [connection._method_name(m) for m in avail] if avail else [connection._method_name(m) for m in methods]
                except Exception:  # noqa: BLE001
                    names = [connection._method_name(m) for m in methods]
            else:
                names = [connection._method_name(m) for m in methods]
            cap_info = _capture_status_info()
            options = [_capture_option_meta(name, cap_info) for name in names]
            current = device_manager.get_preferred_capture()
            if current not in names and cap_info.get("effective") in names:
                current = cap_info["effective"]
            index = names.index(current) if current in names else 0
            return options, index, names

        def _interaction_options(device_manager, device: dict):
            if device.get("device") != "windows":
                return orig_interaction_options(device_manager, device)
            chip, click_mode, hid_connected = _active_input_summary()
            fg_title = f"{chip}（硬件通道）" if hid_connected else "前台输入（SendInput / HID）"
            fg_desc = (
                "USB HID 硬件通道已连接，模拟真实键鼠输入（需目标窗口置前）"
                if hid_connected
                else "优先 USB HID 硬件，未接硬件时走前台 SendInput（需目标窗口置前，实时生效）"
            )
            bg_title = "后台消息（PostMessage）"
            bg_desc = "兼容模式 · 后台窗口消息投递，仅前台输入不可用时临时切换（实时生效）"
            options = [
                (fg_title, fg_desc, "推荐"),
                (bg_title, bg_desc, None),
            ]
            names = ["sendinput", "postmessage"]
            index = 1 if click_mode == "postmessage" else 0
            return options, index, names

        connection.capture_options = _capture_options
        connection.interaction_options = _interaction_options

        pop_cls = connection.ConnectionPopover
        orig_on_capture = pop_cls._on_capture_picked

        def _on_capture_picked(self, index: int) -> None:
            orig_on_capture(self, index)
            if 0 <= index < len(self._capture_names):
                picked = self._capture_names[index]
                if picked and picked != "windows":
                    try:
                        from patch import stealth_options

                        stealth_options.save({"Capture Method": picked})
                    except Exception:  # noqa: BLE001
                        pass
                    try:
                        mw = self.window()
                        ctrl = getattr(mw, "stealth_console_controller", None)
                        if ctrl is not None:
                            ctrl.refresh_status()
                    except Exception:  # noqa: BLE001
                        pass

        def _on_interaction_picked(self, index: int) -> None:
            if not (0 <= index < len(self._interaction_names)):
                return
            picked = self._interaction_names[index]
            if picked in ("sendinput", "postmessage"):
                try:
                    from patch import stealth_options
                    from ok.ui.qt.kit import show_toast

                    stealth_options.save({"Click Mode": picked})
                    label = "前台输入（HID / SendInput）" if picked == "sendinput" else "后台消息（PostMessage）"
                    win = self.window()
                    if win is not None and win.isVisible():
                        show_toast(win, f"已切换至 {label}（实时生效）", title="输入方式", tone="success", duration=3000)
                    ctrl = getattr(win, "stealth_console_controller", None)
                    if ctrl is not None:
                        ctrl.refresh_status()
                except Exception:  # noqa: BLE001
                    pass
                self.changed.emit()
                return
            try:
                from ok import og

                if picked:
                    og.device_manager.set_interaction(picked)
            except Exception:  # noqa: BLE001
                pass
            self.changed.emit()

        pop_cls._on_capture_picked = _on_capture_picked
        pop_cls._on_interaction_picked = _on_interaction_picked
        connection._stealth_patched = True

    pill_cls = run_bar.ConnectionPill
    if not getattr(pill_cls, "_stealth_patched", False):
        orig_update_from = pill_cls.update_from

        def _update_from(self, device_manager) -> None:
            orig_update_from(self, device_manager)
            try:
                device = device_manager.get_preferred_device() if device_manager else None
                if device is not None and device.get("device") == "windows":
                    chip, _mode, _hid = _active_input_summary()
                    self.interaction_chip.setText(chip)
                    self.interaction_chip.setVisible(True)
                    cap = device_manager.get_preferred_capture()
                    if cap:
                        self.capture_chip.setText(str(cap))
                        self.capture_chip.setVisible(True)
            except Exception:  # noqa: BLE001
                pass

        pill_cls.update_from = _update_from
        pill_cls._stealth_patched = True

    return True


def _rename_strategy_tab(main_window) -> None:
    """将侧边栏中内部名为 Stealth 的全局配置页重命名为「运行策略」，并双向同步顶部连接栏。"""
    try:
        from patch.stealth_options import DISPLAY_NAME
        from ok.ui.qt.kit import show_toast
    except Exception:  # noqa: BLE001
        return

    try:
        nav = getattr(main_window, "navigation", None)
        pages = getattr(main_window, "_pages", None) or {}
        tabs = getattr(main_window, "global_config_tabs", None) or []

        target_lazy = None
        for _cfg_obj, lazy_tab in tabs:
            cfg_file = str(getattr(_cfg_obj, "config_file", "") or "")
            if os.path.basename(cfg_file).lower() == "stealth.json":
                target_lazy = lazy_tab
                break

        if nav is not None:
            nav_items = getattr(nav, "_items", None) or getattr(nav, "items", None)
            if isinstance(nav_items, dict):
                for key, item in nav_items.items():
                    if pages.get(key) is target_lazy or (
                        hasattr(item, "text") and str(item.text()).strip().lower() == "stealth"
                    ):
                        item.setText(DISPLAY_NAME)
                        if target_lazy is None:
                            target_lazy = pages.get(key)
                        break

        if target_lazy is not None:
            main_window.stealth_strategy_tab = target_lazy

        if target_lazy is not None and getattr(target_lazy, "_factory", None) is not None:
            orig_factory = target_lazy._factory

            def _wrapped_factory():
                built = orig_factory()
                try:
                    from patch.stealth_options import DISPLAY_LABELS, apply_chinese_labels

                    apply_chinese_labels(built)
                    notified = {"restart": False}
                    live_keys = {
                        "Click Mode",
                        "Disable ReShade",
                        "Restore ReShade On Exit",
                        "Echo Dry Run",
                        "Echo Keep Score",
                        "Echo Settle Ms",
                        "Echo Protect ER",
                        "Echo Expect Ratio",
                    }

                    def _make_handler(cfg_key: str):
                        def _on_edit(val=None):
                            try:
                                from ok import og

                                if cfg_key == "Capture Method" and val:
                                    dm = getattr(og, "device_manager", None)
                                    exe = getattr(og, "executor", None)
                                    if dm is not None and (exe is None or getattr(exe, "paused", True)):
                                        dm.set_capture(str(val))
                                rb = getattr(main_window, "run_bar", None)
                                if rb is not None:
                                    rb.refresh()
                                ctrl = getattr(main_window, "stealth_console_controller", None)
                                if ctrl is not None:
                                    ctrl.refresh_status()
                                cpage = getattr(main_window, "stealth_console_page", None)
                                if cpage is not None and hasattr(cpage, "sync_reshade_switches"):
                                    cpage.sync_reshade_switches()
                            except Exception:  # noqa: BLE001
                                pass

                            if cfg_key in live_keys:
                                try:
                                    label_txt = DISPLAY_LABELS.get(cfg_key, cfg_key)
                                    show_toast(
                                        main_window,
                                        f"「{label_txt}」已保存并立即生效。",
                                        title=DISPLAY_NAME,
                                        tone="success",
                                        duration=2600,
                                    )
                                except Exception:  # noqa: BLE001
                                    pass
                                return

                            if not notified["restart"]:
                                notified["restart"] = True
                                try:
                                    show_toast(
                                        main_window,
                                        "策略已保存，重启主程序后生效。",
                                        title=DISPLAY_NAME,
                                        tone="accent",
                                        duration=3500,
                                    )
                                except Exception:  # noqa: BLE001
                                    pass

                        return _on_edit

                    for key, editor in getattr(built, "config_widget_by_key", {}).items():
                        sig = getattr(editor, "value_changed", None)
                        if sig is not None:
                            sig.connect(_make_handler(key))
                except Exception:  # noqa: BLE001
                    pass
                return built

            target_lazy._factory = _wrapped_factory
    except Exception:  # noqa: BLE001
        pass


def _consolidate_echo_score_tab(main_window) -> bool:
    """将 ok_import/echo-score 插件独立注册的「声骸评分」侧边栏页整合进「声骸工坊」第 3 子页，避免双入口重复。"""
    hub = getattr(main_window, "stealth_builds_page", None)
    if hub is None or not hasattr(hub, "attach_score_plugin"):
        return False
    try:
        ctrl = getattr(main_window, "_imported_tab_controller", None)
        custom_tabs = getattr(ctrl, "custom_tabs", None) or {}
        echo_pages = custom_tabs.get("echo-score") or []
        target = None
        for page in echo_pages:
            if page is not None:
                target = page
                break
        if target is None:
            for key, page in list((getattr(main_window, "_pages", None) or {}).items()):
                if getattr(page, "objectName", lambda: "")() == "EchoScorePage":
                    target = page
                    break
        if target is None:
            return False

        # 如果当前正好停在旧的声骸评分页，先平滑切到统一声骸工坊
        if getattr(main_window, "stack", None) is not None and main_window.stack.currentWidget() is target:
            main_window.switch_to(hub)
        if hasattr(main_window, "remove_page"):
            main_window.remove_page(target)
        return bool(hub.attach_score_plugin(target))
    except Exception:  # noqa: BLE001
        return False


def install_in_okww() -> bool:
    """将运行概览页、声骸工坊页及顶部连接弹窗补丁挂入主窗口。返回是否安装成功。"""
    try:
        import ok.ui.qt.MainWindow as mw
        from ok.ui.qt.kit import theme
    except Exception:  # noqa: BLE001
        return False

    patch_log_page()
    patch_about_tab()
    patch_connection_ui()

    window_cls = mw.MainWindow
    if getattr(window_cls, "_stealth_console", False):
        return True

    original_init = window_cls.__init__

    def __init__(self, *args, **kwargs):
        original_init(self, *args, **kwargs)
        try:
            from PySide6.QtCore import QTimer
            from PySide6.QtWidgets import QApplication

            from patch.console_page import ConsoleController, ConsolePage

            _rename_strategy_tab(self)
            try:
                if hasattr(self, "about_tab") and self.about_tab is not None:
                    _sanitize_about_tab_instance(self.about_tab, main_window=self)
            except Exception:  # noqa: BLE001
                pass
            try:
                if hasattr(self, "log_page") and self.log_page is not None:
                    resolved_log = _resolve_active_log_file()
                    if self.log_page.log_file != resolved_log:
                        self.log_page.log_file = resolved_log
            except Exception:  # noqa: BLE001
                pass

            controller = ConsoleController(
                embedded=True,
                python=sys.executable,
                main_window=self,
                parent=self,
            )
            page = ConsolePage(controller, embedded=True, parent=self)
            try:
                theme.install(page)
            except Exception:  # noqa: BLE001
                pass
            self.stealth_console_page = page
            self.stealth_console_controller = controller

            app = QApplication.instance()
            if app is not None:
                app.aboutToQuit.connect(lambda: _cleanup_on_exit(controller))

            if hasattr(self, "add_page"):
                sec_run = getattr(mw, "SECTION_RUN", None)
                sec_game = getattr(mw, "SECTION_GAME", None)
                self.add_page(page, "pulse", "运行概览", section=sec_run)

                try:
                    from patch.echo_builds_page import EchoBuildsPage

                    builds_page = EchoBuildsPage(parent=self)
                    self.add_page(builds_page, "layers", "声骸工坊", section=sec_game)
                    self.stealth_builds_page = builds_page

                    # 合并 echo-score 插件页到「声骸工坊 -> 评分插件」，并监听插件热重载
                    _consolidate_echo_score_tab(self)
                    try:
                        from ok.ui.qt.Communicate import communicate

                        communicate.task_list_updated.connect(
                            lambda: QTimer.singleShot(50, self, lambda: _consolidate_echo_score_tab(self))
                        )
                    except Exception:  # noqa: BLE001
                        pass
                except Exception as exc:  # noqa: BLE001
                    controller.log(f"[runtime] 声骸工坊页挂载失败：{exc}", "warn")

            # 注意：不再在启动时强行调用 start_controller.start()，
            # 自动启动游戏完全遵循用户在「基本设置 -> 启动软件时自动启动游戏」中的选择。
            try:
                if hasattr(self, "run_bar") and self.run_bar is not None:
                    self.run_bar.refresh()
            except Exception:  # noqa: BLE001
                pass
        except Exception as exc:  # noqa: BLE001
            try:
                import logging

                logging.getLogger("ok").warning(f"运行概览页挂载失败：{exc}")
            except Exception:  # noqa: BLE001
                pass

    __init__._stealth_console = True
    window_cls.__init__ = __init__
    window_cls._stealth_console = True
    return True


def _load_window_geometry() -> dict:
    try:
        with open(GEOMETRY_PATH, "r", encoding="utf-8") as fp:
            data = json.load(fp)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_window_geometry(window) -> None:
    try:
        if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
            return
        geo = window.geometry()
        payload = {
            "x": int(geo.x()),
            "y": int(geo.y()),
            "width": int(geo.width()),
            "height": int(geo.height()),
        }
        os.makedirs(os.path.dirname(GEOMETRY_PATH), exist_ok=True)
        with open(GEOMETRY_PATH, "w", encoding="utf-8") as fp:
            json.dump(payload, fp, indent=2)
    except Exception:  # noqa: BLE001
        pass


def _apply_window_geometry(window, app) -> None:
    saved = _load_window_geometry()
    width = max(920, int(saved.get("width") or 1060))
    height = max(620, int(saved.get("height") or 700))
    screen = app.primaryScreen()
    if screen is not None:
        avail = screen.availableGeometry()
        width = min(width, max(800, avail.width() - 40))
        height = min(height, max(560, avail.height() - 40))
        window.resize(width, height)
        if "x" in saved and "y" in saved:
            x = max(avail.left(), min(int(saved["x"]), avail.right() - width))
            y = max(avail.top(), min(int(saved["y"]), avail.bottom() - height))
            window.move(x, y)
            return
    window.resize(width, height)


def standalone_main(
    auto_start: bool = False,
    boot_error: str = "",
    preflight_notice: str = "",
) -> int:
    """独立恢复 / 配置窗口模式（B）。"""
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtWidgets import QApplication, QHBoxLayout, QVBoxLayout

    from ok.ui.qt.kit import (
        AnimatedStackedWidget,
        ContentLayer,
        KitWindow,
        NavigationView,
        set_toast_anchor,
        show_toast,
        theme,
    )
    from ok.ui.qt.shell.nav_icons import nav_icon

    from patch.console_page import ConsoleController, ConsolePage
    from patch.stealth_options import DISPLAY_NAME, make_standalone_settings_widget

    ident = get_ui_identity()
    title = ident["title"]

    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName(title)

    class _StandaloneWindow(KitWindow):
        def closeEvent(self, event):  # noqa: N802
            _save_window_geometry(self)
            _cleanup_on_exit(getattr(self, "_controller", None))
            super().closeEvent(event)

    window = _StandaloneWindow()
    window.setWindowTitle(title)
    window.title_bar.set_title(title)
    window.setWindowIcon(_neutral_icon())
    theme.install(window)
    set_toast_anchor(window, window.title_bar, gap=0)

    nav = NavigationView(window)
    theme.install(nav)
    nav.add_section("main", "控制台")

    stack = AnimatedStackedWidget(Qt.Orientation.Vertical)
    content = ContentLayer(window)
    content_lay = QVBoxLayout(content)
    content_lay.setContentsMargins(0, 0, 0, 0)
    content_lay.addWidget(stack)

    controller = ConsoleController(embedded=False, python=sys.executable, main_window=window, parent=window)
    window._controller = controller
    overview_page = ConsolePage(controller, embedded=False, parent=window)
    settings_page = make_standalone_settings_widget(parent=window)
    window.stealth_strategy_tab = settings_page
    window._standalone_switch = lambda key: (stack.setCurrentWidget(pages[key]), nav.set_current(key))

    pages = {"overview": overview_page, "strategy": settings_page}
    stack.addWidget(overview_page)
    stack.addWidget(settings_page)
    nav.add_item("overview", "运行概览", nav_icon("pulse"), "main")
    nav.add_item("strategy", DISPLAY_NAME, nav_icon("gear"), "main")
    nav.current_changed.connect(lambda key: stack.setCurrentWidget(pages[key]))
    nav.set_current("overview")

    root_lay = QHBoxLayout(window.body)
    root_lay.setContentsMargins(0, 0, 0, 0)
    root_lay.setSpacing(0)
    root_lay.addWidget(nav)
    root_lay.addWidget(content, 1)

    _apply_window_geometry(window, app)
    window.show()

    if boot_error:
        overview_page.set_output_expanded(True)
        controller.log(boot_error, "err")
        QTimer.singleShot(
            180,
            window,
            lambda: show_toast(window, "主程序启动异常，已展开诊断输出。", title="启动失败", tone="danger", duration=6000),
        )
    elif preflight_notice:
        overview_page.set_output_expanded(True)
        controller.log(f"[preflight] {preflight_notice}", "warn")
        QTimer.singleShot(
            180,
            window,
            lambda: show_toast(window, preflight_notice, title="启动前预检提示", tone="warning", duration=6000),
        )
    elif auto_start:
        QTimer.singleShot(400, window, controller.launch_main_app)

    return app.exec()
