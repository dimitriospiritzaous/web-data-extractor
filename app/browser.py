"""CloakBrowser only — one stealth Chromium session per app run."""

import asyncio
import platform
import random
import subprocess
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator, Optional

from playwright.async_api import BrowserContext

ROOT = Path(__file__).resolve().parent.parent
CLOAK_PROFILE = ROOT / "data" / "cloak_profile"
FINGERPRINT_SEED_FILE = ROOT / "data" / "cloak_fingerprint_seed.txt"

_active_context: Optional[BrowserContext] = None


def _stable_fingerprint_seed() -> int:
    """One fingerprint seed, created once and reused forever.

    CloakBrowser's default randomizes the seed EVERY launch — with a persistent
    profile that means same cookies + new device fingerprint each run, which is
    a classic bot signal and causes Cloudflare challenge loops."""
    try:
        if FINGERPRINT_SEED_FILE.exists():
            return int(FINGERPRINT_SEED_FILE.read_text().strip())
    except Exception:
        pass
    seed = random.randint(10000, 99999)
    try:
        FINGERPRINT_SEED_FILE.parent.mkdir(parents=True, exist_ok=True)
        FINGERPRINT_SEED_FILE.write_text(str(seed), encoding="utf-8")
    except Exception:
        pass
    return seed


async def close_active_context() -> None:
    """Close the browser so a new Run does not open a second window."""
    global _active_context

    if _active_context is not None:
        try:
            await _active_context.close()
        except Exception:
            pass
        _active_context = None


def _kill_stale_profile_browser() -> None:
    """Kill orphaned browser processes still locking the profile (e.g. the
    window left open from a previous run after the server restarted)."""
    try:
        subprocess.run(
            ["pkill", "-f", str(CLOAK_PROFILE)],
            check=False,
            capture_output=True,
            timeout=10,
        )
    except Exception:
        pass
    for name in ("SingletonLock", "SingletonSocket", "SingletonCookie"):
        try:
            (CLOAK_PROFILE / name).unlink(missing_ok=True)
        except Exception:
            pass


async def _launch_cloak_context(emit=None) -> BrowserContext:
    from cloakbrowser import launch_persistent_context_async

    if emit:
        emit(
            {
                "type": "status",
                "message": "Launching CloakBrowser...",
            }
        )
    CLOAK_PROFILE.mkdir(parents=True, exist_ok=True)

    fp_platform = "macos" if platform.system() == "Darwin" else "windows"
    common = dict(
        headless=False,
        humanize=True,
        # "careful" = slower, deliberate actions + idle micro-movements between
        # them — best preset for sites with behavioral detection like Upwork
        human_preset="careful",
        viewport={"width": 1400, "height": 900},
    )

    try:
        # stealth_args=False drops CloakBrowser's defaults (--no-sandbox + random
        # per-launch fingerprint seed). We supply our own: sandbox ON (like real
        # Chrome, no warning bar) and a STABLE seed matching the persistent profile.
        return await launch_persistent_context_async(
            str(CLOAK_PROFILE),
            stealth_args=False,
            args=[
                f"--fingerprint={_stable_fingerprint_seed()}",
                f"--fingerprint-platform={fp_platform}",
                "--fingerprint-storage-quota=5000",
            ],
            **common,
        )
    except Exception:
        # Some environments require the default stealth args (incl. --no-sandbox)
        return await launch_persistent_context_async(
            str(CLOAK_PROFILE),
            args=["--fingerprint-storage-quota=5000"],
            **common,
        )


@asynccontextmanager
async def browser_session(emit=None) -> AsyncIterator[BrowserContext]:
    """Launch exactly one CloakBrowser window. Closes any previous session first."""
    global _active_context

    await close_active_context()

    try:
        _active_context = await _launch_cloak_context(emit)
    except ImportError:
        if emit:
            emit(
                {
                    "type": "error",
                    "message": "CloakBrowser not installed. Run: pip install cloakbrowser",
                }
            )
        raise
    except Exception as exc:
        # Profile locked by an orphaned browser from a previous run — kill it and retry
        if "existing browser session" in str(exc) or "already in use" in str(exc).lower():
            if emit:
                emit({"type": "status", "message": "Profile in use by old browser — closing it and retrying..."})
            _kill_stale_profile_browser()
            await asyncio.sleep(2)
            try:
                _active_context = await _launch_cloak_context(emit)
            except Exception as exc2:
                if emit:
                    emit({"type": "error", "message": f"CloakBrowser failed to launch: {exc2}"})
                raise
        else:
            if emit:
                emit({"type": "error", "message": f"CloakBrowser failed to launch: {exc}"})
            raise

    try:
        yield _active_context
    finally:
        pass  # Closed on next Run or Stop via close_active_context()
