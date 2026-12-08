"""Google マップの特別営業時間を、サイトの休業日・営業時間変更に合わせる。

    python manage.py sync_gbp_hours --dry-run   # 何が変わるかだけ表示（書き込まない）
    python manage.py sync_gbp_hours             # 反映する
"""
from django.core.management.base import BaseCommand

from calendarapp.gbp_hours import describe, sync_gbp_hours


class Command(BaseCommand):
    help = "Googleマップ（ビジネスプロフィール）の特別営業時間を、サイトの休み・営業時間変更に合わせる"

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="書き込まずに差分だけ表示する")

    def handle(self, *args, **options):
        plan = sync_gbp_hours(dry_run=options["dry_run"])
        for e in plan.added:
            self.stdout.write(f"追加: {describe(e)}")
        for e in plan.removed:
            self.stdout.write(f"削除: {describe(e)}")
        if not plan.changed:
            self.stdout.write("変更なし")
        elif options["dry_run"]:
            self.stdout.write("（--dry-run のため書き込んでいません）")
        else:
            self.stdout.write("反映しました")
