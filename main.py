"""Viral Hindi Documentary Bot V3 — 12-15+ Min Long Script + Real HD Stock Video + AI Art + Moving Embers + xfade + Auto Viral Shorts."""

import argparse
import json
import re
import shutil
from datetime import datetime
from pathlib import Path
from dotenv import load_dotenv

from src.research import fetch_wikipedia_facts, load_json, mark_topic_used, pick_next_topic
from src.scriptwriter import generate_long_documentary_blueprint
from src.voiceover import generate_voiceovers
from src.particles import ensure_embers_overlay
from src.media_fetcher import fetch_beat_media, generate_thumbnail_bg
from src.visual_renderer import render_overlays_and_thumbnail
from src.video_assembler import assemble_documentary_v3, build_chapters_text
from src.youtube_uploader import upload_to_youtube
from src.shorts_clipper import generate_and_upload_shorts

ROOT = Path(__file__).resolve().parent


def slugify(text: str) -> str:
    ascii_only = re.sub(r"[^a-zA-Z0-9]+", "_", text).strip("_").lower()
    return ascii_only[:45] or "documentary"


def _extract_video_id(upload_result) -> str | None:
    if isinstance(upload_result, str) and upload_result.strip():
        return upload_result.strip()
    if isinstance(upload_result, dict):
        vid = upload_result.get("id") or upload_result.get("video_id")
        if vid:
            return str(vid).strip()
    return None


def main():
    load_dotenv(ROOT / ".env")

    parser = argparse.ArgumentParser(description="Viral Hindi Documentary Bot V3")
    parser.add_argument("--topic", type=str, default=None, help="Optional custom topic")
    parser.add_argument("--skip-upload", action="store_true", help="Render locally without uploading")
    parser.add_argument("--skip-shorts", action="store_true", help="Skip auto viral Shorts clipping & upload")
    parser.add_argument("--fast-test", action="store_true", help="Quick 2-chapter (~2 min) quality test before full 15-min run")
    args = parser.parse_args()

    config = load_json(ROOT / "config.json", {})
    topics_path = ROOT / "topics.json"
    used_path = ROOT / "used_topics.json"

    # Stage 1: Pick topic & fetch Wikipedia research
    topic_item = pick_next_topic(topics_path, used_path, config, override_topic=args.topic)
    mode_label = "FAST TEST (2 Chapters)" if args.fast_test else f"FULL DOCUMENTARY ({config.get('target_chapters', 8)} Chapters)"
    print(f"\n=== STARTING V3 {mode_label}: {topic_item['topic']} ===")
    wiki_facts = fetch_wikipedia_facts(topic_item.get("wiki_title") or topic_item["topic"])

    run_slug = f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{slugify(topic_item.get('wiki_title') or topic_item['topic'])}"
    build_dir = ROOT / "build" / run_slug
    output_dir = ROOT / "output"
    build_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)

    # Stage 2: Chapter-by-Chapter Long Script Engine (80+ beats -> 12-15+ mins)
    blueprint = generate_long_documentary_blueprint(
        topic_item=topic_item,
        wiki_facts=wiki_facts,
        config=config,
        fast_test=args.fast_test,
    )
    (build_dir / "blueprint.json").write_text(
        json.dumps(blueprint, indent=2, ensure_ascii=False), encoding="utf-8"
    )

    # Stage 3: Expressive Hindi Voiceover + xfade-synced Subtitles
    ass_path = generate_voiceovers(blueprint["beats"], build_dir / "audio", config)

    # Stage 3.5: Ensure cached moving golden dust & embers overlay exists
    embers_mp4 = ensure_embers_overlay(
        out_mp4=ROOT / "assets" / "embers_overlay.mp4",
        width=int(config.get("video_width", 1920)),
        height=int(config.get("video_height", 1080)),
        fps=int(config.get("fps", 30)),
    )

    # Stage 4a: Fetch mix of Real HD Stock Video (Pexels/Pixabay) + Cinematic AI Art
    media_dir = build_dir / "media"
    style_suffix = config.get("image_style_suffix", "")
    base_seed = int(datetime.now().timestamp()) % 100000
    used_stock_urls = set()

    for beat in blueprint["beats"]:
        kind, path = fetch_beat_media(
            beat=beat,
            style_suffix=style_suffix,
            media_dir=media_dir,
            used_stock_urls=used_stock_urls,
            seed=base_seed + beat["beat_number"],
        )
        beat["resolved_media_kind"] = kind
        beat["media_path"] = str(path)

    thumb_bg = generate_thumbnail_bg(
        prompt=blueprint["thumbnail_image_prompt"],
        style_suffix=style_suffix,
        fallback_query=topic_item.get("wiki_title") or topic_item["topic"],
        out_jpg=media_dir / "thumbnail_bg.jpg",
        seed=base_seed + 999,
    )

    # Stage 4b: Render chapter cards + high-CTR thumbnail
    out_thumb = output_dir / f"{run_slug}_thumbnail.png"
    render_overlays_and_thumbnail(
        blueprint=blueprint,
        templates_dir=ROOT / "templates",
        render_dir=build_dir / "renders",
        thumb_image_path=thumb_bg,
        out_thumb_path=out_thumb,
    )

    # Stage 5: Assemble V3 documentary (Real Motion + Embers Overlay + Smooth xfade + BGM + Subtitles)
    out_video = output_dir / f"{run_slug}.mp4"
    assemble_documentary_v3(
        beats=blueprint["beats"],
        ass_path=ass_path,
        embers_mp4=embers_mp4,
        clips_dir=build_dir / "clips",
        output_mp4=out_video,
        config=config,
        project_root=ROOT,
    )

    # Stage 6: Upload long documentary to YouTube (unless --skip-upload)
    full_description = f"{blueprint['description']}\n\n{build_chapters_text(blueprint['beats'])}"
    long_video_id = None
    if not args.skip_upload:
        upload_res = upload_to_youtube(
            video_path=out_video,
            thumbnail_path=out_thumb,
            title=blueprint["title"],
            description=full_description,
            tags=blueprint.get("tags", []),
            config=config,
        )
        long_video_id = _extract_video_id(upload_res)
        if not args.topic and not args.fast_test:
            mark_topic_used(used_path, topic_item["topic"])
    else:
        print("[main] --skip-upload enabled. Saved video, thumbnail & metadata locally.")
        (output_dir / f"{run_slug}_metadata.txt").write_text(
            f"TITLE:\n{blueprint['title']}\n\nDESCRIPTION:\n{full_description}\n\nTAGS:\n{', '.join(blueprint.get('tags', []))}\n",
            encoding="utf-8",
        )

    # Stage 7: Auto-cut 2-3 viral 9:16 Shorts from the documentary & schedule upload
    shorts_results = []
    if not args.skip_shorts:
        shorts_work_dir = (output_dir / f"{run_slug}_shorts") if args.skip_upload else build_dir
        shorts_results = generate_and_upload_shorts(
            long_video_path=out_video,
            beats=blueprint["beats"],
            topic_title=topic_item["topic"],
            work_dir=shorts_work_dir,
            config=config,
            long_video_id=long_video_id,
            skip_upload=args.skip_upload,
        )

    shutil.rmtree(build_dir, ignore_errors=True)
    print(
        f"\n=== V3 DONE! Video: {out_video.name} | Thumbnail: {out_thumb.name} | Shorts: {len(shorts_results)} ===\n"
    )


if __name__ == "__main__":
    main()
