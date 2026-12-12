"""目的: 知識の項目の状態と根拠（計画 §12）。新しい表を作らず claims・evidences を広げた形で、次を確かめる。
  ①古い DB へ列が足され、既存の行は status=unverified・rank=normal ②書き戻しは冪等・版つきで、quote が原文に無ければ断る・状態は unverified から ③状態の変更は理由と決めた者が必須・履歴（checks）は消さない・人の判断は規則・検証で上書きしない
  ④読み出し: wrong は既定で返さず（隠した件数だけ）、include_hidden のときだけ理由つき。並びは 状態 → as_of の新しい順 → 根拠の数 ⑤区分は鍵の範囲で絞る ⑥独立の本の数・規則の確かさ。
  ⑦運用の口（2026-12-12 の評価）: 仕事は atlas の後の段から貸す・本と理由を指定した項目の一括の状態変更（上限・dry_run・履歴・人の判断を守る）・分割の版が上がった本の P2 からの作り直し（消すもの・残すもの）
根拠: 計画 docs/PLAN-knowledge-atlas.md §12、司令塔の指示（2026-12-11: 新しい表は作らず claims・evidences を広げる）、AGENTS.md（区分は鍵の範囲・誤りは消さず隠す）。外へ通信しない。
"""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from noesis import atlas, atlas_claims, atlas_priority, auth, db as news_db, writer
from noesis.db import Claim, Evidence
from tests.test_atlas import A, _clean, cd, claim, mention, post_triage, read_book, vault_client  # noqa: F401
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


# ---- ⑦ 運用の口 ----

def test_claim_lends_later_atlas_stages_first(client):
    """目的: 選別（triage）は借りるたびにまとめて作られ、id の順に貸すと分割・抽出が回らない。atlas の仕事は p5 > p4 > p3 > p2 > triage の順、同じ段の中は id の順に貸す。
    根拠: 2026-12-12 の評価（triage がたまって p2・p3 が借りられなかった）。"""
    ids = [read_book(str(p), "542") for p in (801, 802, 803, 804)]
    with news_db.session() as db:
        for kind, ident in (("atlas.triage", ids[0]), ("atlas.p2", ids[1]), ("atlas.p3", ids[2]), ("atlas.p5", ids[3])):      # id は triage が一番古い
            atlas_priority.enqueue_target(db, kind, f"doc:books:{ident}", atlas_priority.INPUT_V[kind])
        db.commit()
    c = cd(client)
    kinds = ["atlas.triage", "atlas.p2", "atlas.p3", "atlas.p4", "atlas.p5"]
    got = claim(c, kinds, limit=2)
    assert [j["kind"] for j in got] == ["atlas.p5", "atlas.p3"]      # 古い triage より後の段が先
    rest = claim(c, kinds, limit=10)
    order = [j["kind"] for j in rest]
    assert order[0] == "atlas.p2" and set(order[1:]) == {"atlas.triage"}      # 残りも後の段から（triage は最後。借りるたびに作られた分も含む）
    assert [j["id"] for j in rest if j["kind"] == "atlas.triage"] == sorted(j["id"] for j in rest if j["kind"] == "atlas.triage")      # 同じ段の中は id の順


def bulk_setup(client):
    """1 冊に 3 件の項目（outdated・理由 legacy_unit）。3 件目は人が決めた。別の本の 1 件は outdated のまま触られない。"""
    a, b = read_book("821", "542"), read_book("822", "542")
    c = cd(client)
    assert post(c, [claim_row(a, f"定義 {i}") for i in range(3)] + [claim_row(b, "別の本の定義")]).json()["created"] == 4
    with news_db.session() as db:
        ids = {x.text: x.id for x in db.scalars(select(Claim))}
    for t, by in (("定義 0", "rule"), ("定義 1", "rule"), ("定義 2", "human"), ("別の本の定義", "rule")):
        assert c.post(f"{A}/claims/{ids[t]}/status", json={"status": "outdated", "reason": "legacy_unit", "decided_by": by}).status_code == 200
    return c, a, ids


def test_status_bulk_by_book_and_reason(client):
    """目的: 誤った印（outdated・legacy_unit）を 1 冊分まとめて外す。本と項目は表（claims.document_id → documents.ident）で結ぶので、概念の項目の上限（50・200 件）に左右されない。
    履歴を 1 件ずつ残す・人の判断は上書きしない（set_status と同じ規則）・dry_run は書かない・1 回の上限を超えたら has_more。根拠: 2026-12-12 の評価（1 冊の項目を全部たどれず誤った印を外せなかった）。"""
    c, a, ids = bulk_setup(client)
    body = {"book": "821", "from_status": "outdated", "from_reason": "legacy_unit", "status": "unverified", "reason": "rule", "decided_by": "rule", "note": "単位の誤判定を戻す", "version": "r1"}
    dry = c.post(f"{A}/claims/status-bulk", json={**body, "dry_run": True}).json()
    assert (dry["matched"], dry["changed"], dry["skipped_human"], dry["dry_run"]) == (3, 2, 1, True)
    with news_db.session() as db:
        assert {x.status for x in db.scalars(select(Claim))} == {"outdated"} and db.get(Claim, ids["定義 0"]).status == "outdated"      # dry_run は何も変えない
        assert len([e for e in json.loads(db.get(Claim, ids["定義 0"]).checks) if e["method"] == "status"]) == 1
    part = c.post(f"{A}/claims/status-bulk", json={**body, "limit": 1}).json()
    assert part["matched"] == 1 and part["changed"] == 1 and part["has_more"] is True      # 上限を超えた分は続けて呼ぶ
    r = c.post(f"{A}/claims/status-bulk", json=body).json()
    assert (r["matched"], r["changed"], r["skipped_human"], r["has_more"]) == (2, 1, 1, False) and r["book"] == a
    with news_db.session() as db:
        for t in ("定義 0", "定義 1"):
            cl = db.get(Claim, ids[t])
            hist = [e for e in json.loads(cl.checks) if e["method"] == "status"]
            assert cl.status == "unverified" and [(h["from"], h["to"], h["by"]) for h in hist][-1] == ("outdated", "unverified", "rule") and hist[-1]["note"] == "単位の誤判定を戻す"      # 履歴は 1 件ずつ
        assert db.get(Claim, ids["定義 2"]).status == "outdated"      # 人の判断は残る
        assert db.get(Claim, ids["別の本の定義"]).status == "outdated"      # 別の本は触らない
    assert c.post(f"{A}/claims/status-bulk", json=body).json()["matched"] == 1      # 冪等（もう動かす対象は人の判断の 1 件だけ）
    assert c.post(f"{A}/claims/status-bulk", json={**body, "book": "ndl:99999"}).json()["matched"] == 0
    for bad in ({**body, "decided_by": "llm"}, {**body, "from_status": "x"}, {**body, "status": "x"}, {**body, "from_reason": "x"}, {**body, "limit": 5001}):
        assert c.post(f"{A}/claims/status-bulk", json=bad).status_code == 422, bad


def test_book_redo_from_p2_keeps_human_decisions(client):
    """目的: 分割の版が上がった本を P2 から作り直す。段は P1 へ・選別の判定は残す・機械が作った項目・言及は消し、人の判断が付いたものは残す・atlas.p2 の仕事を作る（同じ入力の版が既にあれば作らない）。
    根拠: 2026-12-12 の評価。チャンクの番号が変わると古い項目・言及は別の箇所を指すため、機械の出力は作り直しで置き換える。"""
    ident = read_book("831", "542")
    c = cd(client)
    assert post_triage(c, "831").json()["verdict"] == "include"
    assert post(c, [claim_row(ident, "機械の項目"), claim_row(ident, "人が確かめた項目")]).json()["created"] == 2
    mm = [mention(ident, Q, "変圧器"), mention(ident, Q, "電圧", review_status="confirmed")]
    assert c.post(f"{A}/mentions", json={"version": "x", "mentions": mm}).json()["created"] == 2
    with news_db.session() as db:
        ids = {x.text: x.id for x in db.scalars(select(Claim))}
    assert c.post(f"{A}/claims/{ids['人が確かめた項目']}/status", json={"status": "confirmed", "reason": "human", "decided_by": "human"}).status_code == 200
    writer.run("t", lambda: atlas.update_meta(ident, lambda m: m.update(stage="P2")))      # P2 まで進んだ本
    atlas._stage_cache.update(at=0.0, map={})  # noqa: SLF001
    assert c.post(f"{A}/books/abc/redo").status_code == 422 and c.post(f"{A}/books/831/redo", json={"from": "p3"}).status_code == 422 and c.post(f"{A}/books/999/redo").status_code == 404
    r = c.post(f"{A}/books/831/redo", json={"from": "p2"}).json()
    assert r["stage"] == "P1" and r["stage_changed"] is True and (r["deleted_claims"], r["kept_claims"]) == (1, 1) and (r["deleted_mentions"], r["kept_mentions"]) == (1, 1) and r["job_created"] is True
    meta = atlas.docs_by_ident([ident])[ident]["meta"]
    assert meta["stage"] == "P1" and meta["triage"]["verdict"] == "include"      # 選別の判定は残る
    with news_db.session() as db:
        assert [x.text for x in db.scalars(select(Claim))] == ["人が確かめた項目"]
        assert db.scalar(select(Evidence.id).where(Evidence.claim_id == ids["機械の項目"])) is None and db.scalar(select(Evidence.id).where(Evidence.claim_id == ids["人が確かめた項目"])) is not None
        assert db.scalar(select(news_db.Job.id).where(news_db.Job.kind == "atlas.p2", news_db.Job.target == f"doc:books:{ident}")) is not None
    again = c.post(f"{A}/books/831/redo").json()
    assert again["stage_changed"] is False and again["job_created"] is False and again["deleted_claims"] == 0      # 冪等（仕事も二重に作らない）


def test_book_redo_makes_a_new_p2_job_even_after_the_same_version_finished(client):
    """目的: 前に同じ版の分割の仕事が済んだ本でも、作り直しは新しい分割の仕事を作る（待っている仕事があれば作らない）。
    根拠: dedup_key は版ごとなので、済んだ仕事があると enqueue_target は何も作らない。1337771『電気工作物規程』は split1 の P2 が済んでおり、作り直しが空振りする。"""
    ident = read_book("832", "542")
    c = cd(client)
    target = f"doc:books:{ident}"
    first = c.post(f"{A}/books/832/redo").json()
    assert first["job_created"] is True
    with news_db.session() as db:
        for job in db.scalars(select(news_db.Job).where(news_db.Job.kind == "atlas.p2", news_db.Job.target == target)):
            job.status = "done"            # 分割が済んだ
        db.commit()
    assert c.post(f"{A}/books/832/redo").json()["job_created"] is True                # 済んだ後の作り直しは新しい仕事
    assert c.post(f"{A}/books/832/redo").json()["job_created"] is False               # 待っている仕事があれば作らない
    with news_db.session() as db:
        assert db.scalar(select(func.count()).select_from(news_db.Job).where(news_db.Job.kind == "atlas.p2", news_db.Job.target == target, news_db.Job.status == "queued")) == 1
