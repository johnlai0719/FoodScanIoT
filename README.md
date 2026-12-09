# FoodScanIoT（PackMeow）— 智慧食品標示分析系統

拍下食品包裝標示或掃描條碼，系統自動辨識品名、成分與營養標示，對照衛福部食品添加物正面表列（804 筆），回傳添加物分類說明、Nutri-Score 健康評分、個人化飲食提醒，並結合 **PackMeow 白貓問答助理（RAG）** 與 **友善地圖（Friendly Map）** 協助日常選購。

系統採 **App → Fog → Cloud** 三層架構：使用者的健康條件（過敏原、慢性病等）僅保留於手機本機，不上傳至雲端伺服器。

---

## 專案目錄結構

```text
APP/               手機 App（Expo SDK 58 / React Native 0.88、NativeWind）
fog/               場域霧節點（Node.js Express + Python FastAPI + SQLite）
cloud/             雲端後端（FastAPI + PostgreSQL）、管理後台（React + Vite）與跨層契約測試
tools/             輔助工具與添加物 RAG 檢索服務（tools/additive_rag/）
research-results/  歷史消融實驗彙整數據與來源雜湊
```

### 核心模組一覽

| 層級 / 路徑 | 職責與主要功能 |
|---|---|
| `APP/` | 條碼與包裝拍照掃描、結果總覽與 `NutritionHealthBar`、成分與添加物分類瀏覽、PackMeow 白貓當前商品問答、區網自動探索 Fog |
| `fog/` | 場域快取（SQLite）、請求驗證、資料脫敏與轉發；當 Cloud 無法連線時自動切換至本機 `RapidOCR PP-OCRv6` 降階模式 |
| `cloud/main.py`、`module_a`～`module_d` | 核心分析 API（:3003）：成分解析與添加物比對、Nutri-Score 與營養標示可用性檢核、回應組裝 |
| `cloud/assistant_api.py` | PackMeow 白貓問答後端介面，串接 `tools/additive_rag/` 添加物知識庫 |
| `cloud/friendly_map.py` | 友善地圖（Friendly Map）API 與資料庫結構（詳見 [`cloud/FRIENDLY_MAP.md`](cloud/FRIENDLY_MAP.md)） |
| `cloud/photo_scan_archive.py` | 無條碼食品掃描紀錄與影像雜湊歸檔（PostgreSQL） |
| `cloud/reader/`、`cloud/vision/` | 辨識服務閘道與共用切分／營養解析模組（正式視覺與 OCR 推論部署於 AIStack 遠端服務，本機端僅作為橋接；另保留地端 `service.py` 與共用 `vision/` 邏輯） |
| `cloud/seed_data/` | 衛福部食品添加物正面表列（804 筆）與初始資料 |
| `cloud/web/` | 添加物開放查詢平台與管理後台（React + Vite） |
| `cloud/tests/contract/` | 跨層契約測試（不需外部 API 金鑰），由 GitHub Actions CI 自動驗證 |

---

## 快速開始

```bash
# 1. 執行跨層契約測試（不需外部 API 金鑰）
pytest

# 2. 啟動資料庫與 Cloud API
cp cloud/.env.example cloud/.env        # 填入資料庫連線與所需設定
docker compose up -d
cd cloud && python db_init.py           # 建表並匯入添加物知識庫

# 3. 啟動手機 App
cd APP && npm install && npx expo start
```

- `db_init.py` 會建立**僅供本機開發使用**的預設管理員帳號（`admin`／`admin123`），對外部署前務必修改。
- `.env` 已加入 `.gitignore`，請由開發者各自保管，切勿提交進版控。
- 現有 PostgreSQL 升級至包含友善地圖與無條碼照片歸檔的版本時，請執行 `cloud/db_init.py` 或套用 `cloud/database_scripts/` 內的 SQL 腳本。

---

## 延伸閱讀與文件

- [`CLAUDE.md`](CLAUDE.md)：系統拓樸、跨層契約、測試強制點與已知陷阱（開發前建議先閱讀）。
- [`cloud/FRIENDLY_MAP.md`](cloud/FRIENDLY_MAP.md)：友善地圖功能設計與 API 說明。
- [`cloud/reader/README.md`](cloud/reader/README.md)：Reader 服務介面、輸入上限與記憶體管理說明。
- [`research-results/ablation/README.md`](research-results/ablation/README.md)：歷史五階段管線消融與整圖／裁切對照實驗摘要。
- 完整辨識實驗、量化測試集與資料建置管線維護於私人研究庫 `FoodScanIoT-research`。

---

## 技術組成

- **App**：React Native 0.88（Expo SDK 58）、TypeScript、NativeWind
- **Fog（邊緣／霧節點）**：Raspberry Pi 5、Node.js（Express）、Python（FastAPI）、SQLite、RapidOCR（斷網降階）
- **Cloud（雲端）**：FastAPI、PostgreSQL、SQLAlchemy、React + Vite（管理後台）
- **辨識與問答**：AIStack 遠端辨識服務（PaddleOCR + YOLO 裁圖 + vLLM）、PackMeow 添加物 RAG 助理
