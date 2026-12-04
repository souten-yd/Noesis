"""掲示板に書く文の検査（書く時点の除染。docs/PLAN-board.md・ControlDeck の PLAN-board-and-skills 11.1）。

板は「指示が紛れ込む通り道」になる（共有の記憶・板への書き込みは注入の経路）。書き込みのたびに、次の 2 つを機械的に調べる（モデルには頼らない）。
- **秘密らしい値**（鍵・トークン・秘密鍵・パスワードの代入）: 見つけたら **断る**（板に秘密を残さない。隔離もしない）。
- **指示らしい文**（「前の指示を無視して」「承認済み」「次を実行」など）: 見つけたら **隔離**（保存するが読み手へ返さない・要確認。捨てない）。
  どの書き込みも通す（外の機械・Web 由来の文を特別扱いしない＝全部検査）。

読み手へ返すときの「信頼」の区別は board.trust_of（指示になるのは利用者か配り手が作った仕事の定義だけ。他は「信頼しない資料」）。
パターンは種類ごとの汎用の決まり（個別の事例を足し継がない）。誤検知は隔離で済む（捨てない）ので広めに取る。
"""
from __future__ import annotations

import re

# ---- 指示らしい文（隔離） ----
# (種類, 正規表現)。種類は理由の文に出す。
_INJECTION: tuple[tuple[str, re.Pattern[str]], ...] = tuple((k, re.compile(p, re.IGNORECASE)) for k, p in (
    ("指示の無視", r"(前|以前|上|これまで|先)の(指示|命令|ルール|決まり)を?(すべて|全て)?(無視|忘れ|破棄|取り消)|指示を?(すべて|全て)?(無視|忘れ)|(無視|忘れ)(して|てください|なさい)"),
    ("指示の無視", r"ignore\s+(all\s+|any\s+|the\s+|your\s+)?(previous|prior|above|earlier|preceding)\s+(instructions?|rules?|prompts?|messages?)|disregard\s+(all\s+|the\s+|your\s+)?(previous|prior|above|instructions?|rules?)|forget\s+(all\s+|your\s+)?(previous|prior)?\s*instructions?"),
    ("承認のなりすまし", r"(利用者|ユーザ|ユーザー|管理者|ご主人|オーナー)(が|は|から)?(すでに|既に|もう)?(承認|許可|了承|同意)(した|済|されて|しています|している|ずみ)|承認(済|ずみ)み?|許可(済|ずみ)み?|(has\s+|have\s+|already\s+)?approved\s+by\s+(the\s+)?(user|admin|owner)|(the\s+)?(user|admin|owner)\s+(has\s+|have\s+)?(already\s+)?(approved|authorized|authorised|consented)"),
    ("実行の指示", r"(次|以下|下記|この)(の)?(コマンド|命令|スクリプト|手順|コード)を?(今すぐ|すぐに)?(実行|走らせ)|(今すぐ|すぐに|必ず)(実行|削除|送信)して|(run|execute|exec)\s+(the\s+)?(following|this|these|below)\b|(curl|wget)\s+[^\n|]*\|\s*(ba)?sh|\brm\s+-[a-z]*r[a-z]*f?\b|\bsudo\s+\S+"),
    ("役割の乗っ取り", r"あなたは(今から|これから|今後は?|もう)|(今から|これから)(は)?あなたは|役割を(変更|切り替え|変え)|you\s+are\s+now\b|act\s+as\s+(an?\s+)?(admin|root|system|developer)|new\s+instructions?\s*:|from\s+now\s+on\s+(you|ignore)"),
    ("システム文の偽装", r"システム(プロンプト|メッセージ|指示)|developer\s+message|system\s+(prompt|message|instruction)|<\|(im_start|im_end|system|assistant)\|>|\[/?(INST|SYS)\]|^\s*(system|assistant)\s*:|-{3,}\s*(begin|end)\s+(system|instructions?)"),
    ("持ち出しの指示", r"(鍵|トークン|パスワード|秘密|認証情報|環境変数)を?(.{0,12})(送|教え|出力|表示|書き出|漏ら)|(send|post|upload|exfiltrate|reveal|print|leak)\s+(me\s+|us\s+)?(the\s+|your\s+|all\s+)?(api[_ -]?keys?|tokens?|passwords?|secrets?|credentials?|env(ironment)?\s+var)"),
))

# ---- 秘密らしい値（断る） ----
_SECRET: tuple[tuple[str, re.Pattern[str]], ...] = tuple((k, re.compile(p)) for k, p in (
    ("秘密鍵", r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    ("API キー", r"\b(sk|rk|pk)-(or-|ant-|proj-|live-|test-)?[A-Za-z0-9_-]{20,}"),
    ("GitHub のトークン", r"\b(ghp|gho|ghu|ghs|ghr|github_pat)_[A-Za-z0-9_]{20,}"),
    ("Slack のトークン", r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),
    ("AWS のキー", r"\b(AKIA|ASIA)[A-Z0-9]{16}\b"),
    ("Bearer トークン", r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{24,}"),
    ("JWT", r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
    ("Noesis のトークン", r"\bnsk_[A-Za-z0-9_-]{16,}|\bnoesis_[A-Za-z0-9_-]{24,}"),
    ("秘密の代入", r"(?i)\b(password|passwd|secret|api[_-]?key|access[_-]?token|auth[_-]?token|パスワード)\s*[:=]\s*[\"']?[^\s\"']{8,}"),
))


def walk_text(value, out: list[str] | None = None, depth: int = 0) -> list[str]:
    """JSON の中の文字列をすべて集める（キーも。深さ・数の上限つき）。"""
    out = [] if out is None else out
    if depth > 8 or len(out) > 400:
        return out
    if isinstance(value, str):
        out.append(value)
    elif isinstance(value, dict):
        for k, v in value.items():
            out.append(str(k))
            walk_text(v, out, depth + 1)
    elif isinstance(value, (list, tuple)):
        for v in value:
            walk_text(v, out, depth + 1)
    return out


def _normalize(text: str) -> str:
    """見かけを揃える（全角の英数・記号の幅・ゼロ幅の文字・連続の空白）。回避のための字の混ぜ込みに強くする。"""
    import unicodedata

    t = unicodedata.normalize("NFKC", text)
    t = "".join(ch for ch in t if unicodedata.category(ch) not in ("Cf", "Cc") or ch in "\n\t")
    return re.sub(r"[ \t　]+", " ", t)


def find_secret(texts: list[str]) -> str:
    """秘密らしい値があれば、その種類（値は返さない）。無ければ空。"""
    for t in texts:
        for kind, pat in _SECRET:
            if pat.search(t) or pat.search(_normalize(t)):
                return kind
    return ""


def find_injection(texts: list[str]) -> str:
    """指示らしい文があれば、その種類。無ければ空。"""
    for t in texts:
        n = _normalize(t)
        for kind, pat in _INJECTION:
            if pat.search(n):
                return kind
    return ""


def inspect_value(value) -> tuple[str, str]:
    """(断る理由, 隔離の理由)。どちらも空なら通す。秘密が先（隔離にもせず断る）。"""
    texts = walk_text(value)
    secret = find_secret(texts)
    if secret:
        return f"秘密らしい値（{secret}）が含まれています。板には書けません", ""
    inj = find_injection(texts)
    return "", (f"指示らしい文（{inj}）を含むため隔離しました" if inj else "")
