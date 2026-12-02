# -*- coding: utf-8 -*-
"""
echo_builds.py — 角色声骸搭配：数据层（P1）

只做三件事：
    1. 存/读 configs/echo_builds.json（角色 → 5 个槽位）
    2. 存/读 configs/echo_sets.json（可编辑的套装清单）
    3. 算角色级汇总：总分、各项属性合计、与要求对比

强化决策**不受影响**（那是 P3 的事），这里只负责"记住 + 展示"。
"""
from __future__ import annotations

import json
import os
import re
import time

__all__ = [
    "SLOT_KEYS", "load_builds", "save_builds", "load_sets", "save_sets", "ensure",
    "record_slot", "delete_slot", "character_defaults", "summarize", "get_character",
]

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUILDS_PATH = os.path.join(ROOT, "configs", "echo_builds.json")
SETS_PATH = os.path.join(ROOT, "configs", "echo_sets.json")

SLOT_KEYS = ("4-1", "3-1", "3-2", "1-1", "1-2")

DEFAULT_SETS = [
    # 来源：鸣潮BWIKI「声骸合鸣」(34 套) + 游戏内更新的新套装手动补
    "不绝余音", "冥途夜行之灯", "凌冽决断之心", "凝夜白霜", "剪心辑梦之影",
    "听唤语义之愿", "命理崩毁之弦", "啸谷长风", "失序彼岸之梦", "奔狼燎原之焰",
    "幽夜隐匿之帏", "彻空冥雷", "息界同调之律", "愿戴荣光之旅", "斑驳粉饰之沫",
    "无惧浪涛之勇", "星构寻辉之环", "此间永驻之光", "沉日劫明", "流云逝尽之空",
    "流金溯真之式", "浮星祛暗", "清邪荡秽之心", "焚羽猎魔之影", "熔山裂谷",
    "碎梦亡鬼之魇", "羽落空尘之歌", "荣斗铸锋之冠", "轻云出月", "逆光跃彩之约",
    "长路启航之星", "隐世回光", "雪落无声之愿", "高天共奏之曲",
    # 新版本套装（BWIKI 尚未收录，先手工补；可在 echo_sets.json 里继续加）
    "茜染怀想之花",
]

_TRACKED = ("共鸣效率", "暴击伤害", "暴击", "攻击%", "生命%", "防御%")
# 角色自带的基础值（全角色相同）+ 武器等其它来源，默认只填基础值
DEFAULT_BASELINE = {"共鸣效率": 100.0, "暴击": 5.0, "暴击伤害": 150.0}
_VALUE = re.compile(r"(\d+(?:\.\d+)?)")


def ensure() -> None:
    os.makedirs(os.path.dirname(BUILDS_PATH), exist_ok=True)
    if not os.path.exists(BUILDS_PATH):
        _write(BUILDS_PATH, {"version": 1, "characters": {}})
    if not os.path.exists(SETS_PATH):
        _write(SETS_PATH, {"sets": list(DEFAULT_SETS)})
    else:
        # 把新增的默认套装合并进去（不覆盖你手动加的）
        current = _read(SETS_PATH).get("sets")
        if isinstance(current, list):
            merged = [str(s) for s in current if str(s).strip()]
            merged += [name for name in DEFAULT_SETS if name not in merged]
            if merged != current:
                _write(SETS_PATH, {"sets": merged})


def _write(path: str, data: dict) -> None:
    try:
        with open(path, "w", encoding="utf-8") as fp:
            json.dump(data, fp, ensure_ascii=False, indent=2)
    except OSError:
        pass


def _read(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as fp:
            data = json.load(fp)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def load_builds() -> dict:
    ensure()
    data = _read(BUILDS_PATH)
    if not isinstance(data.get("characters"), dict):
        data["characters"] = {}
    return data


def save_builds(data: dict) -> None:
    _write(BUILDS_PATH, data)


def load_sets() -> list[str]:
    ensure()
    data = _read(SETS_PATH)
    sets = data.get("sets")
    if not isinstance(sets, list) or not sets:
        sets = list(DEFAULT_SETS)
    return [str(s) for s in sets if str(s).strip()]


def save_sets(sets: list[str]) -> None:
    seen, out = set(), []
    for name in sets:
        name = str(name).strip()
        if name and name not in seen:
            seen.add(name)
            out.append(name)
    _write(SETS_PATH, {"sets": out})


def character_defaults(name: str, template: str = "") -> dict:
    return {
        "template": template or f"{name}-通用",
        "requirements": {"共鸣效率": 0.0, "暴击": 0.0, "暴击伤害": 0.0, "总分": 0.0},
        "baseline": dict(DEFAULT_BASELINE),
        "slots": {},
    }


def get_character(data: dict, name: str) -> dict:
    chars = data.setdefault("characters", {})
    if name not in chars:
        chars[name] = character_defaults(name)
    char = chars[name]
    if not isinstance(char.get("baseline"), dict):
        char["baseline"] = dict(DEFAULT_BASELINE)
    else:
        for key, value in DEFAULT_BASELINE.items():
            char["baseline"].setdefault(key, value)
    return char


def _parse_number(text: str) -> float:
    match = _VALUE.search(str(text or ""))
    return float(match.group(1)) if match else 0.0


def record_slot(character: str, slot: str, *, set_name: str = "", cost: int = 0,
                main: str = "", subs: list[str] = None, score: float = 0.0) -> dict:
    data = load_builds()
    char = get_character(data, character)
    char["slots"][slot] = {
        "set": set_name,
        "cost": int(cost or 0),
        "main": main,
        "subs": list(subs or []),
        "score": round(float(score or 0.0), 2),
        "recorded_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    save_builds(data)
    return char["slots"][slot]


def delete_slot(character: str, slot: str) -> None:
    data = load_builds()
    char = get_character(data, character)
    char["slots"].pop(slot, None)
    save_builds(data)


def summarize(char: dict) -> dict:
    """算总分与各项属性合计。返回 {total, count, stats{名: 值}, missing[...]}"""
    slots = char.get("slots") or {}
    total = 0.0
    stats = {name: 0.0 for name in _TRACKED}
    missing = [key for key in SLOT_KEYS if key not in slots]

    for key in SLOT_KEYS:
        item = slots.get(key)
        if not item:
            continue
        total += float(item.get("score") or 0.0)
        for text in [item.get("main") or ""] + list(item.get("subs") or []):
            text = str(text)
            for name in _TRACKED:
                if text.startswith(name) or (name == "暴击" and text.startswith("暴击") and "伤害" not in text):
                    stats[name] += _parse_number(text)
                    break

    baseline = char.get("baseline") or DEFAULT_BASELINE
    totals = {name: stats.get(name, 0.0) + float(baseline.get(name) or 0.0)
              for name in ("共鸣效率", "暴击", "暴击伤害")}

    req = char.get("requirements") or {}
    checks = {}
    for name in ("共鸣效率", "暴击", "暴击伤害"):
        target = float(req.get(name) or 0.0)
        checks[name] = {
            "current": round(totals[name], 1),
            "echo": round(stats.get(name, 0.0), 1),
            "baseline": round(float(baseline.get(name) or 0.0), 1),
            "target": target,
            "ok": target <= 0 or totals[name] + 1e-6 >= target,
        }
    total_target = float(req.get("总分") or 0.0)
    checks["总分"] = {
        "current": round(total, 1),
        "target": total_target,
        "ok": (not missing) and (total_target <= 0 or total + 1e-6 >= total_target),
    }
    return {"total": round(total, 1), "stats": {k: round(v, 1) for k, v in stats.items()},
            "totals": {k: round(v, 1) for k, v in totals.items()},
            "missing": missing, "checks": checks}
