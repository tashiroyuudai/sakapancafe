"""八女抹茶ラテにホット・アイスがあることを説明に入れる（説明が空のときだけ）。"""
from django.db import migrations


def forwards(apps, schema_editor):
    Menu = apps.get_model("sakapansite", "Menu")
    Menu.objects.filter(title="八女抹茶ラテ", body="").update(body="ホット・アイスどちらもお選びいただけます。")


class Migration(migrations.Migration):
    dependencies = [
        ("sakapansite", "0013_landmark_default"),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
