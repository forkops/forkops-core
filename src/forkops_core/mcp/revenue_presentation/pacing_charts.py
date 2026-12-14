"""Select a comparable display window from already governed pacing series."""

from datetime import date
from math import ceil, floor, log10


def pacing_window(data, alignment):
    current = data['periods']['current']
    cutoff = (date.fromisoformat(current['through']) - date.fromisoformat(current['start'])).days + 1
    days = current['days']
    series = {
        key: [point for point in points
              if (point['x'] if alignment == 'elapsed_days' else days-point['x']) <= cutoff]
        for key, points in data['alignments'][alignment]['series'].items()
    }
    return cutoff, series


def label_positions(endpoints, top, bottom, gap):
    """Avoid overlapping endpoint annotations; never move their data marks."""
    placed = []
    for key, y in sorted(endpoints.items(), key=lambda item: item[1]):
        placed.append((key, max(top, y, placed[-1][1]+gap if placed else top)))
    shift = max(0, placed[-1][1]-bottom) if placed else 0
    return {key: y-shift for key, y in placed}


def pacing_bounds(values):
    """Round only the chart's money axis to readable ticks."""
    peak = max([1, *values])
    magnitude = 10 ** floor(log10(peak))
    high = next(factor*magnitude for factor in (1, 2, 2.5, 5, 10) if factor*magnitude >= peak)
    low = floor(min([0, *values])/(high/4))*(high/4)
    return low, high


def pacing_ticks(cutoff, days, alignment):
    """Readable axis days, with the two actual display boundaries retained."""
    step = next(n for n in (1, 2, 5, 10, 15, 20, 30) if n >= cutoff/5)
    low, high = (1, cutoff) if alignment == 'elapsed_days' else (days-cutoff, days-1)
    ticks = {low, high, *[n for n in range(ceil(low/step)*step, high, step)
                         if n-low >= step/2 and high-n >= step/2]}
    return sorted(n if alignment == 'elapsed_days' else days-n for n in ticks)
