"""閲覧の集計（自作の計測）のテスト。"""
import json
from datetime import date, timedelta
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone

from sakapansite import stats
from sakapansite.models import PageStat


class CollectTests(TestCase):
    def setUp(self):
        cache.clear()

    def send(self, events, ua="Mozilla/5.0 (iPhone)", **extra):
        return self.client.post("/api/s", data=json.dumps({"e": events}), content_type="text/plain", HTTP_USER_AGENT=ua, **extra)

    def counts(self):
        return {p.key: p.count for p in PageStat.objects.all()}

    def test_counts_and_adds_up(self):
        self.assertEqual(self.send(["pv:mobile", "vi:mobile", "v:top-reservation", "c:top-access:tel"]).status_code, 204)
        self.send(["pv:mobile", "c:top-access:tel", "c:top-access:tel"])
        c = self.counts()
        self.assertEqual((c["pv:mobile"], c["vi:mobile"], c["c:top-access:tel"]), (2, 1, 3))
        self.assertEqual(PageStat.objects.first().date, timezone.localdate())

    def test_ignores_junk_bots_and_other_sites(self):
        self.send(["bad key", "zz:top", "<script>", 123, "pv:" + "a" * 100])
        self.send(["pv:mobile"], ua="Googlebot/2.1")
        self.send(["pv:mobile"], HTTP_ORIGIN="https://evil.example.com")
        self.client.post("/api/s", data="not json", content_type="text/plain")
        self.assertEqual(self.counts(), {})

    def test_rate_limited(self):
        for _ in range(125):
            self.send(["pv:pc"])
        self.assertEqual(self.counts()["pv:pc"], 120)

    def test_key_cap_per_day(self):
        with mock.patch.object(stats, "MAX_KEYS_PER_DAY", 2):
            self.send(["c:top-a:x", "c:top-a:y", "c:top-a:z"])
            self.send(["c:top-a:x"])
        self.assertEqual(self.counts(), {"c:top-a:x": 2, "c:top-a:y": 1})

    def test_purge_old(self):
        today = date(2027, 6, 1)
        PageStat.objects.create(date=today - timedelta(days=401), key="pv:pc", count=1)
        PageStat.objects.create(date=today - timedelta(days=10), key="pv:pc", count=1)
        self.assertEqual(stats.purge_old(today), 1)


class SummaryTests(TestCase):
    def setUp(self):
        self.monday = date(2027, 1, 11)
        d = date(2027, 1, 5)  # 先週の火曜
        data = {
            "vi:mobile": 8, "vi:pc": 2, "pv:mobile": 12, "pv:pc": 3, "pg:top": 10, "pg:menu": 5,
            "rf:google": 6, "rf:instagram": 4, "v:top-reservation": 5, "v:top-contact": 2,
            "f:res-date": 3, "f:res-time": 2, "f:res-input": 2, "f:res-submit": 2, "f:res-done": 1,
            "e:res-email": 1, "c:top-access:tel": 4, "c:top-hero:to-reservation": 3, "c:menu-body:menu-detail": 1,
        }
        for k, n in data.items():
            PageStat.objects.create(date=d, key=k, count=n)
        PageStat.objects.create(date=date(2026, 12, 29), key="vi:pc", count=4)  # その前の週

    def test_summary(self):
        s = stats.summarize(date(2027, 1, 4), date(2027, 1, 10))
        self.assertEqual((s["visits"], s["prev_visits"], s["views"]), (10, 4, 15))
        self.assertEqual(s["devices"][0], {"label": "スマホ", "n": 8, "pct": 80})
        self.assertEqual(s["sections"][3]["pct"], 50)  # 予約欄まで 5/10
        funnel = s["res_funnel"]
        self.assertEqual([r["n"] for r in funnel], [5, 3, 2, 2, 2, 1])
        self.assertEqual(funnel[1]["drop"], 2)
        self.assertEqual(s["res_errors"], [{"label": "メール", "n": 1}])
        self.assertEqual(s["clicks"][0], {"label": "電話をかける", "where": "アクセス・営業時間", "n": 4})
        self.assertIn({"label": "「予約」へ移動", "where": "hero", "n": 3}, s["clicks"])
        self.assertIn({"label": "メニューの詳細", "where": "メニュー一覧 その他", "n": 1}, s["clicks"])

    def test_weekly_text(self):
        title, body = stats.weekly_text(self.monday)
        self.assertIn("1/4〜1/10", title)
        self.assertIn("訪問 10回（前の週より +6）", body)
        self.assertIn("スマホ 80%", body)
        self.assertIn("予約欄まで見た: 50%", body)
        self.assertIn("受付完了 1", body)

    def test_dashboard_needs_admin_login(self):
        url = f"/{settings.ADMIN_URL}stats/"
        res = self.client.get(url)
        self.assertEqual(res.status_code, 302)
        self.assertIn(f"/{settings.ADMIN_URL}login/", res["Location"])
        admin = get_user_model().objects.create_superuser("adm", "adm@example.com", "pass-12345")
        self.client.force_login(admin)
        page = self.client.get(url + "?days=30").content.decode()
        self.assertIn("予約の流れ", page)
        self.assertIn("閲覧の集計", page)

    def test_weekly_runs_once_on_monday(self):
        from datetime import datetime

        from calendarapp.management.commands.run_scheduler import Command

        with mock.patch("sakapansite.stats.send_weekly") as sent, \
                mock.patch("sakapansite.notifications.discord_enabled", return_value=True), \
                mock.patch("sakapansite.health.last", return_value=None), mock.patch("sakapansite.health.mark"):
            Command().weekly_stats(timezone.make_aware(datetime(2027, 1, 11, 8, 0)))
            sent.assert_not_called()
            Command().weekly_stats(timezone.make_aware(datetime(2027, 1, 12, 9, 0)))
            sent.assert_not_called()
            Command().weekly_stats(timezone.make_aware(datetime(2027, 1, 11, 8, 30)))
            sent.assert_called_once()
