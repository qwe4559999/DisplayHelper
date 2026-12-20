# -*- coding: utf-8 -*-
"""
console_page.py — 「运行概览」页面（主窗口嵌入 / 独立恢复窗口共用）

完全基于 ok.ui.qt.kit 构建（Card / StatusDot / Pill / Button / ProgressRing / Dialog / Toast）：
  - 嵌入模式不重复渲染开始/暂停按钮，而是通过 Communicate 同步 RunBar 状态，并提供直达日志页入口
  - 状态区采用可操作健康卡片（身份伪装 / 权限 / 采集 / 输入通道+探测 / ReShade+开关）
  - 所有耗时操作（状态检测、自检、审计、更新、截图、点击验证、HID 探测、ReShade 切换）全部异步执行
  - 输出面板默认折叠，运行任务或发生错误时自动展开
  - 零特征词泄漏（不出现 OK-WW / ok-script / 反检测 字样）
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time

import shiboken6
from PySide6.QtCore import QObject, QProcess, QProcessEnvironment, QSignalBlocker, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QFont, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLineEdit,
    QPlainTextEdit,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ok.ui.qt.kit import Button, Card, Dialog, Label, Pill, ProgressRing, StatusDot, Switch, confirm, show_toast, theme

PATCH_VERSION = "2.1"
CREATE_NO_WINDOW = 0x08000000
DETACHED_PROCESS = 0x00000008
RELEASE_LATEST_URL = "https://github.com/qwe4559999/DisplayHelper/releases/latest"

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

BOOT_LOG_PATH = os.path.join(ROOT, "logs", "stealth-boot.log")
UPDATER_PREFS_PATH = os.path.join(ROOT, "configs", "updater_ui.json")
BACKUP_META_PATH = os.path.join(ROOT, ".update_backup", "meta.json")
_SUMMARY_RE = re.compile(r"(\d+\s*/\s*\d+)")
_RELEASE_RE = re.compile(r"\[release\]\s+latest=(\S+)(?:\s+url=(\S+))?")


def _cli_python(executable: str) -> str:
    """CLI 维护子进程优先选用同级 python.exe（配合 CREATE_NO_WINDOW 不闪黑框且避免 pythonw 管道异常）。"""
    exe = executable or sys.executable
    if os.name == "nt" and os.path.basename(exe).lower() == "pythonw.exe":
        sibling = os.path.join(os.path.dirname(exe), "python.exe")
        if os.path.isfile(sibling):
            return sibling
    return exe


def _load_updater_prefs() -> dict:
    defaults = {
        "include_assets": True,
        "sync_deps": False,
        "mirror": os.environ.get("OKWW_GITHUB_PROXY", "").strip(),
    }
    try:
        with open(UPDATER_PREFS_PATH, "r", encoding="utf-8") as fp:
            data = json.load(fp)
        if isinstance(data, dict):
            defaults["include_assets"] = bool(data.get("include_assets", True))
            defaults["sync_deps"] = bool(data.get("sync_deps", False))
            if "mirror" in data:
                defaults["mirror"] = str(data.get("mirror") or "").strip()
    except (OSError, ValueError):
        pass
    return defaults


def _save_updater_prefs(prefs: dict) -> None:
    try:
        os.makedirs(os.path.dirname(UPDATER_PREFS_PATH), exist_ok=True)
        with open(UPDATER_PREFS_PATH, "w", encoding="utf-8") as fp:
            json.dump(
                {
                    "include_assets": bool(prefs.get("include_assets", True)),
                    "sync_deps": bool(prefs.get("sync_deps", False)),
                    "mirror": str(prefs.get("mirror") or "").strip(),
                },
                fp,
                ensure_ascii=False,
                indent=2,
            )
    except OSError:
        pass


def _has_update_backup() -> bool:
    return os.path.isfile(BACKUP_META_PATH)


def _is_admin() -> bool:
    try:
        import ctypes

        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:  # noqa: BLE001
        return False


def _mono_font(point_size: int = 10) -> QFont:
    font = QFont()
    font.setFamilies(["Cascadia Mono", "Consolas", "Microsoft YaHei UI"])
    font.setPointSize(point_size)
    return font


def _reshade_state() -> tuple[str, str, str]:
    from patch import reshade

    state = reshade.status()
    if state.get("active"):
        return "启用中", "warning", "、".join(state["active"])
    if state.get("disabled"):
        if state.get("pending_restore") or state.get("owned"):
            return "已关闭", "success", "已由程序临时关闭（退出自动恢复）"
        return "已关闭", "success", "已手动关闭（退出不自动恢复）"
    return "未安装", "neutral", "未检测到 ReShade 代理 DLL"


def _probe_hid_readonly() -> tuple[str, str, str]:
    """只读探测 HID / 输入状态：绝不关闭 HidDevice._discovered。"""
    from patch import stealth_options
    from patch.input_hid import HidDevice

    settings = stealth_options.load()
    click_mode = str(settings.get("Click Mode", "sendinput")).lower()
    if click_mode == "postmessage":
        return "PostMessage", "warning", "兼容后台消息模式（实时生效）"

    if not settings.get("HID Input", True):
        return "SendInput", "neutral", "前台软件输入（HID 通道已关闭）"

    port = settings.get("HID Port", "AUTO")
    port_arg = None if port == "AUTO" else port

    probe_fn = getattr(HidDevice, "probe_status", None)
    if callable(probe_fn):
        info = probe_fn(port_arg)
        connected = bool(info.get("connected"))
        p = info.get("port")
        detail = str(info.get("detail") or info.get("mode") or "")
        if connected:
            return f"HID {p or ''}".strip(), "success", detail or "硬件通道已就绪"
        return str(info.get("mode") or "SendInput"), "warning", detail or "未检测到硬件，已回退前台 SendInput"

    cached = getattr(HidDevice, "_discovered", None)
    if cached is not None and getattr(cached, "is_open", False):
        return f"HID {getattr(cached, 'port', '')}".strip(), "success", "复用当前活跃会话"
    return "SendInput", "warning", "未连接 HID，使用前台软件输入"


class ConsoleController(QObject):
    """运行概览页与后台任务之间的唯一控制器（全异步 + 生命周期安全）。"""

    log_line = Signal(str, str)
    status_changed = Signal(str, str, str, str)  # key, value, tone, detail
    job_state_changed = Signal(str, bool)  # label, running
    toast_requested = Signal(str, str, str)  # title, message, tone
    runtime_state_changed = Signal(str, str)  # pill_text, tone
    reshade_action_changed = Signal(str, bool)  # button_text, enabled

    def __init__(self, embedded: bool = False, python: str | None = None, main_window=None, parent=None):
        super().__init__(parent)
        self.embedded = embedded
        self.python = python or sys.executable
        self.main_window = main_window
        self.proc: QProcess | None = None
        self.job = ""
        self._closing = False
        self._refresh_lock = threading.Lock()
        self._refreshing = False
        self._click_timer: QTimer | None = None
        self._click_left = 0
        self._click_cancel = threading.Event()
        self._launch_proc: subprocess.Popen | None = None
        self._launch_timer: QTimer | None = None
        self._launch_deadline = 0.0

        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(1500)
        self._poll_timer.timeout.connect(self.sync_runtime_state)
        if embedded:
            self._hook_communicate()
            self._poll_timer.start()

    # ---------------- 生命周期 ----------------
    def shutdown(self) -> None:
        self._closing = True
        self._click_cancel.set()
        self._poll_timer.stop()
        if self._click_timer is not None:
            self._click_timer.stop()
        if self._launch_timer is not None:
            self._launch_timer.stop()
        if self.proc is not None:
            try:
                self.proc.kill()
                self.proc.waitForFinished(500)
            except Exception:  # noqa: BLE001
                pass
            self.proc = None

    def _alive(self) -> bool:
        return (not self._closing) and shiboken6.isValid(self)

    def _emit_safe(self, sig, *args) -> None:
        if self._alive():
            try:
                sig.emit(*args)
            except RuntimeError:
                pass

    def log(self, text: str, level: str = "text") -> None:
        self._emit_safe(self.log_line, str(text), level)

    def toast(self, title: str, message: str, tone: str = "neutral") -> None:
        self._emit_safe(self.toast_requested, title, message, tone)

    # ---------------- 运行态同步（嵌入模式） ----------------
    def _hook_communicate(self) -> None:
        try:
            from ok.ui.qt.Communicate import communicate

            for attr in ("task", "task_done", "start_success", "window", "executor_exclusive"):
                sig = getattr(communicate, attr, None)
                if sig is not None:
                    sig.connect(lambda *_a: self.sync_runtime_state())
        except Exception:  # noqa: BLE001
            pass

    def sync_runtime_state(self) -> None:
        if not self._alive():
            return
        if not self.embedded:
            if self._launch_proc is not None and self._launch_proc.poll() is None:
                self._emit_safe(self.runtime_state_changed, "启动中…", "accent")
            else:
                self._emit_safe(self.runtime_state_changed, "恢复模式", "neutral")
            return
        try:
            from ok import og

            ctrl = getattr(getattr(og, "app", None), "start_controller", None)
            exe = getattr(og, "executor", None)
            if ctrl is not None and getattr(ctrl, "starting", False):
                self._emit_safe(self.runtime_state_changed, "启动中…", "accent")
            elif exe is not None and not getattr(exe, "paused", True):
                task = getattr(exe, "current_task", None)
                name = getattr(task, "name", "") if task is not None else ""
                label = f"运行中 · {name}" if name else "运行中"
                self._emit_safe(self.runtime_state_changed, label, "success")
            else:
                self._emit_safe(self.runtime_state_changed, "已就绪", "neutral")
        except Exception:  # noqa: BLE001
            self._emit_safe(self.runtime_state_changed, "已就绪", "neutral")

    def open_native_log_page(self) -> None:
        """跳转到主窗口自带的完整日志页并立即刷新日志尾部。"""
        mw = self.main_window
        if mw is not None and hasattr(mw, "log_page") and hasattr(mw, "switch_to"):
            mw.switch_to(mw.log_page)
            try:
                mw.log_page.poll()
            except Exception:  # noqa: BLE001
                pass

    def open_strategy_page(self) -> None:
        """跳转到「运行策略」配置页（嵌入与独立模式均支持）。"""
        mw = self.main_window
        if mw is None:
            return
        if callable(getattr(mw, "_standalone_switch", None)):
            mw._standalone_switch("strategy")
            return
        tab = getattr(mw, "stealth_strategy_tab", None)
        if tab is not None and hasattr(mw, "switch_to"):
            mw.switch_to(tab)
            return
        try:
            from ok.ui.qt.Communicate import communicate

            communicate.global_config.emit("Stealth")
        except Exception:  # noqa: BLE001
            pass

    # ---------------- 健康状态刷新 ----------------
    def refresh_status(self) -> None:
        with self._refresh_lock:
            if self._refreshing:
                return
            self._refreshing = True
        threading.Thread(target=self._collect_status, name="StatusRefresh", daemon=True).start()

    def _collect_status(self) -> None:
        try:
            from patch import stealth_options
            from patch.console_host import get_ui_identity

            settings = stealth_options.load()
            ident = get_ui_identity()
            self._emit_safe(
                self.status_changed,
                "身份",
                ident["title"],
                "success",
                f"标识 {ident['tag']}",
            )

            admin = _is_admin()
            self._emit_safe(
                self.status_changed,
                "权限",
                "管理员" if admin else "普通权限",
                "success" if admin else "warning",
                "完整前台输入权限" if admin else "可能被 UIPI 拦截",
            )

            try:
                rs_val, rs_tone, rs_detail = _reshade_state()
                self._emit_safe(self.status_changed, "ReShade", rs_val, rs_tone, rs_detail)
                if rs_val == "启用中":
                    self._emit_safe(self.reshade_action_changed, "临时关闭", True)
                elif rs_val == "已关闭":
                    self._emit_safe(self.reshade_action_changed, "恢复启用", True)
                else:
                    self._emit_safe(self.reshade_action_changed, "未安装", False)
            except Exception:  # noqa: BLE001
                self._emit_safe(self.status_changed, "ReShade", "未知", "neutral", "")
                self._emit_safe(self.reshade_action_changed, "不可用", False)

            try:
                method = str(settings.get("Capture Method", "DXGI"))
                cap_info = {}
                try:
                    from patch import capture_dxcam

                    getter = getattr(capture_dxcam, "get_capture_status", None)
                    if callable(getter):
                        cap_info = getter() or {}
                except Exception:  # noqa: BLE001
                    pass

                if self.embedded:
                    effective = str(cap_info.get("effective") or method)
                    if cap_info.get("hdr_fallback"):
                        detail = f"{method} 检测到 HDR，已自动回退"
                        self._emit_safe(self.status_changed, "采集", effective, "accent", detail)
                    else:
                        self._emit_safe(self.status_changed, "采集", effective, "success", "主采集会话托管中")
                else:
                    from patch.startup_probe import probe_capture

                    ok_probe, detail = probe_capture(frames=1)
                    self._emit_safe(
                        self.status_changed,
                        "采集",
                        str(cap_info.get("effective") or method),
                        "success" if ok_probe else "warning",
                        detail,
                    )
            except Exception:  # noqa: BLE001
                self._emit_safe(self.status_changed, "采集", "未知", "neutral", "")

            try:
                hid_val, hid_tone, hid_detail = _probe_hid_readonly()
                self._emit_safe(self.status_changed, "输入", hid_val, hid_tone, hid_detail)
            except Exception:  # noqa: BLE001
                self._emit_safe(self.status_changed, "输入", "未知", "neutral", "")

            # 第 6 张卡：急停热键与行为节律
            hotkey = str(settings.get("Emergency Stop Hotkey") or "Pause")
            humanize = bool(settings.get("Humanize", True))
            mins = int(settings.get("Session Minutes", 90))
            hk_val = "已关闭" if hotkey == "Disabled" else f"急停 {hotkey}"
            hk_tone = "warning" if hotkey == "Disabled" else "success"
            if humanize:
                hk_detail = f"行为抖动开 · {'连续上限 ' + str(mins) + 'min' if mins > 0 else '不限时长'}"
            else:
                hk_detail = "行为抖动已关闭"
            self._emit_safe(self.status_changed, "节律", hk_val, hk_tone, hk_detail)

            self.sync_runtime_state()
        finally:
            with self._refresh_lock:
                self._refreshing = False

    # ---------------- 独立模式：启动主程序 ----------------
    def launch_main_app(self) -> None:
        if self.embedded:
            return
        if self._launch_proc is not None and self._launch_proc.poll() is None:
            self.toast("正在启动", "主程序正在初始化，请稍候。", "accent")
            return

        from patch import stealth_options

        if stealth_options.load().get("Disable ReShade", True):
            try:
                from patch import reshade

                try:
                    ok, msg = reshade.disable(auto=True)
                except TypeError:
                    ok, msg = reshade.disable()
                self.log(f"[launch] {msg}", "ok" if ok else "warn")
                self.refresh_status()
            except Exception as exc:  # noqa: BLE001
                self.log(f"[launch] ReShade 处理失败：{exc}", "warn")

        env = dict(os.environ)
        # 绝不强行设置 OKWW_AUTOSTART=1，尊重用户的自动启动游戏开关
        env.pop("OKWW_AUTOSTART", None)
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONDONTWRITEBYTECODE"] = "1"

        try:
            os.makedirs(os.path.dirname(BOOT_LOG_PATH), exist_ok=True)
            with open(BOOT_LOG_PATH, "w", encoding="utf-8", errors="replace") as boot_log:
                proc = subprocess.Popen(
                    [self.python, "-OO", "stealth_main.py"],
                    cwd=ROOT,
                    env=env,
                    close_fds=True,
                    stdin=subprocess.DEVNULL,
                    stdout=boot_log,
                    stderr=subprocess.STDOUT,
                    creationflags=DETACHED_PROCESS | CREATE_NO_WINDOW,
                )
        except Exception as exc:  # noqa: BLE001
            self._restore_reshade_if_owned()
            self.log(f"[launch] 启动失败：{exc}", "err")
            self.toast("启动失败", str(exc), "danger")
            return

        self._launch_proc = proc
        self._launch_deadline = time.monotonic() + 2.5
        self._emit_safe(self.job_state_changed, "正在拉起主程序并检查健康状态…", True)
        self.sync_runtime_state()

        if self._launch_timer is None:
            self._launch_timer = QTimer(self)
            self._launch_timer.setInterval(200)
            self._launch_timer.timeout.connect(self._check_launch_health)
        self._launch_timer.start()

    def _restore_reshade_if_owned(self) -> None:
        try:
            from patch import reshade

            fn = getattr(reshade, "restore_on_exit", None)
            if callable(fn):
                fn()
        except Exception:  # noqa: BLE001
            pass

    def _check_launch_health(self) -> None:
        if not self._alive() or self._launch_proc is None:
            if self._launch_timer is not None:
                self._launch_timer.stop()
            return
        rc = self._launch_proc.poll()
        if rc is not None:
            self._launch_timer.stop()
            self._launch_proc = None
            self._restore_reshade_if_owned()
            self._emit_safe(self.job_state_changed, "", False)
            self.sync_runtime_state()
            tail = self._read_boot_log(40)
            self.log(f"[launch] 主程序在启动阶段退出（exit={rc}）", "err")
            if tail:
                self.log(tail, "err")
            self.toast("启动异常", f"主程序异常退出（exit={rc}），请查看下方输出。", "danger")
            return

        if time.monotonic() >= self._launch_deadline:
            self._launch_timer.stop()
            self._launch_proc = None
            self._emit_safe(self.job_state_changed, "", False)
            self.log("[launch] 主程序已正常拉起，独立窗口即将关闭。", "ok")
            app = QApplication.instance()
            if app is not None:
                QTimer.singleShot(350, app.quit)

    # ---------------- 维护子进程任务 ----------------
    def is_busy(self) -> bool:
        return self.proc is not None or bool(self.job)

    def cancel_job(self) -> None:
        if self._click_timer is not None and self._click_timer.isActive():
            self._click_timer.stop()
            self._click_cancel.set()
            self.job = ""
            self._emit_safe(self.job_state_changed, "", False)
            self.log("[click-test] 已取消点击验证", "muted")
            return
        if self.proc is not None:
            self.log(f"[job] 正在中止任务：{self.job}", "warn")
            try:
                self.proc.kill()
            except Exception:  # noqa: BLE001
                pass

    def run_job(self, kind: str, extra_args: list[str] | None = None, label_override: str = "") -> None:
        mapping = {
            "selfcheck": ("patch\\selfcheck.py", "补丁自检"),
            "audit": ("patch\\audit.py", "暴露面审计"),
            "update": ("patch\\updater.py", "上游更新"),
            "update_check": ("patch\\updater.py", "检查上游差异"),
            "rollback": ("patch\\updater.py", "回滚上次更新"),
            "check_release": ("patch\\updater.py", "检查本体新版"),
        }
        if kind not in mapping:
            return
        if self.is_busy():
            self.toast("任务进行中", "请等待当前任务完成或先点击取消。", "warning")
            return

        script, default_label = mapping[kind]
        label = label_override or default_label
        self.job = kind
        self._job_label = label
        self._job_lines: list[str] = []
        self._job_error_handled = False
        self._emit_safe(self.job_state_changed, f"正在运行{label}…", True)
        self.log(f"[job] 开始{label}…", "muted")

        self.proc = self._make_process()
        args = ["-u", "-OO", script]
        if extra_args is not None:
            args.extend(extra_args)
        elif kind == "update":
            args.extend(["--apply"])
        elif kind == "update_check":
            args.extend(["--check"])
        elif kind == "rollback":
            args.extend(["--rollback"])
        elif kind == "check_release":
            args.extend(["--check-release"])
        self.proc.start(_cli_python(self.python), args)

    def run_update_action(
        self,
        *,
        apply: bool,
        include_assets: bool = True,
        sync_deps: bool = False,
        mirror: str = "",
    ) -> None:
        args = ["--apply" if apply else "--check"]
        if not include_assets:
            args.append("--skip-assets")
        if apply and sync_deps:
            args.append("--sync-deps")
        mirror_clean = mirror.strip()
        if mirror_clean:
            args.extend(["--mirror", mirror_clean])
        kind = "update" if apply else "update_check"
        label = "应用上游更新" if apply else "检查上游差异"
        self.run_job(kind, extra_args=args, label_override=label)

    def run_rollback(self) -> None:
        self.run_job("rollback", extra_args=["--rollback"], label_override="回滚上次更新")

    def check_release(self, mirror: str = "") -> None:
        args = ["--check-release"]
        if mirror.strip():
            args.extend(["--mirror", mirror.strip()])
        self.run_job("check_release", extra_args=args, label_override="检查本体新版")

    def _make_process(self) -> QProcess:
        proc = QProcess(self)
        proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        proc.setWorkingDirectory(ROOT)
        proc.readyReadStandardOutput.connect(self._read_output)
        proc.finished.connect(self._on_finished)
        proc.errorOccurred.connect(self._on_process_error)
        try:
            proc.setCreateProcessArgumentsModifier(
                lambda args: setattr(args, "flags", args.flags | CREATE_NO_WINDOW)
            )
        except Exception:  # noqa: BLE001
            pass
        env = QProcessEnvironment.systemEnvironment()
        env.insert("PYTHONIOENCODING", "utf-8")
        env.insert("PYTHONUNBUFFERED", "1")
        env.insert("PYTHONDONTWRITEBYTECODE", "1")
        proc.setProcessEnvironment(env)
        return proc

    def _read_output(self) -> None:
        if self.proc is None:
            return
        text = bytes(self.proc.readAllStandardOutput()).decode("utf-8", "replace")
        for line in text.splitlines():
            self._job_lines.append(line)
            self.log(line)

    def _on_process_error(self, error) -> None:
        # 仅在进程启动失败或崩溃且不会触发 finished 时释放忙碌锁
        if error == QProcess.ProcessError.FailedToStart:
            job_label = getattr(self, "_job_label", "") or "任务"
            msg = self.proc.errorString() if self.proc is not None else "无法启动子进程"
            self._job_error_handled = True
            self.job = ""
            self.proc = None
            self._emit_safe(self.job_state_changed, "", False)
            self.log(f"[job] {job_label}启动失败：{msg}", "err")
            self.toast(f"{job_label}失败", f"无法启动子进程：{msg}", "danger")

    def _on_finished(self, code: int, _status) -> None:
        if getattr(self, "_job_error_handled", False):
            self._job_error_handled = False
            return
        # 读取退出前最后缓冲的字节，确保尾部不丢行
        self._read_output()
        job = self.job
        label = getattr(self, "_job_label", "") or {
            "selfcheck": "补丁自检",
            "audit": "暴露面审计",
            "update": "上游更新",
            "update_check": "检查上游差异",
            "rollback": "回滚上次更新",
            "check_release": "检查本体新版",
        }.get(job, "任务")
        self.job = ""
        self.proc = None
        self._emit_safe(self.job_state_changed, "", False)

        summary, tone = self._extract_job_outcome(job, code)
        self.log(f"[job] {label}{'完成' if code == 0 else '异常结束'}（exit={code}）", "ok" if code == 0 else "err")
        self.toast(label, summary, tone)
        if job in ("update", "rollback", "selfcheck"):
            self.refresh_status()

    def _extract_job_outcome(self, job: str, code: int) -> tuple[str, str]:
        lines = getattr(self, "_job_lines", [])
        full_text = "\n".join(lines)
        tail = "\n".join(lines[-12:])

        if job == "selfcheck":
            match = _SUMMARY_RE.search(tail)
            if match:
                return f"自检结果：{match.group(1)}（exit={code}）", ("success" if code == 0 else "danger")

        if job == "check_release":
            m = _RELEASE_RE.search(full_text)
            if code == 0 and m:
                tag = m.group(1)
                return f"GitHub 最新本体版本：{tag}（可前往 Releases 下载安装包）", "accent"
            if code != 0:
                return "检查本体版本失败，请检查网络或配置 GitHub 加速镜像。", "warning"

        if job in ("update", "update_check"):
            if code == 0:
                if "已经是最新" in full_text:
                    return "上游代码已是最新，无需更新。", "success"
                if job == "update_check":
                    for line in reversed(lines):
                        if "需要更新" in line:
                            return line.strip(), "accent"
                    return "差异检查完成，请查看下方输出清单。", "accent"
                if "依赖同步完成" in full_text:
                    return "上游更新与 Python 依赖同步均已完成并通过自检，重启主程序生效。", "success"
                if (
                    "[deps]" in full_text
                    or "requirements.txt" in full_text
                ) and any(k in full_text for k in ("检测到核心依赖", "依赖版本变化", "依赖", "sync-deps")):
                    return "上游更新完成，检测到核心依赖变化；建议勾选「同步 Python 依赖」或更新本体安装包，重启生效。", "warning"
                return "上游更新完成并已通过补丁自检，重启主程序生效。", "success"

            if "自动回滚" in full_text or "已回滚" in full_text:
                return "补丁自检未通过，已自动回滚到更新前状态（请查看下方 [FAIL] 详情）。", "danger"
            if any(k in full_text for k in ("限流", "403", "超时", "timeout", "ProxyError", "ConnectionError", "下载失败")):
                return "网络访问 GitHub 受限或超时，请在更新弹窗填写 GitHub 加速镜像后重试。", "warning"
            return f"更新未完成（exit={code}），请查看下方输出详情。", "danger"

        if job == "rollback":
            if code == 0:
                return "已回滚到上次更新前的文件状态，重启主程序生效。", "success"
            return "没有可用的更新备份或回滚失败。", "warning"

        if code == 0:
            return "执行完成，可展开下方输出查看详情。", "success"
        return f"执行失败（exit={code}），请查看下方输出。", "danger"

    # ---------------- 异步诊断与快捷操作 ----------------
    def toggle_reshade(self) -> None:
        if self.is_busy():
            return
        self.job = "reshade"
        self._emit_safe(self.job_state_changed, "正在切换 ReShade 状态…", True)

        def _worker():
            try:
                from patch import reshade

                state = reshade.status()
                if state.get("active"):
                    try:
                        ok, msg = reshade.disable(auto=False)
                    except TypeError:
                        ok, msg = reshade.disable()
                elif state.get("disabled"):
                    try:
                        ok, msg = reshade.enable(only_owned=False)
                    except TypeError:
                        ok, msg = reshade.enable()
                else:
                    ok, msg = True, "未检测到 ReShade 代理文件"
                self.log(f"[reshade] {msg}", "ok" if ok else "warn")
                self.toast("ReShade", msg, "success" if ok else "warning")
            except Exception as exc:  # noqa: BLE001
                self.log(f"[reshade] 操作失败：{exc}", "err")
                self.toast("ReShade 异常", str(exc), "danger")
            finally:
                self.job = ""
                self._emit_safe(self.job_state_changed, "", False)
                self.refresh_status()

        threading.Thread(target=_worker, name="ReShadeToggle", daemon=True).start()

    def probe_hid(self) -> None:
        if self.is_busy():
            return
        self.job = "hid"
        self._emit_safe(self.job_state_changed, "正在探测 HID 硬件通道…", True)

        def _worker():
            try:
                from patch.stealth_options import _run_hid_test_sync

                ok, msg = _run_hid_test_sync()
                self.log(f"[hid] {msg}", "ok" if ok else "warn")
                self.toast("HID 通道探测", msg, "success" if ok else "warning")
            except Exception as exc:  # noqa: BLE001
                self.log(f"[hid] 探测失败：{exc}", "err")
                self.toast("HID 探测异常", str(exc), "danger")
            finally:
                self.job = ""
                self._emit_safe(self.job_state_changed, "", False)
                self.refresh_status()

        threading.Thread(target=_worker, name="HidProbe", daemon=True).start()

    def screenshot(self) -> None:
        """异步即时抓取游戏窗口帧并保存（绝不阻塞 GUI 线程，无多余倒计时）。"""
        if self.is_busy():
            self.toast("任务进行中", "请等待当前任务完成。", "warning")
            return
        self.job = "screenshot"
        self._emit_safe(self.job_state_changed, "正在截取当前游戏画面…", True)

        def _worker():
            cap = None
            try:
                from types import SimpleNamespace

                import cv2
                import win32gui

                from patch.capture_dxcam import DesktopBitBltCaptureMethod

                hwnd = win32gui.FindWindow("UnrealWindow", None)
                if not hwnd:
                    self.log("[screenshot] 未找到目标游戏窗口", "warn")
                    self.toast("截图失败", "未找到运行中的游戏窗口。", "warning")
                    return
                left, top = win32gui.ClientToScreen(hwnd, (0, 0))
                _, _, width, height = win32gui.GetClientRect(hwnd)
                if width <= 0 or height <= 0:
                    self.log("[screenshot] 游戏窗口已最小化或尺寸无效", "warn")
                    self.toast("截图失败", "游戏窗口当前尺寸无效（可能已最小化）。", "warning")
                    return

                win = SimpleNamespace(hwnd=hwnd, x=left, y=top, width=width, height=height)
                cap = DesktopBitBltCaptureMethod(win)
                frame = cap.do_get_frame()
                if frame is None:
                    self.log("[screenshot] 抓帧失败，请确认游戏未被遮挡", "warn")
                    self.toast("截图失败", "未能抓取到有效画面帧。", "warning")
                    return

                folder = os.path.join(ROOT, "screenshots")
                os.makedirs(folder, exist_ok=True)
                filename = time.strftime("manual_%Y%m%d_%H%M%S.png")
                path = os.path.join(folder, filename)
                cv2.imwrite(path, frame)
                self.log(f"[screenshot] 已保存：{path}", "ok")
                self.toast("截图已保存", filename, "success")
            except Exception as exc:  # noqa: BLE001
                self.log(f"[screenshot] 异常：{exc}", "err")
                self.toast("截图异常", str(exc), "danger")
            finally:
                if cap is not None:
                    try:
                        cap.close()
                    except Exception:  # noqa: BLE001
                        pass
                self.job = ""
                self._emit_safe(self.job_state_changed, "", False)

        threading.Thread(target=_worker, name="ManualScreenshot", daemon=True).start()

    def test_click(self) -> None:
        """非阻塞点击验证：QTimer 倒计时 + 后台线程发送点击并比对画面差异。"""
        if self.is_busy():
            self.toast("任务进行中", "请等待当前任务完成。", "warning")
            return
        self.job = "click_test"
        self._click_cancel.clear()
        self._click_left = 4
        self._emit_safe(self.job_state_changed, "点击验证：4 秒后执行，请切回游戏窗口…", True)
        self.log("[click-test] 4 秒后在游戏中心发送测试点击，请将游戏窗口切到前台（可随时取消）", "accent")

        if self._click_timer is None:
            self._click_timer = QTimer(self)
            self._click_timer.setInterval(1000)
            self._click_timer.timeout.connect(self._tick_click_test)
        self._click_timer.start()

    def _tick_click_test(self) -> None:
        if not self._alive() or self._click_cancel.is_set():
            if self._click_timer is not None:
                self._click_timer.stop()
            return
        self._click_left -= 1
        if self._click_left > 0:
            self._emit_safe(self.job_state_changed, f"点击验证：{self._click_left} 秒后执行，请切回游戏窗口…", True)
            self.log(f"[click-test] {self._click_left} 秒后执行…", "muted")
            return
        self._click_timer.stop()
        self._emit_safe(self.job_state_changed, "点击验证：正在发送点击并检测画面变化…", True)
        threading.Thread(target=self._run_click_test_worker, name="ClickTestWorker", daemon=True).start()

    def _run_click_test_worker(self) -> None:
        cap = None
        try:
            from types import SimpleNamespace

            import numpy as np
            import win32api
            import win32gui

            from patch.capture_dxcam import DesktopBitBltCaptureMethod
            from patch.input_hid import _sendinput_mouse

            hwnd = win32gui.FindWindow("UnrealWindow", None)
            if not hwnd:
                self.log("[click-test] 未找到游戏窗口", "warn")
                self.toast("点击验证", "未找到运行中的游戏窗口。", "warning")
                return

            left, top = win32gui.ClientToScreen(hwnd, (0, 0))
            _, _, width, height = win32gui.GetClientRect(hwnd)
            if width <= 0 or height <= 0:
                self.log("[click-test] 游戏窗口尺寸无效", "warn")
                self.toast("点击验证", "游戏窗口已最小化或尺寸无效。", "warning")
                return
            sx, sy = left + width // 2, top + height // 2

            try:
                from patch.mask_identity import focus_game_window

                focused = focus_game_window()
            except Exception:  # noqa: BLE001
                focused = False
            fg = win32gui.GetForegroundWindow()
            self.log(
                f"[click-test] 坐标=({sx},{sy}) 切前台={'成功' if focused else '未切换'} "
                f"当前前台={'游戏' if fg == hwnd else '其他窗口'}",
                "accent",
            )

            cap = DesktopBitBltCaptureMethod(
                SimpleNamespace(hwnd=hwnd, x=left, y=top, width=width, height=height)
            )
            before = cap.do_get_frame()
            win32api.SetCursorPos((sx, sy))
            time.sleep(0.08)
            if _sendinput_mouse("left", True):
                time.sleep(0.06)
                _sendinput_mouse("left", False)
                self.log("[click-test] SendInput 左键点击已投递", "accent")
            else:
                self.log("[click-test] SendInput 投递失败（检查管理员权限或 UIPI）", "err")
                self.toast("点击验证失败", "SendInput 投递失败。", "danger")
                return

            time.sleep(0.85)
            after = cap.do_get_frame()
            if before is None or after is None:
                self.log("[click-test] 取帧失败，无法比对画面差异", "warn")
                self.toast("点击验证", "取帧失败，无法比对画面。", "warning")
                return

            diff = float(np.abs(before.astype(np.int16) - after.astype(np.int16)).mean())
            ok = diff > 2.0
            verdict = "点击生效（画面已响应）" if ok else "画面无明显变化（可能未命中可交互区或被拦截）"
            self.log(f"[click-test] 画面差异 {diff:.2f} → {verdict}", "ok" if ok else "warn")
            self.toast("点击验证结果", f"差异 {diff:.2f} · {verdict}", "success" if ok else "warning")
        except Exception as exc:  # noqa: BLE001
            self.log(f"[click-test] 异常：{exc}", "err")
            self.toast("点击验证异常", str(exc), "danger")
        finally:
            if cap is not None:
                try:
                    cap.close()
                except Exception:  # noqa: BLE001
                    pass
            self.job = ""
            self._emit_safe(self.job_state_changed, "", False)

    def _read_boot_log(self, max_lines: int = 80) -> str:
        try:
            with open(BOOT_LOG_PATH, "r", encoding="utf-8", errors="replace") as fp:
                lines = fp.read().splitlines()
            return "\n".join(lines[-max_lines:]).strip()
        except OSError:
            return ""

    def show_boot_log(self) -> None:
        text = self._read_boot_log(120)
        if not text:
            self.toast("启动日志", "当前还没有启动日志记录。", "neutral")
            return
        self.log("── 最近启动日志 ──", "accent")
        self.log(text, "text")


class _HealthCard(Card):
    """单张健康状态卡片：状态点 + 标题 + 主数值 + 副说明 + 可选内联动作按钮。"""

    def __init__(self, title: str, action_text: str = "", action_slot=None, parent=None):
        super().__init__(parent, look="inset")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(6)

        top = QHBoxLayout()
        top.setSpacing(8)
        self.dot = StatusDot("neutral", self)
        top.addWidget(self.dot)
        top.addWidget(Label(title, "caption", self))
        top.addStretch(1)
        self.action_btn = None
        if action_text and action_slot is not None:
            self.action_btn = Button(action_text, variant="subtle", size="small", parent=self)
            self.action_btn.clicked.connect(action_slot)
            top.addWidget(self.action_btn)
        lay.addLayout(top)

        self.value_label = Label("检测中…", "strong", self)
        lay.addWidget(self.value_label)
        self.detail_label = Label(" ", "caption", self, word_wrap=True)
        lay.addWidget(self.detail_label)

    def update_state(self, value: str, tone: str, detail: str = "") -> None:
        self.value_label.setText(value)
        self.detail_label.setText(detail or " ")
        self.dot.set_tone(tone if tone in ("neutral", "accent", "success", "warning", "danger") else "neutral")


class ConsolePage(QWidget):
    """「运行概览」页面：健康状态网格 + 分组维护栏 + 折叠任务输出抽屉。"""

    def __init__(self, controller: ConsoleController, embedded: bool = False, parent=None):
        super().__init__(parent)
        self.setObjectName("RuntimeOverviewPage")
        self.controller = controller
        self.embedded = embedded
        self._cards: dict[str, _HealthCard] = {}
        self._dividers: list[QFrame] = []
        self._action_buttons: list[Button] = []
        self._output_expanded = False

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        contents = QWidget()
        contents.setObjectName("scrollContents")
        body = QVBoxLayout(contents)
        body.setContentsMargins(24, 18, 24, 24)
        body.setSpacing(16)

        body.addLayout(self._build_header())
        body.addWidget(self._build_health_section())
        body.addWidget(self._build_reshade_policy_bar())
        body.addWidget(self._build_tools_section())
        body.addWidget(self._build_output_drawer(), 1)
        body.addLayout(self._build_footer())

        scroll.setWidget(contents)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)

        controller.log_line.connect(self.append_log)
        controller.status_changed.connect(self.set_status)
        controller.job_state_changed.connect(self._on_job_state)
        controller.toast_requested.connect(self._show_toast)
        controller.runtime_state_changed.connect(self._on_runtime_state)
        controller.reshade_action_changed.connect(self._on_reshade_action)
        theme.changed.connect(self._restyle)

        self._restyle()
        self.sync_reshade_switches()
        controller.sync_runtime_state()
        controller.refresh_status()

    # ---------------- 布局分区 ----------------
    def _build_header(self) -> QHBoxLayout:
        head = QHBoxLayout()
        head.setSpacing(12)

        titles = QVBoxLayout()
        titles.setSpacing(2)
        titles.addWidget(Label("运行概览", "display", self))
        subtitle = "运行环境状态、诊断工具与维护入口" if self.embedded else "独立预检与恢复控制台"
        titles.addWidget(Label(subtitle, "secondary", self))
        head.addLayout(titles)

        self.pill = Pill("已就绪", "neutral", self)
        head.addWidget(self.pill, 0, Qt.AlignmentFlag.AlignVCenter)
        head.addStretch(1)

        refresh_btn = Button("刷新状态", icon="refresh", variant="subtle", size="small", parent=self)
        refresh_btn.clicked.connect(self.controller.refresh_status)
        head.addWidget(refresh_btn, 0, Qt.AlignmentFlag.AlignVCenter)

        if self.embedded:
            log_btn = Button("完整日志", icon="file", variant="secondary", size="small", parent=self)
            log_btn.clicked.connect(self.controller.open_native_log_page)
            head.addWidget(log_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        else:
            self.btn_launch = Button("启动主程序", icon="play", variant="primary", parent=self)
            self.btn_launch.setMinimumHeight(36)
            self.btn_launch.clicked.connect(self.controller.launch_main_app)
            head.addWidget(self.btn_launch, 0, Qt.AlignmentFlag.AlignVCenter)
        return head

    def _build_health_section(self) -> QWidget:
        box = QWidget(self)
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        lay.addWidget(Label("环境健康", "section", box))

        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(12)

        specs = [
            ("身份", "窗口身份", "", None),
            ("权限", "进程权限", "", None),
            ("采集", "画面采集", "", None),
            ("输入", "输入通道", "探测", self.controller.probe_hid),
            ("ReShade", "ReShade 代理", "切换", self.controller.toggle_reshade),
            ("节律", "急停与节律", "策略", self.controller.open_strategy_page),
        ]
        for idx, (key, title, act_text, act_slot) in enumerate(specs):
            card = _HealthCard(title, act_text, act_slot, box)
            self._cards[key] = card
            if card.action_btn is not None:
                self._action_buttons.append(card.action_btn)
            row, col = divmod(idx, 3)
            grid.addWidget(card, row, col)
        for col in range(3):
            grid.setColumnStretch(col, 1)
        lay.addLayout(grid)
        return box

    def _build_reshade_policy_bar(self) -> Card:
        """直达 ReShade 自动关闭 / 退出恢复开关条，与「运行策略」实时双向同步。"""
        card = Card(self, look="inset")
        lay = QHBoxLayout(card)
        lay.setContentsMargins(16, 10, 16, 10)
        lay.setSpacing(14)

        lay.addWidget(Label("ReShade 自动管理", "strong", card))
        lay.addWidget(Label("自动识别游戏目录中的 ReShade 代理 DLL，防止画质滤镜影响识别", "caption", card))
        lay.addStretch(1)

        lay.addWidget(Label("启动前自动关闭", "caption", card))
        self.sw_reshade_disable = Switch(parent=card)
        self.sw_reshade_disable.setToolTip("启动主程序前自动临时改名 ReShade 代理 DLL（需先退出游戏）")
        self.sw_reshade_disable.toggled.connect(
            lambda checked: self._on_reshade_policy_toggled("Disable ReShade", bool(checked))
        )
        lay.addWidget(self.sw_reshade_disable)

        lay.addSpacing(8)
        lay.addWidget(Label("退出时自动恢复", "caption", card))
        self.sw_reshade_restore = Switch(parent=card)
        self.sw_reshade_restore.setToolTip("退出主程序时自动恢复由本程序关闭的 ReShade 代理 DLL")
        self.sw_reshade_restore.toggled.connect(
            lambda checked: self._on_reshade_policy_toggled("Restore ReShade On Exit", bool(checked))
        )
        lay.addWidget(self.sw_reshade_restore)
        return card

    def sync_reshade_switches(self) -> None:
        try:
            from patch import stealth_options

            cfg = stealth_options.load()
            with QSignalBlocker(self.sw_reshade_disable):
                self.sw_reshade_disable.setChecked(bool(cfg.get("Disable ReShade", True)))
            with QSignalBlocker(self.sw_reshade_restore):
                self.sw_reshade_restore.setChecked(bool(cfg.get("Restore ReShade On Exit", True)))
        except Exception:  # noqa: BLE001
            pass

    def _on_reshade_policy_toggled(self, key: str, checked: bool) -> None:
        try:
            from patch import stealth_options

            stealth_options.save({key: checked})
            label = "启动前自动关闭 ReShade" if key == "Disable ReShade" else "退出时自动恢复 ReShade"
            self._show_toast("ReShade 自动管理", f"{label}：{'已开启' if checked else '已关闭'}", "success")
            # 同步更新「运行策略」页里已构造的开关（如有）
            mw = self.controller.main_window
            strat = getattr(mw, "stealth_strategy_tab", None)
            if strat is not None:
                page = strat.page() if hasattr(strat, "is_built") and strat.is_built() else (strat if hasattr(strat, "config_widget_by_key") else None)
                editor = getattr(page, "config_widget_by_key", {}).get(key) if page is not None else None
                if editor is not None and hasattr(editor, "update_value"):
                    editor.update_value()
        except Exception as exc:  # noqa: BLE001
            self._show_toast("保存失败", str(exc), "danger")

    def _build_tools_section(self) -> Card:
        card = Card(self)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(12)

        # 忙碌进度条（默认隐藏）
        self.busy_row = QWidget(card)
        busy_lay = QHBoxLayout(self.busy_row)
        busy_lay.setContentsMargins(0, 0, 0, 4)
        busy_lay.setSpacing(10)
        self.busy_ring = ProgressRing(18, parent=self.busy_row)
        self.busy_label = Label("", "strong", self.busy_row)
        self.cancel_btn = Button("取消", icon="x", variant="subtle", size="small", parent=self.busy_row)
        self.cancel_btn.clicked.connect(self.controller.cancel_job)
        busy_lay.addWidget(self.busy_ring)
        busy_lay.addWidget(self.busy_label, 1)
        busy_lay.addWidget(self.cancel_btn)
        self.busy_row.hide()
        lay.addWidget(self.busy_row)

        # 分组 1：诊断工具
        diag_row = QHBoxLayout()
        diag_row.setSpacing(8)
        diag_row.addWidget(Label("诊断", "caption", card))
        diag_row.addSpacing(4)
        for text, icon_name, slot in (
            ("补丁自检", "check", lambda: self._run_with_expand("selfcheck")),
            ("暴露面审计", "scan", lambda: self._run_with_expand("audit")),
            ("游戏截图", "camera", self.controller.screenshot),
            ("点击验证", "pulse", self._run_click_test),
        ):
            btn = Button(text, icon=icon_name, variant="secondary", size="small", parent=card)
            btn.clicked.connect(slot)
            self._action_buttons.append(btn)
            diag_row.addWidget(btn)
        diag_row.addStretch(1)
        lay.addLayout(diag_row)

        div = QFrame(card)
        div.setFixedHeight(1)
        self._dividers.append(div)
        lay.addWidget(div)

        # 分组 2：维护与更新
        maint_row = QHBoxLayout()
        maint_row.setSpacing(8)
        maint_row.addWidget(Label("维护", "caption", card))
        maint_row.addSpacing(4)
        btn_update = Button("更新上游", icon="download", variant="secondary", size="small", parent=card)
        btn_update.setToolTip("检查或应用上游任务代码与图片素材更新（含镜像/依赖/回滚选项）")
        btn_update.clicked.connect(self._open_update_dialog)
        self._action_buttons.append(btn_update)
        maint_row.addWidget(btn_update)

        btn_release = Button("检查本体新版", icon="link", variant="subtle", size="small", parent=card)
        btn_release.setToolTip("检查 DisplayHelper 本体 GitHub Releases 最新版本")
        btn_release.clicked.connect(self._run_check_release)
        self._action_buttons.append(btn_release)
        maint_row.addWidget(btn_release)

        btn_boot = Button("启动日志", icon="file", variant="subtle", size="small", parent=card)
        btn_boot.clicked.connect(self._show_boot_log)
        maint_row.addWidget(btn_boot)

        btn_dir = Button("打开目录", icon="folder", variant="subtle", size="small", parent=card)
        btn_dir.clicked.connect(lambda: os.startfile(ROOT))
        maint_row.addWidget(btn_dir)
        maint_row.addStretch(1)
        lay.addLayout(maint_row)
        return card

    def _build_output_drawer(self) -> Card:
        card = Card(self)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(10)

        head = QHBoxLayout()
        head.setSpacing(8)
        self.toggle_btn = Button("任务输出", icon="chevron-right", variant="subtle", size="small", parent=card)
        self.toggle_btn.clicked.connect(self.toggle_output)
        head.addWidget(self.toggle_btn)

        self.preview_label = Label("暂无任务输出", "caption", card)
        head.addWidget(self.preview_label, 1)

        clear_btn = Button("清空", icon="trash", variant="subtle", size="small", parent=card)
        clear_btn.clicked.connect(self._clear_output)
        head.addWidget(clear_btn)
        lay.addLayout(head)

        self.log = QPlainTextEdit(card)
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(2500)
        self.log.setMinimumHeight(210)
        self.log.setFont(_mono_font(10))
        self.log.setPlaceholderText("运行自检、审计、更新或点击验证时，输出会显示在这里。")
        self.log.hide()
        lay.addWidget(self.log, 1)
        return card

    def _build_footer(self) -> QHBoxLayout:
        foot = QHBoxLayout()
        foot.setSpacing(8)
        foot.addStretch(1)
        foot.addWidget(Label(f"控制台 v{PATCH_VERSION}", "caption", self))
        return foot

    # ---------------- 交互 ----------------
    def _run_with_expand(self, kind: str) -> None:
        self.set_output_expanded(True)
        self.controller.run_job(kind)

    def _run_click_test(self) -> None:
        self.set_output_expanded(True)
        self.controller.test_click()

    def _show_boot_log(self) -> None:
        self.set_output_expanded(True)
        self.controller.show_boot_log()

    def _run_check_release(self) -> None:
        prefs = _load_updater_prefs()
        self.set_output_expanded(True)
        self.controller.check_release(mirror=prefs.get("mirror", ""))

    def _open_update_dialog(self) -> None:
        prefs = _load_updater_prefs()
        dlg = Dialog(
            self,
            "上游热更新与版本管理",
            "「更新上游」仅同步上游游戏任务脚本与识别素材，并在完成后自动自检（失败自动回滚）；"
            "补丁本体、界面与运行环境升级请通过 GitHub Releases 获取最新安装包。",
            ok_text="立即更新",
            cancel_text="取消",
            width=520,
        )

        cb_assets = QCheckBox("同步图片与识别素材（assets/，游戏大版本更新建议勾选）", dlg.panel)
        cb_assets.setChecked(bool(prefs.get("include_assets", True)))
        dlg.body.addWidget(cb_assets)

        cb_deps = QCheckBox("同步 Python 依赖（--sync-deps，requirements.txt 变更时自动安装）", dlg.panel)
        cb_deps.setChecked(bool(prefs.get("sync_deps", False)))
        dlg.body.addWidget(cb_deps)

        mirror_box = QVBoxLayout()
        mirror_box.setContentsMargins(0, 4, 0, 0)
        mirror_box.setSpacing(4)
        mirror_box.addWidget(Label("GitHub 加速镜像前缀（可选，留空直连）", "caption", dlg.panel))
        mirror_edit = QLineEdit(str(prefs.get("mirror") or ""), dlg.panel)
        mirror_edit.setPlaceholderText("例如：https://ghproxy.net/  （直连失败或超时时填写）")
        mirror_edit.setClearButtonEnabled(True)
        mirror_box.addWidget(mirror_edit)
        dlg.body.addLayout(mirror_box)

        # 底部快捷链接：检查本体 Release / 打开 Releases 页面 / 手动回滚（有备份时）
        extra_row = QHBoxLayout()
        extra_row.setContentsMargins(0, 4, 0, 0)
        extra_row.setSpacing(8)
        btn_rel = Button("打开本体 Releases 页面", icon="link", variant="subtle", size="small", parent=dlg.panel)
        btn_rel.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(RELEASE_LATEST_URL)))
        extra_row.addWidget(btn_rel)
        if _has_update_backup():
            btn_rb = Button("回滚上次更新", icon="reset", variant="subtle", size="small", parent=dlg.panel)
            btn_rb.clicked.connect(lambda: dlg._finish(False, "rollback"))
            extra_row.addWidget(btn_rb)
        extra_row.addStretch(1)
        dlg.body.addLayout(extra_row)

        dlg.add_button("check_only", "仅检查差异", variant="secondary")

        accepted = dlg.exec()
        choice = dlg.choice
        new_prefs = {
            "include_assets": cb_assets.isChecked(),
            "sync_deps": cb_deps.isChecked(),
            "mirror": mirror_edit.text().strip(),
        }
        dlg.deleteLater()

        if accepted or choice == "check_only":
            _save_updater_prefs(new_prefs)
            self.set_output_expanded(True)
            self.controller.run_update_action(
                apply=bool(accepted),
                include_assets=new_prefs["include_assets"],
                sync_deps=new_prefs["sync_deps"],
                mirror=new_prefs["mirror"],
            )
        elif choice == "rollback":
            if confirm(
                self,
                "回滚上次上游更新？",
                "将把受管文件恢复至上次更新前的备份状态。",
                ok_text="确认回滚",
                danger=True,
            ):
                self.set_output_expanded(True)
                self.controller.run_rollback()

    def toggle_output(self) -> None:
        self.set_output_expanded(not self._output_expanded)

    def set_output_expanded(self, expanded: bool) -> None:
        self._output_expanded = bool(expanded)
        self.log.setVisible(self._output_expanded)
        try:
            self.toggle_btn.set_icon("chevron-down" if self._output_expanded else "chevron-right")
        except Exception:  # noqa: BLE001
            pass

    def _clear_output(self) -> None:
        self.log.clear()
        self.preview_label.setText("暂无任务输出")

    def set_status(self, key: str, value: str, tone: str, detail: str = "") -> None:
        card = self._cards.get(key)
        if card is not None:
            card.update_state(value, tone, detail)

    def _on_reshade_action(self, text: str, enabled: bool) -> None:
        card = self._cards.get("ReShade")
        if card is not None and card.action_btn is not None:
            card.action_btn.setText(text)
            card.action_btn.setEnabled(enabled and not self.controller.is_busy())

    def _on_runtime_state(self, text: str, tone: str) -> None:
        self.pill.setText(text)
        self.pill.set_tone(tone if tone in ("neutral", "accent", "success", "warning", "danger") else "neutral")

    def _on_job_state(self, label: str, running: bool) -> None:
        self.busy_row.setVisible(running)
        self.busy_label.setText(label)
        for btn in self._action_buttons:
            btn.setEnabled(not running)
        if hasattr(self, "btn_launch"):
            self.btn_launch.setEnabled(not running)

    def _show_toast(self, title: str, message: str, tone: str) -> None:
        try:
            win = self.window()
            if win is not None and win.isVisible():
                show_toast(
                    win,
                    message,
                    title=title,
                    tone=tone if tone in ("neutral", "accent", "success", "warning", "danger") else "neutral",
                    duration=4200,
                )
        except Exception:  # noqa: BLE001
            pass

    # ---------------- 样式与日志 ----------------
    def _restyle(self) -> None:
        try:
            line = theme.color("border").name()
            bg = theme.color("surface_alt").name()
            fg = theme.color("text").name()
            muted = theme.color("text_tertiary").name()
            for div in self._dividers:
                div.setStyleSheet(f"background:{line};border:0;")
            self.log.setStyleSheet(
                f"QPlainTextEdit{{background:{bg};border:1px solid {line};border-radius:10px;"
                f"padding:10px;color:{fg};}}"
                f"QPlainTextEdit::placeholder{{color:{muted};}}"
            )
        except Exception:  # noqa: BLE001
            pass

    def append_log(self, text: str, level: str = "text") -> None:
        if not text:
            return
        if level == "text":
            upper = text.upper()
            if "[FAIL]" in upper or "ERROR" in upper or "TRACEBACK" in upper:
                level = "err"
            elif "WARNING" in upper:
                level = "warn"
            elif "[PASS]" in upper:
                level = "ok"

        if level == "err" and not self._output_expanded:
            self.set_output_expanded(True)

        last_line = text.strip().splitlines()[-1] if text.strip() else ""
        if last_line:
            self.preview_label.setText(last_line[:76] + ("…" if len(last_line) > 76 else ""))

        token = {
            "err": "danger",
            "warn": "warning",
            "ok": "success",
            "accent": "accent",
            "muted": "text_tertiary",
            "text": "text",
        }.get(level, "text")
        try:
            color = theme.color(token)
        except Exception:  # noqa: BLE001
            color = QColor("#3b4048")

        cursor = self.log.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        fmt = QTextCharFormat()
        fmt.setForeground(color)
        cursor.insertText(text + "\n", fmt)
        self.log.setTextCursor(cursor)
        self.log.ensureCursorVisible()
