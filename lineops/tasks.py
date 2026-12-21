"""定期処理から呼ぶ: 店主が未対応のものの見張りと、お客様情報の期限切れ削除。

■ 未対応の見張り（開発者の Discord へ。お客様の名前・連絡先は書かない）
  - 営業時間中に届いたもの: 届いてから1時間たっても未対応なら
  - 営業時間外に届いたもの: 次の 10:00 か 20:00 にまとめて
    （ただし次の開店から1時間たつ方が早ければ、そちら）
  お客様から返事・メッセージ・キャンセルのお願いが届いたときも、届いた時刻から同じように数える。
  保留にしてお客様の返事を待っている間は知らせない。1件につき1回だけ知らせる。

■ 削除（1日1回）
  - 予約のお客様の連絡先: 予約日の翌日に削除。Google カレンダーの説明欄のお客様情報も消す
  - お断り・キャンセルになった予約の連絡先: すぐに削除
  - お問い合わせ: 30日たったら削除（返信・対応不要にしたものはその場で削除済み）
  - LINE の操作の途中経過: 期限（24時間）が切れたら削除
"""
from __future__ import annotations

import logging
from datetime import datetime, time, timedelta

from django.utils import timezone

from .models import Conversation, Inquiry, ReservationContact

logger = logging.getLogger(__name__)

STALE_AFTER = timedelta(hours=1)
BATCH_TIMES = (time(10, 0), time(20, 0))
INQUIRY_KEEP = timedelta(days=30)
PURGE_LIMIT = 50  # 1日に Google カレンダーを書き換える件数の上限


def _open_window(d, store):
    """その日の営業時間 (開店, 閉店) の aware datetime。休みなら None。"""
    from calendarapp.services import get_hours_for_date, is_closed_date

    if is_closed_date(d, store)[0]:
        return None
    open_t, close_t, _ = get_hours_for_date(d, store)
    tz = timezone.get_current_timezone()
    return (
        timezone.make_aware(datetime.combine(d, open_t), tz),
        timezone.make_aware(datetime.combine(d, close_t), tz),
    )


def due_at(created, store) -> datetime:
    """この時刻を過ぎても未対応なら知らせる。"""
    created = timezone.localtime(created)
    window = _open_window(created.date(), store)
    if window and window[0] <= created < window[1]:
        return created + STALE_AFTER
    tz = timezone.get_current_timezone()
    candidates = []
    for offset in range(2):
        d = created.date() + timedelta(days=offset)
        for t in BATCH_TIMES:
            at = timezone.make_aware(datetime.combine(d, t), tz)
            if at > created:
                candidates.append(at)
    for offset in range(15):
        w = _open_window(created.date() + timedelta(days=offset), store)
        if w and w[0] > created:
            candidates.append(w[0] + STALE_AFTER)
            break
    return min(candidates)


def stale_items(now=None) -> list[tuple[object, str]]:
    from sakapansite.models import StoreSettings

    now = now or timezone.now()
    store = StoreSettings.get_solo()
    found = []
    from django.db.models import Q

    contacts = ReservationContact.objects.filter(
        Q(reservation__status="received", held_at__isnull=True) | Q(customer_waiting_at__isnull=False, reservation__status__in=("received", "confirmed")),
        stale_alerted_at__isnull=True,
    ).select_related("reservation")
    for c in contacts:
        r = c.reservation
        since = c.customer_waiting_at or r.created_at
        if due_at(since, store) <= now:
            what = {"cancel": "お客様からのキャンセルのお願い", "message": "お客様からの連絡"}.get(c.customer_request, "予約")
            found.append(
                (c, f"・{what} {r.booking_code}（{r.date:%m/%d} {r.time_slot:%H:%M} {r.get_reservation_type_display()}）"
                    f" 届いた時刻 {timezone.localtime(since):%m/%d %H:%M}")
            )
    for q in Inquiry.objects.filter(stale_alerted_at__isnull=True, status=Inquiry.STATUS_OPEN).only("id", "created_at", "stale_alerted_at"):
        if due_at(q.created_at, store) <= now:
            found.append((q, f"・お問い合わせ（受信 {timezone.localtime(q.created_at):%m/%d %H:%M}）"))
    return found


def check_stale(now=None) -> int:
    """未対応のものがあれば開発者の Discord にまとめて1回送る。送った件数を返す。"""
    from .notify import _dev_alert

    now = now or timezone.now()
    items = stale_items(now)
    if not items:
        return 0
    _dev_alert(
        f"店主が未対応のものが {len(items)} 件あります（要確認）",
        "\n".join(text for _, text in items)
        + "\n\n管理専用LINE で「受ける／お断りする」「返信する」が押されていません。店主に声をかけるか、代わりに対応してください。",
    )
    for obj, _ in items:
        type(obj).objects.filter(pk=obj.pk).update(stale_alerted_at=now)
    return len(items)


def purge(today=None) -> dict:
    """期限が来たお客様情報を消す。件数を返す（ログ用。中身は書かない）。"""
    from calendarapp.google_calendar import purge_customer
    from calendarapp.models import Reservation

    from .notify import is_test_name

    today = today or timezone.localdate()
    now = timezone.now()
    counts = {"contacts": 0, "calendar": 0, "inquiries": 0, "conversations": 0, "tests": 0}

    counts["contacts"] += ReservationContact.objects.filter(reservation__status__in=("cancelled", "rejected")).delete()[0]

    past = Reservation.objects.filter(date__lt=today, customer_purged=False).order_by("date")[:PURGE_LIMIT]
    for r in past:
        contact = ReservationContact.objects.filter(reservation=r).first()
        if contact and is_test_name(contact.name):
            # テスト予約は、お名前が消えると普通の予約と見分けられなくなるので、予約ごと消す
            try:
                if r.google_event_id:
                    from calendarapp.google_calendar import sync_reservation

                    r.status = "cancelled"  # 「取り消し」として扱わせて、Google カレンダーの予定を消す
                    sync_reservation(r)
            except Exception as exc:
                logger.error("calendar delete failed for test %s: %s", r.booking_code, type(exc).__name__)
                continue  # 次の日にもう一度試す
            Reservation.objects.filter(pk=r.pk).delete()
            counts["tests"] += 1
            continue
        counts["contacts"] += ReservationContact.objects.filter(reservation=r).delete()[0]
        try:
            if r.status in ("received", "confirmed") and purge_customer(r) == "purged":
                counts["calendar"] += 1
        except Exception as exc:
            logger.error("calendar purge failed for %s: %s", r.booking_code, type(exc).__name__)
            continue  # 次の日にもう一度試す
        Reservation.objects.filter(pk=r.pk).update(customer_purged=True)

    counts["inquiries"] = Inquiry.objects.filter(created_at__lt=now - INQUIRY_KEEP).delete()[0]
    counts["conversations"] = Conversation.objects.filter(expires_at__lt=now).delete()[0]
    return counts
