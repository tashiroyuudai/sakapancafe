"""管理専用LINE（さかぱん cafe管理専用）で使うデータ。"""
from django.db import models


class LineUser(models.Model):
    """システムが認識する LINE の利用者（店主・開発者）。ここにいない人の操作は一切受け付けない。"""

    ROLE_OWNER = "owner"
    ROLE_DEVELOPER = "developer"
    ROLE_CHOICES = [(ROLE_OWNER, "店主"), (ROLE_DEVELOPER, "開発者")]

    user_id = models.CharField("LINE ユーザーID", max_length=64, unique=True)
    role = models.CharField("役割", max_length=20, choices=ROLE_CHOICES)
    display_name = models.CharField("LINE の表示名（登録時点）", max_length=100, blank=True)
    is_active = models.BooleanField("有効", default=True)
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

    @classmethod
    def get_solo(cls) -> "LineState":
        obj = cls.objects.order_by("id").first()
        return obj or cls.objects.create()
