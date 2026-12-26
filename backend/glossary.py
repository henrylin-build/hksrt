"""Hong Kong Traditional Chinese normalization, Cantonese typo fixes, and custom glossary."""

from __future__ import annotations

import re
from collections.abc import Iterable
from functools import lru_cache
from typing import Optional

from opencc import OpenCC

from .lexicon.hk_fixes import BUILTIN_HK_SPOKEN_FIXES, BUILTIN_HK_WRITTEN_FIXES
from .models import GlossaryData, SubtitleCue


@lru_cache(maxsize=2)
def _get_opencc(config: str) -> OpenCC:
    return OpenCC(config)


# OpenCC `s2hk` maps Simplified `郁` -> `鬱`, which corrupts Hong Kong Cantonese motion verb `郁`
# (e.g. 跑得郁, 唔郁, 郁一郁, 郁手, 郁唔到) while real `鬱` words (憂鬱, 抑鬱, 抑鬱咗, 鬱悶, 鬱金香) must stay `鬱`.
_CANTONESE_YUK_BEFORE_RE = re.compile(
    r"((?:跑得|行得|推得|拉得|搬得|拎得|抬得|轉得|開得|帶得|跑唔|行唔|推唔|拉唔|搬唔|拎唔|照樣|繼續|完全唔|[唔咪冇仲點照一]))鬱(?!悶|結|金|蔥|蒼)"
)
_CANTONESE_YUK_AFTER_RE = re.compile(
    r"(?<![抑憂沉陰濃芬])鬱(?=(?:得|唔到|手|身|動|一[郁鬱]|下|吓|親|到|咗|緊|啲|嚟|去|過|晒|曬))(?!悶|結|金|蔥|蒼)"
)


def _restore_cantonese_yuk(text: str) -> str:
    if "鬱" not in text:
        return text
    out = _CANTONESE_YUK_AFTER_RE.sub("郁", text)
    out = _CANTONESE_YUK_BEFORE_RE.sub(r"\1郁", out)
    out = out.replace("郁一鬱", "郁一郁")
    return out


def to_hk_traditional(text: str) -> str:
    """Convert any Simplified or non-HK Traditional variants into HK Traditional Chinese."""
    if not text:
        return ""
    # First s2hk converts Simplified -> HK Traditional; t2hk ensures Taiwan/general variants become HK standard.
    converted = _get_opencc("s2hk").convert(text)
    converted = _get_opencc("t2hk").convert(converted)
    return _restore_cantonese_yuk(converted)


def _apply_pairs(text: str, pairs: Iterable[tuple[str, str]]) -> str:
    result = text
    for src, dst in pairs:
        if src and src in result:
            result = result.replace(src, dst)
    return result


CompiledGlossaryRule = tuple[bool, str, Optional[re.Pattern[str]], str]


def _compile_user_rules(glossary: GlossaryData) -> list[CompiledGlossaryRule]:
    """Sort enabled user rules longest-first and pre-compile case-insensitive regexes once."""
    enabled = [r for r in glossary.rules if r.enabled and r.source]
    enabled.sort(key=lambda r: len(r.source), reverse=True)
    compiled: list[CompiledGlossaryRule] = []
    for rule in enabled:
        if rule.case_sensitive:
            compiled.append((True, rule.source, None, rule.target))
        else:
            compiled.append((False, rule.source, re.compile(re.escape(rule.source), flags=re.IGNORECASE), rule.target))
    return compiled


def _apply_compiled_rules(text: str, compiled_rules: list[CompiledGlossaryRule]) -> str:
    out = text
    for case_sensitive, source, pattern, target in compiled_rules:
        if case_sensitive:
            out = out.replace(source, target)
        elif pattern is not None:
            out = pattern.sub(lambda _, dst=target: dst, out)
    return out


def apply_glossary_text(
    text: str,
    glossary: GlossaryData,
    *,
    is_written: bool = False,
    strip_trailing_punct: bool = False,
    compiled_rules: Optional[list[CompiledGlossaryRule]] = None,
) -> str:
    """Normalize to HK Traditional Chinese, apply built-in HK fixes and user glossary."""
    if not text:
        return ""

    out = to_hk_traditional(text).strip()

    if glossary.use_builtin_hk_fixes:
        if is_written:
            out = _apply_pairs(out, BUILTIN_HK_WRITTEN_FIXES)
        else:
            out = _apply_pairs(out, BUILTIN_HK_SPOKEN_FIXES)

    rules = compiled_rules if compiled_rules is not None else _compile_user_rules(glossary)
    out = _apply_compiled_rules(out, rules)

    # Clean whitespace around CJK/English nicely
    out = re.sub(r"\s+", " ", out).strip()

    if strip_trailing_punct:
        out = clean_hk_subtitle_punctuation(out)

    return out


def clean_hk_subtitle_punctuation(text: str) -> str:
    """Apply Hong Kong TV/YouTube subtitle punctuation conventions.

    Removes trailing commas/periods/Chinese full-stops while preserving ? and !,
    and normalizes half-width commas between CJK characters into clean spaces.
    """
    if not text:
        return ""
    out = text.strip()
    # Replace internal Chinese/ASCII commas between CJK characters with a clean space
    out = re.sub(r"(?<=[\u4e00-\u9fff])[，,、]+(?=[\u4e00-\u9fff])", " ", out)
    # Remove trailing comma / period / semicolon
    out = re.sub(r"[，,、。．.；;]+$", "", out).strip()
    return out


def apply_glossary_english_text(
    text: str,
    glossary: GlossaryData,
    *,
    strip_trailing_punct: bool = False,
    compiled_rules: Optional[list[CompiledGlossaryRule]] = None,
) -> str:
    """Apply user custom glossary replacements and clean spacing on English subtitle text."""
    if not text:
        return ""
    out = text.strip()
    rules = compiled_rules if compiled_rules is not None else _compile_user_rules(glossary)
    out = _apply_compiled_rules(out, rules)

    out = re.sub(r"\s+", " ", out).strip()
    out = re.sub(r"\s+([,.;:!?])", r"\1", out)
    if strip_trailing_punct:
        # Remove trailing comma/semicolon/period (preserving ? ! and ellipses ...)
        out = re.sub(r"(?<!\.\.)[,;]+$", "", out).strip()
        if out.endswith(".") and not out.endswith("...") and not re.search(r"\b(?:Mr|Mrs|Ms|Dr|Prof|Jr|Sr|vs|etc|U\.S|U\.K)\.$", out, re.I):
            out = out[:-1].strip()
    return out


def build_whisper_initial_prompt(
    glossary: GlossaryData,
    target_style: str = "spoken",
    source_language: str = "yue",
) -> str:
    """Construct an initial_prompt for HK Cantonese or English incorporating user glossary hints."""
    hints: list[str] = []
    seen: set[str] = set()
    for term in glossary.prompt_hints:
        t = term.strip()
        if t and t not in seen:
            seen.add(t)
            hints.append(t)
    for rule in glossary.rules:
        t = rule.target.strip()
        if rule.enabled and t and t not in seen:
            seen.add(t)
            hints.append(t)

    if source_language == "en":
        base = "Clear, natural English speech with accurate punctuation, capitalization, and proper nouns."
        en_hints = [h for h in hints if any(ch.isascii() and ch.isalpha() for ch in h)]
        if en_hints:
            return f"{base} Key terms: {', '.join(en_hints[:35])}."
        return base

    if target_style == "written":
        base = "以下是香港廣東話對話，請使用香港繁體中文書面語記錄，保留英文專有名詞。"
    else:
        base = "以下係香港廣東話對話，請用香港繁體中文同地道粵語口語記錄，例如：佢哋、喺度、唔係、咁樣、啲嘢、冇問題。"

    if hints:
        # Keep prompt concise so Whisper doesn't exceed its 224-token prompt budget
        joined = "、".join(hints[:35])
        return f"{base} 常見詞彙：{joined}。"
    return base


def apply_glossary_to_cues(
    cues: list[SubtitleCue],
    glossary: GlossaryData,
    *,
    strip_trailing_punct: bool = False,
) -> list[SubtitleCue]:
    compiled = _compile_user_rules(glossary)
    updated: list[SubtitleCue] = []
    for cue in cues:
        updated.append(
            cue.model_copy(
                update={
                    "spoken_text": apply_glossary_text(
                        cue.spoken_text,
                        glossary,
                        is_written=False,
                        strip_trailing_punct=strip_trailing_punct,
                        compiled_rules=compiled,
                    ),
                    "written_text": apply_glossary_text(
                        cue.written_text,
                        glossary,
                        is_written=True,
                        strip_trailing_punct=strip_trailing_punct,
                        compiled_rules=compiled,
                    ),
                    "english_text": apply_glossary_english_text(
                        cue.english_text,
                        glossary,
                        strip_trailing_punct=strip_trailing_punct,
                        compiled_rules=compiled,
                    ),
                }
            )
        )
    return updated
