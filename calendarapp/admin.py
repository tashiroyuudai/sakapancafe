from django.contrib import admin
from .google_calendar import safe_sync_reservation
from .models import Calendar, PickupItem, Reservation, SpecialHours


@admin.register(Calendar)
class CalendarAdmin(admin.ModelAdmin):
    list_display = ("date", "reason", "is_temporary", "source")
    list_filter = ("source", "is_temporary", "date")
    list_editable = ("reason", "is_temporary")
    ordering = ("date",)


@admin.register(SpecialHours)
class SpecialHoursAdmin(admin.ModelAdmin):
    list_display = ("date", "open_time", "close_time", "memo", "source")
    list_filter = ("source",)
    ordering = ("date",)


class PickupItemInline(admin.TabularInline):
    model = PickupItem
    extra = 0
    readonly_fields = ("item_name_snapshot", "unit_price_snapshot")


@admin.register(Reservation)
class ReservationAdmin(admin.ModelAdmin):
    list_display = (
        "booking_code",
        "reservation_type",
        "date",
        "time_slot",
        "guests",
        "status",
        "notification_status",
        "created_at",
    )
    list_filter = ("reservation_type", "status", "date", "notification_status")
    list_editable = ("status",)
    search_fields = ("booking_code",)
    readonly_fields = ("booking_code", "created_at", "notification_status", "google_event_id")
    inlines = [PickupItemInline]
    ordering = ("-date", "time_slot", "-created_at")

    # 商品（インライン）の保存後に Google カレンダーへ反映する。一覧画面でのステータス変更も通る。
    def save_related(self, request, form, formsets, change):
        super().save_related(request, form, formsets, change)
        safe_sync_reservation(form.instance)

    def delete_model(self, request, obj):
        obj.status = "cancelled"
        safe_sync_reservation(obj)
        super().delete_model(request, obj)

    def delete_queryset(self, request, queryset):
        for obj in queryset:
            obj.status = "cancelled"
            safe_sync_reservation(obj)
        super().delete_queryset(request, queryset)
