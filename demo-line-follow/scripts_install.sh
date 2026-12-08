#!/bin/sh
# 独立寻迹 demo 服务 (8081) + 定时巡检调度器 (8092)
set -e

cat > /etc/systemd/system/linefollow.service <<UNIT
[Unit]
Description=Line-follow chassis demo (8081)
After=network.target

[Service]
Type=simple
WorkingDirectory=/userdata/demo-line-follow
ExecStart=/opt/py312/bin/python3.12 -m line_follow_demo --config /userdata/demo-line-follow/config/demo.json --host 0.0.0.0 --port 8081
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
UNIT

cat > /etc/systemd/system/patrol-scheduler.service <<UNIT
[Unit]
Description=Patrol scheduler (8092, drives line-follow via HTTP)
After=linefollow.service
Wants=linefollow.service

[Service]
Type=simple
WorkingDirectory=/userdata/demo-line-follow/scheduler
ExecStart=/opt/py312/bin/python3.12 patrol_scheduler.py
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
UNIT

systemctl daemon-reload
systemctl enable --now linefollow.service patrol-scheduler.service
echo "started: line-follow http://<board-ip>:8081/ | scheduler http://<board-ip>:8092/"