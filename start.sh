#!/usr/bin/env bash
# ProxyPool 启动脚本：API 服务（含管理后台） + 调度器
# - API 服务在后台运行，调度器在前台；任一进程异常退出时容器退出并由重启策略拉起
# - 如需只运行其中一个，可设置环境变量 PP_ROLE=server|schedule

set -u

if [ "${PP_ROLE:-all}" = "server" ]; then
    exec python proxyPool.py server
elif [ "${PP_ROLE:-all}" = "schedule" ]; then
    exec python proxyPool.py schedule
fi

python proxyPool.py server &
SERVER_PID=$!
echo "[start.sh] server started pid=$SERVER_PID"

# 调度器放前台，容器退出时 docker 会一并结束 server 进程
python proxyPool.py schedule &
SCHED_PID=$!
echo "[start.sh] scheduler started pid=$SCHED_PID"

trap 'echo "[start.sh] stopping..."; kill $SERVER_PID $SCHED_PID 2>/dev/null' INT TERM

# 简单守护：任一进程退出则整体退出（交给 restart 策略）
while kill -0 $SERVER_PID 2>/dev/null && kill -0 $SCHED_PID 2>/dev/null; do
    sleep 5
done
echo "[start.sh] a process exited, stopping container"
kill $SERVER_PID $SCHED_PID 2>/dev/null
wait 2>/dev/null
exit 1
