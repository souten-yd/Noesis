"""目的: Knowledge Atlas の Noesis 側（体系の表・API・優先度・仕事 atlas.p2〜p5・読む順に依らない原文の API・設定）を、NDL へ出ずに確かめる。
  ①連携の鍵（ControlDeck）だけが読み書きできる ②分野 12 → 小分野 84 の木（件数つき）③この本を深く読む（pin）＝列の位置・取り消し④概念との結び: 引用がチャンクの原文に無ければ断る・冪等・概念の札・本の一覧
  ⑤状態（取り込みの帯）⑥ページの原文・画像の ?w=・cached_only・202 ⑦仕事 atlas.*: 段の条件・設定の深さ・既定の claim には出さない ⑧古い DB への移行・repl_log
  ⑨設定（深さ・分野・待ち）の検査と 1 件ごとの待ち。
根拠: 計画 docs/PLAN-knowledge-atlas.md §3.3・§4・§10、司令塔の追加の指示（2026-12-11: 読む順・状態・pin・原文・小分野・正規化）、AGENTS.md（連携の鍵・パスは resolve・秘密を出さない）。外へ通信しない。
"""
from __future__ import annotations

import json
import re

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
    atlas_priority._created_at.clear()  # noqa: SLF001  （仕事の作り手は 60 秒に 1 回。試験ごとに戻す）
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
    """分野 12・小分野 84（parent_id）。小分野の記号の範囲は親の範囲の中。件数は books（書誌）・readable（本文を読める）。名前と説明は自分たちの言葉（NDC の表の文言を写さない）。"""
    book("1", "541.2")
    read_book("2", "542")
    book("3", "420", rights="許諾")
    t = cd(client).get(f"{A}/taxonomy?scheme=field").json()
    top = {n["code"]: n for n in t["nodes"]}
    assert len(top) == 12 and sum(len(n["children"]) for n in top.values()) == 84
    el = top["electrical"]
    assert el["books"] == 2 and el["readable"] == 1 and {c["parent_id"] for c in el["children"]} == {el["id"]}
    sub = {c["code"]: c for c in el["children"]}
    assert sub["electrical.circuits_measurement"]["books"] == 1 and sub["electrical.electric_machines"]["readable"] == 1 and top["physics"]["books"] == 2      # 420 と、541（電磁気＝親をまたぐ重点の小分野）
    for f in atlas.FIELDS:
        assert f["label"] and f["desc"] and "日本十進分類" not in f["desc"]
    for p, k, label, desc, prefixes in atlas.SUBS:
        parent = next(f for f in atlas.FIELDS if f["code"] == p)
        focus_cross = f"{p}.{k}" in atlas.FOCUS_CODES      # 重点の小分野は、親をまたぐ記号（541・533・423.8・501.34）を持ってよい
        assert label and desc and (focus_cross or all(any(re.sub(r"[^0-9]", "", x).startswith(q) for q in parent["ndc"]) for x in prefixes)), (p, k)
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


def test_book_one_returns_biblio_toc_triage_and_queue(client):
    """本 1 冊の口: 一覧の形に、目次・出典・列の位置を足す。無い本は 404、PID が数字でなければ 422。"""
    read_book("200", "542")
    book("201", "542")
    c = cd(client)
    one = c.get(f"{A}/books/200").json()
    assert one["pid"] == "200" and one["text_status"] == "ok" and isinstance(one["toc"], list)
    assert "国立国会図書館" in one["attribution"] and "position" in one["queue"]
    assert c.get(f"{A}/books/201").json()["queue"]["state"] in ("queued", "none")
    assert c.get(f"{A}/books/999").status_code == 404 and c.get(f"{A}/books/abc").status_code == 422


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


def test_mentions_link_engineering_and_software_docs_but_not_other_shards(client):
    """目的: 技術（engineering）のベンチマークと software の参照の実装の索引を、概念（entities）へ /atlas/mentions で結べる。books 以外は概念の札の「本」の数・年代に混ざらず、mentions に shard つきで出る。
    根拠: ControlDeck docs/PLAN-sim-knowledge.md §6（S2）。第二の脳は 1 つの検索と概念の網で引く（別の置き場を作らない）。"""
    from sqlalchemy import select

    from noesis.db import Entity, KnowledgeMention
    from noesis.knowledge import intake

    c = cd(client)
    pub = pool.Scope(False)
    intake.intake("engineering", pub, {"ident": "simbench:fluid-x", "kind": "benchmark", "title": "ベンチマーク", "meta": {"status": "verified"}}, body="問題の定義 抗力係数", chunks=[{"text": "問題の定義 抗力係数"}])
    intake.intake("software", pub, {"ident": "simref:o/r:a.c", "kind": "code_ref", "title": "索引", "meta": {"copy_class": "read_only"}}, body="観測器", chunks=[{"text": "観測器"}])
    ident = read_book("81", "542")
    rows = [mention(ident, "第一章 變壓器の原理", name="抗力係数"),
            {"doc_ident": "simbench:fluid-x", "chunk_ord": 0, "concept": "抗力係数", "role": "mention", "basis": "tag", "confidence": 0.8}]
    assert c.post(f"{A}/mentions", json={"shard": "books", "version": "t", "mentions": rows[:1]}).json()["created"] == 1
    r = c.post(f"{A}/mentions", json={"shard": "engineering", "version": "t", "mentions": rows[1:]}).json()
    assert r["created"] == 1 and r["rejected"] == []
    r = c.post(f"{A}/mentions", json={"shard": "software", "version": "t", "mentions": [{"doc_ident": "simref:o/r:a.c", "chunk_ord": 0, "concept": "抗力係数", "role": "mention"}]}).json()
    assert r["created"] == 1
    again = c.post(f"{A}/mentions", json={"shard": "engineering", "version": "t", "mentions": rows[1:]}).json()
    assert again["created"] == 0 and again["updated"] == 1      # 冪等
    assert c.post(f"{A}/mentions", json={"shard": "engineering", "version": "t", "mentions": [{**rows[1], "doc_ident": "simbench:nothing"}]}).json()["rejected"][0]["index"] == 0
    assert c.post(f"{A}/mentions", json={"shard": "papers", "version": "t", "mentions": rows[1:]}).status_code == 422
    with news_db.session() as db:
        eid = db.scalar(select(Entity.id).where(Entity.type == "concept"))      # 3 つの言及が同じ 1 つの概念へ
        assert db.scalar(select(Entity.id).where(Entity.type == "concept").offset(1)) is None
        assert {m.shard for m in db.scalars(select(KnowledgeMention))} == {"books", "engineering", "software"}
    card = c.get(f"{A}/concepts/{eid}").json()
    assert card["books"] == 1 and {m["shard"] for m in card["mentions"]} == {"books", "engineering", "software"}


def test_mentions_aliases_join_ja_en_names_into_one_concept(client):
    """目的: 言及の aliases（日英の対訳）で、日本語の名前と英語の名前が 1 つの概念にそろう。名前で見つからなければ別名で既存の概念を探し、無い別名は EntityAlias に足す。
    aliases の無い従来の言及（books）は動きが変わらない。根拠: 日英が別の概念に割れると第二の脳の網が割れる（PLAN-sim-knowledge §7）。"""
    from sqlalchemy import select

    from noesis.db import Entity, EntityAlias, KnowledgeMention

    ident = read_book("91", "542")
    c = cd(client)

    def post(rows):
        return c.post(f"{A}/mentions", json={"shard": "books", "version": "t", "mentions": rows}).json()
    assert post([mention(ident, "第一章 變壓器の原理", name="sensorless control")])["created"] == 1      # 英語名が先にあった
    r = post([{**mention(ident, "第一章 變壓器の原理", name="センサレス制御"), "aliases": ["sensorless control", "センサレス運転"]}])      # 日本語名＋対訳
    assert r["created"] == 0 and r["updated"] == 1 or r["created"] == 1      # 別名で既存の概念へ寄る（同じ概念なので同じ行）
    with news_db.session() as db:
        ents = list(db.scalars(select(Entity).where(Entity.type == "concept")))
        assert len(ents) == 1 and ents[0].name == "sensorless control"
        assert {a.alias for a in db.scalars(select(EntityAlias).where(EntityAlias.entity_id == ents[0].id))} == {"センサレス制御", "センサレス運転"}
        assert len(list(db.scalars(select(KnowledgeMention)))) == 1
    # 新しい名前は作り、対訳を別名に持つ。再送しても増えない
    row = {**mention(ident, "第一章 變壓器の原理", name="磁束観測器"), "aliases": ["flux observer"]}
    assert post([row])["created"] == 1 and post([row])["created"] == 0
    with news_db.session() as db:
        assert len(list(db.scalars(select(Entity).where(Entity.type == "concept")))) == 2      # 磁束観測器 は 1 つ（flux observer は別名）
    # entity_id で結んだときも、対訳を別名へ足す
    with news_db.session() as db:
        eid = db.scalar(select(Entity.id).where(Entity.name == "磁束観測器"))
    assert post([{**mention(ident, "第一章 變壓器の原理", name=""), "entity_id": eid, "role": "example", "aliases": ["磁束オブザーバ"]}])["created"] == 1
    with news_db.session() as db:
        assert "磁束オブザーバ" in {a.alias for a in db.scalars(select(EntityAlias).where(EntityAlias.entity_id == eid))}
    assert c.post(f"{A}/mentions", json={"shard": "books", "version": "t", "mentions": [{**row, "aliases": ["a"] * 21}]}).status_code == 422      # 別名は 20 まで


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


def post_triage(c, pid, verdict="include", **kw):
    return c.post(f"{A}/books/{pid}/triage", json={"verdict": verdict, "reason": "原理を述べる", "summary": "変圧器の原理", "kinds": ["principle"], "fields": ["electrical"], "model": "m", "version": "t1", **kw})


def test_atlas_jobs_by_stage_depth_and_default_claim(client):
    """P1 の本には、まず atlas.triage が出る（P0 には出ない）。判定が「取り込む」になって初めて atlas.p2 が出る（対象 doc:books:<ident>）。kinds を指定しない claim には出ない。結果を返すと done。"""
    read_book("301", "542")
    book("302", "542")      # P0 には作らない
    c = cd(client)
    assert claim(c) == [] and claim(c, ["atlas.p2"]) == []      # 既定の claim に atlas は出ない・判定が無い本に p2 は出ない
    jobs = claim(c, ["atlas.triage"])
    assert len(jobs) == 1 and jobs[0]["kind"] == "atlas.triage" and jobs[0]["input"]["target"] == "doc:books:ndl:301"
    inp = jobs[0]["input"]
    assert 0 < len(inp["opening"]) <= 6000 and inp["post"].endswith("/atlas/books/301/triage") and inp["toc"] and inp["ndc"] == "542"
    assert post_triage(c, "301").json()["verdict"] == "include"
    atlas_priority._created_at.clear()  # noqa: SLF001  （作り手の 60 秒の間引きを戻す）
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
        assert atlas_priority.create_jobs(db, "atlas.triage", throttle=0) == 0      # 判定の済んだ本に triage は出ない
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
    assert n == 96      # 分野 12 + 小分野 84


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


# ---- 選別（P1.5）----

def test_triage_verdicts_gate_p2_and_text_status(client):
    """判定の書き戻し: include→ok・hold→hold・exclude→excluded（meta.triage に保存）。p2 以降は include の本だけ。冪等。P0 の本・知らない値・知らない分野は断る。"""
    for pid in ("411", "412", "413"):
        read_book(pid, "542")
    book("414", "542")
    c = cd(client)
    r = post_triage(c, "411", "exclude").json()
    assert r["verdict"] == "exclude" and r["basis"] == "llm" and r["updated"] is True
    m = meta_of("ndl:411")
    assert m["text_status"] == "excluded" and m["stage"] == "P1" and m["triage"]["summary"] == "変圧器の原理" and m["triage"]["kinds"] == ["principle"] and m["triage"]["model"] == "m" and m["triage"]["fields"] == ["electrical"]
    assert books_docs()["ndl:411"]["n_chunks"] == 2      # 本文・チャンクはそのまま（作り直さない）
    assert post_triage(c, "411", "exclude").json()["updated"] is False      # 冪等
    assert post_triage(c, "412", "hold").status_code == 200 and meta_of("ndl:412")["text_status"] == "hold"
    assert post_triage(c, "413", "include").status_code == 200 and meta_of("ndl:413")["text_status"] == "ok"
    with news_db.session() as db:
        assert atlas_priority.create_jobs(db, "atlas.p2", throttle=0) == 1      # include の 413 だけ
        db.commit()
    assert [j["input"]["pid"] for j in claim(c, ["atlas.p2"])] == ["413"]
    assert post_triage(c, "414").status_code == 409      # 本文の無い本
    assert post_triage(c, "413", "maybe").status_code == 422 and post_triage(c, "413", fields=["nope"]).status_code == 422 and post_triage(c, "999").status_code == 404
    assert {b["pid"]: b["triage"]["verdict"] for b in c.get(f"{A}/books?stage=P1").json()["items"]} == {"411": "exclude", "412": "hold", "413": "include"}


def test_include_override_and_pin_bring_held_books_back(client):
    """「取り込む」への上書き（人の判断）は LLM の判定で上書きされない。pin は hold・exclude を越えて流れに戻す。P0 の本は 409。"""
    read_book("421", "542")
    read_book("422", "542")
    c = cd(client)
    post_triage(c, "421", "exclude")
    post_triage(c, "422", "hold")
    r = c.post(f"{A}/books/421/include").json()
    assert r["verdict"] == "include" and r["changed"] is True and meta_of("ndl:421")["triage"]["basis"] == "manual" and meta_of("ndl:421")["text_status"] == "ok"
    again = post_triage(c, "421", "exclude").json()
    assert again["ignored"] is True and again["verdict"] == "include" and meta_of("ndl:421")["triage"]["verdict"] == "include"      # 人の判断は残る
    assert c.post(f"{A}/books/421/include").json()["changed"] is False
    p = c.post(f"{A}/books/422/priority", json={"target": "P5"}).json()
    assert p["pinned"] is True and meta_of("ndl:422")["triage"] == {**meta_of("ndl:422")["triage"], "verdict": "include", "basis": "pin"} and meta_of("ndl:422")["text_status"] == "ok"
    book("423", "542")
    assert c.post(f"{A}/books/423/include").status_code == 409 and c.post(f"{A}/books/999/include").status_code == 404


def test_bibliographic_rules_hold_books_before_llm(client):
    """書誌の規則（種類の表）: 題に写真帖・沿革・名簿・記念を含む・分類が 5xx.9 の事業誌は、P1 の書き込みのとき basis=rule・hold になる。当たらない本は未判定のまま。"""
    read_book("431", "542", title="電気会社沿革史")
    read_book("432", "540.9", title="電気事業の歩み")
    read_book("433", "542", title="電気機械の理論")
    m = meta_of("ndl:431")
    assert m["triage"]["verdict"] == "hold" and m["triage"]["basis"] == "rule" and m["triage"]["kinds"] == ["history"] and m["text_status"] == "hold"
    assert meta_of("ndl:432")["triage"]["kinds"] == ["business_history"] and "triage" not in meta_of("ndl:433") and meta_of("ndl:433")["text_status"] == "ok"
    for title, kind in (("工場写真帖", "album"), ("会員名簿", "roster"), ("創立記念誌", "commemoration"), ("變壓器の沿革", "history")):
        assert atlas.triage_rule({"ndc": "542"}, title)["kind"] == kind
    assert atlas.triage_rule({"ndc": "542"}, "変圧器") is None and atlas.triage_rule({"ndc": "540"}, "電気") is None
    c = cd(client)
    assert post_triage(c, "431", "include").json()["verdict"] == "include"      # 規則の hold は LLM・人が上書きできる
    assert [j["input"]["pid"] for j in claim(c, ["atlas.triage"])] == ["433"]      # 規則で hold の本に triage は出ない（433 は未判定）


def test_status_and_progress_count_triage(client):
    read_book("441", "542")
    read_book("442", "542")
    read_book("443", "542")
    read_book("444", "542", title="工場写真帖")
    c = cd(client)
    post_triage(c, "441", "include")
    post_triage(c, "442", "exclude")
    assert c.get(f"{A}/status").json()["triage"] == {"include": 1, "hold": 1, "exclude": 1, "undecided": 1}
    atlas._stage_cache.update(at=0.0, map={})  # noqa: SLF001
    assert {r["id"]: r for r in connectors.describe_all()}["ndl_text"]["progress"]["triage"] == {"include": 1, "hold": 1, "exclude": 1, "undecided": 1}


# ---- 鍵の範囲（金庫の本から来た根拠）----

def vault_client(client) -> TestClient:
    c = TestClient(client.app)
    c.headers.update({"Authorization": "Bearer " + auth.create_token(1, "cdv", scope="link", sens="public,confidential,vault")["token"]})
    return c


def seed_concepts(client):
    """公開の本だけに結ばれた概念「変圧器」と、金庫の本から来た根拠も 1 件ある概念「機密の手法」（物も confidential）を作る。"""
    ident = read_book("501", "542")
    c = cd(client)
    c.post(f"{A}/mentions", json={"version": "v", "mentions": [mention(ident, "第一章 變壓器の原理")]})
    from noesis.db import Entity, KnowledgeMention
    from noesis.extract import normalize_key

    with news_db.session() as db:
        pub = db.query(Entity).filter_by(name="変圧器").one()
        sec = Entity(key=normalize_key("機密の手法"), name="機密の手法", type="concept", sensitivity="confidential", ai_use="local_only")
        db.add(sec)
        db.flush()
        # 公開の概念に、金庫の本から来た根拠が足された（同じ本の別のチャンク扱いで 1 件・confidential）
        db.add(KnowledgeMention(shard="books", doc_ident=ident, chunk_ord=1, entity_id=pub.id, role="mention", quote="秘", sensitivity="confidential", ai_use="local_only", created="x"))
        db.add(KnowledgeMention(shard="books", doc_ident=ident, chunk_ord=0, entity_id=sec.id, role="mention", quote="秘", sensitivity="confidential", ai_use="local_only", created="x"))
        db.commit()
        return pub.id, sec.id


def test_atlas_reads_are_scoped_by_token_and_hide_vault_evidence(client):
    """範囲の外（金庫）の文書から来た根拠は、概念の札・分野の概念・本の概念・提案・分野の木・概念の本のどこにも、件数にも入れない。金庫の概念は存在も出さない（404）。
    include_vault=true は、vault を許した連携の鍵だけ（無ければ 403）。許した鍵が明示すれば見える。"""
    pub, sec = seed_concepts(client)
    c, v = cd(client), vault_client(client)
    card = c.get(f"{A}/concepts/{pub}").json()
    assert card["books"] == 1 and len(card["mentions"]) == 1 and all(m["quote"] != "秘" for m in card["mentions"]) and c.get(f"{A}/concepts/{sec}").status_code == 404
    assert [x["name"] for x in c.get(f"{A}/fields/electrical/concepts").json()["concepts"]] == ["変圧器"]
    assert [x["name"] for x in c.get(f"{A}/books/501/concepts").json()["concepts"]] == ["変圧器"] and c.get(f"{A}/books/501/concepts").json()["concepts"][0]["mentions"] == 1
    assert [x["name"] for x in c.get(f"{A}/suggest?q=機密").json()["concepts"]] == [] and c.get(f"{A}/concepts/{sec}/books").status_code == 404
    assert {n["code"]: n for n in c.get(f"{A}/taxonomy").json()["nodes"]}["electrical"]["concepts"] == 1
    # 許していない鍵が include_vault を求めると 403・許した鍵でも明示しなければ公開だけ
    assert c.get(f"{A}/concepts/{pub}?include_vault=true").status_code == 403
    assert len(v.get(f"{A}/concepts/{pub}").json()["mentions"]) == 1
    full = v.get(f"{A}/concepts/{pub}?include_vault=true").json()
    assert len(full["mentions"]) == 2 and any(m["quote"] == "秘" and m["sensitivity"] if "sensitivity" in m else m["quote"] == "秘" for m in full["mentions"])
    assert v.get(f"{A}/concepts/{sec}?include_vault=true").json()["name"] == "機密の手法"
    assert sorted(x["name"] for x in v.get(f"{A}/fields/electrical/concepts?include_vault=true").json()["concepts"]) == ["変圧器", "機密の手法"]
    assert [x["name"] for x in v.get(f"{A}/suggest?q=機密&include_vault=true").json()["concepts"]] == ["機密の手法"]
    assert {n["code"]: n for n in v.get(f"{A}/taxonomy?include_vault=true").json()["nodes"]}["electrical"]["concepts"] == 2


def test_mentions_inherit_document_policy_and_keep_quote_modern(client, monkeypatch):
    """書き戻しのとき、元の文書の方針（sensitivity・ai_use）を mentions へ引き継ぐ（概念を新しく作れば、その物も同じ区分）。公開の文書に出た物は公開に戻る。quote_modern は任意で、照合は quote と原文で行う。"""
    ident = read_book("511", "542")
    c = cd(client)
    row = mention(ident, "第一章 變壓器の原理", quote_modern="第一章 変圧器の原理")
    assert c.post(f"{A}/mentions", json={"version": "v", "mentions": [row]}).json()["created"] == 1
    # 現代語の引用が原文に無くても、quote が原文にあれば受ける（照合は quote）
    assert c.post(f"{A}/mentions", json={"version": "v", "mentions": [{**row, "quote_modern": "全然違う現代語", "concept": "変圧器の原理"}]}).json()["created"] == 1
    assert c.post(f"{A}/mentions", json={"version": "v", "mentions": [{**row, "quote": "現代語だけの文", "concept": "別"}]}).json()["rejected"]
    from sqlalchemy import select

    from noesis.db import Entity, KnowledgeMention

    with news_db.session() as db:
        rows = db.scalars(select(KnowledgeMention).order_by(KnowledgeMention.id)).all()
        assert [r.quote_modern for r in rows] == ["第一章 変圧器の原理", "全然違う現代語"] and {(r.sensitivity, r.ai_use) for r in rows} == {("public", "allowed")}
    with monkeypatch.context() as m:
        m.setattr(atlas, "_doc_policies", lambda shard, idents: {i: ("confidential", "local_only") for i in idents})
        assert c.post(f"{A}/mentions", json={"version": "v", "mentions": [{**row, "chunk_ord": 1, "quote": "鐵心のある場合", "role": "mention", "concept": "金庫から来た概念"}, {**row, "chunk_ord": 1, "quote": "鐵心のある場合", "role": "mention", "concept": "変圧器"}]}).json()["created"] == 2
        with news_db.session() as db:
            sec = db.scalar(select(Entity).where(Entity.name == "金庫から来た概念"))
            assert (sec.sensitivity, sec.ai_use) == ("confidential", "local_only")
            assert db.scalar(select(Entity.sensitivity).where(Entity.name == "変圧器")) == "public"      # 公開の物は公開のまま（根拠だけ confidential）
            assert {r.sensitivity for r in db.scalars(select(KnowledgeMention).where(KnowledgeMention.id > 2))} == {"confidential"}
    card = c.get(f"{A}/concepts/{db_id('変圧器')}").json()
    assert card["books"] == 1 and len(card["mentions"]) == 1 and card["mentions"][0]["quote_modern"] == "第一章 変圧器の原理"      # 金庫の根拠（チャンク 1）は数えない


def db_id(name: str) -> int:
    from sqlalchemy import select

    from noesis.db import Entity

    with news_db.session() as db:
        return db.scalar(select(Entity.id).where(Entity.name == name))


def test_mentions_table_is_sensitivity_scoped_for_replication(isolated_data):
    """knowledge_mentions は区分つきの表として同期する（許されない写しへ金庫の根拠を渡さない）。古い DB にも列が足される。"""
    from noesis import replication

    assert "knowledge_mentions" in replication.SENS_TABLES
    with news_db.engine().begin() as conn:
        conn.exec_driver_sql("ALTER TABLE knowledge_mentions DROP COLUMN sensitivity")
        conn.exec_driver_sql("ALTER TABLE knowledge_mentions DROP COLUMN quote_modern")
    news_db.forget_engines()
    with news_db.engine().connect() as conn:
        cols = {r[1] for r in conn.exec_driver_sql("PRAGMA table_info(knowledge_mentions)")}
    assert {"sensitivity", "ai_use", "quote_modern"} <= cols


# ---- 重点の分野（計画 §15）----

def test_focus_fields_are_in_the_tree_with_default_weights_and_fields(client):
    """重点の 9 つ（ソフトウェア・数学・電気電子・電磁気・熱・流体・空力・力学・構造）が小分野にあり、記号の範囲は §15 の表どおり。記号は 2 つの小分野・親にまたがってよい（小分野ごとに前方一致を独立に見る作り）。
    既定: field_weights は重点が 3.0（ほかは 1.0 の既定）・fields は重点とその親。"""
    t = {n["code"]: n for n in cd(client).get(f"{A}/taxonomy").json()["nodes"]}
    codes = {c["code"]: c for n in t.values() for c in n["children"]}
    assert set(atlas.FOCUS_CODES) <= set(codes) and len(atlas.FOCUS_FIELDS) == 9
    want = {"software": ["548", "007"], "math": ["41"], "electrical_electronics": ["54"], "electromagnetism": ["427", "541"], "thermal": ["426", "533"], "fluid": ["423.8", "534"],
            "aerodynamics": ["538"], "mechanics": ["423", "501.3", "531"], "structure": ["501.34", "511", "524"]}
    for key, code in atlas.FOCUS_FIELDS.items():
        assert codes[code]["parent_id"] == t[code.split(".")[0]]["id"]
        sub = next(s for s in atlas.SUBS if f"{s[0]}.{s[1]}" == code)
        assert sorted(sub[4]) == sorted(want[key]), key
    assert atlas.fields_of(["541.2"], subs=True) == ["electrical", "physics", "physics.electromagnetism", "electrical.circuits_measurement", "electrical.electrical_electronics"]
    assert "mechanical.fluid" in atlas.fields_of(["423.8"], subs=True) and "mechanical.fluid" not in atlas.fields_of(["423.5"], subs=True) and "civil_arch.structure" in atlas.fields_of(["501.34"], subs=True)
    s = connectors.load()["connectors"]["ndl_text"]["settings"]
    assert s["field_weights"] == {c: 3.0 for c in atlas.FOCUS_CODES} and set(s["fields"]) == set(atlas.FOCUS_CODES) | set(atlas.FOCUS_PARENTS)
    assert connectors.load()["connectors"]["ndl_catalog"]["settings"]["fields"] == []      # 書誌（P0）は重点の外も取る


def test_matches_fields_parent_binds_selected_subfields():
    """親と、その小分野の一部を一緒に選んだら、選んだ小分野だけを見る（親は束ねる名前）。親だけなら親ごと。小分野を足せば、重点の外も入る。"""
    sel = ["electrical", "electrical.information_engineering"]
    assert atlas.matches_fields(["548"], sel) and atlas.matches_fields(["007.64"], sel)
    assert not atlas.matches_fields(["543"], sel)      # 親 electrical を選んでいても、発電（小分野を選んでいない）は入らない
    assert atlas.matches_fields(["543"], ["electrical"]) and atlas.matches_fields(["543"], []) and not atlas.matches_fields(["490"], sel)


def test_default_settings_only_pick_focus_books_and_rank_them_first(client):
    """既定の設定で、重点の外の本（49 医学）は P1 の候補に出ない（P0 の書誌のまま）。重点の本が先。利用者が分野を足せば、重点の外も候補に入るが、重点より後。"""
    book("701", "538", title="空力の本")       # 空力（重点）
    book("702", "493", title="内科の本")       # 医学（重点の外）
    book("703", "540", title="電気の本")       # 電気電子（重点）
    book("704", "543", title="発電の本")       # 電気だが重点の小分野には当たる（54 全般＝電気電子）
    book("705", "751", title="美術の本")       # 4・5 類の外（書誌にも入らないが、入ったとして）
    s = connectors.load()["connectors"]["ndl_text"]["settings"]
    picks = atlas_priority.pick_for_text(10, s)
    assert {p["pid"] for p in picks} == {"701", "703", "704"} and "702" not in {p["pid"] for p in picks}
    ws = {c: 3.0 for c in atlas.FOCUS_CODES}
    assert all(p["score"] >= 3.0 for p in picks) and ws == s["field_weights"]
    wide = {**s, "fields": s["fields"] + ["medicine"]}
    ranked = atlas_priority.pick_for_text(10, wide)
    assert [p["pid"] for p in ranked][-1] == "702" and {p["pid"] for p in ranked} == {"701", "702", "703", "704"}      # 医学は足したが、重点（3.0）より後（1.0）
    assert ranked[-1]["score"] == pytest.approx(1.0) and all(p["score"] >= 3.0 for p in ranked[:-1])
