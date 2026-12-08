# -*- coding: utf-8 -*-
"""InspectionApp: 固定相机静态巡检 (static_inspection).

采集线程持相机 -> 检测 (person每帧核0 / fire每2帧核1 / COCO每3帧auto)
-> 事件 (逗留/火焰/烟雾/垃圾/危险物品) -> 抓拍存证 -> 标注流 -> Web (8091).
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time

import cv2
import numpy as np

from .capture import find_camera, open_camera
from .dwell import DwellDetector
from .events import EventStore
from .fire_alarm import FireSmokeAlarm
from .garbage import GarbageDangerDetector
from .vision import YoloRuntime, load_coco_names

log = logging.getLogger("inspection.app")

EVENT_TEXT = {
    "person": {"en": "Person detected", "zh": "发现人员"},
    "dwell": {"en": "Person lingering", "zh": "人员逗留"},
    "fire": {"en": "Fire detected (confidence {score:.2f})", "zh": "检测到明火 (置信度 {score:.2f})"},
    "smoke": {"en": "Smoke detected", "zh": "检测到烟雾"},
    "garbage": {"en": "Suspected garbage/litter: {name}", "zh": "疑似垃圾/杂物: {name}"},
    "danger": {"en": "Dangerous object: {name}", "zh": "危险物品: {name}"},
}

EVENT_LEVEL = {
    "person": "L1", "dwell": "L3", "fire": "L3", "smoke": "L1",
    "garbage": "L1", "danger": "L3",
}

TYPE_COLOR = {
    "person": (0, 220, 0), "fire": (0, 0, 255), "smoke": (0, 140, 255),
    "garbage": (0, 200, 255), "danger": (0, 0, 255),
}


class InspectionApp:
    def __init__(self, config_path):
        with open(config_path, encoding="utf-8") as f:
            self.cfg = json.load(f)
        cfg_dir = os.path.dirname(os.path.abspath(config_path))
        # 项目根 = 配置文件所在目录; 若配置放在 config/ 子目录则取其上级
        self.root = (os.path.dirname(cfg_dir)
                     if os.path.basename(cfg_dir) == "config" else cfg_dir)
        self.stop_event = threading.Event()
        self.frame_gate = threading.Event()

        self.lang = self.cfg.get("web", {}).get("language", "zh")
        c = self.cfg.get("camera", {})
        self.cam_dev = c.get("device", "")          # 空=自动
        self.cam_size = (int(c.get("width", 1280)), int(c.get("height", 720)))
        self.cam_fps = int(c.get("fps", 30))
        self.cam_flip = bool(c.get("flip_horizontal", False))   # MIPI 模组镜像时开

        records_dir = os.path.join(
            self.root, self.cfg.get("records", {}).get("dir", "records"))
        self.store = EventStore(
            records_dir,
            keep_snapshots=self.cfg.get("records", {}).get("keep_snapshots", 200))

        det = self.cfg.get("detection", {})
        self.det_enabled = bool(det.get("enabled", True))
        self.cadence_s = float(det.get("cadence_s", 1.0))   # 每 1s 取一帧识别
        self.overlay = bool(self.cfg.get("display", {}).get("overlay", True))
        self.detectors = {}
        self._frame_lock = threading.Lock()
        self._latest_annotated = None
        self._frame_count = 0
        self._fps_stamps = []        # (仅 /api/status 保留 fps 字段, 画面不显示)
        self._last_detect_ts = 0.0  # 上次检测时刻 (节拍)
        self._draw_person = []      # 缓存的检测框 (供每帧画框)
        self._draw_fire = []
        self.status = {
            "camera": "starting", "fps": 0.0, "frame_w": None, "frame_h": None,
            "person": "-", "fire": "-", "objects": "-", "dwell_text": "idle",
            "fire_text": "idle", "load_error": "", "models": {},
        }
        self._load_detectors()

    # ---------------- detectors ----------------
    def _abs(self, path):
        """相对路径按项目根解析."""
        return path if os.path.isabs(path) else os.path.join(self.root, path)

    def _load_detectors(self):
        det = self.cfg.get("detection", {})
        try:
            pc = det.get("person", {})
            self.person_rt = YoloRuntime(
                self._abs(pc.get("model", "models/yolo_pose.rknn")),
                names=["person"],
                input_size=tuple(pc.get("input_size", [640, 640])),
                conf_threshold=pc.get("conf_threshold", 0.35),
                nms_threshold=pc.get("nms_threshold", 0.45),
                core_mask=pc.get("npu_core", 1), layout="pose")
            self.person_rt.warmup()

            dw = det.get("dwell", {})
            self.dwell = DwellDetector(
                zone_norm=dw.get("zone") or None,
                suppress_s=det.get("suppress_s", 10.0),
                absent_after_s=dw.get("absent_after_s", 1.0))

            fc = det.get("fire", {})
            self.fire_rt = YoloRuntime(
                self._abs(fc.get("model", "models/dfire_yolov5s.rknn")),
                names=fc.get("names", ["smoke", "fire"]),
                input_size=tuple(fc.get("input_size", [640, 640])),
                conf_threshold=fc.get("conf_threshold", 0.50),
                nms_threshold=fc.get("nms_threshold", 0.45),
                core_mask=fc.get("npu_core", 2), layout=fc.get("layout", "v5"))
            self.fire_alarm = FireSmokeAlarm(
                fire_conf=fc.get("fire_conf", 0.65),
                smoke_conf=fc.get("smoke_conf", 0.55),
                fire_min_area=fc.get("fire_min_area", 0.008),
                smoke_min_area=fc.get("smoke_min_area", 0.01),
                suppress_s=det.get("suppress_s", 10.0))
            self.fire_rt.warmup()

            oc = det.get("objects", {})
            names_path = self._abs(oc.get("names_file",
                                         "models/coco_80_labels_list.txt"))
            obj_names = (list(oc["names"]) if oc.get("names")
                         else load_coco_names(names_path))
            self.obj_rt = YoloRuntime(
                self._abs(oc.get("model", "models/yolov5s-640-640.rknn")),
                names=obj_names,
                input_size=tuple(oc.get("input_size", [640, 640])),
                conf_threshold=oc.get("conf_threshold", 0.45),
                nms_threshold=oc.get("nms_threshold", 0.45),
                core_mask=oc.get("npu_core", 0),
                layout=oc.get("layout", "v5"))
            self.obj_rt.warmup()

            self.garbage_rt = None
            gd = det.get("garbage", {})
            gm = det.get("garbage_model", {})
            if gm.get("model"):
                self.garbage_rt = YoloRuntime(
                    self._abs(gm["model"]),
                    names=gm.get("names", ["garbage"]),
                    input_size=tuple(gm.get("input_size", [640, 640])),
                    conf_threshold=gm.get("conf_threshold", 0.45),
                    nms_threshold=gm.get("nms_threshold", 0.45),
                    core_mask=gm.get("npu_core", 0),
                    layout=gm.get("layout", "v8"))
                self.garbage_rt.warmup()

            self.garbage_det = GarbageDangerDetector(
                garbage_classes=gd.get("classes"),
                danger_classes=gd.get("danger_classes"),
                suppress_s=det.get("suppress_s", 10.0),
                min_area=gd.get("min_area", 0.0015))

            self.status["models"] = {
                "person": True, "fire": True, "objects": True,
                "garbage_dedicated": self.garbage_rt is not None}
        except Exception as exc:
            self.status["load_error"] = str(exc)
            self.det_enabled = False
            log.warning("detector init failed (%s): video pass-through only", exc)

    # ---------------- capture + detect loop ----------------
    def run(self):
        threading.Thread(target=self._loop, daemon=True,
                         name="insp-loop").start()
        from .webapp import DashboardServer
        web = self.cfg.get("web", {})
        server = DashboardServer(
            self, web.get("host", "0.0.0.0"), int(web.get("port", 8091)))
        log.info("static inspection console: http://0.0.0.0:%d/",
                 int(web.get("port", 8091)))
        try:
            server.serve_forever()
        finally:
            self.stop_event.set()
            server.close()

    def _loop(self):
        # 摄像头打开带重试 (开机时 USB 设备可能比服务晚就绪)
        cap = None
        dev = None
        while not self.stop_event.is_set():
            dev = self.cam_dev
            if not dev:
                dev = find_camera(size=self.cam_size)
            if dev:
                cap = open_camera(dev, self.cam_size[0], self.cam_size[1],
                                  fps=self.cam_fps)
                if cap.isOpened():
                    # 真正读一帧确认可用
                    ret, frame = cap.read()
                    if ret and frame is not None:
                        break
                cap.release()
                cap = None
            self.status["camera"] = "waiting for camera..."
            log.warning("camera not ready (%s), retry in 3s", dev or "none found")
            self.stop_event.wait(3.0)
        if cap is None:
            self.status["camera"] = "stopped"
            return
        self.status["camera"] = dev
        log.info("camera: %s @ %dx%d", dev, *self.cam_size)
        fail = 0
        while not self.stop_event.is_set():
            ret, frame = cap.read()
            if not ret or frame is None:
                fail += 1
                if fail > 60:
                    cap.release()
                    cap = open_camera(dev, self.cam_size[0], self.cam_size[1],
                                      fps=self.cam_fps)
                    fail = 0
                self.stop_event.wait(0.05)
                continue
            fail = 0
            if self.cam_flip:
                frame = cv2.flip(frame, 1)          # 修正水平镜像
            self._process(frame)
            self._update_fps(time.time())
            self.frame_gate.set()
        cap.release()

    def _update_fps(self, now):
        """3 秒滑动窗口平均帧率 (平滑显示, 不随单帧负载抖动)."""
        FPS_WINDOW_S = 3.0
        self._fps_stamps.append(now)
        cut = now - FPS_WINDOW_S
        drop = 0
        for ts in self._fps_stamps:
            if ts >= cut:
                break
            drop += 1
        if drop:
            del self._fps_stamps[:drop]
        span = now - self._fps_stamps[0]
        self.status["fps"] = round(
            (len(self._fps_stamps) - 1) / span, 1) if span > 0.5 else 0.0

    def _process(self, frame):
        h, w = frame.shape[:2]
        self.status["frame_w"], self.status["frame_h"] = w, h
        self._frame_count += 1
        now = time.time()

        # ---- 检测节拍: 每 cadence_s (默认1s) 取一帧识别, 结果缓存给后续帧画框 ----
        if self.det_enabled and now - self._last_detect_ts >= self.cadence_s:
            self._last_detect_ts = now
            self._detect_once(frame, w, h, now)

        annotated = self._draw(frame, w, h)
        ok, jpeg = cv2.imencode(".jpg", annotated,
                                [cv2.IMWRITE_JPEG_QUALITY, 82])
        if ok:
            with self._frame_lock:
                self._latest_annotated = jpeg.tobytes()

    def _detect_once(self, frame, w, h, now):
        """跑一遍全部检测器 + 告警逻辑, 检测框缓存到 _draw_*."""
        try:
            dets_person, ms = self.person_rt.infer(frame)
            self.status["person"] = "%.0fms/%d" % (ms, len(dets_person))
            dets_fire, ms = self.fire_rt.infer(frame)
            self.status["fire"] = "%.0fms/%d" % (ms, len(dets_fire))
            dets_obj, ms = self.obj_rt.infer(frame)
            self.status["objects"] = "%.0fms/%d" % (ms, len(dets_obj))
        except Exception as exc:
            log.exception("detector error: %s", exc)
            self.det_enabled = False
            self.status["load_error"] = str(exc)
            return

        self._draw_person = dets_person
        self._draw_fire = dets_fire

        # ---- 告警逻辑 (统一 10s 交集抑制) ----
        if self.dwell is not None:
            ev = self.dwell.update(dets_person, w, h, now=now)
            txt, _, _ = self.dwell.status(now=now)
            self.status["dwell_text"] = txt
            if ev:
                self._emit(ev["type"], EVENT_LEVEL[ev["type"]],
                           EVENT_TEXT[ev["type"]][self.lang],
                           ev["bbox"], ev.get("score"), frame)
        if self.fire_alarm is not None:
            fsev = self.fire_alarm.update(dets_fire, now, img_size=(w, h))
            self.status["fire_text"] = self.fire_alarm.status(now)
            if fsev:
                d = fsev.get("det") or {}
                self._emit(fsev["type"], fsev.get("level", "L3"),
                           EVENT_TEXT[fsev["type"]][self.lang].format(
                               score=d.get("score", 0.0)),
                           d.get("bbox"), d.get("score"), frame)
        if self.garbage_det is not None:
            self.garbage_det.set_frame_size(w, h)
            garbage_dets = []
            if self.garbage_rt is not None:
                garbage_dets, _ = self.garbage_rt.infer(frame)
            for gev in self.garbage_det.update(dets_obj, now=now,
                                               garbage_dets=garbage_dets):
                d = gev.get("det") or {}
                self._emit(gev["type"], EVENT_LEVEL[gev["type"]],
                           EVENT_TEXT[gev["type"]][self.lang].format(
                               name=d.get("name", gev["name"])),
                           d.get("bbox"), d.get("score"), frame,
                           extra={"object": d.get("name", gev["name"])})

    def _emit(self, etype, level, message, bbox, score, frame, extra=None):
        snap = None
        if frame is not None:
            # 抓拍存"带检测框+状态栏"的画面 (复用 overlay 绘制)
            h_, w_ = frame.shape[:2]
            snap_frame = self._draw(frame.copy(), w_, h_)
            ok, buf = cv2.imencode(".jpg", snap_frame,
                                   [cv2.IMWRITE_JPEG_QUALITY, 85])
            if ok:
                snap = self.store.save_snapshot(buf.tobytes(), etype)
        self.store.add_event(etype, level, message, bbox=bbox, score=score,
                             snapshot=snap, extra=extra)
        log.info("event: [%s] %s", etype, message)

    # ---------------- overlay ----------------
    def _draw(self, frame, w, h):
        """用最近一次检测(_draw_*)的缓存结果在当前帧画框 (不叠加状态文字)."""
        if self.overlay and self.det_enabled:
            if self.dwell is not None and self.dwell.zone_norm is not None:
                zp = self.dwell.zone_pixel(w, h).astype(int)
                cv2.polylines(frame, [zp.reshape(-1, 1, 2)], True,
                              (0, 220, 220), 2)
            for d in self._draw_person:
                self._box(frame, d["bbox"], TYPE_COLOR["person"],
                          "person %.2f" % d.get("score", 0.0))
            for d in self._draw_fire:
                col = (0, 0, 255) if d["name"] == "fire" else (0, 140, 255)
                self._box(frame, d["bbox"], col,
                          "%s %.2f" % (d["name"], d.get("score", 0.0)))
            if self.garbage_det is not None:
                for d in self.garbage_det.last_dets:
                    is_danger = d["name"] in self.garbage_det.danger_classes
                    self._box(frame, d["bbox"],
                              TYPE_COLOR["danger" if is_danger
                                         else "garbage"],
                              "%s %.2f" % (d["name"], d.get("score", 0.0)))
        return frame

    @staticmethod
    def _box(frame, bbox, color, label):
        x1, y1, x2, y2 = map(int, bbox)
        cv2.rectangle(frame, (x1, y1), (x2, y2), color, 2)
        cv2.putText(frame, label, (x1, max(0, y1 - 6)),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.55, color, 2)

    # ---------------- accessors ----------------
    def annotated_jpeg(self):
        with self._frame_lock:
            return self._latest_annotated

    def get_status(self):
        return {
            "time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "camera": self.status["camera"],
            "resolution": [self.status["frame_w"], self.status["frame_h"]],
            "fps": self.status["fps"],
            "detection": {
                "enabled": self.det_enabled,
                "load_error": self.status["load_error"],
                "models": self.status["models"],
                "person": self.status["person"],
                "fire": self.status["fire"],
                "objects": self.status["objects"],
                "dwell_text": self.status.get("dwell_text", "idle"),
                "fire_text": self.status.get("fire_text", "idle"),
            },
            "zone": (self.dwell.zone_norm.tolist()
                     if self.dwell is not None and
                     self.dwell.zone_norm is not None else []),
            "records_dir": self.store.dir,
        }

    # ---------------- thresholds (web 可配) ----------------
    def get_thresholds(self):
        det = self.cfg.get("detection", {})
        return {
            "suppress_s": det.get("suppress_s", 10.0),
            "cadence_s": det.get("cadence_s", 0.5),
            "person_conf": det.get("person", {}).get("conf_threshold", 0.35),
            "fire_conf": det.get("fire", {}).get("fire_conf", 0.65),
            "fire_min_area_pct": round(
                det.get("fire", {}).get("fire_min_area", 0.008) * 100, 2),
            "smoke_conf": det.get("fire", {}).get("smoke_conf", 0.55),
            "objects_conf": det.get("objects", {}).get(
                "conf_threshold", 0.25),
            "garbage_min_area_pct": round(
                det.get("garbage", {}).get("min_area", 0.0015) * 100, 2),
        }

    def set_thresholds(self, t):
        """web 设置阈值: 校验范围 -> 热更新运行对象 -> 持久化到配置."""
        if not isinstance(t, dict):
            raise ValueError("body must be object")

        def num(key, lo, hi, default):
            try:
                v = float(t.get(key, default))
            except (TypeError, ValueError):
                v = default
            return max(lo, min(hi, v))

        suppress_s = num("suppress_s", 1.0, 600.0, 10.0)
        cadence_s = num("cadence_s", 0.1, 5.0, 0.5)
        person_conf = num("person_conf", 0.05, 0.95, 0.35)
        fire_conf = num("fire_conf", 0.05, 0.95, 0.65)
        fire_min_area = num("fire_min_area_pct", 0.0, 20.0, 0.8) / 100.0
        smoke_conf = num("smoke_conf", 0.05, 0.95, 0.55)
        objects_conf = num("objects_conf", 0.05, 0.90, 0.25)
        garbage_min_area = num("garbage_min_area_pct", 0.0, 10.0, 0.15) / 100.0

        det = self.cfg.setdefault("detection", {})
        det["suppress_s"] = suppress_s
        det["cadence_s"] = cadence_s
        det.setdefault("person", {})["conf_threshold"] = person_conf
        fc = det.setdefault("fire", {})
        fc["fire_conf"] = fire_conf
        fc["fire_min_area"] = fire_min_area
        fc["smoke_conf"] = smoke_conf
        det.setdefault("objects", {})["conf_threshold"] = objects_conf
        det.setdefault("garbage", {})["min_area"] = garbage_min_area

        # ---- 热生效 (无需重启) ----
        self.cadence_s = cadence_s
        if self.dwell is not None:
            self.dwell.suppress_s = suppress_s
        if self.fire_alarm is not None:
            self.fire_alarm.suppress_s = suppress_s
            self.fire_alarm.fire_conf = fire_conf
            self.fire_alarm.fire_min_area = fire_min_area
            self.fire_alarm.smoke_conf = smoke_conf
        if self.garbage_det is not None:
            self.garbage_det.suppress_s = suppress_s
            self.garbage_det.min_area = garbage_min_area
        if self.person_rt is not None:
            self.person_rt.conf_thr = person_conf
        if self.obj_rt is not None:
            self.obj_rt.conf_thr = objects_conf

        self._persist({"detection": det})
        return self.get_thresholds()

    def set_detection(self, enabled=None, overlay=None):
        if enabled is not None:
            self.det_enabled = bool(enabled)
            if not self.det_enabled:
                # 关闭检测: 立即清掉缓存框与状态文字 (双保险: _draw 也不画)
                self._draw_person = []
                self._draw_fire = []
                if self.garbage_det is not None:
                    self.garbage_det.last_dets = []
                if self.dwell is not None:
                    self.dwell.reset()
                self.status["person"] = "-"
                self.status["fire"] = "-"
                self.status["objects"] = "-"
                self.status["dwell_text"] = "off"
                self.status["fire_text"] = "off"
            # 开关状态持久化: 服务重启后保持用户选择
            self.cfg.setdefault("detection", {})["enabled"] = self.det_enabled
            self._persist({"detection": self.cfg["detection"]})
        if overlay is not None:
            self.overlay = bool(overlay)
        return {"enabled": self.det_enabled, "overlay": self.overlay}

    def set_zone(self, zone):
        """更新布防区域 (归一化多边形, 空=全画面) 并持久化到配置."""
        dw_cfg = self.cfg.setdefault("detection", {}).setdefault("dwell", {})
        dw_cfg["zone"] = zone or []
        det = self.cfg.get("detection", {})
        self.dwell = DwellDetector(
            zone_norm=zone or None,
            suppress_s=det.get("suppress_s", 10.0),
            absent_after_s=dw_cfg.get("absent_after_s", 1.0))
        self._persist({"detection": self.cfg["detection"]})
        return self.dwell

    def _persist(self, patch):
        try:
            with open(self._config_path, "w", encoding="utf-8") as f:
                json.dump(self.cfg, f, ensure_ascii=False, indent=2)
        except (OSError, TypeError, ValueError):
            log.exception("persist config failed")
