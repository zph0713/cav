#!/bin/bash
# 初始化 Cav 仓库（基于 Jellyfish 的本地化分支）
set -e
R=/opt/data/hermes_projects/jellyfish
cd "$R"

git config --global user.name "zph0713" 2>/dev/null || true
git config --global user.email "zph0713@users.noreply.github.com" 2>/dev/null || true

if [ ! -d .git ]; then
  git init -q
  git branch -M main
fi

cat > .gitignore <<'EOF'
# 依赖与构建产物
**/node_modules
**/.venv
**/__pycache__
**/*.pyc
front/dist
front/test-results
front/.output

# 本地运行时数据（不入库）
data/
files/
gateway-data/
mock/
*.sqlite3
*.db
*.db-wal
*.db-shm

# 密钥与配置
**/.env
.env
node.tar.gz
EOF

# 指向 Cav 仓库，并用专用 key
git remote remove origin 2>/dev/null || true
git remote add origin git@github.com:zph0713/cav.git
git config core.sshCommand "ssh -i /opt/data/home/.ssh/id_ed25519_cav -o StrictHostKeyChecking=no"

git add -A
git commit -q -m "chore: 从 Jellyfish 分叉建立 Cav 本地化基线

- 存储后端支持本地目录（去掉 RustFS/S3 依赖）
- 修复 SQLite 下 now() 默认值导致的建项目失败
- 新增独立 task-worker 部署
- 新增 comfy-gateway 配方注册表（底模 + LoRA 组合）
- 新增 DeepSeek 内置供应商
- 前端 env.js 改为运行时 origin" || true

echo "== 仓库状态 =="
git log --oneline -3
git status -sb | head -5
echo "== 远程 =="
git remote -v
