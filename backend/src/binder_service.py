"""Custom binders: CRUD and owned-card membership (#206).

Flat, user-named binders of owned cards. Membership is by printing (``scryfall_id``); a card can
only be added if it is in the collection.
"""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.collection_edit import move_stacks_location
from src.models import Binder, CollectionCard, Location

#: Pocket layouts a binder page can have, as columns x rows (#463).
LAYOUTS: dict[str, tuple[int, int]] = {"2x2": (2, 2), "3x3": (3, 3), "4x3": (4, 3)}


def _as_uuid(value) -> uuid.UUID:
    return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


async def all_binders(session: AsyncSession) -> list[Binder]:
    return list((await session.execute(select(Binder).order_by(Binder.name))).scalars().all())


async def create_binder(session: AsyncSession, name: str) -> Binder | None:
    """Create a binder; returns None if the name is blank or already taken."""
    name = name.strip()[:128]
    if not name:
        return None
    if await session.scalar(select(Binder.id).where(Binder.name == name)):
        return None
    binder = Binder(name=name)
    session.add(binder)
    await session.flush()
    loc = Location(type='binder', foreign_id=binder.id)
    session.add(loc)
    await session.commit()
    return binder


async def rename_binder(session: AsyncSession, binder: Binder, name: str) -> str:
    if binder and name.strip():
        binder.name = name.strip()[:128]
        await session.commit()
    return binder.name


async def delete_binder(session: AsyncSession, binder: Binder) -> None:
    ''' When a binder is deleted, all the cards that point to that location are moved to the
    parent object (unfiled is the root). '''
    collection_cards = await get_all_binder_cards(session, binder.id)
    await move_stacks_location(session, [c.id for c in collection_cards], None)
    await session.delete(binder)
    await session.commit()


async def get_all_binder_cards(session: AsyncSession, binder_id: int) -> list[CollectionCard]:
    """The binder's stacks in display order: arranged ones first, then the ones nobody has placed
    yet, oldest stack first."""
    return list((await session.execute(
        select(CollectionCard)
        .join(Location, CollectionCard.location == Location.id)
        .where(
            Location.type == "binder",
            Location.foreign_id == binder_id
        )
        .order_by(CollectionCard.position.asc().nulls_last(), CollectionCard.id)
    )).scalars().all())


async def reorder_binder(session: AsyncSession, binder_id: int, stack_ids: list[int]) -> list[int]:
    """Put the binder's stacks in the order of *stack_ids* (#463). Returns the stored order.

    The list is a wish, not a command: ids that are not in this binder are ignored, and stacks the
    list leaves out (filed since the page was opened) keep their relative order after the listed
    ones. Every stack ends up with a position, numbered from 1.
    """
    stacks = await get_all_binder_cards(session, binder_id)
    by_id = {stack.id: stack for stack in stacks}
    ordered: list[CollectionCard] = []
    for stack_id in stack_ids:
        stack = by_id.pop(stack_id, None)
        if stack is not None:
            ordered.append(stack)
    ordered.extend(stack for stack in stacks if stack.id in by_id)
    for position, stack in enumerate(ordered, start=1):
        if stack.position != position:
            stack.position = position
    await session.commit()
    return [stack.id for stack in ordered]


def layout_size(layout: str | None) -> tuple[int, int] | None:
    """``(columns, rows)`` for a known layout, else ``None`` (free-flowing grid)."""
    return LAYOUTS.get(layout or "")


async def set_binder_layout(session: AsyncSession, binder: Binder, layout: str | None) -> None:
    binder.layout = layout if layout in LAYOUTS else None
    await session.commit()
