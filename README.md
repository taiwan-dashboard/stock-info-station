# 股市資訊站（第一階段）

手機優先的台股財報 App 原型：深色介面、頂部 5 分頁（自選股／合約負債／季報追蹤／重點資訊／本益比河流）。
「合約負債」「季報追蹤」已接真實資料；「本益比河流」照原來格式（搜尋最上、選中公司河流圖、圖下上市／上櫃／興櫃下拉分產業、點公司開新頁面），`fetch_pe.py` 逐家補抓 EPS＋月收盤＋近5年日K進 `data/pe.json`（河流圖股價改日K線紅漲綠跌，5年區間聚合週K）（目前台積電 2330、環球晶 6488），尚無資料公司明說並可加入補抓清單；預估 EPS 無真實共識來源，清單白色無預估、不造假；「重點資訊」已接台股資料圖表（報價卡、三大法人切換、區間、加權K線與六個副圖），`fetch_market.py` 抓證交所/期交所官方資料進 `data/market.json`，`market.yml` 週一至週五台北 16:10 與 21:30 每天收盤後更新（未上傳、排程未啟用新版）。

> 原型檔 `stock_info_station.html` 不在工作區，本專案依規格重建前端為 `index.html`，
> 保留深色配色（底 `#0f1218`、卡片 `#121620`、邊框 `#232836`）、5 分頁與 SVG 雙軸複合圖設計。

## 資料夾結構

```
stock-info-station/
├── index.html                  # 前端（原生 JS + 自訂 SVG 圖表，讀 data/stocks.json）
├── fetch_mops.py               # 合約負債資料管線（只用 Python 標準函式庫）
├── fetch_pe.py                 # 本益比河流逐家補抓（EPS＋月收盤＋日K，--codes/--limit/--daily-codes/--daily-refresh，合併保存）
├── fetch_filings.py            # 季報追蹤每日申報清單
├── fetch_market.py             # 重點資訊台股資料（證交所加權＋期交所法人/Put-Call/散戶多空比，--full/--days，合併保存）
├── fetch_global.py             # 全球市場技術分析（美國VIX/台灣VIX/美元指數/新台幣/黃金/原油/銅/二年期美債，--full，合併保存進 data/global.json；global.yml 每天更新，未上傳未啟用）
├── data/
│   └── stocks.json             # 產出的全市場資料（前端讀這個）
├── manifest.json               # PWA 設定（深色主題 #0f1218）
├── service-worker.js           # PWA 快取（data/stocks.json network-first）
├── icons/                      # PWA 圖示 192 / 512
├── data/backfill_state.json    # 14 季補抓進度（無申報季別紀錄，腳本自動產生）
├── .github/workflows/
│   ├── update_data.yml         # GitHub Actions 定期更新最新一季
│   └── backfill.yml            # GitHub Actions 慢速分批補 14 季歷史
└── README.md
```

## 資料來源（2026-12-19 實測）

| 資料 | 來源 |
|---|---|
| 上市公司清單／產業別 | TWSE OpenAPI `t187ap03_L` |
| 上櫃／興櫃公司清單／產業別 | TPEx OpenAPI `mopsfin_t187ap03_O` / `mopsfin_t187ap03_R` |
| 最新季別判定、股本備援 | TWSE/TPEx OpenAPI `t187ap07_*_ci`（資產負債表彙總） |
| 合約負債－流動＋非流動、股本合計 | MOPS 公開資訊觀測站新站 `POST mops.twse.com.tw/mops/api/t164sb03` 逐公司明細 |
| 股價 | TWSE `STOCK_DAY_ALL`、TPEx `tpex_mainboard_quotes`、`tpex_esb_latest_statistics` |
| 本益比河流 EPS | MOPS `POST mops.twse.com.tw/mops/api/t164sb04` 綜合損益表基本每股盈餘（Q4＝全年－Q3累計） |
| 本益比河流月收盤／日K | 上市 TWSE `STOCK_DAY`／上櫃 TPEx `tradingStock` 每日開高低收（月收盤取每月最後交易日；日K存近60個月，前端月／季／年畫日K、5年聚合週K）；興櫃無公開介面，記錄失敗不造假 |
| 預估 EPS（機構共識） | 目前無真實來源，未寫入；清單白色「無預估」 |

重要實測結論：**OpenAPI 的 `t187ap07` 資產負債表只有彙總**（流動負債、非流動負債、股本等總計），
**沒有合約負債明細**，所以合約負債必須逐公司向 MOPS 抓明細。MOPS 一次回傳三欄
（當季、去年底、去年同季），三個真實歷史點會一起存進 `history`。

## 計算公式

- 合約負債 = 合約負債－流動 + 合約負債－非流動（兩者都未列示 → `null`，不造假為 0）
- 年增率 YoY = (當季 − 去年同季) / |去年同季| × 100
- 季增率 QoQ = (當季 − 上季) / |上季| × 100
- 佔股本比 = 當季合約負債 / 股本合計 × 100
- 分母為 0 或缺資料 → `null`，前端顯示 `--`、折線跳過不連線
- `cl`（合約負債）與 `capital`（股本）單位：億元，小數 2 位
- `history` 由舊到新最多 14 季；前端畫近 10 季，YoY 用 4 季前對比

## 如何執行

```bash
# 全市場最新一季（已抓過的公司會跳過，可中斷後重跑續抓）
python3 fetch_mops.py

# 測試：只抓前 20 家 / 指定公司
python3 fetch_mops.py --limit 20
python3 fetch_mops.py --codes 6196,3167

# 補上一季（讓季增率 QoQ 有資料；第一次全跑後建議跑一次，之後每季自動累積）
python3 fetch_mops.py --with-prev

# 補歷史：逐公司往前補到 14 季（很慢，建議分批 --limit 或 --codes）
python3 fetch_mops.py --backfill --limit 20

# 本機看前端（不能直接點開 index.html，瀏覽器會擋 fetch 本機檔案）
python3 -m http.server 8000
# 開 http://localhost:8000
```

全市場約 2,380 家，逐公司抓 MOPS 且需限流，第一次全跑可能要 1～2 小時；
腳本每 20 家存檔一次，中斷後重跑會跳過已完成的公司。之後每季更新只抓新一季，
歷史靠 `data/stocks.json` 逐季累積（QoQ 需要上一季資料，第一次跑完只有 YoY，
補跑 `--backfill` 或等下一季累積後 QoQ 才完整）。

## 前端如何讀資料

`index.html` 開啟時 `fetch("data/stocks.json")`，失敗會顯示錯誤訊息，不寫死任何公司資料。
合約負債分頁：市場篩選（全部／上市／上櫃／興櫃）＋代號／名稱即時搜尋，
預設依季增率 QoQ 由高到低（無資料排最後）。點公司開彈窗，只顯示合約負債雙軸複合圖：
漸層藍柱（億，左軸）、橘線年增率、黃線佔股本比（%，右軸）、0% 虛線，點選／滑過連動摘要列。

## 上傳 GitHub 自動更新（白話步驟）

1. 在 GitHub 建一個新的 repo（Public 或 Private 都可）。
2. 把本資料夾所有檔案上傳到 repo 根目錄（注意 `.github/workflows/update_data.yml` 與 `.github/workflows/backfill.yml` 路徑要完整；
   用網頁上傳時，`.github` 這種點開頭資料夾要逐層建，或用 GitHub Desktop / git push）。
3. 到 repo 的 **Settings → Actions → General → Workflow permissions**，
   選 **Read and write permissions** 後儲存（讓它能把更新的 json commit 回來）。
4. 到 **Actions** 分頁，選「更新股市資訊站資料」，按 **Run workflow** 手動跑第一次。
5. 之後每週一台北 07:00（及每月 2、16 日）自動更新 `data/stocks.json`。
6. 前端部署：repo **Settings → Pages** 選 main 分支根目錄，即可用 GitHub Pages 網址開 App。

## 已知限制

- MOPS 逐公司抓取會限流／斷線，腳本有重試與續跑，但全市場首跑耗時長。
- 歷史 14 季需 `--backfill` 分批補，或靠每季排程逐季累積；未補齊前圖表季數較少、QoQ 可能為 `--`。
- 金融／保險／證券等業別財報格式不同，多數未單獨列示合約負債，顯示 `--`。
- 股價為最近交易日收盤（興櫃為成交均價/最新價），非即時行情。

## 補抓進度（2026-12-19）

- 上一季（2Q26）已補：有合約負債 1,789 家中，QoQ 有值 1,458 家。
  仍為 `--` 的 331 家：興櫃只申報半年報（2Q/4Q）、無 1Q26 共 244 家＋其他上一季無歷史點 1 家；
  上一季合約負債為 0 共 74 家；上一季未列示合約負債 12 家。這些依公式分母為 0／缺資料輸出 `null`，不是抓取失敗。
- 14 季 history 已分批補：QoQ 前 500 家優先，451 家已滿 14 季（2Q23–3Q26），其餘多為 5 季或 3 季。
  後續續補指令（可中斷重跑，已補的會跳過）：
  ```bash
  python3 fetch_mops.py --backfill --limit 500   # 依代號順序分批，調整 limit/--codes 控制批次
  python3 fetch_mops.py --backfill --codes 6196,3167
  ```
- 帆宣 6196、大量 3167 均已滿 14 季且季別連續，公式驗證通過（見交付說明）。

## 部署到 GitHub Pages + 手機加到主畫面（PWA，白話步驟）

### 1. 把專案推上 GitHub
1. 到 GitHub 右上角「+」→「New repository」，名稱填 `stock-info-station`（自訂即可），選 **Public**（免費帳號的 GitHub Pages 需要 Public），按「Create repository」。
2. 把本資料夾所有檔案上傳到 repo 根目錄：
   - 簡單法：repo 頁面按「uploading an existing file」，把檔案拖進去。注意 `.github/workflows/update_data.yml` 這種點開頭資料夾，網頁拖放常會漏掉；漏了就手動建：按「Add file → Create new file」，檔名輸入 `.github/workflows/update_data.yml`，把內容貼上；`backfill.yml` 同樣方式再建一次。
   - 或用 GitHub Desktop / `git push`（會保留完整路徑，最穩）。
3. 根目錄應該要有：`index.html`、`manifest.json`、`service-worker.js`、`icons/`、`data/stocks.json`、`fetch_mops.py`、`.github/workflows/update_data.yml`、`.github/workflows/backfill.yml`。

### 2. 開啟 GitHub Pages
1. repo 上方「Settings」→ 左邊「Pages」。
2. 「Build and deployment」→ Source 選 **Deploy from a branch**。
3. Branch 選 **main**、資料夾選 **/ (root)**，按「Save」。
4. 等 1～2 分鐘，Pages 頁面會顯示網址，格式像 `https://你的帳號.github.io/stock-info-station/`。用手機瀏覽器打開確認看得到資料。

### 3. 啟用 GitHub Actions 定期更新
1. repo「Settings → Actions → General」，拉到最下面「Workflow permissions」，選 **Read and write permissions**，按「Save」（讓它能把更新的 `data/stocks.json` commit 回來）。
2. 到「Actions」分頁，左邊選「更新股市資訊站資料」，按「Run workflow」手動跑第一次，確認綠色打勾。
3. 之後依排程自動更新（每週一台北 07:00、每月 2 與 16 日），不用再手動。

### 4. 手機加到主畫面（Android Chrome）
1. 用手機 Chrome 打開 GitHub Pages 網址。
2. 按右上角「⋮」選單 →「加到主畫面」或「安裝應用程式」（名稱可能顯示「股市資訊站」）。
3. 按「安裝／新增」，桌面會出現圖示，點開就是全螢幕 App（深色主題）。
4. 之後資料更新不用重裝：App 每次開啟會先抓最新 `data/stocks.json`（network-first），沒網路時才用上次快取。

### PWA 檔案說明
- `manifest.json`：App 名稱、主題色 `#0f1218`、standalone 全螢幕、192/512 圖示（`icons/`）。
- `service-worker.js`：快取頁面與圖示；`data/stocks.json` 用 network-first 避免舊資料。改版時把檔案裡的 `VERSION` 加一，舊快取自動清除。
- 所有路徑都是相對路徑，放在 GitHub Pages 子路徑（`帳號.github.io/repo名/`）也能用。

## 第三階段補抓狀態（2026-12-19）

- PWA 已完成：`manifest.json`、`service-worker.js`、`icons/icon-192.png`、`icons/icon-512.png`，部署步驟見上。
- 14 季 history 補抓：本日分批補抓時 MOPS 開始大量斷線（Remote end closed connection），
  冷卻後單一請求仍失敗，判斷為 MOPS 頻率限制／暫時封鎖，因此先停在既有進度：
  滿 14 季 451 家（上市 253、上櫃 198、興櫃 0；興櫃只申報半年報，本來就湊不滿 14 季）。
- 限制解除後續補（可中斷重跑，已補的會跳過，建議循序、不要多路並行）：
  ```bash
  python3 fetch_mops.py --backfill --limit 500 --interval 0.8
  ```
  注意 `--limit` 是依代號順序取前 N 家；要分批指定範圍用 `--codes 代號,代號,...`。


## 慢速分批補完 14 季（GitHub Actions 自動）

公開資訊觀測站有單一 IP 請求頻率限制，本機一次補完 1,200 多家會被擋（2026-12-19 已實測被限流）。
改交給 GitHub Actions 慢慢補，不用等補完才上線：先照上面步驟部署 Pages、手機加到主畫面實測，
補齊在背景自動進行。

- `.github/workflows/backfill.yml`：每 6 小時自動跑一批（UTC cron `0 */6 * * *`，
  台北約 00:00／06:00／12:00／18:00，GitHub 排程可能延遲），也可到 Actions 分頁手動 Run workflow。
- 每批只跑 `python3 fetch_mops.py --backfill --limit 80 --interval 4`：
  自動挑下一批還沒滿 14 季的公司（上市→上櫃→興櫃），每次請求間隔 4 秒。
- 抓完自動 commit `data/stocks.json` 與 `data/backfill_state.json` 回 repo；
  中途失敗或逾時也會把已存檔進度 commit 回來，下一批接著補、不歸零。
- 已試過但無申報的季別（興櫃只申報半年報、新上市等）記在 `data/backfill_state.json`，之後不再重抓、不卡批次。
- 待補約 1,930 家（上市 849＋上櫃 705＋興櫃 376）÷ 80 家/批 ÷ 每天 4 批 ≈ 6 天跑完一輪，上市上櫃約 5 天（實際以 MOPS 回應與限流為準）。
- 與定期更新 `update_data.yml` 共用 concurrency 群組，不會同時寫 `stocks.json` 互相覆蓋。
- 全部補完後每批會顯示「資料無變更」不再 commit；想停用可到 Actions 分頁停用本 workflow。

部署後手機安裝（Android Chrome）：打開 GitHub Pages 網址 → 右上角「⋮」→
「加到主畫面」或「安裝應用程式」→「安裝／新增」。桌面圖示點開即全螢幕深色 App；
資料每次開啟先抓最新 `data/stocks.json`，補齊進度會自動反映，不用重裝。
