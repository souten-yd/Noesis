"""目的: arXiv の取り込み（2026-11-30 利用者「価値が高く・速く・容量を節約」）の試験。外へ通信しない（RSS・API は偽物。Atom は公式の API の説明に沿った最小の見本）。
  A 新着の全件: 上限が arXiv の RSS だけ外れる（ほかは 30 件のまま）／分野をまたぐ同じ論文は記事も論文の文書も 1 件／replace は既存の更新だけで新着にしない／先頭の定型は抜粋に入れず要旨は全文
  B 取りこぼしの補い: 30 時間以上空いた分野だけ API で補う・空いていなければ呼ばない・一度も取れていない分野は補わない・要求の間は 3 秒以上・結果は A と同じ形で ID の重複を除く
  C 言及された論文: 記事の題・URL・抜粋・本文に出た ID だけ取る・すでにある論文は取らず記事と結ぶだけ・1 日の上限・記事 → 論文の結びつき（document_links）
根拠: 利用者の指示（2026-11-30）・arXiv の API の利用規約（3 秒に 1 回・同時 1 接続）・AGENTS.md 絶対ルール 7（外の取得は関所だけ）。
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import aliased

from qnapnewshub import arxiv, conn_impl, connectors, db as news_db, polling, service, sources, store, writer
from qnapnewshub.db import Document, DocumentLink, NewsItem

UTC = timezone.utc
NOW = datetime.now(UTC)


@pytest.fixture(autouse=True)
def fresh(isolated_data, monkeypatch):
    connectors.reset_memory()
    polling.reset_memory()
    sleeps: list[float] = []

    async def nosleep(s):
        sleeps.append(s)

    monkeypatch.setattr(connectors, "_sleep", nosleep)
    monkeypatch.setattr(conn_impl, "_arxiv_api_lock", None)
    yield sleeps
    connectors.reset_memory()
    polling.reset_memory()


def rss(entries: list[tuple[str, str, str]], cat="cs.CL") -> bytes:
    """rss.arxiv.org の形の最小の見本。entries: [(ID＋版, Announce Type, 題)]。"""
    items = "".join(f"<item><title>{t}</title><link>https://arxiv.org/abs/{i.split('v')[0]}</link>"
                    f"<description>arXiv:{i} Announce Type: {a} \nAbstract: Abstract of {t}.</description><guid isPermaLink=\"false\">oai:arXiv.org:{i}</guid>"
                    f"<pubDate>Mon, 30 Nov 2026 00:00:00 -0500</pubDate></item>" for i, a, t in entries)
    return f'<?xml version="1.0"?><rss version="2.0"><channel><title>arXiv {cat}</title>{items}</channel></rss>'.encode()


def atom(entries: list[tuple[str, str, str]]) -> bytes:
    """export.arxiv.org/api/query の形の最小の見本（公式の説明に沿う）。entries: [(ID＋版, 投稿日, 題)]。"""
    body = "".join(f"<entry><id>http://arxiv.org/abs/{i}</id><updated>{d}</updated><published>{d}</published><title>{t}</title><summary>  Summary of {t}.\n</summary>"
                   f"<author><name>A One</name></author><arxiv:primary_category xmlns:arxiv=\"http://arxiv.org/schemas/atom\" term=\"cs.CL\"/><category term=\"cs.CL\"/></entry>" for i, d, t in entries)
    return f'<?xml version="1.0" encoding="UTF-8"?><feed xmlns="http://www.w3.org/2005/Atom"><title>query</title>{body}</feed>'.encode()


def fake_api(responses: list[bytes], calls: list):
    async def _http(url, *, params, headers, accept, max_bytes):
        calls.append({"url": url, "params": params})
        assert url.startswith("https://export.arxiv.org/api/query")
        return 200, {}, responses.pop(0) if responses else atom([])

    return _http


def papers() -> list[Document]:
    with news_db.session() as db:
        return list(db.scalars(select(Document).where(Document.kind == "paper").order_by(Document.id)))


# ---- A ----

def test_cap_lifted_only_for_arxiv_feed():
    """上限は arXiv の RSS だけ外れる（1 取得先 ARXIV の安全の上限まで）。ほかの RSS は 30 件のまま。先頭の定型は抜粋から除き、種類と要旨は別に持つ。"""
    many = rss([(f"2611.{n:05d}v1", "new", f"T{n}") for n in range(100)])
    got = sources.parse_feed(many, url="https://rss.arxiv.org/rss/cs.CL", name="arXiv cs.CL")
    assert len(got) == 100 and got[0]["announce"] == "new" and got[0]["abstract"].startswith("Abstract of T0")
    assert not got[0]["summary"].startswith("arXiv:") and "Announce Type" not in got[0]["summary"]
    other = sources.parse_feed(many, url="https://example.test/feed", name="x")
    assert len(other) == sources.MAX_PER_SOURCE == 30


def test_same_paper_in_many_categories_is_one_article_and_one_document():
    """分野をまたいで載る同じ論文は、記事も論文の文書も arXiv ID で 1 件。別の取得先から先に別の分野で保存済みでも、記事は 1 行のまま（同じ URL）。"""
    a = sources.parse_feed(rss([("2611.00001v1", "new", "Shared"), ("2611.00002v1", "new", "OnlyA")]), url="https://rss.arxiv.org/rss/cs.CL", name="arXiv cs.CL")
    b = sources.parse_feed(rss([("2611.00001v1", "cross", "Shared")]), url="https://rss.arxiv.org/rss/cs.AI", name="arXiv cs.AI")
    items, paper_items, stats = arxiv.merge_feed_items(a + b)
    assert [i["arxiv_id"] for i in items] == ["2611.00001", "2611.00002"] and stats["same_id"] == 1 and len(paper_items) == 2
    service._save(items)      # noqa: SLF001
    assert conn_impl.stage_arxiv_papers(paper_items) == 2
    # 次の取得（別の分野の側に載った同じ論文）は、記事の更新だけ・文書は増えない
    again, again_papers, _ = arxiv.merge_feed_items(b)
    service._save(again)      # noqa: SLF001
    conn_impl.stage_arxiv_papers(again_papers)
    writer.flush("t")
    with news_db.session() as db:
        assert db.scalar(select(func.count(NewsItem.id))) == 2
    assert len(papers()) == 2 and papers()[0].abstract.startswith("Abstract of Shared")


def test_replace_updates_existing_only():
    """replace・replace-cross は版の更新: 記事・論文の文書がすでにあれば更新（版が上がる）、無ければ新しい記事にも文書にもしない。"""
    first = sources.parse_feed(rss([("2611.00010v1", "new", "Old paper")]), url="https://rss.arxiv.org/rss/cs.CL", name="a")
    items, pitems, _ = arxiv.merge_feed_items(first)
    service._save(items)      # noqa: SLF001
    conn_impl.stage_arxiv_papers(pitems)
    writer.flush("t")
    rep = sources.parse_feed(rss([("2611.00010v2", "replace", "Old paper"), ("2511.99999v3", "replace-cross", "Never seen")]), url="https://rss.arxiv.org/rss/cs.CL", name="a")
    items, pitems, stats = arxiv.merge_feed_items(rep)
    assert [i["arxiv_id"] for i in items] == ["2611.00010"] and [i["arxiv_id"] for i in pitems] == ["2611.00010"]
    assert stats["replace_updated"] == 1 and stats["replace_skipped"] == 1
    service._save(items)      # noqa: SLF001
    conn_impl.stage_arxiv_papers(pitems)
    writer.flush("t")
    with news_db.session() as db:
        assert db.scalar(select(func.count(NewsItem.id))) == 1
    assert len(papers()) == 1 and papers()[0].version == "v2"


# ---- B ----

KEYS = ["rss:https://rss.arxiv.org/rss/cs.CL", "rss:https://rss.arxiv.org/rss/cs.AI+cs.LG"]


def mark_ok(key: str, hours_ago: float):
    polling.record(key, base=1440, fixed=False, ok=True, now=NOW.timestamp() - hours_ago * 3600)


def run_api(monkeypatch, responses, **kw):
    calls: list = []
    monkeypatch.setattr(connectors, "_http", fake_api(responses, calls))
    cfg = connectors.load()
    cfg["connectors"]["arxiv_api"]["enabled"] = True
    connectors.save(cfg)
    res = asyncio.run(connectors.run_one("arxiv_api", listing_keys=KEYS, now=NOW.timestamp(), **kw))
    writer.flush("t")
    return res, calls


def test_gap_fill_only_stale_categories_and_never_for_unfetched(monkeypatch):
    """30 時間以上空いた分野だけ API で補う（cs.CL）。空いていない分野（cs.AI・cs.LG）・一度も取れていない分野は呼ばない。"""
    mark_ok(KEYS[0], 50)
    mark_ok(KEYS[1], 5)
    old = (NOW - timedelta(days=5)).strftime("%Y-%m-%dT%H:%M:%SZ")      # 空き（50 時間 + 1 日）より前: 補わない
    new = (NOW - timedelta(hours=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    res, calls = run_api(monkeypatch, [atom([("2611.00020v1", new, "Missed"), ("2611.00021v2", old, "Too old")])])
    assert res["ran"] and not res["error"] and len(calls) == 1
    assert calls[0]["params"]["search_query"] == "cat:cs.CL" and calls[0]["params"]["sortBy"] == "submittedDate" and calls[0]["params"]["max_results"] == 200
    assert [d.ident for d in papers()] == ["arxiv:2611.00020"] and papers()[0].version == "v1" and papers()[0].abstract.startswith("Summary of Missed")
    with news_db.session() as db:      # A と同じ形の記事（分野の取得先の source_key）も 1 件
        row = db.scalar(select(NewsItem))
        assert row.url == "https://arxiv.org/abs/2611.00020" and row.source_key == KEYS[0]
    res2, calls2 = run_api(monkeypatch, [])      # 補ったので、すぐ次はもう呼ばない（空きが無い）
    assert calls2 == []


def test_gap_not_called_without_gap_or_history(monkeypatch):
    mark_ok(KEYS[0], 29)
    res, calls = run_api(monkeypatch, [])
    assert calls == [] and papers() == []      # 29 時間・もう一方は一度も取れていない（過去の一括取得はしない）


def test_api_requests_are_spaced_by_three_seconds(monkeypatch, fresh):
    """要求の間は 3 秒以上・同時 1 本: connector の間隔（min_gap）が 3 秒で、要求ごとの間にそれだけ待つ。2 ページ目へ進むのは 1 ページ目が満杯のときだけ。"""
    assert connectors.SPECS["arxiv_api"].min_gap >= 3.0
    mark_ok(KEYS[0], 50)
    stamp = (NOW - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    full = atom([(f"2611.{30000 + n}v1", stamp, f"P{n}") for n in range(200)])
    res, calls = run_api(monkeypatch, [full, atom([("2611.40000v1", stamp, "last")])])
    assert [c["params"]["start"] for c in calls] == [0, 200]
    assert len(fresh) == 1 and fresh[0] > 2.5      # 要求の間に待ちが 1 回（模擬の時間は進まないので、ほぼ 3 秒）
    assert len(papers()) == 201


# ---- C ----

def test_find_ids_forms():
    """URL（abs・pdf・html）と "arXiv:ID"（旧形式も）。月の合わない数字・版つきは正規化して重複を除く。"""
    text = ("see https://arxiv.org/abs/2501.01234v2 and arxiv.org/pdf/2501.01234.pdf, also arXiv:2502.00001 and arXiv:hep-th/9901001; "
            "not 2513.00001, not arxiv.org/abs/12.5, version 2501.99999")
    assert arxiv.find_ids(text) == ["2501.01234", "2502.00001", "hep-th/9901001"]


def mention_article(n: int, **fields) -> int:
    base = {"kind": "news", "source": "HN", "source_key": f"hn{n}", "title": f"Story {n}", "url": f"https://news{n}.test/a", "summary": "", "published": NOW}
    base.update(fields)
    store.stage_items([sources.make_item(**base)])
    writer.flush("t")
    with news_db.session() as db:
        return db.scalar(select(NewsItem.id).where(NewsItem.url == base["url"]))


def test_mentions_fetch_only_missing_and_link(monkeypatch):
    """記事に出た ID のうち論文の文書が無いものだけ id_list で取る（すでにあるものは取らず、記事と結ぶだけ）。記事 → 論文は document_links の cites。
    arXiv の RSS の記事自身・存在しない ID（API が返さない）は結ばず、同じ ID を二度は問い合わせない。"""
    with news_db.session() as db:      # すでにある論文
        from qnapnewshub import docstore

        docstore.upsert(db, {"kind": "paper", "ids": {"arxiv": "2611.00101"}, "title": "Known", "tier": 1})
        db.commit()
    mention_article(1, title="LLM paper arXiv:2611.00100 is out")
    mention_article(2, url="https://arxiv.org/abs/2611.00101", title="HN: Known paper")
    mention_article(3, summary="Cites arxiv.org/abs/2611.99999 which does not exist")
    mention_article(4, source_key="rss:https://rss.arxiv.org/rss/cs.CL", url="https://arxiv.org/abs/2611.00102", title="arXiv:2611.00103 self")
    stamp = NOW.strftime("%Y-%m-%dT%H:%M:%SZ")
    res, calls = run_api(monkeypatch, [atom([("2611.00100v1", stamp, "Mentioned")])])
    assert len(calls) == 1 and set(calls[0]["params"]["id_list"].split(",")) == {"2611.00100", "2611.99999"}      # 既にある 00101 と RSS の記事は問い合わせない
    ids = {d.ident for d in papers()}
    assert ids == {"arxiv:2611.00100", "arxiv:2611.00101"}
    with news_db.session() as db:
        src = aliased(Document)
        dst = aliased(Document)
        links = {(s_url, d_ident, t) for s_url, d_ident, t in db.execute(
            select(src.url, dst.ident, DocumentLink.type).join(src, src.id == DocumentLink.src_id).join(dst, dst.id == DocumentLink.dst_id))}
    assert links == {("https://news1.test/a", "arxiv:2611.00100", "cites"), ("https://arxiv.org/abs/2611.00101", "arxiv:2611.00101", "cites")}
    res2, calls2 = run_api(monkeypatch, [])      # 続きの記事が無い・存在しない ID は覚えている → 問い合わせない
    assert calls2 == []


def test_mention_daily_cap_and_batches(monkeypatch):
    """1 日の上限（設定 mention_daily）を超えて取らない。1 回の問い合わせは 50 件まで。超えた分は読んだ位置を進めず次の回へ。"""
    cfg = connectors.load()
    cfg["connectors"]["arxiv_api"]["settings"].update(mention_daily=60)
    connectors.save(cfg)
    ids = [f"2611.{50000 + n}" for n in range(80)]
    for n in range(0, 80, 10):
        mention_article(100 + n, summary=" ".join(f"arXiv:{i}" for i in ids[n:n + 10]))
    stamp = NOW.strftime("%Y-%m-%dT%H:%M:%SZ")
    responses = [atom([(f"{i}v1", stamp, f"P{i}") for i in ids[:50]]), atom([(f"{i}v1", stamp, f"P{i}") for i in ids[50:60]])]
    res, calls = run_api(monkeypatch, responses)
    assert [len(c["params"]["id_list"].split(",")) for c in calls] == [50, 10] and len(papers()) == 60
    res2, calls2 = run_api(monkeypatch, [])      # 同じ日の残りは 0 件 → 問い合わせない
    assert calls2 == [] and connectors.state("arxiv_api")["mention_n"] == 60


def test_body_mentions_are_scanned(monkeypatch):
    """抜粋に無くても、取り出した本文（news_body）に出た ID を拾う。"""
    from qnapnewshub import ztext
    from qnapnewshub.db import NewsBody

    aid = mention_article(7, title="No id here")
    with news_db.session() as db:
        db.add(NewsBody(item_id=aid, state=1, body=ztext.pack("... as in arXiv:2611.00700 ..."), raw_len=30, at=NOW.replace(tzinfo=None)))
        db.commit()
    stamp = NOW.strftime("%Y-%m-%dT%H:%M:%SZ")
    res, calls = run_api(monkeypatch, [atom([("2611.00700v1", stamp, "FromBody")])])
    assert len(calls) == 1 and [d.ident for d in papers()] == ["arxiv:2611.00700"]


def test_atom_rejects_dtd():
    """Atom の応答に DTD・実体の宣言があれば読まない（XML の攻撃への備え）。"""
    with pytest.raises(ValueError):
        arxiv.parse_atom(b'<?xml version="1.0"?><!DOCTYPE feed [<!ENTITY x "y">]><feed xmlns="http://www.w3.org/2005/Atom"></feed>')
