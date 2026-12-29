"""Hong Kong Cantonese ASR text proofreading engine (homophone & typo correction).

Runs as a dedicated step right after ASR + glossary normalization and before
spoken <-> written style conversion, or on-demand from the subtitle editor.

Supports two 100% local engines:
1. `rules`: Instant, high-precision Hong Kong Cantonese ASR homophone & typo fixes.
2. `local_llm`: Context-aware Apple Silicon MLX LLM proofreader that fixes
   phonetic homophones (e.g. 約會員->約會完, 附約->赴約, 遊覽嘅Post->瀏覽嘅Post,
   優料->有料, 唔以為->誤以為) while strictly preserving Cantonese spoken style.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Sequence
from typing import Literal, Optional

from .config import DEFAULT_LLM_MODEL
from .glossary import (
    apply_glossary_english_text,
    apply_glossary_text,
    clean_hk_subtitle_punctuation,
    to_hk_traditional,
)
from .lexicon.proofread_rules import (
    BUILTIN_EN_PROOFREAD_PATTERNS,
    HK_GENERAL_TYPO_PATTERNS,
    HK_SPOKEN_COLLOQUIAL_PATTERNS,
)
from .lexicon.proofread_rules import BUILTIN_HK_PROOFREAD_PATTERNS as BUILTIN_HK_PROOFREAD_PATTERNS
from .lexicon.proofread_rules import EN_PROOFREAD_PATTERNS as EN_PROOFREAD_PATTERNS
from .llm import extract_json_string_list, run_batched_llm_json
from .models import GlossaryData, SubtitleCue


def proofread_text_rules(
    text: str,
    *,
    is_written: bool = False,
    glossary: Optional[GlossaryData] = None,
    strip_trailing_punct: bool = False,
) -> str:
    """Apply fast, context-safe Hong Kong Cantonese ASR proofreading rules."""
    if not text or not text.strip():
        return ""
    out = to_hk_traditional(text.strip())
    if not is_written:
        from .glossary import BUILTIN_HK_SPOKEN_FIXES, _apply_pairs
        out = _apply_pairs(out, BUILTIN_HK_SPOKEN_FIXES)
    patterns = (
        HK_GENERAL_TYPO_PATTERNS
        if is_written
        else (*HK_GENERAL_TYPO_PATTERNS, *HK_SPOKEN_COLLOQUIAL_PATTERNS)
    )
    for pattern, repl in patterns:
        out = pattern.sub(repl, out)
    if glossary:
        out = apply_glossary_text(
            out,
            glossary,
            is_written=is_written,
            strip_trailing_punct=strip_trailing_punct,
        )
    elif strip_trailing_punct:
        out = clean_hk_subtitle_punctuation(out)
    return out.strip()


def _preserve_initial_case(match: re.Match[str], replacement: str) -> str:
    src = match.group(0)
    if replacement and replacement[0].isupper():
        return replacement
    if src and src[0].isupper() and replacement:
        return replacement[0].upper() + replacement[1:]
    return replacement


_ABBREV_END_RE = re.compile(r"\b(?:Mr|Mrs|Ms|Dr|Prof|Jr|Sr|vs|etc|St|No|U\.S|U\.K)\.$", re.I)


def _ends_english_sentence(text: str) -> bool:
    """Return True if an English cue ends with genuine sentence-ending punctuation (. ! ?)."""
    t = (text or "").strip().rstrip("\"'”’)]")
    if not t:
        return True
    if t.endswith("...") or t.endswith("…"):
        return False
    if t[-1] in "!?":
        return True
    if t[-1] == "." and not _ABBREV_END_RE.search(t):
        return True
    return False


def proofread_english_rules(
    text: str,
    *,
    glossary: Optional[GlossaryData] = None,
    strip_trailing_punct: bool = False,
    is_sentence_start: bool = True,
) -> str:
    """Apply fast, context-safe English subtitle proofreading rules.

    When `is_sentence_start` is False (mid-sentence continuation from the previous cue),
    does NOT blindly force the first letter to uppercase.
    """
    if not text or not text.strip():
        return ""
    out = re.sub(r"\s+", " ", text.strip())
    for pattern, repl in BUILTIN_EN_PROOFREAD_PATTERNS:
        if r"\1" in repl:
            out = pattern.sub(repl, out)
        else:
            out = pattern.sub(lambda m, r=repl: _preserve_initial_case(m, r), out)

    # Clean punctuation spacing: no space before punct, single space after punct before word
    out = re.sub(r"\s+([,.;:!?])", r"\1", out)
    out = re.sub(r"([,;:!?])([A-Za-z])", r"\1 \2", out)

    # Only capitalize cue start when it genuinely begins a sentence; always capitalize after . ! ?
    if is_sentence_start:
        out = re.sub(r"^([\"'“‘(\[]*)([a-z])", lambda m: m.group(1) + m.group(2).upper(), out)
    out = re.sub(r"([.!?]\s+[\"'“‘(\[]*)([a-z])", lambda m: m.group(1) + m.group(2).upper(), out)

    if glossary:
        out = apply_glossary_english_text(
            out,
            glossary,
            strip_trailing_punct=strip_trailing_punct,
        )
    elif strip_trailing_punct:
        out = re.sub(r"(?<!\.\.)[,;]+$", "", out).strip()
        if out.endswith(".") and not out.endswith("...") and not _ABBREV_END_RE.search(out):
            out = out[:-1].strip()
    return out.strip()


def _build_proofread_system_prompt(
    field: Literal["spoken_text", "written_text", "english_text"],
    glossary: Optional[GlossaryData] = None,
    reference_script: Optional[str] = None,
) -> str:
    hints = ""
    if glossary and glossary.prompt_hints:
        if field == "english_text":
            en_hints = [h for h in glossary.prompt_hints if any(ch.isascii() and ch.isalpha() for ch in h)]
            if en_hints:
                hints = f"\nReference proper nouns / preferred spellings: {', '.join(en_hints[:35])}."
        else:
            hints = f"\n參考專有名詞（如有相關讀音請優先採用）：{'、'.join(glossary.prompt_hints[:35])}。"

    clean_script = (reference_script or "").strip()
    if len(clean_script) > 12000:
        clean_script = clean_script[:12000] + "\n...[truncated]"

    if field == "english_text":
        script_section = ""
        if clean_script:
            script_section = (
                "\n\nReference teleprompter script (FOR REFERENCE ONLY — respect ad-libs):\n"
                "- Use the script below as the authoritative spelling reference for proper nouns, company/brand names, people, tickers, and domain jargon (e.g., Anta, Xtep, Bain, Jaecoo, constant currency) whenever the ASR clearly misheard a term from the script.\n"
                "- CRITICAL AD-LIB RULE: The speaker frequently improvises or goes off-script. Keep what the speaker ACTUALLY said in the subtitle timeline. NEVER overwrite, replace, or delete ad-libbed words/sentences to force them to match the script.\n"
                f"<reference_script>\n{clean_script}\n</reference_script>"
            )
        return (
            "You are a professional English video subtitle proofreader fixing speech-to-text (ASR) transcription errors.\n"
            "Strict rules:\n"
            "1. Using surrounding context, fix obvious ASR homophones (e.g., their/there/they're, your/you're, its/it's, to/too/two, then/than, affect/effect, lose/loose, weather/whether), spelling mistakes, missing apostrophes, and brand/company/proper-noun errors.\n"
            "2. CONTINUOUS PARAGRAPH CAPITALIZATION: Treat the full subtitle array as ONE continuous spoken paragraph, NOT independent standalone sentences. Do NOT force-capitalize the first word of every timeline segment. ONLY capitalize the start of a cue when it genuinely begins a new sentence (the very first cue, or right after a completed sentence), or when the word is a proper noun, acronym, or 'I'. If a cue continues a sentence from the previous cue, keep its opening word lowercase (unless it is a proper noun, acronym, or 'I') and fix any erroneous mid-sentence capitalization.\n"
            "3. Keep the speaker's natural spoken English wording and concise subtitle length. Do NOT rewrite, summarize, or invent words.\n"
            "4. If a line is already accurate and natural, return it unchanged.\n"
            "5. Input is a JSON array of strings. Return STRICTLY a JSON array of strings of the EXACT same length and order (JSON only, no markdown fences or explanation)."
            f"{hints}"
            f"{script_section}"
        )

    style_rule = (
        "2. 嚴格保持「港式書面語（香港繁體中文）」風格，唔好改寫成口語。"
        if field == "written_text"
        else "2. 嚴格保持原本「香港廣東話口語（粵文）」風格（保留佢哋、喺、唔係、嘅、咗、啲、嘢、咁樣等粵文），切勿改寫成書面語！"
    )
    script_section_zh = ""
    if clean_script:
        script_section_zh = (
            "\n\n參考原稿／提詞器腳本（僅作拼字與專有名詞參考，必須保留講者臨時脫稿內容）：\n"
            "- 如語音辨識出現同音錯字、品牌名、公司名、人名或專業術語拼寫錯誤，請以原稿嘅正確寫法為準。\n"
            "- 重要脫稿保護：講者有時會臨時脫稿或改用口語表達，請尊重實際語音內容，切勿將脫稿句子強行改寫或替換成原稿文字。\n"
            f"<reference_script>\n{clean_script}\n</reference_script>"
        )

    return (
        "你係一位專業香港廣東話影片字幕校對員，專門檢查語音辨識（ASR）轉錄後嘅字幕（包括加速短片或快語速引起嘅粵語同音／近音誤辨），修正錯別字、語境唔通順嘅誤聽詞同中英夾雜拼寫錯誤。\n"
        "請先通讀成組字幕理解全片主題，再逐句捉出語音辨識聽錯嘅字詞。\n"
        "常見粵語同音／快語速誤辨例子：\n"
        "- 「廣東話節目／中英文節目」→「廣東話字幕／中英文字幕」（講緊剪片／上字幕主題時）\n"
        "- 「假體制」→「簡體字」、「出比啲網站」→「出面啲網站」、「下咗完」→「下載完」\n"
        "- 「八極／八吉／十六極 RAM」→「8GB／16GB RAM」、「capcut / cap cut」→「CapCut」\n"
        "- 「我措到」→「我燥到」、「跑得喐／跑得鬱」→「跑得郁」（粵語郁動用「郁」，切勿寫「鬱」）\n"
        "- 「約會員→約會完」、「附約→赴約」、「遊覽嘅Post→瀏覽嘅Post」、「證明自己嘅優料→證明自己有料」、「唔以為→誤以為」、「Thread上面→Threads上面」、「一系→一係」。\n"
        "嚴格規則：\n"
        "1. 根據全片主題同前後句語境，積極修正明顯嘅同音誤字、近音聽錯、語意唔通順嘅詞語、英文品牌／科技詞拼寫與大小寫（如 CapCut、Mac、RAM、8GB、iPhone、Threads、YouTube）。\n"
        f"{style_rule}\n"
        "3. 如果原句已經正確自然，請原封不動保留，切勿隨意重寫句式、縮減意思或無中生有。\n"
        "4. 使用香港繁體字及香港慣用語，保留中英夾雜（粵語「郁動」一律用「郁」，如「跑得郁」「唔郁」）。\n"
        "5. 輸入係 JSON 字串陣列，請嚴格回傳相同長度、相同順序嘅 JSON 字串陣列（只輸出 JSON，不要 Markdown 代碼塊或任何解釋）。"
        f"{hints}"
        f"{script_section_zh}"
    )


def proofread_cues(
    cues: Sequence[SubtitleCue],
    *,
    engine: Literal["rules", "local_llm"] = "rules",
    target_field: Literal["spoken_text", "written_text", "english_text", "both", "all"] = "spoken_text",
    llm_model: Optional[str] = None,
    glossary: Optional[GlossaryData] = None,
    reference_script: Optional[str] = None,
    strip_trailing_punct: bool = False,
    progress_cb: Optional[Callable[[float, str], None]] = None,
    warnings_out: Optional[list[str]] = None,
) -> tuple[list[SubtitleCue], list[dict]]:
    """Proofread subtitle cues (Cantonese spoken/written and/or English) and return `(updated_cues, changes_log)`."""
    if not cues:
        return [], []

    fields_to_check: list[Literal["spoken_text", "written_text", "english_text"]] = []
    if target_field in ("spoken_text", "both", "all"):
        if any((c.spoken_text or "").strip() for c in cues):
            fields_to_check.append("spoken_text")
    if target_field in ("written_text", "both", "all"):
        if any((c.written_text or "").strip() for c in cues):
            fields_to_check.append("written_text")
    if target_field in ("english_text", "all"):
        if any((c.english_text or "").strip() for c in cues):
            fields_to_check.append("english_text")

    if not fields_to_check:
        return list(cues), []

    working = [c.model_copy(deep=True) for c in cues]
    changes: list[dict] = []

    for f_idx, field in enumerate(fields_to_check):
        is_english = field == "english_text"
        is_written = field == "written_text"
        texts = [getattr(c, field) or "" for c in working]

        def _run_rules_for_field(
            src_texts: list[str],
            *,
            _is_en: bool = is_english,
            _is_wr: bool = is_written,
        ) -> list[str]:
            if _is_en:
                out_list: list[str] = []
                for idx, t in enumerate(src_texts):
                    if idx == 0:
                        sent_start = True
                    else:
                        prev_en = (src_texts[idx - 1] or "").strip()
                        prev_raw = (working[idx - 1].raw_text or "").strip()
                        # Only trust raw_text for sentence-boundary detection if it matches the English track
                        # (after Cantonese->English translation, raw_text is still Cantonese, not English).
                        use_raw = bool(prev_raw) and prev_raw.isascii() and (
                            not prev_en or prev_raw.rstrip(".!?,").lower() == prev_en.rstrip(".!?,").lower()
                        )
                        prev_ref = prev_raw if use_raw else prev_en
                        sent_start = _ends_english_sentence(prev_ref) or bool(
                            prev_raw and prev_raw[-1:] in "。！？"
                        )
                    out_list.append(
                        proofread_english_rules(
                            t,
                            glossary=glossary,
                            strip_trailing_punct=strip_trailing_punct,
                            is_sentence_start=sent_start,
                        )
                    )
                return out_list
            return [
                proofread_text_rules(
                    t,
                    is_written=_is_wr,
                    glossary=glossary,
                    strip_trailing_punct=strip_trailing_punct,
                )
                for t in src_texts
            ]

        if engine == "rules":
            if progress_cb:
                label = "英文拼寫與標點規則" if is_english else "香港粵語同音錯字規則"
                progress_cb(0.2 + 0.6 * (f_idx / len(fields_to_check)), f"正在進行{label}校對...")
            corrected = _run_rules_for_field(texts)
        else:
            baseline = _run_rules_for_field(texts)
            model_id = llm_model or DEFAULT_LLM_MODEL
            sys_prompt = _build_proofread_system_prompt(
                field=field,
                glossary=glossary,
                reference_script=reference_script,
            )
            has_ref = bool((reference_script or "").strip())
            lang_tag = "英文" if is_english else "粵語"
            ref_tag = "（對照參考原稿）" if has_ref else ""
            ref_note = "（已載入參考原稿）" if has_ref else ""
            span_start = 0.12 + 0.82 * (f_idx / len(fields_to_check))
            span_end = 0.12 + 0.82 * ((f_idx + 1) / len(fields_to_check))

            def _build_user_prompt(
                batch: list[str],
                prev_results: list[str],
                *,
                _is_en: bool = is_english,
            ) -> str:
                prev_ctx = ""
                if prev_results:
                    tail = prev_results[-2:]
                    if _is_en:
                        prev_ctx = f"Previous context lines (DO NOT include in output): {json.dumps(tail, ensure_ascii=False)}\n"
                    else:
                        prev_ctx = f"上文參考（請勿包含於輸出陣列）：{json.dumps(tail, ensure_ascii=False)}\n"
                user_content = json.dumps(batch, ensure_ascii=False)
                if _is_en:
                    return (
                        f"{prev_ctx}Proofread these {len(batch)} consecutive English subtitle lines as one continuous paragraph "
                        f"and output a JSON array of exact length {len(batch)}:\n{user_content}"
                    )
                return (
                    f"{prev_ctx}請校對以下 {len(batch)} 句連續字幕，修正明顯同音錯字並直接輸出長度為 {len(batch)} 的 JSON 陣列：\n{user_content}"
                )

            def _postprocess(
                batch: list[str],
                parsed: list[str],
                *,
                _is_en: bool = is_english,
                _is_wr: bool = is_written,
            ) -> list[str]:
                out: list[str] = []
                for orig, s in zip(batch, parsed, strict=True):
                    if not (orig or "").strip():
                        out.append("")
                        continue
                    if _is_en:
                        if glossary:
                            out.append(
                                apply_glossary_english_text(
                                    s,
                                    glossary,
                                    strip_trailing_punct=strip_trailing_punct,
                                )
                            )
                        else:
                            out.append(
                                proofread_english_rules(
                                    s,
                                    glossary=None,
                                    strip_trailing_punct=strip_trailing_punct,
                                    is_sentence_start=False,
                                )
                            )
                    else:
                        if glossary:
                            out.append(
                                apply_glossary_text(
                                    s,
                                    glossary,
                                    is_written=_is_wr,
                                    strip_trailing_punct=strip_trailing_punct,
                                )
                            )
                        else:
                            out.append(
                                proofread_text_rules(
                                    s,
                                    is_written=_is_wr,
                                    glossary=None,
                                    strip_trailing_punct=strip_trailing_punct,
                                )
                            )
                return out

            def _record_warning(msg: str) -> None:
                if warnings_out is not None and msg and msg not in warnings_out:
                    warnings_out.append(msg)

            corrected = run_batched_llm_json(
                baseline,
                model_id=model_id,
                system_prompt=sys_prompt,
                build_user_prompt=_build_user_prompt,
                batch_size=36,
                max_tokens_fn=lambda batch: max(256, sum(len(s) for s in batch) * 3 + 180),
                parse_fn=extract_json_string_list,
                fallback_fn=lambda batch: list(batch),
                postprocess_fn=_postprocess,
                progress_cb=progress_cb,
                load_message=f"載入本地 AI 校對模型：{model_id} {ref_note}...",
                batch_message_fn=lambda done, total, _lt=lang_tag, _rt=ref_tag: f"本地 AI {_lt}語境文字校對中{_rt} ({done}/{total})...",
                progress_range=(span_start, span_end),
                on_fallback=_record_warning,
            )

        for idx, (cue, old_txt, new_txt) in enumerate(zip(working, texts, corrected, strict=True)):
            if old_txt.strip() and new_txt and new_txt != old_txt:
                setattr(cue, field, new_txt)
                changes.append({
                    "index": idx + 1,
                    "cue_id": cue.id,
                    "field": field,
                    "before": old_txt,
                    "after": new_txt,
                })

    if progress_cb:
        progress_cb(1.0, f"文字校對完成（修正 {len(changes)} 處）")
    return working, changes
