"""Storage boxes (#160): a registry of physical boxes over ``collection_card.location``.

A box's "membership" is just the set of stacks whose ``location`` equals the box's location, so
``loc:`` search and the location column keep working. This module manages the registry (create /
rename / delete, including empty boxes) and keeps the denormalized location strings in sync on
rename/delete.
"""

from __future__ import annotations

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.models import Box, CollectionCard, Location


async def all_boxes(session: AsyncSession) -> list[Box]:
    return list((await session.execute(select(Box).order_by(Box.name))).scalars().all())


async def create_box(session: AsyncSession, name: str) -> Box | None:
    name = name.strip()[:128]
    if not name:
        return None
    if await session.scalar(select(Box.id).where(Box.name == name)):
        return None
    box = Box(name=name)
    session.add(box)
    await session.flush()
    loc = Location(type='box', foreign_id=box.id)
    session.add(loc)
    await session.commit()
    return box


async def rename_box(session: AsyncSession, box: Box, name: str) -> str:
    if box and name.strip():
        box.name = name.strip()[:128]
        await session.commit()
    return box.name


async def delete_box(session: AsyncSession, box_id: int) -> None:
    """Delete the registry entry and unfile its stacks (clear their location)."""
    box = await session.get(Box, box_id)
    if not box:
        return
    location = (
        await session.execute(
            select(Location).where(Location.type=="box", Location.foreign_id==box.id)
        )
    ).scalars().first()
    if not location:
        return
    await session.execute(
        update(CollectionCard)
        .where(CollectionCard.location == location.id)
        .values(location=None)
    )
    await session.delete(box)
    await session.commit()
