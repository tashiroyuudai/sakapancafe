"""管理専用LINE に登録されている人の一覧と、登録の取り消し。

    python manage.py line_users                 # 一覧
    python manage.py line_users --remove 12     # 番号12の登録を取り消す
"""
from django.core.management.base import BaseCommand

from lineops.models import LineUser


class Command(BaseCommand):
    help = "管理専用LINE の登録者の一覧・取り消し"

    def add_arguments(self, parser):
        parser.add_argument("--remove", type=int, help="登録を取り消す番号")

    def handle(self, *args, **options):
        if options["remove"]:
            n = LineUser.objects.filter(pk=options["remove"]).update(is_active=False)
            self.stdout.write("取り消しました" if n else "その番号は見つかりません")
            return
        for u in LineUser.objects.order_by("id"):
            state = "有効" if u.is_active else "取り消し済み"
            self.stdout.write(f"{u.pk}: {u.get_role_display()} {u.display_name} ({state}, 登録 {u.created_at:%Y-%m-%d}, ID末尾 …{u.user_id[-6:]})")
