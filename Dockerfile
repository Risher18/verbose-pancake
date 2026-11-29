# 先手 · 公网演示版
#
# 零第三方依赖（纯 Python 标准库），所以镜像很小、构建很快。
# 启动脚本会把平台注入的 PORT 映射成 XIANZUO_PORT，并拉起 4 个演示实例。
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONIOENCODING=utf-8 \
    XIANZUO_INSTANCES=4

WORKDIR /app
COPY . .

# 8765 只是本地默认；平台会用 $PORT 覆盖
EXPOSE 8765

CMD ["sh", "start.sh"]
