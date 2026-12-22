"""Icons a box, binder or deck can wear in place of its kind's default (#462).

With a dozen decks every row in a location list starts with the same glyph. A place can pick its
own from the two icon fonts the app already vendors: Font Awesome, and the Mana font for colours,
guilds, clans and schools. Only a **key** from the table below is ever stored or rendered, so
nothing a client sends reaches a ``class`` attribute.
"""

from __future__ import annotations

DEFAULTS = {
    "box": "fa-solid fa-box",
    "binder": "fa-solid fa-book-open",
    "deck": "fa-solid fa-layer-group",
}
_FALLBACK = "fa-solid fa-location-dot"

_FA = {
    "Storage": [
        "box", "box-open", "boxes-stacked", "box-archive", "book", "book-open", "book-bookmark",
        "folder", "briefcase", "layer-group", "lock", "tag", "coins", "trophy", "flag", "star",
        "heart", "gem", "crown",
    ],
    "Themes": [
        "dragon", "skull", "ghost", "hat-wizard", "wand-sparkles", "scroll", "dungeon",
        "chess-rook", "shield-halved", "hand-fist", "hammer", "gears", "robot", "flask",
        "dice-d20", "feather", "paw", "fish", "spider", "bug", "anchor", "eye",
    ],
    "Elements": [
        "fire", "bolt", "leaf", "tree", "droplet", "snowflake", "mountain", "sun", "moon",
    ],
}
_MANA = {
    "Colours": [
        ("w", "White"), ("u", "Blue"), ("b", "Black"), ("r", "Red"), ("g", "Green"),
        ("c", "Colorless"),
    ],
    "Guilds": [
        (f"guild-{g}", g.title()) for g in (
            "azorius", "dimir", "rakdos", "gruul", "selesnya", "orzhov", "izzet", "golgari",
            "boros", "simic",
        )
    ],
    "Clans": [
        (f"clan-{c}", c.title()) for c in (
            "abzan", "jeskai", "sultai", "mardu", "temur", "ojutai", "silumgar", "kolaghan",
            "atarka", "dromoka",
        )
    ],
    "Schools": [
        (f"school-{s}", s.title()) for s in (
            "lorehold", "prismari", "quandrix", "silverquill", "witherbloom",
        )
    ],
}


def _build() -> tuple[dict[str, tuple[str, str]], list[tuple[str, list[str]]]]:
    icons: dict[str, tuple[str, str]] = {}
    groups: list[tuple[str, list[str]]] = []
    for group, names in _FA.items():
        keys = []
        for name in names:
            key = f"fa:{name}"
            icons[key] = (f"fa-solid fa-{name}", name.replace("-", " ").title())
            keys.append(key)
        groups.append((group, keys))
    for group, entries in _MANA.items():
        keys = []
        for name, label in entries:
            key = f"ms:{name}"
            # Colour pips get their coloured disc; the faction marks are plain glyphs.
            cost = " ms-cost" if group == "Colours" else ""
            icons[key] = (f"ms ms-{name}{cost}", label)
            keys.append(key)
        groups.append((group, keys))
    return icons, groups


#: key -> (CSS classes, label)
ICONS, GROUPS = _build()


def normalize(key: str | None) -> str | None:
    """*key* when it names a known icon, else ``None`` (which means "the kind's default")."""
    key = (key or "").strip()
    return key if key in ICONS else None


def icon_class(kind: str | None, key: str | None = None) -> str:
    """CSS classes for a place of *kind* wearing the icon *key* (or its kind's default)."""
    chosen = ICONS.get(key or "")
    return chosen[0] if chosen else DEFAULTS.get(kind or "", _FALLBACK)


def picker_groups() -> list[tuple[str, list[tuple[str, str, str]]]]:
    """``[(group, [(key, classes, label), ...]), ...]`` for the picker, in display order."""
    return [(group, [(key, *ICONS[key]) for key in keys]) for group, keys in GROUPS]
