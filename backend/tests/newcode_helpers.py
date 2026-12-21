"""Shared builders for the tests covering code added since 0.29.0."""

import uuid

from src.models import Card, CollectionCard
from src.scryfall.mapping import card_to_columns


def raw_card(name="Sol Ring", **over):
    raw = {"id": str(uuid.uuid4()), "oracle_id": str(uuid.uuid4()), "name": name, "set": "tst",
           "collector_number": "1", "rarity": "rare", "cmc": 1, "mana_cost": "{1}",
           "type_line": "Artifact", "oracle_text": "", "colors": [], "color_identity": [],
           "layout": "normal", "released_at": "2020-01-01", "prices": {"usd": "2.00"},
           "legalities": {"commander": "legal"}}
    raw.update(over)
    return raw


async def add_card(session, name="Sol Ring", **over):
    card = Card(**card_to_columns(raw_card(name, **over)))
    session.add(card)
    await session.commit()
    return card


async def own(session, card, quantity=1, **kw):
    stack = CollectionCard(scryfall_id=card.scryfall_id, quantity=quantity, **kw)
    session.add(stack)
    await session.commit()
    await session.refresh(stack)
    return stack
