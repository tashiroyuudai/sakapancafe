from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from calendarapp.google_hours import find_place_candidates, sync_google_hours


class Command(BaseCommand):
    help = "Google ビジネスプロフィールの営業時間から休業日を同期し、休業日の予約受付を止めます。"

    def add_arguments(self, parser):
        parser.add_argument(
            "--find",
            metavar="検索語",
            help='Place ID を調べる（例: --find "さかぱん cafe 甲府"）。同期は行いません。',
        )
        parser.add_argument("--dry-run", action="store_true", help="休業と判定される日を表示するだけで保存しない。")
        parser.add_argument("--days", type=int, default=None, help="何日先まで同期するか（既定: 予約可能日数）。")

    def handle(self, *args, **options):
        if options["find"]:
            if not settings.GOOGLE_PLACES_API_KEY:
                raise CommandError("環境変数 GOOGLE_PLACES_API_KEY を設定してください。")
            for place in find_place_candidates(settings.GOOGLE_PLACES_API_KEY, options["find"]):
                name = (place.get("displayName") or {}).get("text", "")
                self.stdout.write(f"{place.get('id')}  {name}  {place.get('formattedAddress', '')}")
            return

        result = sync_google_hours(horizon_days=options["days"], dry_run=options["dry_run"])
        if result.skipped_reason:
            self.stdout.write(self.style.WARNING(result.skipped_reason))
            return
        if options["dry_run"]:
            self.stdout.write("Google 上の休業日: " + (", ".join(f"{d:%m/%d}" for d in result.added) or "なし"))
            return
        self.stdout.write(
            self.style.SUCCESS(
                f"同期完了: 休業日 追加 {len(result.added)}日 / 解除 {len(result.removed)}日 / "
                f"営業時間の変更 {len(result.hours_changed)}日 / 要対応の予約 {len(result.conflicts) + len(result.hours_conflicts)}件"
            )
        )
