# -*- coding: utf-8 -*-
"""火焰/烟雾告警 (v4, 2026-12-08 按用户要求: 纯 10s 冷却, 不看位置).

fire 与 smoke 均为: 单帧命中即告警; 告警后 suppress_s (10s) 内
该类型不再告警 (与位置无关). 面积/置信度门槛照旧.

兼容旧配置: fire_frames / fire_cooldown / static_* / smoke_window /
smoke_hits / smoke_cooldown / fire_suppress_s 等形参保留但已忽略.
"""
from __future__ import annotations


class FireSmokeAlarm:
    def __init__(self, fire_conf=0.65, smoke_conf=0.55,
                 fire_min_area=0.008, smoke_min_area=0.01,
                 suppress_s=10.0,
                 # ---- 旧参数兼容 (忽略) ----
                 fire_frames=None, fire_cooldown=None,
                 smoke_window=None, smoke_hits=None, smoke_cooldown=None,
                 fire_suppress_s=None,
                 static_move_thr=None, static_reset_thr=None,
                 static_lock=None, static_release=None, cand_conf=None):
        self.fire_conf = fire_conf
        self.smoke_conf = smoke_conf
        self.fire_min_area = fire_min_area
        self.smoke_min_area = smoke_min_area
        self.suppress_s = float(fire_suppress_s) if fire_suppress_s \
            else float(suppress_s)
        self._last_fire_ts = 0.0
        self._last_smoke_ts = 0.0
        self._suppressed = 0

    # ---------- 兼容旧接口 ----------
    def is_static_here(self, bbox, img_size=None):
        return False

    def _box_ratio(self, det, img_size):
        if img_size is None:
            return 1.0
        x1, y1, x2, y2 = det["bbox"]
        return ((x2 - x1) * (y2 - y1)) / (img_size[0] * img_size[1])

    # ---------- 主接口 ----------
    def update(self, dets, now, img_size=None):
        """返回事件 dict 或 None (同帧火烟都中优先报火)."""
        hit_fire, hit_smoke = None, None
        for d in dets:
            if d["name"] == "fire" and d["score"] >= self.fire_conf:
                if self._box_ratio(d, img_size) < self.fire_min_area:
                    continue
                if hit_fire is None or d["score"] > hit_fire["score"]:
                    hit_fire = d
            elif d["name"] == "smoke" and d["score"] >= self.smoke_conf:
                if self._box_ratio(d, img_size) < self.smoke_min_area:
                    continue
                if hit_smoke is None or d["score"] > hit_smoke["score"]:
                    hit_smoke = d

        # ---- fire: 单帧触发 + 纯 10s 冷却 (不看位置) ----
        if hit_fire is not None:
            if now - self._last_fire_ts >= self.suppress_s:
                self._last_fire_ts = now
                self._suppressed = 0
                return {"type": "fire", "level": "L3", "det": hit_fire}
            self._suppressed += 1
            return None

        # ---- smoke: 单帧触发 + 纯 10s 冷却 ----
        if hit_smoke is not None:
            if now - self._last_smoke_ts >= self.suppress_s:
                self._last_smoke_ts = now
                return {"type": "smoke", "level": "L1", "det": hit_smoke}
            self._suppressed += 1
        return None

    def status(self, now):
        if now - self._last_fire_ts < 2.0 and self._last_fire_ts > 0:
            return "FIRE ALARM!"
        if self._last_fire_ts > 0 and \
                now - self._last_fire_ts < self.suppress_s:
            return "fire muted %ds (supp=%d)" % (
                self.suppress_s - (now - self._last_fire_ts),
                self._suppressed)
        if now - self._last_smoke_ts < 2.0 and self._last_smoke_ts > 0:
            return "SMOKE ALARM!"
        return "idle"

    def reset(self):
        self._last_fire_ts = 0.0
        self._last_smoke_ts = 0.0
        self._suppressed = 0
