#!/usr/bin/env python3
"""One-time: log in with your Google account to allow Sheets access."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.google_sheets import is_desktop_oauth_client, oauth_client_path, run_oauth_setup


def main() -> int:
    if not oauth_client_path().is_file():
        print(f"Missing {oauth_client_path()}")
        return 1

    def log(msg: str = "") -> None:
        print(msg, flush=True)

    log("=" * 60)
    log("Google Sheets OAuth — one-time setup")
    log("=" * 60)
    log()

    if is_desktop_oauth_client():
        log("Desktop OAuth client — opening browser...")
    else:
        log("Web OAuth client — using redirect URI: http://localhost:8080")
        log("(must match Google Cloud exactly — no trailing slash)")
    log("Sign in as migueljrmartinez615@gmail.com")
    log()

    try:
        path = run_oauth_setup(port=8080)
    except RuntimeError as exc:
        log(str(exc))
        return 1

    log(f"Saved token → {path}")
    log("Now run:  .venv/bin/python scripts/upload_csv_to_sheet.py")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
