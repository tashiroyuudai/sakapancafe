from datetime import time
from django.db import models
from django.utils import timezone


class Category(models.Model):
    category = models.CharField(
        verbose_name="カテゴリー",
        max_length=40,
    )
    sort_order = models.PositiveIntegerField(
        verbose_name="表示順",
        default=0,
    )
    DISPLAY_CHOICES = [
        ("card", "写真付きカード"),
        ("list", "文字だけの一覧（ドリンク・デザート向け）"),
    ]
    display_style = models.CharField(
        verbose_name="表示方法",
        max_length=10,
        choices=DISPLAY_CHOICES,
        default="card",
        help_text="「文字だけの一覧」にすると、写真なしで商品名と価格を並べて表示します。",
    )

    class Meta:
        ordering = ["sort_order", "id"]
        verbose_name = "メニューカテゴリー"
        verbose_name_plural = "メニューカテゴリー"

    def __str__(self):
        return self.category


class Menu(models.Model):
    title = models.CharField(
        verbose_name="商品名",
        max_length=80,
    )
    image = models.ImageField(
        verbose_name="商品画像",
        upload_to="image",
        null=True,
        blank=True,
    )
    body = models.TextField(
        verbose_name="商品説明",
        blank=True,
    )
    price = models.IntegerField(
        verbose_name="価格（円）",
        null=True,
        blank=True,
        help_text="単一価格（例: 800）。サイズ別価格や未確定の場合は下の価格表示テキストも設定できます。",
    )
    price_text = models.CharField(
        verbose_name="価格表示テキスト",
        max_length=80,
        blank=True,
        help_text="例: S 1,100円 / L 1,300円、+200円、店舗にてご確認ください",
    )
    is_price_confirmed = models.BooleanField(
        verbose_name="価格確認済み",
        default=True,
        help_text="未確認の場合はチェックを外すと確認中の案内が表示されます。",
    )
    category = models.ForeignKey(
        Category,
        verbose_name="カテゴリー",
        on_delete=models.CASCADE,
        related_name="menus",
    )
    badge_text = models.CharField(
        verbose_name="バッジ",
        max_length=30,
        blank=True,
        help_text="例: 定番、おすすめ、自家製",
    )
    is_available = models.BooleanField(
        verbose_name="公開する",
        default=True,
    )
    is_sold_out = models.BooleanField(
        verbose_name="売り切れ",
        default=False,
    )
    is_pickup_eligible = models.BooleanField(
        verbose_name="商品受け取り予約の対象にする",
        default=True,
    )
    daily_pickup_limit = models.PositiveIntegerField(
        verbose_name="1日の受取予約上限数",
        null=True,
        blank=True,
        help_text="空欄の場合は上限を設けません。",
    )
    is_set_option = models.BooleanField(
        verbose_name="セットメニューとして表示",
        default=False,
    )
    sort_order = models.PositiveIntegerField(
        verbose_name="表示順",
        default=0,
    )

    class Meta:
        ordering = ["sort_order", "id"]
        verbose_name = "メニュー"
        verbose_name_plural = "メニュー"

    def __str__(self):
        return self.title

    @property
    def display_price(self) -> str:
        if self.price_text:
            return self.price_text
        if self.price is not None:
            return f"{self.price:,}円"
        return "店頭にてご確認ください"

    # 管理画面で画像未登録のときに使う、LP用の標準写真（static/assets/img/lp/）
    # キーは sakapansite/lp_images.py の写真名（{name}-{幅}.webp で複数サイズあり）
    FALLBACK_PHOTOS = {
        "ヘルシーサンド": "healthy-sand-1",
        "ハンバーグサンド": "hamburg-sand",
        "ハンバーガーサンド": "hamburg-sand",  # 本番での登録名
        "コロッケサンド": "croquette-sand",
        "ハムチーズサンド": "ham-cheese-sand",
        "スペシャルハムチーズサンド": "special-ham-cheese-sand",
        "たまご焼きサンド": "tamagoyaki-sand",
        "たまごサンド": "egg-sand",
        "ハンバーガー": "burger",
        "さかぱんバーガー": "burger",
        "ハニーチーズ": "honey-cheese",
        "グァテマラコーヒー": "coffee",
        "サラダフランス": "salad-france",
        "さかぱんクラフトコーラ": "craft-cola",
        "八女抹茶ラテ": "matcha-latte-hot",
    }
    # 写真がゆっくり切り替わるメニュー（商品名: [(写真名, ラベル), ...]）
    FADE_PHOTOS = {
        "八女抹茶ラテ": [("matcha-latte-hot", "HOT"), ("matcha-latte-ice", "ICE")],
    }

    @property
    def fallback_photo(self) -> str:
        """画像未アップロード時に使う標準写真の名前（なければ空文字）。"""
        if self.image:
            return ""
        return self.FALLBACK_PHOTOS.get(self.title, "")

    @property
    def fade_photos(self) -> list:
        """切り替え表示する標準写真（画像をアップロードした場合は使わない）。"""
        if self.image:
            return []
        return [{"name": n, "label": label} for n, label in self.FADE_PHOTOS.get(self.title, [])]

    @property
    def shows_as_card(self) -> bool:
        """写真付きカードで出すか（文字だけ一覧のカテゴリーでも、写真があればカードにする）。"""
        if not (self.category and self.category.display_style == "list"):
            return True
        return bool(self.image or self.fallback_photo)

    @property
    def display_image_url(self) -> str:
        """アップロード画像 → 商品名に対応する標準写真(幅800) → 空文字 の順で返す。"""
        if self.image:
            return self.image.url
        if self.fallback_photo:
            from django.templatetags.static import static

            return static(f"assets/img/lp/{self.fallback_photo}-800.webp")
        return ""


PRIVACY_POLICY_OLD = (
    "ご入力いただいたお名前・ご連絡先等の個人情報は、ご予約の確認・ご連絡およびお問い合わせへの回答のみに使用し、"
    "目的外での利用や第三者への提供は行いません。"
)
PRIVACY_POLICY_DEFAULT = (
    "ご入力いただいたお名前・ご連絡先等の個人情報は、ご予約の確認・ご連絡およびお問い合わせへの回答のみに使用します。"
    "当サイトのデータベースには保存せず、店舗スタッフ専用の予約カレンダー・連絡ツールでのみ管理し、"
    "目的外での利用や第三者への提供は行いません。"
)


class StoreSettings(models.Model):
    # 基本情報
    store_name = models.CharField("店名", max_length=60, default="さかぱん cafe")
    tagline = models.CharField("キャッチコピー", max_length=120, default="父の味を、今のサンドイッチに。")
    hero_description = models.TextField(
        "ヒーロー紹介文",
        default="山梨県甲府市・貢川の小さなサンドイッチカフェ。国産小麦と天然酵母を使った手作りパンで、ほっとする昼の時間をお届けします。",
    )
    story_title = models.CharField("紹介セクション見出し", max_length=120, default="父の「さかぱん」を、娘のサンドイッチで。")
    story_body = models.TextField(
        "店の紹介文",
        default=(
            "かつて甲府西高校のみなさんにも親しまれた、父のパン屋「さかぱん」。\n"
            "そのあたたかな記憶と製法を受け継ぎながら、国産小麦・天然酵母の自家製全粒粉パンやふわふわの食パンに、"
            "店主の手作り具材とアレンジを重ねたサンドイッチをお作りしています。\n"
            "ランチにもお持ち帰りにも、日常のなかで気軽に立ち寄っていただける小さなお店です。"
        ),
    )
    postal_code = models.CharField("郵便番号", max_length=20, default="400-0041")
    address = models.CharField("住所", max_length=160, default="山梨県甲府市上石田4-1-32 南西プラザ 2F-1")
    landmark = models.CharField("場所の目安", max_length=120, default="貢川の朗月堂さん駐車場の向いの、南西プラザ2階")
    access_note = models.CharField("交通手段", max_length=120, default="甲府駅から2,306m")
    phone = models.CharField("電話番号", max_length=30, blank=True, default="")
    parking_info = models.CharField("駐車場", max_length=80, default="共用7台")
    payment_info = models.CharField("お支払い方法", max_length=100, default="現金、PayPay（カード不可）")
    smoking_info = models.CharField("喫煙", max_length=50, default="全席禁煙")
    takeout_info = models.CharField("テイクアウト", max_length=50, default="可")
    open_date_note = models.CharField("オープン情報", max_length=80, default="2024年10月16日オープン")
    google_maps_embed_url = models.TextField(
        "Googleマップ埋め込みURL",
        default=(
            "https://www.google.com/maps/embed?pb=!1m18!1m12!1m3!1d4584.8713924183385!"
            "2d138.55241398949147!3d35.65252802389428!2m3!1f0!2f0!3f0!3m2!1i1024!2i768!4f13.1!"
            "3m3!1m2!1s0x601bf764f8ae44d9%3A0x20e3bab54d14ffb7!"
            "2z44CSNDAwLTAwNDEg5bGx5qKo55yM55Sy5bqc5biC5LiK55-z55Sw77yU5LiB55uu77yR4oiS77yT77ySIOWNl-ilv-ODl-ODqeOCtg!"
            "5e0!3m2!1sja!2sjp!4v1721826900413!5m2!1sja!2sjp"
        ),
    )
    google_maps_link = models.URLField(
        "Googleマップリンク（口コミ・経路案内用）",
        blank=True,
        default="https://www.google.com/maps/search/?api=1&query=%E3%81%95%E3%81%8B%E3%81%B1%E3%82%93+cafe+%E5%B1%B1%E6%A2%A8%E7%9C%8C%E7%94%B2%E5%BA%9C%E5%B8%82%E4%B8%8A%E7%9F%B3%E7%94%B04-1-32",
    )

    # 営業時間・休業日
    open_time = models.TimeField("営業開始時間", default=time(11, 0))
    close_time = models.TimeField("営業終了時間", default=time(17, 0))
    closed_days_text = models.CharField("定休日表記", max_length=60, default="不定休")
    regular_closed_weekdays = models.CharField(
        "固定の休業曜日",
        max_length=30,
        blank=True,
        default="",
        help_text="月=0, 火=1, 水=2, 木=3, 金=4, 土=5, 日=6 をカンマ区切り（不定休のみの場合は空欄）",
    )
    temporary_closure_notice = models.TextField(
        "臨時休業のお知らせ（年月入り）",
        blank=True,
        default="",
        help_text="例: 2026年12月の臨時休業：現在予定されている臨時休業はInstagramと下記カレンダーにて随時更新しています。",
    )
    business_days_notice = models.TextField(
        "営業日テキスト案内",
        blank=True,
        default="最新の営業日・翌日の営業可否はInstagramでもご案内しています。お出かけ前にあわせてご確認ください。",
    )
    price_notice = models.CharField(
        "価格注記",
        max_length=160,
        default="※価格は変動する場合があります。一部メニューの正式価格は店頭にてご確認ください。",
    )
    calendar_background = models.ImageField(
        "営業日カレンダー画像の背景写真",
        upload_to="calendar_bg/",
        blank=True,
        help_text="毎月Discordに送る営業日カレンダー画像の、いつもの背景です。"
        "月ごとに変えたいときは「営業日カレンダー画像の背景（月ごと）」に登録してください。空欄なら無地になります。",
    )

    # 席数・予約設定
    seat_total = models.PositiveIntegerField("総席数", default=16)
    seat_table_count = models.PositiveIntegerField("テーブル席数", default=12)
    seat_counter_count = models.PositiveIntegerField("カウンター席数", default=4)
    slot_interval_minutes = models.PositiveIntegerField("予約時間枠の間隔（分）", default=30)
    slot_max_seats = models.PositiveIntegerField(
        "同時に受け付ける席予約の上限（名）",
        default=16,
        help_text="滞在時間が重なるお客様の合計人数がこの人数を超える時間帯は「満席」として受付を止めます。"
        "満席になる前に止めたい場合は総席数より少なめに設定してください（例: 14）。",
    )
    seat_stay_minutes = models.PositiveIntegerField(
        "席予約の想定滞在時間（分）",
        default=60,
        help_text="例: 60 の場合、11:00 のご予約は 11:00〜11:59 の間お席を使用しているものとして計算します。",
    )
    slot_max_groups = models.PositiveIntegerField(
        "時間帯ごとの組数上限",
        null=True,
        blank=True,
        help_text="空欄の場合は人数上限のみで判定します。",
    )
    last_reservation_time = models.TimeField("最終予約受付枠", default=time(16, 30))
    reservation_cutoff_hours = models.PositiveIntegerField("予約受付締切（来店・受取の何時間前まで）", default=2)
    max_advance_days = models.PositiveIntegerField("予約可能日数（本日から何日先まで）", default=30)
    seat_reservation_enabled = models.BooleanField("席予約を受け付ける", default=True)
    pickup_reservation_enabled = models.BooleanField("商品受け取り予約を受け付ける", default=True)
    seat_email_required = models.BooleanField("席予約でメールアドレスを必須にする", default=False)
    pickup_email_required = models.BooleanField("商品受け取り予約でメールアドレスを必須にする", default=False)
    require_store_confirmation = models.BooleanField(
        "店舗確認後に予約確定とする",
        default=True,
        help_text="有効時は『店舗確認後に確定』の案内を表示し、仮受付（received）として保存します。",
    )
    cancel_guide = models.TextField(
        "キャンセル案内",
        default="キャンセルや人数・受取時間の変更は、お早めに店舗までご連絡をお願いいたします（お問い合わせフォームよりお知らせください）。",
    )
    privacy_policy_text = models.TextField(
        "個人情報の利用目的",
        default=PRIVACY_POLICY_DEFAULT,
    )

    # 予約・お問い合わせの通知先は Discord（環境変数 DISCORD_WEBHOOK_URL）と
    # Google カレンダー（GOOGLE_CALENDAR_ID）のみ。秘密情報は DB ではなくサーバーの .env に置く。

    # SNS・口コミリンク
    instagram_url = models.URLField("Instagram URL", blank=True, default="https://www.instagram.com/sakapan.cafe/")
    x_url = models.URLField("X (旧Twitter) URL", blank=True, default="https://x.com/sakapanshimai/")
    line_url = models.URLField("LINE 公式アカウントの友だち追加 URL", blank=True, default="https://lin.ee/qybYiDh")
    facebook_url = models.URLField(
        "Facebook URL",
        blank=True,
        default="https://www.facebook.com/profile.php?id=100057076675668",
    )
    note_url = models.URLField("note URL", blank=True, default="https://note.com/sakapan_cafe")
    tabelog_url = models.URLField(
        "食べログ 店舗ページURL",
        blank=True,
        default="https://tabelog.com/yamanashi/A1901/A190101/19013836/",
    )
    tabelog_reviews_url = models.URLField(
        "食べログ 口コミ一覧URL",
        blank=True,
        default="https://tabelog.com/yamanashi/A1901/A190101/19013836/dtlrvwlst/",
    )
    google_review_summary = models.CharField(
        "Google口コミ表記（参考）",
        max_length=80,
        blank=True,
        default="Google マップ 星4.4（9件の口コミ）",
    )

    class Meta:
        verbose_name = "店舗設定・運用パラメータ"
        verbose_name_plural = "店舗設定・運用パラメータ"

    def __str__(self):
        return f"{self.store_name} 設定"

    @classmethod
    def get_solo(cls) -> "StoreSettings":
        obj = cls.objects.order_by("id").first()
        if obj is None:
            obj = cls.objects.create()
        return obj

    def get_closed_weekday_set(self) -> set[int]:
        result: set[int] = set()
        for part in self.regular_closed_weekdays.split(","):
            part = part.strip()
            if part.isdigit():
                val = int(part)
                if 0 <= val <= 6:
                    result.add(val)
        return result


class CalendarBackground(models.Model):
    """営業日カレンダー画像の背景写真（月ごと）。登録がない月は店舗設定の背景写真を使う。"""

    year = models.PositiveIntegerField("年", help_text="例: 2027")
    month = models.PositiveSmallIntegerField("月", choices=[(m, f"{m}月") for m in range(1, 13)])
    image = models.ImageField("背景写真", upload_to="calendar_bg/")

    class Meta:
        ordering = ["-year", "-month"]
        constraints = [models.UniqueConstraint(fields=["year", "month"], name="unique_calendar_background_month")]
        verbose_name = "営業日カレンダー画像の背景（月ごと）"
        verbose_name_plural = "営業日カレンダー画像の背景（月ごと）"

    def __str__(self):
        return f"{self.year}年{self.month}月"


class PageStat(models.Model):
    """閲覧の傾向の集計（日ごとの合計の数だけ）。個人を見分ける情報は持たない。"""

    date = models.DateField("日付")
    key = models.CharField("できごと", max_length=64)
    count = models.PositiveIntegerField("回数", default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["date", "key"], name="unique_pagestat_date_key")]
        indexes = [models.Index(fields=["date"])]
        verbose_name = "閲覧の集計"
        verbose_name_plural = "閲覧の集計"

    def __str__(self):
        return f"{self.date} {self.key} {self.count}"


class PendingNotice(models.Model):
    """少し待ってから1通にまとめて Discord へ送る知らせ（営業日の連続した変更など）。個人情報は入れない。"""

    group = models.CharField("まとまり", max_length=20)
    line = models.TextField("内容")
    created_at = models.DateTimeField("登録日時", auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]
        verbose_name = "まとめて送る知らせ"
        verbose_name_plural = "まとめて送る知らせ"
