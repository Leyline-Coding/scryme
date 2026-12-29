"""A box, binder or deck can wear an icon of its own (#462)."""

import pytest
from src.binder_service import create_binder
from src.box_service import create_box
from src.decks import create_deck
from src.location_icons import DEFAULTS, ICONS, icon_class, normalize, picker_groups
from src.locations import find_or_create_grouped_locations
from src.models import Binder, Box, Deck

from tests.newcode_helpers import add_card


def test_registry_only_resolves_known_keys():
    assert icon_class("box") == DEFAULTS["box"] == "fa-solid fa-box"
    assert icon_class("deck", "fa:dragon") == "fa-solid fa-dragon"
    assert icon_class("deck", "ms:guild-izzet") == "ms ms-guild-izzet"
    assert icon_class("binder", "ms:u") == "ms ms-u ms-cost"
    # Anything that is not a key falls back to the kind's default, never into the markup.
    assert icon_class("binder", '"><script>') == DEFAULTS["binder"]
    assert normalize("fa:dragon") == "fa:dragon"
    assert normalize("fa-solid fa-dragon") is None and normalize("") is None
    keys = [key for _, icons in picker_groups() for key, _, _ in icons]
    assert sorted(keys) == sorted(ICONS) and len(keys) == len(set(keys))


@pytest.mark.asyncio
async def test_picker_lists_every_icon_and_marks_the_current_one(client, session):
    box = await create_box(session, "Bulk")
    box.icon = "fa:gem"
    await session.commit()

    body = (await client.get(f"/locations/box/{box.id}/icon")).text
    assert f'hx-post="/locations/box/{box.id}/icon"' in body
    assert body.count('name="icon"') == len(ICONS) + 1            # every icon, plus "default"
    assert 'value="fa:gem" title="Gem" aria-label="Gem"\n              aria-current="true"' in body
    assert (await client.get("/locations/box/999999/icon")).status_code == 404
    assert (await client.get("/locations/shelf/1/icon")).status_code == 404


@pytest.mark.asyncio
async def test_setting_and_clearing_an_icon_for_each_kind(client, session):
    await add_card(session, "Sol Ring")
    box = await create_box(session, "Bulk")
    binder = await create_binder(session, "Trades")
    deck = await create_deck(session, "Artifacts", "1 Sol Ring")
    box_id = box.id
    places = [("box", Box, box_id), ("binder", Binder, binder.id), ("deck", Deck, deck.id)]

    for kind, model, place_id in places:
        resp = await client.post(f"/locations/{kind}/{place_id}/icon", data={"icon": "ms:r"})
        assert resp.status_code == 204 and resp.headers["HX-Refresh"] == "true"
        session.expire_all()
        place = await session.get(model, place_id)
        assert place.icon == "ms:r" and place.icon_class == "ms ms-r ms-cost"

    # An unknown key is not stored: the place goes back to its default.
    await client.post(f"/locations/box/{box_id}/icon", data={"icon": "fa-solid fa-bomb"})
    session.expire_all()
    cleared = await session.get(Box, box_id)
    assert cleared.icon is None and cleared.icon_class == "fa-solid fa-box"


@pytest.mark.asyncio
async def test_the_icon_shows_wherever_the_place_is_listed(client, session):
    await add_card(session, "Sol Ring")
    box = await create_box(session, "Bulk")
    binder = await create_binder(session, "Trades")
    deck = await create_deck(session, "Artifacts", "1 Sol Ring")
    box.icon, binder.icon, deck.icon = "fa:gem", "fa:crown", "fa:dragon"
    binder_id, deck_id = binder.id, deck.id
    await session.commit()

    grouped = await find_or_create_grouped_locations(session)
    assert {loc.icon_class for locs in grouped.values() for loc in locs} == {
        "fa-solid fa-gem", "fa-solid fa-crown", "fa-solid fa-dragon"}

    locations = (await client.get("/collection/locations")).text
    for classes in ("fa-solid fa-gem", "fa-solid fa-crown", "fa-solid fa-dragon"):
        assert f'<i class="{classes}"></i>' in locations
    assert '<i class="fa-solid fa-crown"></i>' in (await client.get("/collection/binders")).text
    assert '<i class="fa-solid fa-dragon"></i>' in (await client.get("/collection/decks")).text
    # The header icon doubles as the icon-picker trigger and the h1's gap-2 provides
    # the spacing, so the old mr-2/mr-1 suffixes are gone; what must survive is the
    # custom glyph itself reaching the page.
    assert 'fa-solid fa-crown' in (await client.get(f"/binders/view/{binder_id}")).text
    assert 'fa-solid fa-dragon' in (await client.get(f"/decks/{deck_id}")).text
