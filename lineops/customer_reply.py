"""お客様専用の「ご予約についてのご連絡」ページ（返事・メッセージ・キャンセルのお願い）。

- メールに付けるリンク https://…/r/#t=<鍵>。鍵は SECRET_KEY で署名した「その予約の連絡先の番号」。
  「#」より後ろなので、サーバーの記録やリファラーに残らない。
- 使えるのは、連絡先が残っていて（予約日の翌日に削除）、予約が「確認待ち」か「確定」の間だけ。
- 送られた内容は、必ず店主の管理専用LINE に届く。キャンセルも店主が確認してから確定する。
- スパム対策: Turnstile・隠し欄・回数制限・1予約あたりの送信回数の上限。
"""
from __future__ import annotations

import json
import logging

from django.conf import settings
from django.core import signing
from django.http import JsonResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from .models import ReservationContact

logger = logging.getLogger(__name__)

SALT = "lineops.customer-reply"
MAX_MESSAGES = 20
MAX_TEXT = 1000
WEEKDAYS = "月火水木金土日"
GONE = "このページは使えなくなりました（ご予約日を過ぎたか、ご予約が終了しています）。ご連絡はホームページのお問い合わせフォームからお願いいたします。"


def reply_url(contact: ReservationContact) -> str:
    token = signing.dumps({"c": contact.pk, "r": contact.reservation_id}, salt=SALT, compress=True)
    return f"https://{getattr(settings, 'SITE_DOMAIN', 'sakapancafe.com')}/r/#t={token}"


def _contact_from(request) -> ReservationContact | None:
    token = request.headers.get("X-Reply-Token", "")
    if not token or len(token) > 500:
        return None
    try:
        data = signing.loads(token, salt=SALT)
    except signing.BadSignature:
        return None
    c = ReservationContact.objects.filter(pk=data.get("c"), reservation_id=data.get("r")).select_related("reservation").first()
    if c is None:
        return None
    r = c.reservation
    if r.status not in ("received", "confirmed") or r.date < timezone.localdate():
        return None
    return c


def _summary(c: ReservationContact) -> dict:
    r = c.reservation
    items = [f"{i.item_name_snapshot} × {i.quantity}" for i in r.items.all()]
    return {
        "name": c.name,
        "date": f"{r.date.year}年{r.date.month}月{r.date.day}日（{WEEKDAYS[r.date.weekday()]}）{r.time_slot:%H:%M}",
        "type": r.get_reservation_type_display(),
        "guests": r.guests if r.reservation_type == "seat" else None,
        "items": items,
        "code": r.booking_code,
        "status": "確定" if r.status == "confirmed" else "確認中",
        "question": c.question if c.held_at else "",
        "waiting": bool(c.customer_waiting_at),
    }


@never_cache
@require_GET
def page(request):
    from sakapansite.models import StoreSettings

    response = render(
        request,
        "lineops/customer_reply.html",
        {"store": StoreSettings.get_solo(), "turnstile_site_key": getattr(settings, "TURNSTILE_SITE_KEY", "")},
    )
    response["Referrer-Policy"] = "no-referrer"
    response["X-Robots-Tag"] = "noindex, nofollow"
    return response


@never_cache
@require_GET
def api_info(request):
    from sakapansite.security import check_rate_limit

    if not check_rate_limit(request, "reservation-reply-info", limit=60, window_seconds=600):
        return JsonResponse({"ok": False, "error": "しばらく時間をおいてからお試しください。"}, status=429)
    c = _contact_from(request)
    if c is None:
        return JsonResponse({"ok": False, "error": GONE}, status=404)
    return JsonResponse({"ok": True, **_summary(c)})


@csrf_exempt  # Cookie を使わない（メールのリンクの鍵で確認する）
@never_cache
@require_POST
def api_send(request):
    from sakapansite.sanitize import clean_text
    from sakapansite.security import check_rate_limit, get_client_ip, verify_honeypot, verify_turnstile

    if len(request.body) > 8000:
        return JsonResponse({"ok": False, "error": "送信内容が大きすぎます。"}, status=413)
    try:
        data = json.loads(request.body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({"ok": False, "error": "送信内容が正しくありません。"}, status=400)
    if not verify_honeypot(data):
        return JsonResponse({"ok": False, "error": "不正な送信が検出されました。"}, status=400)
    if not check_rate_limit(request, "reservation-reply", limit=8, window_seconds=600):
        return JsonResponse({"ok": False, "error": "短時間に何度も送信されました。しばらく時間をおいてからお試しください。"}, status=429)
    c = _contact_from(request)
    if c is None:
        return JsonResponse({"ok": False, "error": GONE}, status=404)
    if not verify_turnstile(str(data.get("cf_turnstile_response", "") or ""), get_client_ip(request)):
        return JsonResponse({"ok": False, "error": "送信ボタンの上の確認（ロボットではないことのチェック）が終わってから、もう一度送信してください。"}, status=400)
    cancel = bool(data.get("cancel"))
    message = clean_text(data.get("message"), MAX_TEXT)
    if not message and not cancel:
        return JsonResponse({"ok": False, "error": "お店へのメッセージを入力してください。"}, status=400)
    if c.message_count >= MAX_MESSAGES:
        return JsonResponse({"ok": False, "error": "このページからの送信回数の上限に達しました。お手数ですが、お電話またはお問い合わせフォームからご連絡ください。"}, status=429)

    ReservationContact.objects.filter(pk=c.pk).update(
        customer_message=message,
        customer_request="cancel" if cancel else "message",
        customer_waiting_at=timezone.now(),
        held_at=None,
        stale_alerted_at=None,
        message_count=c.message_count + 1,
    )
    c.refresh_from_db()
    _tell_owner(c)
    done = "キャンセルのお願いをお店に送りました。お店が確認してから、メールでご連絡します（まだキャンセルは確定していません）。" if cancel else "お店にメッセージを送りました。お店からの返事は、メールでお送りします。"
    return JsonResponse({"ok": True, "message": done})


def _tell_owner(c: ReservationContact) -> None:
    """店主の LINE へ。届かなければ開発者の Discord へ（いつもの通知と同じ）。"""
    from sakapansite.models import StoreSettings
    from sakapansite.notifications import notify_staff

    from .flow import customer_messages
    from .notify import is_test_name, push, tell_discord_sent

    r = c.reservation
    what = "キャンセルのお願い" if c.customer_request == "cancel" else "メッセージ"
    if push(customer_messages(c), test_only=is_test_name(c.name)):
        tell_discord_sent(
            f"{r.date.month}/{r.date.day} {r.time_slot:%H:%M}〜の予約のお客様から{what}が届きました",
            [f"予約番号: {r.booking_code}", "※ お名前・内容は載せていません"],
            test_only=is_test_name(c.name),
            event="reservation",
        )
        return
    body = f"予約番号: {r.booking_code}\n日時: {r.date:%Y-%m-%d} {r.time_slot:%H:%M}\n\nお客様の{what}:\n{c.customer_message or '（なし）'}"
    notify_staff(f"【{StoreSettings.get_solo().store_name}】予約のお客様から{what}が届きました", body, event="reservation")
