"""段階2: 暗号化保存・LINE での受否と返信・未対応の見張り・期限切れ削除のテスト。"""
import json
from datetime import date, datetime, time, timedelta
from unittest import mock

from django.core import mail as djmail
from django.db import connection
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from calendarapp.models import Reservation
from lineops import flow, tasks
from lineops.models import Conversation, Inquiry, LineUser, ReservationContact
from sakapansite.models import StoreSettings

NO_EXTERNAL = override_settings(
    GOOGLE_CALENDAR_ID="",
    GOOGLE_SERVICE_ACCOUNT_FILE="",
    DISCORD_WEBHOOK_URL="",
    TURNSTILE_SITE_KEY="",
    TURNSTILE_SECRET_KEY="",
    LINE_CHANNEL_SECRET="",
    LINE_CHANNEL_ACCESS_TOKEN="",
)


def open_day(start: date) -> date:
    from calendarapp.services import is_closed_date

    store = StoreSettings.get_solo()
    d = start
    while is_closed_date(d, store)[0]:
        d += timedelta(days=1)
    return d


class Replies:
    """line_api.reply を横取りして、送った返事を記録する。"""

    def __init__(self, test):
        self.sent = []
        p = mock.patch("lineops.line_api.reply", side_effect=lambda token, msgs: self.sent.append(msgs))
        p.start()
        test.addCleanup(p.stop)

    def last_texts(self):
        return [m if isinstance(m, str) else m.get("template", {}).get("text", "") for m in self.sent[-1]]

    def last_data(self, label):
        for m in self.sent[-1]:
            if isinstance(m, dict):
                for a in m["template"]["actions"]:
                    if a["label"] == label:
                        return a["data"]
        raise AssertionError(f"button {label} not found in {self.sent[-1]}")


@NO_EXTERNAL
class EncryptionTests(TestCase):
    def test_contact_is_encrypted_in_db(self):
        r = Reservation.objects.create(date=date(2030, 1, 10), time_slot=time(12, 0))
        ReservationContact.objects.create(reservation=r, name="甲府 花子", email="hanako@example.com", phone="090-1234-5678", note="窓際")
        with connection.cursor() as cur:
            cur.execute("SELECT name, email, phone, note FROM lineops_reservationcontact")
            raw = " ".join(cur.fetchone())
        for secret in ("甲府", "hanako", "090-1234", "窓際"):
            self.assertNotIn(secret, raw)
        c = ReservationContact.objects.get()
        self.assertEqual((c.name, c.email, c.note), ("甲府 花子", "hanako@example.com", "窓際"))


@NO_EXTERNAL
class SubmitTests(TestCase):
    def setUp(self):
        self.day = open_day(timezone.localdate() + timedelta(days=3))

    def test_reservation_stores_contact_and_sends_receipt(self):
        payload = {
            "reservation_type": "seat", "date": self.day.isoformat(), "time_slot": "12:00", "guests": 2,
            "name": "甲府 花子", "email": "hanako@example.com", "note": "",
        }
        with mock.patch("lineops.notify.push", return_value=True) as push:
            res = self.client.post(reverse("calendarapp:reservation-submit-api"), data=json.dumps(payload), content_type="application/json")
        self.assertEqual(res.status_code, 201, res.content)
        r = Reservation.objects.get()
        self.assertEqual(r.contact.email, "hanako@example.com")
        messages = push.call_args[0][0]
        self.assertEqual(messages[1]["template"]["type"], "confirm")
        self.assertEqual(len(djmail.outbox), 1)
        self.assertIn("受け付けました", djmail.outbox[0].subject)
        self.assertNotIn("花子", djmail.outbox[0].subject)
        self.assertIn("甲府 花子 様", djmail.outbox[0].body)
        self.assertIn("送信専用", djmail.outbox[0].body)

    def test_phone_is_optional_email_required(self):
        payload = {"reservation_type": "seat", "date": self.day.isoformat(), "time_slot": "12:00", "guests": 1, "name": "a", "phone": ""}
        res = self.client.post(reverse("calendarapp:reservation-submit-api"), data=json.dumps(payload), content_type="application/json")
        self.assertEqual(res.status_code, 400)
        self.assertIn("email", res.json()["errors"])
        self.assertNotIn("phone", res.json()["errors"])

    def test_inquiry_is_stored_with_buttons(self):
        with mock.patch("lineops.notify.push", return_value=True) as push:
            res = self.client.post(
                "/api/contact/",
                data=json.dumps({"name": "山田", "email": "a@example.com", "message": "質問です"}),
                content_type="application/json",
            )
        self.assertEqual(res.status_code, 201, res.content)
        self.assertEqual(Inquiry.objects.get().message, "質問です")
        self.assertEqual(push.call_args[0][0][1]["template"]["actions"][0]["label"], "返信する")


@NO_EXTERNAL
class FlowTests(TestCase):
    def setUp(self):
        self.user = LineUser.objects.create(user_id="Uowner", role=LineUser.ROLE_OWNER)
        self.r = Reservation.objects.create(date=date(2030, 1, 10), time_slot=time(12, 0), guests=2, status="received")
        ReservationContact.objects.create(reservation=self.r, name="甲府 花子", email="hanako@example.com", note="アレルギーあり")
        self.replies = Replies(self)

    def press(self, data):
        self.assertTrue(flow.handle_postback(self.user, data, "tok"))

    def test_accept_without_addendum(self):
        self.press(f"rv={self.r.pk}&a=accept")
        self.press(self.replies.last_data("追記なしで確認へ"))
        preview = self.replies.last_texts()[0]
        self.assertIn("甲府 花子 様", preview)
        self.assertIn("ご予約が確定しました", preview)
        self.assertIn("アレルギーあり", preview)
        self.press(self.replies.last_data("送信する"))
        self.r.refresh_from_db()
        self.assertEqual(self.r.status, "confirmed")
        self.assertEqual(djmail.outbox[0].to, ["hanako@example.com"])
        self.assertFalse(Conversation.objects.exists())
        self.assertTrue(ReservationContact.objects.exists())  # 予約日の翌日まで残す

    def test_decline_with_addendum_deletes_contact(self):
        self.press(f"rv={self.r.pk}&a=decline")
        self.press(self.replies.last_data("追記を入力する"))
        self.assertTrue(flow.handle_text(self.user, "その日は貸切です。", "tok"))
        self.assertIn("その日は貸切です。", self.replies.last_texts()[0])
        self.press(self.replies.last_data("送信する"))
        self.r.refresh_from_db()
        self.assertEqual(self.r.status, "rejected")
        self.assertIn("その日は貸切です。", djmail.outbox[0].body)
        self.assertFalse(ReservationContact.objects.exists())

    def test_old_buttons_and_double_send_do_nothing(self):
        self.press(f"rv={self.r.pk}&a=accept")
        old = self.replies.last_data("追記なしで確認へ")
        self.press(old)
        send = self.replies.last_data("送信する")
        self.press(old)  # 前の画面のボタン
        self.assertIn("期限", self.replies.last_texts()[0])
        self.press(send)
        self.press(send)
        self.assertEqual(len(djmail.outbox), 1)
        self.press(f"rv={self.r.pk}&a=decline")
        self.assertIn("確定", self.replies.last_texts()[0])

    def test_cancel_sends_nothing(self):
        self.press(f"rv={self.r.pk}&a=accept")
        self.press(self.replies.last_data("追記を入力する"))
        self.assertTrue(flow.handle_text(self.user, "やめる", "tok"))
        self.assertEqual(djmail.outbox, [])
        self.r.refresh_from_db()
        self.assertEqual(self.r.status, "received")

    def test_text_without_conversation_is_not_taken(self):
        self.assertFalse(flow.handle_text(self.user, "予約確認", "tok"))

    def test_note_offers_question_and_keeps_pending(self):
        self.assertEqual(len(flow.reservation_buttons(self.r.pk, has_note=True)["template"]["actions"]), 3)
        self.assertEqual(flow.reservation_buttons(self.r.pk)["template"]["type"], "confirm")
        self.press(f"rv={self.r.pk}&a=ask")
        self.assertTrue(flow.handle_text(self.user, "当店ではアレルギー対応ができかねます。キャンセルいたしましょうか？", "tok"))
        preview = self.replies.last_texts()[0]
        self.assertIn("アレルギー対応ができかねます", preview)
        self.assertIn(self.r.booking_code, preview)
        self.press(self.replies.last_data("送信する"))
        self.r.refresh_from_db()
        self.assertEqual(self.r.status, "received")
        self.assertIn("確認", djmail.outbox[0].subject)
        self.assertIsNotNone(ReservationContact.objects.get().stale_alerted_at)
        # お客様の返事のあと、元のボタンで受けられる
        self.press(f"rv={self.r.pk}&a=accept")
        self.press(self.replies.last_data("追記なしで確認へ"))
        self.press(self.replies.last_data("送信する"))
        self.r.refresh_from_db()
        self.assertEqual(self.r.status, "confirmed")

    def test_inquiry_reply_and_dismiss(self):
        q = Inquiry.objects.create(name="山田", email="y@example.com", message="駐車場はありますか")
        self.press(f"iq={q.pk}&a=reply")
        self.assertTrue(flow.handle_text(self.user, "建物の駐車場をご利用いただけます。", "tok"))
        self.assertIn("駐車場はありますか", self.replies.last_texts()[0])
        self.press(self.replies.last_data("送信する"))
        self.assertEqual(djmail.outbox[0].to, ["y@example.com"])
        self.assertFalse(Inquiry.objects.exists())

        q2 = Inquiry.objects.create(name="鈴木", email="s@example.com", message="営業中ですか")
        self.press(f"iq={q2.pk}&a=dismiss")
        self.press(self.replies.last_data("はい"))
        self.assertFalse(Inquiry.objects.exists())
        self.assertEqual(len(djmail.outbox), 1)


@NO_EXTERNAL
class TaskTests(TestCase):
    def setUp(self):
        self.store = StoreSettings.get_solo()
        self.store.open_time, self.store.close_time = time(11, 0), time(17, 0)
        self.store.save()
        self.day = open_day(date(2030, 1, 7))
        self.tz = timezone.get_current_timezone()

    def at(self, d, h, m=0):
        return timezone.make_aware(datetime.combine(d, time(h, m)), self.tz)

    def test_due_times(self):
        self.assertEqual(tasks.due_at(self.at(self.day, 12), self.store), self.at(self.day, 13))
        self.assertEqual(tasks.due_at(self.at(self.day, 18), self.store), self.at(self.day, 20))
        nxt = self.day + timedelta(days=1)
        self.assertEqual(tasks.due_at(self.at(self.day, 21), self.store), self.at(nxt, 10))

    def test_stale_alert_once_without_personal_data(self):
        r = Reservation.objects.create(date=self.day, time_slot=time(14, 0), status="received")
        Reservation.objects.filter(pk=r.pk).update(created_at=self.at(self.day, 12))
        ReservationContact.objects.create(reservation=r, name="甲府 花子", email="h@example.com")
        with mock.patch("lineops.notify._dev_alert") as alert:
            self.assertEqual(tasks.check_stale(self.at(self.day, 12, 30)), 0)
            self.assertEqual(tasks.check_stale(self.at(self.day, 13, 1)), 1)
            self.assertEqual(tasks.check_stale(self.at(self.day, 14)), 0)
        self.assertNotIn("花子", str(alert.call_args))
        self.assertIn(r.booking_code, str(alert.call_args))

    def test_purge(self):
        today = date(2030, 1, 11)
        past = Reservation.objects.create(date=date(2030, 1, 10), time_slot=time(12, 0), status="confirmed")
        future = Reservation.objects.create(date=date(2030, 1, 11), time_slot=time(12, 0), status="confirmed")
        declined = Reservation.objects.create(date=date(2030, 1, 20), time_slot=time(12, 0), status="rejected")
        for r in (past, future, declined):
            ReservationContact.objects.create(reservation=r, name="x", email="x@example.com")
        old = Inquiry.objects.create(name="a", email="a@example.com", message="m")
        Inquiry.objects.filter(pk=old.pk).update(created_at=timezone.now() - timedelta(days=31))
        Inquiry.objects.create(name="b", email="b@example.com", message="m")
        tasks.purge(today)
        self.assertEqual(list(ReservationContact.objects.values_list("reservation_id", flat=True)), [future.pk])
        past.refresh_from_db()
        self.assertTrue(past.customer_purged)
        self.assertEqual(Inquiry.objects.count(), 1)
