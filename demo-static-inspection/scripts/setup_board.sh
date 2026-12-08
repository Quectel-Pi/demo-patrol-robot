#!/bin/sh
# setup_board.sh - 静态巡检 板端环境配置 (需联网; 幂等)
# 1) uv 自举 Python 3.12 (rknnlite wheel 最高 cp312)
# 2) 安装 NPU 运行库 + 依赖
set -e
cd "$(dirname "$0")/.."
PYDIR=/opt/py312
PYBIN="$PYDIR/bin/python3.12"

echo "== 静态巡检 环境配置 =="

if ! ping -c1 -W3 pypi.org >/dev/null 2>&1 && \
   ! ping -c1 -W3 www.baidu.com >/dev/null 2>&1; then
    echo "[失败] 板子无网络"; exit 1
fi
echo "[OK]   网络可访问"

if [ -x "$PYBIN" ] && "$PYBIN" -c "import rknnlite" 2>/dev/null; then
    echo "[OK]   Python3.12 环境已就绪 ($($PYBIN -V 2>&1))"
else
    echo "[配置] 安装 Python3.12 + NPU运行库 + 依赖..."
    if ! command -v uv >/dev/null 2>&1 && [ ! -x "$HOME/.local/bin/uv" ]; then
        curl -LsSf https://astral.sh/uv/install.sh | sh
    fi
    UV=$(command -v uv || echo "$HOME/.local/bin/uv")
    "$UV" python install 3.12 || { echo "[失败] uv python install"; exit 1; }
    if [ -d "$PYDIR" ] && [ ! -x "$PYBIN" ]; then rm -rf "$PYDIR"; fi
    "$UV" venv --python 3.12 "$PYDIR" >/dev/null 2>&1 || true
    PKGS="rknn-toolkit-lite2 numpy opencv-python-headless"
    "$UV" pip install --python "$PYDIR/bin/python" $PKGS 2>&1 | tail -2 || \
    "$UV" pip install --default-index https://pypi.tuna.tsinghua.edu.cn/simple \
        --python "$PYDIR/bin/python" $PKGS 2>&1 | tail -2
    "$PYBIN" -c "import numpy,cv2,rknnlite" 2>/dev/null \
        && echo "[OK]   环境安装完成" || { echo "[失败] 环境不完整"; exit 1; }
fi
echo ">> 环境就绪。启动: sh scripts/start.sh (或 install_system_service.sh)"
