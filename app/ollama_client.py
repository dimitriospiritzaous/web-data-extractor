import json
import os
import urllib.error
import urllib.request
from typing import Any, Optional

OLLAMA_HOST = os.getenv("OLLAMA_HOST", "http://localhost:11434")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "qwen2.5:7b")

PROFILE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "name": {"type": "string"},
        "title": {"type": "string"},
        "country": {"type": "string"},
        "hourly_rate": {"type": ["number", "null"]},
        "jss": {"type": ["number", "null"]},
        "total_earned_usd": {"type": ["number", "null"]},
        "has_top_rated": {"type": "boolean"},
        "has_top_rated_plus": {"type": "boolean"},
        "has_rising_talent": {"type": "boolean"},
        "has_available_now": {"type": "boolean"},
        "is_agency": {"type": "boolean"},
        "has_active_contracts": {"type": "boolean"},
        "has_enterprise_work": {"type": "boolean"},
    },
    "required": [
        "name",
        "title",
        "country",
        "hourly_rate",
        "jss",
        "total_earned_usd",
        "has_top_rated",
        "has_top_rated_plus",
        "has_rising_talent",
        "has_available_now",
        "is_agency",
        "has_active_contracts",
        "has_enterprise_work",
    ],
    "additionalProperties": False,
}

SYSTEM_PROMPT = """You extract structured data from Upwork freelancer profile page text.
Return only facts visible in the text. Use null for unknown numeric fields.
Badges: set true only if explicitly shown (Top Rated, Top Rated Plus, Rising Talent, Available Now).
has_active_contracts: true if in-progress/active/current work is visible.
has_enterprise_work: true if enterprise client work is mentioned.
is_agency: true if this is an agency profile, not an individual freelancer."""


WORK_HISTORY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "work_history_found": {"type": "boolean"},
        "has_in_progress_jobs": {"type": "boolean"},
    },
    "required": ["work_history_found", "has_in_progress_jobs"],
    "additionalProperties": False,
}

WORK_HISTORY_PROMPT = """You analyze the text of an Upwork freelancer profile page.
Determine:
- work_history_found: true if a "Work history" section is present in the text.
- has_in_progress_jobs: true ONLY if the work history shows "In progress" jobs/contracts (currently active work). Completed jobs do not count."""


def check_work_history_fields(page_text: str) -> Optional[dict[str, Any]]:
    """Fallback for the Stage 2 check when DOM scanning can't find Work history."""
    clipped = page_text[:14000]
    payload = {
        "model": OLLAMA_MODEL,
        "messages": [
            {"role": "system", "content": WORK_HISTORY_PROMPT},
            {"role": "user", "content": f"Upwork profile page text:\n\n{clipped}"},
        ],
        "format": WORK_HISTORY_SCHEMA,
        "stream": False,
        "options": {"temperature": 0},
    }

    req = urllib.request.Request(
        f"{OLLAMA_HOST}/api/chat",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError):
        return None

    content = body.get("message", {}).get("content", "")
    if not content:
        return None
    try:
        return json.loads(content)
    except json.JSONDecodeError:
        return None


def ollama_available() -> bool:
    try:
        req = urllib.request.Request(f"{OLLAMA_HOST}/api/tags", method="GET")
        with urllib.request.urlopen(req, timeout=3) as resp:
            return resp.status == 200
    except (urllib.error.URLError, TimeoutError, OSError):
        return False


def extract_profile_fields(page_text: str) -> Optional[dict[str, Any]]:
    clipped = page_text[:14000]
    payload = {
        "model": OLLAMA_MODEL,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": (
                    "Extract freelancer profile fields from this Upwork page text:\n\n"
                    f"{clipped}"
                ),
            },
        ],
        "format": PROFILE_SCHEMA,
        "stream": False,
        "options": {"temperature": 0},
    }

    req = urllib.request.Request(
        f"{OLLAMA_HOST}/api/chat",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError):
        return None

    content = body.get("message", {}).get("content", "")
    if not content:
        return None
    try:
        return json.loads(content)
    except json.JSONDecodeError:
        return None
