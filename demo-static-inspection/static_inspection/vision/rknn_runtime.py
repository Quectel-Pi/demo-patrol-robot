# -*- coding: utf-8 -*-
"""YOLO 推理运行时 (rknnlite NPU / OpenCV DNN CPU 双通道)

Adapted from demo-security-equipment (Apache-2.0) pose_detector.py /
fire_smoke.py; unified into one module that supports:
- runtimes : .rknn -> rknnlite (RK3576 NPU),  .onnx -> OpenCV DNN (x86 debug)
- layouts : "v8"  ultralytics (C=4+nc, N) decoded center xywh + logits
            "v5" yolov5      (N, 5+nc) cx,cy,w,h,obj,cls...
            "pose" single-class pose model (C=56 or 116 airockchip), bbox only
"""
from __future__ import annotations

import os
import time

import cv2
import numpy as np


def _sigmoid(x):
    return 1.0 / (1.0 + np.exp(-x))


def _softmax(x, axis=-1):
    e = np.exp(x - np.max(x, axis=axis, keepdims=True))
    return e / np.sum(e, axis=axis, keepdims=True)


class Letterbox:
    """等比缩放 + 填充, 记录反变换参数."""

    def __init__(self, new_w, new_h):
        self.new_w, self.new_h = new_w, new_h

    def __call__(self, img):
        h, w = img.shape[:2]
        scale = min(self.new_w / w, self.new_h / h)
        nw, nh = int(round(w * scale)), int(round(h * scale))
        resized = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_LINEAR)
        canvas = np.full((self.new_h, self.new_w, 3), 114, dtype=np.uint8)
        self.dx = (self.new_w - nw) // 2
        self.dy = (self.new_h - nh) // 2
        self.scale = scale
        canvas[self.dy:self.dy + nh, self.dx:self.dx + nw] = resized
        return canvas

    def back(self, pts):
        """输入尺度 -> 原图坐标, pts: (..., 2)"""
        pts = pts.copy()
        pts[..., 0] = (pts[..., 0] - self.dx) / self.scale
        pts[..., 1] = (pts[..., 1] - self.dy) / self.scale
        return pts


def nms(boxes, scores, thr):
    """boxes: (N,4) xyxy"""
    x1, y1, x2, y2 = boxes[:, 0], boxes[:, 1], boxes[:, 2], boxes[:, 3]
    areas = (x2 - x1) * (y2 - y1)
    order = scores.argsort()[::-1]
    keep = []
    while order.size > 0:
        i = order[0]
        keep.append(i)
        xx1 = np.maximum(x1[i], x1[order[1:]])
        yy1 = np.maximum(y1[i], y1[order[1:]])
        xx2 = np.minimum(x2[i], x2[order[1:]])
        yy2 = np.minimum(y2[i], y2[order[1:]])
        inter = np.maximum(0.0, xx2 - xx1) * np.maximum(0.0, yy2 - yy1)
        iou = inter / (areas[i] + areas[order[1:]] - inter + 1e-9)
        order = order[1:][iou <= thr]
    return keep


def _make_grids(input_size):
    hs, ws = [], []
    grids, expanded_strides = [], []
    for stride in (8, 16, 32):
        h, w = input_size[1] // stride, input_size[0] // stride
        gv, gw = np.meshgrid(np.arange(w), np.arange(h))
        grids.append(np.stack((gw, gv), -1).reshape(-1, 2))
        expanded_strides.append(np.full((h * w, 1), stride, dtype=np.float32))
    grids = np.concatenate(grids, 0)
    strides = np.concatenate(expanded_strides, 0)
    return grids, strides


def _dfl_decode(dfl, grids, strides, reg_max=16):
    """DFL bin -> xyxy (输入尺度). dfl: (N, 64)."""
    c = dfl.reshape(-1, 4, reg_max)
    prob = _softmax(c)
    proj = np.arange(reg_max, dtype=np.float32)
    dist = (prob * proj).sum(-1)
    s = strides[:, 0]
    ax = (grids[:, 0] + 0.5) * s
    ay = (grids[:, 1] + 0.5) * s
    x1 = ax - dist[:, 0] * s
    y1 = ay - dist[:, 1] * s
    x2 = ax + dist[:, 2] * s
    y2 = ay + dist[:, 3] * s
    return np.stack([x1, y1, x2, y2], -1)


class YoloRuntime:
    """通用 YOLO 检测器.

    返回: [{'bbox': (x1,y1,x2,y2) 原图坐标, 'name': 类名, 'score': float}, ...]
    """

    def __init__(self, model_path, names, input_size=(640, 640),
                 conf_threshold=0.4, nms_threshold=0.45,
                 core_mask=None, layout="v8", min_area=0.0,
                 frame_size_for_area=None):
        self.model_path = str(model_path)
        self.names = list(names)
        self.input_size = tuple(input_size)
        self.conf_thr = float(conf_threshold)
        self.nms_thr = float(nms_threshold)
        self.core_mask = core_mask
        self.layout = layout
        self.min_area = float(min_area)
        self.rknn = None
        self.net = None
        self.infer_ms = 0.0
        self._grids = None
        self._frame_size_for_area = frame_size_for_area  # (w, h) 或 None=禁用面积闸

        if self.model_path.endswith(".rknn"):
            self._init_rknn()
        else:
            self._init_onnx()

    # ---------------- runtime init ----------------
    def _init_rknn(self):
        from rknnlite.api import RKNNLite  # noqa: import 延迟到板端
        self.rknn = RKNNLite()
        if self.rknn.load_rknn(self.model_path) != 0:
            raise RuntimeError("load rknn failed: %s" % self.model_path)
        kwargs = {}
        if self.core_mask:  # RK3576: 1=core0, 2=core1, 0xFF/auto=不传
            kwargs["core_mask"] = self.core_mask
        if self.rknn.init_runtime(**kwargs) != 0:
            raise RuntimeError("rknnlite init_runtime failed")

    def _init_onnx(self):
        self.net = cv2.dnn.readNetFromONNX(self.model_path)
        self.net.setPreferableBackend(cv2.dnn.DNN_BACKEND_OPENCV)
        self.net.setPreferableTarget(cv2.dnn.DNN_TARGET_CPU)

    # ---------------- inference ----------------
    def infer(self, frame_bgr):
        """输入 BGR 帧, 返回 (detections, infer_ms)."""
        lb = Letterbox(*self.input_size)
        img = lb(frame_bgr)
        blob = cv2.cvtColor(img, cv2.COLOR_BGR2RGB)
        t0 = time.time()
        if self.rknn is not None:
            outputs = self.rknn.inference(inputs=[np.expand_dims(blob, 0)])
        else:
            self.net.setInput(blob.transpose(2, 0, 1)[None].astype(np.float32))
            outputs = [self.net.forward()]
        self.infer_ms = (time.time() - t0) * 1000.0
        if self.layout == "v5":
            dets = self._postprocess_v5(outputs, lb)
        elif self.layout == "v5raw":
            dets = _postprocess_v5raw(
                outputs, lb, self.names, self.conf_thr, self.nms_thr,
                self.min_area, self._frame_size_for_area)
        elif self.layout == "pose":
            dets = self._postprocess_pose(outputs, lb)
        else:
            dets = self._postprocess_v8(outputs, lb)
        return dets, self.infer_ms

    # ---------------- postprocess ----------------
    def _area_filter(self, dets):
        if self.min_area <= 0.0 or self._frame_size_for_area is None:
            return dets
        w, h = self._frame_size_for_area
        out = []
        for d in dets:
            x1, y1, x2, y2 = d["bbox"]
            if ((x2 - x1) * (y2 - y1)) / float(w * h) >= self.min_area:
                out.append(d)
        return out

    def _finalize(self, boxes, scores, classes, lb):
        results = []
        for i in range(len(boxes)):
            box = lb.back(boxes[i].reshape(-1, 2)).reshape(-1)
            results.append({
                "bbox": (float(box[0]), float(box[1]),
                         float(box[2]), float(box[3])),
                "name": self.names[int(classes[i])],
                "score": float(scores[i]),
            })
        return results

    def _postprocess_v8(self, outputs, lb):
        out = np.asarray(outputs[0])
        if out.ndim == 3 and out.shape[0] == 1:
            out = out[0]
        nc = len(self.names)
        nc1 = 4 + nc
        if out.shape[0] != nc1 and out.shape[-1] == nc1:
            out = out.T
        if out.ndim != 2 or out.shape[0] < nc1:
            return []
        cx, cy, w, h = out[:4]
        scores = out[4:nc1]
        if scores.max() > 1.0 or scores.min() < 0.0:
            scores = _sigmoid(scores)
        best_cls = scores.argmax(0)
        best_score = scores.max(0)
        mask = best_score >= self.conf_thr
        if not mask.any():
            return []
        b = np.stack([cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2], -1)
        keep = nms(b[mask], best_score[mask], self.nms_thr)
        bb, ss, cc = b[mask], best_score[mask], best_cls[mask]
        dets = self._finalize(bb[keep], ss[keep], cc[keep], lb)
        return self._area_filter(dets)

    def _postprocess_v5(self, outputs, lb):
        out = np.asarray(outputs[0])
        if out.ndim == 3 and out.shape[0] == 1:
            out = out[0]
        nc = len(self.names)
        if out.ndim != 2:
            return []
        if out.shape[1] != 5 + nc:
            if out.shape[0] == 5 + nc:
                out = out.T
            else:
                return []
        obj, cls = out[:, 4:5], out[:, 5:]
        # v5: 坐标列有负数, 只看分数列判断是否需要 sigmoid
        if out[:, 4:].min() < 0.0 or out[:, 4:].max() > 1.0:
            obj, cls = _sigmoid(obj), _sigmoid(cls)
        probs = obj * cls
        best_cls = probs.argmax(1)
        best_score = probs.max(1)
        mask = best_score >= self.conf_thr
        if not mask.any():
            return []
        cx, cy, w, h = out[:, 0], out[:, 1], out[:, 2], out[:, 3]
        b = np.stack([cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2], -1)
        keep = nms(b[mask], best_score[mask], self.nms_thr)
        bb, ss, cc = b[mask], best_score[mask], best_cls[mask]
        dets = self._finalize(bb[keep], ss[keep], cc[keep], lb)
        return self._area_filter(dets)

    def _postprocess_pose(self, outputs, lb):
        """单类 pose 模型, 只要 bbox (关键点忽略)."""
        out = np.asarray(outputs[0])
        if out.ndim == 3 and out.shape[0] == 1:
            out = out[0]
        if out.shape[0] != 56 and out.shape[-1] == 56:
            out = out.T
        if out.ndim != 2 or out.shape[0] < 56:
            return []
        n = out.shape[1]
        c_dim = out.shape[0]
        if c_dim >= 65:
            # airockchip: 64 DFL + 1 cls logit + 51 kpt
            if self._grids is None:
                self._grids = _make_grids(self.input_size)
            grids, strides = self._grids
            boxes = _dfl_decode(out[:64, :].T, grids, strides)
            score_raw = out[64, :]
        else:
            cx, cy, w, h = out[:4, :]
            boxes = np.stack([cx - w / 2, cy - h / 2,
                              cx + w / 2, cy + h / 2], -1)
            score_raw = out[4, :]
        if score_raw.max() > 1.0 or score_raw.min() < 0.0:
            score_raw = _sigmoid(score_raw)
        mask = score_raw >= self.conf_thr
        if not mask.any():
            return []
        keep = nms(boxes[mask], score_raw[mask], self.nms_thr)
        cls_col = np.zeros(int(mask.sum()), dtype=np.int64)
        dets = self._finalize(boxes[mask][keep], score_raw[mask][keep],
                              cls_col[keep], lb)
        return self._area_filter(dets)

    def warmup(self):
        try:
            self.infer(np.zeros((360, 640, 3), dtype=np.uint8))
        except Exception:
            pass

    def release(self):
        if self.rknn is not None:
            try:
                self.rknn.release()
            except Exception:
                pass


def load_coco_names(path):
    names = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                names.append(line)
    return names


# YOLOv5s 640x640 anchors (stride 8/16/32, 每头 3 锚框)
YOLOV5_ANCHORS_640 = (
    ((10.0, 13.0), (16.0, 30.0), (33.0, 23.0)),
    ((30.0, 61.0), (62.0, 45.0), (59.0, 119.0)),
    ((116.0, 90.0), (156.0, 198.0), (373.0, 326.0)),
)


def _postprocess_v5raw(outputs, lb, names, conf_thr, nms_thr, min_area,
                        frame_size):
    """YOLOv5 原始 3 头输出解码: (1, 3*(5+nc), H, W) x {80,40,20}.

    rknn-toolkit 1.6.x 转换的 yolov5 是未解码的 anchor 头,
    需按标准 YOLOv5 公式: xy=(sigmoid*2-0.5+grid)*stride, wh=(sigmoid*2)^2*anchor.
    """
    nc = len(names)
    boxes_all, scores_all, classes_all = [], [], []
    for out, stride, anchors in zip(outputs, (8, 16, 32), YOLOV5_ANCHORS_640):
        out = np.asarray(out)
        if out.ndim == 4 and out.shape[0] == 1:
            out = out[0]                       # (3*(5+nc), H, W)
        c_dim, H, W = out.shape
        if c_dim != 3 * (5 + nc):
            continue
        out = out.reshape(3, 5 + nc, H, W)
        out = out.transpose(0, 2, 3, 1)        # (3, H, W, 5+nc)
        gx, gy = np.meshgrid(np.arange(W, dtype=np.float32),
                             np.arange(H, dtype=np.float32))   # (H, W)
        for a in range(3):
            aw, ah = anchors[a]
            # 该模型(toolkit 1.6.2 转换)输出已内置 sigmoid, 原始值直接用
            # (对照 Quectel demo-rknn-object-detect postprocess.cc), 不再 sigmoid!
            xy = out[a, :, :, 0:2]
            wh = out[a, :, :, 2:4]
            obj = out[a, :, :, 4:5]
            cls = out[a, :, :, 5:]              # (H, W, nc)
            x = (xy[:, :, 0] * 2 - 0.5 + gx) * stride
            y = (xy[:, :, 1] * 2 - 0.5 + gy) * stride
            w = (wh[:, :, 0] * 2) ** 2 * aw
            h = (wh[:, :, 1] * 2) ** 2 * ah
            probs = obj[:, :, 0:1] * cls       # (H, W, nc)
            best_score = probs.max(2)
            best_cls = probs.argmax(2)
            mask = best_score >= conf_thr
            if not mask.any():
                continue
            bx = np.stack([x[mask] - w[mask] / 2, y[mask] - h[mask] / 2,
                           x[mask] + w[mask] / 2, y[mask] + h[mask] / 2], -1)
            boxes_all.append(bx)
            scores_all.append(best_score[mask])
            classes_all.append(best_cls[mask])
    if not boxes_all:
        return []
    boxes = np.concatenate(boxes_all, 0)
    scores = np.concatenate(scores_all, 0)
    classes = np.concatenate(classes_all, 0)
    keep = nms(boxes, scores, nms_thr)
    # 上限截断: 按 score 降序最多 100 个, 防偶发大量框
    keep = sorted(keep, key=lambda i: -scores[i])[:100]
    results = []
    for i in keep:
        box = lb.back(boxes[i].reshape(-1, 2)).reshape(-1)
        if min_area > 0 and frame_size is not None:
            x1, y1, x2, y2 = box
            if ((x2 - x1) * (y2 - y1)) / (frame_size[0] * frame_size[1]) \
                    < min_area:
                continue
        results.append({"bbox": (float(box[0]), float(box[1]),
                                 float(box[2]), float(box[3])),
                         "name": names[int(classes[i])],
                         "score": float(scores[i])})
    return results
