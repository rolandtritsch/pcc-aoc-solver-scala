"""Deterministic day eligibility; durable admission owns the actual cap."""
from common import Blocked, days, identity


def eligible_days(progress, year, end_day=None):
    if type(year) is not int or not 2015 <= year <= 2025:
        raise Blocked('Year outside AoC calendar')
    last = days(year)
    end_day = last if end_day is None else end_day
    if not 1 <= end_day <= last:
        raise Blocked('Invalid day window')
    parts = progress['parts']
    def accepted(day, part):
        value = parts.get(identity(year, day, part), {})
        if value and (value.get('outcome') != 'accepted' or not value.get('site')):
            raise Blocked('Untrusted completion entry')
        return value.get('outcome') == 'accepted'
    result = []
    for day in range(1, end_day + 1):
        if accepted(day, 1) and accepted(day, 2):
            continue
        if day == last and any(not accepted(d, p) for d in range(1, last) for p in (1, 2)):
            continue
        result.append((year, day, 2 if accepted(day, 1) else 1))
    return result


def work_identity(spec):
    # Expiry, holder run and fence are not task identity. A retry of an API
    # creation must address the same issue even after an execution handoff.
    return {k: spec[k] for k in ('generation', 'year', 'day', 'part', 'stage', 'attemptId', 'attempt')}
