# -*- coding: utf-8 -*-
"""通用 10s 交集抑制窗口 (static_inspection 统一告警抑制方案).

规则 (所有告警类型一致):
  - 单帧命中即告警
  - 告警后 suppress_s (默认 10s) 内, 与该告警框**有交集**的命中被抑制
  - 无交集的命中 (新位置) 立即告警; 窗口过后同位置恢复告警
"""
from __future__ import annotations


def intersects(a, b):
    """两个 xyxy 框是否有交集."""
    ix1, iy1 = max(a[0], b[0]), max(a[1], b[1])
    ix2, iy2 = min(a[2], b[2]), min(a[3], b[3])
    return ix2 > ix1 and iy2 > iy1


class WindowSuppressor:
    """按 key 维护告警框的抑制窗口."""

    def __init__(self, suppress_s: float = 10.0):
        self.suppress_s = float(suppress_s)
        self.last_alarm = {}        # key -> (ts, box)

    def check(self, key: str, box, now: float) -> bool:
        """返回 True = 应告警 (并记录窗口); False = 抑制."""
        prev = self.last_alarm.get(key)
        if (prev is not None
                and now - prev[0] < self.suppress_s
                and intersects(box, prev[1])):
            return False
        self.last_alarm[key] = (now, tuple(float(v) for v in box))
        return True

    def reset(self):
        self.last_alarm = {}
