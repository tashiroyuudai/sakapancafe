from datetime import date, time

from django.test import SimpleTestCase

from calendarapp.gbp_hours import build_hours_plan, expand, to_period

REG = (time(11), time(17))
START, END = date(2026, 12, 8), date(2027, 6, 30)


def closed(d):
    return (d, True, None, None)


def hours(d, o, c):
    return (d, False, o, c)


class ExpandTests(SimpleTestCase):
    def test_single_and_multi_day(self):
        periods = [
            {"startDate": {"year": 2026, "month": 12, "day": 8}, "endDate": {"year": 2026, "month": 12, "day": 8}, "closed": True},
            {"startDate": {"year": 2026, "month": 12, "day": 30}, "endDate": {"year": 2027, "month": 1, "day": 1}, "closed": True},
            {"startDate": {"year": 2027, "month": 1, "day": 11}, "openTime": {"hours": 11}, "closeTime": {"hours": 17}},
        ]
        self.assertEqual(
            expand(periods),
            [
                closed(date(2026, 12, 8)),
                closed(date(2026, 12, 30)),
                closed(date(2026, 12, 31)),
                closed(date(2027, 1, 1)),
                hours(date(2027, 1, 11), time(11), time(17)),
            ],
        )

    def test_round_trip(self):
        for e in [closed(date(2027, 1, 2)), hours(date(2027, 1, 5), time(12), time(15, 30))]:
            self.assertEqual(expand([to_period(e)]), [e])


class PlanTests(SimpleTestCase):
    def test_no_change_when_same(self):
        cur = [closed(date(2026, 12, 20)), closed(date(2027, 1, 1))]
        plan = build_hours_plan(cur, {date(2026, 12, 20), date(2027, 1, 1)}, {}, REG, START, END)
        self.assertFalse(plan.changed)

    def test_add_and_remove_closures(self):
        cur = [closed(date(2026, 12, 20)), closed(date(2027, 1, 5))]
        plan = build_hours_plan(cur, {date(2026, 12, 20), date(2027, 1, 9)}, {}, REG, START, END)
        self.assertEqual(plan.added, [closed(date(2027, 1, 9))])
        self.assertEqual(plan.removed, [closed(date(2027, 1, 5))])

    def test_changed_hours(self):
        plan = build_hours_plan([], set(), {date(2027, 1, 10): (time(12), time(15))}, REG, START, END)
        self.assertEqual(plan.added, [hours(date(2027, 1, 10), time(12), time(15))])

    def test_closed_wins_over_hours(self):
        plan = build_hours_plan([], {date(2027, 1, 10)}, {date(2027, 1, 10): (time(12), time(15))}, REG, START, END)
        self.assertEqual(plan.entries, [closed(date(2027, 1, 10))])

    def test_keeps_holiday_regular_hours_and_outside_window(self):
        past = closed(date(2026, 11, 24))
        holiday = hours(date(2027, 1, 11), time(11), time(17))
        odd = hours(date(2027, 1, 12), time(13), time(16))  # カレンダーにない時間変更は消す
        plan = build_hours_plan([past, holiday, odd], set(), {}, REG, START, END)
        self.assertIn(past, plan.entries)
        self.assertIn(holiday, plan.entries)
        self.assertEqual(plan.removed, [odd])

    def test_holiday_entry_replaced_when_closed(self):
        holiday = hours(date(2027, 1, 11), time(11), time(17))
        plan = build_hours_plan([holiday], {date(2027, 1, 11)}, {}, REG, START, END)
        self.assertEqual(plan.entries, [closed(date(2027, 1, 11))])
