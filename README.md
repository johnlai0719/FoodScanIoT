# FoodScanIoT — 食品標示分析系統

拍下食品包裝的標示（或掃條碼），系統讀出成分與營養標示，對照衛福部食品添加物正面表列，
回傳添加物說明、Nutri-Score 健康評分，以及依使用者健康條件產生的提醒。

採 **App → Fog → Cloud** 三層架構：使用者的健康條件只留在手機本機，不會送上伺服器。

```
APP/      手機 App（Expo／React Native）
fog/      邊緣節點：快取、驗證、資料脫敏、轉發；Cloud 連不上時提供本機 OCR 降階結果
cloud/    雲端：分析 API、視覺辨識、添加物知識庫、管理後台
```

## cloud/ 裡面

| 路徑 | 內容 |
|---|---|
| `main.py`、`module_a`～`module_d` | 分析 API（FastAPI，對外 :3003）：成分與添加物比對、Nutri-Score 與每日參考值、食安事件（目前停用）、組裝回應 |
| `reader/` | 視覺辨識服務（:8180）：PP-OCR 定位 → 裁切 → HunyuanOCR 分區辨識 → 規則組裝欄位。**需要 GPU，跑在主機上，不在容器內** |
| `vision/` | 辨識模組（成分切分、營養表解析、裁切等），`reader/` 與 Fog 的本機 OCR 共用 |
| `seed_data/` | 添加物知識庫（804 筆）與廠商清單的初始資料 |
| `web/` | 添加物開放查詢平台與管理後台（React＋Vite） |
| `tests/contract/` | 跨層契約測試（純函式、不需資料庫或 API 金鑰），CI 每次 push 都跑 |

## 快速開始

```bash
# 契約測試（不需資料庫、不需 API 金鑰）
pytest

# 資料庫＋Cloud
cp cloud/.env.example cloud/.env        # 填入自己的資料庫連線與 API 金鑰
docker compose up -d
cd cloud && python db_init.py           # 建表並匯入添加物知識庫

# 視覺辨識服務（需 GPU）
python cloud/reader/service.py

# App
cd APP && npm install && npx expo start
```

`db_init.py` 會建立一個**僅供本機使用**的預設管理員帳號（`admin`／`admin123`），部署到本機以外之前務必修改。

Reader 現在會自行啟動及管理本機模型；升級前先停止舊 `start_models.py` 啟動器。
營養備援前會卸載 Hunyuan、完成後載回。輸入與請求容量限制見
[`cloud/reader/README.md`](cloud/reader/README.md)。

`.env` 已被 gitignore，每位開發者自行保管，**不可提交**。本 repo 不附資料庫備份。

## 延伸閱讀

- **`CLAUDE.md`**：讀程式碼看不出來、或看了會誤解的事——拓樸細節、跨層契約與負責強制的測試、已知陷阱、延遲與 VRAM 的關係。**改程式前先讀這份。**
- 研究與評估（辨識實驗、量化測試集、添加物知識庫建置管線）在另一個私人 repo `FoodScanIoT-research`，需要時向維護者索取權限。
- 設計討論與決策紀錄維護於 Obsidian。

## 技術組成

App：React Native（Expo）、NativeWind｜Fog：Node.js（Express）＋ Python（FastAPI）、SQLite｜
Cloud：FastAPI、PostgreSQL、SQLAlchemy｜辨識：PaddleOCR、HunyuanOCR（llama.cpp）｜對照：Qwen3.5-2B、Gemini 2.5 Flash

## 重點消融數據

[歷史消融實驗摘要與數據](research-results/ablation/README.md)：五階段管線消融及固定模型的整圖／裁切對照，含樣本數、信賴區間與來源雜湊。這些是歷史評估結果，不代表目前主線重新量測的效能。

### 無條碼照片的研究留存

Cloud 將通過食品標示檢查的無條碼掃描寫入 PostgreSQL。現有資料庫升級時，
先執行 `cloud/database_scripts/20261207_photo_scan_archive.sql`，再啟動新版 Cloud。
執行 `cloud/db_init.py` 時也會套用此建表檔。

`photo_scan_archive` 每次掃描存一份辨識 JSON、辨識後端、請求編號與時間。
`photo_scan_archive_images` 以 `scan_id` 關聯同一次掃描，並按 `image_index`
保存 App 上傳的圖片位元組及 SHA-256。整筆掃描與所有照片一起提交，重送相同請求
與照片會保留第一次已成功提交的樣本。圖片可用下列查詢取出。

```sql
SELECT s.scan_id, s.created_at, s.vision_backend, s.recognized,
       i.image_index, i.sha256, i.image_bytes
FROM photo_scan_archive AS s
JOIN photo_scan_archive_images AS i USING (scan_id)
ORDER BY s.created_at, s.scan_id, i.image_index;
```

`recognized` 是讀取器輸出，需經標註與審核才可當作訓練真值。
本機辨識模式的照片留在 Fog，照既有模式處理。
