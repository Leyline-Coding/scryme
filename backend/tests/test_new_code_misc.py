"""Smaller behaviours added since 0.29.0: scheduler jobs, the snapshot rate limit, the currency
filter's digits-only form, the checklist rename form and binder values on the collection page."""

import pytest
from src import scheduler
from src.binder_service import create_binder
from src.checklists import create_checklist
from src.locations import find_or_create_location_by_name
from src.models import PriceSnapshot
from src.prices import snapshot_prices
from src.templating import currency_filter

from tests.newcode_helpers import add_card, own


@pytest.mark.asyncio
async def test_the_near_startup_job_skips_the_card_ingest(monkeypatch):
    calls = []

    async def rec(name):
        calls.append(name)

    monkeypatch.setattr(scheduler, "ingest_default_cards", lambda: rec("ingest"))
    monkeypatch.setattr("src.prices.take_snapshot", lambda **kw: rec(("snapshot", kw)))
    monkeypatch.setattr("src.saved_alerts.evaluate_alerts", lambda: rec("alerts"))
    monkeypatch.setattr("src.price_watch.evaluate_targets", lambda: rec("targets"))
    monkeypatch.setattr("src.market_prices.sync_market_prices", lambda: rec("market"))

    await scheduler._refresh_job_on_near_startup()

    assert "ingest" not in calls
    assert calls[0] == ("snapshot", {"maximum_per_24_hours": 1})
    assert "alerts" in calls


@pytest.mark.asyncio
@pytest.mark.parametrize(("ready", "expected"), [(True, ["sync"]), (False, [])])
async def test_the_scanner_job_only_refreshes_an_installed_catalog(monkeypatch, ready, expected):
    calls = []

    async def sync():
        calls.append("sync")

    monkeypatch.setattr("src.scanner_assets.is_ready", lambda: ready)
    monkeypatch.setattr("src.scanner_assets.sync_scanner_assets", sync)
    await scheduler._scanner_assets_job()
    assert calls == expected


@pytest.mark.asyncio
async def test_the_scanner_job_swallows_a_failed_refresh(monkeypatch):
    async def boom():
        raise RuntimeError("mirror unreachable")

    monkeypatch.setattr("src.scanner_assets.is_ready", lambda: True)
    monkeypatch.setattr("src.scanner_assets.sync_scanner_assets", boom)
    await scheduler._scanner_assets_job()   # must not raise


@pytest.mark.asyncio
async def test_snapshots_are_capped_per_day_when_asked(session):
    card = await add_card(session)
    await own(session, card, 2)
    first = await snapshot_prices(session, maximum_per_24_hours=1)
    assert isinstance(first, PriceSnapshot)
    assert await snapshot_prices(session, maximum_per_24_hours=1) is None
    assert await snapshot_prices(session, maximum_per_24_hours=5) is not None
    assert await snapshot_prices(session) is not None   # no cap unless one is given


def test_currency_filter_digits_only_drops_the_symbol():
    assert currency_filter(12.5, "USD", digits_only=True) == "12.50"
    assert currency_filter(12.5, "usd") == "$12.50"
    assert currency_filter(None, "USD", digits_only=True) == ""


@pytest.mark.asyncio
async def test_checklist_rename_form(client, session):
    await add_card(session, "Black Lotus")
    checklist = await create_checklist(session, "Power", "Black Lotus")
    item = checklist.items[0]

    form = await client.get(f"/checklists/{checklist.id}/items/{item.id}/edit-name")
    assert form.status_code == 200
    assert "Black Lotus" in form.text

    missing = await client.get(f"/checklists/999999/items/{item.id}/edit-name")
    assert missing.status_code == 404


@pytest.mark.asyncio
async def test_checklist_changes_from_htmx_ask_for_a_refresh(client, session):
    checklist = await create_checklist(session, "Power", "")
    resp = await client.post(f"/checklists/{checklist.id}/items",
                             data={"cards": "Mox Pearl"}, headers={"HX-Request": "true"})
    assert resp.status_code == 200
    assert resp.headers["HX-Refresh"] == "true"


@pytest.mark.asyncio
async def test_binders_tab_totals_each_binder(client, session):
    binder = await create_binder(session, "Trade binder")
    location_id = await find_or_create_location_by_name(session, "Trade binder")
    await session.commit()
    ring = await add_card(session, "Sol Ring", prices={"usd": "2.00", "usd_foil": "5.00"})
    await own(session, ring, 3, location=location_id)
    await own(session, ring, 1, location=location_id, finish="foil")
    assert binder is not None

    resp = await client.get("/collection", params={"tab": "binders"})

    assert resp.status_code == 200
    assert "Trade binder" in resp.text
    assert "11.00" in resp.text      # 3 x $2.00 + 1 foil x $5.00
