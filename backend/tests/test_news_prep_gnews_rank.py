"""目的: ニュースの Google ニュースの転送の解き方（手順の単体。中身はモック）と、おすすめの順位（チャンネルに合う記事が上）の試験（画像生成は ControlDeck の役なのでNoesisには無い）。外へ通信しない。

根拠: 2026-11-24 利用者「Google ニュースの記事はページの画像が 0 件」「ON AIR とホームの 1 位が Bored.com（HN のトップ）でチャンネルに合わない」「日本語の題の記事は決まり文句に落ち、3 件が同じ地球儀の絵になった」。
"""
from __future__ import annotations

import asyncio
import base64
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import delete

from noesis import channels, gnews, home, profile, sources, store
from noesis import db as news_db
from noesis.db import NewsAction, NewsItem
from tests.test_news import add, user_id

NOW = datetime.now(timezone.utc)


def _legacy_id(url: str) -> str:
    raw = b"\x08\x13\x22" + bytes([len(url)]) + url.encode() + b"\xd2\x01\x00"
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def test_gnews_legacy_id_is_decoded_offline_and_new_style_is_not():
    url = "https://example.com/news/article-1?x=1"
    gid = _legacy_id(url)
    assert gnews.article_id(f"https://news.google.com/rss/articles/{gid}?oc=5") == gid
    assert gnews.decode_legacy(gid) == url
    new_style = base64.urlsafe_b64encode(b"\x08\x13\x22" + bytes([20]) + b"AU_yqLabcdefghijklmn" + b"\xd2\x01\x00").decode().rstrip("=")
    assert gnews.decode_legacy(new_style) is None
    assert gnews.decode_legacy("!!!notbase64") is None
    assert gnews.article_id("https://example.com/articles/abc") is None and gnews.article_id("https://news.google.com/foo") is None


def test_gnews_resolve_is_offline_legacy_only_and_new_style_is_not_fetched():
    """目的: Google ニュースの転送 URL は通信せずに解ける古い形式だけ解き、新しい形式は取りに行かず None にする。
    根拠: 2026-12-04 利用者「Google ニュースは外しておきたい」。news.google.com の robots.txt は全面禁止で、署名のページの取得と batchexecute の POST もその対象だった。"""
    gid = "AU_yqL" + "x" * 30
    assert asyncio.run(gnews.resolve(f"https://news.google.com/rss/articles/{gid}?oc=5")) is None
    assert asyncio.run(gnews.resolve("https://example.com/x")) is None
    assert not hasattr(gnews, "build_body") and not hasattr(gnews, "parse_response")


def test_gnews_resolve_refuses_private_addresses_with_real_guard():
    """実物の guarded_client を使う（Google の API が私的な IP を返しても、後段の取得で断る）。ここでは通信せず legacy の解きだけ確かめる。"""
    gid = _legacy_id("http://127.0.0.1/secret")
    assert asyncio.run(gnews.resolve(f"https://news.google.com/rss/articles/{gid}")) == "http://127.0.0.1/secret"
    from noesis import images
    assert asyncio.run(images.fetch_page_image("http://127.0.0.1/secret")) is None


# ---- 順位 ----

@pytest.fixture
def clean(isolated_data):
    yield


def test_channel_fit_beats_a_newer_unrelated_article_in_ranking_and_onair(clean):
    """目的: おすすめの点でチャンネルに合う記事を強く上げ、合わない記事（HN のトップなど）は下げる（消さない）。ON AIR は合う記事から選ぶ。新着の並びは変えない。
    根拠: 2026-11-24 利用者の本番: ON AIR とホームの 1 位が Bored.com（HN のトップ）だった。"""
    uid = user_id("rank-user")
    off = add("https://hn.test/bored", title="Bored.com: fun websites to explore when bored", source_key="hn:top", published=NOW)
    mine = add("https://a.test/qwen", title="Qwen 新モデルが llama.cpp に対応", published=NOW - timedelta(days=1))
    with news_db.session() as db:
        rows = db.query(NewsItem).all()
        ranked = profile.rank(db, uid, rows, store.states(db, uid, [r.id for r in rows]), NOW)
        assert [r.id for r, _ in ranked] == [mine, off] and len(ranked) == 2          # 消さない
        data = home.build(db, uid, NOW)
        assert data["onair"]["id"] == mine
        latest = store.list_items(db, uid, view="latest", now=NOW)
        assert [i["id"] for i in latest["items"]][0] == off                          # 新着は今のまま
    with news_db.session() as db:
        db.query(NewsItem).filter(NewsItem.id == mine).delete(); db.commit()
        assert home.build(db, uid, NOW)["onair"]["id"] == off                        # 合う記事が無ければ全体の 1 位
