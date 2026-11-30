#!/bin/bash
# 启动 Jellyfish 独立任务 Worker（与 API 共用同一镜像/数据卷）
set -e
H=/volume1/homes/zhoupeihao/jellyfish

echo "== 1. SQLite 开 WAL（Worker 与 API 并发写同一库）=="
sudo -n docker run --rm -v "$H/data":/data --entrypoint python3 jellyfish:local -c "
import sqlite3; c=sqlite3.connect('/data/jellyfish.db'); print('journal_mode ->', c.execute('PRAGMA journal_mode=WAL').fetchone()); c.close()"

echo "== 2. 起 Worker =="
sudo -n docker rm -f jellyfish-worker >/dev/null 2>&1 || true
sudo -n docker run -d --name jellyfish-worker --restart unless-stopped \
  -v "$H/data":/data -v "$H/files":/data/files \
  -e TZ=Asia/Shanghai \
  -e STORAGE_BACKEND=local -e FILE_ROOT=/data/files -e FILE_PUBLIC_BASE_URL=/files \
  -e DATABASE_URL=sqlite+aiosqlite:////data/jellyfish.db \
  -e MCP_ENABLED=false \
  --no-healthcheck \
  --entrypoint /app/.venv/bin/python \
  jellyfish:local -m app.task_worker
sleep 10
sudo -n docker ps --format '{{.Names}} {{.Status}}' | grep jellyfish
echo "== 3. Worker 日志 =="
sudo -n docker logs --tail 20 jellyfish-worker 2>&1 | cut -c1-160
