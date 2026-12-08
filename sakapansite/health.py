"""システムの健康状態を調べる。

- 見張り用ページ /healthz: DB が応答し、定期処理（scheduler）が動いていれば 200 "ok"、だめなら 503 "ng"。
  外部の見張りサービス（UptimeRobot 等）が数分ごとに見に来る。中身の詳しい理由は外に出さない。
- 毎朝の健康診断 daily_problems(): 問題点を日本語の文のリストで返す（何もなければ空）。
  scheduler が毎朝送る。正常なら何も送らない。

定期処理は log/ に「最後にうまくいった時刻」を書き残し、ここではその新しさを見る。
"""
from __future__ import annotations

import shutil
import socket
import ssl
from datetime import datetime, timedelta
from pathlib import Path

from django.conf import settings
from django.db import connection
from django.http import HttpResponse
from django.utils import timezone
from django.views.decorators.cache import never_cache

HEARTBEAT_MAX = timedelta(minutes=15)


def status_dir() -> Path:
    d = Path(settings.BASE_DIR) / "log"
    d.mkdir(exist_ok=True)
    return d


def mark(name: str) -> None:
    """定期処理の「最後にうまくいった時刻」を残す（例: heartbeat, calendar_sync, backup）。"""
    (status_dir() / f"status_{name}.txt").write_text(timezone.now().isoformat(), encoding="utf-8")


def last(name: str) -> datetime | None:
    p = status_dir() / f"status_{name}.txt"
    try:
        return datetime.fromisoformat(p.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None


def _age(name: str) -> timedelta | None:
    t = last(name)
    return None if t is None else timezone.now() - t


# ---- 見張り用ページ ---------------------------------------------------------

def basic_ok() -> bool:
    try:
        with connection.cursor() as cur:
            cur.execute("SELECT 1")
    except Exception:
        return False
    age = _age("heartbeat")
    return age is not None and age < HEARTBEAT_MAX


@never_cache
def healthz(request):
    ok = basic_ok()
    return HttpResponse("ok" if ok else "ng", status=200 if ok else 503, content_type="text/plain")


# ---- 毎朝の健康診断 ---------------------------------------------------------

def _cert_days_left(host: str) -> int | None:
    try:
        ctx = ssl.create_default_context()
        with socket.create_connection((host, 443), timeout=10) as sock:
            with ctx.wrap_socket(sock, server_hostname=host) as s:
                not_after = s.getpeercert()["notAfter"]
        expires = datetime.strptime(not_after, "%b %d %H:%M:%S %Y %Z")
        return (expires - datetime.utcnow()).days
    except Exception:
        return None


def _mem_available_mb() -> int | None:
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) // 1024
    except OSError:
        return None
    return None


def daily_problems() -> list[str]:
    problems: list[str] = []
    domain = getattr(settings, "SITE_DOMAIN", "sakapancafe.com")

    for host in (domain, f"www.{domain}"):
        days = _cert_days_left(host)
        if days is None:
            problems.append(f"{host} の SSL 証明書を確認できませんでした（サイトに接続できない可能性）")
        elif days < 20:
            problems.append(f"{host} の SSL 証明書の期限が残り {days} 日です（自動更新が止まっている可能性）")

    usage = shutil.disk_usage(settings.BASE_DIR)
    used_pct = usage.used * 100 // usage.total
    if used_pct >= 85:
        problems.append(f"サーバーのディスクが {used_pct}% 使われています")

    mem = _mem_available_mb()
    if mem is not None and mem < 120:
        problems.append(f"サーバーの空きメモリが {mem}MB しかありません")

    age = _age("backup")
    if age is None or age > timedelta(hours=30):
        problems.append("毎晩のバックアップが30時間以上成功していません")

    if getattr(settings, "STORE_SCHEDULE_CALENDAR_ID", ""):
        age = _age("calendar_sync")
        if age is None or age > timedelta(hours=26):
            problems.append("Googleカレンダー「さかぱん営業日」の取り込みが26時間以上成功していません")

    try:
        from lineops.notify import quota_problem

        line_problem = quota_problem()
        if line_problem:
            problems.append(line_problem)
    except Exception:
        problems.append("LINE の無料枠の確認でエラーが起きました")

    age = _age("purge")
    if age is None or age > timedelta(hours=30):
        problems.append("お客様情報の期限切れ削除が30時間以上成功していません（個人情報が残っている可能性）")

    if getattr(settings, "GBP_LOCATION", ""):
        age = _age("gbp_sync")
        if age is None or age > timedelta(hours=26):
            problems.append("Googleマップへの営業時間の反映が26時間以上成功していません")

    return problems
