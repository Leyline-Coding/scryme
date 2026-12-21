"""The owned-card pool handed to the collection AI prompts."""

import pytest
from sqlalchemy import select
from src.llm_card_analysis import collection_ai_context
from src.locations import find_or_create_locations
from src.models import Deck, Location

from tests.newcode_helpers import add_card, own


async def _pool(session):
    bolt = await add_card(session, "Lightning Bolt", type_line="Instant",
                          oracle_text="Lightning Bolt deals 3 damage to any target.",
                          color_identity=["R"], colors=["R"])
    elves = await add_card(session, "Llanowar Elves", collector_number="2",
                           type_line="Creature — Elf Druid", oracle_text="{T}: Add {G}.",
                           color_identity=["G"], colors=["G"])
    token = await add_card(session, "Goblin", collector_number="3",
                           type_line="Token Creature — Goblin")
    unowned = await add_card(session, "Black Lotus", collector_number="4")
    gone = await add_card(session, "Shock", collector_number="5", type_line="Instant")
    await own(session, bolt, 2)
    await own(session, elves, 1)
    await own(session, token, 4)
    await own(session, gone, 0)
    return bolt, elves, token, unowned


@pytest.mark.asyncio
async def test_pool_is_the_owned_real_cards(session):
    bolt, _elves, _token, _unowned = await _pool(session)
    ctx = await collection_ai_context(session, "")
    assert sorted(c.name for c in ctx.cardlist) == ["Lightning Bolt", "Llanowar Elves"]
    scan = next(c for c in ctx.cardlist if c.name == "Lightning Bolt")
    assert scan.scryfall_id == str(bolt.scryfall_id)
    assert scan.snippet.startswith("Lightning Bolt deals 3 damage")
    assert "Lightning Bolt" in ctx.block()


@pytest.mark.asyncio
async def test_a_search_filter_narrows_the_pool(session):
    await _pool(session)
    ctx = await collection_ai_context(session, "c:g")
    assert [c.name for c in ctx.cardlist] == ["Llanowar Elves"]


@pytest.mark.asyncio
async def test_an_unparseable_filter_is_ignored_rather_than_failing(session):
    await _pool(session)
    ctx = await collection_ai_context(session, "nosuchkeyword:zzz")
    assert len(ctx.cardlist) == 2


@pytest.mark.asyncio
async def test_cards_sleeved_in_a_deck_are_left_out(session):
    bolt, _elves, _token, _unowned = await _pool(session)
    dragon = await add_card(session, "Shivan Dragon", collector_number="6",
                            type_line="Creature — Dragon")
    deck = Deck(name="Burn")
    session.add(deck)
    await session.commit()
    await find_or_create_locations(session)
    await session.commit()
    location_id = await session.scalar(
        select(Location.id).where(Location.type == "deck", Location.foreign_id == deck.id))
    assert location_id is not None
    await own(session, dragon, 1, location=location_id)
    await own(session, bolt, 1, location=location_id, finish="foil")

    ctx = await collection_ai_context(session, "")

    # The Dragon lives only in the deck; the Bolt still has an unfiled stack.
    assert sorted(c.name for c in ctx.cardlist) == ["Lightning Bolt", "Llanowar Elves"]
