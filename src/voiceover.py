"""Stage 3: Expressive Hindi storyteller voiceover (ElevenLabs optional + Free Edge-TTS) + xfade-aware ASS subtitles."""

import asyncio
import os
import subprocess
from pathlib import Path
from typing import Any, Dict, List
import edge_tts
import requests


def get_media_duration(media_path: Path) -> float:
    cmd = [
        "ffprobe", "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        str(media_path),
    ]
    return float(subprocess.check_output(cmd, text=True).strip())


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
   async def _edge_tts_one(text: str, out_path: Path, voice: str, rate: str, pitch: str) -> None:
    fallback_voices = [voice, voice, "hi-IN-SwaraNeural", "en-IN-PrabhatNeural"]
    last_err = None
    for attempt, v in enumerate(fallback_voices, start=1):
        try:
            comm = edge_tts.Communicate(text=text, voice=v, rate=rate, pitch=pitch)
            await comm.save(str(out_path))
            if out_path.exists() and out_path.stat().st_size > 500:
                return
        except Exception as exc:
            last_err = exc
            wait_s = attempt * 3
            print(f"[voiceover] Edge-TTS retry {attempt}/4 ({v}) in {wait_s}s: {exc}")
            await asyncio.sleep(wait_s)
    raise RuntimeError(f"Edge-TTS failed after 4 retries: {last_err}")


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
    voice = config.get("edge_tts_voice", "hi-IN-MadhurNeural")
    rate = config.get("edge_tts_rate", "-5%")
    pitch = config.get("edge_tts_pitch", "-4Hz")
    xfade_d = float(config.get("xfade_duration", 0.45))

    el_key = os.getenv("ELEVENLABS_API_KEY", "").strip()
    el_voice = os.getenv("ELEVENLABS_VOICE_ID", "pNInz6obpgDQGcFmaJgB").strip()
    use_eleven = bool(el_key) and config.get("tts_provider", "auto") != "edge"

   async def _run_edge_batch(pending: List[Dict[str, Any]]):
        for beat in pending:
            await _edge_tts_one(beat["narration"], Path(beat["audio_path"]), voice, rate, pitch)
            await asyncio.sleep(0.8)
    edge_queue = []
    for beat in beats:
        idx = beat["beat_number"]
        out_mp3 = audio_dir / f"beat_{idx:03d}.mp3"
        beat["audio_path"] = str(out_mp3)
        print(f"[voiceover] Beat {idx:03d}/{len(beats)}...")

        if use_eleven:
            if _elevenlabs_tts(beat["narration"], out_mp3, el_key, el_voice):
                continue
            use_eleven = False
        edge_queue.append(beat)

    if edge_queue:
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
