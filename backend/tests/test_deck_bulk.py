"""Bulk actions on the deck boards — the bulk bar and the Actions dropdown.

The checked deck lines go to ``POST /decks/{id}/bulk`` as repeated ``deck_card_ids`` form
fields; every action answers with the 204 ``deck-changed`` event the live refresh listens for.
"""

import json
import re
import uuid

import pytest
from sqlalchemy import func, select
from src.config import get_settings
from src.decks import create_deck
from src.locations import find_or_create_location_by_name
from src.models import CollectionCard, Deck, DeckCard, Location

from tests.newcode_helpers import add_card, own


def _is_change_event(resp) -> bool:
    return (resp.status_code == 204 and resp.headers.get("HX-Trigger") == "deck-changed"
            and "HX-Refresh" not in resp.headers and "HX-Redirect" not in resp.headers)


async def _bulk(client, deck_id, **fields):
    return await client.post(f"/decks/{deck_id}/bulk", data=fields)


async def _lines(session, deck_id):
    """The deck's DeckCards by name, as the database has them."""
    return {dc.name: dc for dc in (await session.scalars(
        select(DeckCard).where(DeckCard.deck_id == deck_id))).all()}


async def _deck_location_id(session, deck_id):
    return await session.scalar(
        select(Location.id).where(Location.type == "deck", Location.foreign_id == deck_id)
    )


async def _owned_qty(session, card):
    return await session.scalar(
        select(func.coalesce(func.sum(CollectionCard.quantity), 0))
        .where(CollectionCard.scryfall_id == card.scryfall_id)
    )


# --- page wiring ---------------------------------------------------------------

@pytest.mark.asyncio
async def test_deck_page_renders_the_bulk_ui(client, session):
    await add_card(session, "Sol Ring")
    await add_card(session, "Grizzly Bears", collector_number="2")
    deck = await create_deck(session, "D", "1 Sol Ring\n1 Grizzly Bears")

    resp = await client.get(f"/decks/{deck.id}")
    assert resp.status_code == 200
    body = resp.text
    assert 'id="deck-bulkbar"' in body
    assert "deckBulkSubmit" in body
    # List rows and grid cells alike carry a checkbox, each standing for its deck line's id(s).
    chunks = re.findall(r'data-deck-card-ids="([^"]*)"', body)
    assert chunks, "no bulk checkboxes rendered"
    line_ids = {dc.id for dc in deck.cards}
    assert {int(i) for chunk in chunks for i in chunk.split(",")} == line_ids


@pytest.mark.asyncio
async def test_bulk_bar_renders_in_the_htmx_partial(client, session):
    """The live refresh swaps the boards partial in; it must carry the bulk bar too."""
    await add_card(session, "Sol Ring")
    deck = await create_deck(session, "D", "1 Sol Ring")
    resp = await client.get(f"/decks/{deck.id}", headers={"HX-Request": "true"})
    assert resp.status_code == 200
    assert 'id="deck-bulkbar"' in resp.text


@pytest.mark.asyncio
async def test_bulk_bar_layout_and_labels(client, session):
    """Tuning pass: the bar sits above the view controls, the Remove button is softened,
    and the board-move buttons name their destination and carry their id sets."""
    await add_card(session, "Sol Ring")
    await add_card(session, "Naturalize", collector_number="3", type_line="Instant")
    deck = await create_deck(session, "D", "1 Sol Ring\nSB: 1 Naturalize")

    body = (await client.get(f"/decks/{deck.id}")).text
    # The View/Grid/Sideboard controls stay attached to the boards, so the bar goes above them.
    assert body.index('id="deck-bulkbar"') < body.index("-mb-6 pr-3")
    assert "Remove from deck" in body
    assert "fa-rectangle-xmark" in body
    assert "to Mainboard" in body and "fa-layer-group" in body
    assert "to Sideboard" in body and "fa-right-left" in body
    # The board-move buttons carry their board's line ids so the JS can enable the useful
    # direction only (to Mainboard needs a checked sideboard line, and back).
    assert "state.mainIds = [" in body
    assert "state.sideIds = [" in body
    # The per-board Actions dropdown is gone; only the bulk bar's deconstruct picker remains.
    assert "deck_action_location" not in body
    assert "deck_bulk_location" in body


@pytest.mark.asyncio
async def test_bulk_membership_arrays_are_refreshed_on_every_render(client, session):
    """The boards partial is swapped in after every deck-changed event and its script re-executes
    with it, so the id arrays must be re-read from each render. Freezing them behind the init
    flag left the move buttons enabled by stale board membership until a full page refresh."""
    await add_card(session, "Sol Ring")
    await add_card(session, "Naturalize", collector_number="3", type_line="Instant")
    deck = await create_deck(session, "D", "1 Sol Ring\nSB: 1 Naturalize")
    lines = await _lines(session, deck.id)

    def membership(body):
        main = json.loads(re.search(r"state\.mainIds = (\[[^\]]*\])", body).group(1))
        side = json.loads(re.search(r"state\.sideIds = (\[[^\]]*\])", body).group(1))
        return set(main), set(side)

    body = (await client.get(f"/decks/{deck.id}")).text
    assert membership(body) == ({lines["Sol Ring"].id}, {lines["Naturalize"].id})
    # The arrays are re-read before the init flag can freeze them, and a re-executed script
    # resyncs the bar instead of returning silently.
    assert body.index("state.mainIds = [") < body.index("if (globalThis.__deckBulkInit)")
    assert "if (globalThis.__deckBulkInit) { globalThis.deckBulkSync(); return; }" in body

    resp = await _bulk(client, deck.id, action="move", board="main",
                       deck_card_ids=[lines["Naturalize"].id])
    assert _is_change_event(resp)
    body = (await client.get(f"/decks/{deck.id}")).text
    assert membership(body) == ({lines["Sol Ring"].id, lines["Naturalize"].id}, set())


@pytest.mark.asyncio
async def test_search_dropdown_paints_above_the_grid_checkboxes(client, session):
    """The suggestions dropdown and the grid's bulk checkboxes both float above the page; at
    equal z-index the later-in-DOM checkboxes painted through the open results list, so the
    dropdown must carry the higher z."""
    await add_card(session, "Sol Ring")
    deck = await create_deck(session, "D", "1 Sol Ring")

    body = (await client.get(f"/decks/{deck.id}")).text
    drop_tag = body[body.index('<div id="search-results-'):] [:400]
    cb_tag = body[body.index("deck-bulk-check absolute"):] [:200]
    drop_z = int(re.search(r"\bz-(\d+)\b", drop_tag).group(1))
    cb_z = int(re.search(r"\bz-(\d+)\b", cb_tag).group(1))
    assert drop_z > cb_z, "search results must paint above the grid checkboxes"


@pytest.mark.asyncio
async def test_combined_row_checkbox_stands_for_every_line(client, session):
    sol = await add_card(session, "Sol Ring")
    deck = await create_deck(session, "D", "1 Sol Ring")
    foil = DeckCard(name="Sol Ring", quantity=1, board="main",
                    scryfall_id=sol.scryfall_id, oracle_id=sol.oracle_id, finish="foil")
    deck.cards.append(foil)
    await session.commit()

    resp = await client.get(f"/decks/{deck.id}")
    chunks = re.findall(r'data-deck-card-ids="([^"]*)"', resp.text)
    combined = [chunk for chunk in chunks if "," in chunk]
    assert combined, "expected a combined row standing for both Sol Ring lines"
    by_finish = {dc.finish: dc for dc in deck.cards}
    assert {int(i) for i in combined[0].split(",")} == {
        by_finish["normal"].id, by_finish["foil"].id}


@pytest.mark.asyncio
async def test_bulk_ui_and_route_are_read_only(client, session, monkeypatch):
    await add_card(session, "Sol Ring")
    deck = await create_deck(session, "D", "1 Sol Ring")
    lines = await _lines(session, deck.id)
    monkeypatch.setattr(get_settings(), "read_only", True)

    resp = await client.get(f"/decks/{deck.id}")
    assert 'id="deck-bulkbar"' not in resp.text
    assert "deck-bulk-check" not in resp.text
    resp = await _bulk(client, deck.id, action="drop",
                       deck_card_ids=[lines["Sol Ring"].id])
    assert resp.status_code == 403


# --- construct ------------------------------------------------------------------

@pytest.mark.asyncio
async def test_bulk_construct_files_only_the_selected_lines(client, session):
    sol = await add_card(session, "Sol Ring")
    bear = await add_card(session, "Grizzly Bears", collector_number="2")
    deck = await create_deck(session, "D", "1 Sol Ring\n1 Grizzly Bears")
    await client.get(f"/decks/{deck.id}")  # first visit files the deck's Location
    sol_stack = await own(session, sol)
    bear_stack = await own(session, bear)
    lines = await _lines(session, deck.id)

    resp = await _bulk(client, deck.id, action="construct",
                       deck_card_ids=[lines["Sol Ring"].id])
    assert _is_change_event(resp)

    deck_loc = await _deck_location_id(session, deck.id)
    assert deck_loc is not None
    await session.refresh(sol_stack)
    await session.refresh(bear_stack)
    assert sol_stack.location == deck_loc  # filed into the deck
    assert bear_stack.location is None     # the unchecked line was left alone


# --- deconstruct ----------------------------------------------------------------

@pytest.mark.asyncio
async def test_bulk_deconstruct_moves_selected_lines_to_a_place(client, session):
    sol = await add_card(session, "Sol Ring")
    bear = await add_card(session, "Grizzly Bears", collector_number="2")
    deck = await create_deck(session, "D", "1 Sol Ring\n1 Grizzly Bears")
    box_id = await find_or_create_location_by_name(session, "Deck box")
    sol_stack = await own(session, sol)
    bear_stack = await own(session, bear)
    lines = await _lines(session, deck.id)

    resp = await _bulk(client, deck.id, action="deconstruct",
                       deck_card_ids=[lines["Sol Ring"].id], location_id=str(box_id))
    assert _is_change_event(resp)

    await session.refresh(sol_stack)
    await session.refresh(bear_stack)
    assert sol_stack.location == box_id
    assert bear_stack.location is None


# --- drop -----------------------------------------------------------------------

@pytest.mark.asyncio
async def test_bulk_drop_removes_the_line_and_unfiles_its_deck_copies(client, session):
    sol = await add_card(session, "Sol Ring")
    deck = await create_deck(session, "D", "1 Sol Ring")
    lines = await _lines(session, deck.id)
    dc = lines["Sol Ring"]
    await client.get(f"/decks/{deck.id}")  # first visit files the deck's Location
    stack = await own(session, sol)
    resp = await client.post(f"/decks/{deck.id}/checkout", data={"mainboard": "true"},
                             follow_redirects=False)
    assert resp.status_code == 303
    deck_loc = await _deck_location_id(session, deck.id)
    await session.refresh(stack)
    assert stack.location == deck_loc  # a copy now sits inside the deck

    resp = await _bulk(client, deck.id, action="drop", deck_card_ids=[dc.id])
    assert _is_change_event(resp)
    assert await session.scalar(
        select(func.count()).select_from(DeckCard).where(DeckCard.id == dc.id)) == 0
    await session.refresh(stack)
    assert stack.location is None  # the deck's copy went back to unfiled


@pytest.mark.asyncio
async def test_bulk_drop_of_an_owned_deck_mirrors_the_collection(client, session):
    sol = await add_card(session, "Sol Ring")
    resp = await client.post("/decks", data={"name": "D", "decklist": "2 Sol Ring",
                                             "ownership": "full"}, follow_redirects=False)
    deck_id = int(resp.headers["location"].rsplit("/", 1)[1])
    deck = await session.get(Deck, deck_id)
    dc = deck.cards[0]
    assert await _owned_qty(session, sol) == 2

    resp = await _bulk(client, deck_id, action="drop", deck_card_ids=[dc.id])
    assert _is_change_event(resp)
    assert await session.scalar(
        select(func.count()).select_from(DeckCard).where(DeckCard.id == dc.id)) == 0
    assert await _owned_qty(session, sol) == 0  # the line's copies left the collection too


@pytest.mark.asyncio
async def test_bulk_drop_keeps_the_commander_line(client, session):
    await add_card(session, "Sol Ring")
    await add_card(session, "Grizzly Bears", collector_number="2",
                   type_line="Legendary Creature — Human Noble")
    deck = await create_deck(session, "D", "1 Sol Ring\n1 Grizzly Bears")
    lines = await _lines(session, deck.id)
    commander = lines["Grizzly Bears"]
    deck.commander_id = commander.id
    await session.commit()

    resp = await _bulk(client, deck.id, action="drop",
                       deck_card_ids=[lines["Sol Ring"].id, commander.id])
    assert _is_change_event(resp)
    remaining = (await session.scalars(
        select(DeckCard.name).where(DeckCard.deck_id == deck.id))).all()
    assert remaining == ["Grizzly Bears"]


@pytest.mark.asyncio
async def test_bulk_ignores_ids_from_other_decks(client, session):
    await add_card(session, "Sol Ring")
    one = await create_deck(session, "One", "1 Sol Ring")
    two = await create_deck(session, "Two", "1 Sol Ring")
    lines_two = await _lines(session, two.id)

    resp = await _bulk(client, one.id, action="drop",
                       deck_card_ids=[lines_two["Sol Ring"].id])
    assert _is_change_event(resp)
    assert await session.scalar(select(func.count()).select_from(DeckCard)) == 2


# --- move -----------------------------------------------------------------------

@pytest.mark.asyncio
async def test_bulk_move_reboards_the_selected_lines(client, session):
    await add_card(session, "Sol Ring")
    await add_card(session, "Naturalize", collector_number="3", type_line="Instant")
    deck = await create_deck(session, "D", "1 Sol Ring\nSB: 1 Naturalize")
    lines = await _lines(session, deck.id)
    assert lines["Naturalize"].board == "side"

    resp = await _bulk(client, deck.id, action="move", board="main",
                       deck_card_ids=[lines["Naturalize"].id])
    assert _is_change_event(resp)
    await session.refresh(lines["Naturalize"])
    assert lines["Naturalize"].board == "main"

    resp = await _bulk(client, deck.id, action="move", board="side",
                       deck_card_ids=[lines["Sol Ring"].id])
    assert _is_change_event(resp)
    await session.refresh(lines["Sol Ring"])
    assert lines["Sol Ring"].board == "side"

    resp = await _bulk(client, deck.id, action="move", board="maybe",
                       deck_card_ids=[lines["Sol Ring"].id])
    assert resp.status_code == 400


# --- match ----------------------------------------------------------------------

@pytest.mark.asyncio
async def test_bulk_match_swaps_the_line_for_an_owned_printing(client, session):
    oracle = str(uuid.uuid4())
    ring_a = await add_card(session, "Sol Ring", oracle_id=oracle, set="aaa")
    deck = await create_deck(session, "D", "1 Sol Ring")
    lines = await _lines(session, deck.id)
    dc = lines["Sol Ring"]
    assert str(dc.scryfall_id) == str(ring_a.scryfall_id)
    ring_b = await add_card(session, "Sol Ring", oracle_id=oracle, set="bbb")
    await own(session, ring_b)  # only the other printing is owned

    resp = await _bulk(client, deck.id, action="match", deck_card_ids=[dc.id])
    assert _is_change_event(resp)
    await session.refresh(dc)
    assert str(dc.scryfall_id) == str(ring_b.scryfall_id)


@pytest.mark.asyncio
async def test_bulk_match_without_a_swappable_copy_is_a_noop(client, session):
    sol = await add_card(session, "Sol Ring")
    deck = await create_deck(session, "D", "1 Sol Ring")
    lines = await _lines(session, deck.id)
    dc = lines["Sol Ring"]

    resp = await _bulk(client, deck.id, action="match", deck_card_ids=[dc.id])
    assert _is_change_event(resp)
    await session.refresh(dc)
    assert str(dc.scryfall_id) == str(sol.scryfall_id)


# --- bad input --------------------------------------------------------------------

@pytest.mark.asyncio
async def test_bulk_unknown_action_is_rejected(client, session):
    await add_card(session, "Sol Ring")
    deck = await create_deck(session, "D", "1 Sol Ring")
    lines = await _lines(session, deck.id)
    resp = await _bulk(client, deck.id, action="launch", deck_card_ids=[lines["Sol Ring"].id])
    assert resp.status_code == 400
