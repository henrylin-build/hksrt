/* HKSRT · Per-Project Undo / Redo History Manager (Acyclic via Event Bus) */

import { $, state, toast } from "./state.js";
import { emit } from "./bus.js";

let burnOptionsReader = null;

/** Registered by burnOptions.js so history snapshots stay strictly acyclic. */
export function registerBurnOptionsReader(fn) {
  burnOptionsReader = fn;
}

export function getHistory() {
  const pid = state.activeProjectId;
  if (!pid) return { undo: [], redo: [] };
  if (!state.historyByProject.has(pid)) {
    state.historyByProject.set(pid, { undo: [], redo: [] });
  }
  return state.historyByProject.get(pid);
}

export function createHistorySnapshot() {
  if (!state.activeProject) return null;
  const burnOpts = burnOptionsReader
    ? burnOptionsReader()
    : (state.activeProject.burn_in_options || {});
  return {
    cues: structuredClone(state.activeProject.cues || []),
    text_overlays: structuredClone(state.activeProject.text_overlays || []),
    burn_in_options: structuredClone(burnOpts),
    activeStyle: state.activeStyle,
  };
}

export function updateUndoRedoButtons() {
  const hist = getHistory();
  const undoBtn = $("btnUndo");
  const redoBtn = $("btnRedo");
  if (!undoBtn || !redoBtn) return;
  undoBtn.disabled = hist.undo.length === 0;
  redoBtn.disabled = hist.redo.length === 0;
  const lastUndo = hist.undo[hist.undo.length - 1];
  const lastRedo = hist.redo[hist.redo.length - 1];
  undoBtn.title = lastUndo ? `復原：${lastUndo.label} (⌘Z)` : "復原上一步 (⌘Z)";
  redoBtn.title = lastRedo ? `重做：${lastRedo.label} (⇧⌘Z)` : "重做 (⇧⌘Z)";
}

export function resetEditBursts() {
  state.typingBurstActive = false;
  state.sliderBurstActive = false;
  if (state.typingBurstTimer) {
    clearTimeout(state.typingBurstTimer);
    state.typingBurstTimer = null;
  }
  if (state.sliderBurstTimer) {
    clearTimeout(state.sliderBurstTimer);
    state.sliderBurstTimer = null;
  }
}

export function pushUndoSnapshot(label, explicitSnapshot = null) {
  if (!state.activeProject) return;
  const snap = explicitSnapshot || createHistorySnapshot();
  if (!snap) return;
  const hist = getHistory();
  hist.undo.push({ label, snap });
  if (hist.undo.length > 80) hist.undo.shift();
  hist.redo.length = 0;
  updateUndoRedoButtons();
}

export function recordTypingBurst(label = "編輯字幕內容") {
  if (!state.typingBurstActive) {
    pushUndoSnapshot(label);
    state.typingBurstActive = true;
  }
  if (state.typingBurstTimer) clearTimeout(state.typingBurstTimer);
  state.typingBurstTimer = setTimeout(() => {
    state.typingBurstActive = false;
  }, 800);
}

export function recordSliderBurst(label = "調整字幕樣式", beforeSnapshot = null) {
  if (!state.sliderBurstActive) {
    pushUndoSnapshot(label, beforeSnapshot);
    state.sliderBurstActive = true;
  }
  if (state.sliderBurstTimer) clearTimeout(state.sliderBurstTimer);
  state.sliderBurstTimer = setTimeout(() => {
    state.sliderBurstActive = false;
  }, 600);
}

export function applyHistorySnapshot(snap) {
  if (!state.activeProject || !snap) return;
  resetEditBursts();
  state.activeProject.cues = structuredClone(snap.cues);
  state.activeProject.text_overlays = structuredClone(snap.text_overlays || []);
  state.activeProject.burn_in_options = structuredClone(snap.burn_in_options);
  state.activeStyle = snap.activeStyle || state.activeStyle;
  emit("history:applied", { snap });
}

export function performUndo() {
  const hist = getHistory();
  if (!hist.undo.length || !state.activeProject) return;
  const current = createHistorySnapshot();
  const entry = hist.undo.pop();
  hist.redo.push({ label: entry.label, snap: current });
  applyHistorySnapshot(entry.snap);
  updateUndoRedoButtons();
  toast(`已復原：${entry.label}`, "info", 2000);
}

export function performRedo() {
  const hist = getHistory();
  if (!hist.redo.length || !state.activeProject) return;
  const current = createHistorySnapshot();
  const entry = hist.redo.pop();
  hist.undo.push({ label: entry.label, snap: current });
  applyHistorySnapshot(entry.snap);
  updateUndoRedoButtons();
  toast(`已重做：${entry.label}`, "info", 2000);
}
