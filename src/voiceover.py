"""Stage 3: Expressive Hindi storyteller voiceover (Gemini Flash TTS Fenrir + ElevenLabs optional + Edge-TTS fallback) + xfade-aware ASS subtitles."""

import asyncio
import base64
import os
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import edge_tts
import requests


DEFAULT_GEMINI_TTS_MODELS = [
    "gemini-3.8-flash-lite-tts",
    "gemini-3.8-flash-tts",
]
DEFAULT_GEMINI_TTS_VOICE = "Fenrir"
DEFAULT_GEMINI_TTS_STYLE = (
    "Deep, dramatic, calm Hindi documentary storyteller with engaging cinematic cadence"
)


def get_media_duration(media_path: Path) -> float:
    cmd = [
        "ffprobe", "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        str(media_path),
    ]
    return float(subprocess.check_output(cmd, text=True).strip())


def _save_audio_bytes_as_mp3(audio_bytes: bytes, mime_type: str, out_mp3: Path) -> bool:
    """Convert WAV, MP3, or raw 24kHz s16le PCM bytes from Gemini TTS into a standard stereo MP3."""
    mime_lower = (mime_type or "").lower()
    is_wav = audio_bytes[:4] == b"RIFF" or "wav" in mime_lower
    is_mp3 = (
        audio_bytes[:3] == b"ID3"
        or audio_bytes[:2] in (b"\xff\xfb", b"\xff\xf3")
        or "mpeg" in mime_lower
        or "mp3" in mime_lower
    )

    if is_mp3:
        out_mp3.write_bytes(audio_bytes)
        return out_mp3.stat().st_size > 1000

    suffix = ".wav" if is_wav else ".pcm"
    tmp_path = out_mp3.with_suffix(f".tmp{suffix}")
    try:
        tmp_path.write_bytes(audio_bytes)
        if is_wav:
            cmd = [
                "ffmpeg", "-y", "-loglevel", "error",
                "-i", str(tmp_path),
                "-ar", "44100", "-ac", "2", "-b:a", "192k",
                str(out_mp3),
            ]
        else:
            # Raw 16-bit signed little-endian mono PCM at 24 kHz
            cmd = [
                "ffmpeg", "-y", "-loglevel", "error",
                "-f", "s16le", "-ar", "24000", "-ac", "1",
                "-i", str(tmp_path),
                "-ar", "44100", "-ac", "2", "-b:a", "192k",
                str(out_mp3),
            ]
        subprocess.run(cmd, check=True)
        return out_mp3.exists() and out_mp3.stat().st_size > 1000
    except Exception as exc:
        print(f"[voiceover] FFmpeg audio conversion error: {exc}")
        return False
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def _extract_inline_audio(data: Dict[str, Any]) -> Tuple[bytes, str]:
    candidates = data.get("candidates") or []
    for cand in candidates:
        parts = (cand.get("content") or {}).get("parts") or []
        for part in parts:
            inline = part.get("inlineData") or part.get("inline_data")
            if inline and inline.get("data"):
                raw = base64.b64decode(inline["data"])
                mime = inline.get("mimeType") or inline.get("mime_type") or ""
                return raw, mime
    return b"", ""


def _gemini_tts(
    text: str,
    out_path: Path,
    api_key: str,
    models: List[str],
    voice: str,
    style: str,
) -> str:
    """
    Generate speech using Gemini Flash TTS REST API.
    Returns: "ok", "quota" (all models hit 429), or "error".
    """
    headers = {
        "x-goog-api-key": api_key,
        "Content-Type": "application/json",
    }

    primary_payload = {
        "contents": [
            {
                "role": "user",
                "parts": [
                    {
                        "text": text,
                        "speechMetadata": {"style": style},
                    }
                ],
            }
        ],
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {
                "voiceConfig": {"voice": voice},
            },
        },
    }

    legacy_payload = {
        "contents": [
            {
                "role": "user",
                "parts": [{"text": text}],
            }
        ],
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {
                "voiceConfig": {
                    "prebuiltVoiceConfig": {"voiceName": voice},
                },
            },
        },
    }

    saw_quota = False
    for model in models:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        for attempt in range(2):
            payload = primary_payload if attempt == 0 else legacy_payload
            try:
                resp = requests.post(url, headers=headers, json=payload, timeout=60)
                if resp.status_code == 200:
                    audio_bytes, mime_type = _extract_inline_audio(resp.json())
                    if audio_bytes and _save_audio_bytes_as_mp3(audio_bytes, mime_type, out_path):
                        return "ok"
                    print(f"[voiceover] Gemini TTS ({model}) returned no audio payload.")
                    break

                if resp.status_code == 429:
                    saw_quota = True
                    if attempt == 0:
                        print(f"[voiceover] Gemini TTS ({model}) rate-limited (429); retrying in 4s...")
                        time.sleep(4)
                        continue
                    print(f"[voiceover] Gemini TTS ({model}) quota hit (429); trying next model.")
                    break

                if resp.status_code == 400 and attempt == 0:
                    continue

                print(f"[voiceover] Gemini TTS ({model}) HTTP {resp.status_code}: {resp.text[:180]}")
                break
            except Exception as exc:
                print(f"[voiceover] Gemini TTS ({model}) error: {exc}")
                break

    return "quota" if saw_quota else "error"


def _elevenlabs_tts(text: str, out_path: Path, api_key: str, voice_id: str) -> bool:
    try:
        resp = requests.post(
            f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}",
            headers={"xi-api-key": api_key, "Content-Type": "application/json"},
            json={
                "text": text,
                "model_id": "eleven_multilingual_v2",
                "voice_settings": {"stability": 0.45, "similarity_boost": 0.78, "style": 0.35},
            },
            timeout=45,
        )
        if resp.status_code == 200 and len(resp.content) > 1000:
            out_path.write_bytes(resp.content)
            return True
        print(f"[voiceover] ElevenLabs HTTP {resp.status_code}; switching to free Edge-TTS.")
    except Exception as exc:
        print(f"[voiceover] ElevenLabs error ({exc}); switching to free Edge-TTS.")
    return False


async def _edge_tts_one(text: str, out_path: Path, voice: str, rate: str, pitch: str) -> None:
    """Resilient Edge-TTS with retries and SwaraNeural fallback for GitHub Actions runners."""
    candidate_voices = []
    for v in (voice, "hi-IN-SwaraNeural", "hi-IN-MadhurNeural"):
        if v and v not in candidate_voices:
            candidate_voices.append(v)

    last_err: Optional[Exception] = None
    for v in candidate_voices:
        for attempt in range(1, 5):
            try:
                comm = edge_tts.Communicate(text=text, voice=v, rate=rate, pitch=pitch)
                await comm.save(str(out_path))
                if out_path.exists() and out_path.stat().st_size > 1000:
                    return
            except Exception as exc:
                last_err = exc
                wait_s = min(2 * attempt, 8)
                print(f"[voiceover] Edge-TTS ({v}) attempt {attempt}/4 failed ({exc}); retrying in {wait_s}s...")
                await asyncio.sleep(wait_s)
        print(f"[voiceover] Edge-TTS switching fallback voice after {v} failed...")

    raise RuntimeError(f"All Edge-TTS voices failed for {out_path.name}: {last_err}")


def _format_ass_time(seconds: float) -> str:
    seconds = max(seconds, 0.0)
    hrs = int(seconds // 3600)
    mins = int((seconds % 3600) // 60)
    secs = seconds % 60
    return f"{hrs}:{mins:02d}:{secs:05.2f}"


def _split_chunks(text: str, max_words: int = 8) -> List[str]:
    words = text.split()
    return [" ".join(words[i:i + max_words]) for i in range(0, len(words), max_words)] or [text]


def generate_voiceovers(
    beats: List[Dict[str, Any]],
    audio_dir: Path,
    config: Dict[str, Any],
) -> Path:
    audio_dir.mkdir(parents=True, exist_ok=True)
    edge_voice = config.get("edge_tts_voice", "hi-IN-SwaraNeural")
    edge_rate = config.get("edge_tts_rate", "-5%")
    edge_pitch = config.get("edge_tts_pitch", "-4Hz")
    xfade_d = float(config.get("xfade_duration", 0.45))

    provider = str(config.get("tts_provider", "auto")).strip().lower()
    gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
    gemini_models = config.get("gemini_tts_models", DEFAULT_GEMINI_TTS_MODELS)
    gemini_voice = config.get("gemini_tts_voice", DEFAULT_GEMINI_TTS_VOICE)
    gemini_style = config.get("gemini_tts_style", DEFAULT_GEMINI_TTS_STYLE)
    gemini_delay = float(config.get("gemini_tts_delay", 1.2))

    el_key = os.getenv("ELEVENLABS_API_KEY", "").strip()
    el_voice = os.getenv("ELEVENLABS_VOICE_ID", "pNInz6obpgDQGcFmaJgB").strip()

    use_gemini = bool(gemini_key) and provider in ("auto", "gemini")
    use_eleven = bool(el_key) and provider in ("auto", "elevenlabs")

    if use_gemini:
        print(f"[voiceover] Primary TTS: Gemini Flash TTS (voice={gemini_voice}, models={gemini_models})")
    elif use_eleven:
        print("[voiceover] Primary TTS: ElevenLabs")
    else:
        print(f"[voiceover] Primary TTS: Edge-TTS ({edge_voice})")

    async def _run_edge_batch(pending: List[Dict[str, Any]]):
        for beat in pending:
            await _edge_tts_one(beat["narration"], Path(beat["audio_path"]), edge_voice, edge_rate, edge_pitch)
            await asyncio.sleep(0.8)

    edge_queue: List[Dict[str, Any]] = []
    gemini_consecutive_errors = 0

    for beat in beats:
        idx = beat["beat_number"]
        out_mp3 = audio_dir / f"beat_{idx:03d}.mp3"
        beat["audio_path"] = str(out_mp3)
        print(f"[voiceover] Beat {idx:03d}/{len(beats)}...")

        if use_gemini:
            status = _gemini_tts(
                beat["narration"],
                out_mp3,
                gemini_key,
                gemini_models,
                gemini_voice,
                gemini_style,
            )
            if status == "ok":
                gemini_consecutive_errors = 0
                if gemini_delay > 0:
                    time.sleep(gemini_delay)
                continue
            elif status == "quota":
                print("[voiceover] Gemini TTS daily/minute quota exhausted; falling back to Edge-TTS for remaining beats.")
                use_gemini = False
            else:
                gemini_consecutive_errors += 1
                if gemini_consecutive_errors >= 3:
                    print("[voiceover] Gemini TTS failed 3 times in a row; falling back to Edge-TTS for remaining beats.")
                    use_gemini = False

        if use_eleven:
            if _elevenlabs_tts(beat["narration"], out_mp3, el_key, el_voice):
                continue
            use_eleven = False

        edge_queue.append(beat)

    if edge_queue:
        print(f"[voiceover] Generating {len(edge_queue)} beat(s) via Edge-TTS fallback...")
        asyncio.run(_run_edge_batch(edge_queue))

    # Calculate exact timeline timestamps accounting for xfade overlaps
    ass_lines = [
        "[Script Info]",
        "ScriptType: v4.00+",
        "PlayResX: 1920",
        "PlayResY: 1080",
        "WrapStyle: 0",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        "Style: Default,Noto Sans Devanagari,50,&H00EBF7FF,&H0000D7FF,&H000A0A0E,&HA0000000,1,0,0,0,100,100,0,0,1,4,2,2,110,110,64,1",
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]

    cursor = 0.0
    for i, beat in enumerate(beats):
        raw_dur = get_media_duration(Path(beat["audio_path"]))
        # Pad audio slightly so xfade overlap never clips spoken words
        pad = xfade_d + (0.45 if beat.get("is_chapter_start") else 0.15)
        beat_dur = max(round(raw_dur + pad, 3), 2.0)
        beat["raw_audio_duration"] = round(raw_dur, 3)
        beat["duration"] = beat_dur
        beat["start_time"] = round(cursor, 3)

        chunks = _split_chunks(beat["narration"], max_words=8)
        chunk_dur = raw_dur / max(len(chunks), 1)
        for c_idx, chunk in enumerate(chunks):
            c_start = cursor + c_idx * chunk_dur
            c_end = min(cursor + (c_idx + 1) * chunk_dur, cursor + raw_dur)
            safe = chunk.replace("{", "").replace("}", "").replace("\n", " ")
            ass_lines.append(
                f"Dialogue: 0,{_format_ass_time(c_start)},{_format_ass_time(c_end)},Default,,0,0,0,,{safe}"
            )

        # Next beat starts xfade_d earlier because every transition overlaps by xfade_d
        if i < len(beats) - 1:
            cursor += (beat_dur - xfade_d)
        else:
            cursor += beat_dur

    print(f"[voiceover] Estimated total documentary runtime: {cursor / 60:.1f} minutes")
    ass_path = audio_dir / "subtitles.ass"
    ass_path.write_text("\n".join(ass_lines), encoding="utf-8")
    return ass_path
