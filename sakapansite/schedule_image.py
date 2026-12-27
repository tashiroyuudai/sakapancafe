"""インスタ用「営業日カレンダー」画像（1080×1350）を作る。

お休みの日は赤丸の「休」、連休は端の日に丸を付けて線でつなぐ。営業時間が変わる日は青い文字で時間を書き込む。
背景写真は「営業日カレンダー画像の背景（月ごと）」→ 店舗設定の背景写真 → 無地 の順で使う。
"""
from __future__ import annotations

import calendar as pycal
import io
from datetime import date, time, timedelta
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

FONT_DIR = Path(__file__).resolve().parent / "fonts"
W, H = 1080, 1350

INK = (68, 68, 68)
INK_SOFT = (96, 96, 96)
SUN = (192, 57, 43)
SAT = (44, 92, 154)
RED = (201, 95, 95)
BRAND = (11, 85, 96)  # サイトのヘッダーの店名と同じ色
GOLD = (201, 162, 74)
HOURS = (37, 99, 186)  # 営業時間の変更（青）
LINE = (214, 214, 214)
WEEK_LABELS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]


@lru_cache(maxsize=None)
def _font(name: str, size: int, weight: int | None = None) -> ImageFont.FreeTypeFont:
    font = ImageFont.truetype(str(FONT_DIR / name), size)
    if weight is not None:
        font.set_variation_by_axes([weight])
    return font


def jost(size, weight=400):
    return _font("Jost[wght].ttf", size, weight)


def script(size):
    return _font("DancingScript[wght].ttf", size, 600)


def serif(size, weight=600):
    return _font("CormorantGaramond[wght].ttf", size, weight)


def maru(size, weight="Medium"):
    return _font(f"ZenMaruGothic-{weight}.ttf", size)


def _text_w(draw, text, font, spacing=0):
    return sum(draw.textlength(ch, font=font) for ch in text) + spacing * max(len(text) - 1, 0)


def _text(draw, xy, text, font, fill, spacing=0, anchor="ls"):
    """文字間を空けて描く。anchor の横方向は l/m/r（m・r は全体幅から逆算）、縦は PIL の指定どおり。"""
    x, y = xy
    width = _text_w(draw, text, font, spacing)
    if anchor[0] == "m":
        x -= width / 2
    elif anchor[0] == "r":
        x -= width
    for ch in text:
        draw.text((x, y), ch, font=font, fill=fill, anchor="l" + anchor[1])
        x += draw.textlength(ch, font=font) + spacing


def _background(photo_path: str | None) -> tuple[Image.Image, bool]:
    if photo_path:
        try:
            photo = ImageOps.exif_transpose(Image.open(photo_path)).convert("RGB")
            bg = ImageOps.fit(photo, (W, H), Image.LANCZOS)
            veil = Image.new("RGB", (W, H), (250, 248, 246))
            return Image.blend(bg, veil, 0.5), True
        except Exception:  # 壊れた画像などは無地にする
            pass
    bg = Image.new("RGB", (W, H), (247, 244, 239))
    glow = Image.new("RGB", (W, H), (226, 243, 243))
    mask = Image.new("L", (W, H), 0)
    ImageDraw.Draw(mask).ellipse((-300, 700, 700, 1700), fill=160)
    mask = mask.filter(ImageFilter.GaussianBlur(160))
    bg.paste(glow, (0, 0), mask)
    return bg, False


def render_schedule_image(
    year: int,
    month: int,
    closed: set[date],
    hours: dict[date, tuple[time, time]],
    *,
    open_time: time,
    close_time: time,
    store_name: str = "さかぱん cafe",
    message: str = "",
    background_path: str | None = None,
) -> bytes:

    bg, has_photo = _background(background_path)
    img = bg.convert("RGBA")
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)

    # 見出し
    _text(d, (80, 158), str(year), jost(46, 400), INK_SOFT, spacing=7)
    d.text((80, 222), pycal.month_name[month], font=script(58), fill=INK_SOFT, anchor="ls")
    d.text((532, 200), str(month), font=jost(178, 300), fill=(110, 110, 110), anchor="ms")
    _text(d, (1008, 114), "営業日カレンダー", maru(25), INK_SOFT, spacing=2, anchor="rs")
    _text(d, (1008, 184), "営業時間", maru(25), INK_SOFT, spacing=2, anchor="rs")
    _text(d, (1008, 220), f"{open_time:%H:%M}~{close_time:%H:%M}", jost(27, 400), INK_SOFT, spacing=2, anchor="rs")

    # カレンダーの台紙
    d.rounded_rectangle((66, 263, 1014, 1205), radius=10, fill=(255, 255, 255, 218))

    weeks = pycal.Calendar(firstweekday=6).monthdatescalendar(year, month)
    left, right = 108, 972
    col_w = (right - left) / 7
    head_top, head_bottom = 302, 356
    area_bottom = 1165
    rows_bottom = 1035 if message else area_bottom
    row_h = (rows_bottom - head_bottom) / len(weeks)

    for i, label in enumerate(WEEK_LABELS):
        color = SUN if i == 0 else SAT if i == 6 else INK
        d.text((left + col_w * (i + 0.5), 338), label, font=jost(25, 400), fill=color, anchor="ms")
    for i in range(1, 7):
        x = left + col_w * i
        d.line((x, head_top, x, area_bottom), fill=LINE, width=1)
    d.line((left, head_bottom, right, head_bottom), fill=LINE, width=1)

    for r, week in enumerate(weeks):
        top = head_bottom + row_h * r
        d.line((left, top + row_h, right, top + row_h), fill=LINE, width=1)
        cy = top + row_h * 0.6
        # 連休は同じ週の中で端の日に丸、間は線でつなぐ
        runs: list[list[int]] = []
        for c, day in enumerate(week):
            if day.month == month and day in closed:
                if runs and runs[-1][-1] == c - 1:
                    runs[-1].append(c)
                else:
                    runs.append([c])
        for run in runs:
            if len(run) > 1:
                x1, x2 = left + col_w * (run[0] + 0.5), left + col_w * (run[-1] + 0.5)
                d.line((x1, cy, x2, cy), fill=RED, width=3)
            for c in {run[0], run[-1]}:
                cx = left + col_w * (c + 0.5)
                d.ellipse((cx - 27, cy - 27, cx + 27, cy + 27), fill=RED)
                d.text((cx, cy + 1), "休", font=maru(27, "Bold"), fill="white", anchor="mm")
        for c, day in enumerate(week):
            if day.month != month:
                continue
            x = left + col_w * c
            color = SUN if c == 0 else SAT if c == 6 else INK
            d.text((x + 9, top + 40), str(day.day), font=jost(30, 400), fill=color, anchor="ls")
            if day in hours and day not in closed:
                o, cl = hours[day]
                cx = x + col_w / 2
                d.text((cx, cy - 6), f"{o:%H:%M}", font=jost(23, 500), fill=HOURS, anchor="ms")
                d.text((cx, cy + 21), f"~{cl:%H:%M}", font=jost(23, 500), fill=HOURS, anchor="ms")

    if message:
        size = 46
        while size > 26 and _text_w(d, message, maru(size, "Black"), 4) > right - left - 40:
            size -= 2
        _text(d, ((left + right) / 2, (rows_bottom + area_bottom) / 2 + size * 0.36), message, maru(size, "Black"), RED, spacing=4, anchor="ms")

    # 店名（サイトのヘッダーと同じ：丸ゴシックの店名＋金色の「YAMANASHI · SINCE 2018」）
    name_font, sub_font = maru(50, "Bold"), serif(21, 600)
    sub = "YAMANASHI · SINCE 2018"
    name_w = _text_w(d, store_name, name_font, 2)
    sub_w = _text_w(d, sub, sub_font, 6)
    if has_photo:  # 写真の上では読みやすいよう、白い帯を敷く
        half = max(name_w, sub_w) / 2 + 44
        d.rounded_rectangle((540 - half, 1220, 540 + half, 1324), radius=50, fill=(255, 255, 255, 215))
    _text(d, (540, 1274), store_name, name_font, BRAND, spacing=2, anchor="ms")
    _text(d, (540, 1305), sub, sub_font, GOLD, spacing=6, anchor="ms")
    img = Image.alpha_composite(img, layer)

    out = io.BytesIO()
    img.convert("RGB").save(out, "PNG", optimize=True)
    return out.getvalue()


def _month_inputs(year: int, month: int, store) -> tuple[set, dict]:
    """画像に描く中身（お休みの日・営業時間が変わる日）。"""
    from calendarapp.models import Calendar, SpecialHours

    first = date(year, month, 1)
    nxt = first + timedelta(days=pycal.monthrange(year, month)[1])
    until = nxt + timedelta(days=31)
    closed = set(Calendar.objects.filter(date__gte=first, date__lt=until).values_list("date", flat=True))
    weekly = store.get_closed_weekday_set()
    if weekly:
        day = first
        while day < until:
            if day.weekday() in weekly:
                closed.add(day)
            day += timedelta(days=1)
    hours = {
        h.date: (h.open_time, h.close_time)
        for h in SpecialHours.objects.filter(date__gte=first, date__lt=nxt)
    }
    return closed, hours


def month_fingerprint(year: int, month: int) -> str:
    """画像の中身が変わったかを見分けるための指紋（背景写真は含めない）。"""
    import hashlib

    from sakapansite.models import StoreSettings

    store = StoreSettings.get_solo()
    closed, hours = _month_inputs(year, month, store)
    # 月末の連休の線のために翌月の頭も見るが、それより先の変更では作り直さない
    edge = date(year, month, pycal.monthrange(year, month)[1]) + timedelta(days=7)
    parts = [
        ",".join(sorted(d.isoformat() for d in closed if d <= edge)),
        ",".join(f"{d.isoformat()}={o:%H:%M}-{c:%H:%M}" for d, (o, c) in sorted(hours.items())),
        f"{store.open_time:%H:%M}-{store.close_time:%H:%M}",
        store.store_name,
    ]
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


def build_month_image(year: int, month: int) -> bytes:
    """DB の休業日・営業時間の変更日から、その月の画像を作る。"""
    from sakapansite.models import StoreSettings

    store = StoreSettings.get_solo()
    closed, hours = _month_inputs(year, month, store)
    from sakapansite.models import CalendarBackground

    monthly = CalendarBackground.objects.filter(year=year, month=month).exclude(image="").first()
    if monthly:
        bg = monthly.image.path
    else:
        bg = store.calendar_background.path if store.calendar_background else None
    return render_schedule_image(
        year,
        month,
        closed,
        hours,
        open_time=store.open_time,
        close_time=store.close_time,
        store_name=store.store_name,
        background_path=bg,
    )


def next_month(today: date) -> tuple[int, int]:
    return (today.year + 1, 1) if today.month == 12 else (today.year, today.month + 1)


def send_month_image(year: int, month: int, changed: bool = False, requested_by=None) -> bool:
    """その月の画像を作って管理者 Discord と店主の LINE に送る。どちらにも送れなければ False。

    changed: 発行済みの月にお休み・営業時間の変更があって、作り直したとき。
    requested_by: 管理画面の「発行する」を押した人（LINE はその人にだけ送る）。戻り値は LINE に届いたか。
    """
    from sakapansite.models import StoreSettings
    from sakapansite.notifications import send_discord_file

    store = StoreSettings.get_solo()
    fingerprint = month_fingerprint(year, month)
    head = (
        f"【{store.store_name}】{year}年{month}月の営業日カレンダーを作り直しました（お休み・営業時間に変更がありました）。"
        "前のものと差し替えて、Instagramにも投稿し直してください。"
        if changed
        else f"【{store.store_name}】{year}年{month}月の営業日カレンダーです。保存してInstagramに投稿してください。"
    )
    if requested_by is not None:
        head = (
            f"【{store.store_name}】{requested_by.get_role_display()}が管理画面から{year}年{month}月の営業日カレンダーを発行しました。"
            "保存してInstagramに投稿してください。"
        )
    message = (
        head + "\n"
        "※ 直したいときは、Googleカレンダー「さかぱん営業日」を直してから、管理画面の"
        "「休業日・臨時休業カレンダー」にある「来月分（今月分）の営業日カレンダー画像をDiscordに送る」を押してください。"
    )
    png = build_month_image(year, month)
    sent = send_discord_file(message, f"calendar-{year}-{month:02d}.png", png)
    # 店主には管理専用LINE で（印刷してお店に貼る用）
    line_text = (
        f"{year}年{month}月の営業日カレンダーを作り直しました（お休み・営業時間が変わったため）。"
        "前に貼ったものと貼り替えてください。"
        if changed
        else f"{year}年{month}月の営業日カレンダーです。印刷してお店に貼ってください。"
    )
    line_sent = False
    try:
        from lineops.notify import push_image

        line_sent = push_image(line_text, png, to=requested_by)
    except Exception as exc:
        import logging

        logging.getLogger(__name__).error("LINE calendar image failed: %s", type(exc).__name__)
    if sent or line_sent:
        _remember_issued(year, month, fingerprint)
    return line_sent if requested_by is not None else sent


# ---- 発行済みの月に変更があったら作り直す（朝・夜の取り込みのあとに呼ぶ） ----------------

def _issued_path() -> Path:
    from django.conf import settings

    return Path(settings.BASE_DIR) / "log" / "schedule_image_issued.json"


def _load_issued() -> dict:
    import json

    try:
        return json.loads(_issued_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _remember_issued(year: int, month: int, fingerprint: str) -> None:
    import json

    data = _load_issued()
    data[f"{year}-{month:02d}"] = fingerprint
    keep = sorted(data)[-6:]  # 古い月の記録は捨てる
    path = _issued_path()
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps({k: data[k] for k in keep}), encoding="utf-8")


def reissue_if_changed(year: int, month: int) -> str:
    """発行済みの月の中身が、発行したときと変わっていたら作り直して送る。

    戻り値: "baseline"（記録がなかったので今の中身を記録しただけ）/ "same" / "sent" / "failed"
    """
    tag = f"{year}-{month:02d}"
    issued = _load_issued().get(tag)
    now = month_fingerprint(year, month)
    if issued is None:
        _remember_issued(year, month, now)
        return "baseline"
    if issued == now:
        return "same"
    if send_month_image(year, month, changed=True) or _load_issued().get(tag) == now:
        return "sent"
    return "failed"
