"""目的: Google ニュースを「新しく足せない・取りに行かない」ことを、目録・チャンネル・feedgen・取り込み・取得の入口のどこからでも確かめる。
目録に残した 122 件が理由つきの「取得しない」であること、取り込み済みの古い記事に出どころの印が付くことも確かめる。外へ通信しない。

根拠: 2026-12-04 利用者「Google ニュースは外しておきたい」。news.google.com/robots.txt は User-agent: * に Disallow: /（/rss/search も）で、
Google の利用規約も機械が読める指示に反する自動取得を禁じる。AGENTS.md 絶対ルール 7（robots.txt を守る）。取り込み済みの記事は消さない（印だけ付ける）。
"""
from __future__ import annotations

import asyncio
from urllib.parse import urlsplit

import pytest

from noesis import channels, egress, feedgen, gnews, portability, presets, probe, sourcemgr, sources, store

GN = "https://news.google.com/rss/search?q=Qwen&hl=ja&gl=JP&ceid=JP:ja"


def test_catalog_has_no_google_news_item_and_keeps_them_as_excluded_with_reason():
    assert not [p for p in presets.PRESETS if "news.google.com" in p["value"]]
    gone = [x for x in presets.EXCLUDED if "news.google.com" in x["value"] and "取得しない" in x["reason"]]
    assert len(gone) == 122, "外した 122 件は削除せず、理由つきで残す"
    assert all("robots" in x["reason"] for x in gone)
    assert all(x["reason"].split("。", 1)[1] for x in gone), "置き換え先か、置き換えられない理由が書いてある"


def test_every_door_refuses_google_news():
    assert egress.denied_reason(GN) and egress.denied_reason("news.google.com") and egress.denied_reason("a.news.google.com")
    assert not egress.denied_reason("https://example.com/news.google.com")
    with pytest.raises(egress.EgressRejected):
        egress.resolve_public_sync("news.google.com", 443)
    with pytest.raises(egress.EgressRejected):
        asyncio.run(egress.resolve_public("news.google.com", 443))
    with pytest.raises(ValueError):                                        # 作る手伝い
        feedgen.generate({"type": "keyword", "keyword": "Qwen", "lang": "ja"})
    assert not hasattr(feedgen, "google_news") and not hasattr(channels, "gnews_url") and not hasattr(sources, "fetch_gnews")
    cfg = sources.normalize({})
    with pytest.raises(sources.ConfigError):                               # 手入力・目録・取り込みの足し方
        sourcemgr.add(cfg, [{"kind": "rss", "value": GN, "name": "x"}])
    pre = portability.build_preview(cfg, [{"line": 1, "name": "g", "url": GN}])
    assert pre["rows"][0]["status"] == "invalid" and pre["counts"]["invalid"] == 1


def test_channels_never_build_google_news_search_sources():
    cs = [{"id": "a", "name": "A", "include": ["Qwen"], "exclude": [], "kinds": [], "lang": "both", "limit": 50, "search": True}]
    keys = [s.key for s in sources.search_sources(sources.normalize({}), cs, reddit_key=True)]
    assert keys and not [k for k in keys if "gnews" in k]


def test_old_google_news_feed_in_user_config_is_skipped_without_a_request(monkeypatch):
    """設定に残っている古い項目は消さず、取得のときに理由つきで止める（通信しない）。"""
    from noesis import net

    monkeypatch.setattr(net, "http_get_conditional", lambda *a, **k: pytest.fail("Google ニュースへ通信した"))
    with pytest.raises(sources.SkippedSource) as exc:
        asyncio.run(sources.fetch_rss({"name": "g", "url": GN}))
    assert "robots" in str(exc.value)
    cfg = sources.normalize({"rss": [{"name": "g", "url": GN}]})
    assert cfg["rss"][0]["url"] == GN             # 記録は残る


def test_probe_and_gnews_do_not_fetch_google_news():
    with pytest.raises(probe.ProbeError):
        asyncio.run(probe.http_fetch(GN))
    assert asyncio.run(gnews.resolve("https://news.google.com/rss/articles/AU_yqL" + "x" * 30)) is None


def test_stored_google_news_items_are_marked_not_deleted():
    class It:
        id, kind, source, source_key, title, url = 1, "news", "ITmedia", "search:t:gnews-ja", "t", "https://real.example/a"
        summary_ja = summary = image_url = None
        image_ai = False
        topics = "[]"
        summary = None
        published_at = __import__("datetime").datetime(2026, 12, 1)
    row = store.present(It(), {})
    assert row["via"] == "google_news"
    It.source_key, It.url = "rss:" + GN, "https://news.google.com/rss/articles/zz"
    assert store.present(It(), {})["via"] == "google_news"
    It.source_key, It.url = "rss:https://example.com/feed", "https://example.com/a"
    assert "via" not in store.present(It(), {})


def test_added_direct_feeds_are_not_recommended_unless_org_release():
    added = [p for p in presets.PRESETS if p.get("terms")]
    assert added and all(not p["recommended"] or p["terms"] == "org_release" for p in added)
    assert all(not (urlsplit(p["value"]).hostname or "").endswith("news.google.com") for p in presets.PRESETS)
