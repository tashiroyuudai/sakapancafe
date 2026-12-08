"""管理専用LINE で見せる予約の一覧（朝の「本日の予約」と「予約確認」）。

お名前は暗号化して保存している連絡先から。無ければ Google カレンダーの予定（説明欄）から読み取る。
読み取れないときは予約番号だけを出す。
"""
from __future__ import annotations

import logging
import re
from datetime import date, timedelta

from django.utils import timezone

from calendarapp.models import Reservation

logger = logging.getLogger(__name__)

ACTIVE = ("received", "confirmed")
WEEKDAYS_JA = "月火水木金土日"
NAME_RE = re.compile(r"お名前:\s*(.+?)\s*様")


def _names(reservations: list[Reservation]) -> dict[int, str]:
    from calendarapp import google_calendar as gc

    from .models import ReservationContact

    # まず暗号化して保存している連絡先から。無い予約（古い予約）だけ Google カレンダーから読む
    names: dict[int, str] = {
        c.reservation_id: c.name[:40]
        for c in ReservationContact.objects.filter(reservation__in=reservations)
        if c.name
    }
    reservations = [r for r in reservations if r.pk not in names]
    if not reservations or not gc.is_enabled():
        return names
    try:
        session = gc._session()
    except Exception as exc:
        logger.error("calendar session failed: %s", type(exc).__name__)
        return names
    for r in reservations:
        if not r.google_event_id:
            continue
        try:
            res = session.get(gc._events_url(r.google_event_id), timeout=10)
            if res.status_code == 200:
                m = NAME_RE.search(res.json().get("description", ""))
                if m:
                    names[r.pk] = m.group(1)[:40]
        except Exception as exc:
            logger.error("calendar read failed: %s", type(exc).__name__)
    return names


def _line(r: Reservation, name: str) -> str:
    who = f"{name} 様" if name else f"予約番号 {r.booking_code}"
    if r.reservation_type == "seat":
        detail = f"{r.guests}名"
        items = list(r.items.all())
        if items:
            detail += "・" + "、".join(f"{i.item_name_snapshot}×{i.quantity}" for i in items)
    else:
        detail = "持ち帰り：" + "、".join(f"{i.item_name_snapshot}×{i.quantity}" for i in r.items.all())
    mark = "（確認待ち）" if r.status == "received" else ""
    return f"・{r.time_slot:%H:%M} {who}　{detail}{mark}"


def _day_label(d: date) -> str:
    return f"{d.month}月{d.day}日（{WEEKDAYS_JA[d.weekday()]}）"


def listing(start: date, end: date) -> list[tuple[date, list[str]]]:
    rs = list(
        Reservation.objects.filter(date__gte=start, date__lte=end, status__in=ACTIVE)
        .prefetch_related("items")
        .order_by("date", "time_slot")
    )
    names = _names(rs)
    days: list[tuple[date, list[str]]] = []
    for r in rs:
        if not days or days[-1][0] != r.date:
            days.append((r.date, []))
        days[-1][1].append(_line(r, names.get(r.pk, "")))
    return days


def today_text(today: date | None = None) -> str | None:
    """本日の予約（なければ None＝送らない）。"""
    today = today or timezone.localdate()
    days = listing(today, today)
    if not days:
        return None
    lines = days[0][1]
    return f"おはようございます。本日 {_day_label(today)} の予約は {len(lines)} 件です。\n\n" + "\n".join(lines)


def upcoming_text(days_ahead: int = 7, today: date | None = None) -> str:
    today = today or timezone.localdate()
    days = listing(today, today + timedelta(days=days_ahead))
    if not days:
        return f"今日から{days_ahead}日間の予約はありません。"
    parts = [f"今日から{days_ahead}日間の予約です。"]
    for d, lines in days:
        parts.append(f"\n■ {_day_label(d)}\n" + "\n".join(lines))
    return "\n".join(parts)
