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

import os
import sys

if __name__ == "__main__":
    from config import config

    from patch import stealth_options

    settings = stealth_options.load()

    if settings.get("Disable ReShade", True) and os.environ.get("OKWW_BOOT_TEST") != "1":
        try:
            from patch import reshade

            reshade.disable(auto=True)
        except Exception:  # noqa: BLE001
            pass

    from patch.mask_identity import apply as apply_mask
    from patch.mask_identity import early as early_mask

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

    apply_mask(config, settings)
    try:
        hid_dev = install_hid(config, settings)
    except Exception:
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

    print(
        f"[stealth] title={config.get('gui_title')}  log={config.get('log_file')}  "
        f"capture={' > '.join(windows.get('capture_method') or [])}  "
        f"probe={probe_detail}  "
        f"input={'HID ' + hid_dev.port if hid_dev else 'SendInput'}  "
        f"hotkey={settings.get('Emergency Stop Hotkey', 'Pause') if hotkey_active else 'off'}  "
        f"humanize={'on' if settings.get('Humanize', True) else 'off'}"
        f"（{settings.get('Session Minutes')}min）  admin={'yes' if admin else 'NO'}",
        flush=True,
    )

    if os.environ.get("OKWW_BOOT_TEST") == "1":
        # 启动自检：跑完 early/OK/apply/install 但不进 GUI
        print("[stealth] boot test ok", flush=True)
        try:
            hotkey.stop()
            ok.quit()
        except Exception:  # noqa: BLE001
            pass
        os._exit(0)

    ok.start()
