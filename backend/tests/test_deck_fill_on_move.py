"""Filing a card into a deck fills the deck's list before it extends it (#490)."""

import pytest
from sqlalchemy import select
from src.collection_edit import move_stack_location, move_stacks_location
from src.decks import create_deck, deck_stack_coverages
from src.locations import find_or_create_location_by_name
from src.models import Deck, DeckCard

from tests.newcode_helpers import add_card, own


async def _lines(session, deck_id):
    session.expire_all()
    return list((await session.scalars(
        select(DeckCard).where(DeckCard.deck_id == deck_id).order_by(DeckCard.id)
    )).all())


async def _deck(session, text, name="Plan"):
    deck = await create_deck(session, name, text)
    return deck.id, await find_or_create_location_by_name(session, name)


@pytest.mark.asyncio
async def test_moving_the_planned_printing_fills_the_line_instead_of_adding_one(session):
    """The issue's steps: plan one Plains, then file an owned copy of it into the deck."""
    plains = await add_card(session, "Plains", type_line="Basic Land — Plains")
    stack = await own(session, plains)
    stack_id = stack.id
    deck_id, location = await _deck(session, "1 Plains")

    await move_stack_location(session, stack_id=stack_id, location_id=location)

    lines = await _lines(session, deck_id)
    assert [(ln.name, ln.quantity) for ln in lines] == [("Plains", 1)]
    coverage = await deck_stack_coverages(session, await session.get(Deck, deck_id))
    assert [(c.quantity, c.in_deck) for c in coverage.values()] == [(1, 1)]


@pytest.mark.asyncio
async def test_another_printing_takes_over_a_line_that_was_waiting(session):
    oracle = "11111111-1111-1111-1111-111111111111"
    await add_card(session, "Sol Ring", oracle_id=oracle, collector_number="1")
    newer = await add_card(session, "Sol Ring", oracle_id=oracle, collector_number="2")
    newer_id = str(newer.scryfall_id)
    deck_id, location = await _deck(session, "1 Sol Ring (TST) 1")
    stack_id = (await own(session, newer, finish="foil")).id

    await move_stack_location(session, stack_id=stack_id, location_id=location)

    (line,) = await _lines(session, deck_id)
    assert (str(line.scryfall_id), line.finish, line.quantity) == (newer_id, "foil", 1)


@pytest.mark.asyncio
async def test_a_partly_filled_line_is_split_not_duplicated(session):
    oracle = "22222222-2222-2222-2222-222222222222"
    planned = await add_card(session, "Bolt", oracle_id=oracle, collector_number="1")
    other = await add_card(session, "Bolt", oracle_id=oracle, collector_number="2")
    planned_id, other_id = str(planned.scryfall_id), str(other.scryfall_id)
    deck_id, location = await _deck(session, "4 Bolt (TST) 1")
    stack_id = (await own(session, other, quantity=1)).id

    await move_stack_location(session, stack_id=stack_id, location_id=location)

    lines = await _lines(session, deck_id)
    assert sorted((str(ln.scryfall_id) == other_id, ln.quantity) for ln in lines) == [
        (False, 3), (True, 1)]
    assert sum(ln.quantity for ln in lines) == 4          # the plan is still four Bolts
    assert {str(ln.scryfall_id) for ln in lines} == {planned_id, other_id}


@pytest.mark.asyncio
async def test_copies_beyond_the_plan_raise_the_line(session):
    ring = await add_card(session, "Sol Ring")
    deck_id, location = await _deck(session, "1 Sol Ring")
    stack_id = (await own(session, ring, quantity=3)).id

    await move_stack_location(session, stack_id=stack_id, location_id=location)

    (line,) = await _lines(session, deck_id)
    assert line.quantity == 3                              # one line, never a second


@pytest.mark.asyncio
async def test_a_card_the_deck_did_not_plan_gets_a_new_line(session):
    await add_card(session, "Sol Ring")
    stray = await add_card(session, "Opt", collector_number="9")
    deck_id, location = await _deck(session, "1 Sol Ring")
    stack_id = (await own(session, stray, quantity=2)).id

    await move_stack_location(session, stack_id=stack_id, location_id=location)

    lines = await _lines(session, deck_id)
    assert sorted((ln.name, ln.quantity, ln.board) for ln in lines) == [
        ("Opt", 2, "main"), ("Sol Ring", 1, "main")]


@pytest.mark.asyncio
async def test_a_second_move_counts_the_copies_already_in_the_deck(session):
    ring = await add_card(session, "Sol Ring")
    deck_id, location = await _deck(session, "2 Sol Ring")
    first = (await own(session, ring, condition="near_mint")).id
    second = (await own(session, ring, condition="lightly_played")).id
    third = (await own(session, ring, condition="heavily_played")).id

    await move_stack_location(session, stack_id=first, location_id=location)
    await move_stacks_location(session, [second], location)
    assert [ln.quantity for ln in await _lines(session, deck_id)] == [2]    # both lines filled

    await move_stack_location(session, stack_id=third, location_id=location)
    assert [ln.quantity for ln in await _lines(session, deck_id)] == [3]    # now one over


@pytest.mark.asyncio
async def test_main_and_side_lines_share_copies_in_the_coverage(session):
    """Two lines for one printing no longer both claim the same single copy."""
    ring = await add_card(session, "Sol Ring")
    deck_id, location = await _deck(session, "1 Sol Ring\n\nSideboard\n1 Sol Ring")
    stack_id = (await own(session, ring)).id
    assert len(await _lines(session, deck_id)) == 2

    await move_stack_location(session, stack_id=stack_id, location_id=location)

    lines = await _lines(session, deck_id)
    assert [ln.quantity for ln in lines] == [1, 1]
    coverage = await deck_stack_coverages(session, await session.get(Deck, deck_id))
    assert sorted(c.in_deck for c in coverage.values()) == [0, 1]
