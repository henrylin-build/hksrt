/* HKSRT · Resizable Video Preview Frame with localStorage Persistence */

import { $, toast } from "./state.js";
import { emit } from "./bus.js";

const PREVIEW_HEIGHT_STORAGE_KEY = "hksrt_preview_height";
const PREVIEW_MIN_HEIGHT = 150;

export function getPreviewMaxHeight() {
  return Math.max(460, Math.round(window.innerHeight * 0.78));
}

export function createPreviewResizer({
  wrapEl,
  handleEl,
  badgeEl = null,
  storageKey,
  minHeight = PREVIEW_MIN_HEIGHT,
  maxHeightFn = getPreviewMaxHeight,
  onResize = null,
  onCommit = null,
  onReset = null,
} = {}) {
  if (!wrapEl || !handleEl) return null;

  const applyHeight = (px, { persist = false } = {}) => {
    const clamped = Math.round(Math.max(minHeight, Math.min(maxHeightFn(), px)));
    wrapEl.classList.add("custom-height");
    wrapEl.style.height = `${clamped}px`;
    if (persist && storageKey) {
      try {
        localStorage.setItem(storageKey, String(clamped));
      } catch (_) {}
    }
    if (onResize) onResize(clamped);
    return clamped;
  };

  const resetHeight = () => {
    wrapEl.classList.remove("custom-height");
    wrapEl.style.height = "";
    if (storageKey) {
      try {
        localStorage.removeItem(storageKey);
      } catch (_) {}
    }
    if (onReset) onReset();
  };

  if (storageKey) {
    try {
      const saved = Number(localStorage.getItem(storageKey));
      if (Number.isFinite(saved) && saved >= minHeight) {
        applyHeight(saved);
      }
    } catch (_) {}
  }

  let dragState = null;

  handleEl.addEventListener("pointerdown", (e) => {
    if (e.button !== 0) return;
    e.preventDefault();
    try {
      handleEl.focus({ preventScroll: true });
    } catch (_) {}
    const startH = wrapEl.getBoundingClientRect().height;
    dragState = {
      pointerId: e.pointerId,
      startY: e.clientY,
      startH,
      lastH: Math.round(startH),
      moved: false,
    };
    handleEl.setPointerCapture(e.pointerId);
    handleEl.classList.add("resizing");
    document.body.style.cursor = "row-resize";
    if (badgeEl) {
      badgeEl.textContent = `${Math.round(startH)}px`;
      badgeEl.classList.remove("hidden");
    }
  });

  handleEl.addEventListener("pointermove", (e) => {
    if (!dragState || e.pointerId !== dragState.pointerId) return;
    e.preventDefault();
    if (!dragState.moved && Math.abs(e.clientY - dragState.startY) < 2) return;
    dragState.moved = true;
    const nextH = applyHeight(dragState.startH + (e.clientY - dragState.startY));
    dragState.lastH = nextH;
    if (badgeEl) badgeEl.textContent = `${nextH}px`;
  });

  const endResize = (e) => {
    if (!dragState || (e.pointerId !== undefined && e.pointerId !== dragState.pointerId)) return;
    const { lastH: finalH, moved } = dragState;
    dragState = null;
    handleEl.classList.remove("resizing");
    document.body.style.cursor = "";
    if (badgeEl) badgeEl.classList.add("hidden");
    if (moved) {
      applyHeight(finalH, { persist: true });
      if (onCommit) onCommit(finalH);
    }
  };

  handleEl.addEventListener("pointerup", endResize);
  handleEl.addEventListener("pointercancel", endResize);

  handleEl.addEventListener("dblclick", () => {
    resetHeight();
    toast("已重設影片預覽框高度", "info", 2000);
  });

  handleEl.addEventListener("keydown", (e) => {
    if (e.key === "ArrowUp" || e.key === "ArrowDown") {
      e.preventDefault();
      const curH = wrapEl.getBoundingClientRect().height;
      const delta = e.key === "ArrowDown" ? 28 : -28;
      const nextH = applyHeight(curH + delta, { persist: true });
      if (onCommit) onCommit(nextH);
    } else if (e.key === "Enter" || e.key === "0") {
      e.preventDefault();
      resetHeight();
      toast("已重設影片預覽框高度", "info", 2000);
    }
  });

  return { applyHeight, resetHeight };
}

export function applyCustomPreviewHeight(px, { persist = false } = {}) {
  const wrap = $("playerWrap") || document.querySelector(".player-wrap");
  if (!wrap) return null;
  const clamped = Math.round(Math.max(PREVIEW_MIN_HEIGHT, Math.min(getPreviewMaxHeight(), px)));
  wrap.classList.add("custom-height");
  wrap.style.height = `${clamped}px`;
  if (persist) {
    try {
      localStorage.setItem(PREVIEW_HEIGHT_STORAGE_KEY, String(clamped));
    } catch (_) {}
  }
  emit("stage:layout");
  return clamped;
}

export function resetPreviewHeight() {
  const wrap = $("playerWrap") || document.querySelector(".player-wrap");
  if (!wrap) return;
  wrap.classList.remove("custom-height");
  wrap.style.height = "";
  try {
    localStorage.removeItem(PREVIEW_HEIGHT_STORAGE_KEY);
  } catch (_) {}
  emit("stage:layout");
  emit("overlay:update", { immediateExact: true });
}

export function initPreviewResizer() {
  const wrap = $("playerWrap") || document.querySelector(".player-wrap");
  const handle = $("playerResizeHandle");
  const badge = $("playerResizeBadge");
  createPreviewResizer({
    wrapEl: wrap,
    handleEl: handle,
    badgeEl: badge,
    storageKey: PREVIEW_HEIGHT_STORAGE_KEY,
    minHeight: PREVIEW_MIN_HEIGHT,
    maxHeightFn: getPreviewMaxHeight,
    onResize: () => {
      emit("stage:layout");
      emit("overlay:update");
    },
    onCommit: () => {
      emit("overlay:update", { immediateExact: true });
    },
    onReset: () => {
      emit("stage:layout");
      emit("overlay:update", { immediateExact: true });
    },
  });
}
