"""Combine owned copies of one card onto a single printing.

A scan or an import can file copies of the same physical printing under several printings (and
sometimes under the wrong finish). Fixing that one stack at a time on the card page is tedious, so
the results grid offers **Combine**: pick the printing the copies really are, say how many of each
stack are non-foil, foil or etched, and the copies are re-filed under that printing in one step.

Only the printing and the finish change. A copy keeps its language, condition, place, tags and the
rest, so combining never moves a card out of its binder or box. Where the re-filed copies land on a
stack that already exists (same printing, finish, language, condition and place) the two are
merged, because that key is unique.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.collection_edit import StaleStackError, _eq_or_null
from src.locations import get_location_name
from src.models import Card, CollectionCard, Location

FINISHES = ("normal", "foil", "etched")
# scryme's finish names -> the names in Scryfall's ``finishes`` list.
_SCRYFALL_FINISH = {"normal": "nonfoil", "foil": "foil", "etched": "etched"}
# Fields a split-off stack inherits from the stack it was taken from.
_CARRIED = ("condition", "language", "location", "purchase_price", "source_format",
            "source_location_name", "grade_company", "grade", "cert_number", "grade_photo",
            "value_override", "added_at")


class CombineError(ValueError):
    """The request cannot be carried out; the message is written for the person reading it."""


@dataclass
class StackMove:
    """How many copies of one stack become each finish of the target printing."""

    stack_id: int
    counts: dict[str, int] = field(default_factory=dict)
    version: int | None = None  # the version the editor was shown, when known

    @property
    def total(self) -> int:
        return sum(self.counts.values())


@dataclass
class CombineRow:
    """One owned stack, as the dialog lists it."""

    stack: CollectionCard
    card: Card
    place: str | None
    selected: bool


@dataclass
class CombineChoice:
    """Everything the dialog needs: the stacks, the printings to choose from, and a default."""

    name: str
    rows: list[CombineRow]
    printings: list[Card]
    owned_printing_ids: set[uuid.UUID]
    default_target: uuid.UUID


def finishes_of(card: Card) -> set[str]:
    """The finishes a printing was made in, in scryme's names. Empty when Scryfall does not say."""
    listed = set((card.raw or {}).get("finishes") or [])
    return {ours for ours, theirs in _SCRYFALL_FINISH.items() if theirs in listed}


def _same_card(a: Card, b: Card) -> bool:
    if a.oracle_id is not None or b.oracle_id is not None:
        return str(a.oracle_id) == str(b.oracle_id)
    return a.name == b.name  # reversible and other oracle-less objects: fall back to the name


async def _selected_stacks(
    session: AsyncSession, stack_ids: list[int], scryfall_ids: list[uuid.UUID]
) -> list[CollectionCard]:
    if stack_ids:
        where = CollectionCard.id.in_(stack_ids)
    elif scryfall_ids:
        where = CollectionCard.scryfall_id.in_(scryfall_ids)
    else:
        return []
    return list((await session.scalars(
        select(CollectionCard).where(where).order_by(CollectionCard.id))).all())


async def combine_choice(
    session: AsyncSession,
    *,
    stack_ids: list[int] | None = None,
    scryfall_ids: list[uuid.UUID] | None = None,
    whole_card: bool = False,
) -> CombineChoice:
    """Work out what a selection in the results grid offers to combine.

    The selection must come down to one card. Every owned stack of that card is listed, so a copy
    that was left unticked can still be brought in; ``selected`` marks the ones that were ticked.
    ``whole_card`` treats every stack of the card as ticked — the grid's "Oracles" view shows one
    tile per card, so ticking that tile means all of its printings.
    """
    picked = await _selected_stacks(session, stack_ids or [], scryfall_ids or [])
    if not picked:
        raise CombineError("None of the selected cards are in your collection.")
    first = picked[0].card
    if not all(_same_card(first, s.card) for s in picked):
        names = sorted({s.card.name for s in picked})
        raise CombineError(
            "Combine works on one card at a time, and this selection has "
            f"{len(names)}: {', '.join(names[:4])}{'…' if len(names) > 4 else ''}. "
            "Select only the copies of a single card.")

    same = Card.oracle_id == first.oracle_id if first.oracle_id is not None else (
        Card.oracle_id.is_(None) & (Card.name == first.name))
    printings = list((await session.scalars(
        select(Card).where(same)
        .order_by(Card.released_at.desc().nulls_last(), Card.set_code, Card.collector_number)
    )).all())
    stacks = list((await session.scalars(
        select(CollectionCard).join(Card, Card.scryfall_id == CollectionCard.scryfall_id)
        .where(same).order_by(Card.released_at.desc().nulls_last(), CollectionCard.id)
    )).all())

    picked_ids = {s.id for s in picked}
    places: dict[int, str | None] = {}
    for loc_id in {s.location for s in stacks if s.location is not None}:
        places[loc_id] = await get_location_name(session, await session.get(Location, loc_id))
    rows = [CombineRow(s, s.card, places.get(s.location), whole_card or s.id in picked_ids)
            for s in stacks]

    # Default to the printing most of the ticked copies are already filed under.
    tally: dict[uuid.UUID, int] = {}
    for row in rows:
        if row.selected:
            tally[row.stack.scryfall_id] = tally.get(row.stack.scryfall_id, 0) + row.stack.quantity
    default = max(tally, key=lambda sid: tally[sid])  # first of equals: dicts keep their order
    return CombineChoice(name=first.name, rows=rows, printings=printings,
                         owned_printing_ids={s.scryfall_id for s in stacks},
                         default_target=default)


def _check(move: StackMove, stack: CollectionCard, target: Card, allowed: set[str]) -> None:
    if move.version is not None and stack.version != move.version:
        raise StaleStackError(stack)
    if not _same_card(stack.card, target):
        raise CombineError(f"{stack.card.name} is not a printing of {target.name}.")
    if any(f not in FINISHES or n < 0 for f, n in move.counts.items()):
        raise CombineError("Copy counts must be whole numbers, zero or more.")
    if move.total > stack.quantity:
        raise CombineError(
            f"You asked to combine {move.total} copies of a stack that has {stack.quantity} "
            f"({stack.card.set_code.upper()} #{stack.card.collector_number}).")
    wrong = sorted(f for f, n in move.counts.items() if n and allowed and f not in allowed)
    if wrong:
        raise CombineError(
            f"{target.set_name or target.set_code.upper()} #{target.collector_number} was not "
            f"printed in {' or '.join(_SCRYFALL_FINISH[f] for f in wrong)}.")


def _merge_into(dest: CollectionCard, source: CollectionCard, copies: int) -> None:
    """Add ``copies`` of ``source`` to ``dest``, keeping what the two know between them."""
    if source.purchase_price is not None:
        if dest.purchase_price is None:
            dest.purchase_price = source.purchase_price
        else:  # per-copy cost: weight by how many copies each side brings
            dest.purchase_price = (
                (dest.purchase_price * dest.quantity + source.purchase_price * copies)
                / (dest.quantity + copies))
    dest.tags = sorted(set((dest.tags or []) + (source.tags or []))) or None
    dest.quantity += copies
    dest.version += 1


async def combine_stacks(
    session: AsyncSession, target_id: uuid.UUID, moves: list[StackMove]
) -> int:
    """Re-file the given copies under ``target_id``. Returns how many copies changed.

    All or nothing: every move is checked before anything is written, and it is one transaction.
    Copies already filed under the target printing in the asked-for finish are left as they are and
    not counted. Raises :class:`CombineError` for a request that makes no sense and
    ``StaleStackError`` when a stack changed after the dialog was opened.
    """
    target = await session.get(Card, target_id)
    if target is None:
        raise CombineError("That printing is not in the card database.")
    allowed = finishes_of(target)
    wanted = {m.stack_id: m for m in moves if m.total}
    stacks = {s.id: s for s in (await session.scalars(
        select(CollectionCard).where(CollectionCard.id.in_(wanted))
        .order_by(CollectionCard.id).with_for_update(of=CollectionCard))).all()}
    if len(stacks) != len(wanted):
        raise CombineError("Some of these copies are no longer in your collection. "
                           "Close this and try again.")
    for move in wanted.values():
        _check(move, stacks[move.stack_id], target, allowed)

    changed = 0
    for move in wanted.values():
        stack = stacks[move.stack_id]
        for finish in FINISHES:
            copies = move.counts.get(finish, 0)
            if not copies or (stack.scryfall_id, stack.finish) == (target.scryfall_id, finish):
                continue  # nothing asked, or these copies are already what was asked for
            changed += copies
            dest = await session.scalar(select(CollectionCard).where(
                CollectionCard.id != stack.id,
                CollectionCard.scryfall_id == target.scryfall_id,
                CollectionCard.finish == finish,
                CollectionCard.language == stack.language,
                _eq_or_null(CollectionCard.condition, stack.condition),
                _eq_or_null(CollectionCard.location, stack.location)))
            if dest is not None:
                _merge_into(dest, stack, copies)
                stack.quantity -= copies
            elif copies == stack.quantity:
                # The whole stack changes and nothing is in the way: keep the row, and with it
                # everything else known about these copies.
                stack.scryfall_id, stack.finish = target.scryfall_id, finish
            else:
                session.add(CollectionCard(
                    scryfall_id=target.scryfall_id, finish=finish, quantity=copies,
                    tags=list(stack.tags) if stack.tags else None,
                    **{name: getattr(stack, name) for name in _CARRIED}))
                stack.quantity -= copies
            stack.version += 1
            await session.flush()
        if stack.quantity <= 0:
            await session.delete(stack)
            await session.flush()
    await session.commit()
    return changed
