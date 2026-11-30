#!/bin/bash
# 离线验证：起假 ComfyUI，把 gateway 指过去，跑完整链路（不占 GPU）
set -e
ROOT=/volume1/homes/zhoupeihao/hermes_projects/jellyfish
sudo -n cp /tmp/sample_clip.mp4 "$ROOT/mock/sample/clip.mp4"
sudo -n chown -R 1026:100 "$ROOT"

sudo -n docker rm -f mock-comfy >/dev/null 2>&1 || true
sudo -n docker run -d --name mock-comfy --restart unless-stopped \
  -p 172.17.0.1:8099:8099 \
  -e SAMPLE_MP4=/sample/clip.mp4 -e DELAY=6 \
  -v "$ROOT/shim":/app -v "$ROOT/mock":/sample -w /app \
  drama-studio:local python3 mock_comfy.py >/dev/null
sleep 6
curl -s -m 8 http://172.17.0.1:8099/system_stats; echo

echo "== 把 gateway 指向假 ComfyUI =="
sudo -n docker rm -f comfy-gateway >/dev/null 2>&1 || true
sudo -n docker run -d --name comfy-gateway --restart unless-stopped \
  -p 172.17.0.1:7862:7862 \
  -e COMFY_BASE=http://172.17.0.1:8099 \
  -e GATEWAY_PUBLIC=http://172.17.0.1:7862 \
  -e GATEWAY_OUT=/data/videos -e TZ=Asia/Shanghai \
  -v "$ROOT/shim":/app -v "$ROOT/gateway-data":/data -w /app \
  drama-studio:local python3 -m uvicorn comfy_gateway:app --host 0.0.0.0 --port 7862 >/dev/null
sleep 6
curl -s -m 8 http://172.17.0.1:7862/health; echo
