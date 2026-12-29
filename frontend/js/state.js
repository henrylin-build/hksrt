/* HKSRT · Shared Application State, Constants & Utilities */

export const state = {
  projects: [],
  burnJobs: [],
  activeProjectId: null,
  activeProject: null,
  activeStyle: "spoken", // spoken | written | english | bilingual | spoken_en | written_en | translated | source_translated
  activeCueId: null,
  waveform: [],
  timelineZoom: 1,
  timelineScroll: 0,
  models: { asr_models: [], aligner_models: [], llm_models: [] },
  modelDownloads: {},
  fonts: [],
  styleMeta: {},
  translationLanguages: [],
  stylePresets: [],
  settings: null,
  glossary: null,
  saveTimer: null,
  isDirty: false,
  sse: null,
  volume: 1.0,
  isMuted: false,
  useSeparateAudio: false,
  lastAudioSyncMs: 0,
  isDraggingSubtitle: false,
  draggingOverlayId: null,
  selectedOverlayId: null,
  overlaySaveTimer: null,
  stageRect: { left: 0, top: 0, width: 0, height: 0 },
  previewCache: new Map(),
  previewTimer: null,
  previewAbort: null,
  lastPreviewKey: null,
  pendingPreviewKey: null,
  burnSaveTimer: null,
  refScriptSaveTimer: null,
  historyByProject: new Map(),
  typingBurstActive: false,
  typingBurstTimer: null,
  sliderBurstActive: false,
  sliderBurstTimer: null,
};

export const $ = (id) => document.getElementById(id);

export const STATUS_LABELS = {
  queued: { text: "排隊中", cls: "tag-queued" },
  extracting: { text: "抽音軌", cls: "tag-running" },
  transcribing: { text: "辨識中", cls: "tag-running" },
  postprocessing: { text: "斷句中", cls: "tag-running" },
  proofreading: { text: "校對中", cls: "tag-running" },
  converting: { text: "轉換中", cls: "tag-running" },
  completed: { text: "已完成", cls: "tag-completed" },
  failed: { text: "失敗", cls: "tag-failed" },
  cancelled: { text: "已取消", cls: "tag-failed" },
};

export const STYLE_NAMES = {
  spoken: "廣東話口語（粵文）",
  written: "港式書面語（香港繁體）",
  english: "英文字幕 (English)",
  bilingual: "雙語對照（口語 + 書面語）",
  spoken_en: "粵英雙語（口語 + 英文）",
  written_en: "中英雙語（書面語 + 英文）",
  translated: "指定語言譯文",
  source_translated: "雙語對譯（原文 + 譯文）",
};

/** Synchronize left-rail quick upload selectors & editor engine dropdown from AppSettings. */
export function syncQuickControlsFromSettings(settings = state.settings) {
  if (!settings) return;
  if ($("quickSourceLang")) $("quickSourceLang").value = settings.default_source_language || "yue";
  if ($("quickModel")) $("quickModel").value = settings.asr_model;
  if ($("quickStyle")) $("quickStyle").value = settings.default_target_style;
  if ($("quickProofread")) {
    $("quickProofread").value = settings.enable_proofread === false
      ? "off"
      : (settings.default_proofread_engine || "rules");
  }
  if ($("quickEngine")) $("quickEngine").value = settings.default_convert_engine;
  if ($("convertEngine")) $("convertEngine").value = settings.default_convert_engine;
}

export function toast(message, kind = "info", durationMs = 3600) {
  const el = document.createElement("div");
  el.className = `toast ${kind === "ok" ? "toast-ok" : kind === "err" ? "toast-err" : ""}`;
  el.textContent = message;
  $("toastContainer").appendChild(el);
  setTimeout(() => {
    el.style.opacity = "0";
    el.style.transition = "opacity 0.25s";
    setTimeout(() => el.remove(), 260);
  }, durationMs);
}

export function formatTime(sec) {
  if (!Number.isFinite(sec) || sec < 0) sec = 0;
  const totalMs = Math.round(sec * 1000);
  const mins = Math.floor(totalMs / 60000);
  const secs = Math.floor((totalMs % 60000) / 1000);
  const cs = Math.floor((totalMs % 1000) / 10);
  return `${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}.${String(cs).padStart(2, "0")}`;
}

export function parseTimeInput(str, fallback = 0) {
  const s = String(str || "").trim();
  if (!s) return fallback;
  if (/^\d+(\.\d+)?$/.test(s)) return Math.max(0, parseFloat(s));
  const parts = s.split(":").map((p) => parseFloat(p));
  if (parts.some((n) => Number.isNaN(n))) return fallback;
  if (parts.length === 2) return Math.max(0, parts[0] * 60 + parts[1]);
  if (parts.length === 3) return Math.max(0, parts[0] * 3600 + parts[1] * 60 + parts[2]);
  return fallback;
}

export function formatDurationShort(sec) {
  if (!sec || sec <= 0) return "--:--";
  const m = Math.floor(sec / 60);
  const s = Math.floor(sec % 60);
  return `${m}:${String(s).padStart(2, "0")}`;
}

export function formatBytes(bytes) {
  if (!bytes) return "";
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(0)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

export function formatFps(fps) {
  const n = Number(fps);
  if (!Number.isFinite(n) || n <= 0) return "";
  if (Math.abs(n - Math.round(n)) < 0.01) return `${Math.round(n)}fps`;
  return `${Number(n.toFixed(2))}fps`;
}

export function escapeHtml(str) {
  return String(str || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

export function autoResizeTextarea(ta) {
  ta.style.height = "auto";
  ta.style.height = `${Math.max(34, ta.scrollHeight)}px`;
}

export async function api(url, opts = {}) {
  const res = await fetch(url, opts);
  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    try {
      const err = await res.json();
      detail = err.detail || detail;
    } catch (_) {}
    throw new Error(detail);
  }
  return res.json();
}

export function showBanner(progress, message) {
  $("progressBanner").classList.remove("hidden");
  $("progressMessage").textContent = message || "處理中...";
  const pct = Math.max(0, Math.min(100, Math.round((progress || 0) * 100)));
  $("progressPercent").textContent = `${pct}%`;
  $("progressFill").style.width = `${pct}%`;
}

export function hideBanner() {
  $("progressBanner").classList.add("hidden");
}

export function updateStageProgress(status, progress, message) {
  if (["queued", "extracting", "transcribing", "postprocessing", "proofreading", "converting"].includes(status)) {
    showBanner(progress, message);
  } else {
    hideBanner();
  }
}

let activeConfirmClose = null;

/**
 * Promise-based in-app confirmation modal compatible with both standard browsers
 * and Tauri WKWebView (where native modal dialogs are ignored).
 *
 * Safety guard: when `danger` is true, focus defaults to Cancel and pressing Enter
 * while Cancel or the backdrop is focused will never accidentally trigger Confirm.
 */
export function confirmDialog(optionsOrMessage) {
  const opts =
    typeof optionsOrMessage === "string"
      ? { message: optionsOrMessage }
      : (optionsOrMessage || {});
  const {
    title = "確認操作",
    message = "",
    confirmText = "確定",
    cancelText = "取消",
    danger = false,
  } = opts;

  const modal = $("confirmModal");
  const titleEl = $("confirmModalTitle");
  const msgEl = $("confirmModalMessage");
  const okBtn = $("btnConfirmOk");
  const cancelBtn = $("btnConfirmCancel");
  const closeBtn = $("btnConfirmClose");

  if (!modal || !titleEl || !msgEl || !okBtn || !cancelBtn || !closeBtn) {
    return Promise.resolve(false);
  }

  // Safely resolve and clean up any previous open confirm dialog without leaking listeners
  if (activeConfirmClose) {
    activeConfirmClose(false);
  }

  const prevFocus = document.activeElement;
  titleEl.textContent = title;
  msgEl.textContent = message;
  okBtn.textContent = confirmText;
  cancelBtn.textContent = cancelText;
  okBtn.className = danger ? "btn btn-danger" : "btn btn-primary";

  modal.classList.remove("hidden");

  return new Promise((resolve) => {
    let settled = false;

    const finish = (result) => {
      if (settled) return;
      settled = true;
      okBtn.removeEventListener("click", onOk);
      cancelBtn.removeEventListener("click", onCancel);
      closeBtn.removeEventListener("click", onCancel);
      modal.removeEventListener("click", onBackdropClick);
      window.removeEventListener("keydown", onKeyDown, true);
      if (activeConfirmClose === finish) {
        activeConfirmClose = null;
      }
      modal.classList.add("hidden");
      if (prevFocus && document.contains(prevFocus)) {
        try {
          prevFocus.focus();
        } catch (_) {}
      }
      resolve(Boolean(result));
    };

    const onOk = () => finish(true);
    const onCancel = () => finish(false);
    const onBackdropClick = (e) => {
      if (e.target === modal) finish(false);
    };

    const focusables = [closeBtn, cancelBtn, okBtn];
    const onKeyDown = (e) => {
      if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        finish(false);
        return;
      }
      if (e.key === "Tab") {
        const idx = focusables.indexOf(document.activeElement);
        e.preventDefault();
        const dir = e.shiftKey ? -1 : 1;
        const nextIdx =
          idx === -1
            ? (e.shiftKey ? focusables.length - 1 : 0)
            : (idx + dir + focusables.length) % focusables.length;
        focusables[nextIdx].focus();
        return;
      }
      if (e.key === "Enter") {
        const active = document.activeElement;
        if (active === cancelBtn || active === closeBtn) {
          e.preventDefault();
          e.stopPropagation();
          finish(false);
          return;
        }
        if (danger) {
          e.preventDefault();
          e.stopPropagation();
          if (active === okBtn) {
            finish(true);
          }
          return;
        }
        e.preventDefault();
        e.stopPropagation();
        finish(true);
      }
    };

    activeConfirmClose = finish;
    okBtn.addEventListener("click", onOk);
    cancelBtn.addEventListener("click", onCancel);
    closeBtn.addEventListener("click", onCancel);
    modal.addEventListener("click", onBackdropClick);
    window.addEventListener("keydown", onKeyDown, true);

    if (danger) {
      cancelBtn.focus();
    } else {
      okBtn.focus();
    }
  });
}
