"""The backfill-purchase-prices and sync-scanner-assets CLI commands."""

import datetime

import pytest
import src.cli as cli
from src.models import CardPricePoint, PriceSnapshot
from src.scanner_assets import ScannerAssetError

from tests.newcode_helpers import add_card, own


async def _snapshot(session, prices: dict) -> None:
    snap = PriceSnapshot(captured_at=datetime.datetime.now(datetime.UTC), total_usd=0.0,
                         card_count=len(prices))
    snap.points = [CardPricePoint(scryfall_id=sid, usd=usd) for sid, usd in prices.items()]
    session.add(snap)
    await session.commit()


@pytest.mark.asyncio
async def test_backfill_with_nothing_unpriced_says_so(session, capsys):
    card = await add_card(session)
    await own(session, card, purchase_price=4.0)
    await cli._backfill_purchase_prices()
    assert "No unpriced cards found." in capsys.readouterr().out


@pytest.mark.asyncio
async def test_backfill_without_a_snapshot_changes_nothing(session, capsys):
    card = await add_card(session)
    stack = await own(session, card)
    await cli._backfill_purchase_prices()
    out = capsys.readouterr().out
    assert "Found 1 unpriced cards" in out
    assert "No price snapshots found" in out
    await session.refresh(stack)
    assert stack.purchase_price is None


@pytest.mark.asyncio
async def test_backfill_uses_the_latest_snapshot_and_skips_unpriced_printings(session, capsys):
    priced = await add_card(session, "Sol Ring")
    worthless = await add_card(session, "Storm Crow", collector_number="2")
    unknown = await add_card(session, "Mox Pearl", collector_number="3")
    already = await add_card(session, "Black Lotus", collector_number="4")
    stacks = {
        "priced": await own(session, priced),
        "worthless": await own(session, worthless),
        "unknown": await own(session, unknown),
        "already": await own(session, already, purchase_price=9.0),
    }
    await _snapshot(session, {priced.scryfall_id: 3.5, worthless.scryfall_id: 0.0,
                              already.scryfall_id: 100.0})

    await cli._backfill_purchase_prices()

    assert "Backfilled 1 cards with market prices." in capsys.readouterr().out
    for stack in stacks.values():
        await session.refresh(stack)
    got = {k: s.purchase_price for k, s in stacks.items()}
    assert got == {"priced": 3.5, "worthless": None, "unknown": None, "already": 9.0}


def _scanner(monkeypatch, sync):
    monkeypatch.setattr("src.scanner_assets.sync_scanner_assets", sync)
    monkeypatch.setattr("src.scanner_assets.status",
                        lambda: {"catalog_version": "2026-12-01", "catalog_rows": 1234})


@pytest.mark.asyncio
async def test_sync_scanner_assets_reports_downloads(monkeypatch, capsys):
    seen = {}

    async def sync(force=False):
        seen["force"] = force
        return {"skipped": False, "downloaded": 5}

    _scanner(monkeypatch, sync)
    await cli._sync_scanner_assets(True)
    out = capsys.readouterr().out
    assert seen == {"force": True}
    assert "5 file(s) downloaded" in out
    assert "catalog version 2026-12-01, 1234 cards" in out


@pytest.mark.asyncio
async def test_sync_scanner_assets_reports_an_up_to_date_mirror(monkeypatch, capsys):
    async def sync(force=False):
        return {"skipped": True}

    _scanner(monkeypatch, sync)
    await cli._sync_scanner_assets(False)
    assert "up to date" in capsys.readouterr().out


@pytest.mark.asyncio
async def test_sync_scanner_assets_failure_exits_with_the_reason(monkeypatch):
    async def sync(force=False):
        raise ScannerAssetError("feed unreachable")

    _scanner(monkeypatch, sync)
    with pytest.raises(SystemExit, match="Scanner assets not synced: feed unreachable"):
        await cli._sync_scanner_assets(False)
