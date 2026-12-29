/* HKSRT · Cue Mutations (Split, Merge, Add, Save), SRT/VTT Import & AI Triggers */

import {
  $,
  STYLE_NAMES,
  api,
  confirmDialog,
  formatDurationShort,
  formatFps,
  hideBanner,
  showBanner,
  state,
  toast,
} from "./state.js";
import { emit, on } from "./bus.js";
import {
  createHistorySnapshot,
  performRedo,
  performUndo,
  pushUndoSnapshot,
} from "./history.js";
import { scheduleSaveBurnOptions, syncFontForStyle } from "./burnOptions.js";
import { clearOpenHighlightPickers, renderCueList, syncStyleButtons } from "./cueList.js";
import { flushSaveTextOverlays } from "./overlays.js";

const ACTIVE_TRANSCRIBE_STATUSES = new Set([
  "queued",
  "extracting",
  "transcribing",
  "postprocessing",
  "proofreading",
  "converting",
]);

export function splitCueAt(idx) {
  const cues = state.activeProject.cues;
  const cur = cues[idx];
  const vidT = $("videoPlayer").currentTime || 0;
  const mid = (vidT > cur.start + 0.15 && vidT < cur.end - 0.15)
    ? Number(vidT.toFixed(3))
    : Number(((cur.start + cur.end) / 2).toFixed(3));

  const splitText = (txt) => {
    const t = (txt || "").trim();
    if (t.length <= 1) return [t, ""];
    const half = Math.floor(t.length / 2);
    return [t.slice(0, half).trim(), t.slice(half).trim()];
  };

  const splitEnglish = (txt) => {
    const words = (txt || "").trim().split(/\s+/).filter(Boolean);
    if (words.length <= 1) return [(txt || "").trim(), ""];
    const half = Math.ceil(words.length / 2);
    return [words.slice(0, half).join(" "), words.slice(half).join(" ")];
  };

  const [s1, s2] = splitText(cur.spoken_text);
  const [w1, w2] = splitText(cur.written_text);
  const [e1, e2] = splitEnglish(cur.english_text);
  const [t1, t2] = splitText(cur.translated_text);
  const origWords = Array.isArray(cur.words) ? cur.words : [];
  const words1 = origWords.filter((wt) => Number(wt.start) < mid);
  const words2 = origWords.filter((wt) => Number(wt.start) >= mid);
  const origHl = Array.isArray(cur.highlights) ? cur.highlights : [];
  const blob1 = `${s1} ${w1} ${e1} ${t1}`.toLowerCase();
  const blob2 = `${s2} ${w2} ${e2} ${t2}`.toLowerCase();
  const hl1 = origHl.filter((h) => blob1.includes(String(h).toLowerCase()));
  const hl2 = origHl.filter((h) => blob2.includes(String(h).toLowerCase()));
  const nextCue = {
    id: `cue_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 6)}`,
    start: mid,
    end: cur.end,
    spoken_text: s2,
    written_text: w2,
    english_text: e2,
    translated_text: t2,
    raw_text: "",
    highlights: hl2,
    words: words2,
  };
  cur.end = mid;
  cur.spoken_text = s1;
  cur.written_text = w1;
  cur.english_text = e1;
  cur.translated_text = t1;
  cur.highlights = hl1;
  cur.words = words1;
  cues.splice(idx + 1, 0, nextCue);
  renderCueList();
  scheduleSaveCues();
  emit("waveform:draw");
  emit("overlay:update", { immediateExact: true });
}

export function mergeCueWithNext(idx) {
  const cues = state.activeProject.cues;
  if (idx >= cues.length - 1) return;
  const a = cues[idx];
  const b = cues[idx + 1];
  a.end = Math.max(a.end, b.end);
  a.spoken_text = [a.spoken_text, b.spoken_text].filter(Boolean).join(" ").trim();
  a.written_text = [a.written_text, b.written_text].filter(Boolean).join(" ").trim();
  a.english_text = [a.english_text, b.english_text].filter(Boolean).join(" ").trim();
  a.translated_text = [a.translated_text, b.translated_text].filter(Boolean).join(" ").trim();
  const seenHl = new Set();
  a.highlights = [...(a.highlights || []), ...(b.highlights || [])].filter((h) => {
    const k = String(h || "").trim().toLowerCase();
    if (!k || seenHl.has(k)) return false;
    seenHl.add(k);
    return true;
  });
  a.words = [...(a.words || []), ...(b.words || [])];
  cues.splice(idx + 1, 1);
  renderCueList();
  scheduleSaveCues();
  emit("waveform:draw");
  emit("overlay:update", { immediateExact: true });
}

export function addCueAtCurrentTime() {
  if (!state.activeProject) return;
  pushUndoSnapshot("新增字幕");
  const t = Number(($("videoPlayer").currentTime || 0).toFixed(3));
  const cue = {
    id: `cue_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 6)}`,
    start: t,
    end: Number((t + 2.0).toFixed(3)),
    spoken_text: "",
    written_text: "",
    english_text: "",
    translated_text: "",
    raw_text: "",
    highlights: [],
    words: [],
  };
  state.activeProject.cues.push(cue);
  state.activeProject.cues.sort((a, b) => a.start - b.start);
  renderCueList();
  emit("cue:scroll-to", { cueId: cue.id, behavior: "smooth", block: "center" });
  scheduleSaveCues();
  emit("waveform:draw");
  emit("overlay:update");
}

function setSaveBadges(text, cls) {
  const badge = $("saveState");
  if (badge) {
    badge.textContent = text;
    badge.className = cls;
  }
  const simpleBadge = $("simpleSaveHint");
  if (simpleBadge) {
    simpleBadge.textContent = text;
    simpleBadge.className = cls;
  }
}

export function clearSaveBadges() {
  setSaveBadges("", "save-state");
}

export function scheduleSaveCues() {
  state.isDirty = true;
  setSaveBadges("儲存中...", "save-state saving");
  if (state.saveTimer) clearTimeout(state.saveTimer);
  state.saveTimer = setTimeout(flushSaveCues, 600);
}

export async function flushSaveCues() {
  if (!state.activeProject) return;
  if (state.saveTimer) {
    clearTimeout(state.saveTimer);
    state.saveTimer = null;
  }
  const projectId = state.activeProject.id;
  const cuesPayload = state.activeProject.cues;
  const activeStyle = state.activeStyle;
  try {
    await api(`/api/projects/${projectId}/cues`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        cues: cuesPayload,
        active_style: activeStyle,
      }),
    });
    if (state.activeProjectId === projectId) {
      state.isDirty = false;
      setSaveBadges("已自動儲存", "save-state saved");
    }
  } catch (e) {
    if (state.activeProjectId === projectId) {
      setSaveBadges("儲存失敗", "save-state");
    }
    toast(`儲存失敗：${e.message}`, "err");
  }
}

export async function importSubtitlesFile(file) {
  if (!state.activeProject) {
    toast("請先選擇或匯入一個影片／音訊項目", "err");
    return;
  }
  if (ACTIVE_TRANSCRIBE_STATUSES.has(state.activeProject.status)) {
    toast("項目正在進行語音辨識，請等候完成或取消後再匯入字幕檔", "err", 4500);
    return;
  }
  if (!file) return;
  const name = file.name || "";
  if (!/\.(srt|vtt)$/i.test(name)) {
    toast("請選擇 .srt 或 .vtt 字幕檔案", "err");
    return;
  }

  // Cancel any pending debounced cue save so pre-import cues cannot overwrite the imported file
  if (state.saveTimer) {
    clearTimeout(state.saveTimer);
    state.saveTimer = null;
  }
  await flushSaveTextOverlays();

  const projectId = state.activeProject.id;
  const beforeSnap = createHistorySnapshot();
  const fd = new FormData();
  fd.append("file", file);
  fd.append("style", "auto");

  try {
    const res = await api(`/api/projects/${projectId}/import-subtitles`, {
      method: "POST",
      body: fd,
    });
    if (state.activeProjectId !== projectId) {
      emit("projects:reload");
      return;
    }
    pushUndoSnapshot("匯入字幕檔", beforeSnap);
    state.activeProject = res.project;
    state.activeStyle = res.project.active_style || "spoken";
    state.isDirty = false;
    clearSaveBadges();
    if ($("quickSourceLang") && res.project.source_language) {
      $("quickSourceLang").value = res.project.source_language;
    }
    clearOpenHighlightPickers();
    const mi = res.project.media_info || {};
    const fpsText = mi.has_video && mi.fps ? ` · ${formatFps(mi.fps)}` : "";
    const resText = mi.has_video && mi.width ? `${mi.width}×${mi.height}${fpsText}` : "純音訊";
    $("stageMeta").textContent = `${res.project.original_filename} · ${formatDurationShort(mi.duration)} · ${resText} · ${res.project.cues.length} 句字幕`;
    $("btnStartBurnIn").disabled = !mi.has_video || !res.project.cues.length;

    const fontSwitched = syncFontForStyle(state.activeStyle);
    syncStyleButtons();
    hideBanner();
    emit("proofread:banner", []);
    renderCueList();
    emit("waveform:draw");
    if (fontSwitched) scheduleSaveBurnOptions();
    emit("overlay:update", { immediateExact: true });
    emit("projects:reload");
    emit("simple:sync");

    const styleLabel = STYLE_NAMES[res.detected_style] || res.detected_style;
    toast(`已匯入 ${res.imported_count} 句字幕（${styleLabel}，可按 ⌘Z 復原）`, "ok", 4500);
  } catch (e) {
    toast(`匯入字幕失敗：${e.message}`, "err", 6000);
  }
}

export async function flushSaveReferenceScript() {
  if (!state.activeProject) return;
  if (state.refScriptSaveTimer) {
    clearTimeout(state.refScriptSaveTimer);
    state.refScriptSaveTimer = null;
  }
  const text = ($("referenceScriptInput")?.value || "").trim();
  state.activeProject.reference_script = text;
  try {
    await api(`/api/projects/${state.activeProject.id}/reference-script`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ reference_script: text }),
    });
  } catch (_) {}
}

export async function triggerProofread({ forceEngine = null } = {}) {
  if (!state.activeProject?.cues.length) {
    toast("未有字幕可以校對", "err");
    return;
  }
  await flushSaveCues();
  await flushSaveReferenceScript();
  const beforeSnap = createHistorySnapshot();
  const engine = forceEngine || $("convertEngine").value;
  if (forceEngine && $("convertEngine")) {
    $("convertEngine").value = forceEngine;
  }
  const targetFieldMap = {
    spoken: "spoken_text",
    written: "written_text",
    english: "english_text",
    bilingual: "both",
    spoken_en: "all",
    written_en: "all",
    source_translated: state.activeProject.source_language === "en" ? "english_text" : "spoken_text",
  };
  const targetField = targetFieldMap[state.activeStyle] || "spoken_text";
  const refScript = ($("referenceScriptInput")?.value || state.activeProject.reference_script || "").trim();

  try {
    const res = await api(`/api/projects/${state.activeProject.id}/proofread`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        engine,
        target_field: targetField,
        llm_model: state.settings?.llm_model,
        reference_script: refScript,
      }),
    });
    if (res.status === "completed") {
      if (res.changes_count > 0) {
        pushUndoSnapshot("文字校對", beforeSnap);
      }
      state.activeProject = res.project;
      emit("proofread:banner", res.changes || []);
      renderCueList();
      emit("overlay:update");
      if (res.changes_count > 0) {
        toast(`文字校對完成！修正咗 ${res.changes_count} 處錯字`, "ok");
      } else if (refScript && engine === "rules") {
        toast("規則校對未發現錯字（提示：按「✨ 帶原稿 AI 校對」可用參考原稿對照專有名詞）", "info", 5500);
      } else {
        toast("文字校對完成，未發現明顯錯別字！", "ok");
      }
    } else {
      pushUndoSnapshot("本地 AI 文字校對", beforeSnap);
      const refHint = refScript ? "（已載入參考原稿對照）" : "";
      showBanner(0.05, `已排隊使用本地 AI 模型進行語境文字校對${refHint}...`);
      toast(`已啟動本機 MLX AI 文字校對${refHint}，請稍候...`, "info");
    }
  } catch (e) {
    toast(`文字校對失敗：${e.message}`, "err", 6000);
  }
}

export async function triggerAutoHighlight({ engineOverride = null } = {}) {
  if (!state.activeProject?.cues.length) {
    toast("未有字幕可以標記重點", "err");
    return false;
  }
  await flushSaveCues();
  const projectId = state.activeProject.id;
  const beforeSnap = createHistorySnapshot();
  const engine = engineOverride || $("convertEngine")?.value || "local_llm";
  const fieldMap = {
    spoken: "spoken_text",
    written: "written_text",
    english: "english_text",
    translated: "translated_text",
  };
  const targetField = fieldMap[state.activeStyle] || "auto";

  try {
    const res = await api(`/api/projects/${projectId}/auto-highlight`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        engine,
        target_field: targetField,
        llm_model: state.settings?.llm_model,
        max_per_cue: 2,
      }),
    });
    if (state.activeProjectId !== projectId) return true;
    if (res.status === "completed") {
      pushUndoSnapshot("自動標記對白重點", beforeSnap);
      state.activeProject = res.project;
      renderCueList();
      emit("overlay:update", { immediateExact: true });
      emit("simple:sync");
      toast(`已完成重點標記（共 ${res.highlighted_count} 句，可按每句 🎯 手動微調）`, "ok", 4500);
    } else {
      pushUndoSnapshot("AI 分析對白重點", beforeSnap);
      const startMsg = "已排隊使用本地 AI 分析對白重點並自動標記轉色放大詞...";
      showBanner(0.05, startMsg);
      emit("simple:progress", { show: true, progress: 0.05, message: startMsg, projectId });
      toast("已啟動本機 MLX AI 分析對白重點，請稍候...", "info", 4500);
    }
    return true;
  } catch (e) {
    toast(`AI 標記重點失敗：${e.message}`, "err", 6000);
    return false;
  }
}

export async function triggerVarietyCallouts({
  alsoHighlight = false,
  engineOverride = null,
  maxCallouts = 5,
} = {}) {
  if (!state.activeProject?.cues.length) {
    toast("請先生成或匯入字幕，AI 先可以分析全片爆點！", "err");
    return false;
  }
  await flushSaveCues();
  await flushSaveTextOverlays();
  const projectId = state.activeProject.id;
  const beforeSnap = createHistorySnapshot();
  const engine = engineOverride || "local_llm";
  const fieldMap = {
    spoken: "spoken_text",
    written: "written_text",
    english: "english_text",
    translated: "translated_text",
  };
  const targetField = fieldMap[state.activeStyle] || "auto";

  try {
    const res = await api(`/api/projects/${projectId}/variety-callouts`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        engine,
        target_field: targetField,
        llm_model: state.settings?.llm_model,
        max_callouts: maxCallouts,
        replace_existing_ai: true,
        also_highlight_keywords: Boolean(alsoHighlight),
      }),
    });
    if (state.activeProjectId !== projectId) return true;
    if (res.status === "completed") {
      pushUndoSnapshot("AI 一鍵生成綜藝花字", beforeSnap);
      state.activeProject = res.project;
      if (res.project.text_overlays?.length) {
        const aiOv = res.project.text_overlays.find((o) => String(o.id || "").startsWith("ov_ai_"));
        if (aiOv) state.selectedOverlayId = aiOv.id;
      }
      renderCueList();
      emit("overlays:sync-ui");
      emit("waveform:draw");
      emit("overlay:update", { immediateExact: true });
      emit("simple:sync");
      toast(`已加入 ${res.generated_count} 個綜藝動態花字（可於時間軸自由微調）！`, "ok", 4500);
    } else {
      pushUndoSnapshot("AI 一鍵生成綜藝花字", beforeSnap);
      const startMsg = "已排隊由本地 AI 睇晒全片揀高光位並生成綜藝動態花字...";
      showBanner(0.05, startMsg);
      emit("simple:progress", { show: true, progress: 0.05, message: startMsg, projectId });
      toast("本地 AI 正在分析全片爆點與金句，準備加入綜藝動畫花字...", "info", 4500);
    }
    return true;
  } catch (e) {
    toast(`AI 生成綜藝花字失敗：${e.message}`, "err", 6000);
    return false;
  }
}

export function clearAiVarietyCallouts() {
  if (!state.activeProject) return false;
  const overlays = state.activeProject.text_overlays || [];
  const remaining = overlays.filter((o) => !String(o.id || "").startsWith("ov_ai_"));
  if (remaining.length === overlays.length) {
    toast("目前未有 AI 自動生成嘅綜藝花字", "info");
    return false;
  }
  const removedCount = overlays.length - remaining.length;
  pushUndoSnapshot("清除 AI 綜藝花字");
  state.activeProject.text_overlays = remaining;
  if (!remaining.some((o) => o.id === state.selectedOverlayId)) {
    state.selectedOverlayId = remaining[0]?.id || null;
  }
  emit("overlays:sync-ui");
  emit("overlays:save");
  emit("waveform:draw");
  emit("overlay:update", { immediateExact: true });
  emit("simple:sync");
  toast(`已清除 ${removedCount} 個 AI 綜藝花字（手動文字完整保留，可按 ⌘Z 復原）`, "ok", 4000);
  return true;
}

export function clearAllHighlights() {
  if (!state.activeProject?.cues?.length) return;
  pushUndoSnapshot("清除所有重點標記");
  state.activeProject.cues.forEach((c) => { c.highlights = []; });
  clearOpenHighlightPickers();
  renderCueList();
  scheduleSaveCues();
  emit("overlay:update", { immediateExact: true });
  toast("已清除所有重點強調標記（可按 ⌘Z 復原）", "ok");
}

export async function triggerPureWrittenTranslate() {
  if (!state.activeProject?.cues.length) {
    toast("未有字幕可以轉換", "err");
    return false;
  }
  const cues = state.activeProject.cues || [];
  const hasTranslated = cues.some((c) => (c.translated_text || "").trim());
  if (hasTranslated) {
    const ok = await confirmDialog({
      title: "覆蓋純中文書面語軌道",
      message:
        "目前「譯文／純中文書面語」軌道已有內容，重新轉換會覆蓋此軌道（廣東話口語、港式書面語及英文字幕會完整保留，系統亦會先自動備份）。確定繼續？",
      confirmText: "繼續轉換",
      cancelText: "取消",
      danger: false,
    });
    if (!ok) return false;
  }

  await flushSaveCues();
  const hasSpoken = cues.some((c) => (c.spoken_text || "").trim());
  const hasWritten = cues.some((c) => (c.written_text || "").trim());
  const hasEn = cues.some((c) => (c.english_text || "").trim());
  const sourceField = hasSpoken ? "spoken_text" : hasWritten ? "written_text" : hasEn ? "english_text" : "auto";

  const beforeSnap = createHistorySnapshot();
  try {
    await api(`/api/projects/${state.activeProject.id}/translate`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        target_language: "zh-Hant",
        source_field: sourceField,
        display_mode: "translated_only",
        llm_model: state.settings?.llm_model,
      }),
    });
    pushUndoSnapshot("轉成純中文書面語（港台通用・無英文）", beforeSnap);
    const startMsg = "已排隊用本地 AI 直接轉成純中文書面語（港台通用・所有英文自動翻成中文）...";
    showBanner(0.05, startMsg);
    emit("simple:progress", { show: true, progress: 0.05, message: startMsg, projectId: state.activeProject.id });
    toast("已啟動本機 AI 轉換成純中文書面語（免重新辨識，原廣東話字幕會完整保留）！", "info", 4500);
    return true;
  } catch (e) {
    toast(`轉換純中文書面語失敗：${e.message}`, "err", 6000);
    return false;
  }
}

export async function triggerDirectTranslate() {
  if (!state.activeProject?.cues.length) {
    toast("未有字幕可以對譯", "err");
    return;
  }
  await flushSaveCues();

  const langSel = $("translateTargetLang");
  const customInput = $("translateCustomLang");
  const isCustom = langSel.value === "custom";
  const targetLang = isCustom ? (customInput.value || "").trim() : langSel.value;
  if (!targetLang) {
    toast("請輸入目標對譯語言", "err");
    customInput?.focus();
    return;
  }
  const displayLabel = isCustom
    ? targetLang
    : (langSel.options[langSel.selectedIndex]?.textContent || targetLang);

  let sourceField = $("translateSourceField").value || "auto";
  if (sourceField === "auto") {
    if (state.activeStyle === "english") sourceField = "english_text";
    else if (state.activeStyle === "written") sourceField = "written_text";
    else if (state.activeStyle === "spoken") sourceField = "spoken_text";
  }
  const displayMode = $("translateDisplayMode").value || "bilingual";

  const cues = state.activeProject.cues || [];
  if (
    targetLang.toLowerCase() === "en" &&
    cues.some((c) => (c.english_text || "").trim())
  ) {
    const ok = await confirmDialog({
      title: "覆蓋現有英文字幕",
      message:
        "目前已經有英文字幕，對譯成英文將會覆蓋現有「英文」軌道（系統會先自動建立備份，可按「🕒 備份」還原）。確定繼續？",
      confirmText: "繼續對譯",
      cancelText: "取消",
      danger: false,
    });
    if (!ok) return;
  }

  const beforeSnap = createHistorySnapshot();
  try {
    await api(`/api/projects/${state.activeProject.id}/translate`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        target_language: targetLang,
        source_field: sourceField,
        display_mode: displayMode,
        llm_model: state.settings?.llm_model,
      }),
    });
    pushUndoSnapshot(`對譯為：${displayLabel}`, beforeSnap);
    showBanner(0.05, `已排隊使用本地 AI 對譯字幕至「${displayLabel}」...`);
    toast(`已啟動本機 MLX AI 對譯至「${displayLabel}」，請稍候...`, "info", 4500);
  } catch (e) {
    toast(`對譯失敗：${e.message}`, "err", 6000);
  }
}

export async function triggerConversion(direction) {
  if (!state.activeProject?.cues.length) {
    toast("未有字幕可以轉換", "err");
    return false;
  }
  const cues = state.activeProject.cues || [];
  const hasEn = cues.some((c) => (c.english_text || "").trim());
  const hasSpoken = cues.some((c) => (c.spoken_text || "").trim());
  const hasWritten = cues.some((c) => (c.written_text || "").trim());

  if (direction === "to_english" && hasEn) {
    const ok = await confirmDialog({
      title: "覆蓋現有英文字幕",
      message:
        "目前已經有英文字幕（包括你可能已修改嘅專有名詞），重新翻譯成英文會覆蓋現有英文字幕。\n系統會先自動備份目前版本，確定要繼續？",
      confirmText: "繼續翻譯",
      cancelText: "取消",
      danger: false,
    });
    if (!ok) return false;
  } else if (direction === "english_to_spoken" && hasSpoken && hasEn) {
    const ok = await confirmDialog({
      title: "覆蓋粵語口語軌道",
      message:
        "目前已經有粵語口語字幕，重新由英文翻譯會覆蓋現有口語軌道（英文字幕會完整保留，系統亦會先自動備份）。確定繼續？",
      confirmText: "繼續翻譯",
      cancelText: "取消",
      danger: false,
    });
    if (!ok) return false;
  } else if (direction === "spoken_to_written" && hasWritten && cues.some((c) => c.written_text && c.written_text !== c.spoken_text)) {
    const ok = await confirmDialog({
      title: "覆蓋港式書面語軌道",
      message:
        "目前已經有港式書面語字幕，重新轉換會覆蓋現有書面語軌道（其他語言軌道會完整保留，系統亦會先自動備份）。確定繼續？",
      confirmText: "繼續轉換",
      cancelText: "取消",
      danger: false,
    });
    if (!ok) return false;
  }

  await flushSaveCues();
  const beforeSnap = createHistorySnapshot();
  const isCrossLang = ["to_english", "english_to_spoken", "english_to_written"].includes(direction);
  const engine = isCrossLang ? "local_llm" : $("convertEngine").value;
  const labelMap = {
    spoken_to_written: "口語轉書面語",
    written_to_spoken: "書面語轉口語",
    to_english: "直接由現有字幕翻譯成英文",
    english_to_spoken: "直接由現有英文翻譯成粵語口語",
    english_to_written: "直接由現有英文翻譯成港式書面語",
  };
  try {
    const res = await api(`/api/projects/${state.activeProject.id}/convert`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        direction,
        engine,
        llm_model: state.settings?.llm_model,
      }),
    });
    if (res.status === "completed") {
      pushUndoSnapshot(labelMap[direction] || "轉換字幕", beforeSnap);
      state.activeProject = res.project;
      state.activeStyle = res.project.active_style;
      syncStyleButtons();
      renderCueList();
      emit("overlay:update");
      emit("simple:sync");
      toast(direction === "spoken_to_written" ? "已轉換為港式書面語！" : "已轉換為廣東話口語！", "ok");
    } else {
      pushUndoSnapshot(labelMap[direction] || "本地 AI 轉換", beforeSnap);
      const startMsg = `已排隊使用本地 AI 模型${labelMap[direction] || "處理"}中（原字幕完整保留）...`;
      showBanner(0.05, startMsg);
      emit("simple:progress", { show: true, progress: 0.05, message: startMsg, projectId: state.activeProject.id });
      toast(`已啟動本機 MLX AI ${labelMap[direction] || "轉換"}，無須重新辨識影片！`, "info", 4500);
    }
    return true;
  } catch (e) {
    toast(`轉換失敗：${e.message}`, "err", 6000);
    return false;
  }
}

export function bindCueActionEvents() {
  on("cues:save", scheduleSaveCues);
  on("cues:split", ({ idx }) => splitCueAt(idx));
  on("cues:merge", ({ idx }) => mergeCueWithNext(idx));
  on("cues:convert", ({ direction }) => {
    if (direction) triggerConversion(direction);
  });
  on("variety:generate", (opts) => triggerVarietyCallouts(opts || {}));
  on("variety:clear", () => clearAiVarietyCallouts());
  on("history:applied", scheduleSaveCues);

  $("btnUndo").addEventListener("click", performUndo);
  $("btnRedo").addEventListener("click", performRedo);
  $("btnProofread").addEventListener("click", () => triggerProofread());
  $("btnAutoHighlight").addEventListener("click", triggerAutoHighlight);
  $("btnClearHighlights").addEventListener("click", clearAllHighlights);
  $("btnToWritten").addEventListener("click", () => triggerConversion("spoken_to_written"));
  $("btnToPureWritten")?.addEventListener("click", triggerPureWrittenTranslate);
  $("btnToSpoken").addEventListener("click", () => triggerConversion("written_to_spoken"));
  $("btnToEnglish").addEventListener("click", () => triggerConversion("to_english"));
  $("btnEnToSpoken").addEventListener("click", () => triggerConversion("english_to_spoken"));
  $("btnAddCue").addEventListener("click", addCueAtCurrentTime);

  $("btnApplyGlossary").addEventListener("click", async () => {
    if (!state.activeProject) return;
    await flushSaveCues();
    const beforeSnap = createHistorySnapshot();
    try {
      state.activeProject = await api(`/api/projects/${state.activeProject.id}/apply-glossary`, { method: "POST" });
      pushUndoSnapshot("套用自訂詞庫", beforeSnap);
      renderCueList();
      emit("overlay:update");
      toast("已套用香港自訂詞庫修正！", "ok");
    } catch (e) {
      toast(`套用失敗：${e.message}`, "err");
    }
  });

  $("btnImportSubtitles").addEventListener("click", () => {
    if (!state.activeProject) {
      toast("請先選擇或匯入一個影片／音訊項目", "err");
      return;
    }
    $("subtitleImportInput").click();
  });
  $("subtitleImportInput").addEventListener("change", async (e) => {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (file) await importSubtitlesFile(file);
  });

  const cueListEl = $("cueList");
  ["dragenter", "dragover"].forEach((ev) => {
    cueListEl.addEventListener(ev, (e) => {
      if (!e.dataTransfer?.types?.includes("Files")) return;
      e.preventDefault();
      cueListEl.classList.add("drag-over");
    });
  });
  ["dragleave", "drop"].forEach((ev) => {
    cueListEl.addEventListener(ev, () => {
      cueListEl.classList.remove("drag-over");
    });
  });
  cueListEl.addEventListener("drop", async (e) => {
    e.preventDefault();
    const file = e.dataTransfer?.files?.[0];
    if (!file) return;
    if (!/\.(srt|vtt)$/i.test(file.name || "")) {
      toast("字幕清單只支援匯入 .srt / .vtt 檔案，影片請拖入左側隊列", "info");
      return;
    }
    await importSubtitlesFile(file);
  });
}
