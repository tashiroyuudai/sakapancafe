"""営業日の変更の知らせを、30分後に1通にまとめて送る。"""
from datetime import timedelta
from unittest import mock

from django.test import TestCase, override_settings
from django.utils import timezone

from sakapansite import notifications as n
from sakapansite.models import PendingNotice

HOOK = override_settings(DISCORD_WEBHOOK_URL="https://discord.com/api/webhooks/1/x")


@HOOK
class DigestTests(TestCase):
    def test_waits_then_sends_one_message(self):
        n.queue_notice("owner", "12/28（月）→ 休み（店主）")
        n.queue_notice("gbp", "追加：12/28 休み")
        n.queue_notice("owner", "12/29（火）→ 休み（店主）")
        with mock.patch("sakapansite.notifications.send_discord") as sent:
            self.assertEqual(n.flush_notices(), 0)  # まだ30分たっていない
            later = timezone.now() + timedelta(minutes=31)
            self.assertEqual(n.flush_notices(later), 3)
            self.assertEqual(n.flush_notices(later), 0)
        sent.assert_called_once()
        subject, body = sent.call_args[0][:2]
        self.assertIn("営業日の変更のまとめ（3件）", subject)
        self.assertLess(body.index("12/29"), body.index("Googleマップ"))  # まとまりごとに並ぶ
        self.assertFalse(PendingNotice.objects.exists())

    def test_keeps_items_if_discord_fails(self):
        n.queue_notice("owner", "x")
        with mock.patch("sakapansite.notifications.send_discord", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                n.flush_notices(force=True)
        self.assertEqual(PendingNotice.objects.count(), 1)

    @override_settings(DISCORD_WEBHOOK_URL="")
    def test_nothing_queued_without_discord(self):
        n.queue_notice("owner", "x")
        self.assertFalse(PendingNotice.objects.exists())

    def test_owner_change_is_queued_but_conflicts_are_immediate(self):
        from datetime import date

        from lineops import owner_calendar as oc
        from lineops.models import LineUser

        user = LineUser.objects.create(user_id="U1", role=LineUser.ROLE_OWNER)
        with mock.patch("sakapansite.notifications.send_discord") as sent:
            oc._tell_developer(user, date(2027, 1, 5), "休み", 0)
            sent.assert_not_called()
            oc._tell_developer(user, date(2027, 1, 6), "休み", 2)
            sent.assert_called_once()
        self.assertEqual(PendingNotice.objects.count(), 1)
