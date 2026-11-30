FROM python:3.12-alpine

LABEL maintainer="jingting"
LABEL description="ProxyPool platform with admin dashboard, configurable sources & lifecycle visualization"

WORKDIR /proxy-pool-new

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    TZ=Asia/Shanghai \
    LANG=C.UTF-8

COPY ./requirements.txt .

RUN sed -i 's/dl-cdn.alpinelinux.org/mirrors.ustc.edu.cn/g' /etc/apk/repositories && \
    (apk add -U --no-cache tzdata musl-dev gcc libxml2-dev libxslt-dev || \
     (echo 'USTC mirror unavailable, falling back to alpine default CDN' && \
      sed -i 's/mirrors.ustc.edu.cn/dl-cdn.alpinelinux.org/g' /etc/apk/repositories && \
      apk add -U --no-cache tzdata musl-dev gcc libxml2-dev libxslt-dev)) && \
    cp /usr/share/zoneinfo/Asia/Shanghai /etc/localtime && \
    pip install --no-cache-dir -r requirements.txt && \
    apk del gcc musl-dev

COPY . .

RUN sed -i 's/\r$//' start.sh && chmod +x start.sh && \
    mkdir -p log

VOLUME ["/proxy-pool-new"]

EXPOSE 5010

# 健康检查：/ 返回 200 即视为 API 进程可用（调度器状态另由 /health 暴露）
HEALTHCHECK --interval=30s --timeout=10s --start-period=30s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:5010/', timeout=5)" || exit 1

ENTRYPOINT [ "sh", "start.sh" ]
