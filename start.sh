#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

VENV_PY=".venv/bin/python"
if [ ! -x "$VENV_PY" ]; then
  if command -v python3 >/dev/null 2>&1; then
    SYS_PY="python3"
  elif command -v python >/dev/null 2>&1; then
    SYS_PY="python"
  else
    echo "未检测到 python3 / python，请先安装 Python 3.12 及以上版本。" >&2
    exit 1
  fi
  echo "[setup] 未检测到 .venv，正在创建虚拟环境并安装依赖..."
  "$SYS_PY" -m venv .venv
  "$VENV_PY" -m pip install -e .
fi

if [ ! -f ".env" ]; then
  if [ -f ".env.example" ]; then
    cp .env.example .env
    echo "[setup] 已自动生成 .env，请先填写 LLM_API_KEY 等配置后重新运行 ./start.sh"
  else
    echo "[setup] 缺少 .env 配置文件，请先创建并填写 LLM_API_KEY / LLM_BASE_URL / MODEL。" >&2
  fi
  exit 2
fi

exec "$VENV_PY" -m app "$@"
