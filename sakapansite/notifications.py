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


# ---- 少し待ってから1通にまとめて送る ------------------------------------------------
# 例: 店主が休みを5日続けて登録すると、1日ごとに「変更しました」「Googleマップを更新しました」が
# 届いて埋もれてしまう。最初の知らせから DIGEST_DELAY たったら、それまでの分を1通にまとめて送る。

DIGEST_DELAY_MINUTES = 30
DIGEST_GROUPS = {
    "owner": "■ LINE の管理画面から変えた日",
    "gbp": "■ Googleマップの特別営業時間に反映した内容",
}


def queue_notice(group: str, line: str) -> None:
    """あとでまとめて送る知らせを1行ためる（Discord 未設定なら何もしない）。"""
    if not discord_enabled():
        return
    from .models import PendingNotice

    PendingNotice.objects.create(group=group, line=line[:500])


def flush_notices(now=None, force: bool = False) -> int:
    """いちばん古い知らせから DIGEST_DELAY_MINUTES たっていたら、たまった分を1通で送る。送った行数を返す。"""
    from datetime import timedelta

    from .models import PendingNotice, StoreSettings

    now = now or timezone.now()
    first = PendingNotice.objects.first()
    if first is None or (not force and first.created_at > now - timedelta(minutes=DIGEST_DELAY_MINUTES)):
        return 0
    items = list(PendingNotice.objects.all()[:200])
    lines: list[str] = []
    for group, title in list(DIGEST_GROUPS.items()) + [(g, f"■ {g}") for g in {i.group for i in items} - set(DIGEST_GROUPS)]:
        part = [i.line for i in items if i.group == group]
        if part:
            lines += ([""] if lines else []) + [title] + [f"・{x}" for x in part]
    store = StoreSettings.get_solo()
    send_discord(f"【{store.store_name}】営業日の変更のまとめ（{len(items)}件）", "\n".join(lines), event="contact")
    # 送れてから消す（送れなかったら次の回にもう一度）
    PendingNotice.objects.filter(pk__in=[i.pk for i in items]).delete()
    return len(items)
