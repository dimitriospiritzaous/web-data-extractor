import asyncio
import json
import re
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import AsyncIterator, Callable, Optional
from urllib.parse import urljoin

from playwright.async_api import Page

from app.browser import browser_session, close_active_context
from app.cloudflare import (
    ensure_clear,
    is_cloudflare_challenge,
    wait_for_login,
    wait_for_manual_cloudflare,
    wait_until_clear,
)
from app.controller import controller
from app.filters import RawCard, filter_summary
from app.list_verify import card_from_list_item, verify_list_card
from app.ollama_client import check_work_history_fields, ollama_available
from app.google_sheets import append_profiles, has_oauth_token, oauth_client_path, sheets_configured
from app.upwork_filters import apply_upwork_search_filters, build_search_url

ROOT = Path(__file__).resolve().parent.parent
OUTPUT_DIR = ROOT / "output"

PROFILE_PATH_RE = re.compile(r"/freelancers/[^/?#]+")

@dataclass
class ProfileResult:
    url: str
    name: str = ""
    title: str = ""
    country: str = ""
    hourly_rate: str = ""
    jss: str = ""
    total_earned: str = ""


def normalize_profile_url(href: str) -> Optional[str]:
    if not href or "/freelancers/" not in href:
        return None
    match = PROFILE_PATH_RE.search(href)
    if not match:
        return None
    path = match.group(0)
    if path.rstrip("/").endswith("search"):
        return None
    return urljoin("https://www.upwork.com", path)


def raw_to_result(card: RawCard) -> ProfileResult:
    return ProfileResult(
        url=card.url,
        name=card.name,
        title=card.title,
        country=card.location,
        hourly_rate=f"${card.hourly_rate:.0f}/hr" if card.hourly_rate is not None else "",
        jss=f"{int(card.jss)}%" if card.jss is not None else "",
        total_earned=f"${int(card.earned_usd):,}+" if card.earned_usd is not None else "",
    )


async def extract_list_cards(page: Page) -> list[dict]:
    return await page.evaluate(
        """() => {
            const results = [];
            const seen = new Set();

            // Badge detection based on real Upwork tile DOM:
            //   TR+  → <div aria-label="Top Rated Plus"  data-test="profile-icon-components_topRatedPlus UpCIcon">
            //   TR   → <div aria-label="Top Rated"       data-test="profile-icon-components_topRated UpCIcon">
            //   EV   → <div aria-label="Expert-Vetted"   data-test="profile-icon-components_expertVetted UpCIcon">
            //   RT   → <div aria-label="Rising Talent"   data-test="profile-icon-components_risingTalent UpCIcon">
            //   Avail→ <span data-test="freelancer-tile-badges-available-badge UpCPopover"> "Available now"
            // WARNING: the tier CONTAINER is data-test="FreelancerTileTopRated" for ALL tiers
            // (even RT/EV/JSS-only) — it must NOT count as a Top Rated signal.
            // Blue circle crown = JSS icon (no matching aria-label) — never a badge.
            const detectBadges = (root) => {
                const found = { trPlus: false, tr: false, rt: false, ev: false, availableNow: false, evidence: [] };
                const mark = (key, why) => {
                    found[key] = true;
                    if (found.evidence.length < 8) found.evidence.push(why);
                };

                // 1) Precise markers — icon aria-labels and data-test tokens
                if (root.querySelector('[aria-label="Top Rated Plus"], [data-test~="profile-icon-components_topRatedPlus"]')) {
                    mark('trPlus', 'icon:topRatedPlus');
                } else if (root.querySelector('[aria-label="Top Rated"], [data-test~="profile-icon-components_topRated"]')) {
                    mark('tr', 'icon:topRated');
                }
                if (root.querySelector('[aria-label="Rising Talent"], [data-test~="profile-icon-components_risingTalent"]')) {
                    mark('rt', 'icon:risingTalent');
                }
                if (root.querySelector('[aria-label="Expert-Vetted"], [aria-label="Expert Vetted"], [data-test~="profile-icon-components_expertVetted"]')) {
                    mark('ev', 'icon:expertVetted');
                }
                if (root.querySelector('[data-test~="freelancer-tile-badges-available-badge"]')) {
                    mark('availableNow', 'tile:available-badge');
                }

                // 2) Fallback scan (aria-labels / alt / short text), in case markup shifts
                const checkText = (raw, src) => {
                    const t = (raw || '').replace(/\\s+/g, ' ').trim().toLowerCase();
                    if (!t || t.length > 60) return;
                    if (/\\btop[- ]?rated[- ]?plus\\b/.test(t)) mark('trPlus', src + '=' + t);
                    else if (/\\btop[- ]?rated\\b/.test(t)) mark('tr', src + '=' + t);
                    if (/\\brising[- ]?talent\\b/.test(t)) mark('rt', src + '=' + t);
                    if (/\\bexpert[- ]?vetted\\b/.test(t)) mark('ev', src + '=' + t);
                    if (/\\bavailable[- ]?now\\b/.test(t)) mark('availableNow', src + '=' + t);
                };
                root.querySelectorAll('[aria-label], img[alt], svg title').forEach(el => {
                    if (el.getAttribute) checkText(el.getAttribute('aria-label'), 'aria-label');
                    if (el.tagName && el.tagName.toLowerCase() === 'img') checkText(el.alt, 'img-alt');
                    if (el.tagName && el.tagName.toLowerCase() === 'title') checkText(el.textContent, 'svg-title');
                });
                return found;
            };

            // Whole tile = largest ancestor still containing ONLY this freelancer's
            // profile links. Smaller containers cut off the name/badge area.
            const tileRootFor = (anchor) => {
                let el = anchor;
                let best = anchor;
                for (let i = 0; i < 14 && el; i++) {
                    const anchors = el.querySelectorAll
                        ? el.querySelectorAll('a[href*="/freelancers/~"]') : [];
                    const ids = new Set([...anchors].map(a => (a.href || '').split('?')[0]));
                    if (ids.size > 1) break; // climbed into the results list
                    best = el;
                    el = el.parentElement;
                }
                return best;
            };

            for (const anchor of document.querySelectorAll('a[href*="/freelancers/~"]')) {
                const href = (anchor.href || '').split('?')[0];
                if (!href || seen.has(href)) continue;

                const card = tileRootFor(anchor);

                const text = (card.innerText || '').trim();
                if (text.length < 30) continue;
                seen.add(href);

                let name = '';
                const heading = card.querySelector('h1, h2, h3, h4, h5, [data-test*="name" i]');
                if (heading) name = (heading.innerText || '').trim().split('\\n')[0].trim();
                if (!name) name = (anchor.innerText || '').trim().split('\\n')[0].trim();
                const lines = text.split('\\n').map(l => l.trim()).filter(Boolean);
                const title = lines.find(l => l !== name && l.length > 8 && !/\\$|%|earned/i.test(l)) || '';
                // Country lives in <span itemprop="country-name">France</span> —
                // never guess from text lines (titles with commas were mistaken for locations).
                // Fallback to a location element's "City, Country" → take the country part.
                let location = '';
                const locEl = card.querySelector('[itemprop="country-name"]')
                    || card.querySelector('[data-test*="location" i]');
                if (locEl) {
                    const raw = (locEl.innerText || '').replace(/\\s+/g, ' ').trim();
                    location = raw.includes(',') ? raw.split(',').pop().trim() : raw;
                }

                const jssMatch = text.match(/(\\d{1,3})\\s*%\\s*job\\s*success/i) || text.match(/(\\d{1,3})\\s*%/);
                const rateMatch = text.match(/\\$\\s*([\\d.]+)\\s*\\/\\s*hr/i);
                const earnedMatch = text.match(/\\$\\s*([\\d.]+)\\s*([kKmM])?\\+?\\s*earned/i);

                const badges = detectBadges(card);
                results.push({
                    url: href,
                    name,
                    title,
                    location,
                    card_text: text,
                    jss: jssMatch ? jssMatch[1] : '',
                    hourly_rate: rateMatch ? rateMatch[1] : '',
                    earned: earnedMatch ? earnedMatch[0] : '',
                    has_top_rated_plus: badges.trPlus,
                    has_top_rated: badges.tr && !badges.trPlus,
                    has_rising_talent: badges.rt,
                    has_expert_vetted: badges.ev,
                    has_available_now: badges.availableNow,
                    badge_evidence: badges.evidence.join(' | '),
                    is_agency: /\\bagency\\b|associated with/i.test(text),
                });
            }
            return results;
        }"""
    )


WORK_HISTORY_JS = """() => {
    const norm = (s) => (s || '').replace(/\\s+/g, ' ').trim();
    const res = { found: false, tabsSeen: false, inProgress: false, evidence: '' };

    const headings = [...document.querySelectorAll('h1, h2, h3, h4, h5, [role="heading"]')];
    if (headings.some(h => /work history/i.test(norm(h.textContent)))) res.found = true;

    // 1) Exact In-progress tab (real DOM):
    //    <button role="tab" aria-controls="jobs_in_progress_mobile"
    //            data-ev-tab="jobs_in_progress_mobile">In progress (1)</button>
    const ipTab = document.querySelector(
        '[aria-controls*="jobs_in_progress" i], [data-ev-tab*="jobs_in_progress" i], ' +
        '[aria-controls*="in_progress" i], [data-ev-tab*="in_progress" i]'
    );
    if (ipTab) {
        res.tabsSeen = true;
        const t = norm(ipTab.textContent);
        const m = t.match(/\\(\\s*([\\d,]+)\\s*\\)/);
        const n = m ? parseInt(m[1].replace(/,/g, ''), 10) : 1;
        res.inProgress = n > 0;
        res.evidence = 'tab:' + t;
        return res;
    }

    // 2) Tab labels by text — "In progress (N)" / "Completed jobs (N)"
    for (const el of document.querySelectorAll('button, [role="tab"], a, li, span')) {
        const t = norm(el.textContent);
        if (!t || t.length > 32) continue;
        if (/^in progress(\\s*\\(\\s*[\\d,]+\\s*\\))?$/i.test(t)) {
            res.tabsSeen = true;
            const m = t.match(/\\(\\s*([\\d,]+)\\s*\\)/);
            const n = m ? parseInt(m[1].replace(/,/g, ''), 10) : 1;
            if (n > 0) {
                res.inProgress = true;
                res.evidence = 'tab-text:' + t;
                return res;
            }
        }
        if (/^completed jobs\\b/i.test(t)) res.tabsSeen = true;
    }
    return res;
}"""


PROFILE_COUNTRY_JS = """() => {
    const el = document.querySelector('[itemprop="country-name"]');
    return el ? (el.textContent || '').trim() : '';
}"""

# Upwork rate-limit / error page: "Sorry, something went wrong" on a near-empty page
RATE_LIMIT_JS = """() => {
    const t = (document.body?.innerText || '').toLowerCase();
    if (!t) return false;
    const hit = t.includes('sorry, something went wrong')
        || (t.includes('something went wrong') && t.length < 3000);
    return hit;
}"""


async def check_profile_contracts(profile_page: Page, url: str, emit: Callable[[dict], None]) -> tuple[bool, str, str]:
    """Stage 2 — open profile, scroll down to "Work history on Upwork",
    check for an "In Progress" section. Returns (ok, reason, country)."""
    await profile_page.goto(url, wait_until="domcontentloaded", timeout=60000)
    await asyncio.sleep(2)
    if await is_cloudflare_challenge(profile_page):
        # Wait however long it takes — the user solves it manually, we resume instantly
        if not await wait_until_clear(profile_page, emit):
            return False, "cloudflare on profile", ""

    try:
        if await profile_page.evaluate(RATE_LIMIT_JS):
            return False, "rate limited", ""
    except Exception:
        pass

    try:
        country = (await profile_page.evaluate(PROFILE_COUNTRY_JS)) or ""
    except Exception:
        country = ""

    # Tabs are lazy-rendered AFTER the heading appears — never decide until the
    # tab bar itself is seen (or we run out of patience).
    heading_found = False
    waits_at_bottom = 0
    for _ in range(30):
        info = await profile_page.evaluate(WORK_HISTORY_JS)
        heading_found = heading_found or bool(info.get("found"))
        if not country:
            try:
                country = (await profile_page.evaluate(PROFILE_COUNTRY_JS)) or ""
            except Exception:
                pass
        if info.get("tabsSeen"):
            if info.get("inProgress"):
                return False, f"in progress [{info.get('evidence', '')}]", country
            return True, "ok", country

        step = await profile_page.evaluate("() => Math.max(600, Math.round(window.innerHeight * 0.9))")
        await human_wheel(profile_page, int(step))
        await asyncio.sleep(0.8)
        at_bottom = await profile_page.evaluate(
            """() => window.scrollY + window.innerHeight >= document.documentElement.scrollHeight - 100"""
        )
        if at_bottom:
            waits_at_bottom += 1
            if waits_at_bottom >= 8:
                break

    # Tabs never rendered — last resorts before deciding
    page_text = await profile_page.evaluate("() => document.body.innerText || ''")
    if re.search(r"in\s*progress|job\s*in\s*progress", page_text, re.I):
        return False, "in progress [text]", country

    if ollama_available():
        data = await asyncio.to_thread(check_work_history_fields, page_text)
        if data and data.get("work_history_found"):
            if data.get("has_in_progress_jobs"):
                return False, "in progress (ollama)", country
            return True, "ok", country

    if heading_found:
        # Work history exists, no In-progress tab and no in-progress text anywhere
        return True, "ok", country

    # No "Work history" section at all — can't verify, skip completely
    return False, "no work history", country


async def rate_limit_cooldown(search_page: Page, emit: Callable[[dict], None], minutes: int = 30) -> bool:
    """Upwork said "Sorry, something went wrong" — do nothing for `minutes`,
    then refresh the freelancer list page and resume."""
    total = minutes * 60
    waited = 0
    emit(
        {
            "type": "status",
            "message": f"Upwork error page (rate limit) — pausing for {minutes} minutes...",
        }
    )
    while waited < total:
        if controller._stop.is_set():
            return False
        await asyncio.sleep(15)
        waited += 15
        if waited % 300 == 0:
            remaining = (total - waited) // 60
            emit({"type": "status", "message": f"Rate-limit pause — {remaining} min left..."})

    emit({"type": "status", "message": "Pause over — refreshing the freelancer list and resuming..."})
    try:
        await search_page.reload(wait_until="domcontentloaded", timeout=90000)
    except Exception:
        pass
    await asyncio.sleep(3)
    if await is_cloudflare_challenge(search_page):
        if not await wait_until_clear(search_page, emit):
            return False
    return True


async def human_wheel(page: Page, dy: int) -> None:
    """Scroll with the humanized mouse wheel (CloakBrowser patches page.mouse.*).
    JS window.scrollBy() bypasses humanize — never use it for scrolling."""
    try:
        await page.mouse.wheel(0, dy)
    except Exception:
        await page.evaluate("(s) => window.scrollBy({ top: s, behavior: 'instant' })", dy)


async def scroll_step_down(page: Page) -> bool:
    """Scroll down one step. Returns False if already at the bottom."""
    before_y = await page.evaluate(
        """() => Math.max(window.scrollY, document.documentElement.scrollTop)"""
    )
    step = await page.evaluate("() => Math.max(500, Math.round(window.innerHeight * 0.8))")
    await human_wheel(page, int(step))
    await asyncio.sleep(2)
    after_y = await page.evaluate(
        """() => Math.max(window.scrollY, document.documentElement.scrollTop)"""
    )
    at_bottom = await page.evaluate(
        """() => {
            const doc = document.documentElement;
            return window.scrollY + window.innerHeight >= doc.scrollHeight - 100;
        }"""
    )
    return after_y > before_y + 20 or not at_bottom


async def scroll_to_top(page: Page) -> None:
    # Humanized wheel back to the top in a few big steps
    for _ in range(20):
        y = await page.evaluate("() => window.scrollY")
        if y <= 50:
            break
        await human_wheel(page, -max(800, int(y / 3)))
        await asyncio.sleep(0.4)
    await asyncio.sleep(1)


async def scroll_to_bottom(page: Page) -> None:
    for _ in range(30):
        at_bottom = await page.evaluate(
            """() => window.scrollY + window.innerHeight >= document.documentElement.scrollHeight - 100"""
        )
        if at_bottom:
            break
        step = await page.evaluate("() => Math.max(600, Math.round(window.innerHeight * 0.9))")
        await human_wheel(page, int(step))
        await asyncio.sleep(0.6)
    await asyncio.sleep(2)


async def wait_for_page_after_nav(page: Page, expected_page: int, emit: Callable[[dict], None]) -> bool:
    emit({"type": "status", "message": f"Waiting for page {expected_page} to load..."})
    for _ in range(40):
        if controller._stop.is_set():
            return False
        ready = await page.evaluate(
            """(expected) => {
                const n = String(expected);
                const buttons = document.querySelectorAll('button, a, [role="button"]');
                for (const el of buttons) {
                    const text = (el.textContent || '').trim();
                    if (text !== n) continue;
                    if (
                        el.getAttribute('aria-current') === 'page' ||
                        el.classList.contains('active') ||
                        el.getAttribute('aria-selected') === 'true' ||
                        el.classList.contains('is-active')
                    ) {
                        return true;
                    }
                }
                return document.querySelectorAll('a[href*="/freelancers/~"]').length > 0;
            }""",
            expected_page,
        )
        if ready:
            return True
        await asyncio.sleep(1)
    return False


async def count_freelancer_links(page: Page) -> int:
    return await page.evaluate(
        """() => document.querySelectorAll('a[href*="/freelancers/~"]').length"""
    )


async def go_to_next_page(page: Page, current_page: int, keyword: str, emit: Callable[[dict], None]) -> bool:
    """Scroll to pagination, click next page number or >, then URL fallback."""
    try:
        await scroll_to_bottom(page)
        next_page_num = current_page + 1
        next_str = str(next_page_num)
        before_urls = await page.evaluate(
            """() => [...document.querySelectorAll('a[href*="/freelancers/~"]')]
                .map(a => a.href.split('?')[0]).slice(0, 5)"""
        )

        async def _verify_navigated() -> bool:
            await asyncio.sleep(2)
            after_urls = await page.evaluate(
                """() => [...document.querySelectorAll('a[href*="/freelancers/~"]')]
                    .map(a => a.href.split('?')[0]).slice(0, 5)"""
            )
            if after_urls and after_urls != before_urls:
                return True
            active = await page.evaluate(
                """(n) => {
                    const target = String(n);
                    for (const el of document.querySelectorAll('button, a')) {
                        if ((el.textContent || '').trim() !== target) continue;
                        if (el.getAttribute('aria-current') === 'page' ||
                            el.classList.contains('active') ||
                            el.classList.contains('is-active')) return true;
                    }
                    return false;
                }""",
                next_page_num,
            )
            return bool(active)

        # 1) Exact page number button (use .last — pagination is at bottom)
        for loc in (
            page.get_by_role("button", name=next_str, exact=True),
            page.get_by_role("link", name=next_str, exact=True),
        ):
            try:
                btn = loc.last
                if await btn.count() == 0:
                    continue
                await btn.scroll_into_view_if_needed(timeout=5000)
                await btn.click(timeout=8000)
                if await _verify_navigated():
                    emit({"type": "status", "message": f"Opened page {next_page_num} via pagination button."})
                    return True
            except Exception:
                continue

        # 2) air3-token Upwork buttons
        try:
            btn = page.locator("button.air3-token").filter(has_text=re.compile(f"^{next_str}$")).last
            if await btn.count():
                await btn.scroll_into_view_if_needed(timeout=5000)
                await btn.click(timeout=8000)
                if await _verify_navigated():
                    emit({"type": "status", "message": f"Opened page {next_page_num} via air3-token."})
                    return True
        except Exception:
            pass

        # 3) ">" chevron — last one on page (pagination row)
        for loc in (
            page.get_by_role("button", name=">", exact=True),
            page.locator('[data-test="pagination-next"]'),
            page.get_by_role("button", name="Next", exact=True),
        ):
            try:
                btn = loc.last
                if await btn.count() == 0:
                    continue
                await btn.scroll_into_view_if_needed(timeout=5000)
                await btn.click(timeout=8000)
                if await _verify_navigated():
                    emit({"type": "status", "message": f"Opened page {next_page_num} via next arrow."})
                    return True
            except Exception:
                continue

        clicked = await page.evaluate(
            r"""(nextPageNum) => {
                const isVisible = (el) => {
                    if (!el) return false;
                    const r = el.getBoundingClientRect();
                    if (r.width === 0 || r.height === 0) return false;
                    const s = getComputedStyle(el);
                    return s.visibility !== 'hidden' && s.display !== 'none';
                };
                const isDisabled = (el) =>
                    el.disabled || el.getAttribute('aria-disabled') === 'true';

                const findPaginationRoot = () => {
                    const selectors = [
                        '[data-test="pagination"]',
                        'nav[aria-label*="Pagination" i]',
                        '[class*="pagination" i]',
                        '[data-ev-label="pagination"]',
                    ];
                    for (const sel of selectors) {
                        const el = document.querySelector(sel);
                        if (el) return el;
                    }
                    return null;
                };

                const clickEl = (el) => {
                    if (!el || !isVisible(el) || isDisabled(el)) return false;
                    el.scrollIntoView({ block: 'center', behavior: 'instant' });
                    el.click();
                    return true;
                };

                const root = findPaginationRoot();
                const nextStr = String(nextPageNum);
                const candidates = root
                    ? [...root.querySelectorAll('button, a, [role="button"], span[role="button"]')]
                    : [...document.querySelectorAll('button, a, [role="button"], span[role="button"]')];

                // 1) Click the next page number (e.g. "2" when on page 1)
                for (const el of candidates) {
                    const text = (el.textContent || '').trim();
                    if (text === nextStr && clickEl(el)) return 'number';
                }

                // 2) Find current page (aria-current / active) → click the next numeric sibling
                if (root) {
                    const pageEls = [...root.querySelectorAll('button, a, [role="button"]')];
                    let currentIdx = pageEls.findIndex(
                        (el) =>
                            el.getAttribute('aria-current') === 'page' ||
                            el.classList.contains('active') ||
                            el.getAttribute('aria-selected') === 'true'
                    );
                    if (currentIdx < 0) {
                        currentIdx = pageEls.findIndex((el) => /^\\d+$/.test((el.textContent || '').trim()));
                    }
                    if (currentIdx >= 0) {
                        for (let i = currentIdx + 1; i < pageEls.length; i++) {
                            const text = (pageEls[i].textContent || '').trim();
                            if (/^\\d+$/.test(text) && clickEl(pageEls[i])) return 'sibling';
                        }
                    }
                }

                // 3) Pagination arrow ">" / chevron next
                for (const el of candidates) {
                    const text = (el.textContent || '').trim();
                    const label = (el.getAttribute('aria-label') || '').trim().toLowerCase();
                    if (
                        (text === '>' || text === '›' || text === '→') ||
                        label.includes('next page') ||
                        label === 'next'
                    ) {
                        if (clickEl(el)) return 'arrow';
                    }
                }

                // 4) Fallback: visible "Next" text button (never "Next.js")
                const isNextLabel = (el) => {
                    const label = (el.getAttribute('aria-label') || '').trim().toLowerCase();
                    const text = (el.textContent || '').trim();
                    if (label === 'next' || label === 'go to next page') return true;
                    return /^next$/i.test(text);
                };
                for (const el of candidates) {
                    if (!isNextLabel(el)) continue;
                    if (/next\\.js/i.test(el.textContent || '')) continue;
                    if (clickEl(el)) return 'next';
                }
                return null;
            }""",
            next_page_num,
        )
        if clicked:
            await page.wait_for_load_state("domcontentloaded")
            if await _verify_navigated():
                emit({"type": "status", "message": f"Opened page {next_page_num} via JS click."})
                return True

        # 4) URL fallback — navigate directly to page 2, 3, ...
        next_url = build_search_url(keyword, page=next_page_num)
        emit({"type": "status", "message": f"Trying URL for page {next_page_num}..."})
        await page.goto(next_url, wait_until="domcontentloaded", timeout=90000)
        await asyncio.sleep(3)
        if await count_freelancer_links(page) > 0:
            emit({"type": "status", "message": f"Opened page {next_page_num} via URL."})
            return True

        emit({"type": "status", "message": f"Pagination to page {next_page_num} failed."})
        return False
    except Exception as exc:
        emit({"type": "status", "message": f"Pagination error: {exc}"})
        return False


CARDS_DEBUG_PATH = OUTPUT_DIR / "cards_debug.jsonl"


def dump_card_debug(item: dict, page_num: int) -> None:
    """One line per checked card — what badges were detected and why."""
    try:
        with CARDS_DEBUG_PATH.open("a", encoding="utf-8") as f:
            f.write(
                json.dumps(
                    {
                        "page": page_num,
                        "name": item.get("name", ""),
                        "url": item.get("url", ""),
                        "tr_plus": bool(item.get("has_top_rated_plus")),
                        "tr": bool(item.get("has_top_rated")),
                        "rt": bool(item.get("has_rising_talent")),
                        "expert_vetted": bool(item.get("has_expert_vetted")),
                        "available_now": bool(item.get("has_available_now")),
                        "evidence": item.get("badge_evidence", ""),
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
    except Exception:
        pass


SPREADSHEET_FIELDS = ("name", "country", "link")


def profile_to_row(profile: ProfileResult) -> dict[str, str]:
    return {
        "name": profile.name,
        "country": profile.country,
        "link": profile.url,
    }


def flush_results_batch(
    batch: list[ProfileResult],
    csv_path: Path,
    emit: Callable[[dict], None],
) -> None:
    append_to_csv(batch, csv_path)
    if sheets_configured():
        try:
            n = append_profiles(batch)
            emit(
                {
                    "type": "status",
                    "message": f"Google Sheet updated — {n} rows → Upwork_Freelancers (name, country, link)",
                }
            )
        except Exception as exc:
            emit({"type": "status", "message": f"Google Sheet error (CSV saved): {exc}"})
    else:
        emit(
            {
                "type": "status",
                "message": f"CSV updated — {len(batch)} rows → {csv_path.name} (add data/google_credentials.json for Google Sheets)",
            }
        )


def write_csv(profiles: list[ProfileResult], csv_path: Path) -> None:
    import csv

    csv_path.parent.mkdir(parents=True, exist_ok=True)
    with csv_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=SPREADSHEET_FIELDS)
        writer.writeheader()
        for p in profiles:
            writer.writerow(profile_to_row(p))


def append_to_csv(profiles: list[ProfileResult], csv_path: Path) -> None:
    import csv

    with csv_path.open("a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=SPREADSHEET_FIELDS)
        for p in profiles:
            writer.writerow(profile_to_row(p))


async def run_scraper(
    keyword: str,
    emit: Callable[[dict], None],
    start_page: int = 1,
) -> None:
    if controller.is_running:
        emit({"type": "error", "message": "A scrape is already running."})
        return

    controller.reset()
    controller._running = True
    keyword = keyword.strip()
    if not keyword:
        emit({"type": "error", "message": "Please enter a keyword."})
        controller._running = False
        return

    seen_urls: set[str] = set()
    pending_spreadsheet: list[ProfileResult] = []
    total_matched = 0
    total_list_scanned = 0
    total_profile_checked = 0
    skip_counts: dict[str, int] = {}
    csv_path = OUTPUT_DIR / "results.csv"
    start_page = max(1, int(start_page))
    # Start page goes straight into the URL (&page=N) — no Next-clicking to skip ahead
    search_url = build_search_url(keyword, page=start_page)

    emit({"type": "filters", "message": filter_summary()})
    if sheets_configured():
        emit({"type": "status", "message": "Google Sheets ready — results append to Upwork_Freelancers every 5 matches."})
    elif oauth_client_path().is_file():
        emit(
            {
                "type": "status",
                "message": "Google Sheets: run scripts/google_oauth_setup.py once, then results will sync every 5 matches.",
            }
        )
    else:
        emit(
            {
                "type": "status",
                "message": "Google Sheets not configured — saving to output/results.csv only.",
            }
        )
    if start_page > 1:
        emit(
            {
                "type": "status",
                "message": f'Starting search for "{keyword}" directly on page {start_page} (&page={start_page} in URL)...',
            }
        )
    else:
        emit({"type": "status", "message": f'Starting search for "{keyword}"...'})

    try:
        OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        write_csv([], csv_path)
        CARDS_DEBUG_PATH.write_text("", encoding="utf-8")

        def emit_msg(event: dict) -> None:
            emit(event)

        def record_match(profile: ProfileResult) -> None:
            nonlocal total_matched
            total_matched += 1
            pending_spreadsheet.append(profile)
            emit(
                {
                    "type": "result",
                    "profile": asdict(profile),
                    "total": total_matched,
                    "scanned": total_list_scanned,
                }
            )
            if len(pending_spreadsheet) >= 5:
                batch = pending_spreadsheet[:5]
                pending_spreadsheet[:] = pending_spreadsheet[5:]
                flush_results_batch(batch, csv_path, emit)

        async def check_profile_in_new_tab(context, url: str) -> tuple[bool, str, str]:
            """Open profile in its own tab, check Work history, then close it.
            Returns (ok, reason, country from the profile page)."""
            tab = await context.new_page()
            try:
                return await check_profile_contracts(tab, url, emit)
            finally:
                try:
                    await tab.close()
                except Exception:
                    pass

        async def stage2_check(context, search_page, url: str) -> tuple[bool, str, str]:
            """Stage 2 with rate-limit handling: on "Sorry, something went wrong",
            wait 30 min, refresh the list page, then retry the same profile."""
            while not controller._stop.is_set():
                ok, reason, country = await check_profile_in_new_tab(context, url)
                if reason != "rate limited":
                    return ok, reason, country
                if not await rate_limit_cooldown(search_page, emit, minutes=30):
                    return False, "stopped", ""
            return False, "stopped", ""

        async with browser_session(emit=emit_msg) as context:
            search_page = context.pages[0] if context.pages else await context.new_page()

            # Warm up on Upwork home first — CloakBrowser passes CF easier than deep-linking search
            emit({"type": "status", "message": "Opening Upwork (pass Cloudflare here if shown)..."})
            await search_page.goto("https://www.upwork.com/", wait_until="domcontentloaded", timeout=90000)
            if not await wait_for_manual_cloudflare(search_page, emit):
                return

            # Login first — logged-in accounts see freelancer details. Persistent
            # profile keeps the session, so this is instant on later runs.
            if not await wait_for_login(search_page, emit):
                return

            emit({"type": "status", "message": f"Opening search for \"{keyword}\"..."})
            await search_page.goto(search_url, wait_until="domcontentloaded", timeout=90000)
            if await is_cloudflare_challenge(search_page):
                emit({"type": "waiting_cf", "message": "Cloudflare on search page — pass it in CloakBrowser, then click Continue."})
                if not await wait_for_manual_cloudflare(search_page, emit):
                    return

            await apply_upwork_search_filters(search_page, emit)
            page_num = start_page
            emit({"type": "status", "message": f"Step 2 — page {page_num}: scroll down → check each card → next page."})

            while not controller._stop.is_set():
                if not await ensure_clear(search_page, emit):
                    break

                emit({"type": "status", "message": f"Page {page_num} — checking freelancers one by one..."})

                at_page_bottom = False
                while not at_page_bottom and not controller._stop.is_set():
                    if not await ensure_clear(search_page, emit):
                        break

                    raw_cards = await extract_list_cards(search_page)
                    if not raw_cards and await is_cloudflare_challenge(search_page):
                        if not await wait_until_clear(search_page, emit):
                            break
                        continue

                    processed_any = False

                    for item in raw_cards:
                        if controller._stop.is_set():
                            break

                        url = normalize_profile_url(item.get("url", ""))
                        if not url or url in seen_urls:
                            continue

                        seen_urls.add(url)
                        total_list_scanned += 1
                        processed_any = True
                        name = item.get("name", "Unknown")
                        emit(
                            {
                                "type": "status",
                                "message": f"Checking #{total_list_scanned} on page {page_num}: {name}",
                            }
                        )

                        dump_card_debug({**item, "url": url}, page_num)
                        card = card_from_list_item({**item, "url": url})
                        passed_card, reason = verify_list_card(card, use_ollama=True)
                        if passed_card is None:
                            skip_counts[f"list:{reason}"] = skip_counts.get(f"list:{reason}", 0) + 1
                            evidence = item.get("badge_evidence", "")
                            emit(
                                {
                                    "type": "status",
                                    "message": f"Skipped {name}: {reason}" + (f" [{evidence}]" if evidence else ""),
                                }
                            )
                            continue

                        total_profile_checked += 1
                        emit(
                            {
                                "type": "status",
                                "message": f"Stage 2 — Work history check ({total_profile_checked}): {passed_card.name}",
                            }
                        )

                        try:
                            ok, contract_reason, profile_country = await stage2_check(context, search_page, url)
                        except Exception:
                            skip_counts["profile error"] = skip_counts.get("profile error", 0) + 1
                            continue

                        if not ok:
                            if contract_reason != "stopped":
                                skip_counts[f"profile:{contract_reason}"] = skip_counts.get(f"profile:{contract_reason}", 0) + 1
                                emit({"type": "status", "message": f"Skipped {passed_card.name}: {contract_reason}"})
                            continue

                        if profile_country:
                            passed_card.location = profile_country
                        record_match(raw_to_result(passed_card))

                    if controller._stop.is_set():
                        break

                    if processed_any:
                        continue

                    emit({"type": "status", "message": f"Scrolling down on page {page_num}..."})
                    count_before = await count_freelancer_links(search_page)
                    can_scroll = await scroll_step_down(search_page)
                    await asyncio.sleep(2)
                    count_after = await count_freelancer_links(search_page)
                    if count_after > count_before:
                        continue
                    if not can_scroll:
                        # Final pass — cards at the very bottom (above pagination) load here
                        final_cards = await extract_list_cards(search_page)
                        for item in final_cards:
                            if controller._stop.is_set():
                                break
                            url = normalize_profile_url(item.get("url", ""))
                            if not url or url in seen_urls:
                                continue
                            seen_urls.add(url)
                            total_list_scanned += 1
                            name = item.get("name", "Unknown")
                            emit(
                                {
                                    "type": "status",
                                    "message": f"Checking #{total_list_scanned} on page {page_num}: {name}",
                                }
                            )
                            dump_card_debug({**item, "url": url}, page_num)
                            card = card_from_list_item({**item, "url": url})
                            passed_card, reason = verify_list_card(card, use_ollama=True)
                            if passed_card is None:
                                skip_counts[f"list:{reason}"] = skip_counts.get(f"list:{reason}", 0) + 1
                                evidence = item.get("badge_evidence", "")
                                emit({"type": "status", "message": f"Skipped {name}: {reason}" + (f" [{evidence}]" if evidence else "")})
                                continue
                            total_profile_checked += 1
                            try:
                                ok, contract_reason, profile_country = await stage2_check(context, search_page, url)
                            except Exception:
                                skip_counts["profile error"] = skip_counts.get("profile error", 0) + 1
                                continue
                            if not ok:
                                if contract_reason != "stopped":
                                    skip_counts[f"profile:{contract_reason}"] = skip_counts.get(f"profile:{contract_reason}", 0) + 1
                                    emit({"type": "status", "message": f"Skipped {name}: {contract_reason}"})
                                continue
                            if profile_country:
                                passed_card.location = profile_country
                            record_match(raw_to_result(passed_card))
                        emit(
                            {
                                "type": "status",
                                "message": f"Bottom of page {page_num} — opening pagination...",
                            }
                        )
                        at_page_bottom = True

                    top_skip = max(skip_counts, key=skip_counts.get) if skip_counts else ""
                    emit(
                        {
                            "type": "status",
                            "message": (
                                f"Matched {total_matched} · checked {total_list_scanned}"
                                + (f" · top skip: {top_skip}" if top_skip else "")
                            ),
                        }
                    )

                if controller._stop.is_set():
                    break

                emit(
                    {
                        "type": "status",
                        "message": f"Page {page_num} done — clicking page {page_num + 1} in navigation...",
                    }
                )
                navigated = False
                for attempt in range(3):
                    if await go_to_next_page(search_page, page_num, keyword, emit):
                        navigated = True
                        break
                    emit(
                        {
                            "type": "status",
                            "message": f"Pagination retry {attempt + 1}/3...",
                        }
                    )
                    await asyncio.sleep(2)

                if navigated:
                    page_num += 1
                    await wait_for_page_after_nav(search_page, page_num, emit)
                    if await is_cloudflare_challenge(search_page):
                        await wait_until_clear(search_page, emit)
                    await scroll_to_top(search_page)
                else:
                    emit(
                        {
                            "type": "status",
                            "message": "Could not click next page — finished after this page.",
                        }
                    )
                    break

            # Keep browser open so you can inspect / pass Cloudflare on next page
            emit({"type": "status", "message": "Scrape ended — Chrome window left open. Close it manually or click Stop."})

        if pending_spreadsheet:
            flush_results_batch(pending_spreadsheet, csv_path, emit)
            pending_spreadsheet.clear()

        summary = (
            f"{total_matched} matched · {total_list_scanned} list scanned · "
            f"{total_profile_checked} profiles opened"
        )
        if skip_counts:
            breakdown = ", ".join(f"{k}: {v}" for k, v in sorted(skip_counts.items(), key=lambda x: -x[1])[:4])
            summary += f" ({breakdown})"

        if controller._stop.is_set():
            emit({"type": "stopped", "total": total_matched, "scanned": total_list_scanned, "message": f"Stopped. {summary}."})
        else:
            emit({"type": "done", "total": total_matched, "scanned": total_list_scanned, "message": f"Finished. {summary}."})

    except Exception as exc:
        if pending_spreadsheet:
            flush_results_batch(pending_spreadsheet, csv_path, emit)
            pending_spreadsheet.clear()
        emit({"type": "error", "message": str(exc)})
    finally:
        controller._running = False
        if controller._stop.is_set():
            await close_active_context()


async def event_stream(keyword: str, start_page: int = 1) -> AsyncIterator[str]:
    queue: asyncio.Queue[Optional[dict]] = asyncio.Queue()

    def emit(event: dict) -> None:
        queue.put_nowait(event)

    task = asyncio.create_task(run_scraper(keyword, emit, start_page=start_page))

    try:
        while True:
            event = await queue.get()
            if event is None:
                break
            yield f"data: {json.dumps(event)}\n\n"
            if event.get("type") in ("done", "stopped", "error"):
                break
    finally:
        if not task.done():
            controller.request_stop()
            await task
