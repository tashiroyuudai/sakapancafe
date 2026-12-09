"""管理専用LINE での「予約を受ける／お断りする」「お問い合わせに返信する」の流れ。

予約:  [受ける|お断りする] → 返信に追記しますか？[追記なしで確認へ|追記を入力する|やめる]
       → （追記の文章）→ メールの全文を表示 [送信する|追記を書き直す|やめる] → 送信
問い合わせ: [返信する|対応不要にする] → 返信の文章 → メールの全文を表示 [送信する|書き直す|やめる] → 送信

- 途中経過は 1人1件・24時間で無効（古いボタンを押しても何も起きない）
- ボタンには使い捨ての番号（nonce）を付け、最新の画面のボタンだけを受け付ける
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
EXPIRED = "この操作は期限が切れています。お知らせのメッセージのボタンから、もう一度操作してください。"
CANCELLED = "やめました。お客様には何も送っていません。\nお知らせのメッセージのボタンから、いつでもやり直せます。"
CANCEL_WORDS = {"やめる", "ヤメル", "キャンセル", "中止"}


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
    if has_note:
        # 備考がある予約は、受ける・断るを決める前にお客様へ確認することもできる
        return buttons(
            "この予約を受けますか？\n備考があります。先にお客様へ確認することもできます。",
            [
                ("受ける", f"rv={reservation_id}&a=accept"),
                ("お断りする", f"rv={reservation_id}&a=decline"),
                ("備考について確認する", f"rv={reservation_id}&a=ask"),
            ],
            "この予約を受けますか？（スマートフォンの LINE で操作してください）",
        )
    return confirm(
        "この予約を受けますか？",
        ("受ける", f"rv={reservation_id}&a=accept"),
        ("お断りする", f"rv={reservation_id}&a=decline"),
        "この予約を受けますか？（スマートフォンの LINE で操作してください）",
    )


def inquiry_buttons(inquiry_id: int) -> dict:
    return confirm(
        "このお問い合わせに返信しますか？",
        ("返信する", f"iq={inquiry_id}&a=reply"),
        ("対応不要にする", f"iq={inquiry_id}&a=dismiss"),
        "このお問い合わせに返信しますか？（スマートフォンの LINE で操作してください）",
    )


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
    conv.nonce = secrets.token_hex(4)  # 前の画面のボタンは使えなくする
    conv.save(update_fields=["step", "nonce", "addendum"])


def _c(conv: Conversation, action: str) -> str:
    return f"c={action}&n={conv.nonce}"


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
    """追記・返信の文章を待っているときの文字入力なら処理して True。"""
    conv = _active(user)
    if conv is None or conv.step != "await_text":
        return False
    t = unicodedata.normalize("NFKC", text).strip()
    if t in CANCEL_WORDS:
        conv.delete()
        line_api.reply(token, [CANCELLED])
        return True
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


def _on_reservation(user: LineUser, rid: str, action: str, token: str) -> None:
    r = _load_reservation(rid)
    if r is None or action not in ("accept", "decline", "ask"):
        line_api.reply(token, ["この予約は見つかりませんでした（取り消し・削除済みの可能性があります）。"])
        return
    if r.status != "received":
        line_api.reply(token, [f"この予約（{r.booking_code}）は、すでに「{r.get_status_display()}」になっています。"])
        return
    if not ReservationContact.objects.filter(reservation=r).exists():
        line_api.reply(token, ["この予約のお客様の連絡先が残っていないため、LINE から返信できません。開発担当にお知らせください。"])
        return
    if action == "ask":
        _start(user, Conversation.KIND_RESERVATION, r.pk, "ask", "await_text")
        line_api.reply(
            token,
            [
                "お客様に確認したいことを、文章で送ってください。\n"
                "例：当店ではアレルギー対応ができかねます。ご予約をキャンセルいたしましょうか？\n\n"
                "（あいさつ・予約内容・返事のしかたの案内は自動で付きます。予約は「確認待ち」のまま残ります。"
                "やめるときは「やめる」と送ってください）"
            ],
        )
        return
    conv = _start(user, Conversation.KIND_RESERVATION, r.pk, action, "ask")
    label = "受ける" if action == "accept" else "お断りする"
    line_api.reply(
        token,
        [
            buttons(
                f"「{label}」で進めます。\nお客様へのメールに、ひとこと追記しますか？",
                [
                    ("追記なしで確認へ", _c(conv, "preview")),
                    ("追記を入力する", _c(conv, "write")),
                    ("やめる", _c(conv, "cancel")),
                ],
                "お客様へのメールに追記しますか？",
            )
        ],
    )


def _reservation_mail(conv: Conversation):
    from sakapansite.models import StoreSettings

    r = _load_reservation(conv.target_id)
    contact = ReservationContact.objects.filter(reservation=r).first() if r else None
    if r is None or contact is None:
        return None, None, None
    store = StoreSettings.get_solo()
    make = {"accept": mail.confirmed_mail, "decline": mail.declined_mail, "ask": mail.question_mail}[conv.decision]
    subject, body = make(r, contact.name, contact.note, store, conv.addendum)
    return r, contact, (subject, body)


# ---- 問い合わせ ---------------------------------------------------------------

def _on_inquiry(user: LineUser, iid: str, action: str, token: str) -> None:
    try:
        inquiry = Inquiry.objects.filter(pk=int(iid)).first()
    except (TypeError, ValueError):
        inquiry = None
    if inquiry is None or action not in ("reply", "dismiss"):
        line_api.reply(token, ["このお問い合わせは、すでに対応済みか、保存期間（30日）を過ぎて削除されています。"])
        return
    if action == "reply":
        conv = _start(user, Conversation.KIND_INQUIRY, inquiry.pk, "reply", "await_text")
        line_api.reply(token, [f"{inquiry.name} 様への返信の文章を送ってください。\n（あいさつと署名は自動で付きます。やめるときは「やめる」と送ってください）"])
        return
    conv = _start(user, Conversation.KIND_INQUIRY, inquiry.pk, "dismiss", "confirm")
    line_api.reply(
        token,
        [confirm("返信せずに「対応済み」にしますか？（お問い合わせの内容は削除されます）", ("はい", _c(conv, "dismiss")), ("いいえ", _c(conv, "cancel")), "対応不要にしますか？")],
    )


def _inquiry_mail(conv: Conversation):
    from sakapansite.models import StoreSettings

    inquiry = Inquiry.objects.filter(pk=conv.target_id).first()
    if inquiry is None:
        return None, None
    return inquiry, mail.inquiry_reply_mail(inquiry.name, inquiry.message, conv.addendum, StoreSettings.get_solo())


# ---- 各段階 -----------------------------------------------------------------

def _on_step(user: LineUser, conv: Conversation, action: str, token: str) -> None:
    if action == "cancel":
        conv.delete()
        line_api.reply(token, [CANCELLED])
    elif action == "write":
        conv.addendum = ""
        _set_step(conv, "await_text")
        what = "返信" if conv.kind == Conversation.KIND_INQUIRY else ("確認" if conv.decision == "ask" else "追記")
        line_api.reply(token, [f"{what}の文章を送ってください。\n（やめるときは「やめる」と送ってください）"])
    elif action == "preview" and conv.step in ("ask", "preview"):
        _set_step(conv, "preview")
        _preview(conv, token)
    elif action == "send" and conv.step == "preview":
        _send(user, conv, token)
    elif action == "dismiss" and conv.step == "confirm":
        Inquiry.objects.filter(pk=conv.target_id).delete()
        conv.delete()
        line_api.reply(token, ["対応済みにしました。お問い合わせの内容は削除しました。"])
    else:
        line_api.reply(token, [EXPIRED])


def _preview(conv: Conversation, token: str) -> None:
    if conv.kind == Conversation.KIND_RESERVATION:
        r, contact, built = _reservation_mail(conv)
        if built is None:
            conv.delete()
            line_api.reply(token, ["この予約は見つかりませんでした（取り消し・削除済みの可能性があります）。"])
            return
        to_name = contact.name
        rewrite = "書き直す" if conv.decision == "ask" else ("追記を書き直す" if conv.addendum else "追記を入力する")
    else:
        inquiry, built = _inquiry_mail(conv)
        if built is None:
            conv.delete()
            line_api.reply(token, ["このお問い合わせは、すでに対応済みか削除されています。"])
            return
        to_name = inquiry.name
        rewrite = "書き直す"
    subject, body = built
    shown = f"▼ {to_name} 様に、次のメールを送ります。\n\n件名：{subject}\n\n{body}"
    if len(shown) > 4900:
        shown = shown[:4900] + "\n…（長いため途中まで表示）"
    line_api.reply(
        token,
        [
            shown,
            buttons(
                "この内容でお客様にメールを送りますか？",
                [("送信する", _c(conv, "send")), (rewrite, _c(conv, "write")), ("やめる", _c(conv, "cancel"))],
                "この内容で送りますか？",
            ),
        ],
    )


def _dev_alert(subject: str, body: str) -> None:
    from .notify import _dev_alert as alert

    alert(subject, body)


def _send(user: LineUser, conv: Conversation, token: str) -> None:
    if conv.kind == Conversation.KIND_INQUIRY:
        _send_inquiry(conv, token)
    else:
        _send_reservation(conv, token)


def _send_reservation(conv: Conversation, token: str) -> None:
    from calendarapp.google_calendar import safe_sync_reservation
    from calendarapp.models import Reservation

    if conv.decision == "ask":
        _send_question(conv, token)
        return
    accept = conv.decision == "accept"
    mail_ready = mail.mail_enabled()
    with transaction.atomic():
        r = Reservation.objects.select_for_update().filter(pk=conv.target_id).first()
        if r is None or r.status != "received":
            conv.delete()
            state = f"すでに「{r.get_status_display()}」になっています" if r else "見つかりませんでした"
            line_api.reply(token, [f"この予約は{state}。メールは送っていません。"])
            return
        _, contact, built = _reservation_mail(conv)
        if built is None:
            conv.delete()
            line_api.reply(token, ["この予約のお客様の連絡先が残っていないため、送れませんでした。"])
            return
        if mail_ready and not mail.send(contact.email, *built):
            line_api.reply(token, ["メールを送れませんでした。少し時間をおいて、もう一度「送信する」を押してください。"])
            _dev_alert("お客様へのメール送信に失敗しました（要確認）", f"予約番号: {r.booking_code}\n店主には再送をお願いしています。")
            return
        r.status = "confirmed" if accept else "rejected"
        r.save(update_fields=["status"])
        conv.delete()
    safe_sync_reservation(r)
    if not accept and mail_ready:  # お断りの連絡が済んだら、連絡先はすぐ消す
        ReservationContact.objects.filter(reservation=r).delete()
    result = "予約を「確定」にしました。" if accept else "予約を「お断り」にしました。"
    if mail_ready:
        line_api.reply(token, [f"お客様にメールを送りました。{result}"])
    else:
        line_api.reply(token, [f"{result}\n※メール送信の準備がまだのため、お客様へのご連絡は開発担当が行います。"])
        _dev_alert("メール未設定のため、お客様への連絡が必要です（要対応）", f"予約番号: {r.booking_code}\n結果: {'確定' if accept else 'お断り'}")


def _send_question(conv: Conversation, token: str) -> None:
    """備考について確認するメール。予約は確認待ちのまま。"""
    from calendarapp.models import Reservation

    with transaction.atomic():
        r = Reservation.objects.select_for_update().filter(pk=conv.target_id).first()
        if r is None or r.status != "received":
            conv.delete()
            state = f"すでに「{r.get_status_display()}」になっています" if r else "見つかりませんでした"
            line_api.reply(token, [f"この予約は{state}。メールは送っていません。"])
            return
        _, contact, built = _reservation_mail(conv)
        if built is None:
            conv.delete()
            line_api.reply(token, ["この予約のお客様の連絡先が残っていないため、送れませんでした。"])
            return
        if not mail.mail_enabled():
            line_api.reply(token, ["メール送信の準備がまだのため、送れませんでした。開発担当にお知らせください。"])
            return
        if not mail.send(contact.email, *built):
            line_api.reply(token, ["メールを送れませんでした。少し時間をおいて、もう一度「送信する」を押してください。"])
            _dev_alert("お客様へのメール送信に失敗しました（要確認）", f"予約番号: {r.booking_code}\n店主には再送をお願いしています。")
            return
        # 店主は対応済み（お客様の返事待ち）なので、放置の警告は出さない
        ReservationContact.objects.filter(pk=contact.pk).update(stale_alerted_at=timezone.now())
        conv.delete()
    line_api.reply(
        token,
        [
            "お客様に確認のメールを送りました。予約は「確認待ち」のままです。\n"
            "お客様からお問い合わせフォームで返事が届いたら、最初の予約のお知らせのボタンで「受ける」か「お断りする」を選んでください。"
        ],
    )


def _send_inquiry(conv: Conversation, token: str) -> None:
    with transaction.atomic():
        inquiry = Inquiry.objects.select_for_update().filter(pk=conv.target_id).first()
        if inquiry is None:
            conv.delete()
            line_api.reply(token, ["このお問い合わせは、すでに対応済みか削除されています。メールは送っていません。"])
            return
        _, built = _inquiry_mail(conv)
        if not mail.mail_enabled():
            line_api.reply(token, ["メール送信の準備がまだのため、送れませんでした。開発担当にお知らせください。"])
            return
        if not mail.send(inquiry.email, *built):
            line_api.reply(token, ["メールを送れませんでした。少し時間をおいて、もう一度「送信する」を押してください。"])
            _dev_alert("お問い合わせへの返信メールの送信に失敗しました（要確認）", "店主には再送をお願いしています。")
            return
        inquiry.delete()
        conv.delete()
    line_api.reply(token, ["お客様に返信のメールを送りました。お問い合わせの内容は削除しました。"])
