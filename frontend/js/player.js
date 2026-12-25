/* HKSRT · Dual-Track Video + 48kHz PCM Audio Playback & Sync Controller */

import { $, formatTime, state } from "./state.js";
import { on } from "./bus.js";
import {
  autoFollowPlayhead,
  drawWaveform,
  initWaveformInteraction,
  isTimelineDragging,
} from "./waveform.js";
import {
  initSubtitleDragging,
  layoutSubtitleStage,
  updateSubtitleOverlay,
} from "./overlay.js";
import {
  applyCustomPreviewHeight,
  getPreviewMaxHeight,
  initPreviewResizer,
} from "./previewResizer.js";

export function applyVolumeState() {
  const video = $("videoPlayer");
  const audio = $("audioTrack");
  if (state.useSeparateAudio) {
    video.muted = true;
    audio.muted = state.isMuted;
    audio.volume = state.volume;
  } else {
    video.muted = state.isMuted;
    video.volume = state.volume;
  }
  const btn = $("btnMute");
  if (btn) {
    btn.textContent = state.isMuted || state.volume === 0 ? "🔇" : state.volume < 0.5 ? "🔉" : "🔊";
  }
}

export function togglePlayback() {
  const video = $("videoPlayer");
  const audio = $("audioTrack");
  if (video.paused) {
    if (state.useSeparateAudio && audio.src) {
      try {
        audio.currentTime = video.currentTime || 0;
        audio.playbackRate = video.playbackRate || 1;
      } catch (_) {}
      audio.play().catch(() => {});
    }
    video.play().catch(() => {});
  } else {
    video.pause();
    if (state.useSeparateAudio) audio.pause();
  }
}

export function seekTo(sec, autoplay = false) {
  const v = $("videoPlayer");
  const audio = $("audioTrack");
  if (!Number.isFinite(sec)) return;
  const target = Math.max(0, sec);
  v.currentTime = target;
  if (state.useSeparateAudio && audio.src) {
    try {
      audio.currentTime = target;
    } catch (_) {}
  }
  updateSubtitleOverlay();
  drawWaveform();
  if (autoplay) {
    if (state.useSeparateAudio && audio.src) audio.play().catch(() => {});
    v.play().catch(() => {});
  }
}

export function bindPlayerEvents() {
  on("player:seek", ({ time, autoplay = false } = {}) => seekTo(time, autoplay));

  const video = $("videoPlayer");
  const audio = $("audioTrack");
  const updatePlayState = () => {
    $("btnPlayPause").textContent = video.paused ? "▶ 播放" : "⏸ 暫停";
  };

  video.addEventListener("play", () => {
    updatePlayState();
    if (state.useSeparateAudio && audio.src && audio.paused) {
      try {
        audio.currentTime = video.currentTime || 0;
        audio.playbackRate = video.playbackRate || 1;
      } catch (_) {}
      audio.play().catch(() => {});
    }
  });
  video.addEventListener("pause", () => {
    updatePlayState();
    if (state.useSeparateAudio && !audio.paused) audio.pause();
    updateSubtitleOverlay({ immediateExact: true });
  });
  video.addEventListener("waiting", () => {
    if (state.useSeparateAudio && !audio.paused) audio.pause();
  });
  video.addEventListener("playing", () => {
    if (state.useSeparateAudio && audio.src && audio.paused && !video.paused) {
      try {
        if (Math.abs((audio.currentTime || 0) - (video.currentTime || 0)) > 0.08) {
          audio.currentTime = video.currentTime || 0;
        }
        audio.playbackRate = video.playbackRate || 1;
      } catch (_) {}
      audio.play().catch(() => {});
    }
  });
  video.addEventListener("ended", () => {
    updatePlayState();
    if (state.useSeparateAudio && !audio.paused) audio.pause();
    updateSubtitleOverlay({ immediateExact: true });
  });
  video.addEventListener("seeking", () => {
    if (state.useSeparateAudio && audio.src) {
      try { audio.currentTime = video.currentTime || 0; } catch (_) {}
    }
  });
  audio.addEventListener("error", () => {
    if (state.useSeparateAudio) {
      state.useSeparateAudio = false;
      applyVolumeState();
    }
  });
  video.addEventListener("timeupdate", () => {
    const dur = state.activeProject?.media_info?.duration || video.duration || 0;
    $("timeDisplay").textContent = `${formatTime(video.currentTime)} / ${formatTime(dur)}`;
    const nowMs = performance.now();
    if (state.useSeparateAudio && !video.paused && audio.src) {
      if (audio.paused && audio.readyState >= 2) {
        try {
          audio.currentTime = video.currentTime || 0;
        } catch (_) {}
        audio.play().catch(() => {});
      } else if (
        !audio.paused &&
        nowMs - state.lastAudioSyncMs > 1500 &&
        Math.abs((audio.currentTime || 0) - (video.currentTime || 0)) > 0.35
      ) {
        state.lastAudioSyncMs = nowMs;
        try { audio.currentTime = video.currentTime; } catch (_) {}
      }
    }
    if (!video.paused && !isTimelineDragging()) {
      autoFollowPlayhead(video.currentTime || 0);
    }
    updateSubtitleOverlay();
    drawWaveform();
  });
  video.addEventListener("loadedmetadata", () => {
    const dur = state.activeProject?.media_info?.duration || video.duration || 0;
    $("timeDisplay").textContent = `${formatTime(video.currentTime)} / ${formatTime(dur)}`;
    layoutSubtitleStage();
    updateSubtitleOverlay({ immediateExact: true });
    drawWaveform();
  });

  const playerWrap = document.querySelector(".player-wrap");
  if (playerWrap && typeof ResizeObserver !== "undefined") {
    new ResizeObserver(() => {
      layoutSubtitleStage();
      updateSubtitleOverlay();
    }).observe(playerWrap);
  }

  initSubtitleDragging();
  initPreviewResizer();
  initWaveformInteraction();

  $("btnPlayPause").addEventListener("click", togglePlayback);
  $("btnStepBack").addEventListener("click", () => seekTo((video.currentTime || 0) - 2));
  $("btnStepFwd").addEventListener("click", () => seekTo((video.currentTime || 0) + 2));
  $("playbackRate").addEventListener("change", () => {
    const rate = Number($("playbackRate").value);
    video.playbackRate = rate;
    audio.playbackRate = rate;
  });
  $("btnMute").addEventListener("click", () => {
    state.isMuted = !state.isMuted;
    applyVolumeState();
  });
  $("volumeSlider").addEventListener("input", () => {
    const v = Number($("volumeSlider").value) / 100;
    state.volume = v;
    if (v > 0) state.isMuted = false;
    applyVolumeState();
  });
  $("toggleOverlay").addEventListener("change", () => updateSubtitleOverlay({ immediateExact: true }));

  window.addEventListener("resize", () => {
    const wrap = $("playerWrap") || document.querySelector(".player-wrap");
    if (wrap?.classList.contains("custom-height")) {
      const curH = parseFloat(wrap.style.height);
      if (Number.isFinite(curH) && curH > getPreviewMaxHeight()) {
        applyCustomPreviewHeight(curH);
      }
    }
    layoutSubtitleStage();
    updateSubtitleOverlay();
    drawWaveform();
  });
}
