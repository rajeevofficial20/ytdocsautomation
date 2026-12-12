"""Procedural moving golden dust & glowing fire embers overlay (cached once in assets/embers_overlay.mp4)."""

import math
import random
import subprocess
from pathlib import Path
from PIL import Image, ImageDraw, ImageFilter


def ensure_embers_overlay(out_mp4: Path, width: int = 1920, height: int = 1080, fps: int = 30, duration: int = 8) -> Path:
    """Generate a seamlessly looping 1080p moving golden dust & embers video on pure black background."""
    if out_mp4.exists() and out_mp4.stat().st_size > 100_000:
        return out_mp4

    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    total_frames = fps * duration
    rng = random.Random(2026)

    # Create 65 glowing embers & warm dust motes with seamless vertical wrap
    particles = []
    for _ in range(65):
        is_ember = rng.random() < 0.38
        particles.append({
            "x": rng.uniform(0, width),
            "y": rng.uniform(0, height),
            "r": rng.uniform(2.0, 5.2) if is_ember else rng.uniform(1.2, 2.8),
            "speed_y": rng.choice([1, 2]) * (height / total_frames),
            "drift_amp": rng.uniform(18, 65),
            "phase": rng.uniform(0, 2 * math.pi),
            "color": (255, rng.randint(155, 205), rng.randint(55, 105)) if is_ember else (235, 210, 165),
            "flicker_speed": rng.choice([1, 2, 3]),
        })

    print(f"[particles] Generating reusable animated embers/dust overlay ({duration}s @ {fps}fps)...")
    cmd = [
        "ffmpeg", "-y",
        "-f", "rawvideo",
        "-vcodec", "rawvideo",
        "-pix_fmt", "rgb24",
        "-s", f"{width}x{height}",
        "-r", str(fps),
        "-i", "-",
        "-c:v", "libx264",
        "-preset", "fast",
        "-pix_fmt", "yuv420p",
        "-crf", "20",
        str(out_mp4),
    ]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.DEVNULL)

    try:
        for f_idx in range(total_frames):
            t_norm = f_idx / total_frames
            frame = Image.new("RGB", (width, height), (0, 0, 0))
            draw = ImageDraw.Draw(frame)

            for p in particles:
                # Seamless vertical rising + sinusoidal horizontal drift
                y = (p["y"] - p["speed_y"] * f_idx) % height
                x = (p["x"] + math.sin(2 * math.pi * t_norm + p["phase"]) * p["drift_amp"]) % width
                flicker = 0.55 + 0.45 * math.sin(2 * math.pi * p["flicker_speed"] * t_norm + p["phase"])
                c = tuple(int(ch * flicker) for ch in p["color"])
                r = p["r"]
                draw.ellipse((x - r, y - r, x + r, y + r), fill=c)

            # Soft glow bloom
            frame = frame.filter(ImageFilter.GaussianBlur(radius=1.1))
            proc.stdin.write(frame.tobytes())
    finally:
        proc.stdin.close()
        proc.wait()

    if proc.returncode != 0:
        raise RuntimeError("Failed to generate embers_overlay.mp4")
    print(f"[particles] Cached overlay ready -> {out_mp4}")
    return out_mp4
