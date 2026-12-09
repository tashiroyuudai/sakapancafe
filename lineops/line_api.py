"""LINE Messaging API との通信と、利用者の認識・テストモード。

- 署名の確認: LINE から届いたものかを X-Line-Signature で確かめる（偽物は受け付けない）
- 返信（reply）: 相手の操作への返事。無料枠の数に入らない
- 送信（push）: こちらから送る通知。無料枠（月200通）の数に入る
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import secrets
import unicodedata
from datetime import timedelta

import requests
from django.conf import settings
from django.utils import timezone

from .models import LineState, LineUser, RegistrationCode

logger = logging.getLogger(__name__)

API = "https://api.line.me/v2/bot"
TEST_MODE_HOURS = 24
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # 見間違えやすい 0/O・1/I は使わない
CODE_LENGTH = 8
CODE_MINUTES = 30


def enabled() -> bool:
    return bool(getattr(settings, "LINE_CHANNEL_SECRET", "") and getattr(settings, "LINE_CHANNEL_ACCESS_TOKEN", ""))


def verify_signature(secret: str, body: bytes, signature: str) -> bool:
    if not secret or not signature:
        return False
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).digest()
    return hmac.compare_digest(base64.b64encode(digest).decode("ascii"), signature)


def _headers() -> dict:
    return {"Authorization": f"Bearer {settings.LINE_CHANNEL_ACCESS_TOKEN}"}


def as_message(m) -> dict:
    return {"type": "text", "text": m[:5000]} if isinstance(m, str) else m


def reply(reply_token: str, texts: list) -> None:
    """返事を送る（無料枠の数に入らない）。文字列はテキスト、dict はそのままのメッセージ。失敗してもログだけ残す。"""
    if not reply_token or not texts:
        return
    body = {"replyToken": reply_token, "messages": [as_message(t) for t in texts[:5]]}
    try:
        r = requests.post(f"{API}/message/reply", headers=_headers(), json=body, timeout=10)
        if r.status_code != 200:
            logger.error("LINE reply failed: %s", r.status_code)
    except requests.RequestException as exc:
        logger.error("LINE reply failed: %s", type(exc).__name__)


def profile_name(user_id: str) -> str:
    try:
        r = requests.get(f"{API}/profile/{user_id}", headers=_headers(), timeout=10)
        if r.status_code == 200:
            return str(r.json().get("displayName", ""))[:100]
    except requests.RequestException:
        pass
    return ""


# ---- 利用者の認識 -----------------------------------------------------------

def find_user(user_id: str) -> LineUser | None:
    return LineUser.objects.filter(user_id=user_id, is_active=True).first()


def _code_hash(code: str) -> str:
    key = settings.SECRET_KEY.encode("utf-8")
    return hmac.new(key, code.encode("utf-8"), hashlib.sha256).hexdigest()


def issue_code(role: str, minutes: int = CODE_MINUTES) -> tuple[str, timezone.datetime]:
    code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))
    expires = timezone.now() + timedelta(minutes=max(1, min(minutes, 24 * 60)))
    RegistrationCode.objects.create(code_hash=_code_hash(code), role=role, expires_at=expires)
    return code, expires


def normalize_code(text: str) -> str:
    t = unicodedata.normalize("NFKC", text or "").upper()
    for word in ("登録", " ", "　", "-", ":", "："):
        t = t.replace(word, "")
    return t


def redeem_code(text: str) -> str | None:
    """合言葉が正しく、期限内で未使用なら役割を返して使用済みにする。"""
    code = normalize_code(text)
    if len(code) != CODE_LENGTH or any(c not in CODE_ALPHABET for c in code):
        return None
    now = timezone.now()
    updated = RegistrationCode.objects.filter(
        code_hash=_code_hash(code), used_at__isnull=True, expires_at__gt=now
    )
    rc = updated.first()
    if rc is None:
        return None
    # 同時に2回届いても1回しか使えないよう、条件付きで更新する
    if updated.filter(pk=rc.pk).update(used_at=now) != 1:
        return None
    return rc.role


# ---- テストモード -----------------------------------------------------------

def test_mode_on() -> bool:
    until = LineState.get_solo().test_mode_until
    return bool(until and until > timezone.now())


def set_test_mode(on: bool):
    state = LineState.get_solo()
    state.test_mode_until = timezone.now() + timedelta(hours=TEST_MODE_HOURS) if on else None
    state.save(update_fields=["test_mode_until"])
    return state.test_mode_until
