import json
from datetime import date, timedelta
from django.http import JsonResponse
from django.shortcuts import redirect
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from sakapansite.models import StoreSettings
from .services import (
    get_closed_dates_in_range,
    get_day_availability,
    validate_and_create_reservation,
)


def calendar_view(request, year=None, month=None):
    return redirect("/#reservation")


@require_GET
def availability_api(request):
    store = StoreSettings.get_solo()
    today = timezone.localdate()
    date_str = request.GET.get("date", "").strip()

    if date_str:
        try:
            target_date = date.fromisoformat(date_str)
        except ValueError:
            return JsonResponse({"ok": False, "error": "日付の形式が正しくありません。"}, status=400)
    else:
        target_date = today

    max_date = today + timedelta(days=int(store.max_advance_days or 30))
    day_info = get_day_availability(target_date, store)
    closed_dates = get_closed_dates_in_range(store, today, max_date)

    return JsonResponse(
        {
            "ok": True,
            **day_info,
            "closed_dates": closed_dates,
            "require_store_confirmation": store.require_store_confirmation,
        }
    )


@require_POST
def reservation_submit_api(request):
    try:
        data = json.loads(request.body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return JsonResponse(
            {"ok": False, "errors": {"_form": "リクエスト形式が正しくありません。"}},
            status=400,
        )

    store = StoreSettings.get_solo()
    reservation, errors, notif_notice = validate_and_create_reservation(data, store, request)
    if errors or reservation is None:
        return JsonResponse({"ok": False, "errors": errors}, status=400)

    items = [
        {
            "title": item.item_name_snapshot,
            "quantity": item.quantity,
            "unit_price": item.unit_price_snapshot,
        }
        for item in reservation.items.all()
    ]

    return JsonResponse(
        {
            "ok": True,
            "booking_code": reservation.booking_code,
            "reservation_type": reservation.reservation_type,
            "reservation_type_label": reservation.get_reservation_type_display(),
            "date": reservation.date.isoformat(),
            "time_slot": reservation.time_slot.strftime("%H:%M"),
            "guests": reservation.guests,
            "seating_preference_label": reservation.get_seating_preference_display(),
            "status": reservation.status,
            "status_label": reservation.get_status_display(),
            "require_store_confirmation": store.require_store_confirmation,
            "notification_status": reservation.notification_status,
            "notice": notif_notice,
            "items": items,
        },
        status=201,
    )
