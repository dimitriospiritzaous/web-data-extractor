"""Append final results to Google Sheets (service account or OAuth)."""

import json
import os
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.scraper import ProfileResult

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SERVICE_ACCOUNT = ROOT / "data" / "google_credentials.json"
DEFAULT_OAUTH_CLIENT = ROOT / "data" / "google_oauth_client.json"
DEFAULT_OAUTH_TOKEN = ROOT / "data" / "google_token.json"

SPREADSHEET_ID = os.getenv(
    "GOOGLE_SPREADSHEET_ID",
    "1MKBMlpXaAStSQOmgumdlK7S_49k4ZYEgSd4GcEBi_9U",
)
WORKSHEET_NAME = os.getenv("GOOGLE_WORKSHEET_NAME", "Upwork_Freelancers")
SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]

SHEET_HEADERS = ("name", "country", "link")


def service_account_path() -> Path:
    return Path(os.getenv("GOOGLE_SHEETS_CREDENTIALS", str(DEFAULT_SERVICE_ACCOUNT)))


def oauth_client_path() -> Path:
    return Path(os.getenv("GOOGLE_OAUTH_CLIENT", str(DEFAULT_OAUTH_CLIENT)))


def oauth_token_path() -> Path:
    return Path(os.getenv("GOOGLE_OAUTH_TOKEN", str(DEFAULT_OAUTH_TOKEN)))


def has_service_account() -> bool:
    return service_account_path().is_file()


def has_oauth_token() -> bool:
    return oauth_client_path().is_file() and oauth_token_path().is_file()


def sheets_configured() -> bool:
    return has_service_account() or has_oauth_token()


def service_account_email() -> str:
    if not has_service_account():
        return ""
    try:
        data = json.loads(service_account_path().read_text(encoding="utf-8"))
        return str(data.get("client_email", ""))
    except Exception:
        return ""


def _load_oauth_credentials():
    from google.oauth2.credentials import Credentials

    data = json.loads(oauth_token_path().read_text(encoding="utf-8"))
    return Credentials(
        token=data.get("token"),
        refresh_token=data.get("refresh_token"),
        token_uri=data.get("token_uri", "https://oauth2.googleapis.com/token"),
        client_id=data.get("client_id"),
        client_secret=data.get("client_secret"),
        scopes=SCOPES,
    )


def _authorize():
    import gspread

    if has_service_account():
        from google.oauth2.service_account import Credentials

        creds = Credentials.from_service_account_file(str(service_account_path()), scopes=SCOPES)
        return gspread.authorize(creds)

    if has_oauth_token():
        creds = _load_oauth_credentials()
        if creds.expired and creds.refresh_token:
            from google.auth.transport.requests import Request
            from google.auth.exceptions import RefreshError

            try:
                creds.refresh(Request())
                _save_oauth_token(creds)
            except RefreshError as exc:
                raise RuntimeError(
                    "Google OAuth token expired/revoked. Run: .venv/bin/python scripts/google_oauth_setup.py"
                ) from exc
        return gspread.authorize(creds)

    raise FileNotFoundError(
        "Google Sheets not set up. Either:\n"
        f"  • Service account: {service_account_path()}\n"
        f"  • OAuth: run  python scripts/google_oauth_setup.py"
    )


def _save_oauth_token(creds) -> None:
    oauth_token_path().parent.mkdir(parents=True, exist_ok=True)
    client = json.loads(oauth_client_path().read_text(encoding="utf-8"))
    web = client.get("web") or client.get("installed") or {}
    oauth_token_path().write_text(
        json.dumps(
            {
                "token": creds.token,
                "refresh_token": creds.refresh_token,
                "token_uri": creds.token_uri or web.get("token_uri"),
                "client_id": creds.client_id or web.get("client_id"),
                "client_secret": creds.client_secret or web.get("client_secret"),
            },
            indent=2,
        ),
        encoding="utf-8",
    )


def is_desktop_oauth_client() -> bool:
    try:
        data = json.loads(oauth_client_path().read_text(encoding="utf-8"))
        return "installed" in data
    except Exception:
        return False


def run_oauth_setup(port: int = 8080) -> str:
    """One-time browser login — saves token for miguel@... Google account."""
    from google_auth_oauthlib.flow import InstalledAppFlow

    if not oauth_client_path().is_file():
        raise FileNotFoundError(f"Missing OAuth client file: {oauth_client_path()}")

    flow = InstalledAppFlow.from_client_secrets_file(str(oauth_client_path()), scopes=SCOPES)

    # Desktop app OAuth clients accept any localhost port (no redirect URI setup).
    if is_desktop_oauth_client():
        creds = flow.run_local_server(
            port=0,
            open_browser=True,
            success_message="Authorization complete. You can close this browser tab.",
        )
        _save_oauth_token(creds)
        return str(oauth_token_path())

    # Web application clients require an EXACT redirect URI match (slash matters!).
    # User has http://localhost:8080 — try no trailing slash first.
    last_error: Exception | None = None
    for host, slash in (("localhost", False), ("localhost", True), ("127.0.0.1", False), ("127.0.0.1", True)):
        redirect = f"http://{host}:{port}{'/' if slash else ''}"
        try:
            creds = flow.run_local_server(
                port=port,
                host=host,
                open_browser=True,
                redirect_uri_trailing_slash=slash,
                authorization_prompt_message=f"Using redirect URI: {redirect}",
                success_message="Authorization complete. You can close this browser tab.",
            )
            _save_oauth_token(creds)
            return str(oauth_token_path())
        except Exception as exc:
            last_error = exc
            flow = InstalledAppFlow.from_client_secrets_file(str(oauth_client_path()), scopes=SCOPES)

    raise RuntimeError(
        "redirect_uri_mismatch — redirect URI must match Google Cloud EXACTLY.\n"
        f"Add one of these under Authorized redirect URIs:\n"
        f"  http://localhost:{port}\n"
        f"  http://localhost:{port}/\n"
        "(with or without trailing slash — must match what the script sends)"
    ) from last_error


def _get_worksheet():
    client = _authorize()
    try:
        spreadsheet = client.open_by_key(SPREADSHEET_ID)
    except Exception as exc:
        text = str(exc).lower()
        if "invalid_grant" in text or "expired or revoked" in text:
            raise RuntimeError(
                "Google OAuth token expired/revoked. Run: .venv/bin/python scripts/google_oauth_setup.py"
            ) from exc
        raise
    try:
        return spreadsheet.worksheet(WORKSHEET_NAME)
    except Exception:
        return spreadsheet.add_worksheet(title=WORKSHEET_NAME, rows=1000, cols=10)


def _ensure_headers(worksheet) -> None:
    try:
        first = worksheet.row_values(1)
    except Exception:
        first = []
    if not first:
        worksheet.append_row(list(SHEET_HEADERS), value_input_option="USER_ENTERED")


def append_profiles(profiles: list["ProfileResult"]) -> int:
    """Append rows: name, country, link. Returns rows written."""
    if not profiles:
        return 0
    worksheet = _get_worksheet()
    _ensure_headers(worksheet)
    rows = [[p.name, p.country, p.url] for p in profiles]
    worksheet.append_rows(rows, value_input_option="USER_ENTERED")
    return len(rows)
