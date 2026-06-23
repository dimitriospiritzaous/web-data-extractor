import re
from dataclasses import dataclass
from typing import Optional

MIN_JSS = 90
MIN_HOURLY_RATE = 20
MIN_EARNED_USD = 10_000

ALLOWED_LOCATIONS = (
    "united states",
    "u.s.a.",
    "u.s.a",
    " usa",
    ", us",
    "canada",
    "australia",
    "new zealand",
    "united arab emirates",
    "uae",
)

EUROPEAN_COUNTRIES = {
    "albania", "andorra", "armenia", "austria", "azerbaijan", "belarus", "belgium",
    "bosnia", "bulgaria", "croatia", "cyprus", "czechia", "czech republic", "denmark",
    "estonia", "finland", "france", "georgia", "germany", "greece", "hungary", "iceland",
    "ireland", "italy", "kazakhstan", "kosovo", "latvia", "liechtenstein", "lithuania",
    "luxembourg", "malta", "moldova", "monaco", "montenegro", "netherlands", "north macedonia",
    "norway", "poland", "portugal", "romania", "serbia", "slovakia", "slovenia", "spain",
    "sweden", "switzerland", "ukraine", "united kingdom", "england", "scotland", "wales",
    "northern ireland", "turkey", "türkiye",
}


@dataclass
class RawCard:
    url: str
    name: str = ""
    title: str = ""
    location: str = ""
    card_text: str = ""
    hourly_rate: Optional[float] = None
    jss: Optional[float] = None
    earned_usd: Optional[float] = None
    has_top_rated: bool = False
    has_top_rated_plus: bool = False
    has_rising_talent: bool = False
    has_expert_vetted: bool = False
    has_available_now: bool = False
    is_agency: bool = False
    has_active_contracts: bool = False
    has_enterprise_work: bool = False


def parse_money_amount(raw: str) -> Optional[float]:
    if not raw:
        return None
    text = raw.lower().replace(",", "").strip()
    match = re.search(r"\$?\s*([\d.]+)\s*([km])?", text)
    if not match:
        return None
    value = float(match.group(1))
    suffix = match.group(2)
    if suffix == "k":
        value *= 1_000
    elif suffix == "m":
        value *= 1_000_000
    return value


def parse_jss(text: str) -> Optional[float]:
    match = re.search(r"(\d{1,3})\s*%\s*job\s*success", text, re.I)
    if match:
        return float(match.group(1))
    match = re.search(r"job\s*success\s*[:-]?\s*(\d{1,3})\s*%", text, re.I)
    if match:
        return float(match.group(1))
    match = re.search(r"\b(\d{1,3})\s*%\b", text)
    if match:
        val = float(match.group(1))
        if val <= 100:
            return val
    return None


def parse_hourly_rate(text: str) -> Optional[float]:
    for pattern in (
        r"\$\s*([\d.]+)\s*/?\s*hr",
        r"\$\s*([\d.]+)\s*per\s*hour",
        r"hourly\s*rate[:\s]+\$\s*([\d.]+)",
        r"rate[:\s]+\$\s*([\d.]+)",
    ):
        match = re.search(pattern, text, re.I)
        if match:
            return float(match.group(1))
    return None


def parse_earned(text: str) -> Optional[float]:
    patterns = [
        r"\$\s*([\d.]+)\s*([km])?\s*\+?\s*earned",
        r"([\d.]+)\s*([km])?\s*\+?\s*earned",
        r"total\s*earned[:\s]+\$?\s*([\d.]+)\s*([km])?",
    ]
    for pattern in patterns:
        match = re.search(pattern, text, re.I)
        if match:
            return parse_money_amount(match.group(0))
    return None


def extract_location(text: str) -> str:
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    for line in reversed(lines[:12]):
        lower = line.lower()
        if any(token in lower for token in ALLOWED_LOCATIONS):
            return line
        if any(country in lower for country in EUROPEAN_COUNTRIES):
            return line
        if re.search(r",\s*[A-Za-z][A-Za-z\s.'-]{2,}$", line):
            return line
    return ""


def location_allowed(location: str, card_text: str) -> bool:
    haystack = f"{location} {card_text}".lower()
    if any(token in haystack for token in ALLOWED_LOCATIONS):
        return True
    if "europe" in haystack and "european" not in haystack:
        return True
    return any(country in haystack for country in EUROPEAN_COUNTRIES)


def badge_skip_reason(card: RawCard) -> Optional[str]:
    """Badge check comes FIRST — any badge (TR+/TR/RT/Expert-Vetted) = skip
    immediately, no further processing. The blue crown JSS icon is NOT a badge
    and never sets these flags."""
    if card.has_top_rated_plus:
        return "top rated plus"
    if card.has_top_rated:
        return "top rated"
    if card.has_rising_talent:
        return "rising talent"
    if card.has_expert_vetted:
        return "expert vetted"
    return None


def passes_filters(card: RawCard) -> tuple[bool, str]:
    """Stage 1 — card check is badges ONLY (JSS/rate/earned already filtered by URL):
    1. RT / TR / TR+ / Expert-Vetted badge → skip immediately
    2. Available Now badge → skip
    3. No badges → go to Stage 2 (profile work history check)
    """
    badge_reason = badge_skip_reason(card)
    if badge_reason:
        return False, badge_reason

    if card.has_available_now:
        return False, "available now"

    return True, "ok"


def filter_summary() -> str:
    from app.upwork_filters import code_filter_summary, upwork_prefilter_summary

    return f"{upwork_prefilter_summary()} · {code_filter_summary()}"
