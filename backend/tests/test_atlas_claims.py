"""目的: 知識の項目の状態と根拠（計画 §12）。新しい表を作らず claims・evidences を広げた形で、次を確かめる。
  ①古い DB へ列が足され、既存の行は status=unverified・rank=normal ②書き戻しは冪等・版つきで、quote が原文に無ければ断る・状態は unverified から ③状態の変更は理由と決めた者が必須・履歴（checks）は消さない・人の判断は規則・検証で上書きしない
  ④読み出し: wrong は既定で返さず（隠した件数だけ）、include_hidden のときだけ理由つき。並びは 状態 → as_of の新しい順 → 根拠の数 ⑤区分は鍵の範囲で絞る ⑥独立の本の数・規則の確かさ。
根拠: 計画 docs/PLAN-knowledge-atlas.md §12、司令塔の指示（2026-12-11: 新しい表は作らず claims・evidences を広げる）、AGENTS.md（区分は鍵の範囲・誤りは消さず隠す）。外へ通信しない。
"""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from noesis import atlas, atlas_claims, auth, db as news_db
from noesis.db import Claim, Evidence
from tests.test_atlas import A, _clean, cd, mention, read_book, vault_client  # noqa: F401
from tests.test_connectors import fresh  # noqa: F401

Q = "第一章 變壓器の原理"
GETA = 0.0213      # 見本の本の 〓 の率（確かさを少し下げる）


def claim_row(ident: str, text: str = "変圧器は電圧を変える装置である", **kw) -> dict:
    return {"doc_ident": ident, "chunk_ord": 0, "concept": "変圧器", "kind": kw.pop("kind", "definition"), "text": text, "quote": kw.pop("quote", Q), "quote_modern": "第一章 変圧器の原理", **kw}


def post(c, rows, version="x1"):
    return c.post(f"{A}/claims", json={"version": version, "claims": rows})


def one(client_) -> tuple[TestClient, int]:
    ident = read_book("601", "542")
    c = cd(client_)
    assert post(c, [claim_row(ident)]).json()["created"] == 1
    with news_db.session() as db:
        return c, db.scalar(select(Claim.id))


def test_old_db_gets_status_columns_with_defaults_and_replication(isolated_data):
    """古い DB（列が無い）を開くと、claims・evidences に列が足され、既存の行は status=unverified・rank=normal。claims は区分つきの表として同期の対象のまま。"""
    from noesis import replication

    with news_db.session() as db:
        db.execute(Claim.__table__.insert().values(kind="other", text="古い主張", value="", model="", prompt_version="", ai_extracted=True, cond="", sensitivity="public", ai_use="allowed"))
        db.commit()
    with news_db.engine().begin() as conn:
        for col in ("status", "rank", "as_of", "valid_from", "valid_to", "superseded_by", "reason", "confidence", "evidence_count", "independent_book_count", "checks"):
            conn.exec_driver_sql(f"ALTER TABLE claims DROP COLUMN {col}")
        for col in ("kind", "stance", "ref", "quote_modern"):
            conn.exec_driver_sql(f"ALTER TABLE evidences DROP COLUMN {col}")
    news_db.forget_engines()
    with news_db.session() as db:
        c = db.scalar(select(Claim))
        assert (c.status, c.rank, c.checks, c.confidence, c.evidence_count) == ("unverified", "normal", "[]", 0.0, 0) and c.as_of is None
    with news_db.engine().connect() as conn:
        assert {"kind", "stance", "ref", "quote_modern"} <= {r[1] for r in conn.exec_driver_sql("PRAGMA table_info(evidences)")}
        assert "trg_repl_claims_u" in {r[0] for r in conn.exec_driver_sql("SELECT name FROM sqlite_master WHERE type = 'trigger'")}
    assert "claims" in replication.SENS_TABLES


def test_put_claims_is_idempotent_and_requires_verbatim_quote(client):
    """quote が原文に無い・text が空・概念が無い行は理由つきで断る。同じ行の再送は増えない（evidences も 1 つ）。新しい項目は unverified・as_of は本の刊行年・確かさは規則で合成。"""
    ident = read_book("611", "542", year="1935")
    c = cd(client)
    rows = [claim_row(ident), claim_row(ident, text="嘘", quote="原文に無い文"), {**claim_row(ident), "concept": ""}, {**claim_row("ndl:404")}]
    r = post(c, rows).json()
    assert r["created"] == 1 and [x["index"] for x in r["rejected"]] == [1, 2, 3] and "原文" in r["rejected"][0]["reason"]
    assert [x["index"] for x in r["ids"]] == [0] and r["ids"][0]["id"] > 0      # 受けた行の項目の id（PC が状態を付けるのに使う）
    again = post(c, [claim_row(ident)]).json()
    assert again == {"created": 0, "updated": 1, "rejected": [], "ids": [{"index": 0, "id": r["ids"][0]["id"]}]}
    with news_db.session() as db:
        cl = db.scalar(select(Claim))
        ev = db.scalars(select(Evidence).where(Evidence.claim_id == cl.id)).all()
        assert (cl.status, cl.rank, cl.as_of, cl.reason, cl.prompt_version, cl.kind) == ("unverified", "normal", 1935, "", "x1", "definition")
        assert len(ev) == 1 and (ev[0].kind, ev[0].stance, ev[0].tier, ev[0].quote_modern, ev[0].grounded) == ("quote", "support", "exact", "第一章 変圧器の原理", True)
        assert cl.evidence_count == 1 and cl.independent_book_count == 1 and cl.confidence == atlas_claims.confidence_of(exact=True, independent=1, contradict=0, ocr_geta=GETA) and cl.sensitivity == "public"
    bad = c.post(f"{A}/claims", json={"version": "v", "claims": [{**claim_row(ident), "rank": "top"}]})
    assert bad.status_code == 422


def test_independent_books_and_contradiction_shape_confidence(client):
    """支持する他の本（other_book）は、同じ著者・出版社なら独立に数えない。反対の根拠は確かさを下げる。確かさは規則（LLM の自己申告は使わない）。"""
    a = read_book("621", "542")
    read_book("622", "542")      # 同じ著者・出版社（見本の既定）
    c = cd(client)
    ev_same = {"kind": "other_book", "stance": "support", "ref": "ndl:622", "quote": "同じ"}
    assert post(c, [claim_row(a, evidences=[ev_same])]).json()["created"] == 1
    with news_db.session() as db:
        cl = db.scalar(select(Claim))
        assert cl.evidence_count == 2 and cl.independent_book_count == 1      # 同じ出版社・著者は 1 つ
    other = {"kind": "other_book", "stance": "support", "ref": "ndl:9999999", "quote": "別の本"}
    post(c, [claim_row(a, evidences=[ev_same, other])])
    with news_db.session() as db:
        cl = db.scalar(select(Claim))
        assert cl.independent_book_count == 2 and cl.confidence == atlas_claims.confidence_of(exact=True, independent=2, contradict=0, ocr_geta=GETA)
    post(c, [claim_row(a, evidences=[{"kind": "wiki", "stance": "contradict", "ref": "https://ja.wikipedia.org/x", "quote": "反対"}])])
    with news_db.session() as db:
        cl = db.scalar(select(Claim))
        assert cl.evidence_count == 3 and cl.confidence == atlas_claims.confidence_of(exact=True, independent=2, contradict=1, ocr_geta=GETA)
    assert atlas_claims.confidence_of(exact=True, independent=1, contradict=0) == 0.5 and atlas_claims.confidence_of(exact=False, independent=1, contradict=3) == 0.0


def test_status_change_requires_reason_and_decider_and_keeps_history(client):
    c, cid = one(client)
    body = {"status": "outdated", "reason": "legacy_unit", "decided_by": "rule", "note": "kgf を含む", "valid_to": "1960", "superseded_by": "JIS C 1234"}
    for bad in ({**body, "reason": ""}, {**body, "reason": "x"}, {**body, "decided_by": ""}, {**body, "decided_by": "llm"}, {**body, "status": "bogus"}, {**body, "rank": "top"}):
        assert c.post(f"{A}/claims/{cid}/status", json=bad).status_code in (422,), bad
    r = c.post(f"{A}/claims/{cid}/status", json=body).json()
    assert r["status"] == "outdated" and r["rank"] == "normal" and r["changed"] is True      # 古い＝「当時は正しかった」。deprecated にしない
    assert c.post(f"{A}/claims/{cid}/status", json=body).json()["changed"] is False      # 同じ変更は何もしない（履歴を増やさない）
    c.post(f"{A}/claims/{cid}/status", json={"status": "wrong", "reason": "ocr_suspect", "decided_by": "verify", "note": "桁が崩れている"})
    with news_db.session() as db:
        cl = db.get(Claim, cid)
        hist = [e for e in json.loads(cl.checks) if e["method"] == "status"]
        assert [(h["from"], h["to"], h["by"], h["reason"]) for h in hist] == [("unverified", "outdated", "rule", "legacy_unit"), ("outdated", "wrong", "verify", "ocr_suspect")]
        assert (cl.status, cl.rank, cl.reason, cl.valid_to, cl.superseded_by) == ("wrong", "deprecated", "ocr_suspect", "1960", "JIS C 1234") and hist[0]["note"] == "kgf を含む"
    assert c.post(f"{A}/claims/{cid}/status", json={"status": "confirmed", "reason": "human", "decided_by": "human"}).json()["status"] == "confirmed"
    assert c.post(f"{A}/claims/{cid}/status", json={"status": "wrong", "reason": "rule", "decided_by": "rule"}).status_code == 409      # 人の判断は規則で変えない
    assert c.post(f"{A}/claims/9999/status", json=body).status_code == 404
    with news_db.session() as db:
        assert len([e for e in json.loads(db.get(Claim, cid).checks) if e["method"] == "status"]) == 3      # 履歴は消えない


def make_claims(client):
    """同じ概念に 4 つの項目: 古い本の確定・新しい本の未確認・古い（outdated）・誤り（wrong）。"""
    a = read_book("631", "542", year="1935")
    b = read_book("632", "542", year="1951")
    c = cd(client)
    rows = [claim_row(a, "定義 A（1935 の確定）"), claim_row(b, "定義 B（1951 の未確認）"), claim_row(a, "定義 C（古い）"), claim_row(a, "定義 D（誤り）")]
    assert post(c, rows).json()["created"] == 4
    with news_db.session() as db:
        ids = {x.text[:4]: x.id for x in db.scalars(select(Claim))}
    st = lambda key, status, reason, by: c.post(f"{A}/claims/{ids[key]}/status", json={"status": status, "reason": reason, "decided_by": by})  # noqa: E731
    st("定義 A", "confirmed", "rule", "rule")
    st("定義 C", "outdated", "legacy_unit", "rule")
    st("定義 D", "wrong", "ocr_suspect", "verify")
    with news_db.session() as db:
        eid = db.scalar(select(Claim.entity_id))
    return c, eid


def test_card_orders_by_status_then_as_of_then_evidence_and_hides_wrong(client):
    """並び: confirmed > unverified > outdated > disputed → as_of の新しい順 → 根拠の数。wrong は既定で返さず（隠した件数だけ）、include_hidden=1 のときだけ理由つき。定義は項目から出る。"""
    c, eid = make_claims(client)
    card = c.get(f"{A}/concepts/{eid}").json()
    assert [x["text"][:4] for x in card["claims"]] == ["定義 A", "定義 B", "定義 C"] and card["hidden_claims"] == 1
    assert [d["claim_id"] for d in card["definitions"]] == [x["id"] for x in card["claims"]] and card["definitions"][0]["status"] == "confirmed" and card["definitions"][0]["quote"] == Q
    top = card["claims"][0]
    assert (top["as_of"], top["rank"], top["evidence_count"], top["book"] != "") == (1935, "normal", 1, True) and top["evidences"][0]["tier"] == "exact" and "hidden" not in top
    full = c.get(f"{A}/concepts/{eid}?include_hidden=1").json()
    wrong = [x for x in full["claims"] if x["status"] == "wrong"]
    assert len(full["claims"]) == 4 and wrong[0]["hidden"] is True and wrong[0]["reason"] == "ocr_suspect" and wrong[0]["decided_by"] == "verify" and wrong[0]["rank"] == "deprecated"
    assert [x["status"] for x in full["claims"]] == ["confirmed", "unverified", "outdated", "wrong"]
    # 同じ状態なら as_of の新しい順
    with news_db.session() as db:
        for cl in db.scalars(select(Claim).where(Claim.status == "confirmed")):
            cl.status = "unverified"
        db.commit()
    order = [(x["as_of"]) for x in c.get(f"{A}/concepts/{eid}").json()["claims"] if x["status"] == "unverified"]
    assert order == sorted(order, reverse=True) and order[0] == 1951


def test_claims_are_scoped_by_token(client):
    """金庫の文書から来た項目（区分 confidential）は、公開の鍵には件数にも出ない。vault を許した鍵が include_vault を明示すれば見える。"""
    c, eid = make_claims(client)
    with news_db.session() as db:
        first = db.scalars(select(Claim).order_by(Claim.id)).first()
        first.sensitivity, first.ai_use = "confidential", "local_only"
        db.commit()
    names = [x["text"][:4] for x in c.get(f"{A}/concepts/{eid}").json()["claims"]]
    assert "定義 A" not in names and c.get(f"{A}/concepts/{eid}").json()["hidden_claims"] == 1
    v = vault_client(client)
    assert "定義 A" not in [x["text"][:4] for x in v.get(f"{A}/concepts/{eid}").json()["claims"]]      # 許していても明示しなければ公開だけ
    assert "定義 A" in [x["text"][:4] for x in v.get(f"{A}/concepts/{eid}?include_vault=true").json()["claims"]]
