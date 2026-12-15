"""Build dashboard readouts from saved visits, live locations, and approved layoff rules."""

from collections import defaultdict

from django.utils import timezone

from .layoffs.credit import eligible_intervals, eligible_seconds
from .layoffs.reporting import finalized_credit, load_exclusions, seconds_until_pause
from .models import Lot, PatrolEntry, Vehicle


def build_vehicle_locations():
    """Return map positions and the credited time for each live visit."""
    vehicles = list(Vehicle.objects.select_related('current_lot'))
    now = timezone.now()
    exclusions = load_exclusions(
        ((v.current_lot_id, v.lot_entry_time) for v in vehicles
         if v.current_lot_id and v.lot_entry_time), now,
    )
    data = []
    for v in vehicles:
        data.append({
            'vehicle_id': v.vehicle_id,
            'latitude': v.last_lat,
            'longitude': v.last_lon,
            # Because current_lot is an Object now, we grab its .name safely
            'lot': v.current_lot.name if v.current_lot else None,
            'lot_entry_time': v.lot_entry_time.isoformat() if v.lot_entry_time else None,
            'last_update': v.last_update.isoformat() if v.last_update else None,
        })
        if v.current_lot_id and v.lot_entry_time:
            windows = exclusions.get(v.current_lot_id, ())
            data[-1]['credit_seconds'] = int(eligible_seconds(
                eligible_intervals(v.lot_entry_time, now, windows),
            ))
            data[-1]['credit_advances_for'] = seconds_until_pause(windows, now)
    return data


def _merged_interval_seconds(intervals):
    """Count overlapping vehicle visits to one lot only once."""
    if not intervals:
        return 0
    intervals.sort(key=lambda x: x[0])
    merged = [intervals[0]]
    for current in intervals[1:]:
        last = merged[-1]
        if current[0] <= last[1]:
            merged[-1] = (last[0], max(last[1], current[1]))
        else:
            merged.append(current)
    return sum((end - start).total_seconds() for start, end in merged)

def build_lot_report(*, shift_name, shift_date, now):
    """Return lot status and visit history for the dashboard sidebar."""
    day_ledgers = list(
        PatrolEntry.objects.filter(shift_date=shift_date)
        .select_related('lot').order_by('enter_time')
    )
    live_vehicles = list(
        Vehicle.objects.filter(current_lot__isnull=False, lot_entry_time__isnull=False)
        .select_related('current_lot')
    )
    exclusions = load_exclusions(
        [(entry.lot_id, entry.enter_time) for entry in day_ledgers]
        + [(vehicle.current_lot_id, vehicle.lot_entry_time) for vehicle in live_vehicles],
        now,
    )

    all_lots = dict(Lot.objects.filter(is_static_icon=False).values_list('name', 'priority_level'))
    daily_run_counts = {}
    completed_run_ends = {}
    current_shift_intervals = {}
    current_status = {}
    previous_shifts_data = {}
    lot_entries_history = {}
    latest_credit_times = {}
    live_timer_limits = {}

    def format_time(dt):
        local = timezone.localtime(dt) if timezone.is_aware(dt) else dt
        return local.strftime('%H:%M')

    for entry in day_ledgers:
        lot_name = entry.lot.name
        out_dt = entry.exit_time or now
        lot_entries_history.setdefault(lot_name, []).append({
            'in': format_time(entry.enter_time),
            'out': format_time(out_dt),
        })

        credit = finalized_credit(entry, out_dt, exclusions.get(entry.lot_id, ()))
        if credit.status is None:
            continue
        if credit.status == 'completed':
            # Entries arrive in start-time order. Track the end of the whole overlapping run.
            run_end = completed_run_ends.get(lot_name, entry.enter_time)
            if entry.enter_time >= run_end or out_dt <= entry.enter_time:
                daily_run_counts[lot_name] = daily_run_counts.get(lot_name, 0) + 1
            completed_run_ends[lot_name] = max(run_end, out_dt)

        latest = credit.intervals[-1][1] if credit.intervals else out_dt
        latest_credit_times[lot_name] = max(latest, latest_credit_times.get(lot_name, latest))

        if entry.shift_name == shift_name:
            current_shift_intervals.setdefault(lot_name, []).extend(credit.intervals)
            if current_status.get(lot_name) != 'completed':
                current_status[lot_name] = credit.status
        else:
            mins, secs = divmod(credit.seconds, 60)
            previous_shifts_data[lot_name] = {
                'status': credit.status,
                'time': f'{mins:02d}:{secs:02d}',
                'entries': lot_entries_history[lot_name],
                'last_completed': latest_credit_times[lot_name].isoformat(),
            }

    for vehicle in live_vehicles:
        lot_name = vehicle.current_lot.name
        windows = exclusions.get(vehicle.current_lot_id, ())
        current_shift_intervals.setdefault(lot_name, []).extend(
            eligible_intervals(vehicle.lot_entry_time, now, windows),
        )
        live_timer_limits[lot_name] = seconds_until_pause(windows, now)
        lot_entries_history.setdefault(lot_name, []).append({
            'in': format_time(vehicle.lot_entry_time), 'out': 'Active',
        })

    current_shift_data = {}
    for lot_name, intervals in current_shift_intervals.items():
        total_secs = int(_merged_interval_seconds(intervals))
        mins, secs = divmod(total_secs, 60)
        latest = latest_credit_times.get(lot_name)
        current_shift_data[lot_name] = {
            'status': current_status.get(lot_name, 'partial'),
            'time': f'{mins:02d}:{secs:02d}',
            'total_seconds': total_secs,
            'daily_runs': daily_run_counts.get(lot_name, 0),
            'priority': all_lots.get(lot_name, 'low'),
            'entries': lot_entries_history.get(lot_name, []),
            'last_completed': latest.isoformat() if latest else None,
            'credit_advances_for': live_timer_limits.get(lot_name, 0),
        }

    for lot_name, data in previous_shifts_data.items():
        if lot_name not in current_shift_data:
            data['daily_runs'] = daily_run_counts.get(lot_name, 0)
            data['priority'] = all_lots.get(lot_name, 'low')

    for lot_name, priority in all_lots.items():
        if lot_name not in current_shift_data and lot_name not in previous_shifts_data:
            current_shift_data[lot_name] = {
                'status': 'pending', 'time': '--:--', 'total_seconds': 0,
                'daily_runs': 0, 'priority': priority,
                'entries': lot_entries_history.get(lot_name, []),
                'last_completed': None,
            }

    food_stop_count = sum(
        entry.lot.name in {'CFA', 'MCD', 'CANES'}
        and (entry.duration_seconds or 0) >= 15
        for entry in day_ledgers
    )
    return {
        'current_shift': current_shift_data,
        'previous_shifts': previous_shifts_data,
        'food_stop_count': food_stop_count,
    }


def build_vehicle_summary(*, shift_name, shift_date, shift_start, now, include_details=False):
    """Return per-vehicle totals for finalized visits in the current shift."""
    elapsed_shift_seconds = max((now.replace(tzinfo=None) - shift_start.replace(tzinfo=None)).total_seconds(), 1)

    ledgers = list(PatrolEntry.objects.filter(
        shift_date=shift_date, shift_name=shift_name,
    ).select_related('lot'))
    exclusions = load_exclusions(((entry.lot_id, entry.enter_time) for entry in ledgers), now)

    summary = {}
    recent_visits = defaultdict(list)
    for entry in ledgers:
        credit = finalized_credit(entry, entry.exit_time or now, exclusions.get(entry.lot_id, ()))
        data = summary.setdefault(entry.vehicle_id, {
            "total_seconds": 0, "completed_lots": 0, "partial_lots": 0,
        })
        data["total_seconds"] += credit.seconds
        if credit.status == 'completed':
            data["completed_lots"] += 1
        elif credit.status == 'partial':
            data["partial_lots"] += 1
        if include_details and entry.exit_time and credit.seconds > 0:
            recent_visits[entry.vehicle_id].append((entry.exit_time, entry.lot.name, credit.seconds))

    results = []
    for vid, data in summary.items():
        patrol_secs = min(data["total_seconds"], elapsed_shift_seconds)
        patrol_pct = (patrol_secs / elapsed_shift_seconds) * 100
        transit_pct = 100 - patrol_pct

        mins, secs = divmod(int(patrol_secs), 60)
        result = {
            "vehicle_id": vid,
            "time_str": f"{mins:02d}:{secs:02d}",
            "completed_lots": data["completed_lots"],
            "patrol_pct": patrol_pct,
            "transit_pct": transit_pct
        }
        if include_details:
            visits = sorted(recent_visits[vid], key=lambda visit: visit[0], reverse=True)[:3]
            result['patrol_seconds'] = int(patrol_secs)
            result['recent_visits'] = [{'lot': lot, 'seconds': seconds} for _, lot, seconds in visits]
        results.append(result)

    results.sort(key=lambda x: x["patrol_pct"], reverse=True)
    return results
