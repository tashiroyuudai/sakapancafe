"""Google ビジネスプロフィールの営業時間から休業日を同期する。

Places API (New) の Place Details で次の2つを取得する。
- currentOpeningHours: 今日から7日分。臨時休業などの「特別営業時間」が反映される。
- regularOpeningHours: 通常の週間営業時間。8日目以降の判定に使う。

Google 上で営業していない日は、休業日カレンダー（Calendar, source="google"）に登録し、
予約を受け付けないようにする。手動登録の休業日には触れない。
"""
from __future__ import annotations

import json
import logging
import urllib.request
from dataclasses import dataclass, field
from datetime import date, time, timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .models import Calendar, Reservation, SpecialHours

logger = logging.getLogger(__name__)

PLACES_BASE = "https://places.googleapis.com/v1"
ACTIVE_STATUSES = ("received", "confirmed")
REASON_SPECIAL = "臨時休業"
REASON_REGULAR = "定休日"


def _request(url: str, api_key: str, field_mask: str, body: dict | None = None) -> dict:
    headers = {
        "X-Goog-Api-Key": api_key,
        "X-Goog-FieldMask": field_mask,
        "User-Agent": "sakapancafe-hours-sync/1.0",
    }
    data = None
    method = "GET"
    if body is not None:
        headers["Content-Type"] = "application/json; charset=utf-8"
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        method = "POST"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read().decode("utf-8"))


def find_place_candidates(api_key: str, query: str) -> list[dict]:
    """店名・住所から Place ID の候補を探す（初回設定用）。"""
    res = _request(
        f"{PLACES_BASE}/places:searchText",
        api_key,
        "places.id,places.displayName,places.formattedAddress",
        {"textQuery": query, "languageCode": "ja"},
    )
    return res.get("places", [])


def fetch_opening_hours(api_key: str, place_id: str) -> dict:
    return _request(
        f"{PLACES_BASE}/places/{place_id}?languageCode=ja",
        api_key,
        "currentOpeningHours,regularOpeningHours",
    )


def _google_weekday(d: date) -> int:
    """Google は 0=日曜〜6=土曜。Python の weekday() は 0=月曜。"""
    return (d.weekday() + 1) % 7


def _is_always_open(hours: dict) -> bool:
    periods = hours.get("periods") or []
    return len(periods) == 1 and "close" not in periods[0]


def compute_closed_dates(data: dict, today: date, horizon_days: int) -> dict[date, str] | None:
    """Google 上で営業していない日 → 理由 の辞書を返す。

    営業時間が Google に未登録の場合は None（判断できないので何も変更しない）。
    """
    current = data.get("currentOpeningHours") or {}
    regular = data.get("regularOpeningHours") or {}
    if not current.get("periods") and not regular.get("periods"):
        return None

    closed: dict[date, str] = {}
    regular_open_weekdays: set[int] = set()
    if regular.get("periods"):
        if _is_always_open(regular):
            regular_open_weekdays = set(range(7))
        else:
            regular_open_weekdays = {p["open"]["day"] for p in regular["periods"] if "open" in p}

    # 今日から7日間: 特別営業時間を含む currentOpeningHours で判定
    current_days = 7 if current.get("periods") else 0
    if current_days:
        if _is_always_open(current):
            open_dates = {today + timedelta(days=i) for i in range(current_days)}
        else:
            open_dates = set()
            for p in current["periods"]:
                d = (p.get("open") or {}).get("date")
                if d:
                    open_dates.add(date(d["year"], d["month"], d["day"]))
        for i in range(current_days):
            d = today + timedelta(days=i)
            if d not in open_dates:
                regular_open = not regular_open_weekdays or _google_weekday(d) in regular_open_weekdays
                closed[d] = REASON_SPECIAL if regular_open else REASON_REGULAR

    # 8日目以降: 通常の週間営業時間で判定（特別営業時間は Google 側で7日前から反映される）
    if regular_open_weekdays:
        for i in range(current_days, horizon_days + 1):
            d = today + timedelta(days=i)
            if _google_weekday(d) not in regular_open_weekdays:
                closed[d] = REASON_REGULAR
    return closed


def _hm(point: dict) -> time:
    return time(int(point.get("hour", 0)), int(point.get("minute", 0)))


def _span(periods: list[dict]) -> tuple[time, time] | None:
    """その日の営業時間帯（複数ある場合は最初の開店〜最後の閉店）。"""
    if not periods:
        return None
    opens = [_hm(p["open"]) for p in periods]
    closes = []
    for p in periods:
        close = p.get("close")
        if not close:
            return None  # 24時間営業などは判断しない
        # 日付をまたぐ場合（深夜営業）は 23:59 で打ち切る
        if close.get("day") != p["open"].get("day"):
            closes.append(time(23, 59))
        else:
            closes.append(_hm(close))
    return min(opens), max(closes)


def compute_day_hours(data: dict, today: date, horizon_days: int) -> dict[date, tuple[time, time]]:
    """Google 上の「営業する日 → (開店, 閉店)」を返す。

    今日から7日間は特別営業時間を含む currentOpeningHours、それ以降は通常の週間営業時間を使う。
    """
    current = data.get("currentOpeningHours") or {}
    regular = data.get("regularOpeningHours") or {}
    result: dict[date, tuple[time, time]] = {}

    current_days = 0
    if current.get("periods") and not _is_always_open(current):
        current_days = 7
        by_date: dict[date, list[dict]] = {}
        for p in current["periods"]:
            d = (p.get("open") or {}).get("date")
            if d:
                by_date.setdefault(date(d["year"], d["month"], d["day"]), []).append(p)
        for i in range(current_days):
            d = today + timedelta(days=i)
            span = _span(by_date.get(d, []))
            if span:
                result[d] = span

    if regular.get("periods") and not _is_always_open(regular):
        by_weekday: dict[int, list[dict]] = {}
        for p in regular["periods"]:
            if "open" in p:
                by_weekday.setdefault(p["open"]["day"], []).append(p)
        for i in range(current_days, horizon_days + 1):
            d = today + timedelta(days=i)
            span = _span(by_weekday.get(_google_weekday(d), []))
            if span:
                result[d] = span
    return result


@dataclass
class SyncResult:
    added: list[date] = field(default_factory=list)
    removed: list[date] = field(default_factory=list)
    conflicts: list[Reservation] = field(default_factory=list)
    hours_changed: list[date] = field(default_factory=list)
    hours_conflicts: list[Reservation] = field(default_factory=list)
    skipped_reason: str = ""


def apply_special_hours(
    day_hours: dict[date, tuple[time, time]], store, today: date, horizon_days: int
) -> tuple[list[date], list[Reservation]]:
    """いつもと営業時間が違う日を「営業時間の変更日」（source=google）に反映する。手動登録の日はそのまま。

    戻り値: (変更があった日, 新しい営業時間では受付時間外になってしまった予約)
    """
    from .services import generate_time_slots

    end = today + timedelta(days=horizon_days)
    changed: list[date] = []
    with transaction.atomic():
        existing = {h.date: h for h in SpecialHours.objects.filter(date__gte=today, date__lte=end)}
        for d, (open_t, close_t) in sorted(day_hours.items()):
            entry = existing.get(d)
            differs = (open_t, close_t) != (store.open_time, store.close_time)
            if entry and entry.source == "manual":
                continue
            if differs:
                if entry is None:
                    SpecialHours.objects.create(date=d, open_time=open_t, close_time=close_t, source="google")
                    changed.append(d)
                elif (entry.open_time, entry.close_time) != (open_t, close_t):
                    entry.open_time, entry.close_time = open_t, close_t
                    entry.save(update_fields=["open_time", "close_time"])
                    changed.append(d)
            elif entry is not None:
                entry.delete()  # 通常の営業時間に戻った
                changed.append(d)
        # Google 上で休業になった日・範囲外になった日の google 登録は消す（休業は Calendar 側で管理）
        for d, entry in existing.items():
            if entry.source == "google" and d not in day_hours:
                entry.delete()

    conflicts: list[Reservation] = []
    for d in changed:
        valid = {t.strftime("%H:%M") for t in generate_time_slots(store, d)}
        for r in Reservation.objects.filter(date=d, status__in=ACTIVE_STATUSES).order_by("time_slot"):
            if r.time_slot.strftime("%H:%M") not in valid:
                conflicts.append(r)
    return changed, conflicts


def apply_closed_dates(closed: dict[date, str], today: date, horizon_days: int) -> SyncResult:
    """Google 由来の休業日を Calendar に反映する。手動登録の日はそのまま残す。"""
    result = SyncResult()
    end = today + timedelta(days=horizon_days)
    with transaction.atomic():
        existing = {c.date: c for c in Calendar.objects.filter(date__gte=today, date__lte=end)}
        for d, reason in sorted(closed.items()):
            entry = existing.get(d)
            if entry is None:
                Calendar.objects.create(
                    date=d,
                    reason=reason,
                    is_temporary=(reason == REASON_SPECIAL),
                    source="google",
                )
                result.added.append(d)
            elif entry.source == "google" and entry.reason != reason:
                entry.reason = reason
                entry.is_temporary = reason == REASON_SPECIAL
                entry.save(update_fields=["reason", "is_temporary"])
        for d, entry in existing.items():
            if entry.source == "google" and d not in closed:
                entry.delete()
                result.removed.append(d)

    if result.added:
        result.conflicts = list(
            Reservation.objects.filter(date__in=result.added, status__in=ACTIVE_STATUSES).order_by(
                "date", "time_slot"
            )
        )
    return result


def sync_google_hours(*, horizon_days: int | None = None, dry_run: bool = False) -> SyncResult:
    api_key = getattr(settings, "GOOGLE_PLACES_API_KEY", "")
    place_id = getattr(settings, "GOOGLE_PLACE_ID", "")
    if not api_key or not place_id:
        return SyncResult(skipped_reason="GOOGLE_PLACES_API_KEY / GOOGLE_PLACE_ID が未設定のためスキップしました。")

    from sakapansite.models import StoreSettings

    store = StoreSettings.get_solo()
    horizon = horizon_days if horizon_days is not None else int(store.max_advance_days or 30)
    today = timezone.localdate()

    data = fetch_opening_hours(api_key, place_id)
    closed = compute_closed_dates(data, today, horizon)
    if closed is None:
        return SyncResult(skipped_reason="Google に営業時間が登録されていないため、休業日は変更しませんでした。")
    if dry_run:
        return SyncResult(added=sorted(closed))

    result = apply_closed_dates(closed, today, horizon)
    result.hours_changed, result.hours_conflicts = apply_special_hours(
        compute_day_hours(data, today, horizon), store, today, horizon
    )
    if result.conflicts:
        _notify_conflicts(store, result.conflicts)
    if result.hours_conflicts:
        _notify_hours_conflicts(store, result.hours_conflicts)
    return result


def _notify_conflicts(store, conflicts: list[Reservation]) -> None:
    """Google で休業になった日に既に予約がある場合、管理者 Discord に知らせる。"""
    from sakapansite.notifications import send_discord

    lines = ["Google の営業時間で休業になった日に、すでにご予約が入っています。お客様へのご連絡をお願いします。", ""]
    for r in conflicts:
        lines.append(
            f"・{r.date:%m/%d} {r.time_slot:%H:%M} {r.get_reservation_type_display()} "
            f"{r.guests}名（{r.booking_code}）※お名前・連絡先はGoogleカレンダーの予定をご確認ください"
        )
    try:
        send_discord(f"【{store.store_name}】休業日に予約があります（要対応）", "\n".join(lines), event="alert")
    except Exception as exc:  # 通知失敗で同期自体は止めない
        logger.exception("Discord conflict notification failed: %s", exc)


def _notify_hours_conflicts(store, conflicts: list[Reservation]) -> None:
    """Google で営業時間が変わり、受付時間外になってしまった予約を管理者 Discord に知らせる。"""
    from sakapansite.notifications import send_discord

    lines = ["Google の営業時間が変わり、営業時間外になったご予約があります。お客様へのご連絡をお願いします。", ""]
    for r in conflicts:
        hours = SpecialHours.objects.filter(date=r.date).first()
        hours_text = f"（この日の営業 {hours.open_time:%H:%M}〜{hours.close_time:%H:%M}）" if hours else ""
        lines.append(
            f"・{r.date:%m/%d} {r.time_slot:%H:%M} {r.get_reservation_type_display()} "
            f"{r.guests}名（{r.booking_code}）{hours_text}"
        )
    lines += ["", "※お名前・連絡先はGoogleカレンダーの予定をご確認ください"]
    try:
        send_discord(f"【{store.store_name}】営業時間外になった予約があります（要対応）", "\n".join(lines), event="alert")
    except Exception as exc:
        logger.error("Discord hours-conflict notification failed: %s", type(exc).__name__)
