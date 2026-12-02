# -*- coding: utf-8 -*-
"""
log_noise.py — 压掉第三方插件/覆盖层的重复日志

问题：
    echo-score 插件在游戏窗口不可见时会每 0.5 秒打一条
        win32_gdi:Win32 overlay boxes enabled=False, source_visible=False, hwnd=...
    一局下来几千行，日志文件几十 MB，日志页卡死。

原理（看了 ok/util/logger.py 才知道）：
    ok-script 的所有日志最终都打到同一个 stdlib logger —— logging.getLogger("ok")，
    业务名（win32_gdi 等）只是拼在消息前面的字符串。
    所以过滤器要挂在 "ok" 这个 logger 上，而不是 root，也不是各业务 logger。

做法：
    同一个来源 + 同一句话，120 秒内只记一次，并附"已省略 N 条"。
"""
from __future__ import annotations

import logging
import time

__all__ = ["install"]

WINDOW = 120.0
_MARKERS = ("overlay",)


class _Dedupe(logging.Filter):
    def __init__(self, window: float = WINDOW):
        super().__init__()
        self.window = window
        self._last: dict[str, float] = {}
        self._suppressed: dict[str, int] = {}

    def filter(self, record: logging.LogRecord) -> bool:  # noqa: A003
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001
            return True
        lowered = message.lower()
        if not any(marker in lowered for marker in _MARKERS):
            return True

        now = time.time()
        last = self._last.get(message)
        if last is not None and now - last < self.window:
            self._suppressed[message] = self._suppressed.get(message, 0) + 1
            return False

        self._last[message] = now
        skipped = self._suppressed.pop(message, 0)
        if skipped:
            record.msg = f"{message}（同类日志已省略 {skipped} 条）"
            record.args = ()
        return True


def install() -> bool:
    filt = _Dedupe()
    attached = 0

    # ok-script 的日志入口
    for name in ("ok", ""):
        logger = logging.getLogger(name)
        if not any(isinstance(f, _Dedupe) for f in logger.filters):
            logger.addFilter(filt)
            attached += 1
        for handler in list(logger.handlers):
            if not any(isinstance(f, _Dedupe) for f in handler.filters):
                handler.addFilter(filt)
                attached += 1

    return attached > 0
