"""FFmpeg + Pillow hardsub MP4 burn-in orchestrator (Apple Silicon VideoToolbox + unified timeline)."""

from __future__ import annotations

import heapq
import os
import subprocess
import tempfile
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Optional

from .config import discover_hk_fonts
from .media import (
    _ensure_ffmpeg,
    compute_target_resolution,
    format_effective_fps_label,
    resolve_target_fps,
)
from .models import BurnInOptions, MediaInfo, SubtitleCue, TextOverlay, WordTiming, resolve_cue_lines
from .renderer import (
    ANIM_DURATION_SEC,
    ANIM_KEYFRAME_BOUNDARIES,
    compute_cue_word_intervals,
    render_subtitle_overlay_png,
)

PARALLEL_RENDER_THRESHOLD = 8
MAX_RENDER_WORKERS = 4

ActiveCueTuple = tuple[float, float, str, str, list[str], list[WordTiming]]
SubSpanTuple = tuple[float, float, float, str, str, list[str], Optional[int]]
OvSpanTuple = tuple[float, float, TextOverlay]
FrameRenderTask = tuple[
    Path,
    str,
    str,
    list[str],
    Optional[int],
    Optional[list[TextOverlay]],
    Optional[float],
    Optional[dict[str, float]],
]


def _anim_keyframe_index(animation: str, elapsed: float) -> Optional[int]:
    """Map elapsed time since entrance to keyframe index `0..N-1`, or `None` once settled/static."""
    if not animation or animation == "none" or elapsed < 0.0 or elapsed >= ANIM_DURATION_SEC:
        return None
    for idx in range(len(ANIM_KEYFRAME_BOUNDARIES) - 1):
        if elapsed < ANIM_KEYFRAME_BOUNDARIES[idx + 1]:
            return idx
    return None


def _keyframe_midpoint(kf_idx: Optional[int]) -> Optional[float]:
    if kf_idx is None:
        return None
    return (ANIM_KEYFRAME_BOUNDARIES[kf_idx] + ANIM_KEYFRAME_BOUNDARIES[kf_idx + 1]) * 0.5


def _prepare_clipped_timeline_inputs(
    cues: Sequence[SubtitleCue],
    text_overlays: Optional[Sequence[TextOverlay]],
    media_info: MediaInfo,
    options: BurnInOptions,
    *,
    source_language: str = "yue",
) -> tuple[float, Optional[float], list[ActiveCueTuple], list[TextOverlay]]:
    """Anchor burn duration to `media_info.duration` (when > 0) and clip/drop cues & overlays past EOF."""
    has_known_duration = bool(media_info.duration and media_info.duration > 0.0)
    clip_end: Optional[float] = float(media_info.duration) if has_known_duration else None

    if has_known_duration:
        duration = max(float(media_info.duration), 0.5)
    else:
        duration = max(max((float(c.end) for c in cues), default=0.0), 0.5)

    # Sort and sanitize non-overlapping subtitle segments (dropping past-EOF & zero/negative durations)
    sorted_cues = sorted(cues, key=lambda c: (c.start, c.end))
    active_cues: list[ActiveCueTuple] = []
    for cue in sorted_cues:
        s = max(0.0, float(cue.start))
        if clip_end is not None and s >= clip_end:
            continue
        raw_end = float(cue.end)
        if clip_end is not None:
            e = min(raw_end, clip_end)
            if e <= s:
                continue
        else:
            e = max(s + 0.08, raw_end)

        p, sec = resolve_cue_lines(cue, options.style, source_language=source_language)
        if not p and not sec:
            continue

        if active_cues and s < active_cues[-1][1]:
            prev_s, _, prev_p, prev_sec, prev_hl, prev_words = active_cues[-1]
            if s > prev_s + 0.04:
                active_cues[-1] = (prev_s, s, prev_p, prev_sec, prev_hl, prev_words)
            else:
                s = active_cues[-1][1]
                if clip_end is not None:
                    e = min(raw_end, clip_end)
                    if e <= s:
                        continue
                else:
                    e = max(e, s + 0.08)

        if clip_end is not None and (s >= clip_end or e <= s):
            continue
        active_cues.append((s, e, p, sec, list(cue.highlights or []), list(cue.words or [])))

    visible_overlays: list[TextOverlay] = []
    for ov in text_overlays or []:
        if not ov.visible or not (ov.text or "").strip():
            continue
        os_t = max(0.0, float(ov.start))
        if clip_end is not None:
            if os_t >= clip_end:
                continue
            if ov.end is not None:
                oe_t = min(float(ov.end), clip_end)
                if oe_t <= os_t:
                    continue
        elif ov.end is not None and float(ov.end) <= os_t:
            continue
        visible_overlays.append(ov)

    return duration, clip_end, active_cues, visible_overlays


def _sweep_unified_timeline(
    boundaries: Sequence[float],
    sub_spans: Sequence[SubSpanTuple],
    ov_spans: Sequence[OvSpanTuple],
) -> list[tuple[float, float, Optional[SubSpanTuple], list[tuple[float, TextOverlay]]]]:
    """O((S + O) log(S + O) + B) sorted sweep mapping each boundary interval to its active subtitle & overlays.

    Preserves exact priority semantics of the original linear scan:
    - First matching span in `sub_spans` order wins if multiple subtitle spans overlap `mid`.
    - Active overlays preserve original `ov_spans` z-order.
    """
    sub_indexed = sorted(enumerate(sub_spans), key=lambda item: (item[1][0], item[0]))
    ov_indexed = sorted(enumerate(ov_spans), key=lambda item: (item[1][0], item[0]))

    sub_ptr = 0
    ov_ptr = 0
    sub_count = len(sub_indexed)
    ov_count = len(ov_indexed)

    active_sub_map: dict[int, SubSpanTuple] = {}
    sub_end_heap: list[tuple[float, int]] = []
    active_ov_map: dict[int, OvSpanTuple] = {}
    ov_end_heap: list[tuple[float, int]] = []

    segments: list[tuple[float, float, Optional[SubSpanTuple], list[tuple[float, TextOverlay]]]] = []
    for seg_i in range(len(boundaries) - 1):
        t0 = boundaries[seg_i]
        t1 = boundaries[seg_i + 1]
        if t1 - t0 < 0.01:
            continue
        mid = (t0 + t1) * 0.5

        while sub_ptr < sub_count and sub_indexed[sub_ptr][1][0] <= mid:
            sidx, sp = sub_indexed[sub_ptr]
            sub_ptr += 1
            if sp[1] > mid:
                active_sub_map[sidx] = sp
                heapq.heappush(sub_end_heap, (sp[1], sidx))
        while sub_end_heap and sub_end_heap[0][0] <= mid:
            _, expired_sidx = heapq.heappop(sub_end_heap)
            active_sub_map.pop(expired_sidx, None)

        while ov_ptr < ov_count and ov_indexed[ov_ptr][1][0] <= mid:
            oidx, ov_sp = ov_indexed[ov_ptr]
            ov_ptr += 1
            if ov_sp[1] > mid:
                active_ov_map[oidx] = ov_sp
                heapq.heappush(ov_end_heap, (ov_sp[1], oidx))
        while ov_end_heap and ov_end_heap[0][0] <= mid:
            _, expired_oidx = heapq.heappop(ov_end_heap)
            active_ov_map.pop(expired_oidx, None)

        sub_match = active_sub_map[min(active_sub_map)] if active_sub_map else None
        active_ovs = [
            (active_ov_map[oidx][0], active_ov_map[oidx][2])
            for oidx in sorted(active_ov_map)
        ]
        segments.append((t0, t1, sub_match, active_ovs))

    return segments


def _render_single_frame_task(
    task: FrameRenderTask,
    width: int,
    height: int,
    options: BurnInOptions,
) -> None:
    png_path, p_txt, s_txt, hl_list, w_idx, overlays, sub_elapsed, ov_elapsed = task
    render_subtitle_overlay_png(
        png_path,
        width,
        height,
        p_txt,
        s_txt,
        options,
        highlights=hl_list,
        active_word_index=w_idx,
        text_overlays=overlays,
        sub_anim_elapsed=sub_elapsed,
        overlay_anim_elapsed=ov_elapsed,
    )


def _execute_render_tasks(
    tasks: Sequence[FrameRenderTask],
    width: int,
    height: int,
    options: BurnInOptions,
    progress_cb: Optional[Callable[[float, str], None]],
    progress_label: str,
) -> None:
    """Render planned PNG frames sequentially for small batches or in parallel via ThreadPoolExecutor."""
    total = len(tasks)
    if total == 0:
        return
    max_workers = min(MAX_RENDER_WORKERS, os.cpu_count() or 1)
    if total < PARALLEL_RENDER_THRESHOLD or max_workers <= 1:
        for idx, task in enumerate(tasks):
            _render_single_frame_task(task, width, height, options)
            if progress_cb and (idx % 10 == 0 or idx == total - 1):
                progress_cb(0.05 + 0.25 * ((idx + 1) / total), progress_label)
        return

    # Warm shared read-only font list once on main thread; per-thread FreeType caches live in renderer._FONT_TLS
    discover_hk_fonts()
    completed = 0
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = [
            pool.submit(_render_single_frame_task, task, width, height, options)
            for task in tasks
        ]
        for fut in as_completed(futures):
            fut.result()
            completed += 1
            if progress_cb and (completed % 8 == 0 or completed == total):
                progress_cb(0.05 + 0.25 * (completed / total), progress_label)


def burn_in_hardsubs(
    media_path: Path,
    output_path: Path,
    cues: Sequence[SubtitleCue],
    media_info: MediaInfo,
    options: BurnInOptions,
    progress_cb: Optional[Callable[[float, str], None]] = None,
    *,
    source_language: str = "yue",
    text_overlays: Optional[Sequence[TextOverlay]] = None,
) -> Path:
    """Burn Hong Kong Cantonese hardsubs into a video file using Pillow overlays + FFmpeg.

    Works reliably even when ffmpeg is compiled without libass/libfreetype,
    with full PingFang HK typography, aspect-ratio-preserving scaling up to 4K,
    and Apple Silicon hardware encoding.
    """
    ffmpeg, _ = _ensure_ffmpeg()
    if not media_info.has_video or media_info.width <= 0 or media_info.height <= 0:
        raise RuntimeError("呢個檔案係純音訊檔，無法燒錄硬字幕（請匯出 SRT/VTT 字幕檔）。")

    src_w = media_info.width
    src_h = media_info.height
    width, height = compute_target_resolution(src_w, src_h, options.output_resolution)
    needs_scale = (width != src_w) or (height != src_h)

    duration, clip_end, active_cues, visible_overlays = _prepare_clipped_timeline_inputs(
        cues,
        text_overlays,
        media_info,
        options,
        source_language=source_language,
    )

    has_sub_anim = getattr(options, "subtitle_animation", "none") != "none"
    has_ov_anim = any(getattr(ov, "animation", "none") != "none" for ov in visible_overlays)

    if progress_cb:
        mode_note = "（卡拉 OK 逐字高亮）" if options.karaoke_mode != "off" else ""
        anim_note = "（動態綜藝動畫）" if (has_sub_anim or has_ov_anim) else ""
        ov_note = f" + {len(visible_overlays)} 個額外文字圖層" if visible_overlays else ""
        progress_cb(0.05, f"正在渲染 {len(active_cues)} 句字幕圖層{mode_note}{anim_note}{ov_note}...")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="hksrt_burn_") as tmp:
        tmp_dir = Path(tmp)
        blank_png = tmp_dir / "blank.png"
        render_subtitle_overlay_png(blank_png, width, height, "", "", options)

        concat_lines = ["ffconcat version 1.0"]
        last_png = blank_png
        render_tasks: list[FrameRenderTask] = []

        if not visible_overlays and not has_sub_anim:
            cursor = 0.0
            for idx, (s, e, p_text, sec_text, cue_hl, cue_words) in enumerate(active_cues):
                if s > cursor + 0.005:
                    gap_dur = s - cursor
                    concat_lines.append(f"file '{blank_png.name}'")
                    concat_lines.append(f"duration {gap_dur:.6f}")
                    last_png = blank_png
                    cursor += gap_dur

                if options.karaoke_mode != "off":
                    word_intervals = compute_cue_word_intervals(p_text, cursor, e, cue_words)
                    for w_i, (ws, we, word_idx) in enumerate(word_intervals):
                        w_png = tmp_dir / f"cue_{idx:05d}_w{w_i:03d}.png"
                        render_tasks.append((w_png, p_text, sec_text, cue_hl, word_idx, None, None, None))
                        dur_w = max(0.02, we - ws)
                        concat_lines.append(f"file '{w_png.name}'")
                        concat_lines.append(f"duration {dur_w:.6f}")
                        last_png = w_png
                        cursor += dur_w
                else:
                    cue_png = tmp_dir / f"cue_{idx:05d}.png"
                    render_tasks.append((cue_png, p_text, sec_text, cue_hl, None, None, None, None))
                    dur = max(0.04, e - cursor) if clip_end is None else max(0.01, e - cursor)
                    concat_lines.append(f"file '{cue_png.name}'")
                    concat_lines.append(f"duration {dur:.6f}")
                    last_png = cue_png
                    cursor += dur

            if cursor < duration + 0.2:
                concat_lines.append(f"file '{blank_png.name}'")
                concat_lines.append(f"duration {(duration + 0.2 - cursor):.6f}")
                last_png = blank_png

            _execute_render_tasks(render_tasks, width, height, options, progress_cb, "渲染字幕圖層中...")
        else:
            # Unified timeline event-splitting: composite subtitles + freely timed extra text overlays
            # + crisp entrance animation keyframes (6 frames over 0.26s, then 1 cached static frame)
            end_limit = duration + 0.2
            finite_cap = clip_end if clip_end is not None else end_limit
            sub_spans: list[SubSpanTuple] = []
            for s, e, p_text, sec_text, cue_hl, cue_words in active_cues:
                if options.karaoke_mode != "off":
                    for ws, we, word_idx in compute_cue_word_intervals(p_text, s, e, cue_words):
                        sub_spans.append((ws, we, s, p_text, sec_text, cue_hl, word_idx))
                else:
                    sub_spans.append((s, e, s, p_text, sec_text, cue_hl, None))

            ov_spans: list[OvSpanTuple] = []
            for ov in visible_overlays:
                os_t = max(0.0, float(ov.start))
                if os_t >= finite_cap - 0.01:
                    continue
                if ov.end is None:
                    oe_t = end_limit
                else:
                    raw_end = float(ov.end)
                    if raw_end <= os_t:
                        continue
                    oe_t = min(finite_cap, max(os_t + 0.04, raw_end)) if clip_end is None else min(finite_cap, raw_end)
                if oe_t > os_t + 0.005:
                    ov_spans.append((os_t, oe_t, ov))

            raw_pts = [0.0, end_limit]
            for s, e, _cue_s, *_ in sub_spans:
                raw_pts.extend([max(0.0, s), min(end_limit, e)])
            if has_sub_anim:
                for s, e, *_ in active_cues:
                    for offset in ANIM_KEYFRAME_BOUNDARIES:
                        pt = s + offset
                        if s <= pt < e:
                            raw_pts.append(min(end_limit, pt))
            for os_t, oe_t, ov in ov_spans:
                raw_pts.extend([os_t, oe_t])
                if getattr(ov, "animation", "none") != "none":
                    for offset in ANIM_KEYFRAME_BOUNDARIES:
                        pt = os_t + offset
                        if os_t <= pt < oe_t:
                            raw_pts.append(min(end_limit, pt))
            raw_pts.sort()

            boundaries: list[float] = []
            for pt in raw_pts:
                if not boundaries or pt - boundaries[-1] >= 0.015:
                    boundaries.append(pt)
            if boundaries[-1] < end_limit - 0.01:
                boundaries.append(end_limit)

            segments = _sweep_unified_timeline(boundaries, sub_spans, ov_spans)
            rendered_cache: dict[tuple, Path] = {}
            frame_counter = 0
            sub_anim_name = getattr(options, "subtitle_animation", "none")

            for t0, t1, sub_match, active_ovs in segments:
                dur_seg = t1 - t0
                mid = (t0 + t1) * 0.5
                if sub_match is None and not active_ovs:
                    png_file = blank_png
                else:
                    p_txt = sub_match[3] if sub_match else ""
                    s_txt = sub_match[4] if sub_match else ""
                    hl_list = sub_match[5] if sub_match else []
                    w_idx = sub_match[6] if sub_match else None
                    sub_kf = _anim_keyframe_index(sub_anim_name, mid - sub_match[2]) if sub_match else None
                    ov_kfs = tuple(
                        (ov.id, _anim_keyframe_index(getattr(ov, "animation", "none"), mid - os_t))
                        for os_t, ov in active_ovs
                    )
                    cache_key = (p_txt, s_txt, tuple(hl_list), w_idx, sub_kf, ov_kfs)
                    png_file = rendered_cache.get(cache_key)
                    if png_file is None:
                        png_file = tmp_dir / f"frame_{frame_counter:05d}.png"
                        frame_counter += 1
                        ov_elapsed_map = {
                            ov_id: _keyframe_midpoint(kf)
                            for ov_id, kf in ov_kfs
                            if kf is not None
                        }
                        rendered_cache[cache_key] = png_file
                        render_tasks.append((
                            png_file,
                            p_txt,
                            s_txt,
                            hl_list,
                            w_idx,
                            [ov for _, ov in active_ovs],
                            _keyframe_midpoint(sub_kf),
                            ov_elapsed_map or None,
                        ))

                concat_lines.append(f"file '{png_file.name}'")
                concat_lines.append(f"duration {dur_seg:.6f}")
                last_png = png_file

            _execute_render_tasks(render_tasks, width, height, options, progress_cb, "渲染字幕與動畫花字圖層中...")

        # FFmpeg concat demuxer requires repeating final file entry without duration
        concat_lines.append(f"file '{last_png.name}'")

        concat_file = tmp_dir / "overlays.ffconcat"
        concat_file.write_text("\n".join(concat_lines) + "\n", encoding="utf-8")

        # Resolve output frame rate (auto caps >60fps sources like iPhone 120fps to 60fps CFR
        # so Apple QuickTime / Photos do not misdetect the exported MP4 as a Slo-Mo clip).
        cap_fps = resolve_target_fps(media_info.fps, options.output_fps)
        effective_fps_label = format_effective_fps_label(media_info.fps, options.output_fps)

        if progress_cb:
            progress_cb(0.32, f"FFmpeg 正在合成硬字幕影片 ({width}×{height} · {effective_fps_label})...")

        base_filters: list[str] = []
        if cap_fps:
            base_filters.append(f"fps={cap_fps}")
        if needs_scale:
            base_filters.append(f"scale={width}:{height}:flags=lanczos")
            base_filters.append("setsar=1")

        if base_filters:
            filter_complex = f"[0:v]{','.join(base_filters)}[base];[base][1:v]overlay=0:0:eof_action=pass:format=auto"
        else:
            filter_complex = "[0:v][1:v]overlay=0:0:eof_action=pass:format=auto"

        keep_high_fps = cap_fps is None and bool(media_info.fps and media_info.fps > 60.5)
        tmp_out = output_path.with_name(f".{output_path.stem}.{tmp_dir.name}.tmp.mp4")

        def _run_encode(vcodec_args: list[str]) -> subprocess.CompletedProcess:
            movflags = "+faststart+use_metadata_tags" if keep_high_fps else "+faststart"
            qt_meta_args = (
                ["-metadata", "com.apple.quicktime.full-frame-rate-playback-intent=1"]
                if keep_high_fps
                else []
            )
            stderr_log = tmp_dir / "ffmpeg_stderr.log"
            cmd = [
                ffmpeg,
                "-y",
                "-i", str(media_path),
                "-f", "concat",
                "-safe", "0",
                "-i", str(concat_file),
                "-filter_complex", filter_complex,
                "-map", "0:a?",
                *(["-r", str(cap_fps)] if cap_fps else []),
                *vcodec_args,
                "-pix_fmt", "yuv420p",
                "-c:a", "aac",
                "-b:a", "192k",
                "-movflags", movflags,
                *qt_meta_args,
                "-progress", "pipe:1",
                "-nostats",
                str(tmp_out),
            ]
            # Redirect stderr to a file inside tmp_dir to prevent OS pipe-buffer deadlock on long videos
            with stderr_log.open("w+", encoding="utf-8", errors="replace") as err_f:
                with subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=err_f,
                    text=True,
                ) as proc:
                    assert proc.stdout is not None
                    for line in proc.stdout:
                        line = line.strip()
                        if line.startswith("out_time_ms=") and progress_cb:
                            try:
                                out_sec = int(line.split("=", 1)[1]) / 1_000_000.0
                                pct = 0.32 + 0.66 * min(1.0, max(0.0, out_sec / duration))
                                progress_cb(pct, f"正在燒錄硬字幕 ({int(pct * 100)}%)...")
                            except Exception:
                                pass
                    rc = proc.wait()
                err_f.flush()
                err_f.seek(0)
                stderr_out = err_f.read()
            return subprocess.CompletedProcess(cmd, rc, "", stderr_out)

        # Try Apple Silicon hardware encoder first, then fallback to libx264; atomically replace target on success
        try:
            res = _run_encode(["-c:v", "h264_videotoolbox", "-q:v", "65"])
            if res.returncode != 0:
                tmp_out.unlink(missing_ok=True)
                res = _run_encode(["-c:v", "libx264", "-preset", "veryfast", "-crf", "20"])
                if res.returncode != 0:
                    tmp_out.unlink(missing_ok=True)
                    raise RuntimeError(f"硬字幕燒錄失敗：{res.stderr[-500:]}")
            tmp_out.replace(output_path)
        finally:
            tmp_out.unlink(missing_ok=True)

    if progress_cb:
        progress_cb(1.0, "硬字幕影片匯出完成！")
    return output_path
