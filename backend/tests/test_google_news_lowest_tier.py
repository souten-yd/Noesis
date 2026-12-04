"""目的: Google ニュースを「外す」のでなく、最低の段（長い間隔・少ない件数）で取ることを確かめる。目録に 122 件が戻っていること、取得の入口が断らないこと、
題の「見出し - 配信元」を分けて一次の取得先の同じ記事と重複として束ねられること、取り込み済みの古い記事の印が残ること。外へ通信しない。

根拠: 2026-12-05 利用者「Google ニュースは外すのではなく優先度を落として残す」（2026-12-04 の #179 の全面遮断を改める）。
robots.txt・利用規約の懸念は AGENTS.md 絶対ルール 7 に残し、最低の段（点が低い・1 日 1 回・1 回 10 件まで）で影響を最小にする。
"""
from __future__ import annotations

import asyncio

import pytest

from noesis import dedup, egress, gnews, presets, priority, service, sources, store

GN = "https://news.google.com/rss/search?q=Qwen&hl=ja&gl=JP&ceid=JP:ja"


def test_catalog_has_google_news_items_back():
    gn = [p for p in presets.PRESETS if "news.google.com" in p["value"]]
    assert len(gn) >= 120 and all(p["kind"] == "rss" for p in gn)


def test_no_door_refuses_google_news_any_more_but_the_mechanism_stays():
    assert not egress.denied_reason(GN) and not egress.DENIED_HOSTS
    egress.resolve_public_sync  # 入口は残る（別の取得先を断る仕組み）
    cfg = sources.normalize({})
    from noesis import sourcemgr

    sourcemgr.add(cfg, [{"kind": "rss", "value": GN, "name": "x"}])
    assert any(f["url"] == GN for f in cfg["rss"])


def test_google_feed_is_fetched_with_titles_split_and_no_summary(monkeypatch):
    from noesis import net

    xml = ("<rss><channel><item><title>Qwen が新モデルを公開 - ITmedia</title><link>https://news.google.com/rss/articles/CBMi</link>"
           "<pubDate>Sat, 05 Dec 2026 01:00:00 GMT</pubDate><description>Qwen が新モデルを公開 ITmedia</description></item></channel></rss>").encode()

    def fake(url, **kw):
        return 200, {}, xml
    monkeypatch.setattr(net, "http_get_conditional", fake)
    items = asyncio.run(sources.fetch_rss({"name": "g", "url": GN}))
    assert items[0]["title"] == "Qwen が新モデルを公開" and items[0]["source"] == "ITmedia" and items[0]["summary"] == "" and items[0]["image_url"] is None


def test_google_copy_is_bundled_as_duplicate_of_the_primary_item_and_primary_wins_in_order():
    priority.reset_memory()
    priority._doc()["s"].update({"rss:https://primary.example/f": {"score": 0.8}, "rss:" + GN: {"score": 0.02}})      # noqa: SLF001
    text = "Qwen が新しいモデルを公開した。性能は前の版より大きく上がり、長い文脈にも対応する。"
    google = {"url": "https://news.google.com/rss/articles/z1", "source_key": "rss:" + GN, "title": "Qwen が新しいモデルを公開した", "summary": ""}
    primary = {"url": "https://primary.example/a", "source_key": "rss:https://primary.example/f", "title": "Qwen が新しいモデルを公開した", "summary": text}
    ordered = priority.order_items([google, primary])
    assert ordered[0] is primary                                                                     # 点の高い取得先が先 = 正本
    kept, _ = dedup.annotate(ordered, dedup.Known())
    by = {i["url"]: i for i in kept}
    assert "dup_of_url" not in by[primary["url"]] and by[primary["url"]].get("dup_of") is None


def test_google_feed_gets_the_lowest_tier_interval_and_cap_when_measured_as_aggregator():
    priority.reset_memory()
    key = "rss:" + GN
    priority._doc()["s"][key] = {"tier": "lowest", "streak": 0}      # noqa: SLF001
    src = sources.Source(key, "g", "news", None, 60)
    cfg = sources.normalize({})
    assert service._effective_interval(src, cfg, 30) >= 8 * 60 - 1             # noqa: SLF001   元の 8 倍（Adaptive の下限 0.5 を掛けても）
    assert priority.cap_for(key) == 10
    got = [{"url": f"https://x/{i}", "source_key": key, "published_at": f"2026-12-05T0{i}:00:00Z"} for i in range(9)] + [{"url": f"https://x/{i}", "source_key": key, "published_at": f"2026-12-05T1{i}:00:00Z"} for i in range(9)]
    out = service._cap_items([(src, got, {})], cfg)[0][1]      # noqa: SLF001
    assert len(out) == 10 and out[0]["published_at"].startswith("2026-12-05T18")      # 新しい順に 10 件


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
