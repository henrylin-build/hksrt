/* HKSRT · Canonical 8-Mode Cue Text Resolver & Shared Style Metadata Helpers */

import { STYLE_NAMES, escapeHtml, state } from "./state.js";
import { on } from "./bus.js";

const ACTIVE_CUE_BINARY_THRESHOLD = 32;

const activeCueIndex = {
  cues: null,
  len: 0,
  isSorted: true,
  maxEnd: new Float64Array(0),
  dirty: true,
};

export function invalidateActiveCueIndex() {
  activeCueIndex.dirty = true;
}

on("cues:save", invalidateActiveCueIndex);
on("cues:render", invalidateActiveCueIndex);
on("waveform:draw", invalidateActiveCueIndex);
on("history:applied", invalidateActiveCueIndex);

function ensureActiveCueIndex(cues) {
  const n = cues.length;
  if (!activeCueIndex.dirty && activeCueIndex.cues === cues && activeCueIndex.len === n) {
    return activeCueIndex;
  }
  activeCueIndex.cues = cues;
  activeCueIndex.len = n;
  activeCueIndex.dirty = false;
  if (activeCueIndex.maxEnd.length < n) {
    activeCueIndex.maxEnd = new Float64Array(n);
  }
  const maxEnd = activeCueIndex.maxEnd;
  let sorted = true;
  let prevStart = -Infinity;
  let runningMaxEnd = -Infinity;
  for (let i = 0; i < n; i++) {
    const c = cues[i];
    if (c.start < prevStart) sorted = false;
    prevStart = c.start;
    if (c.end > runningMaxEnd) runningMaxEnd = c.end;
    maxEnd[i] = runningMaxEnd;
  }
  activeCueIndex.isSorted = sorted;
  return activeCueIndex;
}

function findActiveCueLinear(cues, timeSec) {
  let fallback = null;
  for (let i = 0; i < cues.length; i++) {
    const c = cues[i];
    if (timeSec >= c.start && timeSec < c.end) return c;
    if (timeSec >= c.start && timeSec <= c.end) fallback = c;
  }
  return fallback;
}

/**
 * Find the active cue at `timeSec`. Prefers half-open `[start, end)` so adjacent
 * cues sharing an exact boundary (e.g. cue3.end === cue4.start) highlight the
 * newly starting cue instead of staying stuck on the previous cue.
 * Uses O(log N) prefix-max-end binary search on sorted cue lists (> 32 cues)
 * and falls back seamlessly to exact linear scan for small or unsorted arrays.
 */
export function findActiveCueAt(cues, timeSec) {
  if (!Array.isArray(cues) || !cues.length) return null;
  const n = cues.length;
  if (n <= ACTIVE_CUE_BINARY_THRESHOLD) {
    return findActiveCueLinear(cues, timeSec);
  }
  const idxInfo = ensureActiveCueIndex(cues);
  if (!idxInfo.isSorted) {
    return findActiveCueLinear(cues, timeSec);
  }

  const maxEnd = idxInfo.maxEnd;
  let lo = 0;
  let hi = n;
  while (lo < hi) {
    const mid = (lo + hi) >>> 1;
    if (maxEnd[mid] < timeSec) lo = mid + 1;
    else hi = mid;
  }

  let fallback = null;
  for (let i = lo; i < n; i++) {
    const c = cues[i];
    if (c.start > timeSec) break;
    if (timeSec < c.end) return c;
    if (timeSec <= c.end) fallback = c;
  }
  return fallback;
}

export function tokenizeDisplayWords(text) {
  const tokens = [];
  let i = 0;
  const n = (text || "").length;
  while (i < n) {
    const ch = text[i];
    if (/\s/.test(ch)) {
      let j = i;
      while (j < n && /\s/.test(text[j])) j++;
      tokens.push({ text: text.slice(i, j), isWord: false });
      i = j;
    } else if (/^[A-Za-z0-9$€£¥@#]$/.test(ch)) {
      let j = i + 1;
      while (j < n && /^[A-Za-z0-9'\-_.,%$€£¥]$/.test(text[j])) j++;
      while (j < n && /^[!?;:"']$/.test(text[j])) j++;
      tokens.push({ text: text.slice(i, j), isWord: true });
      i = j;
    } else {
      let j = i + 1;
      while (j < n && /^[，,。.！？?!、；;:：…」』”’)\]]$/.test(text[j])) j++;
      const seg = text.slice(i, j);
      const isPunctOnly = /^[，,。.！？?!、；;:：…—\-()[\]「」『』"'“”‘’]+$/.test(seg);
      tokens.push({ text: seg, isWord: !isPunctOnly });
      i = j;
    }
  }
  return tokens;
}

function computeEmphasisMask(text, highlights) {
  const n = text.length;
  const mask = new Array(n).fill(false);
  if (!text || !highlights?.length) return mask;
  const low = text.toLowerCase();
  for (const raw of highlights) {
    const t = String(raw || "").trim();
    if (!t) continue;
    const tLow = t.toLowerCase();
    let start = 0;
    while (true) {
      const idx = low.indexOf(tLow, start);
      if (idx < 0) break;
      const startAscii = /^[a-z0-9]$/.test(tLow[0]);
      const endAscii = /^[a-z0-9]$/.test(tLow[tLow.length - 1]);
      if (startAscii && idx > 0 && /^[a-z0-9]$/.test(low[idx - 1])) {
        start = idx + 1;
        continue;
      }
      const end = idx + tLow.length;
      if (endAscii && end < n && /^[a-z0-9]$/.test(low[end])) {
        start = idx + 1;
        continue;
      }
      for (let k = idx; k < Math.min(n, end); k++) mask[k] = true;
      start = end;
    }
  }
  return mask;
}

export function computeActiveWordIndex(cue, primaryText, curTime) {
  const wordTokens = tokenizeDisplayWords(primaryText.replace(/\n/g, " ")).filter((t) => t.isWord);
  const numWords = wordTokens.length;
  if (numWords <= 1) return 0;

  const words = cue?.words || [];
  if (words.length === numWords) {
    for (let i = 0; i < numWords; i++) {
      const nextS = i + 1 < numWords ? Number(words[i + 1].start) : Number(cue.end);
      if (curTime < nextS || i === numWords - 1) return i;
    }
  }

  const dur = Math.max(0.08, (cue.end || 0) - (cue.start || 0));
  const weights = wordTokens.map((t) => {
    let w = 0;
    for (const ch of t.text) w += ch.charCodeAt(0) >= 128 ? 1.6 : 0.7;
    return Math.max(1.2, w);
  });
  const totalW = weights.reduce((a, b) => a + b, 0) || numWords;
  const elapsed = Math.max(0, Math.min(dur, curTime - (cue.start || 0)));
  let acc = 0;
  for (let i = 0; i < numWords; i++) {
    acc += dur * (weights[i] / totalW);
    if (elapsed <= acc || i === numWords - 1) return i;
  }
  return numWords - 1;
}

function sanitizeHexColor(val, fallback) {
  const s = String(val || "").trim();
  return /^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$/.test(s) ? s : fallback;
}

export function renderStyledPrimaryHtml(primaryText, highlights, activeWordIdx, opts) {
  const tokens = tokenizeDisplayWords(primaryText);
  const mask = opts.emphasis_enabled && highlights?.length ? computeEmphasisMask(primaryText, highlights) : null;
  const kMode = opts.karaoke_mode && opts.karaoke_mode !== "off" && activeWordIdx !== null ? opts.karaoke_mode : "off";
  const kColor = sanitizeHexColor(opts.karaoke_color, "#FDE047");
  const kTextColor = sanitizeHexColor(opts.karaoke_text_color, "#111827");
  const emphColor = sanitizeHexColor(opts.emphasis_color, "#FACC15");
  const emphScale = Math.max(1.0, Math.min(1.5, Number(opts.emphasis_scale) || 1.0));
  const scaleCss = emphScale > 1.01 ? `font-size:${emphScale.toFixed(2)}em;` : "";
  const emphClass = emphScale > 1.01 ? ' class="ov-emphasis-word"' : "";

  let html = "";
  let pos = 0;
  let wIdx = 0;
  for (const tok of tokens) {
    const isWord = tok.isWord;
    const myIdx = isWord ? wIdx++ : -1;
    let isEmph = false;
    if (mask) {
      for (let k = pos; k < pos + tok.text.length; k++) {
        if (mask[k]) {
          isEmph = true;
          break;
        }
      }
    }
    pos += tok.text.length;
    const safe = escapeHtml(tok.text);

    if (kMode === "pill" && isWord && myIdx === activeWordIdx) {
      html += `<span class="ov-karaoke-pill" style="background:${kColor};color:${kTextColor};${isEmph ? scaleCss : ""}">${safe}</span>`;
    } else if (kMode === "word" && isWord && myIdx === activeWordIdx) {
      html += `<span${isEmph ? emphClass : ""} style="color:${kColor};${isEmph ? scaleCss : ""}">${safe}</span>`;
    } else if (kMode === "fill" && isWord && myIdx <= activeWordIdx) {
      html += `<span${isEmph ? emphClass : ""} style="color:${kColor};${isEmph ? scaleCss : ""}">${safe}</span>`;
    } else if (isEmph) {
      html += `<span${emphClass} style="color:${emphColor};${scaleCss}">${safe}</span>`;
    } else {
      html += safe;
    }
  }
  return html;
}

/**
 * Resolve `{ primary, secondary }` display lines for a cue under any of the 8 StyleModes.
 * Mirrors `backend/models.py:resolve_cue_lines()` 1-to-1 for WYSIWYG parity across
 * live preview, waveform snippets, highlight picker, export, and FFmpeg hardsub burn-in.
 */
export function resolveCueLines(cue, style, sourceLanguage = "yue") {
  if (!cue) return { primary: "", secondary: "" };
  const spoken = (cue.spoken_text || "").trim();
  const written = (cue.written_text || "").trim();
  const english = (cue.english_text || "").trim();
  const translated = (cue.translated_text || "").trim();
  const primarySource = sourceLanguage === "en"
    ? (english || spoken || written)
    : (spoken || written || english);

  if (style === "spoken") {
    return { primary: spoken || written || english || translated, secondary: "" };
  }
  if (style === "written") {
    return { primary: written || spoken || english || translated, secondary: "" };
  }
  if (style === "english") {
    return { primary: english || spoken || written || translated, secondary: "" };
  }
  if (style === "translated") {
    return { primary: translated || primarySource, secondary: "" };
  }
  if (style === "source_translated") {
    const primary = primarySource || translated;
    const secondary = translated && translated !== primary ? translated : "";
    return { primary, secondary };
  }
  if (style === "spoken_en") {
    const primary = spoken || written || english;
    const secondary = english && english !== primary ? english : "";
    return { primary, secondary };
  }
  if (style === "written_en") {
    const primary = written || spoken || english;
    const secondary = english && english !== primary ? english : "";
    return { primary, secondary };
  }
  // bilingual (口語 top, 書面語 bottom — avoid duplicate if identical)
  const primary = spoken || written || english || translated;
  const secondary = written && written !== primary ? written : "";
  return { primary, secondary };
}

/**
 * Look up canonical style display label (`name` or `short`) from backend `/api/health` style_meta,
 * falling back cleanly to built-in `STYLE_NAMES`.
 */
export function getStyleLabel(style, kind = "name") {
  const meta = state.styleMeta?.[style];
  if (meta?.[kind]) return meta[kind];
  if (kind === "short") {
    return STYLE_NAMES[style]?.split("（")[0] || style || "";
  }
  return STYLE_NAMES[style] || STYLE_NAMES.spoken;
}

export function buildDoubleOutlineShadow(
  innerPx,
  innerColor = "#000000",
  outerPx = 0,
  outerColor = null,
  shadowCss = "none"
) {
  const layers = [];
  const innerR = Number(innerPx) || 0;
  const outerR = outerColor && Number(outerPx) > 0 ? Number(outerPx) : 0;
  const pushRing = (radius, color, steps = 10) => {
    if (radius <= 0 || !color) return;
    const r = Math.min(7.5, Math.max(0.6, radius));
    for (let i = 0; i < steps; i++) {
      const a = (2 * Math.PI * i) / steps;
      layers.push(`${(Math.cos(a) * r).toFixed(2)}px ${(Math.sin(a) * r).toFixed(2)}px 0 ${color}`);
    }
  };
  if (innerR > 0) pushRing(innerR, innerColor || "#000000", 8);
  if (outerR > 0 && outerColor) pushRing(innerR + outerR, outerColor, 12);
  if (shadowCss && shadowCss !== "none") layers.push(shadowCss);
  return layers.length ? layers.join(", ") : "none";
}

/**
 * Build a crisp 8-direction CSS text-shadow outer outline (strictly behind the solid glyph fill)
 * plus optional drop shadow. Avoids `-webkit-text-stroke` painting over CJK glyph interiors.
 */
export function buildTextOutlineShadow(strokePx, strokeColor = "#000000", shadowCss = "none") {
  const layers = [];
  if (strokePx > 0) {
    const r = Math.min(2.6, Math.max(0.6, strokePx));
    const rv = r.toFixed(2);
    const d = (r * Math.SQRT1_2).toFixed(2);
    const col = strokeColor || "#000000";
    layers.push(
      `0 -${rv}px 0 ${col}`,
      `${d}px -${d}px 0 ${col}`,
      `${rv}px 0 0 ${col}`,
      `${d}px ${d}px 0 ${col}`,
      `0 ${rv}px 0 ${col}`,
      `-${d}px ${d}px 0 ${col}`,
      `-${rv}px 0 0 ${col}`,
      `-${d}px -${d}px 0 ${col}`
    );
  }
  if (shadowCss && shadowCss !== "none") {
    layers.push(shadowCss);
  }
  return layers.length ? layers.join(", ") : "none";
}
