"""Googleカレンダー「さかぱん営業日」の取り込みと、営業日カレンダー画像。"""
from datetime import date, time, timedelta
from unittest import mock

from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from sakapansite.models import StoreSettings
from sakapansite.schedule_image import build_month_image, render_schedule_image
from .models import Calendar, Reservation, ScheduleNews, SpecialHours
from .store_calendar import apply_plan, build_plan, classify, event_dates, parse_hours

NO_EXTERNAL = override_settings(
    GOOGLE_CALENDAR_ID="",
    GOOGLE_SERVICE_ACCOUNT_FILE="",
    STORE_SCHEDULE_CALENDAR_ID="",
    DISCORD_WEBHOOK_URL="",
    GOOGLE_PLACES_API_KEY="",
    GOOGLE_PLACE_ID="",
    TURNSTILE_SITE_KEY="",
    TURNSTILE_SECRET_KEY="",
)


def allday(d: date, title: str, days: int = 1) -> dict:
    return {"summary": title, "start": {"date": d.isoformat()}, "end": {"date": (d + timedelta(days=days)).isoformat()}}


class TitleRulesTests(TestCase):
    def test_classify(self):
        for title in ("休み", "店休日", "お休み", "臨時休業", "年末年始休業"):
            self.assertEqual(classify(title), "closed", title)
        for title in ("12:00～18:00", "営業時間 12:00〜18:00", "１２：００～１８：００", "12時-18時", "11:30~15:00営業"):
            self.assertEqual(classify(title), "hours", title)
        for title in ("クリスマスイベント", "新商品 いちごサンド発売", "12月の新メニュー"):
            self.assertEqual(classify(title), "news", title)

    def test_parse_hours(self):
        self.assertEqual(parse_hours("12:00～18:00"), (time(12), time(18)))
        self.assertEqual(parse_hours("１２：００〜１５：３０"), (time(12), time(15, 30)))
        self.assertEqual(parse_hours("12時〜15時半"), (time(12), time(15, 30)))
        self.assertIsNone(parse_hours("18:00～12:00"))  # 逆転は無効
        self.assertIsNone(parse_hours("25:00～26:00"))

    def test_event_dates(self):
        d = date(2026, 12, 29)
        self.assertEqual(event_dates(allday(d, "休み", 3)), (d, date(2026, 12, 31)))
        timed = {"start": {"dateTime": "2026-12-05T12:00:00+09:00"}, "end": {"dateTime": "2026-12-05T18:00:00+09:00"}}
        self.assertEqual(event_dates(timed), (date(2026, 12, 5), date(2026, 12, 5)))


@NO_EXTERNAL
class ApplyPlanTests(TestCase):
    def setUp(self):
        self.store = StoreSettings.get_solo()  # 11:00〜17:00
        self.today = timezone.localdate()
        self.end = self.today + timedelta(days=400)
        self.start = self.today - timedelta(days=31)

    def plan(self, events):
        return build_plan(events, self.start, self.end)

    def test_import_closed_hours_and_news(self):
        d1, d2, d3 = (self.today + timedelta(days=n) for n in (3, 5, 9))
        events = [allday(d1, "休み", 2), allday(d2, "12:00～18:00"), allday(d3, "クリスマスイベント")]
        apply_plan(self.plan(events), self.store, self.today, self.end)
        self.assertEqual(
            sorted(Calendar.objects.filter(source="gcal").values_list("date", flat=True)), [d1, d1 + timedelta(days=1)]
        )
        self.assertTrue(Calendar.objects.get(date=d1).is_temporary)
        h = SpecialHours.objects.get(date=d2)
        self.assertEqual((h.open_time, h.close_time, h.source), (time(12), time(18), "gcal"))
        self.assertEqual(ScheduleNews.objects.get().title, "クリスマスイベント")

    def test_deleted_event_is_removed_and_manual_kept(self):
        d = self.today + timedelta(days=4)
        manual = self.today + timedelta(days=6)
        Calendar.objects.create(date=manual, reason="手動", source="manual")
        apply_plan(self.plan([allday(d, "休"), allday(manual, "休")]), self.store, self.today, self.end)
        self.assertEqual(Calendar.objects.filter(date=manual).count(), 1)  # 手動の日に重ねて作らない
        apply_plan(self.plan([]), self.store, self.today, self.end)
        self.assertFalse(Calendar.objects.filter(date=d).exists())
        self.assertTrue(Calendar.objects.filter(date=manual, source="manual").exists())

    def test_manual_special_hours_not_overwritten(self):
        d = self.today + timedelta(days=2)
        SpecialHours.objects.create(date=d, open_time=time(13), close_time=time(16), source="manual")
        apply_plan(self.plan([allday(d, "12:00～18:00")]), self.store, self.today, self.end)
        self.assertEqual(SpecialHours.objects.get(date=d).open_time, time(13))

    def test_conflicting_reservations_reported(self):
        d = self.today + timedelta(days=2)
        Reservation.objects.create(date=d, time_slot=time(11, 0), guests=2)
        result = apply_plan(self.plan([allday(d, "店休")]), self.store, self.today, self.end)
        self.assertEqual(len(result.closed_conflicts), 1)

    def test_closed_wins_over_hours_same_day(self):
        d = self.today + timedelta(days=2)
        apply_plan(self.plan([allday(d, "休み"), allday(d, "12:00～15:00")]), self.store, self.today, self.end)
        self.assertTrue(Calendar.objects.filter(date=d).exists())
        self.assertFalse(SpecialHours.objects.filter(date=d).exists())

    def test_news_shown_on_top_page_escaped(self):
        d = self.today + timedelta(days=3)
        apply_plan(self.plan([allday(d, "<script>新商品</script>")]), self.store, self.today, self.end)
        html = self.client.get(reverse("sakapansite:index")).content.decode()
        self.assertIn("&lt;script&gt;新商品&lt;/script&gt;", html)
        self.assertNotIn("<script>新商品", html)


@NO_EXTERNAL
class ScheduleImageTests(TestCase):
    def test_reminder_text(self):
        from .management.commands.run_scheduler import image_day
        from .store_calendar import reminder_text

        self.assertEqual(image_day(2026, 12) - 1, 28)  # 12月は28日に予告、29日に発行
        Calendar.objects.create(date=date(2027, 1, 2), reason="休")
        SpecialHours.objects.create(date=date(2027, 1, 9), open_time=time(12), close_time=time(18))
        title, body = reminder_text(2027, 1)
        self.assertIn("明日は1月の営業日カレンダー発行日", title)
        self.assertIn("明日がカレンダー発行日です。", body)
        self.assertIn("明日朝7時までに", body)
        self.assertIn("お休み: 2（土）", body)
        self.assertIn("9（土）12:00〜18:00", body)

    def test_render_png(self):
        png = render_schedule_image(
            2026, 12, {date(2026, 12, 8)}, {date(2026, 12, 5): (time(12), time(18))},
            open_time=time(11), close_time=time(17),
        )
        self.assertTrue(png.startswith(b"\x89PNG"))

    def test_build_from_db_and_admin_send(self):
        Calendar.objects.create(date=date(2027, 1, 12), reason="休み")
        self.assertTrue(build_month_image(2027, 1).startswith(b"\x89PNG"))
        from django.contrib.auth import get_user_model

        admin = get_user_model().objects.create_superuser("adm", "adm@example.com", "pass-12345")
        self.client.force_login(admin)
        page = self.client.get(reverse("admin:calendarapp_calendar_changelist")).content.decode()
        self.assertIn("来月分の営業日カレンダー画像をDiscordに送る", page)
        self.assertEqual(self.client.get(reverse("admin:calendarapp_schedulenews_changelist")).status_code, 200)
        with mock.patch("sakapansite.schedule_image.send_month_image", return_value=True) as sent:
            res = self.client.post(reverse("admin:calendarapp_send_schedule_image"), {"which": "next"})
        self.assertEqual(res.status_code, 302)
        sent.assert_called_once()
        self.assertEqual(self.client.get(reverse("admin:calendarapp_send_schedule_image")).status_code, 405)


class ReissueImageTests(TestCase):
    """発行済みの月の休み・営業時間が変わったら、朝夜の取り込みのあとに作り直して送る。"""

    def setUp(self):
        import tempfile
        from pathlib import Path

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patcher = mock.patch("sakapansite.schedule_image._issued_path", return_value=Path(self.tmp.name) / "issued.json")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_baseline_same_changed(self):
        from sakapansite import schedule_image as si

        with mock.patch("sakapansite.notifications.send_discord_file", return_value=True) as discord, \
                mock.patch("lineops.notify.push_image", return_value=True) as line:
            self.assertEqual(si.reissue_if_changed(2027, 1), "baseline")
            self.assertEqual(si.reissue_if_changed(2027, 1), "same")
            Calendar.objects.create(date=date(2027, 1, 20), reason="休み")
            self.assertEqual(si.reissue_if_changed(2027, 1), "sent")
            self.assertEqual(si.reissue_if_changed(2027, 1), "same")
            # 他の月の変更では作り直さない
            Calendar.objects.create(date=date(2027, 3, 3), reason="休み")
            self.assertEqual(si.reissue_if_changed(2027, 1), "same")
        self.assertEqual(discord.call_count, 1)
        self.assertIn("作り直しました", discord.call_args[0][0])
        self.assertIn("貼り替えて", line.call_args[0][0])

    def test_normal_send_records(self):
        from sakapansite import schedule_image as si

        with mock.patch("sakapansite.notifications.send_discord_file", return_value=True), \
                mock.patch("lineops.notify.push_image", return_value=False):
            self.assertTrue(si.send_month_image(2027, 2))
            self.assertEqual(si.reissue_if_changed(2027, 2), "same")

    def test_failed_send_retries_next_time(self):
        from sakapansite import schedule_image as si

        si.reissue_if_changed(2027, 1)
        SpecialHours.objects.create(date=date(2027, 1, 9), open_time=time(12), close_time=time(15))
        with mock.patch("sakapansite.notifications.send_discord_file", return_value=False), \
                mock.patch("lineops.notify.push_image", return_value=False):
            self.assertEqual(si.reissue_if_changed(2027, 1), "failed")
        with mock.patch("sakapansite.notifications.send_discord_file", return_value=True), \
                mock.patch("lineops.notify.push_image", return_value=True):
            self.assertEqual(si.reissue_if_changed(2027, 1), "sent")

    def test_scheduler_months(self):
        from datetime import datetime

        from calendarapp.management.commands.run_scheduler import Command

        cmd = Command()
        with mock.patch("sakapansite.schedule_image.reissue_if_changed", return_value="same") as re:
            cmd.reissue_images(datetime(2026, 12, 10, 7, 0))
            self.assertEqual([c.args for c in re.call_args_list], [(2026, 12)])
            re.reset_mock()
            cmd.reissue_images(datetime(2026, 12, 29, 19, 0))
            self.assertEqual([c.args for c in re.call_args_list], [(2026, 12), (2027, 1)])
