"""Googleカレンダー「さかぱん営業日」から、お休み・営業時間の変更・お知らせを取り込む。

予定のタイトルで振り分ける。
- 「休」を含む（例: 休み、店休、お休み）        → 休業日（Calendar, source="gcal"）
- 「12:00～18:00」のような時間を含む            → 営業時間の変更日（SpecialHours, source="gcal"）
- それ以外（例: クリスマスイベント、新商品発売）  → お知らせ（ScheduleNews, source="gcal"）

終日予定・時間指定の予定・複数日にわたる予定・繰り返し予定のどれでもよい。
管理画面から手動で登録した日は上書きしない。Googleカレンダーで予定を消せば、次の取り込みでサイトからも消える。

設定（環境変数）:
- STORE_SCHEDULE_CALENDAR_ID: 「さかぱん営業日」カレンダーの ID
- GOOGLE_SERVICE_ACCOUNT_FILE: サービスアカウントの鍵（予約用と共通）
カレンダーの共有設定で、サービスアカウントのメールアドレスに「予定の表示（すべての予定の詳細）」を付けておくこと。
"""
from __future__ import annotations

import logging
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from urllib.parse import quote

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from sakapansite.sanitize import clean_line

from .models import Calendar, Reservation, ScheduleNews, SpecialHours

logger = logging.getLogger(__name__)

SCOPES = ["https://www.googleapis.com/auth/calendar.events.readonly"]
API_BASE = "https://www.googleapis.com/calendar/v3/calendars"
ACTIVE_STATUSES = ("received", "confirmed")
SOURCE = "gcal"
PAST_DAYS = 31  # お知らせは少し前のものも残す
HORIZON_DAYS = 400
IMAGE_DEADLINE = "7時"  # 発行日の朝、この時刻の取り込み内容で画像を作る
MAX_TITLE = 120

_T = r"(\d{1,2})\s*(?::\s*(\d{2})|時\s*(?:(\d{1,2})\s*分|(半))?)"
TIME_RANGE_RE = re.compile(_T + r"\s*(?:~|〜|-|ー|−|–|—|―|から)\s*" + _T)


def is_enabled() -> bool:
    return bool(
        getattr(settings, "STORE_SCHEDULE_CALENDAR_ID", "") and getattr(settings, "GOOGLE_SERVICE_ACCOUNT_FILE", "")
    )


# ---------------------------------------------------------------- タイトルの読み取り
def _normalize(title: str) -> str:
    # 全角の数字・コロン・波線などを半角にそろえる（「～」は「~」になる）
    return unicodedata.normalize("NFKC", title or "")


def _to_time(h: str, m: str | None, m2: str | None, half: str | None) -> time | None:
    hour = int(h)
    minute = int(m or m2 or 0) + (30 if half else 0)
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return time(hour, minute)


def parse_hours(title: str) -> tuple[time, time] | None:
    """タイトル中の「12:00～18:00」「12時〜18時半」などを (開店, 閉店) にする。"""
    m = TIME_RANGE_RE.search(_normalize(title))
    if not m:
        return None
    g = m.groups()
    start, end = _to_time(*g[0:4]), _to_time(*g[4:8])
    if start is None or end is None or start >= end:
        return None
    return start, end


def classify(title: str) -> str:
    """"closed"（休業） / "hours"（営業時間の変更） / "news"（お知らせ）"""
    text = _normalize(title)
    if "休" in text:
        return "closed"
    if parse_hours(text):
        return "hours"
    return "news"


# ---------------------------------------------------------------- 予定の日付
def _local_date(value: str) -> tuple[date, bool]:
    """dateTime 文字列 → (現地の日付, 0時ちょうどか)"""
    dt = timezone.localtime(datetime.fromisoformat(value.replace("Z", "+00:00")))
    return dt.date(), dt.time() == time(0, 0)


def event_dates(event: dict) -> tuple[date, date] | None:
    """予定がかかる日（最初の日, 最後の日）。終日予定の終了日は「翌日」で入っているので1日戻す。"""
    start, end = event.get("start") or {}, event.get("end") or {}
    try:
        if "date" in start:
            first = date.fromisoformat(start["date"])
            last = date.fromisoformat(end.get("date", start["date"])) - timedelta(days=1)
        elif "dateTime" in start:
            first, _ = _local_date(start["dateTime"])
            last, at_midnight = _local_date(end.get("dateTime", start["dateTime"]))
            if at_midnight and last > first:
                last -= timedelta(days=1)
        else:
            return None
    except (ValueError, TypeError):
        return None
    if last < first:
        last = first
    if (last - first).days > 62:  # 誤って長期間の予定を入れた場合の歯止め
        last = first + timedelta(days=62)
    return first, last


def _days(first: date, last: date):
    d = first
    while d <= last:
        yield d
        d += timedelta(days=1)


# ---------------------------------------------------------------- 取得
def _session():
    from google.auth.transport.requests import AuthorizedSession
    from google.oauth2 import service_account

    credentials = service_account.Credentials.from_service_account_file(
        settings.GOOGLE_SERVICE_ACCOUNT_FILE, scopes=SCOPES
    )
    return AuthorizedSession(credentials)


def fetch_events(start: date, end: date) -> list[dict]:
    tz = timezone.get_current_timezone()
    url = f"{API_BASE}/{quote(settings.STORE_SCHEDULE_CALENDAR_ID, safe='')}/events"
    params = {
        "timeMin": datetime.combine(start, time(0, 0), tzinfo=tz).isoformat(),
        "timeMax": datetime.combine(end + timedelta(days=1), time(0, 0), tzinfo=tz).isoformat(),
        "singleEvents": "true",
        "orderBy": "startTime",
        "maxResults": "2500",
        "fields": "items(id,status,summary,start,end),nextPageToken",
    }
    session = _session()
    events: list[dict] = []
    for _ in range(10):
        resp = session.get(url, params=params, timeout=15)
        resp.raise_for_status()
        data = resp.json()
        events += [e for e in data.get("items", []) if e.get("status") != "cancelled"]
        token = data.get("nextPageToken")
        if not token:
            break
        params["pageToken"] = token
    return events


# ---------------------------------------------------------------- 振り分けと反映
@dataclass
class Plan:
    closed: dict[date, str] = field(default_factory=dict)
    hours: dict[date, tuple[time, time]] = field(default_factory=dict)
    news: list[tuple[date, date | None, str]] = field(default_factory=list)


def build_plan(events: list[dict], start: date, end: date) -> Plan:
    plan = Plan()
    for event in events:
        title = clean_line(event.get("summary", ""), MAX_TITLE)[:MAX_TITLE]
        span = event_dates(event)
        if not title or span is None:
            continue
        first, last = span
        kind = classify(title)
        if kind == "closed":
            for d in _days(max(first, start), min(last, end)):
                plan.closed[d] = title
        elif kind == "hours":
            hours = parse_hours(title)
            for d in _days(max(first, start), min(last, end)):
                plan.hours[d] = hours
        elif last >= start and first <= end:
            plan.news.append((first, last if last != first else None, title))
    # 同じ日に「休」と時間変更の両方がある場合は休業を優先
    for d in plan.closed:
        plan.hours.pop(d, None)
    return plan


@dataclass
class StoreCalendarResult:
    closed_added: list[date] = field(default_factory=list)
    closed_removed: list[date] = field(default_factory=list)
    hours_changed: list[date] = field(default_factory=list)
    news_count: int = 0
    closed_conflicts: list[Reservation] = field(default_factory=list)
    hours_conflicts: list[Reservation] = field(default_factory=list)


def apply_plan(plan: Plan, store, today: date, end: date) -> StoreCalendarResult:
    from .services import generate_time_slots

    result = StoreCalendarResult()
    with transaction.atomic():
        # 休業日
        in_range = Calendar.objects.filter(date__gte=today, date__lte=end)
        manual_closed = set(in_range.exclude(source=SOURCE).values_list("date", flat=True))
        existing = {c.date: c for c in in_range.filter(source=SOURCE)}
        for d, reason in sorted(plan.closed.items()):
            if d < today or d in manual_closed:
                continue
            entry = existing.get(d)
            if entry is None:
                Calendar.objects.create(date=d, reason=reason, is_temporary=True, source=SOURCE)
                result.closed_added.append(d)
            elif entry.reason != reason:
                entry.reason = reason
                entry.save(update_fields=["reason"])
        for d, entry in existing.items():
            if d not in plan.closed:
                entry.delete()
                result.closed_removed.append(d)

        # 営業時間の変更日（日付ごとに1件。手動登録の日はそのまま）
        existing_h = {h.date: h for h in SpecialHours.objects.filter(date__gte=today, date__lte=end)}
        regular = (store.open_time, store.close_time)
        for d, (open_t, close_t) in sorted(plan.hours.items()):
            if d < today:
                continue
            entry = existing_h.get(d)
            if entry is not None and entry.source != SOURCE:
                continue
            if (open_t, close_t) == regular:
                if entry is not None:
                    entry.delete()
                    result.hours_changed.append(d)
                continue
            if entry is None:
                SpecialHours.objects.create(date=d, open_time=open_t, close_time=close_t, source=SOURCE)
                result.hours_changed.append(d)
            elif (entry.open_time, entry.close_time) != (open_t, close_t):
                entry.open_time, entry.close_time = open_t, close_t
                entry.save(update_fields=["open_time", "close_time"])
                result.hours_changed.append(d)
        for d, entry in existing_h.items():
            if entry.source == SOURCE and d not in plan.hours:
                entry.delete()
                result.hours_changed.append(d)

        # お知らせ（取り込み範囲の分は毎回作り直す）
        ScheduleNews.objects.filter(source=SOURCE, date__gte=today - timedelta(days=PAST_DAYS)).delete()
        ScheduleNews.objects.bulk_create(
            ScheduleNews(date=first, end_date=last, title=title, source=SOURCE) for first, last, title in plan.news
        )
        result.news_count = len(plan.news)

    if result.closed_added:
        result.closed_conflicts = list(
            Reservation.objects.filter(date__in=result.closed_added, status__in=ACTIVE_STATUSES).order_by(
                "date", "time_slot"
            )
        )
    for d in sorted(set(result.hours_changed)):
        valid = {t.strftime("%H:%M") for t in generate_time_slots(store, d)}
        for r in Reservation.objects.filter(date=d, status__in=ACTIVE_STATUSES).order_by("time_slot"):
            if r.time_slot.strftime("%H:%M") not in valid:
                result.hours_conflicts.append(r)
    return result


def _notify(store, result: StoreCalendarResult) -> None:
    """休業・営業時間変更で困る予約があれば管理者 Discord に知らせる（お客様情報は載せない）。"""
    from sakapansite.notifications import send_discord

    lines: list[str] = []
    if result.closed_conflicts:
        lines.append("■ お休みにした日に、すでにご予約があります")
        for r in result.closed_conflicts:
            lines.append(f"・{r.date:%m/%d} {r.time_slot:%H:%M} {r.get_reservation_type_display()} {r.guests}名（{r.booking_code}）")
    if result.hours_conflicts:
        lines.append("■ 営業時間を変えた日に、営業時間外になったご予約があります")
        for r in result.hours_conflicts:
            lines.append(f"・{r.date:%m/%d} {r.time_slot:%H:%M} {r.get_reservation_type_display()} {r.guests}名（{r.booking_code}）")
    if not lines:
        return
    lines += ["", "お客様へのご連絡をお願いします。お名前・連絡先は予約用のGoogleカレンダーの予定をご確認ください。"]
    try:
        send_discord(f"【{store.store_name}】営業日カレンダーの変更で影響する予約があります（要対応）", "\n".join(lines), event="alert")
    except Exception as exc:
        logger.error("Discord store-calendar notification failed: %s", type(exc).__name__)


def sync_store_calendar(*, dry_run: bool = False) -> tuple[Plan, StoreCalendarResult | None]:
    from sakapansite.models import StoreSettings

    if not is_enabled():
        raise RuntimeError("STORE_SCHEDULE_CALENDAR_ID / GOOGLE_SERVICE_ACCOUNT_FILE が設定されていません")
    today = timezone.localdate()
    start, end = today - timedelta(days=PAST_DAYS), today + timedelta(days=HORIZON_DAYS)
    plan = build_plan(fetch_events(start, end), start, end)
    if dry_run:
        return plan, None
    store = StoreSettings.get_solo()
    result = apply_plan(plan, store, today, end)
    _notify(store, result)
    return plan, result


def reminder_text(year: int, month: int) -> tuple[str, str]:
    """カレンダー発行日の前日に送る予告（来月分として今登録されている予定も添える）。"""
    import calendar as pycal

    first = date(year, month, 1)
    last = date(year, month, pycal.monthrange(year, month)[1])
    wd = "月火水木金土日"
    closed = [d for d in Calendar.objects.filter(date__gte=first, date__lte=last).values_list("date", flat=True)]
    hours = list(SpecialHours.objects.filter(date__gte=first, date__lte=last).order_by("date"))
    lines = [
        "明日がカレンダー発行日です。",
        f"まだ来月の予定を入れていない場合は、明日朝{IMAGE_DEADLINE}までにGoogleカレンダー「さかぱん営業日」に入れてください。",
        "",
        f"■ 現在登録されている{month}月の予定",
        "お休み: " + ("、".join(f"{d.day}（{wd[d.weekday()]}）" for d in sorted(set(closed))) or "なし"),
        "営業時間の変更: "
        + ("、".join(f"{h.date.day}（{wd[h.date.weekday()]}）{h.open_time:%H:%M}〜{h.close_time:%H:%M}" for h in hours) or "なし"),
        "※ この一覧は今朝7時の取り込み時点のものです。",
    ]
    return f"【さかぱん cafe】明日は{month}月の営業日カレンダー発行日です", "\n".join(lines)
