"""Translate saved layoff windows into credit for dashboard reports."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import timedelta

from tracker.lot_polygons import COMPLETION_THRESHOLDS, VERIFICATION_TIME
from tracker.models import Layoff

from .credit import Interval, credited_status, eligible_intervals, eligible_seconds
from .services import effective_end


@dataclass
class VisitCredit:
    intervals: list[Interval]
    seconds: int
    status: str | None


def load_exclusions(visits, now):
    """Load relevant windows for all reported visits in one query."""
    visits = list(visits)
    if not visits:
        return {}

    earliest_visit = min(start for _, start in visits)
    records = Layoff.objects.filter(
        lot_id__in={lot_id for lot_id, _ in visits},
        ends_at__gt=earliest_visit,
        starts_at__lt=now + timedelta(days=1),
    ).order_by()
    exclusions = defaultdict(list)
    for record in records:
        end = effective_end(record)
        if end > record.starts_at:
            exclusions[record.lot_id].append((record.starts_at, end))
    return exclusions


def finalized_credit(entry, end, exclusions):
    """Retain saved credit for unchanged visits and reclassify clipped ones."""
    intervals = eligible_intervals(entry.enter_time, end, exclusions)
    if intervals == [(entry.enter_time, end)] or end <= entry.enter_time:
        return VisitCredit(intervals, entry.duration_seconds or 0, entry.status)

    seconds = eligible_seconds(intervals)
    status = credited_status(
        seconds,
        completion_seconds=COMPLETION_THRESHOLDS.get(
            entry.lot.name, COMPLETION_THRESHOLDS['default'],
        ),
        verification_seconds=VERIFICATION_TIME,
    )
    if status is None:
        return VisitCredit([], 0, None)
    return VisitCredit(intervals, int(seconds), status)


def seconds_until_pause(exclusions, now):
    """Bound a browser's live timer at the next start, or pause it now."""
    starts_in = [
        max(0, (start - now).total_seconds())
        for start, end in exclusions if end > now
    ]
    return min(starts_in, default=None)
