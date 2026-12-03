# -*- coding: utf-8 -*-
r"""
stealth_main.py — 反检测版的启动入口（**不修改上游的 main.py**）

为什么单独一个入口：上游更新会直接覆盖 `main.py` / `config.py`。
把启动流程放在独立文件里，更新之后补丁仍然生效，只需要重跑一次自检。

启动顺序（顺序本身有讲究，见 patch/mask_identity.py 的 docstring）：

    1. 读 GUI 设置            configs/Stealth.json
    2. early()                改 config（标题/日志/采集/链接）、随机互斥体、关电源请求
    3. OK(config)             上游初始化：日志、OCR、设备管理器
    4. apply()                运行期补丁（窗口写操作、静音、快捷方式、更新检查、采集链）
    5. install_hid() / humanize() / hotkey()
    6. ok.start()             开 GUI

用法：

    .\.venv\Scripts\python.exe -OO stealth_main.py
"""
from __future__ import annotations

import atexit
import os
import sys

if __name__ == "__main__":
    from config import config

    from patch import stealth_options

    settings = stealth_options.load()
    boot_test = os.environ.get("OKWW_BOOT_TEST") == "1"

    reshade_msg = "启动自动禁用 ReShade：已在运行策略关闭"
    if settings.get("Disable ReShade", True) and not boot_test:
        try:
            from patch import reshade

            _rs_ok, _rs_detail = reshade.disable(auto=True)
            reshade_msg = f"ReShade 启动检查：{_rs_detail}"
        except Exception as exc:  # noqa: BLE001
            reshade_msg = f"ReShade 启动检查异常：{exc}"
    elif boot_test:
        reshade_msg = "ReShade 启动检查：boot test 跳过"

    from patch.mask_identity import apply as apply_mask
    from patch.mask_identity import early as early_mask
    from patch.mask_identity import unpin_game_window

    early_mask(config, settings)

    # 插件模板补充必须在 OK() 之前：ok-script 在 OK() 里加载插件，
    # 「角色评分模板」下拉的选项是在那一刻用 template_names() 生成并固定的，
    # 之后再注入莉莉就来不及了。
    try:
        from patch import echo_templates

        echo_templates.install()
    except Exception:  # noqa: BLE001
        pass

    from ok import OK

    ok = OK(config)

    from patch import hotkey
    from patch.humanize import install as install_human
    from patch.input_hid import install as install_hid
    from patch.input_hid import release_all as release_hid_inputs

    _cleanup_done = False

    def _cleanup_stealth() -> None:
        global _cleanup_done
        if _cleanup_done:
            return
        _cleanup_done = True
        try:
            hotkey.stop()
        except Exception:  # noqa: BLE001
            pass
        try:
            release_hid_inputs()
        except Exception:  # noqa: BLE001
            pass
        try:
            unpin_game_window()
        except Exception:  # noqa: BLE001
            pass
        if not boot_test:
            try:
                from patch import reshade

                reshade.restore_on_exit()
            except Exception:  # noqa: BLE001
                pass

    atexit.register(_cleanup_stealth)

    apply_mask(config, settings)
    try:
        hid_dev = install_hid(config, settings)
    except Exception:
        _cleanup_stealth()
        try:
            ok.quit()
        except Exception:  # noqa: BLE001
            pass
        raise
    install_human(config, settings)
    hotkey_active = hotkey.install(exit_event=ok.exit_event, settings=settings)

    admin = False
    try:
        import ctypes

        admin = bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:  # noqa: BLE001
        pass
    if not admin:
        print("[stealth] 警告：当前不是管理员。游戏以管理员运行时，"
              "SendInput 会被 UIPI 拦截（表现为一直点同一个地方）。", flush=True)

    windows = config.get("windows") or {}
    try:
        from patch.startup_probe import probe_capture

        probe_ok, probe_detail = probe_capture()
    except Exception as exc:  # noqa: BLE001
        probe_ok, probe_detail = True, f"跳过({exc})"
    if not probe_ok:
        print(f"[stealth] 警告：采集探针失败（{probe_detail}）——"
              "取不到游戏画面时，ok-ww 会一直提示未连接并反复启动游戏。", flush=True)

    summary = (
        f"[stealth] title={config.get('gui_title')}  log={config.get('log_file')}  "
        f"capture={' > '.join(windows.get('capture_method') or [])}  "
        f"probe={probe_detail}  "
        f"input={'HID ' + hid_dev.port if hid_dev else 'SendInput'}  "
        f"hotkey={settings.get('Emergency Stop Hotkey', 'Pause') if hotkey_active else 'off'}  "
        f"humanize={'on' if settings.get('Humanize', True) else 'off'}"
        f"（{settings.get('Session Minutes')}min）  admin={'yes' if admin else 'NO'}"
    )
    print(f"[reshade] {reshade_msg}", flush=True)
    print(summary, flush=True)

    try:
        from ok.util.logger import Logger

        stealth_logger = Logger.get_logger("display")
        stealth_logger.info(reshade_msg)
        stealth_logger.info(summary)
        if not admin:
            stealth_logger.warning("当前不是管理员，游戏以管理员运行时 SendInput 可能被 UIPI 拦截")
        if not probe_ok:
            stealth_logger.warning(f"采集探针失败（{probe_detail}）")
    except Exception:  # noqa: BLE001
        pass

    if boot_test:
        # 启动自检：跑完 early/OK/apply/install 但不进 GUI
        print("[stealth] boot test ok", flush=True)
        _cleanup_stealth()
        try:
            ok.quit()
        except Exception:  # noqa: BLE001
            pass
        os._exit(0)

    ok.start()
