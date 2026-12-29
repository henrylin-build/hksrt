"""Hong Kong Cantonese Spoken (粵文) <-> Hong Kong Written Traditional Chinese (港式書面語)
and Multilingual Direct Subtitle Translation converter.

Supports two 100% local engines:
1. `rules`: Instant Hong Kong Cantonese lexicon & pattern engine (zero model download).
2. `local_llm`: Local Apple Silicon MLX LLM (`mlx-lm`) for idiomatic context-aware translation.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Sequence
from typing import Literal, Optional

from .config import DEFAULT_LLM_MODEL
from .glossary import apply_glossary_english_text, apply_glossary_text, to_hk_traditional
from .lexicon.spoken_written import SPOKEN_TO_WRITTEN_PHRASES as SPOKEN_TO_WRITTEN_PHRASES
from .lexicon.spoken_written import (
    SPOKEN_TO_WRITTEN_PHRASES_SORTED,
    SPOKEN_TO_WRITTEN_SINGLE,
    WRITTEN_TO_SPOKEN_PHRASES_SORTED,
    WRITTEN_TO_SPOKEN_SINGLE,
)
from .lexicon.spoken_written import WRITTEN_TO_SPOKEN_PHRASES as WRITTEN_TO_SPOKEN_PHRASES
from .llm import extract_json_string_list, get_mlx_llm, run_batched_llm_json
from .models import GlossaryData, SubtitleCue

# Compatibility aliases for any callers importing legacy private helpers
_get_mlx_llm = get_mlx_llm
_extract_json_array = extract_json_string_list


def convert_text_rules(
    text: str,
    direction: Literal["spoken_to_written", "written_to_spoken"],
    glossary: Optional[GlossaryData] = None,
    strip_trailing_punct: bool = False,
) -> str:
    """Instant rule-based HK Cantonese Spoken <-> Written conversion."""
    if not text or not text.strip():
        return ""
    out = to_hk_traditional(text.strip())

    if direction == "spoken_to_written":
        # Normalize OpenCC 曬 back to Cantonese 晒 before matching spoken phrases
        for verb in ("花", "聽", "睇", "食", "飲", "講", "做", "買", "賣", "用", "冇", "清", "去", "走", "整", "執", "搞", "寫", "玩", "輸", "贏", "俾", "畀", "唔該", "多謝"):
            out = out.replace(f"{verb}曬", f"{verb}晒")
        # Strip colloquial HK sentence-final modal particles before replacing words
        out = re.sub(r"(㗎喇|㗎啦|嚟㗎|㗎嘛|啫嘛|囉喎|呀嘛|嘅啫|嘅囉|咋嘛|喇喎)$", "", out)
        for src, dst in SPOKEN_TO_WRITTEN_PHRASES_SORTED:
            if src in out:
                out = out.replace(src, dst)
        # Contextual 緊 (aspect marker after verb -> 正在...)
        out = re.sub(r"([做食飲睇講傾寫買行等聽玩學拍剪])緊", r"正在\1", out)
        # Strip single trailing colloquial modal particles
        out = re.sub(r"[㗎啫囉喎嘞喇啦吖嘛呀嘅咋]+([？?！!]?)$", r"\1", out)
        for src, dst in SPOKEN_TO_WRITTEN_SINGLE:
            if src in out:
                out = out.replace(src, dst)
        # Minor cleanup for double-converted tokens
        out = out.replace("正在正在", "正在").replace("沒有沒有", "沒有")
        if glossary:
            out = apply_glossary_text(out, glossary, is_written=True, strip_trailing_punct=strip_trailing_punct)
        elif strip_trailing_punct:
            out = to_hk_traditional(out.rstrip("。，？！：；,?!.;"))
    else:
        for src, dst in WRITTEN_TO_SPOKEN_PHRASES_SORTED:
            if src in out:
                out = out.replace(src, dst)
        for src, dst in WRITTEN_TO_SPOKEN_SINGLE:
            if src in out:
                out = out.replace(src, dst)
        if glossary:
            out = apply_glossary_text(out, glossary, is_written=False, strip_trailing_punct=strip_trailing_punct)
        elif strip_trailing_punct:
            out = to_hk_traditional(out.rstrip("。，？！：；,?!.;"))

    return out.strip()


# --- Local MLX LLM Converter ---

ConvertDirection = Literal[
    "spoken_to_written",
    "written_to_spoken",
    "to_english",
    "english_to_spoken",
    "english_to_written",
]


def _build_llm_system_prompt(
    direction: ConvertDirection,
    glossary: Optional[GlossaryData] = None,
) -> str:
    hints = ""
    if glossary and glossary.prompt_hints:
        if direction == "to_english":
            hints = f"\nKeep these proper nouns / brand names accurately: {', '.join(glossary.prompt_hints[:30])}."
        else:
            hints = f"\n必須準確保留以下專有名詞或慣用語：{'、'.join(glossary.prompt_hints[:30])}。"

    if direction == "to_english":
        return (
            "You are a professional Hong Kong Cantonese-to-English subtitle translator.\n"
            "Strict rules:\n"
            "1. Translate Hong Kong Cantonese / Traditional Chinese subtitles into natural, concise, idiomatic English subtitles.\n"
            "2. Preserve any existing English words, slang, numbers, and proper nouns naturally.\n"
            "3. Keep each subtitle line concise and readable for video captions. Do NOT add explanations or translator notes.\n"
            "4. Input is a JSON array of strings. Return STRICTLY a JSON array of strings of the EXACT same length and order (JSON only, no markdown fences)."
            f"{hints}"
        )

    if direction == "english_to_spoken":
        return (
            "你係一位資深香港字幕翻譯員，專門將英文字幕翻譯成自然地道嘅「香港廣東話口語（粵文）」字幕。\n"
            "嚴格規則：\n"
            "1. 使用自然日常香港廣東話口語粵文（如「佢哋、喺度、唔係、嘅、咗、緊、啲、嘢、點解、邊度、而家、睇、講、食、返工、屋企」），語氣流暢自然，避免翻譯腔。\n"
            "2. 使用香港繁體字，保留常見英文專有名詞或品牌名稱。\n"
            "3. 保持簡潔、適合影片字幕閱讀，唔好加入解釋或評論。\n"
            "4. 輸入係 JSON 陣列，請嚴格回傳相同長度、相同順序嘅 JSON 字串陣列（只輸出 JSON，不要 Markdown 代碼塊）。"
            f"{hints}"
        )

    if direction == "english_to_written":
        return (
            "你係一位資深香港字幕翻譯員，專門將英文字幕翻譯成自然流暢嘅「港式書面語（香港繁體中文）」字幕。\n"
            "嚴格規則：\n"
            "1. 使用地道香港繁體中文書面語，採用香港慣用詞彙（如「的士、巴士、雪櫃、冷氣、港鐵、質素、軟件、影片、網民」），絕不使用內地或台灣用語。\n"
            "2. 保留常見英文專有名詞、數字同品牌名稱。\n"
            "3. 保持簡潔、適合影片字幕閱讀，唔好加入解釋或評論。\n"
            "4. 輸入係 JSON 陣列，請嚴格回傳相同長度、相同順序嘅 JSON 字串陣列（只輸出 JSON，不要 Markdown 代碼塊）。"
            f"{hints}"
        )

    if direction == "spoken_to_written":
        return (
            "你係一位資深香港字幕編輯，專門將香港廣東話口語（粵文）字幕改寫成自然流暢嘅「港式書面語（香港繁體中文）」。\n"
            "嚴格規則：\n"
            "1. 使用地道香港繁體中文書面語，保留香港詞彙（如「的士、巴士、雪櫃、冷氣、港鐵、質素、軟件、影片、網民」），絕不使用內地或台灣用語。\n"
            "2. 保留原本嘅英文詞彙、數字同專有名詞。\n"
            "3. 保持簡潔、適合影片字幕閱讀，唔好加入解釋或評論。\n"
            "4. 輸入係 JSON 陣列，請嚴格回傳相同長度、相同順序嘅 JSON 字串陣列（只輸出 JSON，不要 Markdown 代碼塊）。"
            f"{hints}"
        )
    return (
        "你係一位資深香港字幕編輯，專門將中文書面語字幕改寫成地道自然嘅「香港廣東話口語（粵文）」。\n"
        "嚴格規則：\n"
        "1. 使用自然日常香港廣東話口語粵文（如「佢哋、喺度、唔係、嘅、咗、緊、啲、嘢、點解、邊度、而家、睇、講、食、返工、屋企」），避免生硬書面腔。\n"
        "2. 使用香港繁體字，保留原本嘅英文詞彙、數字同專有名詞。\n"
        "3. 保持簡潔、適合影片字幕閱讀，唔好加入解釋或評論。\n"
        "4. 輸入係 JSON 陣列，請嚴格回傳相同長度、相同順序嘅 JSON 字串陣列（只輸出 JSON，不要 Markdown 代碼塊）。"
        f"{hints}"
    )


def _looks_mostly_english(texts: Sequence[str]) -> bool:
    """Return True when the majority of alphabetic characters across lines are ASCII Latin letters."""
    ascii_letters = 0
    cjk_chars = 0
    for txt in texts:
        for ch in txt or "":
            if ch.isascii() and ch.isalpha():
                ascii_letters += 1
            elif "\u4e00" <= ch <= "\u9fff" or "\u3400" <= ch <= "\u4dbf":
                cjk_chars += 1
    return ascii_letters >= 12 and ascii_letters > cjk_chars * 2


def convert_cues(
    cues: Sequence[SubtitleCue],
    direction: ConvertDirection,
    engine: Literal["rules", "local_llm"] = "rules",
    *,
    llm_model: Optional[str] = None,
    glossary: Optional[GlossaryData] = None,
    strip_trailing_punct: bool = False,
    progress_cb: Optional[Callable[[float, str], None]] = None,
) -> list[SubtitleCue]:
    """Convert/translate subtitle cues between HK Spoken Cantonese, HK Written Chinese, and English."""
    if not cues:
        return []

    is_cross_language = direction in ("to_english", "english_to_spoken", "english_to_written")
    effective_engine = "local_llm" if is_cross_language else engine

    if direction == "spoken_to_written":
        source_texts = [c.spoken_text or c.written_text or c.english_text for c in cues]
        target_field = "written_text"
    elif direction == "written_to_spoken":
        source_texts = [c.written_text or c.spoken_text or c.english_text for c in cues]
        target_field = "spoken_text"
    elif direction == "to_english":
        source_texts = [c.spoken_text or c.written_text or c.english_text for c in cues]
        target_field = "english_text"
    elif direction == "english_to_spoken":
        source_texts = [c.english_text or c.written_text or c.spoken_text for c in cues]
        target_field = "spoken_text"
    else:  # english_to_written
        source_texts = [c.english_text or c.spoken_text or c.written_text for c in cues]
        target_field = "written_text"

    is_target_english = target_field == "english_text"
    is_target_written = target_field == "written_text"

    if effective_engine == "rules":
        if progress_cb:
            progress_cb(0.2, "使用香港粵文詞彙規則轉換中...")
        converted = [
            convert_text_rules(
                txt,
                direction="spoken_to_written" if is_target_written else "written_to_spoken",
                glossary=glossary,
                strip_trailing_punct=strip_trailing_punct,
            )
            for txt in source_texts
        ]
        if progress_cb:
            progress_cb(1.0, "風格轉換完成")
    else:
        model_id = llm_model or DEFAULT_LLM_MODEL
        action_label = (
            "翻譯成英文字幕"
            if direction == "to_english"
            else "翻譯成廣東話口語"
            if direction == "english_to_spoken"
            else "翻譯成港式書面語"
            if direction == "english_to_written"
            else "轉換字幕"
        )
        sys_prompt = _build_llm_system_prompt(direction, glossary)

        def _build_user_prompt(batch: list[str], _prev: list[str]) -> str:
            user_content = json.dumps(batch, ensure_ascii=False)
            if is_target_english:
                return f"Translate these {len(batch)} subtitle lines into natural English subtitles and output ONLY a JSON array of length {len(batch)}:\n{user_content}"
            return f"請處理以下 {len(batch)} 句字幕，直接輸出長度為 {len(batch)} 的 JSON 陣列：\n{user_content}"

        def _fallback(batch: list[str]) -> list[str]:
            if is_cross_language:
                return list(batch)
            return [
                convert_text_rules(
                    s,
                    direction="spoken_to_written" if is_target_written else "written_to_spoken",
                    glossary=glossary,
                    strip_trailing_punct=strip_trailing_punct,
                )
                for s in batch
            ]

        def _postprocess(_batch: list[str], parsed: list[str]) -> list[str]:
            if is_target_english:
                return [
                    apply_glossary_english_text(s, glossary, strip_trailing_punct=strip_trailing_punct)
                    if glossary
                    else s.strip()
                    for s in parsed
                ]
            return [
                apply_glossary_text(
                    s,
                    glossary,
                    is_written=is_target_written,
                    strip_trailing_punct=strip_trailing_punct,
                )
                if glossary
                else to_hk_traditional(s)
                for s in parsed
            ]

        converted = run_batched_llm_json(
            source_texts,
            model_id=model_id,
            system_prompt=sys_prompt,
            build_user_prompt=_build_user_prompt,
            batch_size=12,
            max_tokens_fn=lambda batch: max(320, sum(len(s) for s in batch) * 4 + 200),
            parse_fn=extract_json_string_list,
            fallback_fn=_fallback,
            postprocess_fn=_postprocess,
            progress_cb=progress_cb,
            load_message=f"載入本地 AI 模型：{model_id} ...",
            batch_message_fn=lambda done, total: f"本地 AI 正在{action_label} ({done}/{total})...",
            progress_range=(0.10, 0.95),
            done_message=f"本地 AI {action_label}完成",
        )

    updated: list[SubtitleCue] = []
    preserve_english = direction in ("english_to_spoken", "english_to_written")
    for cue, src_txt, new_txt in zip(cues, source_texts, converted, strict=True):
        updates: dict[str, str] = {target_field: new_txt}
        if preserve_english and not (cue.english_text or "").strip() and (src_txt or "").strip():
            updates["english_text"] = src_txt.strip()
        updated.append(cue.model_copy(update=updates))
    return updated


# --- Direct Multi-Language Subtitle Translation (指定語言對譯) ---

TRANSLATION_LANGUAGE_SPECS: dict[str, dict[str, str]] = {
    "zh-Hant": {
        "label": "純中文書面語（港台通用・無中英夾雜）",
        "short": "純中文書面語",
        "instruction": (
            "pure Standard Traditional Chinese written subtitles understandable by both Hong Kong and Taiwan audiences "
            "(純粹標準繁體中文書面語，港台通用，徹底去除廣東話口語並將所有英文詞彙自動翻譯成中文，嚴禁中英夾雜)"
        ),
        "dest_field": "translated_text",
    },
    "en": {
        "label": "英文 (English)",
        "short": "英文",
        "instruction": "natural, concise, idiomatic English subtitles",
        "dest_field": "english_text",
    },
    "yue": {
        "label": "香港廣東話口語",
        "short": "粵語",
        "instruction": "natural Hong Kong Cantonese spoken subtitles (香港廣東話口語粵文，香港繁體字)",
        "dest_field": "spoken_text",
    },
    "zh-HK": {
        "label": "港式書面語",
        "short": "港式書面",
        "instruction": "natural Hong Kong Traditional Chinese written subtitles (港式書面語，使用香港慣用詞彙與香港繁體字)",
        "dest_field": "written_text",
    },
    "zh-TW": {
        "label": "繁體中文（台灣）",
        "short": "台灣繁體",
        "instruction": "natural Taiwanese Traditional Chinese subtitles (台灣繁體中文，自然流暢)",
        "dest_field": "translated_text",
    },
    "zh-CN": {
        "label": "簡體中文",
        "short": "簡體中文",
        "instruction": "natural Simplified Chinese (Mandarin) subtitles (自然流暢嘅簡體中文字幕)",
        "dest_field": "translated_text",
    },
    "ja": {
        "label": "日文 (日本語)",
        "short": "日文",
        "instruction": "natural, concise Japanese (日本語) video subtitles",
        "dest_field": "translated_text",
    },
    "ko": {
        "label": "韓文 (한국어)",
        "short": "韓文",
        "instruction": "natural, concise Korean (한국어) video subtitles",
        "dest_field": "translated_text",
    },
    "es": {
        "label": "西班牙文 (Español)",
        "short": "西班牙文",
        "instruction": "natural, concise Spanish (Español) video subtitles",
        "dest_field": "translated_text",
    },
    "fr": {
        "label": "法文 (Français)",
        "short": "法文",
        "instruction": "natural, concise French (Français) video subtitles",
        "dest_field": "translated_text",
    },
    "de": {
        "label": "德文 (Deutsch)",
        "short": "德文",
        "instruction": "natural, concise German (Deutsch) video subtitles",
        "dest_field": "translated_text",
    },
    "pt": {
        "label": "葡萄牙文 (Português)",
        "short": "葡文",
        "instruction": "natural, concise Portuguese (Português) video subtitles",
        "dest_field": "translated_text",
    },
    "th": {
        "label": "泰文 (ภาษาไทย)",
        "short": "泰文",
        "instruction": "natural, concise Thai (ภาษาไทย) video subtitles",
        "dest_field": "translated_text",
    },
    "vi": {
        "label": "越南文 (Tiếng Việt)",
        "short": "越南文",
        "instruction": "natural, concise Vietnamese (Tiếng Việt) video subtitles",
        "dest_field": "translated_text",
    },
    "id": {
        "label": "印尼文 (Bahasa Indonesia)",
        "short": "印尼文",
        "instruction": "natural, concise Indonesian (Bahasa Indonesia) video subtitles",
        "dest_field": "translated_text",
    },
    "ms": {
        "label": "馬來文 (Bahasa Melayu)",
        "short": "馬來文",
        "instruction": "natural, concise Malay (Bahasa Melayu) video subtitles",
        "dest_field": "translated_text",
    },
}


def resolve_translation_target(target_language: str) -> tuple[str, str, str]:
    """Return `(short_label, prompt_instruction, dest_field)` for a preset code or custom language name."""
    raw = (target_language or "").strip()
    if raw in TRANSLATION_LANGUAGE_SPECS:
        spec = TRANSLATION_LANGUAGE_SPECS[raw]
        return spec["short"], spec["instruction"], spec["dest_field"]
    low = raw.lower()
    for code, spec in TRANSLATION_LANGUAGE_SPECS.items():
        if low == code.lower() or low == spec["label"].lower() or low == spec["short"].lower():
            return spec["short"], spec["instruction"], spec["dest_field"]
    return raw, f"natural, concise {raw} video subtitles", "translated_text"


def _build_pure_written_system_prompt(glossary: Optional[GlossaryData] = None) -> str:
    """Dedicated system prompt for pure HK/TW universal Standard Traditional Chinese with ZERO English code-mixing."""
    hints = ""
    if glossary and glossary.prompt_hints:
        cjk_hints = [h for h in glossary.prompt_hints[:30] if any(ord(ch) >= 128 for ch in h)]
        if cjk_hints:
            hints = f"\n專有名詞請準確使用以下中文寫法：{'、'.join(cjk_hints)}。"
    return (
        "你是一位專業的華文影視字幕翻譯與潤飾編輯，專門將廣東話口語、中英夾雜或英文對白，"
        "改寫並翻譯成「完全純粹、港台通用的標準繁體中文書面語」字幕。\n"
        "嚴格規則：\n"
        "1. 必須使用香港與台灣觀眾都能自然看懂的標準繁體中文書面語，徹底去除所有廣東話口語字詞與語氣助詞"
        "（絕不可出現「係、嘅、喺、咗、緊、啲、嘢、唔、冇、點解、邊度、佢哋、咁、㗎、啦、喎、囉、咩、呢、呀、嘛、晒、返、嚟」等粵語口語字），亦不可使用簡體字。\n"
        "2. 嚴禁任何中英夾雜：凡句子中出現任何英文單字、動詞、名詞或短語，必須自動翻譯成自然通順的繁體中文"
        "（例如：keep住→保留／維持、check下→檢查一下、share→分享、post→貼文、video→影片、follow→追蹤、feedback→意見回饋、"
        "update→更新、focus→專注、OK→沒問題、budget→預算），只保留阿拉伯數字與必要數字單位（如 0.3秒、50%）。\n"
        "3. 將整批字幕視為連續語境整體理解，確保主語、專業名詞（如醫學、財經、科技詞彙）與句意連貫自然，每句保持簡潔並嚴格與原時間軸一一對應。\n"
        "4. 輸入為 JSON 字串陣列，請嚴格回傳完全相同長度與順序的 JSON 字串陣列（只輸出 JSON，不要任何解釋或 Markdown 代碼塊）。"
        f"{hints}"
    )


def _build_direct_translate_system_prompt(
    target_instruction: str,
    glossary: Optional[GlossaryData] = None,
) -> str:
    hints = ""
    if glossary and glossary.prompt_hints:
        hints = f"\nPreserve these proper nouns, brand names, or terms accurately: {', '.join(glossary.prompt_hints[:30])}."

    return (
        f"You are a professional video subtitle translator. Translate the given consecutive subtitle lines into {target_instruction}.\n"
        "Strict rules:\n"
        "1. Read all lines in the batch as ONE continuous spoken transcript so context, pronouns, and terminology stay coherent across lines.\n"
        "2. Keep each translated subtitle concise, natural, and readable for on-screen video captions while aligning strictly 1-to-1 with each input cue's timing.\n"
        "3. Preserve brand names, tickers, numbers, and proper nouns accurately. Do NOT add explanations, translator notes, or extra commentary.\n"
        "4. Input is a JSON array of strings. Return STRICTLY a JSON array of strings of the EXACT same length and order (JSON only, no markdown fences)."
        f"{hints}"
    )


def _pick_source_text_for_translation(
    cue: SubtitleCue,
    source_field: str,
    source_language: str = "yue",
) -> str:
    if source_field == "spoken_text":
        return cue.spoken_text or cue.written_text or cue.english_text or cue.translated_text
    if source_field == "written_text":
        return cue.written_text or cue.spoken_text or cue.english_text or cue.translated_text
    if source_field == "english_text":
        return cue.english_text or cue.spoken_text or cue.written_text or cue.translated_text
    if source_field == "translated_text":
        return cue.translated_text or cue.spoken_text or cue.written_text or cue.english_text
    if source_language == "en":
        return cue.english_text or cue.spoken_text or cue.written_text
    return cue.spoken_text or cue.written_text or cue.english_text


def translate_cues_to_language(
    cues: Sequence[SubtitleCue],
    target_language: str,
    *,
    source_field: str = "auto",
    source_language: str = "yue",
    llm_model: Optional[str] = None,
    glossary: Optional[GlossaryData] = None,
    strip_trailing_punct: bool = False,
    progress_cb: Optional[Callable[[float, str], None]] = None,
) -> tuple[list[SubtitleCue], str, str]:
    """Translate existing subtitle cues directly into any target language via local MLX LLM.

    Returns `(updated_cues, short_language_label, dest_field)`.
    """
    short_label, instruction, dest_field = resolve_translation_target(target_language)
    if not cues:
        return [], short_label, dest_field

    source_texts = [
        _pick_source_text_for_translation(c, source_field, source_language=source_language)
        for c in cues
    ]
    source_is_english = _looks_mostly_english(source_texts)

    # Delegate native HK Cantonese <-> English directions to the specialized prompts in convert_cues
    # (only when source_field aligns with convert_cues's source resolution)
    if dest_field == "english_text" and source_field in ("auto", "spoken_text"):
        converted = convert_cues(
            cues,
            direction="to_english",
            engine="local_llm",
            llm_model=llm_model,
            glossary=glossary,
            strip_trailing_punct=strip_trailing_punct,
            progress_cb=progress_cb,
        )
        return converted, short_label, dest_field

    if dest_field == "spoken_text" and (
        source_field == "english_text"
        or (source_field == "auto" and (source_language == "en" or source_is_english))
    ):
        converted = convert_cues(
            cues,
            direction="english_to_spoken",
            engine="local_llm",
            llm_model=llm_model,
            glossary=glossary,
            strip_trailing_punct=strip_trailing_punct,
            progress_cb=progress_cb,
        )
        return converted, short_label, dest_field

    if dest_field == "written_text" and (
        source_field == "english_text"
        or (source_field == "auto" and (source_language == "en" or source_is_english))
    ):
        converted = convert_cues(
            cues,
            direction="english_to_written",
            engine="local_llm",
            llm_model=llm_model,
            glossary=glossary,
            strip_trailing_punct=strip_trailing_punct,
            progress_cb=progress_cb,
        )
        return converted, short_label, dest_field

    # Never overwrite the exact source field in-place when translating into the same track
    if dest_field == source_field and dest_field != "translated_text":
        dest_field = "translated_text"

    is_pure_written = (target_language or "").strip().lower() in ("zh-hant", "純中文書面語", "純繁體書面語")
    model_id = llm_model or DEFAULT_LLM_MODEL
    sys_prompt = (
        _build_pure_written_system_prompt(glossary=glossary)
        if is_pure_written
        else _build_direct_translate_system_prompt(instruction, glossary=glossary)
    )

    def _build_user_prompt(batch: list[str], prev_translated: list[str]) -> str:
        prev_ctx = ""
        if prev_translated:
            if is_pure_written:
                prev_ctx = (
                    "上文參考（請勿包含於輸出陣列）："
                    f"{json.dumps(prev_translated[-2:], ensure_ascii=False)}\n"
                )
            else:
                prev_ctx = (
                    "Previous translated context lines (DO NOT include in output): "
                    f"{json.dumps(prev_translated[-2:], ensure_ascii=False)}\n"
                )
        user_content = json.dumps(batch, ensure_ascii=False)
        if is_pure_written:
            return (
                f"{prev_ctx}請將以下 {len(batch)} 句連續字幕改寫／翻譯為「純繁體中文書面語（港台通用、禁止任何英文單字夾雜）」，"
                f"並嚴格輸出長度為 {len(batch)} 的 JSON 字串陣列：\n{user_content}"
            )
        return (
            f"{prev_ctx}Translate these {len(batch)} consecutive subtitle lines into {short_label} "
            f"and output ONLY a JSON array of exact length {len(batch)}:\n{user_content}"
        )

    def _postprocess(_batch: list[str], parsed: list[str]) -> list[str]:
        if dest_field == "english_text":
            return [
                apply_glossary_english_text(s, glossary, strip_trailing_punct=strip_trailing_punct)
                if glossary
                else s.strip()
                for s in parsed
            ]
        if is_pure_written:
            out_lines: list[str] = []
            for s in parsed:
                cleaned = to_hk_traditional(s.strip()).replace("説", "說")
                if strip_trailing_punct:
                    cleaned = re.sub(r"[，,。、；;]+$", "", cleaned).strip()
                out_lines.append(cleaned)
            return out_lines
        if dest_field in ("spoken_text", "written_text"):
            return [
                apply_glossary_text(
                    s,
                    glossary,
                    is_written=(dest_field == "written_text"),
                    strip_trailing_punct=strip_trailing_punct,
                )
                if glossary
                else to_hk_traditional(s)
                for s in parsed
            ]
        return [s.strip() for s in parsed]

    def _fallback(batch: list[str]) -> list[str]:
        if is_pure_written:
            return [
                convert_text_rules(
                    s,
                    direction="spoken_to_written",
                    glossary=glossary,
                    strip_trailing_punct=strip_trailing_punct,
                )
                for s in batch
            ]
        return list(batch)

    translated = run_batched_llm_json(
        source_texts,
        model_id=model_id,
        system_prompt=sys_prompt,
        build_user_prompt=_build_user_prompt,
        batch_size=16,
        max_tokens_fn=lambda batch: max(360, sum(len(s) for s in batch) * 5 + 220),
        parse_fn=extract_json_string_list,
        fallback_fn=_fallback,
        postprocess_fn=_postprocess,
        progress_cb=progress_cb,
        load_message=f"載入本地 AI 翻譯模型：{model_id} ...",
        batch_message_fn=lambda done, total: f"本地 AI 正在生成「{short_label}」 ({done}/{total})...",
        progress_range=(0.10, 0.95),
        done_message=f"生成「{short_label}」完成！",
    )

    updated: list[SubtitleCue] = []
    preserve_en_to_field = dest_field in ("spoken_text", "written_text") and source_is_english
    for cue, src_txt, new_txt in zip(cues, source_texts, translated, strict=True):
        updates: dict[str, str] = {dest_field: new_txt}
        if preserve_en_to_field and not (cue.english_text or "").strip() and (src_txt or "").strip():
            updates["english_text"] = src_txt.strip()
        updated.append(cue.model_copy(update=updates))
    return updated, short_label, dest_field
