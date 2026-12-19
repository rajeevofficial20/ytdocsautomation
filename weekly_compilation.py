"""Weekly 45-60 Min Documentary Marathon / Compilation Builder & YouTube Auto-Uploader.

Works in two modes seamlessly (uses ONLY `youtube.upload` scope — no token re-auth needed!):
1. Local Mode (default): Scans `output/*.mp4` for the latest N uncompiled long
   documentaries (>= 5 min), merges them with smooth fade-to-black transitions,
   generates exact YouTube chapter timestamps + a 2x2 cinematic collage thumbnail,
   writes a viral Hindi Marathon title/description via Gemini API, and uploads to
   your YouTube channel via YouTube Data API v3.
2. Cloud / Channel Mode (`--from-youtube`): Reads your public channel `/videos`
   tab via `yt-dlp --flat-playlist` (no `youtube.readonly` OAuth scope required),
   picks the latest N uncompiled long documentaries, downloads & merges them,
   and auto-uploads the marathon to YouTube.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import shutil
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests
from dotenv import load_dotenv
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload
from PIL import Image, ImageDraw, ImageEnhance, ImageFont


ROOT = Path(__file__).resolve().parent
COMPILED_LOG_PATH = ROOT / "compiled_videos.json"
DEFAULT_GEMINI_MODELS = [
    "gemini-3.5-flash-lite",
    "gemini-2.5-flash-lite",
    "gemini-3.8-flash",
]
# Keep strictly youtube.upload so existing YOUTUBE_REFRESH_TOKEN works without re-auth
YOUTUBE_UPLOAD_SCOPE = ["https://www.googleapis.com/auth/youtube.upload"]


def load_json(path: Path, default: Any) -> Any:
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            pass
    return default


def save_json(path: Path, data: Any) -> None:
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def get_duration(video_path: Path) -> float:
    cmd = [
        "ffprobe", "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        str(video_path),
    ]
    return float(subprocess.check_output(cmd, text=True).strip())


def format_chapter_ts(seconds: float) -> str:
    total = max(int(round(seconds)), 0)
    hrs, rem = divmod(total, 3600)
    mins, secs = divmod(rem, 60)
    if hrs > 0:
        return f"{hrs}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"


def _clean_title_from_filename(path: Path) -> str:
    stem = re.sub(r"^\d{8}_\d{6}_", "", path.stem)
    return stem.replace("_", " ").strip().title() or path.stem


def _get_youtube_service():
    client_id = os.getenv("YOUTUBE_CLIENT_ID", "").strip()
    client_secret = os.getenv("YOUTUBE_CLIENT_SECRET", "").strip()
    refresh_token = os.getenv("YOUTUBE_REFRESH_TOKEN", "").strip()
    if not (client_id and client_secret and refresh_token):
        raise RuntimeError(
            "Missing YOUTUBE_CLIENT_ID / YOUTUBE_CLIENT_SECRET / YOUTUBE_REFRESH_TOKEN."
        )

    creds = Credentials(
        token=None,
        refresh_token=refresh_token,
        token_uri="https://oauth2.googleapis.com/token",
        client_id=client_id,
        client_secret=client_secret,
        scopes=YOUTUBE_UPLOAD_SCOPE,
    )
    creds.refresh(Request())
    return build("youtube", "v3", credentials=creds)


def collect_local_videos(
    output_dir: Path,
    compiled_ids: set[str],
    count: int,
    min_minutes: float,
) -> List[Dict[str, Any]]:
    candidates: List[Dict[str, Any]] = []
    if not output_dir.exists():
        return []

    mp4s = sorted(
        output_dir.glob("*.mp4"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    for mp4 in mp4s:
        if mp4.name.startswith("compilation_") or "short" in mp4.stem.lower():
            continue
        if mp4.name in compiled_ids:
            continue
        try:
            dur = get_duration(mp4)
        except Exception:
            continue
        if dur < min_minutes * 60:
            continue

        meta_file = mp4.with_name(f"{mp4.stem}_metadata.txt")
        title = _clean_title_from_filename(mp4)
        if meta_file.exists():
            m = re.search(r"TITLE:\s*(.+)", meta_file.read_text(encoding="utf-8"))
            if m:
                title = m.group(1).strip()

        candidates.append(
            {
                "id": mp4.name,
                "title": title,
                "path": mp4,
                "duration": dur,
            }
        )
        if len(candidates) >= count:
            break

    candidates.reverse()
    return candidates


def _prepare_cookies_file(work_dir: Path) -> Optional[Path]:
    local_cookies = ROOT / "cookies.txt"
    if local_cookies.exists():
        return local_cookies
    b64 = os.getenv("YOUTUBE_COOKIES_B64", "").strip()
    if b64:
        out = work_dir / "cookies.txt"
        out.write_bytes(base64.b64decode(b64))
        return out
    return None


def _normalize_channel_videos_url(channel_url: str) -> str:
    url = channel_url.strip().rstrip("/")
    if not url.endswith("/videos"):
        url = f"{url}/videos"
    return url


def collect_youtube_videos(
    work_dir: Path,
    compiled_ids: set[str],
    count: int,
    min_minutes: float,
    channel_url: str,
) -> List[Dict[str, Any]]:
    """List public long videos from channel `/videos` via yt-dlp (no OAuth read scope needed) and download."""
    if not channel_url:
        raise RuntimeError(
            "Missing YouTube channel URL! Add \"youtube_channel_url\": \"https://www.youtube.com/@YourHandle\" "
            "to config.json (or pass --channel-url)."
        )

    videos_tab_url = _normalize_channel_videos_url(channel_url)
    cookies_path = _prepare_cookies_file(work_dir)

    list_cmd = [
        "yt-dlp",
        "--flat-playlist",
        "--dump-json",
        "--playlist-end", "30",
    ]
    if cookies_path:
        list_cmd.extend(["--cookies", str(cookies_path)])
    list_cmd.append(videos_tab_url)

    print(f"[compilation] Listing latest long videos from {videos_tab_url}...")
    proc = subprocess.run(list_cmd, capture_output=True, text=True, check=True)

    selected_meta: List[Dict[str, Any]] = []
    for line in proc.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue

        vid = str(entry.get("id") or "").strip()
        title = str(entry.get("title") or "").strip()
        dur = float(entry.get("duration") or 0.0)

        if not vid or vid in compiled_ids:
            continue
        lower_t = title.lower()
        if "#shorts" in lower_t or "marathon" in lower_t or "compilation" in lower_t:
            continue
        if dur > 0 and dur < min_minutes * 60:
            continue

        selected_meta.append({"id": vid, "title": title or vid, "duration": dur})
        if len(selected_meta) >= count:
            break

    if len(selected_meta) < 2:
        return []

    selected_meta.reverse()
    dl_dir = work_dir / "downloads"
    dl_dir.mkdir(parents=True, exist_ok=True)

    downloaded: List[Dict[str, Any]] = []
    for idx, meta in enumerate(selected_meta, start=1):
        out_mp4 = dl_dir / f"part_{idx:02d}_{meta['id']}.mp4"
        url = f"https://www.youtube.com/watch?v={meta['id']}"
        cmd = [
            "yt-dlp",
            "-f", "bestvideo[height<=1080][ext=mp4]+bestaudio[ext=m4a]/best[height<=1080][ext=mp4]/best",
            "--merge-output-format", "mp4",
            "-o", str(out_mp4),
        ]
        if cookies_path:
            cmd.extend(["--cookies", str(cookies_path)])
        cmd.append(url)
        print(f"[compilation] Downloading Part {idx}/{len(selected_meta)}: {meta['title']}...")
        subprocess.run(cmd, check=True)
        actual_dur = get_duration(out_mp4)
        if actual_dur < min_minutes * 60:
            print(f"[compilation] Skipping {meta['id']} (duration {actual_dur/60:.1f}m < {min_minutes}m).")
            continue
        meta["path"] = out_mp4
        meta["duration"] = actual_dur
        downloaded.append(meta)

    return downloaded


def _extract_json_block(raw_text: str) -> Any:
    text = raw_text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", text, flags=re.DOTALL)
        if m:
            return json.loads(m.group(0))
        raise


def generate_compilation_metadata(
    parts: List[Dict[str, Any]],
    chapters_text: str,
    total_minutes: int,
    config: Dict[str, Any],
) -> Dict[str, Any]:
    """Use Gemini API to craft a high-CTR Hindi Marathon title, thumbnail headline, description & tags."""
    fallback = {
        "title": f"भारत का सबसे रहस्यमयी इतिहास | {total_minutes} Min Full Hindi Documentary Marathon",
        "thumb_headline": f"{total_minutes} MIN FULL MARATHON",
        "thumb_sub": "इतिहास के सबसे बड़े रहस्य",
        "description": (
            f"इस {total_minutes} मिनट के स्पेशल हिंदी डॉक्यूमेंट्री मैराथन में जानिए इतिहास के सबसे चौंकाने वाले रहस्य।\n\n"
            f"CHAPTERS:\n{chapters_text}\n\n"
            "#HindiDocumentary #IndianHistory #HistoryMarathon #AncientIndia"
        ),
        "tags": [
            "Hindi Documentary",
            "Indian History Documentary",
            "History Marathon",
            "Full Documentary in Hindi",
            "Ancient India Mysteries",
        ],
    }

    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        return fallback

    models = config.get("gemini_models") or DEFAULT_GEMINI_MODELS
    titles_list = "\n".join(f"{i}. {p['title']}" for i, p in enumerate(parts, start=1))
    prompt = f"""You are a YouTube growth strategist for a viral Hindi history documentary channel.
We combined these {len(parts)} documentaries into one {total_minutes}-minute marathon compilation video:
{titles_list}

Return ONLY a JSON object with keys:
- "title": High-CTR Hindi/Hinglish marathon title (under 92 chars, include "{total_minutes} Min" or "Full Documentary").
- "thumb_headline": Ultra-short 3-4 word bold English/Hinglish badge (e.g. "{total_minutes} MIN MARATHON").
- "thumb_sub": Short 3-5 word dramatic Hindi headline for the thumbnail.
- "description": Engaging 3-line Hindi intro inviting viewers to relax & listen/watch the full marathon + relevant hashtags.
- "tags": Array of 12 SEO tags (Hindi + English).
"""

    headers = {"x-goog-api-key": api_key, "Content-Type": "application/json"}
    payload = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.5, "responseMimeType": "application/json"},
    }

    for model in models:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        try:
            resp = requests.post(url, headers=headers, json=payload, timeout=45)
            if resp.status_code == 200:
                data = resp.json()
                txt = "".join(
                    p.get("text", "")
                    for p in (((data.get("candidates") or [{}])[0].get("content") or {}).get("parts") or [])
                )
                parsed = _extract_json_block(txt)
                if isinstance(parsed, dict) and parsed.get("title"):
                    desc = f"{parsed.get('description', '').strip()}\n\nCHAPTERS:\n{chapters_text}".strip()
                    return {
                        "title": str(parsed["title"]).strip()[:98],
                        "thumb_headline": str(parsed.get("thumb_headline") or fallback["thumb_headline"]).strip()[:32],
                        "thumb_sub": str(parsed.get("thumb_sub") or fallback["thumb_sub"]).strip()[:42],
                        "description": desc,
                        "tags": [str(t).strip() for t in (parsed.get("tags") or fallback["tags"])][:15],
                    }
        except Exception as exc:
            print(f"[compilation] Gemini ({model}) metadata error: {exc}")

    return fallback


def _load_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = [
        "/usr/share/fonts/truetype/noto/NotoSansDevanagari-Bold.ttf",
        "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "C:/Windows/Fonts/NirmalaB.ttf",
        "C:/Windows/Fonts/arialbd.ttf",
    ]
    for path in candidates:
        if Path(path).exists():
            return ImageFont.truetype(path, size=size)
    return ImageFont.load_default()


def build_collage_thumbnail(
    parts: List[Dict[str, Any]],
    headline: str,
    sub_headline: str,
    work_dir: Path,
    out_png: Path,
) -> Path:
    """Create a 1280x720 cinematic 2x2 collage thumbnail from frames of the compiled documentaries."""
    frames_dir = work_dir / "thumb_frames"
    frames_dir.mkdir(parents=True, exist_ok=True)

    thumbs: List[Image.Image] = []
    for idx, part in enumerate(parts[:4], start=1):
        frame_jpg = frames_dir / f"frame_{idx}.jpg"
        seek_sec = min(max(part["duration"] * 0.25, 10.0), 120.0)
        cmd = [
            "ffmpeg", "-y", "-loglevel", "error",
            "-ss", f"{seek_sec:.1f}",
            "-i", str(part["path"]),
            "-vframes", "1", "-q:v", "2",
            str(frame_jpg),
        ]
        subprocess.run(cmd, check=True)
        img = Image.open(frame_jpg).convert("RGB").resize((640, 360), Image.Resampling.LANCZOS)
        thumbs.append(img)

    while len(thumbs) < 4:
        thumbs.append(thumbs[-1].copy())

    canvas = Image.new("RGB", (1280, 720), (10, 10, 14))
    positions = [(0, 0), (640, 0), (0, 360), (640, 360)]
    for img, pos in zip(thumbs, positions):
        canvas.paste(img, pos)

    canvas = ImageEnhance.Brightness(canvas).enhance(0.62)
    draw = ImageDraw.Draw(canvas, "RGBA")
    draw.line([(640, 0), (640, 720)], fill=(212, 175, 55, 220), width=6)
    draw.line([(0, 360), (1280, 360)], fill=(212, 175, 55, 220), width=6)
    draw.rectangle([(0, 235), (1280, 485)], fill=(8, 8, 12, 205))
    draw.line([(0, 235), (1280, 235)], fill=(255, 215, 0, 255), width=5)
    draw.line([(0, 485), (1280, 485)], fill=(255, 215, 0, 255), width=5)

    font_big = _load_font(84)
    font_sub = _load_font(56)

    for text, font, y_center, fill in (
        (headline, font_big, 315, (255, 215, 0, 255)),
        (sub_headline, font_sub, 415, (255, 255, 255, 255)),
    ):
        bbox = draw.textbbox((0, 0), text, font=font)
        tw = bbox[2] - bbox[0]
        th = bbox[3] - bbox[1]
        x = (1280 - tw) // 2
        y = y_center - th // 2
        draw.text((x + 3, y + 3), text, font=font, fill=(0, 0, 0, 255))
        draw.text((x, y), text, font=font, fill=fill)

    canvas.save(out_png, format="PNG")
    return out_png


def merge_videos_with_fades(
    parts: List[Dict[str, Any]],
    work_dir: Path,
    out_mp4: Path,
    width: int = 1920,
    height: int = 1080,
    fps: int = 30,
) -> Tuple[Path, str]:
    """Normalize each part with 0.8s fade-in/fade-out and concat cleanly into one marathon MP4."""
    norm_dir = work_dir / "normalized"
    norm_dir.mkdir(parents=True, exist_ok=True)

    concat_entries: List[str] = []
    chapter_lines: List[str] = []
    cursor = 0.0

    for idx, part in enumerate(parts, start=1):
        dur = float(part["duration"])
        chapter_lines.append(f"{format_chapter_ts(cursor)} {part['title']}")

        norm_mp4 = norm_dir / f"norm_{idx:02d}.mp4"
        fade_out_start = max(dur - 0.8, 0.0)
        vf = (
            f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=black,"
            f"fps={fps},format=yuv420p,"
            f"fade=t=in:st=0:d=0.6,fade=t=out:st={fade_out_start:.2f}:d=0.8"
        )
        af = f"afade=t=in:st=0:d=0.6,afade=t=out:st={fade_out_start:.2f}:d=0.8"

        print(f"[compilation] Normalizing Part {idx}/{len(parts)} ({dur / 60:.1f} min)...")
        cmd = [
            "ffmpeg", "-y", "-loglevel", "error",
            "-i", str(part["path"]),
            "-vf", vf,
            "-af", af,
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
            "-c:a", "aac", "-b:a", "192k", "-ar", "44100", "-ac", "2",
            str(norm_mp4),
        ]
        subprocess.run(cmd, check=True)
        norm_dur = get_duration(norm_mp4)
        cursor += norm_dur
        escaped = str(norm_mp4.resolve()).replace("\\", "/").replace("'", r"\'")
        concat_entries.append(f"file '{escaped}'")

    list_file = work_dir / "concat_list.txt"
    list_file.write_text("\n".join(concat_entries) + "\n", encoding="utf-8")

    print(f"[compilation] Merging {len(parts)} parts into {out_mp4.name}...")
    subprocess.run(
        [
            "ffmpeg", "-y", "-loglevel", "error",
            "-f", "concat", "-safe", "0",
            "-i", str(list_file),
            "-c", "copy",
            "-movflags", "+faststart",
            str(out_mp4),
        ],
        check=True,
    )
    return out_mp4, "\n".join(chapter_lines)


def upload_compilation(
    video_path: Path,
    thumb_path: Path,
    meta: Dict[str, Any],
    config: Dict[str, Any],
) -> str:
    youtube = _get_youtube_service()
    yt_cfg = config.get("youtube", {}) if isinstance(config.get("youtube"), dict) else {}
    privacy = str(yt_cfg.get("privacy_status") or config.get("privacy_status", "public")).strip().lower()
    category_id = str(yt_cfg.get("category_id") or config.get("category_id", "27"))

    body = {
        "snippet": {
            "title": meta["title"][:100],
            "description": meta["description"][:4900],
            "tags": meta["tags"][:15],
            "categoryId": category_id,
            "defaultLanguage": "hi",
            "defaultAudioLanguage": "hi",
        },
        "status": {
            "privacyStatus": privacy,
            "selfDeclaredMadeForKids": False,
        },
    }

    media = MediaFileUpload(str(video_path), chunksize=10 * 1024 * 1024, resumable=True, mimetype="video/mp4")
    req = youtube.videos().insert(part="snippet,status", body=body, media_body=media)
    resp = None
    while resp is None:
        status, resp = req.next_chunk()
        if status:
            print(f"[compilation] Upload progress: {int(status.progress() * 100)}%")

    video_id = str(resp["id"])
    try:
        youtube.thumbnails().set(
            videoId=video_id,
            media_body=MediaFileUpload(str(thumb_path), mimetype="image/png"),
        ).execute()
    except Exception as exc:
        print(f"[compilation] Thumbnail upload warning: {exc}")

    return video_id


def main() -> None:
    load_dotenv(ROOT / ".env")

    parser = argparse.ArgumentParser(description="Weekly Hindi Documentary Marathon Compilation Builder")
    parser.add_argument("--count", type=int, default=4, help="Number of documentaries to merge (default: 4)")
    parser.add_argument("--min-minutes", type=float, default=5.0, help="Minimum duration per video in minutes")
    parser.add_argument("--from-youtube", action="store_true", help="Pull latest long videos directly from your YouTube channel")
    parser.add_argument("--channel-url", type=str, default=None, help="Public YouTube channel URL (e.g. https://www.youtube.com/@Handle)")
    parser.add_argument("--skip-upload", action="store_true", help="Build compilation locally without uploading")
    args = parser.parse_args()

    config = load_json(ROOT / "config.json", {})
    compiled_list = load_json(COMPILED_LOG_PATH, [])
    compiled_ids = set(compiled_list)

    run_id = datetime.now().strftime("%Y%m%d_%H%M%S")
    work_dir = ROOT / "build" / f"compilation_{run_id}"
    output_dir = ROOT / "output"
    work_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)

    if args.from_youtube:
        channel_url = (
            args.channel_url
            or os.getenv("YOUTUBE_CHANNEL_URL", "").strip()
            or str(config.get("youtube_channel_url", "")).strip()
        )
        parts = collect_youtube_videos(work_dir, compiled_ids, args.count, args.min_minutes, channel_url)
    else:
        parts = collect_local_videos(output_dir, compiled_ids, args.count, args.min_minutes)

    if len(parts) < 2:
        print(f"[compilation] Found only {len(parts)} uncompiled long video(s). Need at least 2 to build a marathon.")
        shutil.rmtree(work_dir, ignore_errors=True)
        return

    out_mp4 = output_dir / f"compilation_{run_id}.mp4"
    out_thumb = output_dir / f"compilation_{run_id}_thumbnail.png"

    width = int(config.get("video_width", 1920))
    height = int(config.get("video_height", 1080))
    fps = int(config.get("fps", 30))

    merged_mp4, chapters_text = merge_videos_with_fades(parts, work_dir, out_mp4, width, height, fps)
    total_mins = max(int(round(get_duration(merged_mp4) / 60)), 1)

    meta = generate_compilation_metadata(parts, chapters_text, total_mins, config)
    build_collage_thumbnail(parts, meta["thumb_headline"], meta["thumb_sub"], work_dir, out_thumb)

    if not args.skip_upload:
        video_id = upload_compilation(merged_mp4, out_thumb, meta, config)
        print(f"[compilation] Uploaded Marathon -> https://youtu.be/{video_id}")
        compiled_list.extend(p["id"] for p in parts if p["id"] not in compiled_ids)
        save_json(COMPILED_LOG_PATH, compiled_list)
    else:
        print(f"[compilation] --skip-upload enabled. Saved: {merged_mp4.name} & {out_thumb.name}")
        (output_dir / f"compilation_{run_id}_metadata.txt").write_text(
            f"TITLE:\n{meta['title']}\n\nDESCRIPTION:\n{meta['description']}\n\nTAGS:\n{', '.join(meta['tags'])}\n",
            encoding="utf-8",
        )

    shutil.rmtree(work_dir, ignore_errors=True)
    print(f"=== WEEKLY MARATHON DONE ({total_mins} min, {len(parts)} documentaries) ===")


if __name__ == "__main__":
    main()
