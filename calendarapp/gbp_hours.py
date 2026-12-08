"""Google マップ（Google ビジネスプロフィール）の「特別営業時間」を、サイトの休業日・営業時間変更に合わせる。

サイトの休業日（Calendar）と営業時間の変更（SpecialHours）は、Googleカレンダー「さかぱん営業日」から
朝・夜に取り込まれている。その直後にこれを呼び、今日から HORIZON_DAYS 日先までの特別営業時間を書き換える。

- 期間内の「休み」と「時間変更」はサイトの内容に合わせる（カレンダーから消えた休みは Google からも消す）
- 祝日に「通常どおり営業」と入れてある日（通常の営業時間と同じ時間の特別営業時間）は消さずに残す
- 期間より前・後の登録には手を付けない
- 変更があったときだけ書き込み、Discord に何を変えたかを送る

認証: secrets/gbp_token.json（scripts/gbp_authorize.py で1回だけ作るリフレッシュトークン）
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date, time, timedelta
from pathlib import Path

import requests
from django.conf import settings
from django.utils import timezone

from .models import Calendar, SpecialHours

logger = logging.getLogger(__name__)

API = "https://mybusinessbusinessinformation.googleapis.com/v1"
SCOPES = ["https://www.googleapis.com/auth/business.manage"]
HORIZON_DAYS = 400  # store_calendar の取り込み範囲と同じ
WEEKDAYS_JA = "月火水木金土日"


def _token_file() -> Path:
    return Path(getattr(settings, "GBP_TOKEN_FILE", "") or "")


def is_enabled() -> bool:
    return bool(getattr(settings, "GBP_LOCATION", "")) and _token_file().is_file()


def _headers() -> dict:
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    creds = Credentials.from_authorized_user_file(str(_token_file()), SCOPES)
    creds.refresh(Request())
    return {"Authorization": f"Bearer {creds.token}"}


# ---- 形式の変換 -------------------------------------------------------------

def _d(obj: dict) -> date:
    return date(obj["year"], obj["month"], obj["day"])


def _t(obj: dict | None) -> time | None:
    if obj is None:
        return None
    hours = obj.get("hours", 0)
    if hours == 24:
        return time(23, 59)
    return time(hours, obj.get("minutes", 0))


def _date_obj(d: date) -> dict:
    return {"year": d.year, "month": d.month, "day": d.day}


def _time_obj(t: time) -> dict:
    return {"hours": t.hour, "minutes": t.minute}


# 1日分の特別営業時間を (日付, 休みか, 開店, 閉店) で表す
Entry = tuple[date, bool, time | None, time | None]


def expand(periods: list[dict]) -> list[Entry]:
    """Google の特別営業時間を1日ずつに分ける（複数日にまたがる登録にも対応）。"""
    out: list[Entry] = []
    for p in periods:
        start = _d(p["startDate"])
        end = _d(p.get("endDate") or p["startDate"])
        closed = bool(p.get("closed"))
        o, c = (None, None) if closed else (_t(p.get("openTime")), _t(p.get("closeTime")))
        d = start
        while d <= end:
            out.append((d, closed, o, c))
            d += timedelta(days=1)
    return out


def to_period(e: Entry) -> dict:
    d, closed, o, c = e
    p = {"startDate": _date_obj(d), "endDate": _date_obj(d)}
    if closed:
        p["closed"] = True
    else:
        p["openTime"] = _time_obj(o)
        p["closeTime"] = _time_obj(c)
    return p


# ---- 差分の計算 -------------------------------------------------------------

@dataclass
class HoursPlan:
    entries: list[Entry]
    added: list[Entry] = field(default_factory=list)
    removed: list[Entry] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return bool(self.added or self.removed)


def build_hours_plan(
    current: list[Entry],
    closed_days: set[date],
    changed_hours: dict[date, tuple[time, time]],
    regular: tuple[time, time],
    start: date,
    end: date,
) -> HoursPlan:
    """current（今の Google の登録）を、サイトの休み・時間変更に合わせた新しい一覧にする。"""
    desired: dict[date, Entry] = {}
    for d in closed_days:
        if start <= d <= end:
            desired[d] = (d, True, None, None)
    for d, (o, c) in changed_hours.items():
        if start <= d <= end and d not in desired:
            desired[d] = (d, False, o, c)

    keep: list[Entry] = []
    for e in current:
        d, closed, o, c = e
        if not (start <= d <= end):
            keep.append(e)  # 期間外は触らない
        elif d not in desired and not closed and (o, c) == regular:
            keep.append(e)  # 祝日の「通常どおり営業」は残す
    entries = sorted(set(keep) | set(desired.values()))
    old, new = set(current), set(entries)
    return HoursPlan(entries=entries, added=sorted(new - old), removed=sorted(old - new))


def describe(e: Entry) -> str:
    d, closed, o, c = e
    label = f"{d.month}月{d.day}日（{WEEKDAYS_JA[d.weekday()]}）"
    return f"{label} 休み" if closed else f"{label} {o:%H:%M}〜{c:%H:%M}"


# ---- 実行 -------------------------------------------------------------------

def sync_gbp_hours(*, dry_run: bool = False) -> HoursPlan:
    from sakapansite.models import StoreSettings

    if not is_enabled():
        raise RuntimeError("GBP_LOCATION / GBP_TOKEN_FILE が設定されていません")
    location = settings.GBP_LOCATION
    headers = _headers()
    r = requests.get(f"{API}/{location}", headers=headers, params={"readMask": "specialHours"}, timeout=20)
    r.raise_for_status()
    current = expand(r.json().get("specialHours", {}).get("specialHourPeriods", []))

    store = StoreSettings.get_solo()
    today = timezone.localdate()
    end = today + timedelta(days=HORIZON_DAYS)
    closed_days = set(Calendar.objects.filter(date__gte=today, date__lte=end).values_list("date", flat=True))
    changed_hours = {
        h.date: (h.open_time, h.close_time) for h in SpecialHours.objects.filter(date__gte=today, date__lte=end)
    }
    plan = build_hours_plan(current, closed_days, changed_hours, (store.open_time, store.close_time), today, end)
    if dry_run or not plan.changed:
        return plan

    body = {"specialHours": {"specialHourPeriods": [to_period(e) for e in plan.entries]}}
    r = requests.patch(f"{API}/{location}", headers=headers, params={"updateMask": "specialHours"}, json=body, timeout=20)
    if r.status_code != 200:
        raise RuntimeError(f"Google への書き込みに失敗しました（{r.status_code}）: {r.text[:300]}")
    _notify(store, plan)
    return plan


def _notify(store, plan: HoursPlan) -> None:
    from sakapansite.notifications import send_discord

    lines = ["Googleカレンダー「さかぱん営業日」の内容を、Googleマップの特別営業時間に反映しました。", ""]
    if plan.added:
        lines += ["【追加】"] + [f"・{describe(e)}" for e in plan.added]
    if plan.removed:
        lines += ["【削除】"] + [f"・{describe(e)}" for e in plan.removed]
    try:
        send_discord(f"【{store.store_name}】Googleマップの営業時間を更新しました", "\n".join(lines), event="contact")
    except Exception as exc:
        logger.error("Discord GBP notification failed: %s", type(exc).__name__)


def notify_failure(message: str) -> None:
    """書き込みに失敗したとき（許可が切れた等）に Discord へ知らせる。"""
    from sakapansite.models import StoreSettings
    from sakapansite.notifications import send_discord

    store = StoreSettings.get_solo()
    try:
        send_discord(
            f"【{store.store_name}】Googleマップの営業時間を更新できませんでした（要確認）",
            message + "\n\nGoogleマップの特別営業時間は手で直すか、開発担当に連絡してください。",
            event="alert",
        )
    except Exception as exc:
        logger.error("Discord GBP failure notification failed: %s", type(exc).__name__)
