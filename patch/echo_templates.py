# -*- coding: utf-8 -*-
"""
echo_templates.py — 给评分插件补一份"插件还没跟进"的角色模板

背景：
    echo-score 插件的模板是 XW-UID 资源的快照（v0.3.13 停在 commit c2bd6cd），
    最新角色只到 1610 秧秧·玄翎 —— 莉莉（ID 1512）还没进插件。

做法：
    从上游资源仓库取到 `XutheringWavesUID/resource/map/character/1512/calc.json`，
    它的结构和小维插件的模板**完全一致**，直接塞进插件的 TEMPLATES 即可：
        TEMPLATES["1512"] = {"default": <calc.json 内容>}
        TEMPLATE_OPTIONS = _build_template_options()

    资源文件缓存在 patch/templates/<id>.json，跟本模块一起走，不依赖网络。
    插件升级后若已自带该角色，这里会自动跳过（同名模板已存在）。
"""
from __future__ import annotations

import json
import os
import sys

__all__ = ["install"]

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLUGIN_DIR = os.path.join(ROOT, "ok_import", "echo-score")
TEMPLATE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "templates")


def _load_extra() -> dict[str, dict]:
    """读 patch/templates/*.json → {char_id: template}"""
    extra: dict[str, dict] = {}
    try:
        names = os.listdir(TEMPLATE_DIR)
    except OSError:
        return extra
    for name in names:
        if not name.lower().endswith(".json"):
            continue
        path = os.path.join(TEMPLATE_DIR, name)
        try:
            with open(path, encoding="utf-8") as fp:
                data = json.load(fp)
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and data.get("name") and data.get("score_max"):
            extra[os.path.splitext(name)[0]] = data
    return extra


def install() -> int:
    """把补丁模板注入插件，返回注入的条数。"""
    if PLUGIN_DIR not in sys.path:
        sys.path.insert(0, PLUGIN_DIR)
    try:
        import echo_score  # noqa: PLC0415
    except Exception:  # noqa: BLE001
        return 0

    extra = _load_extra()
    if not extra:
        return 0

    existing = set(echo_score.template_names())
    added = 0
    for char_id, template in extra.items():
        label = str(template.get("name") or char_id)
        if label in existing:
            continue
        echo_score.TEMPLATES.setdefault(str(char_id), {})["default"] = template
        added += 1

    if not added:
        return 0

    try:
        echo_score.TEMPLATE_OPTIONS = echo_score._build_template_options()  # noqa: SLF001
    except Exception:  # noqa: BLE001
        return 0

    # 如果 OK() 已经把选项列表建好了，这里把已注册的 ConfigOption 也刷一遍
    try:
        from ok import og

        for task in (getattr(getattr(og, "executor", None), "onetime_tasks", None) or []):
            types = getattr(task, "config_type", None)
            if isinstance(types, dict) and "角色评分模板" in types:
                types["角色评分模板"]["options"] = list(echo_score.template_names())
    except Exception:  # noqa: BLE001
        pass

    try:
        from ok.util.logger import Logger

        Logger.get_logger(__name__).info(
            f"[echo] 已注入 {added} 个补充模板："
            + "、".join(str(t.get('name')) for t in extra.values()))
    except Exception:  # noqa: BLE001
        pass
    return added
