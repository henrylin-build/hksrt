# HKSRT · 香港創作者本機字幕工作站 — 產品需求文件（PRD）

> **文件狀態**：現有系統反推基線版（Baseline v0.9 · 對應代碼版本 `8dedea3`）  
> **更新日期**：2026-12-23  
> **目標平台**：macOS（Apple Silicon M1 / M2 / M3 / M4）  
> **產品代碼倉**：`hksrt`（FastAPI + Apple Silicon MLX + 原生 ES Modules 前端，約 15,900 行代碼）

---

## 1. 產品概述與定位

### 1.1 產品願景
**HKSRT（香港創作者本機字幕工作站）** 是一款專為香港及粵英雙語內容創作者打造的 **100% 本機離線 AI 影片字幕工作站**。針對香港影片最常見的「廣東話口語、港式書面語、純英文、中英夾雜（Code-switching）」與短片動態字幕需求，提供從語音辨識、多模型語境校對、多語對譯、波形精準調軸到 4K 硬字幕燒錄的一條龍本機解決方案。

### 1.2 目標用戶畫像
| 用戶群組 | 典型痛點 | 核心價值 |
| :--- | :--- | :--- |
| **香港 YouTuber / 財經與知識頻道** | 英文與廣東話夾雜大量品牌／專有名詞（如 Anta、Xtep、constant currency），一般工具錯字連篇，需反覆人手執字 | 提詞器參考原稿對齊 + 自訂詞庫 + 雙模型校對，實現接近零修改高精度字幕 |
| **IG Reels / YouTube Shorts / TikTok 短片創作者** | 付費 SaaS 按分鐘收月費（HK$100–300/月）且 4K 直片上傳耗時；歐美動態字幕工具不支援港式粵文 | 免費無限時長本機運算、AI 自動標記重點單字轉色、卡拉 OK 膠囊特效、4K 直片無浮水印直出 |
| **中小企 / 製作團隊 / 顧問** | 客戶訪談或內部影片涉及商業機密，不便上傳第三方雲端平台 | 100% Apple Silicon 本機離線運算，音視頻絕不離開本機 |

### 1.3 商業與引流策略（Lead Magnet 定位）
- **零邊際成本護城河**：所有 ASR、LLM 校對／翻譯與 FFmpeg 硬體燒錄均在創作者本機 Apple Silicon GPU 執行，無論服務 100 或 10,000 名創作者，雲端 GPU 營運成本均為 **$0**。
- **降維打擊雲端訂閱制**：對比香港市場主流廣東話字幕 SaaS（月費約 HK$68–398 且設分鐘上限），HKSRT 以「本機免費無限用、零浮水印、雙模型高精度校對」作為免費引流產品，透過專屬下載領取頁、內建招牌頻道樣式預設與教學影片，精準聚集香港內容創作者流量並導入主頻道或商業合作。

---

## 2. 核心技術壁壘（雙模型 + 在地語境管線）

一般雲端字幕 SaaS 受限於單次推論的雲端 GPU 成本，通常只跑單一 ASR 模型加上簡單規則；HKSRT 充分利用 Apple Silicon 統一記憶體，建立多階段高精度處理管線：

```mermaid
flowchart LR
    A["媒體匯入<br/>MP4/MOV/MKV/音訊"] --> B["FFmpeg 抽音軌<br/>16kHz 辨識 + 48kHz 預覽"]
    B --> C["階段 1：ASR 語音辨識<br/>Qwen3-ASR + ForcedAligner<br/>或 MLX Whisper"]
    C --> D["階段 2：智慧斷句與詞庫<br/>英文子詞保護 + OpenCC 港繁"]
    D --> E["階段 3：獨立文字校對<br/>規則引擎 / MLX LLM<br/>+ 提詞器原稿 + 專有名詞詞庫"]
    E --> F["階段 4：多語轉換與對譯<br/>口語 ⇄ 港式書面 ⇄ 英文 ⇄ 15+ 語種"]
    F --> G["階段 5：所見即所得編輯<br/>波形調軸 + AI 重點高亮 + 卡拉 OK"]
    G --> H["輸出<br/>SRT/VTT/ASS 或 4K VideoToolbox 硬字幕 MP4"]
```

---

## 3. 系統架構與模組劃分

### 3.1 技術棧
- **後端框架**：Python 3.11+、FastAPI、Uvicorn、Pydantic v2、SSE（Server-Sent Events）即時推送。
- **本機 AI 推論**：Apple Silicon MLX（`mlx-audio` / `mlx-whisper` / `mlx-lm`）、Hugging Face 本機快取管理。
- **影音與渲染引擎**：FFmpeg / FFprobe（`h264_videotoolbox` 硬體編碼）、Pillow（RGBA 透明疊層、Gaussian Blur 軟陰影、字體 Fallback 渲染，前段預覽與後段燒錄共用同一渲染器）。
- **語言處理**：OpenCC（`s2hk` + `t2hk` 香港繁體標準化）、內置港式粵文詞庫與同音錯字規則。
- **前端架構**：零打包依賴原生 HTML5 + CSS3 + ES Modules（無框架輕量高響應）。
- **資料持久化**：本機 JSON 原子寫入（`.tmp` → `replace`），搭配專案級自動快照備份目錄。

### 3.2 專案模組總覽
| 層級 | 檔案路徑 | 核心職責 |
| :--- | :--- | :--- |
| **後端核心** | `backend/main.py` | FastAPI 路由（42 個 REST/SSE 端點）、HTTP Range 串流、靜態資源防快取 |
| | `backend/queue_manager.py` | 單執行緒序列任務隊列、SSE EventHub、中斷任務恢復、欄位級合併防覆蓋 |
| | `backend/asr.py` | Qwen3-ASR + ForcedAligner 與 MLX Whisper 多引擎推論、智慧斷句與詞級時間對齊 |
| | `backend/proofreader.py` | 粵語／英文規則校對、本機 MLX LLM 語境校對、提詞器原稿對齊（尊重脫稿） |
| | `backend/converter.py` | 口語 ⇄ 港式書面 ⇄ 英文互譯、15+ 預設語種及自訂語言直接對譯、原軌道保護 |
| | `backend/highlighter.py` | 本地 AI / 規則自動分析對白重點關鍵詞（支援中英文與數字/品牌詞） |
| | `backend/glossary.py` | OpenCC 香港繁體轉換、內置粵語安全修正、自訂詞庫提示詞與替換規則 |
| | `backend/audio.py` | FFprobe 探測、16kHz/48kHz 音軌抽取、波形峰值、Pillow 渲染器與 FFmpeg 硬字幕燒錄 |
| | `backend/exporter.py` | SRT / VTT / ASS / TXT / JSON 匯出，以及外部 `.srt` / `.vtt` 解析匯入 |
| | `backend/storage.py` | 原子化 JSON 讀寫、樣式預設管理、自動字幕備份（最多保留 15 份）與還原 |
| | `backend/config.py` | 模型清單、路徑配置、macOS 香港繁體及歐美商業字體自動探索 |
| | `backend/models.py` | 完整 Pydantic 資料模型與請求 Schema |
| **前端模組** | `frontend/app.js` | 應用初始化、SSE 事件協調、專案列表、非破壞性背景結果合併 |
| | `frontend/js/state.js` | 共享前端狀態、常數、時間格式化與通知工具 |
| | `frontend/js/player.js` | 雙軌音視同步播放、可縮放互動波形拖拉調軸、可調高度預覽框、WYSIWYG 字幕拖拉 |
| | `frontend/js/editor.js` | 多軌道字幕編輯器、空軌道防呆提示、備份還原抽屜、對譯／校對／原稿／搜尋取代 |
| | `frontend/js/burn.js` | 硬字幕樣式控制項、字體自動切換、Style Presets 管理、MP4 燒錄隊列 UI |
| | `frontend/js/history.js` | 專案獨立 Undo / Redo 歷史棧（最多 80 步，含輸入與滑桿防抖合併） |
| | `frontend/js/modals.js` | 自訂詞庫與模型下載／系統設定彈窗 |
| **自動化測試** | `tests/test_api_and_audio.py`、`tests/test_glossary_and_export.py` | 18 項核心單元與端對端 API／燒錄／備份／防覆蓋整合測試 |

---

## 4. 功能需求規格（現有已實作基線）

### FR-01 批量媒體匯入與任務隊列（已實作 ✓）
- 支援批量拖放或點選匯入影片（`.mp4`, `.mov`, `.mkv`, `.webm`, `.m4v`, `.avi`, `.ts`）及音訊（`.mp3`, `.m4a`, `.wav`, `.flac`, `.aac`, `.ogg`, `.opus`）。
- 匯入時自動以 `ffprobe` 探測時長、解像度、原片幀率（FPS）、音視軌狀態及檔案大小，並於標題列完整展示。
- 左側批量任務隊列即時透過 SSE 更新處理階段與百分比進度；伺服器異常重啟時自動偵測並將中斷中的任務標記為可重試狀態，不會永遠卡死。

### FR-02 Apple Silicon MLX 多引擎語音辨識與智慧斷句（已實作 ✓）
- 內置 6 款精選本機模型與 1 款強制時間對齊模型：
  1. `mlx-community/Qwen3-ASR-1.7B-8bit` + `Qwen3-ForcedAligner-0.6B-8bit`（預設推薦，粵英雙強）
  2. `mlx-community/Qwen3-ASR-0.6B-8bit` + `Qwen3-ForcedAligner-0.6B-8bit`（輕量極速）
  3. `WinsonLi/whisper-large-v3-cantonese-mlx-4bit`（粵語微調版）
  4. `doggy8088/whisper-large-v2-cantonese-mlx-4bit`（粵語穩陣版）
  5. `mlx-community/whisper-large-v3-turbo`（極速粵英雙語）
  6. `mlx-community/whisper-large-v3-mlx`（FP16 全精度）
- 支援選擇原聲語言（`香港廣東話 yue` / `英文 en`），切換原聲語言時自動聯動合適的預設模型與輸出風格。
- 保留詞級時間軸（`cue.words`）供逐字卡拉 OK 使用；多階段斷句演算法保護英文單詞與子詞不被切斷，並按語音停頓與每行字數上限進行動態平衡。

### FR-03 雙重文字校對與提詞器參考原稿（已實作 ✓）
- 支援兩種校對引擎：
  - **規則即時引擎（免下載）**：秒速修正香港常見同音錯字（如「約會員→約會完」、「附約→赴約」）與英文常見縮寫、標點間距及句首大小寫。
  - **本地 AI 語境校對（MLX LLM）**：可選 `Qwen3-4B-Instruct-2507-4bit`、`Qwen2.5-7B-Instruct-4bit` 或 `Qwen3-8B-4bit`。
- **提詞器參考原稿（Reference Script）**：創作者可貼上原有講稿，AI 校對時僅以原稿作為專有名詞、品牌名與術語的權威拼寫參考，**嚴格保留創作者臨時脫稿（Ad-lib）內容**，不強行篡改時間軸講話。
- **英文連續段落大小寫規則**：將完整字幕視為連續段落，僅在真正新句子開頭或專有名詞處大寫，避免每條片段句首被錯誤大寫。
- 校對完成後顯示可展開的逐句 `原文 → 修正後` 差異明細橫幅，並支援一鍵 `⌘Z` 復原。

### FR-04 多語言軌道與直接對譯系統（已實作 ✓）
- 每條 `SubtitleCue` 獨立維護 4 條互不干擾的文字軌道：`spoken_text`（粵語口語）、`written_text`（港式書面語）、`english_text`（英文）、`translated_text`（指定對譯語言）。
- 支援 8 種即時檢視／匯出／燒錄模式：`粵語口語`、`書面語`、`英文`、`口語+書面`、`口語+英`、`書面+英`、`譯文`、`原文+譯文`。
- **直接對譯指定語言（🌐 對譯語言）**：在現有時間軸上直接以本機 AI 離線對譯至 15 種預設語言（港式書面語、香港廣東話口語、英文、台灣繁體、簡體中文、日文、韓文、西班牙文、法文、德文、葡萄牙文、泰文、越南文、印尼文、馬來文）或**任意自訂語言名稱**。

### FR-05 香港自訂詞庫與繁體標準化（已實作 ✓）
- 內置 OpenCC 雙步標準化（`s2hk` → `t2hk`）確保輸出純粹香港繁體用字（避免內地或台灣異體字混雜）。
- 支援開啟／關閉內置安全粵語修正、維護 ASR 專有名詞提示詞（`prompt_hints`）及精準替換規則（`rules`，支援區分大小寫與啟用開關），並可一鍵套用到現有專案或匯入／匯出 JSON 詞庫。

### FR-06 互動式播放器、可縮放波形時間軸與可調預覽框（已實作 ✓）
- **無雜訊雙軌預覽**：後端自動生成 48kHz 立體聲 16-bit PCM WAV（三角抖動 + `-1.5dB` headroom）搭配 HTTP Range 全長串流與自動漂移校正，徹底解決 `.mov`/`.mkv` 無聲或預覽電流雜音問題。
- **雙帶互動波形時間軸（86px）**：
  - 上半部顯示音訊波形，支援點按與拖拉跳轉播放頭。
  - 下半部顯示可互動字幕方塊（帶 `#序號` 與文字預覽），支援**左右邊界直接拖拉調長短**、**拖拉方塊中間整體平移**、**相鄰字幕與播放頭磁吸對齊**、即時浮動時間 HUD，以及 **1×–12× 縮放**與水平捲動條（支援 `⌘/Ctrl + 滾輪` 縮放）。
- **可拖拉調整高度之影片預覽框**：預覽畫面下方設有拖拉分隔條，支援 `150px` 至視窗高度 `78%` 自由縮放（拖拉即時顯示像素高度、自動記憶至 `localStorage`、雙擊或按鍵盤重設預設高度），字幕與影片嚴格按比例同步縮放。

### FR-07 專業字幕編輯器與防遺失資料安全機制（已實作 ✓）
- 支援逐句編輯、±0.1s 時間微調、在目前播放頭分割字幕、與下一句合併、新增／刪除句子、全軌道搜尋與取代、外部 `.srt` / `.vtt` 拖放或按鈕匯入。
- 支援專案獨立 **80 步 Undo / Redo（`⌘Z` / `⇧⌘Z`）**，打字與滑桿調整自動防抖聚合。
- **多層防覆蓋與資料保護**：
  1. **後端欄位級合併**：背景執行翻譯、校對、轉換、重點標記或硬字幕燒錄完成時，只將該任務擁有的目標欄位合併回最新磁碟版本，絕不覆蓋用戶期間在另一軌道（如已校對好的英文品牌名）所作的手動修改。
  2. **非破壞性原軌保護**：當英文內容暫存於 `spoken_text` 而 `english_text` 為空時執行中譯，系統先自動保留英文至 `english_text`，絕不原地覆寫。
  3. **覆蓋前確認防呆**：點擊「重新辨識」或覆蓋非空目標軌道（如已有英文字幕再點「→ 英文」）時，強制彈出詳細確認提示；切換專案自動同步原聲語言設定。
  4. **空軌道友善提示列**：切換至空白語言軌道時，明確提示原有字幕仍安全保存在其他軌道，並提供「一鍵複製到此軌道」與「切回原軌道」。
  5. **磁碟自動備份與一鍵還原（🕒 備份）**：每次重新辨識、校對、翻譯、轉換或匯入前，自動保存最多 15 份時間戳快照至 `data/projects/<id>/backups/`，隨時可一鍵還原（還原前亦自動備份當前狀態）。

### FR-08 100% 所見即所得預覽與短片進階特效（已實作 ✓）
- 直接於影片畫面上按住字幕自由拖拉位置（附水平／垂直中線磁吸參考線與頂部／置中／底部／水平置中快捷鍵）。
- 瀏覽器靜態預覽與 FFmpeg 燒錄**共用同一套後端 Pillow RGBA 渲染管線**，確保字體、換行、底框、描邊、陰影與位置 100% 像素一致；播放卡拉 OK 時無縫切換 60fps CSS 即時高亮，暫停自動回復精準 PNG 渲染。
- **短片爆款特效**：
  - **逐字高亮 / 卡拉 OK**：支援 `關閉`、`高亮底色膠囊（Reels 爆款）`、`逐字變色高亮`、`卡拉 OK 進度掃過` 四種模式，自動採用 ASR 詞級時間軸（未對齊時自動按字元權重平滑插值）。
  - **AI 自動分析對白重點 + 手動微調（🎯）**：支援一鍵以本機 AI（或規則）標記每句 1–4 個重點強調詞（品牌、數字、情緒關鍵詞）自動轉色；每句字幕亦支援展開詞彙按鈕點擊切換，或在輸入框反白文字後直接加入／移除。
  - **軟陰影（Drop Shadow）**：獨立 Gaussian Blur 透明陰影圖層，支援自由調整強度與柔化模糊半徑。

### FR-09 樣式預設（Style Presets）與智慧字體管理（已實作 ✓）
- 內置 5 套創作者樣式預設並支援一鍵儲存、覆蓋更新與刪除自訂預設：
  - `廣東話 Reels 風`、`英文財經風`、`粵英雙語 YouTube`、`無底框極簡白字`、`爆款卡拉OK短片`。
- **智慧字體探索與自動切換**：自動掃描 macOS 系統及用戶自裝字體；粵語／雙語預設選用 `PingFang HK (蘋方-港)`，純英文模式自動切換歐美商業字體（`Inter Bold` / `SF Pro Display Semibold/Bold` / `Helvetica Neue Bold` / `Avenir Next`），並針對日文、韓文、泰文等譯文提供自動字體 Fallback，防止缺字方框。

### FR-10 多格式匯出與 4K 硬字幕 MP4 燒錄隊列（已實作 ✓）
- **字幕檔匯出**：支援 `.srt`（帶 UTF-8 BOM 防剪片軟件亂碼）、`.vtt`、`.ass`、`.txt`、`.json`，依目前所選單語／雙語風格自動命名下載。
- **硬字幕 MP4 燒錄**：
  - 解像度選項：`保持原片`、`4K (2160p)`、`2K (1440p)`、`1080p`、`720p`、`480p`，嚴格保持原片長寬比（支援 9:16 直片與 16:9 橫片）。
  - 輸出幀率選項：預設 `保持原片 (source)`，可選 `60 / 30 / 24 fps`；超過 60fps 影片自動寫入 QuickTime `full-frame-rate-playback-intent=1` Metadata，徹底防止 macOS/iOS 誤判為慢動作。
  - 採用 Apple Silicon `h264_videotoolbox` 硬體加速，並於左下角獨立「硬字幕 MP4 隊列」管理排隊、進度、取消、下載、個別刪除與「清空已完成」釋放磁碟空間。

---

## 5. 核心資料模型與 API 端點清單

### 5.1 核心資料儲存結構
```text
data/
├── settings.json                 # 全域模型與預設生成參數
├── glossary.json                 # 香港自訂詞庫（prompt_hints + rules）
├── style_presets.json            # 自訂與覆蓋的字幕樣式預設
└── projects/
    └── proj_<id>/
        ├── project.json          # Project 主檔（含 cues、burn_in_options、hardsub_outputs）
        ├── source.<ext>          # 原始上傳影音檔案
        ├── audio_16k.wav         # 16kHz 單聲道 ASR 音軌
        ├── preview_audio_48k.wav # 48kHz 立體聲高音質預覽音軌
        ├── backups/              # 自動備份快照（bak_<timestamp>_<id>.json，上限 15 份）
        └── hardsubs/             # 已燒錄硬字幕 MP4 成品
```

### 5.2 REST 與 SSE API 總覽（共 42 個端點）
| 模組 | 方法與路徑 | 說明 |
| :--- | :--- | :--- |
| **系統與設定** | `GET /`、`GET /api/health`、`GET /api/events` | 前端入口、環境與字體檢測、SSE 實時事件流 |
| | `GET /api/models`、`POST /api/models/download` | 查詢本機模型快取狀態、觸發背景下載模型 |
| | `GET/PUT /api/settings`、`GET/PUT /api/glossary` | 讀寫全域設定與香港詞庫 |
| **專案與辨識** | `GET /api/projects`、`POST /api/projects/upload` | 列出專案、批量上傳影音並入隊辨識 |
| | `GET/DELETE /api/projects/{id}` | 讀取單一專案詳情、刪除專案與媒體檔案 |
| | `POST /api/projects/{id}/transcribe`、`POST /api/projects/{id}/cancel` | 重新辨識（先自動備份）、取消排隊中辨識 |
| **字幕編輯與備份** | `PUT /api/projects/{id}/cues`、`POST /api/projects/{id}/import-subtitles` | 儲存字幕、匯入 `.srt`/`.vtt`（先自動備份） |
| | `GET /api/projects/{id}/backups`、`POST /api/projects/{id}/backups/{bak_id}/restore` | 列出自動備份快照、一鍵還原指定版本 |
| | `PUT /api/projects/{id}/reference-script`、`POST /api/projects/{id}/apply-glossary`、`POST /api/projects/{id}/find-replace` | 儲存參考原稿、套用詞庫、全軌道搜尋取代 |
| **AI 加工處理** | `POST /api/projects/{id}/proofread`、`POST /api/projects/{id}/convert` | 規則／本機 AI 校對、口語⇄書面⇄英文轉換 |
| | `POST /api/projects/{id}/translate`、`POST /api/projects/{id}/auto-highlight` | 15+ 語言／自訂語言對譯、AI 對白重點標記 |
| **媒體與預覽** | `GET /api/projects/{id}/waveform`、`GET /api/projects/{id}/media`、`GET /api/projects/{id}/audio` | 波形峰值資料、Range 影片與 48kHz WAV 音軌串流 |
| | `PUT /api/projects/{id}/burn-options`、`POST /api/projects/{id}/subtitle-preview` | 儲存燒錄樣式、即時回傳像素級精準預覽 PNG |
| **樣式預設與輸出** | `GET/POST /api/style-presets`、`PUT/DELETE /api/style-presets/{id}` | 字幕樣式預設 CRUD |
| | `GET /api/projects/{id}/export` | 匯出 `.srt`/`.vtt`/`.ass`/`.txt`/`.json` |
| | `POST /api/projects/{id}/burn-in`、`GET /api/burn-jobs`、`DELETE /api/burn-jobs/completed`、`POST /api/burn-jobs/{id}/cancel`、`GET/DELETE /api/projects/{id}/hardsubs/{filename}` | 啟動硬字幕燒錄、隊列查詢、取消、下載與清理成品 |

---

## 6. 非功能性需求（NFR）

1. **私隱與離線優先**：除首次從 Hugging Face 下載開源模型權重外，全部轉錄、校對、翻譯、預覽與燒錄操作均在 `127.0.0.1` 本機完成，不向任何第三方 API 發送音視頻或字幕文本。
2. **效能與資源管理**：依賴 Apple Silicon Metal GPU 加速推論與 VideoToolbox 硬體編碼；後端採用單例快取模型與單一任務工作執行緒，避免同時載入多模型導致 Unified Memory 爆表。
3. **可靠性與容錯**：所有 JSON 寫入採原子替換；背景任務採欄位級合併寫入並於寫入前自動備份；伺服器啟動時自動清理異常中斷任務狀態。
4. **品質保證**：維護完整自動化測試套件（`pytest` 18/18 通過），涵蓋音訊探測、波形、4K/高幀率硬字幕、卡拉 OK 燒錄、詞庫、粵英校對、提詞器原稿 Prompt、SRT/VTT 匯入匯出、多語對譯、重點高亮及防覆蓋備份還原。

---

## 7. 產品演進藍圖（v1.0.0 已達成 → v1.1.0 下次更新優先級）

v1.0.0 已完成「簡易模式 × 進階模式」、雙 AI 模型校對、純中文書面語（港台通用）、本機模型儲存空間管理，以及獨立 Apple Silicon `.dmg` 封裝（並於乾淨 M5 16GB MacBook 實測通過）。下一版 **v1.1.0** 迭代優先級如下：

| 優先級 | 需求項目 | 目標與具體規格 |
| :--- | :--- | :--- |
| **P0 #1（下次更新最優先）** | **模型下載即時進度條 / 暫停 / 斷點續傳 / 重試** | 針對 Hugging Face 下載常斷線或不穩的真實痛點：1) 透過 SSE 即時顯示位元組級進度條（已下載 MB / 總容量、即時速度 MB/s、ETA），同步呈現於簡易模式與「模型與設定」；2) 支援隨時「⏸ 暫停 / 取消」並保留 `.incomplete` 已下載分片，再按「▶ 繼續」自動 HTTP Range 斷點續傳免重頭下載；3) 內置連線逾時自動指數退避重試（3 次）＋失敗一鍵「🔄 重試下載」按鈕（並支援選配 `HF_ENDPOINT` 鏡像備援）。 |
| **P0（v1.1.0 核心）** | **Tauri v2 原生桌面視窗合體（PR #7）** | 合併 PR #7 原生 `WKWebView` 視窗、暗黑 Splash、`Cmd+Q` 即時釋放 MLX 記憶體、Finder 下載整合與 12 處 `confirmDialog()`，接駁獨立 `--onedir` Sidecar 產出原生桌面版 `.dmg`（詳見 `docs/PR7_TAURI_INTEGRATION_PLAN.md`）。 |
| **P0（v1.1.0 核心）** | **長片壓力測試與長列表效能優化** | 驗證 30–60 分鐘長片（500+ 句字幕）的編輯流暢度（必要時加入字幕列表虛擬滾動）。 |
| **P1（高傳播賣點）** | **短片平台安全區參考線（Safe Zone）** | 預覽畫面上可切換顯示 IG Reels / YouTube Shorts / TikTok 右側互動按鈕與底部標題防遮擋輔助框。 |
| **P1（高傳播賣點）** | **第三語言（`translated_text`）AI 校對** | 延伸本機 MLX LLM 校對至日、韓、泰及自訂語言譯文軌道，支援一鍵潤飾與專有名詞一致性檢查。 |
| **P1（引流轉換）** | **首次啟動引導精靈（Onboarding）與版本更新檢查** | 自動偵測 Apple Silicon 型號與 RAM 推薦合適模型，並於介面提供 3 分鐘教學片入口與新版本提示。 |
| **P2（進階擴充）** | **專業剪片軟件專案匯出（FCPXML / Premiere）** | 直接匯出 Final Cut Pro / DaVinci Resolve / Premiere 時間軸字幕檔，打通進階後期工作流。 |
| **P2（進階擴充）** | **樣式預設分享（JSON 匯入／匯出）** | 讓創作者之間互相分享頻道字幕風格包，擴大社群口碑擴散。 |
