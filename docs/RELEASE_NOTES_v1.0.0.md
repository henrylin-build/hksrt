# HKSRT v1.0.0 — 香港創作者本機字幕工作站（Apple Silicon 正式公開版）

> **100% 免費開源 · 100% 本機離線 · 零月費 · 零浮水印 · 無分鐘限制**  
> 已於乾淨 **Apple Silicon M1 與 M5 16GB RAM MacBook** 實機安裝並驗證通過（支援 M1 / M2 / M3 / M4 / M5）。

---

## ⬇ 下載與安裝

1. 下載本頁下方附件 **`HKSRT-AppleSilicon.dmg`**（316 MB，已內置靜態 arm64 FFmpeg/FFprobe 與 MLX Metal 執行環境，**免裝 Python / Homebrew**）。
2. 雙擊打開 `.dmg`，將 **`HKSRT.app`** 拖入 **`Applications`（應用程式）**。
3. **首次打開放行（只需做一次）**：因本工具為免費開源專案、未向 Apple 繳費公證，若 macOS 提示「無法驗證開發者」或「已損毀」，打開終端機執行：
   ```bash
   xattr -cr /Applications/HKSRT.app
   ```
   或先雙擊一次後，於 **系統設定 → 私隱與保安** 最底部點擊「**仍要打開**」。

### 檔案校驗（SHA-256）
```text
d3cdcbaac3cc63421e907854bc0bb6e279e2f5d0bf9a65ee7648cc8fd5233138  HKSRT-AppleSilicon.dmg
```

---

## ✨ v1.0.0 主要亮點

- **⚡ 簡易模式 × 🎛️ 進階模式一鍵切換**：開箱預設三步極簡流程（放入影片 → 一鍵生成字幕 → 揀風格下載 MP4/SRT），全響應式排版適配 13"/14" MacBook 螢幕，隨時一鍵切換完整專業多軌工作站。
- **🤖 雙 AI 模型高精度辨識＋校對**：預設 **Qwen3-ASR 1.7B + ForcedAligner 0.6B (MLX 8-bit)** 辨識與詞級時間軸對齊，自動串接 **Qwen3 4B (MLX 4-bit)** 本地語境校對，並支援貼入提詞器原稿鎖定品牌與專有名詞拼字；階段間自動釋放 Unified Memory，8GB/16GB Mac 亦可穩定運行。
- **🌐 免重辨識直接轉換與翻譯**：保留已手動修改的句子與時間軸，支援廣東話口語、港式書面語、**📝 純中文書面語（港台通用・無中英夾雜）**、一鍵直譯英文、粵英雙語及 **15+ 種語言對譯**。
- **📱 9:16 豎屏短片自動適配**：自動讀取並修正 iPhone ±90° 直拍旋轉元數據、鎖定字幕於實際畫面邊界不溢出黑邊、按畫面比例自適應字號與每行字數上限。
- **✨ 短片進階特效與樣式預設**：5 款內置招牌 Style Presets、卡拉 OK 逐字高亮（膠囊 / 單字變色 / 進度掃過）、🎯 本機 AI 自動標記對白重點、互動波形拖拉時間軸與動態多軌額外標題／水印（最多 30 層）。
- **🎬 WYSIWYG 4K / 高幀率硬字幕燒錄**：預覽與成品 100% 一致，支援 Apple Silicon `h264_videotoolbox` 硬體加速、4K (2160p)、120fps QuickTime 防慢動作保護，以及 `.SRT` / `.VTT` / `.ASS` / `.TXT` / `.JSON` 匯入匯出。
- **💾 本機 AI 模型下載管理與空間清理**：內置**位元組級即時下載進度條（網速／剩餘時間）、⏸ 暫停、▶ HTTP Range 斷點續傳、不穩自動重試（3 次）及 Hugging Face 鏡像站切換**；並可於「模型與設定」即時查看已下載模型容量，逐個刪除或一鍵清空全部模型釋放硬碟空間。

---

## 🧹 系統需求與乾淨移除

- **系統需求**：Apple Silicon Mac（M1–M5）、macOS 13.0+、8GB RAM 以上。
- **完全移除 App（無殘留）**：將 `/Applications/HKSRT.app` 拖入廢紙簍，並刪除 `~/Library/Application Support/HKSRT/` 資料夾即可清空所有項目、設定與模型檔案。

---

## 關於作者與企業客製

由 **[@henrylin.build](https://www.threads.com/@henrylin.build)** 開源維護；如團隊或企業需要客製化本機 AI 工作流或私有化影音工具開發，歡迎於 Threads 私訊聯絡 [@henrylin.build](https://www.threads.com/@henrylin.build)。
