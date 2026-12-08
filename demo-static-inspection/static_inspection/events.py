# -*- coding: utf-8 -*-
"""事件与巡检报告存储 (patrol_robot).

- records/events.jsonl   : 全部巡检事件 (append-only)
- records/snaps/*.jpg    : 事件抓拍
- records/patrols.jsonl  : 巡检回合 (session) 报告
"""
from __future__ import annotations

import json
import os
import threading
import time
from collections import deque


class EventStore:
    def __init__(self, records_dir, keep_events=500, keep_snapshots=200):
        self.dir = records_dir
        self.snap_dir = os.path.join(records_dir, "snaps")
        os.makedirs(self.snap_dir, exist_ok=True)
        self.events_path = os.path.join(records_dir, "events.jsonl")
        self.patrols_path = os.path.join(records_dir, "patrols.jsonl")
        self.keep_events = int(keep_events)
        self.keep_snapshots = int(keep_snapshots)
        self._lock = threading.Lock()
        self._recent = deque(maxlen=200)      # 内存副本给 dashboard

    # ---------------- events ----------------
    def add_event(self, etype, level, message, bbox=None, score=None,
                  snapshot=None, patrol_id=None, extra=None):
        rec = {
            "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
            "epoch": time.time(),
            "type": etype,                   # dwell/fire/smoke/garbage/danger/info
            "level": level,                  # L1/L3/info
            "message": message,
            "patrol_id": patrol_id,
        }
        if bbox:
            rec["bbox"] = [round(float(v), 1) for v in bbox]
        if score is not None:
            rec["score"] = round(float(score), 2)
        if snapshot:
            rec["snapshot"] = snapshot
        if extra:
            rec.update(extra)
        with self._lock:
            with open(self.events_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            self._recent.append(rec)
        self._trim_snapshots()
        return rec

    def save_snapshot(self, frame_jpeg_bytes, prefix):
        name = "snap_%s_%s.jpg" % (
            prefix, time.strftime("%Y%m%d_%H%M%S"))
        path = os.path.join(self.snap_dir, name)
        try:
            with open(path, "wb") as f:
                f.write(frame_jpeg_bytes)
            return os.path.relpath(path, self.dir).replace("\\", "/")
        except OSError:
            return None

    def _trim_snapshots(self):
        """只保留最近 keep_snapshots 张 (按修改时间, 不能按文件名序:
        snap_dwell 字母序在 fire/person 前面, 按名删会把新抓拍先删掉)."""
        try:
            snaps = [fn for fn in os.listdir(self.snap_dir)
                     if fn.startswith("snap_") and fn.endswith(".jpg")]
            excess = len(snaps) - self.keep_snapshots
            if excess <= 0:
                return
            snaps.sort(key=lambda fn: os.path.getmtime(
                os.path.join(self.snap_dir, fn)))
            for fn in snaps[:excess]:
                os.remove(os.path.join(self.snap_dir, fn))
        except OSError:
            pass

    def recent_events(self, limit=100, etype=None):
        with self._lock:
            items = list(self._recent)
        if etype:
            items = [e for e in items if e.get("type") == etype]
        items.reverse()
        return items[:limit]

    # ---------------- patrol rounds ----------------
    def start_patrol(self, trigger):
        pid = time.strftime("%Y%m%d_%H%M%S")
        rec = {"id": pid, "trigger": trigger,           # manual/schedule
               "started": time.strftime("%Y-%m-%d %H:%M:%S"),
               "start_epoch": time.time(), "events": 0,
               "end": None, "end_epoch": None, "note": None}
        return rec

    def finish_patrol(self, rec, note=None, event_count=0):
        rec["end"] = time.strftime("%Y-%m-%d %H:%M:%S")
        rec["end_epoch"] = time.time()
        rec["duration_s"] = round(rec["end_epoch"] - rec["start_epoch"], 1)
        rec["events"] = int(event_count)
        rec["note"] = note
        with self._lock:
            with open(self.patrols_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        return rec

    def recent_patrols(self, limit=30):
        out = []
        try:
            with open(self.patrols_path, encoding="utf-8") as f:
                lines = f.readlines()
        except OSError:
            return out
        for line in lines[-limit:]:
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
        out.reverse()
        return out
