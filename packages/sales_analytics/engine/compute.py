"""Deterministic HubSpot-only diagnostics; no I/O and no goals dependency."""

from collections import defaultdict
from copy import deepcopy
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from statistics import median
from urllib.parse import quote

from .calendar import (
    DEFAULT_FY_START_MONTH,
    period_label,
    validate_fy_start_month,
)
from .formatters import currency_symbol
from .pacing import workspace_date


def is_closed_won(deal) -> bool:
    return str(deal.get('dealstage') or '').strip().lower() == 'closed won'


def is_closed_lost(deal) -> bool:
    return str(deal.get('dealstage') or '').strip().lower() == 'closed lost'


def is_closed_deal(deal) -> bool:
    return str(deal.get('dealstage') or '').strip().lower() in {'closed won', 'closed lost'}


def quarter_start(day, fy_start_month=DEFAULT_FY_START_MONTH):
    m = validate_fy_start_month(fy_start_month)
    fy_start_year = day.year if day.month >= m else day.year - 1
    q_offset = ((day.month - m) % 12) // 3 * 3
    total = fy_start_year * 12 + (m - 1) + q_offset
    year, month = divmod(total, 12)
    return date(year, month + 1, 1)


def shift_quarter(start, offset):
    months = start.year * 12 + start.month - 1 + offset * 3
    year, month = divmod(months, 12)
    return date(year, month + 1, 1)


def quarter_label(start, fy_start_month=DEFAULT_FY_START_MONTH):
    return period_label(start, monthly=False, fy_start_month=fy_start_month)


def decimal(value):
    try:
        result = Decimal(str(value))
        return result if result.is_finite() else None
    except (InvalidOperation, TypeError, ValueError):
        return None


def day(value, *, tz_name: str | None = None):
    if value is None:
        return None
    if isinstance(value, date) and not hasattr(value, 'hour'):
        return value
    return workspace_date(value, tz_name=tz_name)


def cycle(deal):
    created, closed = day(deal.get('createdate')), day(deal.get('closedate'))
    return (closed - created).days if created and closed and closed >= created else None


def amount(deal):
    # Old mirrors normalized missing amount to zero. Only newly captured metadata
    # can distinguish a real zero from a missing source value.
    return decimal((deal.get('revenue_fields') or {}).get('amount'))


def average(values):
    return sum(values) / len(values) if values else None


LOW_SAMPLE_MIN = 2


def stats(deals):
    wins = [d for d in deals if is_closed_won(d)]
    amounts = [v for d in wins if (v := amount(d)) is not None]
    closed_amounts = [v for d in deals if (v := amount(d)) is not None]
    cycles = [v for d in wins if (v := cycle(d)) is not None]
    out = {'won_count': len(wins), 'closed_count': len(deals),
           'won_amount': sum(amounts, Decimal(0)) if (amounts or not wins) else None,
           'known_won_amount': sum(amounts, Decimal(0)),
           'closed_amount': sum(closed_amounts, Decimal(0)) if (closed_amounts or not deals) else None,
           'closed_amount_sample_count': len(closed_amounts),
           'missing_closed_amount_count': len(deals) - len(closed_amounts),
           'amount_sample_count': len(amounts),
           'missing_amount_count': len(wins) - len(amounts),
           'cycle_sample_count': len(cycles), 'average_deal_size': average(amounts),
           'median_deal_size': median(amounts) if amounts else None,
           'median_cycle_days': median(cycles) if cycles else None}
    zero_won_count = sum(1 for v in amounts if v == 0)
    if zero_won_count:
        paid_amounts = [v for v in amounts if v > 0]
        out |= {
            'zero_amount_won_count': zero_won_count,
            'paid_won_count': len(paid_amounts),
            'paid_average_deal_size': average(paid_amounts),
            'paid_median_deal_size': median(paid_amounts) if paid_amounts else None,
        }
    return out


def coverage(name, values, *, found=True, access=True, sparse_below=.5):
    filled = sum(v is not None and v != '' for v in values)
    ratio = Decimal(filled) / len(values) if values else None
    status = ('needs company access' if not access else 'not found' if not found
              else 'no data' if not values else 'sparse' if ratio < Decimal(str(sparse_below)) else 'ok')
    return {'dimension': name, 'filled_count': filled, 'deal_count': len(values),
            'filled_pct': ratio * 100 if ratio is not None else None, 'status': status}


def lineage(deals, portal):
    portal = str(portal) if portal and str(portal).isdigit() else None
    return [{'hubspot_id': d['hubspot_id'], 'name': d.get('dealname'),
             'amount': amount(d), 'closedate': d['closedate'].isoformat() if d.get('closedate') else None,
             'createdate': d['createdate'].isoformat() if d.get('createdate') else None,
             'dealstage': d['dealstage'], 'owner_email': d.get('owner_email'),
             'cycle_days': cycle(d), 'primary_company_id': (d.get('revenue_fields') or {}).get('primary_company_id'),
             'url': f"https://app.hubspot.com/contacts/{portal}/record/0-3/{quote(str(d['hubspot_id']), safe='')}" if portal else None}
            for d in sorted(deals, key=lambda d: str(d['hubspot_id']))]


def comparison(rows, field, settings):
    count = settings['baseline_quarters']
    target, baseline = rows[-2], rows[-2-count:-2]
    sample = 'cycle_sample_count' if field == 'median_cycle_days' else 'amount_sample_count'
    minimum = settings['minimum_wins_per_quarter']
    if len(baseline) != count or any(r['won_count'] < minimum or r[sample] < minimum
                                   or r[field] is None for r in [target, *baseline]):
        res = {'status': 'cannot_compute', 'reason': f'Need at least {minimum} wins with usable values in each compared quarter',
               'noticeable': False, 'change_pct': None, 'baseline': None}
        if target['won_count'] >= LOW_SAMPLE_MIN and target[sample] >= LOW_SAMPLE_MIN and target[field] is not None:
            usable = [
                r for r in baseline
                if r['won_count'] >= LOW_SAMPLE_MIN and r[sample] >= LOW_SAMPLE_MIN and r[field] is not None
            ]
            if usable:
                low_base = average([Decimal(str(r[field])) for r in usable])
                if low_base and low_base != 0:
                    low_change = (Decimal(str(target[field])) - low_base) / abs(low_base)
                    res |= {
                        'low_sample': True,
                        'low_sample_n': target[sample],
                        'low_sample_quarters': len(usable),
                        'low_sample_baseline': low_base,
                        'low_sample_change_pct': low_change * 100,
                        'low_sample_direction': 'up' if low_change > 0 else 'down' if low_change < 0 else 'flat',
                    }
        return res
    base = average([Decimal(str(r[field])) for r in baseline])
    if base == 0:
        return {'status': 'cannot_compute', 'reason': 'Prior-quarter average is zero',
                'noticeable': False, 'change_pct': None, 'baseline': base}
    change = (Decimal(str(target[field])) - base) / abs(base)
    noticeable = abs(change) >= Decimal(str(settings['noticeable_change']))
    return {'status': 'ok', 'reason': None, 'baseline': base, 'change_pct': change * 100,
            'noticeable': noticeable, 'direction': 'up' if change > 0 else 'down' if change < 0 else 'flat'}


def sales_trends(deals, as_of, settings, portal, *, fy_start_month=DEFAULT_FY_START_MONTH):
    fy_m = validate_fy_start_month(fy_start_month)
    current = quarter_start(as_of, fy_start_month=fy_m)
    start = shift_quarter(current, -settings['closed_quarters'])
    closed = [d for d in deals if is_closed_deal(d) and d.get('closedate')
              and start <= day(d['closedate']) <= as_of]
    cohort = [d for d in deals if is_closed_won(d) and d.get('closedate')
              and start <= day(d['closedate']) <= as_of]
    rows = []
    for offset in range(-settings['closed_quarters'], 1):
        qstart = shift_quarter(current, offset)
        end = min(as_of, shift_quarter(qstart, 1) - timedelta(days=1))
        selected = [d for d in cohort if qstart <= day(d['closedate']) <= end]
        row = stats(selected)
        row |= {'quarter': quarter_label(qstart, fy_start_month=fy_m), 'start': qstart.isoformat(), 'end': end.isoformat(),
                'quarter_to_date': offset == 0, 'won_deals': row['won_count'],
                'deal_ids': sorted(d['hubspot_id'] for d in selected),
                'citation': 'sales_analytics@v1:sales_trends'}
        row['reasons'] = {field: 'No usable won deal values' for field in
                         ('average_deal_size', 'median_deal_size', 'median_cycle_days') if row[field] is None}
        row['status'] = 'cannot_compute' if row['reasons'] else 'ok'
        row['metric_status'] = {field: 'cannot_compute' if row[field] is None else 'ok' for field in
                                ('average_deal_size', 'median_deal_size', 'median_cycle_days')}
        rows.append(row)
    cycle_trend = comparison(rows, 'median_cycle_days', settings)
    size_trend = comparison(rows, 'average_deal_size', settings)
    last = rows[-2]
    if not cycle_trend['noticeable'] and not size_trend['noticeable']:
        headline = (f"No notable change in sales cycle or deal size in {last['quarter']}."
                    if cycle_trend['status'] == size_trend['status'] == 'ok' else
                    f"Not enough data to assess sales cycle and deal size trends in {last['quarter']}.")
    else:
        cycle_text = (f"Median sales cycle is {last['median_cycle_days']:g} days in {last['quarter']}, "
                      f"{cycle_trend['direction']} {abs(cycle_trend['change_pct']):.1f}% vs the prior 4-quarter average"
                      if cycle_trend['status'] == 'ok' else
                      f"Sales cycle trend is unavailable in {last['quarter']}")
        size_text = (f"average deal size {size_trend['direction'] if size_trend['noticeable'] else 'flat'} "
                     f"at {currency_symbol()}{last['average_deal_size']:,.2f}" if size_trend['status'] == 'ok' else
                     'deal size trend is unavailable')
        headline = f'{cycle_text}; {size_text}.'
    cohort_stats = stats(cohort)
    priced_n = cohort_stats['amount_sample_count']
    zero_n = int(cohort_stats.get('zero_amount_won_count') or 0)
    zero_share = (Decimal(zero_n) / Decimal(priced_n)) if priced_n > 0 else Decimal(0)
    plg_zero_won = (
        {
            'detected': True,
            'zero_won_count': zero_n,
            'priced_won_count': priced_n,
            'zero_share_pct': zero_share * 100,
            'paid_won_count': int(cohort_stats.get('paid_won_count') or 0),
            'paid_median_deal_size': cohort_stats.get('paid_median_deal_size'),
            'paid_average_deal_size': cohort_stats.get('paid_average_deal_size'),
        }
        if zero_n >= 3 and zero_share >= Decimal('0.20')
        else None
    )
    cur_q_deals = [d for d in cohort if current <= day(d['closedate']) <= as_of]
    cur_q_priced = [(d, v) for d in cur_q_deals if (v := amount(d)) is not None]
    cur_q_won_amt = sum((v for _, v in cur_q_priced), Decimal(0))
    in_q_created_won = [
        (d, v) for d, v in cur_q_priced
        if (cd := day(d.get('createdate'))) is not None and current <= cd <= as_of
    ]
    in_q_won_amt = sum((v for _, v in in_q_created_won), Decimal(0))
    in_q_share_pct = (
        (in_q_won_amt / cur_q_won_amt * Decimal(100))
        if cur_q_won_amt > 0
        else None
    )
    in_quarter_velocity = (
        {
            'high_velocity': True,
            'quarter': rows[-1]['quarter'],
            'in_quarter_won_amount': in_q_won_amt,
            'total_qtd_won_amount': cur_q_won_amt,
            'in_quarter_won_count': len(in_q_created_won),
            'total_qtd_won_count': len(cur_q_deals),
            'in_quarter_share_pct': in_q_share_pct,
        }
        if in_q_share_pct is not None and in_q_share_pct >= Decimal('40')
        else None
    )
    return {'rows': rows, 'lineage': lineage(cohort, portal), 'headline': headline,
            'closed_window': {'start': start.isoformat(), 'end': as_of.isoformat(),
                              'closed_quarters': settings['closed_quarters'], 'includes_qtd': True,
                              'closed_deals': len(closed)},
            'trends': {'median_cycle_days': cycle_trend, 'average_deal_size': size_trend},
            'plg_zero_won': plg_zero_won,
            'in_quarter_velocity': in_quarter_velocity,
            'field_coverage': [coverage('amount', [amount(d) for d in cohort], sparse_below=settings['sparse_below']),
                               coverage('create_date', [d.get('createdate') for d in cohort], sparse_below=settings['sparse_below']),
                               coverage('sales_cycle', [cycle(d) for d in cohort], sparse_below=settings['sparse_below'])],
            'excluded_values': {'negative_cycle_count': sum(bool(d.get('createdate') and day(d['createdate']) > day(d['closedate'])) for d in cohort),
                                'missing_amount_count': sum(amount(d) is None for d in cohort)},
            'chart_settings': deepcopy(settings['charts']['sales_trends'])}


_DEFAULT_MONEY_EDGES = [10000, 25000, 50000, 100000]


def _fmt_band_money(edge):
    val = float(edge)
    if val >= 1_000_000:
        return f'{val / 1_000_000:g}M'
    if val >= 1_000:
        return f'{val / 1_000:g}k'
    return f'{val:g}'


def _effective_deal_size_edges(amounts, default_edges):
    """Preserve mid-market default edges unless >=90% of priced deals collapse into one extreme."""
    if list(default_edges) != _DEFAULT_MONEY_EDGES or len(amounts) < 5:
        return default_edges
    if min(amounts) == max(amounts):
        return default_edges
    total = len(amounts)
    if sum(v < 10_000 for v in amounts) / total >= 0.9:
        if sum(v < 1_000 for v in amounts) / total >= 0.9:
            return [250, 500, 1000, 2500]
        return [1000, 2500, 5000, 10000]
    if sum(v >= 100_000 for v in amounts) / total >= 0.9:
        if sum(v >= 250_000 for v in amounts) / total >= 0.9:
            return [250000, 500000, 1000000, 2500000]
        return [100000, 250000, 500000, 1000000]
    return default_edges


def band(value, edges, *, money=False):
    value = decimal(value)
    if value is None:
        return None
    index = next((i for i, edge in enumerate(edges) if value < edge), len(edges))
    if money:
        sym = currency_symbol()
        if index == 0:
            return f'<{sym}{_fmt_band_money(edges[0])}'
        if index == len(edges):
            return f'{sym}{_fmt_band_money(edges[-1])}+'
        lo, hi = _fmt_band_money(edges[index - 1]), _fmt_band_money(edges[index])
        if lo[-1] in ('k', 'M') and hi[-1] == lo[-1]:
            lo = lo[:-1]
        return f'{sym}{lo}–{hi}'
    if index == 0:
        return f'<{edges[0]}'
    return f'{edges[-1]}+' if index == len(edges) else f'{edges[index-1]}–{edges[index]-1}'


def _span_label(q_specs):
    if not q_specs:
        return ''
    if len(q_specs) == 1:
        q = q_specs[0]
        return f"{q['quarter']} QTD" if q['quarter_to_date'] else q['quarter']
    first, last = q_specs[0], q_specs[-1]
    f_parts, l_parts = first['quarter'].split(), last['quarter'].split()
    tail = l_parts[1] if len(f_parts) == 2 and len(l_parts) == 2 and f_parts[0] == l_parts[0] else last['quarter']
    return f"{first['quarter']}–{tail}{' QTD' if last['quarter_to_date'] else ''}"


def _alignment_signal(value, win_rate_pct, overall_wr_pct, open_share_pct, won_share_pct, gap_limit):
    if (value == '(missing)' or win_rate_pct is None or overall_wr_pct is None
            or open_share_pct is None or won_share_pct is None):
        return 'insufficient_sample'
    wr_diff = win_rate_pct - overall_wr_pct
    share_gap = open_share_pct - won_share_pct
    if wr_diff <= Decimal('-5.0') and (share_gap >= gap_limit or open_share_pct >= Decimal('25.0')):
        return 'over_indexed'
    if wr_diff >= Decimal('8.0') and share_gap <= -gap_limit:
        return 'under_fed'
    if wr_diff >= Decimal('5.0') and open_share_pct >= won_share_pct - Decimal('3.0') and open_share_pct >= Decimal('10.0'):
        return 'sweet_spot'
    return 'aligned'


def where_we_win(deals, as_of, settings, portal, schema, company_access, *, fy_start_month=DEFAULT_FY_START_MONTH):
    win_q = settings['win_window_quarters']
    cur_q_start = quarter_start(as_of, fy_start_month=fy_start_month)
    start = shift_quarter(cur_q_start, 1 - win_q)
    cohort = [d for d in deals if is_closed_deal(d) and d.get('closedate')
              and start <= day(d['closedate']) <= as_of]
    open_cohort = [d for d in deals if not is_closed_deal(d)
                   and not (d.get('createdate') and day(d['createdate']) > as_of)]
    overall = stats(cohort)
    minimum = settings['minimum_closed_deals']
    mat_cfg = settings.get('materiality') or {}
    wr_mat_limit = decimal(mat_cfg.get('win_rate_delta_pts')) or Decimal('5.0')
    mix_mat_limit = decimal(mat_cfg.get('mix_shift_pts')) or Decimal('5.0')
    align_gap_limit = decimal(mat_cfg.get('alignment_gap_pts')) or Decimal('8.0')

    def rate(row):
        return Decimal(row['won_count']) / row['closed_count'] if row['closed_count'] >= minimum else None

    def low_sample_rate(row):
        return Decimal(row['won_count']) / row['closed_count'] if LOW_SAMPLE_MIN <= row['closed_count'] < minimum else None

    def dollar_rate(row):
        if row['closed_amount_sample_count'] >= minimum and row['closed_amount'] and row['won_amount'] is not None:
            return row['won_amount'] / row['closed_amount']
        return None

    def low_sample_dollar_rate(row):
        if LOW_SAMPLE_MIN <= row['closed_amount_sample_count'] < minimum and row['closed_amount'] and row['won_amount'] is not None:
            return row['won_amount'] / row['closed_amount']
        return None

    overall['win_rate'] = rate(overall)
    overall['win_rate_status'] = 'cannot_compute' if overall['win_rate'] is None else 'ok'
    overall['win_rate_pct'] = overall['win_rate'] * 100 if overall['win_rate'] is not None else None
    overall_low = low_sample_rate(overall)
    if overall_low is not None:
        overall['low_sample'] = True
        overall['low_sample_win_rate_pct'] = overall_low * 100
    overall_dwr = dollar_rate(overall)
    overall['dollar_win_rate'] = overall_dwr
    overall['dollar_win_rate_pct'] = overall_dwr * 100 if overall_dwr is not None else None
    overall_low_dwr = low_sample_dollar_rate(overall)
    if overall_low_dwr is not None:
        overall['low_sample_dollar_win_rate_pct'] = overall_low_dwr * 100

    # Quarter-by-quarter structure & recent-vs-prior comparison split.
    q_specs = []
    q_deals = []
    deal_q_idx = {}
    for idx, offset in enumerate(range(1 - win_q, 1)):
        qstart = shift_quarter(cur_q_start, offset)
        qend = min(as_of, shift_quarter(qstart, 1) - timedelta(days=1))
        bucket = [d for d in cohort if qstart <= day(d['closedate']) <= qend]
        for d in bucket:
            deal_q_idx[id(d)] = idx
        q_stat = stats(bucket)
        q_wr = rate(q_stat)
        q_low_wr = low_sample_rate(q_stat)
        q_dwr = dollar_rate(q_stat)
        q_specs.append({
            'quarter': quarter_label(qstart, fy_start_month=fy_start_month),
            'start': qstart.isoformat(),
            'end': qend.isoformat(),
            'quarter_to_date': offset == 0,
            'closed_count': q_stat['closed_count'],
            'won_count': q_stat['won_count'],
            'won_amount': q_stat['won_amount'],
            'closed_amount': q_stat['closed_amount'],
            'known_won_amount': q_stat['known_won_amount'],
            'missing_amount_count': q_stat['missing_amount_count'],
            'win_rate_pct': q_wr * 100 if q_wr is not None else None,
            'dollar_win_rate_pct': q_dwr * 100 if q_dwr is not None else None,
            **({'low_sample': True, 'low_sample_win_rate_pct': q_low_wr * 100} if q_low_wr is not None else {}),
        })
        q_deals.append(bucket)

    if win_q >= 2:
        half = max(1, win_q // 2)
        prior_idx = list(range(0, half))
        recent_idx = list(range(half, win_q))
        comparison_mode = 'recent_2q_vs_prior_2q' if win_q == 4 else 'recent_half_vs_prior_half'
        short_base = f'prior {len(prior_idx)}q'
        if (sum(q_specs[i]['closed_count'] for i in prior_idx) == 0
                and q_specs[-2]['closed_count'] > 0 and q_specs[-1]['closed_count'] > 0):
            prior_idx = [win_q - 2]
            recent_idx = [win_q - 1]
            comparison_mode = 'qtd_vs_prior_q'
            short_base = 'prior qtr'
    else:
        prior_idx, recent_idx = [], [0] if win_q == 1 else []
        comparison_mode = 'single_quarter'
        short_base = 'prior qtr'

    prior_set, recent_set = set(prior_idx), set(recent_idx)
    prior_label = _span_label([q_specs[i] for i in prior_idx])
    recent_label = _span_label([q_specs[i] for i in recent_idx])
    overall_prior = stats([d for i in prior_idx for d in q_deals[i]])
    overall_recent = stats([d for i in recent_idx for d in q_deals[i]])
    overall_prior_wr = rate(overall_prior)
    overall_recent_wr = rate(overall_recent)
    overall_prior_wr_pct = overall_prior_wr * 100 if overall_prior_wr is not None else None
    overall_recent_wr_pct = overall_recent_wr * 100 if overall_recent_wr is not None else None
    overall_wr_delta = (
        overall_recent_wr_pct - overall_prior_wr_pct
        if overall_recent_wr_pct is not None and overall_prior_wr_pct is not None
        else None
    )
    overall_wr_mat = abs(overall_wr_delta) >= wr_mat_limit if overall_wr_delta is not None else None
    overall_prior_dwr = dollar_rate(overall_prior)
    overall_recent_dwr = dollar_rate(overall_recent)
    overall_prior_dwr_pct = overall_prior_dwr * 100 if overall_prior_dwr is not None else None
    overall_recent_dwr_pct = overall_recent_dwr * 100 if overall_recent_dwr is not None else None
    overall_dwr_delta = (
        overall_recent_dwr_pct - overall_prior_dwr_pct
        if overall_recent_dwr_pct is not None and overall_prior_dwr_pct is not None
        else None
    )
    overall_dwr_mat = abs(overall_dwr_delta) >= wr_mat_limit if overall_dwr_delta is not None else None
    count_mix_eligible = bool(
        overall_recent['won_count'] >= minimum
        and overall_prior['won_count'] >= minimum
    )
    mix_eligible = bool(
        count_mix_eligible
        and overall_recent['won_amount']
        and overall_prior['won_amount']
    )
    trajectory = {
        'comparison_mode': comparison_mode,
        'recent_label': recent_label,
        'prior_label': prior_label,
        'short_base': short_base,
        'recent_closed_count': overall_recent['closed_count'],
        'recent_won_count': overall_recent['won_count'],
        'recent_won_amount': overall_recent['won_amount'],
        'recent_win_rate_pct': overall_recent_wr_pct,
        'recent_dollar_win_rate_pct': overall_recent_dwr_pct,
        'prior_closed_count': overall_prior['closed_count'],
        'prior_won_count': overall_prior['won_count'],
        'prior_won_amount': overall_prior['won_amount'],
        'prior_win_rate_pct': overall_prior_wr_pct,
        'prior_dollar_win_rate_pct': overall_prior_dwr_pct,
        'win_rate_delta_pts': overall_wr_delta,
        'win_rate_delta_material': overall_wr_mat,
        'dollar_win_rate_delta_pts': overall_dwr_delta,
        'dollar_win_rate_delta_material': overall_dwr_mat,
        'mix_shift_eligible': mix_eligible,
        'count_mix_shift_eligible': count_mix_eligible,
        'quarters': q_specs,
    }

    # Open pipeline portfolio for forward alignment.
    open_priced = [v for d in open_cohort if (v := amount(d)) is not None]
    total_open_priced = sum(open_priced, Decimal(0))
    open_missing_amt = len(open_cohort) - len(open_priced)

    priced_for_bands = [v for d in (*cohort, *open_cohort) if (v := amount(d)) is not None]
    deal_size_edges = _effective_deal_size_edges(priced_for_bands, settings['deal_size_bands'])
    getters = {'deal_size_band': lambda d: band(amount(d), deal_size_edges, money=True),
               'owner': lambda d: d.get('owner_email')}
    for field in settings['dimensions']:
        getters[field] = lambda d, field=field: (d.get('revenue_fields') or {}).get(field)
    getters |= {'company_industry': lambda d: (d.get('revenue_fields') or {}).get('company_industry'),
                'company_size': lambda d: band((d.get('revenue_fields') or {}).get('company_size'), settings['company_size_bands'])}

    rows, fields, open_only_rows = [], [], []
    for dimension, getter in getters.items():
        found = dimension in {'deal_size_band', 'owner'} or dimension in schema
        access = company_access or not dimension.startswith('company_')
        values = [getter(d) if access else None for d in cohort]
        fields.append(coverage(dimension, values, found=found, access=access, sparse_below=settings['sparse_below']))
        buckets = defaultdict(list)
        for d, value in zip(cohort, values, strict=True):
            buckets[str(value) if value not in (None, '') else '(missing)'].append(d)

        open_buckets = defaultdict(list)
        for d in open_cohort:
            oval = getter(d) if access else None
            open_buckets[str(oval) if oval not in (None, '') else '(missing)'].append(d)

        for value, group in sorted(buckets.items()):
            row = stats(group)
            share_amt = (
                row['won_amount'] / overall['won_amount']
                if overall['won_amount'] and row['won_amount'] is not None else None
            )
            share_pct = share_amt * 100 if share_amt is not None else None
            share_cnt_pct = (
                Decimal(row['won_count']) / Decimal(overall['won_count']) * 100
                if overall['won_count'] > 0 else None
            )
            rec_group = [d for d in group if deal_q_idx.get(id(d)) in recent_set]
            pri_group = [d for d in group if deal_q_idx.get(id(d)) in prior_set]
            rec_st, pri_st = stats(rec_group), stats(pri_group)
            rec_wr, pri_wr = rate(rec_st), rate(pri_st)
            rec_wr_pct = rec_wr * 100 if rec_wr is not None else None
            pri_wr_pct = pri_wr * 100 if pri_wr is not None else None
            wr_delta = (rec_wr_pct - pri_wr_pct) if (rec_wr_pct is not None and pri_wr_pct is not None) else None
            wr_mat = abs(wr_delta) >= wr_mat_limit if wr_delta is not None else None

            rec_dwr, pri_dwr = dollar_rate(rec_st), dollar_rate(pri_st)
            rec_dwr_pct = rec_dwr * 100 if rec_dwr is not None else None
            pri_dwr_pct = pri_dwr * 100 if pri_dwr is not None else None
            dwr_delta = (rec_dwr_pct - pri_dwr_pct) if (rec_dwr_pct is not None and pri_dwr_pct is not None) else None
            dwr_mat = abs(dwr_delta) >= wr_mat_limit if dwr_delta is not None else None

            rec_share = (
                rec_st['won_amount'] / overall_recent['won_amount'] * 100
                if overall_recent['won_amount'] and rec_st['won_amount'] is not None else None
            )
            pri_share = (
                pri_st['won_amount'] / overall_prior['won_amount'] * 100
                if overall_prior['won_amount'] and pri_st['won_amount'] is not None else None
            )
            mix_shift = (
                rec_share - pri_share
                if mix_eligible and rec_share is not None and pri_share is not None else None
            )
            mix_mat = abs(mix_shift) >= mix_mat_limit if mix_shift is not None else None

            rec_cnt_share = (
                Decimal(rec_st['won_count']) / Decimal(overall_recent['won_count']) * 100
                if overall_recent['won_count'] > 0 else None
            )
            pri_cnt_share = (
                Decimal(pri_st['won_count']) / Decimal(overall_prior['won_count']) * 100
                if overall_prior['won_count'] > 0 else None
            )
            cnt_mix_shift = (
                rec_cnt_share - pri_cnt_share
                if count_mix_eligible and rec_cnt_share is not None and pri_cnt_share is not None else None
            )
            cnt_mix_mat = abs(cnt_mix_shift) >= mix_mat_limit if cnt_mix_shift is not None else None

            q_series = []
            for qi, qspec in enumerate(q_specs):
                qg = [d for d in group if deal_q_idx.get(id(d)) == qi]
                qst = stats(qg)
                qwr = rate(qst)
                qlow = low_sample_rate(qst)
                qdwr = dollar_rate(qst)
                q_tot_won = qspec['won_amount']
                q_share = (
                    qst['won_amount'] / q_tot_won * 100
                    if q_tot_won and qst['won_amount'] is not None else None
                )
                q_cnt_share = (
                    Decimal(qst['won_count']) / Decimal(qspec['won_count']) * 100
                    if qspec['won_count'] > 0 else None
                )
                q_series.append({
                    'quarter': qspec['quarter'],
                    'quarter_to_date': qspec['quarter_to_date'],
                    'closed_count': qst['closed_count'],
                    'won_count': qst['won_count'],
                    'won_amount': qst['won_amount'],
                    'closed_amount': qst['closed_amount'],
                    'missing_amount_count': qst['missing_amount_count'],
                    'win_rate_pct': qwr * 100 if qwr is not None else None,
                    'dollar_win_rate_pct': qdwr * 100 if qdwr is not None else None,
                    **({'low_sample_win_rate_pct': qlow * 100} if qlow is not None else {}),
                    'share_pct': q_share,
                    'count_share_pct': q_cnt_share,
                })

            ogroup = open_buckets.get(value, [])
            opriced = [v for d in ogroup if (v := amount(d)) is not None]
            oamt = sum(opriced, Decimal(0)) if opriced or not ogroup else None
            oshare = (
                (sum(opriced, Decimal(0)) / total_open_priced * 100)
                if total_open_priced > 0 and (opriced or not ogroup) else None
            )
            align_gap = (oshare - share_pct) if (oshare is not None and share_pct is not None) else None
            ocnt_share = (
                (Decimal(len(ogroup)) / Decimal(len(open_cohort)) * 100)
                if len(open_cohort) > 0 else None
            )
            align_cnt_gap = (ocnt_share - share_cnt_pct) if (ocnt_share is not None and share_cnt_pct is not None) else None

            row_dwr = dollar_rate(row)
            row_dwr_pct = row_dwr * 100 if row_dwr is not None else None
            row_low_dwr = low_sample_dollar_rate(row)
            row |= {'dimension': dimension, 'value': value, 'win_rate': rate(row),
                    'dollar_win_rate': row_dwr,
                    'dollar_win_rate_pct': row_dwr_pct,
                    **({'low_sample_dollar_win_rate_pct': row_low_dwr * 100} if row_low_dwr is not None else {}),
                    'share_of_won_amount': share_amt,
                    'share_of_won_pct': share_pct,
                    'share_of_won_count_pct': share_cnt_pct,
                    'recent_closed_count': rec_st['closed_count'],
                    'recent_won_count': rec_st['won_count'],
                    'recent_won_amount': rec_st['won_amount'],
                    'recent_win_rate_pct': rec_wr_pct,
                    'recent_dollar_win_rate_pct': rec_dwr_pct,
                    'recent_share_pct': rec_share,
                    'recent_count_share_pct': rec_cnt_share,
                    'prior_closed_count': pri_st['closed_count'],
                    'prior_won_count': pri_st['won_count'],
                    'prior_won_amount': pri_st['won_amount'],
                    'prior_win_rate_pct': pri_wr_pct,
                    'prior_dollar_win_rate_pct': pri_dwr_pct,
                    'prior_share_pct': pri_share,
                    'prior_count_share_pct': pri_cnt_share,
                    'win_rate_delta_pts': wr_delta,
                    'win_rate_delta_material': wr_mat,
                    'dollar_win_rate_delta_pts': dwr_delta,
                    'dollar_win_rate_delta_material': dwr_mat,
                    'mix_shift_pts': mix_shift,
                    'mix_shift_material': mix_mat,
                    'count_mix_shift_pts': cnt_mix_shift,
                    'count_mix_shift_material': cnt_mix_mat,
                    'quarterly': q_series,
                    'open_count': len(ogroup),
                    'open_priced_count': len(opriced),
                    'open_amount': oamt,
                    'open_share_pct': oshare,
                    'open_vs_won_share_pts': align_gap,
                    'open_count_share_pct': ocnt_share,
                    'open_vs_won_count_share_pts': align_cnt_gap,
                    'open_deal_ids': sorted(d['hubspot_id'] for d in ogroup),
                    'deal_ids': sorted(d['hubspot_id'] for d in group),
                    'citation': 'sales_analytics@v1:where_we_win'}
            row['win_rate_pct'] = row['win_rate'] * 100 if row['win_rate'] is not None else None
            row_low = low_sample_rate(row)
            if row_low is not None:
                row['low_sample'] = True
                row['low_sample_win_rate_pct'] = row_low * 100
            row['open_alignment'] = _alignment_signal(
                value, row['win_rate_pct'], overall['win_rate_pct'], oshare, share_pct, align_gap_limit,
            )
            row['open_count_alignment'] = _alignment_signal(
                value, row['win_rate_pct'], overall['win_rate_pct'], ocnt_share, share_cnt_pct, align_gap_limit,
            )
            row['reasons'] = {}
            if row['win_rate'] is None:
                row['reasons']['win_rate'] = f'Fewer than {minimum} closed deals'
            for field in ('won_amount', 'share_of_won_amount', 'average_deal_size', 'median_cycle_days'):
                if row[field] is None:
                    row['reasons'][field] = 'Missing usable values or empty denominator'
            row['status'] = 'cannot_compute' if row['win_rate'] is None else 'ok'
            row['metric_status'] = {field: 'cannot_compute' if row[field] is None else 'ok' for field in
                                    ('won_amount', 'win_rate', 'share_of_won_amount', 'average_deal_size', 'median_cycle_days')}
            rows.append(row)

        for value, ogroup in sorted(open_buckets.items()):
            if value in buckets:
                continue
            opriced = [v for d in ogroup if (v := amount(d)) is not None]
            oamt = sum(opriced, Decimal(0)) if opriced else None
            oshare = (oamt / total_open_priced * 100) if (total_open_priced > 0 and oamt is not None) else None
            ocnt_share = (Decimal(len(ogroup)) / Decimal(len(open_cohort)) * 100) if len(open_cohort) > 0 else None
            open_only_rows.append({
                'dimension': dimension,
                'value': value,
                'open_count': len(ogroup),
                'open_priced_count': len(opriced),
                'open_amount': oamt,
                'open_share_pct': oshare,
                'open_count_share_pct': ocnt_share,
                'open_deal_ids': sorted(d['hubspot_id'] for d in ogroup),
            })

    unavailable = sum(f['status'] in {'sparse', 'not found', 'needs company access'} for f in fields)
    ranked = sorted([r for r in rows if r['value'] != '(missing)' and r['win_rate'] is not None],
                    key=lambda r: (-r['win_rate'], -r['closed_count'], r['dimension'], r['value']))
    if ranked:
        best = ranked[0]
        headline = (f"Strongest win rate is {best['dimension']} = {best['value']} "
                    f"({best['win_rate_pct']:.1f}% on {best['closed_count']} deals, "
                    f"vs {overall['win_rate_pct']:.1f}% overall); {unavailable} dimensions are sparse or missing.")
    else:
        headline = f'Not enough closed deals to rank win rates; {unavailable} dimensions are sparse or missing.'
    chart = deepcopy(settings['charts']['where_we_win'])
    chart['dimension'] = ranked[0]['dimension'] if ranked else 'deal_size_band'
    if not ranked:
        chart['x'] = chart['fallback_x']
    return {'rows': rows, 'overall': overall, 'trajectory': trajectory,
            'open_pipeline': {
                'open_count': len(open_cohort),
                'priced_count': len(open_priced),
                'open_amount': total_open_priced if (open_priced or not open_cohort) else None,
                'missing_amount_count': open_missing_amt,
                'open_only_rows': open_only_rows,
            },
            'open_lineage': lineage(open_cohort, portal),
            'lineage': lineage(cohort, portal),
            'window': {'start': start.isoformat(), 'end': as_of.isoformat(), 'quarters': win_q},
            'field_coverage': fields, 'headline': headline, 'chart_settings': chart}
