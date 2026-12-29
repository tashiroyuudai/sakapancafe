"""お客様用 LINE の下のメニュー（3×2）を作り直し、友だち全員の既定にする。

    python manage.py customer_line_menu            # 作って反映
    python manage.py customer_line_menu --preview out.jpg   # 画像だけ作って確認（LINE には送らない）
"""
from django.core.management.base import BaseCommand, CommandError

from lineops import customer_line


class Command(BaseCommand):
    help = "お客様用 LINE のリッチメニューを作り、全員の既定にする"

    def add_arguments(self, parser):
        parser.add_argument("--preview", help="画像をこのファイルに保存するだけにする")

    def handle(self, *args, **options):
        if options.get("preview"):
            with open(options["preview"], "wb") as f:
                f.write(customer_line.build_menu_image())
            for title, _, uri in customer_line.menu_buttons():
                self.stdout.write(f"{title}: {uri}")
            return
        if not customer_line.enabled():
            raise CommandError("お客様用 LINE の設定（secrets/customer_line.env）がありません")
        menu_id = customer_line.setup_rich_menu()
        self.stdout.write(f"メニューを作り、全員の既定にしました: {menu_id}")
