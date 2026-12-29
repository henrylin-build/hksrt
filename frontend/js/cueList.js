/* HKSRT · Virtualized Cue List Rendering, O(1) Active Highlight & Single-Card Highlight Picker */

import {
  $,
  autoResizeTextarea,
  escapeHtml,
  formatTime,
  parseTimeInput,
  state,
  toast,
} from "./state.js";
import { emit, on } from "./bus.js";
import { getStyleLabel, resolveCueLines } from "./cueUtils.js";
import { pushUndoSnapshot, recordTypingBurst, resetEditBursts } from "./history.js";

const VIRTUAL_CUE_THRESHOLD = 80;
const VIRTUAL_OVERSCAN = 8;
const CARD_GAP_PX = 7;
const EST_SINGLE_CARD_HEIGHT = 96;
const EST_DUAL_CARD_HEIGHT = 138;
const EST_HIGHLIGHT_BAR_HEIGHT = 28;
const EST_HIGHLIGHT_PICKER_HEIGHT = 92;

const openHighlightPickerIds = new Set();

const cueListState = {
  virtualEnabled: false,
  projectId: null,
  style: null,
  trackEl: null,
  topSpacerEl: null,
  itemsEl: null,
  bottomSpacerEl: null,
  heightCache: new Map(), // cueId -> measured card height (px)
  heights: new Float64Array(0),
  offsets: new Float64Array(0),
  totalHeight: 0,
  renderedStart: -1,
  renderedEnd: -1,
  mountedCards: new Map(), // cueId -> HTMLElement
  cueIndexById: new Map(), // cueId -> index in proj.cues
  lastActiveCueId: null,
  scrollRafId: null,
  textareaRafId: null,
  pendingTextareas: new Set(),
  cardResizeObserver: null,
  containerResizeObserver: null,
  lastContainerWidth: 0,
  scrollBound: false,
};

function isDualFieldStyle(style) {
  return (
    style === "bilingual" ||
    style === "spoken_en" ||
    style === "written_en" ||
    style === "source_translated"
  );
}

function estimateCueCardHeight(cue, style) {
  let h = isDualFieldStyle(style) ? EST_DUAL_CARD_HEIGHT : EST_SINGLE_CARD_HEIGHT;
  if (Array.isArray(cue.highlights) && cue.highlights.length > 0) {
    h += EST_HIGHLIGHT_BAR_HEIGHT;
  }
  if (openHighlightPickerIds.has(cue.id)) {
    h += EST_HIGHLIGHT_PICKER_HEIGHT;
  }
  return h;
}

function scheduleTextareaResize(ta) {
  cueListState.pendingTextareas.add(ta);
  if (cueListState.textareaRafId !== null) return;
  const flush = () => {
    cueListState.textareaRafId = null;
    const pending = Array.from(cueListState.pendingTextareas);
    cueListState.pendingTextareas.clear();
    for (const el of pending) {
      if (el.isConnected) autoResizeTextarea(el);
    }
  };
  if (typeof requestAnimationFrame === "function") {
    cueListState.textareaRafId = requestAnimationFrame(flush);
  } else {
    flush();
  }
}

function rebuildVirtualMetrics(cues, style) {
  const n = cues.length;
  cueListState.cueIndexById.clear();
  if (cueListState.heights.length < n) {
    cueListState.heights = new Float64Array(n);
  }
  if (cueListState.offsets.length < n + 1) {
    cueListState.offsets = new Float64Array(n + 1);
  }
  const heights = cueListState.heights;
  const offsets = cueListState.offsets;
  offsets[0] = 0;
  for (let i = 0; i < n; i++) {
    const cue = cues[i];
    cueListState.cueIndexById.set(cue.id, i);
    const h = cueListState.heightCache.get(cue.id) ?? estimateCueCardHeight(cue, style);
    heights[i] = h;
    offsets[i + 1] = offsets[i] + h + CARD_GAP_PX;
  }
  cueListState.totalHeight = n > 0 ? offsets[n] - CARD_GAP_PX : 0;
}

function findCueIndexAtOffset(offsets, n, targetY) {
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

function getTrackTopOffset(container) {
  if (!container || !cueListState.trackEl) return 0;
  return cueListState.trackEl.offsetTop || 0;
}

function getFocusedCueIdInContainer(container) {
  const active = document.activeElement;
  if (!active || !container?.contains(active)) return null;
  const card = active.closest(".cue-card");
  return card?.dataset?.cueId || null;
}

function captureContainerFocus(container) {
  const active = document.activeElement;
  if (!active || !container?.contains(active)) return null;
  const card = active.closest(".cue-card");
  if (!card?.dataset?.cueId) return null;
  const isCustomHl = Boolean(active.closest(".hl-custom-row"));
  const field = active.dataset?.field || "";
  const tagName = active.tagName;
  const canSelect = tagName === "TEXTAREA" || tagName === "INPUT";
  return {
    cueId: card.dataset.cueId,
    tagName,
    field,
    isCustomHl,
    selStart: canSelect ? active.selectionStart : null,
    selEnd: canSelect ? active.selectionEnd : null,
  };
}

function restoreContainerFocus(saved) {
  if (!saved) return;
  const card = cueListState.mountedCards.get(saved.cueId);
  if (!card?.isConnected) return;
  let target = null;
  if (saved.isCustomHl) {
    target = card.querySelector(".hl-custom-row input");
  } else if (saved.field && saved.tagName === "TEXTAREA") {
    target = card.querySelector(`textarea.cue-textarea[data-field="${CSS.escape(saved.field)}"]`);
  } else if (saved.field && saved.tagName === "INPUT") {
    target = card.querySelector(`input.time-input[data-field="${CSS.escape(saved.field)}"]`);
  }
  if (!target) return;
  try {
    target.focus({ preventScroll: true });
    if (typeof saved.selStart === "number" && typeof saved.selEnd === "number") {
      target.setSelectionRange(saved.selStart, saved.selEnd);
    }
  } catch (_) {}
}

function updateVirtualSpacers(n) {
  if (!cueListState.virtualEnabled || !cueListState.topSpacerEl || !cueListState.bottomSpacerEl) return;
  const start = cueListState.renderedStart;
  const end = cueListState.renderedEnd;
  if (n <= 0 || start < 0 || end < start) {
    cueListState.topSpacerEl.style.height = "0px";
    cueListState.bottomSpacerEl.style.height = "0px";
    return;
  }
  const topH = Math.max(0, cueListState.offsets[start]);
  const bottomH = Math.max(0, cueListState.offsets[n] - cueListState.offsets[end + 1]);
  cueListState.topSpacerEl.style.height = `${topH}px`;
  cueListState.bottomSpacerEl.style.height = `${bottomH}px`;

  // Keep any pinned offscreen focused card positioned at its exact vertical offset
  const itemsEl = cueListState.itemsEl;
  if (itemsEl) {
    for (const child of itemsEl.children) {
      if (child.classList.contains("cue-card-pinned")) {
        const idx = cueListState.cueIndexById.get(child.dataset.cueId);
        if (idx !== undefined) {
          child.style.top = `${cueListState.offsets[idx]}px`;
        }
      }
    }
  }
}

function ensureCardResizeObserver() {
  if (cueListState.cardResizeObserver || typeof ResizeObserver === "undefined") {
    return cueListState.cardResizeObserver;
  }
  cueListState.cardResizeObserver = new ResizeObserver((entries) => {
    if (!cueListState.virtualEnabled) return;
    const proj = state.activeProject;
    const cues = proj?.cues;
    const container = $("cueList");
    if (!cues?.length || !container) return;

    const trackTop = getTrackTopOffset(container);
    const relScrollTop = Math.max(0, container.scrollTop - trackTop);
    let anyChanged = false;
    let aboveViewportDelta = 0;

    for (const entry of entries) {
      const card = entry.target;
      if (!card.isConnected) continue;
      const cueId = card.dataset?.cueId;
      if (!cueId) continue;
      const idx = cueListState.cueIndexById.get(cueId);
      if (idx === undefined || idx >= cues.length) continue;

      const measured = Math.round(
        entry.borderBoxSize?.[0]?.blockSize || card.offsetHeight || entry.contentRect.height
      );
      if (!measured || measured < 20) continue;

      const prevH = cueListState.heights[idx];
      if (Math.abs(measured - prevH) > 0.5) {
        cueListState.heightCache.set(cueId, measured);
        if (
          !card.classList.contains("cue-card-pinned") &&
          cueListState.offsets[idx + 1] <= relScrollTop
        ) {
          aboveViewportDelta += measured - prevH;
        }
        anyChanged = true;
      }
    }

    if (anyChanged) {
      rebuildVirtualMetrics(cues, state.activeStyle);
      updateVirtualSpacers(cues.length);
      if (aboveViewportDelta !== 0 && container.scrollTop > 0) {
        container.scrollTop = Math.max(0, container.scrollTop + aboveViewportDelta);
      }
    }
  });
  return cueListState.cardResizeObserver;
}

function teardownVirtualDom() {
  if (cueListState.scrollRafId !== null && typeof cancelAnimationFrame === "function") {
    cancelAnimationFrame(cueListState.scrollRafId);
    cueListState.scrollRafId = null;
  }
  if (cueListState.cardResizeObserver) {
    cueListState.cardResizeObserver.disconnect();
  }
  cueListState.virtualEnabled = false;
  cueListState.trackEl = null;
  cueListState.topSpacerEl = null;
  cueListState.itemsEl = null;
  cueListState.bottomSpacerEl = null;
  cueListState.renderedStart = -1;
  cueListState.renderedEnd = -1;
  cueListState.mountedCards.clear();
  cueListState.cueIndexById.clear();
}

function syncVirtualWindow(scrollTopOverride = null) {
  if (!cueListState.virtualEnabled) return;
  const container = $("cueList");
  const proj = state.activeProject;
  const cues = proj?.cues;
  const itemsEl = cueListState.itemsEl;
  if (!container || !cues?.length || !itemsEl) return;

  const n = cues.length;
  const trackTop = getTrackTopOffset(container);
  const effectiveScrollTop = scrollTopOverride !== null ? scrollTopOverride : container.scrollTop;
  const relTop = Math.max(0, effectiveScrollTop - trackTop);
  const viewportH = container.clientHeight || 600;

  const visStart = findCueIndexAtOffset(cueListState.offsets, n, relTop);
  const visEnd = findCueIndexAtOffset(cueListState.offsets, n, relTop + viewportH);
  const startIdx = Math.max(0, visStart - VIRTUAL_OVERSCAN);
  const endIdx = Math.min(n - 1, visEnd + VIRTUAL_OVERSCAN);

  const focusedCueId = getFocusedCueIdInContainer(container);
  const ro = ensureCardResizeObserver();

  // Pass 1: unmount cards outside [startIdx, endIdx], pinning any focused card in-place without relocating it
  for (const child of Array.from(itemsEl.children)) {
    const cid = child.dataset.cueId;
    const cIdx = cueListState.cueIndexById.get(cid);
    const inWindow = cIdx !== undefined && cIdx >= startIdx && cIdx <= endIdx;
    if (inWindow) {
      child.dataset.cueIndex = String(cIdx);
      if (child.classList.contains("cue-card-pinned")) {
        child.classList.remove("cue-card-pinned");
        child.style.top = "";
      }
    } else if (cid && cid === focusedCueId && cIdx !== undefined) {
      child.dataset.cueIndex = String(cIdx);
      child.classList.add("cue-card-pinned");
      child.style.top = `${cueListState.offsets[cIdx]}px`;
    } else {
      if (ro) ro.unobserve(child);
      if (cid) cueListState.mountedCards.delete(cid);
      child.remove();
    }
  }

  // Pass 2: insert missing cards in strictly ascending cueIndex order without ever moving existing nodes
  let cursor = itemsEl.firstElementChild;
  for (let idx = startIdx; idx <= endIdx; idx++) {
    const cue = cues[idx];
    const existing = cueListState.mountedCards.get(cue.id);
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

    const card = buildCueCardElement(cue, idx, proj);
    cueListState.mountedCards.set(cue.id, card);
    if (cursor) {
      itemsEl.insertBefore(card, cursor);
    } else {
      itemsEl.appendChild(card);
    }
    if (ro) ro.observe(card);
  }

  cueListState.renderedStart = startIdx;
  cueListState.renderedEnd = endIdx;
  updateVirtualSpacers(n);
}

function bindCueListScrollAndResize() {
  const container = $("cueList");
  if (!container || cueListState.scrollBound) return;
  cueListState.scrollBound = true;

  container.addEventListener(
    "scroll",
    () => {
      if (!cueListState.virtualEnabled) return;
      if (cueListState.scrollRafId !== null) return;
      if (typeof requestAnimationFrame === "function") {
        cueListState.scrollRafId = requestAnimationFrame(() => {
          cueListState.scrollRafId = null;
          syncVirtualWindow();
        });
      } else {
        syncVirtualWindow();
      }
    },
    { passive: true }
  );

  if (typeof ResizeObserver !== "undefined") {
    cueListState.containerResizeObserver = new ResizeObserver(() => {
      if (!cueListState.virtualEnabled) return;
      const proj = state.activeProject;
      if (!proj?.cues?.length) return;
      const w = Math.round(container.clientWidth);
      if (w > 0 && cueListState.lastContainerWidth > 0 && Math.abs(w - cueListState.lastContainerWidth) > 8) {
        cueListState.heightCache.clear();
        rebuildVirtualMetrics(proj.cues, state.activeStyle);
      }
      if (w > 0) cueListState.lastContainerWidth = w;
      syncVirtualWindow();
    });
    cueListState.containerResizeObserver.observe(container);
  }
}

export function clearOpenHighlightPickers() {
  for (const cid of openHighlightPickerIds) {
    cueListState.heightCache.delete(cid);
  }
  openHighlightPickerIds.clear();
}

export function populateTranslationLanguages(languages) {
  const sel = $("translateTargetLang");
  if (!sel || !Array.isArray(languages) || !languages.length) return;
  const prev = sel.value || "ja";
  sel.innerHTML = "";
  languages.forEach((lang) => {
    const opt = document.createElement("option");
    opt.value = lang.code;
    opt.textContent = lang.label;
    sel.appendChild(opt);
  });
  const customOpt = document.createElement("option");
  customOpt.value = "custom";
  customOpt.textContent = "自訂語言...";
  sel.appendChild(customOpt);
  if (Array.from(sel.options).some((o) => o.value === prev)) {
    sel.value = prev;
  } else if (Array.from(sel.options).some((o) => o.value === "ja")) {
    sel.value = "ja";
  }
}

export function syncStyleButtons() {
  const proj = state.activeProject;
  const trLang = (proj?.translated_language || "").trim();
  const hasTranslated = Boolean(
    trLang ||
    (proj?.cues || []).some((c) => (c.translated_text || "").trim()) ||
    state.activeStyle === "translated" ||
    state.activeStyle === "source_translated"
  );
  const trBtn = $("segBtnTranslated");
  const stBtn = $("segBtnSourceTranslated");
  if (trBtn) {
    trBtn.classList.toggle("hidden", !hasTranslated);
    trBtn.textContent = trLang || "譯文";
  }
  if (stBtn) {
    stBtn.classList.toggle("hidden", !hasTranslated);
    stBtn.textContent = trLang ? `原文+${trLang}` : "原文+譯文";
  }

  document.querySelectorAll(".seg-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.style === state.activeStyle);
  });

  let exportLabel = getStyleLabel(state.activeStyle, "name");
  if (state.activeStyle === "translated" && trLang) {
    exportLabel = `對譯字幕（${trLang}）`;
  } else if (state.activeStyle === "source_translated" && trLang) {
    exportLabel = `雙語對譯（原文 + ${trLang}）`;
  }
  $("exportStyleLabel").textContent = exportLabel;
  if ($("burnStyle")) {
    const trOpt = $("burnStyle").querySelector('option[value="translated"]');
    const stOpt = $("burnStyle").querySelector('option[value="source_translated"]');
    if (trOpt) trOpt.textContent = trLang ? `純譯文 (${trLang})` : "指定對譯語言（純譯文）";
    if (stOpt) stOpt.textContent = trLang ? `雙語對譯（原文 / ${trLang}）` : "雙語對譯（上原文 / 下譯文）";
    $("burnStyle").value = state.activeStyle;
  }
}

function getPrimaryCueTextForStyle(cue, proj) {
  return resolveCueLines(cue, state.activeStyle, proj?.source_language || "yue").primary;
}

function extractClickableTokens(text) {
  const clean = (text || "").trim();
  if (!clean) return [];
  const out = [];
  const seen = new Set();
  const push = (t) => {
    const s = t.trim().replace(/^[.,!?;:'"()[\]「」『』，。！？、]+|[.,!?;:'"()[\]「」『』，。！？、]+$/g, "");
    if (!s || seen.has(s.toLowerCase())) return;
    seen.add(s.toLowerCase());
    out.push(s);
  };
  const re = /[A-Za-z0-9$€£¥]+(?:['\-_.,%][A-Za-z0-9%]+)*|[\u3400-\u9fff]{1,2}/g;
  for (const m of clean.matchAll(re)) {
    push(m[0]);
  }
  return out;
}

export function updateClearHighlightsButton() {
  const btn = $("btnClearHighlights");
  if (!btn) return;
  const hasAny = (state.activeProject?.cues || []).some((c) => (c.highlights || []).length > 0);
  btn.classList.toggle("hidden", !hasAny);
}

function buildCueCardElement(cue, idx, proj) {
  const cueHighlights = Array.isArray(cue.highlights) ? cue.highlights : [];
  const card = document.createElement("div");
  card.className = `cue-card ${cue.id === state.activeCueId ? "active-cue" : ""}`;
  card.dataset.cueId = cue.id;
  card.dataset.cueIndex = String(idx);

  const top = document.createElement("div");
  top.className = "cue-top";
  top.innerHTML = `
    <span class="cue-index mono" title="點擊跳轉至此句">#${idx + 1}</span>
    <div class="cue-times">
      <button class="icon-btn" data-act="nudge-start-minus" title="開始時間 -0.1s">−</button>
      <input type="text" class="time-input" data-field="start" value="${formatTime(cue.start)}" />
      <button class="icon-btn" data-act="nudge-start-plus" title="開始時間 +0.1s">+</button>
      <span class="muted">→</span>
      <button class="icon-btn" data-act="nudge-end-minus" title="結束時間 -0.1s">−</button>
      <input type="text" class="time-input" data-field="end" value="${formatTime(cue.end)}" />
      <button class="icon-btn" data-act="nudge-end-plus" title="結束時間 +0.1s">+</button>
    </div>
    <div class="cue-actions">
      <button class="icon-btn ${cueHighlights.length ? "hl-active" : ""}" data-act="toggle-hl" title="手動標記或微調此句嘅重點轉色字（亦可在輸入框反白字詞後按此）">🎯${cueHighlights.length ? ` ${cueHighlights.length}` : ""}</button>
      <button class="icon-btn" data-act="split" title="將此句分割為兩句">分割</button>
      ${idx < proj.cues.length - 1 ? `<button class="icon-btn" data-act="merge" title="與下一句合併">合併</button>` : ""}
      <button class="icon-btn danger" data-act="delete" title="刪除此句">✕</button>
    </div>
  `;

  top.querySelector(".cue-index").addEventListener("click", () => {
    emit("player:seek", { time: cue.start });
  });

  top.querySelectorAll(".time-input").forEach((inp) => {
    inp.addEventListener("change", () => {
      pushUndoSnapshot("調整字幕時間");
      const val = parseTimeInput(inp.value, cue[inp.dataset.field]);
      cue[inp.dataset.field] = Number(val.toFixed(3));
      if (cue.end <= cue.start + 0.05) cue.end = Number((cue.start + 0.2).toFixed(3));
      const startInp = top.querySelector('[data-field="start"]');
      const endInp = top.querySelector('[data-field="end"]');
      if (startInp) startInp.value = formatTime(cue.start);
      if (endInp) endInp.value = formatTime(cue.end);
      emit("cues:save");
      emit("waveform:draw");
      emit("overlay:update");
    });
  });

  top.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-act]");
    if (!btn) return;
    const act = btn.dataset.act;
    const curIdx = proj.cues.indexOf(cue);
    if (act === "nudge-start-minus") {
      pushUndoSnapshot("微調字幕時間");
      cue.start = Math.max(0, Number((cue.start - 0.1).toFixed(3)));
      top.querySelector('[data-field="start"]').value = formatTime(cue.start);
      emit("cues:save");
      emit("waveform:draw");
      emit("overlay:update");
    } else if (act === "nudge-start-plus") {
      pushUndoSnapshot("微調字幕時間");
      cue.start = Math.min(cue.end - 0.08, Number((cue.start + 0.1).toFixed(3)));
      top.querySelector('[data-field="start"]').value = formatTime(cue.start);
      emit("cues:save");
      emit("waveform:draw");
      emit("overlay:update");
    } else if (act === "nudge-end-minus") {
      pushUndoSnapshot("微調字幕時間");
      cue.end = Math.max(cue.start + 0.08, Number((cue.end - 0.1).toFixed(3)));
      top.querySelector('[data-field="end"]').value = formatTime(cue.end);
      emit("cues:save");
      emit("waveform:draw");
      emit("overlay:update");
    } else if (act === "nudge-end-plus") {
      pushUndoSnapshot("微調字幕時間");
      cue.end = Number((cue.end + 0.1).toFixed(3));
      top.querySelector('[data-field="end"]').value = formatTime(cue.end);
      emit("cues:save");
      emit("waveform:draw");
      emit("overlay:update");
    } else if (act === "toggle-hl") {
      const activeTa = card.querySelector("textarea.cue-textarea");
      const selected = activeTa && activeTa.selectionEnd > activeTa.selectionStart
        ? activeTa.value.slice(activeTa.selectionStart, activeTa.selectionEnd).trim()
        : "";
      if (selected) {
        toggleCueHighlightTerm(cue, selected);
      } else {
        if (openHighlightPickerIds.has(cue.id)) openHighlightPickerIds.delete(cue.id);
        else openHighlightPickerIds.add(cue.id);
        rerenderCueCard(cue.id);
      }
    } else if (act === "split") {
      if (curIdx < 0) return;
      pushUndoSnapshot("分割字幕");
      emit("cues:split", { idx: curIdx });
    } else if (act === "merge") {
      if (curIdx < 0) return;
      pushUndoSnapshot("合併字幕");
      emit("cues:merge", { idx: curIdx });
    } else if (act === "delete") {
      if (curIdx < 0) return;
      pushUndoSnapshot("刪除字幕");
      openHighlightPickerIds.delete(cue.id);
      cueListState.heightCache.delete(cue.id);
      proj.cues.splice(curIdx, 1);
      renderCueList();
      emit("cues:save");
      emit("waveform:draw");
      emit("overlay:update");
    }
  });

  const fields = document.createElement("div");
  fields.className = "cue-fields";

  const addField = (fieldKey, tagText, tagCls, placeholder) => {
    const row = document.createElement("div");
    row.className = "cue-field-row";
    if (tagText) {
      const tag = document.createElement("span");
      tag.className = `cue-tag ${tagCls}`;
      tag.textContent = tagText;
      row.appendChild(tag);
    }
    const ta = document.createElement("textarea");
    ta.className = "cue-textarea";
    ta.dataset.field = fieldKey;
    ta.rows = 1;
    ta.placeholder = placeholder;
    ta.value = cue[fieldKey] || "";
    ta.addEventListener("focus", () => {
      resetEditBursts();
      if ($("videoPlayer").paused) emit("player:seek", { time: cue.start, autoplay: false });
    });
    ta.addEventListener("blur", () => {
      state.typingBurstActive = false;
    });
    ta.addEventListener("input", () => {
      recordTypingBurst("編輯字幕內容");
      cue[fieldKey] = ta.value;
      autoResizeTextarea(ta);
      emit("cues:save");
      emit("overlay:update");
    });
    row.appendChild(ta);
    fields.appendChild(row);
    scheduleTextareaResize(ta);
  };

  if (state.activeStyle === "spoken") {
    addField("spoken_text", "", "", "輸入香港廣東話口語字幕...");
  } else if (state.activeStyle === "written") {
    addField("written_text", "", "", "輸入港式書面語字幕...");
  } else if (state.activeStyle === "english") {
    addField("english_text", "", "", "Enter English subtitle...");
  } else if (state.activeStyle === "translated") {
    const trLabel = proj.translated_language || "譯文";
    addField("translated_text", trLabel, "cue-tag-translated", `輸入${trLabel}字幕...`);
  } else if (state.activeStyle === "source_translated") {
    const trLabel = proj.translated_language || "譯文";
    if (proj.source_language === "en") {
      addField("english_text", "英文", "cue-tag-english", "English subtitle...");
    } else {
      addField("spoken_text", "原文", "cue-tag-spoken", "原字幕...");
    }
    addField("translated_text", trLabel, "cue-tag-translated", `輸入${trLabel}對譯字幕...`);
  } else if (state.activeStyle === "spoken_en") {
    addField("spoken_text", "口語", "cue-tag-spoken", "廣東話口語（粵文）...");
    addField("english_text", "英文", "cue-tag-english", "English subtitle...");
  } else if (state.activeStyle === "written_en") {
    addField("written_text", "書面", "cue-tag-written", "港式書面語...");
    addField("english_text", "英文", "cue-tag-english", "English subtitle...");
  } else {
    addField("spoken_text", "口語", "cue-tag-spoken", "廣東話口語（粵文）...");
    addField("written_text", "書面", "cue-tag-written", "港式書面語...");
  }

  card.appendChild(top);
  card.appendChild(fields);

  if (cueHighlights.length) {
    const hlBar = document.createElement("div");
    hlBar.className = "cue-highlights-bar";
    cueHighlights.forEach((term) => {
      const chip = document.createElement("span");
      chip.className = "hl-chip";
      chip.innerHTML = `<span>${escapeHtml(term)}</span><button type="button" title="移除重點標記">×</button>`;
      chip.querySelector("button").addEventListener("click", () => toggleCueHighlightTerm(cue, term));
      hlBar.appendChild(chip);
    });
    card.appendChild(hlBar);
  }

  if (openHighlightPickerIds.has(cue.id)) {
    const picker = document.createElement("div");
    picker.className = "hl-token-picker";
    const tokenList = document.createElement("div");
    tokenList.className = "hl-token-list";
    const cueTxt = getPrimaryCueTextForStyle(cue, proj);
    const tokens = extractClickableTokens(cueTxt);
    tokens.forEach((tok) => {
      const isActive = cueHighlights.some((h) => h.toLowerCase() === tok.toLowerCase());
      const b = document.createElement("button");
      b.type = "button";
      b.className = `hl-token-btn ${isActive ? "active" : ""}`;
      b.textContent = tok;
      b.addEventListener("click", () => toggleCueHighlightTerm(cue, tok));
      tokenList.appendChild(b);
    });
    picker.appendChild(tokenList);

    const customRow = document.createElement("div");
    customRow.className = "hl-custom-row";
    customRow.innerHTML = `
      <input type="text" placeholder="自訂詞組（如：Greater China、約會完）按 Enter 加入" />
      <button type="button" class="btn btn-secondary btn-xs">+ 標記</button>
    `;
    const customInp = customRow.querySelector("input");
    const addCustom = () => {
      const val = customInp.value.trim();
      if (!val) return;
      toggleCueHighlightTerm(cue, val);
    };
    customRow.querySelector("button").addEventListener("click", addCustom);
    customInp.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        addCustom();
      }
    });
    picker.appendChild(customRow);
    card.appendChild(picker);
  }

  return card;
}

/** O(1) targeted single-card replacement so toggling highlight chips never rebuilds 500+ cue DOM nodes. */
export function rerenderCueCard(cueId) {
  const proj = state.activeProject;
  const container = $("cueList");
  if (!proj || !container) return;
  const idx = cueListState.cueIndexById.get(cueId) ?? proj.cues.findIndex((c) => c.id === cueId);
  if (idx < 0 || idx >= proj.cues.length) return;

  cueListState.heightCache.delete(cueId);
  const existing =
    cueListState.mountedCards.get(cueId) ||
    container.querySelector(`.cue-card[data-cue-id="${CSS.escape(cueId)}"]`);

  if (!existing) {
    if (cueListState.virtualEnabled) {
      rebuildVirtualMetrics(proj.cues, state.activeStyle);
      updateVirtualSpacers(proj.cues.length);
    } else {
      renderCueList();
    }
    updateClearHighlightsButton();
    return;
  }

  const wasPinned = existing.classList.contains("cue-card-pinned");
  const prevTop = existing.style.top;
  const ro = cueListState.virtualEnabled ? ensureCardResizeObserver() : null;
  if (ro) ro.unobserve(existing);

  const fresh = buildCueCardElement(proj.cues[idx], idx, proj);
  if (wasPinned) {
    fresh.classList.add("cue-card-pinned");
    fresh.style.top = prevTop;
  }
  existing.replaceWith(fresh);
  cueListState.mountedCards.set(cueId, fresh);
  if (ro) ro.observe(fresh);

  if (cueListState.virtualEnabled) {
    const measured = Math.round(fresh.offsetHeight);
    if (measured > 20) cueListState.heightCache.set(cueId, measured);
    rebuildVirtualMetrics(proj.cues, state.activeStyle);
    updateVirtualSpacers(proj.cues.length);
  }
  updateClearHighlightsButton();
}

export function toggleCueHighlightTerm(cue, term) {
  const clean = (term || "").trim();
  if (!clean) return;
  pushUndoSnapshot("調整重點強調詞");
  const list = Array.isArray(cue.highlights) ? [...cue.highlights] : [];
  const idx = list.findIndex((h) => h.toLowerCase() === clean.toLowerCase());
  if (idx >= 0) {
    list.splice(idx, 1);
  } else {
    list.push(clean);
  }
  cue.highlights = list;
  rerenderCueCard(cue.id);
  emit("cues:save");
  emit("overlay:update", { immediateExact: true });
}

/** Scroll `#cueList` to bring cue at `idx` into view, even when outside the currently mounted virtual window. */
export function scrollToCueIndex(
  idx,
  { behavior = "smooth", block = "nearest", onlyIfOutOfView = false } = {}
) {
  const container = $("cueList");
  const cues = state.activeProject?.cues;
  if (!container || !cues?.length || idx < 0 || idx >= cues.length) return;

  if (!cueListState.virtualEnabled) {
    const card = cueListState.mountedCards.get(cues[idx].id);
    if (!card) return;
    if (onlyIfOutOfView) {
      const cRect = container.getBoundingClientRect();
      const cardRect = card.getBoundingClientRect();
      if (cardRect.top >= cRect.top + 4 && cardRect.bottom <= cRect.bottom - 4) return;
    }
    card.scrollIntoView({ behavior, block });
    return;
  }

  const viewH = container.clientHeight || 600;
  const trackTop = getTrackTopOffset(container);
  const itemTop = trackTop + cueListState.offsets[idx];
  const itemH = cueListState.heights[idx] || EST_SINGLE_CARD_HEIGHT;
  const itemBottom = itemTop + itemH;
  const viewTop = container.scrollTop;
  const viewBottom = viewTop + viewH;

  if (onlyIfOutOfView && itemTop >= viewTop + 4 && itemBottom <= viewBottom - 4) {
    return;
  }

  let targetTop = viewTop;
  if (block === "center") {
    targetTop = itemTop - (viewH - itemH) / 2;
  } else if (block === "start") {
    targetTop = itemTop - 8;
  } else if (itemTop < viewTop + 4) {
    targetTop = itemTop - 8;
  } else if (itemBottom > viewBottom - 4) {
    targetTop = itemBottom - viewH + 8;
  }

  const totalScrollH = Math.max(container.scrollHeight || 0, trackTop + cueListState.totalHeight);
  const maxScroll = Math.max(0, totalScrollH - viewH);
  targetTop = Math.max(0, Math.min(maxScroll, targetTop));
  const effectiveBehavior =
    Math.abs(targetTop - viewTop) > Math.max(2400, viewH * 4) ? "auto" : behavior;

  if (typeof container.scrollTo === "function") {
    container.scrollTo({ top: targetTop, behavior: effectiveBehavior });
  } else {
    container.scrollTop = targetTop;
  }
  if (effectiveBehavior === "auto") {
    syncVirtualWindow(targetTop);
  }
}

export function scrollToCueById(cueId, { index = -1, behavior = "smooth", block = "nearest" } = {}) {
  const cues = state.activeProject?.cues;
  if (!cues?.length) return;
  let idx = cueId ? cueListState.cueIndexById.get(cueId) : undefined;
  if (idx === undefined && index >= 0 && index < cues.length) {
    idx = index;
  }
  if (idx === undefined && cueId) {
    idx = cues.findIndex((c) => c.id === cueId);
  }
  if (idx !== undefined && idx >= 0) {
    scrollToCueIndex(idx, { behavior, block, onlyIfOutOfView: false });
  }
}

/** O(1) active-cue highlight sync using `lastActiveCueId` + `mountedCards` Map (no full-DOM scan). */
export function syncActiveCueHighlight({ autoScroll = false } = {}) {
  const nextId = state.activeCueId || null;
  const changed = nextId !== cueListState.lastActiveCueId;
  if (changed) {
    if (cueListState.lastActiveCueId) {
      const prevCard = cueListState.mountedCards.get(cueListState.lastActiveCueId);
      if (prevCard) prevCard.classList.remove("active-cue");
    }
    cueListState.lastActiveCueId = nextId;
    if (nextId) {
      const nextCard = cueListState.mountedCards.get(nextId);
      if (nextCard) nextCard.classList.add("active-cue");
    }
  } else if (nextId) {
    const curCard = cueListState.mountedCards.get(nextId);
    if (curCard && !curCard.classList.contains("active-cue")) {
      curCard.classList.add("active-cue");
    }
  }

  if (autoScroll && changed && nextId) {
    const container = $("cueList");
    if (container?.contains(document.activeElement)) return;
    const idx = cueListState.cueIndexById.get(nextId);
    if (idx !== undefined) {
      scrollToCueIndex(idx, { behavior: "smooth", block: "nearest", onlyIfOutOfView: true });
    }
  }
}

export function renderCueList() {
  const container = $("cueList");
  const proj = state.activeProject;
  updateClearHighlightsButton();
  if (!container) return;

  if (!proj) {
    teardownVirtualDom();
    cueListState.projectId = null;
    cueListState.style = null;
    cueListState.heightCache.clear();
    cueListState.lastActiveCueId = null;
    container.innerHTML = `<div class="empty-hint">選擇或上傳影片後，字幕會顯示喺呢度。</div>`;
    return;
  }

  if (!proj.cues.length) {
    teardownVirtualDom();
    cueListState.projectId = proj.id;
    cueListState.style = state.activeStyle;
    cueListState.heightCache.clear();
    cueListState.lastActiveCueId = null;
    const isBusy = ["queued", "extracting", "transcribing", "postprocessing", "proofreading", "converting"].includes(proj.status);
    const langLabel = proj.source_language === "en" ? "英文" : "香港廣東話";
    if (isBusy) {
      container.innerHTML = `<div class="empty-hint">正喺本機辨識及校對${langLabel}字幕，請稍候...</div>`;
    } else {
      container.innerHTML = `
        <div class="empty-hint empty-cue-cta">
          <div class="empty-cue-title">影片已上傳，尚未開始語音辨識</div>
          <div class="muted">可先喺左側選好「原聲語言／模型／風格」或貼上「📄 參考原稿」，準備好就按下方按鈕開始辨識；亦可直接「⬆ 匯入 SRT/VTT」或按「+ 新增」。</div>
          <button type="button" class="btn btn-primary btn-sm" data-act="start-transcribe">✨ 開始辨識字幕</button>
        </div>
      `;
      container.querySelector('[data-act="start-transcribe"]')?.addEventListener("click", () => {
        emit("project:transcribe");
      });
    }
    return;
  }

  const sameProject = cueListState.projectId === proj.id;
  const sameStyle = cueListState.style === state.activeStyle;
  const savedScrollTop = sameProject ? container.scrollTop : 0;
  const savedFocus = sameProject && sameStyle ? captureContainerFocus(container) : null;

  if (!sameProject || !sameStyle) {
    cueListState.heightCache.clear();
  }
  cueListState.projectId = proj.id;
  cueListState.style = state.activeStyle;

  teardownVirtualDom();
  container.innerHTML = "";

  const trackMeta = {
    spoken_text: { label: "粵語口語", style: "spoken" },
    written_text: { label: "港式書面語", style: "written" },
    english_text: { label: "英文字幕", style: "english" },
    translated_text: { label: proj.translated_language || "譯文", style: "translated" },
  };
  const visibleFields = (() => {
    if (state.activeStyle === "spoken") return ["spoken_text"];
    if (state.activeStyle === "written") return ["written_text"];
    if (state.activeStyle === "english") return ["english_text"];
    if (state.activeStyle === "translated") return ["translated_text"];
    if (state.activeStyle === "source_translated") {
      return [proj.source_language === "en" ? "english_text" : "spoken_text", "translated_text"];
    }
    if (state.activeStyle === "spoken_en") return ["spoken_text", "english_text"];
    if (state.activeStyle === "written_en") return ["written_text", "english_text"];
    return ["spoken_text", "written_text"];
  })();
  const fieldHasContent = (f) => proj.cues.some((c) => (c[f] || "").trim().length > 0);
  const emptyVisibleField = visibleFields.find((f) => !fieldHasContent(f));
  if (emptyVisibleField) {
    const donorOrder = ["english_text", "spoken_text", "written_text", "translated_text"].filter(
      (f) => f !== emptyVisibleField
    );
    const donorField = donorOrder.find((f) => fieldHasContent(f));
    if (donorField) {
      const emptyInfo = trackMeta[emptyVisibleField];
      const donorInfo = trackMeta[donorField];
      let directDirection = null;
      let directBtnLabel = "";
      if (emptyVisibleField === "english_text" && (donorField === "spoken_text" || donorField === "written_text")) {
        directDirection = "to_english";
        directBtnLabel = `🌐 直接將「${donorInfo.label}」翻譯成英文（免重新辨識）`;
      } else if (emptyVisibleField === "written_text" && donorField === "spoken_text") {
        directDirection = "spoken_to_written";
        directBtnLabel = "✨ 直接由現有口語轉書面語（免重新辨識）";
      } else if (emptyVisibleField === "written_text" && donorField === "english_text") {
        directDirection = "english_to_written";
        directBtnLabel = "🌐 直接將「英文字幕」翻譯成港式書面語";
      } else if (emptyVisibleField === "spoken_text" && donorField === "english_text") {
        directDirection = "english_to_spoken";
        directBtnLabel = "🌐 直接將「英文字幕」翻譯成粵語口語";
      } else if (emptyVisibleField === "spoken_text" && donorField === "written_text") {
        directDirection = "written_to_spoken";
        directBtnLabel = "✨ 直接由現有書面語轉口語";
      }

      const hintBar = document.createElement("div");
      hintBar.className = "track-hint-banner";
      hintBar.innerHTML = `
        <div class="track-hint-text">
          💡「<strong>${escapeHtml(emptyInfo.label)}</strong>」軌道暫時空白 — 你已修改嘅字幕仍安全保存喺「<strong>${escapeHtml(donorInfo.label)}</strong>」軌道，無須重新辨識影片。
        </div>
        <div class="track-hint-actions">
          ${directDirection ? `<button type="button" class="btn btn-primary btn-xs" data-act="direct-convert">${escapeHtml(directBtnLabel)}</button>` : ""}
          <button type="button" class="btn btn-secondary btn-xs" data-act="copy-donor">複製「${escapeHtml(donorInfo.label)}」到此軌道</button>
          <button type="button" class="btn btn-ghost btn-xs" data-act="jump-donor">切回「${escapeHtml(donorInfo.label)}」</button>
        </div>
      `;
      if (directDirection) {
        hintBar.querySelector('[data-act="direct-convert"]').addEventListener("click", () => {
          emit("cues:convert", { direction: directDirection });
        });
      }
      hintBar.querySelector('[data-act="copy-donor"]').addEventListener("click", () => {
        pushUndoSnapshot(`複製${donorInfo.label}至${emptyInfo.label}`);
        proj.cues.forEach((c) => {
          if (!(c[emptyVisibleField] || "").trim() && (c[donorField] || "").trim()) {
            c[emptyVisibleField] = c[donorField];
          }
        });
        renderCueList();
        emit("cues:save");
        emit("overlay:update", { immediateExact: true });
        toast(`已將「${donorInfo.label}」複製到「${emptyInfo.label}」軌道（原軌道保持不變）`, "ok", 4000);
      });
      hintBar.querySelector('[data-act="jump-donor"]').addEventListener("click", () => {
        state.activeStyle = donorInfo.style;
        emit("style:sync-font", { style: state.activeStyle });
        syncStyleButtons();
        renderCueList();
        emit("overlay:update", { immediateExact: true });
      });
      container.appendChild(hintBar);
    }
  }

  const useVirtual = proj.cues.length > VIRTUAL_CUE_THRESHOLD;
  if (useVirtual) {
    bindCueListScrollAndResize();
    cueListState.virtualEnabled = true;
    cueListState.lastContainerWidth = Math.round(container.clientWidth) || cueListState.lastContainerWidth;

    const trackEl = document.createElement("div");
    trackEl.className = "cue-virtual-track";
    const topSpacerEl = document.createElement("div");
    topSpacerEl.className = "cue-virtual-spacer";
    topSpacerEl.setAttribute("aria-hidden", "true");
    const itemsEl = document.createElement("div");
    itemsEl.className = "cue-virtual-items";
    const bottomSpacerEl = document.createElement("div");
    bottomSpacerEl.className = "cue-virtual-spacer";
    bottomSpacerEl.setAttribute("aria-hidden", "true");

    trackEl.appendChild(topSpacerEl);
    trackEl.appendChild(itemsEl);
    trackEl.appendChild(bottomSpacerEl);
    container.appendChild(trackEl);

    cueListState.trackEl = trackEl;
    cueListState.topSpacerEl = topSpacerEl;
    cueListState.itemsEl = itemsEl;
    cueListState.bottomSpacerEl = bottomSpacerEl;

    rebuildVirtualMetrics(proj.cues, state.activeStyle);
    if (cueListState.heightCache.size > proj.cues.length + 64) {
      for (const cid of cueListState.heightCache.keys()) {
        if (!cueListState.cueIndexById.has(cid)) cueListState.heightCache.delete(cid);
      }
    }
    // Prime full track height before restoring scrollTop so browser clamps accurately
    bottomSpacerEl.style.height = `${cueListState.totalHeight}px`;
    const clampedTop = Math.max(0, Math.min(cueListState.totalHeight, savedScrollTop));
    container.scrollTop = clampedTop;
    syncVirtualWindow(clampedTop);
  } else {
    const frag = document.createDocumentFragment();
    proj.cues.forEach((cue, idx) => {
      cueListState.cueIndexById.set(cue.id, idx);
      const card = buildCueCardElement(cue, idx, proj);
      cueListState.mountedCards.set(cue.id, card);
      frag.appendChild(card);
    });
    container.appendChild(frag);
    if (sameProject && savedScrollTop > 0) {
      container.scrollTop = savedScrollTop;
    }
  }

  cueListState.lastActiveCueId = state.activeCueId || null;
  if (savedFocus) {
    restoreContainerFocus(savedFocus);
  }
}

export function bindCueListEvents() {
  bindCueListScrollAndResize();

  on("history:applied", () => {
    syncStyleButtons();
    renderCueList();
  });
  on("cues:render", renderCueList);
  on("style:sync-buttons", syncStyleButtons);
  on("overlay:update", () => {
    const video = $("videoPlayer");
    syncActiveCueHighlight({ autoScroll: Boolean(video && !video.paused) });
  });
  on("cue:active-changed", ({ autoScroll = false } = {}) => {
    syncActiveCueHighlight({ autoScroll });
  });
  on("player:seek", () => {
    syncActiveCueHighlight({ autoScroll: false });
  });
  on("cue:scroll-to", ({ cueId, index = -1, behavior = "smooth", block = "nearest" } = {}) => {
    scrollToCueById(cueId, { index, behavior, block });
  });

  const video = $("videoPlayer");
  if (video) {
    video.addEventListener("timeupdate", () => {
      syncActiveCueHighlight({ autoScroll: !video.paused });
    });
    video.addEventListener("seeked", () => {
      syncActiveCueHighlight({ autoScroll: false });
    });
  }

  document.querySelectorAll(".seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.activeStyle = btn.dataset.style;
      emit("style:sync-font", { style: state.activeStyle, save: true });
      syncStyleButtons();
      renderCueList();
      emit("overlay:update", { immediateExact: true });
      if (state.activeProject) emit("cues:save");
    });
  });
}
