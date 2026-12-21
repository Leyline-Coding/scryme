"""Purchase price / acquisition date editing on a stack, and moving a stack from the edit form."""

import datetime

import pytest
from src.models import CollectionCard

from tests.newcode_helpers import add_card, own


async def _fresh(session, stack) -> CollectionCard:
    """The stack as the database has it now (the route wrote through its own session)."""
    await session.refresh(stack)
    return stack


@pytest.mark.asyncio
async def test_purchase_modal_shows_the_stored_price_and_date(client, session):
    card = await add_card(session)
    stack = await own(session, card, purchase_price=12.5,
                      added_at=datetime.datetime(2026, 3, 4, tzinfo=datetime.UTC))
    resp = await client.get(f"/collection/stack/{stack.id}/purchase-modal")
    assert resp.status_code == 200
    assert "12.5" in resp.text
    assert "2026-03-04" in resp.text
    assert "USD" in resp.text


@pytest.mark.asyncio
async def test_purchase_modal_for_a_stack_with_no_price(client, session):
    card = await add_card(session)
    stack = await own(session, card)
    resp = await client.get(f"/collection/stack/{stack.id}/purchase-modal")
    assert resp.status_code == 200
    assert 'value=""' in resp.text


@pytest.mark.asyncio
async def test_purchase_modal_unknown_stack_is_404(client):
    assert (await client.get("/collection/stack/999999/purchase-modal")).status_code == 404


@pytest.mark.asyncio
async def test_purchase_update_stores_price_and_date(client, session):
    card = await add_card(session)
    stack = await own(session, card)
    resp = await client.post(
        f"/collection/stack/{stack.id}/purchase",
        data={"purchase_price": "7.25", "acquisition_date": "2025-11-30", "currency": "USD",
              "version": str(stack.version)},
    )
    assert resp.status_code == 200
    saved = await _fresh(session, stack)
    assert saved.purchase_price == pytest.approx(7.25)
    assert saved.added_at.date() == datetime.date(2025, 11, 30)


@pytest.mark.asyncio
async def test_purchase_update_converts_from_the_display_currency(client, session, monkeypatch):
    monkeypatch.setattr("src.routes.collection.fx_rate", lambda code: 2.0)
    card = await add_card(session)
    stack = await own(session, card)
    before = stack.added_at
    resp = await client.post(
        f"/collection/stack/{stack.id}/purchase",
        data={"purchase_price": "10", "acquisition_date": "", "currency": "cad",
              "version": str(stack.version)},
    )
    assert resp.status_code == 200
    saved = await _fresh(session, stack)
    assert saved.purchase_price == pytest.approx(5.0)   # stored in USD
    assert saved.added_at == before                      # blank date leaves it alone


@pytest.mark.asyncio
async def test_purchase_update_refuses_a_stale_version(client, session):
    card = await add_card(session)
    stack = await own(session, card, purchase_price=1.0)
    resp = await client.post(
        f"/collection/stack/{stack.id}/purchase",
        data={"purchase_price": "99", "version": str(stack.version + 1)},
    )
    assert resp.status_code == 409
    assert (await _fresh(session, stack)).purchase_price == 1.0


@pytest.mark.asyncio
async def test_purchase_update_unknown_stack_is_404(client):
    resp = await client.post("/collection/stack/999999/purchase", data={"purchase_price": "1"})
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_edit_form_can_move_a_stack_out_of_its_location(client, session):
    from src.locations import find_or_create_location_by_name

    card = await add_card(session)
    box_id = await find_or_create_location_by_name(session, "Shoebox")
    await session.commit()
    stack = await own(session, card, location=box_id)
    resp = await client.post(f"/collection/stack/{stack.id}/edit",
                             data={"location_moved": "true"})
    assert resp.status_code == 200
    assert (await _fresh(session, stack)).location is None
