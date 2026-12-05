import json
import logging
import urllib.request
from django.conf import settings
from django.utils import timezone

logger = logging.getLogger(__name__)

DISCORD_COLORS = {
    "reservation": 0x1FB3BD,  # ターコイズ
    "contact": 0xF6B93B,  # イエロー
    "alert": 0xD9534F,  # 赤（要対応）
}


def _post_json(url: str, payload: dict, headers: dict | None = None) -> None:
    # Discord は既定の Python-urllib の User-Agent を拒否することがあるため明示する
    req_headers = {"Content-Type": "application/json; charset=utf-8", "User-Agent": "sakapancafe-notifier/1.0"}
    if headers:
        req_headers.update(headers)
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=req_headers, method="POST")
    with urllib.request.urlopen(req, timeout=5) as resp:
        if resp.status >= 400:
            raise RuntimeError(f"HTTP {resp.status}")


def send_discord(subject: str, body: str, *, event: str = "") -> None:
    """管理者用 Discord チャンネルへ Webhook で投稿する。

    URL は環境変数 DISCORD_WEBHOOK_URL（未設定なら何もしない）。
    お客様の入力に @everyone などが含まれても通知が飛ばないよう allowed_mentions で抑止する。
    """
    url = getattr(settings, "DISCORD_WEBHOOK_URL", "")
    if not url:
        return
    if not url.startswith(("https://discord.com/api/webhooks/", "https://discordapp.com/api/webhooks/")):
        raise ValueError("DISCORD_WEBHOOK_URL が Discord の Webhook URL ではありません")
    payload = {
        "username": "さかぱん cafe 通知",
        "allowed_mentions": {"parse": []},
        "embeds": [
            {
                "title": subject[:256],
                "description": body[:4000],
                "color": DISCORD_COLORS.get(event, 0x0B5560),
                "timestamp": timezone.now().isoformat(),
            }
        ],
    }
    _post_json(url, payload)


def _webhook_url() -> str:
    url = getattr(settings, "DISCORD_WEBHOOK_URL", "")
    if url and not url.startswith(("https://discord.com/api/webhooks/", "https://discordapp.com/api/webhooks/")):
        raise ValueError("DISCORD_WEBHOOK_URL が Discord の Webhook URL ではありません")
    return url


def send_discord_file(message: str, filename: str, content: bytes, mime: str = "image/png") -> bool:
    """画像などのファイルを管理者 Discord に投稿する。Discord 未設定なら False。"""
    import requests

    url = _webhook_url()
    if not url:
        return False
    payload = {"username": "さかぱん cafe 通知", "content": message[:1900], "allowed_mentions": {"parse": []}}
    resp = requests.post(
        url,
        data={"payload_json": json.dumps(payload, ensure_ascii=False)},
        files={"files[0]": (filename, content, mime)},
        headers={"User-Agent": "sakapancafe-notifier/1.0"},
        timeout=20,
    )
    resp.raise_for_status()
    return True


def discord_enabled() -> bool:
    return bool(getattr(settings, "DISCORD_WEBHOOK_URL", ""))


def notify_staff(subject: str, body: str, *, event: str = "") -> str:
    """管理者 Discord へ通知する（お客様情報の受け渡し先は Discord と Google カレンダーのみ）。

    戻り値: "sent"（送信成功） / "failed"（送信失敗） / "disabled"（Discord 未設定）
    本文にはお客様情報が含まれるため、失敗時もログには本文を書き出さない。
    """
    if not discord_enabled():
        return "disabled"
    try:
        send_discord(subject, body, event=event)
        return "sent"
    except Exception as exc:
        logger.error("Discord notification failed (%s): %s", event or "-", type(exc).__name__)
        return "failed"
