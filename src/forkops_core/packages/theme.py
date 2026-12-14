"""Shared ForkOps theme presets, strict validation, and SVG palette remapping contract."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from forkops_core.packages.errors import PackageError

DEFAULT_PRESET = "forkops"

COLOR_TOKENS: tuple[str, ...] = (
    "ink",
    "muted",
    "ghost",
    "grid",
    "line",
    "surface",
    "accent",
    "adverse",
)

COLOR_OVERRIDE_FIELDS: tuple[str, ...] = (
    "accent",
    "ink",
    "muted",
    "surface",
    "adverse",
)

THEME_FIELDS: tuple[str, ...] = (
    "preset",
    "accent",
    "ink",
    "muted",
    "surface",
    "adverse",
    "brand_name",
    "subtitle",
    "logo_data_uri",
)
THEME_FIELD_SET: frozenset[str] = frozenset(THEME_FIELDS)

MAX_BRAND_NAME_CHARS = 64
MAX_SUBTITLE_CHARS = 120
MAX_LOGO_DATA_URI_CHARS = 65_536

HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}\Z", re.ASCII)
LOGO_DATA_URI_RE = re.compile(
    r"^data:image/(png|jpeg|webp);base64,[A-Za-z0-9+/]+=*\Z",
    re.ASCII,
)

# Eight accessible, curated light-mode palettes. "forkops" (warm stone canvas,
# near-black ink, semantic traffic-light verdicts only) is the default; legacy
# presets remain selectable for existing workspace forks.
THEME_PRESETS: dict[str, dict[str, str]] = {
    "forkops": {
        "label": "ForkOps",
        "ink": "#0c0e12",
        "muted": "#5c5f66",
        "ghost": "#888b91",
        "grid": "#e7e5df",
        "line": "#d6d3cb",
        "surface": "#f6f5f1",
        "accent": "#0c0e12",
        "adverse": "#be260b",
    },
    "clarity": {
        "label": "Clarity",
        "ink": "#323130",
        "muted": "#605e5c",
        "ghost": "#c8c6c4",
        "grid": "#edebe9",
        "line": "#e1dfdd",
        "surface": "#f3f2f1",
        "accent": "#0078d4",
        "adverse": "#d13438",
    },
    "olive": {
        "label": "Olive",
        "ink": "#18231d",
        "muted": "#68716c",
        "ghost": "#cbd1cd",
        "grid": "#e8ece8",
        "line": "#e8ece8",
        "surface": "#f5f7f3",
        "accent": "#587a28",
        "adverse": "#b44a3a",
    },
    "navy": {
        "label": "Navy",
        "ink": "#0f172a",
        "muted": "#526072",
        "ghost": "#cbd5e1",
        "grid": "#e2e8f0",
        "line": "#e2e8f0",
        "surface": "#f1f5f9",
        "accent": "#0f4c81",
        "adverse": "#b91c1c",
    },
    "indigo": {
        "label": "Indigo",
        "ink": "#1e1b4b",
        "muted": "#5b5a7a",
        "ghost": "#c7d2fe",
        "grid": "#e5e7f5",
        "line": "#e5e7f5",
        "surface": "#f5f3ff",
        "accent": "#4338ca",
        "adverse": "#be123c",
    },
    "emerald": {
        "label": "Emerald",
        "ink": "#0f2922",
        "muted": "#516a64",
        "ghost": "#bdd6d0",
        "grid": "#dfece9",
        "line": "#dfece9",
        "surface": "#f0fdfa",
        "accent": "#0f766e",
        "adverse": "#b44a3a",
    },
    "terracotta": {
        "label": "Terracotta",
        "ink": "#231917",
        "muted": "#6f615d",
        "ghost": "#d9cdc8",
        "grid": "#ede5e1",
        "line": "#ede5e1",
        "surface": "#faf5f2",
        "accent": "#b8502c",
        "adverse": "#9f1239",
    },
    "charcoal": {
        "label": "Charcoal",
        "ink": "#171717",
        "muted": "#595959",
        "ghost": "#cccccc",
        "grid": "#e5e5e5",
        "line": "#e5e5e5",
        "surface": "#f5f5f5",
        "accent": "#262626",
        "adverse": "#b91c1c",
    },
}

# Maps the canonical server-emitted SVG chart palette (the historical olive hex
# values, kept stable as token keys) to semantic theme tokens so UI renderers can
# remap chart strokes and fills to the active theme, whichever preset is default.
DEFAULT_HEX_TO_TOKEN: dict[str, str] = {
    "#18231d": "ink",
    "#68716c": "muted",
    "#cbd1cd": "ghost",
    "#e8ece8": "grid",
    "#587a28": "accent",
    "#b44a3a": "adverse",
    "white": "white",
}


def _has_control_char(text: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in text)


def _clean_theme_text(value: Any, *, field: str, max_len: int) -> str:
    if not isinstance(value, str):
        raise PackageError(f"theme.{field} must be a string")
    if _has_control_char(value):
        raise PackageError(f"theme.{field} contains disallowed control characters")
    cleaned = value.strip()
    if not cleaned:
        raise PackageError(f"theme.{field} must be non-empty")
    if len(cleaned) > max_len:
        raise PackageError(f"theme.{field} must be at most {max_len} characters")
    return cleaned


def validate_theme(raw: Any) -> dict[str, Any] | None:
    """Validate and canonicalize an optional Package v2 theme specification."""
    if raw is None:
        return None
    if not isinstance(raw, Mapping):
        raise PackageError("theme must be an object")

    unknown = sorted(set(raw.keys()) - THEME_FIELD_SET)
    if unknown:
        raise PackageError(
            f"Unknown theme field(s): {', '.join(unknown)}; allowed: {', '.join(sorted(THEME_FIELD_SET))}"
        )

    canonical: dict[str, Any] = {}

    if raw.get("preset") is not None:
        preset = raw["preset"]
        if not isinstance(preset, str) or preset not in THEME_PRESETS:
            raise PackageError(
                f"Unknown theme preset {preset!r}; allowed: {', '.join(THEME_PRESETS)}"
            )
        canonical["preset"] = preset

    for field in COLOR_OVERRIDE_FIELDS:
        val = raw.get(field)
        if val is None:
            continue
        if not isinstance(val, str) or _has_control_char(val) or not HEX_COLOR_RE.fullmatch(val):
            raise PackageError(
                f"theme.{field} must be a 6-digit hex color (e.g. #587a28)"
            )
        canonical[field] = val.lower()

    if raw.get("brand_name") is not None:
        canonical["brand_name"] = _clean_theme_text(
            raw["brand_name"],
            field="brand_name",
            max_len=MAX_BRAND_NAME_CHARS,
        )

    if raw.get("subtitle") is not None:
        canonical["subtitle"] = _clean_theme_text(
            raw["subtitle"],
            field="subtitle",
            max_len=MAX_SUBTITLE_CHARS,
        )

    if raw.get("logo_data_uri") is not None:
        logo = raw["logo_data_uri"]
        if not isinstance(logo, str):
            raise PackageError("theme.logo_data_uri must be a string")
        if _has_control_char(logo):
            raise PackageError("theme.logo_data_uri contains disallowed control characters")
        if len(logo) > MAX_LOGO_DATA_URI_CHARS:
            raise PackageError(
                f"theme.logo_data_uri must be at most {MAX_LOGO_DATA_URI_CHARS} characters"
            )
        if not LOGO_DATA_URI_RE.fullmatch(logo):
            raise PackageError(
                "theme.logo_data_uri must be a base64 PNG, JPEG, or WebP data URI (SVG is not allowed)"
            )
        canonical["logo_data_uri"] = logo

    return canonical


def resolve_theme(raw: Any = None) -> dict[str, Any]:
    """Merge validated preset + color overrides onto defaults and build CSS custom properties."""
    validated = validate_theme(raw) or {}
    preset_name = validated.get("preset") or DEFAULT_PRESET
    base = THEME_PRESETS[preset_name]
    colors = {
        token: validated.get(token) or base[token]
        for token in COLOR_TOKENS
    }
    css_vars = {f"--{token}": value for token, value in colors.items()}
    return {
        "preset": preset_name,
        "colors": colors,
        "css_vars": css_vars,
        "brand_name": validated.get("brand_name"),
        "subtitle": validated.get("subtitle"),
        "logo_data_uri": validated.get("logo_data_uri"),
    }


def theme_presets_summary() -> dict[str, dict[str, str]]:
    """Return a copy of all curated theme presets for workspace discovery."""
    return {name: dict(palette) for name, palette in THEME_PRESETS.items()}


# Fixed semantic status & heatmap tokens (not remapped by presets).
STATUS_COLORS: dict[str, str] = {
    "positive": "#007240",
    "caution": "#ba8200",
    "target": "#0c0e12",
    "good": "#007240",
    "moderate": "#ba8200",
    "bad": "#be260b",
}

SEMANTIC_TOKENS: dict[str, str] = {
    "good": "#007240",
    "moderate": "#ba8200",
    "bad": "#be260b",
    "good-tint": "#d0f4db",
    "moderate-tint": "#ffe690",
    "bad-tint": "#ffddd9",
    "chip-lime": "#c6f135",
    "heat-1": "#b1ada6",
    "heat-2": "#8f8c84",
    "heat-3": "#6d6a63",
    "heat-4": "#4d4a43",
    "heat-5": "#2e2b25",
}
