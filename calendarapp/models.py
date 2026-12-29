import uuid
from django.db import models
from django.utils import timezone
from accounts.models import CustomUser


def _generate_booking_code() -> str:
    stamp = timezone.localdate().strftime("%y%m%d")
    suffix = uuid.uuid4().hex[:8].upper()
    return f"SKP-{stamp}-{suffix}"


class Calendar(models.Model):
    date = models.DateField(verbose_name="休業日")
    reason = models.CharField(
        verbose_name="理由・備考",
        max_length=120,
        blank=True,
        default="",
        help_text="例: 臨時休業、年末年始休業。予約カレンダーで選ぼうとしたお客様に表示されます。",
    )
    is_temporary = models.BooleanField(
        verbose_name="臨時休業としてトップに表示",
        default=True,
        help_text="オンにすると、トップページの「臨時休業のお知らせ」にも表示されます。",
    )
    SOURCE_CHOICES = [
        ("manual", "手動登録"),
        ("google", "Googleの営業時間から自動同期"),
        ("gcal", "Googleカレンダー「さかぱん営業日」から自動取り込み"),
    ]
    source = models.CharField(
        verbose_name="登録元",
        max_length=10,
        choices=SOURCE_CHOICES,
        default="manual",
        help_text="自動取り込みの日は、取り込みのたびに更新されます（変更・削除は元のGoogleカレンダーで行ってください）。",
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


class SpecialHours(models.Model):
    """営業時間がいつもと違う日（例: 12:00〜15:00 の短縮営業）。予約の時間枠がこの時間に合わせて変わる。"""

    date = models.DateField(
        verbose_name="日付",
        unique=True,
        help_text="この日だけ予約の時間枠が下の営業時間に変わります（最終受付は閉店の30分前）。お休みの日は「休業日・臨時休業カレンダー」に登録してください。",
    )
    open_time = models.TimeField(verbose_name="開店時間")
    close_time = models.TimeField(verbose_name="閉店時間")
    memo = models.CharField(verbose_name="メモ（店舗用）", max_length=120, blank=True, default="")
    source = models.CharField(
        verbose_name="登録元",
        max_length=10,
        choices=Calendar.SOURCE_CHOICES,
        default="manual",
        help_text="自動取り込みの日は、取り込みのたびに更新されます（変更・削除は元のGoogleカレンダーで行ってください）。"
        "手動で登録した日は上書きされません。",
    )

    class Meta:
        ordering = ["date"]
        verbose_name = "営業時間の変更日"
        verbose_name_plural = "営業時間の変更日"

    def clean(self):
        from django.core.exceptions import ValidationError

        if self.open_time and self.close_time and self.open_time >= self.close_time:
            raise ValidationError("閉店時間は開店時間より後にしてください。")

    def __str__(self):
        return f"{self.date:%Y年%m月%d日} {self.open_time:%H:%M}〜{self.close_time:%H:%M}"


class ScheduleNews(models.Model):
    """お知らせ（イベント・新商品など）。トップの「営業日・最新情報」に表示する。"""

    date = models.DateField(verbose_name="日付")
    end_date = models.DateField(verbose_name="終了日", null=True, blank=True, help_text="複数日にわたる場合だけ入力")
    title = models.CharField(verbose_name="内容", max_length=120)
    source = models.CharField(
        verbose_name="登録元",
        max_length=10,
        choices=Calendar.SOURCE_CHOICES,
        default="manual",
        help_text="自動取り込みのお知らせは、取り込みのたびに作り直されます（変更・削除は元のGoogleカレンダーで）。",
    )

    class Meta:
        ordering = ["date", "id"]
        verbose_name = "お知らせ（イベント・新商品など）"
        verbose_name_plural = "お知らせ（イベント・新商品など）"

    def __str__(self):
        return f"{self.date:%Y年%m月%d日} {self.title}"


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
    SOURCE_CHOICES = [
        ("web", "ホームページ"),
        ("phone", "電話"),
        ("store", "店頭"),
        ("other", "その他"),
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
    # お名前・メール・電話番号・備考などのお客様情報はこの表には入れない。
    # 返信用に lineops.ReservationContact へ暗号化して保存し、予約日の翌日に削除する。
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
    source = models.CharField(verbose_name="受付方法", max_length=10, choices=SOURCE_CHOICES, default="web")
    customer_purged = models.BooleanField(
        verbose_name="お客様情報を削除済み",
        default=False,
        help_text="予約日の翌日に自動で、お客様の連絡先と Google カレンダーの説明欄のお客様情報を削除します。",
        editable=False,
    )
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
            code = _generate_booking_code()
            while Reservation.objects.filter(booking_code=code).exists():
                code = _generate_booking_code()
            self.booking_code = code
        super().save(*args, **kwargs)

    def __str__(self):
        type_label = self.get_reservation_type_display()
        return f"[{self.booking_code}] {type_label} {self.date} {self.time_slot:%H:%M}"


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
