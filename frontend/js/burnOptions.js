/* HKSRT · Burn-In Style Controls, Fonts, Resolution & FPS Presets */

import { $, api, formatFps, state } from "./state.js";
import { emit, on } from "./bus.js";
import {
  createHistorySnapshot,
  pushUndoSnapshot,
  recordSliderBurst,
  registerBurnOptionsReader,
} from "./history.js";

// --- Fonts ---

export function getDefaultFontForStyle(style) {
  if (style === "english") {
    const en = (state.fonts || []).find((f) => f.category === "english");
    if (en) return en.path;
  }
  const cjk = (state.fonts || []).find((f) => f.supports_cjk !== false);
  return cjk ? cjk.path : ((state.fonts || [])[0]?.path || "");
}

export function getFontMeta(path) {
  return (state.fonts || []).find((f) => f.path === path) || null;
}

export function syncFontForStyle(style) {
  const sel = $("burnFont");
  if (!sel || !state.fonts.length) return false;
  const curMeta = getFontMeta(sel.value);
  const defaultCjk = getDefaultFontForStyle("spoken");
  const defaultEn = getDefaultFontForStyle("english");

  if (style === "english") {
    if ((!sel.value || sel.value === defaultCjk) && defaultEn && sel.value !== defaultEn) {
      sel.value = defaultEn;
      return true;
    }
  } else {
    if (curMeta && curMeta.supports_cjk === false && defaultCjk && sel.value !== defaultCjk) {
      sel.value = defaultCjk;
      return true;
    }
  }
  return false;
}

export function populateFontDropdown(fonts) {
  state.fonts = fonts || [];
  const sel = $("burnFont");
  if (!sel) return;
  sel.innerHTML = "";
  const enFonts = state.fonts.filter((f) => f.category === "english");
  const cjkFonts = state.fonts.filter((f) => f.category !== "english");

  if (enFonts.length && cjkFonts.length) {
    const grpCjk = document.createElement("optgroup");
    grpCjk.label = "香港繁體字體（粵語 / 雙語）";
    cjkFonts.forEach((f) => {
      const opt = document.createElement("option");
      opt.value = f.path;
      opt.textContent = f.name;
      grpCjk.appendChild(opt);
    });
    const grpEn = document.createElement("optgroup");
    grpEn.label = "歐美商業英文字體（純英文推薦）";
    enFonts.forEach((f) => {
      const opt = document.createElement("option");
      opt.value = f.path;
      opt.textContent = f.name;
      grpEn.appendChild(opt);
    });
    sel.appendChild(grpCjk);
    sel.appendChild(grpEn);
  } else {
    state.fonts.forEach((f) => {
      const opt = document.createElement("option");
      opt.value = f.path;
      opt.textContent = f.name;
      sel.appendChild(opt);
    });
  }
  emit("fonts:loaded", state.fonts);
}

// --- Resolution & FPS Options ---

export let RESOLUTION_PRESETS = [
  { id: "source", label: "保持原片解像度", short: "原畫質", shortSide: null },
  { id: "4k", label: "4K", short: "4K", shortSide: 2160 },
  { id: "1440p", label: "2K (1440p)", short: "2K", shortSide: 1440 },
  { id: "1080p", label: "1080p Full HD", short: "1080p", shortSide: 1080 },
  { id: "720p", label: "720p HD", short: "720p", shortSide: 720 },
  { id: "480p", label: "480p SD", short: "480p", shortSide: 480 },
];

export function setResolutionPresets(presets) {
  if (!Array.isArray(presets) || !presets.length) return;
  RESOLUTION_PRESETS = presets.map((p) => ({
    id: p.id,
    label: p.label,
    short: p.short || p.label,
    shortSide: p.short_side ?? p.shortSide ?? null,
  }));
}

export function computeTargetDimensions(srcW, srcH, shortSide) {
  if (!srcW || !srcH) return null;
  if (!shortSide) return [srcW - (srcW % 2), srcH - (srcH % 2)];
  const ratio = shortSide / Math.min(srcW, srcH);
  const outW = Math.max(2, Math.round((srcW * ratio) / 2) * 2);
  const outH = Math.max(2, Math.round((srcH * ratio) / 2) * 2);
  return [outW, outH];
}

export function populateResolutionOptions(mediaInfo) {
  const sel = $("burnResolution");
  if (!sel) return;
  const prev = sel.value || "source";
  const w = mediaInfo?.width || 0;
  const h = mediaInfo?.height || 0;
  sel.innerHTML = "";
  RESOLUTION_PRESETS.forEach((p) => {
    const opt = document.createElement("option");
    opt.value = p.id;
    const dims = computeTargetDimensions(w, h, p.shortSide);
    opt.textContent = dims ? `${p.label} (${dims[0]}×${dims[1]})` : p.label;
    sel.appendChild(opt);
  });
  sel.value = prev;
}

export function populateFpsOptions(mediaInfo) {
  const sel = $("burnFps");
  if (!sel) return;
  const prev = sel.value || "source";
  const srcFps = Number(mediaInfo?.fps || 0);
  const srcLabel = formatFps(srcFps);
  const presets = [
    {
      id: "source",
      label: srcLabel ? `保持原片 (${srcLabel})` : "保持原片幀率",
    },
    { id: "60", label: "60 fps（流暢）" },
    { id: "30", label: "30 fps（檔案細）" },
    { id: "24", label: "24 fps（電影感）" },
  ];
  sel.innerHTML = "";
  presets.forEach((p) => {
    const opt = document.createElement("option");
    opt.value = p.id;
    opt.textContent = p.label;
    sel.appendChild(opt);
  });
  sel.value = presets.some((p) => p.id === prev) ? prev : "source";
}

// --- Burn Options UI Sync ---

export function getBurnOptionsFromUI() {
  const shadowOpacity = Number($("burnShadowOpacity")?.value ?? 72) / 100;
  return {
    style: state.activeStyle,
    font_path: $("burnFont").value || null,
    font_size: Number($("burnFontSize").value) || 56,
    text_color: $("burnTextColor").value || "#FFFFFF",
    secondary_color: $("burnSecondaryColor").value || "#FDE047",
    stroke_color: $("burnStrokeColor").value || "#000000",
    stroke_width: Number($("burnStrokeWidth").value),
    bg_enabled: Number($("burnBgOpacity").value) > 0,
    bg_color: "#000000",
    bg_opacity: Number($("burnBgOpacity").value) / 100,
    pos_x: Math.max(0.05, Math.min(0.95, Number($("burnPosX").value) / 100)),
    pos_y: Math.max(0.05, Math.min(0.95, Number($("burnPosY").value) / 100)),
    max_width_ratio: Math.max(0.35, Math.min(0.98, Number($("burnMaxWidth").value) / 100)),
    output_resolution: $("burnResolution")?.value || "source",
    output_fps: $("burnFps")?.value || "source",
    shadow_enabled: shadowOpacity > 0,
    shadow_color: "#000000",
    shadow_opacity: shadowOpacity,
    shadow_offset: 4,
    shadow_blur: Number($("burnShadowBlur")?.value ?? 6),
    emphasis_enabled: true,
    emphasis_color: $("burnEmphasisColor")?.value || "#FACC15",
    emphasis_scale: Math.max(1.0, Math.min(1.5, Number($("burnEmphasisScale")?.value || 100) / 100)),
    subtitle_animation: $("burnSubtitleAnim")?.value || "none",
    karaoke_mode: $("burnKaraokeMode")?.value || "off",
    karaoke_color: $("burnKaraokeColor")?.value || "#FDE047",
    karaoke_text_color: $("burnKaraokeTextColor")?.value || "#111827",
  };
}

registerBurnOptionsReader(getBurnOptionsFromUI);

export function loadBurnOptionsIntoUI(opts, styleOverride = null) {
  if (!opts) return;
  const effStyle = styleOverride || state.activeStyle || opts.style || "spoken";
  if ($("burnResolution")) {
    $("burnResolution").value = opts.output_resolution || "source";
  }
  if ($("burnFps")) {
    const val = opts.output_fps && opts.output_fps !== "auto" ? opts.output_fps : "source";
    $("burnFps").value = val;
  }
  const fontSel = $("burnFont");
  if (fontSel) {
    const hasSaved = Boolean(opts.font_path && Array.from(fontSel.options).some((o) => o.value === opts.font_path));
    if (hasSaved) {
      fontSel.value = opts.font_path;
      const savedMeta = getFontMeta(opts.font_path);
      if (effStyle !== "english" && savedMeta && savedMeta.supports_cjk === false) {
        fontSel.value = getDefaultFontForStyle(effStyle);
      }
    } else {
      fontSel.value = getDefaultFontForStyle(effStyle);
    }
  }
  const fSize = opts.font_size ?? 56;
  $("burnFontSize").value = fSize;
  $("burnSizeVal").textContent = String(fSize);

  const posX = Math.round((opts.pos_x ?? 0.5) * 100);
  const posY = Math.round((opts.pos_y ?? 0.86) * 100);
  $("burnPosX").value = posX;
  $("burnPosXVal").textContent = String(posX);
  $("burnPosY").value = posY;
  $("burnPosYVal").textContent = String(posY);

  const maxW = Math.round((opts.max_width_ratio ?? 0.88) * 100);
  $("burnMaxWidth").value = maxW;
  $("burnMaxWidthVal").textContent = String(maxW);

  $("burnTextColor").value = opts.text_color || "#FFFFFF";
  $("burnSecondaryColor").value = opts.secondary_color || "#FDE047";
  $("burnStrokeColor").value = opts.stroke_color || "#000000";

  const strokeW = opts.stroke_width ?? 3;
  $("burnStrokeWidth").value = strokeW;
  $("burnStrokeVal").textContent = String(strokeW);

  const bgPct = Math.round(((opts.bg_enabled === false ? 0 : opts.bg_opacity) ?? 0.58) * 100);
  $("burnBgOpacity").value = bgPct;
  $("burnBgVal").textContent = String(bgPct);

  if ($("burnShadowOpacity")) {
    const shPct = Math.round(((opts.shadow_enabled === false ? 0 : opts.shadow_opacity) ?? 0.72) * 100);
    $("burnShadowOpacity").value = shPct;
    $("burnShadowVal").textContent = String(shPct);
  }
  if ($("burnShadowBlur")) {
    const shBlur = opts.shadow_blur ?? 6;
    $("burnShadowBlur").value = shBlur;
    $("burnShadowBlurVal").textContent = String(shBlur);
  }
  if ($("burnKaraokeMode")) {
    $("burnKaraokeMode").value = opts.karaoke_mode || "off";
  }
  if ($("burnSubtitleAnim")) {
    $("burnSubtitleAnim").value = opts.subtitle_animation || "none";
  }
  if ($("burnEmphasisScale")) {
    const scalePct = Math.round(Math.max(100, Math.min(145, (opts.emphasis_scale ?? 1.0) * 100)));
    $("burnEmphasisScale").value = String(scalePct);
    if ($("burnEmphasisScaleVal")) $("burnEmphasisScaleVal").textContent = `${(scalePct / 100).toFixed(2)}×`;
  }
  if ($("burnEmphasisColor")) {
    $("burnEmphasisColor").value = opts.emphasis_color || "#FACC15";
  }
  if ($("burnKaraokeColor")) {
    $("burnKaraokeColor").value = opts.karaoke_color || "#FDE047";
  }
  if ($("burnKaraokeTextColor")) {
    $("burnKaraokeTextColor").value = opts.karaoke_text_color || "#111827";
  }
  emit("presets:render");
}

let pendingBurnSave = null;

export function cancelSaveBurnOptions() {
  if (state.burnSaveTimer) {
    clearTimeout(state.burnSaveTimer);
    state.burnSaveTimer = null;
  }
  pendingBurnSave = null;
}

export async function flushSaveBurnOptions() {
  if (state.burnSaveTimer) {
    clearTimeout(state.burnSaveTimer);
    state.burnSaveTimer = null;
  }
  const job = pendingBurnSave;
  pendingBurnSave = null;
  if (!job?.projectId) return;
  try {
    await api(`/api/projects/${job.projectId}/burn-options`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(job.opts),
    });
  } catch (_) {}
}

export function scheduleSaveBurnOptions() {
  emit("presets:render");
  if (!state.activeProject) return;
  const projectId = state.activeProject.id;
  const opts = getBurnOptionsFromUI();
  state.activeProject.burn_in_options = opts;
  pendingBurnSave = { projectId, opts };
  if (state.burnSaveTimer) clearTimeout(state.burnSaveTimer);
  state.burnSaveTimer = setTimeout(() => {
    state.burnSaveTimer = null;
    flushSaveBurnOptions();
  }, 450);
}

// --- Shared Control Binders (Eliminating Repetitive pre*Snap Boilerplate) ---

export function bindSliderControl(id, label, onUpdate) {
  const el = $(id);
  if (!el) return;
  let preSnap = null;
  el.addEventListener("pointerdown", () => {
    preSnap = createHistorySnapshot();
  });
  el.addEventListener("focus", () => {
    if (!preSnap) preSnap = createHistorySnapshot();
  });
  el.addEventListener("input", () => {
    recordSliderBurst(label, preSnap);
    preSnap = null;
    if (onUpdate) onUpdate();
    scheduleSaveBurnOptions();
    emit("overlay:update");
  });
}

export function bindSelectControl(id, label, { refreshOverlay = false } = {}) {
  const el = $(id);
  if (!el) return;
  let preSnap = null;
  el.addEventListener("focus", () => {
    preSnap = createHistorySnapshot();
  });
  el.addEventListener("blur", () => {
    preSnap = null;
  });
  el.addEventListener("change", () => {
    pushUndoSnapshot(label, preSnap);
    // Keep preSnap fresh for consecutive changes while the select remains focused
    preSnap = createHistorySnapshot();
    scheduleSaveBurnOptions();
    if (refreshOverlay) emit("overlay:update", { immediateExact: true });
  });
}

export function bindBurnOptionEvents() {
  on("history:applied", ({ snap }) => {
    loadBurnOptionsIntoUI(snap.burn_in_options, state.activeStyle);
    scheduleSaveBurnOptions();
    // Emit after loadBurnOptionsIntoUI so overlay reads the restored DOM values (not stale pre-undo values)
    emit("overlay:update", { immediateExact: true });
  });

  on("style:sync-font", ({ style, save = false } = {}) => {
    if (syncFontForStyle(style || state.activeStyle) && save) {
      scheduleSaveBurnOptions();
    }
  });

  bindSelectControl("burnResolution", "更改輸出解像度");
  bindSelectControl("burnFps", "更改輸出幀率");
  bindSelectControl("burnFont", "更改字幕字體", { refreshOverlay: true });
  bindSelectControl("burnKaraokeMode", "切換逐字高亮模式", { refreshOverlay: true });
  bindSelectControl("burnSubtitleAnim", "切換主字幕進場動畫", { refreshOverlay: false });

  bindSliderControl("burnEmphasisScale", "調整重點詞放大倍率", () => {
    const v = Number($("burnEmphasisScale").value || 100) / 100;
    if ($("burnEmphasisScaleVal")) $("burnEmphasisScaleVal").textContent = `${v.toFixed(2)}×`;
  });
  bindSliderControl("burnFontSize", "調整字體大小", () => { $("burnSizeVal").textContent = $("burnFontSize").value; });
  bindSliderControl("burnPosY", "調整字幕垂直位置", () => { $("burnPosYVal").textContent = $("burnPosY").value; });
  bindSliderControl("burnPosX", "調整字幕水平位置", () => { $("burnPosXVal").textContent = $("burnPosX").value; });
  bindSliderControl("burnMaxWidth", "調整字幕寬度", () => { $("burnMaxWidthVal").textContent = $("burnMaxWidth").value; });
  bindSliderControl("burnStrokeWidth", "調整描邊粗幼", () => { $("burnStrokeVal").textContent = $("burnStrokeWidth").value; });
  bindSliderControl("burnBgOpacity", "調整底框透明度", () => { $("burnBgVal").textContent = $("burnBgOpacity").value; });
  bindSliderControl("burnShadowOpacity", "調整軟陰影強度", () => { $("burnShadowVal").textContent = $("burnShadowOpacity").value; });
  bindSliderControl("burnShadowBlur", "調整陰影模糊度", () => { $("burnShadowBlurVal").textContent = $("burnShadowBlur").value; });
  bindSliderControl("burnTextColor", "調整主字色");
  bindSliderControl("burnSecondaryColor", "調整副字色");
  bindSliderControl("burnStrokeColor", "調整描邊色");
  bindSliderControl("burnEmphasisColor", "調整重點字顏色");
  bindSliderControl("burnKaraokeColor", "調整卡拉OK高亮色");
  bindSliderControl("burnKaraokeTextColor", "調整卡拉OK膠囊字色");

  $("burnStyle").addEventListener("change", () => {
    state.activeStyle = $("burnStyle").value;
    syncFontForStyle(state.activeStyle);
    emit("style:sync-buttons");
    emit("cues:render");
    scheduleSaveBurnOptions();
    emit("overlay:update", { immediateExact: true });
  });

  document.querySelectorAll("[data-pos-preset]").forEach((btn) => {
    btn.addEventListener("click", () => {
      pushUndoSnapshot("套用位置預設");
      const preset = btn.dataset.posPreset;
      if (preset === "top") {
        $("burnPosY").value = 14;
        $("burnPosYVal").textContent = "14";
      } else if (preset === "middle") {
        $("burnPosY").value = 50;
        $("burnPosYVal").textContent = "50";
      } else if (preset === "bottom") {
        $("burnPosY").value = 86;
        $("burnPosYVal").textContent = "86";
      } else if (preset === "center-x") {
        $("burnPosX").value = 50;
        $("burnPosXVal").textContent = "50";
      }
      scheduleSaveBurnOptions();
      emit("overlay:update", { immediateExact: true });
    });
  });
}
