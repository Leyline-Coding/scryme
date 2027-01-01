"""Movers across snapshot gaps: range-based baseline picking for / and /prices.

Regression cover for the bug where a gap between snapshots (e.g. snapshots on the 21st and
the 29th) hid the home page's movers panel while the header still claimed a baseline date,
and for the /prices comparison-range selector (24h..10y) with proportional tolerance.
"""

import datetime
import uuid

import pytest
from src.main import templates
from src.models import Card, CardPricePoint, CollectionCard, PriceSnapshot
from src.prices import (
    DEFAULT_MOVERS_RANGE,
    MOVERS_RANGES,
    collection_digest,
    movers_in_range,
    movers_range_days,
)
from src.scryfall.mapping import card_to_columns

UTC = datetime.UTC


def _seed_card(session, name="Aaa", usd="5.00"):
    raw = {"id": str(uuid.uuid4()), "oracle_id": str(uuid.uuid4()), "name": name, "set": "TST",
           "collector_number": "1", "rarity": "rare", "prices": {"usd": usd}}
    card = Card(**card_to_columns(raw))
    session.add(card)
    return card


async def _snapshot(session, when, prices: dict, total=0.0) -> PriceSnapshot:
    """Insert a snapshot with per-card points at a fixed timestamp."""
    snap = PriceSnapshot(captured_at=when, total_usd=total, card_count=len(prices))
    session.add(snap)
    await session.flush()
    for sid, usd in prices.items():
        session.add(CardPricePoint(snapshot_id=snap.id, scryfall_id=sid, usd=usd))
    await session.commit()
    return snap


async def _seed_gap(session):
    """The reported scenario: snapshots on Dec 21 and Dec 29, one card rose 5.00 -> 8.00."""
    card = _seed_card(session)
    await session.flush()
    session.add(CollectionCard(scryfall_id=card.scryfall_id, quantity=1, finish="normal"))
    await session.commit()
    dec21 = datetime.datetime(2026, 12, 21, tzinfo=UTC)
    dec29 = datetime.datetime(2026, 12, 29, tzinfo=UTC)
    await _snapshot(session, dec21, {card.scryfall_id: 5.00}, total=5.00)
    await _snapshot(session, dec29, {card.scryfall_id: 8.00}, total=8.00)
    return card, dec21, dec29


# --- movers_in_range: baseline picking and tolerance -----------------------------------------


@pytest.mark.asyncio
async def test_movers_in_range_picks_baseline_across_gap(session):
    """Snapshots a week apart: the 7d baseline is the Dec 21 snapshot despite the gap."""
    card, dec21, _ = await _seed_gap(session)
    movers = await movers_in_range(session, 7, range_label="7d")
    assert movers.has_baseline
    assert movers.previous_at == dec21
    assert [m.name for m in movers.gainers] == ["Aaa"]
    assert movers.gainers[0].delta == 3.00
    assert movers.losers == []
    assert movers.available
    assert movers.baseline_label == "Dec 21"


@pytest.mark.asyncio
async def test_movers_in_range_single_snapshot(session):
    """Only one snapshot ever: no baseline, but latest_at is set for UI messaging."""
    card = _seed_card(session)
    await session.flush()
    session.add(CollectionCard(scryfall_id=card.scryfall_id, quantity=1, finish="normal"))
    await session.commit()
    await _snapshot(session, datetime.datetime(2026, 12, 29, tzinfo=UTC),
                    {card.scryfall_id: 5.00}, total=5.00)
    movers = await movers_in_range(session, 7, range_label="7d")
    assert movers.latest_at is not None
    assert not movers.has_baseline
    assert movers.nearest_at is None
    assert not movers.available


@pytest.mark.asyncio
async def test_movers_in_range_no_snapshots(session):
    movers = await movers_in_range(session, 7, range_label="7d")
    assert movers.latest_at is None
    assert not movers.has_baseline
    assert movers.nearest_at is None
    assert not movers.available


@pytest.mark.asyncio
async def test_movers_in_range_nearest_within_tolerance(session):
    """A 14d range accepts the Dec 21 snapshot: it sits 6 days from the target, tolerance 7."""
    card, dec21, _ = await _seed_gap(session)
    movers = await movers_in_range(session, 14, range_label="14d")
    assert movers.has_baseline
    assert movers.previous_at == dec21


@pytest.mark.asyncio
async def test_movers_in_range_out_of_tolerance_points_at_nearest(session):
    """A 30d range with only an 8-day-old history: the Dec 21 snapshot is too far, but the
    result names it so the UI can suggest a different range instead of giving up silently."""
    card, dec21, _ = await _seed_gap(session)
    movers = await movers_in_range(session, 30, range_label="30d")
    assert not movers.has_baseline
    assert movers.nearest_at == dec21
    assert movers.nearest_label == "Dec 21"
    assert not movers.available


@pytest.mark.asyncio
async def test_movers_range_days_falls_back_to_default():
    assert movers_range_days("24h") == 1
    assert movers_range_days("10y") == 3650
    assert movers_range_days("bogus") == movers_range_days(DEFAULT_MOVERS_RANGE)
    assert [label for label, _ in MOVERS_RANGES] == [
        "24h", "7d", "30d", "90d", "6mo", "1y", "5y", "10y"]


# --- home page: the panel must match the date the header states -------------------------------


@pytest.mark.asyncio
async def test_home_shows_movers_across_gap(client, session):
    """The reported bug: header says 'Changes since Dec 21' and movers exist, yet the panel
    was hidden because it required gainers AND losers. One-directional movers must still show."""
    card, _, _ = await _seed_gap(session)
    resp = await client.get("/")
    assert resp.status_code == 200
    assert "Changes since Dec 21" in resp.text
    assert str(card.name) in resp.text  # the gainer renders despite there being no losers
    assert "No price changes" not in resp.text


@pytest.mark.asyncio
async def test_home_no_changes_since_baseline(client, session):
    """Baseline exists but nothing moved: say so instead of hiding the panel silently."""
    card = _seed_card(session)
    await session.flush()
    session.add(CollectionCard(scryfall_id=card.scryfall_id, quantity=1, finish="normal"))
    await session.commit()
    dec21 = datetime.datetime(2026, 12, 21, tzinfo=UTC)
    dec29 = datetime.datetime(2026, 12, 29, tzinfo=UTC)
    await _snapshot(session, dec21, {card.scryfall_id: 5.00}, total=5.00)
    await _snapshot(session, dec29, {card.scryfall_id: 5.00}, total=5.00)
    resp = await client.get("/")
    assert resp.status_code == 200
    assert "Changes since Dec 21" in resp.text
    assert "No price changes since Dec 21" in resp.text


@pytest.mark.asyncio
async def test_home_single_snapshot_says_first_snapshot(client, session):
    """One snapshot: show its value and explain that movers come after the next refresh,
    instead of '$0.00 / No price snapshots yet'."""
    card = _seed_card(session)
    await session.flush()
    session.add(CollectionCard(scryfall_id=card.scryfall_id, quantity=1, finish="normal"))
    await session.commit()
    await _snapshot(session, datetime.datetime(2026, 12, 29, tzinfo=UTC),
                    {card.scryfall_id: 5.00}, total=5.00)
    resp = await client.get("/")
    assert resp.status_code == 200
    assert "First snapshot on Dec 29" in resp.text
    assert "No price snapshots yet" not in resp.text
    assert "Two snapshots are needed to show movers" in resp.text


@pytest.mark.asyncio
async def test_collection_digest_gap_baseline(session):
    """Function-level: the digest's baseline is the snapshot the header will name."""
    card, dec21, dec29 = await _seed_gap(session)
    digest = await collection_digest(session)
    assert digest.available
    assert digest.baseline_at == dec21
    assert digest.latest_at == dec29
    assert digest.start_value == 5.00 and digest.end_value == 8.00
    assert [m.name for m in digest.gainers] == ["Aaa"]


# --- /prices: the range selector ---------------------------------------------------------------


@pytest.mark.asyncio
async def test_prices_range_selector_renders(client, session, monkeypatch):
    monkeypatch.setitem(templates.env.globals, "currency", "$")
    card, _, _ = await _seed_gap(session)
    resp = await client.get("/prices")
    assert resp.status_code == 200
    # Every offered range gets a pill, and exactly one (the default, 7d) is active.
    for label, _days in MOVERS_RANGES:
        assert f"/prices?range={label}" in resp.text
    assert resp.text.count("bg-accent text-accent-fg font-medium") == 1
    # The movers panel compares against the Dec 21 snapshot found within 7d tolerance.
    assert "Movers since Dec 21" in resp.text
    assert str(card.name) in resp.text


@pytest.mark.asyncio
async def test_prices_range_param_selects_baseline(client, session, monkeypatch):
    monkeypatch.setitem(templates.env.globals, "currency", "$")
    await _seed_gap(session)
    resp = await client.get("/prices?range=24h")
    assert resp.status_code == 200
    # 24h tolerance is 12h; the Dec 21 snapshot is 8 days from the target — too far, and the
    # page says which snapshot came closest instead of a generic "two snapshots" message.
    assert "too far" in resp.text
    assert "Dec 21" in resp.text
    assert "Two snapshots are needed" not in resp.text


@pytest.mark.asyncio
async def test_prices_unknown_range_falls_back_to_default(client, session, monkeypatch):
    monkeypatch.setitem(templates.env.globals, "currency", "$")
    await _seed_gap(session)
    resp = await client.get("/prices?range=999y")
    assert resp.status_code == 200
    assert "Movers since Dec 21" in resp.text  # the default 7d comparison was used
