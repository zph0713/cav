#!/bin/bash
# 构建 Jellyfish 单容器镜像（后端 + 前端 + 本地存储）
set -e
SRC=/volume1/homes/zhoupeihao/hermes_projects/jellyfish
cd "$SRC"
echo "== 构建 jellyfish:local =="
sudo -n docker build -f Dockerfile.jf -t jellyfish:local . > /tmp/jellyfish-build.log 2>&1
echo "build exit=$?"
tail -25 /tmp/jellyfish-build.log
sudo -n docker images --format '{{.Repository}}:{{.Tag}} {{.Size}}' | grep jellyfish || true
