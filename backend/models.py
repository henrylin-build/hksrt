"""Pydantic data models for HKSRT."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from enum import StrEnum
from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

HEX_COLOR_RE = re.compile(r"^#(?:[0-9A-Fa-f]{3}|[0-9A-Fa-f]{6})$")


def _validate_hex_color(value: str) -> str:
    cleaned = (value or "").strip()
    if not HEX_COLOR_RE.match(cleaned):
        raise ValueError(f"色碼格式無效（須為 #RGB 或 #RRGGBB）：{value!r}")
    return cleaned


def utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


class StyleMode(StrEnum):
    SPOKEN = "spoken"                       # 香港廣東話口語（粵文）
    WRITTEN = "written"                     # 港式書面語（香港繁體中文）
    ENGLISH = "english"                     # 英文字幕 (English)
    BILINGUAL = "bilingual"                 # 口語 + 港式書面語
    SPOKEN_EN = "spoken_en"                 # 廣東話口語 + 英文（中英雙語）
    WRITTEN_EN = "written_en"               # 港式書面語 + 英文（中英雙語）
    TRANSLATED = "translated"               # 指定對譯語言（純譯文）
    SOURCE_TRANSLATED = "source_translated" # 原字幕 + 指定語言（雙語對譯）


class JobStatus(StrEnum):
    QUEUED = "queued"
    EXTRACTING = "extracting"
    TRANSCRIBING = "transcribing"
    POSTPROCESSING = "postprocessing"
    PROOFREADING = "proofreading"
    CONVERTING = "converting"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class WordTiming(BaseModel):
    word: str
    start: float = Field(ge=0.0)
    end: float = Field(ge=0.0)


class SubtitleCue(BaseModel):
    id: str
    start: float = Field(ge=0.0)
    end: float = Field(ge=0.0)
    spoken_text: str = ""
    written_text: str = ""
    english_text: str = ""
    translated_text: str = ""
    raw_text: str = ""
    highlights: list[str] = Field(default_factory=list)
    words: list[WordTiming] = Field(default_factory=list)


def resolve_cue_lines(
    cue: SubtitleCue,
    style: StyleMode,
    *,
    source_language: str = "yue",
) -> tuple[str, str]:
    """Canonical 8-mode `(primary, secondary)` subtitle text resolver shared by export, burn-in, and preview."""
    spoken = (cue.spoken_text or "").strip()
    written = (cue.written_text or "").strip()
    english = (cue.english_text or "").strip()
    translated = (cue.translated_text or "").strip()
    primary_source = (
        (english or spoken or written)
        if source_language == "en"
        else (spoken or written or english)
    )

    if style == StyleMode.SPOKEN:
        return (spoken or written or english or translated, "")
    if style == StyleMode.WRITTEN:
        return (written or spoken or english or translated, "")
    if style == StyleMode.ENGLISH:
        return (english or spoken or written or translated, "")
    if style == StyleMode.TRANSLATED:
        return (translated or primary_source, "")
    if style == StyleMode.SOURCE_TRANSLATED:
        p = primary_source or translated
        sec = translated if (translated and translated != p) else ""
        return (p, sec)
    if style == StyleMode.SPOKEN_EN:
        p = spoken or written or english
        sec = english if (english and english != p) else ""
        return (p, sec)
    if style == StyleMode.WRITTEN_EN:
        p = written or spoken or english
        sec = english if (english and english != p) else ""
        return (p, sec)
    # BILINGUAL (口語 top, 書面語 bottom — avoid duplicate if identical)
    p = spoken or written or english or translated
    sec = written if (written and written != p) else ""
    return (p, sec)


class MediaInfo(BaseModel):
    duration: float = 0.0
    width: int = 0
    height: int = 0
    fps: float = 30.0
    has_video: bool = True
    has_audio: bool = True
    file_size: int = 0


class BurnInOptions(BaseModel):
    style: StyleMode = StyleMode.SPOKEN
    font_path: Optional[str] = None
    font_size: int = Field(default=56, ge=16, le=140)
    text_color: str = "#FFFFFF"
    secondary_color: str = "#FDE047"
    stroke_color: str = "#000000"
    stroke_width: int = Field(default=3, ge=0, le=12)
    bg_enabled: bool = True
    bg_color: str = "#000000"
    bg_opacity: float = Field(default=0.58, ge=0.0, le=1.0)
    pos_x: float = Field(default=0.5, ge=0.05, le=0.95)
    pos_y: float = Field(default=0.86, ge=0.05, le=0.95)
    margin_bottom: Optional[int] = Field(default=None, ge=0, le=600)
    max_width_ratio: float = Field(default=0.88, ge=0.35, le=0.98)
    output_resolution: Literal["source", "480p", "720p", "1080p", "1440p", "4k"] = "source"
    output_fps: Literal["source", "60", "30", "24", "auto"] = "source"
    # Short-form advanced subtitle effects
    shadow_enabled: bool = True
    shadow_color: str = "#000000"
    shadow_opacity: float = Field(default=0.72, ge=0.0, le=1.0)
    shadow_offset: int = Field(default=4, ge=0, le=20)
    shadow_blur: int = Field(default=6, ge=0, le=24)
    emphasis_enabled: bool = True
    emphasis_color: str = "#FACC15"
    emphasis_scale: float = Field(default=1.0, ge=1.0, le=1.5)
    subtitle_animation: Literal["none", "pop", "slide", "slam"] = "none"
    karaoke_mode: Literal["off", "word", "pill", "fill"] = "off"
    karaoke_color: str = "#FDE047"
    karaoke_text_color: str = "#111827"

    @field_validator(
        "text_color",
        "secondary_color",
        "stroke_color",
        "bg_color",
        "shadow_color",
        "emphasis_color",
        "karaoke_color",
        "karaoke_text_color",
    )
    @classmethod
    def _check_colors(cls, v: str) -> str:
        return _validate_hex_color(v)


class StylePreset(BaseModel):
    id: str
    name: str
    builtin: bool = False
    options: BurnInOptions = Field(default_factory=BurnInOptions)
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)


class StylePresetCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    options: BurnInOptions = Field(default_factory=BurnInOptions)


class SubtitlePreviewRequest(BaseModel):
    primary_text: str = ""
    secondary_text: str = ""
    highlights: list[str] = Field(default_factory=list)
    active_word_index: Optional[int] = None
    text_overlays: list[TextOverlay] = Field(default_factory=list)
    options: BurnInOptions = Field(default_factory=BurnInOptions)


class TextOverlay(BaseModel):
    """Freely positioned extra text layer (title, watermark, callout, note) on top of video."""

    id: str
    text: str = ""
    start: float = Field(default=0.0, ge=0.0)
    end: Optional[float] = Field(default=None, ge=0.0)  # None = show across full video
    pos_x: float = Field(default=0.5, ge=0.05, le=0.95)
    pos_y: float = Field(default=0.14, ge=0.05, le=0.95)
    font_path: Optional[str] = None
    font_size: int = Field(default=64, ge=14, le=180)
    text_color: str = "#FFFFFF"
    stroke_color: str = "#000000"
    stroke_width: int = Field(default=3, ge=0, le=12)
    outer_stroke_color: Optional[str] = None
    outer_stroke_width: int = Field(default=0, ge=0, le=16)
    rotation: float = Field(default=0.0, ge=-25.0, le=25.0)
    animation: Literal["none", "pop", "slam", "slide"] = "none"
    variety_preset: Optional[Literal["burst", "punchline", "info", "warn"]] = None
    bg_enabled: bool = True
    bg_color: str = "#000000"
    bg_opacity: float = Field(default=0.62, ge=0.0, le=1.0)
    shadow_enabled: bool = True
    shadow_opacity: float = Field(default=0.72, ge=0.0, le=1.0)
    shadow_blur: int = Field(default=6, ge=0, le=24)
    max_width_ratio: float = Field(default=0.88, ge=0.2, le=0.98)
    visible: bool = True

    @field_validator("text_color", "stroke_color", "bg_color")
    @classmethod
    def _check_overlay_colors(cls, v: str) -> str:
        return _validate_hex_color(v)

    @field_validator("outer_stroke_color")
    @classmethod
    def _check_outer_stroke_color(cls, v: Optional[str]) -> Optional[str]:
        if v is None or not str(v).strip():
            return None
        return _validate_hex_color(v)

    @model_validator(mode="after")
    def _check_time_range(self) -> TextOverlay:
        if self.end is not None and self.end <= self.start:
            raise ValueError("結束時間必須大於開始時間")
        return self


MAX_TEXT_OVERLAYS = 30


class UpdateTextOverlaysRequest(BaseModel):
    text_overlays: list[TextOverlay] = Field(default_factory=list, max_length=MAX_TEXT_OVERLAYS)


class Project(BaseModel):
    id: str
    name: str
    original_filename: str
    media_path: str
    audio_path: Optional[str] = None
    media_info: MediaInfo = Field(default_factory=MediaInfo)
    status: JobStatus = JobStatus.QUEUED
    progress: float = 0.0
    stage_message: str = "排隊等候中"
    error: Optional[str] = None
    asr_model: str
    source_language: Literal["yue", "en"] = "yue"
    target_style: Literal["spoken", "written", "pure_written", "both", "english", "spoken_en", "written_en", "all"] = "both"
    active_style: StyleMode = StyleMode.SPOKEN
    enable_proofread: bool = True
    proofread_engine: Literal["rules", "local_llm"] = "local_llm"
    proofread_changes: list[dict] = Field(default_factory=list)
    reference_script: str = ""
    convert_engine: Literal["rules", "local_llm"] = "rules"
    max_chars_per_line: int = Field(default=18, ge=6, le=60)
    strip_trailing_punct: bool = True
    fast_speech_mode: bool = False
    cues: list[SubtitleCue] = Field(default_factory=list)
    text_overlays: list[TextOverlay] = Field(default_factory=list)
    translated_language: str = ""
    burn_in_options: BurnInOptions = Field(default_factory=BurnInOptions)
    hardsub_outputs: list[dict] = Field(default_factory=list)
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)


class GlossaryRule(BaseModel):
    id: str
    source: str
    target: str
    category: str = "自訂"
    case_sensitive: bool = False
    enabled: bool = True


class GlossaryData(BaseModel):
    use_builtin_hk_fixes: bool = True
    prompt_hints: list[str] = Field(default_factory=list)
    rules: list[GlossaryRule] = Field(default_factory=list)


class AppSettings(BaseModel):
    asr_model: str = "mlx-community/Qwen3-ASR-1.7B-8bit"
    llm_model: str = "mlx-community/Qwen3-4B-Instruct-2507-4bit"
    default_source_language: Literal["yue", "en"] = "yue"
    default_target_style: Literal["spoken", "written", "pure_written", "both", "english", "spoken_en", "written_en", "all"] = "both"
    enable_proofread: bool = True
    default_proofread_engine: Literal["rules", "local_llm"] = "local_llm"
    default_convert_engine: Literal["rules", "local_llm"] = "rules"
    max_chars_per_line: int = Field(default=18, ge=6, le=60)
    strip_trailing_punct: bool = True
    condition_on_previous_text: bool = False
    hf_endpoint: str = ""


class UpdateCuesRequest(BaseModel):
    cues: list[SubtitleCue]
    active_style: Optional[StyleMode] = None


class ConvertRequest(BaseModel):
    direction: Literal[
        "spoken_to_written",
        "written_to_spoken",
        "to_english",
        "english_to_spoken",
        "english_to_written",
    ] = "spoken_to_written"
    engine: Literal["rules", "local_llm"] = "rules"
    llm_model: Optional[str] = None


class TranslateRequest(BaseModel):
    target_language: str = Field(min_length=1, max_length=60)
    source_field: Literal["auto", "spoken_text", "written_text", "english_text", "translated_text"] = "auto"
    display_mode: Literal["bilingual", "translated_only"] = "bilingual"
    llm_model: Optional[str] = None


class HighlightRequest(BaseModel):
    engine: Literal["local_llm", "rules"] = "local_llm"
    target_field: Literal["auto", "spoken_text", "written_text", "english_text", "translated_text"] = "auto"
    llm_model: Optional[str] = None
    max_per_cue: int = Field(default=2, ge=1, le=4)


class VarietyCalloutsRequest(BaseModel):
    engine: Literal["local_llm", "rules"] = "local_llm"
    target_field: Literal["auto", "spoken_text", "written_text", "english_text", "translated_text"] = "auto"
    llm_model: Optional[str] = None
    max_callouts: int = Field(default=5, ge=2, le=10)
    replace_existing_ai: bool = True
    also_highlight_keywords: bool = False


class ProofreadRequest(BaseModel):
    engine: Literal["rules", "local_llm"] = "rules"
    target_field: Literal["spoken_text", "written_text", "english_text", "both", "all"] = "spoken_text"
    llm_model: Optional[str] = None
    reference_script: Optional[str] = None


class ReferenceScriptRequest(BaseModel):
    reference_script: str = ""


class FindReplaceRequest(BaseModel):
    find_text: str
    replace_text: str
    target_field: Literal["spoken_text", "written_text", "english_text", "translated_text", "both", "all"] = "all"
    case_sensitive: bool = False


class TranscribeTriggerRequest(BaseModel):
    asr_model: Optional[str] = None
    source_language: Optional[Literal["yue", "en"]] = None
    target_style: Optional[Literal["spoken", "written", "pure_written", "both", "english", "spoken_en", "written_en", "all"]] = None
    enable_proofread: Optional[bool] = None
    proofread_engine: Optional[Literal["rules", "local_llm"]] = None
    convert_engine: Optional[Literal["rules", "local_llm"]] = None
    max_chars_per_line: Optional[int] = Field(default=None, ge=6, le=60)
    strip_trailing_punct: Optional[bool] = None
    fast_speech_mode: Optional[bool] = None
