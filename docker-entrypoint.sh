#!/bin/bash
set -e

# BeanMind 5.0 Docker 容器入口脚本
# SQLite v5 表结构会在应用启动时自动初始化；空账本将在浏览器首次访问时进入 3 步建账向导。

echo "=========================================="
echo "🚀 BeanMind 5.0 容器启动中..."
echo "=========================================="

export PYTHONPATH=/home/app/project

DATA_DIR="${DATA_DIR:-/home/app/project/data}"
DB_FILE="${DATABASE_FILE:-${DATA_DIR}/beanmind.db}"
LEDGER_FILE="${LEDGER_FILE:-${DATA_DIR}/ledger/main.beancount}"
LOG_DIR="${LOG_DIR:-/home/app/project/logs}"

mkdir -p "$(dirname "$DB_FILE")" "$(dirname "$LEDGER_FILE")" "$LOG_DIR"

if [ -f "$LEDGER_FILE" ]; then
    echo "✅ 检测到已有账本: $LEDGER_FILE"
else
    echo "ℹ️ 未检测到账本文件，启动后访问页面将自动进入 3 步建账向导。"
fi

if [ -f "$DB_FILE" ]; then
    echo "✅ 检测到已有数据库: $DB_FILE"
else
    echo "ℹ️ 数据库将在应用启动时自动初始化: $DB_FILE"
fi

echo "🎉 准备就绪，正在启动 BeanMind 5.0..."
exec "$@"
