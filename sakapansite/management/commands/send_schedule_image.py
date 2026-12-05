from datetime import date

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from sakapansite.schedule_image import build_month_image, next_month, send_month_image


class Command(BaseCommand):
    help = "営業日カレンダー画像（インスタ用）を作って管理者 Discord に送る。既定は来月分"

    def add_arguments(self, parser):
        parser.add_argument("--month", help="対象の月（例: 2027-01）。省略すると来月")
        parser.add_argument("--out", help="Discord に送らず、このファイルに保存する")

    def handle(self, *args, month=None, out=None, **options):
        if month:
            try:
                year, mon = (int(x) for x in month.split("-"))
                date(year, mon, 1)
            except ValueError as exc:
                raise CommandError("--month は 2027-01 の形で指定してください") from exc
        else:
            year, mon = next_month(timezone.localdate())
        if out:
            with open(out, "wb") as f:
                f.write(build_month_image(year, mon))
            self.stdout.write(f"保存しました: {out}")
            return
        if not send_month_image(year, mon):
            raise CommandError("DISCORD_WEBHOOK_URL が設定されていません")
        self.stdout.write(f"{year}年{mon}月の画像を Discord に送りました")
