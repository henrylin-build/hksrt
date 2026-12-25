# HKSRT · PR #7（Tauri v2 原生桌面視窗）審查與合體整合計劃

> **關聯提案**：Tauri v2 macOS 原生桌面殼整合方案（`feat/tauri-desktop-wrapper`，作者：`lunaserenity`）  
> **文件性質**：合併前技術審查、衝突解決指南與「Tauri 原生視窗 × 獨立 MLX/FFmpeg 引擎」終極打包藍圖（**僅文件規劃，尚未改動任何程式碼**）  
> **目前基線**：`main`（`d718855`，已包含斷點續傳模型下載管理與 M1 預覽描邊修復），已於乾淨 **M1 及 M5 16GB RAM MacBook** 實機成功安裝並運行 PyInstaller 獨立 `.dmg`（315 MB）。

---

## 一、合體目標與架構總覽

目前團隊在兩條路線上各自完成了最核心的一半，兩者 **100% 互補**：

| 模組 | 來源 | 已完成能力 | 單獨使用時的缺口 |
|---|---|---|---|
| **原生 macOS 桌面外殼** | **PR #7**（`src-tauri/` + `desktop/`） | 獨立 Mac App 視窗（~8.3 MB `WKWebView`）、暗黑啟動 Splash、原生選單欄、`Cmd+Q` 進程組即時釋放 MLX RAM、`~/Downloads/` 下載攔截＋Finder 顯示、App 內 `confirmDialog()` | 僅為本機開發啟動器，仍依賴 repo `.venv` 與 Homebrew `ffmpeg` |
| **獨立離線後端引擎** | **`main`**（`packaging/`） | PyInstaller 獨立封裝 Python 3.14 + MLX + `mlx.metallib` + OpenCC + 靜態 arm64 `ffmpeg`/`ffprobe`，通過三關硬驗收並於乾淨 M5 16GB MacBook 實測運行 | 雙擊後以系統預設瀏覽器（Safari/Chrome）開啟分頁，需手動關閉後台進程 |

### 終極合體架構（目標形態）

```mermaid
flowchart TD
    User["用戶雙擊 /Applications/HKSRT.app"] --> Tauri["Tauri v2 原生殼 (HKSRT, ~8MB)"]
    Tauri --> Splash["顯示暗黑 Splash 啟動畫面<br/>desktop/index.html"]
    Tauri --> CheckMode{"偵測內置獨立後端？<br/>Resources/hksrt-backend/HKSRT"}
    CheckMode -- "打包正式版 (優先)" --> Sidecar["啟動內置獨立 Sidecar<br/>--host 127.0.0.1 --port <free> --no-browser<br/>零 Python / 零 Homebrew"]
    CheckMode -- "本機開發模式 (tauri:dev)" --> DevPy["回退啟動 .venv/bin/python<br/>-m uvicorn backend.main:app"]
    Sidecar --> Health["輪詢 /api/health (HTTP 200)"]
    DevPy --> Health
    Health --> WebView["導向原生 WKWebView 主介面<br/>簡易模式 ⇄ 進階模式"]
    WebView --> Download["下載 MP4 / SRT / 詞庫<br/>攔截存至 ~/Downloads/ + Finder 顯示"]
    Tauri --> Quit["關閉視窗 / Cmd+Q<br/>SIGTERM/SIGKILL 整個進程組 → MLX 即時釋放 RAM"]
```

---

## 二、PR #7 改動審查重點（全部值得保留）

經逐行審閱 PR #7（`b193ecd`，共 26 個檔案），以下設計非常紮實，合併時應完整保留：

1. **獨立進程組生命週期管理（`src-tauri/src/main.rs`）**：啟動 sidecar 時透過 `libc::setsid()` 建立獨立 process group，關閉視窗或 `Cmd+Q` 時以 `libc::kill(-pid, SIGTERM)`（3 秒後 `SIGKILL`）一次清除 uvicorn 及其子進程（如運行中的 `ffmpeg`），確保 Apple Silicon Unified Memory 即時釋放。
2. **啟動錯誤診斷畫面（`desktop/index.html`）**：若後端啟動失敗或逾時，直接在視窗內顯示最後 30 行後端日誌與日誌檔路徑，亦於選單欄提供 `View → Reveal Backend Log` 與 `Open Downloads Folder`。
3. **下載攔截與 Finder 整合**：透過 Tauri `on_download` 自動存檔至 `~/Downloads/`、防撞名（`name (1).mp4`）、呼叫 `open -R` 在 Finder 標示檔案，並派發 `hksrt:toast` 事件於前端彈出成功通知。
4. **解決 `WKWebView` 靜默忽略 `window.confirm()` 的坑**：作者實查 `wry-0.58.2` 確認 `WKUIDelegate` 未實作 `window.confirm()`，因此改以 Promise 版 App 內確認彈窗 `confirmDialog()` 取代（在瀏覽器與 Tauri 內皆一致可用）。

---

## 三、合併前必須處理的 6 大衝突與差異點

PR #7 是從較早的 `main`（`f1dc08c`）分枝出來，而 `main` 之後新增了 15 個 commits（簡易模式、純中文書面語、本機模型空間管理、PyInstaller 打包、響應式排版修復等）。合併前必須先對齊以下 6 項：

### 1. Git 合併衝突逐檔對照表（共 8 個檔案）

| 檔案 | 衝突原因 | 建議解決方案 |
|---|---|---|
| `.gitignore` | `main` 新增了 `dist/`、`build/`、`packaging/bin/`；PR #7 新增了 `node_modules/`、`src-tauri/target/`、`src-tauri/gen/` | **兩邊全保留**（聯集） |
| `backend/media.py` | `main` 改為呼叫 `backend/config.py::resolve_ffmpeg_binaries()`；PR #7 新增了 `find_ffmpeg_bins()` | **以 `main` 的 `resolve_ffmpeg_binaries()` 為主**（詳見第 2 點） |
| `backend/routers/system.py` | `main` 的 `/api/health` 回傳 `frozen`、`ffmpeg_path`、`ffprobe_path`；PR #7 改用 `find_ffmpeg_bins()` | **保留 `main` 的回傳欄位**，統一改呼 `resolve_ffmpeg_binaries()` |
| `frontend/index.html` | `main` 新增了 `#simpleWorkspace` 與模型儲存管理 UI；PR #7 於底部新增 `#confirmModal` | **保留 `main` 全部內容 + 加入 `#confirmModal`** |
| `frontend/app.js` | `main` 更新了簡易模式同步與重辨識邏輯；PR #7 匯入 `confirmDialog` 並監聽 `hksrt:toast` | **保留 `main` 邏輯 + 套用 `confirmDialog` 與 `hksrt:toast` 監聽器** |
| `frontend/js/state.js` | 兩邊各自在相近位置新增 helper | **保留兩邊**，將 `confirmDialog()` 完整併入 |
| `frontend/js/shortcuts.js` | `main` 修正了簡易模式 `Space` / `⌘Z` 邏輯；PR #7 在 `inModal` 條件加上 `#confirmModal` | **保留 `main` 邏輯 + 補上 `#confirmModal` 判斷** |
| `frontend/styles/modals.css` | `main` 新增模型儲存卡片與響應式規則；PR #7 新增 `.modal-confirm` / `.modal-sm` / `.confirm-message` | **兩邊全保留**（注意 `.modal-confirm` 的 `z-index: 130` 高於一般 modal 的 `100`，可疊在設定視窗上方） |

---

### 2. FFmpeg 尋址邏輯統一（防止打包版偷指 Homebrew）

- `main` 的 `backend/config.py::resolve_ffmpeg_binaries()` 在 `IS_FROZEN=True` 時會優先取封裝內的靜態 `bin/ffmpeg`。
- PR #7 在 `backend/media.py` 加入 `HKSRT_FFMPEG_BIN` / `HKSRT_FFPROBE_BIN` 環境變數覆蓋及 `/opt/homebrew/bin` 後備目錄。
- **統一規則**：將所有邏輯集中回 `backend/config.py::resolve_ffmpeg_binaries()`：
  1. 若 `IS_FROZEN == True`：**只允許使用封裝內置的靜態 `ffmpeg`/`ffprobe`**（除非顯式指定 `HKSRT_FFMPEG_BIN`），**嚴禁回退至 `/opt/homebrew/bin` 或 `/usr/local/bin`**，確保永遠通過 Gate 1 潔淨環境驗收。
  2. 若 `IS_FROZEN == False`（本機開發 / `tauri:dev`）：依序檢查 `HKSRT_FFMPEG_BIN` → `packaging/bin/` → `shutil.which()` → `/opt/homebrew/bin`、`/usr/local/bin`、`/opt/local/bin`。
  3. 在 `backend/media.py` 可保留相容別名 `find_ffmpeg_bins = resolve_ffmpeg_binaries`，確保 PR #7 相關測試命令一樣通過。

---

### 3. 資料目錄與模型快取路徑對齊（超重要！）

目前兩邊對 `~/Library/Application Support/HKSRT` 的子目錄約定有細微差異，必須在合併時統一，避免用戶資料與數 GB 模型分散在兩個地方：

| 用途 | PR #7 目前路徑 | `main` 打包版目前路徑 | **合體後統一標準路徑** |
|---|---|---|---|
| 項目、詞庫、設定（`HKSRT_DATA_DIR`） | `.../Application Support/HKSRT/` | `.../Application Support/HKSRT/data/` | **`~/Library/Application Support/HKSRT/data`** |
| 本地 AI 模型快取（`HF_HOME`） | 未設定（落入 `~/.cache/huggingface`） | `.../Application Support/HKSRT/models/` | **`~/Library/Application Support/HKSRT/models`** |
| 後端日誌 | `.../Application Support/HKSRT/logs/backend.log` | `.../Application Support/HKSRT/logs/hksrt.log` | **`~/Library/Application Support/HKSRT/logs/backend.log`** |

> **好處**：與 `docs/PRODUCT_FEATURES.md` 的乾淨移除說明 100% 一致——用戶刪除 `~/Library/Application Support/HKSRT/` 即可徹底清空項目、設定、日誌與所有已下載 AI 模型，不留任何殘留檔案。

---

### 4. 補齊 `main` 新增的 3 處 `window.confirm()`（合共 12 處）

PR #7 原本覆蓋了 9 處 `confirm()`，但 `main` 後來新增了 3 處（全部在 Tauri `WKWebView` 內若不替換就會無反應或直接失效）：

1. **`frontend/js/cueActions.js:482`** — 轉換為「純中文書面語（港台通用・無中英夾雜）」前的覆蓋確認。
2. **`frontend/js/modals.js:277`** — 「模型與設定」內單一 AI 模型「🗑 刪除」按鈕確認。
3. **`frontend/js/modals.js:437`** — 「模型與設定」內「🗑 清空全部模型」按鈕確認。

> **額外防呆建議**：PR #7 的 `confirmDialog()` 在任何對話框按 `Enter` 都會直接執行確認；建議當 `danger: true`（例如刪除項目、清空全部模型）時，預設聚焦「取消」按鈕或禁止按 `Enter` 直接觸發危險操作，避免用戶誤按鍵盤刪走數 GB 模型或整個項目。

---

### 5. Tauri 視窗預設尺寸與筆電螢幕適配

- PR #7 目前設定 `.inner_size(1440.0, 900.0).min_inner_size(1080.0, 700.0)`。
- 剛才在 13"/14" MacBook 實測可見，扣除 macOS 頂部選單欄與底部 Dock 後，可用高度通常約 `760–850px`；`900.0` 高度會令視窗底部緊貼或超出 Dock，且 `min_inner_size(1080, 700)` 較不利半屏分割視窗。
- 配合 `main` 剛完成的簡易／進階響應式排版，建議調整為：
  - `.inner_size(1360.0, 820.0)`
  - `.min_inner_size(960.0, 640.0)`

---

### 6. `WKWebView` 已知邊界項目檢查

1. **詞庫 JSON 匯出（`blob:` URL）**：PR #7 手動測試清單特別標記了需驗證 `WKWebView` 內的 `blob:` 下載。部分 macOS 版本 `WKWebView` 不會對 `blob:` 連結觸發 `on_download`；最穩妥做法是補一個輕量後端端點 `GET /api/glossary/export`（帶 `Content-Disposition: attachment; filename="hksrt_glossary.json"`），令詞庫匯出與 SRT/MP4 一樣直入 `~/Downloads/` 並於 Finder 顯示。
2. **`minimumSystemVersion` 一致性**：`src-tauri/tauri.conf.json` 寫了 `"14.0"`（macOS Sonoma），而 `docs/PRODUCT_FEATURES.md` 寫了 `13.0+`（Ventura）。合體前應決定統一標準（建議統一為 `13.0` 若 Tauri v2 + MLX 測試支援，或將文件統一標註為 macOS `14.0+`）。
3. **單一實例保護（選配）**：確認用戶已開啟 HKSRT 時再從 Dock／Spotlight 點擊圖示會帶回現有視窗，而不是重複啟動第二個佔用 RAM 的 MLX sidecar（可於後續或 Phase 2 評估 `tauri-plugin-single-instance`）。

---

## 四、分階段執行藍圖（先穩陣合體，再封裝終極 `.dmg`）

### Phase 1：整理並合併 PR #7（開發模式驗證）
1. 將 `feat/tauri-desktop-wrapper` rebase 或 merge 最新 `main`，依第三節對照表解決全部 8 個檔案衝突。
2. 統一 `resolve_ffmpeg_binaries()`、`Application Support/HKSRT/{data,models,logs}` 路徑，並補完其餘 3 處 `confirmDialog()`（全專案 `grep "confirm(" frontend/` 歸零，除 fallback 外）。
3. 補齊 `GET /api/glossary/export`（確保詞庫 JSON 在 `WKWebView` 100% 可下載）。
4. 調整 Tauri 視窗預設尺寸為 `1360×820`（最小 `960×640`）。
5. 跑齊全套測試與 Linter（`pytest`、`ruff`、`biome`、`node --check`）與 `npm run tauri:dev` 實測。

### Phase 2：接駁獨立 PyInstaller Sidecar，產出終極 `.dmg`
1. **後端 Sidecar 封裝（沿用 `--onedir`，勿用 `--onefile`）**：
   - 使用現有 `packaging/hksrt.spec` 產出的 `dist/HKSRT/` 目錄（包含 `HKSRT` 執行檔、Python 3.14、MLX、`mlx.metallib`、`libmlx.dylib`、`libjaccl.dylib`、OpenCC、`mlx_whisper`、靜態 `bin/ffmpeg` & `bin/ffprobe`、`frontend/`）。
   - 置入 Tauri App 的 `HKSRT.app/Contents/Resources/hksrt-backend/`（`--onedir` 啟動僅需 1–2 秒，避免 `--onefile` 每次解壓 700 MB 的延遲與 `/tmp` 殘留）。
2. **Rust 端雙模式啟動邏輯（`src-tauri/src/main.rs`）**：
   - **打包版優先**：檢查 `<App>/Contents/Resources/hksrt-backend/HKSRT` 是否存在；存在即直接執行：
     ```text
     HKSRT --host 127.0.0.1 --port <free_port> --no-browser
     ```
     並設定 `HKSRT_DATA_DIR=.../HKSRT/data`、`HF_HOME=.../HKSRT/models`，**不注入 `/opt/homebrew/bin` 或本機 `HKSRT_FFMPEG_BIN`**。
   - **開發版後備**：若找不到內置 sidecar，則維持原本 `.venv/bin/python -m uvicorn backend.main:app` 行為，保留開發便利性。
3. **統一打包腳本（`packaging/build_tauri_dmg.sh`）**：
   - 前置環境：Node.js / npm + Rust 工具鏈（`rustup` / `cargo`，需在打包機安裝一次）。
   - 流程：PyInstaller 建置 `hksrt-backend` → `npm run tauri:build` 產生 `HKSRT.app` → 複製 `hksrt-backend` 至 `Contents/Resources/hksrt-backend` → `codesign --force --deep --sign -` → `hdiutil create` 產出終極 `dist/HKSRT-AppleSilicon.dmg`（預估約 320–330 MB）。

---

## 五、終極合體版驗收標準（4 關全過先准發布）

在現有 3 關硬驗收之上，加上第 4 關 Tauri 原生桌面體驗驗收：

- [ ] **Gate 1 — 潔淨 `PATH` 與全包 `otool -L` 審計**：掃描整個 Tauri `HKSRT.app`（含 Rust 主程式 + `Resources/hksrt-backend/` 內全部 `.so`/`.dylib`/執行檔），**0 個**連結指向 `/opt/homebrew`、`/usr/local` 或 `/Users/`；在 `PATH=/usr/bin:/bin:/usr/sbin:/sbin` 下啟動並確認 `/api/health` 回報 `frozen: true` 及內置 `ffmpeg`/`ffprobe`。
- [ ] **Gate 2 — MLX Metal 與資料資產完整**：確認 `mlx.metallib`、`libmlx.dylib`、`libjaccl.dylib`、OpenCC `s2hk.json`、`mlx_whisper/assets`、靜態 `ffmpeg`/`ffprobe` 及 `frontend/` 齊全，且 Metal GPU 實算正常。
- [ ] **Gate 3 — 斷 Cache 冷啟動端到端**：以全新隔離 `HOME` 啟動，完成「自動下載模型至 `Application Support/HKSRT/models` → 粵語辨識 → 9:16 硬字幕燒錄 → 設定頁一鍵清空模型釋放空間」。
- [ ] **Gate 4 — Tauri 原生桌面與 M 系列實機驗證**：
  - [ ] 雙擊 `.app` 出現暗黑 Splash 畫面並無縫跳轉至簡易模式主介面（無瀏覽器分頁）。
  - [ ] 全部 **12 處**確認操作（含刪除項目、刪除單一 AI 模型、清空全部模型、覆蓋純中文書面語等）均正確彈出 `confirmDialog()`。
  - [ ] 匯出 MP4、SRT、VTT 及詞庫 JSON 均正確存至 `~/Downloads/`、自動防撞名並於 Finder 顯示＋彈出 App 內 Toast。
  - [ ] 按 `Cmd+Q` 或關閉視窗後，`ps aux | grep HKSRT` 確認 **0 殘留進程**，Activity Monitor 確認 MLX 記憶體即時回落。
  - [ ] 於乾淨 **M4 / M5 MacBook**（非開發機）實測簡易模式與進階模式排版、`Cmd+Z` / 複製貼上快捷鍵及完整出片流程。

---

## 六、分工建議

- **協作對齊建議**：可先共同確認本文件（[docs/PR7_TAURI_INTEGRATION_PLAN.md](PR7_TAURI_INTEGRATION_PLAN.md)）第 3 節（路徑統一、FFmpeg 隔離、補齊 3 處 `confirmDialog`）與第 4 節（`--onedir` sidecar 置入 `Contents/Resources/hksrt-backend/`）的細節。
- **等你拍板開始動手時**：我可以一次過幫你執行 Phase 1（拉 PR #7 解衝突＋補齊 3 處 `confirmDialog`＋對齊路徑）同 Phase 2（裝 Rust 編譯 Tauri 殼＋接駁獨立 sidecar＋跑晒 4 關驗收出終極 `.dmg`）。
