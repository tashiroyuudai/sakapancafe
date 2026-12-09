"""お客様向けメール4種類のサンプルを、指定したアドレスに送る（文面の確認用）。

    python manage.py mail_samples 送り先@example.com

架空の予約を一時的に作って文面を組み立て、DB には何も残さない。
"""
from datetime import time, timedelta

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from lineops import mail


class _Rollback(Exception):
    pass


class Command(BaseCommand):
    help = "お客様向けメールのサンプル（受付・確定・お断り・お問い合わせ返信）を送る"

    def add_arguments(self, parser):
        parser.add_argument("to")

    def handle(self, *args, **options):
        from calendarapp.models import PickupItem, Reservation
        from calendarapp.services import EMAIL_RE
        from sakapansite.models import Menu, StoreSettings

        to = options["to"].strip()
        if not EMAIL_RE.match(to):
            raise CommandError("メールアドレスの形式が正しくありません")
        if not mail.mail_enabled():
            raise CommandError("メール送信が設定されていません（secrets/mail.env）")
        store = StoreSettings.get_solo()
        name, note = "甲府 花子", "アレルギー（卵）があります。\n11時ちょうどに伺います。"
        samples = []
        try:
            with transaction.atomic():
                r = Reservation.objects.create(
                    date=timezone.localdate() + timedelta(days=3), time_slot=time(11, 0), guests=2,
                    seating_preference="table", status="received", booking_code="SKP-SAMPLE-0000",
                )
                for menu in Menu.objects.filter(is_available=True, is_pickup_eligible=True)[:2]:
                    PickupItem.objects.create(reservation=r, menu_item=menu, item_name_snapshot=menu.title, unit_price_snapshot=menu.price, quantity=2)
                samples = [
                    mail.received_mail(r, name, note, store),
                    mail.confirmed_mail(r, name, note, store, "窓際のテーブル席をご用意しております。卵を使わないメニューもございますので、当日スタッフにお声がけください。"),
                    mail.declined_mail(r, name, note, store, "あいにく当日は貸切のご予約が入っております。翌日以降でしたらご案内できますので、ぜひまたお申し込みください。"),
                    mail.inquiry_reply_mail(
                        name,
                        "駐車場はありますか？\n車いすでも入店できますか？",
                        "建物の共用駐車場をご利用いただけます。\n2階へはエレベーターがございますので、車いすのままご来店いただけます。",
                        store,
                    ),
                ]
                raise _Rollback
        except _Rollback:
            pass
        for subject, body in samples:
            ok = mail.send(to, f"【サンプル】{subject}", body)
            self.stdout.write(f"{'送信' if ok else '失敗'}: {subject}")
