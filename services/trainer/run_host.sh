#!/usr/bin/env bash
# 主机独立训练 worker 启动器（Docker GPU 不可用时的推荐路径）。
# 默认使用仓库内 .venvs/trainer 薄环境：API 依赖装在自己 site-packages，
# 经 .pth 只读继承已验证研究栈（torch 2.8.0+cu128 / transformers 4.57.6），
# 研究 venv /root/liuli_art_train_code/.venv 全程不被修改。
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
VENV="${TRAINER_API_VENV:-$ROOT/.venvs/trainer}"
# runner 子进程默认也用薄环境解释器；可用 TRAINER_PYTHON 显式改指研究 venv
TRAINER_PYTHON="${TRAINER_PYTHON:-$VENV/bin/python}"
TRAINER_DATA_DIR="${TRAINER_DATA_DIR:-$ROOT/data}"
TRAINER_BIND="${TRAINER_BIND:-127.0.0.1}"
TRAINER_PORT="${TRAINER_PORT:-8077}"

if [[ -z "${TRAINER_TOKEN_FILE:-}" ]]; then
  echo "缺少 TRAINER_TOKEN_FILE（指向一行纯 token 的文件，权限建议 600）" >&2
  exit 2
fi
if [[ ! -x "$VENV/bin/uvicorn" ]]; then
  echo "薄 API 环境不存在：$VENV" >&2
  echo "请先用研究栈 Python 建薄环境（见 docs/training/worker-service.md），或设 TRAINER_API_VENV" >&2
  exit 2
fi
if [[ ! -x "$TRAINER_PYTHON" ]]; then
  echo "TRAINER_PYTHON 不可执行：$TRAINER_PYTHON（runner 子进程需要 torch/transformers 4.57.6）" >&2
  exit 2
fi
if [[ ! -d "$TRAINER_DATA_DIR" ]]; then
  echo "TRAINER_DATA_DIR 不存在：$TRAINER_DATA_DIR" >&2
  exit 2
fi

export TRAINER_DATA_DIR TRAINER_BIND TRAINER_PORT TRAINER_TOKEN_FILE TRAINER_PYTHON
export PYTHONPATH="$ROOT"
cd "$ROOT"
echo "trainer 绑定 $TRAINER_BIND:$TRAINER_PORT（仅环回/私网，勿对公网发布）"
echo "runner 解释器：$TRAINER_PYTHON · 数据根：$TRAINER_DATA_DIR"
exec "$VENV/bin/uvicorn" services.trainer.api:app \
  --host "$TRAINER_BIND" --port "$TRAINER_PORT" --workers 1
