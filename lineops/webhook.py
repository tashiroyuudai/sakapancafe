"""管理専用LINE の Webhook（LINE からのメッセージの受け口）。

- 署名が正しくないものは 403 で捨てる
- 登録されていない人には何も返さない（合言葉が正しいときだけ登録して返事する）
- 合言葉を何度も間違える人は、しばらく受け付けない
"""
from __future__ import annotations

import json
import logging
import re
import unicodedata
from datetime import time

from django.conf import settings
from django.core.cache import cache
from django.http import HttpResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from . import line_api
from .models import LineState, LineUser

logger = logging.getLogger(__name__)

MAX_BODY = 512 * 1024
MAX_FAILURES = 5
LOCK_SECONDS = 60 * 60
MORNING_RE = re.compile(r"朝(\d{1,2})(?::(\d{2}))?")

HELP_OWNER = (
    "さかぱん cafe 管理専用LINEです。\n"
    "新しい予約やお問い合わせは、ここにお知らせが届きます。\n"
    "お知らせの下のボタン（受ける／お断りする・返信する）から、お客様にメールで返事ができます。送る前に、メールの全文を確認できます。\n"
    "下のメニューの「予約確認」で、今日から7日間の予約を見られます。\n"
    "「カレンダー」で、お休みや営業時間の変更を登録できます。"
)
HELP_DEVELOPER = (
    "開発者として登録されています。\n"
    "・テストON：24時間、通知が開発者にも届きます\n"
    "・テストOFF：テストモードを終わります\n"
    "・状態：テストモード・登録者の数・朝の通知時刻を表示します\n"
    "・朝 8:30：本日の予約一覧を送る時刻を変えます\n"
    "・予約確認：今日から7日間の予約を表示します\n"
    "・カレンダー：休み・営業時間の変更の画面を開きます"
)


def _dev_alert(subject: str, body: str = "") -> None:
    try:
        from sakapansite.models import StoreSettings
        from sakapansite.notifications import send_discord

        store = StoreSettings.get_solo()
        send_discord(f"【{store.store_name}】{subject}", body, event="alert")
    except Exception as exc:
        logger.error("Discord alert failed: %s", type(exc).__name__)


def _short(user_id: str) -> str:
    return f"…{user_id[-6:]}" if user_id else "?"


@csrf_exempt
@require_POST
def webhook(request):
    secret = getattr(settings, "LINE_CHANNEL_SECRET", "")
    if not line_api.enabled():
        return HttpResponse(status=503)
    body = request.body
    if len(body) > MAX_BODY:
        return HttpResponse(status=413)
    if not line_api.verify_signature(secret, body, request.headers.get("X-Line-Signature", "")):
        return HttpResponse(status=403)
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return HttpResponse(status=400)
    for event in data.get("events", []):
        try:
            handle_event(event)
        except Exception as exc:  # 1件の失敗で他のイベントを落とさない
            logger.error("LINE event failed: %s", type(exc).__name__)
    return HttpResponse("ok")


def handle_event(event: dict) -> None:
    source = event.get("source") or {}
    if source.get("type") != "user":
        return  # グループ等は無視
    user_id = source.get("userId", "")
    kind = event.get("type")
    user = line_api.find_user(user_id)
    token = event.get("replyToken", "")

    if kind == "follow":
        if user is None:
            _dev_alert("管理専用LINEに、登録されていない人が友だち追加しました", f"ID の末尾: {_short(user_id)}\n合言葉がない限り、何も操作できません。")
        else:
            from . import richmenu

            richmenu.link(user)  # ブロック解除などで付け直す
            if user.blocked_at:
                LineUser.objects.filter(pk=user.pk).update(blocked_at=None)
                if user.role == LineUser.ROLE_OWNER:
                    _dev_alert(
                        f"管理専用LINEのブロックを{user.get_role_display()}（{user.display_name}）が解除しました",
                        "これからの通知は、また店主の LINE に届きます。",
                    )
        return
    if kind == "unfollow":
        if user is not None:
            LineUser.objects.filter(pk=user.pk).update(blocked_at=timezone.now())
            if user.role == LineUser.ROLE_OWNER:
                body = (
                    "店主の LINE には通知が届きません。ブロックが解除されるまで、予約・お問い合わせの通知は"
                    "開発者の LINE に届けます（開発者の LINE にも届かないときは Discord へ）。\n"
                    "店主に、LINE の「管理専用LINE」のブロック解除をお願いしてください。"
                )
            else:
                body = "開発者の LINE には通知が届きません。"
            _dev_alert(f"管理専用LINEを{user.get_role_display()}（{user.display_name}）がブロック・削除しました（要確認）", body)
        return
    if kind == "postback":
        if user is not None:
            from . import flow

            data = (event.get("postback") or {}).get("data", "")
            if not flow.handle_postback(user, data, token):
                _postback(user, data, token)
        return
    if kind != "message" or (event.get("message") or {}).get("type") != "text":
        return

    text = (event["message"].get("text") or "").strip()
    if user is None:
        _try_register(user_id, text, token)
        return
    from . import flow

    if not flow.handle_text(user, text, token):  # 追記・返信の文章を待っているとき
        _command(user, text, token)


def _try_register(user_id: str, text: str, token: str) -> None:
    lock_key = f"line-reg-fail:{user_id}"
    failures = cache.get(lock_key, 0)
    if failures >= MAX_FAILURES:
        return
    role = line_api.redeem_code(text)
    if role is None:
        cache.set(lock_key, failures + 1, LOCK_SECONDS)
        if failures + 1 == MAX_FAILURES:
            _dev_alert("管理専用LINEで合言葉が5回間違えられました", f"ID の末尾: {_short(user_id)}\n1時間受け付けを止めています。")
        return  # 登録されていない人には何も返さない
    name = line_api.profile_name(user_id)
    user, _ = LineUser.objects.update_or_create(
        user_id=user_id, defaults={"role": role, "display_name": name, "is_active": True}
    )
    from . import richmenu

    richmenu.link(user)
    label = dict(LineUser.ROLE_CHOICES)[role]
    cache.delete(lock_key)
    line_api.reply(token, [f"{label}として登録しました。", HELP_OWNER if role == LineUser.ROLE_OWNER else HELP_DEVELOPER])
    _dev_alert(f"管理専用LINEに{label}が登録されました", f"LINE の表示名: {name or '（取得できず）'}\n心当たりがない場合は、すぐに登録を取り消してください。")


def _command(user: LineUser, text: str, token: str) -> None:
    t = unicodedata.normalize("NFKC", text).replace(" ", "").upper()
    is_dev = user.role == LineUser.ROLE_DEVELOPER
    if is_dev and t in ("テストON", "TESTON"):
        until = timezone.localtime(line_api.set_test_mode(True))
        line_api.reply(token, [f"テストモードをONにしました（{until:%m/%d %H:%M} に自動でOFFになります）。"])
    elif is_dev and t in ("テストOFF", "TESTOFF"):
        line_api.set_test_mode(False)
        line_api.reply(token, ["テストモードをOFFにしました。"])
    elif is_dev and t == "状態":
        owners = LineUser.objects.filter(role=LineUser.ROLE_OWNER, is_active=True).count()
        devs = LineUser.objects.filter(role=LineUser.ROLE_DEVELOPER, is_active=True).count()
        mode = "ON" if line_api.test_mode_on() else "OFF"
        morning = LineState.get_solo().morning_time
        line_api.reply(token, [f"テストモード：{mode}\n登録者：店主 {owners}人・開発者 {devs}人\n本日の予約一覧：毎朝 {morning:%H:%M}"])
    elif is_dev and (m := MORNING_RE.fullmatch(t)):
        hour, minute = int(m.group(1)), int(m.group(2) or 0)
        if hour > 23 or minute > 59:
            line_api.reply(token, ["時刻は 0:00〜23:59 で指定してください（例：朝 8:30）。"])
            return
        state = LineState.get_solo()
        state.morning_time = time(hour, minute)
        state.save(update_fields=["morning_time"])
        line_api.reply(token, [f"本日の予約一覧を毎朝 {hour}:{minute:02d} に送るようにしました。"])
    elif t in ("予約確認", "予約"):
        _postback(user, "action=reservations", token)
    elif t in ("カレンダー", "休み", "営業時間"):
        _postback(user, "action=calendar", token)
    elif t in ("ヘルプ", "HELP", "?", "？"):
        line_api.reply(token, [HELP_DEVELOPER if is_dev else HELP_OWNER])


def _postback(user: LineUser, data: str, token: str) -> None:
    if data == "action=reservations":
        from .reservations import upcoming_text

        line_api.reply(token, [upcoming_text()])
    elif data == "action=calendar":
        from .owner_calendar import link_message

        line_api.reply(token, [link_message(user)])
