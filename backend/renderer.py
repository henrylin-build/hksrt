"""Pillow RGBA subtitle & extra text overlay renderer (PingFang HK, emphasis, karaoke, drop shadow)."""

from __future__ import annotations

import io
import os
import threading
from collections.abc import Sequence
from functools import lru_cache
from pathlib import Path
from typing import Optional

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from .config import (
    discover_hk_fonts,
    get_default_cjk_font_path,
    get_default_english_font_path,
)
from .models import BurnInOptions, StyleMode, TextOverlay, WordTiming


def _hex_to_rgba(color: str, alpha: float = 1.0) -> tuple[int, int, int, int]:
    c = color.strip().lstrip("#")
    if len(c) == 3:
        c = "".join(ch * 2 for ch in c)
    if len(c) != 6:
        return (255, 255, 255, int(round(alpha * 255)))
    r = int(c[0:2], 16)
    g = int(c[2:4], 16)
    b = int(c[4:6], 16)
    return (r, g, b, max(0, min(255, int(round(alpha * 255)))))


def _has_cjk_chars(text: str) -> bool:
    for ch in text:
        code = ord(ch)
        if 0x4E00 <= code <= 0x9FFF or 0x3400 <= code <= 0x4DBF or 0xF900 <= code <= 0xFAFF or 0x3000 <= code <= 0x303F:
            return True
    return False


def _classify_text_script(text: str) -> str:
    """Classify the dominant/special script of text for font fallback & cache keying."""
    has_hangul = False
    has_kana = False
    has_thai_or_other = False
    has_cjk = False
    for ch in text:
        code = ord(ch)
        if 0xAC00 <= code <= 0xD7AF or 0x1100 <= code <= 0x11FF or 0x3130 <= code <= 0x318F:
            has_hangul = True
        elif 0x3040 <= code <= 0x30FF:
            has_kana = True
        elif 0x0E00 <= code <= 0x0E7F or 0x0600 <= code <= 0x06FF:
            has_thai_or_other = True
        elif 0x4E00 <= code <= 0x9FFF or 0x3400 <= code <= 0x4DBF or 0xF900 <= code <= 0xFAFF or 0x3000 <= code <= 0x303F:
            has_cjk = True
    if has_hangul:
        return "ko"
    if has_kana:
        return "ja"
    if has_thai_or_other:
        return "th"
    if has_cjk:
        return "cjk"
    return "latin"


def _special_script_font_for_key(script_key: str) -> Optional[str]:
    """Return a macOS system font covering Hangul, Japanese Kana, or Thai/extended scripts."""
    if script_key == "ko" and os.path.isfile("/System/Library/Fonts/AppleSDGothicNeo.ttc"):
        return "/System/Library/Fonts/AppleSDGothicNeo.ttc"
    if script_key == "ja" and os.path.isfile("/System/Library/Fonts/ヒラギノ角ゴシック W6.ttc"):
        return "/System/Library/Fonts/ヒラギノ角ゴシック W6.ttc"
    if script_key == "th" and os.path.isfile("/System/Library/Fonts/Supplemental/Arial Unicode.ttf"):
        return "/System/Library/Fonts/Supplemental/Arial Unicode.ttf"
    return None


def _detect_special_script_font(text: str) -> Optional[str]:
    """Return a macOS system font covering Hangul, Japanese Kana, or Thai/extended scripts if present."""
    return _special_script_font_for_key(_classify_text_script(text))


_FONT_PROBE_LOCK = threading.Lock()
_PINGFANG_HK_INDEX_CACHE: dict[str, int] = {}
_FONT_TLS = threading.local()


def _find_pingfang_hk_index(base_path: str) -> int:
    """Probe PingFang.ttc once per process (thread-safely) to find the preferred PingFang HK face index."""
    cached = _PINGFANG_HK_INDEX_CACHE.get(base_path)
    if cached is not None:
        return cached
    with _FONT_PROBE_LOCK:
        cached = _PINGFANG_HK_INDEX_CACHE.get(base_path)
        if cached is not None:
            return cached
        best_idx = 0
        preferred_styles = ("Medium", "Semibold", "Regular")
        found_hk: dict[str, int] = {}
        for idx in range(0, 24):
            try:
                f = ImageFont.truetype(base_path, size=24, index=idx)
                family, style = f.getname()
                if "HK" in family:
                    found_hk[style] = idx
            except Exception:
                break
        for st in preferred_styles:
            if st in found_hk:
                best_idx = found_hk[st]
                break
        else:
            if found_hk:
                best_idx = next(iter(found_hk.values()))
        _PINGFANG_HK_INDEX_CACHE[base_path] = best_idx
        return best_idx


def _parse_font_spec(font_spec: str) -> tuple[str, Optional[int], Optional[str]]:
    """Parse font_path supporting plain path, 'path#index' (TTC face), or 'path@Variation' (variable font)."""
    if "@" in font_spec and not os.path.isfile(font_spec):
        base, var = font_spec.rsplit("@", 1)
        if os.path.isfile(base):
            return base, None, var
    if "#" in font_spec and not os.path.isfile(font_spec):
        base, idx_str = font_spec.rsplit("#", 1)
        if os.path.isfile(base) and idx_str.isdigit():
            return base, int(idx_str), None
    return font_spec, None, None


def _is_latin_only_font(font_spec: Optional[str]) -> bool:
    if not font_spec:
        return False
    base, _, _ = _parse_font_spec(font_spec)
    low = Path(base).name.lower()
    return any(k in low for k in ("sfns", "helveticaneue", "avenir", "inter", "sf-pro", "sfpro", "arial"))


def _load_hk_font_uncached(
    font_path: Optional[str],
    font_size: int,
    prefer_english: bool,
    script_key: str,
) -> ImageFont.FreeTypeFont:
    needs_cjk = script_key in ("cjk", "ja", "ko")
    special_font = _special_script_font_for_key(script_key)
    target_spec = font_path

    if special_font:
        target_spec = special_font
    elif needs_cjk and _is_latin_only_font(target_spec):
        target_spec = get_default_cjk_font_path()
    elif not target_spec:
        target_spec = (
            get_default_english_font_path()
            if (prefer_english and not needs_cjk)
            else get_default_cjk_font_path()
        )

    if not target_spec:
        fonts = discover_hk_fonts()
        if fonts:
            target_spec = fonts[0]["path"]

    if not target_spec:
        return ImageFont.load_default()

    base_path, explicit_idx, variation_name = _parse_font_spec(target_spec)
    if not os.path.isfile(base_path):
        fallback = get_default_cjk_font_path()
        if not fallback:
            return ImageFont.load_default()
        base_path, explicit_idx, variation_name = _parse_font_spec(fallback)

    try:
        if explicit_idx is not None:
            return ImageFont.truetype(base_path, size=font_size, index=explicit_idx)

        # If it's PingFang.ttc, reuse cached PingFang HK face index
        if base_path.endswith(".ttc") and "PingFang" in Path(base_path).name:
            return ImageFont.truetype(base_path, size=font_size, index=_find_pingfang_hk_index(base_path))

        font = ImageFont.truetype(base_path, size=font_size, index=0)
        if variation_name:
            try:
                font.set_variation_by_name(variation_name)
            except Exception:
                pass
        return font
    except OSError:
        fallback = get_default_cjk_font_path()
        if fallback and fallback != target_spec:
            fb_base, fb_idx, _ = _parse_font_spec(fallback)
            try:
                idx = fb_idx if fb_idx is not None else (
                    _find_pingfang_hk_index(fb_base)
                    if fb_base.endswith(".ttc") and "PingFang" in Path(fb_base).name
                    else 0
                )
                return ImageFont.truetype(fb_base, size=font_size, index=idx)
            except OSError:
                pass
        return ImageFont.load_default()


def _get_thread_font_loader():
    """Return a per-thread LRU cache of FreeTypeFont instances so FT_Face handles are never shared across threads."""
    loader = getattr(_FONT_TLS, "loader", None)
    if loader is None:
        loader = lru_cache(maxsize=128)(_load_hk_font_uncached)
        _FONT_TLS.loader = loader
    return loader


def _load_hk_font_cached(
    font_path: Optional[str],
    font_size: int,
    prefer_english: bool,
    script_key: str,
) -> ImageFont.FreeTypeFont:
    return _get_thread_font_loader()(font_path, font_size, prefer_english, script_key)


_load_hk_font_cached.cache_info = lambda: _get_thread_font_loader().cache_info()  # type: ignore[attr-defined]
_load_hk_font_cached.cache_clear = lambda: _get_thread_font_loader().cache_clear()  # type: ignore[attr-defined]


def _load_hk_font(
    font_path: Optional[str],
    font_size: int,
    *,
    prefer_english: bool = False,
    text: str = "",
) -> ImageFont.FreeTypeFont:
    """Load a thread-local cached FreeType font, supporting PingFang HK TTC, '#index' TTC faces, and '@Variation' variable fonts.

    Automatically falls back to PingFang HK if CJK characters are present and a Latin-only font was requested.
    """
    script_key = _classify_text_script(text)
    return _load_hk_font_cached(font_path, font_size, prefer_english, script_key)


_load_hk_font.cache_info = _load_hk_font_cached.cache_info  # type: ignore[attr-defined]
_load_hk_font.cache_clear = _load_hk_font_cached.cache_clear  # type: ignore[attr-defined]


def _wrap_subtitle_line(
    text: str,
    font: ImageFont.FreeTypeFont,
    max_width: int,
    draw: ImageDraw.ImageDraw,
    stroke_width: int,
) -> list[str]:
    """Wrap CJK/English mixed subtitle line cleanly within max_width pixels."""
    if not text:
        return []
    lines: list[str] = []
    for raw_line in text.splitlines():
        raw_line = raw_line.strip()
        if not raw_line:
            continue
        bbox = draw.textbbox((0, 0), raw_line, font=font, stroke_width=stroke_width)
        if (bbox[2] - bbox[0]) <= max_width:
            lines.append(raw_line)
            continue

        current = ""
        i = 0
        n = len(raw_line)
        while i < n:
            # Keep ASCII words + attached trailing punctuation intact when wrapping English text
            if raw_line[i].isascii() and raw_line[i].isalnum():
                j = i
                while j < n and raw_line[j].isascii() and (raw_line[j].isalnum() or raw_line[j] in "'-_"):
                    j += 1
                while j < n and raw_line[j] in ".,!?;:\"'":
                    j += 1
                token = raw_line[i:j]
                i = j
            else:
                token = raw_line[i]
                i += 1

            trial = (current + token).strip()
            tb = draw.textbbox((0, 0), trial, font=font, stroke_width=stroke_width)
            if current and (tb[2] - tb[0]) > max_width:
                lines.append(current.strip())
                current = token.lstrip()
            else:
                current += token
        if current.strip():
            lines.append(current.strip())
    return lines


def _tokenize_line_words(line: str) -> list[tuple[str, bool]]:
    """Split a display line into `(token, is_word)` pairs for karaoke and per-word styling.

    - ASCII words (including numbers, contractions, %) stay intact as single word units.
    - CJK characters become individual word units (attaching trailing punctuation).
    - Whitespace is preserved as `(spaces, False)`.
    """
    tokens: list[tuple[str, bool]] = []
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if ch.isspace():
            j = i
            while j < n and line[j].isspace():
                j += 1
            tokens.append((line[i:j], False))
            i = j
        elif ch.isascii() and (ch.isalnum() or ch in "$€£¥@#"):
            j = i + 1
            while j < n and line[j].isascii() and (line[j].isalnum() or line[j] in "'-_.,%$€£¥"):
                j += 1
            # Don't swallow trailing sentence punctuation into the word if followed by space?
            # Keeping trailing punctuation with the word prevents lonely punct tokens in pill mode.
            while j < n and line[j] in "!?;:\"'":
                j += 1
            tokens.append((line[i:j], True))
            i = j
        else:
            j = i + 1
            while j < n and line[j] in "，,。.！？?!、；;:：…」』”’)]":
                j += 1
            is_punct_only = all(c in "，,。.！？?!、；;:：…—-()[]「」『』\"'“”‘’" for c in line[i:j])
            tokens.append((line[i:j], not is_punct_only))
            i = j
    return tokens


def _compute_emphasis_mask(text: str, highlights: Optional[Sequence[str]]) -> list[bool]:
    """Return a per-character boolean mask marking all spans matching any highlight phrase."""
    n = len(text)
    mask = [False] * n
    if not text or not highlights:
        return mask
    low = text.lower()
    for term in highlights:
        t = (term or "").strip()
        if not t:
            continue
        t_low = t.lower()
        t_len = len(t_low)
        start = 0
        while True:
            idx = low.find(t_low, start)
            if idx < 0:
                break
            # For ASCII words, avoid partial matches inside longer ASCII words (e.g. 'in' inside 'China')
            if t_low[0].isascii() and t_low[0].isalnum() and idx > 0 and low[idx - 1].isascii() and low[idx - 1].isalnum():
                start = idx + 1
                continue
            end = idx + t_len
            if t_low[-1].isascii() and t_low[-1].isalnum() and end < n and low[end].isascii() and low[end].isalnum():
                start = idx + 1
                continue
            for k in range(idx, min(n, end)):
                mask[k] = True
            start = end
    return mask


def compute_cue_word_intervals(
    text: str,
    start: float,
    end: float,
    words: Optional[Sequence[WordTiming]] = None,
) -> list[tuple[float, float, int]]:
    """Compute `(t_start, t_end, word_index)` intervals for karaoke rendering across `text`.

    Uses ASR `words` timestamps when aligned to the display word count, otherwise smoothly
    interpolates durations proportional to word visual length so karaoke works on every cue.
    """
    dur = max(0.08, end - start)
    word_tokens = [tok for tok, is_w in _tokenize_line_words(text.replace("\n", " ")) if is_w]
    num_words = len(word_tokens)
    if num_words <= 1:
        return [(start, end, 0)]

    # Use raw ASR word timings when count matches display word tokens, strictly monotonic within [start, end]
    if words and len(words) == num_words:
        min_step = min(0.04, dur / max(1, num_words))
        intervals: list[tuple[float, float, int]] = []
        cursor = start
        for idx, wt in enumerate(words):
            remaining = num_words - idx - 1
            max_ws = end - min_step * (remaining + 1)
            ws = start if idx == 0 else max(cursor, min(max_ws, float(wt.start)))
            max_we = end - min_step * remaining
            if idx == num_words - 1:
                we = end
            else:
                raw_next = float(words[idx + 1].start)
                target_we = max(float(wt.end), raw_next)
                we = max(ws + min_step, min(max_we, target_we))
            we = max(ws, min(end, we))
            intervals.append((round(ws, 4), round(we, 4), idx))
            cursor = we
        return intervals

    # Smooth character-weighted interpolation strictly partitioned within [start, end]
    weights = [
        max(1.2, sum(1.6 if ord(ch) >= 128 else 0.7 for ch in tok))
        for tok in word_tokens
    ]
    total_w = sum(weights) or float(num_words)
    intervals = []
    cursor = start
    for idx, wt in enumerate(weights):
        seg_dur = dur * (wt / total_w)
        nxt = end if idx == num_words - 1 else min(end, cursor + seg_dur)
        nxt = max(cursor, nxt)
        intervals.append((round(cursor, 4), round(nxt, 4), idx))
        cursor = nxt
    return intervals


# --- Variety & Subtitle Entrance Animation Keyframes (shared by Pillow renderer & FFmpeg burn-in) ---

ANIM_DURATION_SEC = 0.26
# 6 entrance keyframes across 0.26s (~23fps motion during entrance, then 1 static PNG for the rest of the cue)
ANIM_KEYFRAME_BOUNDARIES: tuple[float, ...] = (0.0, 0.04, 0.08, 0.12, 0.16, 0.21, ANIM_DURATION_SEC)


def compute_animation_transform(animation: str, elapsed: Optional[float]) -> tuple[float, float, float, float]:
    """Return `(scale, offset_y_ratio, extra_rotation_deg, opacity)` at `elapsed` seconds since entrance.

    When `animation == 'none'` or `elapsed` is None / >= `ANIM_DURATION_SEC`, returns identity `(1.0, 0.0, 0.0, 1.0)`.
    """
    if not animation or animation == "none" or elapsed is None or elapsed >= ANIM_DURATION_SEC:
        return (1.0, 0.0, 0.0, 1.0)
    p = max(0.0, min(1.0, float(elapsed) / ANIM_DURATION_SEC))

    if animation == "pop":
        # Elastic jelly bounce: 0.45 -> 1.15 -> 0.96 -> 1.0
        if p < 0.45:
            t = p / 0.45
            scale = 0.45 + (1.15 - 0.45) * (1.0 - (1.0 - t) ** 2)
        elif p < 0.78:
            t = (p - 0.45) / 0.33
            scale = 1.15 + (0.96 - 1.15) * t
        else:
            t = (p - 0.78) / 0.22
            scale = 0.96 + (1.0 - 0.96) * t
        opacity = min(1.0, 0.25 + p * 2.5)
        return (round(scale, 4), 0.0, 0.0, round(opacity, 3))

    if animation == "slam":
        # Heavy variety slam: 1.46 -> 0.93 -> 1.0 with slight impact wobble
        if p < 0.42:
            t = p / 0.42
            scale = 1.46 + (0.93 - 1.46) * (t * t)
            extra_rot = -2.4 * (1.0 - t)
        elif p < 0.74:
            t = (p - 0.42) / 0.32
            scale = 0.93 + (1.03 - 0.93) * t
            extra_rot = 1.8 * (1.0 - t)
        else:
            t = (p - 0.74) / 0.26
            scale = 1.03 + (1.0 - 1.03) * t
            extra_rot = 0.0
        opacity = min(1.0, 0.3 + p * 2.6)
        return (round(scale, 4), 0.0, round(extra_rot, 2), round(opacity, 3))

    if animation == "slide":
        # Crisp ease-out slide-up (+3.2% video height -> 0)
        eased = 1.0 - (1.0 - p) ** 3
        offset_y_ratio = 0.032 * (1.0 - eased)
        opacity = min(1.0, 0.15 + eased * 0.95)
        return (1.0, round(offset_y_ratio, 5), 0.0, round(opacity, 3))

    return (1.0, 0.0, 0.0, 1.0)


def _apply_layer_transform_and_composite(
    base_img: Image.Image,
    local_layer: Image.Image,
    center_x: int,
    center_y: int,
    *,
    scale_factor: float = 1.0,
    rotation_deg: float = 0.0,
    opacity: float = 1.0,
) -> Image.Image:
    """Scale, rotate, fade, and alpha-composite a local RGBA sticker/subtitle onto `base_img` centered at `(center_x, center_y)`."""
    layer = local_layer
    if abs(scale_factor - 1.0) > 0.005:
        nw = max(2, int(round(layer.width * scale_factor)))
        nh = max(2, int(round(layer.height * scale_factor)))
        layer = layer.resize((nw, nh), resample=Image.Resampling.BICUBIC)
    if abs(rotation_deg) > 0.05:
        # PIL rotates counter-clockwise for positive angles; CSS rotate(+deg) is clockwise -> negate for 100% WYSIWYG parity
        layer = layer.rotate(-rotation_deg, resample=Image.Resampling.BICUBIC, expand=True)
    if opacity < 0.995:
        r, g, b, a = layer.split()
        a = a.point(lambda px, op=max(0.0, opacity): int(round(px * op)))
        layer = Image.merge("RGBA", (r, g, b, a))

    paste_x = int(round(center_x - layer.width / 2))
    paste_y = int(round(center_y - layer.height / 2))
    canvas = Image.new("RGBA", base_img.size, (0, 0, 0, 0))
    canvas.paste(layer, (paste_x, paste_y))
    return Image.alpha_composite(base_img, canvas)


def _draw_text_overlay_on_image(
    img: Image.Image,
    overlay: TextOverlay,
    width: int,
    height: int,
    *,
    anim_elapsed: Optional[float] = None,
) -> Image.Image:
    """Composite a single freely positioned TextOverlay (with optional double stroke, tilt & animation) onto `img`."""
    clean_text = (overlay.text or "").strip()
    if not clean_text or not overlay.visible:
        return img

    measure_draw = ImageDraw.Draw(img)
    scale = min(width, height) / 1080.0
    font_px = max(10, int(round(overlay.font_size * scale)))
    stroke_w = max(0, int(round(overlay.stroke_width * scale))) if overlay.stroke_width > 0 else 0
    outer_stroke_w = (
        max(0, int(round(overlay.outer_stroke_width * scale)))
        if (overlay.outer_stroke_width > 0 and overlay.outer_stroke_color)
        else 0
    )
    total_stroke_w = stroke_w + outer_stroke_w
    max_text_w = max(40, int(round(width * overlay.max_width_ratio)))

    # Prefer English business font if text is purely ASCII and no explicit CJK font is required
    is_ascii_only = all(ord(ch) < 128 for ch in clean_text)
    font = _load_hk_font(
        overlay.font_path,
        font_px,
        prefer_english=is_ascii_only and not overlay.font_path,
        text=clean_text,
    )
    lines = _wrap_subtitle_line(clean_text, font, max_text_w, measure_draw, total_stroke_w)
    if not lines:
        return img

    line_gap = max(4, int(round(font_px * 0.24)))
    row_metrics: list[tuple[int, int, int, int]] = []
    total_h = 0
    max_row_w = 0
    for line in lines:
        bbox = measure_draw.textbbox((0, 0), line, font=font, stroke_width=total_stroke_w)
        tw = bbox[2] - bbox[0]
        th = bbox[3] - bbox[1]
        row_metrics.append((tw, th, bbox[0], bbox[1]))
        max_row_w = max(max_row_w, tw)
        total_h += th
    total_h += line_gap * (len(lines) - 1)

    pad_x = max(8, int(round(font_px * 0.42)))
    pad_y = max(5, int(round(font_px * 0.24)))
    edge_pad = max(6, int(round(12 * scale)))

    center_x = int(round(width * overlay.pos_x))
    half_box_w = max_row_w // 2 + pad_x
    min_cx = min(width // 2, edge_pad + half_box_w)
    max_cx = max(width // 2, width - edge_pad - half_box_w)
    center_x = max(min_cx, min(max_cx, center_x))

    anim_scale, anim_dy_ratio, anim_extra_rot, anim_opacity = compute_animation_transform(
        overlay.animation, anim_elapsed
    )
    half_box_h = total_h // 2 + pad_y
    min_cy = min(height // 2, edge_pad + half_box_h)
    max_cy = max(height // 2, height - edge_pad - half_box_h)
    base_cy = max(min_cy, min(max_cy, int(round(height * overlay.pos_y))))
    center_y = base_cy + int(round(height * anim_dy_ratio))

    total_rot = float(overlay.rotation or 0.0) + anim_extra_rot

    # Build the overlay on a tight local RGBA canvas with safe margin for outer stroke + blurred shadow
    sh_off = max(1, int(round(4 * scale)))
    sh_blur = max(0.0, float(overlay.shadow_blur) * scale)
    margin = max(12, total_stroke_w + sh_off + int(round(sh_blur * 2.5)) + 6)
    local_w = max_row_w + pad_x * 2 + margin * 2
    local_h = total_h + pad_y * 2 + margin * 2
    local_img = Image.new("RGBA", (local_w, local_h), (0, 0, 0, 0))
    local_cx = local_w // 2
    y_start = margin + pad_y

    # Optional semi-transparent rounded background box
    if overlay.bg_enabled and overlay.bg_opacity > 0.0:
        box_left = margin
        box_right = local_w - margin
        box_top = margin
        box_bottom = local_h - margin
        radius = max(4, int(round(font_px * 0.24)))
        bg_rgba = _hex_to_rgba(overlay.bg_color, overlay.bg_opacity)
        bg_layer = Image.new("RGBA", (local_w, local_h), (0, 0, 0, 0))
        ImageDraw.Draw(bg_layer).rounded_rectangle([box_left, box_top, box_right, box_bottom], radius=radius, fill=bg_rgba)
        local_img = Image.alpha_composite(local_img, bg_layer)

    # Optional soft Gaussian drop shadow
    if overlay.shadow_enabled and overlay.shadow_opacity > 0.0:
        shadow_layer = Image.new("RGBA", (local_w, local_h), (0, 0, 0, 0))
        shadow_draw = ImageDraw.Draw(shadow_layer)
        shadow_rgba = _hex_to_rgba("#000000", overlay.shadow_opacity)
        sy = y_start
        for line, (tw, th, bx, by) in zip(lines, row_metrics, strict=True):
            sx = local_cx - tw // 2 - bx
            shadow_draw.text(
                (sx + sh_off, sy - by + sh_off),
                line,
                font=font,
                fill=shadow_rgba,
                stroke_width=total_stroke_w,
                stroke_fill=shadow_rgba if total_stroke_w > 0 else None,
            )
            sy += th + line_gap
        if sh_blur >= 0.6:
            shadow_layer = shadow_layer.filter(ImageFilter.GaussianBlur(radius=sh_blur))
        local_img = Image.alpha_composite(local_img, shadow_layer)

    local_draw = ImageDraw.Draw(local_img)
    text_rgba = _hex_to_rgba(overlay.text_color, 1.0)
    stroke_rgba = _hex_to_rgba(overlay.stroke_color, 1.0)
    outer_rgba = _hex_to_rgba(overlay.outer_stroke_color, 1.0) if (outer_stroke_w > 0 and overlay.outer_stroke_color) else None

    # Double-layer variety outline: outer border pass first, then inner stroke + foreground fill
    y = y_start
    for line, (tw, th, bx, by) in zip(lines, row_metrics, strict=True):
        x = local_cx - tw // 2 - bx
        if outer_rgba is not None and outer_stroke_w > 0:
            local_draw.text(
                (x, y - by),
                line,
                font=font,
                fill=outer_rgba,
                stroke_width=total_stroke_w,
                stroke_fill=outer_rgba,
            )
        local_draw.text(
            (x, y - by),
            line,
            font=font,
            fill=text_rgba,
            stroke_width=stroke_w,
            stroke_fill=stroke_rgba if stroke_w > 0 else None,
        )
        y += th + line_gap

    return _apply_layer_transform_and_composite(
        img,
        local_img,
        center_x,
        center_y,
        scale_factor=anim_scale,
        rotation_deg=total_rot,
        opacity=anim_opacity,
    )


def render_subtitle_overlay_image(
    width: int,
    height: int,
    primary_text: str,
    secondary_text: str,
    options: BurnInOptions,
    *,
    highlights: Optional[Sequence[str]] = None,
    active_word_index: Optional[int] = None,
    text_overlays: Optional[Sequence[TextOverlay]] = None,
    sub_anim_elapsed: Optional[float] = None,
    overlay_anim_elapsed: Optional[dict[str, float]] = None,
) -> Image.Image:
    """Render a full-frame transparent RGBA PIL Image with pixel-exact HK Cantonese/English subtitles
    and any freely positioned extra text overlays.

    Supports drop shadow (Gaussian blur), per-word color + scale emphasis (`highlights` + `emphasis_scale`),
    karaoke word-level highlighting (`word`, `pill`, `fill`), subtitle entrance animations (`pop`, `slide`, `slam`),
    and variety-show double-outlined animated text overlays. Shared by BOTH live browser preview and
    FFmpeg hardsub burn-in for 100% WYSIWYG parity.
    """
    img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    primary_text = (primary_text or "").strip()
    secondary_text = (secondary_text or "").strip()
    active_extra = [ov for ov in (text_overlays or []) if ov.visible and (ov.text or "").strip()]
    ov_anim_map = overlay_anim_elapsed or {}
    if not primary_text and not secondary_text:
        for ov in active_extra:
            img = _draw_text_overlay_on_image(img, ov, width, height, anim_elapsed=ov_anim_map.get(ov.id))
        return img

    scale = min(width, height) / 1080.0
    primary_size = max(10, int(round(options.font_size * scale)))
    secondary_size = max(9, int(round(primary_size * 0.82)))
    emphasis_scale = max(1.0, min(1.5, float(getattr(options, "emphasis_scale", 1.0) or 1.0)))
    emphasis_size = max(primary_size, int(round(primary_size * emphasis_scale)))
    stroke_w = max(0, int(round(options.stroke_width * scale))) if options.stroke_width > 0 else 0
    emph_stroke_w = max(stroke_w, int(round(stroke_w * emphasis_scale))) if stroke_w > 0 else 0
    max_text_w = max(40, int(round(width * options.max_width_ratio)))

    prefer_en_font = options.style == StyleMode.ENGLISH
    font_primary = _load_hk_font(
        options.font_path,
        primary_size,
        prefer_english=prefer_en_font,
        text=primary_text,
    )
    font_emphasis = (
        _load_hk_font(
            options.font_path,
            emphasis_size,
            prefer_english=prefer_en_font,
            text=primary_text,
        )
        if emphasis_size > primary_size
        else font_primary
    )
    font_secondary = _load_hk_font(
        options.font_path,
        secondary_size,
        prefer_english=prefer_en_font or options.style in (StyleMode.SPOKEN_EN, StyleMode.WRITTEN_EN),
        text=secondary_text,
    )

    primary_color = _hex_to_rgba(options.text_color, 1.0)
    secondary_color = _hex_to_rgba(options.secondary_color, 1.0)
    stroke_color = _hex_to_rgba(options.stroke_color, 1.0)
    emphasis_color = _hex_to_rgba(options.emphasis_color, 1.0)
    karaoke_color = _hex_to_rgba(options.karaoke_color, 1.0)
    karaoke_text_color = _hex_to_rgba(options.karaoke_text_color, 1.0)

    has_highlights = bool(options.emphasis_enabled and highlights)
    use_scaled_emphasis = bool(has_highlights and emphasis_size > primary_size)
    karaoke_mode = options.karaoke_mode if (active_word_index is not None and options.karaoke_mode != "off") else "off"
    use_styled_primary = has_highlights or karaoke_mode != "off"

    measure_draw = ImageDraw.Draw(img)

    # Each row: (line_text, font, base_color, is_primary)
    rendered_rows: list[tuple[str, ImageFont.FreeTypeFont, tuple[int, int, int, int], bool]] = []
    # When scaled emphasis is active, wrap conservatively so fully highlighted lines still stay inside max_text_w
    wrap_limit_primary = int(max_text_w / emphasis_scale) if use_scaled_emphasis else max_text_w
    for line in _wrap_subtitle_line(primary_text, font_primary, max(40, wrap_limit_primary), measure_draw, emph_stroke_w if use_scaled_emphasis else stroke_w):
        rendered_rows.append((line, font_primary, primary_color, True))
    if secondary_text and secondary_text != primary_text:
        for line in _wrap_subtitle_line(secondary_text, font_secondary, max_text_w, measure_draw, stroke_w):
            rendered_rows.append((line, font_secondary, secondary_color, False))

    if not rendered_rows:
        for ov in active_extra:
            img = _draw_text_overlay_on_image(img, ov, width, height, anim_elapsed=ov_anim_map.get(ov.id))
        return img

    # Pre-measure every row (and token layout when styled primary is active so scaled emphasis words never overlap)
    line_gap = max(4, int(round(primary_size * 0.24)))
    # row_metrics: (tw, th, bx, by, row_ascent, use_row_scaled)
    row_metrics: list[tuple[int, int, int, int, int, bool]] = []
    # For styled primary rows: list of (tok, is_word, word_idx, is_emph, offset_x, tok_w, tok_font, tok_ascent, tok_sw)
    row_token_layouts: list[Optional[list[tuple[str, bool, int, bool, float, float, ImageFont.FreeTypeFont, int, int]]]] = []
    total_h = 0
    max_row_w = 0
    running_word_idx = 0

    def _font_metrics_safe(fnt_obj: ImageFont.FreeTypeFont, fallback_size: int) -> tuple[int, int]:
        try:
            asc, desc = fnt_obj.getmetrics()
            return max(1, int(asc)), max(0, int(desc))
        except Exception:
            return max(1, int(round(fallback_size * 0.82))), max(0, int(round(fallback_size * 0.22)))

    prim_asc, prim_desc = _font_metrics_safe(font_primary, primary_size)
    emph_asc, emph_desc = _font_metrics_safe(font_emphasis, emphasis_size)

    for text, fnt, _, is_primary in rendered_rows:
        if is_primary and use_styled_primary:
            emph_mask = _compute_emphasis_mask(text, highlights) if has_highlights else [False] * len(text)
            row_scaled = bool(use_scaled_emphasis and any(emph_mask))
            tokens = _tokenize_line_words(text)
            char_pos = 0
            layout_items: list[tuple[str, bool, int, bool, float, float, ImageFont.FreeTypeFont, int, int]] = []
            base_bbox = measure_draw.textbbox((0, 0), text, font=fnt, stroke_width=stroke_w)
            base_h = base_bbox[3] - base_bbox[1]

            if row_scaled:
                # Start at emph_stroke_w so outer stroke on first/last glyph stays neatly inside the row bbox & bg box
                cursor_x = float(emph_stroke_w)
                row_ascent = prim_asc
                row_descent = prim_desc
                for tok, is_word in tokens:
                    tok_word_idx = running_word_idx if is_word else -1
                    if is_word:
                        running_word_idx += 1
                    tok_emph = any(emph_mask[char_pos : char_pos + len(tok)])
                    tok_fnt = font_emphasis if tok_emph else fnt
                    tok_sw = emph_stroke_w if tok_emph else stroke_w
                    tok_asc = emph_asc if tok_emph else prim_asc
                    tok_desc = emph_desc if tok_emph else prim_desc
                    tok_w = float(measure_draw.textlength(tok, font=tok_fnt))
                    if tok_emph and is_word:
                        pad_e = max(1.0, primary_size * 0.04)
                        if cursor_x > emph_stroke_w:
                            cursor_x += pad_e
                        offset_x = cursor_x
                        cursor_x += tok_w + pad_e
                        row_ascent = max(row_ascent, tok_asc)
                        row_descent = max(row_descent, tok_desc)
                    else:
                        offset_x = cursor_x
                        cursor_x += tok_w
                    layout_items.append((tok, is_word, tok_word_idx, tok_emph, offset_x, tok_w, tok_fnt, tok_asc, tok_sw))
                    char_pos += len(tok)

                tw = int(round(cursor_x + emph_stroke_w))
                th = row_ascent + row_descent + emph_stroke_w * 2
                row_metrics.append((tw, th, 0, 0, row_ascent + emph_stroke_w, True))
                row_token_layouts.append(layout_items)
                max_row_w = max(max_row_w, tw)
                total_h += th
            else:
                for tok, is_word in tokens:
                    tok_word_idx = running_word_idx if is_word else -1
                    if is_word:
                        running_word_idx += 1
                    tok_emph = any(emph_mask[char_pos : char_pos + len(tok)])
                    offset_x = float(measure_draw.textlength(text[:char_pos], font=fnt)) if char_pos > 0 else 0.0
                    tok_w = float(measure_draw.textlength(tok, font=fnt))
                    layout_items.append((tok, is_word, tok_word_idx, tok_emph, offset_x, tok_w, fnt, prim_asc, stroke_w))
                    char_pos += len(tok)
                tw = base_bbox[2] - base_bbox[0]
                th = base_h
                row_metrics.append((tw, th, base_bbox[0], base_bbox[1], prim_asc, False))
                row_token_layouts.append(layout_items)
                max_row_w = max(max_row_w, tw)
                total_h += th
        else:
            bbox = measure_draw.textbbox((0, 0), text, font=fnt, stroke_width=stroke_w)
            tw = bbox[2] - bbox[0]
            th = bbox[3] - bbox[1]
            row_metrics.append((tw, th, bbox[0], bbox[1], prim_asc, False))
            row_token_layouts.append(None)
            max_row_w = max(max_row_w, tw)
            total_h += th

    total_h += line_gap * (len(rendered_rows) - 1)

    pad_x = max(8, int(round(primary_size * 0.42)))
    pad_y = max(5, int(round(primary_size * 0.24)))
    edge_pad = max(6, int(round(12 * scale)))

    center_x = int(round(width * options.pos_x))
    half_box_w = max_row_w // 2 + pad_x
    min_cx = min(width // 2, edge_pad + half_box_w)
    max_cx = max(width // 2, width - edge_pad - half_box_w)
    center_x = max(min_cx, min(max_cx, center_x))

    if options.margin_bottom is not None and options.pos_y == 0.86:
        margin_px = max(6, int(round(options.margin_bottom * scale)))
        y_start = height - margin_px - total_h
    else:
        center_y_base = int(round(height * options.pos_y))
        y_start = center_y_base - total_h // 2

    min_y = edge_pad + pad_y
    max_y = max(min_y, height - edge_pad - pad_y - total_h)
    y_start = max(min_y, min(max_y, y_start))

    sub_anim_scale, sub_anim_dy_ratio, sub_anim_rot, sub_anim_opacity = compute_animation_transform(
        getattr(options, "subtitle_animation", "none"), sub_anim_elapsed
    )
    sub_animated = (
        abs(sub_anim_scale - 1.0) > 0.005
        or abs(sub_anim_dy_ratio) > 1e-4
        or abs(sub_anim_rot) > 0.05
        or sub_anim_opacity < 0.995
    )

    # Render main subtitle block into its own layer (directly on full-size or tight local canvas when animated)
    sub_layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(sub_layer)

    # Layer 1: Optional semi-transparent rounded background box
    if options.bg_enabled and options.bg_opacity > 0.0:
        box_left = max(edge_pad, center_x - max_row_w // 2 - pad_x)
        box_right = min(width - edge_pad, center_x + max_row_w // 2 + pad_x)
        box_top = max(edge_pad, y_start - pad_y)
        box_bottom = min(height - edge_pad, y_start + total_h + pad_y)
        radius = max(4, int(round(primary_size * 0.24)))
        bg_rgba = _hex_to_rgba(options.bg_color, options.bg_opacity)
        draw.rounded_rectangle(
            [box_left, box_top, box_right, box_bottom],
            radius=radius,
            fill=bg_rgba,
        )

    # Layer 2: Soft Drop Shadow (Gaussian blurred RGBA layer composited cleanly under text)
    use_shadow = bool(options.shadow_enabled and options.shadow_opacity > 0.0)
    if use_shadow:
        shadow_layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        shadow_draw = ImageDraw.Draw(shadow_layer)
        shadow_rgba = _hex_to_rgba(options.shadow_color, options.shadow_opacity)
        sh_off = max(1, int(round(options.shadow_offset * scale))) if options.shadow_offset > 0 else 0
        sh_blur = max(0.0, float(options.shadow_blur) * scale)
        sy = y_start
        for (text, fnt, _, _), (tw, th, bx, by, row_asc, row_scaled), layout_items in zip(
            rendered_rows, row_metrics, row_token_layouts, strict=True
        ):
            sx = center_x - tw // 2 - bx
            if layout_items is not None and row_scaled:
                for tok, _iw, _wi, _ie, ox, _tok_w, tok_fnt, tok_asc, tok_sw in layout_items:
                    # Align on shared typographic baseline using font ascent metrics (zero descender/punctuation jump)
                    ty_s = sy + (row_asc - tok_asc)
                    shadow_draw.text(
                        (sx + ox + sh_off, ty_s + sh_off),
                        tok,
                        font=tok_fnt,
                        fill=shadow_rgba,
                        stroke_width=tok_sw,
                        stroke_fill=shadow_rgba if tok_sw > 0 else None,
                    )
            else:
                shadow_draw.text(
                    (sx + sh_off, sy - by + sh_off),
                    text,
                    font=fnt,
                    fill=shadow_rgba,
                    stroke_width=stroke_w,
                    stroke_fill=shadow_rgba if stroke_w > 0 else None,
                )
            sy += th + line_gap
        if sh_blur >= 0.6:
            shadow_layer = shadow_layer.filter(ImageFilter.GaussianBlur(radius=sh_blur))
        sub_layer = Image.alpha_composite(sub_layer, shadow_layer)
        draw = ImageDraw.Draw(sub_layer)

    # Layer 3: Foreground text (with per-word emphasis color + scale & karaoke word/pill/fill support)
    y = y_start
    pill_pad_x = max(3, int(round(primary_size * 0.16)))
    pill_pad_y = max(2, int(round(primary_size * 0.10)))
    pill_radius = max(4, int(round(primary_size * 0.22)))

    for (text, fnt, color, _is_primary), (tw, th, bx, by, row_asc, row_scaled), layout_items in zip(
        rendered_rows, row_metrics, row_token_layouts, strict=True
    ):
        x = center_x - tw // 2 - bx
        if layout_items is None:
            draw.text(
                (x, y - by),
                text,
                font=fnt,
                fill=color,
                stroke_width=stroke_w,
                stroke_fill=stroke_color if stroke_w > 0 else None,
            )
            y += th + line_gap
            continue

        if karaoke_mode == "pill":
            for _tok, is_word, tok_word_idx, _ie, ox, tok_w, _tf, _tasc, _tsw in layout_items:
                if is_word and tok_word_idx == active_word_index:
                    px0 = x + ox - pill_pad_x
                    px1 = x + ox + tok_w + pill_pad_x
                    py0 = y - pill_pad_y
                    py1 = y + th + pill_pad_y
                    draw.rounded_rectangle([px0, py0, px1, py1], radius=pill_radius, fill=karaoke_color)

        for tok, is_word, tok_word_idx, is_emph, ox, _tok_w, tok_fnt, tok_asc, tok_sw in layout_items:
            tx = x + ox
            tok_fill = color
            eff_stroke_w = tok_sw
            eff_stroke_fill = stroke_color if tok_sw > 0 else None

            if karaoke_mode == "pill" and is_word and tok_word_idx == active_word_index:
                tok_fill = karaoke_text_color
                eff_stroke_w = 0
                eff_stroke_fill = None
            elif karaoke_mode == "word" and is_word and tok_word_idx == active_word_index:
                tok_fill = karaoke_color
            elif karaoke_mode == "fill" and is_word and tok_word_idx <= active_word_index:
                tok_fill = karaoke_color
            elif is_emph:
                tok_fill = emphasis_color

            ty = (y + (row_asc - tok_asc)) if row_scaled else (y - by)
            draw.text(
                (tx, ty),
                tok,
                font=tok_fnt,
                fill=tok_fill,
                stroke_width=eff_stroke_w,
                stroke_fill=eff_stroke_fill,
            )

        y += th + line_gap

    if sub_animated:
        # Crop tight to the subtitle bounding box and composite around its true visual center
        sub_bbox = sub_layer.getbbox()
        if sub_bbox:
            crop = sub_layer.crop(sub_bbox)
            sub_cx = (sub_bbox[0] + sub_bbox[2]) // 2
            sub_cy = (sub_bbox[1] + sub_bbox[3]) // 2 + int(round(height * sub_anim_dy_ratio))
            img = _apply_layer_transform_and_composite(
                img,
                crop,
                sub_cx,
                sub_cy,
                scale_factor=sub_anim_scale,
                rotation_deg=sub_anim_rot,
                opacity=sub_anim_opacity,
            )
    else:
        img = Image.alpha_composite(img, sub_layer)

    for ov in active_extra:
        img = _draw_text_overlay_on_image(img, ov, width, height, anim_elapsed=ov_anim_map.get(ov.id))

    return img


def render_subtitle_overlay_png(
    out_path: Path,
    width: int,
    height: int,
    primary_text: str,
    secondary_text: str,
    options: BurnInOptions,
    *,
    highlights: Optional[Sequence[str]] = None,
    active_word_index: Optional[int] = None,
    text_overlays: Optional[Sequence[TextOverlay]] = None,
    sub_anim_elapsed: Optional[float] = None,
    overlay_anim_elapsed: Optional[dict[str, float]] = None,
) -> None:
    """Save rendered transparent RGBA subtitle frame to a PNG file."""
    img = render_subtitle_overlay_image(
        width,
        height,
        primary_text,
        secondary_text,
        options,
        highlights=highlights,
        active_word_index=active_word_index,
        text_overlays=text_overlays,
        sub_anim_elapsed=sub_anim_elapsed,
        overlay_anim_elapsed=overlay_anim_elapsed,
    )
    img.save(out_path, format="PNG", compress_level=1)


def render_subtitle_overlay_bytes(
    width: int,
    height: int,
    primary_text: str,
    secondary_text: str,
    options: BurnInOptions,
    *,
    highlights: Optional[Sequence[str]] = None,
    active_word_index: Optional[int] = None,
    text_overlays: Optional[Sequence[TextOverlay]] = None,
) -> bytes:
    """Return rendered transparent RGBA subtitle frame as PNG bytes for live preview."""
    img = render_subtitle_overlay_image(
        width,
        height,
        primary_text,
        secondary_text,
        options,
        highlights=highlights,
        active_word_index=active_word_index,
        text_overlays=text_overlays,
    )
    buf = io.BytesIO()
    img.save(buf, format="PNG", compress_level=1)
    return buf.getvalue()

