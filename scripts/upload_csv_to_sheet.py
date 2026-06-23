#!/usr/bin/env python3
"""One-time upload: push existing output/results.csv rows to Google Sheets."""

import csv
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.google_sheets import (
    append_profiles,
    has_oauth_token,
    oauth_client_path,
    service_account_email,
    service_account_path,
    sheets_configured,
)


@dataclass
class Row:
    name: str
    url: str
    country: str


def load_csv(path: Path) -> list[Row]:
    rows: list[Row] = []
    with path.open(newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for r in reader:
            name = (r.get("name") or "").strip()
            url = (r.get("link") or r.get("url") or "").strip()
            country = (r.get("country") or "").strip()
            if name and url:
                rows.append(Row(name=name, url=url, country=country))
    return rows


def main() -> int:
    csv_path = ROOT / "output" / "results.csv"
    if not csv_path.is_file():
        print(f"No file: {csv_path}")
        return 1
    if not sheets_configured():
        print("Google Sheets not authorized yet.")
        if oauth_client_path().is_file():
            print("Run once:  .venv/bin/python scripts/google_oauth_setup.py")
        else:
            print(f"Or add service account: {service_account_path()}")
        return 1

    profiles = load_csv(csv_path)
    if not profiles:
        print("No rows in CSV.")
        return 1

    if has_oauth_token():
        print(f"Uploading {len(profiles)} rows to Upwork_Freelancers (OAuth — your Google account)")
    else:
        email = service_account_email()
        print(f"Uploading {len(profiles)} rows to Upwork_Freelancers (service account: {email})")

    # Upload in batches of 5 (same as live scraper)
    uploaded = 0
    for i in range(0, len(profiles), 5):
        batch = profiles[i : i + 5]
        n = append_profiles(batch)
        uploaded += n
        print(f"  batch {i // 5 + 1}: {n} rows")

    print(f"Done — {uploaded} rows appended (name, country, link)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
