"""Stage 1: Automated topic selection (auto-invents new topics when queue finishes) + Wikipedia research."""

import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional
import requests

WIKI_API = "https://en.wikipedia.org/w/api.php"
GEMINI_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
HEADERS = {"User-Agent": "ViralHindiDocBot/3.0 (https://github.com/local/viral-hindi-doc-bot)"}


def load_json(path: Path, default):
    if not path.exists():
        return default
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def save_json(path: Path, data) -> None:
    with path.open("w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def _auto_invent_topic(used: List[str], config: Dict[str, Any]) -> Dict[str, str]:
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("topics.json exhausted and GEMINI_API_KEY is missing.")

    models = config.get("gemini_models", ["gemini-3.5-flash-lite", "gemini-3.8-flash"])
    prompt = f"""Suggest ONE gripping, high-CTR historical documentary topic in {config.get('language', 'Hindi')}
for a {config.get('channel_niche', 'History Documentary')} YouTube channel.
Do NOT repeat any already-covered topics: {json.dumps(used, ensure_ascii=False)}

Return ONLY valid JSON:
{{"topic": "Catchy topic title", "year_range": "e.g., 1453 AD", "wiki_title": "Exact English Wikipedia page title"}}
"""
    for model in models:
        try:
            resp = requests.post(
                GEMINI_ENDPOINT.format(model=model),
                headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
                json={
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {"temperature": 0.9, "responseMimeType": "application/json"},
                },
                timeout=45,
            )
            if resp.status_code == 200:
                text = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
                return json.loads(text)
        except Exception:
            continue
    raise RuntimeError("Could not auto-invent a new topic with Gemini.")


def pick_next_topic(
    topics_path: Path,
    used_path: Path,
    config: Dict[str, Any],
    override_topic: Optional[str] = None,
) -> Dict[str, str]:
    if override_topic:
        return {
            "topic": override_topic.strip(),
            "year_range": "",
            "wiki_title": override_topic.strip(),
        }

    topics: List[Dict[str, str]] = load_json(topics_path, [])
    used: List[str] = load_json(used_path, [])
    used_set = {u.lower().strip() for u in used}

    for item in topics:
        if item["topic"].lower().strip() not in used_set:
            return item

    print("[research] All topics in topics.json covered! Auto-inventing a fresh viral topic...")
    new_item = _auto_invent_topic(used, config)
    topics.append(new_item)
    save_json(topics_path, topics)
    return new_item


def mark_topic_used(used_path: Path, topic_name: str) -> None:
    used: List[str] = load_json(used_path, [])
    if topic_name not in used:
        used.append(topic_name)
        save_json(used_path, used)


def fetch_wikipedia_facts(wiki_title: str, max_chars: int = 12000) -> str:
    """Fetch deep verified historical research from Wikipedia."""
    try:
        search_resp = requests.get(
            WIKI_API,
            params={
                "action": "query",
                "list": "search",
                "srsearch": wiki_title,
                "srlimit": 1,
                "format": "json",
            },
            headers=HEADERS,
            timeout=20,
        )
        search_resp.raise_for_status()
        hits = search_resp.json().get("query", {}).get("search", [])
        resolved_title = hits[0]["title"] if hits else wiki_title

        extract_resp = requests.get(
            WIKI_API,
            params={
                "action": "query",
                "prop": "extracts",
                "explaintext": True,
                "exsectionformat": "plain",
                "titles": resolved_title,
                "format": "json",
                "redirects": 1,
            },
            headers=HEADERS,
            timeout=20,
        )
        extract_resp.raise_for_status()
        pages = extract_resp.json().get("query", {}).get("pages", {})
        for page in pages.values():
            extract = page.get("extract", "").strip()
            if extract:
                return extract[:max_chars]
    except Exception as exc:
        print(f"[research] Warning: Wikipedia lookup failed ({exc}). Using Gemini knowledge.")
    return ""
