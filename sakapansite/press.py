"""トップページの「メディア掲載」に出す記事の一覧（新しい順に並べる）。

記事が増えたらここに1行足す。date が分からないものは None（日付なしで表示）。
"""
from datetime import date

PRESS_ITEMS = [
    {
        "media": "山梨日日新聞デジタル",
        "title": "やまなし新しいお店<224>さかぱんカフェ(甲府市)",
        "date": date(2025, 2, 21),
        "url": "https://www.sannichi.co.jp/article/2025/02/21/80606555",
    },
    {
        "media": "ナシロー（やまなしローカルつーしん）",
        "title": "リニューアルした「さかぱんカフェ」ではこだわりの自家製パンで作るサンドイッチが楽しめる♪",
        "date": date(2025, 1, 20),
        "url": "https://yamanashilocal.jp/open-close/5522/",
    },
    {
        "media": "PORTA（ポルタ）",
        "title": "【さかぱんcafe / 甲府市】こだわり尽くしたパンメニューを堪能！",
        "date": None,
        "url": "https://www.porta-y.jp/porta-press/%E3%80%90%E3%81%95%E3%81%8B%E3%81%B1%E3%82%93cafe-%E7%94%B2%E5%BA%9C%E5%B8%82%E3%80%91%E3%81%93%E3%81%A0%E3%82%8F%E3%82%8A%E5%B0%BD%E3%81%8F%E3%81%97%E3%81%9F%E3%83%91%E3%83%B3%E3%83%A1%E3%83%8B",
    },
]
