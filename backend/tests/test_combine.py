"""Combine owned copies of one card onto a single printing."""

import uuid

import pytest
from sqlalchemy import select
from src.collection_edit import StaleStackError, add_or_increment
from src.combine import CombineError, StackMove, combine_choice, combine_stacks
from src.config import get_settings
from src.models import Box, Card, CollectionCard, Location
from src.scryfall.mapping import card_to_columns


async def _printing(session, oracle, number, *, name="Abzan Falconer", finishes=("nonfoil", "foil"),
                    released="2014-09-26"):
    raw = {"id": str(uuid.uuid4()), "oracle_id": str(oracle), "name": name, "set": "tst",
           "set_name": "Test Set", "collector_number": str(number), "rarity": "uncommon",
           "finishes": list(finishes), "released_at": released, "prices": {"usd": "1.00"}}
    card = Card(**card_to_columns(raw))
    session.add(card)
    await session.commit()
    await session.refresh(card)  # ids as the database returns them (UUIDs, not strings)
    return card


async def _stacks(session):
    rows = (await session.scalars(
        select(CollectionCard).order_by(CollectionCard.id)
        .execution_options(populate_existing=True))).all()
    return {(s.scryfall_id, s.finish, s.location): s for s in rows}


async def _falconers(session):
    """Four copies scanned as four printings — the case this exists for."""
    oracle = uuid.uuid4()
    cards = [await _printing(session, oracle, n) for n in range(1, 5)]
    stacks = [await add_or_increment(session, c.scryfall_id, 1) for c in cards]
    return cards, stacks


@pytest.mark.asyncio
async def test_four_printings_become_one_stack_of_four(session):
    cards, stacks = await _falconers(session)
    changed = await combine_stacks(
        session, cards[0].scryfall_id,
        [StackMove(s.id, {"normal": 1}, s.version) for s in stacks])
    assert changed == 3  # the copy already under the target did not change
    after = await _stacks(session)
    assert {k: s.quantity for k, s in after.items()} == {(cards[0].scryfall_id, "normal", None): 4}


@pytest.mark.asyncio
async def test_finishes_are_set_per_row_and_unlisted_copies_stay(session):
    oracle = uuid.uuid4()
    a, b = await _printing(session, oracle, 1), await _printing(session, oracle, 2)
    sa = await add_or_increment(session, a.scryfall_id, 2)
    sb = await add_or_increment(session, b.scryfall_id, 3)
    # Of the three filed under b, one is really a foil a and one a non-foil a; the third is left.
    await combine_stacks(session, a.scryfall_id, [
        StackMove(sa.id, {"normal": 2}), StackMove(sb.id, {"normal": 1, "foil": 1})])
    after = await _stacks(session)
    assert {k: s.quantity for k, s in after.items()} == {
        (a.scryfall_id, "normal", None): 3,
        (a.scryfall_id, "foil", None): 1,
        (b.scryfall_id, "normal", None): 1,
    }


@pytest.mark.asyncio
async def test_a_copy_keeps_its_place_tags_and_condition(session):
    oracle = uuid.uuid4()
    a, b = await _printing(session, oracle, 1), await _printing(session, oracle, 2)
    box = Box(name="Shoebox")
    session.add(box)
    await session.flush()
    loc = Location(type="box", foreign_id=box.id)
    session.add(loc)
    await session.commit()
    sa = await add_or_increment(session, a.scryfall_id, 1)
    sb = await add_or_increment(session, b.scryfall_id, 2, location=loc.id,
                                condition="lightly_played")
    sb.tags, sb.purchase_price = ["trade"], 4.0
    await session.commit()

    await combine_stacks(session, a.scryfall_id, [
        StackMove(sa.id, {"normal": 1}), StackMove(sb.id, {"normal": 2})])
    after = await _stacks(session)
    assert set(after) == {(a.scryfall_id, "normal", None), (a.scryfall_id, "normal", loc.id)}
    moved = after[(a.scryfall_id, "normal", loc.id)]
    assert (moved.id, moved.quantity, moved.tags, moved.condition, moved.purchase_price) == (
        sb.id, 2, ["trade"], "lightly_played", 4.0)   # the same row, re-pointed


@pytest.mark.asyncio
async def test_merging_into_an_existing_stack_weights_the_purchase_price(session):
    oracle = uuid.uuid4()
    a, b = await _printing(session, oracle, 1), await _printing(session, oracle, 2)
    sa = await add_or_increment(session, a.scryfall_id, 1, purchase_price=2.0)
    sb = await add_or_increment(session, b.scryfall_id, 3, purchase_price=6.0)
    sb.tags = ["scanned"]
    await session.commit()
    await combine_stacks(session, a.scryfall_id, [StackMove(sb.id, {"normal": 3})])
    (only,) = (await _stacks(session)).values()
    assert (only.id, only.quantity, only.tags) == (sa.id, 4, ["scanned"])
    assert only.purchase_price == pytest.approx(5.0)   # (1×2 + 3×6) / 4


@pytest.mark.asyncio
async def test_bad_requests_change_nothing(session):
    oracle = uuid.uuid4()
    a = await _printing(session, oracle, 1, finishes=("nonfoil",))
    b = await _printing(session, oracle, 2)
    other = await _printing(session, uuid.uuid4(), 3, name="Sol Ring")
    sb = await add_or_increment(session, b.scryfall_id, 2)
    so = await add_or_increment(session, other.scryfall_id, 1)
    sb_id, so_id, stale = sb.id, so.id, sb.version + 5
    a_id, b_id, other_id = a.scryfall_id, b.scryfall_id, other.scryfall_id

    with pytest.raises(CombineError, match="has 2"):
        await combine_stacks(session, a_id, [StackMove(sb_id, {"normal": 3})])
    with pytest.raises(CombineError, match="not printed in foil"):
        await combine_stacks(session, a_id, [StackMove(sb_id, {"foil": 1})])
    with pytest.raises(CombineError, match="not a printing of"):
        await combine_stacks(session, a_id, [StackMove(so_id, {"normal": 1})])
    with pytest.raises(CombineError, match="no longer"):
        await combine_stacks(session, a_id, [StackMove(999999, {"normal": 1})])
    with pytest.raises(CombineError, match="card database"):
        await combine_stacks(session, uuid.uuid4(), [StackMove(sb_id, {"normal": 1})])
    with pytest.raises(StaleStackError):
        await combine_stacks(session, a_id,
                             [StackMove(sb_id, {"normal": 1}, version=stale)])
    await session.rollback()
    after = await _stacks(session)
    assert {k: s.quantity for k, s in after.items()} == {
        (b_id, "normal", None): 2, (other_id, "normal", None): 1}


@pytest.mark.asyncio
async def test_choice_lists_every_owned_stack_and_defaults_to_the_biggest(session):
    cards, stacks = await _falconers(session)
    await add_or_increment(session, cards[2].scryfall_id, 2)   # printing 3 now has three copies
    choice = await combine_choice(session, scryfall_ids=[cards[0].scryfall_id,
                                                         cards[2].scryfall_id])
    assert len(choice.rows) == 4 and len(choice.printings) == 4
    assert sorted(r.stack.id for r in choice.rows if r.selected) == [stacks[0].id, stacks[2].id]
    assert choice.default_target == cards[2].scryfall_id

    whole = await combine_choice(session, scryfall_ids=[cards[0].scryfall_id], whole_card=True)
    assert all(r.selected for r in whole.rows)


@pytest.mark.asyncio
async def test_choice_refuses_two_cards_and_an_unowned_selection(session):
    a = await _printing(session, uuid.uuid4(), 1)
    b = await _printing(session, uuid.uuid4(), 2, name="Sol Ring")
    with pytest.raises(CombineError, match="collection"):
        await combine_choice(session, scryfall_ids=[a.scryfall_id])
    sa = await add_or_increment(session, a.scryfall_id, 1)
    sb = await add_or_increment(session, b.scryfall_id, 1)
    with pytest.raises(CombineError, match="one card at a time"):
        await combine_choice(session, stack_ids=[sa.id, sb.id])


@pytest.mark.asyncio
async def test_dialog_and_combine_over_http(client, session):
    cards, stacks = await _falconers(session)
    page = await client.post("/collection/combine/preview",
                             data={"scryfall_ids": [str(c.scryfall_id) for c in cards]})
    assert page.status_code == 200
    assert page.text.count("data-combine-row ") == 4
    assert page.text.count('<option value="') == 4 and 'id="combine-form"' in page.text

    data = {"target": str(cards[1].scryfall_id), "stack_id": [str(s.id) for s in stacks]}
    for s in stacks:
        data[f"normal_{s.id}"], data[f"version_{s.id}"] = "1", str(s.version)
    done = await client.post("/collection/combine", data=data)
    assert done.status_code == 200 and done.headers["HX-Refresh"] == "true"
    after = await _stacks(session)
    assert {k: s.quantity for k, s in after.items()} == {(cards[1].scryfall_id, "normal", None): 4}


@pytest.mark.asyncio
async def test_a_refused_combine_reopens_the_dialog_with_the_reason(client, session):
    cards, stacks = await _falconers(session)
    base = {"target": str(cards[0].scryfall_id), "stack_id": [str(stacks[1].id)]}
    for extra, reason in [({f"normal_{stacks[1].id}": "7"}, "has 1"),
                          ({f"normal_{stacks[1].id}": "x"}, "whole numbers"),
                          ({f"normal_{stacks[1].id}": "1", f"version_{stacks[1].id}": "99"},
                           "changed while this was open"),
                          ({f"normal_{stacks[1].id}": "1", "target": ""}, "Choose the printing")]:
        resp = await client.post("/collection/combine", data={**base, **extra})
        assert resp.status_code == 200 and "HX-Refresh" not in resp.headers
        assert reason in resp.text and 'id="combine-form"' in resp.text
    assert len(await _stacks(session)) == 4

    nothing = await client.post("/collection/combine/preview", data={})
    assert "None of the selected cards" in nothing.text and "combine-form" not in nothing.text


@pytest.mark.asyncio
async def test_search_page_offers_combine_and_read_only_refuses_it(client, monkeypatch):
    page = (await client.get("/search")).text
    assert 'id="bulk-combine-btn"' in page and "/static/combine.js" in page
    monkeypatch.setattr(get_settings(), "read_only", True)
    assert (await client.post("/collection/combine", data={})).status_code == 403
    assert (await client.post("/collection/combine/preview", data={})).status_code == 403
