"""AI & rule-based dialogue keyword emphasis highlighter for short-form creator subtitles.

Identifies 1-2 high-impact focal words/phrases per subtitle cue (numbers, brands, turning points,
emotional punchlines) while leaving filler cues unhighlighted so emphasis stays punchy and natural.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Sequence
from typing import Literal, Optional

from .config import DEFAULT_LLM_MODEL
from .llm import extract_json_string_matrix, run_batched_llm_json
from .models import SubtitleCue

_EN_STOPWORDS = frozenset({
    "a", "an", "the", "and", "or", "but", "if", "so", "to", "of", "in", "on", "at", "for",
    "with", "from", "by", "as", "is", "are", "was", "were", "be", "been", "being", "am",
    "it", "its", "this", "that", "these", "those", "he", "she", "they", "we", "you", "i",
    "me", "him", "her", "us", "them", "my", "your", "his", "our", "their", "just", "very",
    "really", "actually", "basically", "like", "know", "think", "going", "gonna", "want",
    "have", "has", "had", "do", "does", "did", "will", "would", "could", "should", "can",
    "not", "no", "yes", "what", "which", "who", "when", "where", "why", "how", "about",
    "into", "over", "after", "before", "there", "here", "then", "than", "also", "even",
})

_HK_IMPACT_WORDS = (
    "最重要", "關鍵", "原來", "竟然", "其實", "真相", "爆紅", "暴跌", "大跌", "大升", "增長",
    "逆市", "翻倍", "免費", "離線", "必睇", "小心", "錯誤", "誤會", "投契", "唔想再見",
    "核心", "秘密", "重點", "第一", "唯一", "完全", "徹底", "崩盤", "破紀錄", "新高",
)

_NUM_METRIC_RE = re.compile(r"(?:[$€£¥HKUS]*\d+(?:[.,]\d+)?(?:\s?(?:%|％|B|M|K|萬|億|千|倍|年|月|日|蚊|元))?)", re.I)
_BRAND_OR_ACRONYM_RE = re.compile(r"\b(?:[A-Z]{2,}|[A-Z][a-z]+[A-Z][A-Za-z]*|[A-Z][a-z]{2,})\b")
_EN_POWER_WORD_RE = re.compile(
    r"\b(?:dropped|crashed|surged|soared|doubled|tripled|exploded|collapsed|plunged|grew|growth|"
    r"profit|revenue|sales|market|billion|million|secret|mistake|truth|warning|never|always|"
    r"zero|free|fastest|biggest|worst|best|dead|winning|losing|shocking|massive|critical)\b",
    re.I,
)


def _pick_cue_text(cue: SubtitleCue, target_field: str, source_language: str = "yue") -> str:
    if target_field == "spoken_text":
        return (cue.spoken_text or cue.written_text or cue.english_text or "").strip()
    if target_field == "written_text":
        return (cue.written_text or cue.spoken_text or cue.english_text or "").strip()
    if target_field == "english_text":
        return (cue.english_text or cue.spoken_text or cue.written_text or "").strip()
    if target_field == "translated_text":
        return (cue.translated_text or cue.english_text or cue.spoken_text or "").strip()
    if source_language == "en":
        return (cue.english_text or cue.spoken_text or cue.written_text or "").strip()
    return (cue.spoken_text or cue.written_text or cue.english_text or "").strip()


def _sanitize_highlights_for_text(text: str, candidates: Sequence[str], max_per_cue: int = 2) -> list[str]:
    """Keep only candidates that actually appear in `text`, deduplicated and capped at `max_per_cue`."""
    if not text or not candidates:
        return []
    out: list[str] = []
    seen_low: set[str] = set()
    low_text = text.lower()
    for raw in candidates:
        term = str(raw or "").strip().strip("\"'`.,!?;:()[]「」『』")
        if not term or len(term) > max(28, int(len(text) * 0.72)):
            continue
        low_term = term.lower()
        if low_term in seen_low:
            continue
        idx = low_text.find(low_term)
        if idx < 0:
            continue
        exact_span = text[idx : idx + len(term)]
        if exact_span.lower() in _EN_STOPWORDS:
            continue
        seen_low.add(low_term)
        out.append(exact_span)
        if len(out) >= max_per_cue:
            break
    return out


def highlight_text_rules(text: str, *, max_per_cue: int = 2) -> list[str]:
    """Fast heuristic keyword extractor for numbers, brands, proper nouns, and impact words."""
    if not text or not text.strip():
        return []
    candidates: list[str] = []

    for m in _NUM_METRIC_RE.finditer(text):
        tok = m.group(0).strip()
        if len(tok) >= 2 or tok.isdigit():
            candidates.append(tok)

    for phrase in _HK_IMPACT_WORDS:
        if phrase in text:
            candidates.append(phrase)

    for m in _EN_POWER_WORD_RE.finditer(text):
        candidates.append(m.group(0))

    for m in _BRAND_OR_ACRONYM_RE.finditer(text):
        tok = m.group(0)
        if tok.lower() in _EN_STOPWORDS:
            continue
        if m.start() == 0 and not (tok.isupper() or any(c.isupper() for c in tok[1:])):
            continue
        candidates.append(tok)

    return _sanitize_highlights_for_text(text, candidates, max_per_cue=max_per_cue)


# Compatibility alias
_extract_highlight_matrix = extract_json_string_matrix


def _build_highlight_system_prompt(is_english: bool, max_per_cue: int = 2) -> str:
    if is_english:
        return (
            "You are a viral short-form video editor (Reels / Shorts / TikTok) selecting key emphasis words for on-screen subtitles.\n"
            "Strict rules:\n"
            f"1. For each subtitle line, pick 0 to {max_per_cue} highest-impact focal words or short 2-word phrases that deserve color emphasis (brand/company names, numbers/percentages, strong verbs, surprising twists, core takeaways).\n"
            "2. Leave routine transition/filler lines as an empty list [] so the viewer's eye locks onto real punchlines.\n"
            "3. Every selected word/phrase MUST appear VERBATIM inside that exact input line. Never invent, alter, or highlight the entire sentence.\n"
            "4. Input is a JSON array of strings. Return STRICTLY a JSON array of string-arrays of the EXACT same length and order (JSON only, no markdown fences or explanation)."
        )
    return (
        "你係一位專業香港短片剪接師（Reels / Shorts / YouTube），專門幫字幕挑選最值得「轉色強調」嘅對白重點詞。\n"
        "嚴格規則：\n"
        f"1. 每句字幕只揀 0 至 {max_per_cue} 個最有衝擊力嘅關鍵詞或短語（例如數字／百分比、品牌／專有名詞、轉折點、金句重點動詞或核心結論）。\n"
        "2. 普通過渡句請留空 []，切忌每句都全句標色，保持節奏感同視覺焦點。\n"
        "3. 每個揀出嚟嘅詞語必須**原字不改**出現喺對應嗰句輸入文字入面。\n"
        "4. 輸入係 JSON 字串陣列，請嚴格回傳相同長度、相同順序嘅二維 JSON 陣列（例如 [[\"約會完\"], [], [\"十幾萬\", \"Threads\"]]），只輸出 JSON，不要 Markdown 代碼塊或解釋。"
    )


def highlight_cues(
    cues: Sequence[SubtitleCue],
    *,
    engine: Literal["local_llm", "rules"] = "local_llm",
    target_field: str = "auto",
    source_language: str = "yue",
    llm_model: Optional[str] = None,
    max_per_cue: int = 2,
    progress_cb: Optional[Callable[[float, str], None]] = None,
    warnings_out: Optional[list[str]] = None,
) -> tuple[list[SubtitleCue], int]:
    """Analyze subtitle dialogue and attach focal keyword highlights to each cue.

    Returns `(updated_cues, highlighted_cue_count)`.
    """
    if not cues:
        return [], 0

    texts = [_pick_cue_text(c, target_field, source_language=source_language) for c in cues]
    is_english = target_field == "english_text" or (target_field == "auto" and source_language == "en")

    if engine == "rules":
        if progress_cb:
            progress_cb(0.3, "正在以規則偵測數字、品牌及重點關鍵詞...")
        results = [highlight_text_rules(t, max_per_cue=max_per_cue) for t in texts]
    else:
        model_id = llm_model or DEFAULT_LLM_MODEL
        sys_prompt = _build_highlight_system_prompt(is_english=is_english, max_per_cue=max_per_cue)

        def _build_user_prompt(batch: list[str], _prev: list[list[str]]) -> str:
            user_content = json.dumps(batch, ensure_ascii=False)
            if is_english:
                return (
                    f"Pick 0-{max_per_cue} focal emphasis words/phrases per line for these {len(batch)} subtitle lines. "
                    f"Return ONLY a JSON array of {len(batch)} string arrays:\n{user_content}"
                )
            return (
                f"請分析以下 {len(batch)} 句連續字幕，為每句揀出 0 至 {max_per_cue} 個對白重點詞，"
                f"只輸出長度為 {len(batch)} 的二維 JSON 陣列：\n{user_content}"
            )

        def _record_warning(msg: str) -> None:
            if warnings_out is not None and msg and msg not in warnings_out:
                warnings_out.append(msg)

        results = run_batched_llm_json(
            texts,
            model_id=model_id,
            system_prompt=sys_prompt,
            build_user_prompt=_build_user_prompt,
            batch_size=24,
            max_tokens_fn=lambda batch: max(256, len(batch) * 28 + 160),
            parse_fn=extract_json_string_matrix,
            fallback_fn=lambda batch: [highlight_text_rules(t, max_per_cue=max_per_cue) for t in batch],
            postprocess_fn=lambda batch, matrix: [
                _sanitize_highlights_for_text(src_txt, row, max_per_cue=max_per_cue)
                for src_txt, row in zip(batch, matrix, strict=True)
            ],
            progress_cb=progress_cb,
            load_message=f"載入本地 AI 重點分析模型：{model_id} ...",
            batch_message_fn=lambda done, total: f"本地 AI 正在分析對白重點 ({done}/{total})...",
            progress_range=(0.15, 0.95),
            on_fallback=_record_warning,
        )

    updated: list[SubtitleCue] = []
    highlighted_count = 0
    for cue, hls in zip(cues, results, strict=True):
        if hls:
            highlighted_count += 1
        updated.append(cue.model_copy(update={"highlights": hls}))

    if progress_cb:
        progress_cb(1.0, f"重點分析完成（標記 {highlighted_count} 句重點字幕）")
    return updated, highlighted_count
