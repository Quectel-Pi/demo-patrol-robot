#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""定时巡检调度器 (独立服务, 8092).

架构: line-follow(8081) / static-inspection(8091) / patrol-scheduler(8092)
三个独立服务; 调度器只通过 8081 的公开 HTTP API 启停循迹, 互不侵入.

功能:
  - 定时排程: 每日定点时刻 + 固定间隔, 到点自动跑一轮巡检
  - 巡检回合: start 8081 -> 最多 round_s 秒(或底盘自行停) -> stop
  - Web: 排程编辑(持久化)/手动启停/状态查看
"""
import datetime
import json
import logging
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

log = logging.getLogger("patrol-scheduler")

ROOT = Path(__file__).resolve().parents[1]
SCHED_PATH = Path(__file__).resolve().parent / "schedule.json"
WEB_ROOT = Path(__file__).resolve().parent / "web"
LINEBOT = "http://127.0.0.1:8081"
PORT = 8092
MAX_REQUEST_BYTES = 8 * 1024

DEFAULT_SCHED = {
    "enabled": False,
    "times": ["09:00", "14:00", "18:00"],
    "interval_minutes": 0,
    "round_s": 120,
}


def load_sched():
    try:
        with open(SCHED_PATH, encoding="utf-8") as f:
            cfg = json.load(f)
    except (OSError, json.JSONDecodeError):
        return dict(DEFAULT_SCHED)
    for k, v in DEFAULT_SCHED.items():
        cfg.setdefault(k, v)
    return cfg


def save_sched(cfg):
    with open(SCHED_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)


def lb_request(method, path, timeout=5.0):
    req = urllib.request.Request(LINEBOT + path, method=method)
    req.add_header("Origin", LINEBOT)          # 8081 同源校验
    with urllib.request.urlopen(req, timeout=timeout) as r:
        body = r.read()
        return json.loads(body) if body else {}


class Patrol:
    """巡检回合控制."""

    def __init__(self):
        self.lock = threading.Lock()
        self.state = "idle"             # idle | patrolling
        self.round_started = None
        self.stop_flag = threading.Event()

    def start(self):
        with self.lock:
            if self.state == "patrolling":
                return {"ok": False, "error": "already patrolling"}
        try:
            lb_request("POST", "/api/start")
        except Exception as exc:
            return {"ok": False, "error": "line-follow unreachable: %s" % exc}
        with self.lock:
            self.state = "patrolling"
            self.round_started = time.time()
            self.stop_flag.clear()
        threading.Thread(target=self._run, daemon=True,
                         name="patrol-round").start()
        log.info("patrol round started")
        return {"ok": True}

    def stop(self):
        self.stop_flag.set()
        try:
            lb_request("POST", "/api/stop")
        except Exception:
            pass
        with self.lock:
            self.state = "idle"
            self.round_started = None
        log.info("patrol round stopped")
        return {"ok": True}

    def _run(self):
        round_s = float(load_sched().get("round_s", 120))
        while not self.stop_flag.wait(1.0):
            with self.lock:
                if self.state != "patrolling":
                    return
                elapsed = time.time() - self.round_started
            if elapsed >= round_s:
                log.info("patrol round timeout (%.0fs)", round_s)
                self.stop()
                return
            try:
                st = lb_request("GET", "/api/status")
                if st.get("armed") is False and not st.get("motor_active") \
                        and "error" not in st:
                    # 底盘自行停(丢线/停标) -> 回合自然结束
                    log.info("line-follow disarmed itself: %s",
                             st.get("state"))
                    with self.lock:
                        self.state = "idle"
                        self.round_started = None
                    return
            except Exception:
                pass                    # 瞬时不可达不结束回合, 下一轮再查

    def status(self):
        with self.lock:
            out = {"state": self.state}
            if self.state == "patrolling" and self.round_started:
                out["elapsed_s"] = round(time.time() - self.round_started, 1)
        return out


class Scheduler(threading.Thread):
    """定时排程线程."""

    def __init__(self, patrol):
        super().__init__(daemon=True, name="patrol-sched")
        self.patrol = patrol
        self.stop_event = threading.Event()
        self._fired = {}                # "HH:MM" -> date
        self._next_interval = None

    def run(self):
        log.info("scheduler started: %s", load_sched())
        while not self.stop_event.wait(10.0):
            cfg = load_sched()
            if not cfg.get("enabled"):
                continue
            now = datetime.datetime.now()
            today = now.date().isoformat()
            # 每日定点
            for hhmm in cfg.get("times", []):
                if self._fired.get(hhmm) == today:
                    continue
                try:
                    hh, mm = map(int, hhmm.split(":"))
                    slot = now.replace(hour=hh, minute=mm,
                                       second=0, microsecond=0)
                except ValueError:
                    continue
                if now >= slot:
                    self._fired[hhmm] = today
                    self._fire(hhmm)
            # 固定间隔
            interval = int(cfg.get("interval_minutes", 0) or 0)
            if interval > 0:
                if self._next_interval is None:
                    self._next_interval = time.time() + interval * 60
                elif time.time() >= self._next_interval:
                    self._next_interval = time.time() + interval * 60
                    self._fire("interval")

    def _fire(self, trigger):
        if self.patrol.status().get("state") == "patrolling":
            log.info("skip %s: round in progress", trigger)
            return
        log.info("scheduled patrol fired (%s)", trigger)
        self.patrol.start()


def validate_sched(payload):
    if not isinstance(payload, dict):
        raise ValueError("body must be object")
    times = []
    for t in payload.get("times", []):
        s = str(t)
        try:
            hh, mm = map(int, s.split(":"))
            assert 0 <= hh < 24 and 0 <= mm < 60
        except Exception:
            raise ValueError("bad time: %s" % s)
        times.append(s)
    out = {
        "enabled": bool(payload.get("enabled", False)),
        "times": times,
        "interval_minutes": max(0, min(1440, int(
            payload.get("interval_minutes", 0) or 0))),
        "round_s": max(10, min(1800, int(payload.get("round_s", 120) or 120))),
    }
    return out


def main():
    logging.basicConfig(level=logging.INFO,
                        format="[%(asctime)s] [%(levelname)s] %(message)s")
    patrol = Patrol()
    sched = Scheduler(patrol)
    sched.start()

    class Handler(BaseHTTPRequestHandler):
        server_version = "PatrolScheduler/1.0"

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
                try:
                    lb = lb_request("GET", "/api/status")
                    reachable = lb.get("armed") is not None
                except Exception:
                    reachable = False
                self._json(200, {
                    "time": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "patrol": patrol.status(),
                    "schedule": load_sched(),
                    "linefollow": {"reachable": reachable,
                                   "armed": lb.get("armed") if reachable else None,
                                   "state": lb.get("state") if reachable else None},
                })
            elif path == "/api/schedule":
                self._json(200, load_sched())
            else:
                self._json(404, {"error": "not found"})

        def do_POST(self):
            path = urlsplit(self.path).path
            if path not in {"/api/schedule", "/api/patrol/start",
                            "/api/patrol/stop"}:
                self._json(404, {"error": "not found"})
                return
            origin = self.headers.get("Origin")
            host = self.headers.get("Host")
            parts = urlsplit(origin) if origin else None
            if parts is None or parts.scheme != "http" or parts.netloc != host:
                self._json(403, {"error": "cross-origin rejected"})
                return
            if path == "/api/patrol/start":
                self._json(200, patrol.start())
                return
            if path == "/api/patrol/stop":
                self._json(200, patrol.stop())
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if length <= 0 or length > MAX_REQUEST_BYTES:
                    raise ValueError("bad body length")
                payload = json.loads(self.rfile.read(length))
                cfg = validate_sched(payload)
            except (ValueError, json.JSONDecodeError) as exc:
                self._json(400, {"error": str(exc)})
                return
            save_sched(cfg)
            sched._next_interval = None      # 间隔计时重算
            log.info("schedule updated: %s", cfg)
            self._json(200, cfg)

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

    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    server.daemon_threads = True
    log.info("patrol scheduler console: http://0.0.0.0:%d/", PORT)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
