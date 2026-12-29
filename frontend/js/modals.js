/* HKSRT · Glossary Modal & Settings / Model Manager Modal */

import { $, api, confirmDialog, escapeHtml, state, syncQuickControlsFromSettings, toast } from "./state.js";

let reloadModelsHook = async () => {};
let glossaryDirty = false;

// --- Glossary Modal ---

export function openGlossaryModal() {
  const g = state.glossary || { use_builtin_hk_fixes: true, prompt_hints: [], rules: [] };
  $("glossaryUseBuiltin").checked = g.use_builtin_hk_fixes;
  $("glossaryHints").value = (g.prompt_hints || []).join("、");
  renderGlossaryRules(structuredClone(g.rules || []));
  glossaryDirty = false;
  $("glossaryModal").classList.remove("hidden");
}

function collectRawGlossaryRowsFromModal() {
  const rules = [];
  document.querySelectorAll("#glossaryRulesList .glossary-rule-row").forEach((row, i) => {
    rules.push({
      id: `rule_${i}_${Date.now().toString(36)}`,
      source: row.querySelector(".rule-src").value,
      target: row.querySelector(".rule-dst").value,
      category: row.querySelector(".rule-cat").value || "自訂",
      case_sensitive: false,
      enabled: row.querySelector(".rule-enabled").checked,
    });
  });
  return rules;
}

export function renderGlossaryRules(rules) {
  const list = $("glossaryRulesList");
  list.innerHTML = "";
  rules.forEach((r, idx) => {
    const row = document.createElement("div");
    row.className = "glossary-rule-row";
    row.innerHTML = `
      <input type="checkbox" class="rule-enabled" ${r.enabled ? "checked" : ""} title="啟用" />
      <input type="text" class="rule-src" value="${escapeHtml(r.source)}" placeholder="辨識原文（錯字）" />
      <span class="glossary-arrow">→</span>
      <input type="text" class="rule-dst" value="${escapeHtml(r.target)}" placeholder="修正為（香港用語）" />
      <input type="text" class="rule-cat" value="${escapeHtml(r.category || "自訂")}" placeholder="分類" />
      <button class="icon-btn danger" title="刪除規則">✕</button>
    `;
    row.querySelector("button").addEventListener("click", () => {
      const liveRows = collectRawGlossaryRowsFromModal();
      liveRows.splice(idx, 1);
      glossaryDirty = true;
      renderGlossaryRules(liveRows);
    });
    list.appendChild(row);
  });
}

export function collectGlossaryFromModal() {
  const hintsRaw = $("glossaryHints").value;
  const hints = hintsRaw
    .split(/[,，、\n]+/)
    .map((s) => s.trim())
    .filter(Boolean);

  const rules = [];
  document.querySelectorAll("#glossaryRulesList .glossary-rule-row").forEach((row, i) => {
    const src = row.querySelector(".rule-src").value.trim();
    const dst = row.querySelector(".rule-dst").value.trim();
    if (!src) return;
    rules.push({
      id: `rule_${i}_${Date.now().toString(36)}`,
      source: src,
      target: dst,
      category: row.querySelector(".rule-cat").value.trim() || "自訂",
      case_sensitive: false,
      enabled: row.querySelector(".rule-enabled").checked,
    });
  });

  return {
    use_builtin_hk_fixes: $("glossaryUseBuiltin").checked,
    prompt_hints: hints,
    rules,
  };
}

function triggerGlossaryDownload() {
  const a = document.createElement("a");
  a.href = "/api/glossary/export";
  a.download = "hksrt_glossary.json";
  document.body.appendChild(a);
  a.click();
  a.remove();
}

export async function saveGlossary({ closeOnSuccess = true } = {}) {
  const data = collectGlossaryFromModal();
  try {
    state.glossary = await api("/api/glossary", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(data),
    });
    glossaryDirty = false;
    if (closeOnSuccess) {
      $("glossaryModal")?.classList.add("hidden");
    }
    toast("自訂詞庫已儲存", "ok");
    return true;
  } catch (e) {
    toast(`儲存詞庫失敗：${e.message}`, "err", 5000);
    return false;
  }
}

// --- Settings & Model Manager Modal ---

function formatDownloadMeta(dl) {
  if (!dl) return "";
  const parts = [];
  if (dl.downloaded_str && dl.total_str) {
    parts.push(`${dl.downloaded_str} / ${dl.total_str}`);
  } else if (dl.downloaded_str && dl.downloaded_bytes > 0) {
    parts.push(`已下載 ${dl.downloaded_str}`);
  }
  if (dl.speed_str) parts.push(dl.speed_str);
  if (dl.eta_str && dl.status === "downloading") parts.push(`剩餘約 ${dl.eta_str}`);
  if (dl.total_files > 0 && dl.status === "downloading") {
    parts.push(`檔案 ${Math.min((dl.completed_files || 0) + 1, dl.total_files)}/${dl.total_files}`);
  }
  return parts.join(" · ");
}

function getEffectiveDownloadState(model) {
  const live = state.modelDownloads?.[model.id];
  if (live?.status && live.status !== "idle") return live;
  if (model.download?.status && model.download.status !== "idle") {
    return model.download;
  }
  return null;
}

async function triggerModelAction(endpoint, repoId, { errorPrefix = "操作失敗", reloadAfter = false } = {}) {
  try {
    const sep = endpoint.includes("?") ? "&" : "?";
    const res = await api(`${endpoint}${sep}repo_id=${encodeURIComponent(repoId)}`, { method: "POST" });
    if (res?.download) {
      state.modelDownloads[repoId] = res.download;
    }
    if (reloadAfter) {
      await reloadModelsHook();
    }
    if (!$("settingsModal")?.classList.contains("hidden")) {
      renderSettingsModal();
    }
    return res;
  } catch (e) {
    toast(`${errorPrefix}：${e.message}`, "err", 5000);
    return null;
  }
}

function renderModelList(containerId, list, { selectable = true, groupName = "", selectedId = null } = {}) {
  const el = $(containerId);
  if (!el) return;
  el.innerHTML = "";
  (list || []).forEach((m) => {
    const isSelected = selectable && m.id === selectedId;
    const dl = getEffectiveDownloadState(m);
    const dlStatus = !m.cached ? (dl?.status || "idle") : "completed";
    const hasPartial = !m.cached && ((m.partial_bytes || 0) > 0 || (dl?.downloaded_bytes || 0) > 0);
    const partialLabel =
      dl?.downloaded_str && (dl.downloaded_bytes || 0) > 0 ? dl.downloaded_str : (m.partial_size || "");
    const pct = Math.max(0, Math.min(100, Math.round((dl?.progress || 0) * 100)));

    const card = document.createElement("div");
    card.className = `model-card${isSelected ? " selected" : ""}${dlStatus === "downloading" ? " is-downloading" : ""}${dlStatus === "failed" ? " is-failed" : ""}`;
    card.dataset.modelCardId = m.id;
    card.dataset.dlStatus = dlStatus;

    const leftTag = selectable ? "label" : "div";
    const radioHtml = selectable
      ? `<input type="radio" name="${groupName}" value="${escapeHtml(m.id)}" ${isSelected ? "checked" : ""} />`
      : "";

    let statusPillHtml = `<span class="muted">${escapeHtml(m.size_hint)}</span>`;
    if (m.cached) {
      statusPillHtml = `<span class="model-cached">已下載 (${escapeHtml(m.cached_size || "")})</span>`;
    } else if (dlStatus === "downloading") {
      statusPillHtml = `<span class="model-status-pill is-downloading" data-dl-pill>下載中 ${pct}%</span>`;
    } else if (dlStatus === "paused") {
      statusPillHtml = `<span class="model-status-pill is-paused" data-dl-pill>已暫停 · 已保留 ${escapeHtml(partialLabel || "0 B")}</span>`;
    } else if (dlStatus === "failed") {
      statusPillHtml = `<span class="model-status-pill is-failed" data-dl-pill>下載中斷${partialLabel ? ` · 已保留 ${escapeHtml(partialLabel)}` : ""}</span>`;
    } else if (hasPartial) {
      statusPillHtml = `<span class="model-status-pill is-paused" data-dl-pill>未完成 · 已保留 ${escapeHtml(partialLabel)}</span>`;
    }

    let actionsHtml = "";
    if (m.cached) {
      actionsHtml = `
        <button type="button" class="btn btn-ghost btn-xs" disabled>已就緒</button>
        <button type="button" class="btn btn-danger-ghost btn-xs" data-del-model="${escapeHtml(m.id)}" title="刪除本機模型以釋放硬碟空間">🗑 刪除</button>
      `;
    } else if (dlStatus === "downloading") {
      actionsHtml = `
        <button type="button" class="btn btn-secondary btn-xs" data-dl-pause="${escapeHtml(m.id)}" title="暫停下載並保留已下載進度">⏸ 暫停</button>
      `;
    } else if (dlStatus === "paused" || (dlStatus !== "failed" && hasPartial)) {
      actionsHtml = `
        <button type="button" class="btn btn-primary btn-xs" data-dl-resume="${escapeHtml(m.id)}" title="從上次中斷位置繼續斷點續傳">▶ 繼續下載</button>
        <button type="button" class="btn btn-danger-ghost btn-xs" data-dl-clear="${escapeHtml(m.id)}" title="清除未完成下載暫存">清除暫存</button>
      `;
    } else if (dlStatus === "failed") {
      actionsHtml = `
        <button type="button" class="btn btn-primary btn-xs" data-dl-retry="${escapeHtml(m.id)}" title="保留已下載進度並重新連線續傳">🔄 重試下載</button>
        ${hasPartial ? `<button type="button" class="btn btn-danger-ghost btn-xs" data-dl-clear="${escapeHtml(m.id)}" title="清除未完成下載暫存">清除暫存</button>` : ""}
      `;
    } else {
      actionsHtml = `
        <button type="button" class="btn btn-secondary btn-xs" data-dl-start="${escapeHtml(m.id)}">預先下載</button>
      `;
    }

    const showProgressStrip = !m.cached && (dlStatus === "downloading" || dlStatus === "paused" || dlStatus === "failed");
    const progressStripHtml = showProgressStrip
      ? `
        <div class="model-dl-strip" data-dl-strip>
          <div class="model-dl-bar-row">
            <div class="progress-track model-dl-track">
              <div class="progress-fill${dlStatus === "paused" ? " is-paused" : ""}${dlStatus === "failed" ? " is-failed" : ""}" data-dl-fill style="width: ${pct}%"></div>
            </div>
            <span class="model-dl-pct mono" data-dl-pct>${pct}%</span>
          </div>
          <div class="model-dl-meta mono" data-dl-meta>${escapeHtml(formatDownloadMeta(dl))}</div>
          <div class="model-dl-msg${dlStatus === "failed" ? " is-error" : ""}" data-dl-msg>${escapeHtml(dl?.message || dl?.error || "")}</div>
        </div>
      `
      : "";

    card.innerHTML = `
      <div class="model-card-top">
        <${leftTag} class="model-card-left">
          ${radioHtml}
          <div>
            <div class="model-card-title">
              <span>${escapeHtml(m.name)}</span>
              ${m.badge ? `<span class="model-badge">${escapeHtml(m.badge)}</span>` : ""}
              ${statusPillHtml}
            </div>
            <div class="muted">${escapeHtml(m.description)}</div>
          </div>
        </${leftTag}>
        <div class="model-card-actions">${actionsHtml}</div>
      </div>
      ${progressStripHtml}
    `;

    if (selectable) {
      card.querySelector('input[type="radio"]')?.addEventListener("change", () => {
        el.querySelectorAll(".model-card").forEach((c) => {
          c.classList.remove("selected");
        });
        card.classList.add("selected");
      });
    }

    card.querySelector("[data-dl-start]")?.addEventListener("click", async (e) => {
      e.currentTarget.disabled = true;
      e.currentTarget.textContent = "啟動中...";
      await triggerModelAction("/api/models/download", m.id, { errorPrefix: "無法啟動下載" });
    });

    card.querySelector("[data-dl-pause]")?.addEventListener("click", async (e) => {
      e.currentTarget.disabled = true;
      e.currentTarget.textContent = "暫停中...";
      await triggerModelAction("/api/models/download/pause", m.id, { errorPrefix: "暫停失敗" });
    });

    card.querySelector("[data-dl-resume]")?.addEventListener("click", async (e) => {
      e.currentTarget.disabled = true;
      e.currentTarget.textContent = "續傳中...";
      await triggerModelAction("/api/models/download/resume", m.id, { errorPrefix: "續傳失敗" });
    });

    card.querySelector("[data-dl-retry]")?.addEventListener("click", async (e) => {
      e.currentTarget.disabled = true;
      e.currentTarget.textContent = "重試中...";
      await triggerModelAction("/api/models/download/resume", m.id, { errorPrefix: "重試失敗" });
    });

    card.querySelector("[data-dl-clear]")?.addEventListener("click", async (e) => {
      e.currentTarget.disabled = true;
      const res = await triggerModelAction("/api/models/download/cancel?cleanup=true", m.id, {
        errorPrefix: "清除暫存失敗",
        reloadAfter: true,
      });
      if (res) {
        delete state.modelDownloads[m.id];
        toast(`已清除未完成下載暫存${res.cleaned_bytes ? `（釋放 ${res.cleaned_size}）` : ""}`, "ok", 3500);
        renderSettingsModal();
      }
    });

    const delBtn = card.querySelector("[data-del-model]");
    if (delBtn) {
      delBtn.addEventListener("click", async () => {
        const sizeLabel = m.cached_size ? ` (${m.cached_size})` : "";
        const ok = await confirmDialog({
          title: "刪除本機 AI 模型",
          message: `確定刪除本機模型「${m.name}」${sizeLabel} 以釋放硬碟空間？\n之後如有需要，隨時可以一鍵重新下載。`,
          confirmText: "確定刪除",
          cancelText: "取消",
          danger: true,
        });
        if (!ok) return;
        delBtn.disabled = true;
        delBtn.textContent = "刪除中...";
        try {
          const res = await api(`/api/models/cache?repo_id=${encodeURIComponent(m.id)}`, { method: "DELETE" });
          delete state.modelDownloads[m.id];
          await reloadModelsHook();
          renderSettingsModal();
          toast(`已刪除模型並釋放 ${res.freed_size || "硬碟空間"}`, "ok", 4500);
        } catch (e) {
          toast(`刪除模型失敗：${e.message}`, "err", 5000);
          delBtn.disabled = false;
          delBtn.textContent = "🗑 刪除";
        }
      });
    }
    el.appendChild(card);
  });
}

export function handleModelDownloadEvent(data) {
  if (!data?.repo_id) return;
  const repoId = data.repo_id;
  const prevStatus = state.modelDownloads[repoId]?.status || "idle";
  state.modelDownloads[repoId] = data;

  const modalOpen = !$("settingsModal")?.classList.contains("hidden");
  if (!modalOpen) return;

  const card = document.querySelector(`[data-model-card-id="${CSS.escape(repoId)}"]`);
  if (!card || card.dataset.dlStatus !== data.status) {
    renderSettingsModal();
    return;
  }

  if (data.status === "downloading" && prevStatus === "downloading") {
    const pct = Math.max(0, Math.min(100, Math.round((data.progress || 0) * 100)));
    const fill = card.querySelector("[data-dl-fill]");
    const pctEl = card.querySelector("[data-dl-pct]");
    const pillEl = card.querySelector("[data-dl-pill]");
    const metaEl = card.querySelector("[data-dl-meta]");
    const msgEl = card.querySelector("[data-dl-msg]");
    if (fill) fill.style.width = `${pct}%`;
    if (pctEl) pctEl.textContent = `${pct}%`;
    if (pillEl) pillEl.textContent = `下載中 ${pct}%`;
    if (metaEl) metaEl.textContent = formatDownloadMeta(data);
    if (msgEl) msgEl.textContent = data.message || "";
  }
}

export async function openSettingsModal() {
  await reloadModelsHook();
  renderSettingsModal();
  $("settingsModal").classList.remove("hidden");
}

export function renderSettingsModal() {
  const s = state.settings;
  if (!s) return;

  const storage = state.models?.storage;
  const sumEl = $("modelStorageSummary");
  const pathEl = $("modelStoragePath");
  const clearAllBtn = $("btnClearAllModels");
  if (sumEl && storage) {
    sumEl.textContent = storage.cached_count > 0
      ? `已下載 ${storage.cached_count} 個本機 AI 模型 · 共佔用 ${storage.total_size}`
      : "目前尚未下載任何本機 AI 模型（佔用 0 B）";
  }
  if (pathEl && storage?.cache_dir) {
    pathEl.textContent = `儲存位置：${storage.cache_dir}`;
  }
  if (clearAllBtn) {
    clearAllBtn.disabled = !(storage?.cached_count > 0);
  }

  renderModelList("asrModelCards", state.models.asr_models, {
    selectable: true,
    groupName: "asr_model",
    selectedId: s.asr_model,
  });
  renderModelList("alignerModelCards", state.models.aligner_models, {
    selectable: false,
  });
  renderModelList("llmModelCards", state.models.llm_models, {
    selectable: true,
    groupName: "llm_model",
    selectedId: s.llm_model,
  });

  $("settingMaxChars").value = s.max_chars_per_line;
  $("settingSourceLang").value = s.default_source_language || "yue";
  $("settingDefaultStyle").value = s.default_target_style;
  $("settingProofread").value = s.enable_proofread === false ? "off" : (s.default_proofread_engine || "rules");
  $("settingDefaultEngine").value = s.default_convert_engine;
  if ($("settingHfEndpoint")) {
    $("settingHfEndpoint").value = s.hf_endpoint || "";
  }
  $("settingStripPunct").checked = s.strip_trailing_punct;
}

export function bindModalEvents({ loadModels } = {}) {
  if (typeof loadModels === "function") {
    reloadModelsHook = loadModels;
  }

  $("btnOpenGlossary").addEventListener("click", openGlossaryModal);
  $("btnEmptyGlossary").addEventListener("click", openGlossaryModal);
  $("glossaryUseBuiltin")?.addEventListener("change", () => {
    glossaryDirty = true;
  });
  $("glossaryHints")?.addEventListener("input", () => {
    glossaryDirty = true;
  });
  $("glossaryRulesList")?.addEventListener("input", () => {
    glossaryDirty = true;
  });
  $("glossaryRulesList")?.addEventListener("change", () => {
    glossaryDirty = true;
  });
  $("btnAddGlossaryRule").addEventListener("click", () => {
    const liveRows = collectRawGlossaryRowsFromModal();
    liveRows.push({ id: `r_${Date.now()}`, source: "", target: "", category: "自訂", enabled: true });
    glossaryDirty = true;
    renderGlossaryRules(liveRows);
  });
  $("btnSaveGlossary").addEventListener("click", () => saveGlossary({ closeOnSuccess: true }));
  $("btnExportGlossary").addEventListener("click", async () => {
    const exportBtn = $("btnExportGlossary");
    if (exportBtn?.disabled) return;
    if (glossaryDirty) {
      const ok = await confirmDialog({
        title: "詞庫有未儲存修改",
        message: "是否先儲存最新詞庫修改，再匯出 JSON？",
        confirmText: "儲存並匯出",
        cancelText: "取消",
        danger: false,
      });
      if (!ok) return;
      if (exportBtn) exportBtn.disabled = true;
      try {
        const saved = await saveGlossary({ closeOnSuccess: false });
        if (!saved) return;
      } finally {
        if (exportBtn) exportBtn.disabled = false;
      }
    }
    triggerGlossaryDownload();
  });
  $("btnImportGlossary").addEventListener("click", () => $("glossaryFileInput").click());
  $("glossaryFileInput").addEventListener("change", async (e) => {
    const f = e.target.files?.[0];
    if (!f) return;
    try {
      const parsed = JSON.parse(await f.text());
      $("glossaryUseBuiltin").checked = parsed.use_builtin_hk_fixes ?? true;
      $("glossaryHints").value = (parsed.prompt_hints || []).join("、");
      renderGlossaryRules(parsed.rules || []);
      glossaryDirty = true;
      toast("已載入詞庫 JSON，按「儲存詞庫設定」即可套用", "ok");
    } catch {
      toast("無效嘅詞庫 JSON 檔案", "err");
    }
    e.target.value = "";
  });

  $("btnOpenSettings").addEventListener("click", openSettingsModal);
  $("btnClearAllModels")?.addEventListener("click", async () => {
    const storage = state.models?.storage;
    if (!storage?.cached_count) return;
    const ok = await confirmDialog({
      title: "清空全部本機 AI 模型",
      message: `確定清空全部 ${storage.cached_count} 個已下載嘅本機 AI 模型（共釋放 ${storage.total_size}）？\n日後使用語音辨識或 AI 校對時會自動重新下載。`,
      confirmText: "清空全部模型",
      cancelText: "取消",
      danger: true,
    });
    if (!ok) return;
    const btn = $("btnClearAllModels");
    btn.disabled = true;
    btn.textContent = "清理中...";
    try {
      const res = await api("/api/models/cache/all", { method: "DELETE" });
      await reloadModelsHook();
      renderSettingsModal();
      toast(`已清空 ${res.deleted_count} 個模型，共釋放 ${res.freed_size} 硬碟空間！`, "ok", 5000);
    } catch (e) {
      toast(`清空模型失敗：${e.message}`, "err", 5000);
    } finally {
      btn.textContent = "🗑 清空全部模型";
      btn.disabled = !(state.models?.storage?.cached_count > 0);
    }
  });
  $("btnSaveSettings").addEventListener("click", async () => {
    if (!state.settings) return;
    const asr = document.querySelector('input[name="asr_model"]:checked')?.value || state.settings.asr_model;
    const llm = document.querySelector('input[name="llm_model"]:checked')?.value || state.settings.llm_model;
    const prSetting = $("settingProofread").value;
    const updated = {
      ...state.settings,
      asr_model: asr,
      llm_model: llm,
      max_chars_per_line: Math.max(6, Math.min(60, Number($("settingMaxChars").value) || 18)),
      default_source_language: $("settingSourceLang").value,
      default_target_style: $("settingDefaultStyle").value,
      enable_proofread: prSetting !== "off",
      default_proofread_engine: prSetting === "local_llm" ? "local_llm" : "rules",
      default_convert_engine: $("settingDefaultEngine").value,
      hf_endpoint: $("settingHfEndpoint") ? $("settingHfEndpoint").value : (state.settings.hf_endpoint || ""),
      strip_trailing_punct: $("settingStripPunct").checked,
    };
    try {
      state.settings = await api("/api/settings", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(updated),
      });
      syncQuickControlsFromSettings(state.settings);
      $("settingsModal").classList.add("hidden");
      toast("設定已儲存", "ok");
    } catch (e) {
      toast(`儲存設定失敗：${e.message}`, "err", 5000);
    }
  });

  document.querySelectorAll("[data-close-modal]").forEach((btn) => {
    btn.addEventListener("click", () => $(btn.dataset.closeModal).classList.add("hidden"));
  });
  document.querySelectorAll(".modal").forEach((m) => {
    if (m.id === "confirmModal") return;
    m.addEventListener("click", (e) => {
      if (e.target === m) m.classList.add("hidden");
    });
  });
}
