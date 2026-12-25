"""Pure Cantonese/English word-level DP subtitle segmentation and punctuation reattachment."""

from __future__ import annotations

import re
import uuid
from typing import Any

from .glossary import (
    apply_glossary_english_text,
    apply_glossary_text,
    to_hk_traditional,
)
from .models import GlossaryData, SubtitleCue, WordTiming

# Common Whisper silent/music hallucination phrases to filter out
HALLUCINATION_EXACT = {
    "字幕由", "字幕提供", "請訂閱", "感謝收看", "謝謝收看", "謝謝觀看", "感謝觀看",
    "訂閱", "點讚", "支持", "字幕", "amara.org", "thank you", "thanks for watching",
    "subscribe", "please subscribe", "mbc", "you", "bye",
}

HALLUCINATION_SUBSTRINGS = (
    "字幕由",
    "字幕製作",
    "請不吝點讚",
    "訂閱轉發",
    "打賞支持",
    "mingpaocanada",
    "amara.org",
    "優優獨播劇場",
    "中文字幕志願者",
)



def _is_hallucination(text: str) -> bool:
    t = re.sub(r"[\s。，,！!？?\.…]+", "", text).lower()
    if not t:
        return True
    if t in HALLUCINATION_EXACT:
        return True
    for sub in HALLUCINATION_SUBSTRINGS:
        if sub in t:
            return True
    # Filter extreme single-character loops like "哈哈哈哈哈哈哈哈哈哈" or "啊啊啊啊啊啊啊"
    if len(t) >= 8 and len(set(t)) <= 2:
        return True
    return False


def _visual_length(text: str) -> float:
    """Measure subtitle length where 1 CJK char = 1.0 and 1 ASCII char = 0.52."""
    total = 0.0
    for ch in text:
        total += 0.52 if ord(ch) < 128 else 1.0
    return total


def _is_cjk(ch: str) -> bool:
    code = ord(ch)
    return 0x4E00 <= code <= 0x9FFF or 0x3400 <= code <= 0x4DBF or 0xF900 <= code <= 0xFAFF


def _is_ascii_word_char(ch: str) -> bool:
    return ch.isascii() and (ch.isalnum() or ch in "'-_")


_PURE_PUNCT_RE = re.compile(r"^[，,。\.！？?!、；;:：…\)\]》」』”’]+$")
_SENTENCE_END_RE = re.compile(r"[。！？!?]+[\"”’」』》\)\]]*$")
_CLAUSE_PUNCT_RE = re.compile(r"[，,；;：:]+[\"”’」』》\)\]]*$")

# Characters that should NOT be left dangling at the very end of a split line
_NO_BREAK_AFTER_CHARS = frozenset(
    "嘅的咗緊唔好最一呢嗰個種隻張位條間將把被喺對比同想會要係去到為於與及或和但而"
)

# Cantonese aspect/complement/possessive/final particles that attach tightly to the
# preceding verb/noun and must NEVER start a new subtitle line (e.g. 望|住, keep|住, 做|咗)
_NO_BREAK_BEFORE_CHARS = frozenset(
    "住咗緊過埋晒返落上起到得完開嚟嘅的呀啊啦喎囉咩嘛呢㗎嘎啫噃喔吖"
)

# English function words that should NOT dangle at the end of a split English subtitle line
_EN_NO_BREAK_AFTER = frozenset({
    "a", "an", "the", "to", "of", "in", "on", "at", "for", "with", "from", "by",
    "into", "about", "my", "your", "his", "her", "its", "our", "their", "this",
    "that", "these", "those", "is", "are", "was", "were", "be", "am", "not", "very",
})

# English conjunctions / clause starters that are great line-break starts
_EN_GOOD_BREAK_BEFORE = frozenset({
    "and", "but", "or", "so", "because", "although", "though", "while", "when",
    "where", "which", "who", "if", "unless", "until", "since", "however", "then",
})
# Multi-char Cantonese/Chinese phrases that are ideal starts of a new subtitle line
_GOOD_BREAK_BEFORE_PREFIXES = (
    "但係", "而係", "所以", "因為", "如果", "其實", "跟住", "之後", "然後",
    "不過", "定係", "即係", "原來", "點解", "或者", "而且", "仲有", "純粹",
    "就係", "就會", "就唔", "就好似", "就要", "變咗", "聽晒", "講自己",
    "有一個", "令到", "對方", "完場", "減走", "唔會", "唔係", "好似",
)


class _WordUnit:
    __slots__ = ("text", "start", "end", "leading_space")

    def __init__(self, text: str, start: float, end: float, leading_space: bool) -> None:
        self.text = text
        self.start = start
        self.end = end
        self.leading_space = leading_space


def _join_units_text(units: list[_WordUnit]) -> str:
    """Join word units into clean HK Cantonese + English text without broken spaces."""
    if not units:
        return ""
    parts: list[str] = []
    for idx, u in enumerate(units):
        t = u.text
        if not t:
            continue
        if idx > 0 and parts:
            prev = parts[-1]
            prev_last = prev[-1]
            cur_first = t[0]
            # Keep a single space between consecutive English/ASCII words, or when Whisper explicitly put a pause space
            if _is_ascii_word_char(prev_last) and _is_ascii_word_char(cur_first):
                parts.append(" ")
            elif u.leading_space and prev_last not in "，,。！？!?;；:： ":
                if _is_cjk(prev_last) and _is_cjk(cur_first):
                    parts.append(" ")
                elif _is_ascii_word_char(prev_last) and _is_cjk(cur_first):
                    parts.append(" ")
                elif _is_cjk(prev_last) and _is_ascii_word_char(cur_first):
                    parts.append(" ")
        parts.append(t)
    return "".join(parts).strip()


def _normalize_word_tokens(words: list[dict[str, Any]]) -> list[_WordUnit]:
    """Merge BPE-fragmented English subwords (e.g. 'P'+'ost' -> 'Post') and attach stray punctuation."""
    units: list[_WordUnit] = []
    for w in words:
        raw = str(w.get("word") or "")
        tok = raw.strip()
        if not tok:
            continue
        leading_space = raw[0].isspace()
        w_start = float(w.get("start") or (units[-1].end if units else 0.0))
        w_end = float(w.get("end") or w_start + 0.08)

        if units:
            prev = units[-1]
            # 1. Merge split ASCII/English BPE subwords when there is no leading space (e.g. Pod+cast, P+ost, Th+read)
            if (
                not leading_space
                and _is_ascii_word_char(prev.text[-1])
                and _is_ascii_word_char(tok[0])
            ):
                prev.text += tok
                prev.end = max(prev.end, w_end)
                continue
            # 2. Attach standalone punctuation to the previous word unit
            if _PURE_PUNCT_RE.match(tok):
                prev.text += tok
                prev.end = max(prev.end, w_end)
                continue

        units.append(_WordUnit(tok, w_start, max(w_start, w_end), leading_space))
    return units


def _ends_sentence(text: str) -> bool:
    if _SENTENCE_END_RE.search(text):
        return True
    # Handle ASCII period at end of an English sentence (excluding numbers like 3.5 or abbreviations like Dr.)
    if text.endswith(".") and not re.search(r"(\d\.$|\b(?:Mr|Mrs|Ms|Dr|Prof|St|vs|etc)\.$)", text, re.I):
        return True
    return False


def _split_units_into_sentences(units: list[_WordUnit]) -> list[list[_WordUnit]]:
    sentences: list[list[_WordUnit]] = []
    cur: list[_WordUnit] = []
    for u in units:
        cur.append(u)
        if _ends_sentence(u.text):
            sentences.append(cur)
            cur = []
    if cur:
        sentences.append(cur)
    return sentences


def _split_sentence_into_clauses(
    sentence: list[_WordUnit],
    max_chars: int,
    pause_threshold: float = 0.35,
) -> list[list[_WordUnit]]:
    """Split a sentence at natural commas, CJK pause spaces, and acoustic pauses."""
    raw_clauses: list[list[_WordUnit]] = []
    cur: list[_WordUnit] = []

    for idx, u in enumerate(sentence):
        if cur:
            prev = cur[-1]
            gap = u.start - prev.end
            # Break before this unit if:
            # 1) acoustic pause >= pause_threshold (guarded against 1-char ForcedAligner jitter
            #    at sentence start or 1 char before punctuation!)
            # 2) Whisper inserted a space directly before a CJK character (Cantonese clause pause)
            is_cjk_space_pause = u.leading_space and _is_cjk(u.text[0]) and _is_cjk(prev.text[-1])
            cur_visual_len = _visual_length(_join_units_text(cur))
            next_ends_punct = bool(_CLAUSE_PUNCT_RE.search(u.text) or _ends_sentence(u.text))
            next_starts_bound_particle = bool(u.text and u.text[0] in _NO_BREAK_BEFORE_CHARS)
            allow_gap_break = (
                gap >= pause_threshold
                and cur_visual_len >= 2.0
                and not (next_ends_punct and _visual_length(u.text) <= 2.2)
                and not next_starts_bound_particle
            )
            if allow_gap_break or is_cjk_space_pause:
                raw_clauses.append(cur)
                cur = []

        cur.append(u)
        # Break AFTER clause punctuation (， , ； ; ： :)
        if _CLAUSE_PUNCT_RE.search(u.text) and idx < len(sentence) - 1:
            raw_clauses.append(cur)
            cur = []

    if cur:
        raw_clauses.append(cur)

    # Merge ultra-short clauses (e.g. "記住" <= 3.5 chars) with neighbor inside the SAME sentence
    # if combined length still fits comfortably and pause gap is small.
    merged: list[list[_WordUnit]] = []
    i = 0
    while i < len(raw_clauses):
        clause = raw_clauses[i]
        c_len = _visual_length(_join_units_text(clause))
        if (
            c_len <= 3.5
            and i + 1 < len(raw_clauses)
            and (raw_clauses[i + 1][0].start - clause[-1].end) < 0.35
        ):
            nxt = raw_clauses[i + 1]
            if _visual_length(_join_units_text(clause + nxt)) <= max_chars:
                merged.append(clause + nxt)
                i += 2
                continue
        if (
            c_len <= 3.5
            and merged
            and (clause[0].start - merged[-1][-1].end) < 0.35
            and _visual_length(_join_units_text(merged[-1] + clause)) <= max_chars
        ):
            merged[-1] = merged[-1] + clause
            i += 1
            continue
        merged.append(clause)
        i += 1
    return merged


def _split_long_clause_dp(clause: list[_WordUnit], max_chars: int) -> list[list[_WordUnit]]:
    """Split an over-long clause into balanced, linguistically natural lines via dynamic programming."""
    max_chars = max(4, int(max_chars))
    full_text = _join_units_text(clause)
    full_len = _visual_length(full_text)
    if full_len <= max_chars + 1.0 or len(clause) <= 1:
        return [clause]

    n = len(clause)
    # Precompute prefix texts/lengths cleanly
    num_lines = max(2, int((full_len + max_chars - 0.01) // max_chars))
    ideal_len = full_len / num_lines
    hard_limit = max_chars + 2.0

    # Precompute boundary quality bonuses/penalties for breaking right BEFORE index `k` (1 <= k < n)
    break_cost: list[float] = [0.0] * (n + 1)
    for k in range(1, n):
        prev_u = clause[k - 1]
        next_u = clause[k]
        cost = 0.0

        # Reward natural speech micro-pauses
        gap = max(0.0, next_u.start - prev_u.end)
        if gap >= 0.15:
            cost -= min(18.0, gap * 60.0)
        elif gap >= 0.06:
            cost -= 4.0

        # Reward CJK <-> English transition (keeps English phrases intact!),
        # UNLESS the following CJK char is a bound Cantonese verb/aspect particle (e.g. "keep住", "check咗")
        prev_is_eng = _is_ascii_word_char(prev_u.text[-1])
        next_is_eng = _is_ascii_word_char(next_u.text[0])
        next_first = next_u.text.lstrip(" ")
        next_is_bound_particle = bool(next_first and next_first[0] in _NO_BREAK_BEFORE_CHARS)
        if prev_is_eng != next_is_eng:
            if not next_is_bound_particle:
                cost -= 10.0
        elif prev_is_eng and next_is_eng:
            # In pure English clauses, guide breaks using English grammar rather than penalizing all English breaks
            has_cjk_in_clause = any(_is_cjk(ch) for u in clause for ch in u.text)
            if has_cjk_in_clause:
                # Penalize splitting inside an inline English phrase inside a Cantonese sentence
                cost += 12.0
            else:
                prev_word = re.sub(r"[^a-zA-Z']", "", prev_u.text).lower()
                next_word = re.sub(r"[^a-zA-Z']", "", next_u.text).lower()
                if prev_word in _EN_NO_BREAK_AFTER:
                    cost += 14.0
                if next_word in _EN_GOOD_BREAK_BEFORE:
                    cost -= 10.0

        # Strongly penalize starting a new line with a bound Cantonese particle (e.g. "望 | 住", "keep | 住")
        if next_is_bound_particle:
            cost += 22.0

        # Reward breaking before common Cantonese/Chinese clause starters
        lookahead = "".join(u.text for u in clause[k : min(n, k + 3)])
        if any(lookahead.startswith(p) for p in _GOOD_BREAK_BEFORE_PREFIXES):
            cost -= 11.0

        # Penalize leaving a modifier/possessive/particle dangling at line end (e.g. "...嘅" | "Podcast")
        prev_last = prev_u.text.rstrip("，,。！？!?;；:：")
        if prev_last and prev_last[-1] in _NO_BREAK_AFTER_CHARS:
            cost += 14.0

        # Penalize breaking inside common 2-char Chinese words when Whisper split them into single chars
        if prev_u.text == "自" and next_u.text == "己":
            cost += 20.0

        break_cost[k] = cost

    # DP: dp[j] = (min_cost, prev_break_index) for covering clause[0:j]
    INF = 1e12
    dp_cost = [INF] * (n + 1)
    dp_prev = [-1] * (n + 1)
    dp_cost[0] = 0.0

    for j in range(1, n + 1):
        for i in range(j - 1, -1, -1):
            seg_text = _join_units_text(clause[i:j])
            seg_len = _visual_length(seg_text)
            if seg_len > hard_limit and (j - i) > 1:
                break
            # Line balance cost
            line_penalty = (seg_len - ideal_len) ** 2 * 0.45
            if seg_len > max_chars:
                line_penalty += (seg_len - max_chars) * 10.0
            if seg_len < 4.0 and n > 2:
                line_penalty += (4.5 - seg_len) * 14.0
            total = dp_cost[i] + line_penalty + (break_cost[i] if i > 0 else 0.0)
            if total < dp_cost[j]:
                dp_cost[j] = total
                dp_prev[j] = i

    # Reconstruct segments
    chunks: list[list[_WordUnit]] = []
    cur = n
    while cur > 0:
        prev = dp_prev[cur]
        if prev < 0:
            chunks.append(clause[:cur])
            break
        chunks.append(clause[prev:cur])
        cur = prev
    chunks.reverse()
    return chunks


def _split_segment_by_punctuation(
    text: str,
    start: float,
    end: float,
    max_chars: int,
) -> list[tuple[float, float, str]]:
    """Fallback splitter when word-level timestamps are unavailable."""
    text = text.strip()
    if not text:
        return []

    # First split strictly by sentence endings, then by clause punctuation
    sentences = [s.strip() for s in re.split(r"(?<=[。！？!?])", text) if s.strip()]
    final_chunks: list[str] = []

    for sent in sentences:
        if _visual_length(sent) <= max_chars:
            final_chunks.append(sent)
            continue
        clauses = [c.strip() for c in re.split(r"(?<=[，,；;：:])", sent) if c.strip()]
        for clause in clauses:
            if _visual_length(clause) <= max_chars + 1.0:
                final_chunks.append(clause)
                continue
            # Tokenize into CJK chars + intact ASCII words and split evenly
            tokens: list[str] = []
            i = 0
            while i < len(clause):
                if _is_ascii_word_char(clause[i]):
                    j = i
                    while j < len(clause) and _is_ascii_word_char(clause[j]):
                        j += 1
                    tokens.append(clause[i:j])
                    i = j
                elif clause[i].isspace():
                    i += 1
                else:
                    tokens.append(clause[i])
                    i += 1
            units = [_WordUnit(t, 0.0, 0.0, False) for t in tokens]
            for piece in _split_long_clause_dp(units, max_chars=max_chars):
                final_chunks.append(_join_units_text(piece))

    total_len = sum(max(1, len(c)) for c in final_chunks)
    total_dur = max(0.2, end - start)
    result: list[tuple[float, float, str]] = []
    t = start
    for i, c in enumerate(final_chunks):
        ratio = max(1, len(c)) / total_len
        next_t = end if i == len(final_chunks) - 1 else min(end, t + total_dur * ratio)
        result.append((round(t, 3), round(max(t + 0.1, next_t), 3), c))
        t = next_t
    return result


def _split_segment_by_words_with_timings(
    words: list[dict[str, Any]],
    max_chars: int,
    pause_threshold: float = 0.35,
) -> list[tuple[float, float, str, list[WordTiming]]]:
    """Linguistically-aware HK Cantonese/English subtitle segmentation preserving word-level timings."""
    units = _normalize_word_tokens(words)
    if not units:
        return []

    sentences = _split_units_into_sentences(units)
    pieces: list[tuple[float, float, str, list[WordTiming]]] = []

    for sent in sentences:
        has_punct = any(_CLAUSE_PUNCT_RE.search(u.text) for u in sent)
        eff_pause = max(pause_threshold, 0.55) if has_punct else pause_threshold
        clauses = _split_sentence_into_clauses(sent, max_chars=max_chars, pause_threshold=eff_pause)
        for clause in clauses:
            sub_lines = _split_long_clause_dp(clause, max_chars=max_chars)
            for line_units in sub_lines:
                txt = _join_units_text(line_units)
                if not txt:
                    continue
                s = round(max(0.0, line_units[0].start), 3)
                e = round(max(s + 0.12, line_units[-1].end), 3)
                w_timings = [
                    WordTiming(
                        word=u.text.strip(),
                        start=round(max(0.0, u.start), 3),
                        end=round(max(max(0.0, u.start) + 0.04, u.end), 3),
                    )
                    for u in line_units
                    if u.text.strip()
                ]
                pieces.append((s, e, txt, w_timings))

    return pieces


def _split_segment_by_words(
    words: list[dict[str, Any]],
    max_chars: int,
    pause_threshold: float = 0.35,
) -> list[tuple[float, float, str]]:
    """Linguistically-aware HK Cantonese subtitle segmentation using word timestamps."""
    return [(s, e, txt) for s, e, txt, _ in _split_segment_by_words_with_timings(words, max_chars, pause_threshold)]


def segments_to_cues(
    segments: list[dict[str, Any]],
    glossary: GlossaryData,
    *,
    max_chars_per_line: int = 18,
    strip_trailing_punct: bool = True,
    target_style: str = "spoken",
    source_language: str = "yue",
) -> list[SubtitleCue]:
    """Convert raw Whisper segments into polished HK Cantonese or English SubtitleCue objects."""
    cues: list[SubtitleCue] = []
    is_english_source = source_language == "en"
    is_written_primary = (not is_english_source) and (target_style == "written")
    # For pure English audio, allow slightly wider visual length (~42 ASCII chars = ~22 visual units)
    effective_max_chars = max(6, max(max_chars_per_line, 22) if is_english_source else max_chars_per_line)

    for seg in segments:
        raw_text = str(seg.get("text") or "").strip()
        if not raw_text or _is_hallucination(raw_text):
            continue

        # Skip very high no-speech segments if Whisper flagged them
        no_speech = float(seg.get("no_speech_prob") or 0.0)
        if no_speech > 0.85 and len(raw_text) <= 4:
            continue

        seg_start = max(0.0, float(seg.get("start") or 0.0))
        seg_end = max(seg_start + 0.1, float(seg.get("end") or seg_start + 0.5))

        words = seg.get("words")
        if isinstance(words, list) and len(words) > 1 and all("start" in w and "end" in w for w in words):
            pieces_with_words = _split_segment_by_words_with_timings(words, max_chars=effective_max_chars)
        else:
            fallback_text = raw_text if is_english_source else to_hk_traditional(raw_text)
            pieces_with_words = [
                (s, e, txt, [])
                for s, e, txt in _split_segment_by_punctuation(
                    fallback_text,
                    seg_start,
                    seg_end,
                    max_chars=effective_max_chars,
                )
            ]

        for p_start, p_end, p_text, p_words in pieces_with_words:
            if _is_hallucination(p_text):
                continue
            if is_english_source:
                cleaned = apply_glossary_english_text(
                    p_text,
                    glossary,
                    strip_trailing_punct=strip_trailing_punct,
                )
                if not cleaned:
                    continue
                safe_start = round(max(0.0, p_start), 3)
                cues.append(
                    SubtitleCue(
                        id=f"cue_{uuid.uuid4().hex[:10]}",
                        start=safe_start,
                        end=round(max(safe_start + 0.12, p_end), 3),
                        spoken_text="",
                        written_text="",
                        english_text=cleaned,
                        raw_text=p_text,
                        words=p_words,
                    )
                )
            else:
                cleaned = apply_glossary_text(
                    p_text,
                    glossary,
                    is_written=is_written_primary,
                    strip_trailing_punct=strip_trailing_punct,
                )
                if not cleaned:
                    continue
                safe_start = round(max(0.0, p_start), 3)
                cues.append(
                    SubtitleCue(
                        id=f"cue_{uuid.uuid4().hex[:10]}",
                        start=safe_start,
                        end=round(max(safe_start + 0.12, p_end), 3),
                        spoken_text="" if is_written_primary else cleaned,
                        written_text=cleaned if is_written_primary else "",
                        english_text="",
                        raw_text=p_text,
                        words=p_words,
                    )
                )

    return cues



def reattach_punctuation_to_aligned_words(
    punctuated_text: str,
    aligned_items: list[dict[str, Any]],
    time_offset: float = 0.0,
) -> list[dict[str, Any]]:
    """Re-attach punctuation & spaces from Qwen3-ASR text onto ForcedAligner word timestamps.

    ForcedAligner strips punctuation during alignment; restoring it onto the aligned
    tokens lets our multi-stage Cantonese/English DP segmenter split cleanly at sentences
    and clauses with exact word-level timestamps.
    """
    if not aligned_items:
        return []

    src = punctuated_text or ""
    n = len(src)
    cursor = 0
    result: list[dict[str, Any]] = []

    close_punct_chars = set("，,。．.！？!?、；;:：…”’」』》）)]%℃‰")
    open_punct_chars = set("“‘「『《（([$€£¥#@")
    straight_quotes = set("\"'")
    quote_open_state: dict[str, bool] = {'"': False, "'": False}

    for idx, item in enumerate(aligned_items):
        tok = str(item.get("text") or "").strip()
        if not tok:
            continue
        raw_start = item.get("start_time")
        if raw_start is None:
            raw_start = item.get("start", 0.0)
        raw_end = item.get("end_time")
        if raw_end is None:
            raw_end = item.get("end")
        base_start = max(0.0, float(raw_start))
        base_end = max(base_start + 0.04, float(raw_end) if raw_end is not None else base_start + 0.08)
        start = round(max(0.0, base_start + time_offset), 3)
        end = round(max(start + 0.04, base_end + time_offset), 3)

        leading_space = False
        prefix_punct = ""
        trailing_punct = ""

        # Match token case-insensitively near current cursor in punctuated_text
        pos = src.find(tok, cursor)
        if pos == -1:
            pos = src.lower().find(tok.lower(), cursor)

        if pos != -1 and (pos - cursor) <= 24:
            between = src[cursor:pos]
            if between:
                if any(ch.isspace() for ch in between):
                    leading_space = True
                # Preserve opening quotes/brackets/currency symbols before this token,
                # closing punctuation/percent on previous token, and other non-space symbols intact.
                for ch in between:
                    if ch.isspace():
                        continue
                    if ch in straight_quotes:
                        if not quote_open_state[ch]:
                            prefix_punct += ch
                            quote_open_state[ch] = True
                        elif result:
                            result[-1]["word"] += ch
                            quote_open_state[ch] = False
                        else:
                            prefix_punct += ch
                    elif ch in open_punct_chars:
                        prefix_punct += ch
                    elif ch in close_punct_chars and result:
                        result[-1]["word"] += ch
                    else:
                        prefix_punct += ch
            cursor = pos + len(tok)

            # Consume any immediately following closing punctuation/suffix symbols (e.g. ， 。 ！ ？ % , .)
            while cursor < n:
                ch = src[cursor]
                if ch in close_punct_chars:
                    trailing_punct += ch
                    cursor += 1
                elif ch in straight_quotes and quote_open_state[ch]:
                    trailing_punct += ch
                    quote_open_state[ch] = False
                    cursor += 1
                else:
                    break
        elif idx > 0 and _is_ascii_word_char(tok[0]):
            leading_space = True

        word_str = f"{' ' if leading_space else ''}{prefix_punct}{tok}{trailing_punct}"
        result.append({"word": word_str, "start": start, "end": max(start + 0.04, end)})

    return result

