"""段階3: 店主の「休み・営業時間の変更」画面のテスト（Google カレンダーは偽物に差し替え）。"""
import json
from datetime import date, time, timedelta
from unittest import mock

from django.core import signing
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone

from calendarapp.models import Reservation
from lineops import owner_calendar as oc
from lineops.models import LineUser
from sakapansite.models import StoreSettings

CAL = override_settings(
    STORE_SCHEDULE_CALENDAR_ID="cal@example.com",
    GOOGLE_SERVICE_ACCOUNT_FILE="/nonexistent.json",
    DISCORD_WEBHOOK_URL="",
)


class FakeResp:
    def __init__(self, status=200, data=None):
        self.status_code = status
        self._data = data or {}

    def json(self):
        return self._data

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


class FakeSession:
    def __init__(self):
        self.deleted, self.created = [], []

    def delete(self, url, timeout=None):
        self.deleted.append(url.rsplit("/", 1)[1])
        return FakeResp(204)

    def post(self, url, json=None, timeout=None):
        self.created.append(json)
        return FakeResp(200, {"id": "new"})


def allday(eid, d, title, days=1, **extra):
    return {"id": eid, "summary": title, "start": {"date": d.isoformat()}, "end": {"date": (d + timedelta(days=days)).isoformat()}, **extra}


@CAL
class OwnerCalendarTests(TestCase):
    def setUp(self):
        cache.clear()
        self.store = StoreSettings.get_solo()
        self.user = LineUser.objects.create(user_id="Uowner", role=LineUser.ROLE_OWNER)
        self.token = signing.dumps({"u": self.user.pk}, salt=oc.SALT, compress=True)
        self.events = []
        self.session = FakeSession()
        closed = self.store.get_closed_weekday_set()
        d = timezone.localdate() + timedelta(days=3)
        while d.weekday() in closed:
            d += timedelta(days=1)
        self.day = d
        for target, kwargs in (
            ("lineops.owner_calendar._fetch", {"side_effect": lambda first, last: list(self.events)}),
            ("lineops.owner_calendar._session", {"return_value": self.session}),
            ("lineops.owner_calendar._reflect", {"return_value": True}),
            ("lineops.owner_calendar._tell_developer", {}),
        ):
            p = mock.patch(target, **kwargs)
            setattr(self, "m" + target.rsplit(".", 1)[1], p.start())
        self.addCleanup(mock.patch.stopall)

    def post(self, token=None, **data):
        return self.client.post(
            "/line/calendar/api/day",
            data=json.dumps({"date": self.day.isoformat(), **data}),
            content_type="application/json",
            HTTP_X_OWNER_TOKEN=self.token if token is None else token,
        )

    def test_page_is_private(self):
        res = self.client.get("/line/calendar/")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res["X-Robots-Tag"], "noindex, nofollow")
        self.assertEqual(res["Referrer-Policy"], "no-referrer")

    def test_token_required(self):
        self.assertEqual(self.client.get("/line/calendar/api/month").status_code, 401)
        self.assertEqual(self.post(token="bad").status_code, 401)
        self.user.is_active = False
        self.user.save()
        self.assertEqual(self.post(action="closed").status_code, 401)

    def test_expired_token(self):
        with mock.patch.object(oc, "TOKEN_AGE", -1):
            self.assertEqual(self.post(action="closed").status_code, 401)

    def test_month_view(self):
        self.events = [allday("a", self.day, "休み"), allday("b", self.day + timedelta(days=1), "営業時間 12:00〜15:00")]
        res = self.client.get(f"/line/calendar/api/month?ym={self.day.year}-{self.day.month}", HTTP_X_OWNER_TOKEN=self.token)
        self.assertEqual(res.status_code, 200)
        days = {d["date"]: d for d in res.json()["days"]}
        self.assertEqual(days[self.day.isoformat()]["status"], "closed")
        nxt = (self.day + timedelta(days=1)).isoformat()
        if nxt in days:
            self.assertIn(days[nxt]["status"], ("hours", "regular"))

    def test_month_out_of_range(self):
        res = self.client.get("/line/calendar/api/month?ym=2000-1", HTTP_X_OWNER_TOKEN=self.token)
        self.assertEqual(res.status_code, 400)

    def test_close_day_replaces_hours_event(self):
        self.events = [allday("old", self.day, "営業時間 12:00〜15:00"), allday("news", self.day, "新商品発売")]
        res = self.post(action="closed")
        self.assertTrue(res.json()["ok"], res.content)
        self.assertEqual(self.session.deleted, ["old"])  # お知らせは消さない
        self.assertEqual(self.session.created[0]["summary"], "休み")
        self.assertEqual(self.session.created[0]["start"], {"date": self.day.isoformat()})
        self.m_tell_developer.assert_called_once()

    def test_set_hours_and_back_to_regular(self):
        res = self.post(action="hours", open="12:00", close="15:00")
        self.assertTrue(res.json()["ok"], res.content)
        self.assertEqual(self.session.created[0]["summary"], "営業時間 12:00〜15:00")
        self.events = [allday("h", self.day, "営業時間 12:00〜15:00")]
        res = self.post(action="regular")
        self.assertTrue(res.json()["ok"])
        self.assertEqual(self.session.deleted, ["h"])
        self.assertEqual(len(self.session.created), 1)

    def test_invalid_hours(self):
        for o, c in (("15:00", "12:00"), ("12:15", "15:00"), ("3:00", "15:00"), ("x", "15:00")):
            self.assertEqual(self.post(action="hours", open=o, close=c).status_code, 400)
        self.assertEqual(self.session.created, [])

    def test_reservation_needs_confirmation(self):
        Reservation.objects.create(date=self.day, time_slot=time(14, 0), status="confirmed")
        res = self.post(action="hours", open="11:00", close="13:00")
        self.assertIn("1 件", res.json()["confirm"])
        self.assertEqual(self.session.created, [])
        res = self.post(action="hours", open="11:00", close="13:00", confirm=True)
        self.assertTrue(res.json()["ok"])
        self.assertIn("1 件", res.json()["message"])
        self.assertEqual(self.post(action="hours", open="11:00", close="17:00").json().get("confirm"), None)

    def test_multi_day_and_past_are_locked(self):
        self.events = [allday("long", self.day - timedelta(days=1), "休み", days=3)]
        res = self.post(action="regular")
        self.assertEqual(res.status_code, 409)
        self.assertEqual(self.session.deleted, [])
        self.day = timezone.localdate() - timedelta(days=1)
        self.assertEqual(self.post(action="closed").status_code, 400)

    def test_regular_closed_weekday(self):
        closed = self.store.get_closed_weekday_set()
        if not closed:
            self.skipTest("定休日の設定なし")
        d = self.day
        while d.weekday() not in closed:
            d += timedelta(days=1)
        self.day = d
        self.assertEqual(self.post(action="closed").status_code, 409)

    def test_link_message_url_has_token_in_fragment(self):
        url = oc.link_message(self.user)["template"]["actions"][0]["uri"]
        self.assertIn("/line/calendar/#t=", url)
        self.assertNotIn("?", url)
