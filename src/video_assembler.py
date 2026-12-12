"""Stage 5 (V3): Real-motion stock + AI art + moving embers overlay + chapter-batched smooth xfade transitions."""

import subprocess
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List

XFADE_TYPES = ["dissolve", "smoothleft", "fadeblack", "smoothright", "dissolve", "wipeleft"]


def _run(cmd: List[str]) -> None:
    subprocess.run(cmd, check=True)


def _probe_duration(path: Path) -> float:
    out = subprocess.check_output([
        "ffprobe", "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        str(path),
    ], text=True).strip()
    return float(out)


def format_chapter_timestamp(seconds: float) -> str:
    total = int(max(seconds, 0))
    mins, secs = divmod(total, 60)
    hrs, mins = divmod(mins, 60)
    return f"{hrs}:{mins:02d}:{secs:02d}" if hrs > 0 else f"{mins:02d}:{secs:02d}"


def build_chapters_text(beats: List[Dict[str, Any]]) -> str:
    lines = ["Chapters:"]
    seen = set()
    for b in beats:
        chap = b.get("chapter", "").strip()
        if chap and chap not in seen:
            seen.add(chap)
            lines.append(f"{format_chapter_timestamp(b['start_time'])} {chap}")
    return "\n".join(lines)


def _image_camera_vf(move: str, frames: int, width: int, height: int, fps: int) -> str:
    """Smooth supersampled camera motion (4K internal scale eliminates zoompan micro-jitter)."""
    if move == "zoom_in":
        z = f"min(1.0+0.10*on/{frames},1.10)"
        x = "iw/2-(iw/zoom/2)"
        y = "ih/2-(ih/zoom/2)"
    elif move == "zoom_out":
        z = f"max(1.10-0.10*on/{frames},1.0)"
        x = "iw/2-(iw/zoom/2)"
        y = "ih/2-(ih/zoom/2)"
    elif move == "pan_right":
        z = "1.12"
        x = f"(iw-iw/zoom)*on/{frames}"
        y = "ih/2-(ih/zoom/2)"
    elif move == "pan_left":
        z = "1.12"
        x = f"(iw-iw/zoom)*(1-on/{frames})"
        y = "ih/2-(ih/zoom/2)"
    elif move == "dramatic_push":
        z = f"min(1.0+0.14*on/{frames},1.14)"
        x = "iw/2-(iw/zoom/2)"
        y = "ih*0.44-(ih/zoom/2)"
    else:
        z = f"min(1.04+0.07*on/{frames},1.11)"
        x = f"(iw-iw/zoom)*(0.25+0.5*on/{frames})"
        y = "ih/2-(ih/zoom/2)"

    return (
        f"scale={width*2}:{height*2}:flags=lanczos,"
        f"zoompan=z='{z}':x='{x}':y='{y}':d={frames}:s={width}x{height}:fps={fps},"
        f"eq=contrast=1.06:saturation=1.08:brightness=-0.02,"
        f"vignette=PI/4,format=yuv420p"
    )


def _render_single_beat(
    beat: Dict[str, Any],
    clip_mp4: Path,
    width: int,
    height: int,
    fps: int,
    preset: str,
) -> Path:
    idx = beat["beat_number"]
    dur = float(beat["duration"])
    frames = max(int(round(dur * fps)), fps)
    media_path = Path(beat["media_path"])
    audio_mp3 = Path(beat["audio_path"])
    kind = beat.get("resolved_media_kind", "image")

    if kind == "video":
        print(f"[assembler] Beat {idx:03d} ({dur:.1f}s, REAL HD STOCK VIDEO)...")
        vf = (
            f"scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},fps={fps},"
            f"eq=contrast=1.08:saturation=1.05:brightness=-0.04,"
            f"vignette=PI/4,format=yuv420p"
        )
        _run([
            "ffmpeg", "-y",
            "-stream_loop", "-1",
            "-i", str(media_path),
            "-i", str(audio_mp3),
            "-map", "0:v:0", "-map", "1:a:0",
            "-vf", vf,
            "-af", f"apad=whole_dur={dur:.3f}",
            "-t", f"{dur:.3f}",
            "-c:v", "libx264", "-preset", preset, "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
            str(clip_mp4),
        ])
    else:
        print(f"[assembler] Beat {idx:03d} ({dur:.1f}s, AI ART + {beat['camera_move']})...")
        vf = _image_camera_vf(beat["camera_move"], frames, width, height, fps)
        _run([
            "ffmpeg", "-y",
            "-loop", "1",
            "-i", str(media_path),
            "-i", str(audio_mp3),
            "-vf", vf,
            "-af", f"apad=whole_dur={dur:.3f}",
            "-t", f"{dur:.3f}",
            "-c:v", "libx264", "-preset", preset, "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
            str(clip_mp4),
        ])
    return clip_mp4


def stitch_with_xfade(
    clips: List[Path],
    out_mp4: Path,
    xfade_d: float,
    preset: str,
    transitions: List[str],
) -> Path:
    """Stitch a batch of clips using smooth FFmpeg xfade (video) + acrossfade (audio)."""
    if len(clips) == 1:
        _run(["ffmpeg", "-y", "-i", str(clips[0]), "-c", "copy", str(out_mp4)])
        return out_mp4

    durations = [_probe_duration(c) for c in clips]
    cmd = ["ffmpeg", "-y"]
    for c in clips:
        cmd.extend(["-i", str(c)])

    v_filters = []
    a_filters = []

    # Normalize timebases so xfade never complains
    for i in range(len(clips)):
        v_filters.append(f"[{i}:v]settb=AVTB,fps=30,format=yuv420p[v_in{i}]")
        a_filters.append(f"[{i}:a]aformat=sample_rates=48000:channel_layouts=stereo[a_in{i}]")

    cum_dur = durations[0]
    prev_v = "v_in0"
    prev_a = "a_in0"

    for i in range(1, len(clips)):
        offset = max(cum_dur - xfade_d, 0.1)
        trans = transitions[(i - 1) % len(transitions)]
        next_v = f"vx{i}"
        next_a = f"ax{i}"
        v_filters.append(
            f"[{prev_v}][v_in{i}]xfade=transition={trans}:duration={xfade_d:.3f}:offset={offset:.3f}[{next_v}]"
        )
        a_filters.append(
            f"[{prev_a}][a_in{i}]acrossfade=d={xfade_d:.3f}:c1=tri:c2=tri[{next_a}]"
        )
        cum_dur = offset + durations[i]
        prev_v = next_v
        prev_a = next_a

    filter_complex = ";".join(v_filters + a_filters)
    cmd.extend([
        "-filter_complex", filter_complex,
        "-map", f"[{prev_v}]",
        "-map", f"[{prev_a}]",
        "-c:v", "libx264", "-preset", preset, "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k",
        str(out_mp4),
    ])
    _run(cmd)
    return out_mp4


def assemble_documentary_v3(
    beats: List[Dict[str, Any]],
    ass_path: Path,
    embers_mp4: Path,
    clips_dir: Path,
    output_mp4: Path,
    config: Dict[str, Any],
    project_root: Path,
) -> Path:
    clips_dir.mkdir(parents=True, exist_ok=True)
    output_mp4.parent.mkdir(parents=True, exist_ok=True)

    width = int(config.get("video_width", 1920))
    height = int(config.get("video_height", 1080))
    fps = int(config.get("fps", 30))
    preset = config.get("ffmpeg_preset", "fast")
    xfade_d = float(config.get("xfade_duration", 0.45))

    # 1. Render every beat clip and group by chapter (RAM-safe xfade batching!)
    chapter_groups: Dict[int, List[Path]] = defaultdict(list)
    for beat in beats:
        clip_path = clips_dir / f"beat_{beat['beat_number']:03d}.mp4"
        _render_single_beat(beat, clip_path, width, height, fps, preset)
        chapter_groups[int(beat.get("chapter_number", 1))].append(clip_path)

    # 2. Stitch each chapter internally with smooth xfade transitions
    chapter_mp4s: List[Path] = []
    for ch_num in sorted(chapter_groups.keys()):
        ch_out = clips_dir / f"chapter_{ch_num:02d}.mp4"
        print(f"[assembler] Stitching Chapter {ch_num} with smooth xfade transitions...")
        stitch_with_xfade(chapter_groups[ch_num], ch_out, xfade_d, preset, XFADE_TYPES)
        chapter_mp4s.append(ch_out)

    # 3. Stitch all chapters together with dramatic fadeblack xfade
    master_raw = clips_dir / "master_xfade.mp4"
    print(f"[assembler] Joining {len(chapter_mp4s)} chapters into master documentary...")
    stitch_with_xfade(chapter_mp4s, master_raw, xfade_d, preset, ["fadeblack"])

    # 4. Final Polish Pass: Moving Golden Embers/Dust Overlay + Subtitles + Documentary BGM
    use_embers = bool(config.get("enable_embers_overlay", True)) and embers_mp4.exists()
    enable_subs = bool(config.get("enable_subtitles", True)) and ass_path.exists()
    bgm_rel = config.get("bgm_path", "assets/bgm.mp3")
    bgm_file = (project_root / bgm_rel) if bgm_rel else None
    has_bgm = bgm_file is not None and bgm_file.exists()

    cmd = ["ffmpeg", "-y", "-i", str(master_raw)]
    in_idx = 1
    embers_idx = None
    bgm_idx = None

    if use_embers:
        cmd.extend(["-stream_loop", "-1", "-i", str(embers_mp4)])
        embers_idx = in_idx
        in_idx += 1

    if has_bgm:
        cmd.extend(["-stream_loop", "-1", "-i", str(bgm_file)])
        bgm_idx = in_idx
        in_idx += 1

    filters = []
    v_label = "0:v"
    a_label = "0:a"

    if use_embers:
        opacity = float(config.get("embers_opacity", 0.42))
        filters.append(f"[{embers_idx}:v]format=gbrp[emb];[0:v]format=gbrp[base];[base][emb]blend=all_mode=screen:all_opacity={opacity}:shortest=1,format=yuv420p[v_emb]")
        v_label = "v_emb"

    if enable_subs:
        escaped_ass = ass_path.resolve().as_posix().replace(":", "\\:")
        in_v = f"[{v_label}]" if v_label != "0:v" else "[0:v]"
        filters.append(f"{in_v}ass='{escaped_ass}'[v_final]")
        v_label = "v_final"

    if has_bgm:
        vol = float(config.get("bgm_volume", 0.14))
        filters.append(f"[{bgm_idx}:a]volume={vol}[bgm];[0:a][bgm]amix=inputs=2:duration=first:dropout_transition=2[a_final]")
        a_label = "a_final"

    if filters:
        cmd.extend(["-filter_complex", ";".join(filters)])
        cmd.extend(["-map", f"[{v_label}]" if v_label != "0:v" else "0:v"])
        cmd.extend(["-map", f"[{a_label}]" if a_label != "0:a" else "0:a"])
        cmd.extend([
            "-c:v", "libx264" if v_label != "0:v" else "copy",
            "-preset", preset,
            "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k",
            "-shortest",
            str(output_mp4),
        ])
        print("[assembler] Finalizing moving embers overlay + subtitles + BGM mix...")
        _run(cmd)
    else:
        master_raw.replace(output_mp4)

    print(f"[assembler] V3 Viral Documentary READY -> {output_mp4}")
    return output_mp4
