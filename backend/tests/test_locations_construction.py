"""The locations tab's deck rows: how constructed each deck is, per board.

The row reads "X of Y cards" — X the mainboard cards physically constructed (filed in the
deck's location and matched against mainboard list lines), Y the mainboard list size —
asterisked when a sideboard exists. The tooltip behind the info icon breaks the deck down per
board (list size, constructed, lines) and reports filed copies no line claimed.
"""

import pytest
from src.decks import constructed_by_board, create_deck
from src.models import CollectionCard, Location

from tests.newcode_helpers import add_card


async def _deck(session, name, decklist):
    """A deck plus the location row its cards get filed into."""
    deck = await create_deck(session, name, decklist)
    loc = Location(type="deck", foreign_id=deck.id)
    session.add(loc)
    await session.commit()
    return deck, loc


async def _file(session, card, loc, quantity=1, **kw):
    session.add(CollectionCard(scryfall_id=card.scryfall_id, quantity=quantity,
                               location=loc.id, **kw))
    await session.commit()


@pytest.mark.asyncio
async def test_counts_constructed_and_lines_per_board(session):
    bolt = await add_card(session, "Lightning Bolt")
    chain = await add_card(session, "Chain Lightning")
    pillar = await add_card(session, "Pyrostatic Pillar")
    deck, loc = await _deck(session, "Burn",
                            "4 Lightning Bolt\n4 Chain Lightning\nSideboard\n2 Pyrostatic Pillar")
    await _file(session, bolt, loc, 4)
    await _file(session, chain, loc, 4)
    await _file(session, pillar, loc, 1)

    c = (await constructed_by_board(session, [deck]))[deck.id]
    assert c["main"] == {"list": 8, "constructed": 8, "lines": 2}
    assert c["side"] == {"list": 2, "constructed": 1, "lines": 1}
    assert c["strays"] == 0


@pytest.mark.asyncio
async def test_a_foil_does_not_count_toward_a_normal_line(session):
    bolt = await add_card(session, "Lightning Bolt")
    deck, loc = await _deck(session, "Mono Red", "4 Lightning Bolt")
    await _file(session, bolt, loc, 4, finish="foil")

    c = (await constructed_by_board(session, [deck]))[deck.id]
    assert c["main"] == {"list": 4, "constructed": 0, "lines": 1}
    assert c["strays"] == 4


@pytest.mark.asyncio
async def test_surplus_and_unlisted_cards_are_reported_as_strays(session):
    bolt = await add_card(session, "Lightning Bolt")
    mountain = await add_card(session, "Mountain")
    deck, loc = await _deck(session, "Burn", "4 Lightning Bolt")
    await _file(session, bolt, loc, 6)      # two more than the list wants
    await _file(session, mountain, loc, 2)  # not on the list at all

    c = (await constructed_by_board(session, [deck]))[deck.id]
    assert c["main"]["constructed"] == 4    # capped at the list
    assert c["strays"] == 4                 # 2 surplus + 2 unlisted
    # The numbers add up: everything filed is constructed or a stray.
    assert c["main"]["constructed"] + c["side"]["constructed"] + c["strays"] == 8


@pytest.mark.asyncio
async def test_mainboard_draws_first_when_both_boards_share_a_printing(session):
    forest = await add_card(session, "Forest")
    deck, loc = await _deck(session, "Ramp", "4 Forest\nSideboard\n1 Forest")
    await _file(session, forest, loc, 4)

    c = (await constructed_by_board(session, [deck]))[deck.id]
    assert c["main"] == {"list": 4, "constructed": 4, "lines": 1}
    assert c["side"] == {"list": 1, "constructed": 0, "lines": 1}
    assert c["strays"] == 0


@pytest.mark.asyncio
async def test_an_unfiled_deck_constructs_nothing(session):
    await add_card(session, "Lightning Bolt")
    deck, _ = await _deck(session, "Planned", "4 Lightning Bolt")

    c = (await constructed_by_board(session, [deck]))[deck.id]
    assert c["main"] == {"list": 4, "constructed": 0, "lines": 1}
    assert c["side"] == {"list": 0, "constructed": 0, "lines": 0}
    assert c["strays"] == 0


@pytest.mark.asyncio
async def test_locations_page_shows_the_construction_stat_and_tooltip(client, session):
    bolt = await add_card(session, "Lightning Bolt")
    chain = await add_card(session, "Chain Lightning")
    pillar = await add_card(session, "Pyrostatic Pillar")
    stray = await add_card(session, "Mountain")
    deck, loc = await _deck(session, "Aggro Artifact",
                            "4 Lightning Bolt\n4 Chain Lightning\nSideboard\n2 Pyrostatic Pillar")
    await _file(session, bolt, loc, 4)
    await _file(session, chain, loc, 3)
    await _file(session, pillar, loc, 1)
    await _file(session, stray, loc, 2)

    body = (await client.get("/collection/locations")).text
    # The stat: mainboard constructed, asterisked because a sideboard exists.
    assert "7 of 8 cards*" in body
    # The tooltip: per-board breakdown, lines, the asterisk explained, and the strays.
    assert "Construction — 7 of 8 cards" in body
    assert "7 of 8 · 2 lines" in body
    assert "1 of 2 · 1 line" in body
    assert "* This deck has a sideboard." in body
    assert "2 filed cards aren't on the list." in body
    # The old busy stat is gone.
    assert "Mainboard deck size" not in body


@pytest.mark.asyncio
async def test_no_asterisk_without_a_sideboard(client, session):
    bolt = await add_card(session, "Lightning Bolt")
    deck, loc = await _deck(session, "Mono Red", "4 Lightning Bolt")
    await _file(session, bolt, loc, 4)

    body = (await client.get("/collection/locations")).text
    assert "4 of 4 cards</span>" in body
    assert "Sideboard" not in body
