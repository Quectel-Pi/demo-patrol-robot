# -*- coding: utf-8 -*-
"""垃圾/危险物品告警 (v2, 2026-12-08): 统一 10s 交集抑制方案.

单帧命中即告警; 每个类别独立窗口 (garbage:bottle / danger:knife ...),
告警框 10s 内有交集的同类命中被抑制, 新位置立即告警.

专用垃圾模型接入: config detection.garbage_model (model + names + layout).
"""
from __future__ import annotations

import time



class GarbageDangerDetector:
    GARBAGE_PROXY = {"bottle", "cup", "wine glass", "bowl",
                     "backpack", "handbag", "suitcase"}
    DANGER_PROXY = {"knife", "scissors"}

    def __init__(self, garbage_classes=None, danger_classes=None,
                 suppress_s=10.0, min_area=0.0015,
                 # ---- 旧参数兼容 (忽略) ----
                 garbage_frames=None, danger_frames=None,
                 garbage_cooldown_s=None, danger_cooldown_s=None):
        self.garbage_classes = set(garbage_classes) if garbage_classes \
            else set(self.GARBAGE_PROXY)
        self.danger_classes = set(danger_classes) if danger_classes \
            else set(self.DANGER_PROXY)
        self.min_area = float(min_area)
        self.suppress_s = float(suppress_s)
        self._last_alarm = {}          # kind -> 上次告警时间 (纯冷却, 不看位置)
        self._frame_wh = None
        self.last_dets = []        # 最近一帧的垃圾/危险目标 (画框用)

    def set_frame_size(self, w, h):
        self._frame_wh = (w, h)

    def _area_ok(self, bbox):
        if self._frame_wh is None or self.min_area <= 0:
            return True
        w, h = self._frame_wh
        x1, y1, x2, y2 = bbox
        return ((x2 - x1) * (y2 - y1)) / float(w * h) >= self.min_area

    def update(self, dets, now=None, garbage_dets=None):
        """dets: 通用模型(通常 COCO)输出; garbage_dets: 专用垃圾模型输出(可选).

        统一 10s 方案 (纯冷却, 每类每 10s 最多 1 条):
          - 每个类型(garbage/danger)每周期最多告警 1 条, 取分数最高的目标
          - 告警后 suppress_s 内该类型不再告警 (不看位置:
            多目标"最高分"会来回跳, 交集窗口防不住抖动)

        返回事件列表: [{'type': 'garbage'|'danger', 'name': 类名, 'det': det, 'ts':..}]
        """
        now = now if now is not None else time.time()
        kept = []
        best = {}                     # kind -> 分数最高的 det
        for d in list(dets or []) + list(garbage_dets or []):
            name = d.get("name", "")
            kind = None
            if name in self.garbage_classes:
                kind = "garbage"
            elif name in self.danger_classes:
                kind = "danger"
            if kind is None:
                continue
            if not self._area_ok(d["bbox"]):
                continue
            kept.append(d)
            cur = best.get(kind)
            if cur is None or d.get("score", 0.0) > cur.get("score", 0.0):
                best[kind] = d
        self.last_dets = kept

        events = []
        for kind, d in best.items():
            if now - self._last_alarm.get(kind, 0.0) >= self.suppress_s:
                self._last_alarm[kind] = now
                events.append({"type": kind, "name": d["name"],
                               "det": d, "ts": now})
        return events

    def reset(self):
        self._last_alarm = {}
        self.last_dets = []

