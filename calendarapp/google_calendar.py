"""予約を店舗の Google カレンダーに登録・更新・削除する。

認証はサービスアカウント（サーバー専用の Google アカウント）を使う。
お店の Google カレンダーの「特定のユーザーとの共有」にサービスアカウントのメールアドレスを
「予定の変更権限」で追加しておくこと。

設定（環境変数）:
- GOOGLE_CALENDAR_ID: 予定を入れるカレンダーの ID（カレンダーの設定 →「カレンダーの統合」に表示）
- GOOGLE_SERVICE_ACCOUNT_FILE: サービスアカウントの鍵（JSON）ファイルのパス
未設定の場合は何もしない。
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from urllib.parse import quote

from django.conf import settings
from django.utils import timezone

logger = logging.getLogger(__name__)

SCOPES = ["https://www.googleapis.com/auth/calendar.events"]
API_BASE = "https://www.googleapis.com/calendar/v3/calendars"
INACTIVE_STATUSES = ("cancelled", "rejected")

TITLE_SEAT_WITH_ORDER = "席予約（メニュー指定あり）"
TITLE_SEAT_ONLY = "席のみ予約"
TITLE_PICKUP = "持ち帰り予約"


def is_enabled() -> bool:
    return bool(
        getattr(settings, "GOOGLE_CALENDAR_ID", "") and getattr(settings, "GOOGLE_SERVICE_ACCOUNT_FILE", "")
    )


def _session():
    # google-auth は Google カレンダー連携を使うときだけ読み込む
    from google.auth.transport.requests import AuthorizedSession
    from google.oauth2 import service_account

    credentials = service_account.Credentials.from_service_account_file(
        settings.GOOGLE_SERVICE_ACCOUNT_FILE, scopes=SCOPES
    )
    return AuthorizedSession(credentials)


def _events_url(event_id: str = "") -> str:
    url = f"{API_BASE}/{quote(settings.GOOGLE_CALENDAR_ID, safe='')}/events"
    return f"{url}/{quote(event_id, safe='')}" if event_id else url


def event_title(reservation) -> str:
    if reservation.reservation_type == "pickup":
        return TITLE_PICKUP
    return TITLE_SEAT_WITH_ORDER if reservation.items.exists() else TITLE_SEAT_ONLY


# この見出しより下は「お客様情報」。DB には保存していないため、予定を更新するときは
# Google カレンダー上の既存の説明欄からこの部分を引き継ぐ。
CUSTOMER_MARKER = "――― お客様情報 ―――"
CUSTOMER_MISSING = "（お客様情報はこの予定に記録がありません。Discord の受付通知をご確認ください）"
CUSTOMER_PURGED = "（お客様情報は削除済み）"


def customer_block(customer: dict | None) -> str:
    """お客様情報の部分（受付時にだけ作られる。値はカレンダー向けに無害化済みで渡す）。"""
    if not customer:
        return CUSTOMER_MISSING
    from sakapansite.sanitize import calendar_escape as esc

    lines = [
        f"お名前: {esc(customer.get('name'))} 様",
        f"メール: {esc(customer.get('email'))}",
        f"電話番号: {esc(customer.get('phone')) or '未入力'}",
    ]
    if customer.get("note"):
        lines += ["備考:", esc(customer["note"])]
    return "\n".join(lines)


def extract_customer_block(description: str) -> str:
    if description and CUSTOMER_MARKER in description:
        return description.split(CUSTOMER_MARKER, 1)[1].strip("\n") or CUSTOMER_MISSING
    return CUSTOMER_MISSING


def event_description(reservation, customer_text: str = CUSTOMER_MISSING) -> str:
    lines = [
        f"予約番号: {reservation.booking_code}",
        f"ステータス: {reservation.get_status_display()}",
    ]
    items = list(reservation.items.all())
    if reservation.reservation_type == "seat":
        lines.append(f"人数: {reservation.guests}名（{reservation.get_seating_preference_display()}）")
        lines.append("ご注文希望:" if items else "ご注文希望: なし（席のみ）")
    else:
        lines.append("受取商品:")
    total = 0
    for item in items:
        price = item.unit_price_snapshot
        if price is not None:
            total += price * item.quantity
            lines.append(f"・{item.item_name_snapshot} × {item.quantity}（{price:,}円・税込）")
        else:
            lines.append(f"・{item.item_name_snapshot} × {item.quantity}")
    if total:
        lines.append(f"参考合計: {total:,}円（税込）")
    lines += [f"受付日時: {timezone.localtime(reservation.created_at):%Y-%m-%d %H:%M}", "", CUSTOMER_MARKER, customer_text]
    return "\n".join(lines)


def build_event(reservation, store, customer_text: str = CUSTOMER_MISSING) -> dict:
    tz = timezone.get_current_timezone()
    start = timezone.make_aware(datetime.combine(reservation.date, reservation.time_slot), tz)
    if reservation.reservation_type == "seat":
        minutes = int(store.seat_stay_minutes or 60)
    else:
        minutes = int(store.slot_interval_minutes or 30)
    end = start + timedelta(minutes=minutes)
    tz_name = str(tz)
    return {
        "summary": event_title(reservation),
        "description": event_description(reservation, customer_text),
        "start": {"dateTime": start.isoformat(), "timeZone": tz_name},
        "end": {"dateTime": end.isoformat(), "timeZone": tz_name},
        # 予約番号で後から特定できるようにしておく
        "extendedProperties": {"private": {"booking_code": reservation.booking_code}},
    }


def sync_reservation(reservation, store=None, customer: dict | None = None) -> str:
    """予約の状態に合わせて Google カレンダーの予定を作成・更新・削除する。

    customer: 受付直後だけ渡されるお客様情報（DB には無いので、更新時は既存の予定から引き継ぐ）。
    戻り値: "created" / "updated" / "deleted" / "skipped"
    失敗時は例外を送出する（呼び出し側で記録・通知する）。
    """
    if not is_enabled():
        return "skipped"
    if store is None:
        from sakapansite.models import StoreSettings

        store = StoreSettings.get_solo()

    session = _session()
    if reservation.status in INACTIVE_STATUSES:
        if not reservation.google_event_id:
            return "skipped"
        res = session.delete(_events_url(reservation.google_event_id), timeout=10)
        if res.status_code not in (200, 204, 404, 410):  # 既に消されている場合も成功扱い
            res.raise_for_status()
        type(reservation).objects.filter(pk=reservation.pk).update(google_event_id="")
        reservation.google_event_id = ""
        return "deleted"

    customer_text = customer_block(customer) if customer else CUSTOMER_MISSING
    if reservation.google_event_id:
        current = session.get(_events_url(reservation.google_event_id), timeout=10)
        if current.status_code not in (404, 410):
            current.raise_for_status()
            if not customer:
                customer_text = extract_customer_block(current.json().get("description", ""))
            body = build_event(reservation, store, customer_text)
            res = session.put(_events_url(reservation.google_event_id), json=body, timeout=10)
            res.raise_for_status()
            return "updated"
        # カレンダー側で予定が削除されていた場合は作り直す
    body = build_event(reservation, store, customer_text)
    res = session.post(_events_url(), json=body, timeout=10)
    res.raise_for_status()
    event_id = str(res.json()["id"])
    type(reservation).objects.filter(pk=reservation.pk).update(google_event_id=event_id)
    reservation.google_event_id = event_id
    return "created"


def purge_customer(reservation, store=None) -> str:
    """予定の説明欄からお客様情報を消す（予約日の翌日に呼ぶ）。戻り値: "purged" / "skipped"。失敗は例外。"""
    if not is_enabled() or not reservation.google_event_id:
        return "skipped"
    session = _session()
    current = session.get(_events_url(reservation.google_event_id), timeout=10)
    if current.status_code in (404, 410):
        return "skipped"
    current.raise_for_status()
    body = current.json()
    body["description"] = event_description(reservation, CUSTOMER_PURGED)
    res = session.put(_events_url(reservation.google_event_id), json=body, timeout=10)
    res.raise_for_status()
    return "purged"


def safe_sync_reservation(reservation, store=None, customer: dict | None = None) -> str:
    """予約受付や管理画面の保存を止めないよう、失敗してもログと Discord 通知にとどめる。"""
    try:
        return sync_reservation(reservation, store, customer)
    except Exception as exc:
        # ログにはお客様情報を書かない（予約番号と例外の種類のみ）
        logger.error("Google Calendar sync failed for %s: %s", reservation.booking_code, type(exc).__name__)
        try:
            from sakapansite.notifications import send_discord

            send_discord(
                "Googleカレンダーへの予約登録に失敗しました（要確認）",
                f"予約番号: {reservation.booking_code}\n"
                f"日時: {reservation.date:%Y-%m-%d} {reservation.time_slot:%H:%M}\n\n"
                "お客様情報は直前の受付通知をご確認ください。"
                "管理画面で予約を開いて保存し直すと、再登録を試みます。",
                event="alert",
            )
        except Exception:
            logger.error("Discord alert for calendar failure also failed")
        return "failed"
