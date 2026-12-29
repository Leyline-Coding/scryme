"""Minimum deck construction cost: the cheapest swappable printing of every card, by board.

For each DeckCard we take the lowest price at which any printing sharing its oracle id can be
bought — collectability and printing specificity cast aside — so the metric answers "what would
this deck cost a player who only wants to play it". The deck's displayed value stays the
collection-focused one; the minimum rides beside it as a tooltip.
"""

import uuid

import pytest
from src.decks import (
    _cheapest_finish_price,
    cheapest_by_oracle,
    create_deck,
    deck_stats,
    min_construction_cost,
    min_cost_by_boards,
)
from src.models import Card
from src.scryfall.mapping import card_to_columns


def _raw(name, sid, oracle, *, usd="1.00", usd_foil=None, set_code="tst", cn="1"):
    prices = {}
    if usd is not None:
        prices["usd"] = usd
    if usd_foil is not None:
        prices["usd_foil"] = usd_foil
    return {"id": sid, "oracle_id": oracle, "name": name, "set": set_code,
            "collector_number": cn, "type_line": "Instant", "cmc": 1, "prices": prices}


async def _add(session, raw, market_prices=None):
    card = Card(**card_to_columns(raw))
    if market_prices is not None:
        card.market_prices = market_prices  # not part of card_to_columns; set directly
    session.add(card)
    await session.flush()
    return card


# --- cheapest printing per oracle --------------------------------------------------------------

@pytest.mark.asyncio
async def test_cheapest_printing_wins_per_oracle(session):
    oracle = str(uuid.uuid4())
    await _add(session, _raw("Bolt", str(uuid.uuid4()), oracle, usd="5.00", set_code="aaa"))
    await _add(session, _raw("Bolt", str(uuid.uuid4()), oracle, usd="0.50", set_code="bbb"))
    other = str(uuid.uuid4())
    await _add(session, _raw("Counterspell", str(uuid.uuid4()), other, usd="3.00"))

    cheapest = await cheapest_by_oracle(session, {oracle, other})
    assert cheapest[oracle] == 0.50       # the expensive printing is outbid, not averaged
    assert cheapest[other] == 3.00


@pytest.mark.asyncio
async def test_finish_is_cast_aside(session):
    # Base and foil are both candidates: the cheaper finish wins even though the deck's own
    # line may be the other finish.
    oracle = str(uuid.uuid4())
    await _add(session, _raw("Bolt", str(uuid.uuid4()), oracle, usd="10.00", usd_foil="2.00"))
    assert (await cheapest_by_oracle(session, {oracle}))[oracle] == 2.00


@pytest.mark.asyncio
async def test_foil_only_printing_counts_at_its_foil_price(session):
    oracle = str(uuid.uuid4())
    await _add(session, _raw("Bolt", str(uuid.uuid4()), oracle, usd=None, usd_foil="3.00"))
    assert (await cheapest_by_oracle(session, {oracle}))[oracle] == 3.00


@pytest.mark.asyncio
async def test_unpriced_printing_is_free(session):
    """A basic land (no price at all) is the cheapest possible printing of its oracle."""
    oracle = str(uuid.uuid4())
    await _add(session, _raw("Plains", str(uuid.uuid4()), oracle, usd=None))
    await _add(session, _raw("Plains", str(uuid.uuid4()), oracle, usd="0.99", set_code="bbb"))
    assert (await cheapest_by_oracle(session, {oracle}))[oracle] == 0.0
    assert _cheapest_finish_price(None, None, "tcgplayer", "usd") == 0.0


@pytest.mark.asyncio
async def test_preferred_marketplace_overlay_applies(session):
    oracle = str(uuid.uuid4())
    await _add(session, _raw("Bolt", str(uuid.uuid4()), oracle, usd="5.00"),
               market_prices={"cardkingdom": {"usd": "4.00", "usd_foil": "8.00"}})
    assert (await cheapest_by_oracle(session, {oracle}))[oracle] == 5.00
    assert (await cheapest_by_oracle(session, {oracle}, source="cardkingdom"))[oracle] == 4.00


@pytest.mark.asyncio
async def test_unknown_oracles_are_absent(session):
    """An oracle with no printing in the database is skipped — nothing cheaper to find."""
    assert await cheapest_by_oracle(session, {str(uuid.uuid4()), None}) == {}
    assert await cheapest_by_oracle(session, set()) == {}


# --- board breakdown ----------------------------------------------------------------------------

def test_min_cost_by_boards_splits_and_skips():
    o1, o2 = str(uuid.uuid4()), str(uuid.uuid4())
    boards = [
        ("main", o1, 4),
        ("main", o2, 1),
        ("side", o1, 2),
        ("side", None, 1),                    # unmatched line: costs nothing...
        ("main", str(uuid.uuid4()), 3),       # ...and no printing in the DB: skipped
    ]
    cost = min_cost_by_boards(boards, {o1: 1.0, o2: 2.5})
    assert cost.mainboard == 6.5              # 4 × 1.00 + 1 × 2.50
    assert cost.sideboard == 2.0              # 2 × 1.00
    assert cost.has_sideboard is True         # the unmatched side line still marks a sideboard
    assert cost.total == 8.5


def test_min_cost_by_boards_empty():
    cost = min_cost_by_boards([], {})
    assert (cost.mainboard, cost.sideboard, cost.has_sideboard, cost.total) == (0.0, 0.0,
                                                                                False, 0.0)


# --- one deck ------------------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_min_construction_cost_ignores_the_chosen_printing(session):
    oracle = str(uuid.uuid4())
    cheap = await _add(session, _raw("Bolt", str(uuid.uuid4()), oracle, usd="1.00",
                                     set_code="aaa", cn="1"))
    await _add(session, _raw("Bolt", str(uuid.uuid4()), oracle, usd="10.00",
                            set_code="sld", cn="99"))
    deck = await create_deck(session, "Budget", "4 Bolt (SLD) 99\nSideboard\n2 Bolt (SLD) 99")
    # DeckCard.oracle_id comes back as a uuid.UUID object; the map keys are strings.
    assert all(str(c.oracle_id) == oracle for c in deck.cards)

    cost = await min_construction_cost(session, deck)
    assert cost.mainboard == 4.0              # 4 × the $1 printing, not the chosen $10
    assert cost.sideboard == 2.0
    assert cost.has_sideboard is True
    assert cost.total == 6.0

    # The displayed deck value is unchanged: it still prices the chosen (expensive) printing.
    assert (await deck_stats(session, deck)).total_value == 60.0
    assert cheap is not None


@pytest.mark.asyncio
async def test_min_construction_cost_skips_unmatched_lines(session):
    deck = await create_deck(session, "Ghost", "1 Nonexistent Card")
    cost = await min_construction_cost(session, deck)
    assert cost.mainboard == 0.0 and cost.sideboard == 0.0
    assert cost.has_sideboard is False


# --- where it is shown --------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_deck_detail_page_shows_the_tooltip(client, session):
    oracle = str(uuid.uuid4())
    await _add(session, _raw("Bolt", str(uuid.uuid4()), oracle, usd="1.00",
                            set_code="aaa", cn="1"))
    deck = await create_deck(session, "D", "4 Bolt (aaa) 1")
    body = (await client.get(f"/decks/{deck.id}")).text
    assert "Minimum construction cost" in body
    assert 'role="tooltip"' in body
    assert "Mainboard" in body
    # Every tooltip carries an info icon as its visible affordance.
    assert 'fa-solid fa-circle-info' in body


@pytest.mark.asyncio
async def test_share_page_shows_the_min_cost_only_when_priced(client, session):
    from src.share import DECK, create_share_link

    oracle = str(uuid.uuid4())
    await _add(session, _raw("Bolt", str(uuid.uuid4()), oracle, usd="1.00",
                            set_code="aaa", cn="1"))
    deck = await create_deck(session, "D", "4 Bolt (aaa) 1")
    _, plain = await create_share_link(session, DECK, deck.id)
    _, priced = await create_share_link(session, DECK, deck.id, show_prices=True)

    plain_body = (await client.get(f"/share/{plain}")).text
    priced_body = (await client.get(f"/share/{priced}")).text
    assert "Minimum construction cost" not in plain_body
    assert "Minimum construction cost" in priced_body
    assert "fa-solid fa-circle-info" in priced_body


@pytest.mark.asyncio
async def test_collection_decks_tab_carries_the_tooltip(client, session):
    oracle = str(uuid.uuid4())
    await _add(session, _raw("Bolt", str(uuid.uuid4()), oracle, usd="1.00",
                            set_code="aaa", cn="1"))
    await create_deck(session, "D", "4 Bolt (aaa) 1")
    # The same styled overlay as the deck detail page; the friendly /collection/decks path
    # renders the same tab.
    for url in ("/collection?tab=decks", "/collection/decks"):
        body = (await client.get(url)).text
        assert 'role="tooltip"' in body
        assert "Minimum construction cost" in body
        assert "Mainboard" in body
        assert "fa-solid fa-circle-info" in body


@pytest.mark.asyncio
async def test_locations_page_deck_rows_carry_the_tooltip(client, session):
    oracle = str(uuid.uuid4())
    await _add(session, _raw("Bolt", str(uuid.uuid4()), oracle, usd="1.00",
                            set_code="aaa", cn="1"))
    await create_deck(session, "D", "4 Bolt (aaa) 1")
    body = (await client.get("/collection/locations")).text
    # The locations tab explains the *filed* value beside the deck-wide minimum construction
    # cost — the label says which value is being shown.
    assert "Current value of the cards filed in this deck" in body
    assert 'role="tooltip"' in body
    assert "Minimum construction cost" in body
    assert "fa-solid fa-circle-info" in body


@pytest.mark.asyncio
async def test_locations_summary_defines_box_and_binder_in_a_tooltip(client, session):
    body = (await client.get("/collection/locations")).text
    # The Read more / Read less toggle is gone: the paragraph is plain text, and the
    # definitions ride in a tooltip behind an info icon.
    assert "Read more" not in body
    assert 'id="summary_short"' not in body
    assert "What's the functional difference between a box and a binder?" in body
    assert "basic, bulk storage" in body
    assert "shared publicly with share links" in body
