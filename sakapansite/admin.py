from django.contrib import admin
from .models import Category, ContactMessage, Menu, StoreSettings

admin.site.site_header = "さかぱん cafe 管理画面"
admin.site.site_title = "さかぱん cafe 管理"
admin.site.index_title = "店舗情報・メニュー・予約・お問い合わせ管理"


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    list_display = ("category", "sort_order")
    list_editable = ("sort_order",)
    ordering = ("sort_order", "id")


@admin.register(Menu)
class MenuAdmin(admin.ModelAdmin):
    list_display = (
        "title",
        "category",
        "price",
        "price_text",
        "is_price_confirmed",
        "is_available",
        "is_sold_out",
        "is_pickup_eligible",
        "daily_pickup_limit",
        "sort_order",
    )
    list_filter = ("category", "is_available", "is_sold_out", "is_pickup_eligible", "is_set_option", "is_price_confirmed")
    list_editable = (
        "price",
        "is_price_confirmed",
        "is_available",
        "is_sold_out",
        "is_pickup_eligible",
        "daily_pickup_limit",
        "sort_order",
    )
    search_fields = ("title", "body")
    ordering = ("sort_order", "id")


@admin.register(StoreSettings)
class StoreSettingsAdmin(admin.ModelAdmin):
    fieldsets = (
        (
            "基本情報・コピー",
            {
                "fields": (
                    "store_name",
                    "tagline",
                    "hero_description",
                    "story_title",
                    "story_body",
                    "open_date_note",
                    "price_notice",
                )
            },
        ),
        (
            "店舗アクセス・設備",
            {
                "fields": (
                    "postal_code",
                    "address",
                    "landmark",
                    "access_note",
                    "phone",
                    "parking_info",
                    "payment_info",
                    "smoking_info",
                    "takeout_info",
                    "google_maps_embed_url",
                    "google_maps_link",
                )
            },
        ),
        (
            "営業時間・休業日・営業日テキスト",
            {
                "fields": (
                    ("open_time", "close_time"),
                    "closed_days_text",
                    "regular_closed_weekdays",
                    "temporary_closure_notice",
                    "business_days_notice",
                )
            },
        ),
        (
            "席数・予約受付ルール",
            {
                "fields": (
                    ("seat_total", "seat_table_count", "seat_counter_count"),
                    ("slot_interval_minutes", "last_reservation_time"),
                    ("slot_max_seats", "slot_max_groups"),
                    ("seat_stay_minutes",),
                    ("reservation_cutoff_hours", "max_advance_days"),
                    ("seat_reservation_enabled", "pickup_reservation_enabled"),
                    ("seat_email_required", "pickup_email_required"),
                    "require_store_confirmation",
                    "cancel_guide",
                    "privacy_policy_text",
                )
            },
        ),
        (
            "通知設定（予約・お問い合わせ）",
            {
                "fields": (
                    "notification_channel",
                    "notification_email",
                    "notification_webhook_url",
                    "line_channel_access_token",
                    "line_target_id",
                    "send_customer_auto_reply",
                )
            },
        ),
        (
            "SNS・口コミリンク",
            {
                "fields": (
                    "instagram_url",
                    "x_url",
                    "facebook_url",
                    "note_url",
                    "tabelog_url",
                    "tabelog_reviews_url",
                    "google_review_summary",
                )
            },
        ),
    )

    def has_add_permission(self, request):
        if StoreSettings.objects.exists():
            return False
        return super().has_add_permission(request)


@admin.register(ContactMessage)
class ContactMessageAdmin(admin.ModelAdmin):
    list_display = ("created_at", "name", "email", "phone", "status", "notification_status")
    list_filter = ("status", "notification_status", "created_at")
    list_editable = ("status",)
    search_fields = ("name", "email", "phone", "message")
    readonly_fields = ("created_at", "notification_status")
