#!/bin/sh
# 容器入口：迁移 → 种子 → 起服务（不用 bash -lc，避免登录 shell 重置 PATH）
set -e
cd /app
echo "[jellyfish] python: $(/app/.venv/bin/python -V 2>&1)"
echo "[jellyfish] alembic: $(/app/.venv/bin/python -c 'import alembic;print(getattr(alembic,"__file__","?"))' 2>&1)"
/app/.venv/bin/python -m app.scripts.migrate_database
/app/.venv/bin/python -m app.scripts.seed_system_data
exec /app/.venv/bin/python -m uvicorn app.main:app --host 0.0.0.0 --port 8000
