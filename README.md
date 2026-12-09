# FoodScanIoT — 智慧食品標示分析系統

拍下食品包裝標示或掃描條碼，系統自動辨識品名、成分與營養標示，對照衛福部食品添加物正面表列（804 筆），回傳添加物分類說明、Nutri-Score 健康評分、個人化飲食提醒，並結合 **白貓問答助理（RAG）** 協助日常選購。

系統採 **App → Fog → Cloud** 三層架構：使用者的健康條件（過敏原、慢性病等）僅保留於手機本機，不上傳至雲端伺服器。

---

## 專案目錄結構

```text
APP/               手機 App（Expo SDK 58 / React Native 0.88、NativeWind）
fog/               場域霧節點（Node.js Express + Python FastAPI + SQLite）
cloud/             雲端後端（FastAPI + PostgreSQL）、管理後台（React + Vite）與跨層契約測試
tools/             輔助工具與添加物 RAG 檢索服務（tools/additive_rag/）
```

### 核心模組一覽

| 層級 / 路徑 | 職責與主要功能 |
|---|---|
| `APP/` | 條碼與包裝拍照掃描、結果總覽與 `NutritionHealthBar`、成分與添加物分類瀏覽、白貓當前商品問答、區網自動探索 Fog |
| `fog/` | 場域快取（SQLite）、請求驗證、資料脫敏與轉發；當 Cloud 無法連線時自動切換至本機 `RapidOCR PP-OCRv6` 降階模式 |
| `cloud/main.py`、`module_a`～`module_d` | 核心分析 API（:3003）：成分解析與添加物比對、Nutri-Score 與營養標示可用性檢核、回應組裝 |
| `cloud/assistant_api.py` | 白貓問答後端介面，串接 `tools/additive_rag/` 添加物知識庫 |
| `cloud/photo_scan_archive.py` | 無條碼食品掃描紀錄與影像雜湊歸檔（PostgreSQL） |
| `cloud/reader/`、`cloud/vision/` | 辨識服務閘道與共用切分／營養解析模組（正式視覺與 OCR 推論部署於 AIStack 遠端服務，本機端僅作為橋接；另保留地端 `service.py` 與共用 `vision/` 邏輯） |
| `cloud/seed_data/` | 衛福部食品添加物正面表列（804 筆）與初始資料 |
| `cloud/web/` | 添加物開放查詢平台與管理後台（React + Vite） |
| `cloud/tests/contract/` | 跨層契約測試（不需外部 API 金鑰），由 GitHub Actions CI 自動驗證 |

---

## 快速開始（運算與資料庫分離部署）

正式環境將**資料庫／API**與**GPU 辨識運算**拆開部署，互不綁死：

### 節點 A：資料庫與 Cloud API（無 GPU 主機，如學校常駐電腦）
只需安裝 Docker，不需 GPU 也不需本機 Python 環境：
```bash
cp cloud/.env.example cloud/.env        # 填入設定；READER_URL 指向 SSH Tunnel 轉發埠
docker compose up -d                    # 自動建表、匯入 804 筆添加物並建立 photo_scan_archive

# （選配）拉取白貓 RAG 索引與 Embedding 模型
python tools/bootstrap_assets.py --profile rag
```

### 節點 B：GPU 辨識運算節點（AIStack）
專責 vLLM（Gemma 4 E4B）＋ YOLO26m-OBB 推論，與資料庫完全分離（詳見 [`cloud/reader/aistack/README.md`](cloud/reader/aistack/README.md)）：
```bash
# 1. 拉取私有模型權重（需 LAB1705A 成員的 HF_TOKEN）
HF_TOKEN=hf_xxx python tools/bootstrap_assets.py --profile aistack

# 2. 重建虛擬環境並套用 Gemma 4 修補（首次或容器重建時）
bash cloud/reader/aistack/setup_aistack_env.sh

# 3. 啟動 AIStack 線上辨識服務（vLLM :8000 + Gateway :18580）
/mnt/data/foodscaniot/runtime/venv-vllm/bin/python /mnt/data/foodscaniot/online_reader/start_aistack_reader.py
```
在節點 A 建立 SSH Tunnel 將 AIStack `:18580` 映射至本機即可串接。*(註：`cloud/reader/service.py` 為早期單機地端 GPU 方案，保留供契約測試，正式部署採 AIStack 遠端運算。)*

### 節點 C：手機 App 與契約測試
```bash
# 手機 App（Expo SDK 58）
cd APP && npm install && npx expo start

# 跨層契約測試（不需資料庫或外部 API 金鑰）
pytest
```

- `db_init.py` 會在容器首次啟動時自動建立**僅供本機開發使用**的預設管理員帳號（`admin`／`admin123`），對外部署前務必修改。
- `.env` 已加入 `.gitignore`，請由開發者各自保管，切勿提交進版控。

---

## 外部大檔案與自動安裝

大型模型權重與預建 RAG 索引不直接進 Git，而是採分散存放並由 [`assets_manifest.json`](assets_manifest.json) 與 [`tools/bootstrap_assets.py`](tools/bootstrap_assets.py) 統一自動拉取：

| 資產 | Profile | 存放平台 | 缺少時的影響 |
|---|---|---|---|
| 白貓 RAG 預建索引（`tools/additive_rag/index/`） | `rag` | **GitHub Releases** | 白貓問答無法使用離線語料與語意檢索 |
| Embedding 模型（`intfloat/multilingual-e5-small`） | `rag` | **Hugging Face Hub** | 首次執行自動下載至 `tools/additive_rag/model_cache/` |
| `gemma4-e4b-zhtw-ocr-ft-v2-bf16` 權重 | `aistack` | **Hugging Face Hub（`LAB1705A` Private）** | AIStack vLLM 無法啟動辨識服務（需組織成員 `HF_TOKEN`） |
| `yolo_obb_2cls/weights/best.pt` 權重 | `aistack` | **Hugging Face Hub（`LAB1705A` Private）** | AIStack Gateway 無法執行營養標示裁圖（需組織成員 `HF_TOKEN`） |
| 176 案凍結評測集（`eval_176`） | `datasets` | **Hugging Face Datasets（`LAB1705A` Private）** | 僅重現評測實驗時需要（需組織成員 `HF_TOKEN`） |
| Stage 1 YOLO-OBB + Stage 2 SFT 訓練集（`train_datasets`） | `datasets` | **Hugging Face Datasets（`LAB1705A` Private）** | 僅重現模型訓練時需要（需組織成員 `HF_TOKEN`，已與評測集 SHA-256 去重） |

```bash
# 查看目前外部資產就緒狀態
python tools/bootstrap_assets.py --list

# 僅安裝白貓 RAG 索引與 Embedding 模型
python tools/bootstrap_assets.py --profile rag

# 僅安裝 AIStack 模型權重（LAB1705A Private repo，需先設定 HF_TOKEN）
HF_TOKEN=hf_xxx python tools/bootstrap_assets.py --profile aistack

# 拉取訓練與 176 案凍結評測資料集（LAB1705A Private repo，需先設定 HF_TOKEN）
HF_TOKEN=hf_xxx python tools/bootstrap_assets.py --profile datasets
```

> 註：Fog 端的 `RapidOCR PP-OCRv6 small` ONNX 模型會在第一次暖機時自動下載；衛福部 804 筆添加物初始資料已內建於 `cloud/seed_data/reference_seed.sql`，不需額外下載。

---

## 延伸閱讀與文件

- [`CLAUDE.md`](CLAUDE.md)：系統拓樸、跨層契約、測試強制點與已知陷阱（開發前建議先閱讀）。
- [`cloud/reader/README.md`](cloud/reader/README.md)：Reader 服務介面、輸入上限與記憶體管理說明。
- 完整辨識實驗、量化測試集與資料建置管線維護於私人研究庫 `FoodScanIoT-research`。

---

## 技術組成

- **App**：React Native 0.88（Expo SDK 58）、TypeScript、NativeWind
- **Fog（邊緣／霧節點）**：Raspberry Pi 5、Node.js（Express）、Python（FastAPI）、SQLite、RapidOCR（斷網降階）
- **Cloud（雲端）**：FastAPI、PostgreSQL、SQLAlchemy、React + Vite（管理後台）
- **辨識與問答**：AIStack 遠端辨識服務（PaddleOCR + YOLO 裁圖 + vLLM）、添加物 RAG 問答助理
