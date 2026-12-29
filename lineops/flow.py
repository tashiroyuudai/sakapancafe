"""管理専用LINE での予約・お問い合わせへの返事。店主は「聞かれたことに答えるだけ」で進む。

予約:
  お知らせ「この予約をどうしますか？」[受ける][お断りする][保留]
  ├ 受ける／お断りする →「お客様に伝えることはありますか？」（文章を送る or [ない]）
  └ 保留              →「お客様に聞きたいことを、文章で送ってください」
  → メールの全文を見せて「送ってよいですか？」[はい][いいえ]
     ├ はい   → 送信。続けて、待っている次の予約・お問い合わせを聞く
     └ いいえ → 文章をもう一度聞く
  受付・確定・保留のメールには、お客様専用の「ご予約についてのご連絡」ページのリンクが付く。
  お客様がそこから送ったものは、必ず LINE に届く:
  - 確認待ちの予約への返事  → また [受ける][お断りする][保留]（何往復でも）
  - 確定済みの予約へのメッセージ → [返事をする][返事しない]
  - キャンセルのお願い → [キャンセルを受ける][保留]（店主が確認してから確定する）

お問い合わせ:
  お知らせ「このお問い合わせに返事をしますか？」[返事をする][返事しない]
  └ 返事をする →「返事を文章で送ってください」→ 全文 →「送ってよいですか？」[はい][いいえ]

- 途中経過は 1人1件・24時間で無効
- ボタンには使い捨ての番号（nonce）を付け、最新のボタンだけを受け付ける
- 送信の直前に予約の状態を確かめ直し、二重に送らない（行ロック）
"""
from __future__ import annotations

import logging
import secrets
import unicodedata
from datetime import timedelta
from urllib.parse import parse_qs

from django.db import transaction
from django.utils import timezone

from . import line_api, mail
from .models import Conversation, Inquiry, LineUser, ReservationContact

logger = logging.getLogger(__name__)

TTL = timedelta(hours=24)
MAX_TEXT = 1000
WEEKDAYS = "月火水木金土日"
EXPIRED = "このボタンは使えなくなりました。いちばん新しいメッセージのボタンを押してください。"
CANCELLED = "やめました。お客様には何も送っていません。\nあとで、予約のお知らせのボタンから続きができます。"
CANCEL_WORDS = {"やめる", "ヤメル", "キャンセル", "中止"}
NOTHING_WORDS = {"ない", "なし", "ナイ", "ナシ", "無い", "無し"}


# ---- メッセージの部品 --------------------------------------------------------

def _pb(label: str, data: str, display: str | None = None) -> dict:
    return {"type": "postback", "label": label[:20], "data": data[:300], "displayText": (display or label)[:300]}


def confirm(text: str, yes: tuple[str, str], no: tuple[str, str], alt: str) -> dict:
    return {
        "type": "template",
        "altText": alt[:400],
        "template": {"type": "confirm", "text": text[:240], "actions": [_pb(*yes), _pb(*no)]},
    }


def buttons(text: str, actions: list[tuple[str, str]], alt: str) -> dict:
    return {
        "type": "template",
        "altText": alt[:400],
        "template": {"type": "buttons", "text": text[:160], "actions": [_pb(*a) for a in actions[:4]]},
    }


def reservation_buttons(reservation_id: int, has_note: bool = False) -> dict:
    return buttons(
        "この予約をどうしますか？",
        [
            ("受ける", f"rv={reservation_id}&a=accept"),
            ("お断りする", f"rv={reservation_id}&a=decline"),
            ("保留（お客様に聞く）", f"rv={reservation_id}&a=hold"),
        ],
        "この予約をどうしますか？（スマートフォンの LINE で答えてください）",
    )


def inquiry_buttons(inquiry_id: int) -> dict:
    return confirm(
        "このお問い合わせに返事をしますか？",
        ("返事をする", f"iq={inquiry_id}&a=reply"),
        ("返事しない", f"iq={inquiry_id}&a=dismiss"),
        "このお問い合わせに返事をしますか？（スマートフォンの LINE で答えてください）",
    )


def _date_label(r) -> str:
    return f"{r.date.month}月{r.date.day}日（{WEEKDAYS[r.date.weekday()]}）{r.time_slot:%H:%M}"


def reservation_summary(r, contact) -> str:
    """LINE で見せる予約の中身（お知らせ・お客様の返事・次の予約の案内で共通）。"""
    lines = [f"{contact.name if contact else '（お名前なし）'} 様", _date_label(r)]
    items = list(r.items.all())
    if r.reservation_type == "seat":
        seat = r.get_seating_preference_display()
        lines.append(f"お席 {r.guests}名" + ("" if r.seating_preference == "any" else f"（{seat}）"))
        if items:
            lines.append("ご注文：" + "、".join(f"{i.item_name_snapshot}×{i.quantity}" for i in items))
    else:
        lines.append("持ち帰り：" + "、".join(f"{i.item_name_snapshot}×{i.quantity}" for i in items))
    if contact and contact.note:
        lines.append(f"備考：{contact.note}")
    if contact and contact.memo:
        lines.append(f"店のメモ：{contact.memo}")
    lines.append(f"予約番号：{r.booking_code}")
    return "\n".join(lines)


def reservation_messages(r, contact, header: str) -> list[dict]:
    return [{"type": "text", "text": f"{header}\n\n{reservation_summary(r, contact)}"[:5000]}, reservation_buttons(r.pk)]


def customer_buttons(c) -> dict:
    r = c.reservation
    if c.customer_request == "cancel":
        return buttons(
            "キャンセルを受けますか？",
            [("キャンセルを受ける", f"rv={r.pk}&a=cancel"), ("保留（お客様に聞く）", f"rv={r.pk}&a=hold")],
            "キャンセルを受けますか？（スマートフォンの LINE で答えてください）",
        )
    if r.status == "received":
        return reservation_buttons(r.pk)
    return confirm(
        "お客様に返事をしますか？",
        ("返事をする", f"rv={r.pk}&a=message"),
        ("返事しない", f"rv={r.pk}&a=nomsg"),
        "お客様に返事をしますか？（スマートフォンの LINE で答えてください）",
    )


def customer_messages(c, header: str = "") -> list[dict]:
    """お客様が「ご予約についてのご連絡」ページから送ってきたときのお知らせ。"""
    r = c.reservation
    if not header:
        if c.customer_request == "cancel":
            header = f"{c.name} 様から「予約をキャンセルしたい」と連絡がありました。"
        elif c.question:
            header = f"{c.name} 様から返事が来ました。"
        else:
            header = f"{c.name} 様からメッセージが届きました。"
    parts = [header]
    if c.customer_message:
        parts.append(f"「{c.customer_message}」")
    if c.question:
        parts.append(f"（お店から伝えたこと：{c.question}）")
    status = "確定済み" if r.status == "confirmed" else "確認待ち"
    parts.append(f"■ 予約（{status}）\n{reservation_summary(r, c)}")
    return [{"type": "text", "text": "\n\n".join(parts)[:5000]}, customer_buttons(c)]


def inquiry_messages(q, header: str) -> list[dict]:
    phone = f"\n電話：{q.phone}" if q.phone else ""
    text = f"{header}\n\n{q.name} 様{phone}\n「{q.message}」"
    return [{"type": "text", "text": text[:5000]}, inquiry_buttons(q.pk)]


# ---- 途中経過 ---------------------------------------------------------------

def _start(user: LineUser, kind: str, target_id: int, decision: str, step: str) -> Conversation:
    conv, _ = Conversation.objects.update_or_create(
        user=user,
        defaults={
            "kind": kind,
            "target_id": target_id,
            "decision": decision,
            "step": step,
            "addendum": "",
            "nonce": secrets.token_hex(4),
            "expires_at": timezone.now() + TTL,
        },
    )
    return conv


def _active(user: LineUser) -> Conversation | None:
    conv = Conversation.objects.filter(user=user).first()
    if conv and conv.expires_at <= timezone.now():
        conv.delete()
        return None
    return conv


def _set_step(conv: Conversation, step: str) -> None:
    conv.step = step
    conv.nonce = secrets.token_hex(4)  # 前のボタンは使えなくする
    conv.save(update_fields=["step", "nonce", "addendum"])


def _c(conv: Conversation, action: str) -> str:
    return f"c={action}&n={conv.nonce}"


def _ask_text(conv: Conversation) -> list:
    """文章を聞く（受ける・断るなら [ない] も出す）。"""
    if conv.kind == Conversation.KIND_INQUIRY:
        return ["お客様への返事を、文章で送ってください。\n（あいさつと店名は自動で付きます）"]
    if conv.decision == "hold":
        return ["お客様に聞きたいことを、文章で送ってください。\n例：卵を使わないメニューでもよろしいですか？"]
    if conv.decision == "message":
        return ["お客様への返事を、文章で送ってください。\n（あいさつと店名は自動で付きます）"]
    label = {"accept": "受ける", "decline": "お断りする", "cancel": "キャンセルを受ける"}[conv.decision]
    return [
        buttons(
            f"「{label}」ですね。\nお客様に伝えることはありますか？\nあれば文章で送ってください。なければ「ない」を押してください。",
            [("ない", _c(conv, "none"))],
            "お客様に伝えることはありますか？（文章で送るか「ない」）",
        )
    ]


# ---- 入口 -------------------------------------------------------------------

def handle_postback(user: LineUser, data: str, token: str) -> bool:
    """この流れのボタンなら処理して True。"""
    q = {k: v[0] for k, v in parse_qs(data).items()}
    if "rv" in q:
        _on_reservation(user, q.get("rv", ""), q.get("a", ""), token)
        return True
    if "iq" in q:
        _on_inquiry(user, q.get("iq", ""), q.get("a", ""), token)
        return True
    if "c" in q:
        conv = _active(user)
        if conv is None or not secrets.compare_digest(conv.nonce, q.get("n", "")):
            line_api.reply(token, [EXPIRED])
            return True
        _on_step(user, conv, q["c"], token)
        return True
    return False


def handle_text(user: LineUser, text: str, token: str) -> bool:
    """文章を待っているときの文字入力なら処理して True。"""
    conv = _active(user)
    if conv is None or conv.step != "await_text":
        return False
    t = unicodedata.normalize("NFKC", text).strip()
    if t in CANCEL_WORDS:
        conv.delete()
        line_api.reply(token, [CANCELLED])
        return True
    if t in NOTHING_WORDS and conv.kind == Conversation.KIND_RESERVATION and conv.decision in ("accept", "decline", "cancel"):
        conv.addendum = ""
    else:
        if len(text) > MAX_TEXT:
            line_api.reply(token, [f"文章が長すぎます（{MAX_TEXT}文字まで）。短くして、もう一度送ってください。"])
            return True
        conv.addendum = text.strip()
    _set_step(conv, "preview")
    _preview(conv, token)
    return True


# ---- 予約 -------------------------------------------------------------------

def _load_reservation(rid):
    from calendarapp.models import Reservation

    try:
        return Reservation.objects.filter(pk=int(rid)).first()
    except (TypeError, ValueError):
        return None


def _allowed(r, contact, action: str) -> bool:
    asked = bool(contact and contact.customer_request)
    if action in ("accept", "decline"):
        return r.status == "received"
    if action == "hold":
        return r.status == "received" or (r.status == "confirmed" and asked)
    if action == "cancel":
        return r.status in ("received", "confirmed") and contact is not None and contact.customer_request == "cancel"
    if action in ("message", "nomsg"):
        return r.status == "confirmed" and asked
    return False


def _on_reservation(user: LineUser, rid: str, action: str, token: str) -> None:
    r = _load_reservation(rid)
    if r is None or action not in ("accept", "decline", "hold", "cancel", "message", "nomsg"):
        line_api.reply(token, ["この予約は見つかりませんでした（取り消し・削除済みの可能性があります）。"])
        return
    contact = ReservationContact.objects.filter(reservation=r).first()
    if contact is None:
        line_api.reply(token, ["この予約のお客様の連絡先が残っていないため、LINE から返事ができません。開発担当にお知らせください。"])
        return
    if not _allowed(r, contact, action):
        line_api.reply(token, [f"この予約は、もう「{r.get_status_display()}」になっているか、すでに返事が済んでいます。"])
        return
    if action == "nomsg":
        ReservationContact.objects.filter(pk=contact.pk).update(customer_request="", customer_waiting_at=None)
        _reply_with_next(user, token, "返事をしないで、終わりにしました。")
        return
    conv = _start(user, Conversation.KIND_RESERVATION, r.pk, action, "await_text")
    line_api.reply(token, _ask_text(conv))


def _reservation_mail(conv: Conversation):
    from sakapansite.models import StoreSettings

    r = _load_reservation(conv.target_id)
    contact = ReservationContact.objects.filter(reservation=r).first() if r else None
    if r is None or contact is None:
        return None, None, None
    store = StoreSettings.get_solo()
    from .customer_reply import reply_url

    url = reply_url(contact)
    d = conv.decision
    if d == "hold":
        built = mail.question_mail(r, contact.name, contact.note, store, conv.addendum, url)
    elif d == "message":
        built = mail.message_mail(r, contact.name, contact.note, store, conv.addendum, url)
    elif d == "accept":
        built = mail.confirmed_mail(r, contact.name, contact.note, store, conv.addendum, url)
    elif d == "cancel":
        built = mail.cancelled_mail(r, contact.name, contact.note, store, conv.addendum)
    else:
        built = mail.declined_mail(r, contact.name, contact.note, store, conv.addendum)
    return r, contact, built


# ---- 問い合わせ ---------------------------------------------------------------

def _on_inquiry(user: LineUser, iid: str, action: str, token: str) -> None:
    try:
        inquiry = Inquiry.objects.filter(pk=int(iid), status=Inquiry.STATUS_OPEN).first()
    except (TypeError, ValueError):
        inquiry = None
    if inquiry is None or action not in ("reply", "dismiss"):
        line_api.reply(token, ["このお問い合わせは、もう済んでいるか、30日たって削除されています。"])
        return
    if action == "dismiss":
        at = timezone.localtime(inquiry.created_at)
        _tell_answered(
            user, f"{at.month}/{at.day} {at:%H:%M} のお問い合わせを、返事なしで終わりにしました",
            ["※ お名前・内容は載せていません"], test=inquiry.is_test, event="contact",
        )
        # 開発者が対応を確かめられるよう、受信から30日までは残す（tasks.purge が消す）
        Inquiry.objects.filter(pk=inquiry.pk).update(
            status=Inquiry.STATUS_DISMISSED, handled_at=timezone.now(), handled_by=user, reply=""
        )
        Conversation.objects.filter(user=user, kind=Conversation.KIND_INQUIRY, target_id=inquiry.pk).delete()
        _reply_with_next(user, token, "返事をしないで、終わりにしました。")
        return
    conv = _start(user, Conversation.KIND_INQUIRY, inquiry.pk, "reply", "await_text")
    line_api.reply(token, _ask_text(conv))


def _inquiry_mail(conv: Conversation):
    from sakapansite.models import StoreSettings

    inquiry = Inquiry.objects.filter(pk=conv.target_id).first()
    if inquiry is None:
        return None, None
    return inquiry, mail.inquiry_reply_mail(inquiry.name, inquiry.message, conv.addendum, StoreSettings.get_solo())


# ---- 各段階 -----------------------------------------------------------------

def _on_step(user: LineUser, conv: Conversation, action: str, token: str) -> None:
    if action == "none" and conv.step == "await_text":
        conv.addendum = ""
        _set_step(conv, "preview")
        _preview(conv, token)
    elif action == "send" and conv.step == "preview":
        _send(user, conv, token)
    elif action == "retry" and conv.step == "preview":
        conv.addendum = ""
        _set_step(conv, "await_text")
        line_api.reply(token, ["わかりました。もう一度お聞きします。"] + _ask_text(conv))
    else:
        line_api.reply(token, [EXPIRED])


def _preview(conv: Conversation, token: str) -> None:
    if conv.kind == Conversation.KIND_RESERVATION:
        _, contact, built = _reservation_mail(conv)
        to_name = contact.name if contact else ""
    else:
        inquiry, built = _inquiry_mail(conv)
        to_name = inquiry.name if inquiry else ""
    if built is None:
        conv.delete()
        line_api.reply(token, ["この予約・お問い合わせは見つかりませんでした（削除済みの可能性があります）。"])
        return
    subject, body = built
    shown = f"{to_name} 様に、次のメールを送ります。\n――――――――\n件名：{subject}\n\n{body}"
    if len(shown) > 4900:
        shown = shown[:4900] + "\n…（長いため途中まで表示）"
    line_api.reply(
        token,
        [
            shown,
            confirm(
                "このメールを送ってよいですか？",
                ("はい", _c(conv, "send")),
                ("いいえ", _c(conv, "retry")),
                "このメールを送ってよいですか？",
            ),
        ],
    )


def _dev_alert(subject: str, body: str) -> None:
    from .notify import _dev_alert as alert

    alert(subject, body)


ANSWER_LABELS = {
    "accept": "受けました（確定）",
    "decline": "お断りしました",
    "hold": "保留にして、お客様に質問しました",
    "message": "お客様に返事をしました",
    "cancel": "キャンセルを受けました",
}


def _tell_answered(user: LineUser, subject: str, lines: list[str], *, test: bool, event: str, verb: str = "返信") -> None:
    """店主が返信したことを、開発者の Discord に控えとして知らせる（お名前・内容は載せない）。"""
    from sakapansite.models import StoreSettings
    from sakapansite.notifications import send_discord

    who = "テスト・" if test else ""
    who += user.get_role_display()
    try:
        send_discord(f"【{StoreSettings.get_solo().store_name}】{subject}（{who}が{verb}）", "\n".join(lines), event=event)
    except Exception as exc:
        logger.error("Discord answered notice failed: %s", type(exc).__name__)


def _when(r) -> str:
    return f"{r.date.month}/{r.date.day} {r.time_slot:%H:%M}〜"


def _send(user: LineUser, conv: Conversation, token: str) -> None:
    from .notify import is_test_name

    kind, decision, target, added = conv.kind, conv.decision, conv.target_id, bool(conv.addendum)
    # 送ったあとは連絡先・お問い合わせが消えることがあるので、先に控えに使う情報を取っておく
    if kind == Conversation.KIND_INQUIRY:
        q = Inquiry.objects.filter(pk=target).first()
        at = timezone.localtime(q.created_at) if q else None
        received = f"{at.month}/{at.day} {at:%H:%M}" if at else ""
        test = bool(q and q.is_test)
        done = _send_inquiry(conv, token)
    else:
        from calendarapp.models import Reservation

        c = ReservationContact.objects.filter(reservation_id=target).first()
        test = bool(c and is_test_name(c.name))
        done = _send_reservation(conv, token)
    if not done:
        return
    note = "店からのひとこと: " + ("あり" if added else "なし")
    if kind == Conversation.KIND_INQUIRY:
        _tell_answered(user, f"{received} のお問い合わせに返信しました", [note, "※ お名前・内容は載せていません"], test=test, event="contact")
    else:
        r = Reservation.objects.filter(pk=target).first()
        if r is not None:
            what = f"{r.guests}名の予約" if r.reservation_type == "seat" else "持ち帰りの予約"
            _tell_answered(
                user,
                f"{_when(r)} {what}に返信しました：{ANSWER_LABELS.get(decision, decision)}",
                [f"予約番号: {r.booking_code}", note, "※ お名前・内容は載せていません"],
                test=test,
                event="reservation",
            )
    _reply_with_next(user, token, done)


def _send_reservation(conv: Conversation, token: str) -> str | None:
    """送れたら店主に見せる結果の文を返す。だめなら返事をして None。"""
    from calendarapp.google_calendar import safe_sync_reservation
    from calendarapp.models import Reservation

    decision = conv.decision
    mail_ready = mail.mail_enabled()
    with transaction.atomic():
        r = Reservation.objects.select_for_update().filter(pk=conv.target_id).first()
        current = ReservationContact.objects.filter(reservation=r).first() if r else None
        if r is None or not _allowed(r, current, decision):
            conv.delete()
            state = f"もう「{r.get_status_display()}」になっているか、すでに返事が済んでいます" if r else "見つかりませんでした"
            line_api.reply(token, [f"この予約は{state}。メールは送っていません。"])
            return None
        _, contact, built = _reservation_mail(conv)
        if built is None:
            conv.delete()
            line_api.reply(token, ["この予約のお客様の連絡先が残っていないため、送れませんでした。"])
            return None
        if decision in ("hold", "message") and not mail_ready:
            line_api.reply(token, ["メールの準備がまだのため、送れませんでした。開発担当にお知らせください。"])
            return None
        if mail_ready and not mail.send(contact.email, *built):
            line_api.reply(token, ["メールを送れませんでした。少し時間をおいて、もう一度「はい」を押してください。"])
            _dev_alert("お客様へのメール送信に失敗しました（要確認）", f"予約番号: {r.booking_code}\n店主には再送をお願いしています。")
            return None
        answered = {"customer_request": "", "customer_waiting_at": None}
        if decision == "hold":
            # お客様の返事待ち。店主は対応済みなので、放置の警告は出さない
            ReservationContact.objects.filter(pk=contact.pk).update(
                held_at=timezone.now(), question=conv.addendum, stale_alerted_at=timezone.now(), **answered
            )
            conv.delete()
            state = "確認待ち" if r.status == "received" else "確定"
            return f"お客様に聞きました。お客様から返事が来たら、ここにお知らせします。\n（それまで予約は「{state}」のままです）"
        if decision == "message":
            ReservationContact.objects.filter(pk=contact.pk).update(question=conv.addendum, **answered)
            conv.delete()
            return "お客様に返事のメールを送りました。"
        r.status = {"accept": "confirmed", "decline": "rejected", "cancel": "cancelled"}[decision]
        r.save(update_fields=["status"])
        ReservationContact.objects.filter(pk=contact.pk).update(held_at=None, question=conv.addendum, **answered)
        conv.delete()
    safe_sync_reservation(r)
    # お断り・キャンセルの連絡先は、店主の操作ミスを開発者が直せるよう、その日の夜（0:10 の削除）まで残す
    result = {"accept": "予約を受けました（確定）。", "decline": "予約をお断りしました。", "cancel": "予約をキャンセルしました。"}[decision]
    if not mail_ready:
        _dev_alert("メール未設定のため、お客様への連絡が必要です（要対応）", f"予約番号: {r.booking_code}\n結果: {result}")
        return f"{result}\n※メールの準備がまだのため、お客様へのご連絡は開発担当が行います。"
    return f"お客様にメールを送りました。{result}"


def _send_inquiry(conv: Conversation, token: str) -> str | None:
    with transaction.atomic():
        inquiry = Inquiry.objects.select_for_update().filter(pk=conv.target_id, status=Inquiry.STATUS_OPEN).first()
        if inquiry is None:
            conv.delete()
            line_api.reply(token, ["このお問い合わせは、もう済んでいるか削除されています。メールは送っていません。"])
            return None
        _, built = _inquiry_mail(conv)
        if not mail.mail_enabled():
            line_api.reply(token, ["メールの準備がまだのため、送れませんでした。開発担当にお知らせください。"])
            return None
        if not mail.send(inquiry.email, *built):
            line_api.reply(token, ["メールを送れませんでした。少し時間をおいて、もう一度「はい」を押してください。"])
            _dev_alert("お問い合わせへの返事メールの送信に失敗しました（要確認）", "店主には再送をお願いしています。")
            return None
        Inquiry.objects.filter(pk=inquiry.pk).update(
            status=Inquiry.STATUS_REPLIED, handled_at=timezone.now(), handled_by=conv.user, reply=conv.addendum
        )
        conv.delete()
    return "お客様に返事のメールを送りました。"


# ---- 次に待っているもの ---------------------------------------------------------

def next_item(user: LineUser) -> list[dict] | None:
    """店主が答えていない予約・お問い合わせのうち、いちばん古いもの（お客様の返事待ちは除く）。"""
    from .notify import is_test_name

    show_tests = user.role == LineUser.ROLE_DEVELOPER
    waiting = (
        ReservationContact.objects.filter(customer_waiting_at__isnull=False, reservation__status__in=("received", "confirmed"))
        .select_related("reservation")
        .order_by("customer_waiting_at")
    )
    for c in waiting:
        if show_tests or not is_test_name(c.name):
            return customer_messages(c, "続けて、まだお返事していないお客様からの連絡です。")
    contacts = (
        ReservationContact.objects.filter(reservation__status="received", held_at__isnull=True)
        .select_related("reservation")
        .order_by("created_at")
    )
    for c in contacts:
        if show_tests or not is_test_name(c.name):
            return reservation_messages(c.reservation, c, "続けて、まだお返事していない予約です。")
    inquiries = Inquiry.objects.filter(status=Inquiry.STATUS_OPEN).order_by("created_at")
    if not show_tests:
        inquiries = inquiries.filter(is_test=False)
    q = inquiries.first()
    if q:
        return inquiry_messages(q, "続けて、まだお返事していないお問い合わせです。")
    return None


def _reply_with_next(user: LineUser, token: str, done: str) -> None:
    nxt = next_item(user)
    if nxt:
        line_api.reply(token, [done] + nxt)
    else:
        line_api.reply(token, [done + "\n\nいま、お返事が必要なものは他にありません。"])
