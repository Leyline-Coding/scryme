"""Shared paths and the Jinja2 templates instance (avoids circular imports)."""

from datetime import UTC, date, datetime
from pathlib import Path

from babel.core import Locale
from babel.numbers import format_currency
from fastapi.templating import Jinja2Templates
from humanize import naturaldelta

from src import __version__
from src.card import linkify_type_line
from src.config import get_settings
from src.markdown import render_markdown
from src.sanitize import css_color, http_url
from src.symbols import (
    condition_badge,
    finish_badge,
    language_badge,
    mana_symbols,
    pl_val,
    set_symbol,
)
from src.update_check import available_update

BASE_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = BASE_DIR / "templates"
REUSABLES_DIR = TEMPLATES_DIR / "reusables"
STATIC_DIR = BASE_DIR / "static"


def _inject_prefs(request) -> dict:
    """Make the resolved appearance preferences + a writable flag available to every template (for
    base.html's pre-paint theme hydration, #203). Empty/writable=False when the prefs middleware
    didn't populate ``request.state.prefs`` — base.html then falls back to localStorage only."""
    state = getattr(request, "state", None)
    prefs = getattr(state, "prefs", None)
    if prefs is None:
        return {"theme_prefs": None, "prefs_writable": False, "theme_authoritative": False,
                 'currency': 'USD', "universal_filter": None}
    appearance = {
        "mode": prefs.mode, "palette": prefs.palette, "accent": prefs.accent,
        "foil_speed": prefs.foil_speed, "spin": prefs.spin, "spin_speed": prefs.spin_speed,
        "card_size": prefs.card_size,
    }
    writable = not get_settings().read_only
    # Server appearance wins over localStorage only when writable AND actually saved (a row exists),
    # so a fresh instance's defaults never overwrite an upgrading user's existing device theme.
    authoritative = writable and getattr(state, "prefs_saved", False)
    return {"theme_prefs": appearance, "prefs_writable": writable,
            "theme_authoritative": authoritative, 'currency': prefs.currency.upper(),
            # The filter in force for this request, wherever it came from (saved row or cookie),
            # so the settings field shows what /search applies (#469).
            "universal_filter": prefs.search_filter}


def currency_filter(value:float, currency="USD", locale="en_US", digits_only=False) -> str:
    if value is None:
        return ""
    if(digits_only):
        loc = Locale.parse(locale)
        pattern = loc.currency_formats["standard"].pattern
        # Remove the currency placeholder and trim leftover whitespace
        clean_pattern = pattern.replace("¤", "").strip()
        return format_currency(value, currency, format=clean_pattern, locale=loc)
    else:
        # Babel only knows upper-case ISO codes; ours are stored lower-case ("usd", "cad").
        return format_currency(value, str(currency).upper(), locale=locale)


def _humanize(_datetime:datetime | date, against_date:datetime | date | None = None) -> str:
    if type(_datetime) is datetime and (type(against_date) is datetime or against_date is None):
        diff = _datetime-(against_date or datetime.now(UTC))
    elif type(_datetime) is date and (type(against_date) is date or against_date is None):
        diff = _datetime-(against_date or date.today())
    ## a missmtach between _datetime and against_date types is a programnming error and should throw
    return naturaldelta(diff)+' ago'


templates = Jinja2Templates(directory=str(TEMPLATES_DIR), context_processors=[_inject_prefs])

# General purpose templates
templates.env.filters["currency_filter"] = currency_filter
templates.env.filters["humanize"] = _humanize
templates.env.filters["pl_val"] = pl_val

# Type line processing for making type lines clickable
templates.env.filters["linkify_type_line"] = linkify_type_line

# Render Scryfall {…} symbol tokens and set symbols via the vendored Mana/Keyrune fonts.
templates.env.filters["mana"] = mana_symbols
templates.env.globals["set_symbol"] = set_symbol

# Scryme reusable badges
templates.env.filters["condition_badge"] = condition_badge
templates.env.filters["finish_badge"] = finish_badge
templates.env.filters["language_badge"] = language_badge

# True only in the desktop app (SCRYME_LAN_GUARD) — gates the "Share on LAN" affordance.
templates.env.globals["lan_available"] = lambda: get_settings().lan_guard
# False when SCRYME_SCANNER_ENABLED=false — hides the links to the card scanner (/scan).
templates.env.globals["scanner_available"] = lambda: get_settings().scanner_enabled
# True when SCRYME_READ_ONLY=true — the global mobile nav (_mobile_menu.html, included by
# base.html on every page) uses it to hide write actions; most routes also pass a per-page
# `read_only` context var, but the nav must work everywhere.
templates.env.globals["read_only_mode"] = lambda: get_settings().read_only
# The "a newer version is available" notice for self-hosted installs (#520), or None. Rendered by
# _update_notice.html on the Settings and Status pages.
templates.env.globals["update_notice"] = available_update
# Shown in the footer for quick reference.
templates.env.globals["app_version"] = __version__

templates.env.filters["markdown"] = render_markdown

# Allowlist filters for values that land in a CSS / URL context, where autoescape is not enough.
templates.env.filters["css_color"] = css_color
templates.env.filters["http_url"] = http_url

# Reusables are compiled at import time, so they must come last: every filter and global above is
# available to them (e.g. deck_value.html formats with currency_filter).
if REUSABLES_DIR.exists() and REUSABLES_DIR.is_dir():
    jinja_env = templates.env
    for file in REUSABLES_DIR.iterdir():
        if file.is_file() and file.suffix in [".html", ".jinja", ".j2"]:
            jinja_env.globals[file.stem] = jinja_env.get_template(f"reusables/{file.name}").module
