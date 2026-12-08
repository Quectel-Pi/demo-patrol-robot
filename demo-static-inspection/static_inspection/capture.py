# -*- coding: utf-8 -*-
"""USB 摄像头采集 (static_inspection).

直接持有摄像头 (无底盘/循迹依赖):
  - device 留空自动按设备名找 USB camera 节点并活性探测
  - MJPG 保帧率, 失败自动降 YUYV
Adapted from demo-security-equipment (Apache-2.0) capture.py.
"""
from __future__ import annotations

import glob
import logging
import os
import re
import time

import cv2

log = logging.getLogger(__name__)


def _cam_name(dev_path):
    try:
        with open("/sys/class/video4linux/%s/name"
                  % os.path.basename(dev_path)) as f:
            return f.read().strip()
    except OSError:
        return ""


def _key(d):
    m = re.search(r"/dev/video(\d+)$", d)
    return int(m.group(1)) if m else 9999


def _alive(dev, width, height, fourcc, budget=1.2):
    cap = open_camera(dev, width, height, fourcc)
    if not cap.isOpened():
        cap.release()
        return False
    ok = False
    t0 = time.time()
    while time.time() - t0 < budget:
        r, _ = cap.read()
        if r:
            ok = True
            break
        time.sleep(0.02)
    cap.release()
    return ok


def find_camera(prefer=None, hint="camera", size=(1280, 720)):
    """定位可用 USB 摄像头节点 (重启后编号会变, 不建议写死)."""
    cands = []
    pool = ([prefer] if prefer and os.path.exists(prefer) else []) \
        + glob.glob("/dev/video*")
    seen = set()
    for d in pool:
        if d in seen:
            continue
        seen.add(d)
        if hint.lower() in _cam_name(d).lower():
            cands.append((_key(d), d))
    cands.sort()
    # MJPG 优先, 不行降级到默认格式 (YUYV)
    for fourcc in ("MJPG", None):
        for _, d in cands:
            if _alive(d, size[0], size[1], fourcc):
                return d
    return None


def open_camera(dev, width, height, fourcc="MJPG", fps=30):
    cap = cv2.VideoCapture(dev, cv2.CAP_V4L2)
    if fourcc:
        cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*fourcc))
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, width)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
    cap.set(cv2.CAP_PROP_FPS, fps)
    return cap
