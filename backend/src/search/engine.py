"""High-level search: assemble and run a query from a Scryfall-style string.

Scope:
  * COLLECTION (default) restricts results to cards the user owns;
  * ALL searches the full local card database.
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from enum import Enum

from sqlalchemy import (
    Float,
    Integer,
    Select,
    String,
    and_,
    case,
    cast,
    func,
    or_,
    select,
    true,
)
from sqlalchemy.ext.asyncio import AsyncSession

from src.models import Card, CollectionCard
from src.search.compiler import compile_node
from src.search.parser import parse

DEFAULT_PAGE_SIZE = 60
# Sort keys exposed in the UI. `name` is the default and preserves the original ordering.
SORT_KEYS = (
    "name",
    "mv",
    "power",
    "toughness",
    "color",
    "set",
    "number",
    "rarity",
    "released",
    "quantity",
    "finish",
    "language",
    "added",
    "purchase_price",
    "price",
    "price_normal",
    "price_foil",
    "pl_value",
    "pl_pct"
)
DEFAULT_SORT = "name"

# Printed rarity has no natural lexical order, so rank it explicitly (rarest last for asc).
_RARITY_RANK = case(
    {"common": 1, "uncommon": 2, "rare": 3, "mythic": 4, "special": 5, "bonus": 6},
    value=Card.rarity,
    else_=9,
)


class SearchScope(str, Enum):
    COLLECTION = "collection"
    ALL = "all"


class SearchCombination(str, Enum):
    ORACLE = "combined_oracle"
    PRINTING = "combined_printing"
    DISTINCT = "distinct"


@dataclass
class SearchResult:
    results: list[list[tuple[Card, list[CollectionCard | None]]]]
    row_count: int
    card_count: int
    page: int
    page_size: int

    @property
    def total_pages(self) -> int:
        return max(1, (self.row_count + self.page_size - 1) // self.page_size)


def cast_int(val):
    return cast(
        func.nullif(
            func.regexp_replace(
                val,
                r'[^0-9]',
                '',
                'g',
            ),
            '',
        ),
        Integer,
    )


def _order_by(sort: str, descending: bool) -> list:
    """Build the ORDER BY clauses for a sort key, NULLs last, with a stable tiebreaker."""
    if sort == "mv":
        cols = [Card.cmc]
    elif sort == "power":
        cols = [Card.power]
    elif sort == "toughness":
        cols = [Card.toughness]
    elif sort == "color":
        cols = [Card.colors]
    elif sort == "rarity":
        cols = [_RARITY_RANK]
    elif sort == "released":
        cols = [Card.released_at]
    elif sort == "set":
        cols = [Card.set_code, cast_int(Card.collector_number)]
    elif sort == "number":
        cols = [cast_int(Card.collector_number)]
    elif sort == "added":
        # Sort by when cards were added to the collection
        cols = [CollectionCard.added_at]
    elif sort == "quantity":
        # Sort by quantity in collection - sum all quantities for each card
        cols = [CollectionCard.quantity]
    elif sort == "price":
        # prices is JSONB; sort by the USD price as a number (missing prices sort last).
        cols = [case(
            (CollectionCard.finish == "foil", cast(Card.prices["usd_foil"].astext, Float)),
            (CollectionCard.finish == "normal", cast(Card.prices["usd"].astext, Float)),
            else_=cast(Card.prices["usd"].astext, Float)
        )]
    elif sort == "price_normal":
        cols = [cast(Card.prices["usd"].astext, Float)]
    elif sort == "price_foil":
        cols = [cast(Card.prices["usd_foil"].astext, Float)]
    elif sort == "purchase_price":
        # Sort by purchase price
        cols = [CollectionCard.purchase_price]
    elif sort == "pl_value":
        cols = [case(
            (
                CollectionCard.finish == "foil",
                cast(Card.prices["usd_foil"].astext, Float) - CollectionCard.purchase_price
            ),
            (
                CollectionCard.finish == "normal",
                cast(Card.prices["usd"].astext, Float) - CollectionCard.purchase_price
            ), else_=0
        )]
    elif sort == "pl_pct":
        # Sort by profit/loss percentage ((current price - purchase price) / purchase price * 100)
        cols = [case(
            (
                CollectionCard.finish == "foil",
                (cast(Card.prices["usd_foil"].astext, Float) - CollectionCard.purchase_price)/
                    func.nullif(CollectionCard.purchase_price, 0) * 100
            ),
            (
                CollectionCard.finish == "normal",
                (cast(Card.prices["usd"].astext, Float) - CollectionCard.purchase_price)/
                    func.nullif(CollectionCard.purchase_price, 0) * 100
            ), else_=0
        )]
    else:  # name (default)
        cols = [] # will get Card.name automatically
    # Deterministic tiebreaker 1 so paging is stable when the sort key has ties.
    cols += [Card.name]

    ordered = [(c.desc() if descending else c.asc()).nulls_last() for c in cols]
    # Deterministic tiebreaker 2 so paging is stable when the sort key has ties.
    ordered += [Card.scryfall_id.asc()]
    return ordered


def _order_by_group_aggregate(sort, descending)-> tuple[list, list]:

    if sort == "mv":
        aggregate_funcs = [func.min(Card.cmc)]
    elif sort == "power":
        aggregate_funcs = [func.min(Card.power)]
    elif sort == "toughness":
        aggregate_funcs = [func.min(Card.toughness)]
    elif sort == "color":
        aggregate_funcs = [func.min(Card.colors)]
    elif sort == "rarity":
        aggregate_funcs = [func.min(_RARITY_RANK)]
    elif sort == "released":
        aggregate_funcs = [func.min(Card.released_at)]
    elif sort == "set":
        aggregate_funcs = [
            func.min(Card.set_code),
            func.min(cast_int(Card.collector_number))
        ]
    elif sort == "number":
        aggregate_funcs = [func.min(cast_int(Card.collector_number))]
    elif sort == "added":
        # Sort by when cards were added to the collection
        aggregate_funcs = [func.min(CollectionCard.added_at)]
    elif sort == "quantity":
        # Sort by quantity in collection - sum all quantities for each card
        aggregate_funcs = [func.min(CollectionCard.quantity)]
    elif sort == "price":
        # prices are JSONB; sort by the USD price as a number (missing prices sort last).
        aggregate_funcs = [func.min(case(
            (CollectionCard.finish == "foil", cast(Card.prices["usd_foil"].astext, Float)),
            (CollectionCard.finish == "normal", cast(Card.prices["usd"].astext, Float)),
            else_=cast(Card.prices["usd"].astext, Float)
        ))]
    elif sort == "price_normal":
        aggregate_funcs = [func.min(cast(Card.prices["usd"].astext, Float))]
    elif sort == "price_foil":
        aggregate_funcs = [func.min(cast(Card.prices["usd_foil"].astext, Float))]
    elif sort == "purchase_price":
        # Sort by purchase price
        aggregate_funcs = [func.min(CollectionCard.purchase_price)]
    elif sort == "pl_value":
        aggregate_funcs = [func.min(case(
            (
                CollectionCard.finish == "foil",
                cast(Card.prices["usd_foil"].astext, Float) - CollectionCard.purchase_price
            ),
            (
                CollectionCard.finish == "normal",
                cast(Card.prices["usd"].astext, Float) - CollectionCard.purchase_price
            ), else_=0
        ))]
    elif sort == "pl_pct":
        # Sort by profit/loss percentage ((current price - purchase price) / purchase price * 100)
        aggregate_funcs = [func.min(case(
            (
                CollectionCard.finish == "foil",
                (cast(Card.prices["usd_foil"].astext, Float) - CollectionCard.purchase_price)/
                    func.nullif(CollectionCard.purchase_price, 0) * 100
            ),
            (
                CollectionCard.finish == "normal",
                (cast(Card.prices["usd"].astext, Float) - CollectionCard.purchase_price)/
                    func.nullif(CollectionCard.purchase_price, 0) * 100
            ), else_=0
        ))]
    else: # name (default)
        aggregate_funcs = [] # will get Card.name automatically

    return (
        #selects
        [
            aggregate_func.label("sort_value_{i}")
            for i, aggregate_func in enumerate(aggregate_funcs)
        ]+[
            func.min(Card.name).label("sort_name"),
            func.min(cast(Card.scryfall_id, String)).label("sort_fallback")
        ],
        #order_bys
        [
            (aggregate_func.desc() if descending else aggregate_func.asc()).nulls_last()
            for aggregate_func in aggregate_funcs
        ]+[
            (func.min(Card.name).desc()
                if descending else func.min(Card.name).asc()).nulls_last(),
            func.min(cast(Card.scryfall_id, String)).asc()
        ]
    )


def build_search(
    query: str,
    scope: SearchScope = SearchScope.COLLECTION,
    *,
    sort: str = DEFAULT_SORT,
    descending: bool = False,
    combined_by: str = 'combined_printing',
) -> Select:
    """Build a SELECT over cards for ``query`` (raises SearchError on a bad query)."""
    node = parse(query)
    if node is not None:
        filters = compile_node(node, pair_mode=(combined_by=='distinct'))
    else:
        filters = true()
    if sort not in SORT_KEYS:
        sort = DEFAULT_SORT

    def apply_cc_join(stmt, cc_required:bool=False):
        if scope is SearchScope.COLLECTION:
            return stmt.select_from(Card).join(
                CollectionCard, CollectionCard.scryfall_id == Card.scryfall_id
            )
        elif(cc_required):
            return stmt.select_from(Card).outerjoin(
                CollectionCard, CollectionCard.scryfall_id == Card.scryfall_id
            )
        return stmt.select_from(Card)


    if combined_by == "combined_oracle":
        selects, order_bys = _order_by_group_aggregate(sort, descending)
        base = apply_cc_join(
            select(
                Card.oracle_id,
                *selects
            ),
            True
        )
        return (
          base
          .where(filters)
          .group_by(Card.oracle_id)
          .order_by(*order_bys)
        )

    elif combined_by == "combined_printing":
        selects, order_bys = _order_by_group_aggregate(sort, descending)
        base = apply_cc_join(
            select(
                Card.scryfall_id,
                *selects
            ),
            True
        )
        return (
          base
          .where(filters)
          .group_by(Card.scryfall_id)
          .order_by(*order_bys)
        )

    else:
        base = apply_cc_join(select(Card.scryfall_id, CollectionCard.id), True)
        return (
            base
            .where(filters)
            .order_by(*_order_by(sort, descending))
        )




def _is_name_query(query: str) -> bool:
    """True for a plain-words query (no key:filters, regex, comparisons, or parens)."""
    q = query.strip()
    return bool(q) and not any(ch in q for ch in ":/<>=()")


async def name_suggestions(
    session: AsyncSession, query: str, scope: SearchScope, limit: int = 5
) -> list[str]:
    """Closest card names to a plain-name query, via pg_trgm similarity (for zero-result help)."""
    if not _is_name_query(query):
        return []
    q = query.strip().strip('"')
    sim = func.similarity(Card.name, q)
    stmt = select(Card.name).where(Card.name.op("%")(q))
    if scope is SearchScope.COLLECTION:
        stmt = stmt.where(Card.scryfall_id.in_(select(CollectionCard.scryfall_id)))
    stmt = stmt.group_by(Card.name).order_by(func.max(sim).desc()).limit(limit)
    rows = await session.execute(stmt)
    return [name for (name,) in rows.all()]


async def run_search(
    session: AsyncSession,
    query: str,
    *,
    scope: SearchScope = SearchScope.COLLECTION,
    page: int = 1,
    page_size: int = DEFAULT_PAGE_SIZE,
    sort: str = DEFAULT_SORT,
    descending: bool = False,
    combined_by: SearchCombination = SearchCombination.PRINTING
) -> SearchResult:
    """Execute a search and return the requested page plus owned quantities."""

    ## Prepare query attributes
    node = parse(query)
    if node is not None:
        filters = compile_node(node, pair_mode=(combined_by==SearchCombination.DISTINCT))
        post_page_cc_filters = compile_node(node, pair_mode=True)
    else:
        filters = true()
        post_page_cc_filters = true()
    if sort not in SORT_KEYS:
        sort = DEFAULT_SORT
    page = max(1, page)
    offset = (page - 1) * page_size

    ## Find relevant rows for page
    page_stmt = build_search(
        query=query,
        scope=scope,
        sort=sort,
        descending=descending,
        combined_by=combined_by,
    )

    page_stmt = page_stmt.limit(page_size).offset(offset)
    result = await session.execute(page_stmt)

    page_result = (
        result.scalars()
        if combined_by in (SearchCombination.ORACLE, SearchCombination.PRINTING)
        else result
    ).all()

    # Grab data for that page
    stmt = (
        select(Card, CollectionCard)
        .outerjoin(CollectionCard, CollectionCard.scryfall_id == Card.scryfall_id)
    )

    if combined_by == SearchCombination.ORACLE:
        stmt = (
            stmt
            .where(Card.oracle_id.in_(page_result))
            .where(post_page_cc_filters)
            .order_by(*_order_by(sort, descending))
        )
    elif combined_by == SearchCombination.PRINTING:
        stmt = (
            stmt
            .where(Card.scryfall_id.in_(page_result))
            .where(post_page_cc_filters)
            .order_by(*_order_by(sort, descending))
        )
    else:
        #Example: /search?q=&nl=&scope=all&dir=asc&sort=name&combined_by=distinct
        page_pairs = [
            (row.scryfall_id, row.id)
            for row in page_result
        ]

        page_sids = {scryfall_id for scryfall_id, _ in page_pairs}

        cc_ids = {
            cc_id
            for _, cc_id in page_pairs
            if cc_id is not None
        }

        stmt = (
            select(Card, CollectionCard)
            .outerjoin(CollectionCard, CollectionCard.scryfall_id == Card.scryfall_id)
            .where(
                or_(
                    and_(
                        Card.scryfall_id.in_(page_sids),
                        CollectionCard.id.is_(None),
                    ),
                    CollectionCard.id.in_(cc_ids) if cc_ids else False,
                )
            )
        )

        stmt = stmt.order_by(*_order_by(sort, descending))
    #/search?q=&nl=&scope=all&dir=asc&sort=name
    rows = list((await session.execute(stmt)).all())

    ## Build universal query result
    def assemble(rows):
        results = OrderedDict()

        for c, cc in rows:
            if c.scryfall_id not in results:
                results[c.scryfall_id] = [c, []]

            if cc is not None:
                results[c.scryfall_id][1].append(cc)

        return [
            (c, ccs)
            for c, ccs in results.values()
        ]

    if combined_by == SearchCombination.ORACLE:
        groups = OrderedDict()

        for c, ccs in assemble(rows):
            groups.setdefault(c.oracle_id, []).append((c, ccs))

        results = list(groups.values())

    elif combined_by == SearchCombination.PRINTING:
        results = [[item] for item in assemble(rows)]
    else:
        results = [
            [(c, [cc])]
            for c, cc in rows
        ]

    ## Get counts
    if combined_by == SearchCombination.ORACLE:
        row_count_stmt = select(func.count(func.distinct(Card.oracle_id)))
    elif combined_by == SearchCombination.PRINTING:
        row_count_stmt = select(func.count(func.distinct(Card.scryfall_id)))
    else:
        row_count_stmt = select(func.count())

    row_count_stmt = row_count_stmt.select_from(Card)
    card_count_stmt = select(func.sum(CollectionCard.quantity)).select_from(Card)

    if scope is SearchScope.COLLECTION:
        row_count = await session.scalar(
            row_count_stmt
            .join(CollectionCard, CollectionCard.scryfall_id == Card.scryfall_id)
            .where(filters)
        )
        card_count = await session.scalar(
            card_count_stmt
            .join(CollectionCard, CollectionCard.scryfall_id == Card.scryfall_id)
            .where(post_page_cc_filters)
        )
    else:
        row_count = await session.scalar(
            row_count_stmt
            .outerjoin(CollectionCard, CollectionCard.scryfall_id == Card.scryfall_id)
            .where(filters)
        )
        card_count = await session.scalar(
            card_count_stmt
            .outerjoin(CollectionCard, CollectionCard.scryfall_id == Card.scryfall_id)
            .where(post_page_cc_filters)
        )


    return SearchResult(
        results=results,
        row_count=row_count or 0,
        card_count=card_count or 0,
        page=page,
        page_size=page_size,
    )



