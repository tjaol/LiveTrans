#!/bin/sh
# 启动 LiveTrans 本地服务（macOS）。第一次运行会创建 .venv 并安装依赖。
#   ./start.sh                  前台运行（Ctrl+C 退出）
#   ./start.sh --reset-pairing  重装扩展后清除配对
cd "$(dirname "$0")" || exit 1

if [ ! -f .venv/.installed ]; then
  PY=""
  for c in python3.13 python3.12 python3.11 python3; do
    if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then
      PY=$(command -v "$c"); break
    fi
  done
  if [ -z "$PY" ]; then
    echo "需要 Python 3.11 或更新版本（系统自带的 python3 太旧）。"
    echo "安装：https://www.python.org/downloads/macos/ 或 brew install python@3.13"
    exit 1
  fi
  echo "第一次运行：正在创建虚拟环境并安装依赖（用 $PY）……"
  rm -rf .venv
  "$PY" -m venv .venv && .venv/bin/python -m pip install -q -r requirements.txt || {
    echo "安装失败，请检查网络后重试。"; exit 1; }
  touch .venv/.installed
fi
exec .venv/bin/python -m livetrans "$@"
