from datetime import date, time, timedelta
from unittest import mock

from django.test import TestCase, override_settings
from django.utils import timezone

from calendarapp.models import PickupItem, Reservation
from lineops import line_api, notify
from lineops.models import LineState, LineUser
from lineops.reservations import today_text, upcoming_text
from sakapansite.models import Category, Menu


class FakeResp:
    def __init__(self, status=200, data=None):
        self.status_code = status
        self._data = data or {}

    def json(self):
        return self._data

    def raise_for_status(self):
        if self.status_code >= 400:
            raise notify.requests.HTTPError(str(self.status_code))


@override_settings(LINE_CHANNEL_SECRET="s", LINE_CHANNEL_ACCESS_TOKEN="t", DISCORD_WEBHOOK_URL="")
class PushTests(TestCase):
    def setUp(self):
        LineUser.objects.create(user_id="Uowner", role=LineUser.ROLE_OWNER)
        LineUser.objects.create(user_id="Udev", role=LineUser.ROLE_DEVELOPER)
        self.sent = []

        def fake_post(url, headers=None, json=None, timeout=None):
            self.sent.append(json["to"])
            return FakeResp(200)

        self.used = 0

        def fake_get(url, headers=None, timeout=None):
            if url.endswith("/quota"):
                return FakeResp(200, {"type": "limited", "value": 200})
            return FakeResp(200, {"totalUsage": self.used})

        p1 = mock.patch("lineops.notify.requests.post", side_effect=fake_post)
        p2 = mock.patch("lineops.notify.requests.get", side_effect=fake_get)
        p1.start()
        p2.start()
        self.addCleanup(mock.patch.stopall)

    def test_owner_only_normally(self):
        self.assertTrue(notify.push_text("hi"))
        self.assertEqual(self.sent, ["Uowner"])

    def test_developer_added_in_test_mode(self):
        line_api.set_test_mode(True)
        self.assertTrue(notify.push_text("hi"))
        self.assertEqual(sorted(self.sent), ["Udev", "Uowner"])

    def test_test_name_goes_to_developer_only(self):
        self.assertTrue(notify.is_test_name("ﾃｽﾄ 太郎"))
        self.assertTrue(notify.push_text("hi", test_only=True))
        self.assertEqual(self.sent, ["Udev"])

    def test_quota_exhausted_falls_back(self):
        self.used = 200
        with mock.patch("lineops.notify._dev_alert") as alert:
            self.assertFalse(notify.push_text("hi"))
        alert.assert_called_once()
        self.assertEqual(self.sent, [])

    def test_no_owner_goes_to_developer(self):
        LineUser.objects.filter(role=LineUser.ROLE_OWNER).update(is_active=False)
        self.assertTrue(notify.push_text("hi"))
        self.assertEqual(self.sent, ["Udev"])

    def test_blocked_owner_goes_to_developer(self):
        from lineops.webhook import handle_event

        ev = {"source": {"type": "user", "userId": "Uowner"}}
        with mock.patch("lineops.webhook._dev_alert") as alert, mock.patch("lineops.richmenu.link"):
            handle_event({**ev, "type": "unfollow"})
            self.assertIn("開発者の LINE に届けます", alert.call_args[0][1])
            self.assertTrue(notify.push_text("hi"))
            self.assertEqual(self.sent, ["Udev"])
            handle_event({**ev, "type": "follow", "replyToken": ""})
            self.assertIn("解除", alert.call_args[0][0])
        self.sent.clear()
        self.assertTrue(notify.push_text("hi"))
        self.assertEqual(self.sent, ["Uowner"])

    def test_nobody_registered_falls_back(self):
        LineUser.objects.all().update(is_active=False)
        self.assertFalse(notify.push_text("hi"))

    def test_quota_warning(self):
        self.used = 170
        self.assertIn("170 / 200", notify.quota_problem())
        self.used = 10
        self.assertIsNone(notify.quota_problem())


class ListingTests(TestCase):
    def test_today_and_upcoming(self):
        today = date(2026, 12, 10)
        Reservation.objects.create(date=today, time_slot=time(12, 0), guests=2, status="confirmed")
        r = Reservation.objects.create(date=today + timedelta(days=2), time_slot=time(13, 30), reservation_type="pickup", status="received")
        cat = Category.objects.create(category="サンド", sort_order=1)
        menu = Menu.objects.create(title="たまごサンド", category=cat, price=500)
        PickupItem.objects.create(reservation=r, menu_item=menu, item_name_snapshot="たまごサンド", quantity=2)
        Reservation.objects.create(date=today, time_slot=time(14, 0), status="cancelled")
        text = today_text(today)
        self.assertIn("1 件", text)
        self.assertIn("12:00", text)
        self.assertNotIn("14:00", text)
        up = upcoming_text(7, today)
        self.assertIn("たまごサンド×2", up)
        self.assertIn("（確認待ち）", up)
        self.assertIsNone(today_text(today + timedelta(days=1)))
