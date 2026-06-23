"""Upwork search filters — all applied via URL params, no sidebar clicking."""

import asyncio
from typing import Callable
from urllib.parse import quote_plus

from playwright.async_api import Page

from app.filters import MIN_EARNED_USD, MIN_HOURLY_RATE, MIN_JSS

SEARCH_BASE = "https://www.upwork.com/nx/search/talent/"

# Explicit country list (user-provided template)
SEARCH_LOCATIONS = (
    "albania,argentina,australia,austria,belgium,bosnia-and-herzegovina,brazil,"
    "bulgaria,canada,china,costa-rica,croatia,czech-republic,denmark,estonia,"
    "finland,france,french-guiana,french-polynesia,french-southern-and-antarctic-lands,"
    "georgia,germany,hong-kong,hungary,iceland,ireland,italy,japan,latvia,lithuania,"
    "mexico,netherlands,netherlands-antilles,new-zealand,norway,poland,portugal,"
    "romania,serbia,singapore,slovakia,slovenia,spain,sweden,switzerland,thailand,"
    "united-arab-emirates,united-kingdom,united-states,"
    "united-states-minor-outlying-islands,united-states-virgin-islands,uruguay"
)


def upwork_prefilter_summary() -> str:
    n_countries = SEARCH_LOCATIONS.count(",") + 1
    return (
        f"URL filters: {n_countries} countries · Freelancers · JSS {MIN_JSS}%+ · "
        f"${MIN_EARNED_USD // 1000}K+ earned · ${MIN_HOURLY_RATE}+/hr"
    )


def code_filter_summary() -> str:
    return (
        "Then per card: 1) badge check (skip TR+/TR/RT/Expert-Vetted, blue crown = JSS, ok) · "
        "2) not Available Now · 3) profile: no “In Progress” in Work history"
    )


def build_search_url(keyword: str, page: int = 1) -> str:
    """All filters in URL params — no sidebar clicking needed.

    hourly_rate → $20+ per hour
    loc         → explicit country list (SEARCH_LOCATIONS)
    nss         → Job success 90% & up
    pt          → independent (Freelancers, no agencies)
    revenue     → $10K+ earned
    """
    params = [
        f"hourly_rate={MIN_HOURLY_RATE}-%2a",
        f"loc={SEARCH_LOCATIONS}",
        f"nss={MIN_JSS}",
        "pt=independent",
        f"q={quote_plus(keyword.strip())}",
        f"revenue={MIN_EARNED_USD}",
    ]
    if page > 1:
        params.append(f"page={page}")
    return f"{SEARCH_BASE}?{'&'.join(params)}"


async def _wait_for_results_refresh(page: Page, timeout_sec: float = 12) -> None:
    try:
        await page.wait_for_load_state("networkidle", timeout=int(timeout_sec * 1000))
    except Exception:
        pass
    await asyncio.sleep(2)


async def apply_upwork_search_filters(page: Page, emit: Callable[[dict], None]) -> None:
    """All filters are in the URL — nothing to click, just wait for results."""
    emit({"type": "status", "message": "Step 1 — all filters in URL, waiting for results..."})

    await _wait_for_results_refresh(page)

    count = await page.evaluate(
        """() => document.querySelectorAll('a[href*="/freelancers/~"]').length"""
    )
    emit(
        {
            "type": "status",
            "message": (
                f"Filters: {upwork_prefilter_summary()}. {count} on page — "
                "Step 2: scroll & check each card."
            ),
        }
    )
