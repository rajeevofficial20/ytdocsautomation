"""One-time helper to generate YOUTUBE_REFRESH_TOKEN from Google Cloud client_secret.json."""

import json
from pathlib import Path
from google_auth_oauthlib.flow import InstalledAppFlow

SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]


def main():
    secret_file = Path("client_secret.json")
    if not secret_file.exists():
        print("ERROR: Place your Google Cloud OAuth Desktop `client_secret.json` in this folder first.")
        return

    flow = InstalledAppFlow.from_client_secrets_file(str(secret_file), SCOPES)
    creds = flow.run_local_server(port=0, access_type="offline", prompt="consent")
    data = json.loads(secret_file.read_text(encoding="utf-8"))
    info = data.get("installed") or data.get("web") or {}

    print("\n=== COPY THESE INTO .env AND GITHUB SECRETS ===")
    print(f"YOUTUBE_CLIENT_ID={info.get('client_id', '')}")
    print(f"YOUTUBE_CLIENT_SECRET={info.get('client_secret', '')}")
    print(f"YOUTUBE_REFRESH_TOKEN={creds.refresh_token}")
    print("===============================================\n")


if __name__ == "__main__":
    main()
