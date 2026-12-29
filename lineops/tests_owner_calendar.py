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


@CAL
@override_settings(LINE_LOGIN_CHANNEL_ID="1234", LINE_LIFF_ID="1234-abcd")
class LiffSessionTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = LineUser.objects.create(user_id="Uowner", role=LineUser.ROLE_OWNER)

    def login(self, status=200, claims=None):
        resp = FakeResp(status, claims if claims is not None else {"aud": "1234", "sub": "Uowner"})
        with mock.patch("requests.post", return_value=resp) as post:
            res = self.client.post("/line/calendar/api/session", data=json.dumps({"id_token": "x"}), content_type="application/json")
        return res, post

    def test_registered_user_gets_token(self):
        res, post = self.login()
        self.assertEqual(res.status_code, 200)
        self.assertEqual(post.call_args.kwargs["data"]["client_id"], "1234")
        token = res.json()["token"]
        self.assertEqual(signing.loads(token, salt=oc.SALT)["u"], self.user.pk)

    def test_unknown_or_wrong_audience_is_rejected(self):
        self.assertEqual(self.login(claims={"aud": "1234", "sub": "Ustranger"})[0].status_code, 403)
        self.assertEqual(self.login(claims={"aud": "9999", "sub": "Uowner"})[0].status_code, 401)
        res = self.login(status=400)[0]
        self.assertEqual(res.status_code, 401)
        self.assertTrue(res.json()["relogin"])

    def test_page_allows_liff_sdk_only_when_configured(self):
        res = self.client.get("/line/calendar/")
        self.assertIn("https://static.line-scdn.net", res["Content-Security-Policy"])
        self.assertContains(res, 'data-liff-id="1234-abcd"')

    def test_richmenu_opens_liff_directly(self):
        from lineops import richmenu

        self.assertEqual(richmenu._action("カレンダー", "action=calendar"), {"type": "uri", "uri": "https://liff.line.me/1234-abcd"})
        self.assertEqual(richmenu._action("予約確認", "action=reservations")["uri"], "https://liff.line.me/1234-abcd?view=list")


@CAL
class ReservationDetailTests(TestCase):
    def setUp(self):
        from calendarapp.models import PickupItem
        from lineops.models import ReservationContact
        from sakapansite.models import Category, Menu

        cache.clear()
        self.user = LineUser.objects.create(user_id="Uowner", role=LineUser.ROLE_OWNER)
        self.token = signing.dumps({"u": self.user.pk}, salt=oc.SALT, compress=True)
        self.day = timezone.localdate() + timedelta(days=2)
        cat = Category.objects.create(category="パン", sort_order=1)
        bread = Menu.objects.create(title="塩パン", category=cat, price=200)
        sand = Menu.objects.create(title="たまごサンド", category=cat, price=500)
        a = Reservation.objects.create(date=self.day, time_slot=time(11, 0), reservation_type="pickup", guests=12, status="confirmed")
        PickupItem.objects.create(reservation=a, menu_item=bread, item_name_snapshot="塩パン", quantity=10)
        PickupItem.objects.create(reservation=a, menu_item=sand, item_name_snapshot="たまごサンド", quantity=2)
        ReservationContact.objects.create(reservation=a, name="甲府 花子", phone="090-1111-2222", note="10時半に伺うかも")
        b = Reservation.objects.create(date=self.day, time_slot=time(13, 0), guests=3, seating_preference="table", status="received")
        PickupItem.objects.create(reservation=b, menu_item=bread, item_name_snapshot="塩パン", quantity=3)
        Reservation.objects.create(date=self.day, time_slot=time(14, 0), status="cancelled")

    def get(self, url, token=None):
        return self.client.get(url, HTTP_X_OWNER_TOKEN=self.token if token is None else token)

    def test_detail_with_totals(self):
        res = self.get(f"/line/calendar/api/detail?date={self.day.isoformat()}")
        data = res.json()
        self.assertEqual(res["Cache-Control"].count("no-store"), 1)
        self.assertEqual([r["time"] for r in data["reservations"]], ["11:00", "13:00"])
        self.assertEqual(data["totals"], [{"name": "塩パン", "qty": 13}, {"name": "たまごサンド", "qty": 2}])
        first, second = data["reservations"]
        self.assertEqual((first["name"], first["phone"], first["note"]), ("甲府 花子", "090-1111-2222", "10時半に伺うかも"))
        self.assertIsNone(first["guests"])
        self.assertEqual((second["guests"], second["pending"], second["name"]), (3, True, ""))
        self.assertEqual(data["seat_guests"], 3)

    def test_upcoming_list(self):
        data = self.get("/line/calendar/api/upcoming").json()
        self.assertEqual(len(data["days"]), 1)
        day = data["days"][0]
        self.assertEqual((day["count"], day["items"], day["pending"], day["times"]), (2, 15, 1, ["11:00", "13:00"]))

    def test_requires_token(self):
        self.assertEqual(self.get(f"/line/calendar/api/detail?date={self.day.isoformat()}", token="bad").status_code, 401)
        self.assertEqual(self.get("/line/calendar/api/upcoming", token="").status_code, 401)
        self.assertEqual(self.get("/line/calendar/api/detail?date=2000-01-01").status_code, 400)


class ReservationEditTests(ReservationDetailTests):
    """店主が予約の中身（商品・数・人数・時間）とメモを直す。"""

    def post(self, body, token=None):
        return self.client.post(
            "/line/calendar/api/reservation", data=json.dumps(body), content_type="application/json",
            HTTP_X_OWNER_TOKEN=self.token if token is None else token,
        )

    def ids(self):
        from sakapansite.models import Menu

        a = Reservation.objects.get(time_slot=time(11, 0))
        b = Reservation.objects.get(time_slot=time(13, 0))
        return a, b, Menu.objects.get(title="塩パン"), Menu.objects.get(title="たまごサンド")

    def test_memo_saved_encrypted_and_shown(self):
        from django.db import connection

        from lineops.flow import reservation_summary

        a, *_ = self.ids()
        data = self.post({"id": a.pk, "memo": "卵アレルギーあり"}).json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["reservations"][0]["memo"], "卵アレルギーあり")
        with connection.cursor() as cur:
            cur.execute("SELECT memo FROM lineops_reservationcontact WHERE reservation_id=%s", [a.pk])
            self.assertNotIn("卵", cur.fetchone()[0])
        self.assertIn("店のメモ：卵アレルギーあり", reservation_summary(a, a.contact))

    def test_memo_without_contact_stays_out_of_queue(self):
        from lineops.flow import next_item
        from lineops.models import ReservationContact

        _, b, *_ = self.ids()
        self.assertTrue(self.post({"id": b.pk, "memo": "誕生日"}).json()["ok"])
        self.assertEqual(ReservationContact.objects.get(reservation=b).memo, "誕生日")
        self.assertIsNone(next_item(self.user))

    @mock.patch("calendarapp.google_calendar.safe_sync_reservation")
    def test_change_items_time(self, sync):
        a, _, bread, sand = self.ids()
        body = {"id": a.pk, "time": "12:00", "items": [{"menu_id": bread.pk, "qty": 4}, {"menu_id": sand.pk, "qty": 0}]}
        data = self.post(body).json()
        self.assertTrue(data["ok"], data)
        a.refresh_from_db()
        self.assertEqual((a.time_slot, a.guests), (time(12, 0), 4))
        self.assertEqual([(i.item_name_snapshot, i.quantity) for i in a.items.all()], [("塩パン", 4)])
        self.assertEqual(data["totals"], [{"name": "塩パン", "qty": 7}])
        sync.assert_called_once()

    @mock.patch("calendarapp.google_calendar.safe_sync_reservation")
    def test_add_item_and_guests_on_seat(self, sync):
        _, b, bread, sand = self.ids()
        body = {"id": b.pk, "time": "13:00", "guests": 4, "items": [{"menu_id": bread.pk, "qty": 3}, {"menu_id": sand.pk, "qty": 1}]}
        self.assertTrue(self.post(body).json()["ok"])
        b.refresh_from_db()
        self.assertEqual(b.guests, 4)
        added = b.items.get(menu_item=sand)
        self.assertEqual((added.item_name_snapshot, added.unit_price_snapshot, added.quantity), ("たまごサンド", 500, 1))

    @mock.patch("calendarapp.google_calendar.safe_sync_reservation")
    def test_rejects_bad_edits(self, sync):
        from calendarapp.models import PickupItem

        a, b, bread, sand = self.ids()
        sand.is_available = False
        sand.save()
        cases = [
            {"id": a.pk, "time": "11:00", "items": []},  # 持ち帰りで商品なし
            {"id": a.pk, "time": "03:00", "items": [{"menu_id": bread.pk, "qty": 1}]},  # 枠の外
            {"id": a.pk, "time": "11:00", "items": [{"menu_id": bread.pk, "qty": 100}]},
            {"id": b.pk, "time": "13:00", "items": [{"menu_id": sand.pk, "qty": 1}]},  # 受付対象外の商品を新しく追加
            {"id": b.pk, "time": "13:00", "guests": 0, "items": []},
        ]
        for body in cases:
            self.assertEqual(self.post(body).status_code, 400, body)
        self.assertEqual(self.post({"id": a.pk, "memo": "x"}, token="bad").status_code, 401)
        cancelled = Reservation.objects.get(status="cancelled")
        self.assertEqual(self.post({"id": cancelled.pk, "memo": "x"}).status_code, 404)
        past = Reservation.objects.create(date=timezone.localdate() - timedelta(days=1), time_slot=time(11, 0), status="confirmed")
        self.assertEqual(self.post({"id": past.pk, "memo": "x"}).status_code, 400)
        sync.assert_not_called()
        self.assertEqual(PickupItem.objects.filter(reservation=a).count(), 2)
        # いまの注文に入っている商品なら、受付対象外になっていても数は変えられる
        self.assertTrue(self.post({"id": a.pk, "time": "11:00", "items": [{"menu_id": sand.pk, "qty": 3}]}).json()["ok"])

    def test_menus_and_slots(self):
        menus = self.get("/line/calendar/api/menus").json()["menus"]
        self.assertTrue({"塩パン", "たまごサンド"} <= {m["title"] for m in menus})
        slots = self.get(f"/line/calendar/api/slots?date={self.day.isoformat()}").json()
        self.assertIn("11:00", slots["slots"])


class HideTestReservationTests(TestCase):
    """お名前が「テスト」で始まる予約は、店主の画面には出さない（開発者には出す）。"""

    setUp_base = ReservationDetailTests.setUp
    get = ReservationDetailTests.get

    def setUp(self):
        self.setUp_base()
        a = Reservation.objects.get(time_slot=time(11, 0))
        a.contact.name = "テスト 花子"
        a.contact.save()
        self.dev = LineUser.objects.create(user_id="Udev", role=LineUser.ROLE_DEVELOPER)
        self.dev_token = signing.dumps({"u": self.dev.pk}, salt=oc.SALT, compress=True)

    def test_owner_does_not_see_tests(self):
        url = f"/line/calendar/api/detail?date={self.day.isoformat()}"
        owner = self.get(url).json()
        self.assertEqual([r["time"] for r in owner["reservations"]], ["13:00"])
        self.assertEqual(owner["totals"], [{"name": "塩パン", "qty": 3}])
        dev = self.get(url, token=self.dev_token).json()
        self.assertEqual(len(dev["reservations"]), 2)
        self.assertEqual(self.get("/line/calendar/api/upcoming").json()["days"][0]["count"], 1)
        self.assertEqual(self.get("/line/calendar/api/upcoming", token=self.dev_token).json()["days"][0]["count"], 2)
        counts = {x["date"]: x["reservations"] for x in oc.month_days(self.day.year, self.day.month, events=[])}
        self.assertEqual(counts[self.day.isoformat()], 1)



class InquiryHistoryTests(TestCase):
    def setUp(self):
        from lineops.models import Inquiry

        cache.clear()
        self.owner = LineUser.objects.create(user_id="Uowner", role=LineUser.ROLE_OWNER)
        self.dev = LineUser.objects.create(user_id="Udev", role=LineUser.ROLE_DEVELOPER)
        Inquiry.objects.create(name="山田", email="y@example.com", message="駐車場は？", status="replied",
                               handled_at=timezone.now(), handled_by=self.owner, reply="建物の駐車場をどうぞ。")
        Inquiry.objects.create(name="鈴木", email="s@example.com", message="営業中？")

    def get(self, user):
        token = signing.dumps({"u": user.pk}, salt=oc.SALT, compress=True)
        return self.client.get("/line/calendar/api/inquiries", HTTP_X_OWNER_TOKEN=token)

    def test_developer_only(self):
        self.assertEqual(self.get(self.owner).status_code, 403)
        data = self.get(self.dev).json()
        self.assertEqual([q["status"] for q in data["inquiries"]], ["open", "replied"])
        replied = data["inquiries"][1]
        self.assertEqual((replied["name"], replied["message"], replied["handled_by"]), ("山田", "駐車場は？", "店主"))
        self.assertIn("建物の駐車場をどうぞ。", replied["mail"]["body"])


class IssueImageTests(TestCase):
    def setUp(self):
        cache.clear()
        self.owner = LineUser.objects.create(user_id="Uowner", role=LineUser.ROLE_OWNER)
        self.token = signing.dumps({"u": self.owner.pk}, salt=oc.SALT, compress=True)

    def post(self, body):
        return self.client.post("/line/calendar/api/issue-image", data=json.dumps(body), content_type="application/json",
                                HTTP_X_OWNER_TOKEN=self.token)

    def test_sends_to_pressing_user_once(self):
        today = timezone.localdate()
        with mock.patch("sakapansite.schedule_image.send_month_image", return_value=True) as sent:
            res = self.post({"year": today.year, "month": today.month})
            self.assertTrue(res.json()["ok"], res.content)
            self.assertEqual(sent.call_args.kwargs["requested_by"], self.owner)
            self.assertEqual(self.post({"year": today.year, "month": today.month}).status_code, 429)  # 二度押し
        self.assertEqual(self.post({"year": 2000, "month": 1}).status_code, 400)

    def test_line_goes_only_to_requester(self):
        from sakapansite import schedule_image as si

        dev = LineUser.objects.create(user_id="Udev", role=LineUser.ROLE_DEVELOPER)
        with mock.patch("sakapansite.notifications.send_discord_file", return_value=True), \
                mock.patch("lineops.notify.push_image", return_value=True) as line, \
                mock.patch("sakapansite.schedule_image._remember_issued"):
            self.assertTrue(si.send_month_image(2027, 1, requested_by=dev))
        self.assertEqual(line.call_args.kwargs["to"], dev)


class AddReservationTests(TestCase):
    """電話・店頭で受けた予約を、管理画面から登録する。"""

    def setUp(self):
        from sakapansite.models import Category, Menu

        cache.clear()
        self.owner = LineUser.objects.create(user_id="Uowner", role=LineUser.ROLE_OWNER)
        self.token = signing.dumps({"u": self.owner.pk}, salt=oc.SALT, compress=True)
        store = StoreSettings.get_solo()
        store.regular_closed_weekdays = ""
        store.save()
        self.day = timezone.localdate() + timedelta(days=5)
        cat = Category.objects.create(category="パン", sort_order=1)
        self.bread = Menu.objects.create(title="塩パン", category=cat, price=200)

    def post(self, body):
        return self.client.post("/line/calendar/api/add-reservation", data=json.dumps(body), content_type="application/json",
                                HTTP_X_OWNER_TOKEN=self.token)

    def base(self, **kw):
        body = {"date": self.day.isoformat(), "type": "seat", "source": "phone", "time": "12:00", "guests": 3,
                "seating": "table", "items": [], "name": "山田", "phone": "090-0000-1111", "memo": "卵アレルギー"}
        body.update(kw)
        return body

    @mock.patch("calendarapp.google_calendar.safe_sync_reservation")
    def test_add_seat_by_phone(self, sync):
        from lineops.flow import next_item
        from lineops.models import ReservationContact

        with mock.patch("sakapansite.notifications.send_discord") as discord:
            data = self.post(self.base()).json()
        self.assertTrue(data["ok"], data)
        r = Reservation.objects.get()
        self.assertEqual((r.status, r.source, r.guests, r.seating_preference), ("confirmed", "phone", 3, "table"))
        c = ReservationContact.objects.get(reservation=r)
        self.assertEqual((c.name, c.phone, c.memo), ("山田", "090-0000-1111", "卵アレルギー"))
        self.assertEqual(data["reservations"][0]["source"], "電話")
        self.assertIsNone(next_item(self.owner))  # 店主が受けた予約は、お返事の順番待ちに入らない
        self.assertEqual(sync.call_args[0][2]["name"], "山田")
        subject = discord.call_args[0][0]
        self.assertIn("3名の予約を登録しました（電話で受付）（店主が登録）", subject)
        self.assertNotIn("山田", " ".join(map(str, discord.call_args[0])))

    @mock.patch("calendarapp.google_calendar.safe_sync_reservation")
    def test_pickup_needs_items_and_counts(self, sync):
        self.assertEqual(self.post(self.base(type="pickup")).status_code, 400)
        data = self.post(self.base(type="pickup", items=[{"menu_id": self.bread.pk, "qty": 4}])).json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["totals"], [{"name": "塩パン", "qty": 4}])

    @mock.patch("calendarapp.google_calendar.safe_sync_reservation")
    def test_warns_when_full_then_allows(self, sync):
        store = StoreSettings.get_solo()
        store.slot_max_seats = 2
        store.save()
        res = self.post(self.base()).json()
        self.assertFalse(res["ok"])
        self.assertIn("残り 2 名分", res["confirm"])
        self.assertFalse(Reservation.objects.exists())
        self.assertTrue(self.post(self.base(confirm=True)).json()["ok"])

    def test_rejects_bad_input(self):
        for body in (self.base(name=""), self.base(time="03:00"), self.base(source="web"),
                     self.base(date=(timezone.localdate() - timedelta(days=1)).isoformat()), self.base(guests=0)):
            self.assertEqual(self.post(body).status_code, 400, body)
        self.assertFalse(Reservation.objects.exists())
