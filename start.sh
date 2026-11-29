#!/bin/sh
# 先手 · 公网演示版
#
# 用项目自带的「多人演示」机制：每个浏览器分到一套独立实例（独立 data/），
# 相互看不见对方的点击；前面那个端口按 cookie 分流。
# 实例数用 XIANZUO_INSTANCES 控制，免费档内存有限，建议 3–4。
set -e
export PYTHONIOENCODING=utf-8
export PYTHONDONTWRITEBYTECODE=1

INSTANCES="${XIANZUO_INSTANCES:-4}"
PORT="${PORT:-${XIANZUO_PORT:-8765}}"

echo "先手 · 多人演示：${INSTANCES} 套实例，转发口 ${PORT}"
exec python -X utf8 "多人演示.py" --n "$INSTANCES" --port "$PORT"
