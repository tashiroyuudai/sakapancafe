from datetime import date, datetime, time, timedelta
import re
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from sakapansite.models import Menu, StoreSettings
from sakapansite.notifications import discord_enabled, notify_staff
from sakapansite.sanitize import clean_line, clean_text, discord_escape
from sakapansite.security import (
    check_rate_limit,
    get_client_ip,
    verify_honeypot,
    verify_turnstile,
)
from .models import Calendar, PickupItem, Reservation, SpecialHours

ACTIVE_RESERVATION_STATUSES = ("received", "confirmed")
PHONE_RE = re.compile(r"^[0-9+\-()\s]{8,20}$")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def is_closed_date(target_date: date, store_settings: StoreSettings) -> tuple[bool, str]:
    closed_weekdays = store_settings.get_closed_weekday_set()
    if target_date.weekday() in closed_weekdays:
        return True, "定休日"
    holiday = Calendar.objects.filter(date=target_date).first()
    if holiday:
        return True, holiday.reason or "休業日"
    return False, ""


def get_hours_for_date(target_date: date | None, store_settings: StoreSettings) -> tuple[time, time, bool]:
    """その日の (開店, 閉店, 通常と違うか)。「営業時間の変更日」があればそちらを優先する。"""
    if target_date is not None:
        special = SpecialHours.objects.filter(date=target_date).first()
        if special:
            return special.open_time, special.close_time, True
    return store_settings.open_time, store_settings.close_time, False


def generate_time_slots(store_settings: StoreSettings, target_date: date | None = None) -> list[time]:
    """予約できる時間枠。営業時間外の枠は作らない。

    最終受付は「閉店時間 − (通常の閉店時間 − 最終予約受付枠)」。
    例: 通常 17:00 閉店・最終 16:30 なら、15:00 閉店の日は 14:30 が最終枠になる。
    """
    interval = max(10, int(store_settings.slot_interval_minutes or 30))
    open_t, close_t, _ = get_hours_for_date(target_date, store_settings)
    gap = max(0, _minutes(store_settings.close_time) - _minutes(store_settings.last_reservation_time))
    end_minutes = _minutes(close_t) - gap

    slots: list[time] = []
    cur = _minutes(open_t)
    while cur <= end_minutes:
        slots.append(time(cur // 60, cur % 60))
        cur += interval
    return slots


def get_closed_dates_in_range(store_settings: StoreSettings, start_date: date, end_date: date) -> list[dict]:
    closed_weekdays = store_settings.get_closed_weekday_set()
    calendar_map = {
        c.date: (c.reason or "休業日")
        for c in Calendar.objects.filter(date__gte=start_date, date__lte=end_date)
    }
    items = []
    cur = start_date
    while cur <= end_date:
        if cur in calendar_map:
            items.append({"date": cur.isoformat(), "reason": calendar_map[cur]})
        elif cur.weekday() in closed_weekdays:
            items.append({"date": cur.isoformat(), "reason": "定休日"})
        cur += timedelta(days=1)
    return items


def _minutes(t: time) -> int:
    return t.hour * 60 + t.minute


def get_seat_occupancy(target_date: date, store_settings: StoreSettings) -> dict[str, dict]:
    """各時間枠ごとに「その時点でお店にいる予定の人数・組数」を返す。

    席予約は seat_stay_minutes の間お席を使うものとして数える（例: 60分なら 11:00 の予約は
    11:00 / 11:30 の枠の両方に計上）。
    """
    stay = max(1, int(store_settings.seat_stay_minutes or 60))
    reservations = list(
        Reservation.objects.filter(
            date=target_date,
            reservation_type="seat",
            status__in=ACTIVE_RESERVATION_STATUSES,
        ).values_list("time_slot", "guests", "seating_preference")
    )
    occupancy: dict[str, dict] = {}
    for slot_time in generate_time_slots(store_settings, target_date):
        t = _minutes(slot_time)
        entry = {"seats": 0, "table": 0, "counter": 0, "groups": 0}
        for start, guests, pref in reservations:
            s0 = _minutes(start)
            if s0 <= t < s0 + stay:
                qty = int(guests or 0)
                entry["seats"] += qty
                entry["groups"] += 1
                if pref == "table":
                    entry["table"] += qty
                elif pref == "counter":
                    entry["counter"] += qty
        occupancy[slot_time.strftime("%H:%M")] = entry
    return occupancy


def get_seat_slot_stats(target_date: date, store_settings: StoreSettings) -> dict[str, dict]:
    """新しく予約を入れたときに滞在が重なる全時間枠のうち、最も混んでいる時点の利用状況を返す。

    例: 60分滞在・30分間隔なら、11:00 の残席は 11:00 と 11:30 の混雑の大きい方で決まる。
    """
    stay = max(1, int(store_settings.seat_stay_minutes or 60))
    occupancy = get_seat_occupancy(target_date, store_settings)
    slots = generate_time_slots(store_settings, target_date)
    result: dict[str, dict] = {}
    for slot_time in slots:
        start = _minutes(slot_time)
        window = [
            occupancy[s.strftime("%H:%M")]
            for s in slots
            if start <= _minutes(s) < start + stay
        ]
        result[slot_time.strftime("%H:%M")] = {
            key: max(w[key] for w in window) for key in ("seats", "table", "counter", "groups")
        }
    return result


def get_pickup_item_stats(target_date: date) -> dict[int, dict]:
    used_rows = (
        PickupItem.objects.filter(
            reservation__date=target_date,
            reservation__reservation_type="pickup",
            reservation__status__in=ACTIVE_RESERVATION_STATUSES,
        )
        .values("menu_item_id")
        .annotate(total_qty=Sum("quantity"))
    )
    used_map = {row["menu_item_id"]: int(row["total_qty"] or 0) for row in used_rows}

    result: dict[int, dict] = {}
    for menu in Menu.objects.filter(is_available=True, is_pickup_eligible=True):
        used = used_map.get(menu.id, 0)
        limit = menu.daily_pickup_limit
        remaining = max(0, limit - used) if limit is not None else None
        is_sold_out = bool(menu.is_sold_out or (remaining is not None and remaining <= 0))
        result[menu.id] = {
            "id": menu.id,
            "title": menu.title,
            "display_price": menu.display_price,
            "used": used,
            "limit": limit,
            "remaining": remaining,
            "is_sold_out": is_sold_out,
        }
    return result


def get_day_availability(target_date: date, store_settings: StoreSettings) -> dict:
    now = timezone.localtime()
    today = now.date()
    max_date = today + timedelta(days=int(store_settings.max_advance_days or 30))

    if target_date < today:
        return {
            "date": target_date.isoformat(),
            "is_open": False,
            "closed_reason": "過去の日付は選択できません。",
            "slots": [],
            "pickup_items": [],
        }
    if target_date > max_date:
        return {
            "date": target_date.isoformat(),
            "is_open": False,
            "closed_reason": f"{store_settings.max_advance_days}日先以降の日付は選択できません。",
            "slots": [],
            "pickup_items": [],
        }

    closed, closed_reason = is_closed_date(target_date, store_settings)
    if closed:
        return {
            "date": target_date.isoformat(),
            "is_open": False,
            "closed_reason": f"この日は{closed_reason}のためご予約を受け付けておりません。",
            "slots": [],
            "pickup_items": [],
        }

    cutoff_dt = now + timedelta(hours=int(store_settings.reservation_cutoff_hours or 0))
    slot_stats = get_seat_slot_stats(target_date, store_settings)
    tz = timezone.get_current_timezone()

    open_t, close_t, is_special = get_hours_for_date(target_date, store_settings)
    slots = []
    for slot_time in generate_time_slots(store_settings, target_date):
        slot_str = slot_time.strftime("%H:%M")
        slot_dt = timezone.make_aware(datetime.combine(target_date, slot_time), tz)
        past_cutoff = slot_dt < cutoff_dt

        stats = slot_stats.get(slot_str, {"seats": 0, "table": 0, "counter": 0, "groups": 0})
        remaining_seats = max(0, int(store_settings.slot_max_seats) - stats["seats"])
        group_full = bool(
            store_settings.slot_max_groups and stats["groups"] >= store_settings.slot_max_groups
        )
        seat_available = (not past_cutoff) and remaining_seats > 0 and (not group_full)
        pickup_available = not past_cutoff

        reason = ""
        if past_cutoff:
            reason = "受付締切済み"
        elif remaining_seats <= 0 or group_full:
            reason = "満席"

        slots.append(
            {
                "time": slot_str,
                "seat_available": seat_available,
                "pickup_available": pickup_available,
                "remaining_seats": remaining_seats,
                "remaining_table": max(0, int(store_settings.seat_table_count) - stats["table"]),
                "remaining_counter": max(0, int(store_settings.seat_counter_count) - stats["counter"]),
                "reason": reason,
            }
        )

    pickup_items = list(get_pickup_item_stats(target_date).values())
    return {
        "date": target_date.isoformat(),
        "is_open": True,
        "closed_reason": "",
        "hours": f"{open_t:%H:%M}〜{close_t:%H:%M}",
        "hours_note": f"この日は営業時間が {open_t:%H:%M}〜{close_t:%H:%M} です。" if is_special else "",
        "slots": slots,
        "pickup_items": pickup_items,
    }


def validate_and_create_reservation(
    data: dict,
    store_settings: StoreSettings,
    request,
) -> tuple[Reservation | None, dict[str, str], str]:
    errors: dict[str, str] = {}

    if not verify_honeypot(data):
        return None, {"_form": "不正な送信が検出されました。"}, ""
    if not check_rate_limit(request, "reservation", limit=10, window_seconds=600):
        return None, {"_form": "短時間に連続した送信が行われました。しばらく時間を置いてからお試しください。"}, ""
    if not verify_turnstile(str(data.get("cf_turnstile_response", "") or ""), get_client_ip(request)):
        return None, {"_form": "送信ボタンの上にある確認（ロボットではないことのチェック）が終わってから、もう一度送信してください。"}, ""

    res_type = str(data.get("reservation_type", "seat")).strip()
    if res_type not in {"seat", "pickup"}:
        errors["reservation_type"] = "予約種別が正しくありません。"
    elif res_type == "seat" and not store_settings.seat_reservation_enabled:
        errors["_form"] = "現在、席予約のWeb受付を一時停止しております。"
    elif res_type == "pickup" and not store_settings.pickup_reservation_enabled:
        errors["_form"] = "現在、商品受け取り予約のWeb受付を一時停止しております。"

    date_str = str(data.get("date", "")).strip()[:10]
    time_str = str(data.get("time_slot", "")).strip()[:5]
    # お客様情報は整形・無害化してから使う。DB には暗号化して保存し、予約日の翌日に消す
    name = clean_line(data.get("name"), 80)
    phone = clean_line(data.get("phone"), 20)
    email = clean_line(data.get("email"), 254)
    note = clean_text(data.get("note"), 1000)

    parsed_date = None
    if not date_str:
        errors["date"] = "日付を選択してください。"
    else:
        try:
            parsed_date = date.fromisoformat(date_str)
        except ValueError:
            errors["date"] = "日付の形式が正しくありません。"

    parsed_time = None
    if not time_str:
        errors["time_slot"] = "時間を選択してください。"
    else:
        try:
            parsed_time = datetime.strptime(time_str, "%H:%M").time()
        except ValueError:
            errors["time_slot"] = "時間の形式が正しくありません。"

    if not name:
        errors["name"] = "お名前を入力してください。"
    elif len(name) > 80:
        errors["name"] = "お名前は80文字以内で入力してください。"

    # 連絡はメールで行うため、電話番号は任意（入力された場合だけ形式を確認）
    if phone and not PHONE_RE.match(phone):
        errors["phone"] = "電話番号は数字・ハイフン等で8〜20文字以内で入力してください。"

    if not email:
        errors["email"] = "メールアドレスを入力してください。"
    elif email and (len(email) > 254 or not EMAIL_RE.match(email)):
        errors["email"] = "有効なメールアドレス形式で入力してください。"

    if len(note) > 1000:
        errors["note"] = "備考は1000文字以内で入力してください。"

    party_size = 1
    seating_pref = "any"
    requested_items: list[tuple[int, int]] = []

    if res_type == "seat":
        try:
            party_size = int(data.get("guests", 1))
        except (TypeError, ValueError):
            party_size = 0
        if party_size < 1 or party_size > store_settings.seat_total:
            errors["guests"] = f"人数は1〜{store_settings.seat_total}名の範囲で指定してください。"
        seating_pref = str(data.get("seating_preference", "any")).strip()
        if seating_pref not in {"any", "table", "counter"}:
            seating_pref = "any"

    # 商品: 受け取り予約は1点以上必須、席予約は「ご注文希望」として任意
    raw_items = data.get("items") or []
    merged: dict[int, int] = {}
    if isinstance(raw_items, list):
        for item in raw_items[:50]:
            try:
                menu_id = int(item.get("menu_id"))
                qty = int(item.get("quantity", 0))
            except (TypeError, ValueError, AttributeError):
                continue
            if 0 < qty <= 99:
                merged[menu_id] = merged.get(menu_id, 0) + qty
    requested_items = list(merged.items())
    if res_type == "pickup" and not requested_items:
        errors["items"] = "受け取り希望の商品を1点以上選択してください。"

    if errors:
        return None, errors, ""

    assert parsed_date is not None and parsed_time is not None

    with transaction.atomic():
        # 同時に送信された予約で席数を超えないよう、受付処理を1件ずつ順番に行う
        StoreSettings.objects.select_for_update().filter(pk=store_settings.pk).first()
        day_info = get_day_availability(parsed_date, store_settings)
        if not day_info["is_open"]:
            return None, {"date": day_info["closed_reason"]}, ""

        slot_match = next((s for s in day_info["slots"] if s["time"] == parsed_time.strftime("%H:%M")), None)
        if slot_match is None:
            return None, {"time_slot": "営業時間外の時間は選択できません。"}, ""

        selected_menus: list[tuple[Menu, int]] = []
        if res_type == "seat":
            if not slot_match["seat_available"]:
                return None, {"time_slot": f"選択された時間帯は受付できません（{slot_match['reason']}）。"}, ""
            if party_size > slot_match["remaining_seats"]:
                return None, {
                    "guests": f"この時間帯の残り受付可能人数は{slot_match['remaining_seats']}名までです。"
                }, ""
            if seating_pref == "table" and party_size > slot_match["remaining_table"]:
                return None, {
                    "seating_preference": f"この時間帯のテーブル席残数は{slot_match['remaining_table']}席です。"
                }, ""
            if seating_pref == "counter" and party_size > slot_match["remaining_counter"]:
                return None, {
                    "seating_preference": f"この時間帯のカウンター席残数は{slot_match['remaining_counter']}席です。"
                }, ""
            # 席予約のご注文希望は店舗側で在庫を確保するため、売り切れ・上限判定は行わない
            for menu_id, qty in requested_items:
                menu_obj = Menu.objects.filter(id=menu_id, is_available=True, is_pickup_eligible=True).first()
                if not menu_obj:
                    return None, {"items": "ご注文希望の中に現在受付対象外の商品が含まれています。"}, ""
                selected_menus.append((menu_obj, qty))
        else:
            if not slot_match["pickup_available"]:
                return None, {"time_slot": f"選択された時間帯は受付できません（{slot_match['reason']}）。"}, ""
            pickup_stats = get_pickup_item_stats(parsed_date)
            for menu_id, qty in requested_items:
                menu_obj = Menu.objects.filter(
                    id=menu_id,
                    is_available=True,
                    is_pickup_eligible=True,
                ).first()
                if not menu_obj:
                    return None, {"items": "選択された商品の中に現在受付対象外の商品が含まれています。"}, ""
                stat = pickup_stats.get(menu_id)
                if not stat or stat["is_sold_out"]:
                    return None, {"items": f"「{menu_obj.title}」は売り切れまたは本日の上限に達しています。"}, ""
                if stat["remaining"] is not None and qty > stat["remaining"]:
                    return None, {
                        "items": f"「{menu_obj.title}」の本日の残り受付可能数は{stat['remaining']}点までです。"
                    }, ""
                selected_menus.append((menu_obj, qty))

        initial_status = "received" if store_settings.require_store_confirmation else "confirmed"
        reservation = Reservation.objects.create(
            reservation_type=res_type,
            date=parsed_date,
            time_slot=parsed_time,
            guests=party_size if res_type == "seat" else sum(q for _, q in selected_menus),
            seating_preference=seating_pref,
            status=initial_status,
        )

        items_summary_lines = []
        if selected_menus:
            for menu_obj, qty in selected_menus:
                PickupItem.objects.create(
                    reservation=reservation,
                    menu_item=menu_obj,
                    item_name_snapshot=menu_obj.title,
                    unit_price_snapshot=menu_obj.price,
                    quantity=qty,
                )
                price_label = f"{menu_obj.display_price}・税込" if menu_obj.price is not None else menu_obj.display_price
                items_summary_lines.append(f"・{menu_obj.title} × {qty}（{price_label}）")

        from lineops.models import ReservationContact

        ReservationContact.objects.create(reservation=reservation, name=name, email=email, phone=phone, note=note)

    type_label = reservation.get_reservation_type_display()
    esc = discord_escape
    detail_lines = [
        f"予約番号: {reservation.booking_code}",
        f"種別: {type_label}",
        f"日時: {reservation.date:%Y-%m-%d} {reservation.time_slot:%H:%M}",
        f"お名前: {esc(name)} 様",
        f"電話番号: {esc(phone) or '未入力'}",
        f"メール: {esc(email)}",
    ]
    if res_type == "seat":
        detail_lines.append(f"人数: {reservation.guests}名（{reservation.get_seating_preference_display()}）")
        if items_summary_lines:
            detail_lines.append("ご注文希望:")
            detail_lines.extend(items_summary_lines)
        else:
            detail_lines.append("ご注文希望: なし（席のみ）")
    else:
        detail_lines.append("受取商品:")
        detail_lines.extend(items_summary_lines)
    if note:
        # 備考は自由入力なので引用ブロックにして、店舗側の文面と区別できるようにする
        detail_lines.append("備考（お客様の入力）:")
        detail_lines.extend(f"> {esc(line)}" for line in note.split("\n"))

    subject = f"【{store_settings.store_name}】新しい{type_label}（{reservation.booking_code}）"
    # まず管理専用LINE（店主）へ。届けられなかったとき（店主が未登録・無料枠切れ等）は Discord へ
    from lineops.flow import reservation_buttons
    from lineops.notify import is_test_name, push, tell_discord_sent

    # LINE は Discord 向けの記号の無害化が不要なので、お客様の入力をそのまま並べる
    plain = [
        f"予約番号: {reservation.booking_code}",
        f"日時: {reservation.date:%Y-%m-%d} {reservation.time_slot:%H:%M}",
        f"お名前: {name} 様",
        f"メール: {email}",
        f"電話番号: {phone or '未入力'}",
    ]
    plain += [ln for ln in detail_lines[6:] if not ln.startswith("> ") and ln != "備考（お客様の入力）:"]
    if note:
        plain += ["備考:", note]
    line_text = f"新しい{type_label}が入りました。\n\n" + "\n".join(plain)
    messages = [{"type": "text", "text": line_text[:5000]}]
    if reservation.status == "received":
        messages.append(reservation_buttons(reservation.pk, has_note=bool(note)))  # 受ける／お断りする（／確認する）
    if push(messages, test_only=is_test_name(name)):
        notif_status = "sent"
        when = f"{reservation.date.month}/{reservation.date.day} {reservation.time_slot:%H:%M}〜"
        kind = f"{reservation.guests}名の予約" if res_type == "seat" else "持ち帰りの予約"
        summary = [
            f"予約番号: {reservation.booking_code}",
            "状態: " + ("確認待ち（店主の返事待ち）" if reservation.status == "received" else "確定"),
            "※ お名前・連絡先は載せていません",
        ]
        tell_discord_sent(f"{when} {kind}が入りました", summary, test_only=is_test_name(name), event="reservation")
    else:
        notif_status = notify_staff(subject, "\n".join(detail_lines), event="reservation")

    # 店舗の Google カレンダーに予定を登録（お客様情報は予定の説明欄にだけ残る）
    from .google_calendar import is_enabled as calendar_enabled, safe_sync_reservation

    customer = {"name": name, "phone": phone, "email": email, "note": note}
    calendar_status = safe_sync_reservation(reservation, store_settings, customer)
    del customer

    delivered = notif_status == "sent" or calendar_status == "created"
    configured = discord_enabled() or calendar_enabled()
    if configured and not delivered:
        # お客様情報がどこにも届かなかった予約は、連絡が取れず席だけ埋まってしまうので取り消す
        reservation.delete()
        return None, {
            "_form": "通信エラーのため予約を受け付けられませんでした。お手数ですが、時間をおいて再度お試しください。"
        }, ""

    reservation.notification_status = notif_status if notif_status != "disabled" else "demo"
    reservation.save(update_fields=["notification_status"])
    _send_receipt_mail(reservation, name, email, note, store_settings)
    if not configured:
        return reservation, {}, "現在は通知先が未設定のため、店舗への通知は行われていません（テスト環境）。"
    return reservation, {}, "店舗へ通知を送信しました。"


def _send_receipt_mail(reservation: Reservation, name: str, email: str, note: str, store_settings: StoreSettings) -> None:
    """お申し込み直後のお客様へのメール（確認待ちなら「受け付けました」、即確定なら「確定しました」）。"""
    from lineops import mail

    if not mail.mail_enabled():
        return
    from lineops.customer_reply import reply_url
    from lineops.models import ReservationContact

    contact = ReservationContact.objects.filter(reservation=reservation).first()
    url = reply_url(contact) if contact else ""
    if reservation.status == "received":
        subject, body = mail.received_mail(reservation, name, note, store_settings, url)
    else:
        subject, body = mail.confirmed_mail(reservation, name, note, store_settings, url=url)
    mail.send(email, subject, body)
