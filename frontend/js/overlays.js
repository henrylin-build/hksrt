/* HKSRT · Freely Positioned Extra Text Overlays (Titles, Watermarks, Callouts & Notes) */

import { $, api, escapeHtml, formatTime, parseTimeInput, state, toast } from "./state.js";
import { emit, on } from "./bus.js";
import { buildDoubleOutlineShadow } from "./cueUtils.js";
import { createHistorySnapshot, pushUndoSnapshot, recordSliderBurst, recordTypingBurst, resetEditBursts } from "./history.js";

const VARIETY_MOOD_ICONS = {
  burst: "🔥",
  punchline: "😂",
  info: "💡",
  warn: "⚠️",
};
const ANIM_LABELS = {
  pop: "彈跳",
  slam: "重擊",
  slide: "滑入",
};

export const MAX_TEXT_OVERLAYS = 30;

function getProjectOverlays() {
  if (!state.activeProject) return [];
  if (!Array.isArray(state.activeProject.text_overlays)) {
    state.activeProject.text_overlays = [];
  }
  return state.activeProject.text_overlays;
}

export function getActiveTextOverlaysAt(timeSec) {
  const overlays = getProjectOverlays();
  return overlays.filter((ov) => {
    if (!ov?.visible || !(ov.text || "").trim()) return false;
    const s = Number(ov.start || 0);
    if (timeSec < s) return false;
    if (ov.end !== null && ov.end !== undefined && timeSec > Number(ov.end)) return false;
    return true;
  });
}

export function populateOverlayFontDropdown(fonts) {
  const sel = $("ovFont");
  if (!sel) return;
  const prev = sel.value;
  sel.innerHTML = "";
  const autoOpt = document.createElement("option");
  autoOpt.value = "";
  autoOpt.textContent = "自動字體（中文蘋方 / 英文歐美商業）";
  sel.appendChild(autoOpt);

  const list = fonts || [];
  const enFonts = list.filter((f) => f.category === "english");
  const cjkFonts = list.filter((f) => f.category !== "english");
  if (enFonts.length && cjkFonts.length) {
    const grpCjk = document.createElement("optgroup");
    grpCjk.label = "香港繁體字體";
    cjkFonts.forEach((f) => {
      const opt = document.createElement("option");
      opt.value = f.path;
      opt.textContent = f.name;
      grpCjk.appendChild(opt);
    });
    const grpEn = document.createElement("optgroup");
    grpEn.label = "歐美商業英文字體";
    enFonts.forEach((f) => {
      const opt = document.createElement("option");
      opt.value = f.path;
      opt.textContent = f.name;
      grpEn.appendChild(opt);
    });
    sel.appendChild(grpCjk);
    sel.appendChild(grpEn);
  } else {
    list.forEach((f) => {
      const opt = document.createElement("option");
      opt.value = f.path;
      opt.textContent = f.name;
      sel.appendChild(opt);
    });
  }
  sel.value = Array.from(sel.options).some((o) => o.value === prev) ? prev : "";
}

export function scheduleSaveTextOverlays() {
  if (!state.activeProject) return;
  if (state.overlaySaveTimer) clearTimeout(state.overlaySaveTimer);
  state.overlaySaveTimer = setTimeout(flushSaveTextOverlays, 450);
}

export async function flushSaveTextOverlays() {
  if (!state.activeProject) return;
  if (state.overlaySaveTimer) {
    clearTimeout(state.overlaySaveTimer);
    state.overlaySaveTimer = null;
  }
  const overlays = getProjectOverlays();
  try {
    await api(`/api/projects/${state.activeProject.id}/text-overlays`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text_overlays: overlays }),
    });
  } catch (e) {
    toast(`儲存額外文字失敗：${e.message}`, "err");
  }
}

export function switchDockToOverlays() {
  document.querySelectorAll(".dock-tab").forEach((t) => {
    t.classList.toggle("active", t.dataset.dock === "overlays");
  });
  $("dockExport")?.classList.add("hidden");
  $("dockHardsub")?.classList.add("hidden");
  $("dockOverlays")?.classList.remove("hidden");
}

function getSelectedOverlay() {
  const list = getProjectOverlays();
  if (!list.length) {
    state.selectedOverlayId = null;
    return null;
  }
  let found = list.find((o) => o.id === state.selectedOverlayId);
  if (!found) {
    found = list[0];
    state.selectedOverlayId = found.id;
  }
  return found;
}

export function selectTextOverlay(id, { focusText = false, openDock = false } = {}) {
  state.selectedOverlayId = id;
  if (openDock) switchDockToOverlays();
  renderTextOverlayList();
  renderTextOverlayEditor();
  emit("waveform:draw");
  emit("overlay:update");
  if (focusText) {
    const ta = $("ovText");
    if (ta) {
      ta.focus();
      ta.select();
    }
  }
}

export function addTextOverlayPreset(kind = "custom") {
  if (!state.activeProject) {
    toast("請先選擇或匯入影片項目", "err");
    return;
  }
  const overlays = getProjectOverlays();
  if (overlays.length >= MAX_TEXT_OVERLAYS) {
    toast(`每條影片最多支援 ${MAX_TEXT_OVERLAYS} 個額外文字圖層`, "err", 4000);
    return;
  }
  const curTime = Number(($("videoPlayer")?.currentTime || 0).toFixed(2));
  const dur = state.activeProject.media_info?.duration || $("videoPlayer")?.duration || 10;

  let base = {
    id: `ov_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 5)}`,
    text: "在此輸入額外文字",
    start: 0.0,
    end: null,
    pos_x: 0.5,
    pos_y: 0.25,
    font_path: null,
    font_size: 56,
    text_color: "#FFFFFF",
    stroke_color: "#000000",
    stroke_width: 3,
    outer_stroke_color: null,
    outer_stroke_width: 0,
    rotation: 0,
    animation: "none",
    variety_preset: null,
    bg_enabled: true,
    bg_color: "#000000",
    bg_opacity: 0.62,
    shadow_enabled: true,
    shadow_opacity: 0.72,
    shadow_blur: 6,
    max_width_ratio: 0.88,
    visible: true,
  };

  if (kind === "title") {
    base = { ...base, text: "影片頂部大標題", pos_x: 0.5, pos_y: 0.14, font_size: 66, bg_opacity: 0.68 };
  } else if (kind === "badge") {
    base = { ...base, text: "@你的頻道", pos_x: 0.2, pos_y: 0.1, font_size: 36, stroke_width: 2, bg_opacity: 0.45 };
  } else if (kind === "callout") {
    const endT = Number(Math.min(Math.max(dur, curTime + 1), curTime + 3.0).toFixed(2));
    base = {
      ...base,
      text: "重點補充說明",
      start: curTime,
      end: endT,
      pos_x: 0.5,
      pos_y: 0.38,
      font_size: 54,
      text_color: "#FDE047",
      bg_opacity: 0.72,
    };
  }

  pushUndoSnapshot("新增額外文字圖層");
  overlays.push(base);
  state.selectedOverlayId = base.id;
  switchDockToOverlays();
  renderTextOverlayList();
  renderTextOverlayEditor();
  scheduleSaveTextOverlays();
  emit("waveform:draw");
  emit("overlay:update", { immediateExact: true });

  if ($("btnStartBurnIn") && state.activeProject.media_info?.has_video) {
    $("btnStartBurnIn").disabled = false;
  }

  const ta = $("ovText");
  if (ta) {
    ta.focus();
    ta.select();
  }
}

export function renderTextOverlayList() {
  const list = getProjectOverlays();
  const badge = $("overlayCountBadge");
  if (badge) badge.textContent = String(list.length);

  const hasAiVariety = list.some((o) => String(o.id || "").startsWith("ov_ai_"));
  $("btnClearAiVariety")?.classList.toggle("hidden", !hasAiVariety);

  const wrap = $("textOverlayList");
  if (!wrap) return;
  wrap.innerHTML = "";

  if (!list.length) {
    wrap.innerHTML = `<div class="muted" style="font-size:12px;">未有額外文字圖層。按上方「✨ AI 一鍵生成綜藝花字」或手動新增，直接拖拉移動與調時間。</div>`;
    return;
  }

  const sel = getSelectedOverlay();
  list.forEach((ov, idx) => {
    const chip = document.createElement("div");
    chip.className = `ov-layer-chip ${ov.id === sel?.id ? "active" : ""} ${!ov.visible ? "ov-hidden-layer" : ""}`;
    const moodIcon = ov.variety_preset ? `${VARIETY_MOOD_ICONS[ov.variety_preset] || "✨"} ` : "";
    const snippet = (ov.text || "").trim().replace(/\n/g, " ") || `文字圖層 #${idx + 1}`;
    const animTag = ov.animation && ov.animation !== "none"
      ? `<span class="ov-variety-tag">${escapeHtml(ANIM_LABELS[ov.animation] || ov.animation)}</span>`
      : "";
    const timingLabel = ov.end === null || ov.end === undefined
      ? "全程"
      : `${formatTime(ov.start)}–${formatTime(ov.end)}`;

    chip.innerHTML = `
      <button type="button" class="ov-eye-btn" title="${ov.visible ? "暫時隱藏" : "顯示圖層"}">${ov.visible ? "👁" : "🚫"}</button>
      <span class="ov-chip-text" title="${escapeHtml(snippet)}">${escapeHtml(moodIcon + snippet)}</span>
      ${animTag}
      <span class="ov-chip-time mono">${escapeHtml(timingLabel)}</span>
      <button type="button" class="ov-del-btn" title="刪除此文字圖層">×</button>
    `;

    chip.addEventListener("click", (e) => {
      if (e.target.closest("button")) return;
      selectTextOverlay(ov.id);
    });

    chip.querySelector(".ov-eye-btn").addEventListener("click", (e) => {
      e.stopPropagation();
      pushUndoSnapshot(ov.visible ? "隱藏額外文字" : "顯示額外文字");
      ov.visible = !ov.visible;
      renderTextOverlayList();
      renderTextOverlayEditor();
      scheduleSaveTextOverlays();
      emit("waveform:draw");
      emit("overlay:update", { immediateExact: true });
    });

    chip.querySelector(".ov-del-btn").addEventListener("click", (e) => {
      e.stopPropagation();
      pushUndoSnapshot("刪除額外文字圖層");
      const i = list.findIndex((x) => x.id === ov.id);
      if (i >= 0) list.splice(i, 1);
      if (state.selectedOverlayId === ov.id) {
        state.selectedOverlayId = list[0]?.id || null;
      }
      renderTextOverlayList();
      renderTextOverlayEditor();
      scheduleSaveTextOverlays();
      emit("waveform:draw");
      emit("overlay:update", { immediateExact: true });
    });

    wrap.appendChild(chip);
  });
}

export function renderTextOverlayEditor() {
  const editor = $("textOverlayEditor");
  if (!editor) return;
  const ov = getSelectedOverlay();
  if (!ov) {
    editor.classList.add("hidden");
    return;
  }
  editor.classList.remove("hidden");

  if ($("ovText") && document.activeElement !== $("ovText")) {
    $("ovText").value = ov.text || "";
  }
  const isFull = ov.end === null || ov.end === undefined;
  if ($("ovFullDuration")) $("ovFullDuration").checked = isFull;
  if ($("ovTimeRangeRow")) $("ovTimeRangeRow").classList.toggle("hidden", isFull);
  if ($("ovStart") && document.activeElement !== $("ovStart")) {
    $("ovStart").value = formatTime(ov.start || 0);
  }
  if ($("ovEnd") && document.activeElement !== $("ovEnd")) {
    const dur = state.activeProject?.media_info?.duration || $("videoPlayer")?.duration || 5;
    $("ovEnd").value = formatTime(isFull ? dur : Number(ov.end || 0));
  }

  const px = Math.round((ov.pos_x ?? 0.5) * 100);
  const py = Math.round((ov.pos_y ?? 0.14) * 100);
  if ($("ovPosX")) $("ovPosX").value = px;
  if ($("ovPosXVal")) $("ovPosXVal").textContent = String(px);
  if ($("ovPosY")) $("ovPosY").value = py;
  if ($("ovPosYVal")) $("ovPosYVal").textContent = String(py);

  if ($("ovFont")) $("ovFont").value = ov.font_path || "";
  const fSize = ov.font_size ?? 56;
  if ($("ovFontSize")) $("ovFontSize").value = fSize;
  if ($("ovFontSizeVal")) $("ovFontSizeVal").textContent = String(fSize);

  const maxW = Math.round((ov.max_width_ratio ?? 0.88) * 100);
  if ($("ovMaxWidth")) $("ovMaxWidth").value = maxW;
  if ($("ovMaxWidthVal")) $("ovMaxWidthVal").textContent = String(maxW);

  if ($("ovTextColor")) $("ovTextColor").value = ov.text_color || "#FFFFFF";
  if ($("ovBgColor")) $("ovBgColor").value = ov.bg_color || "#000000";
  const bgPct = Math.round(((ov.bg_enabled === false ? 0 : ov.bg_opacity) ?? 0.62) * 100);
  if ($("ovBgOpacity")) $("ovBgOpacity").value = bgPct;
  if ($("ovBgOpacityVal")) $("ovBgOpacityVal").textContent = String(bgPct);

  if ($("ovStrokeColor")) $("ovStrokeColor").value = ov.stroke_color || "#000000";
  const sw = ov.stroke_width ?? 3;
  if ($("ovStrokeWidth")) $("ovStrokeWidth").value = sw;
  if ($("ovStrokeWidthVal")) $("ovStrokeWidthVal").textContent = String(sw);

  const osw = ov.outer_stroke_width ?? 0;
  if ($("ovOuterStrokeWidth")) $("ovOuterStrokeWidth").value = osw;
  if ($("ovOuterStrokeWidthVal")) $("ovOuterStrokeWidthVal").textContent = String(osw);
  if ($("ovOuterStrokeColor")) $("ovOuterStrokeColor").value = ov.outer_stroke_color || "#FFFFFF";
  if ($("ovAnimation")) $("ovAnimation").value = ov.animation || "none";
  const rot = Number(ov.rotation || 0);
  if ($("ovRotation")) $("ovRotation").value = String(rot);
  if ($("ovRotationVal")) $("ovRotationVal").textContent = String(rot);

  if ($("ovShadowEnabled")) $("ovShadowEnabled").checked = ov.shadow_enabled !== false;
}

function hexToRgbaCss(hex, opacity) {
  const clean = String(hex || "#000000").replace("#", "");
  if (clean.length !== 6) return `rgba(0, 0, 0, ${opacity.toFixed(2)})`;
  const r = parseInt(clean.slice(0, 2), 16) || 0;
  const g = parseInt(clean.slice(2, 4), 16) || 0;
  const b = parseInt(clean.slice(4, 6), 16) || 0;
  return `rgba(${r}, ${g}, ${b}, ${opacity.toFixed(2)})`;
}

export function renderExtraTextHandles(activeOverlays, dispW, dispH, { isExactActive = false } = {}) {
  const layer = $("extraTextLayer");
  if (!layer) return;

  if (!activeOverlays?.length) {
    layer.innerHTML = "";
    return;
  }

  const scale = Math.min(dispW, dispH) / 1080.0;
  const activeIds = new Set(activeOverlays.map((o) => o.id));

  Array.from(layer.children).forEach((el) => {
    if (!activeIds.has(el.dataset.overlayId)) el.remove();
  });

  activeOverlays.forEach((ov) => {
    let handle = layer.querySelector(`.extra-text-handle[data-overlay-id="${CSS.escape(ov.id)}"]`);
    let isFreshEntry = false;
    if (!handle) {
      isFreshEntry = true;
      handle = document.createElement("div");
      handle.className = "extra-text-handle";
      handle.dataset.overlayId = ov.id;
      handle.title = "按住並拖拉即可移動額外文字位置（點擊編輯）";
      const box = document.createElement("div");
      box.className = "extra-text-box";
      handle.appendChild(box);
      attachExtraOverlayDrag(handle, ov.id);
      layer.appendChild(handle);
    }

    const box = handle.firstElementChild;
    const fontPx = Math.max(8, (ov.font_size || 56) * scale);
    const padX = Math.max(4, fontPx * 0.42);
    const padY = Math.max(2, fontPx * 0.24);
    const radius = Math.max(3, fontPx * 0.24);

    handle.style.left = `${((ov.pos_x ?? 0.5) * 100).toFixed(2)}%`;
    handle.style.top = `${((ov.pos_y ?? 0.14) * 100).toFixed(2)}%`;
    handle.style.maxWidth = `${Math.round((ov.max_width_ratio ?? 0.88) * 100)}%`;

    const isSelected = ov.id === state.selectedOverlayId;
    const isDraggingThis = ov.id === state.draggingOverlayId;
    handle.classList.toggle("selected", isSelected);
    handle.classList.toggle("dragging", isDraggingThis);
    handle.classList.toggle("exact-active", isExactActive && !state.draggingOverlayId && !state.isDraggingSubtitle);

    const rot = Number(ov.rotation || 0);
    const strokePx = (ov.stroke_width || 0) * scale;
    const outerPx = ov.outer_stroke_color && (ov.outer_stroke_width || 0) > 0
      ? ov.outer_stroke_width * scale
      : 0;
    const dropShadowCss = ov.shadow_enabled !== false
      ? `${Math.max(1, Math.round(4 * scale))}px ${Math.max(1, Math.round(4 * scale))}px ${Math.max(1, Math.round((ov.shadow_blur || 6) * scale))}px rgba(0,0,0,${Number(ov.shadow_opacity ?? 0.72).toFixed(2)})`
      : "none";

    box.textContent = (ov.text || "").trim();
    box.style.fontSize = `${fontPx.toFixed(1)}px`;
    box.style.fontWeight = outerPx > 0 ? "800" : "600";
    box.style.color = ov.text_color || "#FFFFFF";
    box.style.padding = `${padY.toFixed(1)}px ${padX.toFixed(1)}px`;
    box.style.borderRadius = `${radius.toFixed(1)}px`;
    box.style.background = ov.bg_enabled && (ov.bg_opacity ?? 0.62) > 0
      ? hexToRgbaCss(ov.bg_color || "#000000", Number(ov.bg_opacity ?? 0.62))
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

    const anim = ov.animation || "none";
    const isPlaying = Boolean($("videoPlayer") && !$("videoPlayer").paused);
    const clearBoxAnim = () => {
      box.classList.remove("anim-enter-pop", "anim-enter-slam", "anim-enter-slide");
    };
    if (anim === "none") {
      clearBoxAnim();
    } else if (isFreshEntry && isPlaying) {
      clearBoxAnim();
      void box.offsetWidth;
      box.classList.add(`anim-enter-${anim}`);
      box.addEventListener("animationend", clearBoxAnim, { once: true });
    } else if (!isPlaying && isExactActive) {
      // Ensure filled CSS keyframe opacity:1 never overrides .exact-active opacity:0
      clearBoxAnim();
    }
  });
}

function attachExtraOverlayDrag(handle, overlayId) {
  let pointerId = null;
  let moved = false;
  let startClientX = 0;
  let startClientY = 0;
  let preSnap = null;

  const updatePos = (clientX, clientY) => {
    const stage = $("subtitleStage");
    const ov = getProjectOverlays().find((x) => x.id === overlayId);
    if (!stage || !ov) return;
    const rect = stage.getBoundingClientRect();
    if (!rect.width || !rect.height) return;

    let rx = (clientX - rect.left) / rect.width;
    let ry = (clientY - rect.top) / rect.height;
    rx = Math.max(0.05, Math.min(0.95, rx));
    ry = Math.max(0.05, Math.min(0.95, ry));

    const snapX = Math.abs(rx - 0.5) < 0.022;
    const snapY = Math.abs(ry - 0.5) < 0.022;
    if (snapX) rx = 0.5;
    if (snapY) ry = 0.5;
    $("snapGuideV")?.classList.toggle("hidden", !snapX);
    $("snapGuideH")?.classList.toggle("hidden", !snapY);

    ov.pos_x = Number(rx.toFixed(4));
    ov.pos_y = Number(ry.toFixed(4));
    if (state.selectedOverlayId === overlayId) {
      const px = Math.round(rx * 100);
      const py = Math.round(ry * 100);
      if ($("ovPosX")) $("ovPosX").value = px;
      if ($("ovPosXVal")) $("ovPosXVal").textContent = String(px);
      if ($("ovPosY")) $("ovPosY").value = py;
      if ($("ovPosYVal")) $("ovPosYVal").textContent = String(py);
    }
    emit("overlay:update");
  };

  handle.addEventListener("pointerdown", (e) => {
    if (e.button !== 0) return;
    e.preventDefault();
    e.stopPropagation();
    pointerId = e.pointerId;
    moved = false;
    startClientX = e.clientX;
    startClientY = e.clientY;
    preSnap = createHistorySnapshot();
    handle.setPointerCapture(pointerId);
    state.selectedOverlayId = overlayId;
    state.draggingOverlayId = overlayId;
    renderTextOverlayList();
    renderTextOverlayEditor();
    if (!state.stageRect.width) emit("stage:layout");
    emit("overlay:update");
  });

  handle.addEventListener("pointermove", (e) => {
    if (state.draggingOverlayId !== overlayId || e.pointerId !== pointerId) return;
    e.preventDefault();
    if (!moved && Math.hypot(e.clientX - startClientX, e.clientY - startClientY) < 3) return;
    moved = true;
    updatePos(e.clientX, e.clientY);
  });

  const endDrag = (e) => {
    if (state.draggingOverlayId !== overlayId || (pointerId !== null && e.pointerId !== pointerId)) return;
    state.draggingOverlayId = null;
    pointerId = null;
    $("snapGuideV")?.classList.add("hidden");
    $("snapGuideH")?.classList.add("hidden");
    if (moved) {
      pushUndoSnapshot("拖拉額外文字位置", preSnap);
      scheduleSaveTextOverlays();
    } else {
      switchDockToOverlays();
    }
    emit("overlay:update", { immediateExact: true });
  };

  handle.addEventListener("pointerup", endDrag);
  handle.addEventListener("pointercancel", endDrag);
}

export function bindOverlayEvents() {
  on("fonts:loaded", populateOverlayFontDropdown);
  on("overlay:select", ({ id, openDock = false, focusText = false } = {}) => {
    if (id) selectTextOverlay(id, { openDock, focusText });
  });
  on("overlays:save", scheduleSaveTextOverlays);
  on("overlays:sync-ui", () => {
    renderTextOverlayList();
    renderTextOverlayEditor();
  });
  on("history:applied", () => {
    renderTextOverlayList();
    renderTextOverlayEditor();
    scheduleSaveTextOverlays();
  });

  $("btnAiVarietyCallouts")?.addEventListener("click", () => {
    emit("variety:generate", { alsoHighlight: false });
  });
  $("btnClearAiVariety")?.addEventListener("click", () => {
    emit("variety:clear");
  });
  $("btnQuickAddText")?.addEventListener("click", () => addTextOverlayPreset("title"));
  $("btnAddOverlayCustom")?.addEventListener("click", () => addTextOverlayPreset("custom"));
  $("btnAddOverlayTitle")?.addEventListener("click", () => addTextOverlayPreset("title"));
  $("btnAddOverlayBadge")?.addEventListener("click", () => addTextOverlayPreset("badge"));
  $("btnAddOverlayCallout")?.addEventListener("click", () => addTextOverlayPreset("callout"));

  const ovText = $("ovText");
  if (ovText) {
    ovText.addEventListener("focus", () => resetEditBursts());
    ovText.addEventListener("blur", () => { state.typingBurstActive = false; });
    ovText.addEventListener("input", () => {
      const ov = getSelectedOverlay();
      if (!ov) return;
      recordTypingBurst("編輯額外文字內容");
      ov.text = ovText.value;
      renderTextOverlayList();
      scheduleSaveTextOverlays();
      emit("waveform:draw");
      emit("overlay:update");
    });
  }

  $("ovFullDuration")?.addEventListener("change", () => {
    const ov = getSelectedOverlay();
    if (!ov) return;
    pushUndoSnapshot("切換額外文字顯示時間");
    if ($("ovFullDuration").checked) {
      ov.start = 0.0;
      ov.end = null;
    } else {
      const cur = Number(($("videoPlayer")?.currentTime || 0).toFixed(2));
      const dur = state.activeProject?.media_info?.duration || $("videoPlayer")?.duration || 10;
      ov.start = cur;
      ov.end = Number(Math.min(Math.max(dur, cur + 0.5), cur + 3.0).toFixed(2));
    }
    renderTextOverlayList();
    renderTextOverlayEditor();
    scheduleSaveTextOverlays();
    emit("waveform:draw");
    emit("overlay:update", { immediateExact: true });
  });

  $("ovStart")?.addEventListener("change", () => {
    const ov = getSelectedOverlay();
    if (!ov) return;
    pushUndoSnapshot("調整額外文字開始時間");
    ov.start = Number(parseTimeInput($("ovStart").value, ov.start || 0).toFixed(2));
    if (ov.end !== null && ov.end !== undefined && ov.end <= ov.start + 0.1) {
      ov.end = Number((ov.start + 0.5).toFixed(2));
    }
    renderTextOverlayList();
    renderTextOverlayEditor();
    scheduleSaveTextOverlays();
    emit("waveform:draw");
    emit("overlay:update", { immediateExact: true });
  });

  $("ovEnd")?.addEventListener("change", () => {
    const ov = getSelectedOverlay();
    if (!ov) return;
    pushUndoSnapshot("調整額外文字結束時間");
    const val = Number(parseTimeInput($("ovEnd").value, ov.end || (ov.start + 3)).toFixed(2));
    ov.end = Math.max(Number(((ov.start || 0) + 0.1).toFixed(2)), val);
    renderTextOverlayList();
    renderTextOverlayEditor();
    scheduleSaveTextOverlays();
    emit("waveform:draw");
    emit("overlay:update", { immediateExact: true });
  });

  $("btnOvStartNow")?.addEventListener("click", () => {
    const ov = getSelectedOverlay();
    if (!ov) return;
    pushUndoSnapshot("設定額外文字起點");
    const cur = Number(($("videoPlayer")?.currentTime || 0).toFixed(2));
    ov.start = cur;
    if (ov.end !== null && ov.end !== undefined && ov.end <= ov.start + 0.1) {
      ov.end = Number((ov.start + 2.0).toFixed(2));
    }
    renderTextOverlayList();
    renderTextOverlayEditor();
    scheduleSaveTextOverlays();
    emit("waveform:draw");
    emit("overlay:update", { immediateExact: true });
  });

  $("btnOvEndNow")?.addEventListener("click", () => {
    const ov = getSelectedOverlay();
    if (!ov) return;
    pushUndoSnapshot("設定額外文字終點");
    const cur = Number(($("videoPlayer")?.currentTime || 0).toFixed(2));
    ov.end = Math.max(Number(((ov.start || 0) + 0.15).toFixed(2)), cur);
    renderTextOverlayList();
    renderTextOverlayEditor();
    scheduleSaveTextOverlays();
    emit("waveform:draw");
    emit("overlay:update", { immediateExact: true });
  });

  const bindOvSlider = (id, label, applyFn) => {
    const el = $(id);
    if (!el) return;
    let preSnap = null;
    el.addEventListener("pointerdown", () => { preSnap = createHistorySnapshot(); });
    el.addEventListener("focus", () => { if (!preSnap) preSnap = createHistorySnapshot(); });
    el.addEventListener("input", () => {
      const ov = getSelectedOverlay();
      if (!ov) return;
      recordSliderBurst(label, preSnap);
      preSnap = null;
      applyFn(ov, el.value);
      scheduleSaveTextOverlays();
      emit("overlay:update");
    });
  };

  bindOvSlider("ovPosX", "調整額外文字水平位置", (ov, v) => {
    ov.pos_x = Math.max(0.05, Math.min(0.95, Number(v) / 100));
    if ($("ovPosXVal")) $("ovPosXVal").textContent = String(v);
  });
  bindOvSlider("ovPosY", "調整額外文字垂直位置", (ov, v) => {
    ov.pos_y = Math.max(0.05, Math.min(0.95, Number(v) / 100));
    if ($("ovPosYVal")) $("ovPosYVal").textContent = String(v);
  });
  bindOvSlider("ovFontSize", "調整額外文字字體大小", (ov, v) => {
    ov.font_size = Number(v) || 56;
    if ($("ovFontSizeVal")) $("ovFontSizeVal").textContent = String(v);
  });
  bindOvSlider("ovMaxWidth", "調整額外文字最大寬度", (ov, v) => {
    ov.max_width_ratio = Math.max(0.2, Math.min(0.98, Number(v) / 100));
    if ($("ovMaxWidthVal")) $("ovMaxWidthVal").textContent = String(v);
  });
  bindOvSlider("ovBgOpacity", "調整額外文字底框透明度", (ov, v) => {
    const num = Number(v);
    ov.bg_enabled = num > 0;
    ov.bg_opacity = num / 100;
    if ($("ovBgOpacityVal")) $("ovBgOpacityVal").textContent = String(v);
  });
  bindOvSlider("ovStrokeWidth", "調整額外文字描邊粗幼", (ov, v) => {
    ov.stroke_width = Number(v);
    if ($("ovStrokeWidthVal")) $("ovStrokeWidthVal").textContent = String(v);
  });
  bindOvSlider("ovOuterStrokeWidth", "調整外層描邊粗幼", (ov, v) => {
    const num = Number(v) || 0;
    ov.outer_stroke_width = num;
    if (num > 0 && !ov.outer_stroke_color) {
      ov.outer_stroke_color = $("ovOuterStrokeColor")?.value || "#FFFFFF";
    }
    if ($("ovOuterStrokeWidthVal")) $("ovOuterStrokeWidthVal").textContent = String(num);
  });
  bindOvSlider("ovOuterStrokeColor", "調整外層描邊顏色", (ov, v) => {
    ov.outer_stroke_color = v;
  });
  bindOvSlider("ovRotation", "調整額外文字角度", (ov, v) => {
    ov.rotation = Number(v) || 0;
    if ($("ovRotationVal")) $("ovRotationVal").textContent = String(ov.rotation);
  });
  bindOvSlider("ovTextColor", "調整額外文字顏色", (ov, v) => { ov.text_color = v; });
  bindOvSlider("ovBgColor", "調整額外文字底框顏色", (ov, v) => { ov.bg_color = v; });
  bindOvSlider("ovStrokeColor", "調整額外文字描邊顏色", (ov, v) => { ov.stroke_color = v; });

  $("ovAnimation")?.addEventListener("change", () => {
    const ov = getSelectedOverlay();
    if (!ov) return;
    pushUndoSnapshot("切換額外文字進場動畫");
    ov.animation = $("ovAnimation").value || "none";
    renderTextOverlayList();
    scheduleSaveTextOverlays();
    emit("overlay:pulse-extra", { overlayId: ov.id, anim: ov.animation });
  });

  $("ovFont")?.addEventListener("change", () => {
    const ov = getSelectedOverlay();
    if (!ov) return;
    pushUndoSnapshot("更改額外文字字體");
    ov.font_path = $("ovFont").value || null;
    scheduleSaveTextOverlays();
    emit("overlay:update", { immediateExact: true });
  });

  $("ovShadowEnabled")?.addEventListener("change", () => {
    const ov = getSelectedOverlay();
    if (!ov) return;
    pushUndoSnapshot("切換額外文字陰影");
    ov.shadow_enabled = $("ovShadowEnabled").checked;
    scheduleSaveTextOverlays();
    emit("overlay:update", { immediateExact: true });
  });

  document.querySelectorAll("[data-ov-pos]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const ov = getSelectedOverlay();
      if (!ov) return;
      const presets = {
        tl: [0.22, 0.12],
        tc: [0.5, 0.14],
        tr: [0.78, 0.12],
        cc: [0.5, 0.5],
        bl: [0.22, 0.86],
        bc: [0.5, 0.86],
        br: [0.78, 0.86],
      };
      const pair = presets[btn.dataset.ovPos];
      if (!pair) return;
      pushUndoSnapshot("套用額外文字位置預設");
      ov.pos_x = pair[0];
      ov.pos_y = pair[1];
      renderTextOverlayEditor();
      scheduleSaveTextOverlays();
      emit("overlay:update", { immediateExact: true });
    });
  });
}
