"""Lazy server-supplied SVG geo packs for non-US geo_map blocks.

US states (Albers + tile/hex) are bundled client-side inside apps/mcp/ui/viz/*.
World, Europe, Canada, North America, APAC, and LATAM packs are served lazily
by the backend only when an active view declares a matching geo_map block.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from copy import deepcopy
from typing import Any

from forkops_core.packages.schema import extract_editorial_tag_refs, view_mode

CLIENT_BUNDLED_GEO_PACKS: frozenset[str] = frozenset({"us_states", "us", "us_states_hex"})

GEO_PACK_ALIASES: dict[str, str] = {
    "world_countries": "world",
    "global": "world",
    "eu": "europe",
    "emea": "europe",
    "ca_provinces": "canada",
    "ca": "canada",
    "na": "north_america",
    "asia_pacific": "apac",
    "asia": "apac",
    "latin_america": "latam",
    "south_america": "latam",
}


def _rect_path(cx: float, cy: float, w: float, h: float) -> str:
    x0 = round(cx - w / 2.0, 1)
    y0 = round(cy - h / 2.0, 1)
    x1 = round(cx + w / 2.0, 1)
    y1 = round(cy + h / 2.0, 1)
    return f"M{x0},{y0}L{x1},{y0}L{x1},{y1}L{x0},{y1}Z"


def _poly_path(pts: list[tuple[float, float]]) -> str:
    head = f"M{pts[0][0]},{pts[0][1]}"
    rest = "".join(f"L{x},{y}" for x, y in pts[1:])
    return f"{head}{rest}Z"


def _r(name: str, cx: float, cy: float, pts: list[tuple[float, float]] | None = None, *, w: float = 24.0, h: float = 18.0) -> dict[str, Any]:
    return {
        "name": name,
        "d": _poly_path(pts) if pts is not None else _rect_path(cx, cy, w, h),
        "cx": cx,
        "cy": cy,
    }


_WORLD_PACK: dict[str, Any] = {
    "viewBox": "0 0 1000 500",
    "regions": {
        # North America
        "CA": _r("Canada", 205.0, 110.0, [(95, 70), (290, 62), (325, 118), (275, 148), (115, 146)]),
        "US": _r("United States", 210.0, 185.0, [(118, 150), (295, 150), (305, 195), (255, 224), (130, 218)]),
        "MX": _r("Mexico", 190.0, 245.0, [(145, 222), (225, 224), (242, 262), (185, 268), (155, 246)]),
        # LATAM
        "CO": _r("Colombia", 268.0, 286.0, [(252, 272), (282, 272), (284, 300), (254, 300)]),
        "PE": _r("Peru", 264.0, 326.0, [(248, 304), (278, 306), (280, 348), (250, 344)]),
        "BR": _r("Brazil", 332.0, 342.0, [(286, 294), (378, 302), (382, 378), (320, 396), (288, 346)]),
        "CL": _r("Chile", 274.0, 404.0, [(264, 356), (284, 356), (282, 452), (266, 452)]),
        "AR": _r("Argentina", 304.0, 412.0, [(286, 368), (328, 372), (322, 454), (286, 454)]),
        # Europe
        "IS": _r("Iceland", 412.0, 96.0, w=26.0, h=14.0),
        "IE": _r("Ireland", 442.0, 142.0, w=14.0, h=16.0),
        "GB": _r("United Kingdom", 460.0, 140.0, [(452, 122), (470, 122), (472, 156), (450, 156)]),
        "PT": _r("Portugal", 450.0, 186.0, w=12.0, h=22.0),
        "ES": _r("Spain", 468.0, 186.0, [(456, 174), (484, 174), (482, 200), (456, 200)]),
        "FR": _r("France", 488.0, 162.0, [(474, 148), (504, 148), (504, 178), (474, 176)]),
        "BE": _r("Belgium", 494.0, 144.0, w=12.0, h=10.0),
        "NL": _r("Netherlands", 496.0, 134.0, w=12.0, h=10.0),
        "CH": _r("Switzerland", 506.0, 164.0, w=14.0, h=10.0),
        "DE": _r("Germany", 516.0, 146.0, [(504, 130), (530, 130), (530, 162), (504, 162)]),
        "IT": _r("Italy", 522.0, 182.0, [(508, 168), (534, 170), (538, 202), (512, 198)]),
        "AT": _r("Austria", 526.0, 162.0, w=16.0, h=10.0),
        "DK": _r("Denmark", 514.0, 118.0, w=14.0, h=12.0),
        "NO": _r("Norway", 512.0, 96.0, [(500, 74), (522, 72), (522, 114), (502, 114)]),
        "SE": _r("Sweden", 532.0, 98.0, [(522, 74), (542, 74), (542, 118), (524, 118)]),
        "FI": _r("Finland", 554.0, 94.0, [(544, 72), (566, 72), (566, 114), (544, 114)]),
        "PL": _r("Poland", 544.0, 144.0, [(532, 132), (558, 132), (558, 156), (532, 156)]),
        "CZ": _r("Czechia", 536.0, 156.0, w=14.0, h=10.0),
        "HU": _r("Hungary", 548.0, 166.0, w=14.0, h=10.0),
        "RO": _r("Romania", 564.0, 168.0, w=18.0, h=14.0),
        "GR": _r("Greece", 558.0, 192.0, w=16.0, h=18.0),
        "UA": _r("Ukraine", 580.0, 148.0, [(560, 134), (602, 134), (602, 162), (560, 162)]),
        "TR": _r("Turkey", 586.0, 190.0, [(566, 180), (608, 180), (608, 200), (566, 200)]),
        # EMEA / MENA / Africa
        "IL": _r("Israel", 596.0, 218.0, w=10.0, h=16.0),
        "EG": _r("Egypt", 574.0, 232.0, w=22.0, h=22.0),
        "SA": _r("Saudi Arabia", 618.0, 238.0, [(598, 220), (642, 222), (640, 258), (600, 254)]),
        "AE": _r("United Arab Emirates", 644.0, 238.0, w=14.0, h=12.0),
        "NG": _r("Nigeria", 518.0, 278.0, w=22.0, h=20.0),
        "KE": _r("Kenya", 596.0, 298.0, w=20.0, h=22.0),
        "ZA": _r("South Africa", 558.0, 386.0, [(536, 366), (580, 366), (576, 406), (540, 406)]),
        # APAC
        "IN": _r("India", 704.0, 240.0, [(682, 210), (728, 212), (714, 276), (690, 266)]),
        "CN": _r("China", 772.0, 186.0, [(714, 152), (826, 150), (824, 224), (722, 220)]),
        "TW": _r("Taiwan", 834.0, 224.0, w=10.0, h=16.0),
        "HK": _r("Hong Kong", 812.0, 228.0, w=10.0, h=10.0),
        "KR": _r("South Korea", 848.0, 188.0, w=14.0, h=18.0),
        "JP": _r("Japan", 876.0, 184.0, [(866, 160), (888, 160), (886, 210), (866, 206)]),
        "TH": _r("Thailand", 764.0, 264.0, w=18.0, h=24.0),
        "VN": _r("Vietnam", 784.0, 266.0, w=14.0, h=26.0),
        "MY": _r("Malaysia", 776.0, 296.0, w=22.0, h=12.0),
        "SG": _r("Singapore", 778.0, 310.0, w=10.0, h=10.0),
        "PH": _r("Philippines", 834.0, 266.0, w=16.0, h=26.0),
        "ID": _r("Indonesia", 808.0, 326.0, [(768, 316), (852, 316), (852, 336), (768, 336)]),
        "AU": _r("Australia", 848.0, 386.0, [(796, 354), (900, 354), (898, 422), (798, 418)]),
        "NZ": _r("New Zealand", 936.0, 424.0, [(924, 404), (948, 404), (946, 444), (924, 444)]),
    },
}

_EUROPE_PACK: dict[str, Any] = {
    "viewBox": "0 0 800 600",
    "regions": {
        "IS": _r("Iceland", 90.0, 82.0, w=68.0, h=38.0),
        "IE": _r("Ireland", 142.0, 248.0, w=42.0, h=52.0),
        "GB": _r("United Kingdom", 204.0, 238.0, [(172, 174), (234, 174), (242, 292), (172, 292)]),
        "PT": _r("Portugal", 136.0, 444.0, w=34.0, h=76.0),
        "ES": _r("Spain", 196.0, 446.0, [(156, 400), (256, 400), (250, 494), (156, 494)]),
        "FR": _r("France", 272.0, 354.0, [(216, 298), (326, 298), (326, 408), (222, 404)]),
        "BE": _r("Belgium", 296.0, 280.0, w=40.0, h=30.0),
        "NL": _r("Netherlands", 306.0, 244.0, w=42.0, h=36.0),
        "LU": _r("Luxembourg", 318.0, 298.0, w=20.0, h=20.0),
        "CH": _r("Switzerland", 342.0, 372.0, w=50.0, h=32.0),
        "DE": _r("Germany", 376.0, 282.0, [(328, 224), (424, 224), (424, 344), (332, 344)]),
        "AT": _r("Austria", 418.0, 362.0, w=68.0, h=36.0),
        "IT": _r("Italy", 396.0, 446.0, [(352, 392), (434, 396), (446, 512), (370, 504)]),
        "DK": _r("Denmark", 364.0, 190.0, w=44.0, h=38.0),
        "NO": _r("Norway", 360.0, 114.0, [(320, 44), (394, 44), (394, 172), (324, 172)]),
        "SE": _r("Sweden", 430.0, 122.0, [(396, 46), (464, 46), (464, 188), (398, 188)]),
        "FI": _r("Finland", 514.0, 110.0, [(474, 42), (554, 42), (554, 176), (474, 176)]),
        "EE": _r("Estonia", 522.0, 198.0, w=46.0, h=26.0),
        "LV": _r("Latvia", 524.0, 228.0, w=50.0, h=26.0),
        "LT": _r("Lithuania", 520.0, 258.0, w=50.0, h=28.0),
        "PL": _r("Poland", 474.0, 286.0, [(428, 246), (522, 246), (522, 326), (428, 326)]),
        "CZ": _r("Czechia", 442.0, 336.0, w=54.0, h=28.0),
        "SK": _r("Slovakia", 488.0, 350.0, w=52.0, h=24.0),
        "HU": _r("Hungary", 494.0, 382.0, w=58.0, h=32.0),
        "SI": _r("Slovenia", 422.0, 402.0, w=34.0, h=22.0),
        "HR": _r("Croatia", 446.0, 424.0, w=44.0, h=28.0),
        "RO": _r("Romania", 554.0, 396.0, w=74.0, h=52.0),
        "BG": _r("Bulgaria", 564.0, 444.0, w=68.0, h=36.0),
        "GR": _r("Greece", 538.0, 504.0, w=62.0, h=64.0),
        "UA": _r("Ukraine", 616.0, 312.0, [(532, 260), (702, 260), (702, 366), (532, 366)]),
    },
}

_CANADA_PACK: dict[str, Any] = {
    "viewBox": "0 0 800 600",
    "regions": {
        "YT": _r("Yukon", 116.0, 174.0, w=74.0, h=116.0),
        "NT": _r("Northwest Territories", 218.0, 174.0, w=120.0, h=118.0),
        "NU": _r("Nunavut", 368.0, 168.0, w=164.0, h=144.0),
        "BC": _r("British Columbia", 136.0, 338.0, w=88.0, h=156.0),
        "AB": _r("Alberta", 224.0, 344.0, w=76.0, h=152.0),
        "SK": _r("Saskatchewan", 300.0, 352.0, w=68.0, h=144.0),
        "MB": _r("Manitoba", 374.0, 354.0, w=72.0, h=144.0),
        "ON": _r("Ontario", 468.0, 386.0, w=108.0, h=142.0),
        "QC": _r("Quebec", 576.0, 348.0, w=100.0, h=164.0),
        "NB": _r("New Brunswick", 650.0, 420.0, w=38.0, h=40.0),
        "PE": _r("Prince Edward Island", 688.0, 404.0, w=28.0, h=20.0),
        "NS": _r("Nova Scotia", 696.0, 434.0, w=42.0, h=36.0),
        "NL": _r("Newfoundland and Labrador", 692.0, 304.0, w=80.0, h=96.0),
    },
}

_NORTH_AMERICA_PACK: dict[str, Any] = {
    "viewBox": "0 0 800 600",
    "regions": {
        "CA": _r("Canada", 380.0, 150.0, [(110, 60), (650, 50), (680, 220), (130, 220)]),
        "US": _r("United States", 390.0, 320.0, [(140, 232), (640, 232), (650, 400), (150, 400)]),
        "MX": _r("Mexico", 330.0, 476.0, [(200, 412), (450, 412), (470, 540), (240, 540)]),
    },
}

_APAC_PACK: dict[str, Any] = {
    "viewBox": "0 0 800 600",
    "regions": {
        "IN": _r("India", 146.0, 228.0, w=116.0, h=138.0),
        "CN": _r("China", 338.0, 146.0, w=230.0, h=142.0),
        "TW": _r("Taiwan", 482.0, 210.0, w=26.0, h=40.0),
        "HK": _r("Hong Kong", 424.0, 228.0, w=24.0, h=22.0),
        "KR": _r("South Korea", 520.0, 144.0, w=34.0, h=46.0),
        "JP": _r("Japan", 594.0, 138.0, w=56.0, h=110.0),
        "TH": _r("Thailand", 276.0, 280.0, w=44.0, h=64.0),
        "VN": _r("Vietnam", 330.0, 286.0, w=36.0, h=70.0),
        "MY": _r("Malaysia", 308.0, 344.0, w=58.0, h=28.0),
        "SG": _r("Singapore", 312.0, 370.0, w=24.0, h=20.0),
        "PH": _r("Philippines", 470.0, 286.0, w=44.0, h=68.0),
        "ID": _r("Indonesia", 374.0, 402.0, w=180.0, h=42.0),
        "AU": _r("Australia", 512.0, 496.0, w=210.0, h=124.0),
        "NZ": _r("New Zealand", 696.0, 526.0, w=54.0, h=84.0),
    },
}

_LATAM_PACK: dict[str, Any] = {
    "viewBox": "0 0 600 700",
    "regions": {
        "MX": _r("Mexico", 148.0, 108.0, w=164.0, h=110.0),
        "CO": _r("Colombia", 276.0, 238.0, w=74.0, h=78.0),
        "PE": _r("Peru", 268.0, 344.0, w=72.0, h=108.0),
        "BR": _r("Brazil", 412.0, 378.0, w=190.0, h=206.0),
        "CL": _r("Chile", 282.0, 526.0, w=38.0, h=204.0),
        "AR": _r("Argentina", 346.0, 540.0, w=86.0, h=200.0),
    },
}

SUPPORTED_GEO_PACKS: dict[str, dict[str, Any]] = {
    "world": _WORLD_PACK,
    "europe": _EUROPE_PACK,
    "canada": _CANADA_PACK,
    "north_america": _NORTH_AMERICA_PACK,
    "apac": _APAC_PACK,
    "latam": _LATAM_PACK,
}


def normalize_geo_pack_name(name: str | None) -> str | None:
    """Normalize a geo_map block's `map` identifier to its canonical pack name."""
    if not isinstance(name, str):
        return None
    cleaned = name.strip().lower()
    if not cleaned:
        return None
    return GEO_PACK_ALIASES.get(cleaned, cleaned)


def get_geo_pack(name: str | None) -> dict[str, Any] | None:
    """Return a deep copy of a server-side geo pack, or None if client-bundled or unknown."""
    normalized = normalize_geo_pack_name(name)
    if normalized is None or normalized in CLIENT_BUNDLED_GEO_PACKS:
        return None
    pack = SUPPORTED_GEO_PACKS.get(normalized)
    return deepcopy(pack) if pack is not None else None


_JS_GEO_HINT_RE = re.compile(r"\b(?:geoMap|geo_map)\b")
_JS_MAP_PROP_RE = re.compile(r"""(?:['"]map['"]|\bmap)\s*:\s*['"]([a-zA-Z0-9_-]{1,32})['"]""")
_JS_LOAD_GEO_RE = re.compile(r"""\bonLoadGeoPack\s*\(\s*['"]([a-zA-Z0-9_-]{1,32})['"]""")


def _extract_js_geo_pack_names(js_text: Any) -> list[str]:
    """Extract static non-US map pack names referenced inside sandbox JS calling geoMap/geo_map."""
    if not isinstance(js_text, str) or not js_text.strip():
        return []
    if not _JS_GEO_HINT_RE.search(js_text) and "onLoadGeoPack" not in js_text:
        return []
    found: list[str] = []
    for regex in (_JS_MAP_PROP_RE, _JS_LOAD_GEO_RE):
        for match in regex.finditer(js_text):
            candidate = match.group(1).strip()
            if candidate and candidate not in found:
                found.append(candidate)
    return found


def collect_view_geo_packs(
    view: Mapping[str, Any] | None,
    *,
    requested_pack: str | None = None,
) -> dict[str, dict[str, Any]]:
    """Collect lazy non-US geo packs referenced by `geo_map` blocks, sandbox JS, `view.geo_packs`, or `requested_pack`."""
    packs: dict[str, dict[str, Any]] = {}

    def _add_pack(raw_name: Any) -> None:
        if not isinstance(raw_name, str) or not raw_name.strip():
            return
        pack_key = raw_name.strip()
        if pack_key in packs:
            return
        pack = get_geo_pack(pack_key)
        if pack is not None:
            packs[pack_key] = pack

    if isinstance(view, Mapping):
        raw_view_packs = view.get("geo_packs")
        if isinstance(raw_view_packs, Sequence) and not isinstance(raw_view_packs, (str, bytes)):
            for item in raw_view_packs:
                _add_pack(item)

        for name in _extract_js_geo_pack_names(view.get("js")):
            _add_pack(name)

        if view_mode(view) == "editorial":
            for name in extract_editorial_tag_refs(view.get("html"))["geo_packs"]:
                _add_pack(name)

        for blk in view.get("blocks") or []:
            if not isinstance(blk, Mapping):
                continue
            bkind = blk.get("kind")
            if bkind == "geo_map":
                _add_pack(blk.get("map"))
            elif bkind in {"custom_sandbox", "editorial_html"}:
                blk_packs = blk.get("geo_packs")
                if isinstance(blk_packs, Sequence) and not isinstance(blk_packs, (str, bytes)):
                    for item in blk_packs:
                        _add_pack(item)
                if bkind == "custom_sandbox":
                    for name in _extract_js_geo_pack_names(blk.get("js")):
                        _add_pack(name)
                else:
                    for name in extract_editorial_tag_refs(blk.get("html"))["geo_packs"]:
                        _add_pack(name)

    if requested_pack is not None:
        _add_pack(requested_pack)
    return packs
