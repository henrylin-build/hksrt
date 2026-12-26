/* HKSRT · Subtitle Style Presets Chips & CRUD */

import { $, api, state, toast } from "./state.js";
import { emit, on } from "./bus.js";
import { createHistorySnapshot, pushUndoSnapshot } from "./history.js";
import {
  getBurnOptionsFromUI,
  getFontMeta,
  loadBurnOptionsIntoUI,
  scheduleSaveBurnOptions,
} from "./burnOptions.js";

export async function loadStylePresets() {
  try {
    state.stylePresets = await api("/api/style-presets");
  } catch {
    state.stylePresets = [];
  }
  renderStylePresets();
}

export function projectHasStyleContent(proj, style) {
  const cues = proj?.cues || [];
  if (!cues.length) return true;
  if (style === "spoken") return cues.some((c) => (c.spoken_text || "").trim());
  if (style === "written") return cues.some((c) => (c.written_text || "").trim());
  if (style === "english") return cues.some((c) => (c.english_text || "").trim());
  if (style === "bilingual") {
    return cues.some((c) => (c.spoken_text || "").trim() || (c.written_text || "").trim());
  }
  if (style === "spoken_en") {
    return cues.some((c) => (c.spoken_text || "").trim() && (c.english_text || "").trim());
  }
  if (style === "written_en") {
    return cues.some((c) => (c.written_text || "").trim() && (c.english_text || "").trim());
  }
  if (style === "translated" || style === "source_translated") {
    return cues.some((c) => (c.translated_text || "").trim());
  }
  return true;
}

export function isPresetMatchingUI(preset) {
  if (!preset?.options || !$("burnFontSize")) return false;
  const cur = getBurnOptionsFromUI();
  const p = preset.options;
  const pBg = p.bg_enabled === false ? 0 : (p.bg_opacity ?? 0.58);
  const cBg = cur.bg_enabled === false ? 0 : (cur.bg_opacity ?? 0.58);
  return (
    Math.abs((cur.font_size || 56) - (p.font_size || 56)) <= 1 &&
    (cur.text_color || "").toLowerCase() === (p.text_color || "").toLowerCase() &&
    (cur.stroke_color || "").toLowerCase() === (p.stroke_color || "").toLowerCase() &&
    Number(cur.stroke_width) === Number(p.stroke_width) &&
    Math.abs(cBg - pBg) < 0.03 &&
    (cur.karaoke_mode || "off") === (p.karaoke_mode || "off") &&
    (cur.subtitle_animation || "none") === (p.subtitle_animation || "none") &&
    Math.abs((cur.emphasis_scale ?? 1.0) - (p.emphasis_scale ?? 1.0)) < 0.02 &&
    Math.abs((cur.pos_x ?? 0.5) - (p.pos_x ?? 0.5)) < 0.02 &&
    Math.abs((cur.pos_y ?? 0.86) - (p.pos_y ?? 0.86)) < 0.02 &&
    Math.abs((cur.max_width_ratio ?? 0.88) - (p.max_width_ratio ?? 0.88)) < 0.02 &&
    (!p.font_path || cur.font_path === p.font_path)
  );
}

export function renderStylePresets() {
  const container = $("stylePresetChips");
  if (!container) return;
  container.innerHTML = "";
  (state.stylePresets || []).forEach((preset) => {
    const opt = preset.options || {};
    const chip = document.createElement("div");
    chip.className = `preset-chip ${isPresetMatchingUI(preset) ? "active" : ""}`;
    chip.setAttribute("role", "button");
    chip.setAttribute("tabindex", "0");
    const fontMeta = getFontMeta(opt.font_path);
    const fontLabel = fontMeta ? fontMeta.name.split(" (")[0] : "預設字體";
    const bgPct = Math.round(((opt.bg_enabled === false ? 0 : opt.bg_opacity) ?? 0.58) * 100);
    const posYPct = Math.round((opt.pos_y ?? 0.86) * 100);
    chip.title = `${preset.name} · ${fontLabel} · ${opt.font_size || 56}px · 底框 ${bgPct}% · 位置 Y ${posYPct}%`;

    const swatch = document.createElement("span");
    swatch.className = "preset-swatch";
    swatch.style.background = opt.text_color || "#FFFFFF";
    chip.appendChild(swatch);

    const textSpan = document.createElement("span");
    textSpan.textContent = preset.name;
    chip.appendChild(textSpan);

    if (!preset.builtin) {
      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "preset-chip-del";
      delBtn.title = `刪除預設「${preset.name}」`;
      delBtn.textContent = "×";
      delBtn.addEventListener("click", async (e) => {
        e.stopPropagation();
        await deleteStylePresetById(preset);
      });
      chip.appendChild(delBtn);
    }

    const onSelect = () => applyStylePreset(preset);
    chip.addEventListener("click", onSelect);
    chip.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        onSelect();
      }
    });
    container.appendChild(chip);
  });
}

export function applyStylePreset(preset) {
  if (!preset?.options) return;
  const beforeSnap = state.activeProject ? createHistorySnapshot() : null;
  const opts = structuredClone(preset.options);

  let styleChanged = false;
  if (opts.style && state.activeProject && projectHasStyleContent(state.activeProject, opts.style)) {
    if (state.activeStyle !== opts.style) {
      state.activeStyle = opts.style;
      styleChanged = true;
    }
  } else {
    opts.style = state.activeStyle;
  }

  loadBurnOptionsIntoUI(opts, state.activeStyle);
  emit("style:sync-buttons");
  if (state.activeProject) {
    pushUndoSnapshot(`套用樣式預設：${preset.name}`, beforeSnap);
    if (styleChanged) {
      emit("cues:render");
      emit("cues:save");
    }
    scheduleSaveBurnOptions();
    emit("overlay:update", { immediateExact: true });
  }
  renderStylePresets();
  toast(`已套用樣式預設「${preset.name}」（可按 ⌘Z 復原）`, "ok");
}

export async function saveCurrentAsStylePreset() {
  const input = $("presetNameInput");
  const name = (input?.value || "").trim();
  if (!name) {
    toast("請先輸入樣式預設名稱", "err");
    input?.focus();
    return;
  }
  const options = getBurnOptionsFromUI();
  try {
    const res = await api("/api/style-presets", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name, options }),
    });
    state.stylePresets = res.presets || state.stylePresets;
    renderStylePresets();
    $("savePresetForm").classList.add("hidden");
    input.value = "";
    toast(`已儲存樣式預設「${res.preset?.name || name}」`, "ok");
  } catch (e) {
    toast(`儲存樣式預設失敗：${e.message}`, "err");
  }
}

export async function deleteStylePresetById(preset) {
  try {
    const res = await api(`/api/style-presets/${encodeURIComponent(preset.id)}`, {
      method: "DELETE",
    });
    state.stylePresets = res.presets || [];
    renderStylePresets();
    toast(`已刪除樣式預設「${preset.name}」`, "ok");
  } catch (e) {
    toast(`刪除失敗：${e.message}`, "err");
  }
}

export function bindStylePresetEvents() {
  on("presets:render", renderStylePresets);

  $("btnToggleSavePreset").addEventListener("click", () => {
    const form = $("savePresetForm");
    const willShow = form.classList.contains("hidden");
    form.classList.toggle("hidden");
    if (willShow) {
      const matched = (state.stylePresets || []).find((p) => isPresetMatchingUI(p));
      $("presetNameInput").value = matched && !matched.builtin ? matched.name : "";
      $("presetNameInput").focus();
    }
  });
  $("btnCancelSavePreset").addEventListener("click", () => {
    $("savePresetForm").classList.add("hidden");
  });
  $("btnConfirmSavePreset").addEventListener("click", saveCurrentAsStylePreset);
  $("presetNameInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      saveCurrentAsStylePreset();
    } else if (e.key === "Escape") {
      $("savePresetForm").classList.add("hidden");
    }
  });
}
