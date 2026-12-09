"""管理専用LINE に店主・開発者を登録するための、使い捨ての合言葉を発行する（30分で無効）。

    python manage.py line_issue_code owner
    python manage.py line_issue_code developer
    python manage.py line_issue_code owner --until 23:59   （その時刻まで有効。最長24時間）

本人が管理専用LINE にこの合言葉を送ると、そのLINEアカウントが登録される。
"""
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from lineops.line_api import issue_code
from lineops.models import LineUser


class Command(BaseCommand):
    help = "管理専用LINE の登録用の合言葉を発行する"

    def add_arguments(self, parser):
        parser.add_argument("role", choices=[LineUser.ROLE_OWNER, LineUser.ROLE_DEVELOPER])
        parser.add_argument("--until", help="有効期限の時刻（例: 23:59）。省略時は30分")

    def handle(self, *args, **options):
        minutes = 30
        if options.get("until"):
            hour, minute = (int(x) for x in options["until"].split(":"))
            now = timezone.localtime()
            until = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
            if until <= now:
                until += timedelta(days=1)
            minutes = int((until - now).total_seconds() // 60)
        code, expires = issue_code(options["role"], minutes)
        label = dict(LineUser.ROLE_CHOICES)[options["role"]]
        self.stdout.write(f"{label}用の合言葉: {code}（{timezone.localtime(expires):%m/%d %H:%M} まで有効・1回限り）")
