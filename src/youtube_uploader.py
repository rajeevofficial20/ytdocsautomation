"""Stage 6: Automated YouTube Data API v3 uploader (video + chapters + custom thumbnail)."""

import os
from pathlib import Path
from typing import Any, Dict, List
from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]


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


def upload_to_youtube(
    video_path: Path,
    thumbnail_path: Path,
    title: str,
    description: str,
    tags: List[str],
    config: Dict[str, Any],
) -> str:
    yt_cfg = config.get("youtube", {})
    youtube = _get_youtube_service()

    body = {
        "snippet": {
            "title": title[:100],
            "description": description[:5000],
            "tags": tags[:15],
            "categoryId": str(yt_cfg.get("category_id", "27")),
            "defaultLanguage": yt_cfg.get("default_language", "hi"),
        },
        "status": {
            "privacyStatus": yt_cfg.get("privacy_status", "private"),
            "selfDeclaredMadeForKids": bool(yt_cfg.get("made_for_kids", False)),
        },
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

    if thumbnail_path.exists():
        try:
            t_media = MediaFileUpload(str(thumbnail_path), mimetype="image/png")
            youtube.thumbnails().set(videoId=video_id, media_body=t_media).execute()
            print("[youtube] Custom thumbnail uploaded.")
        except Exception as exc:
            print(f"[youtube] Warning: Thumbnail upload skipped ({exc}).")

    return video_id
