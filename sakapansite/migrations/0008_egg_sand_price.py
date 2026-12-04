"""たまごサンドの価格を 500円（税込）で確定する。"""
from django.db import migrations


def set_price(apps, schema_editor):
    Menu = apps.get_model("sakapansite", "Menu")
    Menu.objects.filter(title="たまごサンド").update(price=500, price_text="", is_price_confirmed=True)


class Migration(migrations.Migration):
    dependencies = [
        ("sakapansite", "0007_seat_stay_and_coffee_price"),
    ]

    operations = [
        migrations.RunPython(set_price, migrations.RunPython.noop),
    ]
