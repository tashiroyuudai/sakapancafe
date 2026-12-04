from django.core.management.base import BaseCommand
from sakapansite.models import Category, Menu, StoreSettings


class Command(BaseCommand):
    help = "初期の店舗設定とサンプルメニュー（未登録時のみ）を作成します。"

    def handle(self, *args, **options):
        StoreSettings.get_solo()
        if Menu.objects.exists():
            self.stdout.write(self.style.NOTICE("既存のメニューが存在するため、メニュー投入をスキップしました。"))
            return

        cat_sandwich, _ = Category.objects.get_or_create(category="サンドイッチ", defaults={"sort_order": 1})
        cat_burger, _ = Category.objects.get_or_create(category="ハンバーガー・トースト", defaults={"sort_order": 2})
        cat_drink, _ = Category.objects.get_or_create(category="ドリンク", defaults={"sort_order": 3})
        cat_set, _ = Category.objects.get_or_create(category="セットメニュー", defaults={"sort_order": 4})

        items = [
            {
                "title": "ヘルシーサンド",
                "category": cat_sandwich,
                "price": 800,
                "is_price_confirmed": True,
                "badge_text": "定番",
                "body": "国産小麦・天然酵母の自家製パンに、たっぷりの彩り野菜を挟んだやさしい味わいのサンドイッチです。",
                "sort_order": 1,
            },
            {
                "title": "ハンバーグサンド",
                "category": cat_sandwich,
                "price": 800,
                "is_price_confirmed": True,
                "badge_text": "手作り",
                "body": "手ごねハンバーグと自家製ソースをふわふわのパンで挟んだ、食べごたえのある人気サンドです。",
                "sort_order": 2,
            },
            {
                "title": "コロッケサンド",
                "category": cat_sandwich,
                "price": 800,
                "is_price_confirmed": True,
                "badge_text": "自家製",
                "body": "さっくり揚げた手作りコロッケと千切りキャベツを合わせた、どこか懐かしい味わいです。",
                "sort_order": 3,
            },
            {
                "title": "ハムチーズサンド",
                "category": cat_sandwich,
                "price": 700,
                "is_price_confirmed": True,
                "badge_text": "",
                "body": "しっとりとしたパンにハムとチーズを合わせた、毎日食べたくなるシンプルな定番サンド。",
                "sort_order": 4,
            },
            {
                "title": "たまご焼きサンド",
                "category": cat_sandwich,
                "price": 500,
                "is_price_confirmed": True,
                "badge_text": "",
                "body": "ふんわり焼き上げただし香るたまご焼きを挟んだ、やさしい口あたりのサンドイッチです。",
                "sort_order": 5,
            },
            {
                "title": "たまごサンド",
                "category": cat_sandwich,
                "price": 500,
                "is_price_confirmed": True,
                "badge_text": "",
                "body": "まろやかな自家製たまごサラダをたっぷり挟んだ、定番の味わい。",
                "sort_order": 6,
            },
            {
                "title": "スペシャルハムチーズサンド",
                "category": cat_sandwich,
                "price": 1000,
                "is_price_confirmed": True,
                "badge_text": "",
                "body": "具材を贅沢に重ねた食べごたえのある特製ハムチーズサンドです。",
                "sort_order": 7,
            },
            {
                "title": "ハンバーガー",
                "category": cat_burger,
                "price": 1100,
                "price_text": "S 1,100円 / L 1,300円",
                "is_price_confirmed": True,
                "badge_text": "人気",
                "body": "自家製バンズとジューシーなパティを楽しめる満足感たっぷりのハンバーガー（S・Lサイズ）。",
                "sort_order": 8,
            },
            {
                "title": "ハニーチーズ",
                "category": cat_burger,
                "price": 500,
                "is_price_confirmed": True,
                "badge_text": "軽食・おやつ",
                "body": "とろけるチーズとはちみつの甘じょっぱさが心地よい、ほっと一息つけるメニューです。",
                "sort_order": 9,
            },
            {
                "title": "グァテマラコーヒー",
                "category": cat_drink,
                "price": 600,
                "is_price_confirmed": True,
                "badge_text": "ハンドドリップ",
                "body": "香り豊かなハンドドリップのグァテマラコーヒー。お食事メニューとのセットなら+400円でどうぞ。",
                "sort_order": 10,
            },
            {
                "title": "野菜たっぷりのスープ付き",
                "category": cat_set,
                "price": 200,
                "price_text": "+200円",
                "is_price_confirmed": True,
                "is_set_option": True,
                "is_pickup_eligible": False,
                "body": "サンドイッチとあわせて楽しめる、具だくさんのあたたかいスープセットです。",
                "sort_order": 11,
            },
            {
                "title": "グァテマラコーヒー付き",
                "category": cat_set,
                "price": 400,
                "price_text": "+400円",
                "is_price_confirmed": True,
                "is_set_option": True,
                "is_pickup_eligible": False,
                "body": "お食事メニューに+400円で、淹れたてのハンドドリップ・グァテマラコーヒーをお付けします。",
                "sort_order": 12,
            },
        ]

        for item in items:
            Menu.objects.create(**item)

        self.stdout.write(self.style.SUCCESS(f"初期店舗設定とメニュー {len(items)} 件を作成しました。"))
