"""価格確定分をメニューに反映する（いずれも税込）。

- たまご焼きサンド 500円
- ハムチーズサンド 700円
- スペシャルハムチーズサンド 1,000円

管理画面で価格を手動変更済みの場合も、この3品は上記の確定価格で上書きする。
"""
from django.db import migrations

PRICES = {
    "たまご焼きサンド": 500,
    "ハムチーズサンド": 700,
    "スペシャルハムチーズサンド": 1000,
}


def apply_prices(apps, schema_editor):
    Menu = apps.get_model("sakapansite", "Menu")
    for title, price in PRICES.items():
        Menu.objects.filter(title=title).update(price=price, price_text="", is_price_confirmed=True)


class Migration(migrations.Migration):
    dependencies = [
        ("sakapansite", "0003_contactmessage_storesettings_alter_category_options_and_more"),
    ]

    operations = [
        migrations.RunPython(apply_prices, migrations.RunPython.noop),
    ]
