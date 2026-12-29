from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.contrib.sitemaps.views import sitemap
from django.http import HttpResponse
from django.templatetags.static import static as static_url
from django.urls import include, path
from django.views.generic import RedirectView

from lineops.webhook import webhook as line_webhook
from lineops import customer_line, customer_reply, owner_calendar
from sakapansite import stats
from sakapansite.health import healthz
from sakapansite.sitemaps import SITEMAPS

ROBOTS_TXT = """User-agent: *
Disallow: /api/
Disallow: /healthz
Disallow: /line/
Disallow: /r/
Allow: /

Sitemap: https://sakapancafe.com/sitemap.xml
"""


def robots_txt(request):
    return HttpResponse(ROBOTS_TXT, content_type="text/plain; charset=utf-8")


urlpatterns = [
    # 検索エンジン向け（ページ一覧と、見に来てよい範囲）
    path("sitemap.xml", sitemap, {"sitemaps": SITEMAPS}, name="sitemap"),
    path("robots.txt", robots_txt),
    # 外部の見張りサービス用（DB と定期処理が動いていれば ok）
    path("healthz", healthz),
    # 管理専用LINE からの受け口（LINE の署名があるものだけ受け付ける）
    path("line/webhook", line_webhook),
    path("line/customer/webhook", customer_line.webhook),
    path("r/", customer_reply.page),
    path("api/reservation-reply/info", customer_reply.api_info),
    path("api/reservation-reply/send", customer_reply.api_send),
    path("line/calendar/", owner_calendar.page),
    path("line/calendar/api/month", owner_calendar.api_month),
    path("line/calendar/api/session", owner_calendar.api_session),
    path("line/calendar/api/detail", owner_calendar.api_detail),
    path("line/calendar/api/upcoming", owner_calendar.api_upcoming),
    path("line/calendar/api/day", owner_calendar.api_day),
    path("line/calendar/api/menus", owner_calendar.api_menus),
    path("line/calendar/api/slots", owner_calendar.api_slots),
    path("line/calendar/api/reservation", owner_calendar.api_reservation),
    path("line/calendar/api/inquiries", owner_calendar.api_inquiries),
    path("line/calendar/api/issue-image", owner_calendar.api_issue_image),
    path("line/calendar/api/add-reservation", owner_calendar.api_add_reservation),
    path("line/calendar/api/fix/reservation", owner_calendar.api_fix_reservation),
    path("line/calendar/api/fix/inquiry", owner_calendar.api_fix_inquiry),
    path("line/calendar/api/notice", owner_calendar.api_notice),
    path("line/calendar/api/notice/send", owner_calendar.api_send_notice),
    path("api/s", stats.collect),
    path(settings.ADMIN_URL + "stats/", admin.site.admin_view(stats.dashboard), name="stats-dashboard"),
    path(settings.ADMIN_URL, admin.site.urls),
    # ブラウザや検索エンジンがサイト直下に探しに来るファビコン
    path("favicon.ico", RedirectView.as_view(url=static_url("assets/favicon.ico"), permanent=True)),
    path("", include("calendarapp.urls")),
    path("", include("accounts.urls")),
    path("", include("sakapansite.urls")),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
