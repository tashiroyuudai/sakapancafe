import re
from datetime import date, timedelta
from django.conf import settings
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.http import require_POST
from django.views.generic import DetailView, ListView, TemplateView

from django.db.models import Q

from calendarapp.models import Calendar, ScheduleNews, SpecialHours
from calendarapp.services import get_closed_dates_in_range, get_day_availability
from .models import Category, Menu, StoreSettings
from .notifications import notify_staff
from .press import PRESS_ITEMS
from .sanitize import clean_line, clean_text, discord_escape
from .security import check_rate_limit, get_client_ip, parse_json_body, verify_honeypot, verify_turnstile

WEEKDAYS_JA = "月火水木金土日"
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


def group_by_category(menus):
    """メニューをカテゴリーの表示順でまとめる（カテゴリー未設定のものは除く）。"""
    groups = []
    for cat in Category.objects.order_by("sort_order", "id"):
        cat_menus = [m for m in menus if m.category_id == cat.id]
        if cat_menus:
            groups.append({"category": cat, "menus": cat_menus})
    return groups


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
        non_set = [m for m in all_menus if not m.is_set_option]
        set_menus = [m for m in all_menus if m.is_set_option]
        pickup_menus = [m for m in non_set if m.is_pickup_eligible]

        # 「文字だけの一覧」カテゴリー（ドリンク・デザート）は写真カードと分けて表示する
        # （写真のあるものは、そのカテゴリーでもカードで出す）
        main_menus = [m for m in non_set if m.shows_as_card]
        used_cat_ids = {m.category_id for m in main_menus}
        categories = Category.objects.filter(id__in=used_cat_ids).order_by("sort_order", "id")
        list_groups = group_by_category([m for m in non_set if not m.shows_as_card])

        # お休み・営業時間変更のお知らせ（月ごとにまとめた文字列で渡す）
        # 表示するのは今日から来月末まで（過ぎた日と再来月以降は出さない）
        nm_year, nm_month = (today.year + 1, 1) if today.month == 12 else (today.year, today.month + 1)
        after_next = date(nm_year + 1, 1, 1) if nm_month == 12 else date(nm_year, nm_month + 1, 1)
        upcoming_closures = list(
            Calendar.objects.filter(date__gte=today, date__lt=after_next, is_temporary=True).order_by("date")[:40]
        )
        closure_months = []
        for c in upcoming_closures:
            label = f"{c.date.year}年{c.date.month}月"
            day = f"{c.date.day}（{WEEKDAYS_JA[c.date.weekday()]}）"
            if closure_months and closure_months[-1]["label"] == label:
                closure_months[-1]["day_list"].append(day)
            else:
                closure_months.append({"label": label, "day_list": [day]})
        for m in closure_months:
            m["days"] = "、".join(m.pop("day_list"))
        special_hours_lines = [
            f"{h.date.year}年{h.date.month}月{h.date.day}日（{WEEKDAYS_JA[h.date.weekday()]}）"
            f"{h.open_time:%H:%M}〜{h.close_time:%H:%M}営業"
            for h in SpecialHours.objects.filter(date__gte=today, date__lt=after_next).order_by("date")[:20]
        ]

        # お知らせ（イベント・新商品など）：終わってから14日までと、60日先まで
        news_lines = []
        recent = today - timedelta(days=14)
        for n in ScheduleNews.objects.filter(
            Q(end_date__gte=recent) | Q(end_date__isnull=True, date__gte=recent), date__lte=today + timedelta(days=60)
        ).order_by("date", "id")[:8]:
            when = f"{n.date.month}月{n.date.day}日（{WEEKDAYS_JA[n.date.weekday()]}）"
            if n.end_date and n.end_date != n.date:
                when += f"〜{n.end_date.month}月{n.end_date.day}日（{WEEKDAYS_JA[n.end_date.weekday()]}）"
            news_lines.append({"when": when, "title": n.title})

        closed_dates = get_closed_dates_in_range(store, today, max_date)
        default_date = _find_first_open_date(store)

        context.update(
            {
                "store": store,
                "categories": categories,
                "main_menus": main_menus,
                "list_groups": list_groups,
                "set_menus": set_menus,
                "pickup_menus": pickup_menus,
                "upcoming_closures": upcoming_closures,
                "closure_months": closure_months,
                "special_hours_lines": special_hours_lines,
                "news_lines": news_lines,
                "press_items": PRESS_ITEMS,
                "has_schedule_notice": bool(closure_months or special_hours_lines),
                "today_iso": today.isoformat(),
                "default_date_iso": default_date.isoformat(),
                "max_date_iso": max_date.isoformat(),
                # ページ内の <script> に直接埋め込まず、json_script で安全に渡す
                "reservation_config": {
                    "todayIso": today.isoformat(),
                    "defaultDateIso": default_date.isoformat(),
                    "maxDateIso": max_date.isoformat(),
                    "closedDates": closed_dates,
                    "pickupMenus": [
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
                    "seatEnabled": store.seat_reservation_enabled,
                    "pickupEnabled": store.pickup_reservation_enabled,
                    "seatEmailRequired": store.seat_email_required,
                    "pickupEmailRequired": store.pickup_email_required,
                },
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
        context["store"] = store
        context["grouped_menus"] = group_by_category([m for m in menus if m.shows_as_card])
        context["list_groups"] = group_by_category([m for m in menus if not m.shows_as_card])
        return context


class PrivacyView(TemplateView):
    template_name = "privacy.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["store"] = StoreSettings.get_solo()
        return context


class DetaView(DetailView):
    template_name = "post.html"
    model = Menu

    def get_queryset(self):
        # 非公開（提供停止中）のメニューは URL を直接入力しても表示しない
        return Menu.objects.filter(is_available=True).select_related("category")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["store"] = StoreSettings.get_solo()
        return context


@require_POST
def contact_submit_api(request):
    data = parse_json_body(request)
    if data is None:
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
            {"ok": False, "errors": {"_form": "送信ボタンの上にある確認（ロボットではないことのチェック）が終わってから、もう一度送信してください。"}},
            status=400,
        )

    name = clean_line(data.get("name"), 80)
    email = clean_line(data.get("email"), 254)
    phone = clean_line(data.get("phone"), 30)
    message = clean_text(data.get("message"), 2000)

    errors = {}
    if not name:
        errors["name"] = "お名前を入力してください。"
    elif len(name) > 80:
        errors["name"] = "お名前は80文字以内で入力してください。"

    if not email:
        errors["email"] = "メールアドレスを入力してください。"
    elif len(email) > 254 or not EMAIL_RE.match(email):
        errors["email"] = "有効なメールアドレスを入力してください。"

    if phone and (len(phone) > 30 or not PHONE_RE.match(phone)):
        errors["phone"] = "電話番号の形式が正しくありません。"

    if not message:
        errors["message"] = "お問い合わせ内容を入力してください。"
    elif len(message) > 2000:
        errors["message"] = "お問い合わせ内容は2000文字以内で入力してください。"

    if errors:
        return JsonResponse({"ok": False, "errors": errors}, status=400)

    # お問い合わせは暗号化して保存し（返信用）、返信・対応不要・30日経過で削除する
    store = StoreSettings.get_solo()
    esc = discord_escape
    lines = [
        f"お名前: {esc(name)} 様",
        f"メールアドレス: {esc(email)}",
        f"電話番号: {esc(phone) or '未入力'}",
        f"受信日時: {timezone.localtime():%Y-%m-%d %H:%M}",
        "",
        "お問い合わせ内容（お客様の入力）:",
    ]
    lines.extend(f"> {esc(line)}" for line in message.split("\n"))

    # まず管理専用LINE（店主）へ。届けられなかったときは Discord へ
    from lineops.flow import inquiry_buttons
    from lineops.models import Inquiry
    from lineops.notify import is_test_name, push, tell_discord_sent

    line_text = (
        "新しいお問い合わせが届きました。\n\n"
        f"お名前: {name} 様\nメール: {email}\n電話番号: {phone or '未入力'}\n"
        f"受信日時: {timezone.localtime():%Y-%m-%d %H:%M}\n\nお問い合わせ内容:\n{message}"
    )
    is_test = is_test_name(name)
    inquiry = Inquiry.objects.create(name=name, email=email, phone=phone, message=message, is_test=is_test)
    messages = [{"type": "text", "text": line_text[:5000]}, inquiry_buttons(inquiry.pk)]
    if push(messages, test_only=is_test):
        notif_status = "sent"
        tell_discord_sent(
            "お問い合わせが届きました",
            [f"受信日時: {timezone.localtime():%Y-%m-%d %H:%M}", "※ お名前・連絡先・内容は載せていません"],
            test_only=is_test,
            event="contact",
        )
    else:
        notif_status = notify_staff(f"【{store.store_name}】新しいお問い合わせ", "\n".join(lines), event="contact")
    if notif_status == "failed":
        inquiry.delete()
        return JsonResponse(
            {"ok": False, "errors": {"_form": "通信エラーのため送信できませんでした。時間をおいて再度お試しください。"}},
            status=503,
        )

    demo = notif_status == "disabled"
    return JsonResponse(
        {
            "ok": True,
            "notification_status": "demo" if demo else "sent",
            "notice": "現在は通知先が未設定のため、店舗への通知は行われていません（テスト環境）。" if demo else "",
        },
        status=201,
    )


# ---- 営業日カレンダー（お客様用 LINE のメニューなどから開く） ---------------------------------

def _calendar_months(today):
    from sakapansite.schedule_image import next_month

    return [(today.year, today.month), next_month(today)]


class CalendarView(TemplateView):
    """今月と来月の営業日カレンダー（休みを変えると自動で最新になる）。"""

    template_name = "calendar.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["store"] = StoreSettings.get_solo()
        context["months"] = [{"year": y, "month": m} for y, m in _calendar_months(timezone.localdate())]
        return context


def calendar_image(request, year: int, month: int):
    """営業日カレンダーの画像。内容が変わらない間は作り直さず、保存したものを返す。"""
    from pathlib import Path

    from django.http import FileResponse, Http404

    from sakapansite.schedule_image import build_month_image, month_fingerprint

    if (year, month) not in _calendar_months(timezone.localdate()):
        raise Http404
    folder = Path(settings.MEDIA_ROOT) / "calendar_cache"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{year}-{month:02d}-{month_fingerprint(year, month)[:16]}.jpg"
    if not path.exists():
        import io

        from PIL import Image

        for old in folder.glob(f"{year}-{month:02d}-*.jpg"):
            old.unlink(missing_ok=True)
        # スマホで軽く開けるよう、LINE に送る PNG ではなく JPEG にして保存する
        image = Image.open(io.BytesIO(build_month_image(year, month))).convert("RGB")
        tmp = path.with_suffix(".tmp")
        image.save(tmp, "JPEG", quality=82, optimize=True, progressive=True)
        tmp.replace(path)
    response = FileResponse(open(path, "rb"), content_type="image/jpeg")
    response["Cache-Control"] = "public, max-age=600"
    return response
