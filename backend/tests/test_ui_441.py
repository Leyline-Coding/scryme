"""The last of the #441 UI checklist: location values, and the deck page's two modals."""

import uuid

import pytest
from src import fx
from src.binder_service import create_binder
from src.box_service import create_box
from src.decks import create_deck
from src.locations import find_or_create_location_by_name, location_values
from src.models import Card, CollectionCard
from src.scryfall.mapping import card_to_columns


async def _card(session, name, usd, usd_foil=None):
    prices = {"usd": usd}
    if usd_foil:
        prices["usd_foil"] = usd_foil
    card = Card(**card_to_columns({
        "id": str(uuid.uuid4()), "oracle_id": str(uuid.uuid4()), "name": name, "set": "tst",
        "collector_number": "1", "rarity": "rare", "prices": prices,
        "type_line": "Instant", "legalities": {},
    }))
    session.add(card)
    await session.flush()
    return card


async def _filed(session):
    """A box holding 2 × $5 and one $20 foil, a binder holding 3 × $1, and an unfiled stack."""
    await create_box(session, "Bulk")
    await create_binder(session, "Trades")
    box = await find_or_create_location_by_name(session, "Bulk")
    binder = await find_or_create_location_by_name(session, "Trades")
    bolt = await _card(session, "Bolt", "5.00", "20.00")
    ring = await _card(session, "Ring", "1.00")
    session.add_all([
        CollectionCard(scryfall_id=bolt.scryfall_id, quantity=2, location=box),
        CollectionCard(scryfall_id=bolt.scryfall_id, quantity=1, finish="foil", location=box),
        CollectionCard(scryfall_id=ring.scryfall_id, quantity=3, location=binder),
        CollectionCard(scryfall_id=ring.scryfall_id, quantity=9, condition="lightly_played"),
    ])
    await session.commit()


@pytest.mark.asyncio
async def test_location_values_total_each_place_and_skip_unfiled(session):
    await _filed(session)
    values = await location_values(session, "usd")
    assert list(values["box"].values()) == [30.0]      # 2 × 5 + the foil at its foil price
    assert list(values["binder"].values()) == [3.0]    # the nine unfiled copies are nowhere
    assert "deck" not in values


@pytest.mark.asyncio
async def test_location_values_convert_the_currency_once(session):
    await _filed(session)
    fx.FX_RATES.clear()
    fx.FX_RATES["cad"] = 2.0
    try:
        values = await location_values(session, "cad")
    finally:
        fx.FX_RATES.clear()
    assert list(values["binder"].values()) == [6.0]    # 3 × $1 × 2, not × 2 again


@pytest.mark.asyncio
async def test_locations_and_binders_tabs_show_the_values(client, session):
    await _filed(session)
    locations = (await client.get("/collection/locations")).text
    assert "$30.00" in locations and "$3.00" in locations
    assert "$3.00" in (await client.get("/collection/binders")).text


@pytest.mark.asyncio
async def test_deck_page_puts_settings_and_playtest_in_modals(client, session):
    await _card(session, "Lightning Bolt", "1.00")
    await session.commit()
    deck = await create_deck(session, "Burn", "4 Lightning Bolt")
    body = (await client.get(f"/decks/{deck.id}")).text

    assert '@click="manage = true"' in body              # the header button
    assert "Manage deck" in body and 'x-show="manage"' in body
    for tab in ("source", "export", "proxies", "upgrade", "versions"):
        assert f'id="manage-tab-{tab}"' in body and f'id="manage-panel-{tab}"' in body
    # Everything the collapsed section held is still on the page, inside the modal.
    for text in ("Replace list", f"/decks/{deck.id}/export?fmt=", "Whole deck",
                 "Suggest owned cards", "Save version"):
        assert text in body
    # The playtest table is a modal too, bound to the goldfish component's own flag.
    assert 'x-show="open"' in body and "Mulligan (London)" in body
    # A page modal is hidden rather than removed, so it can be opened again.
    assert body.count("this.closest('dialogue').remove()") == 0


@pytest.mark.asyncio
async def test_read_only_deck_page_has_no_source_tab(client, session, monkeypatch):
    from src.config import get_settings

    await _card(session, "Lightning Bolt", "1.00")
    await session.commit()
    deck = await create_deck(session, "Burn", "4 Lightning Bolt")
    monkeypatch.setattr(get_settings(), "read_only", True)
    body = (await client.get(f"/decks/{deck.id}")).text
    assert 'id="manage-tab-source"' not in body and "Replace list" not in body
    assert "manage_tab: 'export'" in body and 'id="manage-tab-export"' in body
