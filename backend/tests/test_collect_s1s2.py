"""目的: 情報収集の強化（S1 漏斗の計測・S2 Sitemap の自動発見と差分・礼儀の自動調整・GDELT の関心からの問い・OpenAlex の鍵）の試験。外へ通信しない（connectors._http・bodies._http・net の下を模擬）。
  ①漏斗: 発見→落とした（理由つき）→保存を取得先・connector ごと・日ごとに数え、診断に出る。本文の成否・下ごしらえ・抽出も数える。③差分で新規 0 の connector を診断が案内する
  ②Sitemap: robots.txt の Sitemap 行と既定の場所から発見・index をたどる（深さ・件数の上限）・前回との差分だけ出す・News sitemap の題と日時・robots.txt を守る
  ③礼儀: AutoThrottle の式（遅いと広げ、速いと縮め、200 以外は縮めない）・429/503 は Retry-After を守って退く（長いときは送らずに断る）・Crawl-delay は下限
  ④GDELT: チャンネルとウォッチ（公開の物だけ）から問いを作る・上限 ⑤OpenAlex は鍵が無いと入にできない・鍵の案内が返る。
根拠: 利用者の方針（2026-11-30）・調査 ~/ControlDeck-評価/2026-11-29-情報収集と知識ベースの強化の調査.md の 1.4・2.2・2.5・3.2・AGENTS.md 絶対ルール 7（robots.txt を守る）。
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone

import pytest

from qnapnewshub import bodies, conn_impl, conn_v08, connectors, dedup, funnel, net, politeness, service, sitemap_discover as sd, writer
from tests.test_connectors import docs_in_db, enable, fake, run

UTC = timezone.utc


@pytest.fixture(autouse=True)
def fresh(isolated_data, monkeypatch):
    connectors.reset_memory()
    funnel.reset_memory()
    bodies._robots.clear()  # noqa: SLF001
    bodies._deferred.clear()  # noqa: SLF001

    async def nosleep(_s):
        return None

    monkeypatch.setattr(connectors, "_sleep", nosleep)
    yield
    connectors.reset_memory()
    funnel.reset_memory()


# ---- ① 漏斗 ----

def item(url: str, key: str = "rss:https://a.test/feed", **kw) -> dict:
    return {"kind": "news", "source": "A", "source_key": key, "title": kw.get("title", "題 " + url), "url": url, "summary": kw.get("summary", "抜粋"), "published_at": datetime.now(UTC), "guid": kw.get("guid", "")}


def test_funnel_counts_found_dropped_saved_per_source_and_connector():
    """service._save が、発見・落とした（同じ回の同じ URL・すでに保存済み）・保存を取得先ごとに数え、connector ごとにも足される。"""
    first = [item("https://a.test/1"), item("https://a.test/2"), item("https://a.test/2")]
    service._save(first)  # noqa: SLF001
    writer.flush("t")
    service._save([item("https://a.test/1"), item("https://a.test/3")])  # noqa: SLF001
    sm = funnel.summary()
    t = sm["today"]
    assert t["found"] == 5 and t["saved"] == 3 and t["dropped"] == 2      # 1 回目: 3 発見・1 重複・2 保存 / 2 回目: 2 発見・1 保存済み・1 保存
    assert t["reasons"]["dropped:same_batch"] == 1 and t["reasons"]["dropped:already_stored"] == 1
    assert t["found"] == t["dropped"] + t["saved"]      # 段の勘定が合う
    assert sm["connectors"][0]["id"] == "feed" and sm["sources"][0]["key"] == "rss:https://a.test/feed" and sm["sources"][0]["found"] == 5
    assert "発見 5" in funnel.one_line(sm)


def test_funnel_connector_run_counts_budget_and_apply(monkeypatch):
    """connector の取得: 発見・予算で落とした・保存（新規と既存）・Metric。"""
    rows = {"https://api.github.com/": (200, {}, {"items": [{"full_name": f"o/r{i}", "html_url": f"https://github.com/o/r{i}", "description": "x", "stargazers_count": 100 + i, "topics": [], "created_at": "2026-11-20T00:00:00Z", "id": i} for i in range(3)]})}
    monkeypatch.setattr(connectors, "_http", fake(rows))
    enable("github_discover", daily_items=2)
    cfg = connectors.load()
    cfg["connectors"]["github_discover"]["settings"].update(topics=["llm"], watch_stars=False)
    connectors.save(cfg)
    run(connectors.run_one("github_discover", manual=True))
    writer.flush("t")
    t = funnel.summary()["connectors"]
    row = next(c for c in t if c["id"] == "github_discover")
    assert row["found"] == 3 and row["reasons"].get("dropped:budget", 0) >= 1 and row["saved"] == len([d for d in docs_in_db()])


def test_funnel_body_and_prep_stages_and_flag(monkeypatch):
    """本文の成否（理由つき）・下ごしらえ・抽出を数える。7 日で十分に見つけたのに保存が 0 の connector は診断が案内する。"""
    funnel.note("body_ok", "rss:https://a.test/feed", 2)
    funnel.note("body_fail", "rss:https://a.test/feed", 1, "paywall")
    funnel.note("prepped", "rss:https://a.test/feed", 2)
    funnel.note("extracted", "rss:https://a.test/feed", 1)
    t = funnel.summary()["today"]
    assert (t["body_ok"], t["body_fail"], t["prepped"], t["extracted"]) == (2, 1, 2, 1) and t["reasons"]["body_fail:paywall"] == 1
    funnel.note("found", "gdelt", 30, cid="gdelt")
    sm = funnel.summary()
    assert funnel.flag_no_new(sm) == []      # 観測が 1 日だけなので言わない
    days = funnel._days()  # noqa: SLF001
    for i in (1, 2):
        d = (datetime.now(UTC) - timedelta(days=i)).strftime("%Y-%m-%d")
        days[d] = {"c": {"gdelt": {"found": 10, "dropped": 10}}, "s": {}}
    assert [r["id"] for r in funnel.flag_no_new(funnel.summary())] == ["gdelt"]


def test_funnel_persists_and_caps_sources(isolated_data):
    """メモリが正で、まとめ書きのときファイルへ。取得先ごとは 1 日 300 件まで（あふれは「(その他)」）。"""
    for i in range(funnel.MAX_SOURCES + 5):
        funnel.note("found", f"rss:https://h{i}.test/f", 1)
    writer.flush("t")
    raw = json.loads(funnel._path().read_text())  # noqa: SLF001
    day = raw["days"][funnel.today()]
    assert len(day["s"]) == funnel.MAX_SOURCES + 1 and day["s"][funnel.OTHER]["found"] == 5
    funnel.reset_memory()
    assert funnel.summary()["today"]["found"] == funnel.MAX_SOURCES + 5


def test_diagnostics_has_funnel_section(admin_client):
    """診断に「収集の漏斗」が出る（普段は 1 行・詳細は表）。"""
    funnel.note("found", "rss:https://a.test/f", 3)
    d = admin_client.get("/api/v1/diagnostics").json()
    assert d["funnel"]["line"].startswith("発見 3") and d["funnel"]["labels"]["stages"]["found"] == "発見"


def test_dedup_on_drop_reports_each_reason():
    """dedup.annotate の on_drop が、捨てた理由を 1 件ずつ返す（取得先ごとの数えの元）。"""
    got = []
    known = dedup.Known()
    items = [item("https://a.test/x", guid="g1"), item("https://a.test/x", guid="g1")]
    dedup.annotate(items, known, on_drop=lambda it, why: got.append(why))
    assert got == ["same_batch"]


# ---- ② Sitemap ----

NEWS = """<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" xmlns:news="http://www.google.com/schemas/sitemap-news/0.9">
<url><loc>https://n.example.test/a1</loc><news:news><news:publication_date>2026-11-29T10:00:00Z</news:publication_date><news:title>見出し A</news:title></news:news></url>
<url><loc>https://n.example.test/a2</loc><lastmod>2026-11-28</lastmod></url></urlset>""".encode()
INDEX = b"""<?xml version="1.0"?><sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
<sitemap><loc>https://n.example.test/posts-1.xml</loc><lastmod>2026-11-29</lastmod></sitemap>
<sitemap><loc>https://other.test/posts-2.xml</loc><lastmod>2026-11-29</lastmod></sitemap></sitemapindex>"""


def posts(*urls_dates):
    body = "".join(f"<url><loc>{u}</loc><lastmod>{d}</lastmod></url>" for u, d in urls_dates)
    return f'<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{body}</urlset>'.encode()


def test_parse_rich_reads_news_sitemap_and_rejects_dtd():
    kind, rows = sd.parse_rich(NEWS)
    assert kind == "urlset" and rows[0]["title"] == "見出し A" and rows[0]["pub"].startswith("2026-11-29") and rows[1]["lastmod"] == "2026-11-28"
    with pytest.raises(ValueError):
        sd.parse_rich(b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "b">]><urlset></urlset>')
    assert conn_impl.parse_sitemap(NEWS)[0] == "urlset"      # 既存の読みは変えていない


def test_select_new_diff_rules():
    """差分: 前に出した物は出さない・前回の最大の日時より猶予（2 日）より古い物は出さない・日時の無い物は前に出していなければ出す。"""
    rows = [{"loc": "https://n.test/new", "lastmod": "2026-11-29", "title": "", "pub": ""}, {"loc": "https://n.test/old", "lastmod": "2026-10-01", "title": "", "pub": ""},
            {"loc": "https://n.test/nodate", "lastmod": "", "title": "", "pub": ""}]
    st: dict = {}
    first = sd.select_new(rows, st)
    assert len(first) == 3      # 初回は全部
    sd.remember(st, first[:1])
    assert st["hw"] == "2026-11-29T00:00:00Z"
    again = sd.select_new(rows, st)
    assert [r["loc"] for r in again] == ["https://n.test/nodate"]      # new は出した・old は古すぎる
    rows.append({"loc": "https://n.test/new", "lastmod": "2026-11-30", "title": "", "pub": ""})      # 同じ URL の更新（lastmod が変わった）
    assert "2026-11-30" in [r["lastmod"] for r in sd.select_new(rows, st)]


def sitemap_env(monkeypatch, routes: dict, robots: bytes = b"User-agent: *\nAllow: /\n"):
    calls: list = []

    async def b_http(url, *, max_bytes, accept):
        if url.endswith("/robots.txt"):
            return 200, {}, robots
        raise AssertionError(url)

    monkeypatch.setattr(bodies, "_http", b_http)
    monkeypatch.setattr(connectors, "_http", fake(routes, calls))
    return calls


def test_sitemap_autodiscovery_from_robots_and_index_with_diff(monkeypatch):
    """トップの URL だけ登録 → robots.txt の Sitemap 行の index をたどる（別ホストの子は無視）→ 2 回目は新しい URL だけ・同じ lastmod の子は取り直さない。"""
    robots = b"User-agent: *\nDisallow: /private/\nSitemap: https://n.example.test/sitemap-index.xml\nSitemap: https://evil.test/s.xml\n"
    state = {"posts": posts(("https://n.example.test/p1", "2026-11-28"), ("https://n.example.test/private/x", "2026-11-28"))}

    async def http(url, *, params, headers, accept, max_bytes):
        if url.endswith("/sitemap-index.xml"):
            return 200, {}, INDEX
        if url.endswith("/posts-1.xml"):
            return 200, {}, state["posts"]
        return 404, {}, b""

    calls: list = []

    async def spy(url, **kw):
        calls.append(url)
        return await http(url, **kw)

    async def b_http(url, *, max_bytes, accept):
        return 200, {}, robots

    monkeypatch.setattr(bodies, "_http", b_http)
    monkeypatch.setattr(connectors, "_http", spy)
    enable("sitemap")
    cfg = connectors.load()
    cfg["connectors"]["sitemap"]["settings"]["sites"] = [{"name": "N", "url": "https://n.example.test/"}]
    connectors.save(cfg)
    res = run(connectors.run_one("sitemap"))
    assert res["count"] == 1 and "robots.txt で除いた URL 1 件" in res["note"] and "新しい・更新された URL 1 件" in res["note"]
    assert "https://evil.test/s.xml" not in calls and "https://other.test/posts-2.xml" not in calls
    first_calls = len(calls)
    state["posts"] = posts(("https://n.example.test/p1", "2026-11-28"), ("https://n.example.test/p2", "2026-11-30"))
    connectors.state("sitemap")["last_run_at"] = 0
    # 子の lastmod が前回と同じ → 子は取り直さない（index だけ取る）。新しい URL は出ない
    res2 = run(connectors.run_one("sitemap"))
    assert res2["count"] == 0 and "取り直さない" in res2["note"] and len(calls) - first_calls == 1
    # index の lastmod が進んだら子を取り、新しい URL（p2）だけが出る
    index2 = INDEX.replace(b"2026-11-29", b"2026-11-30")

    async def http2(url, **kw):
        return (200, {}, index2) if url.endswith("/sitemap-index.xml") else await http(url, **kw)

    monkeypatch.setattr(connectors, "_http", lambda url, **kw: http2(url, **kw))
    res3 = run(connectors.run_one("sitemap"))
    assert res3["count"] == 1
    writer.flush("t")
    assert sorted(d.url for d in docs_in_db()) == ["https://n.example.test/p1", "https://n.example.test/p2"]


def test_sitemap_default_locations_news_title_and_limits(monkeypatch):
    """robots.txt に Sitemap 行が無ければ既定の場所（/sitemap.xml → /sitemap_index.xml → /news-sitemap.xml）を試す。News sitemap の題・日時を使う。ファイル数に上限。"""
    calls = sitemap_env(monkeypatch, {"https://n.example.test/news-sitemap.xml": (200, {}, NEWS), "https://n.example.test/": (404, {}, b"")})
    enable("sitemap")
    cfg = connectors.load()
    cfg["connectors"]["sitemap"]["settings"]["sites"] = [{"name": "N", "url": "https://n.example.test/"}]
    connectors.save(cfg)
    res = run(connectors.run_one("sitemap"))
    assert res["count"] == 2
    assert [c["url"] for c in calls] == [f"https://n.example.test{p}" for p in sd.DEFAULT_PATHS]
    writer.flush("t")
    docs = {d.url: d for d in docs_in_db()}
    assert docs["https://n.example.test/a1"].title == "見出し A" and docs["https://n.example.test/a1"].published_at.day == 29


def test_sitemap_file_limit(monkeypatch):
    """index が大量の子を持っても、1 サイト 1 回で取るのは MAX_FILES 本まで。"""
    kids = "".join(f"<sitemap><loc>https://n.example.test/k{i}.xml</loc><lastmod>2026-11-{i % 28 + 1:02d}</lastmod></sitemap>" for i in range(40))
    idx = f'<?xml version="1.0"?><sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{kids}</sitemapindex>'.encode()
    calls = sitemap_env(monkeypatch, {"https://n.example.test/sitemap.xml": (200, {}, idx), "https://n.example.test/k": (200, {}, posts(("https://n.example.test/z", "2026-11-20"))),
                                      "https://n.example.test/": (404, {}, b"")})
    enable("sitemap")
    cfg = connectors.load()
    cfg["connectors"]["sitemap"]["settings"]["sites"] = [{"name": "N", "url": "https://n.example.test/"}]
    connectors.save(cfg)
    run(connectors.run_one("sitemap"))
    assert len(calls) <= sd.MAX_FILES


def test_sitemap_suggestions_and_probe_api(admin_client, monkeypatch):
    """登録済みの取得先のドメインから候補を出す（通信しない・API 系の取得先は除く・入れ済みは除く）。「調べる」は robots.txt を守り文書を作らない。"""
    from qnapnewshub import sources

    cfg = sources.load_config()
    cfg["rss"] = [{"name": "A", "url": "https://a.example.test/feed"}, {"name": "A2", "url": "https://a.example.test/feed2"}]
    cfg["pages"] = [{"name": "B", "url": "https://b.example.test/list"}]
    sources.save_config(cfg)
    got = admin_client.get("/api/v1/connectors/sitemap/suggestions").json()["suggestions"]
    byd = {r["domain"]: r for r in got}
    assert byd["a.example.test"]["sources"] == 2 and byd["a.example.test"]["has_feed"] and not byd["b.example.test"]["has_feed"] and "github.com" not in byd
    calls = sitemap_env(monkeypatch, {"https://b.example.test/sitemap.xml": (200, {}, NEWS), "https://b.example.test/": (404, {}, b"")})
    r = admin_client.post("/api/v1/connectors/sitemap/probe", json={"url": "https://b.example.test/"}, headers={"X-Requested-With": "NewsHub"})
    assert r.status_code == 200 and r.json()["roots"][0]["urls"] == 2 and r.json()["roots"][0]["news"] is True
    assert docs_in_db() == []      # 調べるだけで文書は作らない
    bad = admin_client.post("/api/v1/connectors/sitemap/probe", json={"url": "http://b.example.test/"}, headers={"X-Requested-With": "NewsHub"})
    assert bad.status_code == 422


# ---- ③ 礼儀の自動調整 ----

def test_next_delay_autothrottle_formula():
    """AutoThrottle の式: 遅い応答で広げ、速い応答で半分ずつ縮め、下限・上限で切る。200 以外では縮めない。"""
    assert politeness.next_delay(1.0, 4.0, floor=0.5) == 4.0      # 遅い → 広がる
    assert politeness.next_delay(4.0, 0.2, floor=0.5) == pytest.approx(2.1)      # 速い → 半分ずつ
    assert politeness.next_delay(1.0, 0.0, floor=0.5) == 0.5      # 下限
    assert politeness.next_delay(1.0, 999, floor=0.5) == politeness.MAX_DELAY      # 上限
    assert politeness.next_delay(4.0, 0.2, floor=0.5, status=500) == 4.0      # 200 以外は縮めない


def test_retry_after_is_honored_and_long_waits_are_refused():
    """429・503 は Retry-After の間は送らない（短ければ待つ・長ければ送らずに HttpError）。無ければ間隔を倍にして退く。Crawl-delay は下限。"""
    politeness.reset()
    politeness.after("a.test", 0.1, 429, 20.0, now=100.0)
    waited = []

    async def spy(s):
        waited.append(s)

    politeness._sleep = spy  # noqa: SLF001
    try:
        run(politeness.before("a.test", now=101.0))
        assert 18 < waited[0] <= 19.5      # Retry-After の 20 秒まで待つ
        politeness.after("b.test", 0.1, 503, 600.0, now=100.0)
        with pytest.raises(politeness.Blocked) as ex:
            run(politeness.before("b.test", now=101.0))
        assert ex.value.remaining > 590
        politeness.after("c.test", 0.1, 429, None, now=100.0)      # Retry-After 無し: 間隔を倍にして、その間は送らない
        assert politeness._hosts["c.test"]["delay"] == 2.0 and politeness._hosts["c.test"]["blocked_until"] == 102.0  # noqa: SLF001
        politeness.set_crawl_delay("d.test", 10)
        assert politeness._hosts["d.test"]["delay"] == 10  # noqa: SLF001
        politeness.after("d.test", 0.05, 200, now=100.0)
        assert politeness._hosts["d.test"]["delay"] >= 10 / 2 and politeness.floor_of(politeness._hosts["d.test"]) == 10  # noqa: SLF001
    finally:
        politeness.reset()


def test_net_get_applies_throttle_and_blocked_becomes_http_error(monkeypatch):
    """net.get が、ホストごとの間隔を通り（応答時間を記録）、退いている間は HttpError(429, retry_after) で送らずに断る。"""
    politeness.reset()
    sent = []

    async def fake_read(client, method, url, **kw):
        sent.append(url)
        return 429, {"retry-after": "900"}, b""

    class Dummy:
        async def __aenter__(self):
            return None

        async def __aexit__(self, *a):
            return False

    monkeypatch.setattr(net, "_read", fake_read)
    monkeypatch.setattr(net.egress, "guarded_client", lambda **kw: Dummy())
    status, _, _ = run(net.get("https://t.example.test/x"))
    assert status == 429 and politeness.snapshot()[0]["throttled"] == 1
    with pytest.raises(net.HttpError) as ex:
        run(net.get("https://t.example.test/y"))
    assert ex.value.status == 429 and ex.value.retry_after > 800 and len(sent) == 1      # 2 回目は送っていない


def test_crawl_delay_is_read_from_robots(monkeypatch):
    """bodies._robots_for が robots.txt の Crawl-delay を politeness の下限へ渡す。"""
    politeness.reset()

    async def b_http(url, *, max_bytes, accept):
        return 200, {}, b"User-agent: *\nCrawl-delay: 7\n"

    monkeypatch.setattr(bodies, "_http", b_http)
    run(bodies._robots_for("https://cd.example.test/x"))  # noqa: SLF001
    assert politeness.floor_of(politeness._hosts["cd.example.test"]) == 7  # noqa: SLF001


# ---- ④ GDELT ----

def test_interest_queries_from_channels_and_watch():
    """関心から問いを作る: チャンネルごとに 1 問い（語を OR・空白の語は引用符・3 文字未満は除く）→ ウォッチ → 上限。重複は 1 つ。"""
    q = conn_v08.interest_queries([["llama.cpp", "GGUF", "Qwen 3", "AI"], ["特許", "知財"], ["llama.cpp", "GGUF", "Qwen 3", "AI"]], ["Anthropic", "OpenAI", "Meta", "AMD", "Intel"], 4)
    assert q[0] == '(llama.cpp OR GGUF OR "Qwen 3")' and q[1] == "(特許 OR 知財)" and len(q) == 4 and q[2].startswith("(Anthropic OR OpenAI OR Meta OR AMD)")
    assert len(conn_v08.interest_queries([["a" * 5]] * 3, [], 1)) == 1
    assert conn_v08.interest_queries([["ab"]], [], 5) == []      # 3 文字未満だけの問いは作らない


def test_gdelt_from_interests_uses_only_public_watch_and_respects_limit(monkeypatch, admin_client):
    """from_interests を入れると、チャンネルの語から問いを足す（上限つき）。ウォッチは公開の物だけ（機密の名前は外へ出さない）。"""
    sent = []

    async def http(url, *, params, headers, accept, max_bytes):
        sent.append(params["query"])
        return 200, {}, json.dumps({"articles": []}).encode()

    monkeypatch.setattr(connectors, "_http", http)
    monkeypatch.setattr(conn_v08, "_interest_inputs", lambda: ([["llama.cpp", "GGUF"], ["特許"], ["ROCm"]], ["公開の物"]))
    enable("gdelt")
    cfg = connectors.load()
    cfg["connectors"]["gdelt"]["settings"].update(queries=["ROCm"], from_interests=True, max_queries=2)
    connectors.save(cfg)
    res = run(connectors.run_one("gdelt", manual=True))
    assert sent == ["ROCm", "(llama.cpp OR GGUF)", "特許"] and "関心から 2 問い" in res["note"]


def test_interest_inputs_exclude_confidential_watch(admin_client):
    """外の GDELT へ出す問いの元（ウォッチ）は、公開（public）の物の名前だけ。機密の物の名前は出さない（自分のアイデアはローカルだけ）。"""
    from qnapnewshub import db as news_db, watch
    from qnapnewshub.db import Entity

    with news_db.session() as db:
        pub = Entity(key="publicthing", name="PublicThing", type="tech", sensitivity="public")
        sec = Entity(key="secretthing", name="SecretThing", type="tech", sensitivity="confidential")
        db.add_all([pub, sec])
        db.flush()
        watch.add(db, pub.id, ["public", "confidential"])
        watch.add(db, sec.id, ["public", "confidential"])
        db.commit()
    chans, names = conn_v08._interest_inputs()  # noqa: SLF001
    assert names == ["PublicThing"] and chans and all(isinstance(c, list) for c in chans)


def test_gdelt_interest_settings_validated():
    cfg = connectors.load()
    cfg["connectors"]["gdelt"]["settings"]["max_queries"] = 11
    with pytest.raises(connectors.ConnectorError):
        connectors.save(cfg)


# ---- ⑤ OpenAlex の鍵 ----

def test_openalex_requires_key_and_returns_help(admin_client):
    """OpenAlex は 2026-02 から鍵が必須: 鍵が無いと入にできず、鍵を入れると入にできる。画面へ作り方の案内（key_help）を返す。"""
    H = {"X-Requested-With": "NewsHub"}
    r = admin_client.put("/api/v1/connectors/openalex", json={"enabled": True}, headers=H)
    assert r.status_code == 422 and "鍵" in r.json()["detail"]
    row = next(c for c in admin_client.get("/api/v1/connectors").json()["connectors"] if c["id"] == "openalex")
    assert row["key_required"] and row["has_key_option"] and row["key_help"]["url"].startswith("https://")
    secret = "-".join(["oa", "test", "key", "12345"])
    assert admin_client.put("/api/v1/connectors/openalex/key", json={"value": secret}, headers=H).status_code == 200
    assert admin_client.put("/api/v1/connectors/openalex", json={"enabled": True}, headers=H).status_code == 200
    assert secret not in json.dumps(admin_client.get("/api/v1/connectors").json())
