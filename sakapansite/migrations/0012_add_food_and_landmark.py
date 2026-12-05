"""紙のメニューにあるフード（さかぱんバーガー・サラダフランス・ハニーチーズ）とスープセットを追加し、
場所の説明を「朗月堂さん駐車場の向い」に直す。同じ名前のメニューが既にあれば作らない。"""
from django.db import migrations

OLD_LANDMARK = "貢川の朗月堂さん隣、南西プラザ2階"
NEW_LANDMARK = "貢川の朗月堂さん駐車場の向いの、南西プラザ2階"

# (カテゴリー名, 商品名, 価格, 価格の文字表示, 説明, バッジ, セットか)
ITEMS = [
    ("ハンバーガー", "さかぱんバーガー", 1100, "S 1,100円 / L 1,300円",
     "自家製バンズとジューシーなパティを楽しめる満足感たっぷりのハンバーガー（S・Lサイズ）。", "人気", False),
    ("その他フード", "サラダフランス", 800, "", "", "", False),
    ("その他フード", "ハニーチーズ", 500, "",
     "とろけるチーズとはちみつの甘じょっぱさが心地よい、ほっと一息つけるメニューです。", "軽食・おやつ", False),
    ("セットメニュー", "スープセット", 200, "+200円",
     "お食事メニューに+200円で、具だくさんのあたたかいスープをお付けします。", "", True),
]


def forwards(apps, schema_editor):
    Category = apps.get_model("sakapansite", "Category")
    Menu = apps.get_model("sakapansite", "Menu")
    StoreSettings = apps.get_model("sakapansite", "StoreSettings")

    StoreSettings.objects.filter(landmark=OLD_LANDMARK).update(landmark=NEW_LANDMARK)

    for cat_name, title, price, price_text, body, badge, is_set in ITEMS:
        if Menu.objects.filter(title=title).exists():
            continue
        # 別名で登録済みのもの（初期データの「ハンバーガー」「野菜たっぷりのスープ付き」）は追加しない
        if title == "さかぱんバーガー" and Menu.objects.filter(title="ハンバーガー").exists():
            continue
        if is_set and Menu.objects.filter(is_set_option=True, title__contains="スープ").exists():
            continue
        cat = Category.objects.filter(category=cat_name).order_by("id").first()
        if cat is None:
            cat = Category.objects.create(category=cat_name)
        Menu.objects.create(
            title=title,
            price=price,
            price_text=price_text,
            body=body,
            badge_text=badge,
            category=cat,
            is_price_confirmed=True,
            is_available=True,
            is_pickup_eligible=not is_set,
            is_set_option=is_set,
            sort_order=11 if is_set else 0,
        )


class Migration(migrations.Migration):
    dependencies = [
        ("sakapansite", "0011_add_drinks_desserts"),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
