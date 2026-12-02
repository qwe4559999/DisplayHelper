# -*- coding: utf-8 -*-
"""
echo_builds_page.py — 「声骸工坊」统一入口（SECTION_GAME）

整合所有声骸相关能力到单个侧边栏入口，彻底消除多处重复配置：
  - Tab 1 · 角色搭配：Hero 角色/模板/槽位总览卡 + 4 项达标指标 + 5 槽位卡片（含有效/普通副词条胶囊、分值等级与快捷编辑）
  - Tab 2 · 强化策略：统一托管 Echo 自动强化与留弃参数（直接读写 stealth_options，实时生效）
  - Tab 3 · 评分插件：仅当 ok_import/echo-score 已安装时自动整合其配置表单，并隐藏重复侧边栏页
"""
from __future__ import annotations

import os
import re
import sys
import threading

import shiboken6
from PySide6.QtCore import QObject, QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QProgressBar,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ok.ui.qt.kit import (
    AnimatedStackedWidget,
    Button,
    Card,
    ComboBox,
    Dialog,
    FlowLayout,
    Label,
    NumberBox,
    Pill,
    ProgressRing,
    SettingGroup,
    SettingRow,
    Switch,
    TabStrip,
    confirm,
    show_toast,
    theme,
)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from patch import echo_builds as eb  # noqa: E402
from patch import stealth_options as so  # noqa: E402

_STAT_NAMES = (
    "暴击伤害",
    "暴击",
    "攻击%",
    "攻击",
    "生命%",
    "生命",
    "防御%",
    "防御",
    "共鸣效率",
    "普攻伤害加成",
    "重击伤害加成",
    "共鸣技能伤害加成",
    "共鸣解放伤害加成",
    "属性伤害加成",
    "治疗效果加成",
)
_COST_RE = re.compile(r"COST\s*([134])", re.IGNORECASE)
_VALUE_ONLY = re.compile(r"^[\d.]+%?$")
_REQ_KEYS = (
    ("共鸣效率", "共鸣效率", 250.0, "%"),
    ("暴击", "暴击率", 70.0, "%"),
    ("暴击伤害", "暴击伤害", 140.0, "%"),
    ("总分", "套装总分", 150.0, ""),
)
_HIGH_VALUE_SUBSTATS = ("暴击", "共鸣效率", "伤害加成", "治疗效果")


def _mono_font(point_size: int, bold: bool = False) -> QFont:
    font = QFont()
    font.setFamilies(["Cascadia Mono", "Consolas", "Microsoft YaHei UI"])
    font.setPointSize(point_size)
    font.setWeight(QFont.Weight.DemiBold if bold else QFont.Weight.Medium)
    return font


def _rgba(color: QColor, alpha: float) -> str:
    return f"rgba({color.red()},{color.green()},{color.blue()},{alpha:.3f})"


def _is_effective_substat(text: str) -> bool:
    """区分高价值/百分比词条与白板固定值词条，用于副词条胶囊视觉层级。"""
    t = str(text or "").strip()
    if not t:
        return False
    if any(key in t for key in _HIGH_VALUE_SUBSTATS):
        return True
    if "%" in t and any(key in t for key in ("攻击", "生命")):
        return True
    return False


def _score_tier(score: float) -> tuple[str, str]:
    """返回 (等级标签, 语义 tone)。"""
    if score >= 40.0:
        return "极品", "accent"
    if score >= 35.0:
        return "优秀", "success"
    if score >= 30.0:
        return "良好", "success"
    if score >= 20.0:
        return "及格", "warning"
    return "偏低", "danger"


def _ocr_task():
    try:
        from ok import og

        for task in getattr(getattr(og, "executor", None), "onetime_tasks", None) or []:
            if hasattr(task, "ocr"):
                return task
    except Exception:  # noqa: BLE001
        pass
    return None


def _available_templates() -> list[str]:
    try:
        plugin_dir = os.path.join(ROOT, "ok_import", "echo-score")
        if plugin_dir not in sys.path:
            sys.path.insert(0, plugin_dir)
        try:
            from patch import echo_templates

            echo_templates.install()
        except Exception:  # noqa: BLE001
            pass
        import echo_score  # noqa: PLC0415

        return list(echo_score.template_names())
    except Exception:  # noqa: BLE001
        return ["通用"]


def _panel_rows(boxes, width: int, height: int) -> tuple[int, list[tuple[str, str]]]:
    """把词条名与数值按 y 坐标配对（OCR 会把它们拆成两个 box）。"""
    cost = 0
    names: list[tuple[float, str]] = []
    values: list[tuple[float, str]] = []

    for box in boxes:
        text = str(getattr(box, "name", "") or "").strip()
        if not text:
            continue
        match = _COST_RE.search(text)
        if match and not cost:
            cost = int(match.group(1))
        x = float(getattr(box, "x", 0)) / max(1, width)
        y = float(getattr(box, "y", 0)) / max(1, height)
        if not (0.05 <= x <= 0.48 and 0.16 <= y <= 0.66):
            continue
        hit = None
        for name in _STAT_NAMES:
            if text.startswith(name):
                hit = name
                break
        if hit:
            names.append((y, hit))
            rest = text[len(hit):].strip(" :：")
            if rest:
                values.append((y, rest))
            continue
        if _VALUE_ONLY.match(text):
            values.append((y, text))

    names.sort(key=lambda item: item[0])
    values.sort(key=lambda item: item[0])

    used: set[int] = set()
    rows: list[tuple[str, str]] = []
    for y, name in names:
        best_index, best_delta = -1, 1.0
        for index, (vy, _text) in enumerate(values):
            if index in used:
                continue
            delta = abs(vy - y)
            if delta < best_delta:
                best_index, best_delta = index, delta
        value = ""
        if best_index >= 0:
            used.add(best_index)
            value = values[best_index][1].strip()
        rows.append((name, value))
    return cost, rows


def _score_from_boxes(boxes, width: int, height: int, template_name: str) -> tuple[float, str]:
    """复用单次 OCR 的 boxes 计算评分（绝不重复触发第二次全屏 OCR）。"""
    try:
        plugin_dir = os.path.join(ROOT, "ok_import", "echo-score")
        if plugin_dir not in sys.path:
            sys.path.insert(0, plugin_dir)
        try:
            from patch import echo_templates

            echo_templates.install()
        except Exception:  # noqa: BLE001
            pass
        import echo_stat_overlay  # noqa: PLC0415

        analysis = echo_stat_overlay.analyze_echo_stats(
            boxes,
            width,
            height,
            template_name or "通用",
            auto_match=True,
            remembered_template=template_name or "通用",
        )
        m = re.search(r"当前评分：([\d.]+)", getattr(analysis, "summary", "") or "")
        score = float(m.group(1)) if m else 0.0
        matched = str(getattr(analysis, "selected_template", "") or "")
        return round(score, 2), matched
    except Exception:  # noqa: BLE001
        return 0.0, ""


def _short_time(ts: str) -> str:
    text = str(ts or "").strip()
    if len(text) >= 16 and text[4] == "-" and text[10] in (" ", "T"):
        return text[5:16].replace("T", " ")
    return text


class _OcrBridge(QObject):
    finished = Signal(dict)


class _SlotMiniChip(QLabel):
    """Hero 卡顶部 4-3-3-1-1 槽位完整度迷你指示块。"""

    def __init__(self, key: str, parent=None):
        cost = key.split("-")[0]
        super().__init__(cost, parent)
        self.key = key
        self._filled = False
        self.setFixedSize(24, 24)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setFont(_mono_font(9, bold=True))

    def set_filled(self, filled: bool, tip: str = "") -> None:
        self._filled = bool(filled)
        self.setToolTip(tip or f"槽位 {self.key}（{'已记录' if filled else '待补充'}）")
        self.restyle()

    def restyle(self) -> None:
        try:
            accent = theme.color("accent")
            border = theme.color("border_strong")
            muted = theme.color("text_tertiary")
            if self._filled:
                self.setStyleSheet(
                    f"QLabel{{background:{_rgba(accent, 0.16)};color:{accent.name()};"
                    f"border:1px solid {_rgba(accent, 0.45)};border-radius:6px;}}"
                )
            else:
                self.setStyleSheet(
                    f"QLabel{{background:transparent;color:{muted.name()};"
                    f"border:1px dashed {border.name()};border-radius:6px;}}"
                )
        except Exception:  # noqa: BLE001
            pass


class _MetricColumn(QWidget):
    """Hero 卡内嵌指标列（无卡片套卡片）：标题 + 达标状态 / 等宽大数字 / 细进度条。"""

    def __init__(self, label: str, unit: str = "", parent=None):
        super().__init__(parent)
        self._unit = unit
        self._tone = "accent"

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)

        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(6)
        self.label = Label(label, "caption", self)
        head.addWidget(self.label, 1)
        self.status_label = Label("", "caption", self)
        head.addWidget(self.status_label)
        lay.addLayout(head)

        num_row = QHBoxLayout()
        num_row.setContentsMargins(0, 0, 0, 0)
        num_row.setSpacing(5)
        self.number = Label("—", "body", self)
        self.number.setFont(_mono_font(17, bold=True))
        num_row.addWidget(self.number)
        self.target = Label("", "caption", self)
        num_row.addWidget(self.target, 0, Qt.AlignmentFlag.AlignBottom)
        num_row.addStretch(1)
        lay.addLayout(num_row)

        self.bar = QProgressBar(self)
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(4)
        self.bar.setMaximum(1000)
        lay.addWidget(self.bar)

    def set_data(
        self,
        current: float,
        target: float,
        ok: bool,
        *,
        echo: float | None = None,
        baseline: float | None = None,
        missing_count: int = 0,
    ) -> None:
        cur_txt = f"{current:.1f}" if abs(current - round(current)) > 1e-6 else f"{current:.0f}"
        self.number.setText(f"{cur_txt}{self._unit}")
        self.target.setText(f"/ {target:.0f}{self._unit}" if target > 0 else "/ 未设")
        ratio = 0.0 if target <= 0 else min(1.0, current / target)
        self.bar.setValue(int(ratio * 1000))

        if missing_count > 0:
            self._tone = "warning"
            self.status_label.setText(f"缺 {missing_count} 件")
        elif target <= 0:
            self._tone = "neutral"
            self.status_label.setText("未设目标")
        elif ok:
            self._tone = "success"
            self.status_label.setText("已达标")
        else:
            self._tone = "warning"
            gap = target - current
            gap_txt = f"{gap:.1f}" if abs(gap - round(gap)) > 1e-6 else f"{gap:.0f}"
            self.status_label.setText(f"差 {gap_txt}{self._unit}")

        if echo is not None and baseline is not None:
            self.setToolTip(f"声骸合计 {echo:.1f}{self._unit} + 基础/武器 {baseline:.1f}{self._unit}")
        else:
            self.setToolTip("")
        self.restyle()

    def restyle(self) -> None:
        try:
            track = theme.color("border").name()
            text_fg = theme.color("text").name()
            token = {"success": "success", "warning": "warning", "neutral": "text_tertiary"}.get(
                self._tone, "accent"
            )
            accent_color = theme.color(token).name()
            self.number.setStyleSheet(f"color:{text_fg};font-size:19px;font-weight:700;")
            self.bar.setStyleSheet(
                f"QProgressBar{{background:{track};border:0;border-radius:2px;}}"
                f"QProgressBar::chunk{{background:{accent_color};border-radius:2px;}}"
            )
            if self._tone in ("success", "warning"):
                self.status_label.setStyleSheet(f"color:{accent_color};font-weight:600;")
            else:
                self.status_label.setStyleSheet(f"color:{theme.color('text_tertiary').name()};")
        except Exception:  # noqa: BLE001
            pass


class _SubstatChip(QLabel):
    """单个副词条胶囊：高价值词条高亮，固定白板词条降权。"""

    def __init__(self, text: str, effective: bool, parent=None):
        super().__init__(text, parent)
        self._effective = effective
        self.setFont(_mono_font(9, bold=effective))
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.restyle()

    def restyle(self) -> None:
        try:
            if self._effective:
                accent = theme.color("accent")
                fg = theme.color("text")
                self.setStyleSheet(
                    f"QLabel{{background:{_rgba(accent, 0.12)};color:{fg.name()};"
                    f"border:1px solid {_rgba(accent, 0.30)};border-radius:5px;padding:2px 7px;}}"
                )
            else:
                bg = theme.color("surface_alt")
                border = theme.color("border")
                fg = theme.color("text_tertiary")
                self.setStyleSheet(
                    f"QLabel{{background:{bg.name()};color:{fg.name()};"
                    f"border:1px solid {border.name()};border-radius:5px;padding:2px 7px;}}"
                )
        except Exception:  # noqa: BLE001
            pass


class _SlotCard(Card):
    """精致声骸槽位卡：COST 徽标 + 主词条/套装 + 副词条胶囊流 + 颜色分级评分 + 快捷操作。"""

    edit_requested = Signal(str)
    delete_requested = Signal(str)

    def __init__(self, key: str, parent=None):
        super().__init__(parent, look="inset")
        self.setObjectName("EchoSlotCard")
        self.key = key
        self._cost = int(key.split("-")[0])
        self._has_data = False
        self._score = 0.0
        self._chips: list[_SubstatChip] = []

        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(f"双击编辑槽位 {key}")

        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 9, 12, 9)
        lay.setSpacing(14)

        # 左侧 COST 徽标
        self.cost_badge = QLabel(f"{self._cost}C", self)
        self.cost_badge.setFixedSize(40, 40)
        self.cost_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.cost_badge.setFont(_mono_font(12, bold=True))
        lay.addWidget(self.cost_badge, 0, Qt.AlignmentFlag.AlignVCenter)

        # 中间两行：主词条+套装+时间 / 副词条胶囊
        mid = QVBoxLayout()
        mid.setContentsMargins(0, 0, 0, 0)
        mid.setSpacing(6)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(8)
        self.main_label = Label("未记录槽位", "strong", self)
        top.addWidget(self.main_label)
        self.set_pill = Pill("", "neutral", self)
        self.set_pill.hide()
        top.addWidget(self.set_pill)
        self.time_label = Label("", "caption", self)
        top.addWidget(self.time_label)
        top.addStretch(1)
        mid.addLayout(top)

        self.empty_hint = Label("双击手动录入，或点击右上角「扫描当前声骸」自动识别", "caption", self)
        mid.addWidget(self.empty_hint)

        self.chips_host = QWidget(self)
        self.chips_flow = FlowLayout(self.chips_host, spacing=6)
        self.chips_flow.setContentsMargins(0, 0, 0, 0)
        self.chips_host.hide()
        mid.addWidget(self.chips_host)

        lay.addLayout(mid, 1)

        # 右侧分值胶囊
        score_col = QVBoxLayout()
        score_col.setContentsMargins(0, 0, 0, 0)
        score_col.setSpacing(2)
        score_col.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight)
        self.score_pill = Pill("—", "neutral", self)
        self.score_pill.setFont(_mono_font(11, bold=True))
        self.score_pill.setMinimumWidth(68)
        self.score_pill.setAlignment(Qt.AlignmentFlag.AlignCenter)
        score_col.addWidget(self.score_pill, 0, Qt.AlignmentFlag.AlignRight)
        self.tier_label = Label("", "caption", self)
        self.tier_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.tier_label.hide()
        score_col.addWidget(self.tier_label, 0, Qt.AlignmentFlag.AlignHCenter)
        lay.addLayout(score_col)

        # 右侧快捷图标按钮
        actions = QHBoxLayout()
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(2)
        self.edit_btn = Button(icon="pen", variant="subtle", size="small", parent=self)
        self.edit_btn.setToolTip(f"编辑槽位 {key}")
        self.edit_btn.clicked.connect(lambda: self.edit_requested.emit(self.key))
        self.del_btn = Button(icon="trash", variant="subtle", size="small", parent=self)
        self.del_btn.setToolTip(f"清空槽位 {key}")
        self.del_btn.clicked.connect(lambda: self.delete_requested.emit(self.key))
        actions.addWidget(self.edit_btn)
        actions.addWidget(self.del_btn)
        lay.addLayout(actions)

        self.restyle()

    def _clear_chips(self) -> None:
        for chip in self._chips:
            chip.setParent(None)
            chip.deleteLater()
        self._chips.clear()
        while self.chips_flow.count():
            item = self.chips_flow.takeAt(0)
            if item is not None and item.widget() is not None:
                item.widget().deleteLater()

    def set_slot(self, slot: dict | None) -> None:
        self._has_data = bool(slot)
        self._clear_chips()

        if not slot:
            self._score = 0.0
            self.cost_badge.setText(f"{self._cost}C")
            self.main_label.setText(f"未记录 · {self.key}")
            self.set_pill.hide()
            self.time_label.setText("")
            self.chips_host.hide()
            self.empty_hint.show()
            self.score_pill.setText("—")
            self.score_pill.set_tone("neutral")
            self.tier_label.setText("")
            self.tier_label.hide()
            self.del_btn.setEnabled(False)
            self.restyle()
            return

        cost = int(slot.get("cost") or self._cost)
        self.cost_badge.setText(f"{cost}C")
        self.main_label.setText(str(slot.get("main") or "未填主词条"))

        set_name = str(slot.get("set") or "").strip()
        if set_name:
            self.set_pill.setText(set_name)
            self.set_pill.set_tone("neutral")
            self.set_pill.show()
        else:
            self.set_pill.hide()

        rec_time = _short_time(slot.get("recorded_at") or "")
        self.time_label.setText(rec_time)

        subs = [str(s).strip() for s in (slot.get("subs") or []) if str(s).strip()]
        if subs:
            for sub in subs:
                chip = _SubstatChip(sub, _is_effective_substat(sub), self.chips_host)
                self._chips.append(chip)
                self.chips_flow.addWidget(chip)
            self.empty_hint.hide()
            self.chips_host.show()
        else:
            self.chips_host.hide()
            self.empty_hint.setText("暂无副词条明细（双击补充）")
            self.empty_hint.show()

        self._score = float(slot.get("score") or 0.0)
        if self._score > 0:
            tier_text, tone = _score_tier(self._score)
            self.score_pill.setText(f"{self._score:.1f}")
            self.score_pill.set_tone(tone)
            self.tier_label.setText(tier_text)
            self.tier_label.show()
        else:
            self.score_pill.setText("—")
            self.score_pill.set_tone("neutral")
            self.tier_label.setText("")
            self.tier_label.hide()

        self.del_btn.setEnabled(True)
        self.restyle()

    def restyle(self) -> None:
        try:
            border = theme.color("border")
            accent = theme.color("accent")
            muted = theme.color("text_tertiary")
            card_bg = theme.color("surface_alt")
            self.setStyleSheet(
                f"#EchoSlotCard{{border:1px solid {border.name()};border-radius:10px;}}"
                f"#EchoSlotCard:hover{{border-color:{_rgba(accent, 0.55)};}}"
            )
            if not self._has_data:
                self.cost_badge.setStyleSheet(
                    f"QLabel{{background:transparent;color:{muted.name()};"
                    f"border:1px dashed {border.name()};border-radius:10px;}}"
                )
                self.main_label.setStyleSheet(f"color:{muted.name()};")
            else:
                # COST 色带区分：4C 暖金 / 3C 青蓝 / 1C 中性灰蓝
                if self._cost == 4:
                    c = QColor("#E2A445")
                elif self._cost == 3:
                    c = QColor("#38BDF8")
                else:
                    c = theme.color("text_secondary")
                self.cost_badge.setStyleSheet(
                    f"QLabel{{background:{_rgba(c, 0.14)};color:{c.name()};"
                    f"border:1px solid {_rgba(c, 0.36)};border-radius:10px;}}"
                )
                self.main_label.setStyleSheet("")
            for chip in self._chips:
                chip.restyle()
            _ = card_bg
        except Exception:  # noqa: BLE001
            pass

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.edit_requested.emit(self.key)
        super().mouseDoubleClickEvent(event)


class _EchoStrategyTab(QWidget):
    """Tab 2 · 自动强化与留弃策略（唯一配置入口，直接读写 stealth_options，实时生效）。"""

    def __init__(self, toast_cb, parent=None):
        super().__init__(parent)
        self._toast = toast_cb

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        contents = QWidget()
        contents.setObjectName("scrollContents")
        lay = QVBoxLayout(contents)
        lay.setContentsMargins(0, 6, 0, 18)
        lay.setSpacing(16)

        # ---- Group 1: 接管模式与保护 ----
        g_mode = SettingGroup("自动强化模式", contents)
        self.sw_dry = Switch(parent=g_mode)
        self.sw_dry.toggled.connect(lambda v: self._save_key("Echo Dry Run", bool(v)))
        g_mode.add_row(
            SettingRow(
                "仅记录建议（试运行 / Dry Run）",
                "开启后只在日志中输出评分建议，不接管原版强化留弃；观察稳定后关闭即可正式接管。",
                self.sw_dry,
                parent=g_mode,
            )
        )

        self.sw_er = Switch(parent=g_mode)
        self.sw_er.toggled.connect(lambda v: self._save_key("Echo Protect ER", bool(v)))
        g_mode.add_row(
            SettingRow(
                "保护共鸣效率副词条",
                "含「共鸣效率」且角色模板看重充能的声骸优先保留，满足循环硬指标。",
                self.sw_er,
                parent=g_mode,
            )
        )
        lay.addWidget(g_mode)

        # ---- Group 2: 阈值与识别稳定性 ----
        g_thresh = SettingGroup("评分阈值与识别稳定性", contents)
        self.num_keep = NumberBox(30.0, 0.0, 50.0, 0.5, decimals=1, parent=g_thresh)
        self.num_keep.valueChanged.connect(lambda v: self._save_key("Echo Keep Score", float(v)))
        g_thresh.add_row(
            SettingRow(
                "满级保留线（50 分制）",
                "满级后低于此分值建议弃置；强化途中若期望分达不到此线也会提前止损。",
                self.num_keep,
                parent=g_thresh,
            )
        )

        self.num_ratio = NumberBox(0.78, 0.50, 1.00, 0.02, decimals=2, parent=g_thresh)
        self.num_ratio.valueChanged.connect(lambda v: self._save_key("Echo Expect Ratio", float(v)))
        g_thresh.add_row(
            SettingRow(
                "期望分折算系数",
                "真实词条滚动均值约为最高档的 75%–80%，用该系数把理论上限折算为实际期望再判。",
                self.num_ratio,
                parent=g_thresh,
            )
        )

        self.num_settle = NumberBox(300, 0, 3000, 50, decimals=0, parent=g_thresh)
        self.num_settle.valueChanged.connect(lambda v: self._save_key("Echo Settle Ms", int(v)))
        g_thresh.add_row(
            SettingRow(
                "词条识别稳定等待（毫秒）",
                "强化动画后等待词条数值稳定的时间，适当调高可显著减少 OCR 误读。",
                self.num_settle,
                parent=g_thresh,
            )
        )
        lay.addWidget(g_thresh)

        # ---- 分档说明与重置栏 ----
        legend = Card(contents, look="inset")
        l_lay = QHBoxLayout(legend)
        l_lay.setContentsMargins(16, 12, 16, 12)
        l_lay.setSpacing(8)
        l_lay.addWidget(Label("50 分制参考", "caption", legend))
        for text, tone in (
            ("40+ 极品", "accent"),
            ("35+ 优秀", "success"),
            ("30+ 良好", "success"),
            ("20+ 及格", "warning"),
            ("<20 偏低", "danger"),
        ):
            l_lay.addWidget(Pill(text, tone, legend))
        l_lay.addStretch(1)
        l_lay.addWidget(Label("所有修改实时生效", "caption", legend))
        reset_btn = Button("恢复默认", icon="reset", variant="subtle", size="small", parent=legend)
        reset_btn.clicked.connect(self._reset_defaults)
        l_lay.addWidget(reset_btn)
        lay.addWidget(legend)

        lay.addStretch(1)
        scroll.setWidget(contents)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)

        self.reload()

    def reload(self) -> None:
        cfg = so.load()
        with QSignalBlocker(self.sw_dry):
            self.sw_dry.setChecked(bool(cfg.get("Echo Dry Run", True)))
        with QSignalBlocker(self.sw_er):
            self.sw_er.setChecked(bool(cfg.get("Echo Protect ER", True)))
        with QSignalBlocker(self.num_keep.spin_box):
            self.num_keep.setValue(float(cfg.get("Echo Keep Score", 30.0)))
        with QSignalBlocker(self.num_ratio.spin_box):
            self.num_ratio.setValue(float(cfg.get("Echo Expect Ratio", 0.78)))
        with QSignalBlocker(self.num_settle.spin_box):
            self.num_settle.setValue(int(cfg.get("Echo Settle Ms", 300)))

    def _save_key(self, key: str, value) -> None:
        try:
            so.save({key: value})
            self._toast("强化策略已更新", "设置已保存并实时生效。", "success")
        except Exception as exc:  # noqa: BLE001
            self._toast("保存失败", str(exc), "danger")

    def _reset_defaults(self) -> None:
        defaults = {
            "Echo Dry Run": so.DEFAULTS["Echo Dry Run"],
            "Echo Keep Score": so.DEFAULTS["Echo Keep Score"],
            "Echo Settle Ms": so.DEFAULTS["Echo Settle Ms"],
            "Echo Protect ER": so.DEFAULTS["Echo Protect ER"],
            "Echo Expect Ratio": so.DEFAULTS["Echo Expect Ratio"],
        }
        so.save(defaults)
        self.reload()
        self._toast("已恢复默认", "声骸强化策略已重置为推荐默认值。", "neutral")


class EchoBuildsPage(QWidget):
    """「声骸工坊」统一页面：角色搭配 + 强化策略 + 自动整合的评分插件。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("EchoBuildsPage")
        eb.ensure()

        self._current = ""
        self._slot_cards: dict[str, _SlotCard] = {}
        self._mini_chips: dict[str, _SlotMiniChip] = {}
        self._metrics: dict[str, _MetricColumn] = {}
        self._dividers: list[QFrame] = []
        self._countdown_timer: QTimer | None = None
        self._countdown_left = 0
        self._recording = False
        self._ocr_bridge = _OcrBridge(self)
        self._ocr_bridge.finished.connect(self._on_ocr_finished)

        self._plugin_host: QWidget | None = None
        self._plugin_widget: QWidget | None = None
        self._tab_pages: dict[str, QWidget] = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 14, 24, 12)
        root.setSpacing(10)

        # ---- 统一顶栏：标题 + 分段胶囊子标签 ----
        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(12)

        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        title_col.addWidget(Label("声骸工坊", "title", self))
        title_col.addWidget(Label("角色搭配管理、自动强化策略与实时评分", "caption", self))
        head.addLayout(title_col)
        head.addStretch(1)

        self.tab_strip = TabStrip("pill", self)
        self.tab_strip.current_changed.connect(self._on_tab_changed)
        head.addWidget(self.tab_strip, 0, Qt.AlignmentFlag.AlignVCenter)
        root.addLayout(head)

        # ---- 子页容器 ----
        self.stack = AnimatedStackedWidget(Qt.Orientation.Horizontal, parent=self)
        root.addWidget(self.stack, 1)

        self.builds_tab = self._build_builds_tab()
        self.strategy_tab = _EchoStrategyTab(self._toast, self)

        self._register_subtab("builds", "角色搭配", "layers", self.builds_tab)
        self._register_subtab("strategy", "强化策略", "gear", self.strategy_tab)
        self.tab_strip.set_current("builds")

        theme.changed.connect(self._restyle)
        self._restyle()
        self.refresh()

    # ---------------- 子标签管理与插件整合 ----------------
    def _register_subtab(self, key: str, label: str, icon_name: str, widget: QWidget) -> None:
        self._tab_pages[key] = widget
        self.stack.addWidget(widget)
        self.tab_strip.add_tab(key, label, icon=icon_name)

    def _on_tab_changed(self, key: str) -> None:
        widget = self._tab_pages.get(key)
        if widget is not None:
            if key == "strategy":
                self.strategy_tab.reload()
            self.stack.setCurrentWidget(widget)

    def attach_score_plugin(self, plugin_widget: QWidget) -> bool:
        """将已安装的 ok_import/echo-score 插件页整合为第 3 个子标签（避免侧边栏重复）。"""
        if plugin_widget is None or not shiboken6.isValid(plugin_widget):
            return False
        if self._plugin_widget is plugin_widget:
            return True

        self.detach_score_plugin()

        host = QWidget(self)
        lay = QVBoxLayout(host)
        lay.setContentsMargins(0, 6, 0, 12)
        lay.setSpacing(10)

        # 去掉插件页冗余的顶层 display 大标题与外边距，使其与工坊视觉浑然一体
        inner_layout = plugin_widget.layout()
        if inner_layout is not None:
            inner_layout.setContentsMargins(0, 0, 0, 0)
            for idx in range(inner_layout.count()):
                item = inner_layout.itemAt(idx)
                w = item.widget() if item is not None else None
                if isinstance(w, QLabel) and w.property("role") == "display":
                    w.hide()
                    break

        plugin_widget.setParent(host)
        plugin_widget.show()
        lay.addWidget(plugin_widget, 1)

        self._plugin_host = host
        self._plugin_widget = plugin_widget

        if "score" not in self._tab_pages:
            self._register_subtab("score", "评分插件", "pulse", host)
        else:
            old = self._tab_pages["score"]
            self.stack.removeWidget(old)
            old.deleteLater()
            self._tab_pages["score"] = host
            self.stack.addWidget(host)
        return True

    def detach_score_plugin(self) -> None:
        """插件卸载或重载前安全剥离，保留原插件生命周期由宿主管理。"""
        if self._plugin_widget is not None and shiboken6.isValid(self._plugin_widget):
            self._plugin_widget.setParent(None)
        self._plugin_widget = None

    # ---------------- Tab 1：角色搭配 ----------------
    def _build_builds_tab(self) -> QWidget:
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        contents = QWidget()
        contents.setObjectName("scrollContents")
        body = QVBoxLayout(contents)
        body.setContentsMargins(0, 2, 0, 8)
        body.setSpacing(9)

        # ---- 顶部 Hero 角色总览卡 ----
        hero = Card(contents)
        h_lay = QVBoxLayout(hero)
        h_lay.setContentsMargins(18, 12, 18, 14)
        h_lay.setSpacing(11)

        # Row 1: 角色下拉 + 模板 + 4-3-3-1-1 槽位点 + 图标操作 + 主扫描 CTA
        bar = QHBoxLayout()
        bar.setContentsMargins(0, 0, 0, 0)
        bar.setSpacing(8)

        self.char_combo = ComboBox(parent=hero)
        self.char_combo.setMinimumWidth(152)
        self.char_combo.setToolTip("切换当前查看的角色")
        self.char_combo.currentIndexChanged.connect(lambda _i: self._reload_from_combo())
        bar.addWidget(self.char_combo)

        self.template_btn = Button("模板", icon="text", variant="tonal", size="small", parent=hero)
        self.template_btn.setToolTip("切换此角色关联的评分模板")
        self.template_btn.clicked.connect(self._edit_template)
        bar.addWidget(self.template_btn)

        bar.addSpacing(4)
        for key in eb.SLOT_KEYS:
            chip = _SlotMiniChip(key, hero)
            self._mini_chips[key] = chip
            bar.addWidget(chip)

        bar.addStretch(1)

        for tip, icon_name, slot in (
            ("编辑非声骸基础值（角色/武器/共鸣链）", "layers", self._edit_baseline),
            ("编辑角色达标要求（充能/双暴/总分）", "gear", self._edit_requirements),
            ("新增角色", "plus", self._add_character),
        ):
            btn = Button(icon=icon_name, variant="subtle", size="small", parent=hero)
            btn.setToolTip(tip)
            btn.clicked.connect(slot)
            bar.addWidget(btn)

        self.del_char_btn = Button(icon="trash", variant="subtle", size="small", parent=hero)
        self.del_char_btn.setToolTip("删除当前角色")
        self.del_char_btn.clicked.connect(self._delete_character)
        bar.addWidget(self.del_char_btn)

        bar.addSpacing(4)
        self.record_btn = Button("扫描当前声骸", icon="camera", variant="primary", size="small", parent=hero)
        self.record_btn.setMinimumHeight(32)
        self.record_btn.setToolTip("3 秒倒计时后识别游戏内打开的声骸详情面板并确认入库")
        self.record_btn.clicked.connect(self._start_record)
        bar.addWidget(self.record_btn)
        h_lay.addLayout(bar)

        # 横向细分隔线
        h_div = QFrame(hero)
        h_div.setFixedHeight(1)
        self._dividers.append(h_div)
        h_lay.addWidget(h_div)

        # Row 2: 4 项达标进度列
        metrics_row = QHBoxLayout()
        metrics_row.setContentsMargins(0, 0, 0, 0)
        metrics_row.setSpacing(18)
        for idx, (key, label, _default, unit) in enumerate(_REQ_KEYS):
            if idx:
                v_div = QFrame(hero)
                v_div.setFixedWidth(1)
                self._dividers.append(v_div)
                metrics_row.addWidget(v_div)
            col = _MetricColumn(label, unit, hero)
            self._metrics[key] = col
            metrics_row.addWidget(col, 1)
        h_lay.addLayout(metrics_row)
        body.addWidget(hero)

        # ---- 扫描进行中内联提示条（默认隐藏）----
        self.scan_banner = Card(contents, look="inset")
        sb_lay = QHBoxLayout(self.scan_banner)
        sb_lay.setContentsMargins(14, 10, 14, 10)
        sb_lay.setSpacing(10)
        self.record_ring = ProgressRing(18, parent=self.scan_banner)
        self.scan_label = Label("", "strong", self.scan_banner)
        self.cancel_record_btn = Button("取消", icon="x", variant="subtle", size="small", parent=self.scan_banner)
        self.cancel_record_btn.clicked.connect(self._cancel_record)
        sb_lay.addWidget(self.record_ring)
        sb_lay.addWidget(self.scan_label, 1)
        sb_lay.addWidget(self.cancel_record_btn)
        self.scan_banner.hide()
        body.addWidget(self.scan_banner)

        # ---- 5 个声骸槽位卡 ----
        slots_head = QHBoxLayout()
        slots_head.setContentsMargins(2, 2, 2, 0)
        slots_head.setSpacing(8)
        slots_head.addWidget(Label("装备槽位（4-3-3-1-1）", "section", contents))
        self.missing_pill = Pill("", "neutral", contents)
        slots_head.addWidget(self.missing_pill)
        slots_head.addStretch(1)
        slots_head.addWidget(Label("高亮胶囊 = 有效/百分比词条 · 双击卡片可编辑", "caption", contents))
        body.addLayout(slots_head)

        for key in eb.SLOT_KEYS:
            card = _SlotCard(key, contents)
            card.edit_requested.connect(self._edit_slot_manual)
            card.delete_requested.connect(self._delete_single_slot)
            self._slot_cards[key] = card
            body.addWidget(card)

        body.addStretch(1)
        scroll.setWidget(contents)
        return scroll

    # ---------------- 样式与通知 ----------------
    def _restyle(self) -> None:
        try:
            line = theme.color("border").name()
            for div in self._dividers:
                div.setStyleSheet(f"background:{line};border:0;")
        except Exception:  # noqa: BLE001
            pass
        for chip in self._mini_chips.values():
            chip.restyle()
        for metric in self._metrics.values():
            metric.restyle()
        for card in self._slot_cards.values():
            card.restyle()

    def _toast(self, title: str, message: str, tone: str = "neutral") -> None:
        try:
            win = self.window()
            if win is not None and win.isVisible():
                show_toast(win, message, title=title, tone=tone, duration=3600)
        except Exception:  # noqa: BLE001
            pass

    # ---------------- 数据刷新 ----------------
    def refresh(self, keep: str = "") -> None:
        data = eb.load_builds()
        chars = data.get("characters") or {}
        names = sorted(chars)
        target = keep or self._current or (names[0] if names else "")

        self.char_combo.blockSignals(True)
        self.char_combo.clear()
        for name in names:
            summary = eb.summarize(chars[name])
            ok = not summary["missing"] and all(c["ok"] for c in summary["checks"].values())
            self.char_combo.addItem(name if ok else f"{name} · 待补", name)
        index = self.char_combo.findData(target)
        if index >= 0:
            self.char_combo.setCurrentIndex(index)
        self.char_combo.blockSignals(False)

        self._current = self.char_combo.currentData() or ""
        self._reload()

    def _reload_from_combo(self) -> None:
        self._current = self.char_combo.currentData() or ""
        self._reload()

    def _reload(self) -> None:
        has_char = bool(self._current)
        self.del_char_btn.setEnabled(has_char)
        self.template_btn.setEnabled(has_char)
        self.record_btn.setEnabled(has_char and not self._recording)

        if not has_char:
            self.template_btn.setText("未选角色")
            self.template_btn.setToolTip("请先新增角色")
            for key, chip in self._mini_chips.items():
                chip.set_filled(False)
            for metric in self._metrics.values():
                metric.set_data(0, 0, True)
            for card in self._slot_cards.values():
                card.set_slot(None)
            self.missing_pill.setText("暂无角色")
            self.missing_pill.set_tone("neutral")
            return

        char = eb.get_character(eb.load_builds(), self._current)
        summary = eb.summarize(char)
        missing = summary["missing"]
        slots = char.get("slots") or {}

        tpl = str(char.get("template") or f"{self._current}-通用")
        short_tpl = tpl if len(tpl) <= 12 else tpl[:11] + "…"
        self.template_btn.setText(short_tpl)
        self.template_btn.setToolTip(f"当前关联评分模板：{tpl}（点击切换）")

        for key, chip in self._mini_chips.items():
            item = slots.get(key)
            tip = f"{key} · {item.get('main', '')}（{float(item.get('score') or 0):.1f} 分）" if item else f"{key} · 未记录"
            chip.set_filled(bool(item), tip)

        for key, metric in self._metrics.items():
            check = summary["checks"][key]
            metric.set_data(
                check["current"],
                check["target"],
                check["ok"],
                echo=check.get("echo"),
                baseline=check.get("baseline"),
                missing_count=len(missing) if key == "总分" else 0,
            )

        for key, card in self._slot_cards.items():
            card.set_slot(slots.get(key))

        if missing:
            self.missing_pill.setText(f"已录 {5 - len(missing)}/5 · 缺 {len(missing)} 件")
            self.missing_pill.set_tone("warning")
        else:
            all_ok = all(c["ok"] for c in summary["checks"].values())
            self.missing_pill.setText("5/5 · 全部达标" if all_ok else "5/5 · 已齐全")
            self.missing_pill.set_tone("success" if all_ok else "accent")

    # ---------------- 角色与阈值编辑（全 Kit Dialog） ----------------
    def _add_character(self) -> None:
        dlg = Dialog(self, "新增角色", "输入角色名称，默认关联同名「-通用」评分模板。", ok_text="创建")
        name_edit = QLineEdit(dlg.panel)
        name_edit.setPlaceholderText("例如：莉莉、今汐、守岸人")
        dlg.body.addWidget(name_edit)
        name_edit.setFocus()
        if not dlg.exec():
            dlg.deleteLater()
            return
        name = name_edit.text().strip()
        dlg.deleteLater()
        if not name:
            return
        data = eb.load_builds()
        eb.get_character(data, name)
        eb.save_builds(data)
        self.refresh(keep=name)
        self._toast("已新增角色", f"已创建「{name}」", "success")

    def _delete_character(self) -> None:
        if not self._current:
            return
        name = self._current
        if not confirm(
            self,
            f"删除角色「{name}」？",
            "该角色已记录的 5 件声骸与达标配置将一并移除，无法撤销。",
            ok_text="删除",
            danger=True,
        ):
            return
        data = eb.load_builds()
        (data.get("characters") or {}).pop(name, None)
        eb.save_builds(data)
        self._current = ""
        self.refresh()
        self._toast("已删除角色", f"已移除「{name}」", "neutral")

    def _edit_template(self) -> None:
        if not self._current:
            return
        data = eb.load_builds()
        char = eb.get_character(data, self._current)
        templates = _available_templates()
        current_tpl = str(char.get("template") or f"{self._current}-通用")
        if current_tpl and current_tpl not in templates:
            templates.insert(0, current_tpl)

        dlg = Dialog(self, "关联评分模板", f"为「{self._current}」选择用于记录评分的模板。", ok_text="保存")
        combo = ComboBox(templates, parent=dlg.panel)
        combo.setEditable(True)
        idx = combo.findText(current_tpl)
        if idx >= 0:
            combo.setCurrentIndex(idx)
        else:
            combo.setEditText(current_tpl)
        dlg.body.addWidget(combo)
        if dlg.exec():
            chosen = combo.currentText().strip()
            if chosen:
                char["template"] = chosen
                eb.save_builds(data)
                self.refresh(keep=self._current)
                self._toast("模板已更新", f"{self._current} → {chosen}", "success")
        dlg.deleteLater()

    def _edit_requirements(self) -> None:
        if not self._current:
            return
        data = eb.load_builds()
        char = eb.get_character(data, self._current)
        req = dict(char.get("requirements") or {})

        dlg = Dialog(self, "角色达标要求", f"设置「{self._current}」的硬指标与总分门槛（0 表示不限制）。", ok_text="保存")
        form = QFormLayout()
        form.setSpacing(10)
        boxes: dict[str, NumberBox] = {}
        for key, label, default, _unit in _REQ_KEYS:
            val = float(req.get(key) if key in req else default)
            box = NumberBox(val, 0.0, 999.0, 1.0, decimals=1, parent=dlg.panel)
            boxes[key] = box
            form.addRow(f"{label} ≥", box)
        dlg.body.addLayout(form)

        if dlg.exec():
            char["requirements"] = {k: float(b.value()) for k, b in boxes.items()}
            eb.save_builds(data)
            self.refresh(keep=self._current)
            self._toast("达标线已保存", f"已更新「{self._current}」达标配置", "success")
        dlg.deleteLater()

    def _edit_baseline(self) -> None:
        if not self._current:
            return
        data = eb.load_builds()
        char = eb.get_character(data, self._current)
        base = dict(char.get("baseline") or eb.DEFAULT_BASELINE)

        dlg = Dialog(
            self,
            "非声骸基础值",
            "角色基础属性（暴击 5 / 暴伤 150 / 共鸣效率 100）以及武器、共鸣链等非声骸加成。",
            ok_text="保存",
        )
        form = QFormLayout()
        form.setSpacing(10)
        boxes: dict[str, NumberBox] = {}
        for key in ("共鸣效率", "暴击", "暴击伤害"):
            val = float(base.get(key) or eb.DEFAULT_BASELINE.get(key, 0.0))
            box = NumberBox(val, 0.0, 999.0, 1.0, decimals=1, parent=dlg.panel)
            boxes[key] = box
            form.addRow(f"{key} (%)", box)
        dlg.body.addLayout(form)

        if dlg.exec():
            char["baseline"] = {k: float(b.value()) for k, b in boxes.items()}
            eb.save_builds(data)
            self.refresh(keep=self._current)
            self._toast("基础值已保存", f"已更新「{self._current}」非声骸加成", "success")
        dlg.deleteLater()

    # ---------------- 槽位编辑与删除 ----------------
    def _set_choices(self) -> list[str]:
        sets = eb.load_sets()
        char = eb.get_character(eb.load_builds(), self._current) if self._current else {}
        for slot in (char.get("slots") or {}).values():
            name = str(slot.get("set") or "").strip()
            if name and name not in sets:
                sets.append(name)
        return sets

    def _edit_slot_manual(self, slot_key: str) -> None:
        if not self._current:
            return
        char = eb.get_character(eb.load_builds(), self._current)
        existing = (char.get("slots") or {}).get(slot_key) or {}
        cost_default = int(existing.get("cost") or int(slot_key.split("-")[0]))
        self._open_slot_confirm_dialog(
            title=f"编辑槽位 {slot_key}",
            slot_key=slot_key,
            cost=cost_default,
            set_name=str(existing.get("set") or ""),
            main=str(existing.get("main") or ""),
            subs=list(existing.get("subs") or []),
            score=float(existing.get("score") or 0.0),
            allow_slot_change=False,
        )

    def _delete_single_slot(self, slot_key: str) -> None:
        if not self._current:
            return
        if not confirm(
            self,
            f"清空槽位 {slot_key}？",
            f"将移除「{self._current}」的 {slot_key} 槽位声骸记录。",
            ok_text="清空",
            danger=True,
        ):
            return
        eb.delete_slot(self._current, slot_key)
        self.refresh(keep=self._current)
        self._toast("已清空槽位", f"{self._current} · {slot_key}", "neutral")

    def _open_slot_confirm_dialog(
        self,
        *,
        title: str,
        slot_key: str,
        cost: int,
        set_name: str,
        main: str,
        subs: list[str],
        score: float,
        allow_slot_change: bool = True,
        subtitle: str = "",
    ) -> None:
        dlg = Dialog(self, title, subtitle or "核对或微调识别结果后保存。", ok_text="保存", width=500)
        form = QFormLayout()
        form.setSpacing(10)

        slot_combo = ComboBox(list(eb.SLOT_KEYS), parent=dlg.panel)
        idx = slot_combo.findText(slot_key)
        if idx >= 0:
            slot_combo.setCurrentIndex(idx)
        slot_combo.setEnabled(allow_slot_change)
        form.addRow("目标槽位", slot_combo)

        cost_combo = ComboBox(["4", "3", "1"], parent=dlg.panel)
        c_idx = cost_combo.findText(str(cost if cost in (1, 3, 4) else int(slot_key.split("-")[0])))
        if c_idx >= 0:
            cost_combo.setCurrentIndex(c_idx)
        form.addRow("COST", cost_combo)

        sets = self._set_choices()
        set_combo = ComboBox(sets, parent=dlg.panel)
        set_combo.setEditable(True)
        if set_name:
            s_idx = set_combo.findText(set_name)
            if s_idx >= 0:
                set_combo.setCurrentIndex(s_idx)
            else:
                set_combo.setEditText(set_name)
        else:
            set_combo.setCurrentIndex(-1)
            if set_combo.lineEdit() is not None:
                set_combo.lineEdit().setPlaceholderText("选择或输入合鸣套装名")
        form.addRow("合鸣套装", set_combo)

        main_edit = QLineEdit(main, dlg.panel)
        main_edit.setPlaceholderText("例如：暴击伤害 44.0% / 共鸣效率 32.0%")
        form.addRow("主词条", main_edit)

        score_box = NumberBox(score, 0.0, 50.0, 0.5, decimals=2, parent=dlg.panel)
        form.addRow("声骸评分", score_box)

        subs_edit = QPlainTextEdit(dlg.panel)
        subs_edit.setPlainText("\n".join(subs))
        subs_edit.setFixedHeight(108)
        subs_edit.setPlaceholderText("每行一条副词条，例如：\n暴击 8.7%\n共鸣效率 10.0%")
        form.addRow("副词条", subs_edit)

        dlg.body.addLayout(form)
        if dlg.exec():
            target_slot = slot_combo.currentText() or slot_key
            chosen_cost = int(cost_combo.currentText() or 0)
            chosen_set = set_combo.currentText().strip()
            chosen_main = main_edit.text().strip()
            chosen_subs = [line.strip() for line in subs_edit.toPlainText().splitlines() if line.strip()]
            chosen_score = float(score_box.value())

            if chosen_set and chosen_set not in eb.load_sets():
                eb.save_sets(eb.load_sets() + [chosen_set])

            eb.record_slot(
                self._current,
                target_slot,
                set_name=chosen_set,
                cost=chosen_cost,
                main=chosen_main,
                subs=chosen_subs,
                score=chosen_score,
            )
            self.refresh(keep=self._current)
            self._toast("声骸已保存", f"{self._current} · {target_slot}（{chosen_score:.1f} 分）", "success")
        dlg.deleteLater()

    # ---------------- 异步单次 OCR 扫描 ----------------
    def _start_record(self) -> None:
        if not self._current:
            self._toast("请先选择角色", "点击「+」新增角色后再扫描。", "warning")
            return
        if self._recording:
            return
        self._recording = True
        self._countdown_left = 3
        self.record_btn.setEnabled(False)
        self.scan_label.setText("3 秒后扫描当前声骸，请切回游戏声骸详情页…")
        self.cancel_record_btn.show()
        self.scan_banner.show()
        if self._countdown_timer is None:
            self._countdown_timer = QTimer(self)
            self._countdown_timer.setInterval(1000)
            self._countdown_timer.timeout.connect(self._tick_record)
        self._countdown_timer.start()

    def _cancel_record(self) -> None:
        if self._countdown_timer is not None:
            self._countdown_timer.stop()
        self._recording = False
        self.scan_banner.hide()
        self.record_btn.setEnabled(bool(self._current))

    def _tick_record(self) -> None:
        self._countdown_left -= 1
        if self._countdown_left > 0:
            self.scan_label.setText(f"{self._countdown_left} 秒后扫描当前声骸，请切回游戏声骸详情页…")
            return
        if self._countdown_timer is not None:
            self._countdown_timer.stop()
        self.cancel_record_btn.hide()
        self.scan_label.setText("正在执行单次全屏 OCR 与评分解析…")
        self._launch_ocr_worker()

    def _launch_ocr_worker(self) -> None:
        char_name = self._current
        char = eb.get_character(eb.load_builds(), char_name)
        template_name = str(char.get("template") or f"{char_name}-通用")

        def _worker():
            payload: dict = {"ok": False, "error": ""}
            task = _ocr_task()
            if task is None:
                payload["error"] = "OCR 引擎尚未就绪，请等待主程序初始化完成。"
            else:
                try:
                    width = int(task.width_of_screen(1))
                    height = int(task.height_of_screen(1))
                    boxes = task.ocr(0, 0, 1, 1)
                    cost, rows = _panel_rows(boxes, width, height)
                    if len(rows) < 2:
                        payload["error"] = "未识别到声骸词条面板。请先在游戏内打开声骸详情/强化界面。"
                    else:
                        score, matched_tpl = _score_from_boxes(boxes, width, height, template_name)
                        payload = {
                            "ok": True,
                            "cost": cost,
                            "main": f"{rows[0][0]} {rows[0][1]}".strip(),
                            "subs": [f"{n} {v}".strip() for n, v in rows[1:]],
                            "score": score,
                            "matched_template": matched_tpl,
                        }
                except Exception as exc:  # noqa: BLE001
                    payload["error"] = f"OCR 识别异常：{exc}"

            if shiboken6.isValid(self._ocr_bridge):
                try:
                    self._ocr_bridge.finished.emit(payload)
                except RuntimeError:
                    pass

        threading.Thread(target=_worker, name="EchoBuildOcrWorker", daemon=True).start()

    def _on_ocr_finished(self, payload: dict) -> None:
        self._recording = False
        self.scan_banner.hide()
        self.record_btn.setEnabled(bool(self._current))

        if not payload.get("ok"):
            self._toast("未能记录声骸", str(payload.get("error") or "识别失败"), "warning")
            return

        cost = int(payload.get("cost") or 0)
        suggested_slot = self._suggest_slot(cost)
        char = eb.get_character(eb.load_builds(), self._current)
        existing = (char.get("slots") or {}).get(suggested_slot)
        subtitle = (
            f"注意：推荐槽位 {suggested_slot} 已有记录，可切换目标槽位避免覆盖。"
            if existing
            else "已自动识别主/副词条与分值，请选择合鸣套装并确认保存。"
        )
        default_set = str((existing or {}).get("set") or "")
        self._open_slot_confirm_dialog(
            title="确认记录声骸",
            slot_key=suggested_slot,
            cost=cost,
            set_name=default_set,
            main=str(payload.get("main") or ""),
            subs=list(payload.get("subs") or []),
            score=float(payload.get("score") or 0.0),
            allow_slot_change=True,
            subtitle=subtitle,
        )

    def _suggest_slot(self, cost: int) -> str:
        char = eb.get_character(eb.load_builds(), self._current)
        slots = char.get("slots") or {}
        if cost == 4:
            return "4-1"
        if cost == 3:
            return "3-1" if "3-1" not in slots else "3-2"
        if cost == 1:
            return "1-1" if "1-1" not in slots else "1-2"
        for key in eb.SLOT_KEYS:
            if key not in slots:
                return key
        return "4-1"
