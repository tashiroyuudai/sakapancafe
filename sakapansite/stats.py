"""閲覧の傾向の計測（自作・軽量）。

画面の track.js が「何が起きたか」の短い名前（例: v:top-reservation）をまとめて送り、
ここでは日ごとの合計の数（PageStat）だけを足していく。IP・Cookie・入力内容は保存しない。

できごとの名前（頭の文字）:
  pv: ページ表示（端末別）   vi: 訪問＝タブで最初の1ページ（端末別）   pg: どのページか
  rf: どこから来たか        v:  セクションが画面に入った             d:  どこまでスクロールしたか
  c:  押された所（ページ-場所:名前）   f: 予約・お問い合わせの流れ     e: フォームのエラー
"""
from __future__ import annotations

import json
import logging
import re
from collections import Counter
from datetime import date, timedelta

from django.db import IntegrityError, transaction
from django.db.models import F, Sum
from django.http import HttpResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from .models import PageStat

logger = logging.getLogger(__name__)

KEY_RE = re.compile(r"^(pv|vi|pg|rf|v|d|c|f|e):[a-z0-9_:-]{1,60}$")
BOT_RE = re.compile(r"bot|crawl|spider|slurp|headless|lighthouse|preview|fetch|curl|python|wget", re.I)
MAX_BODY = 6000
MAX_EVENTS = 60
MAX_KEYS_PER_DAY = 600  # 想定外の名前が大量に送られても表が膨らまないように
KEEP_DAYS = 400

DEVICES = [("mobile", "スマホ"), ("tablet", "タブレット"), ("pc", "パソコン")]
SOURCES = {
    "direct": "直接（ブックマーク・アプリ内など）", "google": "Google 検索", "maps": "Google マップ", "yahoo": "Yahoo! 検索",
    "bing": "Bing 検索", "instagram": "Instagram", "facebook": "Facebook", "x": "X（旧Twitter）", "tabelog": "食べログ",
    "line": "LINE", "note": "note", "self": "サイト内", "other": "その他のサイト",
}
PAGES = {"top": "トップページ", "menu": "メニュー一覧", "detail": "メニューの詳細", "privacy": "プライバシーポリシー", "post": "お知らせ", "calendar": "営業日カレンダー", "other": "その他"}
SECTIONS = [
    ("top", "最初の画面"), ("story", "お店について"), ("menu", "メニュー"), ("reservation", "予約"),
    ("access", "アクセス・営業時間"), ("reviews", "口コミ・SNS"), ("contact", "お問い合わせ"),
]
WHERE = dict(SECTIONS) | {"header": "上のメニュー", "footer": "いちばん下", "bar": "画面下の固定ボタン", "body": "その他"}
CLICKS = {
    "tel": "電話をかける", "mail": "メール", "instagram": "Instagram", "x": "X", "facebook": "Facebook", "note": "note",
    "tabelog": "食べログ", "tabelog-reviews": "食べログ口コミ", "map": "Google マップ", "external": "外部サイト",
    "home": "トップへ", "menu-page": "メニュー一覧へ", "menu-detail": "メニューの詳細", "privacy": "プライバシーポリシー",
    "post": "お知らせ", "page": "サイト内の他のページ", "line-add": "LINE 友だち追加", "tab-seat": "予約：お席に切り替え", "tab-pickup": "予約：持ち帰りに切り替え",
    "menu-filter": "メニューの絞り込み", "add-pickup": "受取予約に追加", "nav-open": "メニューを開く（スマホ）",
    "cal-month": "予約：月の切り替え", "button": "ボタン", "link": "リンク",
}
RES_FUNNEL = [
    ("v:top-reservation", "予約欄を見た"), ("f:res-date", "日付を押した"), ("f:res-time", "時間を選んだ"),
    ("f:res-input", "お名前などを入れ始めた"), ("f:res-submit", "送信を押した"), ("f:res-done", "受付完了"),
]
CONTACT_FUNNEL = [
    ("v:top-contact", "お問い合わせ欄を見た"), ("f:c-input", "入力を始めた"), ("f:c-submit", "送信を押した"), ("f:c-done", "送信完了"),
]
FIELDS = {
    "date": "日付", "time_slot": "時間", "guests": "人数", "seating_preference": "席の希望", "name": "お名前", "email": "メール",
    "phone": "電話番号", "note": "備考", "items": "商品", "message": "内容", "form": "その他（通信・確認など）",
    "reservation_type": "予約の種類", "network": "通信エラー", "captcha": "ロボット確認",
}


# ---- 受け取り ----------------------------------------------------------------

@csrf_exempt  # 書き込むのは「数」だけで、ログインも Cookie も使わない
@require_POST
def collect(request):
    from .security import check_rate_limit

    ok = HttpResponse(status=204)
    if len(request.body) > MAX_BODY or BOT_RE.search(request.META.get("HTTP_USER_AGENT", "")):
        return ok
    origin = request.META.get("HTTP_ORIGIN", "")
    if origin and origin.split("://", 1)[-1] != request.get_host():
        return ok
    if not check_rate_limit(request, "stats", limit=120, window_seconds=600):
        return ok
    try:
        events = json.loads(request.body.decode("utf-8")).get("e", [])
    except (ValueError, UnicodeDecodeError, AttributeError):
        return ok
    if not isinstance(events, list):
        return ok
    keys = Counter(k for k in events[:MAX_EVENTS] if isinstance(k, str) and KEY_RE.match(k))
    if keys:
        try:
            add_counts(timezone.localdate(), keys)
        except Exception as exc:  # 計測の失敗でサイトを止めない
            logger.error("stats collect failed: %s", type(exc).__name__)
    return ok


def add_counts(d: date, keys: Counter) -> None:
    for key, n in keys.items():
        if PageStat.objects.filter(date=d, key=key).update(count=F("count") + n):
            continue
        if PageStat.objects.filter(date=d).count() >= MAX_KEYS_PER_DAY:
            continue
        try:
            with transaction.atomic():
                PageStat.objects.create(date=d, key=key, count=n)
        except IntegrityError:  # 同時に作られた
            PageStat.objects.filter(date=d, key=key).update(count=F("count") + n)


def purge_old(today: date | None = None) -> int:
    today = today or timezone.localdate()
    return PageStat.objects.filter(date__lt=today - timedelta(days=KEEP_DAYS)).delete()[0]


# ---- 集計 --------------------------------------------------------------------

def _totals(first: date, last: date) -> Counter:
    rows = PageStat.objects.filter(date__gte=first, date__lte=last).values("key").annotate(n=Sum("count"))
    return Counter({r["key"]: r["n"] for r in rows})


def _pct(n: int, total: int) -> int:
    return round(n * 100 / total) if total else 0


def summarize(first: date, last: date) -> dict:
    t = _totals(first, last)
    visits = sum(t[f"vi:{k}"] for k, _ in DEVICES)
    views = sum(t[f"pv:{k}"] for k, _ in DEVICES)
    top = t["pg:top"]
    days = (last - first).days + 1
    prev = _totals(first - timedelta(days=days), first - timedelta(days=1))
    prev_visits = sum(prev[f"vi:{k}"] for k, _ in DEVICES)

    def rows(pairs, base):
        return [{"label": label, "n": t[key], "pct": _pct(t[key], base)} for key, label in pairs]

    def funnel(steps):
        base = t[steps[0][0]]
        out, before = [], None
        for key, label in steps:
            n = t[key]
            out.append({"label": label, "n": n, "pct": _pct(n, base), "drop": (before - n) if before is not None and before > n else 0})
            before = n
        return out

    def errors(prefix):
        found = [(k.split("-", 1)[1], n) for k, n in t.items() if k.startswith(f"e:{prefix}-")]
        return [{"label": FIELDS.get(f, f), "n": n} for f, n in sorted(found, key=lambda x: -x[1])]

    clicks = []
    for key, n in t.most_common():
        if not key.startswith("c:"):
            continue
        place, _, name = key[2:].partition(":")
        page, _, where = place.partition("-")
        label = CLICKS.get(name, name)
        if name.startswith("to-"):
            label = f"「{dict(SECTIONS).get(name[3:], name[3:])}」へ移動"
        prefix = PAGES.get(page, page) if page != "top" else ""
        clicks.append({"label": label, "where": " ".join(x for x in (prefix, WHERE.get(where, where)) if x), "n": n})

    daily = []
    rows_by_day = PageStat.objects.filter(date__gte=first, date__lte=last, key__startswith="vi:").values("date").annotate(n=Sum("count"))
    per_day = {r["date"]: r["n"] for r in rows_by_day}
    peak = max(per_day.values(), default=0)
    d = first
    while d <= last:
        n = per_day.get(d, 0)
        daily.append({"date": d, "n": n, "pct": _pct(n, peak)})
        d += timedelta(days=1)

    sources = sorted(
        ({"label": label, "n": t[f"rf:{k}"], "pct": _pct(t[f"rf:{k}"], visits)} for k, label in SOURCES.items() if t[f"rf:{k}"]),
        key=lambda x: -x["n"],
    )
    return {
        "first": first, "last": last, "days": days,
        "visits": visits, "views": views, "prev_visits": prev_visits,
        "devices": rows([(f"vi:{k}", label) for k, label in DEVICES], visits),
        "pages": sorted(rows([(f"pg:{k}", label) for k, label in PAGES.items()], views), key=lambda x: -x["n"]),
        "sources": sources,
        "sections": rows([(f"v:top-{k}", label) for k, label in SECTIONS], top),
        "depth": rows([(f"d:top-{p}", f"{p}%まで") for p in (25, 50, 75, 100)], top),
        "top_views": top,
        "res_funnel": funnel(RES_FUNNEL), "res_errors": errors("res"),
        "contact_funnel": funnel(CONTACT_FUNNEL), "contact_errors": errors("c"),
        "clicks": clicks[:40],
        "daily": daily,
    }


def weekly_text(today: date | None = None) -> tuple[str, str]:
    """先週（月〜日）のまとめ（Discord 用）。"""
    today = today or timezone.localdate()
    last = today - timedelta(days=today.weekday() + 1)
    first = last - timedelta(days=6)
    s = summarize(first, last)
    lines = []
    diff = s["visits"] - s["prev_visits"]
    lines.append(f"訪問 {s['visits']}回（前の週より {'+' if diff >= 0 else ''}{diff}）・ページ表示 {s['views']}回")
    if s["visits"]:
        lines.append("端末: " + "、".join(f"{r['label']} {r['pct']}%" for r in s["devices"] if r["n"]))
        if s["sources"]:
            lines.append("来たところ: " + "、".join(f"{r['label']} {r['pct']}%" for r in s["sources"][:4]))
    if s["top_views"]:
        reach = {r["label"]: r["pct"] for r in s["sections"]}
        lines.append(f"トップページで予約欄まで見た: {reach.get('予約', 0)}%・お問い合わせ欄まで: {reach.get('お問い合わせ', 0)}%")
    lines.append("")
    lines.append("予約の流れ: " + " → ".join(f"{r['label']} {r['n']}" for r in s["res_funnel"]))
    if s["res_errors"]:
        lines.append("予約のエラー: " + "、".join(f"{r['label']} {r['n']}" for r in s["res_errors"][:4]))
    lines.append("お問い合わせの流れ: " + " → ".join(f"{r['label']} {r['n']}" for r in s["contact_funnel"]))
    if s["clicks"]:
        lines.append("")
        lines.append("よく押された所: " + "、".join(f"{c['label']}（{c['where']}）{c['n']}" for c in s["clicks"][:5]))
    lines.append("")
    lines.append("くわしくは管理画面の「閲覧の集計」へ。")
    title = f"先週（{first.month}/{first.day}〜{last.month}/{last.day}）のサイトの見られ方"
    return title, "\n".join(lines)


def send_weekly(today: date | None = None) -> None:
    from .models import StoreSettings
    from .notifications import send_discord

    title, body = weekly_text(today)
    send_discord(f"【{StoreSettings.get_solo().store_name}】{title}", body, event="contact")


# ---- 集計ページ（管理画面にログインした人だけ） ---------------------------------------

@never_cache
def dashboard(request):
    today = timezone.localdate()
    try:
        days = int(request.GET.get("days", 7))
    except ValueError:
        days = 7
    days = days if days in (7, 30, 90, 365) else 7
    end = today if request.GET.get("today") == "1" else today - timedelta(days=1)
    s = summarize(end - timedelta(days=days - 1), end)
    return render(request, "stats.html", {"s": s, "days": days, "choices": (7, 30, 90, 365), "with_today": end == today})
