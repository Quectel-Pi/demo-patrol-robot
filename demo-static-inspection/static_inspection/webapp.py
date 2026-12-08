# -*- coding: utf-8 -*-
"""静态巡检 Web 服务 (static_inspection, 端口默认 8091).

GET  /               主页面            GET  /api/events     事件列表
GET  /api/status     全局状态          GET  /api/zone       布防区域
GET  /api/thresholds 检测阈值          POST /api/thresholds 设置阈值(热生效)
GET  /snapshot.jpg   最新标注帧        POST /api/zone       设置布防区域(持久化)
GET  /stream.mjpg    标注视频流         POST /api/detection  检测/叠加开关
GET  /snap/<name>    事件抓拍图片
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from .events import EventStore

MAX_REQUEST_BYTES = 32 * 1024
WEB_ROOT = Path(__file__).resolve().parents[1] / "web"
SCHEDULER_URL = "http://127.0.0.1:8092"     # patrol-scheduler 服务 (独立)


def _sched_request(method, path, payload=None):
    """转发到 patrol-scheduler (8092), 供 8091 控制台的同源 UI 使用."""
    import urllib.request
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(SCHEDULER_URL + path, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    req.add_header("Origin", SCHEDULER_URL)          # 8092 同源校验
    with urllib.request.urlopen(req, timeout=5) as r:
        return json.loads(r.read() or b"{}")


def create_handler(app):
    class Handler(BaseHTTPRequestHandler):
        server_version = "StaticInspection/1.0"

        def do_GET(self):
            path = urlsplit(self.path).path
            if path in {"/", "/index.html"}:
                try:
                    page = (WEB_ROOT / "index.html").read_bytes()
                except OSError as exc:
                    self._json(500, {"error": str(exc)})
                    return
                self._raw(200, "text/html; charset=utf-8", page)
            elif path == "/api/status":
                self._json(200, app.get_status())
            elif path == "/api/events":
                qs = urlsplit(self.path).query
                limit, etype = 100, None
                for kv in qs.split("&"):
                    if kv.startswith("limit="):
                        try:
                            limit = min(int(kv[6:]), 500)
                        except ValueError:
                            pass
                    elif kv.startswith("type="):
                        etype = kv[5:]
                self._json(200, {"events": app.store.recent_events(
                    limit=limit, etype=etype)})
            elif path == "/api/zone":
                self._json(200, {"zone": app.get_status()["zone"]})
            elif path == "/api/thresholds":
                self._json(200, app.get_thresholds())
            elif path == "/api/patrol":
                try:
                    self._json(200, _sched_request("GET", "/api/status"))
                except Exception as exc:
                    self._json(200, {"patrol": {"state": "idle"},
                                     "schedule": {}, "linefollow":
                                     {"reachable": False},
                                     "error": "scheduler unreachable: %s" % exc})
            elif path == "/snapshot.jpg":
                jpeg = app.annotated_jpeg()
                if jpeg is None:
                    self._json(503, {"error": "no frame yet"})
                else:
                    self._raw(200, "image/jpeg", jpeg)
            elif path == "/stream.mjpg":
                self._stream()
            elif path.startswith("/snap/"):
                name = path[len("/snap/"):]
                if not re.fullmatch(r"snap_[A-Za-z0-9_.]+\.jpg", name):
                    self._json(400, {"error": "bad name"})
                    return
                fp = os.path.join(app.store.snap_dir, name)
                if not os.path.isfile(fp):
                    self._json(404, {"error": "no such snapshot"})
                    return
                with open(fp, "rb") as f:
                    self._raw(200, "image/jpeg", f.read())
            else:
                self._json(404, {"error": "not found"})

        def do_POST(self):
            path = urlsplit(self.path).path
            if path not in {"/api/detection", "/api/zone",
                            "/api/thresholds", "/api/patrol/start",
                            "/api/patrol/stop", "/api/patrol/schedule"}:
                self._json(404, {"error": "not found"})
                return
            origin = self.headers.get("Origin")
            host = self.headers.get("Host")
            parts = urlsplit(origin) if origin else None
            if parts is None or parts.scheme != "http" or parts.netloc != host:
                self._json(403, {"error": "cross-origin rejected"})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if length <= 0 or length > MAX_REQUEST_BYTES:
                    raise ValueError("bad body length")
                payload = json.loads(self.rfile.read(length))
                if not isinstance(payload, dict):
                    raise ValueError("body must be object")
            except (ValueError, json.JSONDecodeError) as exc:
                self._json(400, {"error": str(exc)})
                return
            if path == "/api/detection":
                self._json(200, app.set_detection(
                    enabled=payload.get("enabled"),
                    overlay=payload.get("overlay")))
            elif path in {"/api/patrol/start", "/api/patrol/stop",
                          "/api/patrol/schedule"}:
                sched_path = {"/api/patrol/start": "/api/patrol/start",
                              "/api/patrol/stop": "/api/patrol/stop",
                              "/api/patrol/schedule": "/api/schedule"}[path]
                body = payload if path.endswith("/schedule") else {}
                try:
                    self._json(200, _sched_request("POST", sched_path, body))
                except Exception as exc:
                    self._json(503, {"ok": False,
                                     "error": "scheduler unreachable: %s" % exc})
            elif path == "/api/thresholds":
                try:
                    self._json(200, app.set_thresholds(payload))
                except (ValueError, TypeError) as exc:
                    self._json(400, {"error": str(exc)})
            else:                                   # /api/zone
                zone = payload.get("zone", [])
                if zone and (not isinstance(zone, list) or len(zone) < 3 or
                             not all(isinstance(p, list) and len(p) == 2 and
                                     all(isinstance(v, (int, float))
                                         and 0.0 <= v <= 1.0 for v in p)
                                     for p in zone)):
                    self._json(400, {"error":
                                     "zone must be >=3 [x,y] pairs in [0,1]"})
                    return
                try:
                    app.set_zone(zone)
                    self._json(200, {"zone": app.get_status()["zone"]})
                except Exception as exc:
                    self._json(500, {"error": str(exc)})

        # ---------------- helpers ----------------
        def _stream(self):
            self.send_response(200)
            self.send_header("Content-Type",
                             "multipart/x-mixed-replace; boundary=frame")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            try:
                while not app.stop_event.is_set():
                    jpeg = app.annotated_jpeg()
                    if jpeg is None:
                        time.sleep(0.2)
                        continue
                    self.wfile.write(
                        b"--frame\r\nContent-Type: image/jpeg\r\n"
                        + f"Content-Length: {len(jpeg)}\r\n\r\n".encode()
                        + jpeg + b"\r\n")
                    self.wfile.flush()
                    app.frame_gate.wait(0.5)
                    app.frame_gate.clear()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass

        def _raw(self, code, ctype, body):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code, data):
            self._raw(code, "application/json; charset=utf-8",
                      json.dumps(data, ensure_ascii=False).encode("utf-8"))

        def log_message(self, fmt, *args):
            pass

    return Handler


class DashboardServer:
    def __init__(self, app, host, port):
        self.app = app
        self.host = host
        self.port = port
        self._server = None

    def serve_forever(self):
        self._server = ThreadingHTTPServer((self.host, self.port),
                                            create_handler(self.app))
        self._server.daemon_threads = True
        self._server.serve_forever()

    def close(self):
        if self._server:
            self._server.server_close()
