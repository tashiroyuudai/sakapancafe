"""Google の特別営業時間（営業時間が変わる日）の取り込みと、予約枠への反映。"""
from datetime import date, time, timedelta

from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from sakapansite.models import StoreSettings
from .google_hours import apply_special_hours, compute_closed_dates, compute_day_hours
from .models import Reservation, SpecialHours
from .services import generate_time_slots

NO_EXTERNAL = override_settings(
    GOOGLE_CALENDAR_ID="",
    GOOGLE_SERVICE_ACCOUNT_FILE="",
    DISCORD_WEBHOOK_URL="",
    GOOGLE_PLACES_API_KEY="",
    GOOGLE_PLACE_ID="",
    TURNSTILE_SITE_KEY="",
    TURNSTILE_SECRET_KEY="",
)


def gday(d: date) -> int:
    return (d.weekday() + 1) % 7


def period(d: date, open_hm=(11, 0), close_hm=(17, 0), with_date=True) -> dict:
    o = {"day": gday(d), "hour": open_hm[0], "minute": open_hm[1]}
    c = {"day": gday(d), "hour": close_hm[0], "minute": close_hm[1]}
    if with_date:
        o["date"] = c["date"] = {"year": d.year, "month": d.month, "day": d.day}
    return {"open": o, "close": c}


@NO_EXTERNAL
class SpecialHoursTests(TestCase):
    def setUp(self):
        self.store = StoreSettings.get_solo()  # 通常 11:00〜17:00、最終受付 16:30、30分間隔
        self.today = timezone.localdate()
        self.short_day = self.today + timedelta(days=2)
        current = []
        for i in range(7):
            d = self.today + timedelta(days=i)
            current.append(period(d, (12, 0), (15, 0)) if d == self.short_day else period(d))
        regular = [period(self.today + timedelta(days=i), with_date=False) for i in range(7)]
        self.data = {"currentOpeningHours": {"periods": current}, "regularOpeningHours": {"periods": regular}}

    def test_compute_day_hours_reads_special_hours(self):
        hours = compute_day_hours(self.data, self.today, 14)
        self.assertEqual(hours[self.short_day], (time(12, 0), time(15, 0)))
        self.assertEqual(hours[self.today], (time(11, 0), time(17, 0)))
        self.assertEqual(hours[self.today + timedelta(days=10)], (time(11, 0), time(17, 0)))  # 8日目以降は通常
        self.assertEqual(compute_closed_dates(self.data, self.today, 14), {})

    def test_slots_follow_special_hours(self):
        apply_special_hours(compute_day_hours(self.data, self.today, 14), self.store, self.today, 14)
        self.assertEqual(SpecialHours.objects.get().date, self.short_day)
        slots = [t.strftime("%H:%M") for t in generate_time_slots(self.store, self.short_day)]
        self.assertEqual(slots, ["12:00", "12:30", "13:00", "13:30", "14:00", "14:30"])  # 閉店30分前が最終
        normal = [t.strftime("%H:%M") for t in generate_time_slots(self.store, self.today + timedelta(days=3))]
        self.assertEqual((normal[0], normal[-1]), ("11:00", "16:30"))

    def test_availability_shows_hours_note_and_rejects_out_of_hours(self):
        apply_special_hours(compute_day_hours(self.data, self.today, 14), self.store, self.today, 14)
        body = self.client.get(reverse("calendarapp:availability-api"), {"date": self.short_day.isoformat()}).json()
        self.assertIn("12:00〜15:00", body["hours_note"])
        res = self.client.post(
            reverse("calendarapp:reservation-submit-api"),
            data={"reservation_type": "seat", "date": self.short_day.isoformat(), "time_slot": "16:00",
                  "guests": 2, "name": "甲府 花子", "phone": "090-1234-5678", "email": "h@example.com"},
            content_type="application/json",
        )
        self.assertEqual(res.status_code, 400)
        self.assertIn("time_slot", res.json()["errors"])

    def test_back_to_normal_removes_google_entry_and_keeps_manual(self):
        manual_day = self.today + timedelta(days=4)
        SpecialHours.objects.create(date=manual_day, open_time=time(13, 0), close_time=time(16, 0), source="manual")
        SpecialHours.objects.create(date=self.today + timedelta(days=5), open_time=time(12, 0),
                                    close_time=time(14, 0), source="google")
        apply_special_hours(compute_day_hours(self.data, self.today, 14), self.store, self.today, 14)
        self.assertTrue(SpecialHours.objects.filter(date=manual_day, source="manual").exists())
        self.assertFalse(SpecialHours.objects.filter(date=self.today + timedelta(days=5)).exists())

    def test_existing_reservation_outside_new_hours_is_reported(self):
        Reservation.objects.create(date=self.short_day, time_slot=time(16, 0), guests=2)
        Reservation.objects.create(date=self.short_day, time_slot=time(13, 0), guests=2)
        _, conflicts = apply_special_hours(compute_day_hours(self.data, self.today, 14), self.store, self.today, 14)
        self.assertEqual([r.time_slot for r in conflicts], [time(16, 0)])
