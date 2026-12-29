"""お客様用 LINE 公式アカウント（あいさつ・自動返信・お知らせの一斉送信）のテスト。LINE への通信は偽物に差し替える。"""
import base64
import hashlib
import hmac
import io
import json
import shutil
import tempfile
from unittest import mock

from django.core import signing
from django.core.cache import cache
from django.test import TestCase, override_settings

from lineops import customer_line
from lineops import owner_calendar as oc
from lineops.models import CustomerBroadcast, LineUser

SECRET = "customer-secret"
ON = override_settings(
    CUSTOMER_LINE_CHANNEL_SECRET=SECRET, CUSTOMER_LINE_CHANNEL_ACCESS_TOKEN="token", DISCORD_WEBHOOK_URL=""
)
KEY = "123e4567-e89b-12d3-a456-426614174000"


class Resp:
    def __init__(self, status=200, data=None):
        self.status_code = status
        self._data = data or {}

    def json(self):
        return self._data

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


def sign(body: bytes) -> str:
    return base64.b64encode(hmac.new(SECRET.encode(), body, hashlib.sha256).digest()).decode()


@ON
class WebhookTests(TestCase):
    def setUp(self):
        cache.clear()

    def post(self, events, signature=None):
        body = json.dumps({"events": events}).encode()
        return self.client.post(
            "/line/customer/webhook", body, content_type="application/json",
            HTTP_X_LINE_SIGNATURE=signature if signature is not None else sign(body),
        )

    def test_bad_signature_is_rejected(self):
        with mock.patch("lineops.customer_line.requests.post") as post:
            res = self.post([{"type": "follow", "replyToken": "r", "source": {"type": "user", "userId": "U1"}}], "x")
        self.assertEqual(res.status_code, 403)
        post.assert_not_called()

    def test_follow_gets_greeting(self):
        with mock.patch("lineops.customer_line.requests.post", return_value=Resp()) as post:
            res = self.post([{"type": "follow", "replyToken": "r1", "source": {"type": "user", "userId": "U1"}}])
        self.assertEqual(res.status_code, 200)
        body = post.call_args.kwargs["json"]
        self.assertEqual(body["replyToken"], "r1")
        self.assertIn("友だち追加ありがとうございます", body["messages"][0]["text"])

    def test_message_gets_one_auto_reply_in_a_while(self):
        event = {"type": "message", "replyToken": "r", "source": {"type": "user", "userId": "U1"}, "message": {"type": "text", "text": "こんにちは"}}
        with mock.patch("lineops.customer_line.requests.post", return_value=Resp()) as post:
            self.post([event])
            self.post([event])
        self.assertEqual(post.call_count, 1)
        text = post.call_args.kwargs["json"]["messages"][0]["text"]
        self.assertIn("個別のお返事をしていません", text)
        self.assertIn("/calendar/", text)

    def test_group_messages_are_ignored(self):
        event = {"type": "message", "replyToken": "r", "source": {"type": "group", "groupId": "G"}, "message": {"type": "text", "text": "x"}}
        with mock.patch("lineops.customer_line.requests.post") as post:
            self.post([event])
        post.assert_not_called()

    @override_settings(CUSTOMER_LINE_CHANNEL_SECRET="", CUSTOMER_LINE_CHANNEL_ACCESS_TOKEN="")
    def test_disabled_without_settings(self):
        self.assertEqual(self.post([], "x").status_code, 503)


def fake_get(followers=30, blocks=5, limit=200, used=100):
    def get(url, headers=None, params=None, timeout=None):
        if url.endswith("/insight/followers"):
            return Resp(200, {"status": "ready", "followers": followers, "blocks": blocks})
        if url.endswith("/message/quota"):
            return Resp(200, {"type": "limited", "value": limit})
        if url.endswith("/message/quota/consumption"):
            return Resp(200, {"totalUsage": used})
        return Resp(404)
    return get


@ON
class NoticeTests(TestCase):
    def setUp(self):
        cache.clear()
        self.media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.media, ignore_errors=True)
        self.user = LineUser.objects.create(user_id="Uowner", role=LineUser.ROLE_OWNER)
        self.token = signing.dumps({"u": self.user.pk}, salt=oc.SALT, compress=True)

    def send(self, **data):
        body = {"mode": "all", "text": "本日は売り切れのため早めに閉店します。", "key": KEY, **data}
        return self.client.post(
            "/line/calendar/api/notice/send", json.dumps(body), content_type="application/json", HTTP_X_OWNER_TOKEN=self.token
        ).json()

    def test_status_shows_followers_and_quota(self):
        with mock.patch("lineops.customer_line.requests.get", side_effect=fake_get()):
            data = self.client.get("/line/calendar/api/notice", HTTP_X_OWNER_TOKEN=self.token).json()
        self.assertTrue(data["enabled"])
        self.assertEqual(data["followers"], 25)
        self.assertEqual(data["quota_left"], 100)

    def test_needs_token(self):
        self.assertEqual(self.client.get("/line/calendar/api/notice").status_code, 401)

    def test_asks_before_sending_then_sends_once(self):
        with mock.patch("lineops.customer_line.requests.get", side_effect=fake_get()), \
                mock.patch("lineops.customer_line.requests.post", return_value=Resp()) as post:
            first = self.send()
            self.assertFalse(first["ok"])
            self.assertIn("友だち25人", first["confirm"])
            post.assert_not_called()
            done = self.send(confirm=True)
            again = self.send(confirm=True)
        self.assertTrue(done["ok"])
        self.assertTrue(again["ok"])
        self.assertEqual(post.call_count, 1)
        self.assertEqual(post.call_args.kwargs["headers"]["X-Line-Retry-Key"], KEY)
        b = CustomerBroadcast.objects.get()
        self.assertEqual((b.status, b.recipients, b.sent_by), ("sent", 25, self.user))

    def test_refuses_when_quota_is_short(self):
        with mock.patch("lineops.customer_line.requests.get", side_effect=fake_get(followers=50, blocks=0, used=180)), \
                mock.patch("lineops.customer_line.requests.post") as post:
            res = self.send(confirm=True)
        self.assertFalse(res["ok"])
        self.assertIn("今月の残り（20通）", res["error"])
        post.assert_not_called()

    def test_photo_is_saved_and_sent_as_image(self):
        from PIL import Image

        buf = io.BytesIO()
        Image.new("RGB", (40, 30), (200, 100, 50)).save(buf, "JPEG")
        photo = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
        with self.settings(MEDIA_ROOT=self.media), \
                mock.patch("lineops.customer_line.requests.get", side_effect=fake_get()), \
                mock.patch("lineops.customer_line.requests.post", return_value=Resp()) as post:
            res = self.send(image=photo, confirm=True)
        self.assertTrue(res["ok"])
        messages = post.call_args.kwargs["json"]["messages"]
        self.assertEqual([m["type"] for m in messages], ["text", "image"])
        self.assertTrue(messages[1]["originalContentUrl"].startswith("https://"))

    def test_broken_photo_is_rejected(self):
        with self.settings(MEDIA_ROOT=self.media), mock.patch("lineops.customer_line.requests.post") as post:
            res = self.send(image="data:image/jpeg;base64,AAAA", confirm=True)
        self.assertFalse(res["ok"])
        post.assert_not_called()

    def test_test_send_goes_only_to_me(self):
        with mock.patch("lineops.customer_line.requests.post", return_value=Resp()) as post:
            res = self.send(mode="test")
        self.assertTrue(res["ok"])
        self.assertTrue(post.call_args.args[0].endswith("/message/push"))
        self.assertEqual(post.call_args.kwargs["json"]["to"], "Uowner")
        self.assertEqual(CustomerBroadcast.objects.get().status, "test")


class CalendarPageTests(TestCase):
    def test_calendar_page_and_image(self):
        from django.utils import timezone

        media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, media, ignore_errors=True)
        today = timezone.localdate()
        res = self.client.get("/calendar/")
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, f"/calendar/{today.year}-{today.month}.jpg")
        with self.settings(MEDIA_ROOT=media):
            img = self.client.get(f"/calendar/{today.year}-{today.month}.jpg")
            self.assertEqual(img["Content-Type"], "image/jpeg")
            self.assertEqual(self.client.get("/calendar/2000-1.jpg").status_code, 404)
