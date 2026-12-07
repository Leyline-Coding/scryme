"""Card detail route tests: page render, owned/printings, 404s, and lazy rulings."""

import uuid

import pytest
from src.models import Card
from src.scryfall.mapping import card_to_columns


async def _seed(session):
    oracle = str(uuid.uuid4())
    card_0 = Card(**card_to_columns(
           {"id": str(uuid.uuid4()), "oracle_id": oracle,
            "name": "Some really complex mana abailities",
            "oracle_text": "{T}: Add {R} as well as {T}: Add {R} or {B} and "+
            "also {T}: Add {G}, {R}, or {B} but also {W}: do something.",
            "mana_cost": "{2}{B}{B}{R}{R}{G}{G}",
            "scryfall_uri": "https://scryfall.test/complex", "artist": "Bob"}))
    session.add(card_0)
    card_1 = Card(**card_to_columns(
           {"id": str(uuid.uuid4()), "oracle_id": oracle,
            "name": "Some other really complex mana abailities",
            "mana_cost": "{G/U}{W}",
            "oracle_text": "{T}: Add two mana of any color.",
            "scryfall_uri": "https://scryfall.test/complex", "artist": "Bob"}))
    session.add(card_1)
    card_2 = Card(**card_to_columns(
           {"id": str(uuid.uuid4()), "oracle_id": oracle,
            "name": "Some other really really complex mana abailities",
            "mana_cost": "{X}{W}{W}",
            "oracle_text": "{T}: Add {G}{W}.",
            "scryfall_uri": "https://scryfall.test/complex", "artist": "Bob"}))
    session.add(card_2)
    card_3 = Card(**card_to_columns(
           {"id": str(uuid.uuid4()), "oracle_id": oracle,
            "name": "Some other really really really complex mana abailities",
            "oracle_text": "{T}: Add {R}{R} or {G}{G} or {C}{G}.",
            "scryfall_uri": "https://scryfall.test/complex", "artist": "Bob"}))
    session.add(card_3)
    card_4 = Card(**card_to_columns(
               {"id": str(uuid.uuid4()), "oracle_id": oracle, "name": "Seaside Citadel",
                "oracle_text": "{T}: Add {G}, {W}, or {U}.",
                "scryfall_uri": "https://scryfall.test/complex", "artist": "Bob"}))
    session.add(card_4)
    await session.commit()
    return [card_0,card_1,card_2,card_3,card_4]


@pytest.mark.asyncio
async def test_footer_shows_version(client, session):
    cards = await _seed(session)

    assert cards[0].parse_mana_sources() == [{'R': 1}, {'B': 1}, {'G': 1}]
    assert cards[1].parse_mana_sources() == [{'M':2}]
    assert cards[2].parse_mana_sources() == [{'G':1, 'W':1}]
    assert cards[3].parse_mana_sources() == [{'R': 2}, {'G': 2}, {'C': 1, 'G': 1}]
    assert cards[4].parse_mana_sources() == [{'G': 1}, {'W': 1}, {'U': 1}]

    assert cards[0].parse_mana_cost() == {'C': 2, 'B': 2, 'R': 2, 'G': 2}
    assert cards[1].parse_mana_cost() == {'G': 1, 'U': 1, 'W': 1}
    assert cards[2].parse_mana_cost() == {'W': 2}
