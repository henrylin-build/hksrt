/* HKSRT · Zoomable Waveform, Binary-Searched Cue Track & Dynamic Multi-Lane Extra Text Timeline */

import { $, api, formatTime, state } from "./state.js";
import { emit, on } from "./bus.js";
import { invalidateActiveCueIndex, resolveCueLines } from "./cueUtils.js";
import { createHistorySnapshot, pushUndoSnapshot } from "./history.js";

const BASE_TIMELINE_HEIGHT = 86;
const TIMELINE_WAVE_BOTTOM = 46;
const TIMELINE_CUE_TOP = 50;
const TIMELINE_CUE_BOTTOM = 82;
const OVERLAY_TRACK_START_Y = 88;
const OVERLAY_LANE_H = 22;
const OVERLAY_LANE_GAP = 4;
const OVERLAY_BOTTOM_PAD = 4;
const EDGE_HIT_PX = 7;
const MIN_CUE_DUR = 0.15;
const MIN_OVERLAY_DUR = 0.15;
const SNAP_THRESHOLD_SEC = 0.06;
const MAX_TEXT_OVERLAYS = 30;
const BASE_MAX_ZOOM = 12;
const LONG_VIDEO_MAX_ZOOM = 60;

const CUE_LABEL_FONT = "11px -apple-system, BlinkMacSystemFont, 'PingFang HK', sans-serif";
const OVERLAY_LABEL_FONT = "10.5px -apple-system, BlinkMacSystemFont, 'PingFang HK', sans-serif";
const HUD_FONT = "600 11px ui-monospace, SFMono-Regular, Menlo, monospace";

const timelineUI = {
  hoverKind: null,      // "cue" | "overlay" | null
  hoverId: null,
  hoverMode: null,      // "trim-start" | "trim-end" | "move" | "scrub" | null
  drag: null,           // { kind, mode, cueIndex, id, pointerId, startX, origStart, origEnd, origWasFull, moved, preSnap }
  frozenLaneMap: null,  // Map<overlayId, laneIdx> frozen during active overlay drag so lanes never jump mid-drag
};

// Cached prefix-max-end index over sorted cues for O(log N) visible-window slicing & hit-testing
const cueRangeIndex = {
  cues: null,
  len: 0,
  isSorted: true,
  maxEnd: new Float64Array(0),
  dirty: true,
};

// Reused scratch range object to keep per-frame/per-pointermove slicing allocation-free
const rangeScratch = { startIdx: 0, endIdx: 0 };

let waveformDrawRafId = null;

function invalidateCueRangeIndex() {
  cueRangeIndex.dirty = true;
  invalidateActiveCueIndex();
}

function ensureCueRangeIndex(cues) {
  const n = cues ? cues.length : 0;
  if (!cueRangeIndex.dirty && cueRangeIndex.cues === cues && cueRangeIndex.len === n) {
    return cueRangeIndex;
  }
  cueRangeIndex.cues = cues;
  cueRangeIndex.len = n;
  cueRangeIndex.dirty = false;
  if (n === 0) {
    cueRangeIndex.isSorted = true;
    return cueRangeIndex;
  }
  if (cueRangeIndex.maxEnd.length < n) {
    cueRangeIndex.maxEnd = new Float64Array(n);
  }
  const maxEnd = cueRangeIndex.maxEnd;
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
  cueRangeIndex.isSorted = sorted;
  return cueRangeIndex;
}

/**
 * Binary-search sorted cues to slice only indices `[startIdx, endIdx)` that can intersect `[startSec, endSec]`.
 * Uses `maxEnd` prefix maxima so even overlapping long cues starting before `startSec` are never missed.
 */
function sliceVisibleCues(cues, startSec, endSec) {
  const n = cues ? cues.length : 0;
  if (n === 0 || endSec < startSec) {
    rangeScratch.startIdx = 0;
    rangeScratch.endIdx = 0;
    return rangeScratch;
  }
  const idxInfo = ensureCueRangeIndex(cues);
  if (!idxInfo.isSorted) {
    rangeScratch.startIdx = 0;
    rangeScratch.endIdx = n;
    return rangeScratch;
  }
  const maxEnd = idxInfo.maxEnd;
  let lo = 0;
  let hi = n;
  while (lo < hi) {
    const mid = (lo + hi) >>> 1;
    if (maxEnd[mid] < startSec) lo = mid + 1;
    else hi = mid;
  }
  const startIdx = lo;

  lo = startIdx;
  hi = n;
  while (lo < hi) {
    const mid = (lo + hi) >>> 1;
    if (cues[mid].start <= endSec) lo = mid + 1;
    else hi = mid;
  }
  rangeScratch.startIdx = startIdx;
  rangeScratch.endIdx = lo;
  return rangeScratch;
}

function getMaxTimelineZoom(duration) {
  if (duration > 360) {
    return Math.min(LONG_VIDEO_MAX_ZOOM, Math.max(BASE_MAX_ZOOM, Math.ceil(duration / 30)));
  }
  return BASE_MAX_ZOOM;
}

export function isTimelineDragging() {
  return Boolean(timelineUI.drag);
}

export function getTimelineDuration() {
  const video = $("videoPlayer");
  const mediaDur = Number(state.activeProject?.media_info?.duration || 0);
  const vidDur = video && Number.isFinite(video.duration) ? video.duration : 0;
  return Math.max(mediaDur, vidDur, 0.1);
}

export function getTimelineWindow(duration) {
  const maxZoom = getMaxTimelineZoom(duration);
  const zoom = Math.max(1, Math.min(maxZoom, state.timelineZoom || 1));
  const viewSpan = duration / zoom;
  const maxStart = Math.max(0, duration - viewSpan);
  const viewStart = Math.max(0, Math.min(maxStart, state.timelineScroll || 0));
  state.timelineScroll = viewStart;
  return { viewStart, viewEnd: viewStart + viewSpan, viewSpan, maxStart, zoom, maxZoom };
}

function timeToX(sec, w, win) {
  return ((sec - win.viewStart) / win.viewSpan) * w;
}

function xToTime(x, w, win) {
  return win.viewStart + (x / Math.max(1, w)) * win.viewSpan;
}

function getOverlayRange(ov, duration) {
  const isFull = ov.end === null || ov.end === undefined;
  const start = Math.max(0, Math.min(duration, Number(ov.start || 0)));
  const end = isFull
    ? duration
    : Math.max(Math.min(duration, start + MIN_OVERLAY_DUR), Math.min(duration, Number(ov.end)));
  return { start, end, isFull };
}

/**
 * Greedy NLE interval lane packing:
 * - Non-overlapping extra text overlays share the same horizontal track lane.
 * - Overlapping overlays automatically expand into additional lanes underneath.
 * - Lane assignments stay frozen during an active overlay drag to avoid visual jumping.
 */
function computeOverlayLayout(overlays, duration) {
  if (!overlays?.length) {
    return { items: [], laneCount: 0, totalHeight: BASE_TIMELINE_HEIGHT };
  }

  const normalized = overlays.map((ov, idx) => {
    const { start, end, isFull } = getOverlayRange(ov, duration);
    return { ov, idx, start, end, isFull };
  });

  const items = [];
  let laneCount = 0;

  if (timelineUI.frozenLaneMap) {
    for (const entry of normalized) {
      const lane = timelineUI.frozenLaneMap.get(entry.ov.id) ?? 0;
      laneCount = Math.max(laneCount, lane + 1);
      items.push({ ...entry, lane });
    }
  } else {
    const sorted = [...normalized].sort((a, b) => (a.start - b.start) || (a.end - b.end) || (a.idx - b.idx));
    const laneEnds = [];
    const laneById = new Map();

    for (const entry of sorted) {
      let assigned = -1;
      for (let i = 0; i < laneEnds.length; i++) {
        if (laneEnds[i] <= entry.start + 0.005) {
          assigned = i;
          break;
        }
      }
      if (assigned < 0) {
        assigned = laneEnds.length;
        laneEnds.push(entry.end);
      } else {
        laneEnds[assigned] = entry.end;
      }
      laneById.set(entry.ov.id, assigned);
    }

    laneCount = laneEnds.length;
    for (const entry of normalized) {
      items.push({ ...entry, lane: laneById.get(entry.ov.id) ?? 0 });
    }
  }

  const totalHeight =
    OVERLAY_TRACK_START_Y + laneCount * (OVERLAY_LANE_H + OVERLAY_LANE_GAP) + OVERLAY_BOTTOM_PAD;
  return { items, laneCount, totalHeight };
}

function getLaneBounds(laneIdx) {
  const top = OVERLAY_TRACK_START_Y + laneIdx * (OVERLAY_LANE_H + OVERLAY_LANE_GAP);
  return { top, bottom: top + OVERLAY_LANE_H };
}

function syncTrackSummaryBadge(overlayCount, laneCount) {
  const badge = $("timelineTrackSummary");
  if (!badge) return;
  if (!overlayCount) {
    badge.classList.add("hidden");
    badge.textContent = "";
    return;
  }
  badge.classList.remove("hidden");
  badge.textContent = `額外文字 ${overlayCount}/${MAX_TEXT_OVERLAYS} · ${laneCount} 軌`;
  badge.title = "時間唔重疊嘅額外文字自動共軌，重疊時自動加軌（超過 3 軌可捲動）";
}

export function syncTimelineControls() {
  const btn = $("btnTimelineZoomReset");
  const scrollWrap = $("timelineScrollWrap");
  const scrollInput = $("timelineScroll");
  const dur = getTimelineDuration();
  const win = getTimelineWindow(dur);
  if (btn) {
    btn.textContent = `${Number(win.zoom.toFixed(1))}×`;
  }
  if (scrollWrap && scrollInput) {
    const showScroll = win.zoom > 1.01 && win.maxStart > 0;
    scrollWrap.classList.toggle("hidden", !showScroll);
    if (showScroll) {
      scrollInput.value = String(Math.round((win.viewStart / win.maxStart) * 1000));
    }
  }
}

export function autoFollowPlayhead(currentTime) {
  if ((state.timelineZoom || 1) <= 1.01 || timelineUI.drag) return;
  const win = getTimelineWindow(getTimelineDuration());
  if (currentTime > win.viewEnd - win.viewSpan * 0.1 || currentTime < win.viewStart) {
    state.timelineScroll = Math.max(0, Math.min(win.maxStart, currentTime - win.viewSpan * 0.2));
    syncTimelineControls();
  }
}

export function resetTimelineView() {
  state.timelineZoom = 1;
  state.timelineScroll = 0;
  timelineUI.hoverKind = null;
  timelineUI.hoverId = null;
  timelineUI.hoverMode = null;
  timelineUI.drag = null;
  timelineUI.frozenLaneMap = null;
  invalidateCueRangeIndex();
  syncTimelineControls();
}

export function setTimelineZoom(nextZoom, anchorRatio = null) {
  const dur = getTimelineDuration();
  const oldWin = getTimelineWindow(dur);
  const clampedZoom = Math.max(1, Math.min(oldWin.maxZoom, Number(nextZoom) || 1));
  let anchorTime;
  if (anchorRatio !== null) {
    anchorTime = oldWin.viewStart + anchorRatio * oldWin.viewSpan;
  } else {
    const cur = $("videoPlayer")?.currentTime || 0;
    anchorTime = cur >= oldWin.viewStart && cur <= oldWin.viewEnd ? cur : oldWin.viewStart + oldWin.viewSpan * 0.5;
    anchorRatio = (anchorTime - oldWin.viewStart) / oldWin.viewSpan;
  }
  state.timelineZoom = clampedZoom;
  const newSpan = dur / clampedZoom;
  const maxStart = Math.max(0, dur - newSpan);
  state.timelineScroll = Math.max(0, Math.min(maxStart, anchorTime - anchorRatio * newSpan));
  syncTimelineControls();
  drawWaveform();
}

function getCueSnippet(cue) {
  return resolveCueLines(cue, state.activeStyle, state.activeProject?.source_language || "yue").primary;
}

function syncCueCardTimeInputs(cue) {
  if (!cue) return;
  const card = document.querySelector(`.cue-card[data-cue-id="${CSS.escape(cue.id)}"]`);
  if (!card) return;
  const sInp = card.querySelector('.time-input[data-field="start"]');
  const eInp = card.querySelector('.time-input[data-field="end"]');
  if (sInp) sInp.value = formatTime(cue.start);
  if (eInp) eInp.value = formatTime(cue.end);
}

function hitTestWaveform(x, y, w) {
  const dur = getTimelineDuration();
  const win = getTimelineWindow(dur);
  const cues = state.activeProject?.cues || [];

  // 1. Main subtitle cue track — O(log N) binary-search slice around cursor X
  if (y >= TIMELINE_CUE_TOP - 3 && y <= TIMELINE_CUE_BOTTOM + 3 && cues.length) {
    const safeW = Math.max(1, w);
    const invSpanW = safeW / win.viewSpan;
    const cursorTime = win.viewStart + (x / safeW) * win.viewSpan;
    const hitMarginSec = ((EDGE_HIT_PX + 6) / safeW) * win.viewSpan;
    const minBlockSec = (5 / safeW) * win.viewSpan;
    const searchStart = Math.max(win.viewStart, cursorTime - hitMarginSec - minBlockSec);
    const searchEnd = Math.min(win.viewEnd, cursorTime + hitMarginSec);
    const { startIdx, endIdx } = sliceVisibleCues(cues, searchStart, searchEnd);

    let bestEdge = null;
    let bodyHit = null;

    for (let i = startIdx; i < endIdx; i++) {
      const c = cues[i];
      if (c.end < win.viewStart || c.start > win.viewEnd) continue;
      const x1 = (c.start - win.viewStart) * invSpanW;
      const x2 = Math.max(x1 + 4, (c.end - win.viewStart) * invSpanW);
      const dLeft = Math.abs(x - x1);
      const dRight = Math.abs(x - x2);
      const edgeTol = Math.min(EDGE_HIT_PX, Math.max(4, (x2 - x1) * 0.35));

      if (dLeft <= edgeTol && (!bestEdge || dLeft < bestEdge.dist)) {
        bestEdge = { kind: "cue", mode: "trim-start", cueIndex: i, id: c.id, dist: dLeft };
      }
      if (dRight <= edgeTol && (!bestEdge || dRight < bestEdge.dist)) {
        bestEdge = { kind: "cue", mode: "trim-end", cueIndex: i, id: c.id, dist: dRight };
      }
      if (!bodyHit && x >= x1 && x <= x2) {
        bodyHit = { kind: "cue", mode: "move", cueIndex: i, id: c.id };
      }
    }
    if (bestEdge) return bestEdge;
    if (bodyHit) return bodyHit;
  }

  // 2. Dynamic multi-lane extra text tracks
  const overlays = state.activeProject?.text_overlays || [];
  if (y >= OVERLAY_TRACK_START_Y - 2 && overlays.length) {
    const layout = computeOverlayLayout(overlays, dur);
    let bestEdge = null;
    let bodyHit = null;

    for (const item of layout.items) {
      const { top, bottom } = getLaneBounds(item.lane);
      if (y < top - 2 || y > bottom + 2) continue;
      if (item.end < win.viewStart || item.start > win.viewEnd) continue;
      const x1 = timeToX(item.start, w, win);
      const x2 = Math.max(x1 + 6, timeToX(item.end, w, win));
      const dLeft = Math.abs(x - x1);
      const dRight = Math.abs(x - x2);
      const edgeTol = Math.min(EDGE_HIT_PX + 1, Math.max(5, (x2 - x1) * 0.35));

      if (dLeft <= edgeTol && (!bestEdge || dLeft < bestEdge.dist)) {
        bestEdge = { kind: "overlay", mode: "trim-start", cueIndex: -1, id: item.ov.id, dist: dLeft };
      }
      if (dRight <= edgeTol && (!bestEdge || dRight < bestEdge.dist)) {
        bestEdge = { kind: "overlay", mode: "trim-end", cueIndex: -1, id: item.ov.id, dist: dRight };
      }
      if (!bodyHit && x >= x1 && x <= x2) {
        bodyHit = { kind: "overlay", mode: "move", cueIndex: -1, id: item.ov.id };
      }
    }

    if (bestEdge) return bestEdge;
    if (bodyHit) return bodyHit;
  }

  return { kind: null, mode: "scrub", cueIndex: -1, id: null };
}

function drawRoundedRect(ctx, x, y, width, height, radius) {
  const r = Math.min(radius, width / 2, height / 2);
  ctx.beginPath();
  ctx.moveTo(x + r, y);
  ctx.lineTo(x + width - r, y);
  ctx.quadraticCurveTo(x + width, y, x + width, y + r);
  ctx.lineTo(x + width, y + height - r);
  ctx.quadraticCurveTo(x + width, y + height, x + width - r, y + height);
  ctx.lineTo(x + r, y + height);
  ctx.quadraticCurveTo(x, y + height, x, y + height - r);
  ctx.lineTo(x, y + r);
  ctx.quadraticCurveTo(x, y, x + r, y);
  ctx.closePath();
}

export async function loadWaveform(projectId) {
  try {
    const res = await api(`/api/projects/${projectId}/waveform?bins=240`);
    if (state.activeProjectId !== projectId) return;
    state.waveform = res.peaks || [];
  } catch {
    if (state.activeProjectId !== projectId) return;
    state.waveform = [];
  }
  invalidateCueRangeIndex();
  syncTimelineControls();
  drawWaveform();
}

function drawWaveformNow() {
  const canvas = $("waveformCanvas");
  if (!canvas || !state.activeProject) return;

  const video = $("videoPlayer");
  const duration = getTimelineDuration();
  const win = getTimelineWindow(duration);
  const cues = state.activeProject.cues || [];
  const overlays = state.activeProject.text_overlays || [];
  const ovLayout = computeOverlayLayout(overlays, duration);

  syncTrackSummaryBadge(overlays.length, ovLayout.laneCount);

  // Dynamically grow/shrink canvas height to match active extra text lanes
  const targetH = ovLayout.totalHeight;
  if (canvas.style.height !== `${targetH}px`) {
    canvas.style.height = `${targetH}px`;
  }

  const dpr = window.devicePixelRatio || 1;
  const w = canvas.clientWidth || 500;
  const h = targetH;
  const pxW = Math.round(w * dpr);
  const pxH = Math.round(h * dpr);
  if (canvas.width !== pxW || canvas.height !== pxH) {
    canvas.width = pxW;
    canvas.height = pxH;
  }
  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  ctx.save();
  ctx.scale(dpr, dpr);
  ctx.clearRect(0, 0, w, h);

  const invSpanW = w / win.viewSpan;
  const viewStart = win.viewStart;
  const viewEnd = win.viewEnd;

  // Cue-track background band
  ctx.fillStyle = "rgba(255, 255, 255, 0.025)";
  ctx.fillRect(0, TIMELINE_CUE_TOP - 2, w, TIMELINE_CUE_BOTTOM - TIMELINE_CUE_TOP + 4);
  ctx.strokeStyle = "rgba(148, 163, 184, 0.14)";
  ctx.lineWidth = 1;
  ctx.beginPath();
  ctx.moveTo(0, TIMELINE_WAVE_BOTTOM + 1.5);
  ctx.lineTo(w, TIMELINE_WAVE_BOTTOM + 1.5);
  ctx.stroke();

  // Waveform bars
  const peaks = state.waveform;
  const waveMidY = TIMELINE_WAVE_BOTTOM / 2;
  if (peaks.length) {
    const peaksLen = peaks.length;
    const startIdx = Math.max(0, Math.floor((viewStart / duration) * peaksLen));
    const endIdx = Math.min(peaksLen - 1, Math.ceil((viewEnd / duration) * peaksLen));
    const totalVisible = Math.max(1, endIdx - startIdx + 1);
    const barDrawW = Math.max(1.2, w / totalVisible - 0.8);
    const maxBarH = TIMELINE_WAVE_BOTTOM - 8;
    ctx.fillStyle = "rgba(148, 163, 184, 0.45)";
    for (let i = startIdx; i <= endIdx; i++) {
      const p = peaks[i] || 0;
      const tBin = (i / peaksLen) * duration;
      const bx = (tBin - viewStart) * invSpanW;
      const barH = Math.max(2, p * maxBarH);
      ctx.fillRect(bx, waveMidY - barH / 2, barDrawW, barH);
    }
  } else {
    ctx.strokeStyle = "rgba(148, 163, 184, 0.2)";
    ctx.beginPath();
    ctx.moveTo(0, waveMidY);
    ctx.lineTo(w, waveMidY);
    ctx.stroke();
  }

  // Main subtitle cue blocks (amber) — O(log N) binary-search slice of visible [viewStart, viewEnd]
  const cueH = TIMELINE_CUE_BOTTOM - TIMELINE_CUE_TOP;
  const dragCueId = timelineUI.drag?.kind === "cue" ? timelineUI.drag.id : null;
  const hoverCueId = timelineUI.hoverKind === "cue" ? timelineUI.hoverId : null;
  const activeCueId = state.activeCueId;

  if (cues.length) {
    const { startIdx, endIdx } = sliceVisibleCues(cues, viewStart, viewEnd);
    ctx.font = CUE_LABEL_FONT;
    ctx.textBaseline = "middle";

    for (let idx = startIdx; idx < endIdx; idx++) {
      const c = cues[idx];
      if (c.end < viewStart || c.start > viewEnd) continue;
      const rawX1 = (c.start - viewStart) * invSpanW;
      const rawX2 = (c.end - viewStart) * invSpanW;
      const x1 = Math.max(0, rawX1);
      const x2 = Math.min(w, Math.max(rawX1 + 4, rawX2));
      const bw = Math.max(3, x2 - x1);

      const isDragging = dragCueId === c.id;
      const isHovered = hoverCueId === c.id;
      const isActive = activeCueId === c.id;

      // Fast-path plain fillRect for ultra-dense zoomed-out non-highlighted blocks (< 6px wide)
      if (!isDragging && !isHovered && !isActive && bw < 6) {
        ctx.fillStyle = "rgba(245, 158, 11, 0.24)";
        ctx.fillRect(x1 + 0.5, TIMELINE_CUE_TOP + 0.5, Math.max(1.5, bw - 1), cueH - 1);
        continue;
      }

      drawRoundedRect(ctx, x1 + 0.5, TIMELINE_CUE_TOP + 0.5, Math.max(2, bw - 1), cueH - 1, 4);
      if (isDragging) {
        ctx.fillStyle = "rgba(245, 158, 11, 0.48)";
        ctx.strokeStyle = "#fbbf24";
        ctx.lineWidth = 1.5;
      } else if (isActive) {
        ctx.fillStyle = "rgba(245, 158, 11, 0.34)";
        ctx.strokeStyle = "#f59e0b";
        ctx.lineWidth = 1.25;
      } else if (isHovered) {
        ctx.fillStyle = "rgba(245, 158, 11, 0.26)";
        ctx.strokeStyle = "rgba(251, 191, 36, 0.85)";
        ctx.lineWidth = 1;
      } else {
        ctx.fillStyle = "rgba(245, 158, 11, 0.16)";
        ctx.strokeStyle = "rgba(245, 158, 11, 0.38)";
        ctx.lineWidth = 1;
      }
      ctx.fill();
      ctx.stroke();

      if ((isHovered || isActive || isDragging) && bw >= 10) {
        const handleH = Math.max(10, cueH - 10);
        const handleY = TIMELINE_CUE_TOP + (cueH - handleH) / 2;
        const leftHot =
          (isHovered && timelineUI.hoverMode === "trim-start") ||
          (isDragging && timelineUI.drag.mode === "trim-start");
        const rightHot =
          (isHovered && timelineUI.hoverMode === "trim-end") ||
          (isDragging && timelineUI.drag.mode === "trim-end");

        if (rawX1 >= -2 && rawX1 <= w + 2) {
          ctx.fillStyle = leftHot ? "#ffffff" : "#fbbf24";
          drawRoundedRect(ctx, x1 + 2, handleY, 3, handleH, 1.5);
          ctx.fill();
        }
        if (rawX2 >= -2 && rawX2 <= w + 2) {
          ctx.fillStyle = rightHot ? "#ffffff" : "#fbbf24";
          drawRoundedRect(ctx, Math.max(x1 + 2, x2 - 5), handleY, 3, handleH, 1.5);
          ctx.fill();
        }
      }

      if (bw >= 24) {
        ctx.save();
        ctx.beginPath();
        ctx.rect(x1 + 6, TIMELINE_CUE_TOP, Math.max(0, bw - 12), cueH);
        ctx.clip();
        ctx.fillStyle = isDragging || isActive ? "#fffbeb" : "rgba(248, 250, 252, 0.88)";
        const snippet = bw >= 52 ? getCueSnippet(c) : "";
        const label = snippet ? `#${idx + 1} ${snippet}` : `#${idx + 1}`;
        ctx.fillText(label, x1 + 7, TIMELINE_CUE_TOP + cueH / 2 + 0.5);
        ctx.restore();
      }
    }
  }

  // Dynamic multi-lane extra text tracks (sky/cyan)
  if (ovLayout.laneCount > 0) {
    ctx.strokeStyle = "rgba(56, 189, 248, 0.2)";
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(0, OVERLAY_TRACK_START_Y - 3.5);
    ctx.lineTo(w, OVERLAY_TRACK_START_Y - 3.5);
    ctx.stroke();

    for (let lane = 0; lane < ovLayout.laneCount; lane++) {
      const { top } = getLaneBounds(lane);
      ctx.fillStyle = lane % 2 === 0 ? "rgba(56, 189, 248, 0.04)" : "rgba(56, 189, 248, 0.02)";
      ctx.fillRect(0, top - 1, w, OVERLAY_LANE_H + 2);
    }

    const dragOvId = timelineUI.drag?.kind === "overlay" ? timelineUI.drag.id : null;
    ctx.font = OVERLAY_LABEL_FONT;
    ctx.textBaseline = "middle";

    for (let j = 0; j < ovLayout.items.length; j++) {
      const item = ovLayout.items[j];
      if (item.end < viewStart || item.start > viewEnd) continue;
      const { top } = getLaneBounds(item.lane);
      const rawX1 = (item.start - viewStart) * invSpanW;
      const rawX2 = (item.end - viewStart) * invSpanW;
      const x1 = Math.max(0, rawX1);
      const x2 = Math.min(w, Math.max(rawX1 + 6, rawX2));
      const bw = Math.max(4, x2 - x1);

      const isDragging = dragOvId === item.ov.id;
      const isHovered = timelineUI.hoverKind === "overlay" && timelineUI.hoverId === item.ov.id;
      const isSelected = state.selectedOverlayId === item.ov.id;
      const isHidden = item.ov.visible === false;

      ctx.save();
      drawRoundedRect(ctx, x1 + 0.5, top + 0.5, Math.max(2, bw - 1), OVERLAY_LANE_H - 1, 4);
      if (isHidden) {
        ctx.setLineDash([4, 3]);
        ctx.fillStyle = "rgba(100, 116, 139, 0.14)";
        ctx.strokeStyle = isSelected ? "rgba(148, 163, 184, 0.85)" : "rgba(148, 163, 184, 0.4)";
        ctx.lineWidth = 1;
      } else if (isDragging) {
        ctx.fillStyle = "rgba(56, 189, 248, 0.44)";
        ctx.strokeStyle = "#7dd3fc";
        ctx.lineWidth = 1.5;
      } else if (isSelected) {
        ctx.fillStyle = "rgba(56, 189, 248, 0.30)";
        ctx.strokeStyle = "#38bdf8";
        ctx.lineWidth = 1.3;
      } else if (isHovered) {
        ctx.fillStyle = "rgba(56, 189, 248, 0.22)";
        ctx.strokeStyle = "rgba(125, 211, 252, 0.85)";
        ctx.lineWidth = 1;
      } else {
        ctx.fillStyle = "rgba(56, 189, 248, 0.14)";
        ctx.strokeStyle = "rgba(56, 189, 248, 0.42)";
        ctx.lineWidth = 1;
      }
      ctx.fill();
      ctx.stroke();
      ctx.restore();

      // Always show subtle resize handles on selected/hovered/dragged extra text bars
      if ((isSelected || isHovered || isDragging) && bw >= 12) {
        const handleH = Math.max(8, OVERLAY_LANE_H - 8);
        const handleY = top + (OVERLAY_LANE_H - handleH) / 2;
        const leftHot =
          (isHovered && timelineUI.hoverMode === "trim-start") ||
          (isDragging && timelineUI.drag.mode === "trim-start");
        const rightHot =
          (isHovered && timelineUI.hoverMode === "trim-end") ||
          (isDragging && timelineUI.drag.mode === "trim-end");

        if (rawX1 >= -2 && rawX1 <= w + 2) {
          ctx.fillStyle = leftHot ? "#ffffff" : "#7dd3fc";
          drawRoundedRect(ctx, x1 + 2, handleY, 3, handleH, 1.5);
          ctx.fill();
        }
        if (rawX2 >= -2 && rawX2 <= w + 2) {
          ctx.fillStyle = rightHot ? "#ffffff" : "#7dd3fc";
          drawRoundedRect(ctx, Math.max(x1 + 2, x2 - 5), handleY, 3, handleH, 1.5);
          ctx.fill();
        }
      }

      if (bw >= 26) {
        ctx.save();
        ctx.beginPath();
        ctx.rect(x1 + 7, top, Math.max(0, bw - 14), OVERLAY_LANE_H);
        ctx.clip();
        ctx.fillStyle = isHidden
          ? "rgba(148, 163, 184, 0.75)"
          : isDragging || isSelected
            ? "#f0f9ff"
            : "rgba(224, 242, 254, 0.9)";
        const rawTxt = (item.ov.text || "").trim().replace(/\n/g, " ") || `文字 ${item.idx + 1}`;
        const prefix = isHidden ? "🚫 " : item.isFull ? "全程 · " : `T${item.idx + 1} `;
        const label = bw >= 56 ? `${prefix}${rawTxt}` : `T${item.idx + 1}`;
        ctx.fillText(label, x1 + 8, top + OVERLAY_LANE_H / 2 + 0.5);
        ctx.restore();
      }
    }
  }

  // Playhead line + cap spanning waveform, cue track, and all extra text tracks
  const cur = video.currentTime || 0;
  if (cur >= viewStart && cur <= viewEnd) {
    const px = Math.max(0, Math.min(w, (cur - viewStart) * invSpanW));
    ctx.fillStyle = "#f59e0b";
    ctx.fillRect(px - 1, 0, 2, h);
    ctx.beginPath();
    ctx.moveTo(px - 5, 0);
    ctx.lineTo(px + 5, 0);
    ctx.lineTo(px, 6);
    ctx.closePath();
    ctx.fill();
  }

  // Floating HUD badge while dragging a cue or an extra text overlay
  if (timelineUI.drag && timelineUI.drag.mode !== "scrub" && timelineUI.drag.moved) {
    let hud = "";
    let anchorSec = 0;
    let borderColor = "#f59e0b";
    let textColor = "#fef3c7";

    const modeLabel =
      timelineUI.drag.mode === "trim-start"
        ? "起點"
        : timelineUI.drag.mode === "trim-end"
          ? "終點"
          : "平移";

    if (timelineUI.drag.kind === "cue") {
      const c = cues[timelineUI.drag.cueIndex];
      if (c) {
        const durStr = (c.end - c.start).toFixed(2);
        hud = `#${timelineUI.drag.cueIndex + 1} ${modeLabel}  ${formatTime(c.start)} → ${formatTime(c.end)} (${durStr}s)`;
        anchorSec = timelineUI.drag.mode === "trim-end" ? c.end : c.start;
      }
    } else if (timelineUI.drag.kind === "overlay") {
      const ov = overlays.find((o) => o.id === timelineUI.drag.id);
      if (ov) {
        const { start, end } = getOverlayRange(ov, duration);
        const durStr = (end - start).toFixed(2);
        const snippet = ((ov.text || "").trim().replace(/\n/g, " ") || "額外文字").slice(0, 12);
        hud = `文字「${snippet}」 ${modeLabel}  ${formatTime(start)} → ${formatTime(end)} (${durStr}s)`;
        anchorSec = timelineUI.drag.mode === "trim-end" ? end : start;
        borderColor = "#38bdf8";
        textColor = "#e0f2fe";
      }
    }

    if (hud) {
      ctx.font = HUD_FONT;
      const tw = ctx.measureText(hud).width;
      const boxW = tw + 14;
      const boxH = 20;
      const cx = (anchorSec - viewStart) * invSpanW;
      const bx = Math.max(4, Math.min(w - boxW - 4, cx - boxW / 2));
      const by = 4;
      drawRoundedRect(ctx, bx, by, boxW, boxH, 5);
      ctx.fillStyle = "rgba(15, 23, 42, 0.94)";
      ctx.fill();
      ctx.strokeStyle = borderColor;
      ctx.lineWidth = 1;
      ctx.stroke();
      ctx.fillStyle = textColor;
      ctx.textBaseline = "middle";
      ctx.fillText(hud, bx + 7, by + boxH / 2 + 0.5);
    }
  }

  ctx.restore();
}

/** rAF-coalesced waveform & timeline redraw to stay 60fps smooth under high-frequency scroll/drag/timeupdate. */
export function drawWaveform({ immediate = false } = {}) {
  if (immediate || typeof requestAnimationFrame !== "function") {
    if (waveformDrawRafId !== null && typeof cancelAnimationFrame === "function") {
      cancelAnimationFrame(waveformDrawRafId);
      waveformDrawRafId = null;
    }
    drawWaveformNow();
    return;
  }
  if (waveformDrawRafId !== null) return;
  waveformDrawRafId = requestAnimationFrame(() => {
    waveformDrawRafId = null;
    drawWaveformNow();
  });
}

function snapOverlayTime(val, dur, playhead, cues) {
  if (Math.abs(val) <= SNAP_THRESHOLD_SEC) return 0;
  if (Math.abs(val - dur) <= SNAP_THRESHOLD_SEC) return dur;
  if (Math.abs(val - playhead) <= SNAP_THRESHOLD_SEC) return playhead;
  if (cues?.length) {
    const { startIdx, endIdx } = sliceVisibleCues(
      cues,
      val - SNAP_THRESHOLD_SEC,
      val + SNAP_THRESHOLD_SEC
    );
    for (let i = startIdx; i < endIdx; i++) {
      const c = cues[i];
      if (Math.abs(val - c.start) <= SNAP_THRESHOLD_SEC) return c.start;
      if (Math.abs(val - c.end) <= SNAP_THRESHOLD_SEC) return c.end;
    }
  }
  return val;
}

export function initWaveformInteraction() {
  const canvas = $("waveformCanvas");
  if (!canvas) return;

  on("waveform:draw", () => {
    invalidateCueRangeIndex();
    drawWaveform();
  });
  on("history:applied", () => {
    invalidateCueRangeIndex();
    drawWaveform();
  });
  on("cues:render", invalidateCueRangeIndex);
  on("cues:save", invalidateCueRangeIndex);

  const getLocalPos = (e) => {
    const rect = canvas.getBoundingClientRect();
    return {
      x: Math.max(0, Math.min(rect.width, e.clientX - rect.left)),
      y: Math.max(0, Math.min(rect.height, e.clientY - rect.top)),
      w: rect.width || 1,
    };
  };

  const applyCursor = (mode, isDragging = false) => {
    if (mode === "trim-start" || mode === "trim-end") {
      canvas.style.cursor = "ew-resize";
    } else if (mode === "move") {
      canvas.style.cursor = isDragging ? "grabbing" : "grab";
    } else {
      canvas.style.cursor = "pointer";
    }
  };

  const snapVal = (val, t1, t2) => {
    if (t1 !== null && t1 !== undefined && Math.abs(val - t1) <= SNAP_THRESHOLD_SEC) return t1;
    if (t2 !== null && t2 !== undefined && Math.abs(val - t2) <= SNAP_THRESHOLD_SEC) return t2;
    return val;
  };

  canvas.addEventListener("pointerdown", (e) => {
    if (e.button !== 0 || !state.activeProject) return;
    const { x, y, w } = getLocalPos(e);
    const hit = hitTestWaveform(x, y, w);
    const dur = getTimelineDuration();
    const win = getTimelineWindow(dur);

    canvas.setPointerCapture(e.pointerId);
    if (hit.mode === "scrub") {
      timelineUI.drag = {
        kind: null,
        mode: "scrub",
        cueIndex: -1,
        id: null,
        pointerId: e.pointerId,
        startX: x,
        moved: true,
        preSnap: null,
      };
      emit("player:seek", { time: Math.max(0, Math.min(dur, xToTime(x, w, win))) });
      applyCursor("scrub", true);
      return;
    }

    if (hit.kind === "cue") {
      const cue = state.activeProject.cues[hit.cueIndex];
      if (!cue) return;
      timelineUI.drag = {
        kind: "cue",
        mode: hit.mode,
        cueIndex: hit.cueIndex,
        id: cue.id,
        pointerId: e.pointerId,
        startX: x,
        origStart: cue.start,
        origEnd: cue.end,
        moved: false,
        preSnap: createHistorySnapshot(),
      };
      applyCursor(hit.mode, true);
      drawWaveform();
      return;
    }

    if (hit.kind === "overlay") {
      const overlays = state.activeProject.text_overlays || [];
      const ov = overlays.find((o) => o.id === hit.id);
      if (!ov) return;
      const layout = computeOverlayLayout(overlays, dur);
      timelineUI.frozenLaneMap = new Map(layout.items.map((item) => [item.ov.id, item.lane]));
      const { start, end, isFull } = getOverlayRange(ov, dur);
      state.selectedOverlayId = ov.id;
      emit("overlays:sync-ui");

      timelineUI.drag = {
        kind: "overlay",
        mode: hit.mode,
        cueIndex: -1,
        id: ov.id,
        pointerId: e.pointerId,
        startX: x,
        origStart: start,
        origEnd: end,
        origWasFull: isFull,
        moved: false,
        preSnap: createHistorySnapshot(),
      };
      applyCursor(hit.mode, true);
      drawWaveform();
    }
  });

  canvas.addEventListener("pointermove", (e) => {
    if (!state.activeProject) return;
    const { x, y, w } = getLocalPos(e);
    const dur = getTimelineDuration();
    const win = getTimelineWindow(dur);

    const drag = timelineUI.drag;
    if (!drag) {
      const hit = hitTestWaveform(x, y, w);
      const changed =
        timelineUI.hoverKind !== hit.kind ||
        timelineUI.hoverId !== hit.id ||
        timelineUI.hoverMode !== hit.mode;
      timelineUI.hoverKind = hit.kind;
      timelineUI.hoverId = hit.id;
      timelineUI.hoverMode = hit.mode;
      applyCursor(hit.mode, false);
      if (changed) drawWaveform();
      return;
    }

    if (e.pointerId !== drag.pointerId) return;

    if (drag.mode === "scrub") {
      emit("player:seek", { time: Math.max(0, Math.min(dur, xToTime(x, w, win))) });
      return;
    }

    if (!drag.moved && Math.abs(x - drag.startX) < 3) return;
    drag.moved = true;

    const playhead = $("videoPlayer")?.currentTime || 0;
    const dt = ((x - drag.startX) / Math.max(1, w)) * win.viewSpan;
    let previewSeek = null;

    if (drag.kind === "cue") {
      const cues = state.activeProject.cues;
      const cue = cues[drag.cueIndex];
      if (!cue) return;
      const prevCue = drag.cueIndex > 0 ? cues[drag.cueIndex - 1] : null;
      const nextCue = drag.cueIndex < cues.length - 1 ? cues[drag.cueIndex + 1] : null;
      const minBound = prevCue ? prevCue.end : 0;
      const maxBound = nextCue ? nextCue.start : dur;

      if (drag.mode === "trim-start") {
        let nextStart = drag.origStart + dt;
        const safeMin = Math.min(minBound, Math.max(0, cue.end - MIN_CUE_DUR));
        nextStart = snapVal(nextStart, safeMin, playhead);
        nextStart = Math.max(safeMin, Math.min(cue.end - MIN_CUE_DUR, nextStart));
        cue.start = Number(nextStart.toFixed(2));
        previewSeek = cue.start;
      } else if (drag.mode === "trim-end") {
        let nextEnd = drag.origEnd + dt;
        const safeMax = Math.max(maxBound, cue.start + MIN_CUE_DUR);
        nextEnd = snapVal(nextEnd, safeMax, playhead);
        nextEnd = Math.max(cue.start + MIN_CUE_DUR, Math.min(safeMax, nextEnd));
        cue.end = Number(nextEnd.toFixed(2));
        previewSeek = cue.end;
      } else if (drag.mode === "move") {
        const span = drag.origEnd - drag.origStart;
        let nextStart = drag.origStart + dt;
        nextStart = snapVal(nextStart, prevCue ? prevCue.end : 0, null);
        if (nextCue && Math.abs(nextStart + span - nextCue.start) <= SNAP_THRESHOLD_SEC) {
          nextStart = nextCue.start - span;
        }
        nextStart = Math.max(minBound, Math.min(Math.max(minBound, maxBound - span), nextStart));
        cue.start = Number(nextStart.toFixed(2));
        cue.end = Number((nextStart + span).toFixed(2));
        previewSeek = cue.start;
      }
      invalidateCueRangeIndex();
      syncCueCardTimeInputs(cue);
    } else if (drag.kind === "overlay") {
      const overlays = state.activeProject.text_overlays || [];
      const ov = overlays.find((o) => o.id === drag.id);
      if (!ov) return;
      const cues = state.activeProject.cues || [];

      if (drag.mode === "trim-start") {
        const effEnd = drag.origWasFull ? Number(dur.toFixed(2)) : drag.origEnd;
        let nextStart = drag.origStart + dt;
        nextStart = snapOverlayTime(nextStart, dur, playhead, cues);
        nextStart = Math.max(0, Math.min(effEnd - MIN_OVERLAY_DUR, nextStart));
        ov.start = Number(nextStart.toFixed(2));
        if (ov.end === null || ov.end === undefined) {
          ov.end = effEnd;
        }
        previewSeek = ov.start;
      } else if (drag.mode === "trim-end") {
        let nextEnd = drag.origEnd + dt;
        nextEnd = snapOverlayTime(nextEnd, dur, playhead, cues);
        nextEnd = Math.max(ov.start + MIN_OVERLAY_DUR, Math.min(dur, nextEnd));
        ov.end = Number(nextEnd.toFixed(2));
        previewSeek = Math.max(ov.start, ov.end - 0.02);
      } else if (drag.mode === "move") {
        const span = drag.origEnd - drag.origStart;
        if (span >= dur - 0.02) {
          // Full-duration overlay cannot slide horizontally until trimmed; keep as-is
          drag.moved = false;
          return;
        }
        let nextStart = drag.origStart + dt;
        nextStart = snapOverlayTime(nextStart, dur, playhead, cues);
        const snappedEnd = snapOverlayTime(nextStart + span, dur, playhead, cues);
        if (Math.abs(snappedEnd - (nextStart + span)) <= SNAP_THRESHOLD_SEC && snappedEnd !== nextStart + span) {
          nextStart = snappedEnd - span;
        }
        nextStart = Math.max(0, Math.min(Math.max(0, dur - span), nextStart));
        ov.start = Number(nextStart.toFixed(2));
        ov.end = Number(Math.min(dur, nextStart + span).toFixed(2));
        previewSeek = ov.start;
      }
      emit("overlays:sync-ui");
    }

    const video = $("videoPlayer");
    if (previewSeek !== null && video?.paused) {
      video.currentTime = previewSeek;
      if (state.useSeparateAudio && $("audioTrack")?.src) {
        try { $("audioTrack").currentTime = previewSeek; } catch (_) {}
      }
    }
    emit("overlay:update");
    drawWaveform();
  });

  const endDrag = (e) => {
    const drag = timelineUI.drag;
    if (!drag || e.pointerId !== drag.pointerId) return;
    timelineUI.drag = null;
    timelineUI.frozenLaneMap = null;

    if (drag.kind === "cue") {
      const cue = state.activeProject?.cues?.[drag.cueIndex];
      if (drag.moved && cue) {
        const label =
          drag.mode === "trim-start"
            ? "拖拉調整字幕起點"
            : drag.mode === "trim-end"
              ? "拖拉調整字幕終點"
              : "拖拉平移字幕時間";
        pushUndoSnapshot(label, drag.preSnap);
        emit("cues:save");
        emit("overlay:update", { immediateExact: true });
      } else if (cue) {
        emit("player:seek", { time: cue.start });
        emit("cue:scroll-to", { cueId: cue.id, index: drag.cueIndex, behavior: "smooth" });
      }
    } else if (drag.kind === "overlay") {
      const ov = (state.activeProject?.text_overlays || []).find((o) => o.id === drag.id);
      if (drag.moved && ov) {
        const label =
          drag.mode === "trim-start"
            ? "拖拉調整額外文字起點"
            : drag.mode === "trim-end"
              ? "拖拉調整額外文字終點"
              : "拖拉平移額外文字時間";
        pushUndoSnapshot(label, drag.preSnap);
        emit("overlays:sync-ui");
        emit("overlays:save");
        emit("overlay:update", { immediateExact: true });
      } else if (ov) {
        emit("overlay:select", { id: ov.id, openDock: true });
        emit("player:seek", { time: Number(ov.start || 0) });
      }
    }

    applyCursor(timelineUI.hoverMode, false);
    drawWaveform();
  };

  canvas.addEventListener("pointerup", endDrag);
  canvas.addEventListener("pointercancel", endDrag);
  canvas.addEventListener("pointerleave", () => {
    if (!timelineUI.drag) {
      timelineUI.hoverKind = null;
      timelineUI.hoverId = null;
      timelineUI.hoverMode = null;
      drawWaveform();
    }
  });

  canvas.addEventListener("wheel", (e) => {
    if (!state.activeProject) return;
    const { x, w } = getLocalPos(e);
    if (e.ctrlKey || e.metaKey) {
      e.preventDefault();
      const factor = e.deltaY < 0 ? 1.25 : 0.8;
      setTimelineZoom((state.timelineZoom || 1) * factor, x / w);
      return;
    }
    if ((state.timelineZoom || 1) > 1.01 && (Math.abs(e.deltaX) > 0 || e.shiftKey)) {
      e.preventDefault();
      const dur = getTimelineDuration();
      const win = getTimelineWindow(dur);
      const deltaPx = Math.abs(e.deltaX) > Math.abs(e.deltaY) ? e.deltaX : e.deltaY;
      const dt = (deltaPx / Math.max(1, w)) * win.viewSpan;
      state.timelineScroll = Math.max(0, Math.min(win.maxStart, win.viewStart + dt));
      syncTimelineControls();
      drawWaveform();
    }
  }, { passive: false });

  $("btnTimelineZoomIn")?.addEventListener("click", () => {
    const dur = getTimelineDuration();
    const maxZoom = getMaxTimelineZoom(dur);
    const z = state.timelineZoom || 1;
    const next = z < 2 ? 2 : z < 4 ? 4 : z < 8 ? 8 : z < 12 ? 12 : Math.min(maxZoom, Math.round(z * 2));
    setTimelineZoom(Math.min(maxZoom, next));
  });
  $("btnTimelineZoomOut")?.addEventListener("click", () => {
    const z = state.timelineZoom || 1;
    const next = z > 12 ? Math.max(12, Math.floor(z / 2)) : z > 8 ? 8 : z > 4 ? 4 : z > 2 ? 2 : 1;
    setTimelineZoom(next);
  });
  $("btnTimelineZoomReset")?.addEventListener("click", () => {
    setTimelineZoom(1);
  });
  $("timelineScroll")?.addEventListener("input", () => {
    const dur = getTimelineDuration();
    const win = getTimelineWindow(dur);
    const ratio = Number($("timelineScroll").value) / 1000;
    state.timelineScroll = ratio * win.maxStart;
    drawWaveform();
  });
}
