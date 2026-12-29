from django.contrib import admin, messages
from django.http import HttpResponseNotAllowed, HttpResponseRedirect
from django.urls import path, reverse
from django.utils import timezone
from .google_calendar import safe_sync_reservation
from .models import Calendar, PickupItem, Reservation, ScheduleNews, SpecialHours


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
    list_display = ("date", "weekday", "reason", "is_temporary", "source")
    list_filter = (PeriodFilter, "is_temporary", "source")
    list_editable = ("reason", "is_temporary")
    fields = ("date", "reason", "is_temporary")
    ordering = ("date",)
    change_list_template = "admin/calendarapp/calendar/change_list.html"

    def get_urls(self):
        urls = [
            path("sync-store-calendar/", self.admin_site.admin_view(self.sync_view), name="calendarapp_sync_store_calendar"),
            path("send-schedule-image/", self.admin_site.admin_view(self.send_image_view), name="calendarapp_send_schedule_image"),
        ]
        return urls + super().get_urls()

    def _back(self):
        return HttpResponseRedirect(reverse("admin:calendarapp_calendar_changelist"))

    def sync_view(self, request):
        from .store_calendar import is_enabled, sync_store_calendar

        if request.method != "POST":
            return HttpResponseNotAllowed(["POST"])
        if not is_enabled():
            messages.error(request, "Googleカレンダー「さかぱん営業日」の連携が設定されていません。")
            return self._back()
        try:
            plan, _ = sync_store_calendar()
        except Exception as exc:
            messages.error(request, f"取り込みに失敗しました（{type(exc).__name__}）。カレンダーの共有設定をご確認ください。")
            return self._back()
        messages.success(
            request,
            f"取り込みました：お休み {len(plan.closed)}日・営業時間の変更 {len(plan.hours)}日・お知らせ {len(plan.news)}件",
        )
        return self._back()

    def send_image_view(self, request):
        from sakapansite.schedule_image import next_month, send_month_image
        from .store_calendar import is_enabled, sync_store_calendar

        if request.method != "POST":
            return HttpResponseNotAllowed(["POST"])
        today = timezone.localdate()
        year, month = (today.year, today.month) if request.POST.get("which") == "this" else next_month(today)
        try:
            if is_enabled():
                sync_store_calendar()
            sent = send_month_image(year, month)
        except Exception as exc:
            messages.error(request, f"送信に失敗しました（{type(exc).__name__}）。")
            return self._back()
        if sent:
            messages.success(request, f"{year}年{month}月の営業日カレンダー画像をDiscordに送りました。")
        else:
            messages.error(request, "Discordの通知先が設定されていません。")
        return self._back()

    @admin.display(description="曜日")
    def weekday(self, obj):
        return "月火水木金土日"[obj.date.weekday()]


@admin.register(ScheduleNews)
class ScheduleNewsAdmin(admin.ModelAdmin):
    list_display = ("date", "end_date", "title", "source")
    list_filter = (PeriodFilter, "source")
    fields = ("date", "end_date", "title")
    ordering = ("date",)


@admin.register(SpecialHours)
class SpecialHoursAdmin(admin.ModelAdmin):
    list_display = ("date", "weekday", "open_time", "close_time", "memo", "source")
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
        "source",
        "notification_status",
        "created_at",
    )
    list_filter = ("reservation_type", "status", "source", "date", "notification_status")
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
