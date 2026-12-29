"""Non-executable HTML templates bound to versioned server metric components.

Accept a deliberately small HTML language, then serialize it canonically. User
HTML is never inserted into a DOM: the App constructs these validated slots.
No free text, URLs, CSS, scripts, event handlers, literals or expressions can
carry secrets, fabricated numbers or executable instructions into a template.
"""

from copy import deepcopy
from hashlib import sha256
from html.parser import HTMLParser

from forkops_core.packages.errors import PackageError

DEFAULT_CARDS = ("pacing", "pipeline_movement", "where_we_win")
METRICS = {
    "pacing": {"view": "pacing", "fields": ["closed_won", "quota", "attainment_pct", "pace_pct", "elapsed_fraction"],
               "dimensions": ["rep", "team"], "definition_version": "sales_analytics@v1:pacing"},
    "pipeline_movement": {
        "view": "pipeline_movement",
        "fields": ["start_open", "new", "pulled_in", "upsized", "closed_won", "slipped", "closed_lost", "downsized", "end_open", "net_change"],
        "dimensions": ["window", "bucket"],
        "definition_version": "sales_analytics@v1:pipeline_movement",
    },
    "sales_trends": {"view": "sales_trends", "fields": ["won_count", "average_deal_size", "median_cycle_days", "amount_sample_count", "cycle_sample_count"],
                     "dimensions": ["quarter"], "definition_version": "sales_analytics@v1:sales_trends"},
    "coverage": {"view": "coverage", "fields": ["coverage", "comparison_coverage", "open_pipeline", "remaining_quota", "closed_won_to_date", "quota"],
                 "dimensions": ["rep", "team"], "definition_version": "sales_analytics@v1:coverage"},
    "where_we_win": {"view": "where_we_win", "fields": ["win_rate_pct", "won_count", "closed_count", "won_amount", "average_deal_size", "median_cycle_days"],
                     "dimensions": ["deal_size_band", "deal_type", "original_source", "owner", "company_industry", "company_size", "use_case", "sales_motion"],
                     "definition_version": "sales_analytics@v1:where_we_win"},
    "win_rate_by_rep": {"view": "where_we_win", "fields": ["win_rate_pct", "won_count", "closed_count", "won_amount"],
                        "dimensions": ["owner"], "definition_version": "sales_analytics@v1:where_we_win"},
    "median_deal_size": {"view": "sales_trends", "fields": ["median_deal_size", "won_count", "amount_sample_count"],
                         "dimensions": ["quarter"], "definition_version": "sales_analytics@v1:sales_trends"},
}

HISTORICAL_PACING = {"view": "pacing", "fields": ["bookings", "won_count", "day", "days_remaining"],
                     "dimensions": ["quarter", "alignment"], "definition_version": "sales_analytics@v1:historical_pacing"}


def metric_catalog(result):
    return METRICS | ({"pacing": HISTORICAL_PACING} if result['views']['pacing'].get('metric_kind') == 'historical_pacing' else {})


def valid_contract(contract):
    """Accept immutable legacy goal contracts alongside the new distinct metric."""
    if not isinstance(contract, dict) or contract.get('schema_version') != 1 or not isinstance(contract.get('metrics'), dict):
        return False
    historical = contract['metrics'].get('pacing') == HISTORICAL_PACING
    required = {'schema_version', 'metrics', 'pipeline_id', 'as_of', 'periods'} | ({'historical_pacing'} if historical else set())
    optional = ({'coverage_history'} if 'coverage' in contract['metrics'] else set()) | (
        {'pipeline_movement_history'} if 'pipeline_movement' in contract['metrics'] else set()
    )
    if not required <= set(contract) or not set(contract) <= required | optional:
        return False
    allowed = METRICS | ({'pacing': HISTORICAL_PACING} if historical else {})
    if any(key not in allowed or value != allowed[key] for key, value in contract['metrics'].items()):
        return False
    if historical:
        pacing = contract['historical_pacing']
        if (not isinstance(pacing, dict) or set(pacing) != {'basis', 'default_alignment', 'periods', 'alignments'}
                or pacing['default_alignment'] != 'elapsed_days' or not isinstance(pacing['alignments'], dict)
                or set(pacing['alignments']) != {'elapsed_days', 'days_remaining'}):
            return False
    return True


def metric_ids(values=None):
    values = list(DEFAULT_CARDS) if values is None else values
    if (not isinstance(values, list) or not values or len(values) > len(METRICS)
            or any(not isinstance(v, str) or v not in METRICS for v in values)
            or len(set(values)) != len(values)):
        raise PackageError("Choose metric IDs from the returned metric_catalog; unknown metrics need a governed server definition")
    return sorted(values)


class TemplateParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.stack, self.slots, self.layout = [], [], None
        self.closed = False

    def invalid(self):
        raise PackageError("Use only a pulse-grid or pulse-stack main with empty section data-metric/data-display slots; no code, text, URLs or other attributes")

    def handle_starttag(self, tag, attrs):
        if len(dict(attrs)) != len(attrs) or self.closed:
            self.invalid()
        attrs = dict(attrs)
        if tag == "main" and not self.stack and self.layout is None:
            if set(attrs) != {"class"} or attrs["class"] not in {"pulse-grid", "pulse-stack"}:
                self.invalid()
            self.layout = attrs["class"]
        elif tag == "section" and self.stack == ["main"]:
            if (set(attrs) != {"data-metric", "data-display"} or attrs["data-metric"] not in METRICS
                    or attrs["data-display"] not in {"both", "chart", "table"}
                    or attrs["data-metric"] in [s["metric"] for s in self.slots]):
                self.invalid()
            self.slots.append({"metric": attrs["data-metric"], "display": attrs["data-display"]})
        else:
            self.invalid()
        self.stack.append(tag)

    def handle_endtag(self, tag):
        if not self.stack or self.stack.pop() != tag:
            self.invalid()
        if tag == "main":
            self.closed = True

    def handle_data(self, data):
        if data.strip():
            self.invalid()

    def handle_comment(self, data):
        self.invalid()

    def handle_decl(self, decl):
        self.invalid()

    def handle_pi(self, data):
        self.invalid()

    def handle_entityref(self, name):
        self.invalid()

    def handle_charref(self, name):
        self.invalid()

    def unknown_decl(self, data):
        self.invalid()


DEFAULT_HTML = '<main class="pulse-grid">' + ''.join(
    f'<section data-metric="{metric}" data-display="both"></section>' for metric in DEFAULT_CARDS
) + '</main>'


def default_html(result):
    # Lead with the strongest day-one HubSpot views. Rep coverage and sales trends
    # are omitted by default and remain opt-in for forks or standalone tools.
    movement = result["views"].get("pipeline_movement", {})
    movement_ready = movement.get("display_state") == "ready"
    movement_syncing = bool(movement.get("history_syncing")) and not movement_ready
    if result["views"]["pacing"]["display_state"] == "no_goals":
        cards = (
            ("pipeline_movement", "where_we_win", "pacing")
            if movement_ready
            else ("where_we_win", "pipeline_movement", "pacing")
        )
    elif movement_syncing:
        cards = tuple(
            card
            for card in ("pacing", "where_we_win", "pipeline_movement")
            if METRICS[card]["view"] in result["views"]
        )
    else:
        cards = tuple(card for card in DEFAULT_CARDS if METRICS[card]["view"] in result["views"])
    return '<main class="pulse-grid">' + ''.join(
        f'<section data-metric="{metric}" data-display="both"></section>' for metric in cards
    ) + '</main>'


def sanitize_template(html=DEFAULT_HTML):
    if not isinstance(html, str) or not 0 < len(html.encode()) <= 8192:
        raise PackageError("Template HTML must be nonempty and at most 8 KiB")
    parser = TemplateParser()
    try:
        parser.feed(html)
        parser.close()
    except (ValueError, AssertionError):
        raise PackageError("Invalid dashboard template") from None
    if parser.stack or not parser.closed or not parser.slots:
        parser.invalid()
    canonical = f'<main class="{parser.layout}">' + ''.join(
        f'<section data-metric="{s["metric"]}" data-display="{s["display"]}"></section>' for s in parser.slots
    ) + '</main>'
    return {"html": canonical, "sha256": sha256(canonical.encode()).hexdigest(),
            "language": "forkops-slots@v1", "layout": parser.layout, "slots": parser.slots}


def data_contract(result, metrics=None):
    default = [m for m in DEFAULT_CARDS if METRICS[m]["view"] in result["views"]]
    selected = metric_ids(default if metrics is None else metrics)
    catalog = metric_catalog(result)
    periods = {"pacing": result['views']['pacing'].get('period', result["period"]), "coverage_compare": result["compare"],
               "sales_trends": [{k: r[k] for k in ("quarter", "start", "end", "quarter_to_date")}
                                for r in result["views"]["sales_trends"]["rows"]],
               "where_we_win": result["views"]["where_we_win"]["window"]}
    if "pipeline_movement" in result["views"]:
        periods["pipeline_movement"] = result["views"]["pipeline_movement"]["period"]
    contract = {"schema_version": 1, "metrics": {key: catalog[key] for key in selected},
            "pipeline_id": result["pipeline_id"], "as_of": result["as_of"],
            "periods": periods}
    if 'pacing' in selected and catalog['pacing'] == HISTORICAL_PACING:
        pacing = result['views']['pacing']
        contract['periods']['coverage'] = result['views']['coverage'].get('period', result['period'])
        contract['historical_pacing'] = {k: deepcopy(pacing[k]) for k in ('basis', 'default_alignment', 'periods')}
        contract['historical_pacing']['alignments'] = {
            mode: {k: deepcopy(value[k]) for k in ('label', 'headline', 'scope', 'notes', 'series')}
            for mode, value in pacing['alignments'].items()}
    if 'coverage' in selected and result['views']['coverage'].get('history_disclosure'):
        contract['coverage_history'] = {key: deepcopy(result['views']['coverage'][key])
                                        for key in ('source_basis', 'history_disclosure')}
    if 'pipeline_movement' in selected and result['views'].get('pipeline_movement', {}).get('history_disclosure'):
        contract['pipeline_movement_history'] = {key: deepcopy(result['views']['pipeline_movement'][key])
                                                 for key in ('source_basis', 'history_disclosure')}
    return contract


def missing_metrics(template, contract):
    return sorted({s["metric"] for s in template["slots"]} - set(contract["metrics"]))
