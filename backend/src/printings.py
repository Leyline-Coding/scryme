"""Printings that exist only in one finish, numbered with a ★.

Scryfall catalogues some foils as a separate printing whose collector number is the regular one
plus ``★``: the Surge Foils of Warhammer 40,000 (``40k`` ``86`` is non-foil only, ``86★`` is the
Surge Foil), and the foils of several older sets (7th–10th Edition among them). Collection and
deck exports often carry the plain number and say "foil" in a separate column. Matched on set and
number alone, such a row lands on the non-foil printing with a finish that printing was never
made in — the wrong card image, and the wrong price.

:func:`star_finish_overrides` finds those rows so the callers can use the ★ printing instead.
"""

from __future__ import annotations

from sqlalchemy import func, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from src.models import Card

STAR = "★"
# scryme's finish names -> the names in Scryfall's ``finishes`` list.
_SCRYFALL_FINISH = {"normal": "nonfoil", "foil": "foil", "etched": "etched"}


async def star_finish_overrides(
    session: AsyncSession, pairs: set[tuple[str, str]]
) -> dict[tuple[str, str, str], tuple]:
    """For each (set code, collector number) asked about, the finishes that are really its ★
    sibling: ``(set code lower-cased, number, finish) -> (oracle_id, scryfall_id)``.

    An entry exists only when the plain-numbered printing does not come in that finish and a
    printing of the same card numbered ``<number>★`` in the same set does. Everything else —
    including a number that already carries the ★ — is left to the ordinary set + number match.
    """
    wanted = {(s.lower(), cn) for s, cn in pairs if s and cn and not cn.endswith(STAR)}
    if not wanted:
        return {}
    lookups = wanted | {(s, cn + STAR) for s, cn in wanted}
    rows = (await session.execute(
        select(func.lower(Card.set_code), Card.collector_number, Card.oracle_id,
               Card.scryfall_id, Card.raw["finishes"])
        .where(tuple_(func.lower(Card.set_code), Card.collector_number).in_(list(lookups)))
    )).all()
    found = {(s, cn): (oracle, sid, set(finishes or [])) for s, cn, oracle, sid, finishes in rows}

    overrides: dict[tuple[str, str, str], tuple] = {}
    for set_code, number in wanted:
        base = found.get((set_code, number))
        star = found.get((set_code, number + STAR))
        if base is None or star is None or base[0] != star[0]:
            continue  # no such pair, or the ★ number belongs to a different card
        for finish, scryfall_finish in _SCRYFALL_FINISH.items():
            if scryfall_finish not in base[2] and scryfall_finish in star[2]:
                overrides[(set_code, number, finish)] = (star[0], str(star[1]))
    return overrides
