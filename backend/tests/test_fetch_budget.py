"""目的: 取得の 1 日の予算の数え方と、「止まった取得先」の診断の試験。外へ通信しない（net を模擬）。
  ①件数の予算は「新しく保存した記事の数」で数える（フィードが毎回載せ直す同じ項目を数えない）。通信量は 304 を除いた受信量
  ②GitHub の Release の API は ETag の条件付き（304 は本文なし・記事は空）で取り、上限（403）のときは Atom へ
  ③Release の取得が同じ物を取っている releases.atom は取らない（通信量が倍になり新着は 0 件のまま）
  ④診断: 「予算で見送ったため新着が無い」を「本当に止まった」と分ける・観測し始めたばかり（追加した日・週末の空）は止まったと言わない
根拠: 2026-11-29 本番の診断。feed の件数の予算 20,000 件が「読んだ項目 19,956 件」で尽き（新着は 1 日 約 800 件）、GitHub の通信量 50MB が毎日尽きて
Release の取得が 11/25 から止まり、「7 日新着なし」の 34 件（Release の Atom 14 件・arXiv 20 件）が止まったと誤って出ていた。
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone

import pytest

from qnapnewshub import connectors, diagnostics, net, polling, service, sources, writer
from qnapnewshub import db as news_db
from tests.conftest import CSRF_HEADERS

FEED = "https://a.test/feed.xml"
KEY = f"rss:{FEED}"


@pytest.fixture(autouse=True)
def isolated(client, tmp_path, monkeypatch):
    monkeypatch.setattr(sources, "_path", lambda: tmp_path / "news" / "sources.json")
    polling.reset_memory()
    connectors.reset_memory()
    service._last_fetch.clear()

    async def no_images(ids):
        return {"tried": 0, "found": 0, "logos": 0}

    async def no_after(saved):
        return {"gist": {"done": 0, "error": ""}, "prep": {"done": 0, "calls": 0, "error": ""}}
    monkeypatch.setattr(service.images, "fill", no_images)
    monkeypatch.setattr(service, "_after_save", no_after)
    yield
    polling.reset_memory()
    connectors.reset_memory()


def rss(urls: list[str]) -> bytes:
    body = "".join(f"<item><title>t {u}</title><link>{u}</link><guid>{u}</guid><description>d</description></item>" for u in urls)
    return f'<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>{body}</channel></rss>'.encode()


def test_item_budget_counts_new_articles_not_items_read(monkeypatch):
    """同じ項目を載せ直すフィードを何度取っても、件数の予算は新しい記事の分しか減らない。受信量は毎回数える。"""
    urls = [f"https://a.test/p{i}" for i in range(10)]
    monkeypatch.setattr(net, "http_get_conditional", lambda url, **kw: (200, {}, rss(urls)))
    sources.save_config({"rss": [{"name": "A", "url": FEED}]})
    asyncio.run(service.refresh(force=True, keys=[KEY]))
    first = dict(connectors.usage("feed"))
    assert first["items"] == 10 and first["requests"] == 1
    for _ in range(3):
        asyncio.run(service.refresh(force=True, keys=[KEY]))
    again = connectors.usage("feed")
    assert again["items"] == 10, "読んだ項目（毎回 10 件）ではなく新しい記事だけを数える"
    assert again["requests"] == 4
    monkeypatch.setattr(net, "http_get_conditional", lambda url, **kw: (200, {}, rss(urls + ["https://a.test/new"])))
    asyncio.run(service.refresh(force=True, keys=[KEY]))
    assert connectors.usage("feed")["items"] == 11


def test_default_budgets_fit_measured_load():
    """既定の予算は実測（新着 1 日 約 830 件・初回の一括追加 約 10,000 件・GitHub の初回 約 50MB）を超えて動けること。"""
    feed, gh = connectors.SPECS["feed"], connectors.SPECS["github"]
    assert feed.daily_items >= 10_000 and feed.daily_mb >= 500
    assert gh.daily_mb >= 200 and gh.daily_items >= 2000


def test_release_atom_duplicating_release_fetch_is_not_fetched():
    """github:owner/name（入）が同じ Release を取っているので、その releases.atom は取らない。Release の取得が無い・止めたときは取る。"""
    cfg = sources.load_config()
    cfg.update(github=["Org/Repo"], rss=[{"name": "dup", "url": "https://github.com/org/repo/releases.atom"}, {"name": "other", "url": "https://github.com/x/y/releases.atom"},
                                         {"name": "commits", "url": "https://github.com/org/repo/commits/main.atom"}])
    keys = {s.key for s in sources.build_sources(cfg)}
    assert "rss:https://github.com/org/repo/releases.atom" not in keys
    assert {"rss:https://github.com/x/y/releases.atom", "rss:https://github.com/org/repo/commits/main.atom", "github:Org/Repo"} <= keys
    cfg["disabled"] = ["github:Org/Repo"]
    assert "rss:https://github.com/org/repo/releases.atom" in {s.key for s in sources.build_sources(cfg)}


def test_github_release_api_is_conditional(monkeypatch):
    """Release の API は ETag を付けて取り、304 なら記事は空・変わらない印。200 なら新しい ETag を覚える。403 は Atom へ。"""
    seen: list[dict] = []
    row = [{"tag_name": "v1", "name": "v1", "html_url": "https://github.com/o/r/releases/tag/v1", "published_at": "2026-11-29T00:00:00Z", "body": "b"}]

    async def fake_get(url, **kw):
        seen.append(kw.get("headers") or {})
        if (kw.get("headers") or {}).get("If-None-Match") == '"e1"':
            return 304, {"etag": '"e1"'}, b""
        return 200, {"etag": '"e1"'}, json.dumps(row).encode()
    monkeypatch.setattr(net, "get", fake_get)
    meta = sources.FetchMeta()
    sources.FETCH_META.set(meta)
    items = asyncio.run(sources.fetch_github("o/r"))
    assert [i["url"] for i in items] == ["https://github.com/o/r/releases/tag/v1"] and meta.new_etag == '"e1"' and "If-None-Match" not in seen[0]
    meta2 = sources.FetchMeta(etag='"e1"')
    sources.FETCH_META.set(meta2)
    assert asyncio.run(sources.fetch_github("o/r")) == [] and meta2.not_modified and meta2.conditional and seen[1]["If-None-Match"] == '"e1"'

    async def limited(url, **kw):
        return 403, {}, b""
    monkeypatch.setattr(net, "get", limited)
    atom = b'<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom"><entry><title>v2</title><link href="https://github.com/o/r/releases/tag/v2"/><id>x2</id><updated>2026-11-29T00:00:00Z</updated></entry></feed>'
    monkeypatch.setattr(net, "http_get", lambda url, **kw: atom)
    sources.FETCH_META.set(sources.FetchMeta())
    assert [i["url"] for i in asyncio.run(sources.fetch_github("o/r"))] == ["https://github.com/o/r/releases/tag/v2"]


def _log(key: str, *, days_ago: float, skipped: str = "", count: int = 10, new: int = 0, n: int = 4):
    now = datetime.now(timezone.utc)
    writer.get().stage_fetchlog([{"source_key": key, "at": now - timedelta(days=days_ago, minutes=i), "ok": True, "status": 200 if not skipped else None, "count": 0 if skipped else count,
                                  "new": new, "ms": 5, "error": "", "skipped": skipped} for i in range(n)])


def _set_sources(admin_client, urls: list[str]) -> None:
    """取得先を設定する（記録を積む前に。先に記録を積むと、試験の管理者の session がまだ書かれず 401 になる）。"""
    pr = admin_client.put("/api/v1/news/sources", json={"rss": [{"name": u, "url": u} for u in urls]}, headers=CSRF_HEADERS)
    assert pr.status_code == 200, pr.text


def _diag(admin_client):
    writer.flush("test")
    r = admin_client.get("/api/v1/diagnostics")
    assert r.status_code == 200, r.text
    d = r.json()
    return d, {r["name"]: r for r in d["fetch"]["sources"]}


def test_diagnostics_separates_budget_blocked_from_stalled(admin_client):
    """予算で見送った取得先は「予算で止まった」（stalled に数えない・直し方は予算）。観測し始めたばかりの取得先は止まったと言わない。長く観測して新着が無いものは止まった。"""
    _set_sources(admin_client, ["https://b.test/budget", "https://b.test/new", "https://b.test/old"])
    budget_msg = "1 日の通信量の予算（50 MB）に達したため止めています"
    _log("rss:https://b.test/budget", days_ago=5, new=0)
    _log("rss:https://b.test/budget", days_ago=0.1, skipped=budget_msg, n=5)
    _log("rss:https://b.test/new", days_ago=0.1, count=0, n=4)       # 追加したばかり（週末の空）
    _log("rss:https://b.test/old", days_ago=5, new=0)
    _log("rss:https://b.test/old", days_ago=0.2, new=0)
    d, rows = _diag(admin_client)
    assert rows["https://b.test/budget"]["budget_blocked"] and not rows["https://b.test/budget"]["stalled"] and "予算" in rows["https://b.test/budget"]["budget_problems"][0]
    assert not rows["https://b.test/new"]["stalled"] and not rows["https://b.test/new"]["budget_blocked"]
    assert rows["https://b.test/old"]["stalled"] and not rows["https://b.test/old"]["budget_blocked"]
    assert d["fetch"]["stalled"] == 1 and d["fetch"]["budget_blocked"] == 1
    texts = [p["text"] for p in d["problems"]]
    assert any("予算の上限で見送った" in t and "不具合ではありません" in t for t in texts)


def test_diagnostics_skips_atom_covered_by_release_fetch(admin_client):
    """Release の取得が同じ物を取っている releases.atom は取っていないので、「新着なし」の対象にしない。"""
    key = "rss:https://github.com/o/r/releases.atom"
    _log(key, days_ago=5)
    _log(key, days_ago=0.2)
    admin_client.put("/api/v1/news/sources", json={"github": ["o/r"], "rss": [{"name": "Atom", "url": "https://github.com/o/r/releases.atom"}]}, headers=CSRF_HEADERS)
    writer.flush("test")
    d = admin_client.get("/api/v1/diagnostics").json()
    assert "Atom" not in {r["name"] for r in d["fetch"]["sources"]} and d["fetch"]["stalled"] == 0
