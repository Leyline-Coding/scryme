"""Foils catalogued as their own ★-numbered printing (Warhammer 40,000 Surge Foils)."""

import uuid

import pytest
from src.decks import create_deck, parse_decklist
from src.importers.base import ImportRow
from src.importers.matching import match_rows
from src.importers.util import normalize_finish
from src.models import Card
from src.printings import star_finish_overrides
from src.scryfall.mapping import card_to_columns


def _raw(name, number, finishes, *, set_code="40k", oracle=None, promo=()):
    return {"id": str(uuid.uuid4()), "oracle_id": oracle or str(uuid.uuid4()), "name": name,
            "set": set_code, "collector_number": number, "finishes": list(finishes),
            "promo_types": list(promo), "rarity": "rare", "released_at": "2022-10-07",
            "legalities": {"commander": "legal"}, "prices": {"usd": "1.00", "usd_foil": "5.00"}}


async def _seed(session):
    """Sol Ring as 40K has it: 249 non-foil only, 249★ the Surge Foil; plus controls."""
    sol = str(uuid.uuid4())
    cards = {
        "regular": _raw("Sol Ring", "249", ["nonfoil"], oracle=sol),
        "surge": _raw("Sol Ring", "249★", ["foil"], oracle=sol, promo=["surgefoil"]),
        # A printing that comes in both finishes under one number: nothing to correct.
        "both": _raw("Arcane Signet", "227", ["nonfoil", "foil"]),
        # A plain number whose ★ neighbour is a different card must never be redirected.
        "lonely": _raw("Aberrant", "86", ["nonfoil"]),
        "stranger": _raw("Not Aberrant", "86★", ["foil"]),
    }
    for raw in cards.values():
        session.add(Card(**card_to_columns(raw)))
    await session.commit()
    return {key: raw["id"] for key, raw in cards.items()}


def _row(name, number, finish, set_code="40k"):
    return ImportRow(name=name, set_code=set_code, collector_number=number, finish=finish)


@pytest.mark.asyncio
async def test_a_foil_row_with_the_plain_number_matches_the_surge_foil(session):
    ids = await _seed(session)
    matched = await match_rows(session, [
        _row("Sol Ring", "249", "foil"),
        _row("Sol Ring", "249", "normal"),
        _row("Sol Ring", "249★", "foil"),
    ])
    assert [m.scryfall_id for m in matched] == [ids["surge"], ids["regular"], ids["surge"]]
    assert all(m.method == "set_number" for m in matched)


@pytest.mark.asyncio
async def test_rows_that_need_no_correction_are_left_alone(session):
    ids = await _seed(session)
    matched = await match_rows(session, [
        _row("Arcane Signet", "227", "foil"),       # that printing does come in foil
        _row("Aberrant", "86", "foil"),             # 86★ is another card
        _row("Sol Ring", "249", "etched"),          # no printing in that finish at all
    ])
    assert [m.scryfall_id for m in matched] == [ids["both"], ids["lonely"], ids["regular"]]


@pytest.mark.asyncio
async def test_an_explicit_scryfall_id_is_never_overridden(session):
    ids = await _seed(session)
    row = _row("Sol Ring", "249", "foil")
    row.scryfall_id = ids["regular"]
    (matched,) = await match_rows(session, [row])
    assert (matched.scryfall_id, matched.method) == (ids["regular"], "scryfall_id")


@pytest.mark.asyncio
async def test_overrides_are_keyed_by_lowercase_set_number_and_finish(session):
    ids = await _seed(session)
    overrides = await star_finish_overrides(
        session, {("40K", "249"), ("40k", "249★"), ("40k", "227"), ("40k", "86"), ("", "1")})
    assert set(overrides) == {("40k", "249", "foil")}
    assert overrides[("40k", "249", "foil")][1] == ids["surge"]
    assert await star_finish_overrides(session, set()) == {}


@pytest.mark.asyncio
async def test_a_decklist_foil_line_gets_the_surge_foil_printing(session):
    ids = await _seed(session)
    deck = await create_deck(session, "Necrons",
                             "1 Sol Ring (40K) 249 *F*\nSB: 1 Sol Ring (40K) 249")
    cards = {c.board: c for c in deck.cards}
    assert (str(cards["main"].scryfall_id), cards["main"].finish) == (ids["surge"], "foil")
    assert (str(cards["side"].scryfall_id), cards["side"].finish) == (ids["regular"], "normal")


def test_a_star_numbered_decklist_line_parses():
    (line,) = parse_decklist("1 Sol Ring (40K) 249★ *F*")
    assert (line.name, line.set_code, line.collector_number, line.finish) == (
        "Sol Ring", "40K", "249★", "foil")


@pytest.mark.parametrize(("value", "expected"), [
    ("Surge Foil", "foil"), ("surgefoil", "foil"), ("Rainbow Foil", "foil"),
    ("Foil Etched", "etched"), ("etched foil", "etched"),
    ("Foil", "foil"), ("etched", "etched"),
    ("Non-Foil", "normal"), ("nonfoil", "normal"), ("Normal", "normal"), ("", "normal"),
    (None, "normal"), ("true", "foil"), ("something else", "normal"),
])
def test_named_foil_treatments_are_foils(value, expected):
    assert normalize_finish(value) == expected
