"""Price history: capture snapshots of the owned collection and read value/movers from them.

`snapshot_prices` records the collection's current value (foil-aware) plus each owned printing's
market USD. `value_series` returns the value-over-time points; `biggest_movers` diffs the two most
recent snapshots, and `movers_in_range` diffs the newest against the snapshot closest to a chosen
time range back, to find the cards whose price changed most.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import structlog
from sqlalchemy import Numeric, cast, desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src import fx
from src.db import SessionLocal
from src.models import (
    Card,
    CardPricePoint,
    CollectionCard,
    PriceSnapshot,
    PriceTarget,
    WishlistItem,
)

log = structlog.get_logger()

def _f(value) -> float:
    try:
        return float(value) if value else 0.0
    except (TypeError, ValueError):
        return 0.0


def _unit_market(prices: dict | None, finish: str) -> float:
    """Current market USD for one card, preferring the foil price for foil/etched finishes."""
    prices = prices or {}
    foil = _f(prices.get("usd_foil"))
    usd = _f(prices.get("usd"))
    return foil if finish in ("foil", "etched") and foil else usd


async def _add_tracked_points(session: AsyncSession, points: dict) -> None:
    """Add non-foil USD points for wishlist + price-watch printings not already in ``points``.

    Lets a card's page build a price history even when you don't own it, as long as it's tracked
    (#233), without the unbounded cost of snapshotting every printing.
    """
    tracked = set(await session.scalars(select(WishlistItem.scryfall_id)))
    tracked |= set(await session.scalars(select(PriceTarget.scryfall_id)))
    tracked -= set(points)
    if not tracked:
        return
    rows = (
        await session.execute(
            select(Card.scryfall_id, Card.prices).where(Card.scryfall_id.in_(tracked))
        )
    ).all()
    for sid, prices in rows:
        usd = _f((prices or {}).get("usd"))
        if usd > 0:
            points[sid] = usd


async def snapshot_prices(
    session: AsyncSession,
    maximum_per_24_hours:int|None=None,
) -> PriceSnapshot | None:
    """Capture a price snapshot of the owned collection. Returns None if nothing is owned.

    Records a per-card USD point for each owned printing *and* each tracked (wishlist / price-watch)
    printing, so their card pages can show a price history (#233). The snapshot's total/card_count
    stay owned-only — the collection's value is unchanged.
    """
    if(maximum_per_24_hours is not None):
        # In reality we check over the last 23 hours instead of 24 hours to avoid race conditions
        snapshots_in_last_23_hours = await session.scalar(
            select(func.count(PriceSnapshot.id))
            .where(PriceSnapshot.captured_at >= datetime.now(UTC) - timedelta(hours=23))
        )
        if(snapshots_in_last_23_hours and snapshots_in_last_23_hours >= maximum_per_24_hours):
            log.warn("price.snapshot.24h.maximum.exceeded")
            return None

    rows = (
        await session.execute(
            select(
                CollectionCard.scryfall_id, CollectionCard.quantity, CollectionCard.finish,
                Card.prices,
            ).join(Card, Card.scryfall_id == CollectionCard.scryfall_id)
        )
    ).all()
    if not rows:
        return None

    total = 0.0
    points: dict = {}  # scryfall_id -> non-foil USD, recorded for owned + tracked printings
    owned_priced = 0
    for sid, qty, finish, prices in rows:
        prices = prices or {}
        usd = _f(prices.get("usd"))
        total += (qty or 0) * _unit_market(prices, finish)
        if usd > 0:
            points[sid] = usd
            owned_priced += 1

    await _add_tracked_points(session, points)

    snap = PriceSnapshot(total_usd=round(total, 2), card_count=owned_priced)
    session.add(snap)
    await session.flush()
    for sid, usd in points.items():
        session.add(CardPricePoint(snapshot_id=snap.id, scryfall_id=sid, usd=usd))
    await session.commit()
    await session.refresh(snap)
    return snap


async def seed_price_history(session: AsyncSession, months: int = 24, seed: int = 1337) -> int:
    """Synthesize monthly per-card price history for the owned collection (#5).

    Creates one back-dated ``PriceSnapshot`` per month for the past ``months`` months, each with a
    ``CardPricePoint`` for every owned, priced printing — giving the per-card history chart a real
    multi-range trend on dev / self-hosted instances that haven't accumulated snapshots yet. Each
    card walks its own gentle trend (some rise, some fall) so charts differ. Deterministic.
    """
    rng = random.Random(seed)
    now = datetime.now(UTC)
    owned = (await session.execute(
        select(Card.scryfall_id, Card.prices["usd"].astext)
        .join(CollectionCard, CollectionCard.scryfall_id == Card.scryfall_id)
        .where(Card.prices["usd"].astext.is_not(None))
        .distinct()
    )).all()
    cards = [(sid, _f(usd)) for sid, usd in owned if _f(usd) > 0]
    if not cards:
        return 0

    snaps = [
        (m, PriceSnapshot(captured_at=now - timedelta(days=30 * m),
                          total_usd=0.0, card_count=len(cards)))
        for m in range(months, 0, -1)  # oldest month first
    ]
    session.add_all([s for _, s in snaps])
    await session.flush()

    totals: dict = {snap.id: 0.0 for _, snap in snaps}
    for sid, current in cards:
        drift = rng.uniform(-0.015, 0.03)  # per-card monthly trend
        for m, snap in snaps:
            usd = max(0.01, current * max(0.1, 1 - drift * m) * rng.uniform(0.93, 1.07))
            session.add(CardPricePoint(snapshot_id=snap.id, scryfall_id=sid, usd=round(usd, 2)))
            totals[snap.id] += usd
    for _, snap in snaps:
        snap.total_usd = round(totals[snap.id], 2)
    await session.commit()
    return len(snaps)


async def take_snapshot(maximum_per_24_hours:int|None=None) -> PriceSnapshot | None:
    """Open a session and capture a snapshot (used by the scheduler and CLI)."""
    async with SessionLocal() as session:
        return await snapshot_prices(session, maximum_per_24_hours)


# Value-over-time chart ranges offered in the UI: (label, days-back or None for all-time).
# Snapshots are captured monthly, so sub-month ranges aren't offered.
CHART_RANGES = [
    ("30d", 30), ("90d", 90), ("6mo", 182),
    ("1y", 365), ("5y", 1825), ("10y", 3650), ("15y", 5475), ("all", None),
]
_RANGE_DAYS = dict(CHART_RANGES)
DEFAULT_RANGE = "90d"
_MAX_CHART_POINTS = 400  # downsample beyond this so long ranges stay readable/cheap to render


def range_days(label: str) -> int | None:
    """Days-back for a chart-range label (falls back to the default)."""
    return _RANGE_DAYS.get(label, _RANGE_DAYS[DEFAULT_RANGE])


# Comparison ranges offered for the /prices "biggest movers" panel: (label, days-back).
# Mirrors CHART_RANGES plus the short end (24h / 7d); 7d is the default because it matches
# the home page's weekly movers digest.
MOVERS_RANGES = [
    ("24h", 1), ("7d", 7), ("30d", 30), ("90d", 90), ("6mo", 182),
    ("1y", 365), ("5y", 1825), ("10y", 3650),
]
_MOVERS_RANGE_DAYS = dict(MOVERS_RANGES)
DEFAULT_MOVERS_RANGE = "7d"


def movers_range_days(label: str) -> int:
    """Days-back for a movers-range label (falls back to the default)."""
    return _MOVERS_RANGE_DAYS.get(label, _MOVERS_RANGE_DAYS[DEFAULT_MOVERS_RANGE])


async def value_series(
    session: AsyncSession, days: int | None = 90, currency: str = "usd"
) -> list[PriceSnapshot]:
    """Snapshots within the last ``days`` (``None`` = all-time), oldest-first, for the value chart.
    Downsampled to at most ``_MAX_CHART_POINTS`` (keeping the latest) so long ranges stay light."""
    query = select(PriceSnapshot).order_by(PriceSnapshot.captured_at)
    if days is not None:
        query = query.where(PriceSnapshot.captured_at >= datetime.now(UTC) - timedelta(days=days))
    rows = list((await session.execute(query)).scalars().all())
    if len(rows) > _MAX_CHART_POINTS:
        step = len(rows) / _MAX_CHART_POINTS
        rows = [rows[int(i * step)] for i in range(_MAX_CHART_POINTS)] + [rows[-1]]

    if currency == "usd":
        return rows

    start = await earliest_snapshot_date(session)
    if not start:
        return rows

    have = bool(start) and await fx.ensure_fx_history(session, currency, start)
    if not have:
        return rows

    hist_points = await fx.fx_history_points(session, currency) if have else []
    current_rate = fx.rate(currency) or 1.0

    converted = []
    for s in rows:
        rate = fx.rate_on(hist_points, s.captured_at.date(), current_rate)
        converted.append(PriceSnapshot(
            captured_at=s.captured_at,
            total_usd=round(s.total_usd * rate, 2),
            card_count=s.card_count
        ))
    return converted


@dataclass
class ChartPoint:
    x: float
    y: float
    value: float
    date: str


@dataclass
class ValueChart:
    """SVG-ready coordinates for a value-over-time line chart, built from `value_series`."""

    points: list[ChartPoint] = field(default_factory=list)
    polyline: str = ""   # "x,y x,y ..." for <polyline points=...>
    area: str = ""       # path data filling under the line down to the baseline
    min_value: float = 0.0
    max_value: float = 0.0
    current: float = 0.0
    width: int = 0
    height: int = 0

    @property
    def available(self) -> bool:
        return bool(self.points)

    @property
    def has_trend(self) -> bool:
        return len(self.points) >= 2

    @property
    def first_date(self) -> str:
        return self.points[0].date if self.points else ""

    @property
    def last_date(self) -> str:
        return self.points[-1].date if self.points else ""


def build_value_chart(
    series: list[PriceSnapshot], width: int = 1000, height: int = 140, pad: int = 8
) -> ValueChart:
    """Project a (chronological) snapshot series onto an SVG viewBox.

    Higher values map nearer the top (SVG y grows downward). A flat series sits on the midline;
    a single snapshot yields one centered point with no trend line.
    """
    pts = [(float(s.total_usd or 0), s.captured_at) for s in series]
    if not pts:
        return ValueChart(width=width, height=height)

    values = [v for v, _ in pts]
    vmin, vmax = min(values), max(values)
    flat = vmax == vmin
    span = vmax - vmin
    n = len(pts)
    inner_w = width - 2 * pad
    inner_h = height - 2 * pad

    coords: list[ChartPoint] = []
    for i, (v, dt) in enumerate(pts):
        x = pad + (inner_w * i / (n - 1) if n > 1 else inner_w / 2)
        norm = 0.5 if flat else (v - vmin) / span  # flat series sits on the midline
        y = pad + inner_h * (1 - norm)
        coords.append(ChartPoint(x=round(x, 1), y=round(y, 1), value=v,
                                 date=dt.strftime("%Y-%m-%d")))

    polyline = " ".join(f"{c.x},{c.y}" for c in coords)
    area = (
        f"M {coords[0].x},{height} "
        + " ".join(f"L {c.x},{c.y}" for c in coords)
        + f" L {coords[-1].x},{height} Z"
    )
    return ValueChart(points=coords, polyline=polyline, area=area, min_value=vmin,
                      max_value=vmax, current=values[-1], width=width, height=height)


@dataclass
class _CardPoint:
    """One card's recorded USD at a snapshot; duck-types as a `build_value_chart` series item."""

    total_usd: float
    captured_at: datetime


async def card_value_series(
    session: AsyncSession, scryfall_id, days: int | None = 90
) -> list[_CardPoint]:
    """One card's USD price points over time (oldest-first) for the card-page history chart (#233).

    Downsampled to ``_MAX_CHART_POINTS`` like ``value_series``; feed the result to
    ``build_value_chart`` (each point exposes ``total_usd`` + ``captured_at``).
    """
    query = (
        select(PriceSnapshot.captured_at, CardPricePoint.usd)
        .join(CardPricePoint, CardPricePoint.snapshot_id == PriceSnapshot.id)
        .where(CardPricePoint.scryfall_id == scryfall_id)
        .order_by(PriceSnapshot.captured_at)
    )
    if days is not None:
        query = query.where(PriceSnapshot.captured_at >= datetime.now(UTC) - timedelta(days=days))
    rows = [
        _CardPoint(total_usd=usd, captured_at=dt)
        for dt, usd in (await session.execute(query)).all()
    ]
    if len(rows) > _MAX_CHART_POINTS:
        step = len(rows) / _MAX_CHART_POINTS
        rows = [rows[int(i * step)] for i in range(_MAX_CHART_POINTS)] + [rows[-1]]
    return rows


async def earliest_snapshot_date(session: AsyncSession):
    """Date of the oldest price snapshot (or None) — the span historical FX must cover (#233)."""
    dt = await session.scalar(select(func.min(PriceSnapshot.captured_at)))
    return dt.date() if dt is not None else None


def convert_card_series(
    points: list[_CardPoint], code: str,
    hist_points: list[tuple], current_rate: float,
) -> list[_CardPoint]:
    """Convert a USD card series into ``code`` using date-matched historical rates (#233).

    Each point is multiplied by the USD->code rate effective on its snapshot date; where no
    historical rate is stored the ``current_rate`` fallback applies. ``code == "usd"`` (or an empty
    fallback) returns the series unchanged.
    """
    from src import fx

    if code == "usd":
        return points
    return [
        _CardPoint(
            total_usd=p.total_usd * fx.rate_on(hist_points, p.captured_at.date(), current_rate),
            captured_at=p.captured_at,
        )
        for p in points
    ]


async def card_series_in_currency(
    session: AsyncSession, scryfall_id, days: int | None, code: str
) -> tuple[list[_CardPoint], bool]:
    """One card's price points converted into ``code``, plus an "approximate" flag (#233).

    History is stored in USD and converted with date-matched historical FX rates, downloaded on
    first use; the flag is True when none were available and the current rate stood in for every
    point. Shared by the card page and the JSON API so the two cannot drift apart.
    """
    from src import fx

    points = await card_value_series(session, scryfall_id, days)
    if code == "usd" or not points:
        return points, False
    start = await earliest_snapshot_date(session)
    have = bool(start) and await fx.ensure_fx_history(session, code, start)
    hist_points = await fx.fx_history_points(session, code) if have else []
    converted = convert_card_series(points, code, hist_points, fx.rate(code) or 1.0)
    return converted, not hist_points


@dataclass
class Mover:
    name: str
    set_code: str
    rarity: str | None
    collector_number: int | None
    finish: str | None
    language: str | None
    condition: str | None
    scryfall_id: str
    old: float
    new: float
    is_wishlist: bool = False

    @property
    def delta(self) -> float:
        return round(self.new - self.old, 2)

    @property
    def pct(self) -> float:
        return round(100 * (self.new - self.old) / self.old, 1) if self.old else 0.0


def _snapshot_date_label(dt, reference=None) -> str:
    """Short date for templates ("Dec 21"); the year is added when ``dt`` sits far below
    ``reference`` (long-range comparisons can reach years back)."""
    if dt is None:
        return ""
    if reference is not None and (reference - dt).days >= 300:
        return dt.strftime("%b %d, %Y").replace(" 0", " ")
    return dt.strftime("%b %d").replace(" 0", " ")


@dataclass
class Movers:
    previous_at: object = None
    latest_at: object = None
    gainers: list | None = None
    losers: list | None = None
    range_label: str = ""       # the comparison range this was computed for (UI messaging)
    nearest_at: object = None   # closest snapshot to the target date, even when out of tolerance

    @property
    def available(self) -> bool:
        return bool(self.gainers) or bool(self.losers)

    @property
    def has_baseline(self) -> bool:
        """True when a baseline snapshot was found, whether or not any price moved."""
        return self.previous_at is not None

    @property
    def baseline_label(self) -> str:
        return _snapshot_date_label(self.previous_at, self.latest_at)

    @property
    def nearest_label(self) -> str:
        return _snapshot_date_label(self.nearest_at, self.latest_at)

    @property
    def latest_label(self) -> str:
        return _snapshot_date_label(self.latest_at)


async def _movers_between(
    session: AsyncSession,
    prev_id: int,
    latest_id: int,
    limit: int = 5
) -> tuple[list[Mover], list[Mover]]:
    """Top gainers/losers between two snapshots, by absolute USD change."""
    def points(sid):
        return select(CardPricePoint.scryfall_id, CardPricePoint.usd).where(
            CardPricePoint.snapshot_id == sid
        )
    latest = {row[0]: row[1] for row in (await session.execute(points(latest_id))).all()}
    prev = {row[0]: row[1] for row in (await session.execute(points(prev_id))).all()}
    shared = [s for s in latest if s in prev and latest[s] != prev[s]]
    if not shared:
        return [], []

    # Get names from CollectionCard (owned cards) or Card (wishlist items)
    # First get owned cards
    owned_names = {
        sid: (name, set_code, rarity, collector_number, finish, language, condition)
        for sid, name, set_code, rarity, collector_number, finish, language, condition in (
            await session.execute(
                select(
                    Card.scryfall_id, Card.name, Card.set_code, Card.rarity,
                    Card.collector_number, CollectionCard.finish, CollectionCard.language,
                    CollectionCard.condition
                )
                .join(Card, Card.scryfall_id == CollectionCard.scryfall_id)
                .where(Card.scryfall_id.in_(shared))
            )
        ).all()
    }

    # Then get wishlist items (for cards not in owned collection)
    wishlist_names = {}
    wishlist_sids = [sid for sid in shared if sid not in owned_names]
    if wishlist_sids:
        wishlist_names = {
            sid: (name, set_code, rarity, collector_number, None, None, None)
            for sid, name, set_code, rarity, collector_number in (
                await session.execute(
                    select(
                        Card.scryfall_id, Card.name, Card.set_code, Card.rarity,
                        Card.collector_number
                    )
                    .where(Card.scryfall_id.in_(wishlist_sids))
                )
            ).all()
        }

    names = {**owned_names, **wishlist_names}

    # Check which of the shared cards are in wishlist
    wishlist_check = set(await session.scalars(
        select(WishlistItem.scryfall_id).where(WishlistItem.scryfall_id.in_(shared))
    ))

    movers = []
    for sid in shared:
        name, set_code, rarity, collector_number, finish, language, condition = names.get(
            sid, ("?", "", "", "", "", ""))
        movers.append(Mover(
            name=name,
            set_code=(set_code or "").upper(),
            rarity=(rarity or None),
            collector_number = (collector_number or None),
            scryfall_id=str(sid),
            finish=finish,
            language=language,
            condition=condition,
            old=prev[sid],
            new=latest[sid],
            is_wishlist=sid in wishlist_check
        ))
    gainers = sorted([m for m in movers if m.delta > 0], key=lambda m: m.delta, reverse=True)
    losers = sorted([m for m in movers if m.delta < 0], key=lambda m: m.delta)
    return gainers[:limit], losers[:limit]


async def biggest_movers(session: AsyncSession, limit: int = 10) -> Movers:
    """Compare the two most recent snapshots and return top gainers/losers by absolute change."""
    snaps = (
        await session.execute(
            select(PriceSnapshot.id, PriceSnapshot.captured_at)
            .order_by(desc(PriceSnapshot.captured_at))
            .limit(2)
        )
    ).all()
    if len(snaps) < 2:
        return Movers(gainers=[], losers=[])
    (latest_id, latest_at), (prev_id, prev_at) = snaps[0], snaps[1]
    gainers, losers = await _movers_between(session, prev_id, latest_id, limit)
    return Movers(previous_at=prev_at, latest_at=latest_at, gainers=gainers, losers=losers)


async def _nearest_snapshot(session: AsyncSession, latest_id: int, target: datetime):
    """The snapshot other than ``latest_id`` whose timestamp sits closest to ``target``.

    Snapshots are captured at most daily, so the whole (id, captured_at) list stays small;
    picking the closest in Python keeps this dialect-agnostic. Ties prefer the older snapshot
    (the comparison window is then at least the requested range).
    """
    rows = (
        await session.execute(
            select(PriceSnapshot.id, PriceSnapshot.captured_at)
            .where(PriceSnapshot.id != latest_id)
        )
    ).all()
    if not rows:
        return None
    return min(rows, key=lambda r: (abs((r[1] - target).total_seconds()), r[1]))


async def movers_in_range(
    session: AsyncSession, days: int, limit: int = 10, range_label: str = ""
) -> Movers:
    """Top gainers/losers comparing the newest snapshot against the one nearest ``days`` back.

    An exact match for the target date is the exception (snapshots come at most daily), so the
    baseline is the snapshot closest to ``newest - days`` on either side, accepted only when it
    sits within half the requested range — tolerance proportional to the range's size. When
    nothing is close enough, the result carries ``nearest_at`` so the UI can point at a longer
    range instead of giving up silently; when only one snapshot exists, both it and ``nearest_at``
    stay None (with ``latest_at`` set).
    """
    latest = (
        await session.execute(
            select(PriceSnapshot.id, PriceSnapshot.captured_at)
            .order_by(desc(PriceSnapshot.captured_at))
            .limit(1)
        )
    ).first()
    if latest is None:
        return Movers(gainers=[], losers=[], range_label=range_label)
    latest_id, latest_at = latest
    target = latest_at - timedelta(days=days)
    nearest = await _nearest_snapshot(session, latest_id, target)
    if nearest is None:  # only one snapshot ever taken — nothing to compare against yet
        return Movers(latest_at=latest_at, gainers=[], losers=[], range_label=range_label)
    nearest_id, nearest_at = nearest
    if abs(nearest_at - target) > timedelta(days=days / 2):
        return Movers(latest_at=latest_at, nearest_at=nearest_at,
                      gainers=[], losers=[], range_label=range_label)
    gainers, losers = await _movers_between(session, nearest_id, latest_id, limit)
    return Movers(previous_at=nearest_at, latest_at=latest_at, gainers=gainers,
                  losers=losers, range_label=range_label)


@dataclass
class Digest:
    """Period-over-period collection summary for the home 'movers' panel."""

    available: bool = False
    latest_at: object = None
    baseline_at: object = None
    start_value: float = 0.0
    end_value: float = 0.0
    gainers: list = field(default_factory=list)
    losers: list = field(default_factory=list)

    @property
    def delta(self) -> float:
        return round(self.end_value - self.start_value, 2)

    @property
    def pct(self) -> float:
        return round(100 * (self.end_value - self.start_value) / self.start_value, 1) \
            if self.start_value else 0.0


async def collection_digest(session: AsyncSession, days: int = 7, **kwargs) -> Digest:
    """Value change + top movers since ~`days` ago (or the previous snapshot if sparse)."""
    latest = (await session.execute(
        select(PriceSnapshot).order_by(desc(PriceSnapshot.captured_at)).limit(1)
    )).scalars().first()
    if latest is None:
        #A quick, off the cuff value estimate to get the user started on a new install
        json_price = cast(Card.prices["usd"].astext, Numeric) #TODO: foil
        value = await session.scalar(select(
            func.coalesce(func.sum(CollectionCard.quantity * json_price), 0)
        ).join(Card, CollectionCard.scryfall_id == Card.scryfall_id))
        if(not value):
            return Digest()
        return Digest(start_value=float(value), end_value=float(value))
    cutoff = latest.captured_at - timedelta(days=days)
    baseline = (await session.execute(
        select(PriceSnapshot)
        .where(PriceSnapshot.captured_at <= cutoff, PriceSnapshot.id != latest.id)
        .order_by(desc(PriceSnapshot.captured_at)).limit(1)
    )).scalars().first()
    if baseline is None:  # not enough history for the window — fall back to the previous snapshot
        baseline = (await session.execute(
            select(PriceSnapshot).where(PriceSnapshot.id != latest.id)
            .order_by(desc(PriceSnapshot.captured_at)).limit(1)
        )).scalars().first()
    if baseline is None:
        # The only snapshot ever taken: nothing to compare against yet, but the home page should
        # still show its value (and say "first snapshot") instead of $0.00 / "no snapshots".
        return Digest(latest_at=latest.captured_at,
                      start_value=float(latest.total_usd or 0),
                      end_value=float(latest.total_usd or 0))
    gainers, losers = await _movers_between(session, baseline.id, latest.id, **kwargs)
    return Digest(
        available=True, latest_at=latest.captured_at, baseline_at=baseline.captured_at,
        start_value=float(baseline.total_usd or 0), end_value=float(latest.total_usd or 0),
        gainers=gainers, losers=losers,
    )


@dataclass
class PLCard:
    """A single owned stack's acquisition profit/loss."""
    name: str
    set_code: str
    rarity: str | None
    collector_number: int | None
    scryfall_id: str
    finish: str
    language: str
    condition: str
    quantity: int
    cost: float    # purchase price per card
    market: float  # current market price per card

    @property
    def delta(self) -> float:
        return self.unit_delta

    @property
    def unit_delta(self) -> float:
        return round(self.market - self.cost, 2)

    @property
    def total_delta(self) -> float:
        return round(self.quantity * (self.market - self.cost), 2)

    @property
    def pct(self) -> float:
        return round(100 * (self.market - self.cost) / self.cost, 1) if self.cost else 0.0


@dataclass
class ProfitLoss:
    """Acquisition P/L over the cards that carry a recorded purchase price."""

    cost_basis: float = 0.0     # sum(qty * purchase_price) over valued stacks
    market_value: float = 0.0   # sum(qty * current market) over those same stacks
    priced_stacks: int = 0      # stacks with both a purchase price and a market price
    priced_cards: int = 0       # sum of quantities across those stacks
    unpriced_stacks: int = 0    # stacks with no purchase price (or no current market price)
    winners: list = field(default_factory=list)
    losers: list = field(default_factory=list)

    @property
    def unrealized(self) -> float:
        return round(self.market_value - self.cost_basis, 2)

    @property
    def pct(self) -> float:
        return round(100 * self.unrealized / self.cost_basis, 1) if self.cost_basis else 0.0

    @property
    def available(self) -> bool:
        return self.priced_stacks > 0


async def collection_pl(session: AsyncSession, limit: int = 10) -> ProfitLoss:
    """Compare each owned stack's purchase price to its current market value.

    Only stacks that have *both* a recorded purchase price and a current market price count
    toward the totals (you can't value the rest); the remainder are reported as ``unpriced``.
    """
    rows = (
        await session.execute(
            select(
                CollectionCard.quantity, CollectionCard.finish, CollectionCard.purchase_price,
                CollectionCard.language, CollectionCard.condition, Card.prices, Card.name,
                Card.set_code, Card.rarity, Card.scryfall_id, Card.collector_number
            ).join(Card, Card.scryfall_id == CollectionCard.scryfall_id)
        )
    ).all()

    pl = ProfitLoss()
    cards: list[PLCard] = []
    for (qty, finish, purchase, language, condition, prices, name,
        set_code, rarity, sid, collector_number) in rows:
        qty = qty or 0
        if not qty:
            continue
        market = _unit_market(prices, finish)
        if purchase is None or market <= 0:
            pl.unpriced_stacks += 1
            continue
        cost = _f(purchase)
        pl.priced_stacks += 1
        pl.priced_cards += qty
        pl.cost_basis += qty * cost
        pl.market_value += qty * market
        cards.append(PLCard(
            name=name,
            set_code=(set_code or "").upper(),
            rarity=rarity,
            collector_number=collector_number,
            scryfall_id=str(sid),
            finish=finish,
            language=language,
            condition=condition,
            quantity=qty,
            cost=cost,
            market=market
        ))

    pl.winners = sorted(
        [c for c in cards if c.total_delta > 0], key=lambda c: c.total_delta, reverse=True
    )[:limit]
    pl.losers = sorted(
        [c for c in cards if c.total_delta < 0], key=lambda c: c.total_delta
    )[:limit]
    return pl
