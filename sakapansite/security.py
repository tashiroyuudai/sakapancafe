import json
import urllib.parse
import urllib.request
from django.conf import settings
from django.core.cache import cache


def get_client_ip(request) -> str:
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR", "unknown")


def check_rate_limit(request, action: str, limit: int = 8, window_seconds: int = 600) -> bool:
    """Return True if the request is allowed, False if rate-limited."""
    ip = get_client_ip(request)
    cache_key = f"rl:{action}:{ip}"
    count = cache.get(cache_key, 0)
    if count >= limit:
        return False
    if count == 0:
        cache.set(cache_key, 1, timeout=window_seconds)
    else:
        try:
            cache.incr(cache_key)
        except ValueError:
            cache.set(cache_key, count + 1, timeout=window_seconds)
    return True


def verify_honeypot(data: dict) -> bool:
    """Return True if honeypot field is empty."""
    return not str(data.get("website", "") or "").strip()


def verify_turnstile(token: str, remote_ip: str = "") -> bool:
    """Verify Cloudflare Turnstile token when secret key is configured."""
    secret = getattr(settings, "TURNSTILE_SECRET_KEY", "")
    if not secret:
        return True
    if not token:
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
