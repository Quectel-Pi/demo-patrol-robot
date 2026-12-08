#!/bin/sh
# deploy_from_dev.sh - 开发机执行: adb 推送到板端
# 用法: sh deploy_from_dev.sh [板端目录]  (默认 /userdata/demo-static-inspection)
set -e
cd "$(dirname "$0")/.."
ROOT="$(pwd)"
DEST="${1:-/userdata/demo-static-inspection}"

echo "== 部署 $ROOT -> 板端 $DEST =="
adb shell "mkdir -p $DEST"
tar cf - --exclude=records --exclude=__pycache__ --exclude=.venv . \
    | adb shell "tar xf - -C $DEST"
echo "推送完成。板端执行:"
echo "  cd $DEST && sh scripts/setup_board.sh        # 首次"
echo "  sh scripts/install_system_service.sh        # systemd 常驻"
