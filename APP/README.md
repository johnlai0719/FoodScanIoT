# 包裝喵懂 PackMeow

This is an [Expo](https://expo.dev) project created with [`create-expo-app`](https://www.npmjs.com/package/create-expo-app).

包裝喵懂 PackMeow 目前使用 **Expo SDK 58（React Native 0.88）**。手機實機預覽請使用支援 SDK 58 的 Expo Go，或使用以 SDK 58 建立的開發版。

## 手機白貓問答（Tailscale，2026-11-24）

目前 App 白貓以 `constants/endpoints.ts` 的 ASSISTANT_URL 呼叫現有 Cloud：
`POST http://100.119.217.100:3003/api/assistant/ask`，帶既有 X-API-Key。
手機需開啟 Tailscale 並連入相同 tailnet，再於 Expo Go 重新載入 App。
原有僅限網頁的提問限制已解除；前端不再呼叫手機自己的127.0.0.1。

Cloud 的 `assistant_api.py` 轉接 `http://host.docker.internal:8092/ask`。
已實測 Windows Docker Desktop 可連到現有loopback Agent，因此 Agent 8092、
E4B 18192、RAG 8765仍只監聽主機本機位址，不需另外開放這些埠。
其他部署環境可用Cloud的 ASSISTANT_AGENT_URL 指定內部Agent位址。
這項環境變數不得放入EXPO_PUBLIC_或交由用戶端指定。

一般添加物問題送出提問文字。結果頁的商品問題會另外傳送辨識到的品名、成分與營養數值，
讓助理查閱當次結果。個人健康設定及比對提醒由 App 本機處理。
問題限制120字，Cloud使用既有金鑰驗證；回覆不快取且完整保留引用與證據。
既有Agent逐筆處理，因此Cloud同時只受理一題，其餘回忙碌，不暗中排隊。
Cloud連線逾時2秒、Agent回覆逾時18秒，App上限22秒。
模型和RAG需保持運行；更換Tailscale對外位址只需修改共用端點。

測試：`python cloud/tests/contract/test_assistant_api.py`（從專案根目錄）。
8項代理測試與App 89項測試、App入口型別檢查通過。單筆Cloud入口真實問答約1.35秒，
回傳3個來源；這不是手機端延遲或跨問題的效能統計。
部署只在現有Cloud main加匯入與include_router兩行，保留其他OCR／地圖修改。
原檔備份及測試輸出位於 `D:/FoodScanIot/output/assistant-tailscale/`。

## 白貓添加物問答（原始 Windows 本機預覽）

以下保留原始模型與Agent啟動方式；現行App改經上方Cloud入口存取，不再直接連8092。

電腦需要 LiteRT-LM 和 Gemma 4 E2B 的 `.litertlm` 模型。從 `APP/` 開兩個終端機，
一個啟動 Expo 網頁預覽，另一個啟動只監聽本機的問答服務。模型路徑可換成自己的安裝位置。

```powershell
npm.cmd run web -- --port 8091
```

```powershell
$litert = Join-Path (uv tool dir --bin) 'litert-lm.exe'
python -X utf8 scripts/local_additive_agent.py --litert "$litert" --model 'F:/FoodScanIoT-models/gemma-4-e2b/gemma-4-E2B-it.litertlm'
```

開啟 `http://localhost:8091`，點白貓並輸入「果膠是做什麼的？」或「INS 330 的用途是什麼？」。
這個預覽的本機知識包收錄果膠和檸檬酸，回答下方會顯示 Codex 來源連結。

## Get started

### 使用本地 E4B 與現有 Cloud 資料庫

啟動常駐的 Gemma 4 E4B `llama-server`（alias 設為 `gemma-e4b`）後，
從 `APP/` 啟動白貓問答服務。將 Cloud URL 換成可連線的現有服務位址。

```powershell
python -X utf8 scripts/local_additive_agent.py --llama-url http://127.0.0.1:18192 --cloud-url http://100.119.217.100:3003 --rag-url http://127.0.0.1:8765
```

白貓會讓 E4B 選擇成分查詢，再讀取 `/api/additives` 的紀錄。
安全性回答優先解釋本地取得的 JECFA／EFSA 評估原文，保留機構、年份、ADI 單位及群組範圍，
並列出來源連結。生成文字會核對數值、單位、適用範圍和部分化學名稱。
未通過核對或翻譯服務失敗時會顯示評估原文。沒有可解釋的評估時才使用主檔欄位說明資料缺口。
商品添加量和食用份量仍需另外取得，才能評估實際攝取量。
IARC 問題使用獨立分類解釋，要求同一添加物的 IARC 官方原文，保留年份並說明危害分類和暴露量的關係。
目前已補入阿斯巴甜 2023 年的官方分類資料，其他添加物的 IARC 來源尚未逐項驗收。
這個入口供 Windows 網頁預覽使用。

E4B 模式另外呼叫本地 `8765/query`，取得原文與頁碼，白貓可展開查看。
E4B 先輸出受 JSON schema 限制的查詢計畫，決定添加物名稱、問題種類及關注點，
再將 topics 和 assessment_focus 傳入取證接口。一般安全提問優先讀取評估摘要，
已能解析的 mg/kg ADI 數字、單位、群組與換算基準由程式依原文組句。
致癌疑慮會同時查 IARC 與攝取評估，涉及合法性時再查法規。
名稱省略時會使用資料庫名稱比對補查，多筆同名紀錄保留待確認狀態。
取證服務的程式碼位於 `tools/additive_rag/`。索引、來源資料與模型快取使用既有本機資料目錄。
從儲存庫根目錄啟動時，先將 `FOODSCAN_RAG_DATA_DIR` 設為既有的
`D:/FoodScanIot/output/additive-rag-pilot/agent`，再執行 `python tools/additive_rag/agent_api.py`。
可用 `FOODSCAN_RAG_DB_CONTAINER` 指定本機 PostgreSQL 容器。重建原文索引時使用
`python tools/additive_rag/full_corpus.py`。
完整原文搜尋為 `POST /search_all`，使用與 `/query` 相同的 question/record_id/additive 參數。
`index/full_corpus.coverage.json` 列出索引統計與缺少本地原文的來源。
取證服務無法連線時，問答服務回傳暫時不可用。

```powershell
python -m unittest discover -s scripts -p test_local_additive_agent.py
```

### 白貓導覽素材

從 [Elthen 的白貓套組](https://elthen.itch.io/2d-pixel-art-cat-sprites) 下載
`Cat Sprite Sheet.png`，存成 `APP/assets/images/elthen-cat.png` 後重啟開發伺服器。
圖集留在本機並由 App 打包。若沒有圖集，導覽入口會顯示貓咪圖示。
設計與使用條款見 [Elthen 授權頁](https://www.patreon.com/elthen/posts/licensing-27430241)。

1. Install dependencies

   ```bash
   npm install
   ```

2. Start the app

   ```bash
   npx expo start
   ```

In the output, you'll find options to open the app in a

- [development build](https://docs.expo.dev/develop/development-builds/introduction/)
- [Android emulator](https://docs.expo.dev/workflow/android-studio-emulator/)
- [iOS simulator](https://docs.expo.dev/workflow/ios-simulator/)
- [Expo Go](https://expo.dev/go), a limited sandbox for trying out app development with Expo

You can start developing by editing the files inside the **app** directory. This project uses [file-based routing](https://docs.expo.dev/router/introduction).

## Get a fresh project

When you're ready, run:

```bash
npm run reset-project
```

This command will move the starter code to the **app-example** directory and create a blank **app** directory where you can start developing.

### Other setup steps

- To set up ESLint for linting, run `npx expo lint`, or follow our guide on ["Using ESLint and Prettier"](https://docs.expo.dev/guides/using-eslint/)
- If you'd like to set up unit testing, follow our guide on ["Unit Testing with Jest"](https://docs.expo.dev/develop/unit-testing/)
- Learn more about the TypeScript setup in this template in our guide on ["Using TypeScript"](https://docs.expo.dev/guides/typescript/)

## Learn more

To learn more about developing your project with Expo, look at the following resources:

- [Expo documentation](https://docs.expo.dev/): Learn fundamentals, or go into advanced topics with our [guides](https://docs.expo.dev/guides).
- [Learn Expo tutorial](https://docs.expo.dev/tutorial/introduction/): Follow a step-by-step tutorial where you'll create a project that runs on Android, iOS, and the web.

## Join the community

Join our community of developers creating universal apps.

- [Expo on GitHub](https://github.com/expo/expo): View our open source platform and contribute.
- [Discord community](https://chat.expo.dev): Chat with Expo users and ask questions.
