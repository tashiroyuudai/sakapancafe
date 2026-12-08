"""管理専用LINE に店主・開発者を登録するための、使い捨ての合言葉を発行する（30分で無効）。

    python manage.py line_issue_code owner
    python manage.py line_issue_code developer

本人が管理専用LINE にこの合言葉を送ると、そのLINEアカウントが登録される。
"""
from django.core.management.base import BaseCommand
from django.utils import timezone

from lineops.line_api import issue_code
from lineops.models import LineUser


class Command(BaseCommand):
    help = "管理専用LINE の登録用の合言葉を発行する"

    def add_arguments(self, parser):
        parser.add_argument("role", choices=[LineUser.ROLE_OWNER, LineUser.ROLE_DEVELOPER])

    def handle(self, *args, **options):
        code, expires = issue_code(options["role"])
        label = dict(LineUser.ROLE_CHOICES)[options["role"]]
        self.stdout.write(f"{label}用の合言葉: {code}（{timezone.localtime(expires):%H:%M} まで有効・1回限り）")
