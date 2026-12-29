"""Google などの検索エンジンに知らせるページ一覧（/sitemap.xml）。"""
from django.contrib.sitemaps import Sitemap
from django.urls import reverse

from .models import Menu


class StaticPagesSitemap(Sitemap):
    protocol = "https"

    def items(self):
        return [("sakapansite:index", 1.0, "daily"), ("sakapansite:menu", 0.8, "weekly"), ("sakapansite:calendar", 0.7, "daily"), ("sakapansite:privacy", 0.2, "yearly")]

    def location(self, item):
        return reverse(item[0])

    def priority(self, item):
        return item[1]

    def changefreq(self, item):
        return item[2]


class MenuDetailSitemap(Sitemap):
    protocol = "https"
    changefreq = "monthly"
    priority = 0.5

    def items(self):
        return Menu.objects.filter(is_available=True, is_set_option=False).order_by("id")

    def location(self, obj):
        return reverse("sakapansite:data-detail", args=[obj.pk])


SITEMAPS = {"pages": StaticPagesSitemap, "menus": MenuDetailSitemap}
