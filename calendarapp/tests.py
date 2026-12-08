import json
from datetime import timedelta
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from sakapansite.models import Category, Menu, StoreSettings
from .models import Calendar, PickupItem, Reservation

from django.test import override_settings

# テストでは本物の Google カレンダー / Discord / Places API に送らない（.env の設定を無効化）
NO_EXTERNAL = override_settings(
    GOOGLE_CALENDAR_ID="",
    GOOGLE_SERVICE_ACCOUNT_FILE="",
    DISCORD_WEBHOOK_URL="",
    GOOGLE_PLACES_API_KEY="",
    GOOGLE_PLACE_ID="",
    TURNSTILE_SITE_KEY="",
    TURNSTILE_SECRET_KEY="",
)



@NO_EXTERNAL
class ReservationApiTests(TestCase):
    def setUp(self):
        cache.clear()
        self.store = StoreSettings.get_solo()
        self.store.slot_max_seats = 6
        self.store.seat_table_count = 4
        self.store.seat_counter_count = 2
        self.store.save()

        self.cat = Category.objects.create(category="サンドイッチ", sort_order=1)
        self.menu_a = Menu.objects.create(
            title="ヘルシーサンド",
            category=self.cat,
            price=800,
            daily_pickup_limit=3,
        )
        self.menu_sold_out = Menu.objects.create(
            title="コロッケサンド",
            category=self.cat,
            price=800,
            is_sold_out=True,
        )

        self.open_date = timezone.localdate() + timedelta(days=3)
        self.closed_date = timezone.localdate() + timedelta(days=4)
        Calendar.objects.create(date=self.closed_date, reason="臨時休業テスト")

    def test_availability_blocks_closed_date(self):
        res = self.client.get(reverse("calendarapp:availability-api"), {"date": self.closed_date.isoformat()})
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertFalse(body["is_open"])
        self.assertIn("臨時休業テスト", body["closed_reason"])

    def test_seat_reservation_and_capacity_limit(self):
        payload = {
            "reservation_type": "seat",
            "date": self.open_date.isoformat(),
            "time_slot": "12:00",
            "guests": 4,
            "seating_preference": "table",
            "name": "甲府 花子",
            "phone": "090-1234-5678",
            "email": "hanako@example.com",
            "note": "窓際希望",
        }
        res = self.client.post(
            reverse("calendarapp:reservation-submit-api"),
            data=json.dumps(payload),
            content_type="application/json",
        )
        self.assertEqual(res.status_code, 201)
        body = res.json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["status"], "received")
        self.assertEqual(body["notification_status"], "demo")

        # Next booking for 3 more people in same slot exceeds slot_max_seats (6)
        payload["guests"] = 3
        payload["seating_preference"] = "any"
        res2 = self.client.post(
            reverse("calendarapp:reservation-submit-api"),
            data=json.dumps(payload),
            content_type="application/json",
        )
        self.assertEqual(res2.status_code, 400)
        self.assertIn("guests", res2.json()["errors"])

    def test_closed_date_reservation_rejected(self):
        payload = {
            "reservation_type": "seat",
            "date": self.closed_date.isoformat(),
            "time_slot": "12:00",
            "guests": 2,
            "name": "甲府 太郎",
            "phone": "090-0000-0000",
            "email": "t@example.com",
        }
        res = self.client.post(
            reverse("calendarapp:reservation-submit-api"),
            data=json.dumps(payload),
            content_type="application/json",
        )
        self.assertEqual(res.status_code, 400)
        self.assertIn("date", res.json()["errors"])

    def test_pickup_reservation_limits_and_sold_out(self):
        # Sold out item should fail
        bad_payload = {
            "reservation_type": "pickup",
            "date": self.open_date.isoformat(),
            "time_slot": "13:00",
            "items": [{"menu_id": self.menu_sold_out.id, "quantity": 1}],
            "name": "受取 テスト",
            "phone": "090-2222-3333",
            "email": "t@example.com",
        }
        res_bad = self.client.post(
            reverse("calendarapp:reservation-submit-api"),
            data=json.dumps(bad_payload),
            content_type="application/json",
        )
        self.assertEqual(res_bad.status_code, 400)

        # Valid item within limit (limit=3)
        ok_payload = {
            "reservation_type": "pickup",
            "date": self.open_date.isoformat(),
            "time_slot": "13:00",
            "items": [{"menu_id": self.menu_a.id, "quantity": 2}],
            "name": "受取 テスト",
            "phone": "090-2222-3333",
            "email": "t@example.com",
        }
        res_ok = self.client.post(
            reverse("calendarapp:reservation-submit-api"),
            data=json.dumps(ok_payload),
            content_type="application/json",
        )
        self.assertEqual(res_ok.status_code, 201)
        self.assertEqual(PickupItem.objects.count(), 1)
        self.assertEqual(Reservation.objects.filter(reservation_type="pickup").count(), 1)

        # 2 more exceeds daily limit of 3
        res_over = self.client.post(
            reverse("calendarapp:reservation-submit-api"),
            data=json.dumps(ok_payload),
            content_type="application/json",
        )
        self.assertEqual(res_over.status_code, 400)


@NO_EXTERNAL
class SeatCapacityAndOrderTests(TestCase):
    """滞在時間を考慮した席の上限・席予約の注文希望・営業時間外の受取禁止・Discord通知。"""

    def setUp(self):
        cache.clear()
        self.store = StoreSettings.get_solo()
        self.store.slot_max_seats = 6
        self.store.seat_stay_minutes = 60
        self.store.slot_interval_minutes = 30
        self.store.save()
        self.cat = Category.objects.create(category="サンドイッチ", sort_order=1)
        self.sold_out = Menu.objects.create(title="コロッケサンド", category=self.cat, price=800, is_sold_out=True)
        self.menu = Menu.objects.create(title="ヘルシーサンド", category=self.cat, price=800)
        self.day = timezone.localdate() + timedelta(days=3)

    def post(self, **overrides):
        payload = {
            "reservation_type": "seat",
            "date": self.day.isoformat(),
            "time_slot": "11:00",
            "guests": 4,
            "name": "甲府 花子",
            "phone": "090-1234-5678",
            "email": "t@example.com",
        }
        payload.update(overrides)
        return self.client.post(
            reverse("calendarapp:reservation-submit-api"),
            data=json.dumps(payload),
            content_type="application/json",
        )

    def test_overlapping_stay_counts_toward_capacity(self):
        self.assertEqual(self.post().status_code, 201)  # 11:00〜 4名
        # 11:30 は 11:00 の4名がまだ滞在中 → 残り2名
        res = self.post(time_slot="11:30", guests=3)
        self.assertEqual(res.status_code, 400)
        self.assertIn("guests", res.json()["errors"])
        # 12:00 は 11:00 の予約が退店済み → 受付可
        self.assertEqual(self.post(time_slot="12:00", guests=3).status_code, 201)

    def test_availability_marks_full_slots(self):
        self.post(guests=6)
        body = self.client.get(reverse("calendarapp:availability-api"), {"date": self.day.isoformat()}).json()
        slots = {s["time"]: s for s in body["slots"]}
        self.assertFalse(slots["11:00"]["seat_available"])
        self.assertFalse(slots["11:30"]["seat_available"])
        self.assertTrue(slots["12:00"]["seat_available"])
        # 席が満席でもテイクアウトの受取は可能
        self.assertTrue(slots["11:30"]["pickup_available"])

    def test_seat_only_without_items_is_allowed(self):
        res = self.post(items=[])
        self.assertEqual(res.status_code, 201)
        self.assertEqual(PickupItem.objects.count(), 0)

    def test_seat_order_wish_ignores_sold_out(self):
        res = self.post(items=[{"menu_id": self.sold_out.id, "quantity": 2}, {"menu_id": self.menu.id, "quantity": 1}])
        self.assertEqual(res.status_code, 201)
        reservation = Reservation.objects.get()
        self.assertEqual(reservation.guests, 4)  # 人数は注文数ではなく来店人数のまま
        self.assertEqual(reservation.items.count(), 2)

    def test_pickup_without_limit_and_out_of_hours_rejected(self):
        ok = self.post(reservation_type="pickup", time_slot="13:00", items=[{"menu_id": self.menu.id, "quantity": 30}])
        self.assertEqual(ok.status_code, 201)  # 上限なし
        late = self.post(reservation_type="pickup", time_slot="18:00", items=[{"menu_id": self.menu.id, "quantity": 1}])
        self.assertEqual(late.status_code, 400)
        self.assertIn("time_slot", late.json()["errors"])

    def test_discord_notification_sent(self):
        from unittest import mock
        from django.test import override_settings

        with override_settings(DISCORD_WEBHOOK_URL="https://discord.com/api/webhooks/1/x"), mock.patch(
            "sakapansite.notifications._post_json"
        ) as post_json:
            res = self.post(note="@everyone テスト")
        self.assertEqual(res.status_code, 201)
        self.assertEqual(res.json()["notification_status"], "sent")
        url, payload = post_json.call_args.args
        self.assertEqual(url, "https://discord.com/api/webhooks/1/x")
        self.assertEqual(payload["allowed_mentions"], {"parse": []})
        self.assertIn("ご注文希望: なし（席のみ）", payload["embeds"][0]["description"])


@NO_EXTERNAL
class GoogleHoursSyncTests(TestCase):
    def setUp(self):
        from datetime import date

        self.today = date(2026, 12, 7)  # 月曜

    def _period(self, d):
        gday = (d.weekday() + 1) % 7
        return {
            "open": {"day": gday, "hour": 11, "minute": 0, "date": {"year": d.year, "month": d.month, "day": d.day}},
            "close": {"day": gday, "hour": 17, "minute": 0, "date": {"year": d.year, "month": d.month, "day": d.day}},
        }

    def _data(self, closed_offsets):
        current = [self._period(self.today + timedelta(days=i)) for i in range(7) if i not in closed_offsets]
        # 通常は水曜(Google day=3)定休
        regular = [{"open": {"day": d, "hour": 11, "minute": 0}, "close": {"day": d, "hour": 17, "minute": 0}} for d in (0, 1, 2, 4, 5, 6)]
        return {"currentOpeningHours": {"periods": current}, "regularOpeningHours": {"periods": regular}}

    def test_compute_closed_dates(self):
        from calendarapp.google_hours import compute_closed_dates

        # offset 2 = 水曜（定休）, offset 4 = 金曜（臨時休業）
        closed = compute_closed_dates(self._data({2, 4}), self.today, 14)
        self.assertEqual(closed[self.today + timedelta(days=2)], "定休日")
        self.assertEqual(closed[self.today + timedelta(days=4)], "臨時休業")
        self.assertEqual(closed[self.today + timedelta(days=9)], "定休日")  # 翌週水曜は通常営業時間から
        self.assertNotIn(self.today, closed)

    def test_no_hours_registered_changes_nothing(self):
        from calendarapp.google_hours import compute_closed_dates

        self.assertIsNone(compute_closed_dates({}, self.today, 14))

    def test_apply_keeps_manual_and_reports_conflicts(self):
        from datetime import time
        from calendarapp.google_hours import apply_closed_dates

        manual_day = self.today + timedelta(days=1)
        Calendar.objects.create(date=manual_day, reason="手動の休業", source="manual")
        stale = Calendar.objects.create(date=self.today + timedelta(days=3), reason="臨時休業", source="google")
        friday = self.today + timedelta(days=4)
        Reservation.objects.create(date=friday, time_slot=time(12, 0))

        result = apply_closed_dates({manual_day: "臨時休業", friday: "臨時休業"}, self.today, 14)

        self.assertEqual(Calendar.objects.get(date=manual_day).source, "manual")  # 手動はそのまま
        self.assertFalse(Calendar.objects.filter(pk=stale.pk).exists())  # Google で営業に戻った日は解除
        self.assertEqual(Calendar.objects.get(date=friday).source, "google")
        self.assertEqual(result.added, [friday])
        self.assertEqual(len(result.conflicts), 1)


@NO_EXTERNAL
class GoogleCalendarSyncTests(TestCase):
    """予約 → Google カレンダー連携（通信部分はモックで差し替え）。"""

    def setUp(self):
        from unittest import mock

        cache.clear()
        self.store = StoreSettings.get_solo()
        self.store.seat_stay_minutes = 60
        self.store.slot_interval_minutes = 30
        self.store.save()
        cat = Category.objects.create(category="サンドイッチ", sort_order=1)
        self.menu = Menu.objects.create(title="ヘルシーサンド", category=cat, price=800)
        self.day = timezone.localdate() + timedelta(days=3)

        self.session = mock.MagicMock()
        self.session.post.return_value.status_code = 200
        self.session.post.return_value.json.return_value = {"id": "evt123"}
        self.session.put.return_value.status_code = 200
        self.session.get.return_value.status_code = 200
        self.session.delete.return_value.status_code = 204
        patcher_session = mock.patch("calendarapp.google_calendar._session", return_value=self.session)
        patcher_session.start()
        self.addCleanup(patcher_session.stop)
        from django.test import override_settings

        over = override_settings(GOOGLE_CALENDAR_ID="shop@group.calendar.google.com", GOOGLE_SERVICE_ACCOUNT_FILE="/x.json")
        over.enable()
        self.addCleanup(over.disable)

    def post(self, **overrides):
        payload = {
            "reservation_type": "seat",
            "date": self.day.isoformat(),
            "time_slot": "11:30",
            "guests": 2,
            "name": "甲府 花子",
            "phone": "090-1234-5678",
            "email": "t@example.com",
            "note": "窓際希望",
        }
        payload.update(overrides)
        return self.client.post(
            reverse("calendarapp:reservation-submit-api"), data=json.dumps(payload), content_type="application/json"
        )

    def sent_event(self):
        url = self.session.post.call_args.args[0]
        self.assertIn("shop%40group.calendar.google.com/events", url)
        return self.session.post.call_args.kwargs["json"]

    def test_seat_only_event(self):
        self.assertEqual(self.post().status_code, 201)
        event = self.sent_event()
        self.assertEqual(event["summary"], "席のみ予約")
        self.assertTrue(event["start"]["dateTime"].startswith(f"{self.day.isoformat()}T11:30:00"))
        self.assertTrue(event["end"]["dateTime"].startswith(f"{self.day.isoformat()}T12:30:00"))
        self.assertEqual(event["start"]["timeZone"], "Asia/Tokyo")
        self.assertIn("ご注文希望: なし（席のみ）", event["description"])
        self.assertIn("お名前: 甲府 花子 様", event["description"])
        self.assertIn("備考:\n窓際希望", event["description"])
        self.assertEqual(Reservation.objects.get().google_event_id, "evt123")

    def test_seat_with_order_event(self):
        self.post(items=[{"menu_id": self.menu.id, "quantity": 2}])
        event = self.sent_event()
        self.assertEqual(event["summary"], "席予約（メニュー指定あり）")
        self.assertIn("・ヘルシーサンド × 2（800円・税込）", event["description"])
        self.assertIn("参考合計: 1,600円（税込）", event["description"])

    def test_pickup_event(self):
        self.post(reservation_type="pickup", time_slot="13:00", items=[{"menu_id": self.menu.id, "quantity": 1}])
        event = self.sent_event()
        self.assertEqual(event["summary"], "持ち帰り予約")
        self.assertTrue(event["end"]["dateTime"].startswith(f"{self.day.isoformat()}T13:30:00"))
        self.assertIn("受取商品:", event["description"])

    def test_cancel_deletes_event(self):
        from calendarapp.google_calendar import sync_reservation

        self.post()
        reservation = Reservation.objects.get()
        reservation.status = "cancelled"
        reservation.save()
        self.assertEqual(sync_reservation(reservation), "deleted")
        self.assertIn("/events/evt123", self.session.delete.call_args.args[0])
        self.assertEqual(Reservation.objects.get().google_event_id, "")

    def test_calendar_failure_does_not_block_reservation(self):
        # カレンダーが失敗しても Discord に届いていれば受付は完了
        from unittest import mock

        self.session.post.side_effect = RuntimeError("network down")
        with override_settings(DISCORD_WEBHOOK_URL="https://discord.com/api/webhooks/1/x"), mock.patch(
            "sakapansite.notifications._post_json"
        ):
            res = self.post()
        self.assertEqual(res.status_code, 201)
        self.assertEqual(Reservation.objects.get().google_event_id, "")

    def test_both_channels_failing_rejects_reservation(self):
        self.session.post.side_effect = RuntimeError("network down")
        res = self.post()  # Discord 未設定 + カレンダー失敗 = お客様情報がどこにも届かない
        self.assertEqual(res.status_code, 400)
        self.assertEqual(Reservation.objects.count(), 0)
