#!/bin/bash
cd /opt/pipi-test/web

# 加载环境变量（服务器上的 .env 文件需手动创建）
if [ -f .env ]; then
    set -a
    source .env
    set +a
fi

# 部署前清理：把所有 running/pending/evaluating 的任务标记为 cancelled
# 避免 gunicorn worker 被 SIGKILL 后留下僵尸状态
# scheduled_tasks 改回 pending 让下次正常重跑（不丢失调度）
MYSQL_BIN=$(command -v mysql || echo mysql)
if [ -n "$MYSQL_PASSWORD" ]; then
    echo "[DEPLOY] Cleaning zombie tasks before restart..."
    "$MYSQL_BIN" -u pipi -p"$MYSQL_PASSWORD" pipi_test -e "
        UPDATE scheduled_tasks SET status='pending', started_at=NULL WHERE status IN ('running');
        UPDATE async_tasks SET status='cancelled', error_message=CONCAT(IFNULL(error_message,''),'interrupted by deploy at ', NOW()) WHERE status IN ('running','stopping','stopped','queued');
        UPDATE test_tasks SET status='cancelled', error_message=CONCAT(IFNULL(error_message,''),'interrupted by deploy at ', NOW()) WHERE status IN ('running','pending','evaluating');
        UPDATE growth_tasks SET status='completed', completed_at=IFNULL(completed_at, NOW()) WHERE status='running';
    " 2>/dev/null && echo "[DEPLOY] Zombie tasks cleaned" || echo "[DEPLOY] Clean skipped (mysql failed)"
else
    echo "[DEPLOY] MYSQL_PASSWORD not set, skip clean"
fi

# Graceful shutdown：先 SIGTERM，等 worker 处理完当前请求再退出
# 超时后 SIGKILL 兜底
PIDS=$(pgrep -f 'gunicorn.*web_admin' 2>/dev/null)
if [ -n "$PIDS" ]; then
    echo "[DEPLOY] SIGTERM to gunicorn pids: $PIDS"
    kill -TERM $PIDS 2>/dev/null
    for i in $(seq 1 10); do
        sleep 1
        REMAIN=$(pgrep -f 'gunicorn.*web_admin' 2>/dev/null)
        if [ -z "$REMAIN" ]; then
            break
        fi
    done
    REMAIN=$(pgrep -f 'gunicorn.*web_admin' 2>/dev/null)
    if [ -n "$REMAIN" ]; then
        echo "[DEPLOY] Still alive after 10s, SIGKILL: $REMAIN"
        kill -9 $REMAIN 2>/dev/null
        sleep 1
    fi
fi

nohup gunicorn -w 8 -b 0.0.0.0:8080 --timeout 300 --graceful-timeout 30 web_admin:app >> web_admin.log 2>&1 &
nohup gunicorn -w 8 -b 0.0.0.0:443 --certfile=cert.pem --keyfile=key.pem --timeout 300 --graceful-timeout 30 web_admin:app >> web_admin_https.log 2>&1 &
sleep 2
echo "HTTP: $(curl -s -o /dev/null -w '%{http_code}' http://localhost:8080/)"
echo "HTTPS: $(curl -sk -o /dev/null -w '%{http_code}' https://localhost:443/)"
