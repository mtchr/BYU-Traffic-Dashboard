"""Compute eligible patrol time separately from the recorded visit."""

from datetime import datetime
from typing import Iterable


Interval = tuple[datetime, datetime]


def eligible_intervals(visit_start, visit_end, exclusions: Iterable[Interval]) -> list[Interval]:
    """Return the portions of a visit outside the union of layoff intervals.

    Intervals include their start and exclude their end. Callers pass the
    effective layoff end, including any early cancellation, for the visit's lot.
    All values must use the same clock convention as the visit.
    """
    if visit_end <= visit_start:
        return []

    periods = []
    cursor = visit_start
    for start, end in sorted(exclusions):
        clipped_start = max(cursor, start)
        clipped_end = min(visit_end, end)
        if clipped_end <= clipped_start:
            continue
        if cursor < clipped_start:
            periods.append((cursor, clipped_start))
        cursor = clipped_end
        if cursor == visit_end:
            break

    if cursor < visit_end:
        periods.append((cursor, visit_end))
    return periods


def eligible_seconds(intervals: Iterable[Interval]) -> float:
    """Sum eligible portions without rounding individual fragments."""
    return sum((end - start).total_seconds() for start, end in intervals)


def credited_status(seconds, *, completion_seconds, verification_seconds):
    """Apply the normal lot thresholds to eligible time on a finalized visit."""
    if seconds <= 0:
        return None
    if seconds >= completion_seconds:
        return 'completed'
    if seconds >= verification_seconds:
        return 'partial'
    return None
