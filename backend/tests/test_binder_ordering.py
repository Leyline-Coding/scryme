"""A binder keeps the order its cards were arranged in, and can show them as pages (#463)."""

import pytest
from src.binder_service import (
    create_binder,
    get_all_binder_cards,
    layout_size,
    reorder_binder,
)
from src.collection_edit import move_stack_location
from src.locations import find_or_create_location_by_name
from src.models import Binder, CollectionCard

from tests.newcode_helpers import add_card, own


async def _binder(session, names=("Ancestral", "Bolt", "Counterspell", "Dark Ritual")):
    """A binder holding one stack per name, filed in that order. Returns (id, location, ids)."""
    binder = await create_binder(session, "Trades")
    binder_id = binder.id
    location = await find_or_create_location_by_name(session, "Trades")
    ids = []
    for number, name in enumerate(names, start=1):
        card = await add_card(session, name, collector_number=str(number))
        ids.append((await own(session, card, location=location)).id)
    return binder_id, location, ids


async def _order(session, binder_id):
    session.expire_all()
    return [stack.id for stack in await get_all_binder_cards(session, binder_id)]


@pytest.mark.asyncio
async def test_cards_start_in_the_order_they_were_filed(session):
    binder_id, _, ids = await _binder(session)
    assert await _order(session, binder_id) == ids


@pytest.mark.asyncio
async def test_reorder_stores_the_new_order(session):
    binder_id, _, (a, b, c, d) = await _binder(session)
    assert await reorder_binder(session, binder_id, [d, b, a, c]) == [d, b, a, c]
    assert await _order(session, binder_id) == [d, b, a, c]
    session.expire_all()
    positions = {s.id: s.position for s in await get_all_binder_cards(session, binder_id)}
    assert positions == {d: 1, b: 2, a: 3, c: 4}


@pytest.mark.asyncio
async def test_reorder_ignores_strangers_and_keeps_stacks_it_was_not_told_about(session):
    binder_id, _, (a, b, c, d) = await _binder(session)
    outsider = (await own(session, await add_card(session, "Opt", collector_number="9"))).id

    # "c first, then a" — b and d were filed after the page was opened; the outsider and a
    # made-up id are not in this binder at all.
    assert await reorder_binder(session, binder_id, [c, outsider, 999999, a, c]) == [c, a, b, d]
    session.expire_all()
    assert (await session.get(CollectionCard, outsider)).position is None


@pytest.mark.asyncio
async def test_a_newcomer_goes_last_and_a_stack_that_leaves_forgets_its_place(session):
    binder_id, location, (a, b, c, d) = await _binder(session)
    await reorder_binder(session, binder_id, [d, c, b, a])
    newcomer = (await own(session, await add_card(session, "Opt", collector_number="9"))).id

    await move_stack_location(session, stack_id=newcomer, location_id=location)
    assert await _order(session, binder_id) == [d, c, b, a, newcomer]

    await move_stack_location(session, stack_id=d, location_id=None)
    session.expire_all()
    assert (await session.get(CollectionCard, d)).position is None
    # Filed again, it does not jump back to the front on a stale position: it joins the other
    # unarranged stack after the arranged ones (unarranged stacks go oldest first).
    await move_stack_location(session, stack_id=d, location_id=location)
    assert await _order(session, binder_id) == [c, b, a, d, newcomer]


@pytest.mark.asyncio
async def test_reorder_route(client, session):
    binder_id, _, (a, b, c, d) = await _binder(session)
    resp = await client.post(f"/binders/{binder_id}/reorder", data={"stack_id": [b, a, d, c]})
    assert resp.status_code == 200 and resp.json() == {"order": [b, a, d, c]}
    assert await _order(session, binder_id) == [b, a, d, c]
    assert (await client.post("/binders/999999/reorder", data={"stack_id": [a]})).status_code == 404


@pytest.mark.asyncio
async def test_binder_page_is_reorderable_and_paginates_by_layout(client, session):
    binder_id, _, ids = await _binder(session, names=("A", "B", "C", "D", "E"))
    await reorder_binder(session, binder_id, list(reversed(ids)))

    page = (await client.get(f"/binders/view/{binder_id}")).text
    assert f'data-reorder-url="/binders/{binder_id}/reorder"' in page
    assert "/static/binder-order.js" in page and 'data-per-page="0"' in page
    assert "data-page-label" not in page
    found = [int(part.split('"')[0]) for part in page.split('data-stack="')[1:]]
    assert found == list(reversed(ids))                    # rendered in the arranged order

    resp = await client.post(f"/binders/{binder_id}/layout", data={"layout": "2x2"},
                             follow_redirects=False)
    assert resp.status_code == 303
    paged = (await client.get(f"/binders/view/{binder_id}")).text
    assert 'data-per-page="4"' in paged and "repeat(2, minmax(0, 1fr))" in paged
    assert paged.count("data-page-label") == 2 and "Page 2" in paged     # 5 cards, 4 a page

    await client.post(f"/binders/{binder_id}/layout", data={"layout": "9x9"})
    session.expire_all()
    assert (await session.get(Binder, binder_id)).layout is None          # unknown: no pages


def test_layout_sizes():
    assert layout_size("3x3") == (3, 3) and layout_size("4x3") == (4, 3)
    assert layout_size(None) is None and layout_size("1x99") is None


@pytest.mark.asyncio
async def test_shared_binder_lists_cards_in_the_arranged_order(client, session):
    from src.share import BINDER, create_share_link

    binder_id, _, (a, b, c, d) = await _binder(session)
    await reorder_binder(session, binder_id, [d, c, b, a])
    _, token = await create_share_link(session, BINDER, binder_id)
    body = (await client.get(f"/share/{token}")).text
    names = ["Dark Ritual", "Counterspell", "Bolt", "Ancestral"]
    assert [body.index(name) for name in names] == sorted(body.index(name) for name in names)
