#!/bin/sh
# install_system_service.sh - 系统级 systemd 服务 (与巡检机器人服务互斥: 摄像头独占)
set -e
cd "$(dirname "$0")/.."
ROOT="$(cd "$(pwd)" && pwd)"
PYBIN=/opt/py312/bin/python3.12
[ -x "$PYBIN" ] || PYBIN="$(command -v python3)"
mkdir -p records/logs

# 同机互斥: 静态巡检与巡检机器人 (patrol-*) 不能同时持有摄像头
systemctl disable --now patrol-linebot.service patrol-inspector.service 2>/dev/null || true

cat > /etc/systemd/system/static-inspection.service <<EOF
[Unit]
Description=Static inspection camera (8091)
After=network.target
Conflicts=patrol-linebot.service patrol-inspector.service

[Service]
Type=simple
WorkingDirectory=$ROOT
ExecStart=$PYBIN -m static_inspection --config $ROOT/config/inspection.json
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable --now static-inspection.service
echo "已安装并启动: systemctl status static-inspection"
echo "控制台: http://<板子IP>:8091/"
echo "如需切回巡检机器人: systemctl disable --now static-inspection && systemctl enable --now patrol-linebot patrol-inspector"
