"""The image cache goes by the files on disk, and repairs itself (#461)."""

import shutil
import uuid
from pathlib import Path

import pytest
from src.config import get_settings
from src.models import Card, CollectionCard
from src.scryfall import images
from src.scryfall.images import ImageCache, start_owned_backfill
from src.scryfall.mapping import card_to_columns, image_url


class FakeClient:
    """Writes a placeholder file instead of reaching the network; ``fail`` names ids to refuse."""

    def __init__(self, fail=()):
        self.downloaded, self.fail = [], set(fail)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def download_to_file(self, url, dest: Path):
        if "*" in self.fail or any(f in url for f in self.fail):
            raise RuntimeError("offline")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"\xff\xd8\xff")
        self.downloaded.append(url)
        return dest


@pytest.fixture(autouse=True)
def _clean_cache():
    shutil.rmtree(get_settings().image_cache_dir, ignore_errors=True)
    yield
    shutil.rmtree(get_settings().image_cache_dir, ignore_errors=True)


async def _card(session, *, owned=True, status="pending", image=True):
    sid = str(uuid.uuid4())
    raw = {"id": sid, "oracle_id": str(uuid.uuid4()), "name": f"Card {sid[:4]}", "set": "tst",
           "collector_number": "1"}
    if image:
        raw["image_uris"] = {"normal": f"https://img.test/{sid}.jpg"}
    card = Card(**card_to_columns(raw))
    card.image_status = status
    session.add(card)
    if owned:
        session.add(CollectionCard(scryfall_id=uuid.UUID(sid), quantity=1))
    await session.commit()
    return sid


def _put(sid, content=b"\xff\xd8\xff"):
    path = ImageCache().local_path(sid)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)


async def _status(session, sid):
    card = await session.get(Card, uuid.UUID(sid), populate_existing=True)
    return card.image_status


@pytest.mark.asyncio
async def test_reconcile_corrects_the_status_both_ways(session):
    lost = await _card(session, status="cached")          # recorded as cached, file gone
    found = await _card(session, status="pending")        # file there, never recorded
    _put(found)
    empty = await _card(session, status="cached")         # a zero-byte file is not an image
    _put(empty, b"")
    no_image = await _card(session, status="pending", image=False)
    unowned = await _card(session, owned=False, status="cached")

    missing = await ImageCache().reconcile_owned(session)
    assert {str(c.scryfall_id) for c in missing} == {lost, empty}
    assert [await _status(session, s) for s in (lost, found, empty, no_image, unowned)] == [
        "pending", "cached", "pending", "none", "cached"]


@pytest.mark.asyncio
async def test_backfill_redownloads_an_image_whose_file_was_lost(session, monkeypatch):
    lost = await _card(session, status="cached")
    kept = await _card(session, status="cached")
    _put(kept)
    client = FakeClient()
    monkeypatch.setattr(images, "ScryfallClient", lambda settings=None: client)

    assert await ImageCache().backfill_owned() == 1
    assert client.downloaded == [f"https://img.test/{lost}.jpg"]
    assert ImageCache().is_cached(lost) and await _status(session, lost) == "cached"
    assert await ImageCache().backfill_owned() == 0        # nothing left to do


@pytest.mark.asyncio
async def test_one_failed_download_is_skipped_and_many_stop_the_run(session, monkeypatch):
    bad = await _card(session)
    good = await _card(session)
    client = FakeClient(fail=[bad])
    monkeypatch.setattr(images, "ScryfallClient", lambda settings=None: client)
    assert await ImageCache().backfill_owned() == 1
    assert ImageCache().is_cached(good) and not ImageCache().is_cached(bad)

    for _ in range(8):
        await _card(session)
    offline = FakeClient(fail=["*"])
    attempts = []
    real = offline.download_to_file

    async def counting(url, dest):
        attempts.append(url)
        return await real(url, dest)

    offline.download_to_file = counting
    monkeypatch.setattr(images, "ScryfallClient", lambda settings=None: offline)
    assert await ImageCache().backfill_owned() == 0
    assert len(attempts) == images._GIVE_UP_AFTER          # gave up instead of trying all nine


def test_image_url_is_a_plain_lookup():
    raw = {"id": "x", "image_uris": {"normal": "https://img.test/x.jpg"}}
    assert image_url(raw) == "https://img.test/x.jpg"
    assert image_url({"id": "y"}) is None


@pytest.mark.asyncio
async def test_background_backfill_never_starts_in_tests_and_runs_one_at_a_time(monkeypatch):
    assert start_owned_backfill() is False                 # environment == "test"

    import asyncio
    release, runs = asyncio.Event(), []

    async def slow(self, size="normal", limit=None):
        runs.append(1)
        await release.wait()
        return 0

    monkeypatch.setattr(get_settings(), "environment", "production")
    monkeypatch.setattr(ImageCache, "backfill_owned", slow)
    monkeypatch.setattr(images, "_running", None)
    assert start_owned_backfill() is True
    await asyncio.sleep(0)
    assert start_owned_backfill() is False                 # one is already running
    release.set()
    await images._running
    assert runs == [1]
    assert start_owned_backfill() is True                  # and the next one may start
    await images._running
