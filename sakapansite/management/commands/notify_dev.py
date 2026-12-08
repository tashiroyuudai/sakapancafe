"""開発者向けの Discord に短い警告を送る（シェルスクリプトの失敗通知などに使う）。

    python manage.py notify_dev "件名" "本文"
"""
from django.core.management.base import BaseCommand

from sakapansite.models import StoreSettings
from sakapansite.notifications import send_discord


class Command(BaseCommand):
    help = "開発者向け Discord に警告を送る"

    def add_arguments(self, parser):
        parser.add_argument("subject")
        parser.add_argument("body", nargs="?", default="")

    def handle(self, *args, **options):
        store = StoreSettings.get_solo()
        send_discord(f"【{store.store_name}】{options['subject']}", options["body"], event="alert")
