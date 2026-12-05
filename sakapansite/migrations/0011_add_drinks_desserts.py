"""紙のメニューにあるドリンク・デザートを追加する（写真なし・文字だけの一覧で表示）。

同じ名前のメニューが既にあれば作らない（何度実行しても重複しない）。
"""
from django.db import migrations

# (カテゴリー名, カテゴリーの表示順, [(商品名, 価格, 価格の文字表示, 説明), ...])
DATA = [
    ("コーヒー", 10, [
        ("グァテマラコーヒー", 600, "", ""),
        ("エチオピア・シャキッソ", 700, "", ""),
        ("ケニア・マサイ", 700, "", ""),
        ("その他のコーヒー", None, "店主へお尋ねください", "種類により価格が異なります。"),
        ("アイスコーヒー", 800, "", ""),
        ("カフェ・オレ", 800, "", ""),
    ]),
    ("紅茶", 11, [
        ("チャイ", 600, "", ""),
        ("紅茶ラテ", 750, "", ""),
        ("和紅茶", 700, "", ""),
        ("マルコポーロ", 700, "", ""),
    ]),
    ("その他ドリンク", 12, [
        ("八女抹茶ラテ", 900, "", ""),
        ("煎茶", 700, "", ""),
        ("ほうじ茶", 500, "", ""),
        ("梅ジュース", 400, "", ""),
        ("さかぱんクラフトコーラ", 700, "", "レモングラス・ほうじ茶入り"),
    ]),
    ("デザート", 13, [
        ("バニラアイス", 350, "", "手作りアイス"),
        ("八女抹茶アイス", 400, "", "手作りアイス"),
        ("季節のアイス", 400, "", "手作りアイス"),
    ]),
]


def add_items(apps, schema_editor):
    Category = apps.get_model("sakapansite", "Category")
    Menu = apps.get_model("sakapansite", "Menu")
    order = 100
    for cat_name, cat_order, items in DATA:
        cat = Category.objects.filter(category=cat_name).order_by("id").first()
        if cat is None:
            cat = Category.objects.create(category=cat_name, sort_order=cat_order)
        cat.display_style = "list"
        cat.sort_order = cat_order
        cat.save(update_fields=["display_style", "sort_order"])
        for title, price, price_text, body in items:
            order += 1
            existing = Menu.objects.filter(title=title, is_set_option=False).first()
            if existing:
                existing.sort_order = order
                existing.category = cat
                existing.is_pickup_eligible = False
                existing.save(update_fields=["sort_order", "category", "is_pickup_eligible"])
                continue
            Menu.objects.create(
                title=title,
                price=price,
                price_text=price_text,
                body=body,
                category=cat,
                is_price_confirmed=True,
                is_available=True,
                is_pickup_eligible=False,
                is_set_option=False,
                sort_order=order,
            )


class Migration(migrations.Migration):
    dependencies = [
        ("sakapansite", "0010_category_display_style"),
    ]

    operations = [
        migrations.RunPython(add_items, migrations.RunPython.noop),
    ]
