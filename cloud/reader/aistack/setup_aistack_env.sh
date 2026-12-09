#!/usr/bin/env bash
# Reconstruct the persistent AIStack vLLM + YOLO reader runtime environment.
# Usage (on AIStack):
#   bash setup_aistack_env.sh
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="${FOODSCAN_REMOTE_ROOT:-/mnt/data/foodscaniot}"
RUNTIME_DIR="${ROOT}/runtime"
VENV_DIR="${RUNTIME_DIR}/venv-vllm"
PYTHON_BIN="${FOODSCAN_PYTHON_BIN:-/mnt/data/aicup-runtime/python/cpython-3.12.3-linux-x86_64-gnu/bin/python3.12}"
UV_BIN="${FOODSCAN_UV_BIN:-/mnt/data/aicup-runtime/tools/uv}"

if ! command -v "${UV_BIN}" >/dev/null 2>&1; then
  UV_BIN="uv"
fi

echo "[1/3] Creating virtual environment at ${VENV_DIR}"
mkdir -p "${RUNTIME_DIR}"
"${UV_BIN}" venv --python "${PYTHON_BIN}" "${VENV_DIR}"

echo "[2/3] Installing locked dependencies (vllm==0.19.0, torch==2.10.0+cu128, transformers==5.23.0)"
"${UV_BIN}" pip install \
  --python "${VENV_DIR}/bin/python" \
  --override "${SCRIPT_DIR}/overrides.txt" \
  --extra-index-url https://download.pytorch.org/whl/cu128 \
  -r "${SCRIPT_DIR}/requirements.vllm.lock.txt"

echo "[3/3] Applying Gemma 4 KV-sharing k_norm patch to vLLM"
GEMMA4_PY="$("${VENV_DIR}/bin/python" -c 'import vllm.model_executor.models.gemma4 as m; print(m.__file__)')"
if grep -q 'num_kv_shared_layers' "${GEMMA4_PY}"; then
  echo "  -> Patch already present in ${GEMMA4_PY}"
else
  cp "${GEMMA4_PY}" "${GEMMA4_PY}.unpatched"
  patch -p1 -d "$(dirname "$(dirname "$(dirname "$(dirname "${GEMMA4_PY}")")")")" \
    < "${SCRIPT_DIR}/patches/vllm_gemma4_knorm.patch"
  echo "  -> Patched ${GEMMA4_PY} (backup saved at ${GEMMA4_PY}.unpatched)"
fi

echo "Done. Start the reader with:"
echo "  ${VENV_DIR}/bin/python ${ROOT}/online_reader/start_aistack_reader.py"
