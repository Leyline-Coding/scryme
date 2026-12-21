"""Local card-image cache.

Images are stored under the data volume sharded by the first two hex chars of the Scryfall id
(``images/<ab>/<id>.jpg``) to avoid huge flat directories, and served at ``/images/...``.
Downloads honor the same throttle/headers as the rest of the Scryfall client. Per Scryfall's
policy, mass image needs are satisfied by caching rather than repeated hotlinking.

**The file on disk is the truth (#461).** ``cards.image_status`` is a record of it, kept for
counting, and the two can drift: an image directory that was moved, restored without, or cleared.
So nothing here decides what to download from the status. :func:`ImageCache.reconcile_owned`
compares the two for owned cards, corrects the status, and reports which images are missing;
the backfill downloads exactly those. It runs after an import, after a scan, and on a schedule,
so a collection's images are cached without anyone asking.
"""

from __future__ import annotations

import asyncio

import structlog
from sqlalchemy import select

from src.config import Settings, get_settings
from src.db import SessionLocal
from src.models import Card, CollectionCard
from src.scryfall.client import ScryfallClient
from src.scryfall.mapping import image_url

log = structlog.get_logger()

# Consecutive failed downloads after which a backfill stops: the machine is offline, or Scryfall
# is refusing, and hammering through a whole collection would help neither.
_GIVE_UP_AFTER = 5


class ImageCache:
    def __init__(self, settings: Settings | None = None):
        self._settings = settings or get_settings()

    def _rel(self, scryfall_id: str, size: str) -> str:
        sid = str(scryfall_id)
        ext = "png" if size == "png" else "jpg"
        return f"{sid[:2]}/{sid}_{size}.{ext}"

    def local_path(self, scryfall_id: str, size: str = "normal"):
        return self._settings.image_cache_dir / self._rel(scryfall_id, size)

    def url_path(self, scryfall_id: str, size: str = "normal") -> str:
        return f"/images/{self._rel(scryfall_id, size)}"

    def is_cached(self, scryfall_id: str, size: str = "normal") -> bool:
        """True when a usable image file is on disk. An empty file is not an image."""
        try:
            return self.local_path(scryfall_id, size).stat().st_size > 0
        except OSError:
            return False

    async def reconcile_owned(self, session, size: str = "normal") -> list[Card]:
        """Bring ``image_status`` of owned cards in line with the files on disk.

        Returns the owned cards that have no image file but could have one. A card recorded as
        cached whose file is gone goes back to ``pending``; a card whose file is there is marked
        cached; a card Scryfall has no image for is marked ``none``. Commits.
        """
        owned = (await session.execute(
            select(Card).join(CollectionCard, CollectionCard.scryfall_id == Card.scryfall_id)
            .distinct())).scalars().all()
        missing: list[Card] = []
        lost = found = 0
        for card in owned:
            if self.is_cached(str(card.scryfall_id), size):
                if card.image_status != "cached":
                    card.image_status, found = "cached", found + 1
                continue
            if not image_url(card.raw, size):
                card.image_status = "none"  # nothing to download for this one
                continue
            if card.image_status == "cached":
                card.image_status, lost = "pending", lost + 1
            missing.append(card)
        await session.commit()
        if lost or found:
            log.info("scryfall.images.reconciled", lost=lost, found=found, missing=len(missing))
        return missing

    async def ensure(
        self, card: Card, client: ScryfallClient, size: str = "normal"
    ) -> str:
        """Download the card's image if not already cached. Returns the image_status."""
        path = self.local_path(str(card.scryfall_id), size)
        if self.is_cached(str(card.scryfall_id), size):
            return "cached"
        url = image_url(card.raw, size)
        if not url:
            return "none"
        await client.download_to_file(url, path)
        return "cached"

    async def backfill_owned(self, size: str = "normal", limit: int | None = None) -> int:
        """Cache images for owned cards whose file is missing. Returns the count fetched.

        Chooses by what is on disk, not by ``image_status``, so it also repairs a cache that
        lost files. One failed download is skipped; several in a row mean there is no connection,
        and the rest are left for the next run.
        """
        async with SessionLocal() as session:
            cards = await self.reconcile_owned(session, size)
        if limit:
            cards = cards[:limit]
        if not cards:
            return 0

        fetched = failed_in_a_row = 0
        async with ScryfallClient(self._settings) as client:
            for card in cards:
                try:
                    status = await self.ensure(card, client, size)
                except Exception as exc:  # noqa: BLE001 - one bad image must not end the run
                    failed_in_a_row += 1
                    log.warning("scryfall.images.download_failed",
                                scryfall_id=str(card.scryfall_id), error=str(exc))
                    if failed_in_a_row >= _GIVE_UP_AFTER:
                        log.warning("scryfall.images.backfill_stopped",
                                    reason="repeated failures", left=len(cards) - fetched)
                        break
                    continue
                failed_in_a_row = 0
                async with SessionLocal() as session:
                    db_card = await session.get(Card, card.scryfall_id)
                    if db_card is not None:
                        db_card.image_status = status
                        await session.commit()
                if status == "cached":
                    fetched += 1
        log.info("scryfall.images.backfill", fetched=fetched, candidates=len(cards))
        return fetched


_running: asyncio.Task | None = None


def start_owned_backfill() -> bool:
    """Cache missing images for owned cards in the background. Returns whether one was started.

    Called after anything that adds cards (an import, a scan). At most one runs at a time: a
    second request while one is under way is dropped, since the one running re-reads the
    collection only at its start and the scheduled run picks up whatever it missed. Does nothing
    in tests, which must not reach the network.
    """
    global _running
    if get_settings().environment == "test" or (_running is not None and not _running.done()):
        return False

    async def run() -> None:
        try:
            await ImageCache().backfill_owned()
        except Exception as exc:  # noqa: BLE001 - a background nicety; never surface as a crash
            log.error("scryfall.images.backfill_failed", error=str(exc))

    _running = asyncio.get_running_loop().create_task(run())
    return True
