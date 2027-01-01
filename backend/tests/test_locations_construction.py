"""The locations tab's deck rows: the deck page's own coverage figures.

/collection/locations and /decks/{id} must agree to the card on what a deck owns and has
constructed. ``deck_summaries`` batches every deck on the locations page through the same
allocation, combining and missing-count helpers ``deck_coverage`` runs for a single deck, so the
two pages share one computation; the row renders through ``reusables/deck_coverage.html`` — the
same stat and tooltip the deck page shows. These tests pin that agreement, the owned-vs-
constructed headline branches, and the to-complete cost riding in the deck-value tooltip.
"""

import pytest
from src.decks import create_deck, deck_coverage, deck_summaries
from src.models import CollectionCard, Location

from tests.newcode_helpers import add_card, own


async def _deck(session, name, decklist):
    """A deck plus the location row its cards get filed into."""
    deck = await create_deck(session, name, decklist)
    loc = Location(type="deck", foreign_id=deck.id)
    session.add(loc)
    await session.commit()
    return deck, loc


async def _file(session, card, loc, quantity=1, **kw):
    session.add(CollectionCard(scryfall_id=card.scryfall_id, quantity=quantity,
                               location=loc.id, **kw))
    await session.commit()


@pytest.mark.asyncio
async def test_summaries_agree_with_deck_coverage_to_the_card(session):
    """The batched locations-page figures equal the deck page's, field for field."""
    bolt = await add_card(session, "Lightning Bolt")
    forest = await add_card(session, "Forest")
    deck, loc = await _deck(session, "Burn", "4 Lightning Bolt\n20 Forest")
    await _file(session, bolt, loc, 2)      # 2 filed in the deck's location
    await own(session, bolt, 1)             # 1 more Bolt owned outside any deck
    await own(session, forest, 3)           # 3 Forests owned outside any deck

    s = (await deck_summaries(session, [deck]))[deck.id]
    cov = await deck_coverage(session, deck)

    # Stack coverage: 2 filed + 1 owned Bolt + 3 owned Forest = 6 of 24 owned; 2 of 24 filed.
    assert s.total_owned == cov.total_owned == 6
    assert s.total_in_deck == cov.total_in_deck == 2
    assert s.total_needed == cov.total_needed == 24
    assert s.pct_own == cov.pct_own == 25
    assert s.pct_in_deck == cov.pct_in_deck == 8
    # Missing math agrees too — oracle ownership counts the filed copies: Bolt 1 + Forest 17,
    # at the $2.00 printing price each.
    assert s.missing_count == cov.missing_count == 18
    assert s.unique_missing == cov.unique_missing == 2
    assert s.unmatched == cov.unmatched == 0
    assert s.missing_cost == pytest.approx(cov.missing_cost)
    assert cov.missing_cost == pytest.approx(36.0)


@pytest.mark.asyncio
async def test_a_foil_filed_in_the_deck_does_not_count_as_constructed(session):
    """Stack coverage matches printing + finish + language, so a foil copy filed against a normal
    line is not construction. Oracle ownership still counts it (the two metrics may disagree at
    the edges — both pages show the same thing either way)."""
    bolt = await add_card(session, "Lightning Bolt")
    deck, loc = await _deck(session, "Mono Red", "4 Lightning Bolt")
    await _file(session, bolt, loc, 4, finish="foil")

    s = (await deck_summaries(session, [deck]))[deck.id]
    assert s.total_in_deck == 0        # nothing matches the line's stack key
    assert s.missing_count == 0        # ...yet the oracle is fully owned


@pytest.mark.asyncio
async def test_locations_page_shows_the_deck_pages_stat_and_tooltip(client, session):
    bolt = await add_card(session, "Lightning Bolt")
    forest = await add_card(session, "Forest")
    deck, loc = await _deck(session, "Burn", "4 Lightning Bolt\n20 Forest")
    await _file(session, bolt, loc, 2)
    await own(session, forest, 3)

    body = (await client.get("/collection/locations")).text
    # 2 of 24 filed → the constructed headline, the same branch /decks/{id} takes.
    assert "8% constructed" in body
    # The tooltip carries BOTH figures plus the missing detail: 2 filed Bolts + 3 Forests owned.
    assert "Deck coverage" in body
    assert "5 of 24 · 21%" in body      # Owned
    assert "2 of 24 · 8%" in body       # In deck
    assert "19 missing" in body and "(2 distinct)" in body
    # The old per-board construction markup is gone — the two pages report one set of figures.
    assert "Construction —" not in body


@pytest.mark.asyncio
async def test_an_unfiled_deck_leads_with_ownership(client, session):
    """Nothing filed in the deck's location yet: the stat leads with ownership, on both pages."""
    bolt = await add_card(session, "Lightning Bolt")
    await _deck(session, "Planned", "4 Lightning Bolt")
    await own(session, bolt, 1)

    body = (await client.get("/collection/locations")).text
    assert "25% owned" in body
    assert "1 of 4 · 25%" in body       # the Owned figure in the tooltip
    assert "3 missing" in body


@pytest.mark.asyncio
async def test_missing_cost_rides_the_deck_value_tooltip(client, session):
    """The cost to buy what the deck lacks quotes the deck's printings and sits with the deck
    value it completes — not inside the minimum-construction-cost block."""
    bolt = await add_card(session, "Lightning Bolt")   # $2.00
    await _deck(session, "Mono Red", "4 Lightning Bolt")
    await own(session, bolt, 1)                        # 3 missing × $2.00 = $6.00

    body = (await client.get("/collection/locations")).text
    assert "To complete the deck" in body
    assert "≈ $6.00" in body
