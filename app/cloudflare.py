import asyncio
from typing import Callable

from playwright.async_api import Page

from app.controller import controller

DETECT_CF_JS = """() => {
    const title = (document.title || '').toLowerCase();
    const body = (document.body?.innerText || '').toLowerCase();
    const html = (document.documentElement?.innerHTML || '').toLowerCase();

    if (['just a moment', 'attention required', 'please wait', 'um momento'].some(m => title.includes(m))) {
        return true;
    }
    const markers = [
        'verify you are human',
        'checking your browser',
        'checking if the site connection is secure',
        'cf-turnstile',
        'challenge-platform',
        'challenges.cloudflare.com',
        'needs to review the security of your connection',
        'performing security verification',
        'ray id',
    ];
    if (markers.some(m => body.includes(m) || html.includes(m))) {
        return true;
    }
    if (document.querySelector(
        '#challenge-form, .cf-turnstile, [class*="turnstile"], iframe[src*="challenges.cloudflare"], iframe[src*="cloudflare"]'
    )) {
        return true;
    }
    return false;
}"""

DETECT_SEARCH_READY_JS = """() => {
    if (document.querySelector(
        '#challenge-form, .cf-turnstile, iframe[src*="challenges.cloudflare"], iframe[src*="cloudflare"]'
    )) {
        return false;
    }
    const title = (document.title || '').toLowerCase();
    if (title.includes('just a moment') || title.includes('attention required')) {
        return false;
    }
    const body = (document.body?.innerText || '').toLowerCase();
    if (body.includes('verify you are human') || body.includes('checking your browser')) {
        return false;
    }
    const freelancers = document.querySelectorAll('a[href*="/freelancers/~"]').length;
    if (freelancers > 0) return true;
    const onSearch = window.location.pathname.includes('/search/talent');
    const hasUpworkChrome = !!document.querySelector(
        'header, nav, [data-test="upwork-logo"], a[href*="upwork.com"]'
    );
    if (onSearch && hasUpworkChrome) return true;
    const loggedIn = !!document.querySelector(
        '[data-cy="user-menu"], [data-test="user-menu"], [data-test="nav-user"], nav'
    );
    return onSearch && loggedIn;
}"""

DETECT_LOGIN_PAGE_JS = """() => {
    const path = window.location.pathname.toLowerCase();
    const body = (document.body?.innerText || '').toLowerCase();
    if (path.includes('/login') || path.includes('/account-security/login')) return true;
    if (body.includes('log in to upwork') && body.includes('password')) return true;
    return !!document.querySelector('input[type="password"], #login_password');
}"""

DETECT_LOGGED_IN_JS = """() => {
    if (document.querySelector(
        '[data-test="user-menu"], [data-cy="user-menu"], [data-test="nav-user"], ' +
        '[aria-label*="account menu" i], button[aria-label*="profile" i], ' +
        'a[href*="/nx/find-work"], a[href*="/ab/account-security/logout"], ' +
        '[data-test="sidebar-profile"], img[alt*="profile" i]'
    )) return true;
    const path = window.location.pathname.toLowerCase();
    if (path.includes('/nx/find-work') || path.includes('/nx/workspaces') || path.includes('/nx/plans')) return true;
    return false;
}"""

LOGIN_URL = "https://www.upwork.com/ab/account-security/login"


async def is_cloudflare_challenge(page: Page) -> bool:
    try:
        return bool(await page.evaluate(DETECT_CF_JS))
    except Exception:
        title = (await page.title()).lower()
        return "just a moment" in title or "verify you are human" in title


async def is_search_page_ready(page: Page) -> bool:
    try:
        return bool(await page.evaluate(DETECT_SEARCH_READY_JS))
    except Exception:
        return False


async def is_login_page(page: Page) -> bool:
    try:
        return bool(await page.evaluate(DETECT_LOGIN_PAGE_JS))
    except Exception:
        return False


async def is_logged_in(page: Page) -> bool:
    try:
        if await page.evaluate(DETECT_LOGGED_IN_JS):
            return True
    except Exception:
        pass
    return await has_login_cookies(page)


async def has_login_cookies(page: Page) -> bool:
    """Persistent profile keeps Upwork auth cookies — most reliable logged-in signal."""
    try:
        cookies = await page.context.cookies("https://www.upwork.com")
    except Exception:
        return False
    names = {c.get("name", "") for c in cookies}
    return bool(names & {"user_uid", "console_user", "master_access_token", "oauth2_global_js_token"})


async def wait_for_login(page: Page, emit: Callable[[dict], None]) -> bool:
    """Open the login page and pause until the user logs in (auto-detected),
    or clicks Continue in the UI to proceed anyway."""
    from app.controller import controller

    if await is_cloudflare_challenge(page):
        if not await wait_for_manual_cloudflare(page, emit):
            return False

    if await is_logged_in(page):
        emit({"type": "status", "message": "Already logged in to Upwork — starting."})
        return True

    try:
        if not await is_login_page(page):
            await page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=90000)
            await asyncio.sleep(2)
    except Exception:
        pass

    if await is_cloudflare_challenge(page):
        if not await wait_for_manual_cloudflare(page, emit):
            return False
        if await is_logged_in(page):
            emit({"type": "status", "message": "Logged in — starting."})
            return True

    controller.waiting_for_cloudflare = True
    emit(
        {
            "type": "waiting_cf",
            "message": "Log in to Upwork in the CloakBrowser window. I'll continue automatically — or click “Continue” here when done.",
        }
    )

    polls = 0
    while not controller._stop.is_set():
        if await is_logged_in(page):
            controller.waiting_for_cloudflare = False
            emit({"type": "status", "message": "Login detected — starting search."})
            return True

        controller._cloudflare_continue.clear()
        try:
            await asyncio.wait_for(controller._cloudflare_continue.wait(), timeout=2)
        except asyncio.TimeoutError:
            polls += 1
            if polls % 15 == 0:
                emit(
                    {
                        "type": "waiting_cf",
                        "message": "Still waiting for login — log in in the CloakBrowser window, then click “Continue”.",
                    }
                )
            continue

        if controller._stop.is_set():
            break

        # User clicked Continue — trust them and proceed
        controller.waiting_for_cloudflare = False
        emit({"type": "status", "message": "Continuing — opening search."})
        return True

    controller.waiting_for_cloudflare = False
    return False


async def can_proceed_after_cloudflare(page: Page) -> bool:
    """True when Cloudflare is gone and we can continue (search page or logged-in Upwork)."""
    if await is_cloudflare_challenge(page):
        return False
    if await is_search_page_ready(page):
        return True
    try:
        url = page.url.lower()
    except Exception:
        return False
    if "upwork.com" not in url:
        return False
    if "/search/talent" in url:
        return True
    return not await is_login_page(page)


async def wait_until_clear(page: Page, emit: Callable[[dict], None], timeout_s: int = 0) -> bool:
    """Wait for the Cloudflare challenge to be solved manually — NO time limit
    by default. Resumes within ~1s of the challenge disappearing."""
    announced = False
    clear_streak = 0

    while not controller._stop.is_set():
        if await is_cloudflare_challenge(page):
            clear_streak = 0
            if not announced:
                emit(
                    {
                        "type": "cloudflare",
                        "message": "Cloudflare blocking — solve it in the browser, scraping resumes automatically.",
                    }
                )
                announced = True
            await asyncio.sleep(1)
            continue

        # Require two consecutive clear checks so we don't resume mid-reload
        clear_streak += 1
        if clear_streak >= 2:
            if announced:
                emit({"type": "status", "message": "Cloudflare passed — continuing."})
            return True
        await asyncio.sleep(1)

    return False


async def ensure_clear(page: Page, emit: Callable[[dict], None]) -> bool:
    """Clear CF if present, then give the search page a moment to render."""
    if await is_cloudflare_challenge(page):
        if not await wait_until_clear(page, emit):
            return False
    for _ in range(60):
        if controller._stop.is_set():
            return False
        if await is_search_page_ready(page):
            return True
        if await is_cloudflare_challenge(page):
            if not await wait_until_clear(page, emit):
                return False
        await asyncio.sleep(1)
    # Page never signalled "ready" — proceed anyway, the scrape loop handles it
    return True


def _waiting_cf_message(page_url: str, on_login: bool, on_cf: bool) -> str:
    if on_cf:
        return (
            "Cloudflare blocked CloakBrowser — complete the challenge manually. "
            "In the Chrome window: click “Verify you are human”, wait for Upwork to load, "
            "then click “Continue” here."
        )
    if on_login:
        return "Log in to Upwork in the Chrome window, then click “Continue” here."
    if "/search/talent" in page_url:
        return "Upwork search is open — click “Continue” here to start."
    return "Pass Cloudflare / log in to Upwork in the Chrome window, then click “Continue” here."


async def wait_for_manual_cloudflare(page: Page, emit: Callable[[dict], None]) -> bool:
    """Pause until the user passes Cloudflare manually and clicks Continue (or page becomes ready)."""
    from app.controller import controller

    if await can_proceed_after_cloudflare(page):
        emit({"type": "status", "message": "Upwork search already ready."})
        return True

    controller.waiting_for_cloudflare = True
    last_hint = ""

    async def _emit_waiting() -> None:
        nonlocal last_hint
        on_cf = await is_cloudflare_challenge(page)
        on_login = await is_login_page(page)
        try:
            url = page.url
        except Exception:
            url = ""
        msg = _waiting_cf_message(url, on_login, on_cf)
        if msg != last_hint:
            last_hint = msg
            emit({"type": "waiting_cf", "message": msg})

    await _emit_waiting()
    polls = 0

    while not controller._stop.is_set():
        if await can_proceed_after_cloudflare(page):
            controller.waiting_for_cloudflare = False
            emit({"type": "status", "message": "Cloudflare passed — starting scrape."})
            return True

        polls += 1
        if polls % 8 == 0:
            await _emit_waiting()

        controller._cloudflare_continue.clear()
        try:
            await asyncio.wait_for(controller._cloudflare_continue.wait(), timeout=0.75)
        except asyncio.TimeoutError:
            continue

        if controller._stop.is_set():
            controller.waiting_for_cloudflare = False
            return False

        if await can_proceed_after_cloudflare(page):
            controller.waiting_for_cloudflare = False
            emit({"type": "status", "message": "Continuing — Upwork looks ready."})
            return True

        if await is_cloudflare_challenge(page):
            try:
                emit({"type": "waiting_cf", "message": "Still on Cloudflare — reloading page once..."})
                await page.reload(wait_until="domcontentloaded", timeout=60000)
                await asyncio.sleep(3)
            except Exception:
                pass
            if await can_proceed_after_cloudflare(page):
                controller.waiting_for_cloudflare = False
                emit({"type": "status", "message": "Continuing after reload."})
                return True

        await _emit_waiting()

    controller.waiting_for_cloudflare = False
    return False
