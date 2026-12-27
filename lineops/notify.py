"""管理専用LINE への通知（push）。無料枠（月200通）の残りを確かめてから送る。

宛先:
- ふだん: 店主
- テストモード中: 店主 ＋ 開発者
- お名前が「テスト」で始まる予約・問い合わせ: 開発者だけ（店主を驚かせない）

LINE で店主に届けられなかったとき（店主が未登録・無料枠切れ・通信失敗）は、
呼び出し側がこれまでどおり Discord に送る。無料枠切れは開発者の Discord に警告する。
"""
from __future__ import annotations

import io
import logging
import secrets
import unicodedata
from datetime import timedelta
from pathlib import Path

import requests
from django.conf import settings
from django.utils import timezone

from . import line_api
from .models import LineUser

logger = logging.getLogger(__name__)

WARN_RATIO = 0.8


def is_test_name(name: str) -> bool:
    return unicodedata.normalize("NFKC", (name or "").strip()).startswith("テスト")


def recipients(*, test_only: bool = False) -> list[LineUser]:
    users = LineUser.objects.filter(is_active=True, blocked_at__isnull=True)
    if test_only:
        return list(users.filter(role=LineUser.ROLE_DEVELOPER))
    roles = [LineUser.ROLE_OWNER]
    # 店主がまだ登録されていない間・店主が LINE をブロックしている間は、開発者に届ける（開発者が店主へ転送する）
    if line_api.test_mode_on() or not users.filter(role=LineUser.ROLE_OWNER).exists():
        roles.append(LineUser.ROLE_DEVELOPER)
    return list(users.filter(role__in=roles).order_by("role"))


def _counts_as_delivered(user: LineUser, *, test_only: bool, has_owner: bool) -> bool:
    if test_only or not has_owner:
        return user.role == LineUser.ROLE_DEVELOPER
    return user.role == LineUser.ROLE_OWNER


def quota() -> tuple[int | None, int]:
    """(今月の上限, 今月の使用数)。上限なしのプランなら上限は None。"""
    h = {"Authorization": f"Bearer {settings.LINE_CHANNEL_ACCESS_TOKEN}"}
    q = requests.get(f"{line_api.API}/message/quota", headers=h, timeout=10)
    c = requests.get(f"{line_api.API}/message/quota/consumption", headers=h, timeout=10)
    q.raise_for_status()
    c.raise_for_status()
    limit = q.json().get("value") if q.json().get("type") == "limited" else None
    return limit, int(c.json().get("totalUsage", 0))


def _dev_alert(subject: str, body: str) -> None:
    from sakapansite.models import StoreSettings
    from sakapansite.notifications import send_discord

    try:
        send_discord(f"【{StoreSettings.get_solo().store_name}】{subject}", body, event="alert")
    except Exception as exc:
        logger.error("Discord alert failed: %s", type(exc).__name__)


def tell_discord_sent(what: str, details: list[str], *, test_only: bool = False, event: str = "") -> None:
    """LINE に送れた連絡を、開発者の Discord にも控えとして知らせる（見守り用）。

    お名前・連絡先・お問い合わせの中身などの個人情報は載せない（呼び出し側で渡さないこと）。
    """
    users = recipients(test_only=test_only)
    if test_only:
        where = "開発者の LINE に送信済み・テスト"
    elif any(u.role == LineUser.ROLE_OWNER for u in users):
        where = "店主の LINE に送信済み"
    else:
        where = "開発者の LINE に送信済み・店主には届かないため"
    from sakapansite.models import StoreSettings
    from sakapansite.notifications import send_discord

    try:
        send_discord(f"【{StoreSettings.get_solo().store_name}】{what}（{where}）", "\n".join(details), event=event)
    except Exception as exc:
        logger.error("Discord copy failed: %s", type(exc).__name__)


def push(messages: list[dict], *, test_only: bool = False, to: LineUser | None = None) -> bool:
    """宛先全員に送る。店主（test_only か店主未登録なら開発者）に届けば True。

    to: その人だけに送る（管理画面のボタンを押した本人など）。届けば True。
    """
    if not line_api.enabled():
        return False
    if to is not None:
        users = [u for u in [to] if u.is_active and u.blocked_at is None]
    else:
        users = recipients(test_only=test_only)
    if not users:
        return False
    try:
        limit, used = quota()
    except requests.RequestException as exc:
        logger.error("LINE quota check failed: %s", type(exc).__name__)
        limit, used = None, 0
    if limit is not None and used + len(users) > limit:
        _dev_alert(
            "LINEの無料枠（今月分）を使い切りました。今月は手作業で対応してください（要対応）",
            f"今月の使用数: {used} / {limit} 通\n送れなかった通知は、このあと Discord に届きます。",
        )
        return False
    has_owner = any(u.role == LineUser.ROLE_OWNER for u in users)
    delivered = False
    h = {"Authorization": f"Bearer {settings.LINE_CHANNEL_ACCESS_TOKEN}"}
    for user in users:
        body = {"to": user.user_id, "messages": messages[:5]}
        try:
            r = requests.post(f"{line_api.API}/message/push", headers=h, json=body, timeout=15)
            if r.status_code == 200:
                delivered = delivered or to is not None or _counts_as_delivered(user, test_only=test_only, has_owner=has_owner)
            else:
                logger.error("LINE push failed: %s", r.status_code)
        except requests.RequestException as exc:
            logger.error("LINE push failed: %s", type(exc).__name__)
    return delivered


def push_text(text: str, *, test_only: bool = False) -> bool:
    return push([{"type": "text", "text": text[:5000]}], test_only=test_only)


# ---- 画像（営業日カレンダー） ---------------------------------------------------

def _media_dir() -> Path:
    d = Path(settings.MEDIA_ROOT) / "line"
    d.mkdir(parents=True, exist_ok=True)
    return d


def publish_image(png: bytes) -> tuple[str, str]:
    """LINE で送るため、推測できない名前で一時的に公開する（14日後に消す）。"""
    from PIL import Image

    token = secrets.token_urlsafe(24)
    img = Image.open(io.BytesIO(png)).convert("RGB")
    img.save(_media_dir() / f"{token}.jpg", "JPEG", quality=90)
    preview = img.copy()
    preview.thumbnail((480, 600))
    preview.save(_media_dir() / f"{token}-s.jpg", "JPEG", quality=80)
    base = f"https://{getattr(settings, 'SITE_DOMAIN', 'sakapancafe.com')}{settings.MEDIA_URL}line/"
    return f"{base}{token}.jpg", f"{base}{token}-s.jpg"


def cleanup_images(days: int = 14) -> None:
    limit = timezone.now().timestamp() - days * 86400
    for p in _media_dir().glob("*.jpg"):
        if p.stat().st_mtime < limit:
            p.unlink(missing_ok=True)


def push_image(text: str, png: bytes, to: LineUser | None = None) -> bool:
    original, preview = publish_image(png)
    return push(
        [
            {"type": "text", "text": text[:5000]},
            {"type": "image", "originalContentUrl": original, "previewImageUrl": preview},
        ],
        to=to,
    )


# ---- 無料枠の見張り（毎朝の健康診断から呼ぶ） -------------------------------------

def quota_problem() -> str | None:
    if not line_api.enabled():
        return None
    try:
        limit, used = quota()
    except requests.RequestException:
        return "LINE の無料枠の使用数を確認できませんでした"
    if limit and used >= limit * WARN_RATIO:
        return f"LINE の無料枠を今月 {used} / {limit} 通使っています（残り {limit - used} 通）"
    return None
