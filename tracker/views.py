import json
from datetime import timedelta

from django.shortcuts import render
from django.http import JsonResponse, HttpResponse
from django.views.decorators.csrf import csrf_exempt
from django.utils import timezone

from .models import Lot, Vehicle, VehicleLog, PatrolEntry, LotEvent, Layoff
from .layoffs.credit import eligible_intervals, eligible_seconds
from .layoffs.reporting import finalized_credit, load_exclusions, seconds_until_pause
from .utils import get_current_shift_info
from .geofence import get_lot
from . import lot_polygons
from django.contrib.auth.decorators import login_required

from .geofence import get_lot

@csrf_exempt
def update_location(request):
    if request.method == 'POST':
        try:
            data = json.loads(request.body)
            
            # 1. Translate string from geofence into the actual Lot database object
            calculated_lot_name = get_lot(data['lat'], data['lon'])
            calculated_lot = Lot.objects.filter(name=calculated_lot_name).first() if calculated_lot_name else None
            
            thresholds = getattr(lot_polygons, 'COMPLETION_THRESHOLDS', {"default": 30})
            verification_time = getattr(lot_polygons, 'VERIFICATION_TIME', 15)
            
            shift_name, shift_date, shift_start_time = get_current_shift_info()
            
            vehicle_obj = Vehicle.objects.filter(vehicle_id=data['vehicle_id']).first()
            current_time = timezone.now()
            
            if vehicle_obj:
                entry_time = vehicle_obj.lot_entry_time
                last_visited = vehicle_obj.last_visited_lot
                drift_start = vehicle_obj.drift_start_time
                
                # --- DRIFT PROTECTION LOGIC ---
                if vehicle_obj.current_lot:
                    if calculated_lot == vehicle_obj.current_lot:
                        # Pinging safely inside the lot. Clear any drift warnings.
                        drift_start = None
                    else:
                        # Pinging OUTSIDE the lot.
                        if not drift_start:
                            # Start the 15-second grace period
                            drift_start = current_time
                            calculated_lot = vehicle_obj.current_lot 
                        else:
                            # Drift confirmed?
                            drift_duration = (current_time - drift_start).total_seconds()
                            if drift_duration >= 15:
                                actual_exit_time = drift_start
                                duration = (actual_exit_time - vehicle_obj.lot_entry_time).total_seconds()
                                
                                # Safety fallback if a lot doesn't exist in thresholds
                                lot_name_key = vehicle_obj.current_lot.name if vehicle_obj.current_lot else "default"
                                req_time = thresholds.get(lot_name_key, thresholds.get("default", 30))
                                
                                # Create the PatrolEntry using the new fields!
                                if duration >= req_time or duration >= verification_time:
                                    status = 'completed' if duration >= req_time else 'partial'
                                    PatrolEntry.objects.create(
                                        lot=vehicle_obj.current_lot, 
                                        vehicle=vehicle_obj,
                                        enter_time=vehicle_obj.lot_entry_time,
                                        exit_time=actual_exit_time,
                                        duration_seconds=int(duration), 
                                        shift_name=shift_name,
                                        shift_date=shift_date, 
                                        status=status
                                    )
                                
                                last_visited = vehicle_obj.current_lot
                                drift_start = None
                                entry_time = current_time if calculated_lot else None
                            else:
                                calculated_lot = vehicle_obj.current_lot
                else:
                    if calculated_lot:
                        entry_time = current_time
                        drift_start = None
                        
                # 2. Update Vehicle State
                vehicle_obj.last_lat = data['lat']
                vehicle_obj.last_lon = data['lon']
                vehicle_obj.current_lot = calculated_lot
                vehicle_obj.lot_entry_time = entry_time
                vehicle_obj.last_visited_lot = last_visited
                vehicle_obj.drift_start_time = drift_start
                vehicle_obj.save()

            # 3. Log raw breadcrumb
            VehicleLog.objects.create(
                vehicle_id=data['vehicle_id'], 
                latitude=data['lat'], 
                longitude=data['lon'], 
                lot_name=calculated_lot_name # Stores the string so GPS never crashes on missing FKs
            )
            VehicleLog.objects.filter(timestamp__lt=shift_start_time).delete()
            return JsonResponse({"status": "success"})
            
        except Exception as e:
            import traceback
            traceback.print_exc() # Prints exact error to your terminal for debugging
            return JsonResponse({"status": "error", "message": str(e)}, status=400)
    return JsonResponse({"status": "invalid_method"}, status=405)

# -------------------------------------------
def home(request):
    return HttpResponse("<h1>PatrolCenter is Online</h1><p>Go to /admin to manage vehicles.</p>")

@login_required(login_url='/accounts/login/')
def dashboard(request):
    vehicles = Vehicle.objects.all()
    return render(request, 'tracker/dashboard.html', {'vehicles': vehicles})
# -------------------------------------------
@login_required(login_url='/admin/login/')
def api_vehicles(request):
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
    return JsonResponse(data, safe=False)

def api_polygons(request):
    return JsonResponse({
        "polygons": lot_polygons.CAMPUS_LOTS,
        "thresholds": getattr(lot_polygons, 'COMPLETION_THRESHOLDS', {"default": 30}),
        "verification_time": getattr(lot_polygons, 'VERIFICATION_TIME', 15)
    })

# -------------------------------------------

def merge_intervals(intervals):
    if not intervals: return 0
    intervals.sort(key=lambda x: x[0])
    merged = [intervals[0]]
    for current in intervals[1:]:
        last = merged[-1]
        if current[0] <= last[1]:
            merged[-1] = (last[0], max(last[1], current[1]))
        else:
            merged.append(current)
    return sum((end - start).total_seconds() for start, end in merged)

def api_completed_patrols(request):
    shift_name, shift_date, _ = get_current_shift_info()
    now = timezone.now()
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
            daily_run_counts[lot_name] = daily_run_counts.get(lot_name, 0) + 1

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
        total_secs = int(merge_intervals(intervals))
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
    return JsonResponse({
        'current_shift': current_shift_data,
        'previous_shifts': previous_shifts_data,
        'food_stop_count': food_stop_count,
    })

# -------------------------------------------
def api_vehicle_summary(request):
    shift_name, shift_date, shift_start = get_current_shift_info()
    now = timezone.now()
    elapsed_shift_seconds = max((now.replace(tzinfo=None) - shift_start.replace(tzinfo=None)).total_seconds(), 1)
    
    ledgers = list(PatrolEntry.objects.filter(
        shift_date=shift_date, shift_name=shift_name,
    ).select_related('lot'))
    exclusions = load_exclusions(((entry.lot_id, entry.enter_time) for entry in ledgers), now)

    summary = {}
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

    results = []
    for vid, data in summary.items():
        patrol_secs = min(data["total_seconds"], elapsed_shift_seconds)
        patrol_pct = (patrol_secs / elapsed_shift_seconds) * 100
        transit_pct = 100 - patrol_pct

        mins, secs = divmod(int(patrol_secs), 60)
        results.append({
            "vehicle_id": vid,
            "time_str": f"{mins:02d}:{secs:02d}",
            "completed_lots": data["completed_lots"],
            "patrol_pct": patrol_pct,
            "transit_pct": transit_pct
        })

    results.sort(key=lambda x: x["patrol_pct"], reverse=True)
    return JsonResponse(results, safe=False)

# -------------------------------------------
# HARDWARE INGESTION ENDPOINT (RASPBERRY PI)
# -------------------------------------------

@csrf_exempt
def ingest_gps(request):
    """Receives JSON data from the Raspberry Pi, runs geofencing/timers, and saves it."""
    if request.method == 'POST':
        try:
            data = json.loads(request.body)
            
            vehicle_id = data.get('vehicle_id')
            # Supports both 'latitude'/'longitude' (Pi) and 'lat'/'lon' (Simulator)
            lat = float(data.get('latitude') if 'latitude' in data else data.get('lat'))
            lng = float(data.get('longitude') if 'longitude' in data else data.get('lon'))
            
            # 1. Translate string from geofence into the actual Lot database object
            calculated_lot_name = get_lot(lat, lng)
            calculated_lot = Lot.objects.filter(name=calculated_lot_name).first() if calculated_lot_name else None
            
            thresholds = getattr(lot_polygons, 'COMPLETION_THRESHOLDS', {"default": 30})
            verification_time = getattr(lot_polygons, 'VERIFICATION_TIME', 15)
            shift_name, shift_date, shift_start_time = get_current_shift_info()
            current_time = timezone.now()
            
            # 2. Get or create the vehicle
            vehicle_obj, created = Vehicle.objects.get_or_create(
                vehicle_id=vehicle_id,
                defaults={'last_lat': lat, 'last_lon': lng}
            )
            
            entry_time = vehicle_obj.lot_entry_time
            last_visited = vehicle_obj.last_visited_lot
            drift_start = vehicle_obj.drift_start_time
            
            # --- DRIFT PROTECTION & TIMER LOGIC ---
            if vehicle_obj.current_lot:
                if calculated_lot == vehicle_obj.current_lot:
                    drift_start = None
                    if not entry_time:
                        entry_time = current_time
                else:
                    if not drift_start:
                        drift_start = current_time
                        calculated_lot = vehicle_obj.current_lot 
                    else:
                        drift_duration = (current_time - drift_start).total_seconds()
                        if drift_duration >= 15:
                            actual_exit_time = drift_start
                            duration = (actual_exit_time - (vehicle_obj.lot_entry_time or actual_exit_time)).total_seconds()
                            
                            lot_name_key = vehicle_obj.current_lot.name if vehicle_obj.current_lot else "default"
                            req_time = thresholds.get(lot_name_key, thresholds.get("default", 30))
                            
                            if duration >= req_time or duration >= verification_time:
                                status = 'completed' if duration >= req_time else 'partial'
                                PatrolEntry.objects.create(
                                    lot=vehicle_obj.current_lot, 
                                    vehicle=vehicle_obj,
                                    enter_time=vehicle_obj.lot_entry_time or actual_exit_time,
                                    exit_time=actual_exit_time,
                                    duration_seconds=int(duration), 
                                    shift_name=shift_name,
                                    shift_date=shift_date, 
                                    status=status
                                )
                            
                            last_visited = vehicle_obj.current_lot
                            drift_start = None
                            entry_time = current_time if calculated_lot else None
                        else:
                            calculated_lot = vehicle_obj.current_lot
            else:
                if calculated_lot:
                    entry_time = current_time
                    drift_start = None
                    
            # 3. Update Vehicle State
            vehicle_obj.last_lat = lat
            vehicle_obj.last_lon = lng
            vehicle_obj.current_lot = calculated_lot
            vehicle_obj.lot_entry_time = entry_time
            vehicle_obj.last_visited_lot = last_visited
            vehicle_obj.drift_start_time = drift_start
            vehicle_obj.save()

            # 4. Log raw breadcrumb
            VehicleLog.objects.create(
                vehicle=vehicle_obj, 
                latitude=lat, 
                longitude=lng, 
                lot_name=calculated_lot_name
            )
            VehicleLog.objects.filter(timestamp__lt=shift_start_time).delete()
            
            return JsonResponse({'status': 'success', 'message': 'Location logged'}, status=200)
            
        except Exception as e:
            import traceback
            traceback.print_exc()
            return JsonResponse({'status': 'error', 'message': str(e)}, status=400)
            
    return JsonResponse({'status': 'error', 'message': 'Only POST requests allowed'}, status=405)
