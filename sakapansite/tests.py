import json
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from .models import Category, ContactMessage, Menu, StoreSettings

from django.test import override_settings

# テストでは本物の Google カレンダー / Discord / Places API に送らない（.env の設定を無効化）
NO_EXTERNAL = override_settings(
    GOOGLE_CALENDAR_ID="",
    GOOGLE_SERVICE_ACCOUNT_FILE="",
    DISCORD_WEBHOOK_URL="",
    GOOGLE_PLACES_API_KEY="",
    GOOGLE_PLACE_ID="",
)



@NO_EXTERNAL
class LpAndContactTests(TestCase):
    def setUp(self):
        cache.clear()
        self.store = StoreSettings.get_solo()
        self.cat = Category.objects.create(category="サンドイッチ", sort_order=1)
        self.menu_confirmed = Menu.objects.create(
            title="ヘルシーサンド",
            category=self.cat,
            price=800,
            is_price_confirmed=True,
            body="野菜たっぷりサンド",
        )
        self.menu_unconfirmed = Menu.objects.create(
            title="たまご焼きサンド",
            category=self.cat,
            price=None,
            price_text="価格は店頭にてご確認ください",
            is_price_confirmed=False,
        )

    def test_index_renders_all_required_sections(self):
        res = self.client.get(reverse("sakapansite:index"))
        self.assertEqual(res.status_code, 200)
        html = res.content.decode("utf-8")
        self.assertIn("さかぱん cafe", html)
        self.assertIn("ヘルシーサンド", html)
        self.assertIn("800円", html)
        self.assertIn("価格確認中", html)
        self.assertIn("現金、PayPay（カード不可）", html)
        self.assertIn("tabelog.com/yamanashi/A1901/A190101/19013836/", html)
        self.assertNotIn("ホームページ鋭意製作中", html)
        self.assertNotIn("comming soon", html)

    def test_menu_and_detail_pages_without_image(self):
        res_menu = self.client.get(reverse("sakapansite:menu"))
        self.assertEqual(res_menu.status_code, 200)
        res_detail = self.client.get(reverse("sakapansite:data-detail", args=[self.menu_confirmed.pk]))
        self.assertEqual(res_detail.status_code, 200)

    def test_contact_submit_demo_mode(self):
        payload = {
            "name": "テスト 太郎",
            "email": "taro@example.com",
            "phone": "090-1111-2222",
            "message": "営業時間を教えてください。",
            "website": "",
        }
        res = self.client.post(
            reverse("sakapansite:contact-api"),
            data=json.dumps(payload),
            content_type="application/json",
        )
        self.assertEqual(res.status_code, 201)
        body = res.json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["notification_status"], "demo")
        self.assertEqual(ContactMessage.objects.count(), 1)

    def test_contact_honeypot_blocked(self):
        payload = {
            "name": "スパム",
            "email": "spam@example.com",
            "message": "buy now",
            "website": "https://spam.example.com",
        }
        res = self.client.post(
            reverse("sakapansite:contact-api"),
            data=json.dumps(payload),
            content_type="application/json",
        )
        self.assertEqual(res.status_code, 400)
        self.assertEqual(ContactMessage.objects.count(), 0)
