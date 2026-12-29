"""ForkOps display number formatting matching design-system/02-type.md and format.js.

Formatting only. Never derives a business metric; pass values already computed by ForkOps.
"""

from __future__ import annotations

import re
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal

MINUS = "\u2212"  # True mathematical minus (−), never hyphen-minus (-).

_BAND_K_RE = re.compile(r"(\d)k\b")
_ISO_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")

CURRENCY_SYMBOLS: dict[str, str] = {
    "USD": "$",
    "EUR": "€",
    "GBP": "£",
    "CAD": "CA$",
    "AUD": "A$",
    "NZD": "NZ$",
    "JPY": "¥",
    "CHF": "CHF ",
}

_CURRENCY_CODE: ContextVar[str | None] = ContextVar("forkops_currency_code", default=None)


def currency_symbol(currency_code: str | None = None) -> str:
    """Resolve display currency prefix for an ISO 4217 currency code (defaults to '$')."""
    raw = currency_code if currency_code is not None else _CURRENCY_CODE.get()
    if not isinstance(raw, str) or not raw.strip():
        return "$"
    code = raw.strip().upper()
    if code in CURRENCY_SYMBOLS:
        return CURRENCY_SYMBOLS[code]
    if _ISO_CURRENCY_RE.fullmatch(code):
        return f"{code} "
    return "$"


@contextmanager
def currency_context(currency_code: str | None):
    """Temporarily bind default currency_code for nested display formatting calls."""
    token = _CURRENCY_CODE.set(currency_code)
    try:
        yield
    finally:
        _CURRENCY_CODE.reset(token)


def _dec(value) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return value if value.is_finite() else None
    try:
        d = Decimal(str(value))
    except Exception:
        return None
    return d if d.is_finite() else None


def _round_half_up(value: Decimal, digits: int) -> Decimal:
    q = Decimal(1) if digits <= 0 else Decimal(10) ** (-digits)
    return value.quantize(q, rounding=ROUND_HALF_UP)


def money(value, *, exact: bool = False, unit: str | None = None, currency_code: str | None = None) -> str:
    """Display money: exact under 10K; otherwise 3 significant figures with K/M/B.

    Pass ``exact=True`` for tables, drill-down rows, and tie-out totals.
    Pass ``unit="M"`` (or ``"K"`` / ``"B"``) to align compared values in one sentence.
    Pass ``currency_code`` (e.g. ``"EUR"``, ``"GBP"``) or bind via ``currency_context``.
    """
    d = _dec(value)
    if d is None:
        return "Unavailable"
    sym = currency_symbol(currency_code)
    if d == 0:
        if unit == "M":
            return f"{sym}0.00M"
        if unit == "K":
            return f"{sym}0K"
        if unit == "B":
            return f"{sym}0.00B"
        return f"{sym}0"
    sign = MINUS if d < 0 else ""
    a = abs(d)
    if exact or (a < Decimal(10_000) and unit is None):
        rounded = int(_round_half_up(a, 0))
        if rounded == 0:
            return f"{sym}0"
        return f"{sign}{sym}{rounded:,}"
    if unit is not None:
        div = {"K": Decimal(1_000), "M": Decimal(1_000_000), "B": Decimal(1_000_000_000)}[unit]
        digits = 0 if unit == "K" else 2
        r = _round_half_up(a / div, digits)
        return f"{sign}{sym}{r:.{digits}f}{unit}"
    for div, suf in (
        (Decimal(1_000), "K"),
        (Decimal(1_000_000), "M"),
        (Decimal(1_000_000_000), "B"),
    ):
        x = a / div
        if x >= Decimal(1000) and suf != "B":
            continue
        digits = 2 if x < Decimal(10) else 1 if x < Decimal(100) else 0
        r = _round_half_up(x, digits)
        if r >= Decimal(1000) and suf != "B":
            continue
        if r >= Decimal(100) and digits > 0:
            digits = 0
            r = _round_half_up(x, 0)
        elif r >= Decimal(10) and digits > 1:
            digits = 1
            r = _round_half_up(x, 1)
        return f"{sign}{sym}{r:.{digits}f}{suf}"
    return f"{sign}{sym}{int(_round_half_up(a, 0)):,}"


def signed_money(value, *, exact: bool = False, unit: str | None = None, currency_code: str | None = None) -> str:
    d = _dec(value)
    if d is None:
        return "Unavailable"
    if d == 0:
        return money(0, exact=exact, unit=unit, currency_code=currency_code)
    formatted = money(d, exact=exact, unit=unit, currency_code=currency_code)
    return ("+" + formatted) if d > 0 else formatted


def pct(value, *, signed: bool = False) -> str:
    d = _dec(value)
    if d is None:
        return "Unavailable"
    r = _round_half_up(abs(d), 1)
    if r == 0:
        return "0.0%"
    if signed:
        prefix = "+" if d > 0 else MINUS
    else:
        prefix = MINUS if d < 0 else ""
    return f"{prefix}{r:.1f}%"


def pts(value) -> str:
    d = _dec(value)
    if d is None:
        return "Unavailable"
    r = _round_half_up(abs(d), 1)
    if r == 0:
        return "0.0 pts"
    prefix = "+" if d > 0 else MINUS
    return f"{prefix}{r:.1f} pts"


def multiple(value, *, signed: bool = False) -> str:
    d = _dec(value)
    if d is None:
        return "Unavailable"
    r = _round_half_up(abs(d), 1)
    if r == 0:
        return "0.0x"
    if signed:
        prefix = "+" if d > 0 else MINUS
    else:
        prefix = MINUS if d < 0 else ""
    return f"{prefix}{r:.1f}x"


def count(value) -> str:
    d = _dec(value)
    if d is None:
        return "Unavailable"
    return f"{int(_round_half_up(d, 0)):,}"


def days_text(value) -> str:
    d = _dec(value)
    if d is None:
        return "Unavailable"
    rounded = int(_round_half_up(d, 0))
    return f"{rounded:,} {'day' if rounded == 1 else 'days'}"


def axis_money(value, *, currency_code: str | None = None) -> str:
    """Clean axis tick labels ($0, $20K, $1M, $4M) using uppercase K/M/B."""
    d = _dec(value)
    if d is None:
        return ""
    sym = currency_symbol(currency_code)
    if d == 0:
        return f"{sym}0"
    sign = MINUS if d < 0 else ""
    a = abs(d)
    if a >= Decimal(1_000_000_000):
        v = float(a / Decimal(1_000_000_000))
        return f"{sign}{sym}{v:g}B"
    if a >= Decimal(1_000_000):
        v = float(a / Decimal(1_000_000))
        return f"{sign}{sym}{v:g}M"
    if a >= Decimal(1_000):
        v = float(a / Decimal(1_000))
        return f"{sign}{sym}{v:g}K"
    return f"{sign}{sym}{float(a):g}"


def deal_size_label(label: str, *, currency_code: str | None = None) -> str:
    """Normalize deal-size band labels to uppercase K (e.g. '<$10k' -> '<$10K')."""
    if not isinstance(label, str):
        return str(label)
    normalized = _BAND_K_RE.sub(r"\1K", label)
    sym = currency_symbol(currency_code)
    if sym != "$":
        normalized = normalized.replace("$", sym)
    return normalized


def short_date(iso_value: str | date | datetime | None, *, include_year: bool = True) -> str:
    if not iso_value:
        return "—"
    if isinstance(iso_value, datetime):
        d = iso_value.date()
    elif isinstance(iso_value, date):
        d = iso_value
    else:
        raw = str(iso_value).strip()
        if not raw:
            return "—"
        try:
            d = date.fromisoformat(raw[:10])
        except ValueError:
            return raw
    if include_year:
        return f"{d.strftime('%b')} {d.day}, {d.year}"
    return f"{d.strftime('%b')} {d.day}"


def short_date_range(start_iso: str, end_iso: str) -> str:
    s = date.fromisoformat(start_iso[:10])
    e = date.fromisoformat(end_iso[:10])
    if s.year == e.year:
        return f"{s.strftime('%b')} {s.day} – {e.strftime('%b')} {e.day}"
    return f"{short_date(s)} – {short_date(e)}"


def same_unit_pair(a, b) -> str | None:
    """Return a shared unit ('M' or 'K') when comparing two dollar amounts in one sentence."""
    da, db = _dec(a), _dec(b)
    if da is None or db is None:
        return None
    peak = max(abs(da), abs(db))
    if peak >= Decimal(1_000_000):
        return "M"
    if peak >= Decimal(10_000):
        return "K"
    return None
