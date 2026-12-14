"""Authenticated JSON endpoints for shared layoff records."""

from datetime import date, datetime, time, timedelta
import json

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist, PermissionDenied, ValidationError
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import ensure_csrf_cookie

from tracker.models import Layoff, Lot

from . import services


def _error(code, message, status, **extra):
    return JsonResponse({'error': code, 'message': message, **extra}, status=status)


def _method_error(allowed):
    response = _error('method_not_allowed', 'This method is not supported.', 405)
    response['Allow'] = ', '.join(allowed)
    return response


def _serialize(record, now):
    if record.cancelled_at is not None:
        state = 'cancelled'
    elif now < record.starts_at:
        state = 'scheduled'
    elif now >= record.ends_at:
        state = 'ended'
    else:
        state = 'active'

    return {
        'id': record.pk,
        'lot_id': record.lot_id,
        'lot_name': record.lot.name,
        'starts_at': record.starts_at.isoformat(),
        'ends_at': record.ends_at.isoformat(),
        'effective_ends_at': services.effective_end(record).isoformat(),
        'all_day': record.all_day,
        'created_at': record.created_at.isoformat(),
        'cancelled_at': record.cancelled_at.isoformat() if record.cancelled_at else None,
        'replaces_id': record.replaces_id,
        'version': record.version,
        'state': state,
    }


def _read(request):
    now = timezone.now()
    raw_date = request.GET.get('date', now.date().isoformat())
    try:
        day = date.fromisoformat(raw_date)
        if raw_date != day.isoformat():
            raise ValueError
        start = datetime.combine(day, time.min)
        end = start + timedelta(days=1)
    except (ValueError, OverflowError):
        return _error('validation_error', 'Use a date in YYYY-MM-DD format.', 400)

    records = Layoff.objects.filter(
        starts_at__gte=start, starts_at__lt=end,
    ).select_related('lot')
    lots = [
        {'id': lot.pk, 'name': lot.name}
        for lot in Lot.objects.order_by('name') if services.lot_is_eligible(lot)
    ]
    return JsonResponse({
        'business_date': day.isoformat(),
        'today': now.date().isoformat(),
        'server_now': now.isoformat(),
        'time_zone': settings.TIME_ZONE,
        'can_manage_layoffs': services.can_manage_layoffs(request.user),
        'lots': lots,
        'layoffs': [_serialize(record, now) for record in records],
    })


def _write(request, operation, *, success_status=200, **kwargs):
    if not services.can_manage_layoffs(request.user):
        return _error('permission_denied', services.PERMISSION_MESSAGE, 403)
    if request.content_type != 'application/json':
        return _error('unsupported_media_type', 'Send application/json.', 415)
    try:
        payload = json.loads(request.body)
    except (ValueError, UnicodeDecodeError, RecursionError):
        return _error('invalid_json', 'Send a valid JSON object.', 400)

    try:
        record = operation(actor=request.user, payload=payload, **kwargs)
    except PermissionDenied:
        return _error('permission_denied', services.PERMISSION_MESSAGE, 403)
    except ValidationError as exc:
        fields = exc.message_dict if hasattr(exc, 'message_dict') else {'__all__': exc.messages}
        return _error('validation_error', 'Check the layoff details.', 400, fields=fields)
    except services.LayoffConflict as exc:
        return _error('conflict', str(exc), 409)
    except ObjectDoesNotExist:
        return _error('not_found', 'The requested lot or layoff was not found.', 404)

    return JsonResponse({'layoff': _serialize(record, timezone.now())}, status=success_status)


@never_cache
@ensure_csrf_cookie
def collection(request):
    if not request.user.is_authenticated:
        return _error('authentication_required', 'Sign in to view layoffs.', 401)
    if request.method == 'GET':
        return _read(request)
    if request.method == 'POST':
        return _write(request, services.create_layoff, success_status=201)
    return _method_error(['GET', 'POST'])


def _change(request, operation, layoff_id):
    if not request.user.is_authenticated:
        return _error('authentication_required', 'Sign in to manage layoffs.', 401)
    if request.method != 'POST':
        return _method_error(['POST'])
    return _write(request, operation, layoff_id=layoff_id)


@never_cache
def cancel(request, layoff_id):
    return _change(request, services.cancel_layoff, layoff_id)


@never_cache
def replace(request, layoff_id):
    return _change(request, services.replace_layoff, layoff_id)
