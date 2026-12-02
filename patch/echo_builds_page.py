# -*- coding: utf-8 -*-
"""
echo_builds_page.py — 「声骸搭配」页（SECTION_GAME）

基于 ok.ui.qt.kit 构建：
  - 外层 QScrollArea 适配 1200×800 / 1280×720，无裁剪无横向滚动
  - 全量使用 kit 组件（Card / ComboBox / NumberBox / Dialog / confirm / show_toast / ProgressRing）
  - 角色管理：新增 / 删除 / 切换评分模板 / 编辑基础值与达标线
  - 5 槽位交互列表：展示主词条、套装、副词条明细、记录时间与分值，支持行内点击编辑与单行删除
  - 异步单次 OCR 录入：QTimer 倒计时 + 后台单次全屏 OCR 复用结果 + 统一可编辑确认 Dialog（绝不静默覆盖）
"""
from __future__ import annotations

import os
import re
import sys
import threading

import shiboken6
from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLineEdit,
    QPlainTextEdit,
    QProgressBar,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ok.ui.qt.kit import (
    Button,
    Card,
    ComboBox,
    Dialog,
    Label,
    NumberBox,
    Pill,
    ProgressRing,
    confirm,
    show_toast,
    theme,
)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from patch import echo_builds as eb  # noqa: E402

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
    ("共鸣效率", "共鸣效率", 250.0),
    ("暴击", "暴击率", 70.0),
    ("暴击伤害", "暴击伤害", 140.0),
    ("总分", "总分", 150.0),
)


def _mono_font(point_size: int, bold: bool = False) -> QFont:
    font = QFont()
    font.setFamilies(["Cascadia Mono", "Consolas", "Microsoft YaHei UI"])
    font.setPointSize(point_size)
    font.setWeight(QFont.Weight.DemiBold if bold else QFont.Weight.Medium)
    return font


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


class _MetricCard(Card):
    """单个指标卡：标题 / 大数字 + 目标 / 细进度条 / 缺口或达标提示。"""

    def __init__(self, label: str, parent=None):
        super().__init__(parent, look="inset")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(6)

        head = QHBoxLayout()
        head.setSpacing(6)
        self.label = Label(label, "caption", self)
        head.addWidget(self.label, 1)
        self.status_label = Label("", "caption", self)
        head.addWidget(self.status_label)
        lay.addLayout(head)

        num_row = QHBoxLayout()
        num_row.setSpacing(6)
        self.number = Label("—", "body", self)
        self.number.setFont(_mono_font(16, bold=True))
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
        self._tone = "accent"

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
        self.number.setText(f"{current:.1f}" if current % 1 else f"{current:.0f}")
        self.target.setText(f"/ {target:.0f}" if target > 0 else "/ 未设")
        ratio = 0.0 if target <= 0 else min(1.0, current / target)
        self.bar.setValue(int(ratio * 1000))

        if missing_count > 0:
            self._tone = "warning"
            self.status_label.setText(f"缺 {missing_count} 件")
            self.status_label.setStyleSheet(f"color:{theme.color('warning').name()};")
        elif target <= 0:
            self._tone = "neutral"
            self.status_label.setText("")
            self.status_label.setStyleSheet("")
        elif ok:
            self._tone = "success"
            self.status_label.setText("已达标")
            self.status_label.setStyleSheet(f"color:{theme.color('success').name()};")
        else:
            self._tone = "warning"
            self.status_label.setText(f"差 {target - current:.1f}")
            self.status_label.setStyleSheet(f"color:{theme.color('warning').name()};")

        if echo is not None and baseline is not None:
            self.setToolTip(f"声骸合计 {echo:.1f} + 基础/武器 {baseline:.1f}")
        else:
            self.setToolTip("")
        self.restyle()

    def restyle(self) -> None:
        try:
            track = theme.color("border").name()
            token = {"success": "success", "warning": "warning", "neutral": "text_tertiary"}.get(
                self._tone, "accent"
            )
            chunk = theme.color(token).name()
            self.bar.setStyleSheet(
                f"QProgressBar{{background:{track};border:0;border-radius:2px;}}"
                f"QProgressBar::chunk{{background:{chunk};border-radius:2px;}}"
            )
        except Exception:  # noqa: BLE001
            pass


class _SlotRow(Card):
    """可交互槽位行：COST 徽标 + 主词条 + 套装胶囊 + 副词条明细 + 时间 + 分值 + 编辑/删除。"""

    edit_requested = Signal(str)
    delete_requested = Signal(str)

    def __init__(self, key: str, parent=None):
        super().__init__(parent, look="inset")
        self.key = key
        self._has_data = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(f"双击编辑槽位 {key}")

        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 10, 12, 10)
        lay.setSpacing(12)

        self.badge = Pill(key, "neutral", self)
        self.badge.setMinimumWidth(42)
        self.badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.badge, 0, Qt.AlignmentFlag.AlignVCenter)

        mid = QVBoxLayout()
        mid.setSpacing(3)

        top = QHBoxLayout()
        top.setSpacing(8)
        self.main_label = Label("未记录", "strong", self)
        top.addWidget(self.main_label)
        self.set_pill = Pill("", "accent", self)
        self.set_pill.hide()
        top.addWidget(self.set_pill)
        self.time_label = Label("", "caption", self)
        top.addWidget(self.time_label)
        top.addStretch(1)
        mid.addLayout(top)

        self.subs_label = Label("", "caption", self, word_wrap=True)
        mid.addWidget(self.subs_label)
        lay.addLayout(mid, 1)

        self.score_label = Label("—", "body", self)
        self.score_label.setFont(_mono_font(12, bold=True))
        self.score_label.setMinimumWidth(46)
        self.score_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        lay.addWidget(self.score_label, 0, Qt.AlignmentFlag.AlignVCenter)

        self.edit_btn = Button(icon="pen", variant="subtle", size="small", parent=self)
        self.edit_btn.setToolTip("编辑此槽位")
        self.edit_btn.clicked.connect(lambda: self.edit_requested.emit(self.key))
        lay.addWidget(self.edit_btn, 0, Qt.AlignmentFlag.AlignVCenter)

        self.del_btn = Button(icon="trash", variant="subtle", size="small", parent=self)
        self.del_btn.setToolTip("清空此槽位")
        self.del_btn.clicked.connect(lambda: self.delete_requested.emit(self.key))
        lay.addWidget(self.del_btn, 0, Qt.AlignmentFlag.AlignVCenter)

    def set_slot(self, slot: dict | None) -> None:
        self._has_data = bool(slot)
        try:
            muted = theme.color("text_tertiary").name()
        except Exception:  # noqa: BLE001
            muted = "#888888"

        if not slot:
            self.badge.set_tone("neutral")
            self.main_label.setText("未记录")
            self.main_label.setStyleSheet(f"color:{muted};")
            self.set_pill.hide()
            self.time_label.setText("")
            self.subs_label.setText("点击右侧编辑手动录入，或使用下方「记录当前声骸」自动识别")
            self.subs_label.setStyleSheet(f"color:{muted};")
            self.score_label.setText("—")
            self.score_label.setStyleSheet(f"color:{muted};")
            self.del_btn.setEnabled(False)
            return

        self.badge.set_tone("accent")
        self.main_label.setText(str(slot.get("main") or "未填主词条"))
        self.main_label.setStyleSheet("")

        set_name = str(slot.get("set") or "").strip()
        if set_name:
            self.set_pill.setText(set_name)
            self.set_pill.show()
        else:
            self.set_pill.hide()

        rec_time = _short_time(slot.get("recorded_at") or "")
        self.time_label.setText(f"记录于 {rec_time}" if rec_time else "")

        subs = [str(s).strip() for s in (slot.get("subs") or []) if str(s).strip()]
        self.subs_label.setText("  ·  ".join(subs) if subs else "暂无副词条明细")
        self.subs_label.setStyleSheet("")

        score = float(slot.get("score") or 0.0)
        self.score_label.setText(f"{score:.1f}" if score > 0 else "—")
        self.score_label.setStyleSheet("")
        self.del_btn.setEnabled(True)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.edit_requested.emit(self.key)
        super().mouseDoubleClickEvent(event)


class EchoBuildsPage(QWidget):
    """角色声骸搭配管理页。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("EchoBuildsPage")
        eb.ensure()
        self._current = ""
        self._slot_rows: dict[str, _SlotRow] = {}
        self._metrics: dict[str, _MetricCard] = {}
        self._countdown_timer: QTimer | None = None
        self._countdown_left = 0
        self._recording = False
        self._ocr_bridge = _OcrBridge(self)
        self._ocr_bridge.finished.connect(self._on_ocr_finished)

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
        body.addLayout(self._build_metrics_grid())
        body.addWidget(self._build_slots_section())
        body.addWidget(self._build_record_bar())
        body.addStretch(1)

        scroll.setWidget(contents)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)

        theme.changed.connect(self._restyle)
        self._restyle()
        self.refresh()

    # ---------------- 布局 ----------------
    def _build_header(self) -> QHBoxLayout:
        head = QHBoxLayout()
        head.setSpacing(10)

        col = QVBoxLayout()
        col.setSpacing(2)
        col.addWidget(Label("声骸搭配", "display", self))
        col.addWidget(Label("按角色记录 5 件声骸，校验充能/双暴硬指标与总分进度", "secondary", self))
        head.addLayout(col)
        head.addStretch(1)

        self.char_combo = ComboBox(parent=self)
        self.char_combo.setMinimumWidth(160)
        self.char_combo.currentIndexChanged.connect(lambda _i: self._reload_from_combo())
        head.addWidget(self.char_combo, 0, Qt.AlignmentFlag.AlignVCenter)

        self.template_btn = Button("模板", icon="text", variant="subtle", size="small", parent=self)
        self.template_btn.setToolTip("切换此角色关联的评分模板")
        self.template_btn.clicked.connect(self._edit_template)
        head.addWidget(self.template_btn, 0, Qt.AlignmentFlag.AlignVCenter)

        for text, icon_name, slot in (
            ("基础值", "layers", self._edit_baseline),
            ("达标线", "gear", self._edit_requirements),
            ("新增", "plus", self._add_character),
        ):
            btn = Button(text, icon=icon_name, variant="subtle", size="small", parent=self)
            btn.clicked.connect(slot)
            head.addWidget(btn, 0, Qt.AlignmentFlag.AlignVCenter)

        self.del_char_btn = Button(icon="trash", variant="subtle", size="small", parent=self)
        self.del_char_btn.setToolTip("删除当前角色")
        self.del_char_btn.clicked.connect(self._delete_character)
        head.addWidget(self.del_char_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        return head

    def _build_metrics_grid(self) -> QGridLayout:
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(12)
        for idx, (key, label, _default) in enumerate(_REQ_KEYS):
            card = _MetricCard(label, self)
            self._metrics[key] = card
            grid.addWidget(card, 0, idx)
            grid.setColumnStretch(idx, 1)
        return grid

    def _build_slots_section(self) -> QWidget:
        box = QWidget(self)
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)

        head = QHBoxLayout()
        head.addWidget(Label("已装备槽位", "section", box), 1)
        self.missing_pill = Pill("", "neutral", box)
        head.addWidget(self.missing_pill)
        lay.addLayout(head)

        for key in eb.SLOT_KEYS:
            row = _SlotRow(key, box)
            row.edit_requested.connect(self._edit_slot_manual)
            row.delete_requested.connect(self._delete_single_slot)
            self._slot_rows[key] = row
            lay.addWidget(row)
        return box

    def _build_record_bar(self) -> Card:
        card = Card(self)
        lay = QHBoxLayout(card)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(12)

        self.record_ring = ProgressRing(18, parent=card)
        self.record_ring.hide()
        lay.addWidget(self.record_ring)

        self.summary_label = Label("", "secondary", card, word_wrap=True)
        lay.addWidget(self.summary_label, 1)

        self.cancel_record_btn = Button("取消", icon="x", variant="subtle", size="small", parent=card)
        self.cancel_record_btn.clicked.connect(self._cancel_record)
        self.cancel_record_btn.hide()
        lay.addWidget(self.cancel_record_btn)

        self.record_btn = Button("记录当前声骸", icon="camera", variant="primary", parent=card)
        self.record_btn.clicked.connect(self._start_record)
        lay.addWidget(self.record_btn)
        return card

    # ---------------- 样式与通知 ----------------
    def _restyle(self) -> None:
        for metric in self._metrics.values():
            metric.restyle()

    def _toast(self, title: str, message: str, tone: str = "neutral") -> None:
        try:
            win = self.window()
            if win is not None and win.isVisible():
                show_toast(win, message, title=title, tone=tone, duration=3800)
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
            for metric in self._metrics.values():
                metric.set_data(0, 0, True)
            for row in self._slot_rows.values():
                row.set_slot(None)
            self.missing_pill.setText("暂无角色")
            self.missing_pill.set_tone("neutral")
            self.summary_label.setText("点击右上角「新增」创建角色后即可记录声骸。")
            return

        char = eb.get_character(eb.load_builds(), self._current)
        summary = eb.summarize(char)
        req = char.get("requirements") or {}
        missing = summary["missing"]

        tpl = str(char.get("template") or f"{self._current}-通用")
        short_tpl = tpl if len(tpl) <= 14 else tpl[:13] + "…"
        self.template_btn.setText(f"模板：{short_tpl}")
        self.template_btn.setToolTip(f"当前评分模板：{tpl}（点击切换）")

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

        slots = char.get("slots") or {}
        for key, row in self._slot_rows.items():
            row.set_slot(slots.get(key))

        if missing:
            self.missing_pill.setText(f"缺 {len(missing)} 件")
            self.missing_pill.set_tone("warning")
            self.summary_label.setText(
                f"待录槽位：{' / '.join(missing)} — 在游戏内打开声骸详情页后点右侧「记录当前声骸」。"
            )
        else:
            all_ok = all(c["ok"] for c in summary["checks"].values())
            self.missing_pill.setText("已毕业" if all_ok else "5 件齐全")
            self.missing_pill.set_tone("success" if all_ok else "accent")
            target_total = float(req.get("总分") or 0)
            self.summary_label.setText(f"5 件已录入，当前总分 {summary['total']:.1f} / {target_total:.0f}。")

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
        for key, label, default in _REQ_KEYS:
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

    # ---------------- 异步单次 OCR 记录 ----------------
    def _start_record(self) -> None:
        if not self._current:
            self._toast("请先选择角色", "点击右上角「新增」创建角色。", "warning")
            return
        if self._recording:
            return
        self._recording = True
        self._countdown_left = 3
        self.record_btn.setEnabled(False)
        self.cancel_record_btn.show()
        self.record_btn.setText("3 秒后识别，请切回游戏")
        if self._countdown_timer is None:
            self._countdown_timer = QTimer(self)
            self._countdown_timer.setInterval(1000)
            self._countdown_timer.timeout.connect(self._tick_record)
        self._countdown_timer.start()

    def _cancel_record(self) -> None:
        if self._countdown_timer is not None:
            self._countdown_timer.stop()
        self._recording = False
        self.record_ring.hide()
        self.cancel_record_btn.hide()
        self.record_btn.setText("记录当前声骸")
        self.record_btn.setEnabled(bool(self._current))

    def _tick_record(self) -> None:
        self._countdown_left -= 1
        if self._countdown_left > 0:
            self.record_btn.setText(f"{self._countdown_left} 秒后识别，请切回游戏")
            return
        if self._countdown_timer is not None:
            self._countdown_timer.stop()
        self.cancel_record_btn.hide()
        self.record_ring.show()
        self.record_btn.setText("正在识别…")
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
                    # 仅执行一次全屏 OCR，词条解析与评分计算全部复用同一批 boxes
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
        self.record_ring.hide()
        self.record_btn.setText("记录当前声骸")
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
