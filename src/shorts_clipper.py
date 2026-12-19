"""Auto Viral Shorts Clipper & Scheduled Uploader for Viral Hindi Documentary Bot V3.

Extracts 2-3 high-retention 30-55s vertical (9:16) Shorts directly from the
just-rendered 16:9 documentary MP4 + beat timeline, burns Hindi ASS subtitles
and a top hook banner, and uploads/schedules them on the same YouTube channel
via YouTube Data API v3 (linking back to the full documentary).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload


DEFAULT_GEMINI_MODELS = [
    "gemini-3.5-flash-lite",
    "gemini-2.5-flash-lite",
    "gemini-3.8-flash",
]
YOUTUBE_UPLOAD_SCOPE = ["https://www.googleapis.com/auth/youtube.upload"]


def _format_ass_time(seconds: float) -> str:
    seconds = max(seconds, 0.0)
    hrs = int(seconds // 3600)
    mins = int((seconds % 3600) // 60)
    secs = seconds % 60
    return f"{hrs}:{mins:02d}:{secs:05.2f}"


def _escape_ass_text(text: str) -> str:
    return (
        text.replace("\\", r"\\")
        .replace("{", "")
        .replace("}", "")
        .replace("\n", " ")
        .strip()
    )


def _split_chunks(text: str, max_words: int = 5) -> List[str]:
    words = text.split()
    return [" ".join(words[i : i + max_words]) for i in range(0, len(words), max_words)] or [text]


def _escape_ffmpeg_filter_path(path: Path) -> str:
    """Escape a filesystem path for FFmpeg's ass=/subtitles= filter on Linux & Windows."""
    raw = str(path.resolve()).replace("\\", "/")
    raw = raw.replace(":", r"\:").replace("'", r"\'")
    return raw


def _extract_json_block(raw_text: str) -> Any:
    text = raw_text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r"(\[.*\]|\{.*\})", text, flags=re.DOTALL)
        if match:
            return json.loads(match.group(1))
        raise


def _call_gemini_json(prompt: str, api_key: str, models: List[str]) -> Optional[Any]:
    headers = {
        "x-goog-api-key": api_key,
        "Content-Type": "application/json",
    }
    payload = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.4,
            "responseMimeType": "application/json",
        },
    }

    for model in models:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        for attempt in range(2):
            try:
                resp = requests.post(url, headers=headers, json=payload, timeout=60)
                if resp.status_code == 200:
                    data = resp.json()
                    parts = (
                        ((data.get("candidates") or [{}])[0].get("content") or {}).get("parts")
                        or []
                    )
                    text = "".join(p.get("text", "") for p in parts)
                    if text.strip():
                        return _extract_json_block(text)
                elif resp.status_code in (429, 503):
                    wait_s = 4 * (attempt + 1)
                    print(f"[shorts] Gemini {model} HTTP {resp.status_code}; retrying in {wait_s}s...")
                    time.sleep(wait_s)
                    continue
                else:
                    print(f"[shorts] Gemini {model} HTTP {resp.status_code}: {resp.text[:160]}")
                    break
            except Exception as exc:
                print(f"[shorts] Gemini {model} error: {exc}")
                break
    return None


def _beat_end_time(beat: Dict[str, Any]) -> float:
    return float(beat.get("start_time", 0.0)) + float(
        beat.get("raw_audio_duration", beat.get("duration", 6.0))
    )


def _fallback_select_clips(
    beats: List[Dict[str, Any]],
    topic_title: str,
    num_shorts: int,
    min_sec: float,
    max_sec: float,
) -> List[Dict[str, Any]]:
    """Deterministic fallback if Gemini fails: pick well-spaced 35-52s beat windows."""
    if not beats:
        return []

    total = len(beats)
    # Candidate anchor positions across the documentary (opening hook, mid climax, late twist)
    anchors = [0, max(0, total // 3), max(0, (2 * total) // 3)]
    clips: List[Dict[str, Any]] = []
    used_ranges: List[Tuple[int, int]] = []

    for idx, anchor in enumerate(anchors):
        if len(clips) >= num_shorts:
            break
        start_i = anchor
        end_i = start_i
        start_t = float(beats[start_i].get("start_time", 0.0))

        while end_i + 1 < total:
            next_end_t = _beat_end_time(beats[end_i + 1])
            if next_end_t - start_t > max_sec:
                break
            end_i += 1
            if next_end_t - start_t >= min_sec + 8:
                break

        dur = _beat_end_time(beats[end_i]) - start_t
        if dur < 15.0:
            continue
        if any(not (end_i < a or start_i > b) for a, b in used_ranges):
            continue

        used_ranges.append((start_i, end_i))
        part_num = len(clips) + 1
        clips.append(
            {
                "start_beat": int(beats[start_i]["beat_number"]),
                "end_beat": int(beats[end_i]["beat_number"]),
                "hook_banner": "इतिहास का चौंकाने वाला रहस्य!",
                "title": f"{topic_title[:68]} | Part {part_num} #Shorts",
                "description": (
                    f"{topic_title} का सबसे चौंकाने वाला हिस्सा!\n\n"
                    "#Shorts #IndianHistory #HindiDocumentary #HistoryFacts"
                ),
                "tags": [
                    "Shorts",
                    "Indian History",
                    "Hindi Documentary",
                    "History Facts",
                    "Ancient India",
                ],
            }
        )
    return clips


def select_viral_hooks(
    beats: List[Dict[str, Any]],
    topic_title: str,
    config: Dict[str, Any],
) -> List[Dict[str, Any]]:
    """Use Gemini to identify the top non-overlapping 30-55s viral hook windows."""
    num_shorts = int(config.get("num_shorts", 3))
    min_sec = float(config.get("shorts_min_duration", 28.0))
    max_sec = float(config.get("shorts_max_duration", 55.0))
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    models = config.get("shorts_gemini_models") or config.get("gemini_models") or DEFAULT_GEMINI_MODELS

    beat_by_num = {int(b["beat_number"]): b for b in beats if "beat_number" in b}
    if not beat_by_num:
        return []

    if not api_key:
        print("[shorts] GEMINI_API_KEY missing; using deterministic clip selection.")
        return _fallback_select_clips(beats, topic_title, num_shorts, min_sec, max_sec)

    timeline_lines = []
    for b in beats:
        bnum = int(b["beat_number"])
        st = float(b.get("start_time", 0.0))
        et = _beat_end_time(b)
        narration = str(b.get("narration", "")).replace("\n", " ").strip()
        timeline_lines.append(f"[{bnum}] {st:.1f}s-{et:.1f}s: {narration}")

    prompt = f"""You are a viral YouTube Shorts editor for a Hindi history documentary channel.
Documentary Topic: {topic_title}

Below is the timestamped narration timeline of the full documentary (each line is [beat_number] start-end: Hindi narration):
{chr(10).join(timeline_lines)}

TASK:
Pick the top {num_shorts} NON-OVERLAPPING, highest-retention vertical Shorts clips from this documentary.
Rules:
1. Each clip MUST be a contiguous range of beats from `start_beat` to `end_beat` whose total duration is between {int(min_sec)} and {int(max_sec)} seconds (strictly under 57 seconds).
2. Prioritize beats that open with a strong curiosity, shock, mystery, or dramatic twist in the first 3 seconds, and end on a satisfying punchline or cliffhanger.
3. `hook_banner`: 3 to 6 punchy Hindi words for the top banner overlay (no emojis).
4. `title`: Catchy Hindi/Hinglish YouTube Shorts title under 85 characters, ending with `#Shorts`.
5. `description`: 2-line intriguing Hindi description with `#Shorts #HindiDocumentary #IndianHistory`.
6. `tags`: 8 relevant Hindi/English YouTube tags.

Return ONLY a JSON array of objects with exact keys:
[
  {{
    "start_beat": 1,
    "end_beat": 4,
    "hook_banner": "string",
    "title": "string",
    "description": "string",
    "tags": ["string"]
  }}
]
"""

    raw = _call_gemini_json(prompt, api_key, models)
    if not isinstance(raw, list):
        print("[shorts] Gemini did not return a JSON list; falling back to deterministic selection.")
        return _fallback_select_clips(beats, topic_title, num_shorts, min_sec, max_sec)

    validated: List[Dict[str, Any]] = []
    used_windows: List[Tuple[float, float]] = []

    for item in raw:
        if len(validated) >= num_shorts or not isinstance(item, dict):
            continue
        try:
            sb = int(item["start_beat"])
            eb = int(item["end_beat"])
        except (KeyError, TypeError, ValueError):
            continue

        if sb not in beat_by_num or eb not in beat_by_num or eb < sb:
            continue

        start_t = float(beat_by_num[sb].get("start_time", 0.0))
        end_t = _beat_end_time(beat_by_num[eb])
        dur = end_t - start_t

        # Trim end_beat if slightly over YouTube Shorts 58s safe limit
        while dur > 57.5 and eb > sb:
            eb -= 1
            if eb in beat_by_num:
                end_t = _beat_end_time(beat_by_num[eb])
                dur = end_t - start_t

        if dur < 15.0 or dur > 58.0:
            continue

        # Skip overlapping windows
        if any(not (end_t <= a or start_t >= b) for a, b in used_windows):
            continue

        used_windows.append((start_t, end_t))
        title = str(item.get("title") or f"{topic_title[:70]} #Shorts").strip()
        if "#shorts" not in title.lower():
            title = f"{title[:88]} #Shorts"

        validated.append(
            {
                "start_beat": sb,
                "end_beat": eb,
                "hook_banner": str(item.get("hook_banner") or "इतिहास का बड़ा रहस्य!").strip()[:60],
                "title": title[:98],
                "description": str(item.get("description") or "").strip(),
                "tags": [str(t).strip() for t in (item.get("tags") or []) if str(t).strip()][:12],
            }
        )

    if not validated:
        return _fallback_select_clips(beats, topic_title, num_shorts, min_sec, max_sec)
    return validated


def _write_short_ass(
    clip_beats: List[Dict[str, Any]],
    clip_start_time: float,
    clip_duration: float,
    hook_banner: str,
    cta_text: str,
    ass_path: Path,
) -> Path:
    """Create a 1080x1920 ASS subtitle file with top hook banner, animated captions & bottom CTA."""
    lines = [
        "[Script Info]",
        "ScriptType: v4.00+",
        "PlayResX: 1080",
        "PlayResY: 1920",
        "WrapStyle: 0",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        # Top viral hook banner (Gold text, thick dark outline, top-center)
        "Style: HookBanner,Noto Sans Devanagari,64,&H0000D7FF,&H00FFFFFF,&H000A0A0E,&HB4000000,1,0,0,0,100,100,0,0,1,5,3,8,70,70,220,1",
        # Main Shorts captions (Bright white/warm yellow, lower-middle safe zone above Shorts UI)
        "Style: Caption,Noto Sans Devanagari,56,&H00FFFFFF,&H0000D7FF,&H000A0A0E,&HA0000000,1,0,0,0,100,100,0,0,1,4,2,2,80,80,430,1",
        # Bottom CTA pointing to full video
        "Style: FooterCTA,Noto Sans Devanagari,38,&H00E0E0E0,&H00FFFFFF,&H000A0A0E,&H96000000,1,0,0,0,100,100,0,0,1,3,1,2,80,80,290,1",
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]

    end_ts = _format_ass_time(clip_duration)
    if hook_banner:
        lines.append(
            f"Dialogue: 1,0:00:00.00,{end_ts},HookBanner,,0,0,0,,{_escape_ass_text(hook_banner)}"
        )
    if cta_text:
        lines.append(
            f"Dialogue: 1,0:00:00.00,{end_ts},FooterCTA,,0,0,0,,{_escape_ass_text(cta_text)}"
        )

    for b in clip_beats:
        b_start = max(float(b.get("start_time", 0.0)) - clip_start_time, 0.0)
        raw_dur = float(b.get("raw_audio_duration", b.get("duration", 4.0)))
        narration = str(b.get("narration", "")).strip()
        if not narration:
            continue

        chunks = _split_chunks(narration, max_words=5)
        chunk_dur = raw_dur / max(len(chunks), 1)
        for idx, chunk in enumerate(chunks):
            c_start = b_start + idx * chunk_dur
            c_end = min(b_start + (idx + 1) * chunk_dur, clip_duration)
            if c_end <= c_start:
                continue
            lines.append(
                f"Dialogue: 0,{_format_ass_time(c_start)},{_format_ass_time(c_end)},Caption,,0,0,0,,{_escape_ass_text(chunk)}"
            )

    ass_path.write_text("\n".join(lines), encoding="utf-8")
    return ass_path


def _render_vertical_short(
    source_video: Path,
    start_sec: float,
    duration_sec: float,
    ass_path: Path,
    out_mp4: Path,
    crop_mode: str = "letterbox_blur",
) -> Path:
    """Cut clip from 16:9 documentary and render as 1080x1920 9:16 YouTube Short."""
    ass_escaped = _escape_ffmpeg_filter_path(ass_path)

    if crop_mode == "center_crop":
        vf = (
            f"crop=ih*9/16:ih,scale=1080:1920:flags=lanczos,"
            f"setsar=1,ass='{ass_escaped}'"
        )
        cmd = [
            "ffmpeg", "-y", "-loglevel", "error",
            "-ss", f"{start_sec:.3f}",
            "-i", str(source_video),
            "-t", f"{duration_sec:.3f}",
            "-vf", vf,
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
            "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k", "-ar", "44100",
            "-movflags", "+faststart",
            str(out_mp4),
        ]
    elif crop_mode == "black_bars":
        vf = (
            f"scale=1080:1920:force_original_aspect_ratio=decrease,"
            f"pad=1080:1920:(ow-iw)/2:(oh-ih)/2:color=black,"
            f"setsar=1,ass='{ass_escaped}'"
        )
        cmd = [
            "ffmpeg", "-y", "-loglevel", "error",
            "-ss", f"{start_sec:.3f}",
            "-i", str(source_video),
            "-t", f"{duration_sec:.3f}",
            "-vf", vf,
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
            "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k", "-ar", "44100",
            "-movflags", "+faststart",
            str(out_mp4),
        ]
    else:
        # Default "letterbox_blur": darkened blurred 9:16 backdrop + crisp centered 16:9 documentary
        filter_complex = (
            "[0:v]split=2[bg][fg];"
            "[bg]scale=1080:1920:force_original_aspect_ratio=increase,"
            "crop=1080:1920,boxblur=25:10,eq=brightness=-0.18:saturation=0.85[bg_blur];"
            "[fg]scale=1080:-2:flags=lanczos[fg_scaled];"
            f"[bg_blur][fg_scaled]overlay=(W-w)/2:(H-h)/2,setsar=1,ass='{ass_escaped}'[vout]"
        )
        cmd = [
            "ffmpeg", "-y", "-loglevel", "error",
            "-ss", f"{start_sec:.3f}",
            "-i", str(source_video),
            "-t", f"{duration_sec:.3f}",
            "-filter_complex", filter_complex,
            "-map", "[vout]",
            "-map", "0:a:0?",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
            "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k", "-ar", "44100",
            "-movflags", "+faststart",
            str(out_mp4),
        ]

    subprocess.run(cmd, check=True)
    if not out_mp4.exists() or out_mp4.stat().st_size < 10_000:
        raise RuntimeError(f"FFmpeg produced empty Short file: {out_mp4}")
    return out_mp4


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


def _upload_short_to_youtube(
    video_path: Path,
    title: str,
    description: str,
    tags: List[str],
    category_id: str,
    privacy_status: str,
    publish_at_iso: Optional[str] = None,
) -> str:
    youtube = _get_youtube_service()

    status_obj: Dict[str, Any] = {
        "selfDeclaredMadeForKids": False,
    }
    if publish_at_iso:
        # YouTube Data API v3 requires privacyStatus="private" when publishAt is set;
        # YouTube automatically switches it to Public at publishAt.
        status_obj["privacyStatus"] = "private"
        status_obj["publishAt"] = publish_at_iso
    else:
        status_obj["privacyStatus"] = privacy_status

    body = {
        "snippet": {
            "title": title[:100],
            "description": description[:4900],
            "tags": tags[:15],
            "categoryId": str(category_id),
            "defaultLanguage": "hi",
            "defaultAudioLanguage": "hi",
        },
        "status": status_obj,
    }

    media = MediaFileUpload(str(video_path), chunksize=-1, resumable=True, mimetype="video/mp4")
    request = youtube.videos().insert(part="snippet,status", body=body, media_body=media)

    response = None
    while response is None:
        _, response = request.next_chunk()
    return str(response["id"])


def generate_and_upload_shorts(
    long_video_path: Path,
    beats: List[Dict[str, Any]],
    topic_title: str,
    work_dir: Path,
    config: Dict[str, Any],
    long_video_id: Optional[str] = None,
    skip_upload: bool = False,
) -> List[Dict[str, Any]]:
    """
    Main entry point to call right after the long documentary finishes rendering/uploading.
    Returns a list of dicts with local path, clip metadata, and uploaded YouTube Short ID.
    """
    if not config.get("enable_auto_shorts", True):
        print("[shorts] Auto-Shorts disabled in config.json; skipping.")
        return []

    source_video = Path(long_video_path)
    if not source_video.exists():
        print(f"[shorts] Source documentary not found: {source_video}")
        return []

    shorts_dir = Path(work_dir) / "shorts"
    shorts_dir.mkdir(parents=True, exist_ok=True)

    print(f"[shorts] Selecting viral hooks from {len(beats)} beats...")
    selected = select_viral_hooks(beats, topic_title, config)
    if not selected:
        print("[shorts] No valid Short clips selected.")
        return []

    beat_by_num = {int(b["beat_number"]): b for b in beats if "beat_number" in b}
    crop_mode = str(config.get("shorts_crop_mode", "letterbox_blur")).strip().lower()
    cta_text = str(config.get("shorts_cta_text", "पूरी डॉक्यूमेंट्री चैनल पर देखें")).strip()
    schedule_offsets = config.get("shorts_schedule_hours_offset", [2, 10, 18])

    yt_cfg = config.get("youtube", {}) if isinstance(config.get("youtube"), dict) else {}
    privacy_status = str(
        config.get("shorts_privacy_status")
        or yt_cfg.get("privacy_status")
        or config.get("privacy_status", "public")
    ).strip().lower()
    category_id = str(yt_cfg.get("category_id") or config.get("category_id", "27"))

    results: List[Dict[str, Any]] = []
    now_utc = datetime.now(timezone.utc)

    for idx, clip in enumerate(selected, start=1):
        try:
            sb = clip["start_beat"]
            eb = clip["end_beat"]
            clip_beats = [
                beat_by_num[n]
                for n in sorted(beat_by_num.keys())
                if sb <= n <= eb
            ]
            if not clip_beats:
                continue

            start_sec = float(clip_beats[0].get("start_time", 0.0))
            end_sec = _beat_end_time(clip_beats[-1])
            duration_sec = min(max(end_sec - start_sec, 10.0), 57.5)

            ass_path = shorts_dir / f"short_{idx:02d}.ass"
            out_mp4 = shorts_dir / f"short_{idx:02d}.mp4"

            _write_short_ass(
                clip_beats=clip_beats,
                clip_start_time=start_sec,
                clip_duration=duration_sec,
                hook_banner=clip["hook_banner"],
                cta_text=cta_text,
                ass_path=ass_path,
            )

            print(
                f"[shorts] Rendering Short #{idx} (beats {sb}-{eb}, "
                f"{start_sec:.1f}s -> {start_sec + duration_sec:.1f}s, mode={crop_mode})..."
            )
            _render_vertical_short(
                source_video=source_video,
                start_sec=start_sec,
                duration_sec=duration_sec,
                ass_path=ass_path,
                out_mp4=out_mp4,
                crop_mode=crop_mode,
            )

            full_desc = clip["description"]
            if long_video_id:
                full_desc = (
                    f"{full_desc}\n\n"
                    f"पूरा वीडियो यहाँ देखें: https://youtu.be/{long_video_id}"
                ).strip()

            short_yt_id = None
            publish_at_iso = None

            if not skip_upload:
                # Drip-schedule Shorts only when channel privacy is public and offsets are provided
                if (
                    privacy_status == "public"
                    and isinstance(schedule_offsets, list)
                    and idx - 1 < len(schedule_offsets)
                    and float(schedule_offsets[idx - 1]) > 0
                ):
                    hours = float(schedule_offsets[idx - 1])
                    publish_dt = now_utc + timedelta(hours=hours)
                    publish_at_iso = publish_dt.strftime("%Y-%m-%dT%H:%M:%SZ")

                print(
                    f"[shorts] Uploading Short #{idx}: {clip['title']}"
                    + (f" (scheduled: {publish_at_iso})" if publish_at_iso else f" ({privacy_status})")
                )
                short_yt_id = _upload_short_to_youtube(
                    video_path=out_mp4,
                    title=clip["title"],
                    description=full_desc,
                    tags=clip["tags"],
                    category_id=category_id,
                    privacy_status=privacy_status,
                    publish_at_iso=publish_at_iso,
                )
                print(f"[shorts] Uploaded Short #{idx} -> https://youtube.com/shorts/{short_yt_id}")
                time.sleep(3)

            results.append(
                {
                    "index": idx,
                    "mp4_path": str(out_mp4),
                    "title": clip["title"],
                    "start_sec": round(start_sec, 2),
                    "duration_sec": round(duration_sec, 2),
                    "youtube_id": short_yt_id,
                    "publish_at": publish_at_iso,
                }
            )
        except Exception as exc:
            print(f"[shorts] Short #{idx} failed (continuing without breaking main run): {exc}")

    return results
