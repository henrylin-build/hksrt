/* HKSRT · Resizable Video Preview Frame with localStorage Persistence */

import { $, toast } from "./state.js";
import { emit } from "./bus.js";

const PREVIEW_HEIGHT_STORAGE_KEY = "hksrt_preview_height";
const PREVIEW_MIN_HEIGHT = 150;

export function getPreviewMaxHeight() {
  return Math.max(460, Math.round(window.innerHeight * 0.78));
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
  if (!wrap || !handle) return;

  try {
    const saved = Number(localStorage.getItem(PREVIEW_HEIGHT_STORAGE_KEY));
    if (Number.isFinite(saved) && saved >= PREVIEW_MIN_HEIGHT) {
      applyCustomPreviewHeight(saved);
    }
  } catch (_) {}

  let dragState = null;

  handle.addEventListener("pointerdown", (e) => {
    if (e.button !== 0) return;
    e.preventDefault();
    const startH = wrap.getBoundingClientRect().height;
    dragState = {
      pointerId: e.pointerId,
      startY: e.clientY,
      startH,
      lastH: Math.round(startH),
    };
    handle.setPointerCapture(e.pointerId);
    handle.classList.add("resizing");
    document.body.style.cursor = "row-resize";
    if (badge) {
      badge.textContent = `${Math.round(startH)}px`;
      badge.classList.remove("hidden");
    }
  });

  handle.addEventListener("pointermove", (e) => {
    if (!dragState || e.pointerId !== dragState.pointerId) return;
    e.preventDefault();
    const nextH = applyCustomPreviewHeight(dragState.startH + (e.clientY - dragState.startY));
    if (nextH !== null) {
      dragState.lastH = nextH;
      if (badge) badge.textContent = `${nextH}px`;
      emit("overlay:update");
    }
  });

  const endResize = (e) => {
    if (!dragState || (e.pointerId !== undefined && e.pointerId !== dragState.pointerId)) return;
    const finalH = dragState.lastH;
    dragState = null;
    handle.classList.remove("resizing");
    document.body.style.cursor = "";
    if (badge) badge.classList.add("hidden");
    applyCustomPreviewHeight(finalH, { persist: true });
    emit("overlay:update", { immediateExact: true });
  };

  handle.addEventListener("pointerup", endResize);
  handle.addEventListener("pointercancel", endResize);

  handle.addEventListener("dblclick", () => {
    resetPreviewHeight();
    toast("已重設影片預覽框高度", "info", 2000);
  });

  handle.addEventListener("keydown", (e) => {
    if (e.key === "ArrowUp" || e.key === "ArrowDown") {
      e.preventDefault();
      const curH = wrap.getBoundingClientRect().height;
      const delta = e.key === "ArrowDown" ? 28 : -28;
      applyCustomPreviewHeight(curH + delta, { persist: true });
      emit("overlay:update", { immediateExact: true });
    } else if (e.key === "Enter" || e.key === "0") {
      e.preventDefault();
      resetPreviewHeight();
      toast("已重設影片預覽框高度", "info", 2000);
    }
  });
}
