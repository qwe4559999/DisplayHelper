# -*- coding: utf-8 -*-
"""
echo_auto.py — 声骸强化的「决策层」（第一阶段：只观察，不改变行为）

现状：
    ok-ww 自带的 EnhanceEchoTask 判定用的是写死的通用规则
    （必须有双爆 / 双爆总计>=13.8 / 有效词条>=3 …），
    它不知道这件声骸是给谁的，也不知道"这条词条对这个角色值多少分"。

这一层做的事：
    在每一次判定时，顺带用 echo-score 插件（XW-UID 68 套角色模板）算一遍
    「当前评分 / 理论上限 / 有效词条数」，然后把
        [echo] 规则=留 评分建议=弃（已解锁2条，有效0条）
    这种一行日志打出来。

    **dry-run 默认开启：仍然返回原规则的结果，一下都不多点。**
    关掉 "Echo Dry Run" 之后，才会用评分建议覆盖原规则。
"""
from __future__ import annotations

import os
import re
import sys

__all__ = ["install", "decide"]

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLUGIN_DIR = os.path.join(ROOT, "ok_import", "echo-score")

_SUMMARY_CURRENT = re.compile(r"当前评分：([\d.]+)")
_SUMMARY_POTENTIAL = re.compile(r"理论最高：([\d.]+)")


def _ensure_extra_templates() -> None:
    """把上游还没发布的角色模板（莉莉）补进插件。"""
    try:
        from patch import echo_templates

        echo_templates.install()
    except Exception:  # noqa: BLE001
        pass


def _plugin():
    """把插件目录挂到 sys.path 后导入它的评分函数（插件是扁平 import）。"""
    _ensure_extra_templates()
    if PLUGIN_DIR not in sys.path:
        sys.path.insert(0, PLUGIN_DIR)
    import echo_stat_overlay  # noqa: PLC0415
    import echo_score  # noqa: PLC0415

    return echo_stat_overlay, echo_score


def _band(score: float) -> str:
    """XW-UID 是 50 分制：40+ 极品 / 35+ 优秀 / 30+ 良好 / 20+ 及格 / 以下报废。"""
    if score >= 40:
        return "极品"
    if score >= 35:
        return "优秀"
    if score >= 30:
        return "良好"
    if score >= 20:
        return "及格"
    return "偏低"


def decide(unlocked: int, valid: int, current: float, potential: float,
           keep_score: float = 30.0, stop_score: float = 0.0,
           min_valid_ratio: float = 0.5, prot_er: bool = False,
           er_weight: float = 0.0, expected: float | None = None) -> tuple[str, str]:
    """只按两条判：理论上限、满级评分。

    valid / min_valid_ratio / stop_score 保留参数位（日志里仍显示有效条数），
    但不参与决策：不按条数卡、也不"够了就停手"，一律强化到满级再定生死。
    """
    if expected is None:
        expected = potential

    if unlocked >= 5:
        if current >= keep_score:
            return "keep_stop", f"满级 {current:.1f}/50（{_band(current)}）≥ 保留线 {keep_score:.0f}"
        if prot_er:
            return "keep_stop", f"含共鸣效率（模板权重 {er_weight:.2f}），按 ER 件保留"
        return "trash", f"满级 {current:.1f}/50（{_band(current)}）< 保留线 {keep_score:.0f}"

    if expected < keep_score:
        if prot_er:
            return "keep_stop", f"含共鸣效率（模板权重 {er_weight:.2f}），按 ER 件保留"
        return "trash", f"期望分 {expected:.1f}/50（上限 {potential:.1f}）够不到保留线 {keep_score:.0f}"

    return "continue", f"当前 {current:.1f}/50（{_band(current)}）/ 上限 {potential:.1f}，继续强化到满级"

def _own_template() -> tuple[bool, str]:
    """读插件「声骸评分」页的设置：自动匹配开关 + 角色评分模板。"""
    try:
        import json
        import os

        path = os.path.join(ROOT, "configs", "EchoScoreSettingsTask.json")
        with open(path, encoding="utf-8") as fp:
            data = json.load(fp)
        auto = bool(data.get("自动匹配评分模板", True))
        template = str(data.get("角色评分模板") or "通用")
        return auto, template
    except Exception:  # noqa: BLE001
        return True, "通用"


def _analyze(task):
    """抓一帧 → 全屏 OCR → 交给插件评分。返回 dict。"""
    echo_stat_overlay, _echo_score = _plugin()
    echo_score = _echo_score

    width = int(task.width_of_screen(1))
    height = int(task.height_of_screen(1))
    boxes = task.ocr(0, 0, 1, 1)
    # 跟随插件自己的设置：自动匹配 / 手动指定的模板
    auto, template = _own_template()
    analysis = echo_stat_overlay.analyze_echo_stats(
        boxes, width, height, template, auto_match=auto, remembered_template=template)

    summary = getattr(analysis, "summary", "") or ""
    rows = tuple(getattr(analysis, "row_scores", ()) or ())
    current = float(_SUMMARY_CURRENT.search(summary).group(1)) if _SUMMARY_CURRENT.search(summary) else 0.0
    potential = float(_SUMMARY_POTENTIAL.search(summary).group(1)) if _SUMMARY_POTENTIAL.search(summary) else 0.0
    sub_scores = rows[2:] if len(rows) > 2 else ()
    valid = sum(1 for s in sub_scores if s and float(s) > 0)
    template = getattr(analysis, "selected_template", "") or ""
    if not template and summary.startswith("评分模板："):
        template = summary.split("评分模板：", 1)[1].splitlines()[0].strip()
    has_er = any("共鸣效率" in str(getattr(b, "name", "")) for b in boxes)
    er_weight = 0.0
    try:
        tpl = echo_score._selected_template(echo_score.resolve_template_name(template))  # noqa: SLF001
        er_weight = float((tpl.get("sub_props") or {}).get("共鸣效率", 0.0))
    except Exception:  # noqa: BLE001
        pass
    # 期望分：理论上限假设后面每次都滚满档，现实中平均只有 ~78%。
    # 用期望而不是上限做中途判定，才不会"只有极限滚才够 30 的件"也被一直养着。
    ratio = 0.78
    try:
        from patch import stealth_options

        ratio = float(stealth_options.load().get("Echo Expect Ratio", 0.78))
    except Exception:  # noqa: BLE001
        pass
    expected = round(current + max(0.0, potential - current) * ratio, 2)

    return {
        "template": template,
        "expected": expected,
        "has_er": has_er,
        "er_weight": er_weight,
        "unlocked": len(sub_scores),
        "valid": valid,
        "current": current,
        "potential": potential,
        "summary": summary,
    }


def install(settings: dict = None) -> bool:
    settings = settings or {}
    try:
        from src.task.EnhanceEchoTask import EnhanceEchoTask
    except Exception:  # noqa: BLE001
        return False

    original = EnhanceEchoTask.check_echo_stats
    if getattr(original, "_stealth_echo", False):
        return True

    # 启动时就把补充模板（莉莉）注入插件，否则「声骸评分」页的下拉是静态生成的，
    # 等第一次读声骸才注入就来不及了（列表已经建好）。
    _ensure_extra_templates()

    def check_echo_stats(self, properties, values):
        rule_ok = original(self, properties, values)
        action = None
        unmatched = True          # 默认按"没匹配到模板"处理：宁可停下也不误弃
        info = {"template": "", "unlocked": 0, "valid": 0, "current": 0.0,
                "potential": 0.0, "summary": ""}
        try:
            from patch import stealth_options

            cfg = stealth_options.load()
            keep = float(cfg.get("Echo Keep Score", 30.0))
            settle = float(cfg.get("Echo Settle Ms", 300)) / 1000.0

            def read_once():
                """一次完整读数。插件给的 unlocked/current/potential 与游戏内叠加框一致，
                直接用，不再拿 ok-ww 的 properties 条数去"修正"——
                那块面板里主词条是两行（暴击伤害 / 攻击），减 1 会算错，反而把上限抬高。"""
                return _analyze(self)

            info = read_once()

            # 只有贴近判定边界时才复读：远离边界时 ±1 分不会改变结论
            near_edge = abs(info["potential"] - keep) <= 3.0 or (
                info["unlocked"] >= 5 and abs(info["current"] - keep) <= 3.0)
            if near_edge:
                import time as _t

                info["unstable"] = True
                prev = info
                for _ in range(2):
                    if hasattr(self, "sleep"):
                        self.sleep(settle)
                    else:
                        _t.sleep(settle)
                    cur = read_once()
                    if (abs(cur["current"] - prev["current"]) <= 1.0
                            and cur["unlocked"] == prev["unlocked"]):
                        info = cur
                        info["unstable"] = False
                        break
                    prev = cur
                    info = cur
                if info.get("unstable"):
                    self.log_info(
                        f"[echo] 读数不稳定（{prev['current']:.1f} → {info['current']:.1f}），"
                        "本次不弃置，继续强化")

            unmatched = info["template"] in ("", "通用")

            if info["unlocked"] or info["current"]:
                protect_er = bool(cfg.get("Echo Protect ER", True)) and info.get("has_er") \
                    and float(info.get("er_weight") or 0.0) >= 0.9
                action, why = decide(
                    info["unlocked"], info["valid"], info["current"], info["potential"],
                    keep_score=keep, prot_er=protect_er,
                    er_weight=float(info.get("er_weight") or 0.0),
                    expected=float(info.get("expected") or info["potential"]),
                )
                self.log_info(
                    f"[echo] 模板={info['template'] or '未匹配'} "
                    f"已解锁={info['unlocked']} 有效={info['valid']} "
                    f"当前={info['current']:.1f}/50 期望={info.get('expected', 0):.1f} 上限={info['potential']:.1f} | "
                    f"规则={'留' if rule_ok else '弃'} | "
                    f"评分建议={'留' if action != 'trash' else '弃'}（{why}）"
                )
            else:
                self.log_info("[echo] 没读到词条面板，跳过评分")
        except Exception as exc:  # noqa: BLE001
            try:
                self.log_info(f"[echo] 评分失败：{exc}")
            except Exception:  # noqa: BLE001
                pass
        dry_run = True
        try:
            from patch import stealth_options

            dry_run = bool(stealth_options.load().get("Echo Dry Run", True))
        except Exception:  # noqa: BLE001
            pass

        # 模板没匹配到角色（回落成"通用"）时评分不可信：
        # 不抛未捕获异常打断整轮任务，而是打明确提示并保留声骸以免误弃置。
        if unmatched and rule_ok is False:
            self.log_info(
                "[echo] 未匹配到角色模板（当前用『通用』），已跳过弃置以免误伤；"
                "建议在游戏里先装配到角色身上或在『声骸评分』页指定模板。"
            )
            return True

        if info.get("unstable"):
            return True          # 读数不可信 → 保留，别当场弃掉

        if dry_run or action is None:
            return rule_ok
        if unmatched and action == "trash":
            return True
        return action != "trash"

    check_echo_stats._stealth_echo = True
    EnhanceEchoTask.check_echo_stats = check_echo_stats
    return True
