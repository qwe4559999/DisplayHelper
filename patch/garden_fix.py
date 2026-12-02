# -*- coding: utf-8 -*-
"""
garden_fix.py — 修补「每周乐园」选祝福界面的判断逻辑

背景（2026-11 实测）：
    这个界面的正确玩法是"只拿紫色/金色，都没有就点跳过"。
    但上游 GardenTask 有两个坑：

    1. template_matching 的默认阈值是 0.8，`garden_get_purple` 会在**灰色卡**上
       误匹配到 0.851 —— 于是"明明没有紫卡"，机器人却去点了灰卡，还以为是紫卡。
    2. 走进跳过分支后它靠 `get_box_by_name('garden_get_confirm_gray')` 点确认，
       而这个模板一旦没被识别到，确认就永远点不下去。

本补丁做的事：
    A. 紫/金的可信阈值抬到 0.90，低于这个就当没看见
    B. 没有可信的紫/金、但确实站在选祝福界面（能匹配到跳过/确认）→ 按坐标点「跳过」，
       下一秒再按坐标点「确认」
    C. 同一个奖励图标被反复命中（已经选中了）→ 按坐标点「确认」
"""
from __future__ import annotations

import time

__all__ = ["install"]

TRUST = 0.90             # 紫/金的可信阈值
STUCK_TIMES = 5          # C：连续命中同一个图标算卡住
STUCK_WINDOW = 3.0
SCREEN_THRESHOLD = 0.60  # 判定"是否在选祝福界面"用的阈值（比 0.8 松一点）

CONFIRM_RATIO = (0.764, 0.822)
CONFIRM_SIZE = (0.12, 0.06)
SKIP_RATIO = (0.585, 0.822)
SKIP_SIZE = (0.10, 0.06)


def _box(self, ratio, size, name):
    from ok import Box

    width = self.width_of_screen(1)
    height = self.height_of_screen(1)
    box_w, box_h = int(width * size[0]), int(height * size[1])
    cx, cy = int(width * ratio[0]), int(height * ratio[1])
    return Box(cx - box_w // 2, cy - box_h // 2, box_w, box_h, name=name, confidence=1.0)


def install() -> bool:
    try:
        from src.task.GardenTask import GardenTask
    except Exception:  # noqa: BLE001
        return False

    original = GardenTask.find_best_garden_feature
    if getattr(original, "_stealth_patched", False):
        return True

    def _state_of(task_obj) -> dict:
        st = getattr(task_obj, "_garden_fix_state", None)
        if not isinstance(st, dict):
            st = {
                "key": None,
                "count": 0,
                "ts": 0.0,
                "skip_ts": 0.0,
                "confirm_ts": 0.0,
                "weak_ts": 0.0,
                "in_best": False,
                "last_not_interested": None,
            }
            try:
                task_obj._garden_fix_state = st
            except Exception:  # noqa: BLE001
                pass
        return st

    def on_pick_screen(self) -> bool:
        for name in ("garden_get_skip", "garden_confirm"):
            try:
                if self.find_one(name, threshold=SCREEN_THRESHOLD):
                    return True
            except Exception:  # noqa: BLE001
                pass
        return False

    def find_best_garden_feature(self):
        state = _state_of(self)
        state["in_best"] = True
        try:
            target = original(self)
        finally:
            state["in_best"] = False
        now = time.time()

        if target and target.name == "garden_not_interested":
            state["last_not_interested"] = target

        # A. 紫/金弱匹配不可信（灰卡会被误判成紫卡）
        if target and target.name in ("garden_get_purple", "garden_get_gold") and target.confidence < TRUST:
            if now - state["weak_ts"] > 5:
                state["weak_ts"] = now
                self.log_info(f"garden: {target.name} 置信度只有 {target.confidence:.2f}，不可信，忽略")
            target = None

        if target:
            state["skip_ts"] = 0.0
            key = (target.name, round(target.x / 8), round(target.y / 8))
            if key == state["key"] and now - state["ts"] < STUCK_WINDOW:
                state["count"] += 1
            else:
                state["key"], state["count"] = key, 1
            state["ts"] = now

            # C. 同一个图标反复命中：已经选中了，去点确认
            if state["count"] >= STUCK_TIMES and target.name in ("garden_get_purple", "garden_get_gold"):
                state["key"], state["count"] = None, 0
                self.log_info("garden: 同一个奖励图标连续命中，改点确认")
                return _box(self, CONFIRM_RATIO, CONFIRM_SIZE, "garden_confirm_fallback")
            return target

        # B. 没有可信的紫/金：在选祝福界面就跳过 → 再确认
        state["key"], state["count"] = None, 0
        if not on_pick_screen(self):
            return target

        if now - state["confirm_ts"] < 8:
            # 刚点过确认，给界面时间推进，别连着点
            return None
        if now - state["skip_ts"] < 5:
            # 刚点过跳过，该确认了
            state["skip_ts"] = 0.0
            state["confirm_ts"] = now
            self.log_info("garden: 点确认收尾")
            return _box(self, CONFIRM_RATIO, CONFIRM_SIZE, "garden_confirm_after_skip")

        state["skip_ts"] = now
        self.log_info("garden: 没有紫色/金色，点跳过")
        return _box(self, SKIP_RATIO, SKIP_SIZE, "garden_skip_fallback")

    find_best_garden_feature._stealth_patched = True
    find_best_garden_feature._stealth_wrapped = True
    GardenTask.find_best_garden_feature = find_best_garden_feature

    # D. 上游 `not_interested[-1]` 的空列表崩溃：
    #    find_best_garden_feature 刚匹配到，界面就在这两步之间变了，第二次查询返回 []。
    #    这时用刚才那个 box 兜底，避免 IndexError 直接把整个任务停掉。
    original_find_feature = GardenTask.find_feature

    def find_feature(self, feature_name=None, *args, **kwargs):
        state = _state_of(self)
        result = original_find_feature(self, feature_name, *args, **kwargs)
        if (feature_name == "garden_not_interested" and not result
                and not state["in_best"] and state["last_not_interested"] is not None):
            self.log_info("garden: not_interested 二次查询为空，用上一次的命中位置兜底")
            return [state["last_not_interested"]]
        return result

    find_feature._stealth_wrapped = True
    GardenTask.find_feature = find_feature

    if hasattr(GardenTask, "run") and not getattr(GardenTask.run, "_stealth_wrapped", False):
        original_run = GardenTask.run

        def run(self, *args, **kwargs):
            try:
                delattr(self, "_garden_fix_state")
            except Exception:  # noqa: BLE001
                pass
            return original_run(self, *args, **kwargs)

        run._stealth_wrapped = True
        GardenTask.run = run

    return True
