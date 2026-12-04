from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.templatetags.static import static as static_url
from django.urls import include, path
from django.views.generic import RedirectView

urlpatterns = [
    path(settings.ADMIN_URL, admin.site.urls),
    # ブラウザや検索エンジンがサイト直下に探しに来るファビコン
    path("favicon.ico", RedirectView.as_view(url=static_url("assets/favicon.ico"), permanent=True)),
    path("", include("calendarapp.urls")),
    path("", include("accounts.urls")),
    path("", include("sakapansite.urls")),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
