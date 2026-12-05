from django.core.management.base import BaseCommand, CommandError

from calendarapp.store_calendar import is_enabled, sync_store_calendar


class Command(BaseCommand):
    help = "Googleカレンダー「さかぱん営業日」から、お休み・営業時間の変更・お知らせを取り込む"

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="読み取って表示するだけで、サイトには反映しない")

    def handle(self, *args, dry_run=False, **options):
        if not is_enabled():
            raise CommandError("STORE_SCHEDULE_CALENDAR_ID / GOOGLE_SERVICE_ACCOUNT_FILE が設定されていません")
        try:
            plan, result = sync_store_calendar(dry_run=dry_run)
        except Exception as exc:
            raise CommandError(f"取り込みに失敗しました: {type(exc).__name__}: {exc}") from exc
        self.stdout.write(f"お休み: {', '.join(f'{d:%m/%d}' for d in sorted(plan.closed)) or 'なし'}")
        self.stdout.write(
            "営業時間の変更: "
            + (", ".join(f"{d:%m/%d} {o:%H:%M}-{c:%H:%M}" for d, (o, c) in sorted(plan.hours.items())) or "なし")
        )
        self.stdout.write(f"お知らせ: {len(plan.news)}件")
        if result is not None:
            self.stdout.write(
                f"反映しました（お休み 追加{len(result.closed_added)}・削除{len(result.closed_removed)}、"
                f"営業時間の変更 {len(set(result.hours_changed))}日、"
                f"影響する予約 {len(result.closed_conflicts) + len(result.hours_conflicts)}件）"
            )
