"""店主が LINE から開く「休み・営業時間の変更」画面。

入口: 管理専用LINE のメニュー「カレンダー」→ 1時間だけ有効なリンクを返す。
- リンクの鍵は URL の「#」より後ろに入れる（サーバー・ログ・リファラーに出ない）。
  画面の JavaScript が読み取り、API を呼ぶときにヘッダーで送る。
- 鍵は SECRET_KEY で署名した「LINE 利用者の番号」。登録が取り消された人の鍵は使えない。
- 変更は Google カレンダー「さかぱん営業日」に書き込み、すぐに取り込み（サイト・Googleマップへ反映）する。
- 変更のたびに開発者の Discord に知らせる（お客様情報は含まない）。

この画面で触れるのは「1日だけの、休み・営業時間変更の予定」だけ。
複数日にわたる予定・繰り返しの予定・管理画面で登録した日は、画面では変えられない（開発担当へ）。
"""
from __future__ import annotations

import json
import logging
from datetime import date, datetime, time, timedelta
from urllib.parse import quote

from django.conf import settings
from django.core import signing
from django.http import JsonResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from .models import LineUser

logger = logging.getLogger(__name__)

SALT = "lineops.owner-calendar"
TOKEN_AGE = 60 * 60
WRITE_SCOPES = ["https://www.googleapis.com/auth/calendar.events"]
WEEKDAYS = "月火水木金土日"
MONTHS_AHEAD = 4
MARK = "owner-line"
STEP_MIN = 30
EARLIEST, LATEST = time(7, 0), time(22, 0)


# ---- 入口のリンク -----------------------------------------------------------

def make_url(user: LineUser) -> str:
    token = signing.dumps({"u": user.pk}, salt=SALT, compress=True)
    return f"https://{getattr(settings, 'SITE_DOMAIN', 'sakapancafe.com')}/line/calendar/#t={token}"


def link_message(user: LineUser) -> dict:
    return {
        "type": "template",
        "altText": "休み・営業時間の変更の画面を開きます",
        "template": {
            "type": "buttons",
            "text": "休み・営業時間の変更の画面を開きます。\n（このボタンは1時間有効です）",
            "actions": [{"type": "uri", "label": "カレンダーを開く", "uri": make_url(user)}],
        },
    }


def _user_from(request) -> LineUser | None:
    token = request.headers.get("X-Owner-Token", "")
    if not token or len(token) > 500:
        return None
    try:
        data = signing.loads(token, salt=SALT, max_age=TOKEN_AGE)
    except signing.BadSignature:
        return None
    return LineUser.objects.filter(pk=data.get("u"), is_active=True).first()


def _deny(message="画面の有効期限が切れました。LINE のメニュー「カレンダー」から開き直してください。", status=401):
    return JsonResponse({"ok": False, "error": message}, status=status)


# ---- Google カレンダー --------------------------------------------------------

def _session():
    from google.auth.transport.requests import AuthorizedSession
    from google.oauth2 import service_account

    creds = service_account.Credentials.from_service_account_file(settings.GOOGLE_SERVICE_ACCOUNT_FILE, scopes=WRITE_SCOPES)
    return AuthorizedSession(creds)


def _events_url(event_id: str = "") -> str:
    url = f"https://www.googleapis.com/calendar/v3/calendars/{quote(settings.STORE_SCHEDULE_CALENDAR_ID, safe='')}/events"
    return f"{url}/{quote(event_id, safe='')}" if event_id else url


def _fetch(first: date, last: date) -> list[dict]:
    tz = timezone.get_current_timezone()
    params = {
        "timeMin": datetime.combine(first, time(0, 0), tzinfo=tz).isoformat(),
        "timeMax": datetime.combine(last + timedelta(days=1), time(0, 0), tzinfo=tz).isoformat(),
        "singleEvents": "true",
        "maxResults": "2500",
        "fields": "items(id,status,summary,start,end,recurringEventId)",
    }
    res = _session().get(_events_url(), params=params, timeout=15)
    res.raise_for_status()
    return [e for e in res.json().get("items", []) if e.get("status") != "cancelled"]


# ---- テスト予約（お名前が「テスト」で始まる）は店主には見せない --------------------

def _is_dev(user) -> bool:
    return user is not None and user.role == LineUser.ROLE_DEVELOPER


def _hide_tests(user) -> bool:
    return user is None or user.role != LineUser.ROLE_DEVELOPER


def _test_ids(first: date, last: date) -> set[int]:
    """その期間の、テスト予約の番号。名前は暗号化しているので、取り出してから調べる。"""
    from .models import ReservationContact
    from .notify import is_test_name

    contacts = ReservationContact.objects.filter(reservation__date__gte=first, reservation__date__lte=last)
    return {c.reservation_id for c in contacts if is_test_name(c.name)}


# ---- 日ごとの状態 -------------------------------------------------------------

def month_days(year: int, month: int, events: list[dict] | None = None, hide_tests: bool = True) -> list[dict]:
    import calendar as pycal

    from calendarapp.models import Calendar, Reservation, SpecialHours
    from calendarapp.store_calendar import classify, event_dates, parse_hours
    from sakapansite.models import StoreSettings
    from sakapansite.sanitize import clean_line

    store = StoreSettings.get_solo()
    first = date(year, month, 1)
    last = date(year, month, pycal.monthrange(year, month)[1])
    if events is None:
        events = _fetch(first, last)
    today = timezone.localdate()
    closed_weekdays = store.get_closed_weekday_set()
    manual_closed = {c.date: c.reason for c in Calendar.objects.filter(date__gte=first, date__lte=last).exclude(source="gcal")}
    manual_hours = {h.date: h for h in SpecialHours.objects.filter(date__gte=first, date__lte=last).exclude(source="gcal")}
    counts: dict[date, int] = {}
    hidden = _test_ids(first, last) if hide_tests else set()
    for pk, d in Reservation.objects.filter(date__gte=first, date__lte=last, status__in=("received", "confirmed")).values_list("pk", "date"):
        if pk not in hidden:
            counts[d] = counts.get(d, 0) + 1

    days = []
    for n in range(1, last.day + 1):
        d = date(year, month, n)
        info = {
            "date": d.isoformat(),
            "day": n,
            "weekday": d.weekday(),
            "status": "open",
            "label": "",
            "reservations": counts.get(d, 0),
            "editable": d >= today,
            "locked": "",
            "regular_closed": d.weekday() in closed_weekdays,
        }
        for e in events:
            span = event_dates(e)
            title = clean_line(e.get("summary", ""), 120)
            if not span or not title or not (span[0] <= d <= span[1]):
                continue
            kind = classify(title)
            if kind == "news":
                continue
            if span[0] != span[1] or e.get("recurringEventId"):
                info["locked"] = "複数日・繰り返しの予定に含まれている日です。変更は開発担当にお知らせください。"
            if kind == "closed":
                info["status"], info["label"] = "closed", "休"
            elif info["status"] != "closed":
                h = parse_hours(title)
                info["status"], info["label"] = "hours", f"{_hm(h[0])}-{_hm(h[1])}" if h else ""
        if d in manual_closed:
            info.update(status="closed", label="休", locked="管理画面で登録したお休みです。変更は開発担当にお知らせください。")
        elif d in manual_hours and info["status"] == "open":
            h = manual_hours[d]
            info.update(status="hours", label=f"{_hm(h.open_time)}-{_hm(h.close_time)}", locked="管理画面で登録した営業時間です。変更は開発担当にお知らせください。")
        if info["regular_closed"] and info["status"] == "open":
            info.update(status="regular", label="定休")
        days.append(info)
    return days


def _hm(t: time) -> str:
    return f"{t.hour}:{t.minute:02d}"


def _conflicts(d: date, action: str, open_t: time | None, close_t: time | None, hide_tests: bool = True) -> int:
    from calendarapp.models import Reservation
    from sakapansite.models import StoreSettings

    rs = Reservation.objects.filter(date=d, status__in=("received", "confirmed"))
    if hide_tests:
        rs = rs.exclude(pk__in=_test_ids(d, d))
    if action == "closed":
        return rs.count()
    if action == "hours":
        store = StoreSettings.get_solo()
        gap = (store.close_time.hour * 60 + store.close_time.minute) - (store.last_reservation_time.hour * 60 + store.last_reservation_time.minute)
        last_start = close_t.hour * 60 + close_t.minute - max(0, gap)
        start = open_t.hour * 60 + open_t.minute
        return sum(1 for r in rs if not (start <= r.time_slot.hour * 60 + r.time_slot.minute <= last_start))
    return 0


def _parse_time(value) -> time | None:
    try:
        h, m = (int(x) for x in str(value).split(":"))
        t = time(h, m)
    except (TypeError, ValueError):
        return None
    if m % STEP_MIN or not (EARLIEST <= t <= LATEST):
        return None
    return t


def _label(d: date) -> str:
    return f"{d.month}月{d.day}日（{WEEKDAYS[d.weekday()]}）"


# ---- 画面と API ---------------------------------------------------------------

@never_cache
@require_GET
def page(request):
    liff_id = getattr(settings, "LINE_LIFF_ID", "")
    response = render(request, "lineops/owner_calendar.html", {"liff_id": liff_id})
    response["Referrer-Policy"] = "no-referrer"
    response["X-Robots-Tag"] = "noindex, nofollow"
    if liff_id:
        # LIFF の部品（LINE 社のスクリプト）と、その通信先だけを追加で許可する
        response["Content-Security-Policy"] = LIFF_CSP
    return response


LIFF_CSP = "; ".join(
    [
        "default-src 'self'",
        "script-src 'self' https://static.line-scdn.net",
        "style-src 'self' 'unsafe-inline'",
        "img-src 'self' data: https:",
        "connect-src 'self' https://*.line.me https://*.line-scdn.net",
        "frame-src https://*.line.me",
        "object-src 'none'",
        "base-uri 'self'",
        "form-action 'self'",
        "frame-ancestors 'none'",
        "upgrade-insecure-requests",
    ]
)


@csrf_exempt  # Cookie を使わない（LINE の ID トークンで本人確認する）
@never_cache
@require_POST
def api_session(request):
    """LIFF で開いたとき: LINE の ID トークンを LINE に確かめてもらい、登録者なら画面用の鍵を渡す。"""
    import requests
    from sakapansite.security import check_rate_limit

    if not check_rate_limit(request, "owner-calendar-login", limit=30, window_seconds=600):
        return _deny("操作が多すぎます。しばらく待ってからお試しください。", 429)
    channel_id = getattr(settings, "LINE_LOGIN_CHANNEL_ID", "")
    if not channel_id or len(request.body) > 5000:
        return _deny("この画面は LINE のメニューから開いてください。", 400)
    try:
        id_token = str(json.loads(request.body.decode("utf-8")).get("id_token", ""))
    except (ValueError, UnicodeDecodeError):
        return _deny("この画面は LINE のメニューから開いてください。", 400)
    if not id_token:
        return _deny("この画面は LINE のメニューから開いてください。", 400)
    try:
        res = requests.post(
            "https://api.line.me/oauth2/v2.1/verify",
            data={"id_token": id_token, "client_id": channel_id},
            timeout=10,
        )
    except requests.RequestException as exc:
        logger.error("LINE id token verify failed: %s", type(exc).__name__)
        return _deny("LINE に確認できませんでした。少し待ってからお試しください。", 502)
    if res.status_code != 200:
        # 期限切れなど。画面側で LINE にログインし直して再挑戦する
        return JsonResponse({"ok": False, "relogin": True, "error": "LINE の確認が切れました。開き直してください。"}, status=401)
    claims = res.json()
    if str(claims.get("aud")) != channel_id or not claims.get("sub"):
        return _deny("LINE の確認に失敗しました。", 401)
    user = LineUser.objects.filter(user_id=claims["sub"], is_active=True).first()
    if user is None:
        return _deny("この画面は、登録された店主・開発者だけが使えます。", 403)
    token = signing.dumps({"u": user.pk}, salt=SALT, compress=True)
    return JsonResponse({"ok": True, "token": token})


def _api_guard(request, need_calendar: bool = True):
    from calendarapp.store_calendar import is_enabled
    from sakapansite.security import check_rate_limit

    if not check_rate_limit(request, "owner-calendar", limit=200, window_seconds=600):
        return None, _deny("操作が多すぎます。しばらく待ってからお試しください。", 429)
    user = _user_from(request)
    if user is None:
        return None, _deny()
    if need_calendar and not is_enabled():
        return None, _deny("カレンダーの連携が設定されていません。開発担当にお知らせください。", 503)
    return user, None


@never_cache
@require_GET
def api_month(request):
    user, error = _api_guard(request)
    if error:
        return error
    today = timezone.localdate()
    try:
        year, month = (int(x) for x in request.GET.get("ym", f"{today.year}-{today.month}").split("-"))
        target = date(year, month, 1)
    except (TypeError, ValueError):
        return _deny("月の指定が正しくありません。", 400)
    first_allowed = today.replace(day=1)
    limit = date(today.year + (today.month + MONTHS_AHEAD - 1) // 12, (today.month + MONTHS_AHEAD - 1) % 12 + 1, 1)
    if not (first_allowed <= target <= limit):
        return _deny("この月は表示できません。", 400)
    try:
        days = month_days(year, month, hide_tests=_hide_tests(user))
    except Exception as exc:
        logger.error("owner calendar read failed: %s", type(exc).__name__)
        return _deny("カレンダーを読み込めませんでした。少し待ってからお試しください。", 502)
    from sakapansite.models import StoreSettings

    store = StoreSettings.get_solo()
    return JsonResponse(
        {
            "ok": True,
            "year": year,
            "month": month,
            "prev": target > first_allowed,
            "next": target < limit,
            "days": days,
            "regular": [f"{store.open_time:%H:%M}", f"{store.close_time:%H:%M}"],
            "name": user.get_role_display(),
            "developer": user.role == LineUser.ROLE_DEVELOPER,
        }
    )


@csrf_exempt  # Cookie ではなく署名付きの鍵（ヘッダー）で本人確認するため、CSRF の心配がない
@never_cache
@require_POST
def api_day(request):
    user, error = _api_guard(request)
    if error:
        return error
    if len(request.body) > 2000:
        return _deny("送信内容が大きすぎます。", 413)
    try:
        data = json.loads(request.body.decode("utf-8"))
        d = date.fromisoformat(str(data.get("date", ""))[:10])
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
        return _deny("日付が正しくありません。", 400)
    action = data.get("action")
    if action not in ("closed", "hours", "regular"):
        return _deny("操作が正しくありません。", 400)
    today = timezone.localdate()
    if not (today <= d <= today + timedelta(days=400)):
        return _deny("今日より前の日や、先すぎる日は変更できません。", 400)
    open_t = close_t = None
    if action == "hours":
        open_t, close_t = _parse_time(data.get("open")), _parse_time(data.get("close"))
        if open_t is None or close_t is None or open_t >= close_t:
            return _deny("営業時間が正しくありません（開店は閉店より前にしてください）。", 400)

    from calendarapp.store_calendar import classify, event_dates
    from sakapansite.sanitize import clean_line

    try:
        events = _fetch(d, d)
    except Exception as exc:
        logger.error("owner calendar read failed: %s", type(exc).__name__)
        return _deny("カレンダーを読み込めませんでした。少し待ってからお試しください。", 502)
    info = next(x for x in month_days(d.year, d.month, events, hide_tests=_hide_tests(user)) if x["date"] == d.isoformat())
    if info["locked"]:
        return _deny(info["locked"], 409)
    if info["regular_closed"] and action != "regular":
        return _deny("定休日です。定休日に営業する場合は、開発担当にお知らせください。", 409)

    count = _conflicts(d, action, open_t, close_t, hide_tests=_hide_tests(user))
    if count and not data.get("confirm"):
        what = "休みにすると" if action == "closed" else "この営業時間にすると、そのうち"
        return JsonResponse(
            {"ok": False, "confirm": f"{_label(d)}には予約が入っています。{what} {count} 件のお客様へのご連絡が必要になります。\n\nこのまま変更しますか？"}
        )

    # その日だけの「休み・時間変更」の予定を消してから、新しい予定を1件作る
    session = _session()
    try:
        for e in events:
            span = event_dates(e)
            title = clean_line(e.get("summary", ""), 120)
            if span and span[0] == span[1] == d and classify(title) in ("closed", "hours") and not e.get("recurringEventId"):
                res = session.delete(_events_url(e["id"]), timeout=10)
                if res.status_code not in (200, 204, 404, 410):
                    res.raise_for_status()
        if action != "regular":
            summary = "休み" if action == "closed" else f"営業時間 {open_t:%H:%M}〜{close_t:%H:%M}"
            body = {
                "summary": summary,
                "description": f"管理専用LINE から{user.get_role_display()}が登録",
                "start": {"date": d.isoformat()},
                "end": {"date": (d + timedelta(days=1)).isoformat()},
                "transparency": "transparent",
                "extendedProperties": {"private": {"sakapan": MARK}},
            }
            session.post(_events_url(), json=body, timeout=10).raise_for_status()
    except Exception as exc:
        logger.error("owner calendar write failed: %s", type(exc).__name__)
        return _deny("カレンダーに書き込めませんでした。開発担当にお知らせください。", 502)

    what = {"closed": "休み", "hours": f"営業時間 {open_t:%H:%M}〜{close_t:%H:%M}" if open_t else "", "regular": "いつもどおり"}[action]
    reflected = _reflect()
    _tell_developer(user, d, what, count)
    message = f"{_label(d)}を「{what}」にしました。"
    message += "\nホームページと Google マップにも反映しました。" if reflected else "\nホームページへの反映は、次の自動取り込み（朝7時・夜7時）で行われます。"
    if count:
        message += f"\n\n予約 {count} 件のお客様へのご連絡が必要です（開発担当にも知らせました）。"
    return JsonResponse({"ok": True, "message": message})


def _reflect() -> bool:
    """すぐに取り込み、Google マップにも反映する（失敗しても登録自体は済んでいる）。"""
    from calendarapp import gbp_hours
    from calendarapp.store_calendar import sync_store_calendar
    from sakapansite.health import mark

    try:
        sync_store_calendar()
        mark("calendar_sync")
    except Exception as exc:
        logger.error("sync after owner edit failed: %s", type(exc).__name__)
        return False
    try:
        if gbp_hours.is_enabled():
            gbp_hours.sync_gbp_hours()
            mark("gbp_sync")
    except Exception as exc:
        logger.error("gbp sync after owner edit failed: %s", type(exc).__name__)
    return True


def _tell_developer(user: LineUser, d: date, what: str, count: int) -> None:
    from sakapansite.models import StoreSettings
    from sakapansite.notifications import queue_notice, send_discord

    body = f"{_label(d)} → {what}"
    if not count:
        # 続けて何日も変えると通知が埋もれるので、30分後に1通にまとめて送る
        try:
            queue_notice("owner", f"{body}（{user.get_role_display()}）")
        except Exception as exc:
            logger.error("queue notice failed: %s", type(exc).__name__)
        return
    if count:
        body += f"\nこの日の予約 {count} 件に影響があります（お客様へのご連絡が必要）。"
    try:
        send_discord(
            f"【{StoreSettings.get_solo().store_name}】{user.get_role_display()}が LINE から営業日を変更しました",
            body,
            event="alert" if count else "contact",
        )
    except Exception as exc:
        logger.error("Discord notify failed: %s", type(exc).__name__)


# ---- 予約の確認（その日の詳細・予約一覧） ------------------------------------------

ACTIVE = ("received", "confirmed")
LIST_DAYS = 14


def _reservation_card(r, contact) -> dict:
    items = [{"name": i.item_name_snapshot, "qty": i.quantity, "menu_id": i.menu_item_id} for i in r.items.all()]
    return {
        "time": _hm(r.time_slot),
        "type": r.reservation_type,
        "type_label": "持ち帰り" if r.reservation_type == "pickup" else "お席",
        "guests": r.guests if r.reservation_type == "seat" else None,
        "seating": r.get_seating_preference_display() if r.reservation_type == "seat" and r.seating_preference != "any" else "",
        "items": items,
        "name": contact.name if contact else "",
        "phone": contact.phone if contact else "",
        "note": contact.note if contact else "",
        "pending": r.status == "received",
        "code": r.booking_code,
        "source": r.get_source_display() if r.source != "web" else "",
        "id": r.pk,
        "date": r.date.isoformat(),
        "memo": contact.memo if contact else "",
        "editable": r.date >= timezone.localdate(),
    }


def day_detail(d: date, hide_tests: bool = True, developer: bool = False) -> dict:
    """その日の予約。開発者には、お断り・キャンセル済みでも連絡先が残っているもの（直せるもの）も見せる。"""
    from calendarapp.models import Reservation

    from .models import ReservationContact

    statuses = ACTIVE + (("rejected", "cancelled") if developer else ())
    rs = list(
        Reservation.objects.filter(date=d, status__in=statuses).prefetch_related("items").order_by("time_slot", "created_at")
    )
    contacts = {c.reservation_id: c for c in ReservationContact.objects.filter(reservation__in=rs)}
    rs = [r for r in rs if r.status in ACTIVE or r.pk in contacts]
    if hide_tests:
        hidden = _test_ids(d, d)
        rs = [r for r in rs if r.pk not in hidden]
    cards = []
    for r in rs:
        card = _reservation_card(r, contacts.get(r.pk))
        card["status"] = r.status
        card["status_label"] = r.get_status_display()
        card["fixable"] = developer and bool(contacts.get(r.pk) and contacts[r.pk].email) and r.date >= timezone.localdate()
        cards.append(card)
    totals: dict[str, int] = {}
    for card in cards:
        if card["status"] not in ACTIVE:
            continue
        for item in card["items"]:
            totals[item["name"]] = totals.get(item["name"], 0) + item["qty"]
    return {
        "date": d.isoformat(),
        "label": _label(d),
        "reservations": cards,
        "totals": [{"name": k, "qty": v} for k, v in sorted(totals.items(), key=lambda kv: (-kv[1], kv[0]))],
        "seat_guests": sum(c["guests"] or 0 for c in cards if c["type"] == "seat" and c["status"] in ACTIVE),
    }


@never_cache
@require_GET
def api_detail(request):
    user, error = _api_guard(request, need_calendar=False)
    if error:
        return error
    today = timezone.localdate()
    try:
        d = date.fromisoformat(request.GET.get("date", "")[:10])
    except ValueError:
        return _deny("日付が正しくありません。", 400)
    if not (today - timedelta(days=62) <= d <= today + timedelta(days=400)):
        return _deny("この日は表示できません。", 400)
    return JsonResponse({"ok": True, **day_detail(d, _hide_tests(user), _is_dev(user))})


@never_cache
@require_GET
def api_upcoming(request):
    from calendarapp.models import Reservation

    user, error = _api_guard(request, need_calendar=False)
    if error:
        return error
    today = timezone.localdate()
    rs = (
        Reservation.objects.filter(date__gte=today, date__lte=today + timedelta(days=LIST_DAYS), status__in=ACTIVE)
        .prefetch_related("items")
        .order_by("date", "time_slot")
    )
    hidden = _test_ids(today, today + timedelta(days=LIST_DAYS)) if _hide_tests(user) else set()
    days: list[dict] = []
    for r in rs:
        if r.pk in hidden:
            continue
        if not days or days[-1]["date"] != r.date.isoformat():
            days.append({"date": r.date.isoformat(), "label": _label(r.date), "today": r.date == today, "count": 0, "items": 0, "pending": 0, "times": []})
        day = days[-1]
        day["count"] += 1
        day["items"] += sum(i.quantity for i in r.items.all())
        day["pending"] += r.status == "received"
        day["times"].append(_hm(r.time_slot))
    return JsonResponse({"ok": True, "days": days, "span": LIST_DAYS})


# ---- 予約の内容の変更・メモ ------------------------------------------------------
# 例: アレルギーの材料が入った商品を選んでいた → 別の商品をおすすめ → お客様が変更、を店主が直す。
# 席数・在庫の上限は確かめない（店主の判断を優先する）。時間はその日の予約枠の中だけ。

MEMO_MAX = 500
MAX_QTY = 99


@never_cache
@require_GET
def api_menus(request):
    from sakapansite.models import Menu

    user, error = _api_guard(request, need_calendar=False)
    if error:
        return error
    menus = Menu.objects.filter(is_available=True, is_pickup_eligible=True).order_by("id")
    return JsonResponse({"ok": True, "menus": [{"id": m.id, "title": m.title} for m in menus]})


@never_cache
@require_GET
def api_slots(request):
    from calendarapp.services import generate_time_slots
    from sakapansite.models import StoreSettings

    user, error = _api_guard(request, need_calendar=False)
    if error:
        return error
    try:
        d = date.fromisoformat(request.GET.get("date", "")[:10])
    except ValueError:
        return _deny("日付が正しくありません。", 400)
    store = StoreSettings.get_solo()
    return JsonResponse({"ok": True, "slots": [_hm(t) for t in generate_time_slots(store, d)], "seat_total": store.seat_total})


def _clean_memo(value) -> str:
    from sakapansite.sanitize import clean_text

    return clean_text(value, MEMO_MAX)[:MEMO_MAX].strip()


@csrf_exempt  # Cookie ではなく署名付きの鍵（ヘッダー）で本人確認するため
@never_cache
@require_POST
def api_reservation(request):
    """予約1件の変更。{"id", "memo"} でメモだけ、{"id", "items", "guests", "time"} で内容を直す。"""
    from django.db import transaction

    from calendarapp.google_calendar import safe_sync_reservation
    from calendarapp.models import PickupItem, Reservation
    from calendarapp.services import generate_time_slots
    from sakapansite.models import Menu, StoreSettings

    from .models import ReservationContact

    user, error = _api_guard(request, need_calendar=False)
    if error:
        return error
    if len(request.body) > 8000:
        return _deny("送信内容が大きすぎます。", 413)
    try:
        data = json.loads(request.body.decode("utf-8"))
        rid = int(data.get("id"))
    except (ValueError, TypeError, UnicodeDecodeError, json.JSONDecodeError, AttributeError):
        return _deny("内容が正しくありません。", 400)
    today = timezone.localdate()
    r = Reservation.objects.filter(pk=rid, status__in=ACTIVE).first()
    if r is None:
        return _deny("この予約は見つかりません（取り消し済みかもしれません）。", 404)
    if r.date < today:
        return _deny("過ぎた日の予約は変更できません。", 400)

    if "memo" in data:
        memo = _clean_memo(data.get("memo"))
        contact = ReservationContact.objects.filter(reservation=r).first()
        if contact is None:
            # 連絡先の無い予約（管理画面で入れた予約など）。メモの入れ物として作るが、
            # 「お返事が必要な予約」の順番待ちには入れない（held_at を入れて、これまでどおり扱う）
            contact = ReservationContact(reservation=r, held_at=timezone.now())
        contact.memo = memo
        contact.save()
        return JsonResponse({"ok": True, **day_detail(r.date, _hide_tests(user), _is_dev(user))})

    store = StoreSettings.get_solo()
    raw = data.get("items")
    if not isinstance(raw, list) or len(raw) > 50:
        return _deny("商品の内容が正しくありません。", 400)
    merged: dict[int, int] = {}
    for item in raw:
        try:
            menu_id, qty = int(item.get("menu_id")), int(item.get("qty"))
        except (TypeError, ValueError, AttributeError):
            return _deny("商品の内容が正しくありません。", 400)
        if qty < 0 or qty > MAX_QTY:
            return _deny("数は0〜99で選んでください。", 400)
        if qty:
            merged[menu_id] = merged.get(menu_id, 0) + qty
    current = {i.menu_item_id: i for i in r.items.all()}
    menus = {m.id: m for m in Menu.objects.filter(id__in=merged)}
    for menu_id in merged:
        # いまの注文に入っている商品は、受付対象外になっていても数だけは変えられる
        m = menus.get(menu_id)
        if m is None or (menu_id not in current and not (m.is_available and m.is_pickup_eligible)):
            return _deny("選べない商品が入っています。", 400)
    if r.reservation_type == "pickup" and not merged:
        return _deny("持ち帰りの予約は、商品を1つ以上にしてください。", 400)

    new_time = _parse_slot(data.get("time"), store, r, generate_time_slots)
    if new_time is None:
        return _deny("時間が正しくありません。", 400)
    guests = r.guests
    if r.reservation_type == "seat":
        try:
            guests = int(data.get("guests", r.guests))
        except (TypeError, ValueError):
            return _deny("人数が正しくありません。", 400)
        if not (1 <= guests <= max(1, store.seat_total)):
            return _deny(f"人数は1〜{store.seat_total}名で選んでください。", 400)
    else:
        guests = sum(merged.values())

    with transaction.atomic():
        r = Reservation.objects.select_for_update().get(pk=r.pk)
        r.time_slot = new_time
        r.guests = guests
        r.save(update_fields=["time_slot", "guests"])
        for menu_id, old in current.items():
            if menu_id not in merged:
                old.delete()
        for menu_id, qty in merged.items():
            old = current.get(menu_id)
            if old is not None:
                if old.quantity != qty:
                    old.quantity = qty
                    old.save(update_fields=["quantity"])
            else:
                m = menus[menu_id]
                PickupItem.objects.create(
                    reservation=r, menu_item=m, item_name_snapshot=m.title, unit_price_snapshot=m.price, quantity=qty
                )
    safe_sync_reservation(r, store)
    logger.info("Owner edited reservation %s", r.booking_code)
    return JsonResponse({"ok": True, **day_detail(r.date, _hide_tests(user), _is_dev(user))})


def _parse_slot(value, store, r, generate_time_slots) -> time | None:
    try:
        hh, mm = str(value or "").split(":")
        t = time(int(hh), int(mm))
    except (ValueError, TypeError):
        return None
    # いまの時間のままなら、営業時間が変わって予約枠から外れていても良しとする
    return t if t == r.time_slot or t in generate_time_slots(store, r.date) else None


# ---- お問い合わせの履歴（開発者だけ。店主の対応が正しいかを確かめる） ----------------------

@never_cache
@require_GET
def api_inquiries(request):
    from sakapansite.models import StoreSettings

    from . import mail
    from .models import Inquiry

    user, error = _api_guard(request, need_calendar=False)
    if error:
        return error
    if user.role != LineUser.ROLE_DEVELOPER:
        return _deny("この画面は開発者だけが使えます。", 403)
    store = StoreSettings.get_solo()
    items = []
    for q in Inquiry.objects.select_related("handled_by").order_by("-created_at")[:100]:
        item = {
            "id": q.pk,
            "received": timezone.localtime(q.created_at).strftime("%Y-%m-%d %H:%M"),
            "test": q.is_test,
            "status": q.status or "open",
            "name": q.name,
            "email": q.email,
            "phone": q.phone,
            "message": q.message,
            "handled": timezone.localtime(q.handled_at).strftime("%Y-%m-%d %H:%M") if q.handled_at else "",
            "handled_by": q.handled_by.get_role_display() if q.handled_by else "",
            "reply": q.reply,
            "mail": None,
        }
        if q.status == Inquiry.STATUS_REPLIED:
            subject, body = mail.inquiry_reply_mail(q.name, q.message, q.reply, store)
            item["mail"] = {"subject": subject, "body": body}
        items.append(item)
    return JsonResponse({"ok": True, "inquiries": items, "keep_days": 30})


# ---- 開発者による立て直し（店主の操作ミスを直す） -----------------------------------------
# 予約: お客様にメールだけ送る／確定にする／お断りにする／キャンセルにする／確認待ちに戻す（店主にもう一度聞く）
# お問い合わせ: 返信を送る（返信済み・返事なしで終えたものにも）／未対応に戻す（店主にもう一度聞く）
# どれも send=false でメールの下書き（件名・本文）を返し、send=true で実行する。

FIX_RESERVATION = {
    "message": None,  # 状態は変えない
    "confirm": "confirmed",
    "decline": "rejected",
    "cancel": "cancelled",
    "pending": "received",
}


def _dev_body(request):
    user, error = _api_guard(request, need_calendar=False)
    if error:
        return None, None, error
    if not _is_dev(user):
        return None, None, _deny("この操作は開発者だけができます。", 403)
    if len(request.body) > 8000:
        return None, None, _deny("送信内容が大きすぎます。", 413)
    try:
        data = json.loads(request.body.decode("utf-8"))
        data["id"] = int(data.get("id"))
    except (ValueError, TypeError, UnicodeDecodeError, json.JSONDecodeError, AttributeError):
        return None, None, _deny("内容が正しくありません。", 400)
    return user, data, None


def _fix_text(data) -> str:
    from sakapansite.sanitize import clean_text

    return clean_text(data.get("text"), 2000)[:2000].strip()


def _reservation_fix_mail(r, contact, action: str, text: str):
    from sakapansite.models import StoreSettings

    from . import mail
    from .customer_reply import reply_url

    store = StoreSettings.get_solo()
    if action == "message":
        return mail.message_mail(r, contact.name, contact.note, store, text, reply_url(contact))
    if action == "confirm":
        return mail.confirmed_mail(r, contact.name, contact.note, store, text, reply_url(contact))
    if action == "decline":
        return mail.declined_mail(r, contact.name, contact.note, store, text)
    if action == "cancel":
        return mail.cancelled_mail(r, contact.name, contact.note, store, text)
    return None


@csrf_exempt  # Cookie ではなく署名付きの鍵（ヘッダー）で本人確認するため
@never_cache
@require_POST
def api_fix_reservation(request):
    from django.db import transaction

    from calendarapp.google_calendar import safe_sync_reservation
    from calendarapp.models import Reservation

    from . import mail
    from .flow import ANSWER_LABELS, _tell_answered, _when
    from .models import Conversation, ReservationContact
    from .notify import is_test_name

    user, data, error = _dev_body(request)
    if error:
        return error
    action = data.get("action")
    if action not in FIX_RESERVATION:
        return _deny("操作が正しくありません。", 400)
    send_mail = action != "pending" and bool(data.get("mail", True))
    text = _fix_text(data)
    if action == "message" and not text:
        return _deny("お客様に伝える文を書いてください。", 400)
    r = Reservation.objects.filter(pk=data["id"]).first()
    contact = ReservationContact.objects.filter(reservation=r).first() if r else None
    if r is None or contact is None or not contact.email:
        return _deny("この予約は、お客様の連絡先が残っていないため直せません。", 404)
    if r.date < timezone.localdate():
        return _deny("過ぎた日の予約は直せません。", 400)
    built = _reservation_fix_mail(r, contact, action, text) if send_mail else None
    if not data.get("send"):
        return JsonResponse({"ok": True, "preview": {"subject": built[0], "body": built[1]} if built else None})
    if built and not mail.mail_enabled():
        return _deny("メールの準備ができていません。", 503)
    if built and not mail.send(contact.email, *built):
        return _deny("メールを送れませんでした。少し時間をおいて、もう一度お試しください。", 502)
    new_status = FIX_RESERVATION[action]
    with transaction.atomic():
        r = Reservation.objects.select_for_update().get(pk=r.pk)
        if new_status and r.status != new_status:
            r.status = new_status
            r.save(update_fields=["status"])
        reset = {"customer_request": "", "customer_waiting_at": None}
        if action == "pending":
            # 店主の「お返事が必要な予約」の順番待ちに戻す
            reset.update(held_at=None, stale_alerted_at=None)
            Conversation.objects.filter(kind=Conversation.KIND_RESERVATION, target_id=r.pk).delete()
        elif text:
            reset["question"] = text
        ReservationContact.objects.filter(pk=contact.pk).update(**reset)
    if new_status:
        safe_sync_reservation(r)
    label = {"pending": "確認待ちに戻しました（店主にもう一度聞きます）", "message": "お客様にメールを送りました"}.get(
        action, ANSWER_LABELS.get({"confirm": "accept"}.get(action, action), action)
    )
    what = f"{r.guests}名の予約" if r.reservation_type == "seat" else "持ち帰りの予約"
    _tell_answered(
        user,
        f"{_when(r)} {what}を開発者が直しました：{label}",
        [f"予約番号: {r.booking_code}", "お客様へのメール: " + ("送った" if built else "送っていない"), "※ お名前・内容は載せていません"],
        test=is_test_name(contact.name),
        event="reservation",
        verb="操作",
    )
    logger.info("Developer fixed reservation %s: %s", r.booking_code, action)
    done = "お客様にメールを送りました。" if built else "メールは送っていません。"
    return JsonResponse({"ok": True, "message": f"{label}。{done}", **day_detail(r.date, False, True)})


@csrf_exempt  # Cookie ではなく署名付きの鍵（ヘッダー）で本人確認するため
@never_cache
@require_POST
def api_fix_inquiry(request):
    from sakapansite.models import StoreSettings

    from . import mail
    from .flow import _tell_answered
    from .models import Conversation, Inquiry

    user, data, error = _dev_body(request)
    if error:
        return error
    q = Inquiry.objects.filter(pk=data["id"]).first()
    if q is None:
        return _deny("このお問い合わせは見つかりません（30日たって削除されたかもしれません）。", 404)
    at = timezone.localtime(q.created_at)
    if data.get("action") == "reopen":
        Inquiry.objects.filter(pk=q.pk).update(status=Inquiry.STATUS_OPEN, handled_at=None, handled_by=None, stale_alerted_at=None)
        Conversation.objects.filter(kind=Conversation.KIND_INQUIRY, target_id=q.pk).delete()
        _tell_answered(user, f"{at.month}/{at.day} {at:%H:%M} のお問い合わせを未対応に戻しました", ["※ お名前・内容は載せていません"], test=q.is_test, event="contact")
        return JsonResponse({"ok": True, "message": "未対応に戻しました。店主が次に LINE で返事をするときに出てきます。"})
    text = _fix_text(data)
    if not text:
        return _deny("返事の文を書いてください。", 400)
    built = mail.inquiry_reply_mail(q.name, q.message, text, StoreSettings.get_solo())
    if not data.get("send"):
        return JsonResponse({"ok": True, "preview": {"subject": built[0], "body": built[1]}})
    if not mail.mail_enabled():
        return _deny("メールの準備ができていません。", 503)
    if not mail.send(q.email, *built):
        return _deny("メールを送れませんでした。少し時間をおいて、もう一度お試しください。", 502)
    Inquiry.objects.filter(pk=q.pk).update(status=Inquiry.STATUS_REPLIED, handled_at=timezone.now(), handled_by=user, reply=text)
    Conversation.objects.filter(kind=Conversation.KIND_INQUIRY, target_id=q.pk).delete()
    _tell_answered(user, f"{at.month}/{at.day} {at:%H:%M} のお問い合わせに返信しました", ["※ お名前・内容は載せていません"], test=q.is_test, event="contact")
    return JsonResponse({"ok": True, "message": "お客様に返事のメールを送りました。"})


# ---- 営業日カレンダー画像の発行（管理画面のボタンから） ------------------------------------

@csrf_exempt  # Cookie ではなく署名付きの鍵（ヘッダー）で本人確認するため
@never_cache
@require_POST
def api_issue_image(request):
    """表示中の月の営業日カレンダー画像を作って、押した人の LINE に送る（Discord にも控え）。"""
    from django.core.cache import cache

    from sakapansite.schedule_image import send_month_image

    user, error = _api_guard(request, need_calendar=False)
    if error:
        return error
    try:
        data = json.loads(request.body.decode("utf-8") or "{}")
        year, month = int(data.get("year")), int(data.get("month"))
        target = date(year, month, 1)
    except (ValueError, TypeError, UnicodeDecodeError, json.JSONDecodeError, AttributeError):
        return _deny("月の指定が正しくありません。", 400)
    today = timezone.localdate()
    limit = date(today.year + (today.month + MONTHS_AHEAD - 1) // 12, (today.month + MONTHS_AHEAD - 1) % 12 + 1, 1)
    if not (today.replace(day=1) <= target <= limit):
        return _deny("この月のカレンダーは発行できません。", 400)
    # 2回押してしまっても、1分の間は1回だけ
    if not cache.add(f"issue-image:{user.pk}:{year}-{month}", 1, timeout=60):
        return _deny("いま送っています。LINE に届くまで少しお待ちください。", 429)
    try:
        sent = send_month_image(year, month, requested_by=user)
    except Exception as exc:
        logger.error("issue image failed: %s", type(exc).__name__)
        sent = False
    if not sent:
        cache.delete(f"issue-image:{user.pk}:{year}-{month}")
        return _deny("画像を送れませんでした。少し時間をおいて、もう一度お試しください。", 502)
    return JsonResponse({"ok": True, "message": f"{year}年{month}月のカレンダーを LINE に送りました。トーク画面をご確認ください。"})


# ---- 予約の追加（電話・店頭で受けた予約を、店主・開発者が登録する） -----------------------------
# 店主が受けた予約なので最初から「確定」。席数・定休日などは確かめるが、超えていても店主が良いと言えば登録する。
# お名前・電話番号・メモは、ホームページからの予約と同じく暗号化して保存し、予約日の翌日に消す。

SOURCES = ("phone", "store", "other")


def _add_warnings(store, d: date, rtype: str, t: time, guests: int) -> list[str]:
    from calendarapp.services import get_seat_slot_stats, is_closed_date

    warnings = []
    closed, reason = is_closed_date(d, store)
    if closed:
        warnings.append(f"この日は{reason}です。")
    if rtype == "seat":
        stats = get_seat_slot_stats(d, store).get(t.strftime("%H:%M"), {"seats": 0, "groups": 0})
        remaining = max(0, int(store.slot_max_seats) - stats["seats"])
        if guests > remaining:
            warnings.append(f"この時間のお席は、残り {remaining} 名分です（{guests} 名で登録しようとしています）。")
        elif store.slot_max_groups and stats["groups"] >= store.slot_max_groups:
            warnings.append("この時間は、受けられる組数をこえています。")
    return warnings


@csrf_exempt  # Cookie ではなく署名付きの鍵（ヘッダー）で本人確認するため
@never_cache
@require_POST
def api_add_reservation(request):
    from django.db import transaction

    from calendarapp.google_calendar import safe_sync_reservation
    from calendarapp.models import PickupItem, Reservation
    from calendarapp.services import generate_time_slots
    from sakapansite.models import Menu, StoreSettings
    from sakapansite.sanitize import clean_line, clean_text

    from .models import ReservationContact
    from .notify import is_test_name

    user, error = _api_guard(request, need_calendar=False)
    if error:
        return error
    if len(request.body) > 8000:
        return _deny("送信内容が大きすぎます。", 413)
    try:
        data = json.loads(request.body.decode("utf-8"))
        d = date.fromisoformat(str(data.get("date", ""))[:10])
    except (ValueError, TypeError, UnicodeDecodeError, json.JSONDecodeError, AttributeError):
        return _deny("内容が正しくありません。", 400)
    today = timezone.localdate()
    if not (today <= d <= today + timedelta(days=400)):
        return _deny("今日より前の日や、先すぎる日には登録できません。", 400)
    rtype = data.get("type")
    source = data.get("source")
    if rtype not in ("seat", "pickup") or source not in SOURCES:
        return _deny("内容が正しくありません。", 400)
    store = StoreSettings.get_solo()
    try:
        hh, mm = str(data.get("time") or "").split(":")
        t = time(int(hh), int(mm))
    except (ValueError, TypeError):
        return _deny("時間を選んでください。", 400)
    if t not in generate_time_slots(store, d):
        return _deny("この日の予約の時間から選んでください。", 400)

    merged: dict[int, int] = {}
    raw = data.get("items") or []
    if not isinstance(raw, list) or len(raw) > 50:
        return _deny("商品の内容が正しくありません。", 400)
    for item in raw:
        try:
            menu_id, qty = int(item.get("menu_id")), int(item.get("qty"))
        except (TypeError, ValueError, AttributeError):
            return _deny("商品の内容が正しくありません。", 400)
        if not 0 <= qty <= MAX_QTY:
            return _deny("数は0〜99で選んでください。", 400)
        if qty:
            merged[menu_id] = merged.get(menu_id, 0) + qty
    menus = {m.id: m for m in Menu.objects.filter(id__in=merged, is_available=True, is_pickup_eligible=True)}
    if set(merged) - set(menus):
        return _deny("選べない商品が入っています。", 400)
    if rtype == "pickup" and not merged:
        return _deny("持ち帰りの予約は、商品を1つ以上にしてください。", 400)
    if rtype == "seat":
        try:
            guests = int(data.get("guests"))
        except (TypeError, ValueError):
            return _deny("人数が正しくありません。", 400)
        if not 1 <= guests <= max(1, store.seat_total):
            return _deny(f"人数は1〜{store.seat_total}名で選んでください。", 400)
        seating = data.get("seating") if data.get("seating") in ("any", "table", "counter") else "any"
    else:
        guests, seating = sum(merged.values()), "any"

    name = clean_line(data.get("name"), 80)[:80].strip()
    phone = clean_line(data.get("phone"), 20)[:20].strip()
    memo = clean_text(data.get("memo"), MEMO_MAX)[:MEMO_MAX].strip()
    if not name:
        return _deny("お名前を入れてください（あとで見分けるため）。", 400)

    warnings = _add_warnings(store, d, rtype, t, guests)
    if warnings and not data.get("confirm"):
        return JsonResponse({"ok": False, "confirm": "\n".join(warnings) + "\n\nそれでも登録しますか？"})

    with transaction.atomic():
        r = Reservation.objects.create(
            reservation_type=rtype, date=d, time_slot=t, guests=guests, seating_preference=seating,
            status="confirmed", source=source, notification_status="sent",
        )
        for menu_id, qty in merged.items():
            m = menus[menu_id]
            PickupItem.objects.create(reservation=r, menu_item=m, item_name_snapshot=m.title, unit_price_snapshot=m.price, quantity=qty)
        # 店主が受けた予約なので、お返事の順番待ちには入れない（held_at を入れておく）
        ReservationContact.objects.create(reservation=r, name=name, phone=phone, memo=memo, held_at=timezone.now())
    safe_sync_reservation(r, store, {"name": name, "phone": phone, "email": "", "note": memo})

    from .flow import _tell_answered, _when

    what = f"{r.guests}名の予約" if rtype == "seat" else "持ち帰りの予約"
    _tell_answered(
        user,
        f"{_when(r)} {what}を登録しました（{r.get_source_display()}で受付）",
        [f"予約番号: {r.booking_code}", "※ お名前・連絡先は載せていません"] + (["※ 注意: " + " ".join(warnings)] if warnings else []),
        test=is_test_name(name),
        event="reservation",
        verb="登録",
    )
    logger.info("Reservation added from owner screen: %s", r.booking_code)
    return JsonResponse(
        {"ok": True, "message": f"{_label(d)} {t:%H:%M} の予約を登録しました（予約番号 {r.booking_code}）。",
         **day_detail(d, _hide_tests(user), _is_dev(user))}
    )


# ---- お客様用 LINE へのお知らせ（店主・開発者が送る） -----------------------------------------
# 友だち全員に届く。友だちの人数分が月の無料枠から減るので、送る前に人数と残りを見せ、足りなければ送らない。

NOTICE_MAX_TEXT = 1000


def _notice_status() -> dict:
    from . import customer_line

    count = customer_line.followers()
    limit, used = customer_line.quota()
    left = None if limit is None or used is None else max(0, limit - used)
    return {"followers": count, "quota_limit": limit, "quota_left": left, "unlimited": limit is None and used is not None}


def _notice_card(b) -> dict:
    at = timezone.localtime(b.created_at)
    who = b.sent_by.get_role_display() if b.sent_by else ""
    return {
        "id": b.pk,
        "at": f"{at.month}/{at.day} {at:%H:%M}",
        "who": who,
        "text": b.text,
        "image": f"{settings.MEDIA_URL}{b.image}-s.jpg" if b.image else "",
        "status": b.status,
        "status_label": {"sent": "送信済み", "failed": "送れませんでした", "test": "試し送信"}.get(b.status, b.status),
        "recipients": b.recipients,
        "error": b.error,
    }


@never_cache
@require_GET
def api_notice(request):
    from . import customer_line
    from .models import CustomerBroadcast

    user, error = _api_guard(request, need_calendar=False)
    if error:
        return error
    if not customer_line.enabled():
        return JsonResponse({"ok": True, "enabled": False, "history": []})
    history = [_notice_card(b) for b in CustomerBroadcast.objects.select_related("sent_by")[:20]]
    return JsonResponse({"ok": True, "enabled": True, **_notice_status(), "history": history})


@csrf_exempt  # Cookie ではなく署名付きの鍵（ヘッダー）で本人確認するため
@never_cache
@require_POST
def api_send_notice(request):
    """お知らせを送る。mode=test は押した人にだけ（試し）、mode=all は友だち全員に。"""
    import re

    from django.core.cache import cache

    from sakapansite.models import StoreSettings
    from sakapansite.notifications import send_discord

    from . import customer_line
    from .models import CustomerBroadcast

    user, error = _api_guard(request, need_calendar=False)
    if error:
        return error
    if not customer_line.enabled():
        return _deny("お客様用LINEの設定がまだです。開発担当にお知らせください。", 503)
    try:
        data = json.loads(request.body.decode("utf-8") or "{}")
    except (UnicodeDecodeError, json.JSONDecodeError):
        return _deny("内容が正しくありません。", 400)
    if not isinstance(data, dict):
        return _deny("内容が正しくありません。", 400)
    text = str(data.get("text") or "").replace("\r\n", "\n").strip()
    photo = data.get("image") or ""
    mode = data.get("mode")
    key = str(data.get("key") or "")
    if mode not in ("test", "all") or not re.fullmatch(r"[0-9a-f-]{36}", key):
        return _deny("内容が正しくありません。", 400)
    if not text and not photo:
        return _deny("お知らせの文か写真を入れてください。", 400)
    if len(text) > NOTICE_MAX_TEXT:
        return _deny(f"文が長すぎます（{NOTICE_MAX_TEXT}文字まで）。", 400)
    if mode == "all" and CustomerBroadcast.objects.filter(retry_key=key, status=CustomerBroadcast.STATUS_SENT).exists():
        return JsonResponse({"ok": True, "message": "このお知らせは送信済みです。"})
    # 2回押してしまっても、同時には1回だけ
    lock = f"notice-send:{user.pk}"
    if not cache.add(lock, 1, timeout=60):
        return _deny("いま送っています。少しお待ちください。", 429)
    try:
        image = ""
        if photo:
            try:
                image = customer_line.save_notice_image(str(photo))
            except Exception:
                return _deny("写真を読み込めませんでした。別の写真でお試しください。", 400)
        messages = customer_line.notice_messages(text, image)
        if mode == "test":
            ok, reason = customer_line.push_one(user.user_id, messages)
            CustomerBroadcast.objects.create(
                sent_by=user, text=text, image=image, recipients=1 if ok else 0,
                status=CustomerBroadcast.STATUS_TEST if ok else CustomerBroadcast.STATUS_FAILED,
                retry_key=_test_key(), error=reason[:200],
            )
            if not ok:
                return _deny(f"試し送信できませんでした。{reason}", 502)
            return JsonResponse({"ok": True, "message": "あなたの LINE（お客様用アカウントのトーク）に試しに送りました。"})

        status = _notice_status()
        count, left = status["followers"], status["quota_left"]
        if count is None or (left is None and not status["unlimited"]):
            return _deny("友だちの人数か、今月の残りを確かめられませんでした。少し時間をおいてお試しください。", 502)
        if not status["unlimited"] and count > left:
            return _deny(f"今月の残り（{left}通）では、友だち{count}人に送れません。来月までお待ちください。", 409)
        if not data.get("confirm"):
            return JsonResponse({"ok": False, "confirm": f"友だち{count}人に送ります。よろしいですか？", "followers": count})
        ok, reason = customer_line.broadcast(messages, key)
        CustomerBroadcast.objects.update_or_create(
            retry_key=key,
            defaults={
                "sent_by": user, "text": text, "image": image, "recipients": count,
                "status": CustomerBroadcast.STATUS_SENT if ok else CustomerBroadcast.STATUS_FAILED,
                "error": reason[:200],
            },
        )
        store = StoreSettings.get_solo()
        lines = [f"届く人数（目安）：{count}人"] + ([f"理由：{reason}"] if reason else []) + ["", text or "（写真のみ）"]
        if image:
            lines.append(f"写真：{customer_line.site(settings.MEDIA_URL)}{image}.jpg")
        subject = "お客様LINEにお知らせを送りました" if ok else "お客様LINEのお知らせを送れませんでした"
        try:
            send_discord(
                f"【{store.store_name}】{subject}（{user.get_role_display()}が送信）",
                "\n".join(lines),
                event="notice" if ok else "alert",
            )
        except Exception as exc:
            logger.error("Discord notice copy failed: %s", type(exc).__name__)
        if not ok:
            return _deny(f"送れませんでした。{reason}", 502)
        return JsonResponse({"ok": True, "message": f"友だち{count}人にお知らせを送りました。"})
    finally:
        cache.delete(lock)


def _test_key() -> str:
    import uuid

    return "test-" + uuid.uuid4().hex[:32]
