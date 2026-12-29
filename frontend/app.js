/* HKSRT · Main Application Entry Point & SSE / Project Queue Orchestrator */

import {
  $,
  STATUS_LABELS,
  api,
  confirmDialog,
  escapeHtml,
  formatDurationShort,
  formatFps,
  hideBanner,
  showBanner,
  state,
  syncQuickControlsFromSettings,
  toast,
  updateStageProgress,
} from "./js/state.js";
import { on } from "./js/bus.js";
import { updateUndoRedoButtons } from "./js/history.js";
import { drawWaveform, loadWaveform, resetTimelineView } from "./js/waveform.js";
import { clearPreviewCache, layoutSubtitleStage, updateSubtitleOverlay } from "./js/overlay.js";
import { applyVolumeState, bindPlayerEvents } from "./js/player.js";
import { bindGlobalShortcuts } from "./js/shortcuts.js";
import {
  bindBurnOptionEvents,
  cancelSaveBurnOptions,
  flushSaveBurnOptions,
  loadBurnOptionsIntoUI,
  populateFontDropdown,
  populateFpsOptions,
  populateResolutionOptions,
  setResolutionPresets,
} from "./js/burnOptions.js";
import { bindStylePresetEvents, loadStylePresets, renderStylePresets } from "./js/stylePresets.js";
import {
  bindBurnQueueEvents,
  loadBurnJobs,
  renderBurnQueue,
  renderHardsubOutputs,
  upsertBurnJob,
} from "./js/burnQueue.js";
import {
  bindCueListEvents,
  clearOpenHighlightPickers,
  populateTranslationLanguages,
  renderCueList,
  syncStyleButtons,
} from "./js/cueList.js";
import {
  bindCueActionEvents,
  clearSaveBadges,
  flushSaveCues,
  flushSaveReferenceScript,
} from "./js/cueActions.js";
import {
  bindDrawerEvents,
  loadReferenceScriptIntoUI,
  renderProofreadBanner,
} from "./js/drawers.js";
import { bindModalEvents, handleModelDownloadEvent, renderSettingsModal } from "./js/modals.js";
import {
  bindOverlayEvents,
  flushSaveTextOverlays,
  renderTextOverlayEditor,
  renderTextOverlayList,
} from "./js/overlays.js";
import {
  bindSimpleModeEvents,
  renderSimpleModelDownloadBox,
  setSimpleBurningState,
  setSimpleCueJobRunning,
  showSimpleDownloadReady,
  syncSimpleModeUI,
  updateSimpleProgress,
} from "./js/simpleMode.js";

// --- Data Loaders ---

async function loadHealth() {
  try {
    const h = await api("/api/health");
    if (h.style_meta) state.styleMeta = h.style_meta;
    if (h.translation_languages) {
      state.translationLanguages = h.translation_languages;
      populateTranslationLanguages(h.translation_languages);
    }
    if (h.resolution_presets) {
      setResolutionPresets(h.resolution_presets);
    }
    populateFontDropdown(h.fonts || []);
    if (!h.ffmpeg) {
      toast("未偵測到 ffmpeg，請先執行 brew install ffmpeg", "err", 7000);
    }
  } catch (e) {
    toast(`後端連線失敗：${e.message}`, "err");
  }
}

async function loadModels() {
  try {
    state.models = await api("/api/models");
    state.modelDownloads = { ...(state.models.downloads || {}) };
    renderSimpleModelDownloadBox();
    const qSel = $("quickModel");
    qSel.innerHTML = "";
    state.models.asr_models.forEach((m) => {
      const opt = document.createElement("option");
      opt.value = m.id;
      opt.textContent = `${m.name}${m.cached ? " ✓" : ""}`;
      qSel.appendChild(opt);
    });
    if (state.settings?.asr_model) {
      qSel.value = state.settings.asr_model;
    }
  } catch (_) {}
}

async function loadSettings() {
  try {
    state.settings = await api("/api/settings");
    syncQuickControlsFromSettings(state.settings);
  } catch (e) {
    toast(`載入設定失敗：${e.message}`, "err");
  }
}

async function loadGlossary() {
  try {
    state.glossary = await api("/api/glossary");
  } catch (_) {}
}

async function loadProjects() {
  try {
    state.projects = await api("/api/projects");
    renderProjectList();
  } catch (e) {
    toast(`載入項目列表失敗：${e.message}`, "err");
  }
}

function syncBurnButtonDisabled() {
  const btn = $("btnStartBurnIn");
  const proj = state.activeProject;
  if (!btn || !proj) return;
  const mi = proj.media_info || {};
  const hasVisibleOverlays = (proj.text_overlays || []).some((o) => o.visible && (o.text || "").trim());
  btn.disabled = !mi.has_video || (!(proj.cues || []).length && !hasVisibleOverlays);
}

function syncQuickModelCompatibility(lang) {
  const modelSel = $("quickModel");
  if (!modelSel) return;
  if (lang === "en") {
    const curModel = modelSel.value || "";
    if (curModel.toLowerCase().includes("cantonese")) {
      const multiModels = (state.models.asr_models || []).filter((m) => (m.languages || []).includes("en"));
      const cachedMulti = multiModels.find((m) => m.cached);
      if (cachedMulti) modelSel.value = cachedMulti.id;
      else if (multiModels.length) modelSel.value = multiModels[0].id;
    }
  } else if (state.settings?.asr_model) {
    modelSel.value = state.settings.asr_model;
  }
}

// --- Shared SSE Progress Handler for Cue Mutation Jobs ---

const CUE_JOB_SSE_CONFIG = {
  proofread_progress: {
    defaultUpdatedFields: null,
    updateActiveStyle: false,
    toastDuration: 4500,
    onCompleted: (data) => renderProofreadBanner(data.changes || []),
  },
  convert_progress: {
    defaultUpdatedFields: null,
    updateActiveStyle: true,
    toastDuration: 3600,
  },
  translate_progress: {
    defaultUpdatedFields: null,
    updateActiveStyle: true,
    toastDuration: 4500,
  },
  highlight_progress: {
    defaultUpdatedFields: ["highlights"],
    updateActiveStyle: false,
    toastDuration: 4500,
  },
  variety_progress: {
    defaultUpdatedFields: [],
    updateActiveStyle: false,
    syncOverlays: true,
    toastDuration: 5000,
    onCompleted: () => {
      const ovs = state.activeProject?.text_overlays || [];
      const firstAi = ovs.find((o) => String(o.id || "").startsWith("ov_ai_"));
      if (firstAi) state.selectedOverlayId = firstAi.id;
      renderTextOverlayList();
      renderTextOverlayEditor();
      syncBurnButtonDisabled();
      drawWaveform();
    },
  },
};

async function handleCueJobProgress(data, cfg) {
  // Always track per-project running state BEFORE early-returning on inactive projects
  if (data.status === "running") {
    setSimpleCueJobRunning(true, data.project_id);
  } else if (data.status === "completed" || data.status === "failed") {
    setSimpleCueJobRunning(false, data.project_id);
  }

  if (state.activeProjectId !== data.project_id) return;
  if (data.status === "running") {
    showBanner(data.progress, data.message);
    updateSimpleProgress(data.progress, data.message, { show: true });
  } else if (data.status === "completed") {
    hideBanner();
    updateSimpleProgress(1, "", { show: false });
    try {
      await syncServerProjectPreservingEdits(data.project_id, {
        updatedFields: data.updated_fields ?? cfg.defaultUpdatedFields,
        updateActiveStyle: cfg.updateActiveStyle,
        syncOverlays: Boolean(cfg.syncOverlays),
      });
      if (cfg.onCompleted) cfg.onCompleted(data);
      const hasWarn = Array.isArray(data.warnings) && data.warnings.length > 0;
      toast(data.message, hasWarn ? "warn" : "ok", hasWarn ? 9000 : cfg.toastDuration);
    } catch (e) {
      toast(`同步最新字幕失敗：${e.message}`, "err", 5000);
    }
  } else if (data.status === "failed") {
    hideBanner();
    updateSimpleProgress(0, "", { show: false });
    toast(data.message, "err", 6000);
  }
}

// --- SSE Live Events ---

function connectSSE() {
  if (state.sse) state.sse.close();
  const es = new EventSource("/api/events");
  state.sse = es;

  es.onopen = () => {
    const pill = $("sseStatus");
    pill.className = "status-pill status-ok";
    pill.innerHTML = `<span class="dot"></span> 本機引擎就緒`;
  };

  es.onerror = () => {
    const pill = $("sseStatus");
    pill.className = "status-pill status-warn";
    pill.innerHTML = `<span class="dot"></span> 重新連線中...`;
  };

  es.onmessage = async (ev) => {
    let parsed;
    try {
      parsed = JSON.parse(ev.data);
    } catch {
      return;
    }
    const { type, data } = parsed;

    if (type === "project_update") {
      const idx = state.projects.findIndex((p) => p.id === data.id);
      const prevStatus = idx >= 0 ? state.projects[idx].status : null;
      if (idx >= 0) {
        state.projects[idx] = { ...state.projects[idx], ...data };
      } else {
        await loadProjects();
      }
      renderProjectList();

      if (state.activeProjectId === data.id) {
        const prevActiveStatus = state.activeProject?.status || null;
        const prevCueCount = state.activeProject?.cues?.length ?? -1;
        if (state.activeProject) {
          state.activeProject.status = data.status;
          state.activeProject.progress = data.progress;
          state.activeProject.stage_message = data.stage_message;
        }
        updateStageProgress(data.status, data.progress, data.stage_message);
        updateTranscribeButton();
        syncSimpleModeUI();
        const transitionedToDone =
          data.status === "completed" &&
          ((prevStatus && prevStatus !== "completed") ||
            (prevActiveStatus && prevActiveStatus !== "completed") ||
            (typeof data.cue_count === "number" && data.cue_count !== prevCueCount && data.cue_count > 0));
        if (transitionedToDone) {
          await selectProject(data.id, { preservePlayback: true });
          const hasWarn = typeof data.stage_message === "string" && data.stage_message.includes("⚠️");
          if (hasWarn) {
            toast(data.stage_message, "warn", 9000);
          } else {
            toast(`字幕生成完成！共 ${data.cue_count} 句`, "ok");
          }
        } else if (data.status === "failed") {
          renderCueList();
          syncSimpleModeUI();
          toast(data.stage_message || "處理失敗", "err", 6000);
        } else if (prevStatus !== data.status && !(state.activeProject?.cues?.length)) {
          renderCueList();
          syncSimpleModeUI();
        }
      }
    } else if (CUE_JOB_SSE_CONFIG[type]) {
      await handleCueJobProgress(data, CUE_JOB_SSE_CONFIG[type]);
    } else if (type === "burn_queue_update") {
      upsertBurnJob(data);
      if (state.activeProjectId === data.project_id) {
        syncSimpleModeUI();
      }
    } else if (type === "burn_queue_removed") {
      state.burnJobs = state.burnJobs.filter(
        (j) => !(j.project_id === data.project_id && j.filename === data.filename)
      );
      renderBurnQueue();
      if (state.activeProjectId === data.project_id) {
        syncSimpleModeUI();
      }
    } else if (type === "burn_queue_cleared") {
      await loadBurnJobs();
      const targetId = state.activeProjectId;
      if (targetId && state.activeProject) {
        try {
          const fresh = await api(`/api/projects/${targetId}`);
          if (state.activeProjectId === targetId && state.activeProject) {
            state.activeProject.hardsub_outputs = fresh.hardsub_outputs || [];
            renderHardsubOutputs(state.activeProject);
            showSimpleDownloadReady(targetId, state.activeProject.hardsub_outputs[0] || null);
          }
        } catch (_) {}
      }
    } else if (type === "burn_progress") {
      if (state.activeProjectId === data.project_id) {
        if (data.status === "running") {
          showBanner(data.progress, data.message);
          setSimpleBurningState(true);
          updateSimpleProgress(data.progress, data.message, { show: true });
        } else if (data.status === "completed") {
          hideBanner();
          setSimpleBurningState(false);
          updateSimpleProgress(1, "", { show: false });
          if (state.activeProject && data.output) {
            state.activeProject.hardsub_outputs = [
              data.output,
              ...(state.activeProject.hardsub_outputs || []).filter(
                (x) => x.filename !== data.output.filename
              ),
            ];
            renderHardsubOutputs(state.activeProject);
            showSimpleDownloadReady(data.project_id, data.output);
          }
          toast("硬字幕 MP4 燒錄完成！可立即下載。", "ok", 5000);
        } else if (data.status === "failed") {
          hideBanner();
          setSimpleBurningState(false);
          updateSimpleProgress(0, "", { show: false });
          toast(data.message, "err", 6000);
        }
      }
      if (data.status === "completed" || data.status === "failed") {
        await loadBurnJobs();
      }
    } else if (type === "model_download") {
      const prevStatus = state.modelDownloads[data.repo_id]?.status || "idle";
      handleModelDownloadEvent(data);
      renderSimpleModelDownloadBox();
      if (data.status === "completed") {
        toast(data.message || "模型下載完成！", "ok", 5000);
        await loadModels();
        if (!$("settingsModal").classList.contains("hidden")) {
          renderSettingsModal();
        }
      } else if (data.status === "failed" && prevStatus !== "failed") {
        toast(data.message || "模型下載失敗，可隨時重試續傳", "err", 6000);
      } else if (data.status === "paused" && prevStatus !== "paused") {
        toast(data.message || "已暫停模型下載並保留進度", "info", 4000);
      } else if (data.status === "cancelled" && prevStatus !== "cancelled") {
        await loadModels();
        if (!$("settingsModal").classList.contains("hidden")) {
          renderSettingsModal();
        }
      }
    }
  };
}

// --- Upload & Project Queue ---

async function handleFileUpload(fileList) {
  const files = Array.from(fileList || []);
  if (!files.length) return;

  const form = new FormData();
  files.forEach((f) => {
    form.append("files", f);
  });
  form.append("source_language", $("quickSourceLang").value);
  form.append("asr_model", $("quickModel").value);
  form.append("target_style", $("quickStyle").value);
  const prMode = $("quickProofread").value;
  form.append("enable_proofread", prMode === "off" ? "false" : "true");
  form.append("proofread_engine", prMode === "local_llm" ? "local_llm" : "rules");
  form.append("convert_engine", $("quickEngine").value);
  form.append("fast_speech_mode", $("quickFastSpeech")?.checked ? "true" : "false");
  form.append("auto_start", "false");

  toast(`正在上傳 ${files.length} 個檔案...`, "info");
  try {
    const res = await api("/api/projects/upload", { method: "POST", body: form });
    await loadProjects();
    if (res.projects?.length) {
      await selectProject(res.projects[0].id);
      toast(`已上傳 ${res.projects.length} 個檔案，選好語言／模型後按「✨ 開始辨識字幕」即可開始`, "ok", 4500);
    }
  } catch (e) {
    toast(`上傳失敗：${e.message}`, "err", 6000);
  }
}

function updateTranscribeButton() {
  const btn = $("btnReTranscribe");
  const proj = state.activeProject;
  if (!btn) return;
  if (!proj) {
    btn.disabled = true;
    return;
  }
  const isBusy = ["queued", "extracting", "transcribing", "postprocessing", "proofreading", "converting"].includes(proj.status);
  const hasCues = (proj.cues || []).length > 0;
  btn.disabled = isBusy;
  if (isBusy) {
    btn.className = "btn btn-secondary btn-sm";
    btn.textContent = "⏳ 辨識中...";
    btn.title = "正喺本機進行語音辨識，請稍候";
  } else if (!hasCues) {
    btn.className = "btn btn-primary btn-sm";
    btn.textContent = "✨ 開始辨識字幕";
    btn.title = "使用左側語言、模型與參考原稿開始辨識字幕";
  } else {
    btn.className = "btn btn-ghost btn-sm";
    btn.textContent = "重新辨識";
    btn.title = "使用最新設定或詞庫重新辨識";
  }
}

let transcribeInFlight = false;

async function startProjectTranscribe({
  maxCharsOverride = null,
  proofreadEngineOverride = null,
  targetStyleOverride = null,
} = {}) {
  if (!state.activeProject || transcribeInFlight) return;
  const srcLang = $("quickSourceLang").value;
  const targetStyle = targetStyleOverride || $("quickStyle").value;
  const langLabel = srcLang === "en" ? "英文 (English)" : "香港廣東話 (粵語)";
  const styleOpt = Array.from($("quickStyle").options).find((o) => o.value === targetStyle);
  const styleLabel = styleOpt?.textContent || targetStyle;
  const hasExisting = (state.activeProject.cues || []).length > 0;
  if (hasExisting) {
    const ok = await confirmDialog({
      title: "重新辨識字幕",
      message:
        `確定要重新辨識字幕？\n\n` +
        `• 原聲語言：${langLabel}\n` +
        `• 生成風格：${styleLabel}\n\n` +
        `重新辨識會覆蓋目前所有已手動修改嘅字幕（包括專有名詞）。系統會自動先備份目前版本，之後可按「🕒 備份」一鍵還原。`,
      confirmText: "開始重新辨識",
      cancelText: "取消",
      danger: false,
    });
    if (!ok || !state.activeProject) return;
  }
  transcribeInFlight = true;
  try {
    await flushSaveCues();
    await flushSaveReferenceScript();
    const prMode = proofreadEngineOverride || $("quickProofread").value;
    const payload = {
      source_language: srcLang,
      asr_model: $("quickModel").value,
      target_style: targetStyle,
      enable_proofread: prMode !== "off",
      proofread_engine: prMode === "local_llm" ? "local_llm" : "rules",
      convert_engine: $("quickEngine").value,
      fast_speech_mode: Boolean($("quickFastSpeech")?.checked),
    };
    if (Number.isInteger(maxCharsOverride) && maxCharsOverride >= 6 && maxCharsOverride <= 60) {
      payload.max_chars_per_line = maxCharsOverride;
    }
    const pid = state.activeProject.id;
    await api(`/api/projects/${pid}/transcribe`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (state.activeProjectId === pid && state.activeProject) {
      state.activeProject.status = "queued";
      state.activeProject.progress = 0;
      state.activeProject.stage_message = "已加入辨識隊列...";
    }
    const pIdx = state.projects.findIndex((p) => p.id === pid);
    if (pIdx >= 0) {
      state.projects[pIdx].status = "queued";
      state.projects[pIdx].progress = 0;
      state.projects[pIdx].stage_message = "已加入辨識隊列...";
    }
    renderProjectList();
    updateTranscribeButton();
    renderCueList();
    syncSimpleModeUI();
    toast(
      hasExisting
        ? `已自動備份舊字幕，並重新加入${langLabel}辨識隊列`
        : `已開始${langLabel}語音辨識，請稍候...`,
      "info",
      4500
    );
  } catch (e) {
    toast(`無法開始辨識：${e.message}`, "err");
  } finally {
    transcribeInFlight = false;
  }
}

function renderProjectList() {
  $("projectCount").textContent = String(state.projects.length);
  const container = $("projectList");
  if (!state.projects.length) {
    container.innerHTML = `<div class="empty-hint">未有項目，拖拉影片即刻開始！</div>`;
    return;
  }

  container.innerHTML = "";
  state.projects.forEach((p) => {
    const card = document.createElement("div");
    card.className = `project-card ${p.id === state.activeProjectId ? "active" : ""}`;
    const isIdleNew = p.status === "completed" && !(p.cue_count || 0);
    const st = isIdleNew
      ? { text: "待辨識", cls: "tag-queued" }
      : (STATUS_LABELS[p.status] || { text: p.status, cls: "tag-queued" });
    const isRunning = ["extracting", "transcribing", "postprocessing", "proofreading", "converting"].includes(p.status);
    const pct = Math.round((p.progress || 0) * 100);

    card.innerHTML = `
      <div class="project-card-top">
        <div class="project-name" title="${escapeHtml(p.original_filename)}">${escapeHtml(p.name)}</div>
        <span class="status-tag ${st.cls}">${st.text}${isRunning ? ` ${pct}%` : ""}</span>
      </div>
      <div class="project-meta">
        <span class="mono">${formatDurationShort(p.media_info?.duration)} · ${p.cue_count || 0} 句</span>
        <span>${p.source_language === "en" ? "英文" : "粵語"} · ${p.media_info?.has_video ? (p.media_info?.fps ? `${formatFps(p.media_info.fps)}` : "影片") : "音訊"}</span>
      </div>
      ${isRunning ? `<div class="mini-progress"><div class="mini-progress-fill" style="width:${pct}%"></div></div>` : ""}
    `;
    card.addEventListener("click", () => selectProject(p.id));
    container.appendChild(card);
  });
}

// --- Active Project Loading & Non-Destructive Sync ---

async function syncServerProjectPreservingEdits(
  projectId,
  { updatedFields = null, updateActiveStyle = false, syncOverlays = false } = {}
) {
  const fresh = await api(`/api/projects/${projectId}`);
  if (state.activeProjectId !== projectId) return;

  if (
    state.isDirty &&
    state.activeProject &&
    Array.isArray(updatedFields)
  ) {
    if (updatedFields.length > 0) {
      const byId = new Map((fresh.cues || []).map((c) => [c.id, c]));
      state.activeProject.cues.forEach((cur) => {
        const src = byId.get(cur.id);
        if (!src) return;
        updatedFields.forEach((f) => {
          if (f === "english_text" && updatedFields.length > 1 && (cur.english_text || "").trim()) {
            return;
          }
          cur[f] = src[f];
        });
      });
    }
    state.activeProject.translated_language = fresh.translated_language || state.activeProject.translated_language;
    state.activeProject.proofread_changes = fresh.proofread_changes || [];
    state.activeProject.hardsub_outputs = fresh.hardsub_outputs || state.activeProject.hardsub_outputs;
    if (syncOverlays || !state.overlaySaveTimer) {
      state.activeProject.text_overlays = fresh.text_overlays || [];
    }
    if (fresh.burn_in_options) {
      state.activeProject.burn_in_options = {
        ...(state.activeProject.burn_in_options || {}),
        emphasis_enabled: fresh.burn_in_options.emphasis_enabled,
      };
    }
    if (updateActiveStyle && fresh.active_style) {
      state.activeStyle = fresh.active_style;
      state.activeProject.active_style = fresh.active_style;
    }
    await flushSaveCues();
  } else {
    const keepLocalOverlays = !syncOverlays && Boolean(state.overlaySaveTimer) && state.activeProject?.text_overlays;
    const savedLocalOverlays = keepLocalOverlays ? state.activeProject.text_overlays : null;
    state.activeProject = fresh;
    if (savedLocalOverlays) {
      state.activeProject.text_overlays = savedLocalOverlays;
    }
    if (updateActiveStyle && fresh.active_style) {
      state.activeStyle = fresh.active_style;
    }
    state.isDirty = false;
  }

  syncStyleButtons();
  renderHardsubOutputs(state.activeProject);
  renderProofreadBanner(state.activeProject.proofread_changes || []);
  renderCueList();
  clearPreviewCache();
  updateSubtitleOverlay({ immediateExact: true });
  syncSimpleModeUI();
}

let selectProjectSeq = 0;

async function selectProject(projectId, { preservePlayback = false } = {}) {
  const seq = ++selectProjectSeq;
  if (state.isDirty && state.activeProject) {
    await flushSaveCues();
  }
  if (state.overlaySaveTimer && state.activeProject) {
    await flushSaveTextOverlays();
  }
  if (state.burnSaveTimer) {
    await flushSaveBurnOptions();
  }
  if (state.refScriptSaveTimer && state.activeProject) {
    await flushSaveReferenceScript();
  }
  if (seq !== selectProjectSeq) return;

  const prevTime = preservePlayback ? $("videoPlayer").currentTime : 0;
  let proj;
  try {
    proj = await api(`/api/projects/${projectId}`);
  } catch (e) {
    toast(`載入項目失敗：${e.message}`, "err");
    return;
  }
  if (seq !== selectProjectSeq) return;

  state.activeProjectId = projectId;
  state.activeProject = proj;
  state.activeStyle = proj.active_style || "spoken";
  state.selectedOverlayId = proj.text_overlays?.[0]?.id || null;
  state.activeCueId = null;
  state.isDirty = false;
  clearSaveBadges();
  clearOpenHighlightPickers();

  if ($("quickSourceLang") && proj.source_language) {
    $("quickSourceLang").value = proj.source_language;
    syncQuickModelCompatibility(proj.source_language);
  }
  if ($("quickStyle") && proj.target_style) {
    $("quickStyle").value = proj.target_style;
  }
  if ($("quickFastSpeech")) {
    $("quickFastSpeech").checked = Boolean(proj.fast_speech_mode);
  }
  if ($("simpleFastSpeech")) {
    $("simpleFastSpeech").checked = Boolean(proj.fast_speech_mode);
  }
  if ($("backupsBar")) {
    $("backupsBar").classList.add("hidden");
  }

  $("emptyStage").classList.add("hidden");
  $("activeStage").classList.remove("hidden");

  $("stageTitle").textContent = proj.name;
  const mi = proj.media_info || {};
  const fpsText = mi.has_video && mi.fps ? ` · ${formatFps(mi.fps)}` : "";
  const resText = mi.has_video && mi.width ? `${mi.width}×${mi.height}${fpsText}` : "純音訊";
  $("stageMeta").textContent = `${proj.original_filename} · ${formatDurationShort(mi.duration)} · ${resText} · ${proj.cues.length} 句字幕`;

  const video = $("videoPlayer");
  const audio = $("audioTrack");
  const mediaUrl = mi.has_video ? `/api/projects/${projectId}/media` : `/api/projects/${projectId}/audio`;
  const audioUrl = `/api/projects/${projectId}/audio`;
  const needsSeparateAudio = Boolean(mi.has_video && mi.has_audio);

  if (!preservePlayback || !video.src.endsWith(mediaUrl)) {
    resetTimelineView();
    state.useSeparateAudio = needsSeparateAudio;
    video.src = mediaUrl;
    video.load();
    $("btnPlayPause").textContent = "▶ 播放";
    if (needsSeparateAudio) {
      video.muted = true;
      audio.src = audioUrl;
      audio.load();
    } else {
      audio.pause();
      audio.removeAttribute("src");
      audio.load();
    }
    const rate = Number($("playbackRate")?.value) || 1;
    video.playbackRate = rate;
    audio.playbackRate = rate;
    applyVolumeState();
    if (prevTime > 0) {
      video.addEventListener("loadedmetadata", () => {
        video.currentTime = prevTime;
        if (state.useSeparateAudio) audio.currentTime = prevTime;
      }, { once: true });
    }
  }
  $("audioPlaceholder").classList.toggle("hidden", Boolean(mi.has_video));
  syncBurnButtonDisabled();

  const runningBurn = (state.burnJobs || []).find(
    (j) => j.project_id === projectId && (j.status === "running" || j.status === "queued")
  );
  if (runningBurn && !["queued", "extracting", "transcribing", "postprocessing", "proofreading", "converting"].includes(proj.status)) {
    showBanner(runningBurn.progress || 0.05, runningBurn.message || "正在燒錄硬字幕...");
  } else {
    updateStageProgress(proj.status, proj.progress, proj.stage_message);
  }
  updateTranscribeButton();
  populateResolutionOptions(mi);
  populateFpsOptions(mi);
  loadBurnOptionsIntoUI(proj.burn_in_options, state.activeStyle);
  syncStyleButtons();
  renderStylePresets();
  loadReferenceScriptIntoUI(proj.reference_script || "");
  renderHardsubOutputs(proj);
  renderProofreadBanner(proj.proofread_changes || []);
  renderCueList();
  renderTextOverlayList();
  renderTextOverlayEditor();
  renderProjectList();
  clearPreviewCache();
  updateUndoRedoButtons();
  layoutSubtitleStage();
  updateSubtitleOverlay();
  loadWaveform(projectId);
  syncSimpleModeUI({ forceReloadMedia: !preservePlayback });
}

// --- Top-Level Upload & Project Event Bindings ---

function bindProjectEvents() {
  on("project:select", ({ projectId, preservePlayback = false } = {}) => {
    if (projectId) selectProject(projectId, { preservePlayback });
  });
  on("project:transcribe", (payload) => {
    startProjectTranscribe(payload || {});
  });
  on("projects:reload", () => {
    loadProjects();
    updateTranscribeButton();
    syncBurnButtonDisabled();
  });
  on("cues:save", () => {
    updateTranscribeButton();
    syncBurnButtonDisabled();
  });
  on("history:applied", () => {
    syncBurnButtonDisabled();
  });
  on("waveform:draw", () => {
    syncBurnButtonDisabled();
  });

  const fileInput = $("fileInput");
  $("btnTopUpload").addEventListener("click", () => fileInput.click());
  $("btnEmptyUpload").addEventListener("click", () => fileInput.click());
  $("dropZone").addEventListener("click", () => fileInput.click());
  fileInput.addEventListener("change", () => {
    handleFileUpload(fileInput.files);
    fileInput.value = "";
  });

  const dz = $("dropZone");
  ["dragenter", "dragover"].forEach((ev) => {
    dz.addEventListener(ev, (e) => {
      e.preventDefault();
      dz.classList.add("drag-over");
    });
  });
  ["dragleave", "drop"].forEach((ev) => {
    dz.addEventListener(ev, (e) => {
      e.preventDefault();
      dz.classList.remove("drag-over");
    });
  });
  dz.addEventListener("drop", (e) => handleFileUpload(e.dataTransfer.files));

  $("quickSourceLang").addEventListener("change", () => {
    const lang = $("quickSourceLang").value;
    if (lang === "en") {
      if (["both", "spoken", "written"].includes($("quickStyle").value)) {
        $("quickStyle").value = "english";
      }
    } else if ($("quickStyle").value === "english") {
      $("quickStyle").value = "both";
    }
    syncQuickModelCompatibility(lang);
  });

  $("btnReTranscribe").addEventListener("click", () => startProjectTranscribe());

  $("btnDeleteProject").addEventListener("click", async () => {
    if (!state.activeProject) return;
    const id = state.activeProject.id;
    const name = state.activeProject.name;
    const ok = await confirmDialog({
      title: "刪除項目",
      message: `確定刪除項目「${name}」及相關字幕？\n此操作無法復原。`,
      confirmText: "確定刪除",
      cancelText: "取消",
      danger: true,
    });
    if (!ok || !state.activeProject || state.activeProject.id !== id) return;

    // Cancel all pending debounced saves so they cannot fire against the deleted or next project
    if (state.saveTimer) {
      clearTimeout(state.saveTimer);
      state.saveTimer = null;
    }
    if (state.overlaySaveTimer) {
      clearTimeout(state.overlaySaveTimer);
      state.overlaySaveTimer = null;
    }
    if (state.refScriptSaveTimer) {
      clearTimeout(state.refScriptSaveTimer);
      state.refScriptSaveTimer = null;
    }
    cancelSaveBurnOptions();
    state.isDirty = false;

    try {
      await api(`/api/projects/${id}`, { method: "DELETE" });
    } catch (e) {
      toast(`刪除項目失敗：${e.message}`, "err", 5000);
      return;
    }

    state.historyByProject.delete(id);
    setSimpleCueJobRunning(false, id);
    state.activeProject = null;
    state.activeProjectId = null;
    state.activeCueId = null;
    state.selectedOverlayId = null;
    clearOpenHighlightPickers();
    clearPreviewCache();
    clearSaveBadges();
    hideBanner();

    await Promise.allSettled([loadProjects(), loadBurnJobs()]);
    if (state.projects.length) {
      await selectProject(state.projects[0].id);
    } else {
      const video = $("videoPlayer");
      const audio = $("audioTrack");
      if (video) {
        video.pause();
        video.removeAttribute("src");
        video.load();
      }
      if (audio) {
        audio.pause();
        audio.removeAttribute("src");
        audio.load();
      }
      if ($("btnPlayPause")) $("btnPlayPause").textContent = "▶ 播放";
      $("activeStage").classList.add("hidden");
      $("emptyStage").classList.remove("hidden");
      loadReferenceScriptIntoUI("");
      renderProofreadBanner([]);
      renderTextOverlayList();
      renderTextOverlayEditor();
      updateUndoRedoButtons();
      renderCueList();
      syncSimpleModeUI({ forceReloadMedia: true });
    }
    toast("已刪除項目", "ok");
  });
}

// --- Tauri Native Bridge Events ---

function showToast(message, type = "info", durationMs = 3600) {
  const normalized =
    type === "success" || type === "ok"
      ? "ok"
      : type === "error" || type === "err" || type === "danger"
        ? "err"
        : type === "warning" || type === "warn"
          ? "warn"
          : "info";
  toast(message, normalized, durationMs);
}

function bindTauriBridgeEvents() {
  window.addEventListener("hksrt:toast", (e) => {
    const detail = e?.detail;
    if (typeof detail === "string") {
      if (detail.trim()) showToast(detail, "info");
      return;
    }
    if (detail && typeof detail === "object") {
      const msg = String(detail.message || detail.text || "").trim();
      if (!msg) return;
      const type = detail.type || detail.kind || "info";
      const duration = Number(detail.durationMs) || 3600;
      showToast(msg, type, duration);
    }
  });
}

// --- Bootstrap ---

async function init() {
  bindTauriBridgeEvents();
  bindProjectEvents();
  bindPlayerEvents();
  bindGlobalShortcuts();
  bindBurnOptionEvents();
  bindStylePresetEvents();
  bindBurnQueueEvents();
  bindOverlayEvents();
  bindCueListEvents();
  bindCueActionEvents();
  bindDrawerEvents();
  bindSimpleModeEvents({ onUploadFiles: handleFileUpload });
  bindModalEvents({ loadModels });
  connectSSE();

  await Promise.allSettled([
    loadHealth(),
    loadModels(),
    loadSettings(),
    loadGlossary(),
    loadStylePresets(),
    loadProjects(),
    loadBurnJobs(),
  ]);

  if (state.projects.length > 0) {
    await selectProject(state.projects[0].id);
  } else {
    syncSimpleModeUI();
  }
}

init();
