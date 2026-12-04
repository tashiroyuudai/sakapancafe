"""お客様の入力値を、通知先（Discord・Google カレンダー）へ安全に渡すための整形処理。

- 制御文字・書式文字（右から左への表示切り替え U+202E など）は取り除く
- 1 行項目（お名前・電話・メール）は改行を許さない（通知文の偽装行を防ぐ）
- Discord の Markdown（[文字](URL) の偽装リンク、太字など）は無効化する
- Google カレンダーの説明欄は HTML として解釈されることがあるため、山かっこを全角にする
"""
import re
import unicodedata

_MULTI_SPACE = re.compile(r"[ \t　]+")
_DISCORD_MD = re.compile(r"([\\`*_~|>\[\]()#:\-<@!])")


def _strip_controls(text: str, keep_newlines: bool) -> str:
    out = []
    for ch in text:
        if keep_newlines and ch == "\n":
            out.append(ch)
            continue
        cat = unicodedata.category(ch)
        if cat in ("Cc", "Cf", "Cs", "Co", "Zl", "Zp"):
            if ch in "\t":
                out.append(" ")
            continue
        out.append(ch)
    return "".join(out)


def clean_line(value, max_length: int) -> str:
    """1 行の入力（名前・電話・メールなど）。改行・制御文字を除き、空白を詰める。"""
    text = unicodedata.normalize("NFC", str(value or ""))
    text = text.replace("\r", " ").replace("\n", " ")
    text = _strip_controls(text, keep_newlines=False)
    text = _MULTI_SPACE.sub(" ", text).strip()
    return text[: max_length + 1]  # 1 文字だけ余らせ、呼び出し側で「長すぎる」を判定できるようにする


def clean_text(value, max_length: int) -> str:
    """複数行の入力（備考・お問い合わせ本文）。改行は残し、その他の制御文字を除く。"""
    text = unicodedata.normalize("NFC", str(value or ""))
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = _strip_controls(text, keep_newlines=True)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text[: max_length + 1]


def discord_escape(value) -> str:
    """Discord の Markdown・メンション・偽装リンクとして解釈されないようにする。"""
    return _DISCORD_MD.sub(r"\\\1", str(value or ""))


def calendar_escape(value) -> str:
    """Google カレンダーの説明欄で HTML タグとして扱われないようにする。"""
    return str(value or "").replace("<", "＜").replace(">", "＞").replace("&", "＆")
