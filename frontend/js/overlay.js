/* HKSRT · WYSIWYG Subtitle Stage Layout, Exact PNG Preview Cache, CSS Karaoke & Dragging */

import { $, state } from "./state.js";
import { emit, on } from "./bus.js";
import {
  buildTextOutlineShadow,
  computeActiveWordIndex,
  findActiveCueAt,
  renderStyledPrimaryHtml,
  resolveCueLines,
} from "./cueUtils.js";
import { pushUndoSnapshot } from "./history.js";
import { getBurnOptionsFromUI, scheduleSaveBurnOptions } from "./burnOptions.js";
import { getActiveTextOverlaysAt, renderExtraTextHandles } from "./overlays.js";

let lastPreviewContentKey = null;
let lastAnimatedProCueId = null;
let animPulseTimer = null;

function clearElementEntranceAnim(el) {
  el?.classList.remove("anim-enter-pop", "anim-enter-slam", "anim-enter-slide");
}

function triggerElementEntranceAnim(el, animName) {
  if (!el) return;
  clearElementEntranceAnim(el);
  if (!animName || animName === "none") return;
  void el.offsetWidth;
  el.classList.add(`anim-enter-${animName}`);
  el.addEventListener("animationend", () => clearElementEntranceAnim(el), { once: true });
}

function cancelPendingExactPreview() {
  if (state.previewTimer) {
    clearTimeout(state.previewTimer);
    state.previewTimer = null;
  }
  if (state.previewAbort) {
    state.previewAbort.abort();
    state.previewAbort = null;
  }
  state.pendingPreviewKey = null;
}

export function clearPreviewCache() {
  cancelPendingExactPreview();
  const exactImg = $("exactOverlayImg");
  if (exactImg) {
    exactImg.classList.add("hidden");
    exactImg.removeAttribute("src");
  }
  setExactOverlayHandlesActive(false);
  state.previewCache.forEach((url) => {
    URL.revokeObjectURL(url);
  });
  state.previewCache.clear();
  state.lastPreviewKey = null;
  lastPreviewContentKey = null;
}

export function layoutSubtitleStage() {
  const wrap = document.querySelector(".player-wrap");
  const stage = $("subtitleStage");
  if (!wrap || !stage) return;
  const wrapW = wrap.clientWidth;
  const wrapH = wrap.clientHeight;
  if (!wrapW || !wrapH) return;

  const video = $("videoPlayer");
  const mi = state.activeProject?.media_info;
  const vw = mi?.width || video.videoWidth || wrapW;
  const vh = mi?.height || video.videoHeight || wrapH;

  let dispW = wrapW;
  let dispH = wrapH;
  let offsetX = 0;
  let offsetY = 0;

  if (mi?.has_video !== false && vw > 0 && vh > 0) {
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

  state.stageRect = { left: offsetX, top: offsetY, width: dispW, height: dispH };
  stage.style.left = `${offsetX}px`;
  stage.style.top = `${offsetY}px`;
  stage.style.width = `${dispW}px`;
  stage.style.height = `${dispH}px`;
}

export function getActiveCueAt(timeSec) {
  return findActiveCueAt(state.activeProject?.cues || [], timeSec);
}

function setExactOverlayHandlesActive(active) {
  $("subtitleDragHandle")?.classList.toggle("exact-active", active);
  document.querySelectorAll("#extraTextLayer .extra-text-handle").forEach((el) => {
    el.classList.toggle("exact-active", active);
  });
}

function swapExactPreviewImage(exactImg, url, key, contentKey) {
  const preloader = new Image();
  preloader.src = url;
  const commit = () => {
    const video = $("videoPlayer");
    if (
      state.pendingPreviewKey !== key ||
      state.isDraggingSubtitle ||
      state.draggingOverlayId ||
      (video && !video.paused) ||
      !$("toggleOverlay")?.checked
    ) {
      return;
    }
    if (exactImg.src !== url) exactImg.src = url;
    exactImg.classList.remove("hidden");
    setExactOverlayHandlesActive(true);
    state.lastPreviewKey = key;
    lastPreviewContentKey = contentKey;
  };
  if (typeof preloader.decode === "function") {
    preloader.decode().then(commit, commit);
  } else {
    preloader.onload = commit;
    preloader.onerror = commit;
  }
}

function requestExactPreviewPng(
  primary,
  secondary,
  opts,
  highlights = [],
  activeWordIndex = null,
  textOverlays = [],
  immediate = false
) {
  if (!state.activeProject) return;
  // Skip wasted backend Pillow renders while Pro Mode workspace is hidden (Simple Mode active)
  if ($("proWorkspace")?.classList.contains("hidden")) {
    cancelPendingExactPreview();
    return;
  }
  const key = JSON.stringify([state.activeProject.id, primary, secondary, highlights, activeWordIndex, textOverlays, opts]);
  const contentKey = JSON.stringify([
    state.activeProject.id,
    primary,
    secondary,
    (textOverlays || []).map((o) => [o.id, o.text]),
  ]);
  const exactImg = $("exactOverlayImg");

  // Already displaying this exact PNG — cancel any stale in-flight request for another key and stop
  if (state.lastPreviewKey === key && !exactImg.classList.contains("hidden")) {
    cancelPendingExactPreview();
    return;
  }
  // Identical request already scheduled or in flight — don't abort & restart it
  if (state.pendingPreviewKey === key && (state.previewTimer || state.previewAbort)) {
    return;
  }

  cancelPendingExactPreview();
  state.pendingPreviewKey = key;

  if (state.previewCache.has(key)) {
    const cachedUrl = state.previewCache.get(key);
    // Refresh LRU recency
    state.previewCache.delete(key);
    state.previewCache.set(key, cachedUrl);
    swapExactPreviewImage(exactImg, cachedUrl, key, contentKey);
    return;
  }

  // Only fall back to CSS while fetching if cue text/overlays actually changed.
  // When only font/style/slider changed on the same paused cue, keep the previous exact PNG
  // on screen until the new PNG finishes decoding — eliminating CSS <-> PNG jump/flicker!
  const sameContentVisible =
    lastPreviewContentKey === contentKey && !exactImg.classList.contains("hidden");
  if (!sameContentVisible && state.lastPreviewKey !== key) {
    exactImg.classList.add("hidden");
    setExactOverlayHandlesActive(false);
  }

  const runFetch = async () => {
    state.previewTimer = null;
    const video = $("videoPlayer");
    if (
      state.pendingPreviewKey !== key ||
      state.isDraggingSubtitle ||
      state.draggingOverlayId ||
      (video && !video.paused) ||
      !state.activeProject
    ) {
      return;
    }
    const ctrl = new AbortController();
    state.previewAbort = ctrl;
    try {
      const res = await fetch(`/api/projects/${state.activeProject.id}/subtitle-preview`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          primary_text: primary,
          secondary_text: secondary,
          highlights: highlights || [],
          active_word_index: activeWordIndex,
          text_overlays: textOverlays || [],
          options: opts,
        }),
        signal: ctrl.signal,
      });
      if (!res.ok) return;
      const blob = await res.blob();
      const objUrl = URL.createObjectURL(blob);
      if (state.previewCache.size > 80) {
        for (const [oldKey, oldUrl] of state.previewCache.entries()) {
          if (exactImg.src === oldUrl) continue;
          URL.revokeObjectURL(oldUrl);
          state.previewCache.delete(oldKey);
          break;
        }
      }
      state.previewCache.set(key, objUrl);
      swapExactPreviewImage(exactImg, objUrl, key, contentKey);
    } catch (_) {} finally {
      if (state.previewAbort === ctrl) state.previewAbort = null;
    }
  };

  if (immediate) {
    runFetch();
  } else {
    state.previewTimer = setTimeout(runFetch, 70);
  }
}

export function updateSubtitleOverlay({ immediateExact = false } = {}) {
  const handle = $("subtitleDragHandle");
  const box = $("subtitleOverlayBox");
  const exactImg = $("exactOverlayImg");
  const video = $("videoPlayer");

  if (!state.activeProject) {
    if (state.activeCueId !== null) {
      state.activeCueId = null;
      emit("cue:active-changed", { cueId: null, autoScroll: false });
    }
    cancelPendingExactPreview();
    handle.classList.add("hidden");
    handle.classList.remove("exact-active");
    exactImg.classList.add("hidden");
    renderExtraTextHandles([], 320, 180, { isExactActive: false });
    return;
  }

  const cur = video?.currentTime || 0;
  const cue = getActiveCueAt(cur);
  const newActiveId = cue ? cue.id : null;
  if (newActiveId !== state.activeCueId) {
    state.activeCueId = newActiveId;
    emit("cue:active-changed", { cueId: newActiveId, autoScroll: Boolean(video && !video.paused) });
  }

  if (!$("toggleOverlay")?.checked) {
    cancelPendingExactPreview();
    handle.classList.add("hidden");
    handle.classList.remove("exact-active");
    exactImg.classList.add("hidden");
    renderExtraTextHandles([], 320, 180, { isExactActive: false });
    return;
  }

  const activeOverlays = getActiveTextOverlaysAt(cur);

  let primary = "";
  let secondary = "";
  if (cue) {
    const resolved = resolveCueLines(cue, state.activeStyle, state.activeProject?.source_language || "yue");
    primary = resolved.primary;
    secondary = resolved.secondary;
  }

  const hasSubText = Boolean(primary || secondary);
  if (!hasSubText && !activeOverlays.length) {
    cancelPendingExactPreview();
    handle.classList.add("hidden");
    handle.classList.remove("exact-active");
    exactImg.classList.add("hidden");
    renderExtraTextHandles([], 320, 180, { isExactActive: false });
    return;
  }

  const opts = getBurnOptionsFromUI();
  if (!state.stageRect.width || !state.stageRect.height) layoutSubtitleStage();
  const dispW = state.stageRect.width || 320;
  const dispH = state.stageRect.height || 180;
  const scale = Math.min(dispW, dispH) / 1080.0;

  let cueHighlights = [];
  let activeWordIdx = null;
  if (hasSubText) {
    const primaryPx = Math.max(8, opts.font_size * scale);
    const secondaryPx = Math.max(7, primaryPx * 0.82);
    const padX = Math.max(4, primaryPx * 0.42);
    const padY = Math.max(2, primaryPx * 0.24);
    const lineGap = Math.max(2, primaryPx * 0.24);
    const radius = Math.max(3, primaryPx * 0.24);

    handle.style.left = `${(opts.pos_x * 100).toFixed(2)}%`;
    handle.style.top = `${(opts.pos_y * 100).toFixed(2)}%`;
    handle.style.maxWidth = `${Math.round(opts.max_width_ratio * 100)}%`;

    box.style.background = opts.bg_enabled ? `rgba(0, 0, 0, ${opts.bg_opacity.toFixed(2)})` : "transparent";
    box.style.padding = `${padY.toFixed(1)}px ${padX.toFixed(1)}px`;
    box.style.gap = `${lineGap.toFixed(1)}px`;
    box.style.borderRadius = `${radius.toFixed(1)}px`;

    cueHighlights = cue.highlights || [];
    activeWordIdx = opts.karaoke_mode && opts.karaoke_mode !== "off"
      ? computeActiveWordIndex(cue, primary, cur)
      : null;

    const strokePx = opts.stroke_width > 0 ? opts.stroke_width * scale : 0;
    const shadowCss = opts.shadow_enabled && opts.shadow_opacity > 0
      ? `${Math.max(1, Math.round((opts.shadow_offset || 4) * scale))}px ${Math.max(1, Math.round((opts.shadow_offset || 4) * scale))}px ${Math.max(1, Math.round((opts.shadow_blur || 6) * scale))}px rgba(0,0,0,${opts.shadow_opacity.toFixed(2)})`
      : "none";
    const combinedTextShadow = buildTextOutlineShadow(strokePx, opts.stroke_color || "#000000", shadowCss);

    $("overlayPrimary").style.color = opts.text_color;
    $("overlayPrimary").style.fontSize = `${primaryPx.toFixed(1)}px`;
    $("overlayPrimary").style.textShadow = combinedTextShadow;
    $("overlaySecondary").style.color = opts.secondary_color;
    $("overlaySecondary").style.fontSize = `${secondaryPx.toFixed(1)}px`;
    $("overlaySecondary").style.textShadow = combinedTextShadow;

    $("overlayPrimary").innerHTML = renderStyledPrimaryHtml(primary, cueHighlights, activeWordIdx, opts);
    $("overlaySecondary").textContent = secondary;
    $("overlaySecondary").classList.toggle("hidden", !secondary);
    handle.classList.remove("hidden");

    const isPlayingNow = !$("videoPlayer").paused;
    const subAnim = opts.subtitle_animation || "none";
    if (subAnim === "none") {
      lastAnimatedProCueId = null;
      clearElementEntranceAnim(box);
    } else if (isPlayingNow) {
      if (cue.id !== lastAnimatedProCueId) {
        lastAnimatedProCueId = cue.id;
        triggerElementEntranceAnim(box, subAnim);
      }
    } else {
      lastAnimatedProCueId = null;
      if (!animPulseTimer) {
        clearElementEntranceAnim(box);
      }
    }
  } else {
    lastAnimatedProCueId = null;
    clearElementEntranceAnim(box);
    handle.classList.add("hidden");
    handle.classList.remove("exact-active");
  }

  // During live playback or interactive drag, stay on instant 60fps CSS overlay so cues
  // never twitch/jump ~150ms after appearing when swapping from CSS to a Pillow PNG.
  // When paused (or on font/style edits while paused), render the pixel-exact Pillow PNG.
  const isPlaying = !$("videoPlayer").paused;
  const isInteractiveCss = state.isDraggingSubtitle || Boolean(state.draggingOverlayId) || isPlaying;
  renderExtraTextHandles(activeOverlays, dispW, dispH, { isExactActive: !isInteractiveCss && !exactImg.classList.contains("hidden") });

  if (isInteractiveCss) {
    cancelPendingExactPreview();
    exactImg.classList.add("hidden");
    setExactOverlayHandlesActive(false);
    lastPreviewContentKey = null;
  } else {
    requestExactPreviewPng(
      primary,
      secondary,
      opts,
      cueHighlights,
      activeWordIdx,
      activeOverlays,
      immediateExact || !state.previewCache.size
    );
  }
}

export function initSubtitleDragging() {
  on("stage:layout", layoutSubtitleStage);
  on("overlay:update", (opts) => updateSubtitleOverlay(opts || {}));
  on("history:applied", () => updateSubtitleOverlay({ immediateExact: true }));

  const runPausedAnimPulse = (targetEl, anim) => {
    if (animPulseTimer) {
      clearTimeout(animPulseTimer);
      animPulseTimer = null;
    }
    const exactImg = $("exactOverlayImg");
    if (!targetEl || !anim || anim === "none") {
      clearElementEntranceAnim(targetEl);
      updateSubtitleOverlay({ immediateExact: true });
      return;
    }
    cancelPendingExactPreview();
    if (exactImg) exactImg.classList.add("hidden");
    setExactOverlayHandlesActive(false);
    triggerElementEntranceAnim(targetEl, anim);
    animPulseTimer = setTimeout(() => {
      animPulseTimer = null;
      clearElementEntranceAnim(targetEl);
      if ($("videoPlayer")?.paused) {
        updateSubtitleOverlay({ immediateExact: true });
      }
    }, 320);
  };

  // Play an instant live preview pulse when the user switches main subtitle or overlay entrance animation while paused
  $("burnSubtitleAnim")?.addEventListener("change", () => {
    runPausedAnimPulse($("subtitleOverlayBox"), $("burnSubtitleAnim").value || "none");
  });
  on("overlay:pulse-extra", ({ overlayId, anim } = {}) => {
    if (!overlayId) return;
    const box = document.querySelector(`.extra-text-handle[data-overlay-id="${CSS.escape(overlayId)}"] .extra-text-box`);
    runPausedAnimPulse(box, anim);
  });

  const handle = $("subtitleDragHandle");
  const stage = $("subtitleStage");
  const guideV = $("snapGuideV");
  const guideH = $("snapGuideH");

  let pointerId = null;

  const updateFromPointer = (clientX, clientY) => {
    const rect = stage.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    let rx = (clientX - rect.left) / rect.width;
    let ry = (clientY - rect.top) / rect.height;
    rx = Math.max(0.08, Math.min(0.92, rx));
    ry = Math.max(0.08, Math.min(0.94, ry));

    const snapX = Math.abs(rx - 0.5) < 0.022;
    const snapY = Math.abs(ry - 0.5) < 0.022;
    if (snapX) rx = 0.5;
    if (snapY) ry = 0.5;
    guideV.classList.toggle("hidden", !snapX);
    guideH.classList.toggle("hidden", !snapY);

    const px = Math.round(rx * 100);
    const py = Math.round(ry * 100);
    $("burnPosX").value = px;
    $("burnPosXVal").textContent = String(px);
    $("burnPosY").value = py;
    $("burnPosYVal").textContent = String(py);
    updateSubtitleOverlay();
  };

  handle.addEventListener("pointerdown", (e) => {
    if (e.button !== 0) return;
    e.preventDefault();
    e.stopPropagation();
    pushUndoSnapshot("拖拉字幕位置");
    pointerId = e.pointerId;
    handle.setPointerCapture(pointerId);
    state.isDraggingSubtitle = true;
    handle.classList.add("dragging");
    updateFromPointer(e.clientX, e.clientY);
  });

  handle.addEventListener("pointermove", (e) => {
    if (!state.isDraggingSubtitle || e.pointerId !== pointerId) return;
    e.preventDefault();
    updateFromPointer(e.clientX, e.clientY);
  });

  const endDrag = (e) => {
    if (!state.isDraggingSubtitle || (pointerId !== null && e.pointerId !== pointerId)) return;
    state.isDraggingSubtitle = false;
    pointerId = null;
    handle.classList.remove("dragging");
    guideV.classList.add("hidden");
    guideH.classList.add("hidden");
    scheduleSaveBurnOptions();
    updateSubtitleOverlay({ immediateExact: true });
  };

  handle.addEventListener("pointerup", endDrag);
  handle.addEventListener("pointercancel", endDrag);
}
