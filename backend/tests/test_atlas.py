"""目的: Knowledge Atlas の Noesis 側（体系の表・API・優先度・仕事 atlas.p2〜p5・読む順に依らない原文の API・設定）を、NDL へ出ずに確かめる。
  ①連携の鍵（ControlDeck）だけが読み書きできる ②分野 12 → 小分野 80 の木（件数つき）③この本を深く読む（pin）＝列の位置・取り消し④概念との結び: 引用がチャンクの原文に無ければ断る・冪等・概念の札・本の一覧
  ⑤状態（取り込みの帯）⑥ページの原文・画像の ?w=・cached_only・202 ⑦仕事 atlas.*: 段の条件・設定の深さ・既定の claim には出さない ⑧古い DB への移行・repl_log
  ⑨設定（深さ・分野・待ち）の検査と 1 件ごとの待ち。
根拠: 計画 docs/PLAN-knowledge-atlas.md §3.3・§4・§10、司令塔の追加の指示（2026-12-11: 読む順・状態・pin・原文・小分野・正規化）、AGENTS.md（連携の鍵・パスは resolve・秘密を出さない）。外へ通信しない。
"""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from noesis import atlas, atlas_priority, auth, conn_ndl, connectors, db as news_db, ndl_store, writer
from noesis.knowledge import access, pool
from tests import ndl_fixture as F
from tests.test_connectors import enable, fresh, run  # noqa: F401
from tests.test_ndl_connectors import books_docs, fake_ndl, meta_of  # noqa: F401

HEADER = F.head_rows()[0].split("\t")


@pytest.fixture(autouse=True)
def _clean(isolated_data):
    pool.close_all()
    atlas._stage_cache.update(at=0.0, map={})  # noqa: SLF001
    conn_ndl._inflight.clear()  # noqa: SLF001
    conn_ndl._page_last.clear()  # noqa: SLF001
    yield
    pool.close_all()


def book(pid: str, ndc: str, rights: str = "保護期間満了", title: str = "電気の本", year: str = "1935", **kw) -> str:
    row = dict(zip(HEADER, F.tsv_line(pid, title, ndc, rights=rights, w3c=year, **kw).split("\t")))
    d = conn_ndl.catalog_doc(row)
    writer.run("t", lambda: conn_ndl.write_catalog([d]))
    return f"ndl:{pid}"


def read_book(pid: str, ndc: str = "542", **kw) -> str:
    """P1 まで進めた本（見本の layouttext を本文にし、原本の ZIP を置き場へ）。"""
    ident = book(pid, ndc, **kw)
    z = F.layout_zip(pid)
    parsed = conn_ndl.parse_layout_zip(z)
    writer.run("t", lambda: conn_ndl.write_text(pid, "layout.zip", z, parsed, 1.5))
    return ident


def cd(client) -> TestClient:
    c = TestClient(client.app)
    c.headers.update({"Authorization": "Bearer " + auth.create_token(1, "cd", scope="link", sens="public")["token"]})
    return c


A = "/api/v1/atlas"


# ---- ① 権限 ----

def test_only_link_token_can_use_atlas_api(client):
    """連携の鍵（scope=link）だけ。未ログイン・管理者の session・読み取りのトークンは入れない。"""
    anon = TestClient(client.app)
    read = TestClient(client.app)
    read.headers.update({"Authorization": "Bearer " + auth.create_token(1, "r", scope="read")["token"]})
    paths = [("GET", f"{A}/taxonomy"), ("GET", f"{A}/status"), ("GET", f"{A}/suggest?q=a"), ("GET", f"{A}/books"), ("POST", "/api/v1/knowledge/demand"),
             ("POST", f"{A}/books/1/priority"), ("DELETE", f"{A}/books/1/priority"), ("GET", "/api/v1/knowledge/books/1/page/1/text"), ("GET", f"{A}/concepts/1/books"), ("GET", f"{A}/books/1/concepts")]
    for who in (anon, read):
        for method, path in paths:
            assert who.request(method, path, json={"idents": ["x"]} if method == "POST" else None).status_code in (401, 403), (method, path)
    assert client.get(f"{A}/taxonomy").status_code in (401, 403)      # session の管理者でも
    assert cd(client).get(f"{A}/taxonomy").status_code == 200


# ---- ② 体系 ----

def test_taxonomy_is_two_level_with_counts(client):
    """分野 12・小分野 80（parent_id）。小分野の記号の範囲は親の範囲の中。件数は books（書誌）・readable（本文を読める）。名前と説明は自分たちの言葉（NDC の表の文言を写さない）。"""
    book("1", "541.2")
    read_book("2", "542")
    book("3", "420", rights="許諾")
    t = cd(client).get(f"{A}/taxonomy?scheme=field").json()
    top = {n["code"]: n for n in t["nodes"]}
    assert len(top) == 12 and sum(len(n["children"]) for n in top.values()) == 80
    el = top["electrical"]
    assert el["books"] == 2 and el["readable"] == 1 and {c["parent_id"] for c in el["children"]} == {el["id"]}
    sub = {c["code"]: c for c in el["children"]}
    assert sub["electrical.circuits_measurement"]["books"] == 1 and sub["electrical.electric_machines"]["readable"] == 1 and top["physics"]["books"] == 1
    for f in atlas.FIELDS:
        assert f["label"] and f["desc"] and "日本十進分類" not in f["desc"]
    for p, k, label, desc, prefixes in atlas.SUBS:
        parent = next(f for f in atlas.FIELDS if f["code"] == p)
        assert label and desc and all(any(x.startswith(q) for q in parent["ndc"]) for x in prefixes), (p, k)
    assert cd(client).get(f"{A}/taxonomy?scheme=bad").status_code == 422
    n = cd(client).get(f"{A}/taxonomy?scheme=ndc").json()["nodes"]
    assert {x["code"] for x in n} >= {"541.2", "542"} and all(x["label"] == "" for x in n)      # 記号だけ（ラベルを持たない）


def test_books_listing_filters_pages_and_shows_status(client):
    for i in range(5):
        book(str(100 + i), "542", title=f"電気機械 {i}")
    read_book("200", "542")
    book("300", "420")
    c = cd(client)
    r = c.get(f"{A}/books?field=electrical&limit=3").json()
    assert len(r["items"]) == 3 and r["next_cursor"]
    r2 = c.get(f"{A}/books?field=electrical&limit=3&cursor={r['next_cursor']}").json()
    assert len(r2["items"]) == 3 and not {b["pid"] for b in r["items"]} & {b["pid"] for b in r2["items"]}
    sub = c.get(f"{A}/books?sub=electrical.electric_machines&limit=50").json()["items"]
    assert len(sub) == 6
    p1 = c.get(f"{A}/books?stage=P1").json()["items"]
    assert [b["pid"] for b in p1] == ["200"] and p1[0]["text_status"] == "ok" and p1[0]["koma_count"] == 2 and p1[0]["priority"] == 1.5
    q = {b["text_status"] for b in c.get(f"{A}/books?field=physics").json()["items"]}
    assert q == {"queued"}
    found = c.get(f"{A}/books?q=電機&field=electrical").json()["items"]
    assert found == [] or all("electrical" in b["fields"] for b in found)
    assert c.get(f"{A}/books?field=nope").status_code == 404 and c.get(f"{A}/books?stage=P9").status_code == 422


# ---- ③ この本を深く読む ----

def test_priority_pin_gives_queue_position_and_can_be_cancelled(client):
    """pin すると列の先頭（位置 1）。応答に列の位置。取り消せる。pin は優先度の式で最高。"""
    for i in range(4):
        book(str(10 + i), "542")
    c = cd(client)
    before = c.post(f"{A}/books/13/priority", json={"target": "P5"}).json()
    assert before["pinned"] is True and before["position"] == 1 and before["of"] == 4 and before["target"] == "P5"
    assert atlas_priority.ranked(("P0",), text_unset=True)[0]["pid"] == "13"
    off = c.delete(f"{A}/books/13/priority").json()
    assert off["pinned"] is False and off["position"] is not None
    assert c.post(f"{A}/books/999/priority", json={}).status_code == 404 and c.post(f"{A}/books/12/priority", json={"target": "P9"}).status_code == 422
    r = c.post("/api/v1/knowledge/demand", json={"idents": ["ndl:11", "ndl:11"], "source": "search"}).json()
    assert r["recorded"] == 1
    assert c.post("/api/v1/knowledge/demand", json={"idents": ["ndl:11"], "source": "bogus"}).status_code == 422


def test_priority_score_formula_and_weights():
    w = {"field": 1.0, "demand": 1.0, "links": 0.1, "quality": 0.5}
    meta = {"ndc": "542", "ocr": {"conf_mean": 0.9, "geta_ratio": 0.1}}
    base = atlas_priority.score_book(meta, demand=0, pinned=False, links=0, w=w, field_weights={})
    assert base == pytest.approx(1.0 + 0.5 * 0.9 * 0.9)
    assert atlas_priority.score_book(meta, demand=2, pinned=False, links=3, w=w, field_weights={"electrical": 3}) == pytest.approx(3.0 + 2 + 0.3 + 0.5 * 0.81)
    assert atlas_priority.score_book({"ndc": "9"}, demand=0, pinned=False, links=0, w=w, field_weights={}) == 0.0      # 分野に当たらない本
    assert atlas_priority.score_book(meta, demand=0, pinned=True, links=0, w=w, field_weights={}) > 1000


# ---- ④ 概念 ----

def mention(ident: str, quote: str, name: str = "変圧器", **kw) -> dict:
    return {"doc_ident": ident, "chunk_ord": 0, "concept": name, "role": kw.pop("role", "defines"), "quote": quote, "confidence": 0.9, **kw}


def test_mentions_require_verbatim_quote_and_are_idempotent(client):
    """quote が該当チャンクの原文にそのまま（空白を除いて）あるときだけ受ける。無ければ理由つきで断る。同じ行の再送は増えない。概念は type=concept の物になる。"""
    ident = read_book("55", "542")
    c = cd(client)
    good = mention(ident, "第一章 變壓器の原理")
    body = {"version": "x1", "mentions": [good, mention(ident, "原文に無い文", name="嘘"), mention("ndl:404", "x"), {**good, "concept": "", "entity_id": None}]}
    r = c.post(f"{A}/mentions", json=body).json()
    assert r["created"] == 1 and [x["index"] for x in r["rejected"]] == [1, 2, 3]
    assert "原文" in r["rejected"][0]["reason"]
    again = c.post(f"{A}/mentions", json={"version": "x1", "mentions": [good]}).json()
    assert again["created"] == 0 and again["updated"] == 1
    from sqlalchemy import select

    from noesis.db import Entity, KnowledgeMention

    with news_db.session() as db:
        ent = db.scalar(select(Entity).where(Entity.type == "concept"))
        assert ent.name == "変圧器" and db.scalar(select(KnowledgeMention.version)) == "x1"
    assert c.post(f"{A}/mentions", json={"version": "x1", "mentions": [{**good, "role": "bogus"}]}).status_code == 422
    assert c.post(f"{A}/classes", json={"version": "v", "classes": [{"doc_ident": ident, "scheme": "field", "code": "physics", "basis": "inferred"}]}).json() == {"written": 1}
    assert c.post(f"{A}/classes", json={"version": "v", "classes": [{"doc_ident": ident, "scheme": "nope", "code": "x"}]}).status_code == 422


def test_concept_card_lists_fields_books_timeline_and_suggest(client):
    a = read_book("61", "542", year="1935")
    b = read_book("62", "542", year="1951")
    c = cd(client)
    for ident in (a, b):
        r = c.post(f"{A}/mentions", json={"version": "v1", "mentions": [mention(ident, "第一章 變壓器の原理")]}).json()
        assert r["created"] == 1
    from sqlalchemy import select

    from noesis.db import Entity

    with news_db.session() as db:
        eid = db.scalar(select(Entity.id).where(Entity.type == "concept"))
    card = c.get(f"{A}/concepts/{eid}").json()
    assert card["name"] == "変圧器" and card["books"] == 2 and card["fields"][0]["code"] == "electrical" and card["fields"][0]["books"] == 2
    assert {t["decade"] for t in card["timeline"]} == {1930, 1950} and card["definitions"][0]["koma"] == 9 and card["definitions"][0]["quote"].startswith("第一章")
    assert [x["reason"]["mentions"] for x in card["book_list"]] == [1, 1] and card["basis"] == "extracted"
    assert [b["pid"] for b in c.get(f"{A}/concepts/{eid}/books?decade=1950").json()["items"]] == ["62"]
    assert c.get(f"{A}/concepts/{eid}/books?limit=1").json()["next_cursor"] == "1"
    lst = c.get(f"{A}/fields/electrical/concepts").json()
    assert lst["concepts"][0]["books"] == 2 and lst["concepts"][0]["review_status"] == "pending" and lst["concepts"][0]["basis"] == "extracted"
    assert c.get(f"{A}/fields/electrical/concepts?sub=electrical.electric_machines").json()["concepts"][0]["id"] == eid
    assert c.get(f"{A}/fields/physics/concepts").json()["concepts"] == []
    assert [x["name"] for x in c.get(f"{A}/books/61/concepts").json()["concepts"]] == ["変圧器"]
    sg = c.get(f"{A}/suggest?q=變壓器").json()      # 新旧字体を寄せて引く（概念の名前は新字体で入っている）
    assert [x["id"] for x in sg["concepts"]] == [eid] and sg["concepts"][0]["books"] == 2
    assert c.get(f"{A}/suggest?q=").json() == {"concepts": [], "books": []}
    assert c.get(f"{A}/concepts/99999").status_code == 404
    tree = {n["code"]: n for n in c.get(f"{A}/taxonomy").json()["nodes"]}
    assert tree["electrical"]["concepts"] == 1


# ---- ⑤ 状態・連絡の関門 ----

def test_status_and_progress(client, monkeypatch):
    """状態の応答（段・列・今日・累計・連絡）と、connector の一覧の progress。"""
    book("71", "542")
    read_book("72", "542")
    c = cd(client)
    st = c.get(f"{A}/status").json()
    assert st["stages"]["P0"] == 1 and st["stages"]["P1"] == 1 and st["queue"]["p1_queued"] == 1 and st["queue"]["p2"] == 1 and st["state"] == "idle"
    assert st["today"]["limit_books"] == 300 and st["fetched_total"] == 0 and st["fields"]["electrical"]["P1"] == 1
    assert st["contact"] == {"registered": False, "limit": 1000, "fetched": 0, "notice": False}
    calls: list = []
    monkeypatch.setattr(connectors, "_http", fake_ndl({"https://lab.ndl.go.jp/": (200, {}, F.layout_zip("71"))}, calls))
    enable("ndl_text")
    run(connectors.run_one("ndl_text"))
    assert len(calls) == 1 and meta_of("ndl:71")["stage"] == "P1"
    atlas._stage_cache.update(at=0.0, map={})  # noqa: SLF001  （段の冊数は 20 秒だけ覚える）
    prog = {r["id"]: r for r in connectors.describe_all()}["ndl_text"]["progress"]
    assert prog["stages"]["P1"] == 2 and prog["queued"] == 0 and prog["eta_days"] == 0


def _gate_setup(monkeypatch, registered: bool):
    calls: list = []
    for pid in ("71", "72", "73"):
        book(pid, "542")
    monkeypatch.setattr(connectors, "_http", fake_ndl({"https://lab.ndl.go.jp/": (200, {}, F.layout_zip("71"))}, calls))
    enable("ndl_text")
    cfg = connectors.load()
    cfg["connectors"]["ndl_text"]["settings"]["contact_registered"] = registered
    connectors.save(cfg)
    return calls


def test_contact_gate_stops_at_1000_books_when_not_registered(client, monkeypatch):
    """contact_registered が偽（既定）のとき、累計が 1,000 冊に達した時点で自動で止まり（状態 need_contact・理由つき）、800 冊からは知らせだけ。冊数は cursor の累計を模擬で積む。"""
    assert connectors.load()["connectors"]["ndl_text"]["settings"]["contact_registered"] is False      # コードの既定は偽
    calls = _gate_setup(monkeypatch, False)
    connectors.set_cursor("ndl_text", total_fetched=800)
    assert cd(client).get(f"{A}/status").json()["contact"]["notice"] is True and cd(client).get(f"{A}/status").json()["state"] != "need_contact"
    connectors.set_cursor("ndl_text", total_fetched=999)
    res = run(connectors.run_one("ndl_text"))
    assert len(calls) == 1 and connectors.cursor_of("ndl_text")["total_fetched"] == 1000      # 1,000 冊目を取ったところで止まる（2 冊目は取らない）
    st = cd(client).get(f"{A}/status").json()
    assert st["state"] == "need_contact" and st["reason"] == "contact_not_registered" and st["contact"] == {"registered": False, "limit": 1000, "fetched": 1000, "notice": True}
    res = run(connectors.run_one("ndl_text"))
    assert len(calls) == 1 and "連絡" in res["note"]      # 以後は取りに行かない


def test_contact_gate_does_not_stop_when_registered(client, monkeypatch):
    """contact_registered が真なら、1,000 冊を超えても止めない（礼儀の予算だけが止める）。"""
    calls = _gate_setup(monkeypatch, True)
    connectors.set_cursor("ndl_text", total_fetched=1000)
    run(connectors.run_one("ndl_text"))
    assert len(calls) == 3 and connectors.cursor_of("ndl_text")["total_fetched"] == 1003
    assert cd(client).get(f"{A}/status").json()["state"] != "need_contact"


def test_status_backoff_and_done_today(client):
    book("81", "542")
    connectors.set_cursor("ndl_text", halt_day=connectors.today())
    st = cd(client).get(f"{A}/status").json()
    assert st["state"] == "backoff" and st["reason"] == "http_429_5xx"


# ---- ⑥ 原文・画像 ----

def test_page_text_returns_lines_in_reading_order_with_chapter_and_norm(client):
    read_book("91", "542")
    c = cd(client)
    r = c.get(f"/api/v1/knowledge/books/91/page/20/text").json()
    assert (r["width"], r["height"]) == (4048, 2864) and r["format"] == "layouttext/1" and r["chapter"]["title"] == "第一章變壓器の原理及び構造" and r["ndl_url"].endswith("/pid/91/1/20")
    first = r["lines"][0]
    assert first["text"] == "と見る ことができ る から" and first["text_norm"] == "と見ることができるから" and first["order"] == 5 and first["type"] == "本文" and {"x", "y", "w", "h", "conf"} <= set(first)
    assert any(ln["text_norm"].startswith("b. 鉄心のある場合") for ln in r["lines"]) and 0 < r["geta_ratio"] < 0.2      # 旧字体を寄せる
    assert r["section"]["title"] == "b. 鐵心のある場合"
    assert c.get("/api/v1/knowledge/books/91/page/5/text").status_code == 404
    book("92", "542")
    assert c.get("/api/v1/knowledge/books/92/page/1/text").status_code == 404      # 本文の無い本
    assert c.get("/api/v1/knowledge/books/abc/page/1/text").status_code == 422
    ndl_store.evict(0)      # 原本が置き場から消えた
    assert c.get("/api/v1/knowledge/books/91/page/20/text").status_code == 404


def test_page_image_width_cached_only_and_busy(client, monkeypatch):
    """?w= は幅ごとに別の物として溜める。cached_only=1 は無ければ 204（通信しない）。同じページを取っている最中の要求は 202（Retry-After）。"""
    calls: list = []
    monkeypatch.setattr(connectors, "_http", fake_ndl({"https://dl.ndl.go.jp/api/iiif/": (200, {}, b"\xff\xd8\xff" + b"j" * 20)}, calls))
    enable("ndl_text")
    c = cd(client)
    base = "/api/v1/knowledge/books/5/page/3"
    assert c.get(base + "?cached_only=1").status_code == 204 and calls == []
    assert c.get(base + "?w=160").status_code == 200 and calls[0]["url"] == "https://dl.ndl.go.jp/api/iiif/5/R0000003/full/160,/0/default.jpg"
    assert c.get(base + "?w=160&cached_only=1").status_code == 200 and c.get(base + "?cached_only=1").status_code == 204      # 160 と 1200 は別
    assert ndl_store.read("5", "page_000003_w160.jpg") is not None
    assert c.get(base + "?w=10").status_code == 422 and c.get(base + "?w=99999").status_code == 422
    conn_ndl._inflight.add(("5", 3, 1200))  # noqa: SLF001
    r = c.get(base)
    assert r.status_code == 202 and r.headers["retry-after"] == "2"
    conn_ndl._inflight.clear()  # noqa: SLF001


# ---- ⑦ 仕事 atlas.* ----

def claim(c, kinds=None, limit=10):
    return c.post("/api/v1/jobs/claim", json={"kinds": kinds, "limit": limit} if kinds else {"limit": limit}).json()["jobs"]


def test_atlas_jobs_by_stage_depth_and_default_claim(client):
    """P1 の本に atlas.p2 が作られる（対象 doc:books:<ident>）。kinds を指定しない claim には出ない。設定の深さ（P1＝p2 だけ）より先は、pin した本だけ。結果を返すと done。"""
    read_book("301", "542")
    book("302", "542")      # P0 には作らない
    c = cd(client)
    assert claim(c) == []      # 既定の claim（kinds 無し）に atlas は出ない
    jobs = claim(c, ["atlas.p2"])
    assert len(jobs) == 1 and jobs[0]["kind"] == "atlas.p2" and jobs[0]["ref_id"] == 0
    inp = jobs[0]["input"]
    assert inp["target"] == "doc:books:ndl:301" and inp["pid"] == "301" and inp["stage"] == "P1" and inp["read"].endswith("?body=true") and inp["toc"] and inp["store_fulltext"] is True
    r = c.post("/api/v1/jobs/complete", json={"results": [{"job_id": jobs[0]["id"], "status": "done", "result": {"ok": True}}]}).json()["results"][0]
    assert r["status"] == "done"
    assert c.post("/api/v1/jobs/complete", json={"results": [{"job_id": jobs[0]["id"], "status": "done", "result": {}}]}).json()["results"][0]["status"] == "duplicate"
    assert c.post("/api/v1/jobs/claim", json={"kinds": ["atlas.p9"]}).status_code == 422
    with news_db.session() as db:
        assert atlas_priority.create_jobs(db, "atlas.p2", throttle=0) == 0      # 同じ入力の版の仕事は 1 つだけ
        db.commit()


def test_atlas_job_depth_gates_p3(client):
    """depth=P1 なら p3 以降は作らない。pin した本は設定より先へ進む。"""
    ident = read_book("311", "542")
    # P2 まで進めた本を作る（PC が meta.stage を P2 にして書き戻した状態）
    from noesis.knowledge import intake

    with pool.acquire("books", pool.PUBLIC) as (idx, _b):
        row = idx.execute("SELECT * FROM docs WHERE ident = ?", (ident,)).fetchone()
    meta = json.loads(row["meta"])
    meta["stage"] = "P2"
    rec = {"ident": ident, "kind": "book", "title": row["title"], "url": row["url"], "source": row["source"], "published_at": row["published_at"], "version": "s1", "abstract": row["abstract"], "meta": meta}
    intake.intake("books", pool.PUBLIC, rec, policy=conn_ndl.policy_for("保護期間満了"), via="session", body="本文", chunks=[{"text": "チャンク"}])
    cfg = connectors.load()
    cfg["connectors"]["ndl_text"]["settings"]["depth"] = "P1"
    connectors.save(cfg)
    with news_db.session() as db:
        assert atlas_priority.create_jobs(db, "atlas.p3", throttle=0) == 0
        db.commit()
    atlas.record_demand([ident], "pin")
    with news_db.session() as db:
        assert atlas_priority.create_jobs(db, "atlas.p3", throttle=0) == 1
        db.commit()
    cfg["connectors"]["ndl_text"]["settings"]["depth"] = "P3"
    connectors.save(cfg)


# ---- ⑧ 移行・同期 ----

def test_old_db_gets_jobs_target_column_and_new_tables_are_replicated(isolated_data):
    """古い DB（jobs.target が無い）を開くと列が足される。新しい表（taxonomy・doc_classes・knowledge_mentions・knowledge_demand）は repl_log の対象（trigger がある）。jobs は同期しない（機械ごと）。"""
    news_db.engine()
    with news_db.engine().begin() as conn:
        conn.exec_driver_sql("ALTER TABLE jobs DROP COLUMN target")
    news_db.forget_engines()
    eng = news_db.engine()
    with eng.connect() as conn:
        assert "target" in {r[1] for r in conn.exec_driver_sql("PRAGMA table_info(jobs)")}
        trig = {r[0] for r in conn.exec_driver_sql("SELECT name FROM sqlite_master WHERE type = 'trigger'")}
    for t in ("taxonomy", "doc_classes", "knowledge_mentions", "knowledge_demand"):
        assert {f"trg_repl_{t}_i", f"trg_repl_{t}_u", f"trg_repl_{t}_d"} <= trig, t
    assert "trg_repl_jobs_i" not in trig


def test_taxonomy_changes_reach_repl_log(isolated_data):
    from noesis import replication

    with news_db.session() as db:
        atlas.ensure_fields(db)
        assert atlas.ensure_fields(db) == 0      # 冪等
        db.commit()
    con = replication.ro()
    try:
        n = con.execute("SELECT COUNT(*) FROM repl_log WHERE tbl = 'taxonomy'").fetchone()[0]
    finally:
        con.close()
    assert n == 92


# ---- ⑨ 設定 ----

def test_settings_validation_and_delay_sec(monkeypatch):
    """深さ・分野・待ちの検査。delay_sec は min_gap（3 秒）より狭められず、広げられる。"""
    cfg = connectors.load()
    s = cfg["connectors"]["ndl_text"]["settings"]
    assert {"fields", "depth", "field_weights", "daily_books", "delay_sec", "image_cache_gb", "contact_registered"} <= set(s)
    for bad in ({"depth": "P2"}, {"fields": ["nope"]}, {"delay_sec": 1}, {"daily_books": 0}, {"image_cache_gb": 0}, {"weights": {"x": 1}}, {"field_weights": {"Bad Code": 1}}):
        with pytest.raises(connectors.ConnectorError):
            connectors.normalize_settings("ndl_text", bad)
    ok = connectors.normalize_settings("ndl_text", {"depth": "P4", "fields": ["electrical", "physics.mechanics"], "delay_sec": 10, "weights": {"demand": 2}})
    assert ok["weights"] == {"field": 1.0, "demand": 2.0, "links": 0.1, "quality": 0.5} and ok["fields"] == ["electrical", "physics.mechanics"]
    with pytest.raises(connectors.ConnectorError):
        connectors.normalize_settings("ndl_catalog", {"fields": ["x.y"]})
    sleeps: list[float] = []

    async def rec(sec):
        sleeps.append(sec)

    monkeypatch.setattr(connectors, "_sleep", rec)
    monkeypatch.setattr(connectors, "_http", fake_ndl({"https://x/": (200, {}, b"{}")}, []))
    ctx = connectors.Ctx("ndl_text", {"delay_sec": 10})
    run(ctx.get("https://x/a"))
    run(ctx.get("https://x/b"))
    assert sleeps and 9 < sleeps[0] <= 10      # min_gap の 3 秒でなく delay_sec の 10 秒
    ctx2 = connectors.Ctx("ndl_text", {})
    sleeps.clear()
    run(ctx2.get("https://x/a"))
    run(ctx2.get("https://x/b"))
    assert 2 < sleeps[0] <= 3


def test_catalog_fields_filter_and_quota_in_shard_list(client, monkeypatch):
    """取り込む分野（fields）を選ぶと、その分野の本だけが書誌に入る。分野の一覧（detail）に容量の上限と大きさが出る。"""
    cfg = connectors.load()
    cfg["connectors"]["ndl_catalog"]["settings"]["fields"] = ["electrical.electric_machines"]
    connectors.save(cfg)
    extra = [F.tsv_line("401", "電気機械", "542"), F.tsv_line("402", "回路", "541"), F.tsv_line("403", "物理", "420")]
    monkeypatch.setattr(connectors, "_http", fake_ndl({"https://dl.ndl.go.jp/static/files/dataset/dataset_202602_t_internet_01.zip": (200, {}, F.dataset_zip(extra, head=False)),
                                                        "https://dl.ndl.go.jp/static/files/dataset/dataset_202602_t_internet_02.zip": (404, {}, b"")}, []))
    enable("ndl_catalog")
    run(connectors.run_one("ndl_catalog"))
    assert set(books_docs()) == {"ndl:401"}
    from noesis.knowledge import access as acc

    rows = {r["id"]: r for r in acc.list_shards(pool.PUBLIC, detail=True)}
    q = rows["books"]["quota"]
    assert q["limits_mb"]["db_mb"] > 0 and q["db_bytes"] > 0 and q["db_full"] is False and rows["books"]["state"] == "index_only" and rows["books"]["vault"] is False
    assert q["limits_mb"]["artifacts_mb"] == 30 * 1024      # image_cache_gb（既定 30）が正
