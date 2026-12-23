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
        slug = escape('mana-tooltip-'+re.sub(r'[^a-z0-9]+', '-', label.lower()).strip('-'))
        if(m.group(1)=='T'):
            tooltip="Tap this permanent"
        elif(m.group(1)=='W'):
            tooltip="One white mana"
        elif(m.group(1)=='U'):
            tooltip="One blue mana"
        elif(m.group(1)=='R'):
            tooltip="One red mana"
        elif(m.group(1)=='B'):
            tooltip="One black mana"
        elif(m.group(1)=='G'):
            tooltip="One green mana"
        elif(m.group(1)=='C'):
            tooltip="One colorless mana"
        elif(m.group(1).isdigit()):
            tooltip=m.group(1)+" generic mana"
        elif(m.group(1)=='X'):
            tooltip="X generic mana"
        else:
            tooltip=label
        if _SAFE_CLASS.fullmatch(cls):
            parts.append(
                f'<span class="group/manasymbol relative inline-block">'
                f'<abbr class="ms ms-{cls} ms-cost" role="img" aria-describedby="{slug}">'
                f' {label}</abbr>'
                f'<span id="{slug}" class="pointer-events-none absolute -top-9 left-1/2'
                f' -translate-x-1/2 whitespace-nowrap rounded-lg'
                f' bg-black px-2.5 py-1 text-xs text-white opacity-0 '
                f' transition group-hover/manasymbol:opacity-100 text-center" role="tooltip">'
                f'{tooltip}</span></span>'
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
    collector_number: str | None = None,
    _class: str = ""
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
    slug = 'set-symbol-tooltip-'+re.sub(r'[^a-z0-9]+', '-', label.lower()).strip('-')
    return Markup(
        f'<span class="group/setsymbol relative inline-flex">'
        f'<i class="ss ss-{code}{rar_cls}{' '+_class if _class else ''}" role="img"'
        f' aria-describedby="{slug}"></i>'
        f'<span id="{slug}" class="pointer-events-none absolute -top-9 left-1/2 -translate-x-1/2'
        f' rounded-lg bg-black px-2.5 py-1 text-xs text-white opacity-0 min-w-24'
        f' transition group-hover/setsymbol:opacity-100 text-center" role="tooltip">{label}</span>'
        f'</span>'
    )


def finish_badge(
    value: str | None = "",
    return_default_value: bool = False,
    no_bg:bool = False,
    show_label:Literal["auto", "never", "always"] = 'auto',
    padding:str='px-2 py-0.5',
    text_size:str=''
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
            f'<span class="rounded-full{'' if no_bg else ' foil-chip'} {padding} {text_size}'
            f' font-semibold leading-none" title="Foil Finish">✦<span class="{label_calss}">'
            f' Foil</span></span>'
        )
    elif value=='etched':
        return Markup(
            f'<span class="rounded-full{'' if no_bg else ' etched-chip'} {padding} {text_size}'
            f' font-semibold leading-none" title="Etched Finish">❖<span class="{label_calss}">'
            f' Etched</span></span>'
        )
    elif value is None or not return_default_value:
        return Markup("")
    elif value=='normal':
        return Markup(
            f'<span class="rounded-full{'' if no_bg else ' bg-bg'} {padding} {text_size}'
            f' font-semibold leading-none" title="Normal Finish">◆<span class="{label_calss}">'
            f' Normal</span></span>'
        )
    return Markup(value)


def condition_badge(
    value: str | None = "",
    show_missing_condition: bool = False,
    size: str='h-2.5 w-2.5',
) -> Markup:
    """ Badge to show card condition inline. """
    if(value and (value.lower()=="nm" or value.lower()=="near_mint")):
        bg="bg-emerald-500"
    elif(value and (value.lower()=="lp" or value.lower()=="slightly_played")):
        bg="bg-amber-500"
    elif(value and (value.lower()=="mp" or value.lower()=="moderatly_played")):
        bg="bg-orange-500"
    elif(value and (value.lower()=="hp" or value.lower()=="heavily_played")):
        bg="bg-red-500"
    elif not show_missing_condition:
        return Markup("")
    else:
        return Markup('<i class="fa-solid fa-circle-question"></i>')
    return Markup(f'<span class="inline-block {size} shrink-0 rounded-full {bg}"'
                  f' leading-none aria-hidden="true"></span>')


def language_badge(
    value: str | None = "",
    show_system_language: bool = False,
    text_size: str | None = "",
    padding: str='px-1 py-0.5',
) -> Markup:
    """ Badge to show card language inline.
    show_system_language forces the badge even if value matches the system language."""
    if value=='' or value is None or (value=="en" and not show_system_language):
        return Markup("")

    return Markup(f'<span class="rounded bg-surface-3 {padding} font-bold '+
                  f'leading-none uppercase text-muted {text_size}">{value}</span>')



def pl_val(
    value: float | int,
    label: str,
    font: str = "font-bold",
) -> Markup:
    if value > 0:
         return Markup(f'<span class="text-green-500 {font} whitespace-nowrap">+ {label}</span>')
    elif value < 0:
        return Markup(f'<span class="text-red-500 {font} whitespace-nowrap">− {label}</span>')
    else:
        return Markup(f'<span>{label}</span>')
