"""管理専用LINE のメニューを作り直し、登録済みの店主・開発者全員に付ける。

    python manage.py line_richmenu
"""
from django.core.management.base import BaseCommand

from lineops import richmenu
from lineops.models import LineUser


class Command(BaseCommand):
    help = "管理専用LINE のリッチメニューを作り、登録者に付ける"

    def handle(self, *args, **options):
        rich_menu_id = richmenu.create()
        self.stdout.write(f"メニューを作成しました: {rich_menu_id}")
        for user in LineUser.objects.filter(is_active=True):
            ok = richmenu.link(user)
            self.stdout.write(f"{user}: {'付けました' if ok else '失敗'}")
