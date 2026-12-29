"""管理専用LINE（さかぱん cafe管理専用）で使うデータ。"""
from datetime import time

from django.db import models

from .crypto import EncryptedTextField


class LineUser(models.Model):
    """システムが認識する LINE の利用者（店主・開発者）。ここにいない人の操作は一切受け付けない。"""

    ROLE_OWNER = "owner"
    ROLE_DEVELOPER = "developer"
    ROLE_CHOICES = [(ROLE_OWNER, "店主"), (ROLE_DEVELOPER, "開発者")]

    user_id = models.CharField("LINE ユーザーID", max_length=64, unique=True)
    role = models.CharField("役割", max_length=20, choices=ROLE_CHOICES)
    display_name = models.CharField("LINE の表示名（登録時点）", max_length=100, blank=True)
    is_active = models.BooleanField("有効", default=True)
    blocked_at = models.DateTimeField("ブロックされた日時", null=True, blank=True)  # ブロック中は通知を開発者へ回す
    created_at = models.DateTimeField("登録日時", auto_now_add=True)

    class Meta:
        verbose_name = "LINE 利用者"
        verbose_name_plural = "LINE 利用者"

    def __str__(self):
        return f"{self.get_role_display()} {self.display_name}"


class RegistrationCode(models.Model):
    """店主・開発者を登録するための使い捨ての合言葉（ハッシュだけを保存）。"""

    code_hash = models.CharField(max_length=64, unique=True)
    role = models.CharField(max_length=20, choices=LineUser.ROLE_CHOICES)
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True, blank=True)


class LineState(models.Model):
    """管理専用LINE全体の状態（1行だけ）。"""

    test_mode_until = models.DateTimeField("テストモードの終了時刻", null=True, blank=True)
    morning_time = models.TimeField("本日の予約一覧を送る時刻", default=time(9, 0))
    morning_sent_on = models.DateField("本日の予約一覧を最後に送った日", null=True, blank=True)
    rich_menu_id = models.CharField("リッチメニューの ID", max_length=80, blank=True, default="")

    @classmethod
    def get_solo(cls) -> "LineState":
        obj = cls.objects.order_by("id").first()
        return obj or cls.objects.create()


# ---- お客様の連絡先（暗号化して保存・期限が来たら削除） -------------------------

class ReservationContact(models.Model):
    """予約のお客様の連絡先。確定・お断りのメールを送るために一時的に持つ。

    中身はすべて暗号化して保存する。予約日の翌日（お断りの場合は返信直後）に削除する。
    """

    reservation = models.OneToOneField(
        "calendarapp.Reservation", on_delete=models.CASCADE, related_name="contact"
    )
    name = EncryptedTextField(blank=True, default="")
    email = EncryptedTextField(blank=True, default="")
    phone = EncryptedTextField(blank=True, default="")
    note = EncryptedTextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    stale_alerted_at = models.DateTimeField(null=True, blank=True)
    # お客様とのやり取り（「ご予約についてのご連絡」ページ）
    held_at = models.DateTimeField(null=True, blank=True)  # 保留にしてお客様の返事を待っている
    question = EncryptedTextField(blank=True, default="")  # お店から最後に伝えたこと
    customer_message = EncryptedTextField(blank=True, default="")  # お客様から最後に届いたこと
    customer_request = models.CharField(max_length=10, blank=True, default="")  # "" / message / cancel（店主の返事待ち）
    customer_waiting_at = models.DateTimeField(null=True, blank=True)  # お客様の連絡に店主がまだ答えていない
    message_count = models.PositiveIntegerField(default=0)
    memo = EncryptedTextField(blank=True, default="")  # 店主のメモ（アレルギー・ご要望など）

    class Meta:
        verbose_name = "予約のお客様連絡先（暗号化）"
        verbose_name_plural = "予約のお客様連絡先（暗号化）"


class Inquiry(models.Model):
    """お問い合わせ。中身は暗号化し、受信から30日で削除する。

    店主が返信・対応不要にしたあとも、開発者が対応を確かめられるよう30日までは残す（status で区別）。
    """

    STATUS_OPEN = ""
    STATUS_REPLIED = "replied"
    STATUS_DISMISSED = "dismissed"


    name = EncryptedTextField(blank=True, default="")
    email = EncryptedTextField(blank=True, default="")
    phone = EncryptedTextField(blank=True, default="")
    message = EncryptedTextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    stale_alerted_at = models.DateTimeField(null=True, blank=True)
    is_test = models.BooleanField(default=False)
    status = models.CharField(max_length=10, blank=True, default="")  # "" 未対応 / replied / dismissed
    handled_at = models.DateTimeField(null=True, blank=True)
    handled_by = models.ForeignKey(LineUser, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    reply = EncryptedTextField(blank=True, default="")  # 店主が書いた返事の文（メールに差し込んだもの）

    class Meta:
        verbose_name = "お問い合わせ（暗号化・30日で削除）"
        verbose_name_plural = "お問い合わせ（暗号化・30日で削除）"


class Conversation(models.Model):
    """LINE での「受ける／お断り → 追記 → 確認 → 送信」の途中経過（1人1件・24時間で無効）。"""

    KIND_RESERVATION = "reservation"
    KIND_INQUIRY = "inquiry"

    user = models.OneToOneField(LineUser, on_delete=models.CASCADE, related_name="conversation")
    kind = models.CharField(max_length=20)
    target_id = models.IntegerField()
    decision = models.CharField(max_length=20, blank=True, default="")  # accept / decline / reply
    step = models.CharField(max_length=20, default="")  # ask / await_text / preview
    addendum = EncryptedTextField(blank=True, default="")
    nonce = models.CharField(max_length=16)
    expires_at = models.DateTimeField()


# ---- お客様用 LINE 公式アカウントからのお知らせ -----------------------------------

class CustomerBroadcast(models.Model):
    """お客様用 LINE の友だち全員に送ったお知らせの記録（お店からのお知らせなので個人情報は含まない）。"""

    STATUS_SENT = "sent"
    STATUS_FAILED = "failed"
    STATUS_TEST = "test"

    created_at = models.DateTimeField("送った日時", auto_now_add=True)
    sent_by = models.ForeignKey(
        LineUser, verbose_name="送った人", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    text = models.TextField("本文", blank=True, default="")
    image = models.CharField("写真（media 内の場所）", max_length=200, blank=True, default="")
    status = models.CharField("結果", max_length=10, default=STATUS_SENT)
    recipients = models.IntegerField("送った人数（目安）", null=True, blank=True)
    retry_key = models.CharField(max_length=40, unique=True)
    error = models.CharField("失敗の理由", max_length=200, blank=True, default="")

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "お客様LINEのお知らせ"
        verbose_name_plural = "お客様LINEのお知らせ"
