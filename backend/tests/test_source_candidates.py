"""目的: 利用者の情報源の候補 CSV（433 件）から採った目録の追加分（パワエレ・航空・交わり）が、決まりの形を守っていることと、
候補を確かめる道具（tools/verify_candidates.py）が、記事の本文の有無・重複・有料の気配を測れることの試験。外へ通信しない。

根拠: 2026-12-04 利用者「Noesis の情報収集の源の候補として CSV が 2 つ届いた。有用な物を採用して」。
 決まり: 利用条件が未確認の物は既定で切（おすすめに入れない）／有料・購読制の媒体は入れない（AGENTS.md 絶対ルール 7）／robots.txt が断る物
 （news.google.com・export.arxiv.org）は入れない／取得の負荷（1 日の要求数）は QNAP の読み書きを増やしすぎない／記事は既存の parse_feed で読める形。
"""
from __future__ import annotations

import importlib.util
import re
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from noesis import presets, sources

NEW_GROUPS = ("power-electronics", "aerospace", "power-aero")
INTERVALS = {60, 120, 360, 720}
PAID_OR_DISALLOWED = ("flightglobal.com", "theaircurrent.com", "aviationweek.com", "news.google.com", "export.arxiv.org", "leehamnews.com", "bloomberg.com", "nikkei.com")


def _added():
    return [e for e in presets.CATALOG["items"] if e["group"] in NEW_GROUPS]


def test_added_items_shape_and_default_off_for_unconfirmed_terms():
    items = _added()
    assert 15 <= len(items) <= 40, "最初は控えめに（採った件数の見張り）"
    assert {e["group"] for e in items} == {"power-electronics", "aerospace"}
    assert any("power-aero" in e["also"] for e in items), "交わりのタグが付いた項目がある"
    for e in items:
        host = urlsplit(e["value"]).hostname or ""
        assert e["kind"] == "rss" and e["value"].startswith("https://")
        assert not any(host.endswith(h) for h in PAID_OR_DISALLOWED), e["value"]
        assert e["terms"] in ("org_release", "media_per_site")
        assert e["interval"] in INTERVALS
        assert e["recommended"] == (e["terms"] == "org_release"), "利用条件が未読の媒体はおすすめ（一括で入）に入れない"
        assert re.fullmatch(r"20\d\d-\d\d-\d\d", e["latest"]) and e["count"] >= 1
        assert (datetime.fromisoformat(e["verified"]) - datetime.fromisoformat(e["latest"])).days <= 90
    listing = presets.listing()
    assert {g["id"] for g in listing["groups"]} >= set(NEW_GROUPS)
    by = {p["id"]: p for p in listing["items"]}
    assert all(by[f"rss:{e['value']}"]["terms"] == e["terms"] for e in items)


def test_existing_feeds_get_the_new_group_tag_without_duplicates():
    ids = [p["id"] for p in presets.PRESETS]
    assert len(ids) == len(set(ids))
    se = next(p for p in presets.PRESETS if p["value"] == "https://semiengineering.com/feed/")
    assert se["group"] == "electronics" and "power-electronics" in se["also"]


def test_excluded_has_reasons_and_google_news_search_is_excluded():
    ours = [x for x in presets.EXCLUDED if x["group"] in NEW_GROUPS]
    assert len(ours) >= 20 and all(x["reason"] for x in ours)
    gn = [x for x in ours if "news.google.com" in x["value"]]
    assert gn and "robots" in gn[0]["reason"]
    assert not [e for e in _added() if "news.google.com" in e["value"]]


def test_request_load_of_added_items_is_small():
    per_day = sum(1440 / e["interval"] for e in _added())
    assert per_day <= 300, "追加分の 1 日の要求数（条件付き GET の 304 を含む）。QNAP の読み書きと回線を増やしすぎない"
    from noesis.connectors import SPECS
    assert per_day < SPECS["feed"].daily_items / 50


WP = b"""<?xml version="1.0"?><rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel><title>t</title>
<item><title>SiC MOSFET news</title><link>https://a.test/1</link><pubDate>Thu, 03 Dec 2026 10:00:00 +0000</pubDate><description>short</description>
<content:encoded><![CDATA[<p>%s</p>]]></content:encoded></item>
<item><title>SiC MOSFET news</title><link>https://a.test/1</link><pubDate>Wed, 02 Dec 2026 10:00:00 +0000</pubDate><description>Subscribe to read the rest</description></item>
</channel></rss>""" % (b"x" * 900)
RDF = """<?xml version="1.0" encoding="UTF-8"?><rdf:RDF xmlns="http://purl.org/rss/1.0/" xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" xmlns:dc="http://purl.org/dc/elements/1.1/">
<item rdf:about="https://b.test/1"><title>インバータの新製品</title><link>https://b.test/1</link><description>要約</description><dc:date>2026-12-04T09:00:00+09:00</dc:date></item></rdf:RDF>""".encode()


def _tool():
    path = Path(__file__).resolve().parents[1] / "tools" / "verify_candidates.py"
    spec = importlib.util.spec_from_file_location("verify_candidates", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_verify_tool_measures_fulltext_duplicates_paywall_and_language():
    tool = _tool()
    r = tool.analyse_feed(WP)
    assert r["count"] == 2 and r["has_fulltext"] == 1 and r["dup_title"] == 1 and r["dup_link"] == 1 and r["paywall_hits"] == 1
    assert r["latest"] == "2026-12-03" and r["oldest"] == "2026-12-02"
    j = tool.analyse_feed(RDF)
    assert j["lang_detected"] == "ja" and j["latest"] == "2026-12-04" and j["has_fulltext"] == 0


def test_candidate_feed_shapes_are_read_by_the_existing_parser():
    items = sources.parse_feed(WP, url="https://a.test/feed", name="A")
    assert items and items[0]["url"] == "https://a.test/1" and items[0]["title"] == "SiC MOSFET news"
    ja = sources.parse_feed(RDF, url="https://b.test/rdf", name="B")
    assert ja[0]["title"] == "インバータの新製品" and ja[0]["published_at"].year == 2026
