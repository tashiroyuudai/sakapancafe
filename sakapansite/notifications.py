import json
import logging
import urllib.request
from django.conf import settings
from django.core.mail import send_mail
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


def dispatch_notification(
    store_settings,
    *,
    subject: str,
    body: str,
    payload: dict,
    customer_email: str = "",
    customer_subject: str = "",
    customer_body: str = "",
) -> tuple[str, str]:
    """
    Send notification according to StoreSettings.
    If production destination is unconfigured or channel is 'demo',
    returns ('demo', explanation_message) without pretending live delivery.
    """
    channel = store_settings.notification_channel
    email_ready = bool(store_settings.notification_email and getattr(settings, "EMAIL_HOST", ""))
    webhook_ready = bool(store_settings.notification_webhook_url)
    line_ready = bool(store_settings.line_channel_access_token and store_settings.line_target_id)

    wants_email = channel in {"email", "email_and_webhook"}
    wants_webhook = channel in {"webhook", "email_and_webhook"}
    wants_line = channel == "line"

    discord_ready = bool(getattr(settings, "DISCORD_WEBHOOK_URL", ""))

    channel_unready = channel == "demo" or (
        (wants_email and not email_ready)
        and (not wants_webhook or not webhook_ready)
    ) or (wants_webhook and not wants_email and not webhook_ready) or (wants_line and not line_ready)

    if channel_unready and not discord_ready:
        logger.info("[DEMO NOTIFICATION] %s\n%s", subject, body)
        return (
            "demo",
            "現在は本番通知先が未設定（デモ送信モード）のため、外部通知は行わず受付内容の記録のみを行いました。",
        )
    if channel_unready:
        # Discord だけが設定済みの場合は、他の通知手段は送らない
        wants_email = wants_webhook = wants_line = False

    sent_any = False
    errors: list[str] = []

    if discord_ready:
        try:
            send_discord(subject, body, event=str(payload.get("event", "")))
            sent_any = True
        except Exception as exc:
            logger.exception("Discord notification failed: %s", exc)
            errors.append("Discord通知")

    if wants_email and email_ready:
        try:
            send_mail(
                subject=subject,
                message=body,
                from_email=settings.DEFAULT_FROM_EMAIL,
                recipient_list=[store_settings.notification_email],
                fail_silently=False,
            )
            sent_any = True
        except Exception as exc:
            logger.exception("Email notification failed: %s", exc)
            errors.append("メール通知")

    if wants_webhook and webhook_ready:
        try:
            webhook_payload = {
                "title": subject,
                "text": body,
                **payload,
            }
            _post_json(store_settings.notification_webhook_url, webhook_payload)
            sent_any = True
        except Exception as exc:
            logger.exception("Webhook notification failed: %s", exc)
            errors.append("Webhook通知")

    if wants_line and line_ready:
        try:
            line_payload = {
                "to": store_settings.line_target_id,
                "messages": [{"type": "text", "text": f"{subject}\n\n{body}"[:4500]}],
            }
            _post_json(
                "https://api.line.me/v2/bot/message/push",
                line_payload,
                headers={"Authorization": f"Bearer {store_settings.line_channel_access_token}"},
            )
            sent_any = True
        except Exception as exc:
            logger.exception("LINE notification failed: %s", exc)
            errors.append("LINE通知")

    if (
        store_settings.send_customer_auto_reply
        and customer_email
        and customer_subject
        and customer_body
        and getattr(settings, "EMAIL_HOST", "")
    ):
        try:
            send_mail(
                subject=customer_subject,
                message=customer_body,
                from_email=settings.DEFAULT_FROM_EMAIL,
                recipient_list=[customer_email],
                fail_silently=False,
            )
        except Exception as exc:
            logger.exception("Customer auto-reply failed: %s", exc)

    if sent_any and not errors:
        return ("sent", "店舗へ通知を送信しました。")
    if sent_any:
        return ("partial", f"受付を保存しました（一部通知に失敗: {', '.join(errors)}）。")
    return ("failed", "受付内容は保存しましたが、店舗通知の送信に失敗しました。")
