/* HKSRT · Ultra-Simple 3-Step Mode Controller (簡易模式 / 傻瓜模式) */

import {
  $,
  api,
  formatDurationShort,
  formatFps,
  formatTime,
  state,
  toast,
} from "./state.js";
import { emit, on } from "./bus.js";
import {
  buildDoubleOutlineShadow,
  buildTextOutlineShadow,
  computeActiveWordIndex,
  findActiveCueAt,
  renderStyledPrimaryHtml,
  resolveCueLines,
} from "./cueUtils.js";
import { getBurnOptionsFromUI, scheduleSaveBurnOptions, syncFontForStyle } from "./burnOptions.js";
import { applyStylePreset, isPresetMatchingUI } from "./stylePresets.js";
import {
  clearAiVarietyCallouts,
  flushSaveCues,
  importSubtitlesFile,
  scheduleSaveCues,
  triggerAutoHighlight,
  triggerConversion,
  triggerPureWrittenTranslate,
  triggerVarietyCallouts,
} from "./cueActions.js";
import { startBurnIn } from "./burnQueue.js";
import {
  createHistorySnapshot,
  pushUndoSnapshot,
  recordSliderBurst,
  recordTypingBurst,
  resetEditBursts,
} from "./history.js";
import { createPreviewResizer } from "./previewResizer.js";

const UI_MODE_STORAGE_KEY = "hksrt_ui_mode";
const SIMPLE_PREVIEW_HEIGHT_KEY = "hksrt_simple_preview_height";
const BUSY_STATUSES = new Set([
  "queued",
  "extracting",
  "transcribing",
  "postprocessing",
  "proofreading",
  "converting",
]);

const SIMPLE_VIRTUAL_THRESHOLD = 80;
const SIMPLE_VIRTUAL_OVERSCAN = 8;
const SIMPLE_ROW_GAP_PX = 7;
const SIMPLE_EST_SINGLE_ROW_HEIGHT = 48;
const SIMPLE_EST_DUAL_ROW_HEIGHT = 84;

const simpleVirtual = {
  enabled: false,
  projectId: null,
  style: null,
  fieldSpecs: [],
  trackEl: null,
  topSpacerEl: null,
  itemsEl: null,
  bottomSpacerEl: null,
  heightCache: new Map(), // cueId -> measured row height (px)
  heights: new Float64Array(0),
  offsets: new Float64Array(0),
  totalHeight: 0,
  renderedStart: -1,
  renderedEnd: -1,
  mountedRows: new Map(),  // cueId -> HTMLElement
  cueIndexById: new Map(), // cueId -> index in proj.cues
  lastActiveId: null,
  scrollRafId: null,
  rowResizeObserver: null,
  containerResizeObserver: null,
  lastContainerWidth: 0,
  scrollBound: false,
};

let currentMode = "simple";
let simpleUseSeparateAudio = false;
let loadedMediaProjectId = null;
let simpleBurning = false;
const runningSimpleCueProjects = new Set();
let lastSimpleAudioSyncMs = 0;

function isSimpleCueJobRunning(projectId = state.activeProjectId) {
  return Boolean(projectId && runningSimpleCueProjects.has(projectId));
}
let isSeekingSimple = false;
let simpleStageRect = { left: 0, top: 0, width: 0, height: 0, isPortrait: false };
let lastAnimatedSimpleCueId = null;

function hexToRgbaSimple(hex, opacity) {
  const clean = String(hex || "#000000").replace("#", "");
  if (clean.length !== 6) return `rgba(0, 0, 0, ${opacity.toFixed(2)})`;
  const r = parseInt(clean.slice(0, 2), 16) || 0;
  const g = parseInt(clean.slice(2, 4), 16) || 0;
  const b = parseInt(clean.slice(4, 6), 16) || 0;
  return `rgba(${r}, ${g}, ${b}, ${opacity.toFixed(2)})`;
}

function clearSimpleAnim(el) {
  el?.classList.remove("anim-enter-pop", "anim-enter-slam", "anim-enter-slide");
}

function replaySimpleAnim(el, animName) {
  if (!el) return;
  clearSimpleAnim(el);
  if (!animName || animName === "none") return;
  void el.offsetWidth;
  el.classList.add(`anim-enter-${animName}`);
  el.addEventListener("animationend", () => clearSimpleAnim(el), { once: true });
}

function syncSimpleVarietyControls() {
  const proj = state.activeProject;
  const hasProj = Boolean(proj);
  const hasCues = Boolean(proj?.cues?.length);
  const isBusy = Boolean(proj && BUSY_STATUSES.has(proj.status));
  const cueRunning = isSimpleCueJobRunning(proj?.id);
  const overlays = proj?.text_overlays || [];
  const aiCount = overlays.filter((o) => String(o.id || "").startsWith("ov_ai_")).length;

  const badge = $("simpleVarietyCountBadge");
  if (badge) {
    badge.classList.toggle("hidden", aiCount <= 0);
    badge.textContent = `已加入 ${aiCount} 個花字`;
  }
  const genBtn = $("btnSimpleVarietyCallouts");
  if (genBtn) {
    genBtn.disabled = !hasProj || !hasCues || isBusy || cueRunning;
    genBtn.textContent = cueRunning
      ? "⏳ 本地 AI 正在生成綜藝特效..."
      : aiCount > 0
        ? "✨ 重新生成 AI 綜藝花字"
        : "✨ AI 一鍵加綜藝花字";
  }
  $("btnSimpleClearVariety")?.classList.toggle("hidden", aiCount <= 0);

  const curAnim = $("burnSubtitleAnim")?.value || "none";
  document.querySelectorAll("[data-simple-anim]").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.simpleAnim === curAnim);
  });

  const curScale = Number($("burnEmphasisScale")?.value || 100);
  if ($("simpleEmphasisBoost")) {
    $("simpleEmphasisBoost").checked = curScale >= 115;
  }
}

function renderSimpleExtraTextOverlays(curTime, dispW, dispH, isPlaying) {
  const layer = $("simpleExtraTextLayer");
  if (!layer) return;
  const overlays = (state.activeProject?.text_overlays || []).filter((ov) => {
    if (!ov?.visible || !(ov.text || "").trim()) return false;
    const s = Number(ov.start || 0);
    if (curTime < s) return false;
    if (ov.end !== null && ov.end !== undefined && curTime > Number(ov.end)) return false;
    return true;
  });

  if (!overlays.length) {
    layer.innerHTML = "";
    return;
  }

  const scale = Math.min(dispW, dispH) / 1080.0;
  const activeIds = new Set(overlays.map((o) => o.id));
  Array.from(layer.children).forEach((el) => {
    if (!activeIds.has(el.dataset.overlayId)) el.remove();
  });

  overlays.forEach((ov) => {
    let wrap = layer.querySelector(`.simple-extra-text-wrap[data-overlay-id="${CSS.escape(ov.id)}"]`);
    let isFresh = false;
    if (!wrap) {
      isFresh = true;
      wrap = document.createElement("div");
      wrap.className = "simple-extra-text-wrap";
      wrap.dataset.overlayId = ov.id;
      const box = document.createElement("div");
      box.className = "simple-extra-text-box";
      wrap.appendChild(box);
      layer.appendChild(wrap);
    }

    const box = wrap.firstElementChild;
    const fontPx = Math.max(8, (ov.font_size || 56) * scale);
    const padX = Math.max(4, fontPx * 0.42);
    const padY = Math.max(2, fontPx * 0.24);
    const radius = Math.max(3, fontPx * 0.24);
    const rot = Number(ov.rotation || 0);
    const strokePx = (ov.stroke_width || 0) * scale;
    const outerPx = ov.outer_stroke_color && (ov.outer_stroke_width || 0) > 0
      ? ov.outer_stroke_width * scale
      : 0;
    const dropShadowCss = ov.shadow_enabled !== false
      ? `${Math.max(1, Math.round(4 * scale))}px ${Math.max(1, Math.round(4 * scale))}px ${Math.max(1, Math.round((ov.shadow_blur || 6) * scale))}px rgba(0,0,0,${Number(ov.shadow_opacity ?? 0.72).toFixed(2)})`
      : "none";

    wrap.style.left = `${((ov.pos_x ?? 0.5) * 100).toFixed(2)}%`;
    wrap.style.top = `${((ov.pos_y ?? 0.18) * 100).toFixed(2)}%`;
    wrap.style.maxWidth = `${Math.round((ov.max_width_ratio ?? 0.86) * 100)}%`;

    box.textContent = (ov.text || "").trim();
    box.style.fontSize = `${fontPx.toFixed(1)}px`;
    box.style.color = ov.text_color || "#FFFFFF";
    box.style.padding = `${padY.toFixed(1)}px ${padX.toFixed(1)}px`;
    box.style.borderRadius = `${radius.toFixed(1)}px`;
    box.style.background = ov.bg_enabled && (ov.bg_opacity ?? 0.62) > 0
      ? hexToRgbaSimple(ov.bg_color || "#000000", Number(ov.bg_opacity ?? 0.62))
      : "transparent";
    box.style.textShadow = buildDoubleOutlineShadow(
      strokePx,
      ov.stroke_color || "#000000",
      outerPx,
      ov.outer_stroke_color || null,
      dropShadowCss
    );
    box.style.setProperty("--ov-rot", `${rot}deg`);
    box.style.transform = `rotate(${rot}deg)`;

    // Edge-clamp inside the actual video rectangle (mirrors backend/renderer.py clamping)
    const edgePad = Math.max(4, Math.round(Math.min(dispW, dispH) * 0.025));
    const ow = wrap.offsetWidth;
    const oh = wrap.offsetHeight;
    let cx = dispW * (ov.pos_x ?? 0.5);
    let cy = dispH * (ov.pos_y ?? 0.18);
    if (ow > 0) {
      const minCx = Math.min(dispW / 2, edgePad + ow / 2);
      const maxCx = Math.max(dispW / 2, dispW - edgePad - ow / 2);
      cx = Math.max(minCx, Math.min(maxCx, cx));
    }
    if (oh > 0) {
      const minCy = Math.min(dispH / 2, edgePad + oh / 2);
      const maxCy = Math.max(dispH / 2, dispH - edgePad - oh / 2);
      cy = Math.max(minCy, Math.min(maxCy, cy));
    }
    wrap.style.left = `${cx.toFixed(1)}px`;
    wrap.style.top = `${cy.toFixed(1)}px`;

    const anim = ov.animation || "none";
    if (anim === "none") {
      clearSimpleAnim(box);
    } else if (isFresh && isPlaying) {
      replaySimpleAnim(box, anim);
    }
  });
}

const SIMPLE_SIZE_PRESETS = {
  portrait: { sm: 32, md: 44, lg: 56 },
  landscape: { sm: 42, md: 56, lg: 72 },
};
const PORTRAIT_MAX_CHARS_PER_LINE = 12;

function getActiveVideoDims() {
  const video = $("simpleVideo");
  const mi = state.activeProject?.media_info;
  const sameLoadedVideo = loadedMediaProjectId && loadedMediaProjectId === state.activeProjectId;
  const vw = mi?.width || (sameLoadedVideo ? video?.videoWidth : 0) || 0;
  const vh = mi?.height || (sameLoadedVideo ? video?.videoHeight : 0) || 0;
  return { vw, vh, hasVideo: mi?.has_video !== false && vw > 0 && vh > 0 };
}

function isActiveProjectPortrait() {
  const { vw, vh, hasVideo } = getActiveVideoDims();
  return hasVideo && vw < vh;
}

export function layoutSimpleSubtitleStage() {
  const box = $("simplePlayerBox");
  const stage = $("simpleSubtitleStage");
  if (!box || !stage) return;

  const { vw, vh, hasVideo } = getActiveVideoDims();
  const isPortrait = hasVideo && vw < vh;
  box.classList.toggle("is-portrait", isPortrait);
  $("simplePortraitBadge")?.classList.toggle("hidden", !isPortrait);

  const wrapW = box.clientWidth;
  const wrapH = box.clientHeight;
  if (!wrapW || !wrapH) return;

  let dispW = wrapW;
  let dispH = wrapH;
  let offsetX = 0;
  let offsetY = 0;

  if (hasVideo) {
    const vidRatio = vw / vh;
    const wrapRatio = wrapW / wrapH;
    if (vidRatio > wrapRatio) {
      dispW = wrapW;
      dispH = wrapW / vidRatio;
      offsetX = 0;
      offsetY = (wrapH - dispH) / 2;
    } else {
      dispH = wrapH;
      dispW = wrapH * vidRatio;
      offsetX = (wrapW - dispW) / 2;
      offsetY = 0;
    }
  }

  simpleStageRect = { left: offsetX, top: offsetY, width: dispW, height: dispH, isPortrait };
  stage.style.left = `${offsetX}px`;
  stage.style.top = `${offsetY}px`;
  stage.style.width = `${dispW}px`;
  stage.style.height = `${dispH}px`;
}

function getSimpleQuickTranslateSpec(proj) {
  const cues = proj?.cues || [];
  if (!cues.length) return null;
  const hasSpoken = cues.some((c) => (c.spoken_text || "").trim().length > 0);
  const hasWritten = cues.some((c) => (c.written_text || "").trim().length > 0);
  const hasEn = cues.some((c) => (c.english_text || "").trim().length > 0);
  const hasTranslated = cues.some((c) => (c.translated_text || "").trim().length > 0);
  const hasZh = hasSpoken || hasWritten;
  const style = state.activeStyle;

  if (style === "translated") {
    return {
      direction: "pure_written",
      label: hasTranslated
        ? "📝 用最新字幕重新轉成純中文書面語（港台通用・無英文）"
        : "📝 直接將現有字幕轉成純中文書面語（港台通用・無英文，免重新辨識）",
      hint: "💡 目前未有純中文書面語 — 唔使重新辨識條片，直接用現有字幕自動轉成港台通用純繁體書面語（英文會自動翻成中文）！",
      shortBtn: "📝 立即轉純中文書面語",
    };
  }
  if (style === "written" && !hasWritten && hasSpoken) {
    return {
      direction: "spoken_to_written",
      label: "✨ 直接由現有口語轉書面語（免重新辨識）",
      hint: "💡 目前未有港式書面語 — 唔使重新辨識條片，直接用現有粵語口語一鍵轉換就得！",
      shortBtn: "✨ 立即轉書面語",
    };
  }
  if ((style === "spoken" || style === "spoken_en") && !hasSpoken && hasEn) {
    return {
      direction: "english_to_spoken",
      label: "🌐 直接將現有英文翻譯成廣東話（免重新辨識）",
      hint: "💡 目前未有廣東話口語 — 唔使重新辨識條片，直接用現有英文字幕翻譯就得！",
      shortBtn: "🌐 立即英譯粵語",
    };
  }
  if (style === "written" && !hasWritten && hasEn) {
    return {
      direction: "english_to_written",
      label: "🌐 直接將現有英文翻譯成港式書面語（免重新辨識）",
      hint: "💡 目前未有港式書面語 — 唔使重新辨識條片，直接用現有英文字幕翻譯就得！",
      shortBtn: "🌐 立即英譯書面語",
    };
  }
  if (hasZh && !hasEn) {
    return {
      direction: "to_english",
      label: "🌐 直接將現有字幕翻譯成英文（免重新辨識）",
      hint: "💡 目前未有英文字幕 — 唔使重新辨識條片，直接用現有廣東話字幕翻譯就得！",
      shortBtn: "🌐 立即翻譯成英文",
    };
  }
  if (hasZh && hasEn && (style === "english" || style === "spoken_en" || style === "written_en")) {
    return {
      direction: "to_english",
      label: "🌐 用最新粵語字幕重新翻譯英文（免重新辨識）",
      hint: "",
      shortBtn: "",
    };
  }
  return null;
}

function syncSimpleQuickTranslateBtn(proj, isBusy) {
  const btn = $("btnSimpleQuickTranslate");
  if (!btn) return;
  const spec = getSimpleQuickTranslateSpec(proj);
  if (!spec) {
    btn.classList.add("hidden");
    btn.dataset.direction = "";
    return;
  }
  const cueRunning = isSimpleCueJobRunning(proj?.id);
  btn.classList.remove("hidden");
  btn.dataset.direction = spec.direction;
  btn.disabled = isBusy || cueRunning;
  btn.textContent = cueRunning ? "⏳ 正在用本地 AI 直接翻譯現有字幕..." : spec.label;
}
export function getUiMode() {
  return currentMode;
}

export function setSimpleCueJobRunning(isRunning, projectId = state.activeProjectId) {
  if (projectId) {
    if (isRunning) runningSimpleCueProjects.add(projectId);
    else runningSimpleCueProjects.delete(projectId);
  }
  const proj = state.activeProject;
  const hasProj = Boolean(proj);
  const isBusy = Boolean(proj && BUSY_STATUSES.has(proj.status));
  const cueRunning = isSimpleCueJobRunning(proj?.id);
  if ($("btnSimpleTranscribe")) {
    $("btnSimpleTranscribe").disabled = !hasProj || isBusy || cueRunning;
  }
  if ($("btnSimpleImportSubtitles")) {
    $("btnSimpleImportSubtitles").disabled = !hasProj || isBusy || cueRunning;
  }
  syncSimpleQuickTranslateBtn(proj, isBusy);
  syncSimpleVarietyControls();
  renderSimpleModelDownloadBox();
}

export function setSimpleBurningState(isBurning) {
  simpleBurning = Boolean(isBurning);
  const burnBtn = $("btnSimpleBurn");
  if (!burnBtn) return;
  const proj = state.activeProject;
  const canBurn = Boolean(proj?.media_info?.has_video && proj?.cues?.length);
  burnBtn.disabled = simpleBurning || !canBurn;
  burnBtn.textContent = simpleBurning
    ? "⏳ 正在燒錄字幕影片 (MP4)..."
    : "🎬 生成並下載字幕影片 (MP4)";
}

export function toggleSimplePlayback() {
  const video = $("simpleVideo");
  const audio = $("simpleAudio");
  if (!video || !state.activeProject) return;
  if (video.paused) {
    if (simpleUseSeparateAudio && audio?.src) {
      try {
        audio.currentTime = video.currentTime || 0;
      } catch (_) {}
      audio.play().catch(() => {});
    }
    video.play().catch(() => {});
  } else {
    video.pause();
    if (simpleUseSeparateAudio) audio?.pause();
  }
}

function pauseAllPlayers() {
  for (const id of ["videoPlayer", "audioTrack", "simpleVideo", "simpleAudio"]) {
    const el = $(id);
    if (el && !el.paused) {
      try {
        el.pause();
      } catch (_) {}
    }
  }
}

export function setUiMode(mode, { persist = true } = {}) {
  const next = mode === "simple" ? "simple" : "pro";
  const changed = next !== currentMode;
  currentMode = next;

  if (changed) pauseAllPlayers();

  $("proWorkspace")?.classList.toggle("hidden", next === "simple");
  $("simpleWorkspace")?.classList.toggle("hidden", next !== "simple");
  $("btnModeSimple")?.classList.toggle("active", next === "simple");
  $("btnModePro")?.classList.toggle("active", next === "pro");

  if (persist) {
    try {
      localStorage.setItem(UI_MODE_STORAGE_KEY, next);
    } catch (_) {}
  }

  if (next === "simple") {
    syncSimpleModeUI({ forceReloadMedia: true });
  } else {
    emit("style:sync-buttons");
    emit("cues:render");
    emit("stage:layout");
    emit("waveform:draw");
    emit("overlay:update", { immediateExact: true });
  }
}

function getSimpleDuration() {
  const video = $("simpleVideo");
  const mediaDur = Number(state.activeProject?.media_info?.duration || 0);
  const videoDur = video && Number.isFinite(video.duration) ? video.duration : 0;
  return Math.max(mediaDur, videoDur, 0);
}

function syncSimpleSeekBar(timeOverride = null) {
  const seekBar = $("simpleSeekBar");
  const video = $("simpleVideo");
  if (!seekBar || !video) return;
  const dur = getSimpleDuration();
  const cur = timeOverride !== null ? timeOverride : (video.currentTime || 0);
  const ratio = dur > 0 ? Math.max(0, Math.min(1, cur / dur)) : 0;
  if (!isSeekingSimple || timeOverride !== null) {
    seekBar.value = String(Math.round(ratio * 1000));
  }
  seekBar.style.setProperty("--seek-pct", `${(ratio * 100).toFixed(2)}%`);
  if ($("simpleTimeDisplay")) {
    $("simpleTimeDisplay").textContent = `${formatTime(cur)} / ${formatTime(dur)}`;
  }
}

function loadSimpleMedia(proj, { force = false } = {}) {
  const video = $("simpleVideo");
  const audio = $("simpleAudio");
  const emptyEl = $("simpleEmptyPreview");
  const playBtn = $("btnSimplePlayPause");
  const backBtn = $("btnSimpleStepBack");
  const fwdBtn = $("btnSimpleStepFwd");
  const seekBar = $("simpleSeekBar");
  if (!video || !audio) return;

  if (!proj) {
    loadedMediaProjectId = null;
    video.pause();
    video.removeAttribute("src");
    video.load();
    audio.pause();
    audio.removeAttribute("src");
    audio.load();
    emptyEl?.classList.remove("hidden");
    video.classList.add("hidden");
    if (playBtn) {
      playBtn.disabled = true;
      playBtn.textContent = "▶ 播放預覽";
    }
    if (backBtn) backBtn.disabled = true;
    if (fwdBtn) fwdBtn.disabled = true;
    if (seekBar) seekBar.disabled = true;
    syncSimpleSeekBar(0);
    return;
  }

  emptyEl?.classList.add("hidden");
  video.classList.remove("hidden");
  if (playBtn) playBtn.disabled = false;
  if (backBtn) backBtn.disabled = false;
  if (fwdBtn) fwdBtn.disabled = false;
  if (seekBar) seekBar.disabled = false;

  if (!force && loadedMediaProjectId === proj.id && video.src) {
    if (playBtn) playBtn.textContent = video.paused ? "▶ 播放預覽" : "⏸ 暫停";
    syncSimpleSeekBar();
    return;
  }
  loadedMediaProjectId = proj.id;

  const mi = proj.media_info || {};
  const mediaUrl = mi.has_video ? `/api/projects/${proj.id}/media` : `/api/projects/${proj.id}/audio`;
  const audioUrl = `/api/projects/${proj.id}/audio`;
  simpleUseSeparateAudio = Boolean(mi.has_video && mi.has_audio);

  video.src = mediaUrl;
  video.load();
  if (playBtn) playBtn.textContent = "▶ 播放預覽";
  if (simpleUseSeparateAudio) {
    video.muted = true;
    audio.src = audioUrl;
    audio.load();
  } else {
    video.muted = false;
    audio.pause();
    audio.removeAttribute("src");
    audio.load();
  }
  syncSimpleSeekBar(0);
  updateSimpleSubtitleOverlay();
}

function getSimpleStyleValue() {
  if (["spoken", "written", "spoken_en", "english"].includes(state.activeStyle)) {
    return state.activeStyle;
  }
  if (state.activeStyle === "translated") {
    return "pure_written";
  }
  return "";
}

function syncSimpleChoices() {
  const lang = $("quickSourceLang")?.value || state.activeProject?.source_language || "yue";
  document.querySelectorAll("[data-simple-lang]").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.simpleLang === lang);
  });

  const activeSimpleStyle = getSimpleStyleValue();
  document.querySelectorAll("[data-simple-style]").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.simpleStyle === activeSimpleStyle);
  });
}

export function renderSimplePresets() {
  const wrap = $("simplePresetList");
  if (!wrap) return;
  wrap.innerHTML = "";
  (state.stylePresets || []).forEach((preset) => {
    const opt = preset.options || {};
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = `simple-preset-btn ${isPresetMatchingUI(preset) ? "active" : ""}`;
    const swatch = document.createElement("span");
    swatch.className = "preset-swatch";
    swatch.style.background = opt.text_color || "#FFFFFF";
    const label = document.createElement("span");
    label.textContent = preset.name;
    btn.appendChild(swatch);
    btn.appendChild(label);
    btn.addEventListener("click", () => {
      applyStylePreset(preset);
      syncSimpleChoices();
      syncSimpleFontSlider();
      syncSimpleVarietyControls();
      renderSimplePresets();
      renderSimpleCueList();
      if (($("burnSubtitleAnim")?.value || "none") === "none") {
        clearSimpleAnim($("simpleSubtitleOverlay"));
      }
      updateSimpleSubtitleOverlay();
    });
    wrap.appendChild(btn);
  });
}

function syncSimpleFontSlider() {
  const burnSlider = $("burnFontSize");
  const simpleSlider = $("simpleFontSize");
  const valEl = $("simpleFontSizeVal");
  if (!burnSlider || !simpleSlider) return;
  const curVal = Number(burnSlider.value) || 56;
  simpleSlider.value = String(curVal);
  if (valEl) valEl.textContent = String(curVal);
  const presetMap = isActiveProjectPortrait()
    ? SIMPLE_SIZE_PRESETS.portrait
    : SIMPLE_SIZE_PRESETS.landscape;
  document.querySelectorAll("[data-simple-size]").forEach((btn) => {
    const key = btn.dataset.simpleSize;
    const target = presetMap[key];
    btn.classList.toggle("active", target === curVal);
    if (target) {
      const labelMap = { sm: "細", md: "中", lg: "大" };
      btn.textContent = `${labelMap[key] || key} (${target})`;
    }
  });
}

function estimateSimpleRowHeight(fieldCount) {
  return fieldCount > 1 ? SIMPLE_EST_DUAL_ROW_HEIGHT : SIMPLE_EST_SINGLE_ROW_HEIGHT;
}

function rebuildSimpleVirtualMetrics(cues, fieldSpecs) {
  const n = cues.length;
  simpleVirtual.cueIndexById.clear();
  if (simpleVirtual.heights.length < n) {
    simpleVirtual.heights = new Float64Array(n);
  }
  if (simpleVirtual.offsets.length < n + 1) {
    simpleVirtual.offsets = new Float64Array(n + 1);
  }
  const estH = estimateSimpleRowHeight(fieldSpecs.length);
  const heights = simpleVirtual.heights;
  const offsets = simpleVirtual.offsets;
  offsets[0] = 0;
  for (let i = 0; i < n; i++) {
    const cue = cues[i];
    simpleVirtual.cueIndexById.set(cue.id, i);
    const h = simpleVirtual.heightCache.get(cue.id) ?? estH;
    heights[i] = h;
    offsets[i + 1] = offsets[i] + h + SIMPLE_ROW_GAP_PX;
  }
  simpleVirtual.totalHeight = n > 0 ? offsets[n] - SIMPLE_ROW_GAP_PX : 0;
}

function findSimpleIndexAtOffset(offsets, n, targetY) {
  if (n <= 0 || targetY <= 0) return 0;
  if (targetY >= offsets[n]) return n - 1;
  let lo = 0;
  let hi = n - 1;
  while (lo < hi) {
    const mid = (lo + hi) >>> 1;
    if (offsets[mid + 1] <= targetY) lo = mid + 1;
    else hi = mid;
  }
  return lo;
}

function getSimpleTrackTopOffset(list) {
  if (!list || !simpleVirtual.trackEl) return 0;
  return simpleVirtual.trackEl.offsetTop || 0;
}

function getFocusedSimpleCueId(list) {
  const active = document.activeElement;
  if (!active || !list?.contains(active)) return null;
  const row = active.closest(".simple-cue-row");
  return row?.dataset?.cueId || null;
}

function captureSimpleFocus(list) {
  const active = document.activeElement;
  if (!active || !list?.contains(active)) return null;
  const row = active.closest(".simple-cue-row");
  if (!row?.dataset?.cueId || active.tagName !== "INPUT") return null;
  return {
    cueId: row.dataset.cueId,
    field: active.dataset?.field || "",
    selStart: active.selectionStart,
    selEnd: active.selectionEnd,
  };
}

function restoreSimpleFocus(saved) {
  if (!saved) return;
  const row = simpleVirtual.mountedRows.get(saved.cueId);
  if (!row?.isConnected) return;
  const target = saved.field
    ? row.querySelector(`input[data-field="${CSS.escape(saved.field)}"]`)
    : row.querySelector("input");
  if (!target) return;
  try {
    target.focus({ preventScroll: true });
    if (typeof saved.selStart === "number" && typeof saved.selEnd === "number") {
      target.setSelectionRange(saved.selStart, saved.selEnd);
    }
  } catch (_) {}
}

function updateSimpleVirtualSpacers(n) {
  if (!simpleVirtual.enabled || !simpleVirtual.topSpacerEl || !simpleVirtual.bottomSpacerEl) return;
  const start = simpleVirtual.renderedStart;
  const end = simpleVirtual.renderedEnd;
  if (n <= 0 || start < 0 || end < start) {
    simpleVirtual.topSpacerEl.style.height = "0px";
    simpleVirtual.bottomSpacerEl.style.height = "0px";
    return;
  }
  const topH = Math.max(0, simpleVirtual.offsets[start]);
  const bottomH = Math.max(0, simpleVirtual.offsets[n] - simpleVirtual.offsets[end + 1]);
  simpleVirtual.topSpacerEl.style.height = `${topH}px`;
  simpleVirtual.bottomSpacerEl.style.height = `${bottomH}px`;

  if (simpleVirtual.itemsEl) {
    for (const child of simpleVirtual.itemsEl.children) {
      if (child.classList.contains("simple-cue-row-pinned")) {
        const idx = simpleVirtual.cueIndexById.get(child.dataset.cueId);
        if (idx !== undefined) {
          child.style.top = `${simpleVirtual.offsets[idx]}px`;
        }
      }
    }
  }
}

function ensureSimpleRowResizeObserver() {
  if (simpleVirtual.rowResizeObserver || typeof ResizeObserver === "undefined") {
    return simpleVirtual.rowResizeObserver;
  }
  simpleVirtual.rowResizeObserver = new ResizeObserver((entries) => {
    if (!simpleVirtual.enabled) return;
    const cues = state.activeProject?.cues;
    const list = $("simpleCueList");
    if (!cues?.length || !list) return;

    const trackTop = getSimpleTrackTopOffset(list);
    const relScrollTop = Math.max(0, list.scrollTop - trackTop);
    let anyChanged = false;
    let aboveDelta = 0;

    for (const entry of entries) {
      const row = entry.target;
      if (!row.isConnected) continue;
      const cueId = row.dataset?.cueId;
      if (!cueId) continue;
      const idx = simpleVirtual.cueIndexById.get(cueId);
      if (idx === undefined || idx >= cues.length) continue;

      const measured = Math.round(
        entry.borderBoxSize?.[0]?.blockSize || row.offsetHeight || entry.contentRect.height
      );
      if (!measured || measured < 20) continue;

      const prevH = simpleVirtual.heights[idx];
      if (Math.abs(measured - prevH) > 0.5) {
        simpleVirtual.heightCache.set(cueId, measured);
        if (
          !row.classList.contains("simple-cue-row-pinned") &&
          simpleVirtual.offsets[idx + 1] <= relScrollTop
        ) {
          aboveDelta += measured - prevH;
        }
        anyChanged = true;
      }
    }

    if (anyChanged) {
      rebuildSimpleVirtualMetrics(cues, simpleVirtual.fieldSpecs);
      updateSimpleVirtualSpacers(cues.length);
      if (aboveDelta !== 0 && list.scrollTop > 0) {
        list.scrollTop = Math.max(0, list.scrollTop + aboveDelta);
      }
    }
  });
  return simpleVirtual.rowResizeObserver;
}

function teardownSimpleVirtualDom() {
  if (simpleVirtual.scrollRafId !== null && typeof cancelAnimationFrame === "function") {
    cancelAnimationFrame(simpleVirtual.scrollRafId);
    simpleVirtual.scrollRafId = null;
  }
  if (simpleVirtual.rowResizeObserver) {
    simpleVirtual.rowResizeObserver.disconnect();
  }
  simpleVirtual.enabled = false;
  simpleVirtual.trackEl = null;
  simpleVirtual.topSpacerEl = null;
  simpleVirtual.itemsEl = null;
  simpleVirtual.bottomSpacerEl = null;
  simpleVirtual.renderedStart = -1;
  simpleVirtual.renderedEnd = -1;
  simpleVirtual.mountedRows.clear();
  simpleVirtual.cueIndexById.clear();
}

function buildSimpleCueRowElement(cue, idx, fieldSpecs) {
  const row = document.createElement("div");
  row.className = `simple-cue-row${cue.id === simpleVirtual.lastActiveId ? " active" : ""}`;
  row.dataset.cueId = cue.id;
  row.dataset.cueIndex = String(idx);

  const timeBtn = document.createElement("button");
  timeBtn.type = "button";
  timeBtn.className = "simple-cue-time mono";
  timeBtn.title = "點擊跳轉至此句預覽";
  timeBtn.textContent = formatTime(cue.start);
  timeBtn.addEventListener("click", () => {
    seekSimpleVideo(cue.start, true);
  });
  row.appendChild(timeBtn);

  const inputsWrap = document.createElement("div");
  inputsWrap.className = "simple-cue-inputs";
  fieldSpecs.forEach(({ key, placeholder }) => {
    const inp = document.createElement("input");
    inp.type = "text";
    inp.dataset.field = key;
    inp.placeholder = placeholder;
    inp.value = cue[key] || "";
    inp.addEventListener("focus", () => {
      resetEditBursts();
      if ($("simpleVideo")?.paused) seekSimpleVideo(cue.start, false);
    });
    inp.addEventListener("blur", () => {
      state.typingBurstActive = false;
    });
    inp.addEventListener("input", () => {
      recordTypingBurst("編輯字幕內容");
      cue[key] = inp.value;
      scheduleSaveCues();
      updateSimpleSubtitleOverlay();
    });
    inputsWrap.appendChild(inp);
  });

  row.appendChild(inputsWrap);
  return row;
}

function syncSimpleVirtualWindow(scrollTopOverride = null) {
  if (!simpleVirtual.enabled) return;
  const list = $("simpleCueList");
  const cues = state.activeProject?.cues;
  const itemsEl = simpleVirtual.itemsEl;
  if (!list || !cues?.length || !itemsEl) return;

  const n = cues.length;
  const trackTop = getSimpleTrackTopOffset(list);
  const effectiveScrollTop = scrollTopOverride !== null ? scrollTopOverride : list.scrollTop;
  const relTop = Math.max(0, effectiveScrollTop - trackTop);
  const viewportH = list.clientHeight || 360;

  const visStart = findSimpleIndexAtOffset(simpleVirtual.offsets, n, relTop);
  const visEnd = findSimpleIndexAtOffset(simpleVirtual.offsets, n, relTop + viewportH);
  const startIdx = Math.max(0, visStart - SIMPLE_VIRTUAL_OVERSCAN);
  const endIdx = Math.min(n - 1, visEnd + SIMPLE_VIRTUAL_OVERSCAN);

  const focusedCueId = getFocusedSimpleCueId(list);
  const ro = ensureSimpleRowResizeObserver();

  // Pass 1: remove out-of-window rows while pinning any focused row in-place without relocating it
  for (const child of Array.from(itemsEl.children)) {
    const cid = child.dataset.cueId;
    const cIdx = simpleVirtual.cueIndexById.get(cid);
    const inWindow = cIdx !== undefined && cIdx >= startIdx && cIdx <= endIdx;
    if (inWindow) {
      child.dataset.cueIndex = String(cIdx);
      if (child.classList.contains("simple-cue-row-pinned")) {
        child.classList.remove("simple-cue-row-pinned");
        child.style.top = "";
      }
    } else if (cid && cid === focusedCueId && cIdx !== undefined) {
      child.dataset.cueIndex = String(cIdx);
      child.classList.add("simple-cue-row-pinned");
      child.style.top = `${simpleVirtual.offsets[cIdx]}px`;
    } else {
      if (ro) ro.unobserve(child);
      if (cid) simpleVirtual.mountedRows.delete(cid);
      child.remove();
    }
  }

  // Pass 2: insert newly visible rows in ascending cueIndex order without moving existing rows
  let cursor = itemsEl.firstElementChild;
  for (let idx = startIdx; idx <= endIdx; idx++) {
    const cue = cues[idx];
    const existing = simpleVirtual.mountedRows.get(cue.id);
    if (existing && existing.parentElement === itemsEl) {
      while (cursor && cursor !== existing) {
        cursor = cursor.nextElementSibling;
      }
      if (cursor === existing) {
        cursor = cursor.nextElementSibling;
      }
      continue;
    }

    while (cursor && Number(cursor.dataset.cueIndex) < idx) {
      cursor = cursor.nextElementSibling;
    }

    const row = buildSimpleCueRowElement(cue, idx, simpleVirtual.fieldSpecs);
    simpleVirtual.mountedRows.set(cue.id, row);
    if (cursor) {
      itemsEl.insertBefore(row, cursor);
    } else {
      itemsEl.appendChild(row);
    }
    if (ro) ro.observe(row);
  }

  simpleVirtual.renderedStart = startIdx;
  simpleVirtual.renderedEnd = endIdx;
  updateSimpleVirtualSpacers(n);
}

function bindSimpleCueListScrollAndResize() {
  const list = $("simpleCueList");
  if (!list || simpleVirtual.scrollBound) return;
  simpleVirtual.scrollBound = true;

  list.addEventListener(
    "scroll",
    () => {
      if (!simpleVirtual.enabled) return;
      if (simpleVirtual.scrollRafId !== null) return;
      if (typeof requestAnimationFrame === "function") {
        simpleVirtual.scrollRafId = requestAnimationFrame(() => {
          simpleVirtual.scrollRafId = null;
          syncSimpleVirtualWindow();
        });
      } else {
        syncSimpleVirtualWindow();
      }
    },
    { passive: true }
  );

  if (typeof ResizeObserver !== "undefined") {
    simpleVirtual.containerResizeObserver = new ResizeObserver(() => {
      if (!simpleVirtual.enabled) return;
      const cues = state.activeProject?.cues;
      if (!cues?.length) return;
      const w = Math.round(list.clientWidth);
      if (w > 0 && simpleVirtual.lastContainerWidth > 0 && Math.abs(w - simpleVirtual.lastContainerWidth) > 8) {
        simpleVirtual.heightCache.clear();
        rebuildSimpleVirtualMetrics(cues, simpleVirtual.fieldSpecs);
      }
      if (w > 0) simpleVirtual.lastContainerWidth = w;
      syncSimpleVirtualWindow();
    });
    simpleVirtual.containerResizeObserver.observe(list);
  }
}

function scrollSimpleCueIndexIntoView(idx, { behavior = "smooth", onlyIfOutOfView = true } = {}) {
  const list = $("simpleCueList");
  const cues = state.activeProject?.cues;
  if (!list || !cues?.length || idx < 0 || idx >= cues.length) return;

  if (!simpleVirtual.enabled) {
    const row = simpleVirtual.mountedRows.get(cues[idx].id);
    if (!row) return;
    if (onlyIfOutOfView) {
      const lRect = list.getBoundingClientRect();
      const rRect = row.getBoundingClientRect();
      if (rRect.top >= lRect.top + 4 && rRect.bottom <= lRect.bottom - 4) return;
    }
    row.scrollIntoView({ behavior, block: "nearest" });
    return;
  }

  const viewH = list.clientHeight || 360;
  const trackTop = getSimpleTrackTopOffset(list);
  const itemTop = trackTop + simpleVirtual.offsets[idx];
  const itemH = simpleVirtual.heights[idx] || estimateSimpleRowHeight(simpleVirtual.fieldSpecs.length);
  const itemBottom = itemTop + itemH;
  const viewTop = list.scrollTop;
  const viewBottom = viewTop + viewH;

  if (onlyIfOutOfView && itemTop >= viewTop + 4 && itemBottom <= viewBottom - 4) {
    return;
  }

  let targetTop = viewTop;
  if (itemTop < viewTop + 4) {
    targetTop = itemTop - 8;
  } else if (itemBottom > viewBottom - 4) {
    targetTop = itemBottom - viewH + 8;
  }
  const totalScrollH = Math.max(list.scrollHeight || 0, trackTop + simpleVirtual.totalHeight);
  const maxScroll = Math.max(0, totalScrollH - viewH);
  targetTop = Math.max(0, Math.min(maxScroll, targetTop));
  const effectiveBehavior =
    Math.abs(targetTop - viewTop) > Math.max(2000, viewH * 4) ? "auto" : behavior;

  if (typeof list.scrollTo === "function") {
    list.scrollTo({ top: targetTop, behavior: effectiveBehavior });
  } else {
    list.scrollTop = targetTop;
  }
  if (effectiveBehavior === "auto") {
    syncSimpleVirtualWindow(targetTop);
  }
}

/** O(1) active-row highlight toggle using `lastActiveId` + `mountedRows` Map (no full-DOM scan on timeupdate). */
function setActiveSimpleCue(cueId, { autoScroll = false } = {}) {
  const nextId = cueId || null;
  const changed = nextId !== simpleVirtual.lastActiveId;
  if (changed) {
    if (simpleVirtual.lastActiveId) {
      const prevRow = simpleVirtual.mountedRows.get(simpleVirtual.lastActiveId);
      if (prevRow) prevRow.classList.remove("active");
    }
    simpleVirtual.lastActiveId = nextId;
    if (nextId) {
      const nextRow = simpleVirtual.mountedRows.get(nextId);
      if (nextRow) nextRow.classList.add("active");
    }
  } else if (nextId) {
    const curRow = simpleVirtual.mountedRows.get(nextId);
    if (curRow && !curRow.classList.contains("active")) {
      curRow.classList.add("active");
    }
  }

  if (autoScroll && changed && nextId) {
    const list = $("simpleCueList");
    if (list?.contains(document.activeElement)) return;
    const idx = simpleVirtual.cueIndexById.get(nextId);
    if (idx !== undefined) {
      scrollSimpleCueIndexIntoView(idx, { behavior: "smooth", onlyIfOutOfView: true });
    }
  }
}

export function updateSimpleSubtitleOverlay() {
  const box = $("simpleSubtitleOverlay");
  const pEl = $("simpleOvPrimary");
  const sEl = $("simpleOvSecondary");
  const video = $("simpleVideo");
  if (!box || !pEl || !sEl || !video) return;

  layoutSimpleSubtitleStage();

  const proj = state.activeProject;
  const cues = proj?.cues || [];
  const dispW = simpleStageRect.width || video.clientWidth || 320;
  const dispH = simpleStageRect.height || video.clientHeight || 180;
  const cur = video.currentTime || 0;
  const isPlaying = !video.paused;

  renderSimpleExtraTextOverlays(cur, dispW, dispH, isPlaying);

  if (!proj || !cues.length) {
    lastAnimatedSimpleCueId = null;
    box.classList.add("hidden");
    setActiveSimpleCue(null, { autoScroll: false });
    return;
  }

  let cue = findActiveCueAt(cues, cur);
  if (!cue && video.paused && cur < 0.05) {
    // Show the first cue as a helpful live style preview when paused at 00:00
    cue = cues[0];
  }

  if (!cue) {
    lastAnimatedSimpleCueId = null;
    box.classList.add("hidden");
    setActiveSimpleCue(null, { autoScroll: false });
    return;
  }

  const { primary, secondary } = resolveCueLines(cue, state.activeStyle, proj.source_language || "yue");
  if (!primary && !secondary) {
    lastAnimatedSimpleCueId = null;
    box.classList.add("hidden");
    setActiveSimpleCue(cue.id, { autoScroll: isPlaying });
    return;
  }

  const opts = getBurnOptionsFromUI();
  // Exact same shorter-side scaling as backend/renderer.py and Pro Mode overlay.js
  const scale = Math.min(dispW, dispH) / 1080.0;
  const pSize = Math.max(8, (opts.font_size || 56) * scale);
  const sSize = Math.max(7, pSize * 0.82);
  const padX = Math.max(4, pSize * 0.42);
  const padY = Math.max(2, pSize * 0.24);
  const lineGap = Math.max(2, pSize * 0.24);
  const radius = Math.max(3, pSize * 0.24);
  const maxWidthRatio = Math.max(0.35, Math.min(0.94, opts.max_width_ratio ?? 0.88));

  box.style.left = `${(opts.pos_x * 100).toFixed(2)}%`;
  box.style.top = `${(opts.pos_y * 100).toFixed(2)}%`;
  box.style.maxWidth = `${Math.round(maxWidthRatio * 100)}%`;
  box.style.padding = `${padY.toFixed(1)}px ${padX.toFixed(1)}px`;
  box.style.gap = `${lineGap.toFixed(1)}px`;
  box.style.borderRadius = `${radius.toFixed(1)}px`;
  box.style.background = opts.bg_enabled
    ? `rgba(0, 0, 0, ${(opts.bg_opacity ?? 0.58).toFixed(2)})`
    : "transparent";

  const strokePx = opts.stroke_width > 0 ? opts.stroke_width * scale : 0;
  const shadowCss =
    opts.shadow_enabled && opts.shadow_opacity > 0
      ? `${Math.max(1, Math.round((opts.shadow_offset || 4) * scale))}px ${Math.max(1, Math.round((opts.shadow_offset || 4) * scale))}px ${Math.max(1, Math.round((opts.shadow_blur || 6) * scale))}px rgba(0,0,0,${opts.shadow_opacity.toFixed(2)})`
      : "none";
  const combinedTextShadow = buildTextOutlineShadow(strokePx, opts.stroke_color || "#000000", shadowCss);
  const previewFontFamily =
    state.activeStyle === "english"
      ? '"SF Pro Display", "Inter", "Helvetica Neue", -apple-system, BlinkMacSystemFont, sans-serif'
      : '"PingFang HK", "SF Pro Display", -apple-system, BlinkMacSystemFont, sans-serif';

  const activeWordIdx =
    opts.karaoke_mode && opts.karaoke_mode !== "off"
      ? computeActiveWordIndex(cue, primary, cur)
      : null;

  pEl.style.color = opts.text_color || "#FFFFFF";
  pEl.style.fontFamily = previewFontFamily;
  pEl.style.fontSize = `${pSize.toFixed(1)}px`;
  pEl.style.textShadow = combinedTextShadow;
  pEl.style.webkitTextStroke = "";
  pEl.innerHTML = renderStyledPrimaryHtml(primary, cue.highlights || [], activeWordIdx, opts);

  sEl.style.color = opts.secondary_color || "#FDE047";
  sEl.style.fontFamily = previewFontFamily;
  sEl.style.fontSize = `${sSize.toFixed(1)}px`;
  sEl.style.textShadow = combinedTextShadow;
  sEl.style.webkitTextStroke = "";
  sEl.textContent = secondary;
  sEl.classList.toggle("hidden", !secondary);
  box.classList.remove("hidden");

  // Clamp subtitle box safely inside the actual video rectangle (mirrors backend/renderer.py edge clamping)
  const edgePad = Math.max(4, Math.round(Math.min(dispW, dispH) * 0.025));
  const bw = box.offsetWidth;
  const bh = box.offsetHeight;
  let cx = dispW * (opts.pos_x ?? 0.5);
  let cy = dispH * (opts.pos_y ?? 0.86);
  if (bw > 0) {
    const minCx = Math.min(dispW / 2, edgePad + bw / 2);
    const maxCx = Math.max(dispW / 2, dispW - edgePad - bw / 2);
    cx = Math.max(minCx, Math.min(maxCx, cx));
  }
  if (bh > 0) {
    const minCy = Math.min(dispH / 2, edgePad + bh / 2);
    const maxCy = Math.max(dispH / 2, dispH - edgePad - bh / 2);
    cy = Math.max(minCy, Math.min(maxCy, cy));
  }
  box.style.left = `${cx.toFixed(1)}px`;
  box.style.top = `${cy.toFixed(1)}px`;

  const subAnim = opts.subtitle_animation || "none";
  if (subAnim === "none") {
    lastAnimatedSimpleCueId = null;
    clearSimpleAnim(box);
  } else if (isPlaying) {
    if (cue.id !== lastAnimatedSimpleCueId) {
      lastAnimatedSimpleCueId = cue.id;
      replaySimpleAnim(box, subAnim);
    }
  } else {
    lastAnimatedSimpleCueId = null;
  }

  // O(1) active-row highlight toggle + smooth follow during playback
  setActiveSimpleCue(cue.id, { autoScroll: isPlaying });
}

export function renderSimpleCueList() {
  const list = $("simpleCueList");
  if (!list) return;
  const proj = state.activeProject;
  if (!proj) {
    teardownSimpleVirtualDom();
    simpleVirtual.projectId = null;
    simpleVirtual.style = null;
    simpleVirtual.heightCache.clear();
    simpleVirtual.lastActiveId = null;
    list.innerHTML = `<div class="empty-hint">放入影片後，字幕會顯示喺呢度。</div>`;
    return;
  }
  const isBusy = BUSY_STATUSES.has(proj.status);
  if (!proj.cues?.length) {
    teardownSimpleVirtualDom();
    simpleVirtual.projectId = proj.id;
    simpleVirtual.style = state.activeStyle;
    simpleVirtual.heightCache.clear();
    simpleVirtual.lastActiveId = null;
    list.innerHTML = `<div class="empty-hint">${
      isBusy
        ? "正喺你部 Mac 上面離線辨識同校對字幕，請稍候..."
        : "完成第 2 步「✨ 一鍵生成字幕」後，所有對白會列喺呢度，邊句有錯字直接撳入去改就得！"
    }</div>`;
    return;
  }

  const sameProject = simpleVirtual.projectId === proj.id;
  const sameStyle = simpleVirtual.style === state.activeStyle;
  const savedScrollTop = sameProject ? list.scrollTop : 0;
  const savedFocus = sameProject && sameStyle ? captureSimpleFocus(list) : null;

  if (!sameProject || !sameStyle) {
    simpleVirtual.heightCache.clear();
  }
  simpleVirtual.projectId = proj.id;
  simpleVirtual.style = state.activeStyle;

  teardownSimpleVirtualDom();
  list.innerHTML = "";
  const style = state.activeStyle;
  const fieldSpecs = (() => {
    if (style === "written") return [{ key: "written_text", placeholder: "港式書面語字幕..." }];
    if (style === "english") return [{ key: "english_text", placeholder: "English subtitle..." }];
    if (style === "spoken_en") {
      return [
        { key: "spoken_text", placeholder: "廣東話口語..." },
        { key: "english_text", placeholder: "English..." },
      ];
    }
    if (style === "written_en") {
      return [
        { key: "written_text", placeholder: "港式書面語..." },
        { key: "english_text", placeholder: "English..." },
      ];
    }
    if (style === "bilingual") {
      return [
        { key: "spoken_text", placeholder: "廣東話口語..." },
        { key: "written_text", placeholder: "港式書面語..." },
      ];
    }
    if (style === "translated") return [{ key: "translated_text", placeholder: "譯文字幕..." }];
    if (style === "source_translated") {
      return [
        { key: proj.source_language === "en" ? "english_text" : "spoken_text", placeholder: "原文字幕..." },
        { key: "translated_text", placeholder: "譯文字幕..." },
      ];
    }
    return [{ key: "spoken_text", placeholder: "香港廣東話字幕..." }];
  })();
  simpleVirtual.fieldSpecs = fieldSpecs;

  const missingSpecs = fieldSpecs.filter(
    ({ key }) => !proj.cues.some((c) => (c[key] || "").trim().length > 0)
  );
  if (missingSpecs.length > 0) {
    const spec = getSimpleQuickTranslateSpec(proj);
    const hint = document.createElement("div");
    hint.className = "simple-track-hint";
    const textSpan = document.createElement("span");
    textSpan.textContent =
      spec?.hint ||
      "💡 目前未有此語言軌道嘅字幕，你可以直接喺左邊第 2 步按「🔄 用最新語言／原稿重新生成字幕」，或直接喺下面輸入。";
    hint.appendChild(textSpan);
    if (spec?.direction && spec?.shortBtn) {
      const actionBtn = document.createElement("button");
      actionBtn.type = "button";
      actionBtn.className = "btn btn-primary btn-xs";
      actionBtn.disabled = isBusy || isSimpleCueJobRunning(proj?.id);
      actionBtn.textContent = isSimpleCueJobRunning(proj?.id) ? "⏳ 翻譯中..." : spec.shortBtn;
      actionBtn.addEventListener("click", () => {
        if (spec.direction === "pure_written") {
          triggerPureWrittenTranslate();
        } else {
          triggerConversion(spec.direction);
        }
      });
      hint.appendChild(actionBtn);
    }
    list.appendChild(hint);
  }

  const useVirtual = proj.cues.length > SIMPLE_VIRTUAL_THRESHOLD;
  if (useVirtual) {
    bindSimpleCueListScrollAndResize();
    simpleVirtual.enabled = true;
    simpleVirtual.lastContainerWidth = Math.round(list.clientWidth) || simpleVirtual.lastContainerWidth;

    const trackEl = document.createElement("div");
    trackEl.className = "simple-cue-virtual-track";
    const topSpacerEl = document.createElement("div");
    topSpacerEl.className = "simple-cue-virtual-spacer";
    topSpacerEl.setAttribute("aria-hidden", "true");
    const itemsEl = document.createElement("div");
    itemsEl.className = "simple-cue-virtual-items";
    const bottomSpacerEl = document.createElement("div");
    bottomSpacerEl.className = "simple-cue-virtual-spacer";
    bottomSpacerEl.setAttribute("aria-hidden", "true");

    trackEl.appendChild(topSpacerEl);
    trackEl.appendChild(itemsEl);
    trackEl.appendChild(bottomSpacerEl);
    list.appendChild(trackEl);

    simpleVirtual.trackEl = trackEl;
    simpleVirtual.topSpacerEl = topSpacerEl;
    simpleVirtual.itemsEl = itemsEl;
    simpleVirtual.bottomSpacerEl = bottomSpacerEl;

    rebuildSimpleVirtualMetrics(proj.cues, fieldSpecs);
    if (simpleVirtual.heightCache.size > proj.cues.length + 64) {
      for (const cid of simpleVirtual.heightCache.keys()) {
        if (!simpleVirtual.cueIndexById.has(cid)) simpleVirtual.heightCache.delete(cid);
      }
    }
    bottomSpacerEl.style.height = `${simpleVirtual.totalHeight}px`;
    const clampedTop = Math.max(0, Math.min(simpleVirtual.totalHeight, savedScrollTop));
    list.scrollTop = clampedTop;
    syncSimpleVirtualWindow(clampedTop);
  } else {
    const frag = document.createDocumentFragment();
    proj.cues.forEach((cue, idx) => {
      simpleVirtual.cueIndexById.set(cue.id, idx);
      const row = buildSimpleCueRowElement(cue, idx, fieldSpecs);
      simpleVirtual.mountedRows.set(cue.id, row);
      frag.appendChild(row);
    });
    list.appendChild(frag);
    if (sameProject && savedScrollTop > 0) {
      list.scrollTop = savedScrollTop;
    }
  }

  if (savedFocus) {
    restoreSimpleFocus(savedFocus);
  }
}

function seekSimpleVideo(sec, autoplay = false) {
  const video = $("simpleVideo");
  const audio = $("simpleAudio");
  if (!video || !Number.isFinite(sec)) return;
  const dur = getSimpleDuration();
  const target = dur > 0 ? Math.max(0, Math.min(dur, sec)) : Math.max(0, sec);
  video.currentTime = target;
  if (simpleUseSeparateAudio && audio?.src) {
    try {
      audio.currentTime = target;
    } catch (_) {}
  }
  syncSimpleSeekBar(target);
  updateSimpleSubtitleOverlay();
  if (autoplay) {
    if (simpleUseSeparateAudio && audio?.src) audio.play().catch(() => {});
    video.play().catch(() => {});
  }
}

export function renderSimpleModelDownloadBox() {
  const box = $("simpleModelDownloadBox");
  if (!box) return;
  const entries = Object.values(state.modelDownloads || {}).filter(
    (d) => d && (d.status === "downloading" || d.status === "paused" || d.status === "failed")
  );
  // Prefer actively downloading model, then failed, then paused
  const active =
    entries.find((d) => d.status === "downloading") ||
    entries.find((d) => d.status === "failed") ||
    entries.find((d) => d.status === "paused");

  if (!active) {
    box.classList.add("hidden");
    return;
  }

  const pct = Math.max(0, Math.min(100, Math.round((active.progress || 0) * 100)));
  const titleEl = $("simpleModelDlTitle");
  const pctEl = $("simpleModelDlPct");
  const fillEl = $("simpleModelDlFill");
  const metaEl = $("simpleModelDlMeta");
  const msgEl = $("simpleModelDlMsg");
  const actionsEl = $("simpleModelDlActions");

  box.classList.remove("hidden");
  box.classList.toggle("is-paused", active.status === "paused");
  box.classList.toggle("is-failed", active.status === "failed");

  const label = active.name || active.repo_id;
  if (titleEl) {
    if (active.status === "downloading") titleEl.textContent = `⬇ 正在下載模型：${label}`;
    else if (active.status === "paused") titleEl.textContent = `⏸ 模型下載已暫停：${label}`;
    else titleEl.textContent = `⚠️ 模型下載中斷：${label}`;
  }
  if (pctEl) pctEl.textContent = `${pct}%`;
  if (fillEl) {
    fillEl.style.width = `${pct}%`;
    fillEl.classList.toggle("is-paused", active.status === "paused");
    fillEl.classList.toggle("is-failed", active.status === "failed");
  }
  if (metaEl) {
    const parts = [];
    if (active.downloaded_str && active.total_str) {
      parts.push(`${active.downloaded_str} / ${active.total_str}`);
    } else if (active.downloaded_str && active.downloaded_bytes > 0) {
      parts.push(`已保留 ${active.downloaded_str}`);
    }
    if (active.speed_str && active.status === "downloading") parts.push(active.speed_str);
    if (active.eta_str && active.status === "downloading") parts.push(`剩餘約 ${active.eta_str}`);
    metaEl.textContent = parts.join(" · ");
  }
  if (msgEl) {
    msgEl.textContent = active.message || active.error || "";
  }

  // Only rebuild action buttons when status or repo_id changes (keeps buttons responsive on 0.25s ticks)
  const actionKey = `${active.repo_id}:${active.status}`;
  if (actionsEl && actionsEl.dataset.actionKey !== actionKey) {
    actionsEl.dataset.actionKey = actionKey;
    actionsEl.innerHTML = "";

    const makeBtn = (text, cls, handler) => {
      const b = document.createElement("button");
      b.type = "button";
      b.className = `btn ${cls} btn-xs`;
      b.textContent = text;
      b.addEventListener("click", async () => {
        b.disabled = true;
        try {
          await handler();
        } catch (e) {
          toast(`操作失敗：${e.message || e}`, "err", 4500);
        } finally {
          b.disabled = false;
        }
      });
      return b;
    };

    if (active.status === "downloading") {
      actionsEl.appendChild(
        makeBtn("⏸ 暫停下載", "btn-secondary", async () => {
          await api(`/api/models/download/pause?repo_id=${encodeURIComponent(active.repo_id)}`, { method: "POST" });
        })
      );
    } else if (active.status === "paused") {
      actionsEl.appendChild(
        makeBtn("▶ 繼續斷點續傳", "btn-primary", async () => {
          await api(`/api/models/download/resume?repo_id=${encodeURIComponent(active.repo_id)}`, { method: "POST" });
        })
      );
      actionsEl.appendChild(
        makeBtn("關閉提示", "btn-ghost", async () => {
          await api(`/api/models/download/cancel?repo_id=${encodeURIComponent(active.repo_id)}`, { method: "POST" });
          delete state.modelDownloads[active.repo_id];
          renderSimpleModelDownloadBox();
        })
      );
    } else if (active.status === "failed") {
      actionsEl.appendChild(
        makeBtn("🔄 重試續傳", "btn-primary", async () => {
          await api(`/api/models/download/resume?repo_id=${encodeURIComponent(active.repo_id)}`, { method: "POST" });
        })
      );
      actionsEl.appendChild(
        makeBtn("切換鏡像 / 設定", "btn-ghost", async () => {
          $("btnOpenSettings")?.click();
        })
      );
    }
  }
}

export function updateSimpleProgress(progress, message, { show = true } = {}) {
  const box = $("simpleProgressBox");
  if (!box) return;
  if (!show) {
    box.classList.add("hidden");
    return;
  }
  box.classList.remove("hidden");
  $("simpleProgressMsg").textContent = message || "處理中...";
  const pct = Math.max(0, Math.min(100, Math.round((progress || 0) * 100)));
  $("simpleProgressPct").textContent = `${pct}%`;
  $("simpleProgressFill").style.width = `${pct}%`;
}

export function showSimpleDownloadReady(projectId, output) {
  const box = $("simpleDownloadReady");
  const link = $("simpleDownloadLink");
  if (!box || !link) return;
  if (!projectId || !output?.filename) {
    box.classList.add("hidden");
    return;
  }
  link.href = `/api/projects/${encodeURIComponent(projectId)}/hardsubs/${encodeURIComponent(output.filename)}`;
  link.download = output.filename;
  box.classList.remove("hidden");
}

function syncStepperState(proj) {
  const s1 = $("simpleStep1Pill");
  const s2 = $("simpleStep2Pill");
  const s3 = $("simpleStep3Pill");
  if (!s1 || !s2 || !s3) return;

  const hasProj = Boolean(proj);
  const hasCues = Boolean(proj?.cues?.length);
  const hasOut = Boolean(proj?.hardsub_outputs?.length);

  s1.className = `simple-step-pill ${hasProj ? "done" : "active"}`;
  s2.className = `simple-step-pill ${hasCues ? "done" : hasProj ? "active" : ""}`;
  s3.className = `simple-step-pill ${hasOut ? "done" : hasCues ? "active" : ""}`;
}

export function syncSimpleModeUI({ forceReloadMedia = false } = {}) {
  if (currentMode !== "simple") return;

  const proj = state.activeProject;
  const projects = state.projects || [];
  const hasProj = Boolean(proj);
  const hasCues = Boolean(proj?.cues?.length);
  const isBusy = Boolean(proj && BUSY_STATUSES.has(proj.status));
  const mi = proj?.media_info || {};

  syncStepperState(proj);

  // Step 1: Dropzone vs loaded video summary
  $("simpleDropZone")?.classList.toggle("hidden", hasProj);
  $("simpleVideoSummary")?.classList.toggle("hidden", !hasProj);
  $("btnSimpleUploadAnother")?.classList.toggle("hidden", !hasProj);

  if (hasProj) {
    $("simpleVideoName").textContent = proj.name;
    const fpsText = mi.has_video && mi.fps ? ` · ${formatFps(mi.fps)}` : "";
    const resText = mi.has_video && mi.width ? `${mi.width}×${mi.height}${fpsText}` : "純音訊";
    $("simpleVideoMeta").textContent = `${formatDurationShort(mi.duration)} · ${resText} · ${proj.cues.length} 句字幕`;
  }

  // Project switcher when > 1 project exists
  const switchRow = $("simpleProjectSwitchRow");
  const sel = $("simpleProjectSelect");
  if (switchRow && sel) {
    switchRow.classList.toggle("hidden", projects.length <= 1);
    if (projects.length > 1) {
      sel.innerHTML = "";
      projects.forEach((p) => {
        const opt = document.createElement("option");
        opt.value = p.id;
        opt.textContent = `${p.name} (${p.cue_count || 0} 句)`;
        sel.appendChild(opt);
      });
      if (state.activeProjectId) sel.value = state.activeProjectId;
    }
  }

  // Step 2: Choices, fast-speech toggle, ref script, transcribe button & progress
  syncSimpleChoices();
  if ($("simpleFastSpeech") && $("quickFastSpeech")) {
    $("simpleFastSpeech").checked = $("quickFastSpeech").checked;
  }
  const refInput = $("simpleRefScript");
  if (refInput && document.activeElement !== refInput) {
    refInput.value = proj?.reference_script || "";
  }

  const cueRunning = isSimpleCueJobRunning(proj?.id);
  const trBtn = $("btnSimpleTranscribe");
  if (trBtn) {
    trBtn.disabled = !hasProj || isBusy || cueRunning;
    if (isBusy) {
      trBtn.textContent = "⏳ 正在離線辨識字幕中...";
    } else if (hasCues) {
      trBtn.textContent = "🔄 重新語音辨識（會覆蓋字幕）";
    } else {
      trBtn.textContent = "✨ 一鍵生成字幕";
    }
  }
  const impBtn = $("btnSimpleImportSubtitles");
  if (impBtn) {
    impBtn.disabled = !hasProj || isBusy || cueRunning;
  }
  syncSimpleQuickTranslateBtn(proj, isBusy);
  renderSimpleModelDownloadBox();

  const activeBurnJob = (state.burnJobs || []).find(
    (j) => j.project_id === proj?.id && (j.status === "running" || j.status === "queued")
  );
  simpleBurning = Boolean(activeBurnJob);

  if (isBusy) {
    updateSimpleProgress(proj.progress, proj.stage_message, { show: true });
  } else if (activeBurnJob) {
    updateSimpleProgress(
      activeBurnJob.progress || 0.05,
      activeBurnJob.message || "正在為你生成有字幕嘅 MP4 影片，請稍候...",
      { show: true }
    );
  } else if (!cueRunning) {
    updateSimpleProgress(0, "", { show: false });
  }

  // Load media BEFORE syncing portrait-aware font pills & overlay
  loadSimpleMedia(proj, { force: forceReloadMedia });

  // Step 3: Presets, font size, variety FX, download buttons
  renderSimplePresets();
  syncSimpleFontSlider();
  syncSimpleVarietyControls();
  setSimpleBurningState(simpleBurning);
  const srtBtn = $("btnSimpleExportSrt");
  if (srtBtn) srtBtn.disabled = !hasProj || !hasCues;

  const latestOut = proj?.hardsub_outputs?.[0] || null;
  showSimpleDownloadReady(proj?.id, latestOut);

  // Right preview & cues
  renderSimpleCueList();
  updateSimpleSubtitleOverlay();
}

export function bindSimpleModeEvents({ onUploadFiles } = {}) {
  // Topbar mode toggle
  $("btnModeSimple")?.addEventListener("click", () => setUiMode("simple"));
  $("btnModePro")?.addEventListener("click", () => setUiMode("pro"));
  $("btnSimpleJumpPro")?.addEventListener("click", () => setUiMode("pro"));

  // Step 1 upload triggers
  const triggerFilePicker = () => $("fileInput")?.click();
  const sdz = $("simpleDropZone");
  sdz?.addEventListener("click", triggerFilePicker);
  sdz?.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      triggerFilePicker();
    }
  });
  $("btnSimpleUploadAnother")?.addEventListener("click", triggerFilePicker);
  $("btnSimpleReUpload")?.addEventListener("click", triggerFilePicker);

  if (sdz) {
    ["dragenter", "dragover"].forEach((ev) => {
      sdz.addEventListener(ev, (e) => {
        e.preventDefault();
        sdz.classList.add("drag-over");
      });
    });
    ["dragleave", "drop"].forEach((ev) => {
      sdz.addEventListener(ev, (e) => {
        e.preventDefault();
        sdz.classList.remove("drag-over");
      });
    });
    sdz.addEventListener("drop", (e) => {
      if (typeof onUploadFiles === "function") onUploadFiles(e.dataTransfer.files);
    });
  }

  $("simpleProjectSelect")?.addEventListener("change", () => {
    const pid = $("simpleProjectSelect").value;
    if (pid && pid !== state.activeProjectId) {
      emit("project:select", { projectId: pid });
    }
  });

  // Keep Pro & Simple fast-speech slowdown toggle in sync
  $("simpleFastSpeech")?.addEventListener("change", () => {
    if ($("quickFastSpeech")) {
      $("quickFastSpeech").checked = Boolean($("simpleFastSpeech").checked);
    }
  });
  $("quickFastSpeech")?.addEventListener("change", () => {
    if ($("simpleFastSpeech")) {
      $("simpleFastSpeech").checked = Boolean($("quickFastSpeech").checked);
    }
  });

  // Step 2 language & style choice buttons
  document.querySelectorAll("[data-simple-lang]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const lang = btn.dataset.simpleLang;
      const quickLang = $("quickSourceLang");
      if (quickLang) {
        quickLang.value = lang;
        quickLang.dispatchEvent(new Event("change"));
      }
      // Keep subtitle style sensible when toggling spoken language
      if (lang === "en" && (state.activeStyle === "spoken" || state.activeStyle === "written")) {
        state.activeStyle = "english";
        if ($("quickStyle")) $("quickStyle").value = "english";
      } else if (lang === "yue" && state.activeStyle === "english") {
        state.activeStyle = "spoken";
        if ($("quickStyle")) $("quickStyle").value = "both";
      }
      syncFontForStyle(state.activeStyle);
      syncSimpleChoices();
      renderSimpleCueList();
      updateSimpleSubtitleOverlay();
    });
  });

  document.querySelectorAll("[data-simple-style]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const choice = btn.dataset.simpleStyle;
      const mappedActiveStyle = choice === "pure_written" ? "translated" : choice;
      state.activeStyle = mappedActiveStyle;
      // Map simple choice to rich generation target_style so user can also toggle later
      const targetMap = {
        spoken: "both",
        written: "both",
        spoken_en: "spoken_en",
        english: "english",
        pure_written: "pure_written",
      };
      if ($("quickStyle")) $("quickStyle").value = targetMap[choice] || choice;
      if ($("burnStyle")) $("burnStyle").value = mappedActiveStyle;
      syncFontForStyle(mappedActiveStyle);
      scheduleSaveBurnOptions();
      if (state.activeProject?.cues?.length) scheduleSaveCues();
      syncSimpleChoices();
      syncSimpleQuickTranslateBtn(state.activeProject, Boolean(state.activeProject && BUSY_STATUSES.has(state.activeProject.status)));
      renderSimpleCueList();
      updateSimpleSubtitleOverlay();
    });
  });

  // Optional reference script sync with Pro drawer input
  $("simpleRefScript")?.addEventListener("input", () => {
    const val = $("simpleRefScript").value;
    const proRef = $("referenceScriptInput");
    if (proRef) {
      proRef.value = val;
      proRef.dispatchEvent(new Event("input"));
    }
  });

  $("btnSimpleQuickTranslate")?.addEventListener("click", () => {
    const dir = $("btnSimpleQuickTranslate")?.dataset?.direction;
    if (!dir || isSimpleCueJobRunning()) return;
    if (dir === "pure_written") {
      triggerPureWrittenTranslate();
    } else {
      triggerConversion(dir);
    }
  });

  $("btnSimpleImportSubtitles")?.addEventListener("click", () => {
    if (!state.activeProject) {
      toast("請先喺第 1 步放入影片／音訊", "err");
      return;
    }
    $("subtitleImportInput")?.click();
  });

  const simpleCueListEl = $("simpleCueList");
  if (simpleCueListEl) {
    ["dragenter", "dragover"].forEach((ev) => {
      simpleCueListEl.addEventListener(ev, (e) => {
        if (!e.dataTransfer?.types?.includes("Files")) return;
        e.preventDefault();
        simpleCueListEl.classList.add("drag-over");
      });
    });
    ["dragleave", "drop"].forEach((ev) => {
      simpleCueListEl.addEventListener(ev, () => {
        simpleCueListEl.classList.remove("drag-over");
      });
    });
    simpleCueListEl.addEventListener("drop", async (e) => {
      e.preventDefault();
      const file = e.dataTransfer?.files?.[0];
      if (!file) return;
      if (!/\.(srt|vtt)$/i.test(file.name || "")) {
        toast("呢度只支援拖入 .srt 或 .vtt 字幕檔，影片請拖去第 1 步", "info");
        return;
      }
      await importSubtitlesFile(file);
    });
  }

  $("btnSimpleTranscribe")?.addEventListener("click", () => {
    const simpleStyle = getSimpleStyleValue();
    const targetMap = {
      spoken: "both",
      written: "both",
      spoken_en: "spoken_en",
      english: "english",
      pure_written: "pure_written",
    };
    const targetStyleOverride = simpleStyle ? targetMap[simpleStyle] || simpleStyle : null;
    emit("project:transcribe", {
      maxCharsOverride: isActiveProjectPortrait() ? PORTRAIT_MAX_CHARS_PER_LINE : null,
      proofreadEngineOverride: "local_llm",
      targetStyleOverride,
    });
  });

  // Step 3 font size slider & quick 細/中/大 pills synced directly with Pro burn slider + Undo history
  const applySimpleFontSize = (val, { isSlider = false, preSnap = null } = {}) => {
    const num = Math.max(18, Math.min(120, Math.round(Number(val) || 56)));
    if (isSlider) {
      recordSliderBurst("調整字體大小", preSnap);
    } else {
      pushUndoSnapshot("調整字體大小", preSnap);
    }
    if ($("simpleFontSize")) $("simpleFontSize").value = String(num);
    if ($("simpleFontSizeVal")) $("simpleFontSizeVal").textContent = String(num);
    if ($("burnFontSize")) {
      $("burnFontSize").value = String(num);
      if ($("burnSizeVal")) $("burnSizeVal").textContent = String(num);
    }
    syncSimpleFontSlider();
    scheduleSaveBurnOptions();
    renderSimplePresets();
    updateSimpleSubtitleOverlay();
  };

  let simpleSizePreSnap = null;
  $("simpleFontSize")?.addEventListener("pointerdown", () => {
    simpleSizePreSnap = createHistorySnapshot();
  });
  $("simpleFontSize")?.addEventListener("focus", () => {
    if (!simpleSizePreSnap) simpleSizePreSnap = createHistorySnapshot();
  });
  $("simpleFontSize")?.addEventListener("input", () => {
    applySimpleFontSize($("simpleFontSize").value, { isSlider: true, preSnap: simpleSizePreSnap });
    simpleSizePreSnap = null;
  });

  document.querySelectorAll("[data-simple-size]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const key = btn.dataset.simpleSize;
      const presetMap = isActiveProjectPortrait()
        ? SIMPLE_SIZE_PRESETS.portrait
        : SIMPLE_SIZE_PRESETS.landscape;
      if (presetMap[key]) applySimpleFontSize(presetMap[key], { isSlider: false });
    });
  });

  // Step 3 Variety Show FX controls (synced directly with Pro Mode burn options & text overlays)
  $("btnSimpleVarietyCallouts")?.addEventListener("click", async () => {
    if (!state.activeProject?.cues?.length || isSimpleCueJobRunning()) return;
    const hasHighlights = state.activeProject.cues.some((c) => (c.highlights || []).length > 0);
    const shouldAlsoHighlight = Boolean($("simpleEmphasisBoost")?.checked && !hasHighlights);
    await triggerVarietyCallouts({ alsoHighlight: shouldAlsoHighlight });
  });

  $("btnSimpleClearVariety")?.addEventListener("click", () => {
    clearAiVarietyCallouts();
    syncSimpleVarietyControls();
    updateSimpleSubtitleOverlay();
  });

  document.querySelectorAll("[data-simple-anim]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const anim = btn.dataset.simpleAnim || "none";
      pushUndoSnapshot("切換主字幕進場動畫");
      if ($("burnSubtitleAnim")) $("burnSubtitleAnim").value = anim;
      scheduleSaveBurnOptions();
      syncSimpleVarietyControls();
      updateSimpleSubtitleOverlay();
      if (anim !== "none") {
        replaySimpleAnim($("simpleSubtitleOverlay"), anim);
      } else {
        $("simpleSubtitleOverlay")?.classList.remove("anim-enter-pop", "anim-enter-slam", "anim-enter-slide");
      }
      emit("overlay:update", { immediateExact: true });
    });
  });

  $("simpleEmphasisBoost")?.addEventListener("change", async () => {
    const enabled = Boolean($("simpleEmphasisBoost").checked);
    pushUndoSnapshot(enabled ? "開啟重點詞放大 1.25×" : "關閉重點詞放大");
    const scalePct = enabled ? 125 : 100;
    if ($("burnEmphasisScale")) $("burnEmphasisScale").value = String(scalePct);
    if ($("burnEmphasisScaleVal")) $("burnEmphasisScaleVal").textContent = `${(scalePct / 100).toFixed(2)}×`;
    scheduleSaveBurnOptions();
    syncSimpleVarietyControls();
    updateSimpleSubtitleOverlay();
    emit("overlay:update", { immediateExact: true });
    if (enabled && state.activeProject?.cues?.length) {
      const hasAnyHighlights = state.activeProject.cues.some((c) => (c.highlights || []).length > 0);
      if (!hasAnyHighlights) {
        await triggerAutoHighlight({ engineOverride: "local_llm" });
      }
    }
  });

  $("btnSimpleBurn")?.addEventListener("click", async () => {
    if (!state.activeProject || simpleBurning) return;
    if ($("burnStyle")) $("burnStyle").value = state.activeStyle;
    setSimpleBurningState(true);
    updateSimpleProgress(0.05, "正在為你生成有字幕嘅 MP4 影片，請稍候...", { show: true });
    const ok = await startBurnIn();
    if (!ok) {
      setSimpleBurningState(false);
      updateSimpleProgress(0, "", { show: false });
    }
  });

  $("btnSimpleExportSrt")?.addEventListener("click", async () => {
    if (!state.activeProject) return;
    await flushSaveCues();
    window.location.href = `/api/projects/${state.activeProject.id}/export?fmt=srt&style=${state.activeStyle}`;
    toast("已開始下載 .SRT 字幕檔", "ok");
  });

  // Right-side simple video + 48kHz audio player bindings
  const video = $("simpleVideo");
  const audio = $("simpleAudio");
  const playBtn = $("btnSimplePlayPause");

  const updatePlayBtn = () => {
    if (playBtn) playBtn.textContent = video?.paused ? "▶ 播放預覽" : "⏸ 暫停";
  };

  playBtn?.addEventListener("click", toggleSimplePlayback);
  $("btnSimpleStepBack")?.addEventListener("click", () => {
    if (!video || !state.activeProject) return;
    seekSimpleVideo((video.currentTime || 0) - 2, false);
  });
  $("btnSimpleStepFwd")?.addEventListener("click", () => {
    if (!video || !state.activeProject) return;
    seekSimpleVideo((video.currentTime || 0) + 2, false);
  });

  const seekBar = $("simpleSeekBar");
  seekBar?.addEventListener("pointerdown", (e) => {
    isSeekingSimple = true;
    try {
      seekBar.setPointerCapture(e.pointerId);
    } catch (_) {}
  });
  const finishSeek = () => {
    isSeekingSimple = false;
  };
  seekBar?.addEventListener("pointerup", finishSeek);
  seekBar?.addEventListener("pointercancel", finishSeek);
  window.addEventListener("pointerup", finishSeek);
  window.addEventListener("pointercancel", finishSeek);
  seekBar?.addEventListener("input", () => {
    const dur = getSimpleDuration();
    if (!dur) return;
    const target = (Number(seekBar.value) / 1000) * dur;
    seekSimpleVideo(target, false);
  });
  seekBar?.addEventListener("change", () => {
    isSeekingSimple = false;
    const dur = getSimpleDuration();
    if (!dur) return;
    const target = (Number(seekBar.value) / 1000) * dur;
    seekSimpleVideo(target, false);
  });

  video?.addEventListener("play", () => {
    updatePlayBtn();
    if (simpleUseSeparateAudio && audio?.src && audio.paused) {
      try {
        audio.currentTime = video.currentTime || 0;
      } catch (_) {}
      audio.play().catch(() => {});
    }
  });
  video?.addEventListener("pause", () => {
    updatePlayBtn();
    if (simpleUseSeparateAudio && !audio.paused) audio.pause();
  });
  video?.addEventListener("waiting", () => {
    if (simpleUseSeparateAudio && !audio.paused) audio.pause();
  });
  video?.addEventListener("playing", () => {
    if (simpleUseSeparateAudio && audio?.src && audio.paused && !video.paused) {
      try {
        if (Math.abs((audio.currentTime || 0) - (video.currentTime || 0)) > 0.08) {
          audio.currentTime = video.currentTime || 0;
        }
      } catch (_) {}
      audio.play().catch(() => {});
    }
  });
  video?.addEventListener("seeking", () => {
    if (simpleUseSeparateAudio && audio?.src) {
      try {
        audio.currentTime = video.currentTime || 0;
      } catch (_) {}
    }
  });
  video?.addEventListener("ended", () => {
    updatePlayBtn();
    if (simpleUseSeparateAudio && !audio.paused) audio.pause();
  });
  audio?.addEventListener("error", () => {
    if (simpleUseSeparateAudio) {
      simpleUseSeparateAudio = false;
      if (video) video.muted = false;
    }
  });
  video?.addEventListener("timeupdate", () => {
    if (!isSeekingSimple) syncSimpleSeekBar();
    const nowMs = performance.now();
    if (simpleUseSeparateAudio && !video.paused && audio?.src) {
      if (audio.paused && audio.readyState >= 2) {
        try {
          audio.currentTime = video.currentTime || 0;
        } catch (_) {}
        audio.play().catch(() => {});
      } else if (
        !audio.paused &&
        nowMs - lastSimpleAudioSyncMs > 1500 &&
        Math.abs((audio.currentTime || 0) - (video.currentTime || 0)) > 0.35
      ) {
        lastSimpleAudioSyncMs = nowMs;
        try {
          audio.currentTime = video.currentTime;
        } catch (_) {}
      }
    }
    updateSimpleSubtitleOverlay();
  });
  video?.addEventListener("loadedmetadata", () => {
    syncSimpleSeekBar();
    layoutSimpleSubtitleStage();
    syncSimpleFontSlider();
    updateSimpleSubtitleOverlay();
  });

  const playerBox = $("simplePlayerBox");
  const simpleResizer = createPreviewResizer({
    wrapEl: playerBox,
    handleEl: $("simplePlayerResizeHandle"),
    badgeEl: $("simplePlayerResizeBadge"),
    storageKey: SIMPLE_PREVIEW_HEIGHT_KEY,
    minHeight: 160,
    maxHeightFn: () => Math.max(520, Math.round(window.innerHeight * 0.8)),
    onResize: () => {
      layoutSimpleSubtitleStage();
      updateSimpleSubtitleOverlay();
    },
    onCommit: () => {
      layoutSimpleSubtitleStage();
      updateSimpleSubtitleOverlay();
    },
    onReset: () => {
      layoutSimpleSubtitleStage();
      updateSimpleSubtitleOverlay();
    },
  });
  if (playerBox && typeof ResizeObserver !== "undefined") {
    const ro = new ResizeObserver(() => {
      if (currentMode === "simple") {
        layoutSimpleSubtitleStage();
        updateSimpleSubtitleOverlay();
      }
    });
    ro.observe(playerBox);
  }
  window.addEventListener("resize", () => {
    if (currentMode === "simple") {
      if (simpleResizer && playerBox?.classList.contains("custom-height")) {
        const curH = parseInt(playerBox.style.height, 10);
        if (Number.isFinite(curH)) simpleResizer.applyHeight(curH);
      }
      layoutSimpleSubtitleStage();
      updateSimpleSubtitleOverlay();
    }
  });

  on("presets:render", () => {
    if (currentMode === "simple") renderSimplePresets();
  });
  on("history:applied", () => {
    if (currentMode === "simple") syncSimpleModeUI();
  });
  on("burn:queue-synced", () => {
    if (currentMode === "simple") syncSimpleModeUI();
  });
  on("simple:sync", () => {
    if (currentMode === "simple") syncSimpleModeUI();
  });
  on("simple:progress", ({ show = true, progress = 0, message = "", projectId = state.activeProjectId } = {}) => {
    setSimpleCueJobRunning(show, projectId);
    if (!projectId || projectId === state.activeProjectId) {
      updateSimpleProgress(progress, message, { show });
    }
  });
  on("simple:toggle-playback", toggleSimplePlayback);

  // Restore persisted UI mode (defaults to "simple" for zero-friction onboarding)
  try {
    const savedMode = localStorage.getItem(UI_MODE_STORAGE_KEY);
    if (savedMode === "pro" || savedMode === "simple") {
      setUiMode(savedMode, { persist: false });
    } else {
      setUiMode("simple", { persist: false });
    }
  } catch (_) {
    setUiMode("simple", { persist: false });
  }
}
