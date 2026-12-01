"""目的: 記事 1 件を読む API（GET /items/{id}。ControlDeck のアシスタントの「読む」道具）の試験。外へ通信しない・LLM は呼ばない。
  ①形（約束の欄が全部ある）・本文の切り詰め（max_chars の丸め・truncated・body_chars）・body=false・本文の無い記事 ②無い id・出来事の行は 404
  ③区分: 連携の鍵（既定 public だけ）は機密の記事が 404・confidential=true は 403、許してつないだ相手は confidential=true のときだけ読める。管理者（session）は読める
  ④物・主張・出来事の付き方（機密の物・主張は出ない） ⑤重さ（1 回の読み取り。件数が増えても 1 件の時間が伸びない）。
根拠: 利用者の依頼（調査 2026-12-01 の提案 1。区分の決まりは既存の検索と同じ）。"""
from __future__ import annotations

import json
import time

from sqlalchemy import select

from noesis import bodies, kg, settings, ztext
from noesis import db as news_db
from noesis.db import Claim, Document, Entity, NewsBody, NewsDocument, NewsItem, NewsTr
from tests.conftest import CSRF_HEADERS
from tests.test_kg import art, ent_id
from tests.test_link import FakeControlDeck, cd, _reset_link  # noqa: F401


def put_body(aid: int, text: str) -> None:
    with news_db.session() as db:
        db.add(NewsBody(item_id=aid, state=1, body=ztext.pack(text), raw_len=len(text.encode())))
        db.commit()


def make_confidential(aid: int) -> None:
    with news_db.session() as db:
        kg.sync_documents(db, [aid])
        did = db.scalar(select(NewsDocument.document_id).where(NewsDocument.news_item_id == aid))
        db.get(Document, did).sensitivity = "confidential"
        db.commit()


def test_shape_truncation_and_body_flag(client, cd):
    aid = art(1, [("llama.cpp", "software"), ("Qwen", "model")], facts=[{"text": "Qwen runs on llama.cpp", "about": "Qwen", "kind": "other"}], title="Alpha beta gamma delta news", source="GIGAZINE")
    text = "あ" * 5000
    put_body(aid, text)
    with news_db.session() as db:
        n = db.get(NewsItem, aid)
        n.topics = json.dumps(["推論"], ensure_ascii=False)
        n.gist = "要点です"
        db.add(NewsTr(item_id=aid, kind="mt", title_ja="アルファの記事", summary_ja="訳した概要"))
        db.commit()
    r = cd.get(f"/items/{aid}")
    assert r.status_code == 200, r.text
    d = r.json()
    assert set(d) == {"id", "ref", "url", "title", "title_ja", "source", "kind", "published_at", "fetched_at", "summary", "summary_ja", "gist", "body", "body_chars", "truncated",
                      "lang", "topics", "entities", "events", "claims", "dup_of", "sensitivity"}
    assert d["id"] == aid and d["ref"].startswith("d") and d["source"] == "GIGAZINE" and d["kind"] == "news" and d["sensitivity"] == "public"
    assert d["title_ja"] == "アルファの記事" and d["summary_ja"] == "訳した概要" and d["gist"] == "要点です" and d["topics"] == ["推論"]
    assert d["lang"] == "en" and d["dup_of"] is None and d["published_at"].endswith("Z")
    assert len(d["body"]) == 4000 and d["body_chars"] == 5000 and d["truncated"] is True
    assert {e["name"] for e in d["entities"]} == {"llama.cpp", "Qwen"} and all({"id", "name", "type"} == set(e) for e in d["entities"])
    assert [c["text"] for c in d["claims"]] == ["Qwen runs on llama.cpp"] and d["claims"][0]["stated_at"]
    # 丸め: 小さい値は 500・大きい値は 20000・全部入れば truncated=false
    assert len(cd.get(f"/items/{aid}", params={"max_chars": 10}).json()["body"]) == 500
    big = cd.get(f"/items/{aid}", params={"max_chars": 999999}).json()
    assert len(big["body"]) == 5000 and big["truncated"] is False
    # body=false
    nb = cd.get(f"/items/{aid}", params={"body": "false"}).json()
    assert nb["body"] is None and nb["body_chars"] == 5000 and nb["truncated"] is False


def test_item_without_body_and_missing_ids(client, cd):
    aid = art(2, [("Foo", "software")], title="Plain item without body")
    d = cd.get(f"/items/{aid}").json()
    assert d["body"] is None and d["body_chars"] == 0 and d["truncated"] is False and d["title_ja"] is None
    assert cd.get("/items/99999999").status_code == 404
    assert client.get("/api/v1/items/99999999").status_code == 404
    # 認証なしは通さない
    assert FakeControlDeck(client).http.get(f"/api/v1/items/{aid}").status_code == 401
    # 出来事の行は記事ではない
    with news_db.session() as db:
        ev = NewsItem(kind="event", source="e", source_key="e", title="ev", url="https://ev.test/1", published_at=news_db.utcnow())
        db.add(ev)
        db.commit()
        eid = ev.id
    assert cd.get(f"/items/{eid}").status_code == 404


def test_confidential_item_is_404_for_link_key_unless_allowed(client, cd):
    secret = art(3, [("SECRETENT", "other")], facts=[{"text": "SECRETCLAIM", "about": "SECRETENT", "kind": "other"}], title="SECRETTITLE report")
    put_body(secret, "SECRETBODY " * 50)
    make_confidential(secret)
    pub = art(4, [("Open1", "other")], title="Public item")
    # 連携の鍵（既定 public だけ）: 機密の記事は 404（存在を区別しない）・機密を指定すると 403
    r = cd.get(f"/items/{secret}")
    assert r.status_code == 404 and "SECRET" not in r.text
    assert cd.get(f"/items/{secret}", params={"confidential": "true"}).status_code == 403
    assert cd.get(f"/items/{pub}").status_code == 200
    # 管理者（session）は読める。confidential を付けなければ 404（既存の検索と同じ）
    assert client.get(f"/api/v1/items/{secret}").status_code == 404
    got = client.get(f"/api/v1/items/{secret}", params={"confidential": "true"})
    assert got.status_code == 200 and got.json()["sensitivity"] == "confidential" and "SECRETBODY" in got.json()["body"]
    # 許してつないだ相手: 指定したときだけ
    cfg = settings.load()
    cfg["link"]["allow_confidential"] = True
    settings.save(cfg)
    wide = FakeControlDeck(client, "広い相手")
    assert wide.pair(client.post("/api/v1/link/pairing", headers=CSRF_HEADERS).json()["code"]).status_code == 200
    assert wide.get(f"/items/{secret}").status_code == 404
    ok = wide.get(f"/items/{secret}", params={"confidential": "true"})
    assert ok.status_code == 200 and "SECRETCLAIM" in json.dumps(ok.json(), ensure_ascii=False)


def test_entities_and_claims_of_other_sensitivity_are_hidden_and_event_attached(client, cd):
    a = art(5, [("Shared", "software"), ("Hidden", "other")], facts=[{"text": "Shared fact", "about": "Shared", "kind": "other"}, {"text": "HIDDENFACT", "about": "Hidden", "kind": "other"}], title="Mixed item")
    with news_db.session() as db:
        db.get(Entity, ent_id("Hidden")).sensitivity = "confidential"
        for c in db.scalars(select(Claim).where(Claim.text == "HIDDENFACT")):
            c.sensitivity = "confidential"
        from noesis.db import Event, EventArticle

        e = Event(rep_id=a, title="Some event", n_articles=2, n_sources=2, first_at=news_db.utcnow(), last_at=news_db.utcnow())
        db.add(e)
        db.flush()
        db.add(EventArticle(article_id=a, event_id=e.id))
        db.commit()
        eid = e.id
    d = cd.get(f"/items/{a}").json()
    assert [e["name"] for e in d["entities"]] == ["Shared"]
    assert [c["text"] for c in d["claims"]] == ["Shared fact"]
    assert d["events"] == [{"id": eid, "title": "Some event"}]
    full = client.get(f"/api/v1/items/{a}", params={"confidential": "true"}).json()
    assert {e["name"] for e in full["entities"]} == {"Shared", "Hidden"}


def test_read_is_one_light_read(client, cd):
    ids = [art(10 + i, [(f"E{i}", "other")], title=f"Timing item {i}") for i in range(30)]
    put_body(ids[0], "x" * 20000)
    cd.get(f"/items/{ids[0]}")
    t0 = time.perf_counter()
    for i in ids:
        assert cd.get(f"/items/{i}").status_code == 200
    per = (time.perf_counter() - t0) / len(ids) * 1000
    print(f"per-read {per:.1f} ms")
    assert per < 100      # QNAP での目安は 50ms。ここは試験機（HTTP クライアント込み）
    assert bodies  # noqa
