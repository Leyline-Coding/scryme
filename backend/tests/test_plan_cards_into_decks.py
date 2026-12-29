"""Planning a card into a deck from where it was researched: the card page's "don't own this
printing yet" section and the search bulkbar both offer a decks-only picker + a "+N to planned
deck list" button that shares the − 1 + counter. The decklist gains the copies; ownership does
not change — a planned list is not a collection."""

import html
import uuid

import pytest
from sqlalchemy import select
from src.decks import add_card_to_deck, add_cards_to_deck, create_deck
from src.models import Binder, Box, CollectionCard, DeckCard, Location

from tests.newcode_helpers import add_card


async def _deck_with_location(session, name="Planned Deck"):
    deck = await create_deck(session, name, "")
    loc = Location(type="deck", foreign_id=deck.id)
    session.add(loc)
    await session.commit()
    return deck, loc


async def _deck_lines(session, deck_id):
    rows = (await session.execute(
        select(DeckCard.name, DeckCard.quantity).where(DeckCard.deck_id == deck_id))).all()
    return {name: qty for name, qty in rows}


# --- add_card_to_deck: quantity ---------------------------------------------------------------

@pytest.mark.asyncio
async def test_add_card_to_deck_quantity_new_then_bump(session):
    c = await add_card(session, "Sol Ring")
    deck = await create_deck(session, "D", "")
    assert await add_card_to_deck(session, deck.id, c, quantity=3) is True
    await session.refresh(deck)
    assert len(deck.cards) == 1 and deck.cards[0].quantity == 3
    # A second call bumps by the quantity given, not by one.
    assert await add_card_to_deck(session, deck.id, c, quantity=2) is True
    assert deck.cards[0].quantity == 5
    # Zero / negative counts clamp to a single copy.
    assert await add_card_to_deck(session, deck.id, c, quantity=0) is True
    assert deck.cards[0].quantity == 6


@pytest.mark.asyncio
async def test_add_card_to_deck_default_quantity_is_one(session):
    c = await add_card(session, "Sol Ring")
    deck = await create_deck(session, "D", "")
    assert await add_card_to_deck(session, deck.id, c) is True
    await session.refresh(deck)
    assert deck.cards[0].quantity == 1


# --- add_cards_to_deck: the bulk helper --------------------------------------------------------

@pytest.mark.asyncio
async def test_add_cards_to_deck_helper(session):
    a = await add_card(session, "Sol Ring")
    b = await add_card(session, "Island", type_line="Basic Land — Island")
    deck = await create_deck(session, "D", "")
    ids = [str(a.scryfall_id), "not-a-uuid", str(uuid.uuid4()), str(b.scryfall_id)]
    added = await add_cards_to_deck(session, deck.id, ids, quantity=2)
    assert added == 2  # the unparseable and unknown printings are skipped
    assert await _deck_lines(session, deck.id) == {"Sol Ring": 2, "Island": 2}
    # A missing deck changes nothing.
    assert await add_cards_to_deck(session, 999999, [str(a.scryfall_id)]) == 0


# --- /decks/{id}/add-card: the quantity form field ----------------------------------------------

@pytest.mark.asyncio
async def test_add_card_endpoint_honours_quantity(client, session):
    c = await add_card(session, "Sol Ring")
    deck = await create_deck(session, "D", "")
    resp = await client.post(f"/decks/{deck.id}/add-card",
                             data={"scryfall_id": str(c.scryfall_id), "quantity": "4"})
    assert resp.status_code == 204
    assert await session.scalar(
        select(DeckCard.quantity).where(DeckCard.deck_id == deck.id)) == 4
    # Without the field the endpoint still adds a single copy (the deck page's own flow).
    await client.post(f"/decks/{deck.id}/add-card", data={"scryfall_id": str(c.scryfall_id)})
    assert await session.scalar(
        select(DeckCard.quantity).where(DeckCard.deck_id == deck.id)
        .execution_options(populate_existing=True)) == 5


# --- /card/{id}/plan-to-deck: the card page's "plan this printing" form ---------------------------

@pytest.mark.asyncio
async def test_plan_to_deck_route_adds_copies_without_claiming_ownership(client, session):
    c = await add_card(session, "Sol Ring")  # not owned
    deck, loc = await _deck_with_location(session, "D")
    # The picker selects the deck place's Location id; the route resolves it to the deck.
    resp = await client.post(f"/card/{c.scryfall_id}/plan-to-deck",
                             data={"deck_id": str(loc.id), "quantity": "3"})
    assert resp.status_code == 204
    assert resp.headers.get("HX-Trigger") == "deck-changed"
    assert await _deck_lines(session, deck.id) == {"Sol Ring": 3}
    # Planning into a deck is not collecting: no stack is created.
    assert await session.scalar(select(CollectionCard.id).where(
        CollectionCard.scryfall_id == c.scryfall_id)) is None


@pytest.mark.asyncio
async def test_plan_to_deck_route_defaults_to_one_copy(client, session):
    c = await add_card(session, "Sol Ring")
    deck, loc = await _deck_with_location(session, "D")
    resp = await client.post(f"/card/{c.scryfall_id}/plan-to-deck",
                             data={"deck_id": str(loc.id)})
    assert resp.status_code == 204
    assert await _deck_lines(session, deck.id) == {"Sol Ring": 1}


@pytest.mark.asyncio
async def test_plan_to_deck_route_404s_on_unknown_card_or_non_deck_place(client, session):
    c = await add_card(session, "Sol Ring")
    deck, loc = await _deck_with_location(session, "D")
    # Unknown printing.
    unknown = await client.post(
        f"/card/{uuid.uuid4()}/plan-to-deck", data={"deck_id": str(loc.id)})
    assert unknown.status_code == 404
    # Known printing, but the id names no Location at all.
    missing = await client.post(
        f"/card/{c.scryfall_id}/plan-to-deck", data={"deck_id": "999999"})
    assert missing.status_code == 404
    # A Location that is not a deck is not a deck to plan into.
    box = Box(name="B")
    session.add(box)
    await session.commit()
    box_loc = Location(type="box", foreign_id=box.id)
    session.add(box_loc)
    await session.commit()
    wrong_type = await client.post(
        f"/card/{c.scryfall_id}/plan-to-deck", data={"deck_id": str(box_loc.id)})
    assert wrong_type.status_code == 404
    assert await _deck_lines(session, deck.id) == {}


@pytest.mark.asyncio
async def test_plan_to_deck_route_requires_a_deck_id(client, session):
    c = await add_card(session, "Sol Ring")
    resp = await client.post(f"/card/{c.scryfall_id}/plan-to-deck", data={})
    assert resp.status_code == 422  # deck_id is a required form field


# --- /collection/bulk: the add_to_deck action ----------------------------------------------------

@pytest.mark.asyncio
async def test_bulk_add_to_deck_plans_printings_into_the_chosen_deck(client, session):
    a = await add_card(session, "Sol Ring")
    b = await add_card(session, "Counterspell")
    deck, loc = await _deck_with_location(session)
    # The decks-only picker posts the place's Location id (what locations_select selects);
    # the route resolves it to the deck behind it.
    resp = await client.post(
        "/collection/bulk", follow_redirects=False,
        data={"bulk_action": "add_to_deck", "bulk_deck_id": str(loc.id),
              "scryfall_ids": [str(a.scryfall_id), str(b.scryfall_id)], "quantity": "2"})
    assert resp.status_code == 303
    assert await _deck_lines(session, deck.id) == {"Sol Ring": 2, "Counterspell": 2}
    # Planning into a deck does not claim ownership of the printing.
    assert await session.scalar(select(CollectionCard.id).where(
        CollectionCard.scryfall_id.in_([a.scryfall_id, b.scryfall_id]))) is None


@pytest.mark.asyncio
async def test_bulk_add_to_deck_clamps_the_counter(client, session):
    c = await add_card(session, "Sol Ring")
    deck, loc = await _deck_with_location(session)
    resp = await client.post(
        "/collection/bulk", follow_redirects=False,
        data={"bulk_action": "add_to_deck", "bulk_deck_id": str(loc.id),
              "scryfall_ids": [str(c.scryfall_id)], "quantity": "5000"})
    assert resp.status_code == 303
    assert await _deck_lines(session, deck.id) == {"Sol Ring": 99}


@pytest.mark.asyncio
async def test_bulk_add_to_deck_ignores_junk_and_unknown_deck_ids(client, session):
    c = await add_card(session, "Sol Ring")
    deck = await create_deck(session, "D", "")
    box = Box(name="B")
    session.add(box)
    await session.commit()
    box_loc = Location(type="box", foreign_id=box.id)
    session.add(box_loc)
    await session.commit()
    # Blank / non-numeric never reaches the deck; a numeric id with no place behind it — or a
    # place that is not a deck — is a no-op.
    for bad in ("", "junk", "999999", str(box_loc.id)):
        resp = await client.post(
            "/collection/bulk", follow_redirects=False,
            data={"bulk_action": "add_to_deck", "bulk_deck_id": bad,
                  "scryfall_ids": [str(c.scryfall_id)]})
        assert resp.status_code == 303
    assert await _deck_lines(session, deck.id) == {}


# --- templates ----------------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_card_page_picker_is_decks_only(client, session):
    c = await add_card(session, "Sol Ring")  # not owned → the "don't own this printing" section
    _, loc = await _deck_with_location(session, "Planned Deck")
    binder = Binder(name="Secret Binder")
    box = Box(name="Secret Box")
    session.add_all([binder, box])
    await session.commit()
    session.add_all([Location(type="binder", foreign_id=binder.id),
                     Location(type="box", foreign_id=box.id)])
    await session.commit()

    body = (await client.get(f"/card/{c.scryfall_id}")).text
    assert "You don't own this printing yet." in body
    # Scope the check to the plan form: from its hx-post up to the quantity input that follows
    # the picker. The picker is the locations_select combobox — a hidden form field carrying the
    # chosen Location id, with one option button per deck place.
    start = body.index(f'hx-post="/card/{c.scryfall_id}/plan-to-deck"')
    form = body[start:body.index('name="quantity"', start)]
    assert f"selected = {loc.id};" in form
    assert "Planned Deck" in form
    assert "Secret Binder" not in form
    assert "Secret Box" not in form
    assert 'name="deck_id" :value="selected"' in form
    # The form posts to a static per-card URL (htmx caches hx-post at process time, so a deck
    # picked after load could never reach a dynamic :hx-post); the deck rides as a form field.
    assert f'name="plan_to_deck_{c.scryfall_id}"' in body
    # There is no submit button: choosing a deck fires the request at once — the picker's change
    # callback dispatches hiddenChange to this named form. The callback rides in an HTML
    # attribute, so its quotes arrive entity-encoded — unescape before looking.
    assert 'hx-trigger="hiddenChange"' in form
    assert '<button type="submit"' not in form
    unescaped = html.unescape(form)
    assert f"querySelector('form[name=\"plan_to_deck_{c.scryfall_id}\"]')" in unescaped
    assert "dispatchEvent(new Event('hiddenChange'))" in unescaped
    # The picker's label carries the shared − 1 + counter's count, and the quantity rides along.
    assert '+<span x-text="quick_counter">1</span> to planned deck list…' in form
    assert 'name="quantity" x-model="quick_counter"' in body


@pytest.mark.asyncio
async def test_search_bulkbar_picker_is_decks_only(client, session):
    await add_card(session, "Sol Ring")
    _, loc = await _deck_with_location(session, "Planned Deck")
    binder = Binder(name="Secret Binder")
    session.add(binder)
    await session.commit()
    session.add(Location(type="binder", foreign_id=binder.id))
    await session.commit()

    body = (await client.get("/search", params={"q": "", "scope": "all"})).text
    # The Move To picker beside it deliberately offers every place, so scope the check to the
    # deck picker's own markup — from its hidden field up to the trade picker that follows it.
    start = body.index('name="bulk_deck_id"')
    picker = body[start:body.index("trade_selector", start)]
    assert f"selected = {loc.id};" in picker
    assert "Planned Deck" in picker
    assert "Secret Binder" not in picker
    # Choosing a deck submits the selection at once, like "Move To" does. The callback rides in
    # an HTML attribute, so its quotes arrive entity-encoded — unescape before looking.
    assert "bulkSubmit('add_to_deck')" in html.unescape(body)
