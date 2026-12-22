"""Stage 2 (V3): Chapter-by-Chapter 12-15+ minute long documentary script engine with 503-resilient retries."""

import json
import os
import re
import time
from typing import Any, Dict, List
import requests

GEMINI_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
GROQ_ENDPOINT = "https://api.groq.com/openai/v1/chat/completions"
CAMERA_MOVES = ["zoom_in", "zoom_out", "pan_right", "pan_left", "dramatic_push", "slow_drift"]


def _extract_json(raw_text: str) -> Dict[str, Any]:
    text = raw_text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", text, re.DOTALL)
        if not match:
            raise
        return json.loads(match.group(0))


def _call_groq_json(prompt: str, temperature: float = 0.78) -> Dict[str, Any]:
    groq_key = os.getenv("GROQ_API_KEY", "").strip()
    if not groq_key:
        raise RuntimeError("GROQ_API_KEY not configured.")
    resp = requests.post(
        GROQ_ENDPOINT,
        headers={
            "Authorization": f"Bearer {groq_key}",
            "Content-Type": "application/json",
        },
        json={
            "model": "llama-3.3-70b-versatile",
            "temperature": temperature,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": "Return ONLY valid JSON matching the user's schema."},
                {"role": "user", "content": prompt},
            ],
        },
        timeout=120,
    )
    resp.raise_for_status()
    text = resp.json()["choices"][0]["message"]["content"]
    return _extract_json(text)


def _call_gemini_json(prompt: str, config: Dict[str, Any], temperature: float = 0.78) -> Dict[str, Any]:
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("Missing GEMINI_API_KEY in .env / Secrets.")

    models: List[str] = list(
        config.get(
            "gemini_models",
            ["gemini-3.5-flash-lite", "gemini-3.8-flash", "gemini-3.6-flash", "gemini-4-hydrogen"],
        )
    )
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": temperature,
            "responseMimeType": "application/json",
        },
    }

    round_waits = [0, 25, 45, 75]  # 4 full rounds to survive temporary 503 high-demand spikes
    dead_models = set()
    last_error = None

    for round_idx, cooldown in enumerate(round_waits, start=1):
        if cooldown > 0:
            print(f"[scriptwriter] All Gemini models busy (503/timeout). Waiting {cooldown}s before retry round {round_idx}/{len(round_waits)}...")
            time.sleep(cooldown)

        for model in models:
            if model in dead_models:
                continue
            url = GEMINI_ENDPOINT.format(model=model)
            for attempt in range(1, 3):
                try:
                    resp = requests.post(
                        url,
                        headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
                        json=payload,
                        timeout=120,
                    )
                    if resp.status_code in (429, 500, 503):
                        last_error = f"{model} HTTP {resp.status_code}: {resp.text[:160]}"
                        print(f"[scriptwriter] {last_error}. Retrying/falling back...")
                        time.sleep(5 * attempt)
                        continue
                    if resp.status_code == 404:
                        last_error = f"{model} HTTP 404 Not Found"
                        dead_models.add(model)
                        break
                    resp.raise_for_status()
                    text = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
                    return _extract_json(text)
                except Exception as exc:
                    last_error = str(exc)
                    print(f"[scriptwriter] {model} error: {exc}")
                    time.sleep(4)

    # Optional free Groq backup if GROQ_API_KEY is set in GitHub Secrets
    if os.getenv("GROQ_API_KEY", "").strip():
        try:
            print("[scriptwriter] Gemini busy across all rounds; falling back to Groq (llama-3.3-70b-versatile)...")
            return _call_groq_json(prompt, temperature=temperature)
        except Exception as exc:
            last_error = f"Groq fallback also failed: {exc} | Gemini: {last_error}"

    raise RuntimeError(f"All Gemini models failed after {len(round_waits)} rounds. Last error: {last_error}")


def _generate_master_outline(
    topic_item: Dict[str, str],
    wiki_facts: str,
    config: Dict[str, Any],
    num_chapters: int,
) -> Dict[str, Any]:
    language = config.get("language", "Hindi")
    style = config.get("storytelling_style", "High-retention conversational Hindi documentary")
    facts_block = f"WIKIPEDIA RESEARCH:\n{wiki_facts}" if wiki_facts else "Use verified historical facts."

    prompt = f"""You are a master YouTube documentary showrunner whose long-form {language} history documentaries get 2M+ views.

Plan a DEEP, gripping {num_chapters}-chapter documentary outline on:
TOPIC: {topic_item['topic']}
ERA: {topic_item.get('year_range') or 'Determine accurate era'}
LANGUAGE: {language}
STYLE: {style}

{facts_block}

Return ONLY valid JSON:
{{
  "title": "High-CTR YouTube documentary title in {language} + English keywords (max 85 chars)",
  "thumbnail_title": "Short 2-4 word bold punchy title for thumbnail",
  "year_range": "e.g., 600 BC - 500 AD",
  "description": "Compelling 2-paragraph YouTube description in {language} (no timestamps)",
  "tags": ["tag1", "tag2", "tag3", "tag4", "tag5", "tag6", "tag7", "tag8", "tag9", "tag10"],
  "thumbnail_image_prompt": "Ultra-dramatic English AI art prompt for thumbnail (epic ancient architecture, glowing fire/golden light, dramatic contrast, no text)",
  "chapters": [
    {{
      "chapter_number": 1,
      "chapter_title": "Gripping chapter title in {language}",
      "year_label": "e.g., 1193 AD",
      "story_arc": "2-3 sentences explaining the exact events, tension, and cliffhanger to cover in this chapter"
    }}
  ]
}}

RULES:
- Exactly {num_chapters} chapters.
- Chapter 1 MUST be a Cold-Open Climax Hook (start inside the most intense moment, then rewind in Chapter 2).
- Final chapter MUST pay off the opening hook and end with an emotional legacy reflection + subtle subscribe CTA.
"""
    print(f"[scriptwriter] Step 1/2: Creating {num_chapters}-chapter master documentary outline...")
    return _call_gemini_json(prompt, config, temperature=0.75)


def _generate_chapter_beats(
    outline: Dict[str, Any],
    chapter_obj: Dict[str, Any],
    wiki_facts: str,
    config: Dict[str, Any],
    beats_per_chapter: int,
    prev_ending: str,
) -> List[Dict[str, Any]]:
    language = config.get("language", "Hindi")
    ch_num = chapter_obj["chapter_number"]
    ch_title = chapter_obj["chapter_title"]
    total_ch = len(outline["chapters"])
    stock_pct = int(float(config.get("stock_video_ratio", 0.35)) * 100)

    prompt = f"""You are writing CHAPTER {ch_num} of {total_ch} for a 15-minute high-retention {language} YouTube documentary titled "{outline['title']}".

CHAPTER TITLE: {ch_title}
ERA / YEAR: {chapter_obj.get('year_label', outline.get('year_range', ''))}
CHAPTER GOAL: {chapter_obj['story_arc']}
PREVIOUS CHAPTER ENDED WITH: {prev_ending or "This is Chapter 1 (Cold-Open Climax Hook!)."}

RELEVANT HISTORICAL FACTS:
{wiki_facts[:6000]}

Write EXACTLY {beats_per_chapter} fast-paced cinematic beats for this chapter.
Each beat MUST have 22 to 36 spoken words of gripping, conversational {language} narration (approx 8-12 seconds each — never boring textbook prose; use natural pauses `...`, suspenseful transitions like "लेकिन असली ट्विस्ट यहीं आता है...", "अब जरा उस मंजर की कल्पना कीजिए...").
Do NOT repeat greetings or re-introduce the whole video. Flow seamlessly from the previous chapter!

For visual variety, assign roughly {stock_pct}% of beats as `"media_type": "stock_video"` (ONLY for atmospheric real-motion scenes like burning fire, dark clouds, galloping horses, ancient ruins, ocean waves, candlelight, dust storms, warriors silhouette) and the rest as `"media_type": "ai_art"` (for specific historical rulers, palaces, battles, scholars, maps, architecture).

Return ONLY valid JSON:
{{
  "beats": [
    {{
      "narration": "22 to 36 spoken words in {language}. No markdown, no brackets, no stage directions.",
      "media_type": "ai_art | stock_video",
      "stock_query": "Short 2-3 word English Pexels/Pixabay video search term (e.g., 'burning fire embers', 'ancient temple ruins', 'horses running dust', 'dark storm clouds')",
      "image_prompt": "Rich English cinematic AI scene prompt matching this exact narration (historical accuracy, dramatic lighting, camera angle, zero text)",
      "camera_move": "zoom_in | zoom_out | pan_right | pan_left | dramatic_push | slow_drift",
      "fallback_wiki_query": "2-3 word English Wikimedia fallback keyword"
    }}
  ]
}}
"""
    print(f"[scriptwriter] Step 2/2: Writing Chapter {ch_num}/{total_ch} ({ch_title}) — {beats_per_chapter} beats...")
    data = _call_gemini_json(prompt, config, temperature=0.8)
    raw_beats = data.get("beats", [])
    if not raw_beats:
        raise ValueError(f"Chapter {ch_num} returned zero beats.")
    return raw_beats


def generate_long_documentary_blueprint(
    topic_item: Dict[str, str],
    wiki_facts: str,
    config: Dict[str, Any],
    fast_test: bool = False,
) -> Dict[str, Any]:
    num_chapters = 2 if fast_test else int(config.get("target_chapters", 8))
    beats_per_chapter = 5 if fast_test else int(config.get("beats_per_chapter", 10))

    outline = _generate_master_outline(topic_item, wiki_facts, config, num_chapters)
    chapters = outline.get("chapters", [])[:num_chapters]
    if not chapters:
        raise ValueError("Master outline returned no chapters.")

    all_beats: List[Dict[str, Any]] = []
    prev_ending = ""
    global_idx = 1

    for ch_idx, ch in enumerate(chapters, start=1):
        ch["chapter_number"] = ch_idx
        ch_beats = _generate_chapter_beats(
            outline=outline,
            chapter_obj=ch,
            wiki_facts=wiki_facts,
            config=config,
            beats_per_chapter=beats_per_chapter,
            prev_ending=prev_ending,
        )
        for local_i, b in enumerate(ch_beats):
            cam = b.get("camera_move", "")
            if cam not in CAMERA_MOVES:
                cam = CAMERA_MOVES[(global_idx - 1) % len(CAMERA_MOVES)]
            narration = str(b.get("narration", "")).strip() or ch["chapter_title"]
            all_beats.append({
                "beat_number": global_idx,
                "chapter_number": ch_idx,
                "chapter": ch["chapter_title"],
                "is_chapter_start": (local_i == 0),
                "year_label": ch.get("year_label") or outline.get("year_range", ""),
                "narration": narration,
                "media_type": "stock_video" if b.get("media_type") == "stock_video" else "ai_art",
                "stock_query": str(b.get("stock_query") or "ancient fire embers").strip(),
                "image_prompt": str(b.get("image_prompt") or f"Cinematic historical scene of {topic_item['topic']}").strip(),
                "camera_move": cam,
                "fallback_wiki_query": str(b.get("fallback_wiki_query") or topic_item.get("wiki_title") or topic_item["topic"]).strip(),
            })
            global_idx += 1

        prev_ending = all_beats[-1]["narration"]
        time.sleep(1.5)  # polite pacing for free Gemini API tier

    outline["beats"] = all_beats
    outline.setdefault("title", topic_item["topic"])
    outline.setdefault("thumbnail_title", topic_item["topic"][:36])
    outline.setdefault("year_range", topic_item.get("year_range", ""))
    outline.setdefault("description", f"Full historical documentary on {topic_item['topic']}.")
    outline.setdefault("tags", ["documentary", "history", "hindi documentary"])
    outline.setdefault("thumbnail_image_prompt", f"Epic ancient historical scene of {topic_item['topic']}")

    print(f"[scriptwriter] Total generated: {len(chapters)} chapters, {len(all_beats)} cinematic beats!")
    return outline
