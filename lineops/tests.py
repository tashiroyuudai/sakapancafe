import base64
import hashlib
import hmac
import json
from unittest import mock

from django.core.cache import cache
from django.test import TestCase, override_settings

from lineops import line_api
from lineops.models import LineUser

SECRET = "test-channel-secret"


def sign(body: bytes) -> str:
    return base64.b64encode(hmac.new(SECRET.encode(), body, hashlib.sha256).digest()).decode()


def text_event(user_id: str, text: str) -> dict:
    return {
        "type": "message",
        "replyToken": "rt",
        "source": {"type": "user", "userId": user_id},
        "message": {"type": "text", "text": text},
    }


@override_settings(LINE_CHANNEL_SECRET=SECRET, LINE_CHANNEL_ACCESS_TOKEN="token", DISCORD_WEBHOOK_URL="")
class WebhookTests(TestCase):
    def setUp(self):
        cache.clear()
        p1 = mock.patch("lineops.line_api.reply")
        p2 = mock.patch("lineops.line_api.profile_name", return_value="テスト太郎")
        self.reply = p1.start()
        p2.start()
        self.addCleanup(mock.patch.stopall)

    def post(self, events, *, signature=None):
        body = json.dumps({"events": events}).encode()
        return self.client.post(
            "/line/webhook", data=body, content_type="application/json",
            HTTP_X_LINE_SIGNATURE=signature if signature is not None else sign(body),
        )

    def test_rejects_bad_signature(self):
        res = self.post([text_event("U1", "テストON")], signature="bad")
        self.assertEqual(res.status_code, 403)

    def test_verify_request_with_no_events(self):
        self.assertEqual(self.post([]).status_code, 200)

    def test_unknown_user_gets_no_reply(self):
        self.post([text_event("Ustranger", "こんにちは")])
        self.reply.assert_not_called()
        self.assertFalse(LineUser.objects.exists())

    def test_register_with_code_once(self):
        code, _ = line_api.issue_code(LineUser.ROLE_OWNER)
        self.post([text_event("Uowner", f"登録 {code.lower()}")])
        user = LineUser.objects.get(user_id="Uowner")
        self.assertEqual(user.role, LineUser.ROLE_OWNER)
        self.reply.assert_called_once()
        # 同じ合言葉はもう使えない
        self.post([text_event("Uother", code)])
        self.assertFalse(LineUser.objects.filter(user_id="Uother").exists())

    def test_lockout_after_failures(self):
        for _ in range(5):
            self.post([text_event("Ubad", "AAAAAAAA")])
        code, _ = line_api.issue_code(LineUser.ROLE_OWNER)
        self.post([text_event("Ubad", code)])
        self.assertFalse(LineUser.objects.filter(user_id="Ubad").exists())

    def test_test_mode_only_for_developer(self):
        LineUser.objects.create(user_id="Uowner", role=LineUser.ROLE_OWNER)
        LineUser.objects.create(user_id="Udev", role=LineUser.ROLE_DEVELOPER)
        self.post([text_event("Uowner", "テストON")])
        self.assertFalse(line_api.test_mode_on())
        self.post([text_event("Udev", "ﾃｽﾄ on")])
        self.assertTrue(line_api.test_mode_on())
        self.post([text_event("Udev", "テストOFF")])
        self.assertFalse(line_api.test_mode_on())

    def test_inactive_user_is_ignored(self):
        LineUser.objects.create(user_id="Udev", role=LineUser.ROLE_DEVELOPER, is_active=False)
        self.post([text_event("Udev", "テストON")])
        self.assertFalse(line_api.test_mode_on())
