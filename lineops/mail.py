"""お客様へのメール（文面のひな形と送信）。

- 送信は Resend の SMTP（設定は secrets/mail.env）。未設定なら送らない。
- 文面はすべてテキストメール。件名にお客様の入力は入れない（ヘッダーの悪用を防ぐ）。
- 送信元は送信専用アドレス。返信はお問い合わせフォームへ案内する。
"""
from __future__ import annotations

import logging

from django.conf import settings
from django.core.mail import EmailMessage

logger = logging.getLogger(__name__)

WEEKDAYS_JA = "月火水木金土日"


def mail_enabled() -> bool:
    return bool(getattr(settings, "EMAIL_HOST", "")) or getattr(settings, "TESTING", False)


def _site() -> str:
    return f"https://{getattr(settings, 'SITE_DOMAIN', 'sakapancafe.com')}/"


def _footer(store) -> str:
    lines = ["", "――――――――――――――――", store.store_name]
    if store.address:
        lines.append(store.address)
    if store.phone:
        lines.append(f"電話: {store.phone}")
    lines += [
        _site(),
        "",
        "※このメールは送信専用のアドレスからお送りしています。",
        "　ご返信いただいてもお読みできませんので、ご連絡はホームページの",
        "　お問い合わせフォームからお願いいたします。",
        f"　{_site()}#contact",
    ]
    return "\n".join(lines)


def _date_label(d) -> str:
    return f"{d.year}年{d.month}月{d.day}日（{WEEKDAYS_JA[d.weekday()]}）"


def reservation_details(reservation, note: str = "") -> str:
    lines = [
        f"予約番号: {reservation.booking_code}",
        f"種別: {reservation.get_reservation_type_display()}",
        f"日時: {_date_label(reservation.date)} {reservation.time_slot:%H:%M}",
    ]
    items = list(reservation.items.all())
    if reservation.reservation_type == "seat":
        lines.append(f"人数: {reservation.guests}名（{reservation.get_seating_preference_display()}）")
        if items:
            lines.append("ご注文希望:")
    else:
        lines.append("お受け取りの商品:")
    for i in items:
        lines.append(f"　・{i.item_name_snapshot} × {i.quantity}")
    if note:
        lines.append("備考:")
        lines += [f"　{ln}" for ln in note.split("\n")]
    return "\n".join(lines)


def _addendum_block(addendum: str) -> list[str]:
    if not addendum:
        return []
    return ["【店舗より】", addendum.strip(), ""]


def _contact_block(url: str) -> list[str]:
    """お客様専用の「ご予約についてのご連絡」ページへの案内。"""
    if not url:
        return []
    return [
        "",
        "■ ご予約の変更・キャンセル・お店へのご連絡は、こちらから",
        f"　{url}",
        "　（このご予約専用のページです。ほかの方には共有しないでください）",
    ]


def received_mail(reservation, name: str, note: str, store, url: str = "") -> tuple[str, str]:
    """お申し込み直後に送る「受け付けました（確認中）」。"""
    subject = f"【{store.store_name}】ご予約のお申し込みを受け付けました（確認中）"
    body = [
        f"{name} 様",
        "",
        f"このたびは {store.store_name} にご予約のお申し込みをいただき、ありがとうございます。",
        "以下の内容でお申し込みを受け付けました。",
        "",
        "店舗で内容を確認のうえ、あらためて「ご予約確定」のメールをお送りします。",
        "確定のメールをもって、ご予約の成立となります。今しばらくお待ちください。",
        "",
        "■ お申し込み内容",
        reservation_details(reservation, note),
        *_contact_block(url),
    ]
    return subject, "\n".join(body) + "\n" + _footer(store)


def confirmed_mail(reservation, name: str, note: str, store, addendum: str = "", url: str = "") -> tuple[str, str]:
    subject = f"【{store.store_name}】ご予約が確定しました"
    body = [
        f"{name} 様",
        "",
        f"{store.store_name} です。ご予約ありがとうございます。",
        "以下の内容でご予約を承りました。ご来店を心よりお待ちしております。",
        "",
        *_addendum_block(addendum),
        "■ ご予約内容",
        reservation_details(reservation, note),
        *_contact_block(url),
    ]
    return subject, "\n".join(body) + "\n" + _footer(store)


def declined_mail(reservation, name: str, note: str, store, addendum: str = "") -> tuple[str, str]:
    subject = f"【{store.store_name}】ご予約についてのお知らせ"
    body = [
        f"{name} 様",
        "",
        f"{store.store_name} です。このたびはご予約のお申し込みをいただき、ありがとうございます。",
        "誠に申し訳ございませんが、ご希望の内容ではご予約をお受けすることができませんでした。",
        "",
        *_addendum_block(addendum),
        "またの機会にご利用いただけましたら幸いです。",
        "",
        "■ お申し込み内容",
        reservation_details(reservation, note),
    ]
    return subject, "\n".join(body) + "\n" + _footer(store)


def question_mail(reservation, name: str, note: str, store, question: str = "", url: str = "") -> tuple[str, str]:
    """保留: 受ける・断るを決める前に、お客様に聞く。返事は専用ページから。"""
    subject = f"【{store.store_name}】ご予約内容についての確認"
    body = [
        f"{name} 様",
        "",
        f"{store.store_name} です。ご予約のお申し込みをいただき、ありがとうございます。",
        "お申し込みの内容について、確認させてください。",
        "",
        *_addendum_block(question),
        "お手数ですが、下のページからご返事をお願いいたします。",
        f"　{url}",
        "※ご返事をいただくまで、ご予約は確定しておりません。" if reservation.status == "received" else "",
        "",
        "■ お申し込み内容",
        reservation_details(reservation, note),
    ]
    return subject, "\n".join(body) + "\n" + _footer(store)


def message_mail(reservation, name: str, note: str, store, text: str = "", url: str = "") -> tuple[str, str]:
    """確定済みの予約について、お客様からの連絡に返事をする。"""
    subject = f"【{store.store_name}】ご予約についてのご連絡"
    body = [
        f"{name} 様",
        "",
        f"{store.store_name} です。ご連絡ありがとうございます。",
        "",
        *_addendum_block(text),
        "■ ご予約内容",
        reservation_details(reservation, note),
        *_contact_block(url),
    ]
    return subject, "\n".join(body) + "\n" + _footer(store)


def cancelled_mail(reservation, name: str, note: str, store, addendum: str = "") -> tuple[str, str]:
    subject = f"【{store.store_name}】ご予約のキャンセルを承りました"
    body = [
        f"{name} 様",
        "",
        f"{store.store_name} です。ご連絡ありがとうございます。",
        "以下のご予約のキャンセルを承りました。",
        "",
        *_addendum_block(addendum),
        "またのご利用を心よりお待ちしております。",
        "",
        "■ キャンセルしたご予約",
        reservation_details(reservation, note),
    ]
    return subject, "\n".join(body) + "\n" + _footer(store)


def inquiry_reply_mail(name: str, message: str, reply: str, store) -> tuple[str, str]:
    subject = f"【{store.store_name}】お問い合わせへのご返信"
    quoted = "\n".join(f"> {ln}" for ln in message.split("\n"))
    body = [
        f"{name} 様",
        "",
        f"{store.store_name} です。お問い合わせいただき、ありがとうございます。",
        "",
        reply.strip(),
        "",
        f"今後とも {store.store_name} をよろしくお願いいたします。",
        "",
        "――― いただいたお問い合わせ ―――",
        quoted,
    ]
    return subject, "\n".join(body) + "\n" + _footer(store)


def send(to: str, subject: str, body: str) -> bool:
    """送れたら True。失敗はログ（宛先・本文は書かない）に残して False。"""
    if not mail_enabled() or not to:
        return False
    try:
        EmailMessage(subject, body, settings.DEFAULT_FROM_EMAIL, [to]).send(fail_silently=False)
        return True
    except Exception as exc:
        logger.error("mail send failed: %s", type(exc).__name__)
        return False
