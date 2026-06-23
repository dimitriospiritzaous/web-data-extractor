from typing import Optional

from app.filters import (
    RawCard,
    parse_earned,
    parse_hourly_rate,
    parse_jss,
    passes_filters,
)


def card_from_list_item(item: dict) -> RawCard:
    card_text = item.get("card_text", "")
    url = item.get("url", "")

    # JSS / rate / earned are parsed for DISPLAY only — URL filters already
    # guarantee the minimums, so they never reject a card.
    card = RawCard(
        url=url,
        name=item.get("name", ""),
        title=item.get("title", ""),
        # Only the DOM-extracted country ([itemprop="country-name"]) — text-based
        # guessing mistook comma-filled titles for locations.
        location=item.get("location") or "",
        card_text=card_text,
        hourly_rate=parse_hourly_rate(card_text) or _num(item.get("hourly_rate")),
        jss=parse_jss(card_text) or _num(item.get("jss")),
        earned_usd=parse_earned(card_text) or _earned(item.get("earned")),
        # Badge flags come from DOM badge elements only (scraper.detectBadges).
        # Blue crown = JSS icon, never a badge.
        has_top_rated_plus=bool(item.get("has_top_rated_plus")),
        has_top_rated=bool(item.get("has_top_rated")),
        has_rising_talent=bool(item.get("has_rising_talent")),
        has_expert_vetted=bool(item.get("has_expert_vetted")),
        has_available_now=bool(item.get("has_available_now")),
        is_agency=bool(item.get("is_agency")),
    )
    return card


def _num(value) -> Optional[float]:
    if value is None or value == "":
        return None
    try:
        return float(str(value).replace("%", "").strip())
    except ValueError:
        return None


def _earned(value) -> Optional[float]:
    if not value:
        return None
    from app.filters import parse_money_amount

    return parse_money_amount(str(value))


def verify_list_card(card: RawCard, use_ollama: bool = True) -> tuple[Optional[RawCard], str]:
    """Stage 1 — badge-only check, instant. No Ollama, no number checks."""
    ok, reason = passes_filters(card)
    if not ok:
        return None, reason
    return card, "ok"
