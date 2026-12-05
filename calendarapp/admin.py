from django.contrib import admin
from django.utils import timezone
from .google_calendar import safe_sync_reservation
from .models import Calendar, PickupItem, Reservation, SpecialHours


class PeriodFilter(admin.SimpleListFilter):
    """一覧は最初「今日以降」だけを表示する（過去の日付で埋もれないように）。"""

    title = "期間"
    parameter_name = "period"

    def lookups(self, request, model_admin):
        return [("upcoming", "今日以降"), ("past", "過去"), ("all", "すべて")]

    def choices(self, changelist):
        current = self.value() or "upcoming"
        for value, label in self.lookup_choices:
            yield {
                "selected": current == value,
                "query_string": changelist.get_query_string({self.parameter_name: value}),
                "display": label,
            }

    def queryset(self, request, queryset):
        today = timezone.localdate()
        value = self.value() or "upcoming"
        if value == "upcoming":
            return queryset.filter(date__gte=today)
        if value == "past":
            return queryset.filter(date__lt=today).order_by("-date")
        return queryset


@admin.register(Calendar)
class CalendarAdmin(admin.ModelAdmin):
    list_display = ("date", "weekday", "reason", "is_temporary")
    list_filter = (PeriodFilter, "is_temporary")
    list_editable = ("reason", "is_temporary")
    fields = ("date", "reason", "is_temporary")
    ordering = ("date",)

    @admin.display(description="曜日")
    def weekday(self, obj):
        return "月火水木金土日"[obj.date.weekday()]


@admin.register(SpecialHours)
class SpecialHoursAdmin(admin.ModelAdmin):
    list_display = ("date", "weekday", "open_time", "close_time", "memo")
    list_filter = (PeriodFilter,)
    fields = ("date", "open_time", "close_time", "memo")
    ordering = ("date",)

    @admin.display(description="曜日")
    def weekday(self, obj):
        return "月火水木金土日"[obj.date.weekday()]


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
