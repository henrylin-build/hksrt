"""AI & rule-based variety-show animated callout ("綜藝花字") generator.

Analyzes the full subtitle arc to select 3-6 high-impact moments (hooks, twists,
punchlines, numbers, key takeaways) and generates ready-to-edit `TextOverlay` items
with double-layered TV-variety strokes, playful tilt angles, safe positioning,
and entrance animations (`pop`, `slam`, `slide`).
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from collections.abc import Callable, Sequence
from typing import Any, Literal, Optional

from .config import DEFAULT_LLM_MODEL
from .highlighter import _HK_IMPACT_WORDS, _NUM_METRIC_RE, _pick_cue_text
from .llm import (
    _clear_mlx_memory_cache,
    _generate_text,
    apply_chat_template_safe,
    get_mlx_llm,
    strip_thinking_tags,
)
from .model_downloader import ModelDownloadCancelledError, ModelDownloadPausedError
from .models import MAX_TEXT_OVERLAYS, MediaInfo, SubtitleCue, TextOverlay

logger = logging.getLogger(__name__)

VarietyMood = Literal["burst", "punchline", "info", "warn"]
VarietyAnim = Literal["pop", "slam", "slide"]

AI_VARIETY_ID_PREFIX = "ov_ai_"

# Crafted high-contrast HK/TW/JP TV variety-show sticker palettes
VARIETY_MOOD_STYLES: dict[VarietyMood, dict[str, Any]] = {
    "burst": {
        "text_color": "#FFE135",
        "stroke_color": "#D91E36",
        "stroke_width": 6,
        "outer_stroke_color": "#FFFFFF",
        "outer_stroke_width": 6,
        "bg_enabled": False,
        "bg_color": "#000000",
        "bg_opacity": 0.0,
        "shadow_enabled": True,
        "shadow_opacity": 0.78,
        "shadow_blur": 8,
        "animation": "slam",
        "font_size_landscape": 74,
        "font_size_portrait": 60,
    },
    "punchline": {
        "text_color": "#FFFFFF",
        "stroke_color": "#1D4ED8",
        "stroke_width": 6,
        "outer_stroke_color": "#38BDF8",
        "outer_stroke_width": 5,
        "bg_enabled": False,
        "bg_color": "#000000",
        "bg_opacity": 0.0,
        "shadow_enabled": True,
        "shadow_opacity": 0.75,
        "shadow_blur": 7,
        "animation": "pop",
        "font_size_landscape": 70,
        "font_size_portrait": 56,
    },
    "info": {
        "text_color": "#FFFFFF",
        "stroke_color": "#0F172A",
        "stroke_width": 4,
        "outer_stroke_color": "#FACC15",
        "outer_stroke_width": 4,
        "bg_enabled": True,
        "bg_color": "#0F172A",
        "bg_opacity": 0.84,
        "shadow_enabled": True,
        "shadow_opacity": 0.72,
        "shadow_blur": 7,
        "animation": "slide",
        "font_size_landscape": 62,
        "font_size_portrait": 52,
    },
    "warn": {
        "text_color": "#FFFFFF",
        "stroke_color": "#991B1B",
        "stroke_width": 6,
        "outer_stroke_color": "#FACC15",
        "outer_stroke_width": 5,
        "bg_enabled": False,
        "bg_color": "#000000",
        "bg_opacity": 0.0,
        "shadow_enabled": True,
        "shadow_opacity": 0.78,
        "shadow_blur": 8,
        "animation": "slam",
        "font_size_landscape": 72,
        "font_size_portrait": 58,
    },
}

_PORTRAIT_POSITIONS: tuple[tuple[float, float], ...] = (
    (0.50, 0.19),
    (0.42, 0.25),
    (0.58, 0.21),
    (0.46, 0.27),
    (0.54, 0.18),
    (0.50, 0.24),
)

_LANDSCAPE_POSITIONS: tuple[tuple[float, float], ...] = (
    (0.50, 0.17),
    (0.28, 0.23),
    (0.72, 0.21),
    (0.32, 0.18),
    (0.68, 0.25),
    (0.50, 0.22),
)

_ROTATION_PATTERN: tuple[float, ...] = (-4.5, 4.0, -3.5, 5.0, -4.0, 3.5)

_WARN_HINTS = ("頂唔順", "月費", "收費", "浮水印", "限分鐘", "小心", "錯誤", "伏", "唔好", "爆", "慘", "崩", "大跌", "fail", "never", "warning", "mistake")
_PUNCHLINE_HINTS = ("笑", "搞笑", "點解", "原來", "竟然", "真係", "即刻", "照", "跑得郁", "唔使", "其實", "literally", "actually", "crazy")
_JSON_ARRAY_RE = re.compile(r"\[.*\]", flags=re.DOTALL)


def _is_portrait(media_info: Optional[MediaInfo]) -> bool:
    if not media_info:
        return False
    return media_info.width > 0 and media_info.height > 0 and media_info.height > media_info.width


def _recommended_callout_count(num_cues: int, max_callouts: int) -> int:
    if num_cues <= 3:
        return min(max_callouts, max(1, num_cues))
    if num_cues <= 8:
        return min(max_callouts, 3)
    if num_cues <= 18:
        return min(max_callouts, 4)
    if num_cues <= 32:
        return min(max_callouts, 5)
    return min(max_callouts, 6)


def _visual_width(text: str) -> float:
    return sum(0.55 if ord(ch) < 128 else 1.0 for ch in text)


def _condense_callout_text(raw: str, *, is_english: bool) -> str:
    clean = re.sub(r"\s+", " ", (raw or "").strip()).strip("\"'「」『』()[]")
    if not clean:
        return ""
    if is_english:
        words = clean.split(" ")
        if len(words) > 5:
            clean = " ".join(words[:5])
        return clean[:28].strip()
    # Keep Hong Kong variety callouts punchy & legible without chopping ASCII words mid-token
    if _visual_width(clean) > 10.5:
        clean = re.sub(r"^(?:其實|原來|即係|然後|之後|因為|所以|你而家睇到嘅|我哋|連我呢部)", "", clean).strip()
    if _visual_width(clean) > 10.5:
        tokens = re.findall(r"[A-Za-z0-9]+(?:[.'/-][A-Za-z0-9]+)*|\s+|.", clean)
        acc: list[str] = []
        width = 0.0
        for tok in tokens:
            w = _visual_width(tok)
            if acc and width + w > 10.5:
                break
            acc.append(tok)
            width += w
        clean = "".join(acc).rstrip("，,、 ")
    return clean


def _infer_mood(text: str) -> VarietyMood:
    low = text.lower()
    if any(k in low for k in _WARN_HINTS):
        return "warn"
    if _NUM_METRIC_RE.search(text) or "免費" in text or "100%" in low or "百分之一百" in text:
        return "burst"
    if any(k in low for k in _PUNCHLINE_HINTS) or "!" in text or "！" in text or "?" in text or "？" in text:
        return "punchline"
    return "info"


def _score_cue_for_variety(idx: int, total: int, text: str, highlights: Sequence[str]) -> float:
    score = 0.0
    if not text:
        return -1.0
    if idx == 0:
        score += 2.2  # Opening hook
    if idx == total - 1 and total >= 4:
        score += 1.4  # Closing CTA / payoff
    if _NUM_METRIC_RE.search(text):
        score += 2.6
    if highlights:
        score += 1.8
    if any(w in text for w in _HK_IMPACT_WORDS):
        score += 2.0
    if any(w in text.lower() for w in _WARN_HINTS):
        score += 1.8
    if any(ch in text for ch in ("!", "！", "?", "？")):
        score += 1.2
    if 4 <= len(text) <= 14:
        score += 0.8
    return score


def _select_rules_callouts(
    cues: Sequence[SubtitleCue],
    texts: Sequence[str],
    *,
    target_count: int,
    is_english: bool,
) -> list[dict[str, Any]]:
    total = len(cues)
    if total == 0:
        return []
    scored = [
        (_score_cue_for_variety(i, total, texts[i], cues[i].highlights), i)
        for i in range(total)
        if texts[i]
    ]
    scored.sort(key=lambda pair: pair[0], reverse=True)

    # Enforce minimum spacing between chosen cues so stickers breathe nicely across the timeline
    min_gap_cues = max(1, total // max(1, target_count + 1))
    min_gap_sec = 2.0
    picked: list[int] = []
    for _sc, idx in scored:
        if len(picked) >= target_count:
            break
        if any(
            abs(idx - p) < min_gap_cues or abs(cues[idx].start - cues[p].start) < min_gap_sec
            for p in picked
        ):
            continue
        picked.append(idx)

    # Relax spacing if clip is very short and we still need at least 2 callouts
    if len(picked) < min(target_count, total):
        for _sc, idx in scored:
            if len(picked) >= target_count:
                break
            if idx not in picked and all(abs(cues[idx].start - cues[p].start) >= 1.2 for p in picked):
                picked.append(idx)

    picked.sort()
    items: list[dict[str, Any]] = []
    for idx in picked:
        txt = _condense_callout_text(texts[idx], is_english=is_english)
        if not txt:
            continue
        mood = _infer_mood(texts[idx])
        anim = VARIETY_MOOD_STYLES[mood]["animation"]
        items.append({
            "cue_index": idx + 1,
            "text": txt,
            "mood": mood,
            "animation": anim,
        })
    return items


def _build_variety_system_prompt(is_english: bool, target_count: int) -> str:
    if is_english:
        return (
            "You are a top YouTube/Reels/variety-show motion graphics editor.\n"
            f"Read the entire numbered subtitle script and select {target_count} highest-impact moments "
            "(opening hook, surprising numbers, funny/relatable punchlines, key takeaways, closing CTA) "
            "to place bold animated on-screen variety callout stickers.\n"
            "Strict rules:\n"
            f"1. Pick {min(3, target_count)} to {target_count} well-spaced moments across the video (do NOT cluster adjacent cues).\n"
            "2. Each callout `text` MUST be ultra-punchy (2-4 words, max 24 chars) summarizing or amplifying that exact cue.\n"
            "3. Choose `mood` from: \"burst\" (shock/numbers/wow), \"punchline\" (funny/relatable/twist), \"info\" (key tip/takeaway), \"warn\" (pain point/warning).\n"
            "4. Choose `animation` from: \"slam\" (heavy impact), \"pop\" (bouncy variety pop), \"slide\" (clean slide-in).\n"
            "5. Return STRICTLY a JSON array of objects with keys `cue_index` (1-based integer), `text`, `mood`, `animation`. JSON only, no markdown fences."
        )
    return (
        "你係一位專業香港綜藝節目及爆款短片（Reels / Shorts / YouTube）後期花字導演。\n"
        f"請先通讀成條片所有帶編號嘅字幕，挑選全片最吸睛、最有節奏感嘅 {min(3, target_count)} 至 {target_count} 個高光位"
        "（例如開場痛點 Hook、震撼數字、反轉爆點、幽默吐槽、核心賣點或結尾金句），為每個高光位設計一個搶眼「綜藝動態花字」。\n"
        "嚴格規則：\n"
        "1. 揀出嚟嘅高光位要均勻分佈喺整條片（唔好連續兩句擠埋一齊）。\n"
        "2. 每個花字 `text` 必須嚴格貼合佢對應嗰一個 `cue_index` 嘅實際字幕內容（切勿張冠李戴去其他句子，亦切勿照抄示範例子）；字數 3 至 9 個字最靚，使用香港地道繁體中文／中英夾雜，可加「！」「？！」增強綜藝感。\n"
        "3. `mood` 只可揀以下 4 種之一：\n"
        "   - \"burst\"：爆點／震撼數字／核心賣點（黃字紅邊白外框）\n"
        "   - \"punchline\"：吐槽／幽默／反轉（白字藍邊青外框）\n"
        "   - \"info\"：乾貨重點／金句總結（深色醒目膠囊金邊）\n"
        "   - \"warn\"：痛點／避伏／警告（白字深紅邊黃外框）\n"
        "4. `animation` 只可揀：\"slam\"（重擊砸落）、\"pop\"（彈性彈跳）、\"slide\"（急煞滑入）。\n"
        "5. 只輸出嚴格 JSON 陣列（唔好加 Markdown 代碼塊或解釋），格式範例（切勿照抄內容）："
        "[{\"cue_index\": 2, \"text\": \"竟然平一半！\", \"mood\": \"burst\", \"animation\": \"slam\"}]。"
    )


def _parse_variety_llm_json(
    raw: str,
    max_cue_index: int,
    max_items: int,
    *,
    valid_cue_indices: Optional[set[int]] = None,
) -> Optional[list[dict[str, Any]]]:
    cleaned = strip_thinking_tags(raw)
    if not cleaned:
        return None
    parsed: Any = None
    try:
        parsed = json.loads(cleaned)
    except Exception:
        m = _JSON_ARRAY_RE.search(cleaned)
        if m:
            try:
                parsed = json.loads(m.group(0))
            except Exception:
                parsed = None
    if not isinstance(parsed, list):
        return None

    valid_moods = {"burst", "punchline", "info", "warn"}
    valid_anims = {"pop", "slam", "slide"}
    out: list[dict[str, Any]] = []
    seen_cues: set[int] = set()
    for item in parsed:
        if not isinstance(item, dict):
            continue
        try:
            c_idx = int(item.get("cue_index"))
        except Exception:
            continue
        if c_idx < 1 or c_idx > max_cue_index or c_idx in seen_cues:
            continue
        if valid_cue_indices is not None and c_idx not in valid_cue_indices:
            continue
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        mood = str(item.get("mood") or "burst").strip().lower()
        if mood not in valid_moods:
            mood = _infer_mood(text)
        anim = str(item.get("animation") or VARIETY_MOOD_STYLES[mood]["animation"]).strip().lower()
        if anim not in valid_anims:
            anim = VARIETY_MOOD_STYLES[mood]["animation"]
        seen_cues.add(c_idx)
        out.append({
            "cue_index": c_idx,
            "text": text,
            "mood": mood,
            "animation": anim,
        })
        if len(out) >= max_items:
            break
    out.sort(key=lambda x: x["cue_index"])
    return out or None


def _materialize_variety_overlays(
    items: Sequence[dict[str, Any]],
    cues: Sequence[SubtitleCue],
    *,
    media_info: Optional[MediaInfo] = None,
    is_english: bool = False,
) -> list[TextOverlay]:
    portrait = _is_portrait(media_info)
    positions = _PORTRAIT_POSITIONS if portrait else _LANDSCAPE_POSITIONS
    max_dur = max((media_info.duration if media_info else 0.0), max((c.end for c in cues), default=0.0), 1.0)

    overlays: list[TextOverlay] = []
    for i, item in enumerate(items):
        c_idx = int(item["cue_index"]) - 1
        if c_idx < 0 or c_idx >= len(cues):
            continue
        cue = cues[c_idx]
        mood: VarietyMood = item.get("mood", "burst")
        style = VARIETY_MOOD_STYLES.get(mood, VARIETY_MOOD_STYLES["burst"])
        anim: VarietyAnim = item.get("animation", style["animation"])
        text = _condense_callout_text(str(item.get("text") or ""), is_english=is_english)
        if not text:
            continue

        start_t = max(0.0, round(float(cue.start), 2))
        if start_t >= max_dur - 0.08:
            continue
        # Give each variety callout enough on-screen punch time (up to 2.6s) without overlapping the next sticker or exceeding max_dur
        natural_end = max(float(cue.end), start_t + 1.45)
        end_t = min(max_dur, min(start_t + 2.6, natural_end))
        if i + 1 < len(items):
            nxt_idx = int(items[i + 1]["cue_index"]) - 1
            if 0 <= nxt_idx < len(cues):
                nxt_start = float(cues[nxt_idx].start)
                if nxt_start > start_t + 0.15:
                    end_t = min(end_t, round(nxt_start - 0.06, 2))
        end_t = round(min(max_dur, max(start_t + 0.12, end_t)), 2)
        if end_t <= start_t:
            continue

        pos_x, pos_y = positions[i % len(positions)]
        rot = _ROTATION_PATTERN[i % len(_ROTATION_PATTERN)]
        font_size = style["font_size_portrait"] if portrait else style["font_size_landscape"]

        overlays.append(
            TextOverlay(
                id=f"{AI_VARIETY_ID_PREFIX}{uuid.uuid4().hex[:6]}",
                text=text,
                start=start_t,
                end=end_t,
                pos_x=pos_x,
                pos_y=pos_y,
                font_path=None,
                font_size=font_size,
                text_color=style["text_color"],
                stroke_color=style["stroke_color"],
                stroke_width=style["stroke_width"],
                outer_stroke_color=style["outer_stroke_color"],
                outer_stroke_width=style["outer_stroke_width"],
                rotation=rot,
                animation=anim,
                variety_preset=mood,
                bg_enabled=style["bg_enabled"],
                bg_color=style["bg_color"],
                bg_opacity=style["bg_opacity"],
                shadow_enabled=style["shadow_enabled"],
                shadow_opacity=style["shadow_opacity"],
                shadow_blur=style["shadow_blur"],
                max_width_ratio=0.86 if portrait else 0.72,
                visible=True,
            )
        )
    return overlays


def merge_variety_overlays(
    existing: Sequence[TextOverlay],
    generated: Sequence[TextOverlay],
    *,
    replace_existing_ai: bool = True,
) -> list[TextOverlay]:
    """Merge AI variety overlays into project overlays, preserving manual titles/watermarks."""
    kept = (
        [ov for ov in existing if not ov.id.startswith(AI_VARIETY_ID_PREFIX)]
        if replace_existing_ai
        else list(existing)
    )
    budget = max(0, MAX_TEXT_OVERLAYS - len(kept))
    return [*kept, *list(generated)[:budget]]


def generate_variety_callouts(
    cues: Sequence[SubtitleCue],
    *,
    engine: Literal["local_llm", "rules"] = "local_llm",
    target_field: str = "auto",
    source_language: str = "yue",
    llm_model: Optional[str] = None,
    media_info: Optional[MediaInfo] = None,
    max_callouts: int = 5,
    progress_cb: Optional[Callable[[float, str], None]] = None,
    warnings_out: Optional[list[str]] = None,
) -> list[TextOverlay]:
    """Analyze subtitle dialogue and generate 3-6 animated variety-show TextOverlay callouts."""
    if not cues:
        return []

    texts = [_pick_cue_text(c, target_field, source_language=source_language) for c in cues]
    non_empty_indices = [i for i, t in enumerate(texts) if t]
    if not non_empty_indices:
        return []
    is_english = target_field == "english_text" or (target_field == "auto" and source_language == "en")
    target_count = _recommended_callout_count(len(non_empty_indices), max_callouts)

    parsed_items: Optional[list[dict[str, Any]]] = None
    if engine == "rules":
        if progress_cb:
            progress_cb(0.35, "正在以節奏規則分析全片高光位並生成綜藝花字...")
        parsed_items = _select_rules_callouts(cues, texts, target_count=target_count, is_english=is_english)
    else:
        resolved_model = llm_model or DEFAULT_LLM_MODEL
        if progress_cb:
            progress_cb(0.15, f"載入本地 AI 花字導演模型：{resolved_model}...")
        try:
            model, tokenizer = get_mlx_llm(resolved_model)
            # Evenly sample across the full video timeline when > 120 cues so mid-video & ending CTAs are covered
            if len(non_empty_indices) > 120:
                step = (len(non_empty_indices) - 1) / 119.0
                sampled_indices = sorted({non_empty_indices[int(round(k * step))] for k in range(120)})
            else:
                sampled_indices = non_empty_indices
            indexed_payload = [
                {"cue_index": i + 1, "text": texts[i]}
                for i in sampled_indices
            ]
            valid_indices = {row["cue_index"] for row in indexed_payload}
            indexed_json = json.dumps(indexed_payload, ensure_ascii=False)
            sys_prompt = _build_variety_system_prompt(is_english=is_english, target_count=target_count)
            user_prompt = (
                f"Pick {min(3, target_count)}-{target_count} variety callout moments from these numbered subtitles "
                f"(make sure each callout text matches its exact cue_index):\n{indexed_json}"
                if is_english
                else f"請從以下帶 cue_index 嘅全片字幕揀出 {min(3, target_count)} 至 {target_count} 個最有綜藝效果嘅高光位"
                f"（每個花字內容必須完全對應返嗰一個 cue_index 嘅對白），只回傳 JSON 陣列：\n{indexed_json}"
            )
            prompt = apply_chat_template_safe(
                tokenizer,
                [
                    {"role": "system", "content": sys_prompt},
                    {"role": "user", "content": user_prompt},
                ],
            )
            if progress_cb:
                progress_cb(0.45, "本地 AI 正在分析全片爆點、金句與吐槽位...")
            response = _generate_text(model, tokenizer, prompt, max(380, target_count * 85 + 140))
            parsed_items = _parse_variety_llm_json(
                response,
                len(cues),
                target_count,
                valid_cue_indices=valid_indices,
            )
            if parsed_items is None and warnings_out is not None:
                warnings_out.append("本地 AI 花字輸出格式異常，已自動改用智能規則挑選高光位")
        except (ModelDownloadPausedError, ModelDownloadCancelledError):
            raise
        except Exception as exc:
            logger.warning("Local MLX LLM variety callout generation failed (%s); falling back to rules.", exc)
            _clear_mlx_memory_cache()
            if warnings_out is not None:
                err_l = str(exc).lower()
                if "insufficient memory" in err_l or "outofmemory" in err_l or "oom" in err_l:
                    warnings_out.append("本地 AI 記憶體不足（GPU OOM），已自動改用智能規則生成綜藝花字")
                else:
                    warnings_out.append(f"本地 AI 花字生成失敗，已自動改用智能規則（{exc}）")
            parsed_items = None

        if not parsed_items:
            parsed_items = _select_rules_callouts(cues, texts, target_count=target_count, is_english=is_english)

    if progress_cb:
        progress_cb(0.85, f"正在為 {len(parsed_items)} 個高光位配置綜藝描邊、微斜角度與彈跳動畫...")

    overlays = _materialize_variety_overlays(
        parsed_items,
        cues,
        media_info=media_info,
        is_english=is_english,
    )
    if progress_cb:
        progress_cb(1.0, f"AI 綜藝花字生成完成！共加入 {len(overlays)} 個動態花字")
    return overlays
