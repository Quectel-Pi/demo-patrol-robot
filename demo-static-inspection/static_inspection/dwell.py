# -*- coding: utf-8 -*-
"""人员告警 (v3, 2026-12-08 按用户要求: 纯 10s 冷却, 不看位置).

规则:
  - 出现即报 "发现人员" (type=person); 离场超过 absent_after_s 后再现 = 新发现
  - 持续在场: 每 suppress_s (10s) 报一条 "逗留" (type=dwell), 不带时长,
    与位置无关 (发现时开冷却计时, 之后每满 10s 出一条)

zone (布防区域) 保留: 区域内的人员才参与告警 (空 = 全画面).
"""
from __future__ import annotations

import time

import numpy as np


def point_in_polygon(x, y, poly):
    """射线法: 点 (x,y) 是否在多边形 poly (N,2) 内."""
    n = len(poly)
    inside = False
    j = n - 1
    for i in range(n):
        xi, yi = float(poly[i][0]), float(poly[i][1])
        xj, yj = float(poly[j][0]), float(poly[j][1])
        if (yi > y) != (yj > y):
            x_cross = xi + (y - yi) * (xj - xi) / (yj - yi)
            if x < x_cross:
                inside = not inside
        j = i
    return inside


class DwellDetector:
    def __init__(self, zone_norm=None, suppress_s=10.0, absent_after_s=2.0,
                 # ---- 旧参数兼容 (忽略) ----
                 hold_seconds=None, cooldown_s=None,
                 iou_thr=None, track_timeout=None):
        self.zone_norm = (np.array(zone_norm, dtype=np.float32)
                          if zone_norm else None)
        self.suppress_s = float(suppress_s)
        self.absent_after = float(absent_after_s)
        self._present = False
        self._present_since = None
        self._last_hit_ts = 0.0
        self._last_dwell_ts = 0.0        # 上次逗留告警时间 (纯冷却)
        self.persons = 0
        self._cache_key = None
        self._zone_px = None

    # ---------- zone ----------
    def zone_pixel(self, w, h):
        if self.zone_norm is None:
            return None
        if self._cache_key != (w, h):
            self._zone_px = (self.zone_norm * [w, h]).astype(np.float32)
            self._cache_key = (w, h)
        return self._zone_px

    def in_zone(self, cx, cy, w, h):
        if self.zone_norm is None:
            return True
        zp = self.zone_pixel(w, h)
        return point_in_polygon(cx, cy, zp)

    # ---------- 主接口 ----------
    def update(self, dets, img_w, img_h, now=None):
        """dets: YoloRuntime 输出. 返回事件 dict (type=person|dwell) 或 None."""
        now = now if now is not None else time.time()
        in_zone_dets = []
        for d in dets:
            x1, y1, x2, y2 = d["bbox"]
            if self.in_zone((x1 + x2) / 2.0, (y1 + y2) / 2.0,
                            img_w, img_h):
                in_zone_dets.append(d)
        self.persons = len(in_zone_dets)

        if not in_zone_dets:
            if self._present and now - self._last_hit_ts > self.absent_after:
                self._present = False          # 离场确认
                self._present_since = None
            return None
        self._last_hit_ts = now
        best = max(in_zone_dets, key=lambda d: d.get("score", 0.0))

        # 刚出现 -> "发现人员" (同时开逗留冷却计时)
        if not self._present:
            self._present = True
            self._present_since = now
            self._last_dwell_ts = now          # 发现即计时, 10s 后第一条逗留
            return {"type": "person", "bbox": best["bbox"],
                    "score": best.get("score", 0.0), "ts": now}

        # 在场 -> 纯 10s 冷却, 每满一条 "逗留" (不看位置)
        if now - self._last_dwell_ts >= self.suppress_s:
            self._last_dwell_ts = now
            return {"type": "dwell", "bbox": best["bbox"],
                    "score": best.get("score", 0.0), "ts": now}
        return None

    def status(self, now=None):
        now = now if now is not None else time.time()
        if self._present and self._present_since is not None:
            return "persons=%d in %.0fs" % (self.persons,
                                            now - self._present_since), \
                False, now - self._present_since
        return "idle", False, 0.0

    def reset(self):
        self._present = False
        self._present_since = None
        self._last_dwell_ts = 0.0
