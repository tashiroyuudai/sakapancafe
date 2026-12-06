from datetime import date, timedelta
from unittest import mock

from django.test import TestCase
from django.utils import timezone

from calendarapp.models import Calendar, SpecialHours


class ClosureWindowTests(TestCase):
    """トップページのお休み表示は、今日から来月末までだけ出す。"""

    def test_only_this_and_next_month(self):
        today = date(2026, 12, 10)
        fixed = timezone.make_aware(timezone.datetime(2026, 12, 10, 9, 0))
        for d in [date(2026, 12, 5), date(2026, 12, 20), date(2027, 1, 31), date(2027, 2, 1)]:
            Calendar.objects.create(date=d, is_temporary=True)
        for d in [date(2027, 1, 15), date(2027, 2, 15)]:
            SpecialHours.objects.create(date=d, open_time="12:00", close_time="15:00")
        with mock.patch("django.utils.timezone.now", return_value=fixed):
            res = self.client.get("/")
        months = res.context["closure_months"]
        self.assertEqual([m["label"] for m in months], ["2026年12月", "2027年1月"])
        self.assertEqual(months[0]["days"], "20（日）")
        self.assertEqual(len(res.context["special_hours_lines"]), 1)
        self.assertIn("1月15日", res.context["special_hours_lines"][0])
