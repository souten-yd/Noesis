"""Google ニュースの記事 URL（news.google.com/rss/articles/<id>）の読み取り（通信しない）。取り込み済みの古い記事の画像の取得にだけ使う。

2026-12-04 利用者「Google ニュースは外しておきたい」。news.google.com の robots.txt は全面的に断り、利用規約も自動の取得を禁じる。
そのため、中継のページを取って署名を読み、batchexecute へ POST して元の URL を得る道（2026-11-24 に作った非公式の道）は**やめた**。残すのは、
URL の中に元の URL が入っている古い形式（先頭 0x08 0x13 0x22・末尾 0xd2 0x01 0x00 を除き、長さの 1〜2 バイトの後ろが元の URL）を、**通信なしで**解く部分だけ。
新しい形式（2024 年 7 月〜。"AU_yqL" で始まる）は解けない（None）。呼び出し側は諦めて画像生成へ回す。egress も news.google.com への接続を断る。
"""
from __future__ import annotations

import base64
import binascii
from urllib.parse import urlsplit

HOST = "news.google.com"


def is_google_news(url: str) -> bool:
    return (urlsplit(url).hostname or "").lower() == HOST


def article_id(url: str) -> str | None:
    """.../articles/<id>（または /read/<id>）の <id>。Google ニュースの URL でなければ None。"""
    parts = urlsplit(url)
    path = parts.path.split("/")
    if (parts.hostname or "").lower() == HOST and len(path) > 1 and path[-2] in ("articles", "read") and path[-1]:
        return path[-1]
    return None


def decode_legacy(art_id: str) -> str | None:
    """古い形式（ID の中に元の URL が入っている）を、通信なしで解く。新しい形式・壊れた ID は None。"""
    try:
        raw = base64.urlsafe_b64decode(art_id + "=" * (-len(art_id) % 4))
    except (binascii.Error, ValueError):
        return None
    if raw.startswith(b"\x08\x13\x22"):
        raw = raw[3:]
    if raw.endswith(b"\xd2\x01\x00"):
        raw = raw[:-3]
    if not raw:
        return None
    size, skip = (raw[0], 1) if raw[0] < 0x80 else (raw[0], 2)
    body = raw[skip:skip + size]
    if body.startswith(b"AU_yqL"):
        return None            # 新しい形式
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError:
        return None
    return text if urlsplit(text).scheme in ("http", "https") and urlsplit(text).hostname else None


async def resolve(url: str) -> str | None:
    """Google ニュースの記事 URL から元の記事の URL（古い形式だけ・通信しない）。解けなければ None。"""
    art_id = article_id(url)
    return decode_legacy(art_id) if art_id else None
