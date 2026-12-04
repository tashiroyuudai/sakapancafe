"""セキュリティ用のレスポンスヘッダーを付ける。

Content-Security-Policy（CSP）: ページで実行してよいスクリプトの出どころを
「このサイト自身」と Cloudflare Turnstile に限定する。万一どこかに不正な <script> が
差し込まれても、ブラウザが実行を拒否する（XSS の被害を抑える最後の砦）。
"""

CSP = "; ".join(
    [
        "default-src 'self'",
        "script-src 'self' https://challenges.cloudflare.com",
        # 画面の一部で style 属性を使っているため、CSS だけはインラインを許可（スクリプトは不可）
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com",
        "font-src 'self' https://fonts.gstatic.com",
        "img-src 'self' data: https:",
        "connect-src 'self'",
        "frame-src https://www.google.com https://challenges.cloudflare.com",
        "object-src 'none'",
        "base-uri 'self'",
        "form-action 'self'",
        "frame-ancestors 'none'",
    ]
)

PERMISSIONS_POLICY = "camera=(), microphone=(), geolocation=(), payment=(), usb=()"


from django.conf import settings


class SecurityHeadersMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        csp = CSP if settings.DEBUG else CSP + "; upgrade-insecure-requests"
        response.setdefault("Content-Security-Policy", csp)
        response.setdefault("Permissions-Policy", PERMISSIONS_POLICY)
        # 予約・お問い合わせ API の応答はブラウザや途中のサーバーに保存させない
        if request.path.startswith("/api/"):
            response["Cache-Control"] = "no-store"
        return response
