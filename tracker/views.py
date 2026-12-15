import json

from django.shortcuts import render
from django.http import JsonResponse, HttpResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.utils import timezone

from .models import Lot, Vehicle, VehicleLog, PatrolEntry
from .patrol_reports import build_lot_report, build_vehicle_locations, build_vehicle_summary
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
    return JsonResponse(build_vehicle_locations(), safe=False)


def api_polygons(request):
    return JsonResponse({
        "polygons": lot_polygons.CAMPUS_LOTS,
        "thresholds": getattr(lot_polygons, 'COMPLETION_THRESHOLDS', {"default": 30}),
        "verification_time": getattr(lot_polygons, 'VERIFICATION_TIME', 15)
    })

# -------------------------------------------

def api_completed_patrols(request):
    shift_name, shift_date, _ = get_current_shift_info()
    report = build_lot_report(shift_name=shift_name, shift_date=shift_date, now=timezone.now())
    return JsonResponse(report)


@never_cache
def api_vehicle_summary(request):
    shift_name, shift_date, shift_start = get_current_shift_info()
    report = build_vehicle_summary(
        shift_name=shift_name, shift_date=shift_date, shift_start=shift_start, now=timezone.now(),
        include_details=request.user.is_authenticated,
    )
    return JsonResponse(report, safe=False)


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
