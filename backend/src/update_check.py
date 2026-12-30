"""Update notice for self-hosted installs (#520).

A container cannot replace its own image, so a self-hosted instance does not update itself: once a
day it asks GitHub for the latest published release and, when that is newer than the running
version, the Settings and Status pages say so and link to the release notes and the update steps.

* One unauthenticated request a day to the GitHub API, sending only the app's User-Agent.
* Opt out with ``SCRYME_UPDATE_CHECK=false``. Never runs in read-only (demo) mode, nor in the
  desktop app, which has its own updater (``desktop/src/updates.js``).
* The result lives in memory only. A failed check keeps the previous answer, and the notice is
  built from the version number alone — nothing else from the response reaches a page.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import httpx
import structlog

from src import __version__
from src.config import Settings, get_settings

log = structlog.get_logger()

LATEST_RELEASE_API = "https://api.github.com/repos/Leyline-Coding/scryme/releases/latest"
RELEASES_URL = "https://github.com/Leyline-Coding/scryme/releases"
UPDATE_GUIDE_URL = "https://docs.scryme.app/getting-started/self-hosting/#upgrading"

_TIMEOUT = 15.0
_VERSION = re.compile(r"v?(\d+)\.(\d+)\.(\d+)")

# The newest released version seen by the last successful check, e.g. "0.32.0".
_latest: str | None = None


@dataclass(frozen=True)
class UpdateNotice:
    version: str
    current: str
    release_url: str
    guide_url: str = UPDATE_GUIDE_URL


def parse_version(text: object) -> tuple[int, int, int] | None:
    """``"v0.32.0"`` / ``"0.32.0"`` → ``(0, 32, 0)``; anything else (pre-releases, junk) → None."""
    match = _VERSION.fullmatch(text) if isinstance(text, str) else None
    return (int(match[1]), int(match[2]), int(match[3])) if match else None


def is_newer(candidate: object, current: object) -> bool:
    a, b = parse_version(candidate), parse_version(current)
    return a is not None and b is not None and a > b


def enabled(settings: Settings | None = None) -> bool:
    s = settings or get_settings()
    return s.update_check and not s.read_only and not s.lan_guard


async def _fetch_latest(client: httpx.AsyncClient) -> str | None:
    resp = await client.get(LATEST_RELEASE_API, headers={"Accept": "application/vnd.github+json"})
    resp.raise_for_status()
    payload = resp.json()
    tag = payload.get("tag_name") if isinstance(payload, dict) else None
    version = parse_version(tag)
    return ".".join(map(str, version)) if version else None


async def refresh(client: httpx.AsyncClient | None = None) -> str | None:
    """Ask GitHub for the latest release and remember its version. Returns the version now known;
    on any failure the previous answer is kept."""
    global _latest
    if not enabled():
        _latest = None
        return None
    try:
        if client is not None:
            found = await _fetch_latest(client)
        else:
            ua = get_settings().scryfall_user_agent
            async with httpx.AsyncClient(
                timeout=_TIMEOUT, headers={"User-Agent": ua}, follow_redirects=True
            ) as own:
                found = await _fetch_latest(own)
    except (httpx.HTTPError, ValueError) as exc:
        log.warning("update_check.failed", error=str(exc))
        return _latest
    if found is None:
        log.warning("update_check.unreadable_release")
        return _latest
    _latest = found
    log.info("update_check.done", latest=found, current=__version__)
    return _latest


def available_update() -> UpdateNotice | None:
    """The notice to show, or None when up to date, unknown, or the check is switched off."""
    if _latest is None or not enabled() or not is_newer(_latest, __version__):
        return None
    return UpdateNotice(
        version=_latest, current=__version__, release_url=f"{RELEASES_URL}/tag/v{_latest}"
    )


def reset() -> None:
    """Forget the last answer (tests)."""
    global _latest
    _latest = None
