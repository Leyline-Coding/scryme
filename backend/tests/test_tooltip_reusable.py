"""The generic hover tooltip (reusables/tooltip.html), rendered through the deck-value tooltip.

On md and up the tooltip is the small hover card beside its trigger; on a phone the same
tooltip becomes a centred near-fullscreen panel over a dimmed backdrop — the treatment
select_field and modal give their dialogs — while the content keeps its look.
"""

import uuid

import pytest
from src.decks import create_deck
from src.models import Card
from src.scryfall.mapping import card_to_columns


@pytest.mark.asyncio
async def test_tooltip_is_a_desktop_card_and_a_mobile_fullscreen_panel(client, session):
    oracle = str(uuid.uuid4())
    raw = {"id": str(uuid.uuid4()), "oracle_id": oracle, "name": "Bolt", "set": "tst",
           "collector_number": "1", "type_line": "Instant", "cmc": 1, "prices": {"usd": "1.00"}}
    session.add(Card(**card_to_columns(raw)))
    await session.flush()
    deck = await create_deck(session, "D", "4 Bolt (tst) 1")

    body = (await client.get(f"/decks/{deck.id}")).text

    # The look of the content is the same wherever it is shown.
    assert ("rounded-lg bg-surface-2 ring-1 ring-edge px-3 py-2 text-left text-xs "
            "font-normal text-fg shadow-xl") in body
    # md and up: the small hover card hanging off the trigger's right edge, as always.
    assert "md:absolute md:top-full md:mt-2" in body
    assert "md:left-auto md:right-0 md:w-72" in body
    # A phone: a centred near-fullscreen panel under a dimmed backdrop that fades in with it.
    assert "fixed left-4 right-4 top-1/2 -translate-y-1/2 max-h-[80vh]" in body
    assert "fixed inset-0 z-40 bg-black/50" in body
