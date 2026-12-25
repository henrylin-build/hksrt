"""Compatibility facade re-exporting media, Pillow renderer, and hardsub burn-in helpers.

Direct imports from `backend.media`, `backend.renderer`, and `backend.burn_in` are preferred.
"""

from .burn_in import burn_in_hardsubs as burn_in_hardsubs
from .media import RESOLUTION_SHORT_SIDE as RESOLUTION_SHORT_SIDE
from .media import _ensure_ffmpeg as _ensure_ffmpeg
from .media import compute_target_resolution as compute_target_resolution
from .media import compute_waveform as compute_waveform
from .media import extract_audio_wav as extract_audio_wav
from .media import extract_preview_audio_wav as extract_preview_audio_wav
from .media import format_effective_fps_label as format_effective_fps_label
from .media import probe_media as probe_media
from .media import resolve_target_fps as resolve_target_fps
from .renderer import _classify_text_script as _classify_text_script
from .renderer import _compute_emphasis_mask as _compute_emphasis_mask
from .renderer import _detect_special_script_font as _detect_special_script_font
from .renderer import _draw_text_overlay_on_image as _draw_text_overlay_on_image
from .renderer import _find_pingfang_hk_index as _find_pingfang_hk_index
from .renderer import _has_cjk_chars as _has_cjk_chars
from .renderer import _hex_to_rgba as _hex_to_rgba
from .renderer import _is_latin_only_font as _is_latin_only_font
from .renderer import _load_hk_font as _load_hk_font
from .renderer import _load_hk_font_cached as _load_hk_font_cached
from .renderer import _parse_font_spec as _parse_font_spec
from .renderer import _special_script_font_for_key as _special_script_font_for_key
from .renderer import _tokenize_line_words as _tokenize_line_words
from .renderer import _wrap_subtitle_line as _wrap_subtitle_line
from .renderer import compute_cue_word_intervals as compute_cue_word_intervals
from .renderer import render_subtitle_overlay_bytes as render_subtitle_overlay_bytes
from .renderer import render_subtitle_overlay_image as render_subtitle_overlay_image
from .renderer import render_subtitle_overlay_png as render_subtitle_overlay_png

__all__ = [
    "RESOLUTION_SHORT_SIDE",
    "probe_media",
    "extract_audio_wav",
    "extract_preview_audio_wav",
    "compute_waveform",
    "compute_target_resolution",
    "resolve_target_fps",
    "format_effective_fps_label",
    "compute_cue_word_intervals",
    "render_subtitle_overlay_image",
    "render_subtitle_overlay_png",
    "render_subtitle_overlay_bytes",
    "burn_in_hardsubs",
]
