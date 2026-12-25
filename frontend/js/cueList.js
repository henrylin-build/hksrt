/* HKSRT · Cue List Rendering, Empty-Track Hint & O(1) Single-Card Highlight Picker */

import {
  $,
  autoResizeTextarea,
  escapeHtml,
  formatTime,
  parseTimeInput,
  state,
  toast,
} from "./state.js";
import { emit, on } from "./bus.js";
import { getStyleLabel, resolveCueLines } from "./cueUtils.js";
import { pushUndoSnapshot, recordTypingBurst, resetEditBursts } from "./history.js";

const openHighlightPickerIds = new Set();

export function clearOpenHighlightPickers() {
  openHighlightPickerIds.clear();
}

export function populateTranslationLanguages(languages) {
  const sel = $("translateTargetLang");
  if (!sel || !Array.isArray(languages) || !languages.length) return;
  const prev = sel.value || "ja";
  sel.innerHTML = "";
  languages.forEach((lang) => {
    const opt = document.createElement("option");
    opt.value = lang.code;
    opt.textContent = lang.label;
    sel.appendChild(opt);
  });
  const customOpt = document.createElement("option");
  customOpt.value = "custom";
  customOpt.textContent = "自訂語言...";
  sel.appendChild(customOpt);
  if (Array.from(sel.options).some((o) => o.value === prev)) {
    sel.value = prev;
  } else if (Array.from(sel.options).some((o) => o.value === "ja")) {
    sel.value = "ja";
  }
}

export function syncStyleButtons() {
  const proj = state.activeProject;
  const trLang = (proj?.translated_language || "").trim();
  const hasTranslated = Boolean(
    trLang ||
    (proj?.cues || []).some((c) => (c.translated_text || "").trim()) ||
    state.activeStyle === "translated" ||
    state.activeStyle === "source_translated"
  );
  const trBtn = $("segBtnTranslated");
  const stBtn = $("segBtnSourceTranslated");
  if (trBtn) {
    trBtn.classList.toggle("hidden", !hasTranslated);
    trBtn.textContent = trLang || "譯文";
  }
  if (stBtn) {
    stBtn.classList.toggle("hidden", !hasTranslated);
    stBtn.textContent = trLang ? `原文+${trLang}` : "原文+譯文";
  }

  document.querySelectorAll(".seg-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.style === state.activeStyle);
  });

  let exportLabel = getStyleLabel(state.activeStyle, "name");
  if (state.activeStyle === "translated" && trLang) {
    exportLabel = `對譯字幕（${trLang}）`;
  } else if (state.activeStyle === "source_translated" && trLang) {
    exportLabel = `雙語對譯（原文 + ${trLang}）`;
  }
  $("exportStyleLabel").textContent = exportLabel;
  if ($("burnStyle")) {
    const trOpt = $("burnStyle").querySelector('option[value="translated"]');
    const stOpt = $("burnStyle").querySelector('option[value="source_translated"]');
    if (trOpt) trOpt.textContent = trLang ? `純譯文 (${trLang})` : "指定對譯語言（純譯文）";
    if (stOpt) stOpt.textContent = trLang ? `雙語對譯（原文 / ${trLang}）` : "雙語對譯（上原文 / 下譯文）";
    $("burnStyle").value = state.activeStyle;
  }
}

function getPrimaryCueTextForStyle(cue, proj) {
  return resolveCueLines(cue, state.activeStyle, proj?.source_language || "yue").primary;
}

function extractClickableTokens(text) {
  const clean = (text || "").trim();
  if (!clean) return [];
  const out = [];
  const seen = new Set();
  const push = (t) => {
    const s = t.trim().replace(/^[.,!?;:'"()[\]「」『』，。！？、]+|[.,!?;:'"()[\]「」『』，。！？、]+$/g, "");
    if (!s || seen.has(s.toLowerCase())) return;
    seen.add(s.toLowerCase());
    out.push(s);
  };
  const re = /[A-Za-z0-9$€£¥]+(?:['\-_.,%][A-Za-z0-9%]+)*|[\u3400-\u9fff]{1,2}/g;
  for (const m of clean.matchAll(re)) {
    push(m[0]);
  }
  return out;
}

export function updateClearHighlightsButton() {
  const btn = $("btnClearHighlights");
  if (!btn) return;
  const hasAny = (state.activeProject?.cues || []).some((c) => (c.highlights || []).length > 0);
  btn.classList.toggle("hidden", !hasAny);
}

function buildCueCardElement(cue, idx, proj) {
  const cueHighlights = Array.isArray(cue.highlights) ? cue.highlights : [];
  const card = document.createElement("div");
  card.className = `cue-card ${cue.id === state.activeCueId ? "active-cue" : ""}`;
  card.dataset.cueId = cue.id;

  const top = document.createElement("div");
  top.className = "cue-top";
  top.innerHTML = `
    <span class="cue-index mono" title="點擊跳轉至此句">#${idx + 1}</span>
    <div class="cue-times">
      <button class="icon-btn" data-act="nudge-start-minus" title="開始時間 -0.1s">−</button>
      <input type="text" class="time-input" data-field="start" value="${formatTime(cue.start)}" />
      <button class="icon-btn" data-act="nudge-start-plus" title="開始時間 +0.1s">+</button>
      <span class="muted">→</span>
      <button class="icon-btn" data-act="nudge-end-minus" title="結束時間 -0.1s">−</button>
      <input type="text" class="time-input" data-field="end" value="${formatTime(cue.end)}" />
      <button class="icon-btn" data-act="nudge-end-plus" title="結束時間 +0.1s">+</button>
    </div>
    <div class="cue-actions">
      <button class="icon-btn ${cueHighlights.length ? "hl-active" : ""}" data-act="toggle-hl" title="手動標記或微調此句嘅重點轉色字（亦可在輸入框反白字詞後按此）">🎯${cueHighlights.length ? ` ${cueHighlights.length}` : ""}</button>
      <button class="icon-btn" data-act="split" title="將此句分割為兩句">分割</button>
      ${idx < proj.cues.length - 1 ? `<button class="icon-btn" data-act="merge" title="與下一句合併">合併</button>` : ""}
      <button class="icon-btn danger" data-act="delete" title="刪除此句">✕</button>
    </div>
  `;

  top.querySelector(".cue-index").addEventListener("click", () => {
    emit("player:seek", { time: cue.start });
  });

  top.querySelectorAll(".time-input").forEach((inp) => {
    inp.addEventListener("change", () => {
      pushUndoSnapshot("調整字幕時間");
      const val = parseTimeInput(inp.value, cue[inp.dataset.field]);
      cue[inp.dataset.field] = Number(val.toFixed(3));
      if (cue.end <= cue.start + 0.05) cue.end = Number((cue.start + 0.2).toFixed(3));
      const startInp = top.querySelector('[data-field="start"]');
      const endInp = top.querySelector('[data-field="end"]');
      if (startInp) startInp.value = formatTime(cue.start);
      if (endInp) endInp.value = formatTime(cue.end);
      emit("cues:save");
      emit("waveform:draw");
      emit("overlay:update");
    });
  });

  top.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-act]");
    if (!btn) return;
    const act = btn.dataset.act;
    if (act === "nudge-start-minus") {
      pushUndoSnapshot("微調字幕時間");
      cue.start = Math.max(0, Number((cue.start - 0.1).toFixed(3)));
      top.querySelector('[data-field="start"]').value = formatTime(cue.start);
      emit("cues:save");
      emit("waveform:draw");
      emit("overlay:update");
    } else if (act === "nudge-start-plus") {
      pushUndoSnapshot("微調字幕時間");
      cue.start = Math.min(cue.end - 0.08, Number((cue.start + 0.1).toFixed(3)));
      top.querySelector('[data-field="start"]').value = formatTime(cue.start);
      emit("cues:save");
      emit("waveform:draw");
      emit("overlay:update");
    } else if (act === "nudge-end-minus") {
      pushUndoSnapshot("微調字幕時間");
      cue.end = Math.max(cue.start + 0.08, Number((cue.end - 0.1).toFixed(3)));
      top.querySelector('[data-field="end"]').value = formatTime(cue.end);
      emit("cues:save");
      emit("waveform:draw");
      emit("overlay:update");
    } else if (act === "nudge-end-plus") {
      pushUndoSnapshot("微調字幕時間");
      cue.end = Number((cue.end + 0.1).toFixed(3));
      top.querySelector('[data-field="end"]').value = formatTime(cue.end);
      emit("cues:save");
      emit("waveform:draw");
      emit("overlay:update");
    } else if (act === "toggle-hl") {
      const activeTa = card.querySelector("textarea.cue-textarea");
      const selected = activeTa && activeTa.selectionEnd > activeTa.selectionStart
        ? activeTa.value.slice(activeTa.selectionStart, activeTa.selectionEnd).trim()
        : "";
      if (selected) {
        toggleCueHighlightTerm(cue, selected);
      } else {
        if (openHighlightPickerIds.has(cue.id)) openHighlightPickerIds.delete(cue.id);
        else openHighlightPickerIds.add(cue.id);
        rerenderCueCard(cue.id);
      }
    } else if (act === "split") {
      pushUndoSnapshot("分割字幕");
      emit("cues:split", { idx });
    } else if (act === "merge") {
      pushUndoSnapshot("合併字幕");
      emit("cues:merge", { idx });
    } else if (act === "delete") {
      pushUndoSnapshot("刪除字幕");
      openHighlightPickerIds.delete(cue.id);
      proj.cues.splice(idx, 1);
      renderCueList();
      emit("cues:save");
      emit("waveform:draw");
      emit("overlay:update");
    }
  });

  const fields = document.createElement("div");
  fields.className = "cue-fields";

  const addField = (fieldKey, tagText, tagCls, placeholder) => {
    const row = document.createElement("div");
    row.className = "cue-field-row";
    if (tagText) {
      const tag = document.createElement("span");
      tag.className = `cue-tag ${tagCls}`;
      tag.textContent = tagText;
      row.appendChild(tag);
    }
    const ta = document.createElement("textarea");
    ta.className = "cue-textarea";
    ta.rows = 1;
    ta.placeholder = placeholder;
    ta.value = cue[fieldKey] || "";
    ta.addEventListener("focus", () => {
      resetEditBursts();
      if ($("videoPlayer").paused) emit("player:seek", { time: cue.start, autoplay: false });
    });
    ta.addEventListener("blur", () => {
      state.typingBurstActive = false;
    });
    ta.addEventListener("input", () => {
      recordTypingBurst("編輯字幕內容");
      cue[fieldKey] = ta.value;
      autoResizeTextarea(ta);
      emit("cues:save");
      emit("overlay:update");
    });
    row.appendChild(ta);
    fields.appendChild(row);
    requestAnimationFrame(() => autoResizeTextarea(ta));
  };

  if (state.activeStyle === "spoken") {
    addField("spoken_text", "", "", "輸入香港廣東話口語字幕...");
  } else if (state.activeStyle === "written") {
    addField("written_text", "", "", "輸入港式書面語字幕...");
  } else if (state.activeStyle === "english") {
    addField("english_text", "", "", "Enter English subtitle...");
  } else if (state.activeStyle === "translated") {
    const trLabel = proj.translated_language || "譯文";
    addField("translated_text", trLabel, "cue-tag-translated", `輸入${trLabel}字幕...`);
  } else if (state.activeStyle === "source_translated") {
    const trLabel = proj.translated_language || "譯文";
    if (proj.source_language === "en") {
      addField("english_text", "英文", "cue-tag-english", "English subtitle...");
    } else {
      addField("spoken_text", "原文", "cue-tag-spoken", "原字幕...");
    }
    addField("translated_text", trLabel, "cue-tag-translated", `輸入${trLabel}對譯字幕...`);
  } else if (state.activeStyle === "spoken_en") {
    addField("spoken_text", "口語", "cue-tag-spoken", "廣東話口語（粵文）...");
    addField("english_text", "英文", "cue-tag-english", "English subtitle...");
  } else if (state.activeStyle === "written_en") {
    addField("written_text", "書面", "cue-tag-written", "港式書面語...");
    addField("english_text", "英文", "cue-tag-english", "English subtitle...");
  } else {
    addField("spoken_text", "口語", "cue-tag-spoken", "廣東話口語（粵文）...");
    addField("written_text", "書面", "cue-tag-written", "港式書面語...");
  }

  card.appendChild(top);
  card.appendChild(fields);

  if (cueHighlights.length) {
    const hlBar = document.createElement("div");
    hlBar.className = "cue-highlights-bar";
    cueHighlights.forEach((term) => {
      const chip = document.createElement("span");
      chip.className = "hl-chip";
      chip.innerHTML = `<span>${escapeHtml(term)}</span><button type="button" title="移除重點標記">×</button>`;
      chip.querySelector("button").addEventListener("click", () => toggleCueHighlightTerm(cue, term));
      hlBar.appendChild(chip);
    });
    card.appendChild(hlBar);
  }

  if (openHighlightPickerIds.has(cue.id)) {
    const picker = document.createElement("div");
    picker.className = "hl-token-picker";
    const tokenList = document.createElement("div");
    tokenList.className = "hl-token-list";
    const cueTxt = getPrimaryCueTextForStyle(cue, proj);
    const tokens = extractClickableTokens(cueTxt);
    tokens.forEach((tok) => {
      const isActive = cueHighlights.some((h) => h.toLowerCase() === tok.toLowerCase());
      const b = document.createElement("button");
      b.type = "button";
      b.className = `hl-token-btn ${isActive ? "active" : ""}`;
      b.textContent = tok;
      b.addEventListener("click", () => toggleCueHighlightTerm(cue, tok));
      tokenList.appendChild(b);
    });
    picker.appendChild(tokenList);

    const customRow = document.createElement("div");
    customRow.className = "hl-custom-row";
    customRow.innerHTML = `
      <input type="text" placeholder="自訂詞組（如：Greater China、約會完）按 Enter 加入" />
      <button type="button" class="btn btn-secondary btn-xs">+ 標記</button>
    `;
    const customInp = customRow.querySelector("input");
    const addCustom = () => {
      const val = customInp.value.trim();
      if (!val) return;
      toggleCueHighlightTerm(cue, val);
    };
    customRow.querySelector("button").addEventListener("click", addCustom);
    customInp.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        addCustom();
      }
    });
    picker.appendChild(customRow);
    card.appendChild(picker);
  }

  return card;
}

/** O(1) targeted single-card replacement so toggling highlight chips never rebuilds 500+ cue DOM nodes. */
export function rerenderCueCard(cueId) {
  const proj = state.activeProject;
  const container = $("cueList");
  if (!proj || !container) return;
  const idx = proj.cues.findIndex((c) => c.id === cueId);
  if (idx < 0) return;
  const existing = container.querySelector(`.cue-card[data-cue-id="${CSS.escape(cueId)}"]`);
  if (!existing) {
    renderCueList();
    return;
  }
  const fresh = buildCueCardElement(proj.cues[idx], idx, proj);
  existing.replaceWith(fresh);
  updateClearHighlightsButton();
}

export function toggleCueHighlightTerm(cue, term) {
  const clean = (term || "").trim();
  if (!clean) return;
  pushUndoSnapshot("調整重點強調詞");
  const list = Array.isArray(cue.highlights) ? [...cue.highlights] : [];
  const idx = list.findIndex((h) => h.toLowerCase() === clean.toLowerCase());
  if (idx >= 0) {
    list.splice(idx, 1);
  } else {
    list.push(clean);
  }
  cue.highlights = list;
  rerenderCueCard(cue.id);
  emit("cues:save");
  emit("overlay:update", { immediateExact: true });
}

export function renderCueList() {
  const container = $("cueList");
  const proj = state.activeProject;
  updateClearHighlightsButton();
  if (!proj) {
    container.innerHTML = `<div class="empty-hint">選擇或上傳影片後，字幕會顯示喺呢度。</div>`;
    return;
  }
  if (!proj.cues.length) {
    const isBusy = ["queued", "extracting", "transcribing", "postprocessing", "proofreading", "converting"].includes(proj.status);
    const langLabel = proj.source_language === "en" ? "英文" : "香港廣東話";
    if (isBusy) {
      container.innerHTML = `<div class="empty-hint">正喺本機辨識及校對${langLabel}字幕，請稍候...</div>`;
    } else {
      container.innerHTML = `
        <div class="empty-hint empty-cue-cta">
          <div class="empty-cue-title">影片已上傳，尚未開始語音辨識</div>
          <div class="muted">可先喺左側選好「原聲語言／模型／風格」或貼上「📄 參考原稿」，準備好就按下方按鈕開始辨識；亦可直接「⬆ 匯入 SRT/VTT」或按「+ 新增」。</div>
          <button type="button" class="btn btn-primary btn-sm" data-act="start-transcribe">✨ 開始辨識字幕</button>
        </div>
      `;
      container.querySelector('[data-act="start-transcribe"]')?.addEventListener("click", () => {
        emit("project:transcribe");
      });
    }
    return;
  }

  container.innerHTML = "";

  const trackMeta = {
    spoken_text: { label: "粵語口語", style: "spoken" },
    written_text: { label: "港式書面語", style: "written" },
    english_text: { label: "英文字幕", style: "english" },
    translated_text: { label: proj.translated_language || "譯文", style: "translated" },
  };
  const visibleFields = (() => {
    if (state.activeStyle === "spoken") return ["spoken_text"];
    if (state.activeStyle === "written") return ["written_text"];
    if (state.activeStyle === "english") return ["english_text"];
    if (state.activeStyle === "translated") return ["translated_text"];
    if (state.activeStyle === "source_translated") {
      return [proj.source_language === "en" ? "english_text" : "spoken_text", "translated_text"];
    }
    if (state.activeStyle === "spoken_en") return ["spoken_text", "english_text"];
    if (state.activeStyle === "written_en") return ["written_text", "english_text"];
    return ["spoken_text", "written_text"];
  })();
  const fieldHasContent = (f) => proj.cues.some((c) => (c[f] || "").trim().length > 0);
  const emptyVisibleField = visibleFields.find((f) => !fieldHasContent(f));
  if (emptyVisibleField) {
    const donorOrder = ["english_text", "spoken_text", "written_text", "translated_text"].filter(
      (f) => f !== emptyVisibleField
    );
    const donorField = donorOrder.find((f) => fieldHasContent(f));
    if (donorField) {
      const emptyInfo = trackMeta[emptyVisibleField];
      const donorInfo = trackMeta[donorField];
      let directDirection = null;
      let directBtnLabel = "";
      if (emptyVisibleField === "english_text" && (donorField === "spoken_text" || donorField === "written_text")) {
        directDirection = "to_english";
        directBtnLabel = `🌐 直接將「${donorInfo.label}」翻譯成英文（免重新辨識）`;
      } else if (emptyVisibleField === "written_text" && donorField === "spoken_text") {
        directDirection = "spoken_to_written";
        directBtnLabel = "✨ 直接由現有口語轉書面語（免重新辨識）";
      } else if (emptyVisibleField === "written_text" && donorField === "english_text") {
        directDirection = "english_to_written";
        directBtnLabel = "🌐 直接將「英文字幕」翻譯成港式書面語";
      } else if (emptyVisibleField === "spoken_text" && donorField === "english_text") {
        directDirection = "english_to_spoken";
        directBtnLabel = "🌐 直接將「英文字幕」翻譯成粵語口語";
      } else if (emptyVisibleField === "spoken_text" && donorField === "written_text") {
        directDirection = "written_to_spoken";
        directBtnLabel = "✨ 直接由現有書面語轉口語";
      }

      const hintBar = document.createElement("div");
      hintBar.className = "track-hint-banner";
      hintBar.innerHTML = `
        <div class="track-hint-text">
          💡「<strong>${escapeHtml(emptyInfo.label)}</strong>」軌道暫時空白 — 你已修改嘅字幕仍安全保存喺「<strong>${escapeHtml(donorInfo.label)}</strong>」軌道，無須重新辨識影片。
        </div>
        <div class="track-hint-actions">
          ${directDirection ? `<button type="button" class="btn btn-primary btn-xs" data-act="direct-convert">${escapeHtml(directBtnLabel)}</button>` : ""}
          <button type="button" class="btn btn-secondary btn-xs" data-act="copy-donor">複製「${escapeHtml(donorInfo.label)}」到此軌道</button>
          <button type="button" class="btn btn-ghost btn-xs" data-act="jump-donor">切回「${escapeHtml(donorInfo.label)}」</button>
        </div>
      `;
      if (directDirection) {
        hintBar.querySelector('[data-act="direct-convert"]').addEventListener("click", () => {
          emit("cues:convert", { direction: directDirection });
        });
      }
      hintBar.querySelector('[data-act="copy-donor"]').addEventListener("click", () => {
        pushUndoSnapshot(`複製${donorInfo.label}至${emptyInfo.label}`);
        proj.cues.forEach((c) => {
          if (!(c[emptyVisibleField] || "").trim() && (c[donorField] || "").trim()) {
            c[emptyVisibleField] = c[donorField];
          }
        });
        renderCueList();
        emit("cues:save");
        emit("overlay:update", { immediateExact: true });
        toast(`已將「${donorInfo.label}」複製到「${emptyInfo.label}」軌道（原軌道保持不變）`, "ok", 4000);
      });
      hintBar.querySelector('[data-act="jump-donor"]').addEventListener("click", () => {
        state.activeStyle = donorInfo.style;
        emit("style:sync-font", { style: state.activeStyle });
        syncStyleButtons();
        renderCueList();
        emit("overlay:update", { immediateExact: true });
      });
      container.appendChild(hintBar);
    }
  }

  proj.cues.forEach((cue, idx) => {
    container.appendChild(buildCueCardElement(cue, idx, proj));
  });
}

export function bindCueListEvents() {
  on("history:applied", () => {
    syncStyleButtons();
    renderCueList();
  });
  on("cues:render", renderCueList);
  on("style:sync-buttons", syncStyleButtons);

  document.querySelectorAll(".seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.activeStyle = btn.dataset.style;
      emit("style:sync-font", { style: state.activeStyle, save: true });
      syncStyleButtons();
      renderCueList();
      emit("overlay:update", { immediateExact: true });
      if (state.activeProject) emit("cues:save");
    });
  });
}
