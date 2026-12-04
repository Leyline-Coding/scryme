"""Render Scryfall symbol tokens as Mana/Keyrune icon-font markup.

Scryfall mana costs and oracle text embed symbols as ``{...}`` tokens (e.g. ``{2}{W}{U}``,
``{T}``, ``{W/U}``, ``{G/P}``). The vendored Mana font (``static/vendor/mana``) renders these via
``<i class="ms ms-...">`` classes. Set symbols use the Keyrune font (``ss ss-<set> ss-<rarity>``).

These produce HTML, so the non-symbol text is escaped and the result is marked safe; the Jinja
filters are registered in ``templating``.
"""

from __future__ import annotations

import re

from markupsafe import Markup, escape

_TOKEN = re.compile(r"\{([^}]+)\}")

# Tokens whose Mana class name isn't just the lowercased token with slashes removed.
_SPECIAL = {"T": "tap", "Q": "untap", "½": "half", "∞": "infinity"}

# A class-name fragment the Mana font could plausibly define, after normalisation: short and
# purely lowercase ASCII alphanumerics ({W/U/P} -> wup, {1000000} -> 1000000, {T} -> tap).
# Anything else is never written into the ``class`` attribute.
_SAFE_CLASS = re.compile(r"[a-z0-9]{1,16}")

_RARITIES = {"common", "uncommon", "rare", "mythic", "special", "timeshifted"}


def _mana_class(inner: str) -> str:
    key = inner.strip()
    if key in _SPECIAL:
        return _SPECIAL[key]
    # {W}->w, {2}->2, {W/U}->wu, {2/W}->2w, {G/P}->gp
    return key.lower().replace("/", "")


def mana_symbols(text: str | None) -> Markup:
    """Replace ``{...}`` symbol tokens in *text* with Mana-font markup; escape the rest."""
    if not text:
        return Markup("")
    parts: list[str] = []
    last = 0
    for m in _TOKEN.finditer(text):
        parts.append(str(escape(text[last : m.start()])))
        cls = _mana_class(m.group(1))
        label = escape(m.group(0))
        if _SAFE_CLASS.fullmatch(cls):
            parts.append(
                f'<i class="ms ms-{cls} ms-cost" role="img" aria-label="{label}" '
                f'title="{label}"></i>'
            )
        else:
            # Not something that can name a Mana-font glyph (and not safe inside an attribute):
            # show the braces and their contents as the literal text they are.
            parts.append(str(label))
        last = m.end()
    parts.append(str(escape(text[last:])))
    return Markup("".join(parts))


def set_symbol(set_code: str | None, rarity: str | None = None) -> Markup:
    """Keyrune set symbol for *set_code*, tinted by *rarity* when known."""
    if not set_code:
        return Markup("")
    code = escape(set_code.lower())
    rar = (rarity or "").lower()
    rar_cls = f" ss-{rar}" if rar in _RARITIES else ""
    label = escape(set_code.upper())
    if(rarity):
        label += ' • '+escape(rarity.upper())
    return Markup(
        f'<i class="ss ss-{code}{rar_cls}" role="img" '
        f'aria-label="{label} set symbol" title="{label}"></i>'
    )


def finish_badge(value: str | None = "", return_default_value: bool = False) -> Markup:
    """ Badge to show card finish inline. """
    if value=='foil':
        return Markup(
            '<span class="rounded-full foil-chip px-2 py-0.5 font-semibold">✦ Foil</span>'
        )
    elif value=='etched':
        return Markup(
            '<span class="rounded-full etched-chip px-2 py-0.5 font-semibold">❖ Etched</span>'
        )
    elif value is None or not return_default_value:
        return Markup("")
    return Markup(value)


def language_badge(value: str | None = "", show_system_language: bool = False) -> Markup:
    """ Badge to show card language inline.
    always_show forces the badge even if value matches the system language."""
    if value=='' or (value=="en" and not show_system_language):
        return Markup("")

    return Markup('<span class="rounded bg-surface-3 px-1 py-0.25 font-bold'+
                  f'uppercase text-muted">{value}</span>')


