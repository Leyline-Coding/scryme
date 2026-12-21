"""Restoring a deck to a saved version, deconstructing it, and its mana-source statistics."""

import pytest
from sqlalchemy import select
from src.deck_versions import save_version
from src.decks import (
    add_card_to_deck,
    checkout_deck_version,
    create_deck,
    deck_stats,
    deconstruct_deck,
)
from src.models import Deck, DeckVersion

from tests.newcode_helpers import add_card, own


async def _reload(session, deck_id) -> Deck:
    """The deck and its cards as the database has them now."""
    deck = await session.get(Deck, deck_id)
    await session.refresh(deck)
    await session.refresh(deck, ["cards"])
    for card in deck.cards:
        await session.refresh(card)
    return deck


@pytest.mark.asyncio
async def test_deck_stats_counts_costs_and_mana_sources(session):
    await add_card(session, "Llanowar Elves", type_line="Creature — Elf Druid", cmc=1,
                   mana_cost="{G}", color_identity=["G"], oracle_text="{T}: Add {G}.")
    await add_card(session, "Colossal Dreadmaw", collector_number="2",
                   type_line="Creature — Dinosaur", cmc=9, mana_cost="{7}{G}{G}",
                   color_identity=["G"])
    await add_card(session, "Command Tower", collector_number="3", type_line="Land", cmc=0,
                   mana_cost="", oracle_text="{T}: Add one mana of any color.")
    await add_card(session, "Karplusan Forest", collector_number="4", type_line="Land", cmc=0,
                   mana_cost="", oracle_text="{T}: Add {R} or {G}.")
    deck = await create_deck(
        session, "Stompy",
        "4 Llanowar Elves\n1 Colossal Dreadmaw\n2 Command Tower\n1 Karplusan Forest")
    deck = await _reload(session, deck.id)

    stats = await deck_stats(session, deck)

    assert stats.mana_cost_distribution == {"G": 4 + 2, "C": 7}
    # Elves 4xG, towers 2 of any colour, Karplusan 1 of R or G.
    assert stats.mana_sources_distribution["G"] == 4 + 2 + 1
    assert stats.mana_sources_distribution["R"] == 2 + 1
    assert stats.mana_sources_distribution["W"] == 2
    assert stats.mana_sources_distribution_comb == {"G": 4, "M": 2 + 1}
    assert any(bar.label.endswith("+") for bar in stats.mana_curve)   # the 9-drop bucket


@pytest.mark.asyncio
async def test_deconstructing_a_deck_unfiles_its_cards(session):
    from src.locations import find_or_create_location_by_name

    ring = await add_card(session, "Sol Ring")
    box_id = await find_or_create_location_by_name(session, "Deck box")
    await session.commit()
    stack = await own(session, ring, 1, location=box_id)
    deck = await create_deck(session, "Artifacts", "1 Sol Ring\n1 Card Nobody Printed")
    deck = await _reload(session, deck.id)

    assert await deconstruct_deck(session, deck) is True

    await session.refresh(stack)
    assert stack.location is None


@pytest.mark.asyncio
async def test_checking_out_a_version_puts_the_old_list_back(session):
    ring = await add_card(session, "Sol Ring")
    signet = await add_card(session, "Arcane Signet", collector_number="2")
    await add_card(session, "Naturalize", collector_number="3", type_line="Instant")
    await own(session, ring, 1)
    deck = await create_deck(session, "Rocks", "1 Sol Ring\nSB: 2 Naturalize")
    deck = await _reload(session, deck.id)
    for c in deck.cards:
        if c.name == "Sol Ring":
            c.finish, c.proxy = "foil", True
    await session.commit()
    version = await save_version(session, deck, "before")

    await add_card_to_deck(session, deck.id, signet)
    deck = await _reload(session, deck.id)
    assert {c.name for c in deck.cards} == {"Sol Ring", "Naturalize", "Arcane Signet"}

    assert await checkout_deck_version(session, deck, version) is True

    deck = await _reload(session, deck.id)
    got = {c.name: c for c in deck.cards}
    assert set(got) == {"Sol Ring", "Naturalize"}
    assert (got["Sol Ring"].quantity, got["Sol Ring"].board) == (1, "main")
    assert (got["Sol Ring"].finish, got["Sol Ring"].proxy) == ("foil", True)
    assert str(got["Sol Ring"].scryfall_id) == str(ring.scryfall_id)
    assert (got["Naturalize"].quantity, got["Naturalize"].board) == (2, "side")


@pytest.mark.asyncio
async def test_restore_route_redirects_back_to_the_deck(client, session):
    await add_card(session, "Sol Ring")
    signet = await add_card(session, "Arcane Signet", collector_number="2")
    deck = await create_deck(session, "Rocks", "1 Sol Ring")
    deck = await _reload(session, deck.id)
    version = await save_version(session, deck, "v1")
    await add_card_to_deck(session, deck.id, signet)
    deck_id, version_id = deck.id, version.id

    resp = await client.post(f"/decks/{deck_id}/versions/{version_id}/restore")

    assert resp.status_code == 303
    assert resp.headers["location"] == f"/decks/{deck_id}"
    deck = await _reload(session, deck_id)
    assert [c.name for c in deck.cards] == ["Sol Ring"]


@pytest.mark.asyncio
async def test_restore_route_404s_for_a_missing_deck_or_foreign_version(client, session):
    await add_card(session, "Sol Ring")
    one = await create_deck(session, "One", "1 Sol Ring")
    two = await create_deck(session, "Two", "1 Sol Ring")
    one = await _reload(session, one.id)
    version = await save_version(session, one, "v1")
    one_id, two_id, version_id = one.id, two.id, version.id

    assert (await client.post(f"/decks/999999/versions/{version_id}/restore")).status_code == 404
    assert (await client.post(f"/decks/{two_id}/versions/{version_id}/restore")).status_code == 404
    assert (await client.post(f"/decks/{one_id}/versions/999999/restore")).status_code == 404
    assert len((await session.scalars(select(DeckVersion))).all()) == 1


@pytest.mark.asyncio
async def test_deck_board_partial_for_htmx(client, session):
    await add_card(session, "Sol Ring")
    deck = await create_deck(session, "Rocks", "1 Sol Ring")
    resp = await client.get(f"/decks/{deck.id}", headers={"HX-Request": "true"})
    assert resp.status_code == 200
    assert "<html" not in resp.text.lower()
    assert "Sol Ring" in resp.text
