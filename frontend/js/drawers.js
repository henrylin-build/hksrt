/* HKSRT · Editor Drawers (Backups, Reference Script, Direct Translation, Find & Replace, Proofread Diff) */

import { $, api, confirmDialog, escapeHtml, formatDurationShort, formatFps, state, toast } from "./state.js";
import { emit, on } from "./bus.js";
import { createHistorySnapshot, pushUndoSnapshot } from "./history.js";
import { clearOpenHighlightPickers, renderCueList, syncStyleButtons } from "./cueList.js";
import { scheduleSaveBurnOptions, syncFontForStyle } from "./burnOptions.js";
import {
  flushSaveCues,
  flushSaveReferenceScript,
  triggerDirectTranslate,
  triggerProofread,
} from "./cueActions.js";

// --- Reference Script Drawer ---

export function updateRefScriptIndicator() {
  const input = $("referenceScriptInput");
  const btn = $("btnToggleRefScript");
  const countEl = $("refScriptCount");
  const txt = (input?.value || "").trim();
  if (countEl) {
    const words = txt ? txt.split(/\s+/).filter(Boolean).length : 0;
    const asciiCount = Array.from(txt).filter((ch) => ch.charCodeAt(0) <= 0x7f).length;
    const isMostlyAscii = txt && asciiCount / txt.length > 0.7;
    countEl.textContent = txt ? (isMostlyAscii ? `${words} words` : `${txt.length} 字`) : "0 字";
  }
  if (btn) {
    btn.classList.toggle("has-ref-script", Boolean(txt));
    btn.textContent = txt ? "📄 參考原稿 ✓" : "📄 參考原稿";
  }
}

export function loadReferenceScriptIntoUI(text) {
  const input = $("referenceScriptInput");
  if (input) input.value = text || "";
  updateRefScriptIndicator();
}

export function scheduleSaveReferenceScript() {
  if (!state.activeProject) return;
  const text = ($("referenceScriptInput")?.value || "").trim();
  state.activeProject.reference_script = text;
  updateRefScriptIndicator();
  if (state.refScriptSaveTimer) clearTimeout(state.refScriptSaveTimer);
  state.refScriptSaveTimer = setTimeout(flushSaveReferenceScript, 500);
}

// --- Proofread Diff Banner ---

export function renderProofreadBanner(changes) {
  const banner = $("proofreadBanner");
  const summary = $("proofreadSummary");
  const list = $("proofreadDiffList");
  const toggleBtn = $("btnToggleProofreadDiff");
  if (!banner || !summary || !list) return;

  if (!changes?.length) {
    banner.classList.add("hidden");
    list.classList.add("hidden");
    list.innerHTML = "";
    return;
  }

  summary.textContent = `✨ 文字校對已自動修正 ${changes.length} 處錯字（可按 ⌘Z 復原）`;
  list.innerHTML = changes
    .map(
      (ch) => `
      <div class="proofread-diff-item">
        <span class="mono muted">#${ch.index}</span>
        <span class="diff-before">${escapeHtml(ch.before)}</span>
        <span class="muted">→</span>
        <span class="diff-after">${escapeHtml(ch.after)}</span>
      </div>`
    )
    .join("");
  toggleBtn.textContent = list.classList.contains("hidden") ? "展開修正明細" : "收合明細";
  banner.classList.remove("hidden");
}

// --- Automatic Subtitle Backup & Restore Drawer ---

function formatBackupTime(iso) {
  if (!iso) return "";
  try {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return iso;
    const pad = (n) => String(n).padStart(2, "0");
    return `${pad(d.getMonth() + 1)}/${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
  } catch {
    return iso;
  }
}

export async function loadAndRenderBackups() {
  const listEl = $("backupsList");
  if (!listEl || !state.activeProject) return;
  listEl.innerHTML = `<div class="muted" style="font-size:12px;">載入備份列表中...</div>`;
  try {
    const res = await api(`/api/projects/${state.activeProject.id}/backups`);
    const backups = res.backups || [];
    if (!backups.length) {
      listEl.innerHTML = `<div class="muted" style="font-size:12px;">暫無歷史備份（每次重新辨識、校對、翻譯、轉換或匯入字幕前，系統都會自動備份目前版本）。</div>`;
      return;
    }
    listEl.innerHTML = "";
    backups.forEach((bak) => {
      const row = document.createElement("div");
      row.className = "backup-item";
      row.innerHTML = `
        <div class="backup-meta">
          <div class="backup-top-line">
            <strong>${escapeHtml(bak.reason)}</strong>
            <span class="mono muted">${escapeHtml(formatBackupTime(bak.created_at))} · ${bak.cue_count} 句</span>
          </div>
          ${bak.sample ? `<div class="backup-sample muted">${escapeHtml(bak.sample)}</div>` : ""}
        </div>
        <button type="button" class="btn btn-secondary btn-xs">還原</button>
      `;
      row.querySelector("button").addEventListener("click", async () => {
        const ok = await confirmDialog({
          title: "還原字幕備份",
          message: `確定還原至「${bak.reason}（${formatBackupTime(bak.created_at)}）」？\n目前字幕會先自動備份，唔會遺失。`,
          confirmText: "確定還原",
          cancelText: "取消",
          danger: false,
        });
        if (!ok) return;
        await flushSaveCues();
        const beforeSnap = createHistorySnapshot();
        try {
          const out = await api(
            `/api/projects/${state.activeProject.id}/backups/${encodeURIComponent(bak.id)}/restore`,
            { method: "POST" }
          );
          pushUndoSnapshot(`還原備份：${bak.reason}`, beforeSnap);
          state.activeProject = out.project;
          state.activeStyle = out.project.active_style || state.activeStyle;
          clearOpenHighlightPickers();
          const mi = out.project.media_info || {};
          const fpsText = mi.has_video && mi.fps ? ` · ${formatFps(mi.fps)}` : "";
          const resText = mi.has_video && mi.width ? `${mi.width}×${mi.height}${fpsText}` : "純音訊";
          if ($("stageMeta")) {
            $("stageMeta").textContent = `${out.project.original_filename} · ${formatDurationShort(mi.duration)} · ${resText} · ${out.project.cues.length} 句字幕`;
          }
          const hasOv = (out.project.text_overlays || []).some((o) => o.visible && (o.text || "").trim());
          if ($("btnStartBurnIn")) {
            $("btnStartBurnIn").disabled = !mi.has_video || (!out.project.cues.length && !hasOv);
          }
          if (syncFontForStyle(state.activeStyle)) scheduleSaveBurnOptions();
          syncStyleButtons();
          renderCueList();
          emit("waveform:draw");
          emit("overlay:update", { immediateExact: true });
          emit("projects:reload");
          await loadAndRenderBackups();
          toast(`已還原至「${bak.reason}」（可按 ⌘Z 復原）`, "ok", 4500);
        } catch (e) {
          toast(`還原備份失敗：${e.message}`, "err", 5000);
        }
      });
      listEl.appendChild(row);
    });
  } catch (e) {
    listEl.innerHTML = `<div class="muted" style="font-size:12px;">無法讀取備份：${escapeHtml(e.message)}</div>`;
  }
}

export function bindDrawerEvents() {
  on("proofread:banner", renderProofreadBanner);

  $("btnToggleProofreadDiff").addEventListener("click", () => {
    const list = $("proofreadDiffList");
    const isHidden = list.classList.toggle("hidden");
    $("btnToggleProofreadDiff").textContent = isHidden ? "展開修正明細" : "收合明細";
  });
  $("btnCloseProofreadBanner").addEventListener("click", () => {
    $("proofreadBanner").classList.add("hidden");
  });

  $("btnToggleBackups")?.addEventListener("click", () => {
    const bar = $("backupsBar");
    if (!bar) return;
    const willShow = bar.classList.contains("hidden");
    bar.classList.toggle("hidden");
    if (willShow) loadAndRenderBackups();
  });
  $("btnCloseBackups")?.addEventListener("click", () => $("backupsBar")?.classList.add("hidden"));

  $("btnToggleTranslate").addEventListener("click", () => {
    $("translateBar").classList.toggle("hidden");
  });
  $("btnCloseTranslate").addEventListener("click", () => $("translateBar").classList.add("hidden"));
  $("translateTargetLang").addEventListener("change", () => {
    const isCustom = $("translateTargetLang").value === "custom";
    $("translateCustomLang").classList.toggle("hidden", !isCustom);
    if (isCustom) $("translateCustomLang").focus();
  });
  $("translateCustomLang").addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      triggerDirectTranslate();
    }
  });
  $("btnRunTranslate").addEventListener("click", triggerDirectTranslate);

  $("btnToggleRefScript").addEventListener("click", () => {
    $("referenceScriptBar").classList.toggle("hidden");
    if (!$("referenceScriptBar").classList.contains("hidden")) $("referenceScriptInput").focus();
  });
  $("btnCloseRefScript").addEventListener("click", () => $("referenceScriptBar").classList.add("hidden"));
  $("referenceScriptInput").addEventListener("input", scheduleSaveReferenceScript);
  $("btnClearRefScript").addEventListener("click", async () => {
    $("referenceScriptInput").value = "";
    updateRefScriptIndicator();
    await flushSaveReferenceScript();
    toast("已清空參考原稿", "ok");
  });
  $("btnProofreadWithScript").addEventListener("click", () => {
    triggerProofread({ forceEngine: "local_llm" });
  });

  $("btnToggleFind").addEventListener("click", () => {
    $("findReplaceBar").classList.toggle("hidden");
    if (!$("findReplaceBar").classList.contains("hidden")) $("findInput").focus();
  });
  $("btnCloseFind").addEventListener("click", () => $("findReplaceBar").classList.add("hidden"));
  $("btnDoReplace").addEventListener("click", async () => {
    if (!state.activeProject) return;
    const findText = $("findInput").value;
    if (!findText) return;
    await flushSaveCues();
    const beforeSnap = createHistorySnapshot();
    try {
      const res = await api(`/api/projects/${state.activeProject.id}/find-replace`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          find_text: findText,
          replace_text: $("replaceInput").value,
          target_field: "all",
        }),
      });
      if (res.replaced_count > 0) {
        pushUndoSnapshot("全部取代", beforeSnap);
      }
      state.activeProject = res.project;
      renderCueList();
      emit("overlay:update");
      toast(`已取代 ${res.replaced_count} 處`, "ok");
    } catch (e) {
      toast(`取代失敗：${e.message}`, "err");
    }
  });
}
