"""Stage 6: Automated YouTube Data API v3 uploader with exact IST scheduled publishAt."""

import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]
IST = timezone(timedelta(hours=5, minutes=30))


def _get_youtube_service():
    client_id = os.getenv("YOUTUBE_CLIENT_ID", "").strip()
    client_secret = os.getenv("YOUTUBE_CLIENT_SECRET", "").strip()
    refresh_token = os.getenv("YOUTUBE_REFRESH_TOKEN", "").strip()

    if not all([client_id, client_secret, refresh_token]):
        raise RuntimeError("Missing YouTube OAuth credentials. Run `python auth_youtube.py` once.")

    creds = Credentials(
        token=None,
        refresh_token=refresh_token,
        token_uri="https://oauth2.googleapis.com/token",
        client_id=client_id,
        client_secret=client_secret,
        scopes=SCOPES,
    )
    creds.refresh(Request())
    return build("youtube", "v3", credentials=creds)


def _next_publish_at_ist(publish_time_ist: str) -> datetime:
    """Return the next future IST datetime for HH:MM (e.g. '17:00' for 5:00 PM IST)."""
    hh, mm = [int(x) for x in publish_time_ist.strip().split(":")]
    now_ist = datetime.now(IST)
    target = now_ist.replace(hour=hh, minute=mm, second=0, microsecond=0)
    # If target time already passed (or is <10 mins away), schedule for tomorrow at the exact same time
    if target <= now_ist + timedelta(minutes=10):
        target += timedelta(days=1)
    return target


def upload_to_youtube(
    video_path: Path,
    thumbnail_path: Optional[Path],
    title: str,
    description: str,
    tags: List[str],
    config: Dict[str, Any],
) -> str:
    yt_cfg = config.get("youtube", {})
    youtube = _get_youtube_service()

    status_body: Dict[str, Any] = {
        "privacyStatus": yt_cfg.get("privacy_status", "public"),
        "selfDeclaredMadeForKids": bool(yt_cfg.get("made_for_kids", False)),
    }

    # Exact fixed daily publish time in IST (default 17:00 = 5:00 PM IST)
    publish_time_ist = str(yt_cfg.get("publish_time_ist", "17:00") or "").strip()
    if publish_time_ist:
        target_dt = _next_publish_at_ist(publish_time_ist)
        # YouTube API requires privacyStatus='private' when publishAt is set
        status_body["privacyStatus"] = "private"
        status_body["publishAt"] = target_dt.isoformat()
        print(f"[youtube] Scheduled exact publish time: {target_dt.strftime('%d %b %Y, %I:%M %p IST')}")

    body = {
        "snippet": {
            "title": title[:100],
            "description": description[:5000],
            "tags": tags[:15],
            "categoryId": str(yt_cfg.get("category_id", "27")),
            "defaultLanguage": yt_cfg.get("default_language", "hi"),
        },
        "status": status_body,
    }

    print(f"[youtube] Uploading documentary: {title}")
    media = MediaFileUpload(str(video_path), mimetype="video/mp4", resumable=True)
    req = youtube.videos().insert(part="snippet,status", body=body, media_body=media)

    resp = None
    while resp is None:
        status, resp = req.next_chunk()
        if status:
            print(f"[youtube] Progress: {int(status.progress() * 100)}%")

    video_id = resp["id"]
    print(f"[youtube] Uploaded! https://www.youtube.com/watch?v={video_id}")

    if thumbnail_path and Path(thumbnail_path).exists():
        try:
            t_media = MediaFileUpload(str(thumbnail_path), mimetype="image/png")
            youtube.thumbnails().set(videoId=video_id, media_body=t_media).execute()
            print("[youtube] Custom thumbnail uploaded.")
        except Exception as exc:
            print(f"[youtube] Warning: Thumbnail upload skipped ({exc}).")

    return video_id
