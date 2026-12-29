/* HKSRT · Global Keyboard Shortcuts (Undo, Redo, Play/Pause) */

import { $, state } from "./state.js";
import { emit } from "./bus.js";
import { getHistory, performRedo, performUndo } from "./history.js";
import { togglePlayback } from "./player.js";

export function bindGlobalShortcuts() {
  window.addEventListener("keydown", (e) => {
    const inModal =
      !$("glossaryModal").classList.contains("hidden") ||
      !$("settingsModal").classList.contains("hidden") ||
      !$("confirmModal")?.classList.contains("hidden");
    const activeEl = document.activeElement;
    const isNativeTextField =
      activeEl === $("findInput") ||
      activeEl === $("replaceInput") ||
      activeEl === $("simpleRefScript") ||
      activeEl === $("referenceScriptInput") ||
      activeEl === $("presetNameInput") ||
      activeEl === $("translateCustomLang") ||
      Boolean(activeEl?.closest?.(".hl-custom-row"));

    if ((e.metaKey || e.ctrlKey) && !e.altKey && !inModal && !isNativeTextField) {
      const key = e.key.toLowerCase();
      if (key === "z" && !e.shiftKey) {
        if (getHistory().undo.length > 0) {
          e.preventDefault();
          performUndo();
          return;
        }
      } else if ((key === "z" && e.shiftKey) || (key === "y" && e.ctrlKey)) {
        if (getHistory().redo.length > 0) {
          e.preventDefault();
          performRedo();
          return;
        }
      }
    }

    const blocksSpace =
      inModal ||
      e.repeat ||
      e.metaKey ||
      e.ctrlKey ||
      e.altKey ||
      ["INPUT", "TEXTAREA", "SELECT", "BUTTON", "SUMMARY"].includes(activeEl?.tagName) ||
      activeEl?.getAttribute?.("role") === "button";

    if (e.code === "Space" && !blocksSpace) {
      if (state.activeProject) {
        e.preventDefault();
        const isSimple = !$("simpleWorkspace")?.classList.contains("hidden");
        if (isSimple) {
          emit("simple:toggle-playback");
        } else {
          togglePlayback();
        }
      }
    }
  });
}
