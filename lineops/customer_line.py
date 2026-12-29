"""お客様用 LINE 公式アカウント（友だちになってくれたお客様向け）。

- 友だち追加：あいさつを返す（返信なので無料）
- メッセージが届いたら：個別のお返事はしていないことと、予約・問い合わせ・電話の案内を返す（無料）
  同じ人に何度も返さないよう、6時間に1回まで
- お客様の情報は何も保存しない（LINE の ID も残さない）
- 下のメニュー（リッチメニュー）：ホームページの各ページへ移動するだけ
- お知らせ（一斉送信）：管理画面から送る。友だちの人数分が無料枠（月200通）から減る
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import logging
from datetime import timedelta
from pathlib import Path

import requests
from django.conf import settings
from django.core.cache import cache
from django.http import HttpResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from . import line_api

logger = logging.getLogger(__name__)

MAX_BODY = 512 * 1024
REPLY_INTERVAL = 6 * 60 * 60
FONT_DIR = Path(settings.BASE_DIR) / "sakapansite" / "fonts"
MENU_W, MENU_H = 2500, 1686
BRAND = (11, 85, 96)
CREAM = (250, 246, 238)


def enabled() -> bool:
    return bool(
        getattr(settings, "CUSTOMER_LINE_CHANNEL_SECRET", "")
        and getattr(settings, "CUSTOMER_LINE_CHANNEL_ACCESS_TOKEN", "")
    )


def _h() -> dict:
    return {"Authorization": f"Bearer {settings.CUSTOMER_LINE_CHANNEL_ACCESS_TOKEN}"}


def site(path: str = "/") -> str:
    return f"https://{getattr(settings, 'SITE_DOMAIN', 'sakapancafe.com')}{path}"


def _store():
    from sakapansite.models import StoreSettings

    return StoreSettings.get_solo()


# ---- 返事の文 ---------------------------------------------------------------

def greeting_text() -> str:
    store = _store()
    return (
        f"友だち追加ありがとうございます！\n{store.store_name}です。\n\n"
        "お休みのお知らせや、季節のメニューなどの最新情報をお届けします。\n"
        "下のメニューから、ご予約・お休みの確認・アクセスなどをご覧いただけます。\n\n"
        "※このアカウントでは個別のお返事をしていません。"
        "お問い合わせは、ホームページのフォームかお電話でお願いいたします。"
    )


def auto_reply_text() -> str:
    store = _store()
    lines = [
        "メッセージありがとうございます。",
        "申し訳ありませんが、このアカウントでは個別のお返事をしていません。",
        "",
        f"・ご予約\n{site('/#reservation')}",
        f"・お問い合わせ\n{site('/#contact')}",
        f"・お休みの確認\n{site('/calendar/')}",
    ]
    if store.phone:
        lines.append(f"・お電話\n{store.phone}")
    return "\n".join(lines)


# ---- Webhook ----------------------------------------------------------------

def _reply(reply_token: str, text: str) -> None:
    if not reply_token:
        return
    body = {"replyToken": reply_token, "messages": [{"type": "text", "text": text[:5000]}]}
    try:
        r = requests.post(f"{line_api.API}/message/reply", headers=_h(), json=body, timeout=10)
        if r.status_code != 200:
            logger.error("customer LINE reply failed: %s", r.status_code)
    except requests.RequestException as exc:
        logger.error("customer LINE reply failed: %s", type(exc).__name__)


def _first_in_a_while(user_id: str) -> bool:
    # LINE の ID はそのまま残さず、ハッシュにして一時的に覚えるだけ
    key = "cl-reply:" + hashlib.sha256(user_id.encode("utf-8")).hexdigest()[:32]
    return cache.add(key, 1, REPLY_INTERVAL)


def handle_event(event: dict) -> None:
    kind = event.get("type")
    source = event.get("source") or {}
    if source.get("type") != "user":
        return
    token = event.get("replyToken", "")
    if kind == "follow":
        _reply(token, greeting_text())
    elif kind == "message" and _first_in_a_while(source.get("userId", "")):
        _reply(token, auto_reply_text())


@csrf_exempt
@require_POST
def webhook(request):
    if not enabled():
        return HttpResponse(status=503)
    body = request.body
    if len(body) > MAX_BODY:
        return HttpResponse(status=413)
    secret = settings.CUSTOMER_LINE_CHANNEL_SECRET
    if not line_api.verify_signature(secret, body, request.headers.get("X-Line-Signature", "")):
        return HttpResponse(status=403)
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return HttpResponse(status=400)
    for event in (data.get("events") or [])[:20]:
        try:
            handle_event(event)
        except Exception:
            logger.exception("customer LINE event failed")
    return HttpResponse("OK")


# ---- リッチメニュー（3×2） ---------------------------------------------------

def menu_buttons() -> list[tuple[str, str, str]]:
    store = _store()
    return [
        ("予約する", "席・持ち帰り", site("/#reservation")),
        ("お休み", "営業日カレンダー", site("/calendar/")),
        ("お問い合わせ", "フォーム", site("/#contact")),
        ("アクセス", "地図・道順", store.google_maps_link or site("/#access")),
        ("最新情報", "X（旧Twitter）", store.x_url or site("/")),
        ("ホームページ", "メニューなど", site("/")),
    ]


def build_menu_image() -> bytes:
    from PIL import Image, ImageDraw, ImageFont

    img = Image.new("RGB", (MENU_W, MENU_H), CREAM)
    d = ImageDraw.Draw(img)
    big = ImageFont.truetype(str(FONT_DIR / "ZenMaruGothic-Bold.ttf"), 132)
    small = ImageFont.truetype(str(FONT_DIR / "ZenMaruGothic-Medium.ttf"), 66)
    cw, ch = MENU_W // 3, MENU_H // 2
    for i, (title, sub, _) in enumerate(menu_buttons()):
        x0, y0 = (i % 3) * cw, (i // 3) * ch
        primary = i == 0
        d.rounded_rectangle(
            (x0 + 30, y0 + 30, x0 + cw - 30, y0 + ch - 30),
            radius=56,
            fill=BRAND if primary else "white",
            outline=BRAND,
            width=8,
        )
        cx, cy = x0 + cw / 2, y0 + ch / 2
        font = big
        size = 132
        while d.textlength(title, font=font) > cw - 160 and size > 70:
            size -= 6
            font = ImageFont.truetype(str(FONT_DIR / "ZenMaruGothic-Bold.ttf"), size)
        d.text((cx, cy - 45), title, font=font, fill="white" if primary else BRAND, anchor="mm")
        d.text((cx, cy + 100), sub, font=small, fill=(230, 240, 240) if primary else (90, 90, 90), anchor="mm")
    out = io.BytesIO()
    img.convert("RGB").save(out, "JPEG", quality=88)
    return out.getvalue()


def setup_rich_menu() -> str:
    """メニューを作って全員の既定にし、それまでのメニューは消す。"""
    cw, ch = MENU_W // 3, MENU_H // 2
    body = {
        "size": {"width": MENU_W, "height": MENU_H},
        "selected": True,
        "name": "さかぱん お客様メニュー",
        "chatBarText": "メニュー",
        "areas": [
            {
                "bounds": {"x": (i % 3) * cw, "y": (i // 3) * ch, "width": cw, "height": ch},
                "action": {"type": "uri", "label": title, "uri": uri},
            }
            for i, (title, _, uri) in enumerate(menu_buttons())
        ],
    }
    old = requests.get(f"{line_api.API}/richmenu/list", headers=_h(), timeout=15)
    old.raise_for_status()
    old_ids = [m["richMenuId"] for m in old.json().get("richmenus", [])]
    r = requests.post(f"{line_api.API}/richmenu", headers=_h(), json=body, timeout=15)
    r.raise_for_status()
    menu_id = r.json()["richMenuId"]
    r = requests.post(
        f"https://api-data.line.me/v2/bot/richmenu/{menu_id}/content",
        headers={**_h(), "Content-Type": "image/jpeg"},
        data=build_menu_image(),
        timeout=30,
    )
    r.raise_for_status()
    r = requests.post(f"{line_api.API}/user/all/richmenu/{menu_id}", headers=_h(), timeout=15)
    r.raise_for_status()
    for old_id in old_ids:
        requests.delete(f"{line_api.API}/richmenu/{old_id}", headers=_h(), timeout=15)
    return menu_id


# ---- 友だちの数・今月の残り・一斉送信 ----------------------------------------

def followers() -> int | None:
    """お知らせが届く人数の目安（友だち − ブロック）。LINE の集計は前日分までなので、少しずれることがある。"""
    cached = cache.get("cl-followers")
    if cached is not None:
        return cached
    today = timezone.localdate()
    for back in (1, 2, 3):
        day = (today - timedelta(days=back)).strftime("%Y%m%d")
        try:
            r = requests.get(f"{line_api.API}/insight/followers", headers=_h(), params={"date": day}, timeout=10)
        except requests.RequestException:
            return None
        if r.status_code != 200:
            return None
        data = r.json()
        if data.get("status") == "ready":
            count = max(0, int(data.get("followers", 0)) - int(data.get("blocks", 0)))
            cache.set("cl-followers", count, 60 * 60)
            return count
    return None


def quota() -> tuple[int | None, int | None]:
    """（今月の上限, 今月使った数）。上限なしのプランなら上限は None。"""
    try:
        q = requests.get(f"{line_api.API}/message/quota", headers=_h(), timeout=10)
        u = requests.get(f"{line_api.API}/message/quota/consumption", headers=_h(), timeout=10)
    except requests.RequestException:
        return None, None
    if q.status_code != 200 or u.status_code != 200:
        return None, None
    data = q.json()
    limit = int(data["value"]) if data.get("type") == "limited" else None
    return limit, int(u.json().get("totalUsage", 0))


def save_notice_image(data_url: str) -> str:
    """管理画面から届いた写真を確かめて、送信用に保存する。media 内の場所を返す。"""
    from PIL import Image

    if not data_url.startswith("data:image/"):
        raise ValueError("写真の形式が正しくありません")
    raw = base64.b64decode(data_url.split(",", 1)[1], validate=True)
    if len(raw) > 3 * 1024 * 1024:
        raise ValueError("写真が大きすぎます")
    img = Image.open(io.BytesIO(raw))
    img.load()
    img = img.convert("RGB")
    img.thumbnail((1600, 1600))
    folder = Path(settings.MEDIA_ROOT) / "notice"
    folder.mkdir(parents=True, exist_ok=True)
    name = hashlib.sha256(raw).hexdigest()[:24]
    img.save(folder / f"{name}.jpg", "JPEG", quality=85)  # 保存し直すので撮影場所などの情報は消える
    preview = img.copy()
    preview.thumbnail((480, 480))
    preview.save(folder / f"{name}-s.jpg", "JPEG", quality=80)
    return f"notice/{name}"


def notice_messages(text: str, image: str) -> list[dict]:
    messages = []
    if text:
        messages.append({"type": "text", "text": text[:5000]})
    if image:
        base = site(settings.MEDIA_URL)
        messages.append(
            {"type": "image", "originalContentUrl": f"{base}{image}.jpg", "previewImageUrl": f"{base}{image}-s.jpg"}
        )
    return messages


def broadcast(messages: list[dict], retry_key: str) -> tuple[bool, str]:
    """友だち全員に送る。同じ retry_key では LINE 側でも二重に送られない。"""
    headers = {**_h(), "X-Line-Retry-Key": retry_key}
    try:
        r = requests.post(f"{line_api.API}/message/broadcast", headers=headers, json={"messages": messages}, timeout=20)
    except requests.RequestException as exc:
        return False, type(exc).__name__
    if r.status_code == 200 or r.status_code == 409:  # 409 = 同じ retry_key で送信済み
        return True, ""
    if r.status_code == 429:
        return False, "今月の無料で送れる数を超えています"
    return False, f"LINE の応答 {r.status_code}"


def push_one(user_id: str, messages: list[dict]) -> tuple[bool, str]:
    """試し送信（自分にだけ）。お客様用 LINE を友だち追加している必要がある。"""
    try:
        r = requests.post(
            f"{line_api.API}/message/push", headers=_h(), json={"to": user_id, "messages": messages}, timeout=15
        )
    except requests.RequestException as exc:
        return False, type(exc).__name__
    if r.status_code == 200:
        return True, ""
    if r.status_code in (400, 403):
        return False, "お客様用LINEを友だち追加していないと、試し送信は届きません"
    return False, f"LINE の応答 {r.status_code}"
