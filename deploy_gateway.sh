#!/bin/bash
# 部署 comfy-gateway（7862）：OpenAI 兼容的视频网关
set -e
ROOT=/volume1/homes/zhoupeihao/hermes_projects/jellyfish
sudo -n mkdir -p "$ROOT/shim" "$ROOT/gateway-data/videos" "$ROOT/gateway-data/videos/in"
sudo -n chown -R 1026:100 "$ROOT"

sudo -n docker rm -f comfy-gateway comfy-video-shim >/dev/null 2>&1 || true
sudo -n docker run -d --name comfy-gateway --restart unless-stopped \
  -p 172.17.0.1:7862:7862 \
  -e COMFY_BASE=http://192.168.0.3:8000 \
  -e GATEWAY_PUBLIC=http://172.17.0.1:7862 \
  -e GATEWAY_OUT=/data/videos \
  -e TZ=Asia/Shanghai \
  -v "$ROOT/shim":/app \
  -v "$ROOT/gateway-data":/data \
  -w /app \
  drama-studio:local \
  python3 -m uvicorn comfy_gateway:app --host 0.0.0.0 --port 7862 >/dev/null
sleep 8
sudo -n docker ps --format '{{.Names}} {{.Status}}' | grep comfy-gateway
echo "--- health ---"
curl -s -m 15 http://172.17.0.1:7862/health; echo
echo "--- models ---"
curl -s -m 10 http://172.17.0.1:7862/v1/models; echo
