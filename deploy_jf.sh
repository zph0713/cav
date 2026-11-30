#!/bin/bash
# 部署 Jellyfish：单容器（后端 + 前端 + 本地存储）
set -e
H=/volume1/homes/zhoupeihao/jellyfish
sudo -n mkdir -p "$H/files" "$H/data" "$H/logs"
sudo -n chown -R 1026:100 "$H"

sudo -n docker rm -f jellyfish >/dev/null 2>&1 || true
sudo -n docker run -d --name jellyfish --restart unless-stopped \
  -p 172.17.0.1:13200:8000 \
  -v "$H/data":/data \
  -v "$H/files":/data/files \
  -e TZ=Asia/Shanghai \
  -e STORAGE_BACKEND=local \
  -e FILE_ROOT=/data/files \
  -e FILE_PUBLIC_BASE_URL=/files \
  -e DATABASE_URL=sqlite+aiosqlite:////data/jellyfish.db \
  -e MCP_ENABLED=false \
  jellyfish:local >/dev/null

echo "== 等待启动（迁移 + 种子）=="
for i in $(seq 1 30); do
  sleep 4
  code=$(curl -s -o /dev/null -m 5 -w "%{http_code}" http://172.17.0.1:13200/api/v1/health || true)
  echo "  ${i}: /api/v1/health -> ${code}"
  [ "$code" = "200" ] && break
  sudo -n docker ps --format '{{.Names}} {{.Status}}' | grep jellyfish || { echo "  容器已退出"; break; }
done

echo "== 容器状态 =="
sudo -n docker ps -a --format '{{.Names}} {{.Status}}' | grep jellyfish
echo "== 日志尾部 =="
sudo -n docker logs --tail 25 jellyfish 2>&1 | cut -c1-160
