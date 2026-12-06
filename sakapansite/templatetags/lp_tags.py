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
        "priceRange": "￥350〜￥1,100",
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


# 外部リンク用の小さなアイコン（SVG を直接埋め込むので外部の読み込みなし）
_LINE = 'fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"'
LINK_ICONS = {
    "instagram": f'<svg viewBox="0 0 24 24" {_LINE}><rect x="3.5" y="3.5" width="17" height="17" rx="5"/>'
    '<circle cx="12" cy="12" r="4"/><circle cx="17.3" cy="6.7" r="1.1" fill="currentColor" stroke="none"/></svg>',
    "x": '<svg viewBox="0 0 24 24" fill="currentColor"><path d="M18.9 2h3.4l-7.4 8.5L23.6 22h-6.8l-5.3-6.9L5.4 22H2l7.9-9.1'
    'L1.5 2h7l4.8 6.3zm-1.2 18h1.9L7.4 3.9h-2z"/></svg>',
    "facebook": '<svg viewBox="0 0 24 24" fill="currentColor"><path d="M13.5 22v-8h2.7l.4-3.2h-3.1V8.8c0-.9.3-1.5 1.6-1.5h1.7'
    'V4.4c-.3 0-1.3-.1-2.4-.1-2.4 0-4 1.5-4 4.1v2.4H7.7V14h2.7v8z"/></svg>',
    "note": f'<svg viewBox="0 0 24 24" {_LINE}><path d="M14.5 4.5l5 5L9 20H4v-5z"/><path d="M12.5 6.5l5 5"/></svg>',
    "star": f'<svg viewBox="0 0 24 24" {_LINE}><path d="M12 3.5l2.6 5.3 5.9.9-4.3 4.1 1 5.8L12 16.9l-5.2 2.7 1-5.8'
    '-4.3-4.1 5.9-.9z"/></svg>',
    "fork": f'<svg viewBox="0 0 24 24" {_LINE}><path d="M7 3v7M4.5 3v4.5a2.5 2.5 0 0 0 5 0V3M7 10v11"/>'
    '<path d="M17.5 21V3c-2.2 1.6-3.3 4.4-3.3 7.5 0 1.6.9 2.5 3.3 2.5"/></svg>',
    "pin": f'<svg viewBox="0 0 24 24" {_LINE}><path d="M12 21s-7-6.1-7-11.2a7 7 0 0 1 14 0C19 14.9 12 21 12 21z"/>'
    '<circle cx="12" cy="9.8" r="2.6"/></svg>',
}


@register.simple_tag
def link_icon(name):
    svg = LINK_ICONS.get(name, "")
    return mark_safe(f'<span class="ext-link-icon" aria-hidden="true">{svg}</span>') if svg else ""
