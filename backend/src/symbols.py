"""Render Scryfall symbol tokens as Mana/Keyrune icon-font markup.

Scryfall mana costs and oracle text embed symbols as ``{...}`` tokens (e.g. ``{2}{W}{U}``,
``{T}``, ``{W/U}``, ``{G/P}``). The vendored Mana font (``static/vendor/mana``) renders these via
``<i class="ms ms-...">`` classes. Set symbols use the Keyrune font (``ss ss-<set> ss-<rarity>``).

These produce HTML, so the non-symbol text is escaped and the result is marked safe; the Jinja
filters are registered in ``templating``.
"""

from __future__ import annotations

import re
from typing import Literal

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


def set_symbol(
    set_code: str | None,
    rarity: str | None = None,
    collector_number: str | None = None
) -> Markup:
    """Keyrune set symbol for *set_code*, tinted by *rarity* when known."""
    if not set_code:
        return Markup("")
    code = escape(set_code.lower())
    rar = (rarity or "").lower()
    rar_cls = f" ss-{rar}" if rar in _RARITIES else ""
    label = escape(set_code.upper())
    if(collector_number):
        label += ' • #'+escape(collector_number)
    if(rarity):
        label += ' • '+escape(rarity.upper())
    return Markup(
        f'<i class="ss ss-{code}{rar_cls}" role="img" '
        f'aria-label="{label} set symbol" title="{label}"></i>'
    )


def finish_badge(
    value: str | None = "",
    return_default_value: bool = False,
    no_bg:bool = False,
    show_label:Literal["auto", "never", "always"] = 'auto',
    padding:str='px-2 py-0.5',
) -> Markup:
    """ Badge to show card finish inline. """
    if show_label=='never':
        label_calss = 'hidden'
    elif show_label=='always':
        label_calss = ''
    else: #auto
        label_calss = 'hidden md:inline'

    if value=='foil':
        return Markup(
            f'<span class="rounded-full{'' if no_bg else ' foil-chip'} {padding} font-semibold" title="Foil">✦<span class="{label_calss}"> Foil</span></span>'
        )
    elif value=='etched':
        return Markup(
            f'<span class="rounded-full{'' if no_bg else ' etched-chip'} {padding} font-semibold" title="Etched">❖<span class="{label_calss}"> Etched</span></span>'
        )
    elif value is None or not return_default_value:
        return Markup("")
    elif value=='normal':
        return Markup(
            f'<span class="rounded-full{'' if no_bg else ' bg-bg'} {padding} font-semibold" title="Normal">◆<span class="{label_calss}"> Normal</span></span>'
        )
    return Markup(value)



