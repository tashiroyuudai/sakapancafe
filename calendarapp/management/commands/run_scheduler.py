"""定期処理を1つのプロセスで回す（docker compose の scheduler サービスで常駐させる）。

- 毎日 7:00 と 19:00: Googleカレンダー「さかぱん営業日」を取り込み、Googleマップの特別営業時間にも反映する。
  発行済みの月（今月・発行日を過ぎたら来月）の休み・営業時間が変わっていたら、営業日カレンダー画像を作り直して送る
- 月末の3日前の 10:00: 「明日がカレンダー発行日です」の予告を Discord に送る
- 月末の2日前（例: 31日まである月は29日）の 7:10: 来月の営業日カレンダー画像を Discord に送る
- 毎朝 8:00: 健康診断（証明書・ディスク・メモリ・バックアップ・取り込み）。問題があるときだけ開発者の Discord へ
- 5分ごと: 動いている印（heartbeat）を残す。見張り用ページ /healthz がこれを見る
- 毎分: 店主が未対応の予約・お問い合わせの見張り（期限を過ぎたら開発者の Discord へ）
- 毎日 0:10: 期限が来たお客様情報の削除（予約日の翌日・お問い合わせは30日）と、古い閲覧の集計の削除
- 毎週月曜 8:30: 先週のサイトの見られ方（閲覧の集計）を Discord へ
- 毎分: 営業日の変更の知らせ（店主の変更・Googleマップへの反映）を、最初の1件から30分たったら1通にまとめて Discord へ
起動直後にも1回取り込む。時刻は settings.TIME_ZONE（日本時間）。
"""
import calendar as pycal
import logging
import time as pytime
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand
from django.utils import timezone

logger = logging.getLogger(__name__)

SYNC_TIMES = {(7, 0), (19, 0)}
IMAGE_TIME = (7, 10)
IMAGE_DAYS_BEFORE_END = 2
REMINDER_TIME = (10, 0)
HEALTH_TIME = (8, 0)
PURGE_TIME = (0, 10)
WEEKLY_STATS_TIME = (8, 30)  # 月曜


def image_day(year: int, month: int) -> int:
    return pycal.monthrange(year, month)[1] - IMAGE_DAYS_BEFORE_END


class Command(BaseCommand):
    help = "取り込み（朝・夜）と、月末の営業日カレンダー画像の送信を定期的に行う"

    def handle(self, *args, **options):
        marker = Path(settings.BASE_DIR) / "log" / "schedule_image_sent.txt"
        reminder_marker = Path(settings.BASE_DIR) / "log" / "schedule_reminder_sent.txt"
        marker.parent.mkdir(exist_ok=True)
        self.stdout.write("scheduler started")
        from sakapansite.health import mark

        mark("heartbeat")
        self.sync()
        last_key = None
        while True:
            now = timezone.localtime()
            key = (now.date(), now.hour, now.minute)
            if key != last_key:
                last_key = key
                if now.minute % 5 == 0:
                    mark("heartbeat")
                if (now.hour, now.minute) == HEALTH_TIME:
                    self.health_check()
                if (now.hour, now.minute) in SYNC_TIMES:
                    if self.sync():
                        self.reissue_images(now)
                if now.day == image_day(now.year, now.month) - 1 and (now.hour, now.minute) >= REMINDER_TIME:
                    self.send_reminder(now.date(), reminder_marker)
                if now.day == image_day(now.year, now.month) and (now.hour, now.minute) >= IMAGE_TIME:
                    self.send_image(now.date(), marker)
                self.morning_list(now)
                self.owner_tasks(now)
                self.weekly_stats(now)
                self.flush_notices()
            pytime.sleep(20)

    def morning_list(self, now):
        """本日の予約一覧を、設定した時刻（既定 9:00）に管理専用LINE へ。予約がない日は送らない。"""
        try:
            from lineops import line_api
            from lineops.models import LineState

            if not line_api.enabled():
                return
            state = LineState.get_solo()
            if state.morning_sent_on == now.date() or (now.hour, now.minute) < (state.morning_time.hour, state.morning_time.minute):
                return
            state.morning_sent_on = now.date()  # 失敗しても同じ日に何度も送らない
            state.save(update_fields=["morning_sent_on"])
            from lineops.notify import cleanup_images, push_text
            from lineops.reservations import today_text

            cleanup_images()
            text = today_text(now.date())
            if text:
                push_text(text)
        except Exception as exc:
            logger.error("morning list failed: %s", type(exc).__name__)
            self.stderr.write(f"morning list failed: {type(exc).__name__}")

    def owner_tasks(self, now):
        from sakapansite.health import last, mark

        try:
            from lineops.tasks import check_stale

            check_stale()
        except Exception as exc:
            logger.error("stale check failed: %s", type(exc).__name__)
            self.stderr.write(f"stale check failed: {type(exc).__name__}")
        done = last("purge")
        if (now.hour, now.minute) < PURGE_TIME or (done and timezone.localtime(done).date() == now.date()):
            return
        try:
            from lineops.tasks import purge

            counts = purge(now.date())
            from sakapansite.stats import purge_old

            counts["stats"] = purge_old(now.date())
            mark("purge")
            self.stdout.write(f"purged: {counts}")
        except Exception as exc:
            logger.error("purge failed: %s", type(exc).__name__)
            self.stderr.write(f"purge failed: {type(exc).__name__}")

    def flush_notices(self):
        """ためておいた営業日の変更の知らせを、最初の1件から30分たったら1通にまとめて Discord へ。"""
        try:
            from sakapansite.notifications import flush_notices

            sent = flush_notices()
            if sent:
                self.stdout.write(f"digest sent: {sent}")
        except Exception as exc:
            logger.error("digest flush failed: %s", type(exc).__name__)
            self.stderr.write(f"digest flush failed: {type(exc).__name__}")

    def weekly_stats(self, now):
        """毎週月曜 8:30 以降に1回だけ、先週のまとめを Discord へ。"""
        from sakapansite.health import last, mark

        if now.weekday() != 0 or (now.hour, now.minute) < WEEKLY_STATS_TIME:
            return
        done = last("weekly_stats")
        if done and timezone.localtime(done).date() == now.date():
            return
        mark("weekly_stats")  # 失敗しても同じ日に何度も送らない
        try:
            from sakapansite.notifications import discord_enabled
            from sakapansite.stats import send_weekly

            if discord_enabled():
                send_weekly(now.date())
                self.stdout.write("weekly stats sent")
        except Exception as exc:
            logger.error("weekly stats failed: %s", type(exc).__name__)
            self.stderr.write(f"weekly stats failed: {type(exc).__name__}")

    def sync(self):
        from calendarapp.store_calendar import is_enabled, sync_store_calendar

        if not is_enabled():
            return False
        try:
            sync_store_calendar()
            logger.info("store calendar synced")
            from sakapansite.health import mark

            mark("calendar_sync")
        except Exception as exc:
            logger.error("store calendar sync failed: %s", type(exc).__name__)
            self.stderr.write(f"store calendar sync failed: {type(exc).__name__}")
            return False  # 取り込めなかったときは Google マップを古い内容で書き換えない
        self.sync_gbp()
        return True

    def reissue_images(self, now):
        from sakapansite.schedule_image import next_month, reissue_if_changed

        months = [(now.year, now.month)]
        if now.day >= image_day(now.year, now.month):
            months.append(next_month(now.date()))
        for year, month in months:
            try:
                result = reissue_if_changed(year, month)
                if result != "same":
                    self.stdout.write(f"schedule image {year}-{month:02d}: {result}")
            except Exception as exc:
                logger.error("schedule image reissue failed: %s", type(exc).__name__)
                self.stderr.write(f"schedule image reissue failed: {type(exc).__name__}")

    def sync_gbp(self):
        from calendarapp import gbp_hours

        if not gbp_hours.is_enabled():
            return
        try:
            plan = gbp_hours.sync_gbp_hours()
            from sakapansite.health import mark

            mark("gbp_sync")
            if plan.changed:
                self.stdout.write(f"gbp hours updated: +{len(plan.added)} -{len(plan.removed)}")
        except Exception as exc:
            logger.error("gbp hours sync failed: %s", type(exc).__name__)
            self.stderr.write(f"gbp hours sync failed: {type(exc).__name__}")
            gbp_hours.notify_failure(f"エラーの種類: {type(exc).__name__}")

    def health_check(self):
        try:
            from sakapansite.health import daily_problems

            problems = daily_problems()
            if problems:
                from sakapansite.models import StoreSettings
                from sakapansite.notifications import send_discord

                store = StoreSettings.get_solo()
                body = "\n".join(f"・{p}" for p in problems)
                send_discord(f"【{store.store_name}】毎朝の健康診断で問題が見つかりました（要確認）", body, event="alert")
        except Exception as exc:
            logger.error("health check failed: %s", type(exc).__name__)
            self.stderr.write(f"health check failed: {type(exc).__name__}")

    def send_image(self, today, marker: Path):
        from sakapansite.schedule_image import next_month, send_month_image

        year, month = next_month(today)
        tag = f"{year}-{month:02d}"
        if marker.exists() and marker.read_text(encoding="utf-8").strip() == tag:
            return  # 送信済み（再起動しても二重に送らない）
        try:
            if send_month_image(year, month):
                marker.write_text(tag, encoding="utf-8")
                self.stdout.write(f"schedule image sent: {tag}")
        except Exception as exc:
            logger.error("schedule image send failed: %s", type(exc).__name__)
            self.stderr.write(f"schedule image send failed: {type(exc).__name__}")

    def send_reminder(self, today, marker: Path):
        from sakapansite.schedule_image import next_month

        year, month = next_month(today)
        tag = f"{year}-{month:02d}"
        if marker.exists() and marker.read_text(encoding="utf-8").strip() == tag:
            return
        try:
            from calendarapp.store_calendar import reminder_text
            from sakapansite.notifications import discord_enabled, send_discord

            if not discord_enabled():
                return
            title, body = reminder_text(year, month)
            send_discord(title, body, event="contact")
            marker.write_text(tag, encoding="utf-8")
            self.stdout.write(f"schedule reminder sent: {tag}")
        except Exception as exc:
            logger.error("schedule reminder send failed: %s", type(exc).__name__)
            self.stderr.write(f"schedule reminder send failed: {type(exc).__name__}")
