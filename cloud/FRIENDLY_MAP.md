# 喵友善地圖（本機第一版，2026-11-24）

App 掃描頁新增「喵友善地圖」入口，含綜合／喵看過／喵友善三種檢視、附近商店、
商店詳情、商品資訊、單次定位、手動新增公開商店與逐次掃描分享授權。
原生地圖使用 Expo SDK 58 對應的 react-native-maps；定位使用 expo-location，
僅要求前景授權，不訂閱或保存移動軌跡。網頁使用 OSM 嵌入地圖及商店清單。

原生 SDK 依 [Expo 官方文件](https://docs.expo.dev/versions/latest/sdk/map-view/) 可於
Expo Go 測試；正式打包到商店時的 Google Maps 金鑰設定尚未涵蓋於這次驗收。

## 實作與界線

- 友善分數、分數信心與未掃描商品預測均回 null；沒有校準權重或預測模型。
- 亮度、高亮像素比例、邊緣變異為照片代理指標，不是現場照度、反光或曲率的直接量測。
  目前文字可讀性與曲面影響顯示「尚無可用量測」，不捏造資料。
- 環境成功率只計新照片實際辨識；快取命中不列入，避免將快取覆蓋度混成拍攝環境品質。
- 商店資訊顯示歷史紀錄，不代表即時庫存或食品安全。
- 定位不是必要條件：可移動地圖、以中心點或長按新增公開商店。掃描不附 GPS，僅在同意
  後傳公開 store_id；不傳身分或健康設定。分享開關每次分析後會關閉。
- 商品縮圖需額外同意，並由使用者確認照片僅有包裝。後端只儲存最多240px、去除 EXIF
  的 JPEG，不公開原始照片。無授權縮圖時顯示包裝圖示。

## 資料庫

已先盤點既有 products、scan_uploads、Fog cache；沒有 Store/商店統計實體。
沿用 products.barcode，新增三張表與兩個衍生 view，沒有複製商品主檔：

| 物件 | 用途 |
|---|---|
| map_stores | 公開商店位置、名稱、地址、來源與外部place ID |
| map_scan_events | 經同意的去識別化掃描結果、快取命中、新照片試驗、品質代理值 |
| shared_recognition_cache | 全域 GTIN 對應的產品轉錄、資料版本、到期日、包裝核對token及可選縮圖 |
| map_product_store_relations | 依事件衍生的商品／商店關聯、觀察次數及日期 |
| map_store_statistics | 依事件衍生的商店統計，避免另維護一套計數 |

啟動時執行 `database_scripts/20261124_friendly_map.sql` 的增量 migration。
若地圖 migration 不可用，原食品辨識仍可啟動。地圖自身的 API 會需要資料庫可用。
沒有將歷史 scan_uploads 自動關聯商店，也沒有回填虛構地點或評分。

## 有效樣本與公開政策

初期政策不是經驗證的品質評分規則：

- 商店彙總至少10筆有效掃描、跨3個UTC日期才公開。
- 個別商品紀錄另需至少3次、跨2個UTC日期，且商店本身已達門檻。
- 同一商店、同一商品每15分鐘最多記一次；無GTIN則使用該次影像內容雜湊去重。
  雜湊不作跨商店的使用者識別，也不以地點判定商品相同。
- 成功且有health_score的結果，以及確有食品影像轉錄但因資料不足未成功的試驗，
  才視為有效。服務不可用及非食品照片不納入環境成功率。
- TEST、X-Tester-Id請求不寫共享快取或商店統計。測試資料只在隔離schema中建立並移除。
- 命中率＝這些經同意、去重的有效掃描中，伺服器確認命中的次數／有效掃描總數。
  不是下次成功率。樣本不足回null，不以0%填補。
- 公開更新／觀察時間只到日期，不提供逐筆事件或移動軌跡。

## 共享快取流程

新App以 `X-Map-Scan: 1` 搭配 map_context 明確啟用；舊App原路徑維持不變。
共有版本由 `RECOGNITION_CACHE_VERSION` 設定，預設對應目前Stage2/list prompt v2。
模型、提示詞或資料契約變更時必須改版本。僅與現行版本相同、未超過24小時到期日、
通過既有辨識／計分閘門且有可靠GTIN的轉錄可重用；既有products資料不直接冒充有效快取。

1. App以合法GTIN查詢快取，顯示名稱、廠商、成分、營養及到期資訊。
2. 使用者確認與手上包裝一致，才帶package_token與package_confirmed。
3. Cloud再次驗證GTIN校驗碼、資料版本、token與到期日。
4. 命中時直接以儲存的產品轉錄進既有比對／評分流程，不呼叫OCR/VLM。
5. 未命中／包裝未核對時，有照片則重新辨識；無照片則提示補拍，不偷偷用舊商品紀錄。
6. 結果回傳後以BackgroundTasks寫快取及經授權的商店統計；不保存個人化結果JSON。

快取key與商店無關，可跨商店重用。`X-Bypass-Cache: 1`會確實略過共享快取。
用戶端傳cached_result的地圖請求會被拒絕，cache_hit及品質值由伺服器產生，不接受上報數字。
資料是機器轉錄，不等於人工審定。快取可減少重複推論，但不能消除原辨識模型的錯誤。

## API（沿用既有Cloud金鑰）

| 方法與路徑 | 用途 |
|---|---|
| POST /api/map/stores/nearby | lat/lon/radius_m，查已知公開商店；discover=true才查外部來源 |
| POST /api/map/stores | 以使用者選定的位置新增公開商店，要求public_place_confirmed |
| GET /api/map/stores/{store_id} | 門檻控管的統計與商品紀錄 |
| GET /api/map/products/{barcode} | 既有商品主檔資訊，不觸發辨識 |
| GET /api/map/cache/{barcode} | 有效快取、產品核對資料與包裝token |
| GET /api/map/cache/{barcode}/thumbnail | 經額外同意的去EXIF縮圖 |
| POST /api/analyze | 原食品分析，加map_context及X-Map-Scan為選用功能 |

map_context包含use_shared_cache、package_token、package_confirmed、store_id、
share_store_observation、consent_version=store-share-v1、share_product_thumbnail。
Cloud回傳 `X-Cache: SHARED-HIT/SHARED-MISS`，不改食品結果的頂層欄位集合。

Fog已補上map_context白名單脫敏與轉發。地圖掃描略過舊Fog讀快取，讓Cloud負責版本與
包裝核對；本機OCR模式不轉發。既有非地圖掃描仍沿原Fog快取／備援路徑。
本機Fog TypeScript build與脫敏測試通過；遠端Fog目前無法連線，未部署或做實機驗收。

## 商店來源與網路限制

商店探索使用[OSM列出的公開Overpass服務](https://wiki.openstreetmap.org/wiki/Overpass_API#Public_Overpass_API_instances)，
預設 `https://overpass.private.coffee/api/interpreter`，可用 `MAP_OVERPASS_URL` 改為受控服務。
只查半徑最多3公里、最多80筆食品零售點，圓心先約化到0.001度。
單一外部查詢併發、成功區域快取1小時、失敗退避60秒、最多256個區域快取。
標示OSM來源及ODbL，不將公開商店位置視為曾有掃描紀錄。

本機商店圖資API連線實測遇到406或逾時；網頁OSM嵌入底圖可載入，但不能據此宣稱
自動附近商店查詢已端到端成功。API會保留既有商店並回警示，原生手機另由Google/Apple
提供底圖。可在原生地圖長按新增已知公開商店。未以假資料填補外部來源失敗。
這個公開來源不是正式商用SLA；大量使用需選擇符合用量政策的受控來源。

## 本機部署與驗證

目前Cloud容器含其他分支的OCR/demo增強，未以本分支main.py整檔覆蓋。
`patch_friendly_map_runtime.py`只對現有main插入8行hooks，保留其他行為；原檔備份在
`D:/FoodScanIot/output/friendly-map/cloud_live_main_pre_deploy.py`。地圖模組與migration
已載入本機Cloud，Expo已能提供新Android bundle。若重建容器，應從含本功能的分支建置，
或依相同窄範圍patch流程部署，不能期待docker cp內容在重建後仍存在。

測試指令：

```powershell
python cloud/tests/contract/test_friendly_map.py
# 若有 MAP_TEST_DATABASE_URL，另執行隔離PostgreSQL schema測試；不是使用public表造測試資料。
cd APP
npm test -- --runInBand
npm run typecheck:app
cd ../fog
npm run build
```

App測試89項、地圖後端22項、實際App入口型別檢查與原生Android打包已通過。地圖後端另測授權、
去重、公開門檻、跨店快取、版本／到期／包裝核對、跳過辨識及縮圖授權。
整套舊契約測試有5項仍依賴重構前結果頁原始碼位置，這些失敗在本分支原始HEAD也存在；
不將它們記為通過。完整typecheck仍涵蓋未使用的Expo模板並有既有缺依賴錯誤，
typecheck:app則涵蓋真正App入口的所有相依模組及原生地圖檔案。
手機實機的地圖手勢／系統定位授權仍需用Expo Go確認，未以網頁測試冒充原生驗收。
