/* HKSRT · Hardsub MP4 Queue Sidebar, Dock Tabs & Subtitle File Export */

import { $, api, confirmDialog, escapeHtml, formatBytes, showBanner, state, toast } from "./state.js";
import { emit } from "./bus.js";
import { getStyleLabel } from "./cueUtils.js";
import { RESOLUTION_PRESETS, flushSaveBurnOptions, getBurnOptionsFromUI } from "./burnOptions.js";
import { flushSaveCues } from "./cueActions.js";
import { flushSaveTextOverlays } from "./overlays.js";

export async function loadBurnJobs() {
  try {
    state.burnJobs = await api("/api/burn-jobs");
  } catch {
    state.burnJobs = [];
  }
  renderBurnQueue();
}

export function upsertBurnJob(job) {
  if (!job) return;
  if (job.status === "cancelled") {
    state.burnJobs = state.burnJobs.filter((j) => j.id !== job.id);
    renderBurnQueue();
    return;
  }
  const idx = state.burnJobs.findIndex(
    (j) => j.id === job.id || (j.project_id === job.project_id && j.filename === job.filename)
  );
  if (idx >= 0) {
    state.burnJobs[idx] = { ...state.burnJobs[idx], ...job };
  } else {
    state.burnJobs.unshift(job);
  }
  renderBurnQueue();
}

export function renderBurnQueue() {
  const countEl = $("burnQueueCount");
  const container = $("burnQueueList");
  const clearBtn = $("btnClearBurned");
  if (!countEl || !container) return;

  const jobs = state.burnJobs || [];
  countEl.textContent = String(jobs.length);
  if (clearBtn) {
    const clearableCount = jobs.filter((j) => j.status === "completed" || j.status === "failed").length;
    clearBtn.disabled = clearableCount === 0;
  }

  if (!jobs.length) {
    container.innerHTML = `<div class="empty-hint empty-hint-sm">未有已燒錄或排隊中嘅硬字幕 MP4</div>`;
    return;
  }

  const resShort = Object.fromEntries(RESOLUTION_PRESETS.map((p) => [p.id, p.short || p.label]));

  container.innerHTML = "";
  jobs.forEach((job) => {
    const isRunning = job.status === "running";
    const isQueued = job.status === "queued";
    const isDone = job.status === "completed";
    const pct = Math.round((job.progress || 0) * 100);

    const statusBadge = isRunning
      ? `<span class="status-tag tag-running">燒錄中 ${pct}%</span>`
      : isQueued
        ? `<span class="status-tag tag-queued">排隊中</span>`
        : isDone
          ? `<span class="status-tag tag-completed">已完成</span>`
          : `<span class="status-tag tag-failed">失敗</span>`;

    const tagParts = [
      getStyleLabel(job.style, "short"),
      job.dimensions || resShort[job.resolution] || "",
      job.fps || "",
    ].filter(Boolean);

    const card = document.createElement("div");
    card.className = `burn-card ${isRunning ? "burn-running" : ""}`;
    card.innerHTML = `
      <div class="burn-card-top">
        <div class="burn-card-title" title="${escapeHtml(job.filename)}">${escapeHtml(job.filename)}</div>
        ${statusBadge}
      </div>
      <div class="burn-card-meta">
        <span>${escapeHtml(tagParts.join(" · "))}</span>
        <span class="mono">${isDone && job.size_bytes ? formatBytes(job.size_bytes) : escapeHtml(job.message || "")}</span>
      </div>
      ${isRunning ? `<div class="mini-progress"><div class="mini-progress-fill" style="width:${pct}%"></div></div>` : ""}
      <div class="burn-card-actions">
        ${isDone
          ? `<a class="burn-dl-link" href="/api/projects/${encodeURIComponent(job.project_id)}/hardsubs/${encodeURIComponent(job.filename)}" download="${escapeHtml(job.filename)}">⬇ 下載 MP4</a>`
          : isQueued
            ? `<button type="button" class="btn btn-ghost btn-xs" data-burn-cancel="${escapeHtml(job.id)}">取消排隊</button>`
            : `<span class="muted">${isRunning ? "背景處理中..." : ""}</span>`}
        ${!isRunning
          ? `<button type="button" class="icon-btn danger" data-burn-del="1" title="從隊列及磁碟刪除此 MP4">✕</button>`
          : ""}
      </div>
    `;

    card.querySelector(".burn-card-title").addEventListener("click", () => {
      if (job.project_id && job.project_id !== state.activeProjectId) {
        emit("project:select", { projectId: job.project_id });
      }
    });

    const cancelBtn = card.querySelector("[data-burn-cancel]");
    if (cancelBtn) {
      cancelBtn.addEventListener("click", async () => {
        try {
          await api(`/api/burn-jobs/${encodeURIComponent(job.id)}/cancel`, { method: "POST" });
          await loadBurnJobs();
          emit("burn:queue-synced");
          toast("已取消排隊中嘅燒錄任務", "info");
        } catch (e) {
          toast(`取消失敗：${e.message}`, "err");
        }
      });
    }

    const delBtn = card.querySelector("[data-burn-del]");
    if (delBtn) {
      delBtn.addEventListener("click", async () => {
        const ok = await confirmDialog({
          title: "刪除硬字幕影片",
          message: `確定刪除已匯出嘅「${job.filename}」？`,
          confirmText: "確定刪除",
          cancelText: "取消",
          danger: true,
        });
        if (!ok) return;
        try {
          await api(
            `/api/projects/${encodeURIComponent(job.project_id)}/hardsubs/${encodeURIComponent(job.filename)}`,
            { method: "DELETE" }
          );
          await loadBurnJobs();
          if (state.activeProjectId === job.project_id) {
            emit("project:select", { projectId: job.project_id, preservePlayback: true });
          }
          toast("已刪除硬字幕 MP4", "ok");
        } catch (e) {
          toast(`刪除失敗：${e.message}`, "err");
        }
      });
    }

    container.appendChild(card);
  });
}

export function renderHardsubOutputs(proj) {
  const wrap = $("hardsubOutputs");
  wrap.innerHTML = "";
  (proj.hardsub_outputs || []).forEach((item) => {
    const a = document.createElement("a");
    a.className = "hardsub-chip";
    a.href = `/api/projects/${proj.id}/hardsubs/${encodeURIComponent(item.filename)}`;
    a.download = item.filename;
    a.textContent = `⬇ ${item.filename} (${formatBytes(item.size_bytes)})`;
    wrap.appendChild(a);
  });
}

let burnSubmitInFlight = false;

export async function startBurnIn() {
  if (!state.activeProject || burnSubmitInFlight) return false;
  burnSubmitInFlight = true;
  const startBtn = $("btnStartBurnIn");
  if (startBtn) startBtn.disabled = true;
  try {
    await flushSaveCues();
    await flushSaveTextOverlays();
    await flushSaveBurnOptions();
    const payload = getBurnOptionsFromUI();
    payload.style = $("burnStyle").value;
    const res = await api(`/api/projects/${state.activeProject.id}/burn-in`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (res.job) upsertBurnJob(res.job);
    showBanner(0.05, "已加入硬字幕燒錄隊列...");
    toast("已加入硬字幕 MP4 燒錄隊列，完成後可直接下載", "info");
    return true;
  } catch (e) {
    toast(`燒錄失敗：${e.message}`, "err", 6000);
    return false;
  } finally {
    burnSubmitInFlight = false;
    if (startBtn && state.activeProject) {
      const mi = state.activeProject.media_info || {};
      const hasOv = (state.activeProject.text_overlays || []).some((o) => o.visible && (o.text || "").trim());
      startBtn.disabled = !mi.has_video || (!(state.activeProject.cues || []).length && !hasOv);
    }
  }
}

export function bindBurnQueueEvents() {
  document.querySelectorAll(".dock-tab").forEach((tab) => {
    tab.addEventListener("click", () => {
      document.querySelectorAll(".dock-tab").forEach((t) => {
        t.classList.remove("active");
      });
      tab.classList.add("active");
      $("dockExport").classList.toggle("hidden", tab.dataset.dock !== "export");
      $("dockHardsub").classList.toggle("hidden", tab.dataset.dock !== "hardsub");
      $("dockOverlays")?.classList.toggle("hidden", tab.dataset.dock !== "overlays");
    });
  });

  document.querySelectorAll("[data-export]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      if (!state.activeProject) return;
      await flushSaveCues();
      const fmt = btn.dataset.export;
      const url = `/api/projects/${state.activeProject.id}/export?fmt=${fmt}&style=${state.activeStyle}`;
      window.location.href = url;
    });
  });

  $("btnStartBurnIn").addEventListener("click", startBurnIn);

  $("btnClearBurned").addEventListener("click", async () => {
    const clearable = (state.burnJobs || []).filter((j) => j.status === "completed" || j.status === "failed");
    if (!clearable.length) return;
    const totalBytes = clearable.reduce((acc, j) => acc + (j.size_bytes || 0), 0);
    const sizeHint = totalBytes ? `，約 ${formatBytes(totalBytes)}` : "";
    const ok = await confirmDialog({
      title: "清空已完成硬字幕影片",
      message: `確定清空所有已燒錄完成嘅硬字幕 MP4（共 ${clearable.length} 條${sizeHint}）？\n進行中或排隊中嘅任務唔會受影響。`,
      confirmText: "確定清空",
      cancelText: "取消",
      danger: true,
    });
    if (!ok) return;
    try {
      const res = await api("/api/burn-jobs/completed", { method: "DELETE" });
      await loadBurnJobs();
      if (state.activeProjectId) {
        emit("project:select", { projectId: state.activeProjectId, preservePlayback: true });
      }
      const freed = res.freed_bytes ? `（釋放 ${formatBytes(res.freed_bytes)}）` : "";
      toast(`已清空 ${res.deleted_count} 條已燒錄影片${freed}`, "ok");
    } catch (e) {
      toast(`清空失敗：${e.message}`, "err");
    }
  });
}
