<div align="center">

# HKSRT · 香港創作者本機字幕工作站

**100% 免費開源 · 100% Apple Silicon 本機離線 · 零月費 · 零浮水印 · 無分鐘限制**

專為香港內容創作者、YouTuber、短片製作人及中小企打造的本機 **廣東話口語 / 港式書面語 / 純中文書面語 / 英語 / 多語言** 影片字幕工作站。

<p>
  <a href="https://github.com/henrylin-build/hksrt/releases/latest">
    <img src="https://img.shields.io/badge/⬇_免費下載_macOS_版-v1.0.0_(Apple_Silicon)-f59e0b?style=for-the-badge" alt="下載 macOS 版 v1.0.0" />
  </a>
  <a href="https://henrylin-build.github.io/hksrt/">
    <img src="https://img.shields.io/badge/🌐_公開下載介紹頁-GitHub_Pages-10b981?style=for-the-badge" alt="公開下載介紹頁" />
  </a>
</p>

<p>
  <img src="https://img.shields.io/badge/Apple_Silicon-M1%20%7C%20M2%20%7C%20M3%20%7C%20M4%20%7C%20M5-0f172a?style=flat-square&logo=apple" alt="Apple Silicon M1-M5" />
  <img src="https://img.shields.io/badge/macOS-13.0%2B_(Ventura%20%2F%20Sonoma%20%2F%20Sequoia)-1e293b?style=flat-square" alt="macOS 13+" />
  <img src="https://img.shields.io/badge/Engine-MLX_Local_AI_(Offline)-38bdf8?style=flat-square" alt="MLX Local AI" />
  <img src="https://img.shields.io/badge/Watermark-ZERO-10b981?style=flat-square" alt="Zero Watermark" />
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-a78bfa?style=flat-square" alt="MIT License" /></a>
  <a href="https://www.threads.com/@henrylin.build"><img src="https://img.shields.io/badge/Built_by-@henrylin.build-f59e0b?style=flat-square" alt="Built by @henrylin.build" /></a>
</p>

</div>

---

## 為什麼做 HKSRT？

市面上大部分廣東話字幕 SaaS 都要每月付費、按分鐘扣額度、或者要把商業影片上傳到第三方雲端伺服器。  
**HKSRT 完全跑在你自己的 Apple Silicon Mac 上**：
- **永久免費、零浮水印、無限長度**：沒有月費、沒有訂閱牆、沒有試用期。
- **100% 離線不離機**：影片、音訊、公司簡報、提詞器原稿全程留在本機硬碟，絕不上傳雲端。
- **雙 AI 模型 + 提詞器原稿校對**：先由 **Qwen3-ASR 1.7B + ForcedAligner** 生成詞級時間軸（支援 **⚡ 加速短片 0.85× 慢聽補償**），再由本地 **Qwen3 4B/8B MLX LLM** 結合上下文與原稿捉出粵語同音錯字（如 `氣管 → 器官`、`視覺平衡 → 視覺疲勞`）與品牌專有名詞。
- **新手 30 秒上手 × 綜藝感動畫工作站**：內置 **`⚡ 簡易模式`**（預設，三步出片）與 **`🎛️ 進階模式`**一鍵無縫切換，兩邊均支援 **🎉 AI 一鍵生成綜藝動畫花字**、主字幕彈跳／滑入／重擊進場動畫與重點詞放大 1.25×。

---

## 一鍵安裝（一般用戶・免裝 Python / Homebrew）

> 已於乾淨 **Apple Silicon M1 與 M5 16GB RAM MacBook** 實機驗證通過，內置靜態 FFmpeg 與完整 MLX 執行環境。

1. 前往 **[Releases 最新版本頁面](https://github.com/henrylin-build/hksrt/releases/latest)** 下載 **`HKSRT-AppleSilicon.dmg`**（約 316 MB）。
2. 雙擊打開 `.dmg`，將 **`HKSRT.app`** 拖入 **`Applications`（應用程式）** 資料夾。
3. **首次打開（未經 Apple 付費公證 App 必做一次）**：
   - 因本專案為免費開源工具，暫未向 Apple 繳交年費公證，首次雙擊時 macOS 可能會提示「無法驗證開發者」或「已損毀」。
   - **方法 A（推薦）**：打開終端機（Terminal）貼上以下一行按 Enter，之後即可正常雙擊啟動：
     ```bash
     xattr -cr /Applications/HKSRT.app
     ```
   - **方法 B（系統設定）**：先雙擊一次 `HKSRT.app`，再到 **系統設定 → 私隱與保安** 拉到最底按「**仍要打開**」。
4. 首次按「✨ 一鍵生成字幕」時會自動從 Hugging Face 下載離線 AI 模型（只需一次，約 2–5 GB，下載後即可 100% 斷網使用）；**內置即時位元組進度條、網速／剩餘時間、⏸ 暫停、▶ 斷點續傳、斷線自動重試（3 次）及 Hugging Face 鏡像加速站切換**，網絡唔穩亦唔會浪費已下載進度。

### 徹底移除與空間管理
- **釋放模型空間**：點擊介面右上角「**模型與設定**」，可即時查看每個本機 AI 模型佔用容量，並逐個刪除或一鍵「**🗑 清空全部模型**」。
- **完全移除整個 App（無殘留）**：
  1. 將 `/Applications/HKSRT.app` 拖入廢紙簍。
  2. 刪除 `~/Library/Application Support/HKSRT/`（包含所有項目、設定、日誌與已下載模型）。

---

## 核心功能一覽

| 模組 | 亮點功能 |
|---|---|
| **⚡ 簡易模式（預設）** | 零術語三步出片：① 放入影片 → ② 一鍵雙 AI 生成字幕或直接匯入／拖放 `.SRT/.VTT` → ③ 揀 5 款現成風格、開綜藝動畫花字並直接下載 MP4 / SRT；支援拖拉調整預覽畫面高度、時間軸拖拉條、`-2s / +2s` 微調與 `⌘Z` 復原。 |
| **🤖 雙 AI 模型＋加速片慢聽** | 預設 **Qwen3-ASR 1.7B + ForcedAligner 0.6B (MLX 8-bit)** 辨識與詞級對齊 + **Qwen3 4B (MLX 4-bit)** 語境校對；支援 **⚡ 加速影片／快語速 0.85× 慢聽補償（自動還原原片時間軸）**；階段間自動釋放記憶體保護 8GB/16GB Mac。 |
| **📄 原稿對照 + 香港詞庫** | 貼上提詞器原稿或公司產品清單，對齊實際口語時間軸並鎖定品牌拼字，同時保留臨時脫稿內容；內置 OpenCC `s2hk` 香港標準繁體（保護粵語「郁」）與自訂替換詞庫。 |
| **🌐 免重辨識直譯與 9 種風格** | 保留已改好嘅字幕與時間軸，一鍵切換／直譯：**廣東話口語**、**港式書面語**、**📝 純中文書面語（港台通用・無中英夾雜）**、**一鍵直譯英文**、**粵英雙語**及 **15+ 種語言對譯**（日、韓、台繁、簡、泰、西、法、德或自訂語言）。 |
| **📱 9:16 豎屏自動適配** | 自動修正 iPhone ±90° 直拍旋轉元數據；預覽與燒錄字號比例 100% 一致，自動鎖定畫面邊界防溢出黑邊，並自動切換 `細 / 中 / 大` 比例字號與豎屏每行字數上限。 |
| **🎉 AI 綜藝花字與動畫特效** | **✨ AI 一鍵分析全片高光位生成綜藝動態花字**（雙層粗描邊、微斜角度、`彈跳 Pop / 重擊 Slam / 滑入 Slide` 動畫，全部落入多軌時間軸自由改字拖位）；主字幕支援 **`Pop / Slide / Slam` 進場動畫**、**重點詞變色放大 1.25×**、逐字卡拉 OK 與 5 款招牌 Style Presets（簡易及進階模式同步可用）。 |
| **🎛️ 進階多軌與防覆蓋保護** | 互動波形直接拖拉字幕起止邊界（1×–12× 縮放）、最多 30 層動態多軌額外標題／水印、48kHz 無電流雜音預覽音軌、欄位級合併防覆蓋、15 份自動快照備份一鍵還原。 |
| **🎬 WYSIWYG 4K 硬字幕燒錄** | 預覽與成品共用 Pillow RGBA 渲染引擎，Apple Silicon `h264_videotoolbox` 硬體加速，支援原畫質至 **4K (2160p)**、**24/30/60/原片幀率（含 120fps QuickTime 防慢動作保護）**，以及 `.SRT` / `.VTT` / `.ASS` / `.TXT` / `.JSON` 匯入匯出。 |
| **💾 模型斷點續傳與空間管理** | 支援**位元組級即時下載進度條（網速／剩餘時間）、⏸ 暫停、▶ HTTP Range 斷點續傳、斷線自動重試（3 次）及鏡像站切換**；於「模型與設定」隨時查看佔用容量、逐個刪除或一鍵清空全部本機模型。 |

---

## 系統需求

- **晶片**：Apple Silicon Mac（**M1 / M2 / M3 / M4 / M5** 全系列）
- **系統**：macOS 13.0 (Ventura) 或以上
- **記憶體**：8GB RAM 起即可流暢運行預設雙模型（16GB+ 可同時暢玩 7B/8B 進階校對模型）
- **硬碟空間**：App 本體約 720 MB（DMG 約 316 MB）；離線 AI 模型按需下載約 2–5 GB（隨時可於介面一鍵清除）

---

## 關於作者與企業客製

**HKSRT** 由香港創作者與獨立開發者 **[@henrylin.build](https://www.threads.com/@henrylin.build)** 開發及開源維護，永久免費提供予香港內容創作者與中小企使用。  
如你的公司或團隊需要**客製化本機 AI 工作流、私有化影片／字幕自動化管線、專屬品牌詞庫或內部工具開發**，歡迎直接於 Threads 私訊聯絡：  
- **Threads**：[@henrylin.build](https://www.threads.com/@henrylin.build)  
- **GitHub**：[henrylin-build/hksrt](https://github.com/henrylin-build/hksrt)

---

## 完整文件

- [產品功能總覽 (`docs/PRODUCT_FEATURES.md`)](docs/PRODUCT_FEATURES.md)
- [公開下載介紹頁 (`docs/index.html`)](docs/index.html)
- [v1.0.0 發布說明 (`docs/RELEASE_NOTES_v1.0.0.md`)](docs/RELEASE_NOTES_v1.0.0.md)
- [產品需求與架構基線 (`docs/PRD.md`)](docs/PRD.md)
- [PR #7 Tauri v2 原生桌面視窗合體計劃 (`docs/PR7_TAURI_INTEGRATION_PLAN.md`)](docs/PR7_TAURI_INTEGRATION_PLAN.md)

---

## 開發者指南（從原始碼啟動與打包）

### 1. 本機開發環境安裝

```bash
# 安裝 FFmpeg（僅原始碼開發模式需要；打包版已內置靜態 FFmpeg）
brew install ffmpeg

# 建立虛擬環境並安裝依賴
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

# 啟動工作站（自動尋找可用埠，預設 8765 / 8766）
./start.sh
```

### 2. 測試與程式碼檢查

```bash
# 執行後端單元、API 與前端 ES Modules 零循環依賴測試
.venv/bin/pytest -v

# Python Linter (Ruff)
.venv/bin/ruff check backend/ tests/ packaging/

# Frontend JS/CSS Linter (Biome)
npx @biomejs/biome lint frontend/
```

### 3. 自行打包獨立 macOS `.app` / `.dmg`

```bash
# 建置包含靜態 arm64 FFmpeg 與 mlx.metallib 的獨立 HKSRT.app 與 HKSRT-AppleSilicon.dmg
bash packaging/build_app.sh

# 執行三關硬驗收（otool -L 掃描、MLX 資源檢查、斷 Cache 冷啟動端到端實測）
.venv/bin/python packaging/verify_app.py
```

---

## 開源授權

本專案採用 [MIT License](LICENSE) 開源授權，歡迎香港內容創作者、中小企及開發者免費使用、修改與分享。

---

<div align="center">
  <sub>Built by <a href="https://www.threads.com/@henrylin.build">@henrylin.build</a> for Hong Kong Content Creators &amp; SMEs · 100% Local · 100% Free</sub>
</div>
