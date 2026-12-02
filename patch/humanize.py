# -*- coding: utf-8 -*-
"""
humanize.py — 行为节律人类化 + 会话时长上限（README §2.6）

代码里所有 sleep 都是常量（BaseWWTask 里 time.sleep 0 处、random 0 处），
服务端统计到的周期方差接近 0。这个补丁做三件事：

  1. 所有 sleep 乘一个抖动系数，并偶发一次"人类停顿"
  2. 点击坐标在 ±N 像素内随机（Box 内部本来就有 variance，再补一层）
  3. 连续运行超过上限就 pause()，休息一段再 start()
     —— 24h 不下线是权重最高的行为特征之一

用法：

    from config import config
    from patch.humanize import install
    install(config, session_minutes=90, break_minutes=(8, 25))
"""
from __future__ import annotations

import copy
import os
import random
import threading
import time

__all__ = ["install"]

_state = {
    "executor": None,
    "break_until": 0.0,
    "active_seconds": 0.0,
    "guard_started": False,
}


def _jitter_box(box, click_px: int):
    dx = random.randint(-click_px, click_px)
    dy = random.randint(-click_px, click_px)
    cloned = copy.copy(box)
    if hasattr(cloned, "x") and hasattr(cloned, "y"):
        cloned.x = max(0, int(cloned.x) + dx)
        cloned.y = max(0, int(cloned.y) + dy)
    return cloned


def install(config: dict = None, settings: dict = None, jitter: float = 0.15, click_px: int = 2,
            session_minutes: int = 90, break_minutes=(8, 25),
            combat_safe: bool = True, guard: bool = True,
            _classes=None) -> None:
    """打行为补丁。combat_safe=True 时额外停顿限制在 120ms 内，避免打断闪避。

    settings 来自 patch/stealth_options.py：
        Humanize / Session Minutes / Click Jitter Px
    环境变量 OKWW_SESSION_MINUTES 优先级高于 GUI 配置。
    _classes 仅用于自检：(TaskExecutor, BaseTask) 替身，生产环境不要传。
    """
    if settings is not None:
        if not settings.get("Humanize", True):
            print("[human] GUI 里关闭了行为抖动，跳过", flush=True)
            return
        session_minutes = float(settings.get("Session Minutes", session_minutes))
        click_px = int(settings.get("Click Jitter Px", click_px))

    env_minutes = os.environ.get("OKWW_SESSION_MINUTES", "").strip()
    if env_minutes:
        try:
            session_minutes = float(env_minutes)
        except ValueError:
            pass

    if _classes is not None:
        TaskExecutor, BaseTask = _classes
    else:
        from ok.task.TaskExecutor import TaskExecutor
        from ok.task.task import BaseTask

    # ---------------- 1. sleep 抖动（幂等） ----------------
    if not getattr(TaskExecutor.sleep, "_stealth_humanize", False):
        original_sleep = TaskExecutor.sleep

        def sleep(self, timeout):
            try:
                _state["executor"] = self
            except Exception:
                pass
            if timeout and timeout > 0:
                timeout *= random.uniform(1.0 - jitter, 1.0 + jitter)
                # 6% 概率多停一下：人类会走神（战斗场景下限制在 120ms 内）
                if random.random() < 0.06:
                    timeout += random.uniform(0.05, 0.12 if combat_safe else 1.5)
            return original_sleep(self, timeout)

        sleep._stealth_humanize = True
        TaskExecutor.sleep = sleep

    # ---------------- 2. 点击偏移（支持坐标、Box、list[Box]，幂等） ----------------
    if not getattr(BaseTask.click, "_stealth_humanize", False):
        original_click = BaseTask.click

        def click(self, x=-1, y=-1, *args, **kwargs):
            try:
                if click_px > 0:
                    if isinstance(x, (int, float)) and isinstance(y, (int, float)):
                        if x > 1 and y > 1:
                            x += random.randint(-click_px, click_px)
                            y += random.randint(-click_px, click_px)
                    elif hasattr(x, "x") and hasattr(x, "y") and hasattr(x, "width"):
                        x = _jitter_box(x, click_px)
                    elif isinstance(x, list) and x and hasattr(x[0], "x"):
                        x = [_jitter_box(item, click_px) for item in x]
            except Exception:
                pass
            return original_click(self, x, y, *args, **kwargs)

        click._stealth_humanize = True
        BaseTask.click = click

    # ---------------- 3. 会话时长上限（只累计非暂停的活跃运行时间） ----------------
    if guard and session_minutes > 0 and not _state["guard_started"]:
        _state["guard_started"] = True
        _state["active_seconds"] = 0.0

        def _guard():
            # 等 executor 出现（第一次 sleep 时才拿得到）
            while _state["executor"] is None:
                time.sleep(0.5)
            executor = _state["executor"]
            exit_event = getattr(executor, "exit_event", None)
            low, high = break_minutes
            limit = session_minutes * 60.0
            last_tick = time.monotonic()

            while True:
                if exit_event is not None and exit_event.is_set():
                    return
                now = time.monotonic()
                dt = max(0.0, now - last_tick)
                last_tick = now

                paused = bool(getattr(executor, "paused", False))
                if not paused:
                    _state["active_seconds"] += dt

                if _state["active_seconds"] < limit:
                    time.sleep(1.0)
                    continue

                if paused:
                    # 用户已经手动暂停时绝不自动启动
                    time.sleep(1.0)
                    continue

                rest = random.uniform(low, high) * 60.0
                paused_by_us = False
                try:
                    paused_by_us = bool(executor.pause())
                    try:
                        from patch.mask_identity import unpin_game_window

                        unpin_game_window()
                    except Exception:  # noqa: BLE001
                        pass
                    deadline = time.monotonic() + rest
                    while time.monotonic() < deadline:
                        if exit_event is not None and exit_event.is_set():
                            return
                        if not getattr(executor, "paused", True):
                            # 用户主动恢复，尊重用户操作
                            paused_by_us = False
                            break
                        time.sleep(min(1.0, max(0.05, deadline - time.monotonic())))
                except Exception:
                    time.sleep(1.0)
                finally:
                    _state["active_seconds"] = 0.0
                    last_tick = time.monotonic()
                    if paused_by_us and (exit_event is None or not exit_event.is_set()):
                        if getattr(executor, "paused", True):
                            try:
                                executor.start()
                            except Exception:
                                pass

        threading.Thread(target=_guard, name="HumanBreak", daemon=True).start()

    print(
        f"[human] jitter={jitter:.2f} click=±{click_px}px "
        f"session={session_minutes}min break={break_minutes}",
        flush=True,
    )

