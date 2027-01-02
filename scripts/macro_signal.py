#!/usr/bin/env python3
"""Shared macro buy-signal logic for the dashboard and the backtest.

The dashboard does not recompute this rule in the browser. scripts/fetch_macro.py
writes the latest state into macro.json, and scripts/backtest_signal.py imports
the same functions.

Liquidity proxy used by the live badge
--------------------------------------
WALCL, resampled to monthly by taking the last weekly observation in each
calendar month. Units stay FRED's millions of US dollars.

This is a US central-bank balance-sheet proxy. It is not the Michael Howell /
CrossBorder Capital Global Liquidity Index.

Also computed for display, and not used by the badge:
  net liquidity (millions USD) = WALCL - WTREGEN - RRPONTSYD * 1000
  M2SL, billions of US dollars

Rate pivot
----------
A local peak is a month whose effective fed funds rate is at least the prior
month and strictly above the next month. The peak is confirmed only when that
next month is known. A peak counts as a cycle peak only if the rate later
falls at least 0.10 percentage point below it before printing a new high;
smaller wiggles, common inside a hiking cycle, are ignored. The pivot is the
first later month in which the rate declines. Condition (a) stays active from
that pivot until the rate prints above the peak that preceded the pivot.

Condition (a): the latest rate is falling versus the prior month, or it sits
at a cycle low. Cycle low means the latest rate equals the minimum of the
trailing 36 monthly prints (2-decimal FRED precision) and that window's
maximum is at least 0.10 percentage point higher.

Condition (b): after the pivot month, the liquidity proxy rose month over
month for the two latest consecutive months.

States
------
buy-signal: (a) and (b)
watch:      (a) and not (b)
neutral:    otherwise

Release lag (used by the backtest; the live file uses whatever FRED has
already published)
-------------------------------------------------------------------------
Values are the current FRED vintage, not ALFRED first prints. A month is
still withheld until its documented publication date:
  FEDFUNDS month M: first US business day of month M+1 (H.15 monthly average)
  WALCL month-end Wednesday: the following Thursday (H.4.1), next weekday if
    that Thursday is a weekend
  M2SL month M: the 16th of month M+1 before March 2021 (H.6 was weekly;
    this is a conservative stand-in for the old ~2-week lag), and the fourth
    Tuesday of month M+1 from the February 2021 observation onward
"""
from __future__ import annotations

import calendar
import datetime as dt
from typing import Iterable

CYCLE_LOOKBACK = 36
CYCLE_LOW_EPS = 0.005
CYCLE_RANGE_MIN = 0.10
PEAK_DECLINE_MIN = 0.10
M2_MONTHLY_FROM = dt.date(2021, 2, 1)

# Observed US federal holidays that can move a first-business-day release.
# The set is intentionally small: weekends plus these dates.
_FIXED_HOLIDAYS = {(1, 1), (6, 19), (7, 4), (11, 11), (12, 25)}


def parse_day(value) -> dt.date:
    if isinstance(value, dt.date) and not isinstance(value, dt.datetime):
        return value
    if isinstance(value, dt.datetime):
        return value.date()
    return dt.date.fromisoformat(str(value)[:10])


def month_start(day: dt.date) -> dt.date:
    return dt.date(day.year, day.month, 1)


def add_months(day: dt.date, n: int) -> dt.date:
    month = day.month - 1 + n
    year = day.year + month // 12
    month = month % 12 + 1
    last = calendar.monthrange(year, month)[1]
    return dt.date(year, month, min(day.day, last))


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> dt.date:
    first = dt.date(year, month, 1)
    shift = (weekday - first.weekday()) % 7
    return first + dt.timedelta(days=shift + 7 * (n - 1))


def _last_weekday(year: int, month: int, weekday: int) -> dt.date:
    last = dt.date(year, month, calendar.monthrange(year, month)[1])
    return last - dt.timedelta(days=(last.weekday() - weekday) % 7)


def is_us_holiday(day: dt.date) -> bool:
    if (day.month, day.day) in _FIXED_HOLIDAYS:
        return True
    # New Year's observed on Friday when Jan 1 is Saturday, Monday when Sunday.
    if day.month == 1 and day.day == 2 and dt.date(day.year, 1, 1).weekday() == 6:
        return True
    if day.month == 12 and day.day == 31 and dt.date(day.year, 12, 31).weekday() == 4 and dt.date(day.year + 1, 1, 1).weekday() == 5:
        return True
    if day == _nth_weekday(day.year, 1, 0, 3):  # MLK
        return True
    if day == _nth_weekday(day.year, 2, 0, 3):  # Presidents
        return True
    if day == _last_weekday(day.year, 5, 0):  # Memorial
        return True
    if day == _nth_weekday(day.year, 9, 0, 1):  # Labor
        return True
    if day == _nth_weekday(day.year, 10, 0, 2):  # Columbus
        return True
    if day == _nth_weekday(day.year, 11, 3, 4):  # Thanksgiving
        return True
    return False


def next_business_day(day: dt.date) -> dt.date:
    while day.weekday() >= 5 or is_us_holiday(day):
        day += dt.timedelta(days=1)
    return day


def first_business_day(year: int, month: int) -> dt.date:
    return next_business_day(dt.date(year, month, 1))


def fourth_tuesday(year: int, month: int) -> dt.date:
    return _nth_weekday(year, month, 1, 4)


def fedfunds_available_on(month: dt.date) -> dt.date:
    nxt = add_months(month_start(month), 1)
    return first_business_day(nxt.year, nxt.month)


def walcl_available_on(observation: dt.date) -> dt.date:
    """H.4.1 is released the Thursday after the Wednesday observation."""
    release = observation + dt.timedelta(days=1)
    return next_business_day(release)


def m2_available_on(month: dt.date) -> dt.date:
    month = month_start(month)
    nxt = add_months(month, 1)
    if month < M2_MONTHLY_FROM:
        return next_business_day(dt.date(nxt.year, nxt.month, 16))
    return next_business_day(fourth_tuesday(nxt.year, nxt.month))


def resample_month_end(rows: Iterable[tuple[dt.date, float]]) -> list[tuple[dt.date, float, dt.date]]:
    """Last observation in each calendar month.

    Returns (month_start, value, observation_date).
    """
    by_month: dict[dt.date, tuple[dt.date, float]] = {}
    for day, value in rows:
        if value is None:
            continue
        key = month_start(day)
        prev = by_month.get(key)
        if prev is None or day >= prev[0]:
            by_month[key] = (day, float(value))
    out = []
    for key in sorted(by_month):
        obs, value = by_month[key]
        out.append((key, value, obs))
    return out


def monthly_points(rows: Iterable[tuple[dt.date, float]]) -> list[tuple[dt.date, float, dt.date]]:
    out = []
    for day, value in rows:
        if value is None:
            continue
        day = parse_day(day)
        out.append((month_start(day), float(value), day))
    out.sort()
    # Keep the last print if a month appears twice.
    dedup = {}
    for month, value, obs in out:
        dedup[month] = (month, value, obs)
    return [dedup[k] for k in sorted(dedup)]


def _rate_map(points):
    return {month_start(m): float(v) for m, v, *_ in points}


def confirmed_peaks(rates: list[tuple[dt.date, float]]) -> list[int]:
    """Local peaks that were later followed by a decline of at least 0.10."""
    peaks = []
    for i in range(1, len(rates) - 1):
        if not (rates[i][1] + 1e-12 >= rates[i - 1][1] and rates[i][1] > rates[i + 1][1] + 1e-12):
            continue
        peak = rates[i][1]
        declined = False
        for j in range(i + 1, len(rates)):
            if rates[j][1] > peak + 1e-12:
                break
            if rates[j][1] <= peak - PEAK_DECLINE_MIN + 1e-12:
                declined = True
                break
        if declined:
            peaks.append(i)
    return peaks


def latest_pivot(rates: list[tuple[dt.date, float]]):
    """Return (pivot_index, peak_index) for the latest confirmed easing pivot."""
    peaks = confirmed_peaks(rates)
    if not peaks:
        return None
    peak_i = peaks[-1]
    for j in range(peak_i + 1, len(rates)):
        if rates[j][1] < rates[j - 1][1] - 1e-12:
            return j, peak_i
    return None


def at_cycle_low(rates: list[tuple[dt.date, float]]) -> bool:
    if len(rates) < 2:
        return False
    window = rates[-CYCLE_LOOKBACK:]
    latest = window[-1][1]
    lo = min(v for _, v in window)
    hi = max(v for _, v in window)
    return latest <= lo + CYCLE_LOW_EPS and (hi - lo) >= CYCLE_RANGE_MIN


def expansion_streak(liq: list[tuple[dt.date, float]], pivot_month: dt.date) -> int:
    """Consecutive month-over-month increases ending at the latest point, after the pivot."""
    streak = 0
    for i in range(len(liq) - 1, 0, -1):
        month, value = liq[i]
        prev_month, prev_value = liq[i - 1]
        if month <= pivot_month:
            break
        if value > prev_value:
            streak += 1
        else:
            break
    return streak


def evaluate(rate_points, liq_points) -> dict:
    """Evaluate the badge on aligned monthly points already filtered to known data.

    rate_points / liq_points: iterable of (month, value) or (month, value, obs).
    """
    rates = sorted((month_start(parse_day(p[0])), float(p[1])) for p in rate_points)
    liq = sorted((month_start(parse_day(p[0])), float(p[1])) for p in liq_points)
    if len(rates) < 3 or len(liq) < 3:
        return {
            "state": "neutral",
            "reason": "Not enough monthly history",
            "asOf": None,
        }

    # Align on months present in both series, keeping rate history for the pivot.
    liq_months = {m for m, _ in liq}
    aligned_rates = [(m, v) for m, v in rates if m in liq_months]
    if len(aligned_rates) < 3:
        return {"state": "neutral", "reason": "Rate and liquidity months do not overlap", "asOf": None}

    latest_month, latest_rate = aligned_rates[-1]
    prev_rate = aligned_rates[-2][1]
    falling = latest_rate < prev_rate - 1e-12
    cycle_low = at_cycle_low(aligned_rates)
    pivot = latest_pivot(aligned_rates)

    pivot_month = None
    peak_month = None
    peak_rate = None
    regime_open = False
    if pivot is not None:
        pivot_i, peak_i = pivot
        pivot_month = aligned_rates[pivot_i][0]
        peak_month = aligned_rates[peak_i][0]
        peak_rate = aligned_rates[peak_i][1]
        # Easing regime ends if the rate later prints above that peak.
        regime_open = latest_month >= pivot_month and latest_rate <= peak_rate + 1e-12

    condition_a = bool(regime_open and (falling or cycle_low))
    streak = expansion_streak(liq, pivot_month) if pivot_month else 0
    # Expansion months must themselves be after the pivot. The streak counter
    # already stops at the pivot month.
    condition_b = bool(condition_a and streak >= 2)

    if condition_b:
        state = "buy-signal"
    elif condition_a:
        state = "watch"
    else:
        state = "neutral"

    liq_latest = next(v for m, v in liq if m == latest_month)
    changes = []
    liq_by_month = dict(liq)
    cursor = latest_month
    for _ in range(3):
        prev = add_months(cursor, -1)
        if cursor in liq_by_month and prev in liq_by_month and liq_by_month[prev] != 0:
            changes.append({
                "month": cursor.isoformat()[:7],
                "change": liq_by_month[cursor] - liq_by_month[prev],
                "changePct": (liq_by_month[cursor] / liq_by_month[prev] - 1) * 100,
            })
        cursor = prev
    changes.reverse()

    reasons = []
    if pivot_month is None:
        reasons.append("No confirmed easing pivot")
    elif not regime_open:
        reasons.append("Easing regime ended after the rate rose above the prior peak")
    else:
        if falling:
            reasons.append("Fed funds falling")
        if cycle_low:
            reasons.append("Fed funds at a trailing cycle low")
        if not falling and not cycle_low:
            reasons.append("Fed funds is neither falling nor at a cycle low")
        if streak >= 2:
            reasons.append("Liquidity proxy up two consecutive months after the pivot")
        elif streak == 1:
            reasons.append("Liquidity proxy up one month after the pivot")
        else:
            reasons.append("Liquidity proxy has not expanded after the pivot")

    return {
        "state": state,
        "asOf": latest_month.isoformat()[:7],
        "rate": latest_rate,
        "ratePrev": prev_rate,
        "rateChange": latest_rate - prev_rate,
        "rateFalling": falling,
        "rateAtCycleLow": cycle_low,
        "conditionA": condition_a,
        "conditionB": condition_b,
        "pivotMonth": pivot_month.isoformat()[:7] if pivot_month else None,
        "peakMonth": peak_month.isoformat()[:7] if peak_month else None,
        "peakRate": peak_rate,
        "expansionMonths": streak,
        "liquidity": liq_latest,
        "liquidityChanges": changes,
        "reason": "; ".join(reasons),
    }


def known_months(rate_points, liq_points, asof: dt.date, liq_available):
    """Keep only months whose rate and liquidity prints were public by asof.

    liq_available(month, obs_date) -> date
    """
    rates = []
    for month, value, obs in rate_points:
        if fedfunds_available_on(month) <= asof:
            rates.append((month, value, obs))
    liqs = []
    for month, value, obs in liq_points:
        if liq_available(month, obs) <= asof and fedfunds_available_on(month) <= asof:
            liqs.append((month, value, obs))
    # A month enters the panel only when both inputs are public.
    rate_months = {m for m, _, _ in rates}
    liq_months = {m for m, _, _ in liqs}
    both = rate_months & liq_months
    rates = [p for p in rates if p[0] in both]
    liqs = [p for p in liqs if p[0] in both]
    return rates, liqs


def month_known_on(month: dt.date, liq_obs: dt.date, liq_kind: str) -> dt.date:
    if liq_kind == "M2SL":
        liq_day = m2_available_on(month)
    else:
        liq_day = walcl_available_on(liq_obs)
    return max(fedfunds_available_on(month), liq_day)
