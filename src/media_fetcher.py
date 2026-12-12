"""Stage 4a (V3): Mix of Free HD Stock Video (Pexels/Pixabay) + Free Cinematic AI Art (Pollinations/HF/Wikimedia)."""

import os
import time
import urllib.parse
from io import BytesIO
from pathlib import Path
from typing import Dict, Optional, Set, Tuple
import requests
from PIL import Image, ImageDraw

COMMONS_API = "https://commons.wikimedia.org/w/api.php"
HEADERS = {"User-Agent": "ViralHindiDocBot/3.0 (https://github.com/local/viral-hindi-doc-bot)"}


def _save_verified_16_9(raw_bytes: bytes, out_path: Path, width: int = 1920, height: int = 1080) -> bool:
    try:
        img = Image.open(BytesIO(raw_bytes)).convert("RGB")
        w, h = img.size
        if w < 300 or h < 200:
            return False
        target_ratio = width / height
        cur_ratio = w / h
        if cur_ratio > target_ratio:
            new_w = int(h * target_ratio)
            left = (w - new_w) // 2
            img = img.crop((left, 0, left + new_w, h))
        elif cur_ratio < target_ratio:
            new_h = int(w / target_ratio)
            top = (h - new_h) // 2
            img = img.crop((0, top, w, top + new_h))
        img = img.resize((width, height), Image.Resampling.LANCZOS)
        img.save(out_path, "JPEG", quality=92)
        return True
    except Exception:
        return False


def _fetch_pexels_video(query: str, out_mp4: Path, used_urls: Set[str]) -> bool:
    api_key = os.getenv("PEXELS_API_KEY", "").strip()
    if not api_key:
        return False
    try:
        resp = requests.get(
            "https://api.pexels.com/videos/search",
            headers={"Authorization": api_key},
            params={"query": query, "orientation": "landscape", "per_page": 6},
            timeout=20,
        )
        if resp.status_code != 200:
            return False
        for vid in resp.json().get("videos", []):
            files = sorted(
                [f for f in vid.get("video_files", []) if f.get("width", 0) >= 1280 and f.get("width", 0) > f.get("height", 0)],
                key=lambda f: abs(f.get("width", 1920) - 1920),
            )
            for vf in files:
                link = vf.get("link")
                if link and link not in used_urls:
                    r = requests.get(link, timeout=45)
                    if r.status_code == 200 and len(r.content) > 100_000:
                        out_mp4.write_bytes(r.content)
                        used_urls.add(link)
                        return True
    except Exception as exc:
        print(f"[media] Pexels video failed for '{query}': {exc}")
    return False


def _fetch_pixabay_video(query: str, out_mp4: Path, used_urls: Set[str]) -> bool:
    api_key = os.getenv("PIXABAY_API_KEY", "").strip()
    if not api_key:
        return False
    try:
        resp = requests.get(
            "https://pixabay.com/api/videos/",
            params={"key": api_key, "q": query, "per_page": 6, "safesearch": "true"},
            timeout=20,
        )
        if resp.status_code != 200:
            return False
        for hit in resp.json().get("hits", []):
            vids = hit.get("videos", {})
            chosen = vids.get("large") or vids.get("medium") or {}
            link = chosen.get("url")
            if link and link not in used_urls and chosen.get("width", 0) >= chosen.get("height", 0):
                r = requests.get(link, timeout=45)
                if r.status_code == 200 and len(r.content) > 100_000:
                    out_mp4.write_bytes(r.content)
                    used_urls.add(link)
                    return True
    except Exception as exc:
        print(f"[media] Pixabay video failed for '{query}': {exc}")
    return False


def _generate_pollinations(prompt: str, out_path: Path, seed: int) -> bool:
    encoded = urllib.parse.quote(prompt, safe="")
    url = f"https://image.pollinations.ai/prompt/{encoded}?width=1280&height=720&model=flux&nologo=true&seed={seed}"
    for attempt in range(1, 3):
        try:
            resp = requests.get(url, headers=HEADERS, timeout=60)
            if resp.status_code == 200 and _save_verified_16_9(resp.content, out_path):
                return True
            time.sleep(2 * attempt)
        except Exception as exc:
            print(f"[media] Pollinations attempt {attempt} failed: {exc}")
            time.sleep(2 * attempt)
    return False


def _generate_huggingface(prompt: str, out_path: Path, hf_token: str) -> bool:
    try:
        resp = requests.post(
            "https://router.huggingface.co/hf-inference/models/black-forest-labs/FLUX.1-schnell",
            headers={"Authorization": f"Bearer {hf_token}"},
            json={"inputs": prompt},
            timeout=60,
        )
        if resp.status_code == 200 and _save_verified_16_9(resp.content, out_path):
            return True
    except Exception as exc:
        print(f"[media] HuggingFace image failed: {exc}")
    return False


def _fetch_wikimedia(query: str, out_path: Path) -> bool:
    try:
        resp = requests.get(
            COMMONS_API,
            params={
                "action": "query",
                "generator": "search",
                "gsrsearch": f"{query} filetype:bitmap",
                "gsrnamespace": 6,
                "gsrlimit": 5,
                "prop": "imageinfo",
                "iiprop": "url|mime|size",
                "iiurlwidth": 1600,
                "format": "json",
            },
            headers=HEADERS,
            timeout=20,
        )
        resp.raise_for_status()
        for page in resp.json().get("query", {}).get("pages", {}).values():
            infos = page.get("imageinfo", [])
            if not infos:
                continue
            info = infos[0]
            url = info.get("thumburl") or info.get("url", "")
            if info.get("mime", "").startswith("image/") and info.get("width", 0) >= 600:
                img_resp = requests.get(url, headers=HEADERS, timeout=25)
                if img_resp.status_code == 200 and _save_verified_16_9(img_resp.content, out_path):
                    return True
    except Exception as exc:
        print(f"[media] Wikimedia fallback failed: {exc}")
    return False


def _fallback_bg(out_path: Path) -> Path:
    img = Image.new("RGB", (1920, 1080), (14, 12, 16))
    draw = ImageDraw.Draw(img)
    for y in range(1080):
        r = int(18 + (y / 1080) * 28)
        g = int(14 + (y / 1080) * 16)
        b = int(12 + (y / 1080) * 10)
        draw.line([(0, y), (1920, y)], fill=(r, g, b))
    img.save(out_path, "JPEG", quality=92)
    return out_path


def fetch_beat_media(
    beat: Dict,
    style_suffix: str,
    media_dir: Path,
    used_stock_urls: Set[str],
    seed: int,
) -> Tuple[str, Path]:
    """Return ('video', mp4_path) for real-motion stock clips or ('image', jpg_path) for cinematic AI art."""
    media_dir.mkdir(parents=True, exist_ok=True)
    idx = beat["beat_number"]

    # Try real HD stock video first if beat requests stock_video (and not a chapter title card)
    if beat.get("media_type") == "stock_video" and not beat.get("is_chapter_start"):
        out_mp4 = media_dir / f"beat_{idx:03d}_stock.mp4"
        q = beat.get("stock_query", "fire embers dark")
        if _fetch_pexels_video(q, out_mp4, used_stock_urls) or _fetch_pixabay_video(q, out_mp4, used_stock_urls):
            print(f"[media] Beat {idx:03d}: Fetched real HD stock video ('{q}')")
            return ("video", out_mp4)

    # Otherwise generate cinematic 16:9 AI art
    out_jpg = media_dir / f"beat_{idx:03d}.jpg"
    full_prompt = f"{beat['image_prompt']}, {style_suffix}" if style_suffix else beat["image_prompt"]
    print(f"[media] Beat {idx:03d}: Generating cinematic AI art...")

    if _generate_pollinations(full_prompt, out_jpg, seed=seed):
        return ("image", out_jpg)

    hf_token = os.getenv("HF_API_TOKEN", "").strip()
    if hf_token and _generate_huggingface(full_prompt, out_jpg, hf_token):
        return ("image", out_jpg)

    if _fetch_wikimedia(beat.get("fallback_wiki_query", "ancient history"), out_jpg):
        return ("image", out_jpg)

    return ("image", _fallback_bg(out_jpg))


def generate_thumbnail_bg(prompt: str, style_suffix: str, fallback_query: str, out_jpg: Path, seed: int) -> Path:
    out_jpg.parent.mkdir(parents=True, exist_ok=True)
    full_prompt = f"{prompt}, {style_suffix}" if style_suffix else prompt
    if _generate_pollinations(full_prompt, out_jpg, seed=seed):
        return out_jpg
    hf_token = os.getenv("HF_API_TOKEN", "").strip()
    if hf_token and _generate_huggingface(full_prompt, out_jpg, hf_token):
        return out_jpg
    if _fetch_wikimedia(fallback_query, out_jpg):
        return out_jpg
    return _fallback_bg(out_jpg)
