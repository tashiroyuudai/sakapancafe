import json
import urllib.parse
import urllib.request
from django.conf import settings
from django.core.cache import cache


def get_client_ip(request) -> str:
    """接続元 IP。

    X-Forwarded-For はお客様側で自由に書き換えられるため使わない。
    本番では nginx（real_ip モジュール）が、手前のプロキシ（https-portal）が付けた
    X-Real-IP から本当の接続元を REMOTE_ADDR に設定している。
    """
    return request.META.get("REMOTE_ADDR", "") or "unknown"


def check_rate_limit(request, action: str, limit: int = 8, window_seconds: int = 600) -> bool:
    """Return True if the request is allowed, False if rate-limited."""
    ip = get_client_ip(request)
    cache_key = f"rl:{action}:{ip}"
    if cache.add(cache_key, 1, timeout=window_seconds):
        return True
    try:
        count = cache.incr(cache_key)
    except ValueError:  # 期限切れ直後
        cache.set(cache_key, 1, timeout=window_seconds)
        return True
    return count <= limit


def verify_honeypot(data: dict) -> bool:
    """Return True if honeypot field is empty."""
    return not str(data.get("website", "") or "").strip()


def verify_turnstile(token: str, remote_ip: str = "") -> bool:
    """Verify Cloudflare Turnstile token when secret key is configured."""
    secret = getattr(settings, "TURNSTILE_SECRET_KEY", "")
    if not secret:
        return True
    if not token or len(token) > 2048:
        return False
    payload = urllib.parse.urlencode(
        {
            "secret": secret,
            "response": token,
            "remoteip": remote_ip,
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        "https://challenges.cloudflare.com/turnstile/v0/siteverify",
        data=payload,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            body = json.loads(resp.read().decode("utf-8"))
            return bool(body.get("success"))
    except Exception:
        return False


def parse_json_body(request, max_bytes: int = 32 * 1024):
    """API 用: JSON のオブジェクト（dict）だけを受け付ける。大きすぎる・形式違いは None。"""
    if len(request.body) > max_bytes:
        return None
    try:
        data = json.loads(request.body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    return data if isinstance(data, dict) else None
