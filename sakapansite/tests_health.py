import tempfile
from datetime import timedelta
from unittest import mock

from django.test import TestCase, override_settings
from django.utils import timezone

from sakapansite import health


class HealthTests(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.override = override_settings(BASE_DIR=self.tmp.name, STORE_SCHEDULE_CALENDAR_ID="x", GBP_LOCATION="")
        self.override.enable()
        self.addCleanup(self.override.disable)

    def test_healthz_ng_without_heartbeat(self):
        res = self.client.get("/healthz")
        self.assertEqual(res.status_code, 503)
        self.assertEqual(res.content, b"ng")

    def test_healthz_ok_with_fresh_heartbeat(self):
        health.mark("heartbeat")
        res = self.client.get("/healthz")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.content, b"ok")

    def test_healthz_ng_with_stale_heartbeat(self):
        old = timezone.now() - timedelta(minutes=30)
        with mock.patch("django.utils.timezone.now", return_value=old):
            health.mark("heartbeat")
        self.assertEqual(self.client.get("/healthz").status_code, 503)

    @mock.patch("sakapansite.health._cert_days_left", return_value=60)
    @mock.patch("sakapansite.health._mem_available_mb", return_value=400)
    def test_daily_ok_when_all_fresh(self, *_):
        health.mark("backup")
        health.mark("calendar_sync")
        health.mark("purge")
        self.assertEqual(health.daily_problems(), [])

    @mock.patch("sakapansite.health._cert_days_left", return_value=5)
    @mock.patch("sakapansite.health._mem_available_mb", return_value=50)
    def test_daily_reports_problems(self, *_):
        problems = health.daily_problems()
        text = "\n".join(problems)
        self.assertIn("証明書の期限が残り 5 日", text)
        self.assertIn("空きメモリが 50MB", text)
        self.assertIn("バックアップ", text)
        self.assertIn("さかぱん営業日", text)
