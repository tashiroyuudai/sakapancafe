import json
import re
from datetime import timedelta
from django.conf import settings
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.http import require_POST
from django.views.generic import DetailView, ListView, TemplateView

from calendarapp.models import Calendar
from calendarapp.services import get_closed_dates_in_range, get_day_availability
from .models import Category, ContactMessage, Menu, StoreSettings
from .notifications import dispatch_notification
from .security import check_rate_limit, get_client_ip, verify_honeypot, verify_turnstile

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
PHONE_RE = re.compile(r"^[0-9+\-()\s]{0,30}$")


def _find_first_open_date(store_settings: StoreSettings):
    today = timezone.localdate()
    max_days = int(store_settings.max_advance_days or 30)
    for offset in range(max_days + 1):
        candidate = today + timedelta(days=offset)
        day_info = get_day_availability(candidate, store_settings)
        if day_info["is_open"] and any(
            s["seat_available"] or s["pickup_available"] for s in day_info["slots"]
        ):
            return candidate
    return today


class IndexView(TemplateView):
    template_name = "index.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        store = StoreSettings.get_solo()
        today = timezone.localdate()
        max_date = today + timedelta(days=int(store.max_advance_days or 30))

        all_menus = list(
            Menu.objects.filter(is_available=True).select_related("category").order_by("sort_order", "id")
        )
        main_menus = [m for m in all_menus if not m.is_set_option]
        set_menus = [m for m in all_menus if m.is_set_option]
        pickup_menus = [m for m in main_menus if m.is_pickup_eligible]

        used_cat_ids = {m.category_id for m in main_menus}
        categories = Category.objects.filter(id__in=used_cat_ids).order_by("sort_order", "id")

        upcoming_closures = Calendar.objects.filter(
            date__gte=today,
            is_temporary=True,
        ).order_by("date")[:6]

        closed_dates = get_closed_dates_in_range(store, today, max_date)
        default_date = _find_first_open_date(store)

        context.update(
            {
                "store": store,
                "categories": categories,
                "main_menus": main_menus,
                "set_menus": set_menus,
                "pickup_menus": pickup_menus,
                "upcoming_closures": upcoming_closures,
                "today_iso": today.isoformat(),
                "default_date_iso": default_date.isoformat(),
                "max_date_iso": max_date.isoformat(),
                "closed_dates_json": json.dumps(closed_dates, ensure_ascii=False),
                "pickup_menus_json": json.dumps(
                    [
                        {
                            "id": m.id,
                            "title": m.title,
                            "category": m.category.category,
                            "display_price": m.display_price,
                            "price": m.price,
                            "is_sold_out": m.is_sold_out,
                            "daily_pickup_limit": m.daily_pickup_limit,
                        }
                        for m in pickup_menus
                    ],
                    ensure_ascii=False,
                ),
                "turnstile_site_key": getattr(settings, "TURNSTILE_SITE_KEY", ""),
            }
        )
        return context


class MenuView(ListView):
    template_name = "menu.html"
    model = Menu
    context_object_name = "menu_items"

    def get_queryset(self):
        return Menu.objects.filter(is_available=True).select_related("category").order_by("sort_order", "id")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        store = StoreSettings.get_solo()
        menus = list(context["menu_items"])
        categories = Category.objects.order_by("sort_order", "id")
        grouped = []
        for cat in categories:
            cat_menus = [m for m in menus if m.category_id == cat.id]
            if cat_menus:
                grouped.append({"category": cat, "menus": cat_menus})
        context["store"] = store
        context["grouped_menus"] = grouped
        return context


class DetaView(DetailView):
    template_name = "post.html"
    model = Menu

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["store"] = StoreSettings.get_solo()
        return context


@require_POST
def contact_submit_api(request):
    try:
        data = json.loads(request.body.decode("utf-8")) if request.content_type == "application/json" else request.POST.dict()
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({"ok": False, "errors": {"_form": "リクエスト形式が正しくありません。"}}, status=400)

    if not verify_honeypot(data):
        return JsonResponse({"ok": False, "errors": {"_form": "不正な送信が検出されました。"}}, status=400)

    if not check_rate_limit(request, "contact", limit=8, window_seconds=600):
        return JsonResponse(
            {"ok": False, "errors": {"_form": "連続送信の上限に達しました。しばらく時間を置いてお試しください。"}},
            status=429,
        )

    if not verify_turnstile(str(data.get("cf_turnstile_response", "") or ""), get_client_ip(request)):
        return JsonResponse(
            {"ok": False, "errors": {"_form": "認証チェックに失敗しました。ページを再読み込みしてお試しください。"}},
            status=400,
        )

    name = str(data.get("name", "")).strip()
    email = str(data.get("email", "")).strip()
    phone = str(data.get("phone", "")).strip()
    message = str(data.get("message", "")).strip()

    errors = {}
    if not name:
        errors["name"] = "お名前を入力してください。"
    elif len(name) > 80:
        errors["name"] = "お名前は80文字以内で入力してください。"

    if not email:
        errors["email"] = "メールアドレスを入力してください。"
    elif not EMAIL_RE.match(email):
        errors["email"] = "有効なメールアドレスを入力してください。"

    if phone and not PHONE_RE.match(phone):
        errors["phone"] = "電話番号の形式が正しくありません。"

    if not message:
        errors["message"] = "お問い合わせ内容を入力してください。"
    elif len(message) > 2000:
        errors["message"] = "お問い合わせ内容は2000文字以内で入力してください。"

    if errors:
        return JsonResponse({"ok": False, "errors": errors}, status=400)

    store = StoreSettings.get_solo()
    contact = ContactMessage.objects.create(
        name=name,
        email=email,
        phone=phone,
        message=message,
    )

    body_text = (
        f"お名前: {name}\n"
        f"メールアドレス: {email}\n"
        f"電話番号: {phone or '未入力'}\n"
        f"受信日時: {timezone.localtime(contact.created_at):%Y-%m-%d %H:%M}\n\n"
        f"お問い合わせ内容:\n{message}"
    )
    customer_body = (
        f"{name} 様\n\n"
        f"{store.store_name} へお問い合わせいただきありがとうございます。\n"
        f"以下の内容でお問い合わせを受け付けました。店舗確認のうえ順次ご返信いたします。\n\n"
        f"{body_text}\n"
    )

    notif_status, notif_notice = dispatch_notification(
        store,
        subject=f"【{store.store_name}】新しいお問い合わせ（{name}様）",
        body=body_text,
        payload={
            "event": "contact",
            "id": contact.id,
            "name": name,
            "email": email,
            "phone": phone,
            "message": message,
        },
        customer_email=email,
        customer_subject=f"【{store.store_name}】お問い合わせ受付のお知らせ",
        customer_body=customer_body,
    )
    contact.notification_status = notif_status
    contact.save(update_fields=["notification_status"])

    return JsonResponse(
        {
            "ok": True,
            "contact_id": contact.id,
            "notification_status": notif_status,
            "notice": notif_notice,
        },
        status=201,
    )
