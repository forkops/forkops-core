#!/usr/bin/env python3
"""Fairharbor realistic-layer seed helpers.

Imported by seed.fairharbor. New records are tagged forkops_realistic=true and must
never touch forkops_seed / forkops_fixture records or pipeline 999000100.
"""

from __future__ import annotations

import csv
import json
import os
import random
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = os.path.join(HERE, "state.json")
QUOTA_CSV = os.path.join(HERE, "quota_sheet_fairharbor.csv")
PROOF_MD = os.path.join(HERE, "proofwrite-results.md")
METRICS_PIPELINE_ID = "999000100"
AS_OF = date(2026, 11, 20)
TTM_START = date(2025, 11, 21)
HISTORY_START = date(2023, 11, 1)
RNG_SEED = 42
PROOF_PREFIX = "ZZZ Proofwrite Timestamps"
DEFAULT_PIPELINE = "default"
DEFAULT_OPEN_STAGE = "appointmentscheduled"
INTENDED_CREATE = date(2024, 6, 15)
INTENDED_ACTIVITY = date(2024, 6, 16)
INTENDED_CLOSE = date(2024, 9, 1)

EXISTING_USERS = [
    ("Alex", "Rivera", "alex@fairharbor.example", "Admin", None, "Leadership"),
    (
        "Maya",
        "Chen",
        "maya@fairharbor.example",
        "AE",
        "Nate Crowley",
        "East Sales",
    ),
    (
        "Sam",
        "Ortiz",
        "sam@fairharbor.example",
        "AE",
        "Nate Crowley",
        "East Sales",
    ),
    ("Jo", "Patel", "jo@fairharbor.example", "AE", "Nate Crowley", "East Sales"),
    (
        "Priya",
        "Raman",
        "priya@fairharbor.example",
        "AE",
        "Leila Okonkwo",
        "West Sales",
    ),
    (
        "Marcus",
        "Bell",
        "marcus@fairharbor.example",
        "AE",
        "Leila Okonkwo",
        "West Sales",
    ),
    (
        "Elena",
        "Rossi",
        "elena@fairharbor.example",
        "AE",
        "Leila Okonkwo",
        "West Sales",
    ),
]
NEW_USERS = [
    ("Dana", "Voss", "dana@fairharbor.example", "VP Sales", None, "Leadership"),
    (
        "Nate",
        "Crowley",
        "nate@fairharbor.example",
        "Manager",
        "Dana Voss",
        "East Sales",
    ),
    (
        "Leila",
        "Okonkwo",
        "leila@fairharbor.example",
        "Manager",
        "Dana Voss",
        "West Sales",
    ),
    (
        "Ellis",
        "Park",
        "ellis@fairharbor.example",
        "RevOps",
        "Dana Voss",
        "RevOps",
    ),
    (
        "Jordan",
        "Hale",
        "jordan@fairharbor.example",
        "AE",
        "Nate Crowley",
        "East Sales",
    ),
    (
        "Riley",
        "Nguyen",
        "riley@fairharbor.example",
        "AE",
        "Nate Crowley",
        "East Sales",
    ),
    (
        "Camila",
        "Duarte",
        "camila@fairharbor.example",
        "AE",
        "Nate Crowley",
        "East Sales",
    ),
    (
        "Owen",
        "Brooks",
        "owen@fairharbor.example",
        "AE",
        "Leila Okonkwo",
        "West Sales",
    ),
    (
        "Sofia",
        "Mensah",
        "sofia@fairharbor.example",
        "AE",
        "Leila Okonkwo",
        "West Sales",
    ),
    (
        "Theo",
        "Park",
        "theo@fairharbor.example",
        "AE",
        "Leila Okonkwo",
        "West Sales",
    ),
    (
        "Nina",
        "Kapoor",
        "nina@fairharbor.example",
        "SDR",
        "Nate Crowley",
        "East Sales",
    ),
    (
        "Ben",
        "Strauss",
        "ben@fairharbor.example",
        "SDR",
        "Nate Crowley",
        "East Sales",
    ),
    (
        "Aisha",
        "Coleman",
        "aisha@fairharbor.example",
        "SDR",
        "Nate Crowley",
        "East Sales",
    ),
    (
        "Luke",
        "Brennan",
        "luke@fairharbor.example",
        "SDR",
        "Nate Crowley",
        "East Sales",
    ),
    (
        "Harper",
        "Diaz",
        "harper@fairharbor.example",
        "SDR",
        "Leila Okonkwo",
        "West Sales",
    ),
    (
        "Malik",
        "Jensen",
        "malik@fairharbor.example",
        "SDR",
        "Leila Okonkwo",
        "West Sales",
    ),
    (
        "Quinn",
        "Farrell",
        "quinn@fairharbor.example",
        "SDR",
        "Leila Okonkwo",
        "West Sales",
    ),
    (
        "Yasmin",
        "Crowe",
        "yasmin@fairharbor.example",
        "SDR",
        "Leila Okonkwo",
        "West Sales",
    ),
    (
        "Hannah",
        "Cho",
        "hannah@fairharbor.example",
        "CS Manager",
        "Dana Voss",
        "Customer Success",
    ),
    (
        "Diego",
        "Alvarez",
        "diego@fairharbor.example",
        "CSM",
        "Hannah Cho",
        "Customer Success",
    ),
    (
        "Megan",
        "Walsh",
        "megan@fairharbor.example",
        "CSM",
        "Hannah Cho",
        "Customer Success",
    ),
    (
        "Farah",
        "Siddiqui",
        "farah@fairharbor.example",
        "CSM",
        "Hannah Cho",
        "Customer Success",
    ),
    (
        "Arun",
        "Mehta",
        "arun@fairharbor.example",
        "SE",
        "Nate Crowley",
        "East Sales",
    ),
    (
        "Brooke",
        "Lindstrom",
        "brooke@fairharbor.example",
        "SE",
        "Leila Okonkwo",
        "West Sales",
    ),
]
AES = [
    ("Maya Chen", "maya@fairharbor.example", "northeast", "mid_market"),
    ("Sam Ortiz", "sam@fairharbor.example", "mid_atlantic", "mid_market"),
    ("Jo Patel", "jo@fairharbor.example", "southeast", "mid_market"),
    ("Priya Raman", "priya@fairharbor.example", "midwest", "mid_market"),
    ("Marcus Bell", "marcus@fairharbor.example", "south_central", "mid_market"),
    ("Elena Rossi", "elena@fairharbor.example", "west_coast", "mid_market"),
    ("Jordan Hale", "jordan@fairharbor.example", "northeast", "commercial"),
    ("Riley Nguyen", "riley@fairharbor.example", "mid_atlantic", "commercial"),
    ("Camila Duarte", "camila@fairharbor.example", "southeast", "commercial"),
    ("Owen Brooks", "owen@fairharbor.example", "midwest", "commercial"),
    ("Sofia Mensah", "sofia@fairharbor.example", "south_central", "commercial"),
    ("Theo Park", "theo@fairharbor.example", "west_coast", "commercial"),
]
AE_QUOTA = {
    "Maya Chen": 1_650_000,
    "Sam Ortiz": 1_550_000,
    "Jo Patel": 1_350_000,
    "Priya Raman": 1_600_000,
    "Marcus Bell": 1_550_000,
    "Elena Rossi": 1_300_000,
    "Jordan Hale": 1_350_000,
    "Riley Nguyen": 1_300_000,
    "Camila Duarte": 1_250_000,
    "Owen Brooks": 1_350_000,
    "Sofia Mensah": 1_300_000,
    "Theo Park": 1_250_000,
}
AE_TTM = {
    "Maya Chen": 1_570_000,
    "Sam Ortiz": 1_410_000,
    "Jo Patel": 1_080_000,
    "Priya Raman": 1_630_000,
    "Marcus Bell": 1_450_000,
    "Elena Rossi": 1_090_000,
    "Jordan Hale": 1_200_000,
    "Riley Nguyen": 1_150_000,
    "Camila Duarte": 1_050_000,
    "Owen Brooks": 1_220_000,
    "Sofia Mensah": 1_140_000,
    "Theo Park": 1_010_000,
}
TTM_MONTHS = [
    (date(2025, 11, 21), date(2025, 11, 30), 480_000, "2025-11"),
    (date(2025, 12, 1), date(2025, 12, 31), 1_050_000, "2025-12"),
    (date(2026, 1, 1), date(2026, 1, 31), 920_000, "2026-01"),
    (date(2026, 2, 1), date(2026, 2, 28), 1_050_000, "2026-02"),
    (date(2026, 3, 1), date(2026, 3, 31), 1_180_000, "2026-03"),
    (date(2026, 4, 1), date(2026, 4, 30), 1_120_000, "2026-04"),
    (date(2026, 5, 1), date(2026, 5, 31), 1_240_000, "2026-05"),
    (date(2026, 6, 1), date(2026, 6, 30), 1_350_000, "2026-06"),
    (date(2026, 7, 1), date(2026, 7, 31), 1_280_000, "2026-07"),
    (date(2026, 8, 1), date(2026, 8, 31), 1_320_000, "2026-08"),
    (date(2026, 9, 1), date(2026, 9, 30), 1_410_000, "2026-09"),
    (date(2026, 10, 1), date(2026, 10, 31), 1_480_000, "2026-10"),
    (date(2026, 11, 1), date(2026, 11, 20), 1_120_000, "2026-11"),
]
BAND_AMOUNTS = {
    "lt_10k": [7500] * 80,
    "10_25k": [18750] * 128,
    "25_50k": [38000] * 150,
    "50_100k": [68000] * 60 + [70000] * 6,
    "100k_plus": [120000] * 15,
}
PIPE_WIN_RATE = {"new_business": 0.30, "expansion": 0.52}
OPEN_SLICES = [
    (
        date(2026, 11, 21),
        date(2027, 1, 31),
        10_140_000,
        250,
        "FY27 Q4",
        7_200_000,
        2_940_000,
    ),
    (date(2027, 2, 1), date(2027, 4, 30), 6_200_000, 160, "FY28 Q1", None, None),
    (date(2027, 5, 1), date(2027, 7, 31), 3_800_000, 110, "FY28 Q2", None, None),
]
HISTORY_WON = [
    (date(2023, 11, 1), date(2024, 1, 31), 1_850_000, "stub"),
    (date(2024, 2, 1), date(2025, 1, 31), 8_400_000, "FY25"),
    (date(2025, 2, 1), date(2025, 11, 20), 9_750_000, "FY26 pre-TTM"),
]
NB_STAGES = [
    ("Prospecting", "0.05", "false"),
    ("Discovery", "0.15", "false"),
    ("Qualification", "0.25", "false"),
    ("Demo / Solution", "0.40", "false"),
    ("Proposal", "0.55", "false"),
    ("Negotiation", "0.75", "false"),
    ("Verbal commit", "0.90", "false"),
    ("Closed won", "1.00", "true"),
    ("Closed lost", "0.00", "true"),
]
EXP_STAGES = [
    ("Renewal identified", "0.20", "false"),
    ("Expansion discovery", "0.35", "false"),
    ("Proposal", "0.60", "false"),
    ("Negotiation", "0.80", "false"),
    ("Closed won", "1.00", "true"),
    ("Closed lost", "0.00", "true"),
]
NB_OPEN = [
    "Prospecting",
    "Discovery",
    "Qualification",
    "Demo / Solution",
    "Proposal",
    "Negotiation",
    "Verbal commit",
]
NB_OPEN_W = [12, 18, 16, 18, 16, 12, 8]
EXP_OPEN = ["Renewal identified", "Expansion discovery", "Proposal", "Negotiation"]
EXP_OPEN_W = [25, 25, 30, 20]
PRODUCTS = [
    ("FH-CORE", "Fairharbor Platform"),
    ("FH-INS", "Fairharbor Insights"),
    ("FH-CON", "Fairharbor Connect"),
    ("FH-WF", "Fairharbor Workforce"),
    ("FH-CARE", "Fairharbor Care"),
]
INDUSTRIES = [
    "COMPUTER_SOFTWARE",
    "INFORMATION_TECHNOLOGY_AND_SERVICES",
    "LOGISTICS_AND_SUPPLY_CHAIN",
    "HOSPITAL_HEALTH_CARE",
    "FINANCIAL_SERVICES",
    "MACHINERY",
    "INDUSTRIAL_AUTOMATION",
    "MANAGEMENT_CONSULTING",
    "MARKETING_AND_ADVERTISING",
    "TRANSPORTATION_TRUCKING_RAILROAD",
    "WHOLESALE",
    "TELECOMMUNICATIONS",
    "INSURANCE",
    "OIL_ENERGY",
    "RETAIL",
]
CITIES = [
    ("Austin", "TX"),
    ("Dallas", "TX"),
    ("Houston", "TX"),
    ("Chicago", "IL"),
    ("Boston", "MA"),
    ("New York", "NY"),
    ("Atlanta", "GA"),
    ("Raleigh", "NC"),
    ("Denver", "CO"),
    ("Seattle", "WA"),
    ("Portland", "OR"),
    ("San Francisco", "CA"),
    ("Los Angeles", "CA"),
    ("Phoenix", "AZ"),
    ("Minneapolis", "MN"),
    ("Nashville", "TN"),
    ("Columbus", "OH"),
    ("Philadelphia", "PA"),
    ("Charlotte", "NC"),
    ("Kansas City", "MO"),
]
USE_CASES = [
    "field_operations",
    "customer_onboarding",
    "workforce_scheduling",
    "inventory_logistics",
    "compliance_quality",
    "service_delivery",
    "other",
]
SOURCES = [
    "outbound_sdr",
    "organic_search",
    "paid_search",
    "referral",
    "partner",
    "event",
    "website",
    "direct",
    "other",
]
LOSS_REASONS = [
    "price",
    "competitor",
    "no_decision",
    "timing",
    "missing_product",
    "champion_left",
]
TITLES = [
    ("COO", "economic_buyer"),
    ("VP Operations", "economic_buyer"),
    ("Director of Operations", "champion"),
    ("Head of Customer Experience", "champion"),
    ("CIO", "influencer"),
    ("VP IT", "influencer"),
    ("IT Manager", "user"),
    ("Plant Manager", "user"),
    ("Procurement Manager", "legal_procurement"),
    ("Chief Supply Chain Officer", "economic_buyer"),
    ("RevOps Manager", "influencer"),
    ("Director of Logistics", "champion"),
    ("Office Manager", "user"),
]
FIRSTS = [
    "Alex",
    "Blair",
    "Casey",
    "Drew",
    "Eden",
    "Finley",
    "Gray",
    "Harper",
    "Indigo",
    "Jules",
    "Kai",
    "Logan",
    "Morgan",
    "Noel",
    "Oakley",
    "Parker",
    "Quinn",
    "Reese",
    "Sage",
    "Tatum",
    "Umber",
    "Val",
    "Wren",
    "Yael",
    "Zion",
    "Avery",
    "Blake",
    "Chris",
]
LASTS = [
    "Avery",
    "Brooks",
    "Cole",
    "Dunn",
    "Ellis",
    "Frost",
    "Grant",
    "Hayes",
    "Ivy",
    "Jones",
    "Khan",
    "Lee",
    "Moore",
    "Nash",
    "Ortiz",
    "Patel",
    "Quinn",
    "Reed",
    "Shah",
    "Turner",
    "Underwood",
    "Vega",
    "Wade",
    "Young",
    "Zimmerman",
    "Bennett",
]
ADJ = [
    "Amber",
    "Birch",
    "Canyon",
    "Delta",
    "Ember",
    "Flint",
    "Grove",
    "Highland",
    "Isle",
    "Jade",
    "Knoll",
    "Ledger",
    "Maple",
    "Noble",
    "Otter",
    "Prairie",
    "Quill",
    "Ridge",
    "Stone",
    "Timber",
    "Umber",
    "Valley",
    "Willow",
    "Yellow",
    "Zenith",
    "Anchor",
    "Bay",
    "Cobalt",
    "Dune",
    "Echo",
    "Falcon",
    "Granite",
    "Harbor",
    "Ivory",
    "Juniper",
    "Keel",
]
NOUN = [
    "Forge",
    "Works",
    "Line",
    "Field",
    "Depot",
    "Yard",
    "Mill",
    "Point",
    "Ridge",
    "House",
    "Labs",
    "Stack",
    "Grid",
    "Fleet",
    "Route",
    "Craft",
    "Foundry",
    "Hall",
    "Partners",
    "Group",
    "Holdings",
    "Systems",
    "Industries",
    "Services",
    "Supply",
    "Logistics",
    "Health",
    "Freight",
    "Components",
    "Solutions",
    "Dynamics",
    "Advisory",
]
RESERVED_NAMES = {"Northwind", "Globex", "Initech", "Fairharbor"}
ACTIVITY_WEEKLY = {
    "AE": dict(emails=12, calls=5, meetings=2, notes=3, tasks=2, n=12),
    "SDR": dict(emails=20, calls=8, meetings=0.5, notes=1, tasks=2, n=8),
    "CS": dict(emails=6, calls=2, meetings=1, notes=2, tasks=1, n=4),
    "SE": dict(emails=4, calls=1, meetings=2, notes=1, tasks=1, n=2),
    "LEAD": dict(emails=4, calls=1, meetings=2, notes=1, tasks=1, n=5),
}


def log(*a):
    print(*a, flush=True)


def hs_dt(d, hour=18):
    if isinstance(d, datetime):
        return d.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    return datetime(d.year, d.month, d.day, hour, 0, tzinfo=UTC).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )


def save_state(st):
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(st, f, indent=2)
    os.replace(tmp, STATE_FILE)


def load_state():
    if not os.path.exists(STATE_FILE):
        return {}
    with open(STATE_FILE) as f:
        return json.load(f)


def realistic_state(st):
    return st.setdefault("realistic", {})


def rand_date(rng, a, b):
    if b < a:
        a, b = b, a
    return a + timedelta(days=rng.randint(0, (b - a).days))


def _band_of(amount):
    if amount < 10_000:
        return "lt_10k"
    if amount < 25_000:
        return "10_25k"
    if amount < 50_000:
        return "25_50k"
    if amount < 100_000:
        return "50_100k"
    return "100k_plus"


def _band_bounds(band):
    return {
        "lt_10k": (5_000, 9_999),
        "10_25k": (10_000, 24_999),
        "25_50k": (25_000, 49_999),
        "50_100k": (50_000, 99_999),
        "100k_plus": (100_000, 180_000),
    }[band]


def _ipf(rows, cols, rng=None):
    """Non-negative integer matrix with exact row and column sums (northwest corner + transfers)."""
    assert sum(rows) == sum(cols)
    r, c = list(rows), list(cols)
    n, m = len(r), len(c)
    out = [[0] * m for _ in range(n)]
    i = j = 0
    while i < n and j < m:
        v = min(r[i], c[j])
        out[i][j] += v
        r[i] -= v
        c[j] -= v
        if r[i] == 0:
            i += 1
        if c[j] == 0:
            j += 1
    if any(r) or any(c):
        raise RuntimeError(f"transport leftover rows={r} cols={c}")
    rng = rng or random.Random(RNG_SEED)
    for _ in range(8000):
        i1, i2 = rng.sample(range(n), 2)
        j1, j2 = rng.sample(range(m), 2)
        cap = min(out[i1][j1], out[i2][j2])
        if cap <= 0:
            continue
        t = rng.randint(1, cap)
        out[i1][j1] -= t
        out[i2][j2] -= t
        out[i1][j2] += t
        out[i2][j1] += t
    assert [sum(out[i]) for i in range(n)] == list(rows)
    assert [sum(out[i][j] for i in range(n)) for j in range(m)] == list(cols)
    return out


def _pack_amounts(target, n, rng, low=8_000, high=90_000):
    if n <= 0:
        return [] if target == 0 else _pack_amounts(target, 1, rng, low, high)
    if n == 1:
        return [target]
    avg = target / n
    lo = max(low, int(avg * 0.35))
    hi = min(high, int(avg * 2.4))
    if lo > hi:
        lo, hi = min(low, high), max(low, high)
    amt, remaining = [], target
    for i in range(n - 1):
        left = n - i
        min_here = max(lo, remaining - hi * (left - 1))
        max_here = min(hi, remaining - lo * (left - 1))
        if min_here > max_here:
            min_here, max_here = max_here, min_here
        x = rng.randint(int(min_here), int(max_here))
        x = x - (x % 50)
        x = int(min(max(x, min_here), max_here))
        amt.append(x)
        remaining -= x
    amt.append(int(remaining))
    return amt


def _cell_residuals(assigned, targets):
    got = {k: sum(assigned.get(k, [])) for k in targets}
    return {k: targets[k] - got[k] for k in targets}


def _assign_amounts_to_cells(amounts, cell_targets, rng):
    """Greedy pack + move + in-band nudge so each cell sums to its target."""
    residual = dict(cell_targets)
    assigned = {k: [] for k in cell_targets}
    for amt in sorted(amounts, reverse=True):
        candidates = [k for k, r in residual.items() if r >= amt] or list(residual)
        k = max(candidates, key=lambda k: residual[k])
        assigned[k].append(amt)
        residual[k] -= amt

    def res():
        return _cell_residuals(assigned, cell_targets)

    # Move a deal from an over-filled cell to an under-filled one.
    for _ in range(20000):
        r = res()
        if all(v == 0 for v in r.values()):
            return assigned
        overs = [k for k, v in r.items() if v < 0]
        unders = [k for k, v in r.items() if v > 0]
        if not overs or not unders:
            break
        moved = False
        for u in unders:
            for o in overs:
                need, extra = r[u], -r[o]
                cands = [a for a in assigned[o] if a <= extra]
                if not cands:
                    continue
                a = min(cands, key=lambda a: abs(a - need))
                assigned[o].remove(a)
                assigned[u].append(a)
                moved = True
                break
            if moved:
                break
        if not moved:
            # swap one deal from over with a smaller/larger one from under
            swapped = False
            for u in unders:
                for o in overs:
                    for a_u in list(assigned[u]):
                        for a_o in list(assigned[o]):
                            # swap if it reduces |res|
                            if a_o == a_u:
                                continue
                            new_u = r[u] - a_o + a_u
                            new_o = r[o] - a_u + a_o
                            if abs(new_u) + abs(new_o) < abs(r[u]) + abs(r[o]):
                                assigned[u].remove(a_u)
                                assigned[o].remove(a_o)
                                assigned[u].append(a_o)
                                assigned[o].append(a_u)
                                swapped = True
                                break
                        if swapped:
                            break
                    if swapped:
                        break
                if swapped:
                    break
            if not swapped:
                break

    # In-band nudge
    r = res()
    for k, v in list(r.items()):
        if v == 0 or not assigned[k]:
            continue
        for i, a in enumerate(assigned[k]):
            lo, hi = _band_bounds(_band_of(a))
            new = a + v
            if lo <= new <= hi:
                assigned[k][i] = new
                v = 0
                break
        if v != 0:
            for i, a in enumerate(assigned[k]):
                if v == 0:
                    break
                lo, hi = _band_bounds(_band_of(a))
                delta = min(max(v, lo - a), hi - a)
                assigned[k][i] = a + delta
                v -= delta
        r[k] = v
    leftover = sum(res().values())
    # last resort: nudge any deal, even if it changes band, to kill leftover
    if leftover != 0:
        r = res()
        for k, v in r.items():
            if v == 0 or not assigned[k]:
                continue
            # pick the largest deal in the cell
            i = max(range(len(assigned[k])), key=lambda i: assigned[k][i])
            assigned[k][i] += v
            leftover -= v
    leftover = sum(res().values())
    if leftover != 0:
        raise RuntimeError(
            f"could not pack cell residuals, leftover={leftover} res={ {k: v for k, v in res().items() if v} }"
        )
    return assigned


def _company_names(n, rng):
    names, seen = [], set()
    while len(names) < n:
        name = f"{rng.choice(ADJ)} {rng.choice(NOUN)}{rng.choice(['', ' Group', ' Co', ' Inc', ' LLC', ' Partners'])}".strip()
        if name.split()[0] in RESERVED_NAMES or name in seen:
            continue
        seen.add(name)
        names.append(name)
    return names


def _slug(name):
    s = "".join(ch.lower() if ch.isalnum() else "-" for ch in name).strip("-")
    while "--" in s:
        s = s.replace("--", "-")
    return s


def _cycle_days(rng, pipeline):
    if pipeline == "new_business":
        return max(25, min(270, int(rng.gauss(105, 40))))
    return max(14, min(120, int(rng.gauss(50, 18))))


def _deal(amount, cd, pipe, stage, ae, status, rng, **extra):
    email, terr, seg = next((a[1], a[2], a[3]) for a in AES if a[0] == ae)
    motion = extra.pop("sales_motion", None) or (
        "new_logo"
        if pipe == "new_business"
        else rng.choice(["upsell", "renewal", "land_and_expand"])
    )
    rec = {
        "amount": amount,
        "closedate": cd,
        "pipeline": pipe,
        "stage": stage,
        "ae": ae,
        "email": email,
        "territory": terr,
        "segment": seg,
        "dealtype": "newbusiness" if pipe == "new_business" else "existingbusiness",
        "sales_motion": motion,
        "use_case": rng.choice(USE_CASES),
        "original_source": rng.choice(SOURCES),
        "status": status,
        "band": _band_of(amount) if amount is not None else None,
        "cycle": _cycle_days(rng, pipe) if status != "open" else None,
    }
    rec.update(extra)
    return rec


def _rebalance_bands(stubs):
    expected = {
        "lt_10k": 600_000,
        "10_25k": 2_400_000,
        "25_50k": 5_700_000,
        "50_100k": 4_500_000,
        "100k_plus": 1_800_000,
    }

    def got():
        g = {k: 0 for k in expected}
        for s in stubs:
            g[_band_of(s["amount"])] += s["amount"]
        return g

    def residual():
        g = got()
        return {k: expected[k] - g[k] for k in expected}

    def room_down(s):
        lo, _ = _band_bounds(_band_of(s["amount"]))
        return s["amount"] - lo

    def room_up(s):
        _, hi = _band_bounds(_band_of(s["amount"]))
        return hi - s["amount"]

    # Directed push from over-bands to under-bands only (no oscillation).
    for _ in range(20):
        r = residual()
        if all(v == 0 for v in r.values()):
            return
        overs = [k for k, v in r.items() if v < 0]
        unders = [k for k, v in r.items() if v > 0]
        progressed = False
        for o in overs:
            for u in unders:
                need = residual()[u]
                extra = -residual()[o]
                if need <= 0 or extra <= 0:
                    continue
                o_deals = [
                    s for s in stubs if _band_of(s["amount"]) == o and room_down(s) > 0
                ]
                u_deals = [
                    s for s in stubs if _band_of(s["amount"]) == u and room_up(s) > 0
                ]
                # same AE + month
                for so in o_deals:
                    for su in u_deals:
                        if (
                            so["ae"] != su["ae"]
                            or so["month"] != su["month"]
                            or so is su
                        ):
                            continue
                        t = min(need, extra, room_down(so), room_up(su))
                        if t <= 0:
                            continue
                        so["amount"] -= t
                        su["amount"] += t
                        need -= t
                        extra -= t
                        progressed = True
                        if need <= 0 or extra <= 0:
                            break
                    if need <= 0 or extra <= 0:
                        break
                if residual()[u] > 0 and residual()[o] < 0:
                    need = residual()[u]
                    extra = -residual()[o]
                    o_deals = [
                        s
                        for s in stubs
                        if _band_of(s["amount"]) == o and room_down(s) > 0
                    ]
                    u_deals = [
                        s
                        for s in stubs
                        if _band_of(s["amount"]) == u and room_up(s) > 0
                    ]
                    for so in o_deals:
                        for su in u_deals:
                            if so is su:
                                continue
                            t_max = min(need, extra, room_down(so), room_up(su))
                            if t_max <= 0:
                                continue
                            cands_c = [
                                s
                                for s in stubs
                                if s["month"] == su["month"]
                                and s["ae"] == so["ae"]
                                and s not in (so, su)
                                and room_down(s) > 0
                            ]
                            cands_d = [
                                s
                                for s in stubs
                                if s["month"] == so["month"]
                                and s["ae"] == su["ae"]
                                and s not in (so, su)
                                and room_up(s) > 0
                            ]
                            done = False
                            for c in cands_c:
                                for d in cands_d:
                                    t = min(t_max, room_down(c), room_up(d))
                                    if t <= 0:
                                        continue
                                    so["amount"] -= t
                                    su["amount"] += t
                                    c["amount"] -= t
                                    d["amount"] += t
                                    need -= t
                                    extra -= t
                                    progressed = True
                                    done = True
                                    break
                                if done:
                                    break
                            if need <= 0 or extra <= 0:
                                break
                        if need <= 0 or extra <= 0:
                            break
        if not progressed:
            break
    r = residual()
    if any(r.values()):
        raise RuntimeError(
            f"could not rebalance bands, residual={ {k: v for k, v in r.items() if v} } got={got()}"
        )


def build_plan(rng=None):
    rng = rng or random.Random(RNG_SEED)
    aes = [a[0] for a in AES]
    month_totals = [m[2] for m in TTM_MONTHS]
    ae_totals = [AE_TTM[a] for a in aes]
    assert sum(month_totals) == 15_000_000 == sum(AE_TTM.values())
    assert sum(AE_QUOTA.values()) == 16_800_000
    mx = _ipf(month_totals, ae_totals, rng)
    exp_share = 4_500_000 / 15_000_000
    exp = [
        [int(round(mx[i][j] * exp_share)) for j in range(len(aes))]
        for i in range(len(TTM_MONTHS))
    ]
    d = 4_500_000 - sum(sum(r) for r in exp)
    for i, j in sorted(
        ((i, j) for i in range(len(TTM_MONTHS)) for j in range(len(aes))),
        key=lambda ij: -exp[ij[0]][ij[1]],
    ):
        if d == 0:
            break
        take = max(-exp[i][j], min(mx[i][j] - exp[i][j], d))
        exp[i][j] += take
        d -= take
    if d != 0:
        raise RuntimeError(f"could not split pipelines, leftover={d}")
    newm = [
        [mx[i][j] - exp[i][j] for j in range(len(aes))] for i in range(len(TTM_MONTHS))
    ]
    assert sum(sum(r) for r in newm) == 10_500_000
    assert sum(sum(r) for r in exp) == 4_500_000

    amounts = []
    for arr in BAND_AMOUNTS.values():
        amounts.extend(arr)
    assert sum(amounts) == 15_000_000 and len(amounts) == 439
    rng.shuffle(amounts)

    # 1) Pack amounts into the 12 AE totals (large cells).
    by_ae = _assign_amounts_to_cells(amounts, dict(AE_TTM), rng)
    stubs = []
    for ae, amts in by_ae.items():
        for amt in amts:
            stubs.append(
                {"amount": amt, "ae": ae, "month": None, "pipeline": "new_business"}
            )

    # 2) Assign months by moving/swapping deals only (AE dollar pins stay intact).
    month_targets = {m[3]: m[2] for m in TTM_MONTHS}

    def month_res():
        got = {k: 0 for k in month_targets}
        for s in stubs:
            if s["month"]:
                got[s["month"]] += s["amount"]
        return {k: month_targets[k] - got[k] for k in month_targets}

    residual_m = dict(month_targets)
    for s in sorted(stubs, key=lambda s: -s["amount"]):
        cands = [k for k, r in residual_m.items() if r >= s["amount"]] or list(
            residual_m
        )
        k = max(cands, key=lambda k: residual_m[k])
        s["month"] = k
        residual_m[k] -= s["amount"]

    for _ in range(25000):
        r = month_res()
        if all(v == 0 for v in r.values()):
            break
        overs = [k for k, v in r.items() if v < 0]
        unders = [k for k, v in r.items() if v > 0]
        if not overs or not unders:
            break
        moved = False
        for u in unders:
            for o in overs:
                need, extra = r[u], -r[o]
                cands = [s for s in stubs if s["month"] == o and s["amount"] <= extra]
                if not cands:
                    continue
                s = min(cands, key=lambda s: abs(s["amount"] - need))
                s["month"] = u
                moved = True
                break
            if moved:
                break
        if moved:
            continue
        swapped = False
        for u in unders:
            for o in overs:
                u_deals = [s for s in stubs if s["month"] == u]
                o_deals = [s for s in stubs if s["month"] == o]
                best = None
                best_imp = 0
                for su in u_deals:
                    for so in o_deals:
                        if su["amount"] == so["amount"]:
                            continue
                        new_u = r[u] - so["amount"] + su["amount"]
                        new_o = r[o] - su["amount"] + so["amount"]
                        imp = (abs(r[u]) + abs(r[o])) - (abs(new_u) + abs(new_o))
                        if imp > best_imp:
                            best_imp = imp
                            best = (su, so)
                if best:
                    best[0]["month"], best[1]["month"] = o, u
                    swapped = True
                    break
            if swapped:
                break
        if not swapped:
            break

    r = month_res()
    if any(r.values()):
        # 3) Same-AE in-band nudges: raise one deal in a short month and lower another
        #    of the same AE in a long month so AE totals stay exact.
        for u, need in list(r.items()):
            if need == 0:
                continue
            for o, ov in list(r.items()):
                if need == 0:
                    break
                if ov >= 0 or o == u:
                    continue
                # ov is negative (over-filled month)
                for su in [s for s in stubs if s["month"] == u]:
                    if need == 0:
                        break
                    mates = [
                        s
                        for s in stubs
                        if s["month"] == o and s["ae"] == su["ae"] and s is not su
                    ]
                    for so in mates:
                        lo_u, hi_u = _band_bounds(_band_of(su["amount"]))
                        lo_o, hi_o = _band_bounds(_band_of(so["amount"]))
                        # move t dollars from so to su, t limited by need, -ov, and bands
                        t = min(need, -ov, hi_u - su["amount"], so["amount"] - lo_o)
                        if t <= 0:
                            continue
                        su["amount"] += t
                        so["amount"] -= t
                        need -= t
                        r = month_res()
                        if r[u] == 0:
                            break
        r = month_res()
        if any(r.values()):
            # 4-deal transfers: move t from over-month O / AE X to under-month U / AE Y,
            # and compensate X/Y in a third month so AE pins stay exact.
            def bounds(s):
                return _band_bounds(_band_of(s["amount"]))

            changed = True
            while changed and any(month_res().values()):
                changed = False
                r = month_res()
                unders = [k for k, v in r.items() if v > 0]
                overs = [k for k, v in r.items() if v < 0]
                for u in unders:
                    for o in overs:
                        need = month_res()[u]
                        if need <= 0:
                            continue
                        for su in [s for s in stubs if s["month"] == u]:
                            if need <= 0:
                                break
                            for so in [s for s in stubs if s["month"] == o]:
                                lo_u, hi_u = bounds(su)
                                lo_o, hi_o = bounds(so)
                                t_max = min(
                                    need,
                                    -month_res()[o],
                                    hi_u - su["amount"],
                                    so["amount"] - lo_o,
                                )
                                if t_max <= 0:
                                    continue
                                if su["ae"] == so["ae"]:
                                    su["amount"] += t_max
                                    so["amount"] -= t_max
                                    need -= t_max
                                    changed = True
                                    continue
                                for mid in [
                                    k for k in month_targets if k not in (u, o)
                                ]:
                                    y_m = [
                                        s
                                        for s in stubs
                                        if s["month"] == mid
                                        and s["ae"] == su["ae"]
                                        and s is not su
                                    ]
                                    x_m = [
                                        s
                                        for s in stubs
                                        if s["month"] == mid
                                        and s["ae"] == so["ae"]
                                        and s is not so
                                    ]
                                    done = False
                                    for cy in y_m:
                                        for dx in x_m:
                                            lo_y, hi_y = bounds(cy)
                                            lo_x, hi_x = bounds(dx)
                                            t = min(
                                                t_max,
                                                cy["amount"] - lo_y,
                                                hi_x - dx["amount"],
                                            )
                                            if t <= 0:
                                                continue
                                            su["amount"] += t
                                            so["amount"] -= t
                                            cy["amount"] -= t
                                            dx["amount"] += t
                                            need -= t
                                            t_max -= t
                                            changed = True
                                            done = True
                                            break
                                        if done:
                                            break
                                    if need <= 0:
                                        break
            r = month_res()
            if any(r.values()):
                raise RuntimeError(
                    f"could not assign months, residual={ {k: v for k, v in r.items() if v} }"
                )

    # 4) Label expansion vs new business to hit $4.5M exactly (amounts already pinned).
    target_exp = 4_500_000
    order = sorted(stubs, key=lambda s: (abs(s["amount"] - 38_000), rng.random()))
    running = 0
    for s in order:
        if running + s["amount"] <= target_exp:
            s["pipeline"] = "expansion"
            running += s["amount"]
    if running != target_exp:
        gap = target_exp - running
        exp_s = [s for s in stubs if s["pipeline"] == "expansion"]
        nb_s = [s for s in stubs if s["pipeline"] == "new_business"]
        found = False
        for e in exp_s:
            for n in nb_s:
                if n["amount"] - e["amount"] == gap:
                    e["pipeline"] = "new_business"
                    n["pipeline"] = "expansion"
                    running += gap
                    found = True
                    break
            if found:
                break
        if running != target_exp:
            # try any swap that reduces |gap|
            best = None
            best_abs = abs(target_exp - running)
            for e in exp_s:
                for n in nb_s:
                    new_run = running - e["amount"] + n["amount"]
                    if abs(target_exp - new_run) < best_abs:
                        best_abs = abs(target_exp - new_run)
                        best = (e, n, new_run)
            if best and best_abs == 0:
                best[0]["pipeline"] = "new_business"
                best[1]["pipeline"] = "expansion"
                running = best[2]
        if running != target_exp:
            raise RuntimeError(f"could not label expansion to $4.5M, got {running}")

    _rebalance_bands(stubs)
    got = {}
    for s in stubs:
        got[_band_of(s["amount"])] = got.get(_band_of(s["amount"]), 0) + s["amount"]
    expected_bands = {
        "lt_10k": 600_000,
        "10_25k": 2_400_000,
        "25_50k": 5_700_000,
        "50_100k": 4_500_000,
        "100k_plus": 1_800_000,
    }
    if got != expected_bands:
        raise RuntimeError(f"band totals off after rebalance: {got}")

    won = []
    for s in stubs:
        start, end, _, key = next(m for m in TTM_MONTHS if m[3] == s["month"])
        pipe = s["pipeline"]
        motion = (
            "new_logo"
            if pipe == "new_business"
            else rng.choice(["upsell", "renewal", "land_and_expand"])
        )
        if pipe == "new_business" and rng.random() < 0.06:
            motion = "win_back"
        won.append(
            _deal(
                s["amount"],
                rand_date(rng, start, end),
                pipe,
                "Closed won",
                s["ae"],
                "won",
                rng,
                sales_motion=motion,
            )
        )

    lost = _build_lost(won, rng)
    hist = _build_history_won(rng)
    hist_lost = _build_history_lost(hist, rng)
    open_deals = _build_open(rng)
    companies, contacts = _build_accounts(rng)
    tickets = _build_tickets(rng, companies)
    plan = {
        "as_of": AS_OF.isoformat(),
        "companies": companies,
        "contacts": contacts,
        "deals": won + lost + hist + hist_lost + open_deals,
        "won_ttm": won,
        "tickets": tickets,
        "activity": _activity_plan(),
        "quotas": _quota_rows(),
        "counts": {
            "companies": len(companies),
            "contacts": len(contacts),
            "deals_total": len(won)
            + len(lost)
            + len(hist)
            + len(hist_lost)
            + len(open_deals),
            "won_ttm": len(won),
            "lost_ttm": len(lost),
            "won_history_pre_ttm": len(hist),
            "lost_history_pre_ttm": len(hist_lost),
            "open": len(open_deals),
            "tickets": len(tickets),
        },
    }
    plan["pins"] = verify_pins(plan)
    return plan


def _build_lost(won, rng):
    lost = []
    for pipe, rate in PIPE_WIN_RATE.items():
        w = [d for d in won if d["pipeline"] == pipe]
        target_l = int(round(len(w) * (1 - rate) / rate))
        for _ in range(target_l):
            src = rng.choice(w)
            amt = rng.randrange(6_000, 110_001, 50)
            lost.append(
                _deal(
                    amt,
                    rand_date(rng, TTM_START, AS_OF),
                    pipe,
                    "Closed lost",
                    src["ae"],
                    "lost",
                    rng,
                    loss_reason=rng.choice(LOSS_REASONS),
                    sales_motion=src["sales_motion"],
                )
            )
    return lost


def _build_history_won(rng):
    rows = []
    for start, end, total, label in HISTORY_WON:
        n = max(1, int(round(total / 34_168)))
        amts = _pack_amounts(total, n, rng, 6_000, 130_000)
        if sum(amts) != total:
            amts[-1] += total - sum(amts)
        for amt in amts:
            ae = rng.choice(AES)[0]
            pipe = "new_business" if rng.random() < 0.72 else "expansion"
            rows.append(
                _deal(
                    amt,
                    rand_date(rng, start, end),
                    pipe,
                    "Closed won",
                    ae,
                    "won_pre_ttm",
                    rng,
                    period=label,
                )
            )
    return rows


def _build_history_lost(hist, rng):
    lost, by = [], defaultdict(list)
    for d in hist:
        by[d["period"]].append(d)
    rates = {"stub": 0.28, "FY25": 0.28, "FY26 pre-TTM": 0.33}
    end_by = {
        "stub": date(2024, 1, 31),
        "FY25": date(2025, 1, 31),
        "FY26 pre-TTM": date(2025, 11, 20),
    }
    start_by = {
        "stub": date(2023, 11, 1),
        "FY25": date(2024, 2, 1),
        "FY26 pre-TTM": date(2025, 2, 1),
    }
    for period, w in by.items():
        n_l = int(round(len(w) * (1 - rates[period]) / rates[period]))
        for _ in range(n_l):
            src = rng.choice(w)
            amt = rng.randrange(6_000, 110_001, 50)
            lost.append(
                _deal(
                    amt,
                    rand_date(rng, start_by[period], end_by[period]),
                    src["pipeline"],
                    "Closed lost",
                    src["ae"],
                    "lost_pre_ttm",
                    rng,
                    loss_reason=rng.choice(LOSS_REASONS),
                    period=period,
                    sales_motion=src["sales_motion"],
                )
            )
    return lost


def _build_open(rng):
    rows = []
    for start, end, total, n, label, nb_target, exp_target in OPEN_SLICES:
        if nb_target is None:
            nb_target = int(round(total * 0.70))
            exp_target = total - nb_target
        n_nb = max(1, int(round(n * nb_target / total)))
        n_exp = max(1, n - n_nb)
        for pipe, tgt, nn in (
            ("new_business", nb_target, n_nb),
            ("expansion", exp_target, n_exp),
        ):
            amts = _pack_amounts(tgt, nn, rng, 6_000, 130_000)
            amts[-1] += tgt - sum(amts)
            stages = NB_OPEN if pipe == "new_business" else EXP_OPEN
            weights = NB_OPEN_W if pipe == "new_business" else EXP_OPEN_W
            for amt in amts:
                ae = rng.choice(AES)
                stage = rng.choices(stages, weights)[0]
                email = ae[1]
                if (
                    pipe == "new_business"
                    and stage == "Prospecting"
                    and rng.random() < 0.35
                ):
                    email = rng.choice([u[2] for u in NEW_USERS if u[3] == "SDR"])
                rec = _deal(
                    amt, rand_date(rng, start, end), pipe, stage, ae[0], "open", rng
                )
                rec["email"] = email
                rec["open_slice"] = label
                rec["q4"] = label == "FY27 Q4"
                rows.append(rec)
        got = sum(d["amount"] for d in rows if d.get("open_slice") == label)
        if got != total:
            last = [d for d in rows if d.get("open_slice") == label][-1]
            last["amount"] += total - got
            last["band"] = _band_of(last["amount"])
    return rows


def _build_accounts(rng):
    names = _company_names(1200, rng)
    companies = []
    for i, name in enumerate(names):
        ae = AES[i % 12]
        roll = rng.random()
        if roll < 0.15:
            seg, emp = "enterprise", rng.choice([2200, 3000, 4500, 6000, 8000])
        elif roll < 0.40:
            seg, emp = "commercial", rng.choice([25, 45, 80, 120, 180])
        else:
            seg, emp = "mid_market", rng.choice([250, 400, 600, 900, 1500, 1800])
        city, state = rng.choice(CITIES)
        country = rng.choices(
            ["United States", "Canada", "United Kingdom"], weights=[92, 5, 3]
        )[0]
        if country == "Canada":
            city, state = (
                rng.choice(["Toronto", "Vancouver", "Calgary", "Montreal"]),
                rng.choice(["ON", "BC", "AB", "QC"]),
            )
        elif country == "United Kingdom":
            city, state = rng.choice(["London", "Manchester", "Bristol"]), ""
        slug = _slug(name)
        companies.append(
            {
                "name": name,
                "domain": f"{slug}.fh-demo.com",
                "website": f"https://{slug}.fh-demo.com",
                "city": city,
                "state": state,
                "country": country,
                "numberofemployees": emp,
                "industry": rng.choice(INDUSTRIES),
                "segment": seg,
                "territory": ae[2],
                "hubspot_owner_email": ae[1],
                "customer_status": "prospect",
            }
        )
    counts = [3] * 1200
    extra = 5000 - sum(counts)
    guard = 0
    while extra:
        idx = rng.randrange(1200)
        if counts[idx] < 8:
            counts[idx] += 1
            extra -= 1
        guard += 1
        if guard > 100_000:
            for idx in range(1200):
                while extra and counts[idx] < 8:
                    counts[idx] += 1
                    extra -= 1
            break
    assert sum(counts) == 5000
    contacts = []
    for ci, co in enumerate(companies):
        for j in range(counts[ci]):
            fn, ln = rng.choice(FIRSTS), rng.choice(LASTS)
            title, role = rng.choice(TITLES)
            local = f"{fn}.{ln}{j if j else ''}".lower()
            contacts.append(
                {
                    "firstname": fn,
                    "lastname": ln,
                    "email": f"{local}@{co['domain']}",
                    "jobtitle": title,
                    "buying_role": role,
                    "company": co["name"],
                    "hubspot_owner_email": co["hubspot_owner_email"],
                }
            )
    return companies, contacts


def _build_tickets(rng, companies):
    owners = [
        "hannah@fairharbor.example",
        "diego@fairharbor.example",
        "megan@fairharbor.example",
        "farah@fairharbor.example",
    ]
    stages = (
        (["Closed"] * 70)
        + (["New"] * 10)
        + (["Waiting on contact"] * 10)
        + (["Waiting on us"] * 10)
    )
    tickets = []
    for i in range(400):
        tickets.append(
            {
                "subject": rng.choice(
                    [
                        "Onboarding question",
                        "How-to: exports",
                        "Billing question",
                        "Bug: sync delay",
                        "Seat change request",
                        "Training follow-up",
                    ]
                )
                + f" ({i + 1})",
                "stage": stages[i % 100],
                "company": companies[i % len(companies)]["name"],
                "hubspot_owner_email": rng.choice(owners),
                "createdate_intended": rand_date(rng, date(2025, 5, 1), AS_OF),
            }
        )
    return tickets


def _activity_plan():
    weeks, dense, total = 13, {}, 0
    for role, cfg in ACTIVITY_WEEKLY.items():
        entry = {
            k: int(round(cfg[k] * cfg["n"] * weeks))
            for k in ("emails", "calls", "meetings", "notes", "tasks")
        }
        dense[role] = entry
        total += sum(entry.values())
    thin = {
        role: {k: int(round(v * 0.12)) for k, v in entry.items()}
        for role, entry in dense.items()
    }
    thin_total = sum(sum(v.values()) for v in thin.values())
    return {
        "weeks": weeks,
        "dense": dense,
        "dense_total": total,
        "thin": thin,
        "thin_total": thin_total,
        "planned_engagements": total + thin_total,
    }


def _quota_rows():
    q_w = [("Q1", 3_900_000), ("Q2", 4_100_000), ("Q3", 4_300_000), ("Q4", 4_500_000)]
    years = [("FY25", 9_600_000), ("FY26", 13_200_000), ("FY27", 16_800_000)]
    rows, aes = [], list(AE_QUOTA)
    for year, ytot in years:
        qts = [(q, int(round(ytot * t / 16_800_000))) for q, t in q_w]
        qts[-1] = (qts[-1][0], ytot - sum(t for _, t in qts[:-1]))
        for q, qt in qts:
            cells = [int(round(qt * AE_QUOTA[ae] / 16_800_000)) for ae in aes]
            cells[-1] = qt - sum(cells[:-1])
            for ae, amt in zip(aes, cells, strict=True):
                email = next(a[1] for a in AES if a[0] == ae)
                rows.append({"email": email, "quarter": f"{year} {q}", "quota": amt})
    rows.append(
        {
            "email": "unmatched@fairharbor.example",
            "quarter": "FY27 Q4",
            "quota": 150_000,
        }
    )
    return rows


def verify_pins(plan):
    won = plan["won_ttm"]
    open_deals = [d for d in plan["deals"] if d["status"] == "open"]
    pre = [d for d in plan["deals"] if d["status"] == "won_pre_ttm"]
    pins, errors = {}, []

    def check(name, got, expected):
        pins[name] = {"got": got, "expected": expected, "ok": got == expected}
        if got != expected:
            errors.append(f"{name}: got {got}, expected {expected}")

    check("ttm_won_dollars", sum(d["amount"] for d in won), 15_000_000)
    check(
        "ttm_won_new_business",
        sum(d["amount"] for d in won if d["pipeline"] == "new_business"),
        10_500_000,
    )
    check(
        "ttm_won_expansion",
        sum(d["amount"] for d in won if d["pipeline"] == "expansion"),
        4_500_000,
    )
    for start, end, target, key in TTM_MONTHS:
        got = sum(d["amount"] for d in won if start <= d["closedate"] <= end)
        check(f"ttm_month_{key}", got, target)
    for ae, target in AE_TTM.items():
        got = sum(d["amount"] for d in won if d["ae"] == ae)
        check(f"ttm_ae_{ae}", got, target)
    band_expected = {
        "lt_10k": 600_000,
        "10_25k": 2_400_000,
        "25_50k": 5_700_000,
        "50_100k": 4_500_000,
        "100k_plus": 1_800_000,
    }
    for band, target in band_expected.items():
        got = sum(d["amount"] for d in won if _band_of(d["amount"]) == band)
        check(f"ttm_band_{band}", got, target)
    check("companies", len(plan["companies"]), 1200)
    check("contacts", len(plan["contacts"]), 5000)
    check("tickets", len(plan["tickets"]), 400)
    q4 = sum(d["amount"] for d in open_deals if d.get("q4"))
    q1 = sum(d["amount"] for d in open_deals if d.get("open_slice") == "FY28 Q1")
    q2 = sum(d["amount"] for d in open_deals if d.get("open_slice") == "FY28 Q2")
    check("q4_open_dollars", q4, 10_140_000)
    check("q1_open_dollars", q1, 6_200_000)
    check("q2_open_dollars", q2, 3_800_000)
    check("open_total", q4 + q1 + q2, 20_140_000)
    pre_total = sum(d["amount"] for d in pre)
    check("pre_ttm_won", pre_total, 20_000_000)
    check("history_won_through_as_of", pre_total + 15_000_000, 35_000_000)
    for pipe, rate in PIPE_WIN_RATE.items():
        w = sum(1 for d in won if d["pipeline"] == pipe)
        lost_n = sum(
            1 for d in plan["deals"] if d["status"] == "lost" and d["pipeline"] == pipe
        )
        wr = w / (w + lost_n) if (w + lost_n) else 0
        pins[f"win_rate_{pipe}"] = {
            "got": round(wr, 4),
            "expected": rate,
            "ok": abs(wr - rate) <= 0.02,
            "won": w,
            "lost": lost_n,
        }
        if abs(wr - rate) > 0.02:
            errors.append(f"win_rate_{pipe}: {wr:.4f} vs {rate}")
    fy27 = sum(
        r["quota"]
        for r in plan["quotas"]
        if r["quarter"].startswith("FY27") and "unmatched" not in r["email"]
    )
    check("fy27_quota_total", fy27, 16_800_000)
    pins["_errors"] = errors
    pins["_ok"] = not errors
    return pins


def apply_messiness(plan, rng=None):
    rng = rng or random.Random(RNG_SEED + 1)

    def take(seq, rate):
        k = int(round(len(seq) * rate))
        return rng.sample(seq, min(k, len(seq))) if k and seq else []

    cos, cons, deals = plan["companies"], plan["contacts"], plan["deals"]
    for co in take(cos, 0.12):
        co["industry"] = None
    for co in take(cos, 0.08):
        co["numberofemployees"] = None
    for co in take(cos, 0.08):
        co["segment"] = None
    for co in take([c for c in cos if c["country"] == "United States"], 0.10):
        co["country"] = rng.choice(["USA", "united states"])
    for co in take(cons, 0.10):
        co["jobtitle"] = None
    for co in take(cons, 0.03):
        co["email"] = None
    for co in take(cons, 0.02):
        if co.get("email"):
            co["email"] = co["email"].replace(".com", ".co", 1)
    for d in take(deals, 0.06):
        d["dealtype"] = None
    for d in take(deals, 0.15):
        d["use_case"] = None
    for d in take(deals, 0.10):
        d["sales_motion"] = None
    for d in take(deals, 0.08):
        d["original_source"] = None
    for d in take([d for d in deals if d["stage"] == "Closed lost"], 0.10):
        d["loss_reason"] = None
    open_deals = [d for d in deals if d["status"] == "open"]
    for d in take(open_deals, 0.04):
        d["email"] = None
        d["unowned"] = True
    # Stale close dates must not move Q4 opens out of the 21 Nov 2026–31 Jan 2027 pin window.
    # Keep ~3% of all open deals stale, drawn only from non-Q4 opens.
    non_q4 = [d for d in open_deals if not d.get("q4")]
    n_stale = int(round(len(open_deals) * 0.03))
    for d in take(non_q4, n_stale / max(len(non_q4), 1)):
        d["closedate"] = AS_OF - timedelta(days=rng.randint(14, 60))
        d["stale_open"] = True
    n_clear = int(round(len(open_deals) * 0.015))
    for d in take(non_q4, n_clear / max(len(non_q4), 1)):
        d["amount_cleared"] = d["amount"]
        d["amount"] = None
    plan["messiness"] = {
        "applied": True,
        "near_duplicate_pairs": int(round(len(cos) * 0.01)),
    }
    return plan


def write_quota_csv(rows):
    with open(QUOTA_CSV, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["Rep", "Quarter", "Quota"])
        for r in rows:
            w.writerow([r["email"], r["quarter"], r["quota"]])
    return QUOTA_CSV


def print_plan(plan):
    pins, c, act = plan["pins"], plan["counts"], plan["activity"]
    log("Fairharbor plan (dry-run, no HubSpot writes)")
    log(f"  as of {plan['as_of']}  rng={RNG_SEED}")
    log(
        f"  companies {c['companies']}  contacts {c['contacts']}  tickets {c['tickets']}"
    )
    log(
        f"  deals total {c['deals_total']}  (ttm won {c['won_ttm']}, ttm lost {c['lost_ttm']}, "
        f"pre-ttm won {c['won_history_pre_ttm']}, pre-ttm lost {c['lost_history_pre_ttm']}, open {c['open']})"
    )
    log(
        f"  planned engagements: dense 90d {act['dense_total']}, thin tail {act['thin_total']}, "
        f"combined {act['planned_engagements']}"
    )
    log("Pins:")
    for k, v in pins.items():
        if k.startswith("_"):
            continue
        flag = "OK" if v.get("ok") else "FAIL"
        extra = ""
        if "won" in v and "lost" in v:
            extra = f"  (won {v['won']} lost {v['lost']})"
        log(f"  [{flag}] {k}: got {v['got']} expected {v.get('expected', '')}{extra}")
    if pins["_errors"]:
        log("PIN ERRORS:")
        for e in pins["_errors"]:
            log("  -", e)
        return False
    log("All pinned dollar/count checks passed.")
    return True


