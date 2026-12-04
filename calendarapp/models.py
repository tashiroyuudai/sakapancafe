import uuid
from django.db import models
from django.utils import timezone
from accounts.models import CustomUser


def _generate_booking_code() -> str:
    stamp = timezone.localdate().strftime("%y%m%d")
    suffix = uuid.uuid4().hex[:5].upper()
    return f"SKP-{stamp}-{suffix}"


class Calendar(models.Model):
    date = models.DateField(verbose_name="休業日")
    reason = models.CharField(verbose_name="理由・備考", max_length=120, blank=True, default="")
    is_temporary = models.BooleanField(verbose_name="臨時休業としてトップに表示", default=True)
    SOURCE_CHOICES = [
        ("manual", "手動登録"),
        ("google", "Googleの営業時間から自動同期"),
    ]
    source = models.CharField(
        verbose_name="登録元",
        max_length=10,
        choices=SOURCE_CHOICES,
        default="manual",
        help_text="「Google」はGoogleビジネスプロフィールの営業時間から自動登録されたもので、同期のたびに更新されます。",
    )

    class Meta:
        ordering = ["date"]
        verbose_name = "休業日・臨時休業カレンダー"
        verbose_name_plural = "休業日・臨時休業カレンダー"

    def __str__(self):
        label = f"{self.date:%Y年%m月%d日}"
        if self.reason:
            return f"{label}（{self.reason}）"
        return label


class Reservation(models.Model):
    RESERVATION_TYPE_CHOICES = [
        ("seat", "席予約"),
        ("pickup", "商品受け取り予約"),
    ]
    SEATING_PREFERENCE_CHOICES = [
        ("any", "指定なし"),
        ("table", "テーブル席希望"),
        ("counter", "カウンター席希望"),
    ]
    STATUS_CHOICES = [
        ("received", "受付済み（店舗確認待ち）"),
        ("confirmed", "確定"),
        ("cancelled", "キャンセル"),
        ("rejected", "お断り・対応不可"),
    ]

    user = models.ForeignKey(
        CustomUser,
        verbose_name="管理ユーザー",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
    )
    booking_code = models.CharField(
        verbose_name="予約番号",
        max_length=24,
        unique=True,
        blank=True,
    )
    reservation_type = models.CharField(
        verbose_name="予約種別",
        max_length=10,
        choices=RESERVATION_TYPE_CHOICES,
        default="seat",
    )
    date = models.DateField(verbose_name="予約日 / 受取日")
    time_slot = models.TimeField(verbose_name="来店 / 受取時間")
    guests = models.PositiveIntegerField(verbose_name="人数", default=1)
    seating_preference = models.CharField(
        verbose_name="お席の希望",
        max_length=16,
        choices=SEATING_PREFERENCE_CHOICES,
        default="any",
    )
    name = models.CharField(verbose_name="お名前", max_length=80, default="")
    phone = models.CharField(verbose_name="電話番号", max_length=30, default="")
    email = models.EmailField(verbose_name="メールアドレス", blank=True, default="")
    note = models.TextField(verbose_name="備考", blank=True, default="")
    status = models.CharField(
        verbose_name="ステータス",
        max_length=16,
        choices=STATUS_CHOICES,
        default="received",
    )
    notification_status = models.CharField(
        verbose_name="通知結果",
        max_length=20,
        default="demo",
    )
    created_at = models.DateTimeField(verbose_name="受付日時", default=timezone.now)
    google_event_id = models.CharField(
        verbose_name="Googleカレンダー予定ID",
        max_length=128,
        blank=True,
        default="",
        help_text="自動で設定されます。Googleカレンダーに登録済みの予定と紐づけるためのIDです。",
    )

    class Meta:
        ordering = ["-date", "time_slot", "-created_at"]
        verbose_name = "予約（席・商品受取）"
        verbose_name_plural = "予約（席・商品受取）"

    def save(self, *args, **kwargs):
        if not self.booking_code:
            self.booking_code = _generate_booking_code()
        super().save(*args, **kwargs)

    def __str__(self):
        type_label = self.get_reservation_type_display()
        return f"[{self.booking_code}] {type_label} {self.date} {self.time_slot:%H:%M} {self.name}"


class PickupItem(models.Model):
    reservation = models.ForeignKey(
        Reservation,
        related_name="items",
        on_delete=models.CASCADE,
        verbose_name="予約",
    )
    menu_item = models.ForeignKey(
        "sakapansite.Menu",
        on_delete=models.PROTECT,
        verbose_name="商品",
    )
    item_name_snapshot = models.CharField(verbose_name="商品名", max_length=80)
    unit_price_snapshot = models.IntegerField(verbose_name="単価（円）", null=True, blank=True)
    quantity = models.PositiveIntegerField(verbose_name="数量", default=1)

    class Meta:
        verbose_name = "予約商品（受取・席予約の注文希望）"
        verbose_name_plural = "予約商品（受取・席予約の注文希望）"

    def __str__(self):
        return f"{self.item_name_snapshot} × {self.quantity}"
