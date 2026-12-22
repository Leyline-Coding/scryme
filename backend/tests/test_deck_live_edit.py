"""Deck edits refresh the page's dependent parts in the background, not with a reload (#467)."""

import pytest
from sqlalchemy import select
from src.decks import create_deck
from src.models import DeckCard

from tests.newcode_helpers import add_card


async def _deck(session):
    await add_card(session, "Sol Ring")
    await add_card(session, "Kenrith, the Returned King", collector_number="2",
                   type_line="Legendary Creature — Human Noble")
    deck = await create_deck(session, "Kings", "2 Sol Ring\n1 Kenrith, the Returned King")
    lines = {ln.name: ln.id for ln in (await session.scalars(
        select(DeckCard).where(DeckCard.deck_id == deck.id))).all()}
    return deck.id, lines


def _is_change_event(resp) -> bool:
    return (resp.status_code == 204 and resp.headers.get("HX-Trigger") == "deck-changed"
            and "HX-Refresh" not in resp.headers and "HX-Redirect" not in resp.headers)


@pytest.mark.asyncio
async def test_every_inline_edit_answers_with_the_change_event(client, session):
    deck_id, lines = await _deck(session)
    opt = await add_card(session, "Opt", collector_number="3")
    opt_id = str(opt.scryfall_id)
    ring, king = lines["Sol Ring"], lines["Kenrith, the Returned King"]

    assert _is_change_event(await client.post(
        f"/decks/{deck_id}/card/{ring}/qty", data={"delta": "1"}))
    assert _is_change_event(await client.post(
        f"/decks/{deck_id}/card/{ring}", data={"language": "ja", "finish": "foil"}))
    assert _is_change_event(await client.post(f"/decks/{deck_id}/card/{ring}/quickswap"))
    assert _is_change_event(await client.post(
        f"/decks/{deck_id}/set-commander", data={"card_id": str(king)}))
    assert _is_change_event(await client.post(
        f"/decks/{deck_id}/add-card", data={"scryfall_id": opt_id}))


@pytest.mark.asyncio
async def test_page_carries_the_refresher_and_the_regions_it_swaps(client, session):
    deck_id, _ = await _deck(session)
    body = (await client.get(f"/decks/{deck_id}?sort_by=price&sort_dir=desc")).text

    assert 'id="deck-live"' in body and 'hx-trigger="deck-changed from:body"' in body
    assert f"/decks/{deck_id}?live=1&amp;format=" in body
    assert "sort_by=price&amp;sort_dir=desc" in body          # the refresh keeps the sort
    for region in ("deck-boards", "deck-summary", "deck-bracket-slot", "deck-stats-slot",
                   "deck-playtest-slot"):
        assert body.count(f'id="{region}"') == 1


@pytest.mark.asyncio
async def test_live_fetch_returns_the_whole_page_to_htmx(client, session):
    deck_id, _ = await _deck(session)
    htmx = {"HX-Request": "true"}
    partial = (await client.get(f"/decks/{deck_id}", headers=htmx)).text
    live = (await client.get(f"/decks/{deck_id}?live=1", headers=htmx)).text

    assert 'id="deck-summary"' not in partial               # sorting still gets just the boards
    assert 'id="deck-live"' in partial                       # ...with a fresh refresher
    assert 'id="deck-summary"' in live and 'id="deck-boards"' in live
