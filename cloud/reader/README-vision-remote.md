# Google Vision 與 AIStack Stage 2 reader

目前部署路徑為 Cloud Docker → 本機 `vision_cloud_remote.py:8180` → Google Vision
DOCUMENT_TEXT_DETECTION → SSH tunnel `18180` → AIStack `remote_vision_gateway.py:18580`
→ GPU YOLO26m-OBB 營養裁圖與 vLLM `127.0.0.1:8000`。OCR 全文、字座標、原圖與
SHA256 配對一併傳往遠端。vLLM 使用既有 Stage 2 BF16 模型。

這支 reader 與原有 `service.py` 共用 8180，兩者擇一啟動。Cloud 既有
`VISION_BACKEND=vlcrop`、`READER_URL=http://host.docker.internal:8180` 可直接使用。
白貓問答的本機 E4B 與 RAG 為另一組服務。

## 啟動

先將下列檔案放入 AIStack `/mnt/data/foodscaniot/online_reader/`：
`remote_vision_gateway.py`、`start_aistack_reader.py`。既有環境不可重裝／升級。

```powershell
scp cloud/reader/remote_vision_gateway.py cloud/reader/start_aistack_reader.py aistack:/mnt/data/foodscaniot/online_reader/
ssh aistack /mnt/data/foodscaniot/runtime/venv-vllm/bin/python /mnt/data/foodscaniot/online_reader/start_aistack_reader.py
python cloud/reader/start_vision_remote.py
Invoke-RestMethod http://127.0.0.1:8180/health
```

AIStack 啟動器保留 BF16、8192 context、0.60 GPU allocation、兩張圖片與
Gemma 相容 overrides，API 僅監聽 loopback。`max-num-seqs=16`，移除 enforce-eager，
`compilation-config` 為 `mode=0`、`cudagraph_mode=FULL`、capture sizes `[1,2,4,8,16]`，
關閉 torch.compile 但保留 CUDA Graph。既有編譯快取未刪除。可設定 `VLLM_EXECUTION=eager`
供下次啟動回復 eager；啟動器不會修改已在執行的服務。模型第一次啟動需要暖機，health 未就緒時
應查遠端 log。啟動器會重用既有服務，不會終止不健康的行程。

本機啟動器從 `FoodScan-mainline-cloud` 讀取既有 `API_SHARED_SECRET`，以子行程環境
傳給 bridge，不寫入原始碼／命令列。`GOOGLE_APPLICATION_CREDENTIALS` 可指定服務帳戶，
未指定時僅在 `D:/FoodScanIot/GoogleCloudVision` 恰有一份 service_account JSON 時自動選用。
`/read` 必須帶正確 `X-API-Key`。服務不會因遠端失敗改用 Gemini。

本機日誌與 PID 位於 `D:/FoodScanIot/output/vision-remote/`，包含 bridge、tunnel 與按
圖片雜湊儲存的 Vision OCR 快取。遠端日誌與 PID 位於 `online_reader/`，首次手動啟動
vLLM 的日誌為 `vllm_api.log`，啟動器後續啟動的日誌為 `vllm.log`。
本次 Graph 實測日誌為 `vllm_graph.log`、`gateway_gpu.log`；原始 eager 參數備份為
遠端 `online_reader/eager_launch_backup.json`。
目前是背景行程，尚未設定開機自動啟動。SSH agent 須先載入私鑰，斷線後可重跑本機
啟動器以重建 tunnel。

## 輸出與驗證邊界

營養沿用遠端 `archive/eval_stage2_vllm.py` 的 NUT_PROMPT，文字 prompt 以該檔為底稿調整，不讀取標註正解。文字輸出品名、
廠商、成分與包裝過敏原警語。營養輸出每100克／毫升與每份兩張表，缺值保留 null，
標示的 0 保留 0。YOLO 只取 cls 0、conf ≥ 0.30，最多兩張裁圖；無框時用最多兩張原圖。
份量、份數、品牌與認證不在這兩個 prompt 的範圍，目前回傳 null／空陣列。
有 JSON schema 檢查，但欄位合法不代表文字辨識一定正確。

文字路與「YOLO + 營養路」並行，非食品會捨棄預先運算的營養結果。食品的任一分支失敗
仍回服務錯誤，不用空資料冒充成功。YOLO 常駐 GPU 0，啟動時預熱；`REMOTE_YOLO_DEVICE=cpu`
可用 CPU 對照，`REMOTE_PARALLEL_BRANCHES=0` 可用串行對照。未刪減 prompt 或輸出欄位。

初步測試為同一張食品標示：快取 OCR 遠端首次約16.5秒，從 Docker 既有
`_read_via_reader` 入口含新 Google Vision 呼叫約14.7秒，其中 Vision約0.6秒、
遠端約13.9秒。這是單張 smoke test，並非平均／P95或完整 App UI 驗收；未寫入商品資料庫。
`output/vision-remote/cloud-smoke.json`、`cached-smoke.json` 保存結果。

2026-11-24 優化後，同張圖片 Vision 快取、模型前綴／影像快取可重用的三次請求為
2.460、2.444、2.262 秒，輸出資料欄位與先前15.605秒那次完全相同。YOLO 含裁圖為
0.321、0.116、0.112 秒。結果存於 `graph-parallel-smoke.json`。
另外以固定隨機種子42從 train/images 抽兩張圖片，均未命中 Vision OCR 快取，包含新
Google Vision 呼叫的完整請求為1.607、2.023秒，結果存於 `graph-fresh-vision-smoke.json`。
這些均為小樣本逐筆 smoke test，不代表跨商品平均延遲、P95或品質已全面驗收。
CUDA Graph、GPU YOLO、並行與 seqs 上限一起修改，不能由此推定各項獨立加速倍率。

本機測試：`python -m unittest discover -s cloud/reader -p test_vision_cloud_remote.py`
遠端測試：將 `test_remote_vision_gateway.py` 放到同目錄，再用 `.venv-transformers/bin/python`
執行。測試涵蓋驗證、故障不呼叫付費 OCR、快取、座標保留、圖片配對及零值／缺值區別。

## 2026-11-24 文字解碼設定對照

使用最近三份已快取的 OCR（655、832、1441 字），模型、prompt、完整輸出欄位與
temperature=0、repetition_penalty=1.08 均固定。每份先暖機，再逐筆量兩次，沒有 Google
呼叫或商品資料庫寫入。下列為這六次文字請求的中位數，非跨商品的效能統計：

| 設定 | 中位數 | 相對原設定的輸出變動 |
|---|---:|---|
| 原本 mode=0 + FULL Graph | 2.682 秒 | 基準 |
| ngram 推測解碼，5 tokens | 1.644 秒 | 三份中一份成分文字不同 |
| mode=3 + FULL_AND_PIECEWISE + interactivity | 2.510 秒 | 同一份成分文字不同 |
| 同上並保留 custom_ops=all | 2.754 秒 | 三份均一致，但略慢 |

ngram 在這版 vLLM 會停用 async scheduling；原圖的兩路並行完整 Cloud 請求另測兩次為
13.226、14.015 秒。不能只根據文字單路變快就部署。一般編譯版同圖完整 Cloud 為
2.028、1.939、1.905 秒，但因上述文字差異未保留。輸出一致也不代表辨識內容已經
與人工正解驗證；此輪只比較設定，不宣稱辨識準確率。

三組候選均未通過「加速且保持測試輸出一致」條件，已回復原本 mode=0 + FULL Graph、
async scheduling、16 seqs、兩路並行與 GPU YOLO。該輪沒有改 prompt／模型／輸出欄位，沒有
升級套件或刪除既有編譯快取。啟動腳本預設仍是原本 graph 設定。
資料在 `D:/FoodScanIot/output/vision-remote/text_settings_summary.json` 與
`text_bench_{baseline,ngram5,compile,compile_custom}.json`。

## List-only 成分試驗

依使用者要求，現在 gateway 預設 `REMOTE_INGREDIENTS_MODE=list_only`。文字模型只輸出
is_food_label、name、manufacturer、ingredients_list、allergy_warning，拒絕同時輸出
ingredients_raw。相容欄位 ingredients_raw 由程式用「、」串接 List，並以
`_meta.ingredients_raw_is_reconstructed=true` 標明不是逐字原文。空清單仍回 null。
括號內複方項目不由程式再次切割。原模式可設定 `REMOTE_INGREDIENTS_MODE=raw_and_list`
後重啟 gateway 回復，無需重啟 vLLM。模型與執行參數沿用原本 Graph 版。

三份 OCR 各暖機後量兩次，代表耗時約 2.96→1.69、2.68→1.55、1.21→0.78 秒，
生成 token 約 494→282、450→254、205→127。兩份 List 的分組／用字與原模式不同。
另外原圖端到端完整 Cloud 三次為1.802、1.913、1.713秒，Vision OCR命中快取；
品名、營養、過敏原警語、健康分數一致，但添加物比對結果不完全一致：原先可比對的
脂肪酸甘油酯因 List 留下 OCR 錯字而未比對到。調整允許明顯 OCR 校字的 prompt 後，
該筆錯字仍存在。因此目前是依要求提供的速度／品質試驗，不宣稱準確率不變或已完成
正式品質驗收。不能將串接的 raw 當作原始標示真值。

結果保存在 `text_bench_list_only.json`、`text_bench_list_only_v2.json`、
`cloud-list-only-smoke.json`。後者是第一版 List prompt 的完整 Cloud 測試。
