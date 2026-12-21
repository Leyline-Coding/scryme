"""Coverage tests for src/routes/collection.py: add/adjust/edit/remove/locate/grade/bulk/boxes."""

import uuid

import pytest
from sqlalchemy import select
from src.models import Card, CollectionCard
from src.scryfall.mapping import card_to_columns


async def _card(session, *, oracle=None, name="Sol Ring", n=1):
    raw = {"id": str(uuid.uuid4()), "oracle_id": str(oracle or uuid.uuid4()), "name": name,
           "set": "tst", "collector_number": str(n), "rarity": "rare",
           "prices": {"usd": "1.00"}, "color_identity": ["R"]}
    c = Card(**card_to_columns(raw))
    session.add(c)
    await session.commit()
    return c


async def _own(session, card, quantity=2, **kw):
    stack = CollectionCard(scryfall_id=card.scryfall_id, quantity=quantity, **kw)
    session.add(stack)
    await session.commit()
    await session.refresh(stack)
    return stack


# --- add ----------------------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_add_route(client, session):
    c = await _card(session)
    resp = await client.post("/collection/add",
                             data={"scryfall_id": str(c.scryfall_id), "quantity": 3,
                                   "finish": "foil", "condition": "NM", "language": "en",
                                   "location": 1})
    assert resp.status_code == 200
    assert "3 total" in resp.text


# --- adjust -------------------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_adjust_route_and_404(client, session):
    c = await _card(session)
    s = await _own(session, c, 2)
    ok = await client.post(f"/collection/stack/{s.id}/adjust", data={"delta": 1})
    assert ok.status_code == 200 and "3 total" in ok.text
    missing = await client.post("/collection/stack/999999/adjust", data={"delta": 1})
    assert missing.status_code == 404


# --- delete stack -------------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_remove_stack_route_and_404(client, session):
    c = await _card(session)
    s = await _own(session, c, 2)
    ok = await client.post(f"/collection/stack/{s.id}/delete")
    assert ok.status_code == 200
    missing = await client.post("/collection/stack/999999/delete")
    assert missing.status_code == 404


# --- edit stack ---------------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_edit_stack_bad_quantity_falls_back(client, session):
    c = await _card(session)
    s = await _own(session, c, 2)
    resp = await client.post(f"/collection/stack/{s.id}/edit",
                             data={"card_id": str(c.scryfall_id), "quantity": "notanint",
                                   "finish": "foil"})
    assert resp.status_code == 200
    await session.refresh(s)
    assert s.quantity == 2 and s.finish == "foil"


@pytest.mark.asyncio
async def test_edit_stack_printing_change_redirects(client, session):
    oracle = uuid.uuid4()
    p1 = await _card(session, oracle=oracle, n=1)
    p2 = await _card(session, oracle=oracle, n=2)
    s = await _own(session, p1, 1)
    resp = await client.post(f"/collection/stack/{s.id}/edit",
                             data={"card_id": str(p1.scryfall_id),
                                   "printing": str(p2.scryfall_id)},
                             follow_redirects=False)
    assert "Other Owned Cards Named" in resp.text


# --- remove modal -------------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_remove_modal_with_oracle(client, session):
    oracle = uuid.uuid4()
    p1 = await _card(session, oracle=oracle, n=1)
    await _own(session, p1, 2)
    resp = await client.get(f"/card/{p1.scryfall_id}/remove-modal")

    assert resp.status_code == 200 and "Bulk Card Collection Edit" in resp.text


@pytest.mark.asyncio
async def test_remove_modal_no_oracle(client, session):
    # A card with no oracle_id takes the non-oracle branch.
    raw = {"id": str(uuid.uuid4()), "name": "Token", "set": "tst", "collector_number": "9",
           "rarity": "common"}
    cols = card_to_columns(raw)
    cols["oracle_id"] = None
    c = Card(**cols)
    session.add(c)
    await session.commit()
    await _own(session, c, 1)
    resp = await client.get(f"/card/{c.scryfall_id}/remove-modal")
    assert resp.status_code == 200


@pytest.mark.asyncio
async def test_remove_modal_404(client):
    resp = await client.get(f"/card/{uuid.uuid4()}/remove-modal")
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_remove_route(client, session):
    c = await _card(session)
    s = await _own(session, c, 4)
    resp = await client.post("/collection/remove",
                             data={"card_id": str(c.scryfall_id), "stack_id": str(s.id),
                                   "count": "4"})
    assert resp.status_code == 200
    from sqlalchemy import func
    remaining = await session.scalar(
        select(func.count()).select_from(CollectionCard).where(CollectionCard.id == s.id))
    assert remaining == 0


# --- grade --------------------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_grade_stack_with_photo_and_bad_override(client, session):
    c = await _card(session)
    s = await _own(session, c, 1)
    resp = await client.post(f"/collection/stack/{s.id}/grade",
                             data={"company": "PSA", "grade": "10", "cert": "1",
                                   "value_override": "notafloat"},
                             files={"photo": ("slab.png", b"\x89PNG\r\n\x1a\n", "image/png")})
    assert resp.status_code == 200
    await session.refresh(s)
    assert s.grade_company == "PSA" and s.grade_photo
    assert s.value_override is None  # bad float -> None


@pytest.mark.asyncio
async def test_grade_stack_404(client):
    resp = await client.post("/collection/stack/999999/grade", data={"company": "PSA"})
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_grade_clear_route_and_404(client, session):
    c = await _card(session)
    s = await _own(session, c, 1)
    await client.post(f"/collection/stack/{s.id}/grade",
                      data={"company": "PSA", "grade": "10", "cert": "", "value_override": ""})
    ok = await client.post(f"/collection/stack/{s.id}/grade/clear")
    assert ok.status_code == 200
    await session.refresh(s)
    assert s.grade_company is None
    missing = await client.post("/collection/stack/999999/grade/clear")
    assert missing.status_code == 404


@pytest.mark.asyncio
async def test_grade_photo_served(client, session):
    c = await _card(session)
    s = await _own(session, c, 1)
    await client.post(f"/collection/stack/{s.id}/grade",
                      data={"company": "PSA", "grade": "10", "cert": "", "value_override": ""},
                      files={"photo": ("slab.png", b"\x89PNG\r\n\x1a\n", "image/png")})
    await session.refresh(s)
    resp = await client.get(f"/grades/{s.grade_photo}")
    assert resp.status_code == 200


@pytest.mark.asyncio
async def test_grade_photo_not_found(client):
    resp = await client.get("/grades/nonexistent.png")
    assert resp.status_code == 404


# --- bulk ---------------------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_bulk_tag(client, session):
    c = await _card(session)
    await _own(session, c, 1)
    resp = await client.post("/collection/bulk",
                             data={"bulk_action": "tag", "scryfall_ids": [str(c.scryfall_id)],
                                   "tag": "trade", "q": "x"}, follow_redirects=False)
    assert resp.status_code == 303


@pytest.mark.asyncio
async def test_bulk_add(client, session):
    c = await _card(session)
    resp = await client.post("/collection/bulk",
                             data={"bulk_action": "add", "scryfall_ids": [str(c.scryfall_id)]},
                             follow_redirects=False)
    assert resp.status_code == 303
    assert await session.scalar(
        select(CollectionCard.id).where(CollectionCard.scryfall_id == c.scryfall_id))


@pytest.mark.asyncio
async def test_bulk_add_and_wishlist_use_the_bars_copy_counter(client, session):
    """The bar's buttons read "+N to collection" / "+N Wishlist"; N was sent and ignored (#441)."""
    from src.models import WishlistItem
    c = await _card(session)
    for action in ("add", "wishlist"):
        resp = await client.post(
            "/collection/bulk", follow_redirects=False,
            data={"bulk_action": action, "scryfall_ids": [str(c.scryfall_id)], "quantity": "3"})
        assert resp.status_code == 303
    assert await session.scalar(
        select(CollectionCard.quantity).where(CollectionCard.scryfall_id == c.scryfall_id)) == 3
    assert await session.scalar(
        select(WishlistItem.quantity).where(WishlistItem.scryfall_id == c.scryfall_id)) == 3

    # Out-of-range counts are clamped to what the counter itself allows (1–99).
    await client.post("/collection/bulk", follow_redirects=False,
                      data={"bulk_action": "add", "scryfall_ids": [str(c.scryfall_id)],
                            "quantity": "5000"})
    assert await session.scalar(
        select(CollectionCard.quantity).where(CollectionCard.scryfall_id == c.scryfall_id)
        .execution_options(populate_existing=True)) == 102


@pytest.mark.asyncio
async def test_bulk_no_ids(client):
    resp = await client.post("/collection/bulk", data={"bulk_action": "add"},
                             follow_redirects=False)
    assert resp.status_code == 303


# --- read-only guards ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_read_only_blocks(client, session, monkeypatch):
    from src.config import get_settings
    monkeypatch.setattr(get_settings(), "read_only", True)
    c = await _card(session)
    for url, data in [
        ("/collection/add", {"scryfall_id": str(c.scryfall_id)}),
        ("/collection/stack/1/adjust", {"delta": 1}),
        ("/collection/stack/1/delete", {}),
        ("/collection/stack/1/edit", {"card_id": str(c.scryfall_id)}),
        ("/collection/remove", {"card_id": str(c.scryfall_id)}),
        ("/collection/stack/1/grade", {"company": "PSA"}),
        ("/collection/stack/1/grade/clear", {}),
        ("/collection/bulk", {"bulk_action": "add"}),
    ]:
        resp = await client.post(url, data=data)
        assert resp.status_code == 403, url
