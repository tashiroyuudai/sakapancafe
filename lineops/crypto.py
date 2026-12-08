"""お客様の連絡先を暗号化して保存するための道具。

- 鍵は環境変数 CONTACT_ENCRYPTION_KEY（Fernet 形式。SECRET_KEY とは別の鍵）。
  未設定のとき（開発・テスト環境）だけ SECRET_KEY から作った鍵を使う。本番では必ず設定する。
- DB には暗号文だけが入る。DB のダンプやバックアップが漏れても、鍵がなければ読めない。
- 暗号文は改ざんを検知できる（Fernet は認証付き暗号）。読めないものは空文字として扱う。
"""
from __future__ import annotations

import base64
import hashlib
import logging
from functools import lru_cache

from django.conf import settings
from django.db import models

logger = logging.getLogger(__name__)


@lru_cache(maxsize=4)
def _fernet(key: str):
    from cryptography.fernet import Fernet

    return Fernet(key.encode("ascii"))


def _key() -> str:
    key = getattr(settings, "CONTACT_ENCRYPTION_KEY", "")
    if key:
        return key
    if not settings.DEBUG and not getattr(settings, "TESTING", False):
        raise RuntimeError("CONTACT_ENCRYPTION_KEY が設定されていません")
    digest = hashlib.sha256(("contact-key:" + settings.SECRET_KEY).encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii")


def encrypt(text: str) -> str:
    if not text:
        return ""
    return _fernet(_key()).encrypt(text.encode("utf-8")).decode("ascii")


def decrypt(token: str) -> str:
    if not token:
        return ""
    from cryptography.fernet import InvalidToken

    try:
        return _fernet(_key()).decrypt(token.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError):
        logger.error("contact decrypt failed")
        return ""


class EncryptedTextField(models.TextField):
    """Python 側では普通の文字列、DB には暗号文で入るフィールド。検索・並べ替えはできない。"""

    def from_db_value(self, value, expression, connection):
        return decrypt(value) if value else ""

    def get_prep_value(self, value):
        value = super().get_prep_value(value)
        return encrypt(value) if value else ""
