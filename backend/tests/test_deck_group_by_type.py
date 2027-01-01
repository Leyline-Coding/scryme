"""Grouping the mainboard by card type — the group_by_type bucketing and the grouped boards.

The boards partial renders the grouped variants alongside the plain ones (the "Group: Off/Type"
control toggles them client-side), so every render carries both. These tests pin the canonical
bucket order, the Other bucket for unmatched lines, that grouping runs after sorting, and the
group headers' quantity totals.
"""

import re
import uuid

import pytest
from src.decks import CardRow, create_deck, group_by_type
from src.models import Card
from src.stats import _TYPES

from tests.newcode_helpers import add_card


def _row(name, type_line=None, quantity=1):
    """A CardRow the way deck_coverage builds them; no card at all for unmatched lines."""
    card = Card(scryfall_id=uuid.uuid4(), name=name, type_line=type_line) if type_line else None
    return CardRow(name=name, scryfall_card=card, board="main", quantity=quantity,
                   stack_coverage=None, matched=card is not None)


def test_group_by_type_empty():
    assert group_by_type([]) == []


def test_group_by_type_orders_buckets_canonically():
    """Buckets follow src.stats._TYPES regardless of the order the rows arrive in."""
    rows = [_row(name, type_line) for name, type_line in [
        ("a", "Artifact"), ("b", "Basic Land — Mountain"), ("c", "Creature — Bear"),
        ("d", "Instant"), ("e", "Sorcery"), ("f", "Enchantment — Aura"),
        ("g", "Legendary Planeswalker — Nicol Bolas"), ("h", "Battle"),
    ]]
    assert [label for label, _ in group_by_type(rows)] == _TYPES


def test_group_by_type_unmatched_rows_land_in_other_last():
    """A deck line that resolved to no card at all still gets a bucket — last."""
    rows = [_row("Mystery Card"), _row("Forest", "Basic Land — Forest"),
            _row("Bear", "Creature — Bear")]
    groups = group_by_type(rows)
    assert [label for label, _ in groups] == ["Creature", "Land", "Other"]
    assert [r.name for r in groups[-1][1]] == ["Mystery Card"]


def test_group_by_type_keeps_row_order_within_a_bucket():
    """Callers sort the board first and group second — grouping must not reorder inside a bucket."""
    rows = [_row("First", "Creature — A"), _row("Second", "Creature — B"), _row("Third", "Land")]
    groups = group_by_type(rows)
    assert [r.name for r in groups[0][1]] == ["First", "Second"]
    assert groups[1][0] == "Land"


async def _seed_group_deck(session):
    """One deck line per type bucket plus an unmatched line; returns the deck.

    The two creatures differ in quantity (3 vs 5) so a quantity sort has a visible effect
    inside the Creature group, unlike the name sort.
    """
    for name, type_line in [
        ("Grizzly Bears", "Creature — Bear Druid"),
        ("Runeclaw Bear", "Creature — Bear"),
        ("Nicol Bolas", "Legendary Planeswalker — Nicol Bolas"),
        ("Lightning Bolt", "Instant"),
        ("Sol Ring", "Artifact"),
        ("Forest", "Basic Land — Forest"),
    ]:
        await add_card(session, name, type_line=type_line)
    return await create_deck(
        session, "Grouped",
        "3 Grizzly Bears\n5 Runeclaw Bear\n1 Nicol Bolas\n2 Lightning Bolt\n"
        "1 Sol Ring\n4 Forest\n1 Mystery Card",
    )


@pytest.mark.asyncio
async def test_deck_page_offers_the_group_control(client, session):
    deck = await _seed_group_deck(session)
    page = (await client.get(f"/decks/{deck.id}")).text
    assert "Group:" in page                       # the Off/Type toggle
    assert "setGroupBy('type')" in page
    assert "scryme_deck_group" in page            # persisted like the other board prefs


@pytest.mark.asyncio
async def test_grouped_mainboard_renders_ordered_type_sections(client, session):
    deck = await _seed_group_deck(session)
    body = (await client.get(f"/decks/{deck.id}", headers={"HX-Request": "true"})).text
    labels = re.findall(r"<h3[^>]*>([^<]+)</h3>", body)
    # The four render variants (list/grid x distinct/combined) each carry the same groups.
    assert labels
    assert len(labels) % 4 == 0
    assert labels[: len(labels) // 4] == ["Creature", "Planeswalker", "Instant", "Artifact",
                                          "Land", "Other"]
    # The Land header totals the board's lands (4 Forests).
    assert re.search(r"<h3[^>]*>Land</h3>\s*<span[^>]*>\(4\)</span>", body)


@pytest.mark.asyncio
async def test_grouped_board_respects_the_chosen_sort(client, session):
    """Each group keeps the board's sort order within itself."""
    deck = await _seed_group_deck(session)

    async def creature_block(query):
        body = (await client.get(f"/decks/{deck.id}{query}",
                                 headers={"HX-Request": "true"})).text
        start = body.index(">Creature</h3>")
        return body[start:body.index("<h3", start + 1)]

    by_name = await creature_block("")
    assert by_name.index("Grizzly Bears") < by_name.index("Runeclaw Bear")

    by_qty = await creature_block("?sort_by=quantity&sort_dir=desc")
    assert by_qty.index("Runeclaw Bear") < by_qty.index("Grizzly Bears")


@pytest.mark.asyncio
async def test_empty_deck_renders_without_group_sections(client, session):
    deck = await create_deck(session, "Empty", "")
    body = (await client.get(f"/decks/{deck.id}", headers={"HX-Request": "true"})).text
    assert "<h3" not in body
