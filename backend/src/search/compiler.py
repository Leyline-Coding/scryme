"""Compile a parsed AST into a SQLAlchemy boolean expression over the ``cards`` table.

Each filter field has a handler that returns a ColumnElement. Regex (``/…/``) uses Postgres
``~*`` (case-insensitive POSIX) — close to Scryfall's RE2 flavor but not identical; see the
project wiki for caveats. Numeric fields treat the ``:`` operator as ``=``.
"""

from __future__ import annotations

import datetime
import operator
import re
from collections.abc import Callable

from sqlalchemy import Float, and_, cast, exists, func, not_, or_, select, union_all
from sqlalchemy.sql.elements import ColumnElement

from src.locations import LOCATION_TYPES, _find_location
from src.models import Card, CollectionCard, Location
from src.search.ast import And, Node, Not, Or, Term
from src.search.colors import ColorParseError, parse_colors
from src.search.errors import SearchError

_COMPARATORS: dict[str, Callable] = {
    ":": operator.eq,
    "=": operator.eq,
    "!=": operator.ne,
    "<": operator.lt,
    "<=": operator.le,
    ">": operator.gt,
    ">=": operator.ge,
}

_RARITY_RANK = {"common": 0, "uncommon": 1, "rare": 2, "mythic": 3, "special": 4, "bonus": 5}
_RARITY_ABBR = {"c": "common", "u": "uncommon", "r": "rare", "m": "mythic", "s": "special",
                "b": "bonus"}

_NUMERIC_RE = r"^-?[0-9]+(\.[0-9]+)?$"

# Scryfall's is:hybrid / is:phyrexian. Braces only ever wrap mana symbols in mana_cost and
# oracle_text, so scoping the match to {...} keeps other slashes (e.g. the " // " face
# separator in joined multi-faced text) from matching. A Phyrexian hybrid ({G/W/P}) counts
# as both, matching Scryfall — hence the lookahead: {X/P} is Phyrexian but NOT hybrid, while
# {X/Y} and {X/Y/P} are hybrid. Postgres ARE supports (?!…).
_HYBRID_SYMBOL_RE = r"\{[^}/]+/(?!P\})[^}/]+(?:/P)?\}"  # {W/U}, {2/W}, {G/W/P}, ...
_PHYREXIAN_SYMBOL_RE = r"\{[^}]*P\}"  # {P}, {2/P}, {W/P}, {G/W/P}, ...


# --- helpers ---------------------------------------------------------------

def _like_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


# A regex runs once per row inside Postgres, so its cost is the caller's to choose unless bounded.
MAX_REGEX_LENGTH = 256
# A whole run of backslashes up to a digit, swallowed greedily: the parity of the run says
# whether the last backslash is itself escaped. An odd run makes the digit a real back-reference
# (``\\\1``); an even one leaves it a literal after escaped backslashes (``\\1``). The parity is
# checked in code because counting the backslash pairs inside the pattern (`(?:\\\\)*`) is what
# the regex scanner flags as super-linear.
_BACKREF_RUN = re.compile(r"\\+[1-9]")


def _has_backreference(pattern: str) -> bool:
    return any(len(m.group()) % 2 == 0 for m in _BACKREF_RUN.finditer(pattern))


def _checked_regex(term: Term) -> str:
    pattern = term.value
    if len(pattern) > MAX_REGEX_LENGTH:
        raise SearchError(
            f"That regular expression is too long ({MAX_REGEX_LENGTH} characters max)."
        )
    if _has_backreference(pattern):
        # Back-references make matching exponential; nothing in card text needs them.
        raise SearchError("Back-references (\\1, \\2, …) are not supported in regular expressions.")
    return pattern


def _text_match(col, term: Term) -> ColumnElement:
    if term.regex:
        return col.op("~*")(_checked_regex(term))
    return col.ilike(f"%{_like_escape(term.value)}%", escape="\\")


def _as_float(term: Term) -> float:
    try:
        return float(term.value)
    except ValueError as exc:
        raise SearchError(f"“{term.field}” needs a number, got “{term.value}”.") from exc


def _comparator(term: Term) -> Callable:
    cmp = _COMPARATORS.get(term.op)
    if cmp is None:
        raise SearchError(f"Operator “{term.op}” is not valid for {term.field}.")
    return cmp


# --- field handlers --------------------------------------------------------

def _name(term: Term) -> ColumnElement:
    return _text_match(Card.name, term)


def _oracle(term: Term) -> ColumnElement:
    return _text_match(Card.oracle_text, term)


def _type(term: Term) -> ColumnElement:
    return _text_match(Card.type_line, term)


def _artist(term: Term) -> ColumnElement:
    return _text_match(Card.raw["artist"].astext, term)


def _watermark(term: Term) -> ColumnElement:
    return _text_match(Card.raw["watermark"].astext, term)


def _border(term: Term) -> ColumnElement:
    return Card.raw["border_color"].astext == term.value.lower()


def _frame(term: Term) -> ColumnElement:
    return Card.raw["frame"].astext == term.value.lower()


def _set_type(term: Term) -> ColumnElement:
    return Card.raw["set_type"].astext == term.value.lower()


def _stamp(term: Term) -> ColumnElement:
    return Card.raw["security_stamp"].astext == term.value.lower()


def _game(term: Term) -> ColumnElement:
    # Card.raw["games"] is a JSON array like ["paper", "mtgo", "arena"].
    return Card.raw["games"].contains([term.value.lower()])


def _mana(term: Term) -> ColumnElement:
    # Approximate m:: require the cost to contain each requested symbol.
    raw = term.value.lower()
    symbols = [s for s in raw.replace("{", " ").replace("}", " ").split() if s] or [raw]
    return and_(*[Card.mana_cost.ilike(f"%{{{_like_escape(s)}}}%", escape="\\") for s in symbols])


def _color_clause(col, term: Term) -> ColumnElement:
    try:
        letters, special = parse_colors(term.value)
    except ColorParseError as exc:
        raise SearchError(str(exc)) from exc

    size = func.coalesce(func.array_length(col, 1), 0)
    if special == "colorless":
        return size == 0
    if special == "multicolor":
        return size >= 2

    wanted = sorted(letter.upper() for letter in letters)  # Scryfall stores WUBRG uppercase
    contains = col.contains(wanted)       # @>  has all requested
    contained = col.contained_by(wanted)  # <@  has only requested
    n = len(wanted)
    op = term.op
    if op in (":", ">="):
        return contains
    if op == "=":
        return and_(contains, contained)
    if op == "!=":
        return not_(and_(contains, contained))
    if op == "<=":
        return contained
    if op == ">":
        return and_(contains, size > n)
    if op == "<":
        return and_(contained, size < n)
    raise SearchError(f"Operator “{op}” is not valid for {term.field}.")  # pragma: no cover


def _color(term: Term) -> ColumnElement:
    return _color_clause(Card.colors, term)


def _identity(term: Term) -> ColumnElement:
    return _color_clause(Card.color_identity, term)


def _numeric_col(col, term: Term) -> ColumnElement:
    return _comparator(term)(col, _as_float(term))


def _mv(term: Term) -> ColumnElement:
    return _numeric_col(Card.cmc, term)


def _string_numeric(col, term: Term) -> ColumnElement:
    # power/toughness/loyalty are stored as text (may be '*'); guard before casting.
    guard = col.op("~")(_NUMERIC_RE)
    return and_(guard, _comparator(term)(cast(col, Float), _as_float(term)))


def _power(term: Term) -> ColumnElement:
    return _string_numeric(Card.power, term)


def _toughness(term: Term) -> ColumnElement:
    return _string_numeric(Card.toughness, term)


def _loyalty(term: Term) -> ColumnElement:
    return _string_numeric(Card.loyalty, term)


def _rarity(term: Term) -> ColumnElement:
    raw = term.value.lower()
    name = _RARITY_ABBR.get(raw, raw)
    if name not in _RARITY_RANK:
        raise SearchError(f"Unknown rarity “{term.value}”.")
    if term.op in (":", "="):
        return Card.rarity == name
    if term.op == "!=":
        return Card.rarity != name
    cmp = _comparator(term)
    target = _RARITY_RANK[name]
    allowed = [r for r, rank in _RARITY_RANK.items() if cmp(rank, target)]
    return Card.rarity.in_(allowed)


def _set(term: Term) -> ColumnElement:
    val = term.value.lower()
    return Card.set_code != val if term.op == "!=" else Card.set_code == val


def _cn(term: Term) -> ColumnElement:
    return Card.collector_number != term.value if term.op == "!=" \
        else Card.collector_number == term.value


def _layout(term: Term) -> ColumnElement:
    return Card.layout == term.value.lower()


def _keyword(term: Term) -> ColumnElement:
    joined = func.lower(func.array_to_string(Card.keywords, "\x1f"))
    return joined.like(f"%{_like_escape(term.value.lower())}%", escape="\\")


def _lang(term: Term, pair_mode: bool = False) -> ColumnElement:
    condition = term.value.lower()

    if pair_mode:
        return or_(
            Card.lang == condition,
            CollectionCard.language == condition,
        )
    else:
        return or_(
            Card.lang == condition,
            exists().where(
                and_(
                    CollectionCard.scryfall_id == Card.scryfall_id,
                    CollectionCard.language == condition,
                )
            ).correlate(Card),
        )


def _tag(term: Term, pair_mode: bool = False) -> ColumnElement:
    # Tags live on collection_card (owned stacks); match printings with a stack carrying the tag.
    condition = func.coalesce(
        CollectionCard.tags.contains([term.value.lower()]),
        False
    )

    if(pair_mode):
        return condition
    else:
        return Card.scryfall_id.in_(select(CollectionCard.scryfall_id).where(condition))



def _location(term: Term, pair_mode: bool = False) -> ColumnElement:
    # Physical storage location lives on collection_card; match printings with a stack there
    # Handle explicit type prefixed searches like "box:Library" that filter by exact label
    location_value = term.value.lower().strip('"\'')

    # Special case for "unfiled" - cards where CollectionCard.location is NULL
    if location_value == "unfiled":
        condition = CollectionCard.location.is_(None)

    elif location_value in LOCATION_TYPES:
        # A bare location kind (loc:binder, loc:"box") matches cards filed in *any* place of
        # that kind, rather than a place named "binder"/"box"/"deck".
        condition = exists().where(
            and_(
                CollectionCard.location == Location.id,
                Location.type == location_value,
            )
        )

    elif ":" in location_value:
        # Extract type from format like "box:Library"
        loc_type, loc_name = location_value.split(":", 1)
        loc_name = loc_name.strip('"\'')
        # Join Location Search Statement
        # Use EXISTS to properly handle subqueries that might return multiple rows
        condition = exists().where(
            and_(
                CollectionCard.location == Location.id,
                Location.type == loc_type,
                Location.foreign_id.in_(
                    select(Location.foreign_id)
                    .where(
                        Location.type == loc_type,
                        Location.id.in_(_find_location(loc_type, loc_name))
                    )
                )
            )
        )
    else:
        # Backwards compatibility with old style "Library" (string matching)
        # This approach is here for legacy reasons but creates ambiguous results!
        loc_name = location_value.strip('"\'')
        # Join Location Search Statement
        condition = CollectionCard.location.in_(union_all(
            *(_find_location(type_name, loc_name) for type_name in LOCATION_TYPES.keys())
        ))

    if(pair_mode):
        return condition
    else:
        return Card.scryfall_id.in_(select(CollectionCard.scryfall_id).where(condition))


# Aliases mapping an ``is:`` keyword to the underlying boolean flag on the raw Scryfall object,
# where the friendly spelling differs from Scryfall's field name.
_IS_FLAG_ALIASES = {
    "gamechanger": "game_changer",
    "game-changer": "game_changer",
}

_IS_LAYOUTS = {
    "doublesided": ["transform", "modal_dfc"],
    "split": ["split"],
    "flip": ["flip"],
    "transform": ["transform"],
    "modal_dfc": ["modal_dfc"],
    "mdfc": ["modal_dfc"],
    "dfc": ["transform", "modal_dfc"],
    "meld": ["meld"],
    "leveler": ["leveler"],
    "saga": ["saga"],
    "adventure": ["adventure"],
}


def _finish(finishes: tuple[str, ...], pair_mode: bool = False) -> ColumnElement:
    """Printings owned in any of the given finishes (normal/foil/etched)."""
    condition = func.lower(CollectionCard.finish).in_(finishes)
    if(pair_mode):
        return condition
    else:
        return Card.scryfall_id.in_(select(CollectionCard.scryfall_id).where(condition))


def _is(term: Term, pair_mode: bool = False) -> ColumnElement:
    val = term.value.lower()
    if val in _IS_LAYOUTS:
        return Card.layout.in_(_IS_LAYOUTS[val])
    if val == "graded":
        # Owned copies with grading metadata (#179).
        condition = CollectionCard.grade_company.isnot(None)
        if(pair_mode):
            return condition
        else:
            return Card.scryfall_id.in_(select(CollectionCard.scryfall_id).where(condition))
    if val in ("foil", "etched"):
        # scryme is collection-first: is:foil / is:etched mean "you own a copy in that finish",
        # not merely "this printing can be foil/etched". Etched is a kind of foil, so is:foil
        # includes etched copies while is:etched stays strict.
        return _finish(("foil", "etched") if val == "foil" else ("etched",), pair_mode)
    if val in ("hybrid", "phyrexian"):
        # Pure card predicate (like layout), so pair_mode is irrelevant. Scryfall scans both the
        # mana cost and the oracle text; _face_join already folds face costs into mana_cost with
        # " // ", so one regex covers multi-faced cards.
        pattern = _HYBRID_SYMBOL_RE if val == "hybrid" else _PHYREXIAN_SYMBOL_RE
        return or_(
            Card.mana_cost.op("~*")(pattern),
            Card.oracle_text.op("~*")(pattern),
        )
    # Fall back to a boolean flag on the raw card object (promo, reserved, reprint,
    # game_changer, ...); some keywords are aliased to Scryfall's underlying field name.
    return Card.raw[_IS_FLAG_ALIASES.get(val, val)].astext == "true"


def _format(term: Term) -> ColumnElement:
    fmt = term.value.lower()
    return Card.legalities[fmt].astext.in_(["legal", "restricted"])


def _price(key: str):
    def handler(term: Term) -> ColumnElement:
        col = cast(Card.prices[key].astext, Float)
        return and_(Card.prices[key].astext.isnot(None), _comparator(term)(col, _as_float(term)))
    return handler


def _year(term: Term) -> ColumnElement:
    try:
        year = int(term.value)
    except ValueError as exc:
        raise SearchError(f"“year” needs a 4-digit year, got “{term.value}”.") from exc
    return _comparator(term)(func.extract("year", Card.released_at), year)


def _date(term: Term) -> ColumnElement:
    try:
        when = datetime.date.fromisoformat(term.value)
    except ValueError as exc:
        raise SearchError(f"“date” needs YYYY-MM-DD, got “{term.value}”.") from exc
    return _comparator(term)(Card.released_at, when)


_HANDLERS: dict[str, Callable[[Term], ColumnElement]] = {
    "name": _name,
    "oracle": _oracle,
    "type": _type,
    "artist": _artist,
    "mana": _mana,
    "color": _color,
    "identity": _identity,
    "mv": _mv,
    "power": _power,
    "toughness": _toughness,
    "loyalty": _loyalty,
    "rarity": _rarity,
    "set": _set,
    "cn": _cn,
    "layout": _layout,
    "keyword": _keyword,
    "format": _format,
    "usd": _price("usd"),
    "eur": _price("eur"),
    "tix": _price("tix"),
    "year": _year,
    "date": _date,
    "watermark": _watermark,
    "border": _border,
    "frame": _frame,
    "set_type": _set_type,
    "stamp": _stamp,
    "game": _game,
}

# These functions are distinct from _HANDLERS because they support both Card
# and CollectionCard-based filtering
_PAIR_MODE_HANDLERS: dict[str, Callable[[Term, bool], ColumnElement]] = {
    "is": _is,
    "tag": _tag,
    "lang": _lang,
    "location": _location,
}


def compile_term(term: Term, pair_mode: bool = False) -> ColumnElement:
    handler = _HANDLERS.get(term.field)
    pair_handler = _PAIR_MODE_HANDLERS.get(term.field)
    # parser already rejects unknown fields
    if handler is None and pair_handler is None:  # pragma: no cover
        raise SearchError(f"Unknown filter “{term.field}”.")
    if term.regex and term.field not in ("name", "oracle", "type", "artist", "watermark"):
        raise SearchError(f"Regex is not supported for “{term.field}”.")
    if handler is not None:
        return handler(term)
    elif pair_handler is not None:
        return pair_handler(term, pair_mode)
    raise SearchError("Impossible error.")


def compile_node(node: Node, *args, **kwargs) -> ColumnElement:
    if isinstance(node, Term):
        return compile_term(node, *args, **kwargs)
    if isinstance(node, Not):
        return not_(compile_node(node.operand, *args, **kwargs))
    if isinstance(node, And):
        return and_(*[compile_node(n, *args, **kwargs) for n in node.operands])
    if isinstance(node, Or):
        return or_(*[compile_node(n, *args, **kwargs) for n in node.operands])
    raise SearchError("Malformed query.")  # pragma: no cover
