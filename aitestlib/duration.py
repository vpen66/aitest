"""等待时长的统一解析。

`sleep`/`wait` 的单位是**秒**（`wait 800` 是 800 秒，不是 800 毫秒）。把 800 当成
毫秒写进来，整批动作会一直占着页面锁直到批次超时，所以这里设上限，让手误在解析阶段
就失败，而不是白等一轮。
"""
from __future__ import annotations

import math

MAX_WAIT_SECONDS = 60.0


def parse_wait_seconds(value) -> float:
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"等待秒数需要数字，例如 0.5，收到 {value!r}") from None
    if not math.isfinite(seconds) or seconds < 0:
        raise ValueError(f"等待秒数必须是有限非负数，收到 {value!r}")
    if seconds > MAX_WAIT_SECONDS:
        raise ValueError(
            f"等待 {seconds:g}s 超过上限 {MAX_WAIT_SECONDS:g}s"
            "（sleep/wait 的单位是「秒」，800 毫秒请写 0.8；要等更久请用场景里的 wait_for）")
    return seconds
