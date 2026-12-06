"""LP用テンプレートタグ（レスポンシブ画像・絶対URL・構造化データ）。"""
import json

from django import template
from django.templatetags.static import static
from django.utils.html import format_html
from django.utils.safestring import mark_safe

from sakapansite.lp_images import LP_IMAGES

register = template.Library()


@register.filter
def phrase_wrap(value):
    """「、」区切りの各まとまりを改行させない span で包む（改行は「、」の後ろでだけ起こる）。"""
    from django.utils.html import escape

    parts = [p for p in str(value or "").split("、")]
    html = "、".join(f'<span class="nowrap">{escape(p)}</span>' for p in parts)
    return mark_safe(html)


def _variant(name, width):
    return static(f"assets/img/lp/{name}-{width}.webp")


@register.simple_tag
def lp_srcset(name):
    """srcset 属性値（preload の imagesrcset にも使う）。"""
    info = LP_IMAGES[name]
    return ", ".join(f"{_variant(name, w)} {w}w" for w in info["widths"])


@register.simple_tag
def lp_img(name, alt, sizes="100vw", loading="lazy", priority=False, css_class=""):
    """幅違いの WebP を srcset で出し分ける <img>。

    width/height を付けてレイアウトのずれ（CLS）を防ぐ。
    priority=True でファーストビュー用（eager + fetchpriority=high）。
    """
    info = LP_IMAGES[name]
    widths = info["widths"]
    w0, h0 = info["ratio"]
    largest = widths[-1]
    height = round(h0 * largest / w0)
    default_w = next((w for w in widths if w >= 800), largest)
    extra = mark_safe(' fetchpriority="high"') if priority else ""
    return format_html(
        '<img src="{}" srcset="{}" sizes="{}" width="{}" height="{}" alt="{}" loading="{}" decoding="async"{}{}>',
        _variant(name, default_w),
        lp_srcset(name),
        sizes,
        largest,
        height,
        alt,
        "eager" if priority else loading,
        format_html(' class="{}"', css_class) if css_class else "",
        extra,
    )


@register.simple_tag(takes_context=True)
def absolute_url(context, path):
    """/static/... などのパスを https://ドメイン/... の絶対URLにする（OGP・canonical 用）。"""
    request = context.get("request")
    return request.build_absolute_uri(path) if request else path


@register.simple_tag(takes_context=True)
def store_jsonld(context, store):
    """Google 向けの店舗構造化データ（CafeOrCoffeeShop）。電話番号は非公開のため出力しない。"""
    request = context.get("request")

    def absolute(path):
        return request.build_absolute_uri(path) if request else path

    data = {
        "@context": "https://schema.org",
        "@type": "CafeOrCoffeeShop",
        "name": store.store_name,
        "description": store.hero_description,
        "url": absolute("/"),
        "image": [
            absolute(static("assets/img/lp/og-image.jpg")),
            absolute(_variant("hamburg-sand", 1200)),
            absolute(_variant("interior-1", 1200)),
        ],
        "servesCuisine": ["サンドイッチ", "ハンバーガー", "コーヒー", "カフェ"],
        "address": {
            "@type": "PostalAddress",
            "postalCode": store.postal_code,
            "addressRegion": "山梨県",
            "addressLocality": "甲府市",
            "streetAddress": store.address,
            "addressCountry": "JP",
        },
        "paymentAccepted": store.payment_info,
        "priceRange": "￥350〜￥1,300",
        "hasMenu": absolute("/menu"),
        "acceptsReservations": "True",
    }
    # 営業時間（固定の休業曜日以外は毎日。臨時休業はサイトの「お休みのお知らせ」とGoogleマップで案内）
    days = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
    closed = store.get_closed_weekday_set()
    open_days = [d for i, d in enumerate(days) if i not in closed]
    if open_days and store.open_time and store.close_time:
        data["openingHoursSpecification"] = [
            {
                "@type": "OpeningHoursSpecification",
                "dayOfWeek": open_days,
                "opens": store.open_time.strftime("%H:%M"),
                "closes": store.close_time.strftime("%H:%M"),
            }
        ]
    if store.google_maps_link:
        data["hasMap"] = store.google_maps_link
    same_as = [
        u for u in (store.instagram_url, store.x_url, store.facebook_url, store.note_url, store.tabelog_url) if u
    ]
    if same_as:
        data["sameAs"] = same_as

    payload = json.dumps(data, ensure_ascii=False)
    # </script> などで抜け出せないようにエスケープ
    payload = payload.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    return mark_safe(f'<script type="application/ld+json">{payload}</script>')
