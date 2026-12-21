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
        return [m if isinstance(m, str) else (m.get("text") or m.get("template", {}).get("text", "")) for m in self.sent[-1]]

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
        LineUser.objects.create(user_id="Uowner", role=LineUser.ROLE_OWNER)
        with mock.patch("lineops.notify.push", return_value=True) as push,                 mock.patch("sakapansite.notifications.send_discord") as discord:
            res = self.client.post(reverse("calendarapp:reservation-submit-api"), data=json.dumps(payload), content_type="application/json")
        self.assertEqual(res.status_code, 201, res.content)
        r = Reservation.objects.get()
        copy = " ".join(discord.call_args[0])
        self.assertIn(f"{self.day.month}/{self.day.day} 12:00〜 2名の予約が入りました（店主の LINE に送信済み）", copy)
        self.assertIn(r.booking_code, copy)
        for secret in ("花子", "hanako"):
            self.assertNotIn(secret, copy)
        self.assertEqual(r.contact.email, "hanako@example.com")
        messages = push.call_args[0][0]
        self.assertEqual(messages[1]["template"]["type"], "buttons")
        self.assertEqual(len(djmail.outbox), 1)
        self.assertIn("受け付けました", djmail.outbox[0].subject)
        self.assertNotIn("花子", djmail.outbox[0].subject)
        self.assertIn("甲府 花子 様", djmail.outbox[0].body)
        self.assertIn("送信専用", djmail.outbox[0].body)
        self.assertIn("/r/#t=", djmail.outbox[0].body)  # 変更・キャンセル・連絡用のページ

    def test_phone_is_optional_email_required(self):
        payload = {"reservation_type": "seat", "date": self.day.isoformat(), "time_slot": "12:00", "guests": 1, "name": "a", "phone": ""}
        res = self.client.post(reverse("calendarapp:reservation-submit-api"), data=json.dumps(payload), content_type="application/json")
        self.assertEqual(res.status_code, 400)
        self.assertIn("email", res.json()["errors"])
        self.assertNotIn("phone", res.json()["errors"])

    def test_inquiry_is_stored_with_buttons(self):
        LineUser.objects.create(user_id="Uowner", role=LineUser.ROLE_OWNER, blocked_at=timezone.now())
        with mock.patch("lineops.notify.push", return_value=True) as push,                 mock.patch("sakapansite.notifications.send_discord") as discord:
            res = self.client.post(
                "/api/contact/",
                data=json.dumps({"name": "山田", "email": "a@example.com", "message": "質問です"}),
                content_type="application/json",
            )
        self.assertEqual(res.status_code, 201, res.content)
        copy = " ".join(discord.call_args[0])
        self.assertIn("お問い合わせが届きました（開発者の LINE に送信済み・店主には届かないため）", copy)
        for secret in ("山田", "a@example.com", "質問"):
            self.assertNotIn(secret, copy)
        self.assertEqual(Inquiry.objects.get().message, "質問です")
        self.assertEqual(push.call_args[0][0][1]["template"]["actions"][0]["label"], "返事をする")


@NO_EXTERNAL
class FlowTests(TestCase):
    def setUp(self):
        self.user = LineUser.objects.create(user_id="Uowner", role=LineUser.ROLE_OWNER)
        self.r = Reservation.objects.create(date=date(2030, 1, 10), time_slot=time(12, 0), guests=2, status="received")
        ReservationContact.objects.create(reservation=self.r, name="甲府 花子", email="hanako@example.com", note="アレルギーあり")
        self.replies = Replies(self)

    def press(self, data):
        self.assertTrue(flow.handle_postback(self.user, data, "tok"))

    def test_three_choices(self):
        labels = [a["label"] for a in flow.reservation_buttons(self.r.pk)["template"]["actions"]]
        self.assertEqual(labels, ["受ける", "お断りする", "保留（お客様に聞く）"])

    def test_accept_with_nothing_to_add(self):
        self.press(f"rv={self.r.pk}&a=accept")
        self.assertIn("伝えることはありますか", self.replies.last_texts()[0])
        self.press(self.replies.last_data("ない"))
        preview = self.replies.last_texts()[0]
        self.assertIn("甲府 花子 様", preview)
        self.assertIn("ご予約が確定しました", preview)
        self.assertIn("/r/#t=", preview)  # お客様専用ページのリンク
        self.press(self.replies.last_data("はい"))
        self.r.refresh_from_db()
        self.assertEqual(self.r.status, "confirmed")
        self.assertEqual(djmail.outbox[0].to, ["hanako@example.com"])
        self.assertFalse(Conversation.objects.exists())
        self.assertTrue(ReservationContact.objects.exists())  # 予約日の翌日まで残す
        self.assertIn("他にありません", self.replies.last_texts()[0])

    def test_discord_notice_when_answered(self):
        with mock.patch("sakapansite.notifications.send_discord") as discord:
            self.press(f"rv={self.r.pk}&a=decline")
            self.assertTrue(flow.handle_text(self.user, "その日は貸切です。", "tok"))
            discord.assert_not_called()  # 送るまでは知らせない
            self.press(self.replies.last_data("はい"))
        subject, body = discord.call_args[0][:2]
        self.assertIn("1/10 12:00〜 2名の予約に返信しました：お断りしました（店主が返信）", subject)
        self.assertIn(self.r.booking_code, body)
        self.assertIn("店からのひとこと: あり", body)
        for secret in ("花子", "貸切", "アレルギー"):
            self.assertNotIn(secret, subject + body)

    def test_discord_notice_for_inquiry(self):
        q = Inquiry.objects.create(name="山田", email="a@example.com", message="質問です")
        with mock.patch("sakapansite.notifications.send_discord") as discord:
            self.press(f"iq={q.pk}&a=dismiss")
        self.assertIn("お問い合わせを、返事なしで終わりにしました", discord.call_args[0][0])
        self.assertNotIn("山田", " ".join(map(str, discord.call_args[0])))

    def test_typing_nashi_also_works(self):
        self.press(f"rv={self.r.pk}&a=accept")
        self.assertTrue(flow.handle_text(self.user, "なし", "tok"))
        self.assertNotIn("【店舗より】", self.replies.last_texts()[0])

    def test_decline_keeps_contact_until_night(self):
        self.press(f"rv={self.r.pk}&a=decline")
        self.assertTrue(flow.handle_text(self.user, "その日は貸切です。", "tok"))
        self.assertIn("その日は貸切です。", self.replies.last_texts()[0])
        self.press(self.replies.last_data("はい"))
        self.r.refresh_from_db()
        self.assertEqual(self.r.status, "rejected")
        self.assertIn("その日は貸切です。", djmail.outbox[0].body)
        # 開発者が直せるよう、その日の夜（0:10 の削除）までは残す
        self.assertTrue(ReservationContact.objects.exists())
        tasks.purge(timezone.localdate())
        self.assertFalse(ReservationContact.objects.exists())

    def test_no_asks_again(self):
        self.press(f"rv={self.r.pk}&a=accept")
        self.assertTrue(flow.handle_text(self.user, "まちがい", "tok"))
        self.press(self.replies.last_data("いいえ"))
        self.assertIn("もう一度", self.replies.last_texts()[0])
        self.assertTrue(flow.handle_text(self.user, "窓際の席です。", "tok"))
        self.press(self.replies.last_data("はい"))
        self.assertIn("窓際の席です。", djmail.outbox[0].body)
        self.assertNotIn("まちがい", djmail.outbox[0].body)

    def test_old_buttons_and_double_send_do_nothing(self):
        self.press(f"rv={self.r.pk}&a=accept")
        old = self.replies.last_data("ない")
        self.press(old)
        send = self.replies.last_data("はい")
        self.press(old)  # 前のボタン
        self.assertIn("使えなくなりました", self.replies.last_texts()[0])
        self.press(send)
        self.press(send)
        self.assertEqual(len(djmail.outbox), 1)
        self.press(f"rv={self.r.pk}&a=decline")
        self.assertIn("確定", self.replies.last_texts()[0])

    def test_cancel_word_sends_nothing(self):
        self.press(f"rv={self.r.pk}&a=accept")
        self.assertTrue(flow.handle_text(self.user, "やめる", "tok"))
        self.assertEqual(djmail.outbox, [])
        self.r.refresh_from_db()
        self.assertEqual(self.r.status, "received")

    def test_text_without_conversation_is_not_taken(self):
        self.assertFalse(flow.handle_text(self.user, "予約確認", "tok"))

    def test_next_item_is_offered(self):
        r2 = Reservation.objects.create(date=date(2030, 1, 11), time_slot=time(13, 0), guests=1, status="received")
        ReservationContact.objects.create(reservation=r2, name="山梨 次郎", email="j@example.com")
        self.press(f"rv={self.r.pk}&a=accept")
        self.press(self.replies.last_data("ない"))
        self.press(self.replies.last_data("はい"))
        texts = self.replies.last_texts()
        self.assertIn("山梨 次郎", texts[1])
        self.assertEqual(texts[2], "この予約をどうしますか？")

    def test_hold_then_customer_replies_then_accept(self):
        from lineops import customer_reply

        self.press(f"rv={self.r.pk}&a=hold")
        self.assertTrue(flow.handle_text(self.user, "卵を使わないメニューでもよろしいですか？", "tok"))
        preview = self.replies.last_texts()[0]
        self.assertIn("卵を使わないメニュー", preview)
        self.assertIn("/r/#t=", preview)
        self.press(self.replies.last_data("はい"))
        self.r.refresh_from_db()
        self.assertEqual(self.r.status, "received")
        c = ReservationContact.objects.get()
        self.assertIsNotNone(c.held_at)
        # お客様が専用ページから返事
        token = customer_reply.reply_url(c).split("#t=")[1]
        info = self.client.get("/api/reservation-reply/info", HTTP_X_REPLY_TOKEN=token).json()
        self.assertEqual(info["question"], "卵を使わないメニューでもよろしいですか？")
        with mock.patch("lineops.notify.push", return_value=True) as push:
            res = self.client.post("/api/reservation-reply/send", data=json.dumps({"message": "大丈夫です"}), content_type="application/json", HTTP_X_REPLY_TOKEN=token)
        self.assertTrue(res.json()["ok"], res.content)
        msgs = push.call_args[0][0]
        self.assertIn("返事が来ました", msgs[0]["text"])
        self.assertIn("大丈夫です", msgs[0]["text"])
        self.assertEqual(msgs[1]["template"]["actions"][0]["label"], "受ける")
        # 店主がまた答える
        self.press(f"rv={self.r.pk}&a=accept")
        self.press(self.replies.last_data("ない"))
        self.press(self.replies.last_data("はい"))
        self.r.refresh_from_db()
        self.assertEqual(self.r.status, "confirmed")
        c.refresh_from_db()
        self.assertEqual((c.customer_request, c.customer_waiting_at), ("", None))

    def test_customer_cancel_needs_owner(self):
        from lineops import customer_reply

        self.r.status = "confirmed"
        self.r.save()
        c = ReservationContact.objects.get()
        token = customer_reply.reply_url(c).split("#t=")[1]
        with mock.patch("lineops.notify.push", return_value=True) as push:
            res = self.client.post("/api/reservation-reply/send", data=json.dumps({"cancel": True}), content_type="application/json", HTTP_X_REPLY_TOKEN=token)
        self.assertTrue(res.json()["ok"])
        self.r.refresh_from_db()
        self.assertEqual(self.r.status, "confirmed")  # まだキャンセルにしない
        msgs = push.call_args[0][0]
        self.assertIn("キャンセルしたい", msgs[0]["text"])
        self.assertEqual([a["label"] for a in msgs[1]["template"]["actions"]], ["キャンセルを受ける", "保留（お客様に聞く）"])
        self.press(f"rv={self.r.pk}&a=cancel")
        self.press(self.replies.last_data("ない"))
        self.assertIn("キャンセルを承りました", self.replies.last_texts()[0])
        self.press(self.replies.last_data("はい"))
        self.r.refresh_from_db()
        self.assertEqual(self.r.status, "cancelled")
        self.assertTrue(ReservationContact.objects.exists())  # その日の夜の削除まで残す（開発者が直せるように）
        # 使い終わったリンクは使えない
        self.assertEqual(self.client.get("/api/reservation-reply/info", HTTP_X_REPLY_TOKEN=token).status_code, 404)

    def test_message_on_confirmed_reservation(self):
        from lineops import customer_reply

        self.r.status = "confirmed"
        self.r.save()
        c = ReservationContact.objects.get()
        token = customer_reply.reply_url(c).split("#t=")[1]
        with mock.patch("lineops.notify.push", return_value=True) as push:
            self.client.post("/api/reservation-reply/send", data=json.dumps({"message": "1名増えてもいいですか"}), content_type="application/json", HTTP_X_REPLY_TOKEN=token)
        self.assertEqual([a["label"] for a in push.call_args[0][0][1]["template"]["actions"]], ["返事をする", "返事しない"])
        self.press(f"rv={self.r.pk}&a=accept")  # 確定済みなので受けられない
        self.assertIn("もう", self.replies.last_texts()[0])
        self.press(f"rv={self.r.pk}&a=message")
        self.assertTrue(flow.handle_text(self.user, "大丈夫です、お待ちしております。", "tok"))
        self.press(self.replies.last_data("はい"))
        self.assertIn("ご予約についてのご連絡", djmail.outbox[0].subject)
        c.refresh_from_db()
        self.assertEqual(c.customer_request, "")

    def test_reply_link_rejects_bad_token_and_past(self):
        self.assertEqual(self.client.get("/api/reservation-reply/info", HTTP_X_REPLY_TOKEN="bad").status_code, 404)
        from lineops import customer_reply

        c = ReservationContact.objects.get()
        token = customer_reply.reply_url(c).split("#t=")[1]
        Reservation.objects.filter(pk=self.r.pk).update(date=date(2000, 1, 1))
        self.assertEqual(self.client.get("/api/reservation-reply/info", HTTP_X_REPLY_TOKEN=token).status_code, 404)

    def test_inquiry_reply_and_dismiss(self):
        q = Inquiry.objects.create(name="山田", email="y@example.com", message="駐車場はありますか")
        self.press(f"iq={q.pk}&a=reply")
        self.assertTrue(flow.handle_text(self.user, "建物の駐車場をご利用いただけます。", "tok"))
        self.assertIn("駐車場はありますか", self.replies.last_texts()[0])
        self.press(self.replies.last_data("はい"))
        self.assertEqual(djmail.outbox[0].to, ["y@example.com"])
        q.refresh_from_db()  # 開発者が確かめられるよう30日までは残す
        self.assertEqual((q.status, q.reply, q.handled_by), ("replied", "建物の駐車場をご利用いただけます。", self.user))
        self.press(f"iq={q.pk}&a=reply")  # 返信済みのものには、もう返事できない
        self.assertIn("もう済んでいる", self.replies.last_texts()[0])

        q2 = Inquiry.objects.create(name="鈴木", email="s@example.com", message="営業中ですか")
        self.press(f"iq={q2.pk}&a=dismiss")
        q2.refresh_from_db()
        self.assertEqual(q2.status, "dismissed")
        self.assertEqual(len(djmail.outbox), 1)
        self.r.delete()
        self.assertIsNone(flow.next_item(self.user))  # 済んだものは「次」に出ない
        from lineops import tasks

        self.assertEqual(tasks.stale_items(), [])  # 放置の警告にも出ない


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

    def test_purge_deletes_past_test_reservations(self):
        today = date(2030, 1, 11)
        test_r = Reservation.objects.create(date=date(2030, 1, 10), time_slot=time(12, 0), status="received", google_event_id="ev1")
        real = Reservation.objects.create(date=date(2030, 1, 10), time_slot=time(13, 0), status="confirmed")
        later = Reservation.objects.create(date=date(2030, 1, 12), time_slot=time(12, 0), status="confirmed")
        ReservationContact.objects.create(reservation=test_r, name="テスト 花子", email="")
        ReservationContact.objects.create(reservation=real, name="甲府 花子", email="")
        ReservationContact.objects.create(reservation=later, name="テスト 次郎", email="")
        with mock.patch("calendarapp.google_calendar.sync_reservation", side_effect=RuntimeError) as sync,                 mock.patch("calendarapp.google_calendar.purge_customer", return_value="skipped"):
            tasks.purge(today)  # Google カレンダーを消せなかったら、次の日にもう一度
            self.assertTrue(Reservation.objects.filter(pk=test_r.pk).exists())
            sync.side_effect = None
            sync.return_value = "deleted"
            counts = tasks.purge(today)
        self.assertEqual(counts["tests"], 1)
        self.assertEqual(sync.call_args[0][0].status, "cancelled")
        self.assertFalse(Reservation.objects.filter(pk=test_r.pk).exists())
        self.assertTrue(Reservation.objects.filter(pk=real.pk).exists())
        self.assertTrue(Reservation.objects.filter(pk=later.pk).exists())


@NO_EXTERNAL
class DeveloperFixTests(TestCase):
    """店主の操作ミスを、開発者が管理画面から直す。"""

    def setUp(self):
        from django.core import signing
        from django.core.cache import cache

        from lineops import owner_calendar as oc

        cache.clear()
        self.owner = LineUser.objects.create(user_id="Uowner", role=LineUser.ROLE_OWNER)
        self.dev = LineUser.objects.create(user_id="Udev", role=LineUser.ROLE_DEVELOPER)
        self.tokens = {u: signing.dumps({"u": u.pk}, salt=oc.SALT, compress=True) for u in (self.owner, self.dev)}
        self.day = timezone.localdate() + timedelta(days=3)
        self.r = Reservation.objects.create(date=self.day, time_slot=time(12, 0), guests=2, status="rejected")
        ReservationContact.objects.create(reservation=self.r, name="甲府 花子", email="hanako@example.com")

    def post(self, url, body, user=None):
        return self.client.post(url, data=json.dumps(body), content_type="application/json",
                                HTTP_X_OWNER_TOKEN=self.tokens[user or self.dev])

    def test_developer_sees_declined_and_can_confirm(self):
        detail = self.client.get(f"/line/calendar/api/detail?date={self.day.isoformat()}", HTTP_X_OWNER_TOKEN=self.tokens[self.dev]).json()
        self.assertEqual((detail["reservations"][0]["status"], detail["reservations"][0]["fixable"]), ("rejected", True))
        owner_view = self.client.get(f"/line/calendar/api/detail?date={self.day.isoformat()}", HTTP_X_OWNER_TOKEN=self.tokens[self.owner]).json()
        self.assertEqual(owner_view["reservations"], [])

        url = "/line/calendar/api/fix/reservation"
        body = {"id": self.r.pk, "action": "confirm", "text": "失礼しました。お待ちしております。", "mail": True}
        self.assertEqual(self.post(url, {**body, "send": True}, self.owner).status_code, 403)
        preview = self.post(url, {**body, "send": False}).json()["preview"]
        self.assertIn("確定", preview["subject"])
        self.assertEqual(len(djmail.outbox), 0)  # 下書きでは送らない
        with mock.patch("sakapansite.notifications.send_discord") as discord:
            res = self.post(url, {**body, "send": True}).json()
        self.assertTrue(res["ok"], res)
        self.r.refresh_from_db()
        self.assertEqual(self.r.status, "confirmed")
        self.assertEqual(djmail.outbox[0].to, ["hanako@example.com"])
        self.assertIn("失礼しました", djmail.outbox[0].body)
        self.assertIn("開発者が直しました", discord.call_args[0][0])
        self.assertNotIn("花子", " ".join(map(str, discord.call_args[0])))

    def test_back_to_owner_queue(self):
        res = self.post("/line/calendar/api/fix/reservation", {"id": self.r.pk, "action": "pending", "send": True}).json()
        self.assertTrue(res["ok"])
        self.assertEqual(len(djmail.outbox), 0)
        self.assertIn("まだお返事していない予約", flow.next_item(self.owner)[0]["text"])

    def test_inquiry_reply_and_reopen(self):
        q = Inquiry.objects.create(name="山田", email="y@example.com", message="駐車場は？", status="dismissed", handled_at=timezone.now())
        url = "/line/calendar/api/fix/inquiry"
        self.assertEqual(self.post(url, {"id": q.pk, "text": "", "send": True}).status_code, 400)
        self.assertTrue(self.post(url, {"id": q.pk, "text": "建物の駐車場をどうぞ。", "send": True}).json()["ok"])
        q.refresh_from_db()
        self.assertEqual((q.status, q.reply, q.handled_by), ("replied", "建物の駐車場をどうぞ。", self.dev))
        self.assertEqual(djmail.outbox[0].to, ["y@example.com"])
        self.assertTrue(self.post(url, {"id": q.pk, "action": "reopen"}).json()["ok"])
        q.refresh_from_db()
        self.assertEqual(q.status, "")
        self.assertIn("お問い合わせ", flow.next_item(self.owner)[0]["text"])
