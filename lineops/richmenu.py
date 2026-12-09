"""管理専用LINE の下に出すメニュー（リッチメニュー）。

登録された店主・開発者にだけ個別に付ける（全員向けの既定メニューにはしない）。
知らない人が友だち追加しても、メニューは出ない。
"""
from __future__ import annotations

import io
import logging
from pathlib import Path

import requests
from django.conf import settings

from . import line_api
from .models import LineState, LineUser

logger = logging.getLogger(__name__)

W, H = 2500, 843
FONT_DIR = Path(settings.BASE_DIR) / "sakapansite" / "fonts"
BRAND = (11, 85, 96)
CREAM = (250, 246, 238)

BUTTONS = [
    ("カレンダー", "予約・休み・営業時間", "action=calendar"),
    ("予約確認", "日ごとの予約と注文", "action=reservations"),
]


def build_image() -> bytes:
    from PIL import Image, ImageDraw, ImageFont

    img = Image.new("RGB", (W, H), CREAM)
    d = ImageDraw.Draw(img)
    big = ImageFont.truetype(str(FONT_DIR / "ZenMaruGothic-Bold.ttf"), 150)
    small = ImageFont.truetype(str(FONT_DIR / "ZenMaruGothic-Medium.ttf"), 72)
    half = W // len(BUTTONS)
    for i, (title, sub, _) in enumerate(BUTTONS):
        x0 = i * half
        d.rounded_rectangle((x0 + 40, 40, x0 + half - 40, H - 40), radius=60, fill="white", outline=BRAND, width=8)
        cx = x0 + half / 2
        d.text((cx, H / 2 - 40), title, font=big, fill=BRAND, anchor="mm")
        d.text((cx, H / 2 + 120), sub, font=small, fill=(90, 90, 90), anchor="mm")
    out = io.BytesIO()
    img.save(out, "PNG", optimize=True)
    return out.getvalue()


def _h() -> dict:
    return {"Authorization": f"Bearer {settings.LINE_CHANNEL_ACCESS_TOKEN}"}


def _action(title: str, data: str) -> dict:
    # LIFF があれば「カレンダー」はメニューから画面を直接開く（本人確認は LINE のログイン情報で行う）
    liff_id = getattr(settings, "LINE_LIFF_ID", "")
    if data == "action=calendar" and liff_id:
        return {"type": "uri", "uri": f"https://liff.line.me/{liff_id}"}
    if data == "action=reservations" and liff_id:
        return {"type": "uri", "uri": f"https://liff.line.me/{liff_id}?view=list"}
    return {"type": "postback", "data": data, "displayText": title}


def create() -> str:
    """メニューを作って画像を載せ、ID を保存する（古いメニューは消す）。"""
    half = W // len(BUTTONS)
    body = {
        "size": {"width": W, "height": H},
        "selected": True,
        "name": "さかぱん管理メニュー",
        "chatBarText": "メニュー",
        "areas": [
            {"bounds": {"x": i * half, "y": 0, "width": half, "height": H}, "action": _action(title, data)}
            for i, (title, _, data) in enumerate(BUTTONS)
        ],
    }
    r = requests.post(f"{line_api.API}/richmenu", headers=_h(), json=body, timeout=15)
    r.raise_for_status()
    rich_menu_id = r.json()["richMenuId"]
    r = requests.post(
        f"https://api-data.line.me/v2/bot/richmenu/{rich_menu_id}/content",
        headers={**_h(), "Content-Type": "image/png"},
        data=build_image(),
        timeout=30,
    )
    r.raise_for_status()
    state = LineState.get_solo()
    old = state.rich_menu_id
    state.rich_menu_id = rich_menu_id
    state.save(update_fields=["rich_menu_id"])
    if old:
        requests.delete(f"{line_api.API}/richmenu/{old}", headers=_h(), timeout=15)
    return rich_menu_id


def link(user: LineUser) -> bool:
    rich_menu_id = LineState.get_solo().rich_menu_id
    if not rich_menu_id or not line_api.enabled():
        return False
    try:
        r = requests.post(f"{line_api.API}/user/{user.user_id}/richmenu/{rich_menu_id}", headers=_h(), timeout=15)
        return r.status_code == 200
    except requests.RequestException as exc:
        logger.error("rich menu link failed: %s", type(exc).__name__)
        return False


def unlink(user: LineUser) -> None:
    try:
        requests.delete(f"{line_api.API}/user/{user.user_id}/richmenu", headers=_h(), timeout=15)
    except requests.RequestException:
        pass
