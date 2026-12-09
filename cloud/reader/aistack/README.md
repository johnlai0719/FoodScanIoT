# AIStack 遠端視覺辨識服務重現指南

本目錄保存 AIStack（NVIDIA H200 NVL）上 `online_reader` 視覺辨識服務的**環境鎖檔、關鍵修補與重建腳本**，不含大型模型權重、資料集或機密金鑰。

## 目錄內容

| 檔案 | 說明 |
|---|---|
| `setup_aistack_env.sh` | 一鍵重建 `runtime/venv-vllm`（Python 3.12 + CUDA 12.8）並自動套用 Gemma 4 修補 |
| `requirements.vllm.lock.txt` | AIStack 實機鎖定的 181 筆套件版本（含 `vllm==0.19.0`、`torch==2.10.0+cu128`、`transformers==5.23.0`、`ultralytics`） |
| `overrides.txt` | 覆寫 `transformers==5.23.0`（上游 `vllm==0.19.0` metadata 限制 `<5`，需覆寫才能載入 Gemma 4） |
| `patches/vllm_gemma4_knorm.patch` | 修補 `vllm/model_executor/models/gemma4.py`：`KV-sharing` 層的 `k_norm` 不含可學習權重，避免載入微調 checkpoint 時報錯 |

對應的線上執行程式位於上層目錄：
- [`../remote_vision_gateway.py`](../remote_vision_gateway.py)（GPU YOLO26m-OBB 裁圖 + 並行呼叫 vLLM，監聽 `127.0.0.1:18580`）
- [`../start_aistack_reader.py`](../start_aistack_reader.py)（依序啟動 vLLM `:8000` 與 Gateway `:18580`）
- [`../test_remote_vision_gateway.py`](../test_remote_vision_gateway.py)（Gateway 單元測試）

---

## AIStack 磁碟目錄契約

遠端持久化根目錄預設為 `/mnt/data/foodscaniot`（可透過 `FOODSCAN_REMOTE_ROOT` 覆寫）：

```text
/mnt/data/foodscaniot/
├── online_reader/     # 線上服務入口（remote_vision_gateway.py、start_aistack_reader.py）
├── runtime/           # 持久化 Python 虛擬環境（venv-vllm）
├── models/            # 模型權重（不進 Git）
│   └── gemma4-e4b-zhtw-ocr-ft-v2-bf16/
├── tfda-pilot/        # YOLO OBB 權重（不進 Git）
│   └── full/runs_yolo/yolo_obb_2cls/weights/best.pt
├── .venv-paddlex/     # PaddleX / PP-OCRv6 環境（見下方說明）
└── experiments/       # 實驗腳本與紀錄
```

---

## 重建步驟（容器重開或換機時）

### 1. 部署線上腳本與重現檔

```bash
ssh aistack "mkdir -p /mnt/data/foodscaniot/online_reader"
scp cloud/reader/remote_vision_gateway.py \
    cloud/reader/start_aistack_reader.py \
    cloud/reader/test_remote_vision_gateway.py \
    aistack:/mnt/data/foodscaniot/online_reader/
```

### 2. 建立 `runtime/venv-vllm` 並套用 Gemma 4 修補

若 `/mnt/data/foodscaniot/runtime/venv-vllm` 尚不存在（或需重建），將本目錄複製至遠端並執行：

```bash
scp -r cloud/reader/aistack aistack:/mnt/data/foodscaniot/runtime/repro
ssh aistack "bash /mnt/data/foodscaniot/runtime/repro/setup_aistack_env.sh"
```

> **注意**：若既有 `runtime/venv-vllm` 已正常運作，請勿隨意升級或重裝套件。

### 3. 啟動 vLLM 與 Gateway

```bash
ssh aistack "/mnt/data/foodscaniot/runtime/venv-vllm/bin/python /mnt/data/foodscaniot/online_reader/start_aistack_reader.py"
```

`start_aistack_reader.py` 會以以下固定組態啟動：
- **vLLM (`127.0.0.1:8000`)**：
  - 模型：`/mnt/data/foodscaniot/models/gemma4-e4b-zhtw-ocr-ft-v2-bf16`
  - 精度與上下文：`--dtype bfloat16 --max-model-len 8192 --gpu-memory-utilization 0.60 --max-num-seqs 16`
  - CUDA Graph：`--compilation-config '{"mode": 0, "cudagraph_mode": "FULL", "cudagraph_capture_sizes": [1, 2, 4, 8, 16]}'`（若需退回 eager 模式可設 `VLLM_EXECUTION=eager`）
  - 多模態與 Gemma 4 覆寫：`--limit-mm-per-prompt '{"image": 2, "video": 0, "audio": 0}'` 與 `--hf-overrides '{"text_config": {"allow_global_per_layer_attribute_access": true, "global_head_dim": 512}}'`
- **Gateway (`127.0.0.1:18580`)**：載入 GPU YOLO26m-OBB（`yolo_obb_2cls/weights/best.pt`），並行處理文字解析與營養標示裁圖。

### 4. 健康檢查與本機 SSH Tunnel

```bash
# 遠端健康檢查
ssh aistack "curl -sf http://127.0.0.1:8000/health && echo 'vLLM OK' && curl -sf http://127.0.0.1:18580/health"

# 執行 Gateway 單元測試
ssh aistack "cd /mnt/data/foodscaniot/online_reader && /mnt/data/foodscaniot/runtime/venv-vllm/bin/python -m unittest test_remote_vision_gateway.py"

# 本機建立 SSH Tunnel（將遠端 18580 映射至本機 18180）
ssh -N -L 127.0.0.1:18180:127.0.0.1:18580 aistack
```

---

## 目前進度備註（PP-OCRv6 整合）

- AIStack 端已備妥 `.venv-paddlex` 與 `PP-OCRv6_medium_det` / `PP-OCRv6_medium_rec`（於 `experiments/20261129_yolo_ppocr_nutrition/` 驗證），但尚未直接接進 `online_reader/remote_vision_gateway.py` 的 `/read` 端點。
- 後續將 PP-OCRv6 正式接入 `remote_vision_gateway.py` 後，本機端只需純轉發影像與回應，不需在本地執行任何 OCR。
