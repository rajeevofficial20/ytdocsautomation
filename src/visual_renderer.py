"""Stage 4b (V3): Render chapter overlays (only on chapter start beats) + high-CTR thumbnail."""

import html
from pathlib import Path
from typing import Any, Dict
from playwright.sync_api import sync_playwright


def _esc(val: str) -> str:
    return html.escape(str(val or ""))


def render_overlays_and_thumbnail(
    blueprint: Dict[str, Any],
    templates_dir: Path,
    render_dir: Path,
    thumb_image_path: Path,
    out_thumb_path: Path,
) -> Path:
    render_dir.mkdir(parents=True, exist_ok=True)
    chap_tpl = (templates_dir / "chapter_overlay.html").read_text(encoding="utf-8")
    thumb_tpl = (templates_dir / "thumbnail.html").read_text(encoding="utf-8")

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1920, "height": 1080})

        for beat in blueprint["beats"]:
            if beat.get("is_chapter_start") and beat.get("resolved_media_kind") == "image":
                idx = beat["beat_number"]
                img_uri = Path(beat["media_path"]).resolve().as_uri()
                final_html = (
                    chap_tpl.replace("{{IMAGE_URI}}", img_uri)
                    .replace("{{YEAR_LABEL}}", _esc(beat.get("year_label") or blueprint.get("year_range", "")))
                    .replace("{{CHAPTER_TITLE}}", _esc(beat.get("chapter", "")))
                )
                html_file = render_dir / f"beat_{idx:03d}.html"
                png_file = render_dir / f"beat_{idx:03d}.png"
                html_file.write_text(final_html, encoding="utf-8")
                page.goto(html_file.resolve().as_uri(), wait_until="networkidle")
                page.screenshot(path=str(png_file), full_page=False)
                beat["media_path"] = str(png_file)
                print(f"[renderer] Rendered chapter card for beat {idx:03d}")

        tpage = browser.new_page(viewport={"width": 1280, "height": 720})
        thumb_html = (
            thumb_tpl.replace("{{IMAGE_URI}}", thumb_image_path.resolve().as_uri())
            .replace("{{YEAR_RANGE}}", _esc(blueprint.get("year_range") or "HISTORY"))
            .replace("{{THUMBNAIL_TITLE}}", _esc(blueprint.get("thumbnail_title") or blueprint["title"]))
        )
        t_html_file = render_dir / "thumbnail.html"
        t_html_file.write_text(thumb_html, encoding="utf-8")
        tpage.goto(t_html_file.resolve().as_uri(), wait_until="networkidle")
        tpage.screenshot(path=str(out_thumb_path), full_page=False)
        print(f"[renderer] Rendered thumbnail -> {out_thumb_path}")
        browser.close()

    return out_thumb_path
