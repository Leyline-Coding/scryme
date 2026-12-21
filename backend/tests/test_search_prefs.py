"""Universal search filter (#143) + card-image hover endpoint."""

import uuid

import pytest
from src.models import Card, CollectionCard
from src.routes.search import _apply_universal
from src.scryfall.mapping import card_to_columns


def test_apply_universal():
    assert _apply_universal("c:r", "-is:ub") == "(-is:ub) (c:r)"
    assert _apply_universal("", "-is:ub") == "-is:ub"
    assert _apply_universal("c:r", "") == "c:r"
    assert _apply_universal("  ", "  ") == ""


async def _own(session, name, type_line, *, raw_extra=None):
    raw = {"id": str(uuid.uuid4()), "oracle_id": str(uuid.uuid4()), "name": name,
           "set": "tst", "collector_number": str(abs(hash(name)) % 9999), "type_line": type_line}
    if raw_extra:
        raw.update(raw_extra)
    c = Card(**card_to_columns(raw))
    session.add(c)
    await session.flush()
    session.add(CollectionCard(scryfall_id=c.scryfall_id, quantity=1))
    await session.commit()
    return c


@pytest.mark.asyncio
async def test_universal_filter_applied(client, session):
    await _own(session, "Counterspell", "Instant")
    await _own(session, "Grizzly Bears", "Creature — Bear")

    # Cookie ANDs `t:instant` into an empty query → only the instant.
    resp = await client.get("/search", headers={"Cookie": "scryme_search_filter=t:instant"})
    assert resp.status_code == 200
    assert "Counterspell" in resp.text and "Grizzly Bears" not in resp.text
    assert "Always applied" in resp.text


@pytest.mark.asyncio
async def test_bad_universal_filter_falls_back(client, session):
    await _own(session, "Counterspell", "Instant")

    resp = await client.get("/search", headers={"Cookie": "scryme_search_filter=zzz:1"})
    # A broken universal filter is ignored (flagged), not fatal — the bare query still runs.
    assert resp.status_code == 200
    assert "Counterspell" in resp.text
    assert "invalid" in resp.text


@pytest.mark.asyncio
async def test_card_image_redirect(client, session):
    card = await _own(session, "Sol Ring", "Artifact",
                      raw_extra={"image_uris": {"normal": "https://cdn.example/sol.jpg"}})
    resp = await client.get(f"/card/{card.scryfall_id}/image", follow_redirects=False)
    assert resp.status_code == 307
    assert resp.headers["location"] == "https://cdn.example/sol.jpg"


# --- universal filter fixes (#469) ----------------------------------------------------------------

@pytest.mark.asyncio
async def test_facets_toggle_what_was_typed_not_the_universal_filter(session):
    from src.facets import compute_facets
    from src.search import SearchScope

    from tests.seed_cards import seed_cards
    await seed_cards(session)
    groups = await compute_facets(session, "(c:r) (t:instant)", SearchScope.ALL,
                                  toggle_query="t:instant")
    values = {v.token: v for g in groups for v in g.values}
    red = values["c:r"]
    # The filter narrows the counts but is not written into the link, and is not shown as ticked.
    assert (red.active, red.new_query) == (False, "t:instant c:r")
    assert all("(" not in v.new_query for v in values.values())
    instant = values["t:instant"]
    assert (instant.active, instant.new_query) == (True, "")


@pytest.mark.asyncio
async def test_facet_links_on_the_search_page_leave_the_universal_filter_out(client, session):
    from tests.seed_cards import seed_cards
    await seed_cards(session)
    await client.patch("/prefs", json={"search_filter": "c:r"})
    page = (await client.get("/search?q=t%3Ainstant&scope=all")).text
    assert "Always applied:" in page and "<code>c:r</code>" in page
    assert "%28c%3Ar%29" not in page and "(c:r)" not in page


@pytest.mark.asyncio
async def test_settings_shows_the_saved_filter_without_a_cookie(client):
    await client.patch("/prefs", json={"search_filter": "-is:ub"})
    page = (await client.get("/settings")).text
    assert 'searchFilter: "-is:ub" ??' in page

    await client.patch("/prefs", json={"search_filter": ""})   # what the Clear button sends
    assert 'searchFilter: "" ??' in (await client.get("/settings")).text
    assert "Always applied:" not in (await client.get("/search?scope=all")).text


@pytest.mark.asyncio
async def test_clear_button_saves_as_well_as_dropping_the_cookie(client):
    await client.patch("/prefs", json={"search_filter": "-is:ub"})
    page = (await client.get("/search?scope=all")).text
    assert 'onclick="clearUniversalFilter(this)"' in page and 'data-writable="1"' in page
    assert 'search_filter: ""' in page and '"PATCH"' in page
