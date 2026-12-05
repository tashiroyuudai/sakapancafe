"""セキュリティ・個人情報の取り扱いに関するテスト。"""
import json
from datetime import timedelta
from unittest import mock

from django.apps import apps
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from sakapansite.models import Category, Menu, StoreSettings
from .models import Reservation

NO_EXTERNAL = override_settings(
    GOOGLE_CALENDAR_ID="",
    GOOGLE_SERVICE_ACCOUNT_FILE="",
    DISCORD_WEBHOOK_URL="",
    GOOGLE_PLACES_API_KEY="",
    GOOGLE_PLACE_ID="",
    TURNSTILE_SITE_KEY="",
    TURNSTILE_SECRET_KEY="",
)
DISCORD = "https://discord.com/api/webhooks/1/x"
PERSONAL_FIELDS = {"name", "phone", "email", "note", "message"}


@NO_EXTERNAL
class SecurityTests(TestCase):
    def setUp(self):
        cache.clear()
        self.store = StoreSettings.get_solo()
        self.cat = Category.objects.create(category="サンドイッチ", sort_order=1)
        self.menu = Menu.objects.create(title="ヘルシーサンド", category=self.cat, price=800)
        self.day = timezone.localdate() + timedelta(days=3)

    def reserve(self, **overrides):
        payload = {
            "reservation_type": "seat",
            "date": self.day.isoformat(),
            "time_slot": "11:00",
            "guests": 2,
            "name": "甲府 花子",
            "phone": "090-1234-5678",
            "email": "hanako@example.com",
            "note": "窓際希望",
        }
        payload.update(overrides)
        return self.client.post(
            reverse("calendarapp:reservation-submit-api"),
            data=json.dumps(payload),
            content_type="application/json",
            **overrides.pop("_headers", {}),
        )

    # --- 顧客情報を DB に残さない ---------------------------------------------
    def test_no_model_stores_customer_fields(self):
        for model in apps.get_app_config("calendarapp").get_models():
            self.assertFalse(PERSONAL_FIELDS & {f.name for f in model._meta.fields}, model)
        self.assertNotIn("contactmessage", [m._meta.model_name for m in apps.get_app_config("sakapansite").get_models()])

    def test_reservation_row_has_no_personal_data(self):
        self.assertEqual(self.reserve().status_code, 201)
        row = Reservation.objects.values().get()
        dumped = json.dumps(row, default=str, ensure_ascii=False)
        for secret in ("甲府", "090-1234-5678", "hanako@example.com", "窓際"):
            self.assertNotIn(secret, dumped)

    def test_contact_is_not_saved_and_goes_to_discord(self):
        with override_settings(DISCORD_WEBHOOK_URL=DISCORD), mock.patch("sakapansite.notifications._post_json") as post:
            res = self.client.post(
                reverse("sakapansite:contact-api"),
                data=json.dumps({"name": "山田", "email": "a@example.com", "message": "質問です"}),
                content_type="application/json",
            )
        self.assertEqual(res.status_code, 201)
        self.assertNotIn("contact_id", res.json())
        self.assertIn("質問です", post.call_args.args[1]["embeds"][0]["description"])

    def test_contact_discord_failure_returns_error(self):
        with override_settings(DISCORD_WEBHOOK_URL=DISCORD), mock.patch(
            "sakapansite.notifications._post_json", side_effect=OSError("down")
        ):
            res = self.client.post(
                reverse("sakapansite:contact-api"),
                data=json.dumps({"name": "山田", "email": "a@example.com", "message": "質問です"}),
                content_type="application/json",
            )
        self.assertEqual(res.status_code, 503)

    def test_reservation_rolled_back_when_nothing_delivered(self):
        with override_settings(DISCORD_WEBHOOK_URL=DISCORD), mock.patch(
            "sakapansite.notifications._post_json", side_effect=OSError("down")
        ):
            res = self.reserve()
        self.assertEqual(res.status_code, 400)
        self.assertEqual(Reservation.objects.count(), 0)  # 連絡先の無い予約で席が埋まらない

    # --- 通知文の偽装・注入を防ぐ ---------------------------------------------
    def test_discord_markdown_and_fake_lines_are_neutralized(self):
        with override_settings(DISCORD_WEBHOOK_URL=DISCORD), mock.patch("sakapansite.notifications._post_json") as post:
            res = self.reserve(
                name="悪い人\n予約番号: SKP-FAKE",
                note="[ここをクリック](https://evil.example) @everyone‮",
            )
        self.assertEqual(res.status_code, 201)
        payload = post.call_args.args[1]
        text = payload["embeds"][0]["description"]
        self.assertEqual(payload["allowed_mentions"], {"parse": []})
        self.assertNotIn("\n予約番号: SKP-FAKE", text)  # 名前の改行で偽の行を作れない
        self.assertNotIn("[ここをクリック](https://evil.example)", text)  # 偽装リンクにならない
        self.assertNotIn("‮", text)  # 文字の向きを反転させる制御文字は除去

    def test_calendar_description_escapes_html(self):
        from calendarapp.google_calendar import customer_block

        text = customer_block({"name": "<a href=x>", "phone": "1", "email": "", "note": "<script>"})
        self.assertNotIn("<", text)
        self.assertNotIn(">", text)

    def test_calendar_update_keeps_customer_info_from_event(self):
        from calendarapp.google_calendar import CUSTOMER_MARKER, sync_reservation

        session = mock.MagicMock()
        session.get.return_value.status_code = 200
        session.get.return_value.json.return_value = {
            "description": f"予約番号: X\nステータス: 受付\n\n{CUSTOMER_MARKER}\nお名前: 甲府 花子 様"
        }
        session.put.return_value.status_code = 200
        r = Reservation.objects.create(date=self.day, time_slot=timezone.now().time().replace(microsecond=0),
                                       google_event_id="evt1", status="confirmed")
        with override_settings(GOOGLE_CALENDAR_ID="c@x", GOOGLE_SERVICE_ACCOUNT_FILE="/x.json"), mock.patch(
            "calendarapp.google_calendar._session", return_value=session
        ):
            self.assertEqual(sync_reservation(r), "updated")
        description = session.put.call_args.kwargs["json"]["description"]
        self.assertIn("ステータス: 確定", description)
        self.assertIn("お名前: 甲府 花子 様", description)

    # --- 不正なリクエスト -------------------------------------------------------
    def test_malformed_json_is_rejected(self):
        for body in ("[1,2,3]", "\"text\"", "{bad json", "x" * 40000):
            res = self.client.post(reverse("calendarapp:reservation-submit-api"), data=body,
                                   content_type="application/json")
            self.assertEqual(res.status_code, 400, body[:20])

    def test_rate_limit_cannot_be_bypassed_with_forwarded_header(self):
        url = reverse("sakapansite:contact-api")
        codes = []
        for i in range(10):
            res = self.client.post(
                url,
                data=json.dumps({"name": "連投", "email": "a@example.com", "message": "x"}),
                content_type="application/json",
                HTTP_X_FORWARDED_FOR=f"10.0.0.{i}",  # 毎回違う IP を名乗っても
            )
            codes.append(res.status_code)
        self.assertIn(429, codes)

    def test_sql_like_input_is_treated_as_text(self):
        res = self.client.get(reverse("calendarapp:availability-api"), {"date": "x' OR 1=1 --"})
        self.assertEqual(res.status_code, 400)
        res = self.reserve(name="'; DROP TABLE calendarapp_reservation; --")
        self.assertEqual(res.status_code, 201)
        self.assertEqual(Reservation.objects.count(), 1)

    # --- 画面側 ---------------------------------------------------------------
    def test_security_headers_and_no_inline_script(self):
        res = self.client.get(reverse("sakapansite:index"))
        self.assertIn("script-src 'self'", res["Content-Security-Policy"])
        self.assertIn("frame-ancestors 'none'", res["Content-Security-Policy"])
        html = res.content.decode()
        self.assertNotIn("<script>", html)  # 実行される埋め込みスクリプトが無い
        self.assertIn('id="sakapanReservationConfig" type="application/json"', html)
        self.assertNotIn("店舗管理画面", html)

    def test_menu_title_cannot_break_out_of_script(self):
        Menu.objects.create(title="</script><script>alert(1)</script>", category=self.cat, price=100)
        html = self.client.get(reverse("sakapansite:index")).content.decode()
        self.assertNotIn("<script>alert(1)", html)

    def test_hidden_menu_detail_returns_404(self):
        hidden = Menu.objects.create(title="準備中", category=self.cat, price=100, is_available=False)
        self.assertEqual(self.client.get(reverse("sakapansite:data-detail", args=[hidden.pk])).status_code, 404)

    def test_api_responses_are_not_cached(self):
        res = self.client.get(reverse("calendarapp:availability-api"))
        self.assertEqual(res["Cache-Control"], "no-store")
