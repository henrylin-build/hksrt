"""Subtitle exporters and importers: SRT, WebVTT, ASS, plain TXT, and JSON."""

from __future__ import annotations

import html
import json
import re
import uuid
from collections.abc import Sequence
from typing import Optional

from .models import StyleMode, SubtitleCue, resolve_cue_lines


def format_srt_time(seconds: float) -> str:
    total_ms = max(0, int(round(seconds * 1000)))
    hours, rem = divmod(total_ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, ms = divmod(rem, 1_000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{ms:03d}"


def format_vtt_time(seconds: float) -> str:
    return format_srt_time(seconds).replace(",", ".")


def format_ass_time(seconds: float) -> str:
    total_cs = max(0, int(round(seconds * 100)))
    hours, rem = divmod(total_cs, 360_000)
    minutes, rem = divmod(rem, 6_000)
    secs, cs = divmod(rem, 100)
    return f"{hours:d}:{minutes:02d}:{secs:02d}.{cs:02d}"


def resolve_cue_text(cue: SubtitleCue, style: StyleMode, *, source_language: str = "yue") -> str:
    primary, secondary = resolve_cue_lines(cue, style, source_language=source_language)
    if primary and secondary:
        return f"{primary}\n{secondary}"
    return primary or secondary


def export_srt(
    cues: Sequence[SubtitleCue],
    style: StyleMode = StyleMode.SPOKEN,
    *,
    source_language: str = "yue",
) -> str:
    blocks: list[str] = []
    idx = 1
    for cue in cues:
        text = resolve_cue_text(cue, style, source_language=source_language)
        if not text:
            continue
        start = format_srt_time(cue.start)
        end = format_srt_time(max(cue.end, cue.start + 0.1))
        blocks.append(f"{idx}\n{start} --> {end}\n{text}")
        idx += 1
    return "\n\n".join(blocks) + ("\n" if blocks else "")


def export_vtt(
    cues: Sequence[SubtitleCue],
    style: StyleMode = StyleMode.SPOKEN,
    *,
    source_language: str = "yue",
) -> str:
    blocks: list[str] = ["WEBVTT"]
    for cue in cues:
        text = resolve_cue_text(cue, style, source_language=source_language)
        if not text:
            continue
        start = format_vtt_time(cue.start)
        end = format_vtt_time(max(cue.end, cue.start + 0.1))
        blocks.append(f"{start} --> {end}\n{text}")
    return "\n\n".join(blocks) + "\n"


def export_ass(
    cues: Sequence[SubtitleCue],
    style: StyleMode = StyleMode.SPOKEN,
    *,
    source_language: str = "yue",
    width: int = 1920,
    height: int = 1080,
    font_name: str = "PingFang HK",
    font_size: int = 52,
) -> str:
    header = "\n".join([
        "[Script Info]",
        "Title: HKSRT Hong Kong Creator Subtitles",
        "ScriptType: v4.00+",
        f"PlayResX: {width or 1920}",
        f"PlayResY: {height or 1080}",
        "WrapStyle: 0",
        "ScaledBorderAndShadow: yes",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: Default,{font_name},{font_size},&H00FFFFFF,&H0000FFFF,&H00000000,&H80000000,0,0,0,0,100,100,0,0,1,2.5,1,2,40,40,48,1",
        f"Style: Secondary,{font_name},{max(20, int(font_size * 0.85))},&H0047E0FD,&H0000FFFF,&H00000000,&H80000000,0,0,0,0,100,100,0,0,1,2.2,1,2,40,40,48,1",
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ])
    lines = [header]
    for cue in cues:
        text = resolve_cue_text(cue, style, source_language=source_language)
        if not text:
            continue
        start = format_ass_time(cue.start)
        end = format_ass_time(max(cue.end, cue.start + 0.1))
        escaped = text.replace("\n", "\\N")
        lines.append(f"Dialogue: 0,{start},{end},Default,,0,0,0,,{escaped}")
    return "\n".join(lines) + "\n"


def export_txt(
    cues: Sequence[SubtitleCue],
    style: StyleMode = StyleMode.SPOKEN,
    *,
    source_language: str = "yue",
) -> str:
    lines: list[str] = []
    for cue in cues:
        text = resolve_cue_text(cue, style, source_language=source_language)
        if text:
            lines.append(text)
    return "\n".join(lines) + ("\n" if lines else "")


def export_json(cues: Sequence[SubtitleCue]) -> str:
    payload = [cue.model_dump(mode="json") for cue in cues]
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


# --- SRT & WebVTT Importer ---

_TIME_LINE_RE = re.compile(
    r"^\s*(?:(\d{1,3}):)?(\d{1,2}):(\d{1,2})[.,](\d{1,3})\s*-->\s*(?:(\d{1,3}):)?(\d{1,2}):(\d{1,2})[.,](\d{1,3})(?:\s.*)?$"
)
_TAG_RE = re.compile(r"<[^>]+>|\{\\[^}]*\}")
_CJK_CHAR_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")


def decode_subtitle_bytes(raw: bytes) -> str:
    """Decode uploaded SRT/VTT bytes across UTF-8 (with/without BOM), UTF-16, Big5-HKSCS, and GB18030."""
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16", errors="replace")
    for enc in ("utf-8-sig", "utf-8", "big5hkscs", "big5", "gb18030", "cp1252"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _hms_to_seconds(h: Optional[str], m: str, s: str, ms: str) -> float:
    hours = int(h) if h is not None else 0
    minutes = int(m)
    secs = int(s)
    # Normalize 1- or 2-digit fractional seconds (.5 -> 500ms, .05 -> 50ms)
    millis = int(ms.ljust(3, "0")[:3])
    return round(hours * 3600 + minutes * 60 + secs + millis / 1000.0, 3)


def _clean_cue_text(lines: list[str]) -> str:
    cleaned: list[str] = []
    for line in lines:
        t = _TAG_RE.sub("", line)
        t = html.unescape(t).strip()
        if t:
            cleaned.append(t)
    return "\n".join(cleaned)


def _has_cjk(text: str) -> bool:
    return bool(_CJK_CHAR_RE.search(text or ""))


def _is_mostly_english(text: str) -> bool:
    if not text or _has_cjk(text):
        return False
    ascii_letters = sum(1 for ch in text if ch.isascii() and ch.isalpha())
    return ascii_letters > 0


def parse_srt_vtt(
    content: str,
    target_style: str = "auto",
) -> tuple[list[SubtitleCue], StyleMode]:
    """Parse SRT or WebVTT text into SubtitleCue objects and return `(cues, resolved_style)`.

    Supports:
    - UTF-8 BOM, CRLF/CR/LF line endings
    - WebVTT headers (`WEBVTT`, `NOTE`, `STYLE`, `REGION`), short `MM:SS.mmm` timestamps, cue settings
    - HTML/VTT/ASS inline formatting tag stripping
    - Auto detection of Cantonese, English, or 2-line Cantonese+English bilingual subtitles
    """
    text = (content or "").lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    raw_blocks = re.split(r"\n{2,}", text.strip())

    parsed_entries: list[tuple[float, float, str]] = []
    for block in raw_blocks:
        lines = [ln.rstrip() for ln in block.split("\n")]
        if not lines:
            continue
        first_stripped = lines[0].strip()
        # Skip WebVTT header / metadata / NOTE / STYLE / REGION blocks
        if first_stripped.upper().startswith(("WEBVTT", "NOTE", "STYLE", "REGION")):
            # Note: sometimes a WEBVTT header has no blank line before first cue; handle if --> exists
            time_idx = next((i for i, ln in enumerate(lines) if _TIME_LINE_RE.match(ln)), None)
            if time_idx is None:
                continue
            lines = lines[time_idx:]

        time_idx = next((i for i, ln in enumerate(lines) if _TIME_LINE_RE.match(ln)), None)
        if time_idx is None:
            continue

        m = _TIME_LINE_RE.match(lines[time_idx])
        if not m:
            continue
        start = _hms_to_seconds(m.group(1), m.group(2), m.group(3), m.group(4))
        end = _hms_to_seconds(m.group(5), m.group(6), m.group(7), m.group(8))
        if end <= start:
            end = round(start + 0.2, 3)

        body = _clean_cue_text(lines[time_idx + 1 :])
        if not body:
            continue
        parsed_entries.append((start, end, body))

    if not parsed_entries:
        return [], StyleMode.SPOKEN

    # Determine target style
    valid_styles = {s.value for s in StyleMode}
    if target_style in valid_styles:
        resolved_style = StyleMode(target_style)
    else:
        # Auto-detect: bilingual 2-line (CJK + English), pure English, or Cantonese spoken
        two_line_cjk_en = 0
        english_only = 0
        cjk_count = 0
        for _, _, body in parsed_entries:
            sublines = [s for s in body.split("\n") if s.strip()]
            if len(sublines) >= 2 and _has_cjk(sublines[0]) and _is_mostly_english(" ".join(sublines[1:])):
                two_line_cjk_en += 1
            elif _is_mostly_english(body):
                english_only += 1
            elif _has_cjk(body):
                cjk_count += 1

        total = len(parsed_entries)
        if two_line_cjk_en >= max(1, int(total * 0.4)):
            resolved_style = StyleMode.SPOKEN_EN
        elif english_only > cjk_count and cjk_count == 0:
            resolved_style = StyleMode.ENGLISH
        elif english_only >= int(total * 0.75) and cjk_count <= int(total * 0.15):
            resolved_style = StyleMode.ENGLISH
        else:
            resolved_style = StyleMode.SPOKEN

    cues: list[SubtitleCue] = []
    for start, end, body in parsed_entries:
        sublines = [s.strip() for s in body.split("\n") if s.strip()]
        flat = " ".join(sublines) if resolved_style == StyleMode.ENGLISH else "\n".join(sublines)
        spoken = ""
        written = ""
        english = ""
        translated = ""

        if resolved_style == StyleMode.ENGLISH:
            english = flat
        elif resolved_style == StyleMode.WRITTEN:
            written = flat
        elif resolved_style == StyleMode.SPOKEN:
            spoken = flat
        elif resolved_style == StyleMode.TRANSLATED:
            translated = flat
        elif resolved_style == StyleMode.SOURCE_TRANSLATED:
            if len(sublines) >= 2:
                spoken = sublines[0]
                translated = " ".join(sublines[1:])
            else:
                translated = flat
        elif resolved_style == StyleMode.BILINGUAL:
            if len(sublines) >= 2:
                spoken = sublines[0]
                written = " ".join(sublines[1:])
            else:
                spoken = flat
                written = flat
        elif resolved_style == StyleMode.SPOKEN_EN:
            if len(sublines) >= 2:
                spoken = sublines[0]
                english = " ".join(sublines[1:])
            elif _is_mostly_english(flat):
                english = flat
            else:
                spoken = flat
        elif resolved_style == StyleMode.WRITTEN_EN:
            if len(sublines) >= 2:
                written = sublines[0]
                english = " ".join(sublines[1:])
            elif _is_mostly_english(flat):
                english = flat
            else:
                written = flat

        cues.append(
            SubtitleCue(
                id=f"cue_{uuid.uuid4().hex[:10]}",
                start=start,
                end=end,
                spoken_text=spoken,
                written_text=written,
                english_text=english,
                translated_text=translated,
                raw_text=body,
            )
        )

    cues.sort(key=lambda c: (c.start, c.end))
    return cues, resolved_style
