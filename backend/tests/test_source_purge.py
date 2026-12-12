"""目的: 国会図書館（NDL）のデータを、QNAP に負担をかけずに安全にまとめて消す仕組み（source_purge）を確かめる。
  ①dry_run は何も書かず件数だけ返し、実際に消える物と一致する ②消すもの: 分野 books の NDL の文書・原本の置き場・体系の表（文書・項目・根拠・言及・分類・需要）・jobs・NDL だけの概念・connector の状態
  ③残すもの: books の NDL 以外の文書・concept_dict の概念・他の資料と結ぶ概念・ニュースの物 ④小分け（BATCH を小さくして複数回に分かれる）と冪等（2 回目は 0 件・途中から再開）
  ⑤connector は切になり cursor・設定が既定へ ⑥API は管理者だけ（連携の鍵・未ログインは入れない）・confirm が要る・写しでは 409 ⑦写し: 正本の完了の印を見て手元だけを 1 度消し、news DB の表は触らない。
根拠: 2026-12-12 利用者「国会図書館の本は古すぎる。データは削除してよい」・AGENTS.md（QNAP の読み書き最小・書き込みは writer・パスは resolve）。外へ通信しない。
"""
from __future__ import annotations

import json

import pytest
from sqlalchemy import func, select

from noesis import atlas, connectors, db as news_db, ndl_store, replication, source_purge, writer
from noesis.db import Claim, ConceptDict, DocClass, Document, Entity, Evidence, Job, KnowledgeDemand, KnowledgeMention, NewsMeta
from noesis.knowledge import intake, pool
from tests.test_atlas import A, _clean, book, cd, claim, mention, read_book  # noqa: F401
from tests.test_atlas_claims import claim_row, post
from tests.test_connectors import enable, fresh  # noqa: F401
from tests.test_concept_dict import row as dict_row

P = "/api/v1/connectors/ndl/purge"
QUOTE = "第一章 變壓器の原理"


@pytest.fixture(autouse=True)
def _reset_purge(isolated_data):
    source_purge.reset_for_tests()
    yield
    source_purge.reset_for_tests()


def n(db, model, *where) -> int:
    return int(db.scalar(select(func.count()).select_from(model).where(*where)) or 0)


def books_idents() -> set[str]:
    with pool.acquire("books", pool.PUBLIC) as (idx, _b):
        return {r[0] for r in idx.execute("SELECT ident FROM docs")}


def seed(client):
    """NDL の本 3 冊（P0 が 1・P1 が 2）と、NDL 以外の本 1 冊。概念は 変圧器（辞書あり）・孤立概念（NDL だけ）・共有概念（他の資料にも結ぶ）。"""
    book("1", "542")
    i2 = read_book("2", "542")
    read_book("3", "542")
    intake.intake("books", pool.PUBLIC, {"ident": "other:1", "kind": "book", "title": "別の本", "abstract": "x"}, body="本文", chunks=[{"text": "本文"}])
    c = cd(client)
    assert c.post(f"{A}/concepts/bulk", json={"concepts": [dict_row("変圧器")]}).status_code == 200
    ms = [mention(i2, QUOTE, name="変圧器"), mention(i2, QUOTE, name="孤立概念"), mention(i2, QUOTE, name="共有概念")]
    assert c.post(f"{A}/mentions", json={"version": "v", "mentions": ms}).json()["created"] == 3
    assert post(c, [claim_row(i2), claim_row(i2, text="孤立の定義", concept="孤立概念")]).json()["created"] == 2
    with news_db.session() as db:
        shared = db.scalar(select(Entity.id).where(Entity.name == "共有概念"))
        db.add(KnowledgeMention(shard="general", doc_ident="note:1", chunk_ord=0, entity_id=shared, role="mention", quote="x", review_status="confirmed"))
        db.commit()
    atlas.record_demand(["ndl:2", "ndl:1"], "pin")
    assert claim(c, ["atlas.triage"])      # jobs（target doc:books:ndl:...）ができる
    enable("ndl_text")
    enable("ndl_catalog")
    connectors.set_cursor("ndl_text", page=3)
    return c


def snapshot() -> dict:
    with news_db.session() as db:
        names = {e.name for e in db.scalars(select(Entity))}
        return {"docs": n(db, Document), "claims": n(db, Claim), "evidences": n(db, Evidence), "mentions": n(db, KnowledgeMention), "classes": n(db, DocClass), "demand": n(db, KnowledgeDemand),
                "jobs": n(db, Job), "entities": names, "dict": n(db, ConceptDict)}


def test_dry_run_counts_and_writes_nothing(client):
    seed(client)
    before = (snapshot(), books_idents(), ndl_store.count_all())
    r = source_purge.purge_ndl(True)
    assert r["dry_run"] is True and r["books"]["docs"] == 3 and r["books_other"] == 1 and r["books"]["stages"] == {"P0": 1, "P1": 2}
    assert r["documents"] == 1 and r["claims"] == 2 and r["mentions"] == 3 and r["demand"] == 2 and r["jobs"] >= 1 and r["store"]["pids"] == 2
    assert r["entities"] == {"touched": 3, "delete": 1, "keep": 2}      # 孤立概念だけ消える
    assert (snapshot(), books_idents(), ndl_store.count_all()) == before      # 何も変わらない


def test_purge_removes_ndl_keeps_the_rest_and_is_idempotent(client):
    seed(client)
    out = source_purge.purge_ndl(False, pause=0, wait=True)
    assert out["state"] == "done" and out["phases"]["books"] == {"done": 3, "total": 3}
    assert books_idents() == {"other:1"}      # books の NDL 以外は残る
    assert ndl_store.count_all()["files"] == 0
    s = snapshot()
    assert (s["docs"], s["claims"], s["evidences"], s["mentions"], s["classes"], s["demand"], s["jobs"]) == (0, 0, 0, 1, 0, 0, 0)      # mentions の 1 は他の資料（general）の言及
    assert s["entities"] == {"変圧器", "共有概念"} and s["dict"] == 1      # 辞書の概念・他の資料と結ぶ概念は残り、NDL だけの概念は消える
    with news_db.session() as db:
        assert n(db, KnowledgeMention, KnowledgeMention.shard == "general") == 1      # 他の資料の言及は残る
        assert json.loads(db.get(NewsMeta, source_purge.MARKER_KEY).value)["id"] == out["id"]
    for cid in source_purge.CONNECTORS:      # connector は切・状態は空・設定は既定
        assert connectors.conf(cid)["enabled"] is False and connectors.state(cid) == {}
    assert connectors.conf("ndl_text")["settings"]["contact_registered"] is False
    again = source_purge.purge_ndl(True)
    assert again["books"]["docs"] == 0 and again["documents"] == 0 and again["mentions"] == 0 and again["entities"]["delete"] == 0
    second = source_purge.purge_ndl(False, pause=0, wait=True)      # 2 回目も落ちず、何も消さない
    assert second["state"] == "done" and sum(p["done"] for k, p in second["phases"].items() if k != "connectors") == 0


def test_small_batches_and_resume(client, monkeypatch):
    seed(client)
    monkeypatch.setattr(source_purge, "SHARD_BATCH", 1)
    monkeypatch.setattr(source_purge, "BATCH", 1)
    calls = []
    real = intake.remove_prefix
    monkeypatch.setattr(intake, "remove_prefix", lambda *a, **k: calls.append(1) or real(*a, **k))
    out = source_purge.purge_ndl(False, pause=0, wait=True)
    assert out["state"] == "done" and len(calls) == 4      # 3 冊を 1 件ずつ + 空の確認 1 回
    # 途中で止まった状態（books を 1 冊だけ消した所）から、同じ呼び方で続きを消せる
    seed2 = None  # noqa: F841
    book("7", "542")
    book("8", "542")
    writer.run("t", lambda: intake.remove_prefix("books", pool.PUBLIC, "ndl:", 1))
    assert len(books_idents()) == 2
    out2 = source_purge.purge_ndl(False, pause=0, wait=True)
    assert out2["state"] == "done" and books_idents() == {"other:1"}


def test_no_other_writer_blocked_between_batches(client, monkeypatch):
    """小分けの間に他の書き込みが入れる: 取り除きの途中に書き手へ別の仕事を出すと、全部の小分けが終わる前に返る。"""
    seed(client)
    monkeypatch.setattr(source_purge, "SHARD_BATCH", 1)
    order = []
    real = source_purge._step_books  # noqa: SLF001

    def step():
        order.append("books")
        r = real()
        if len(order) == 1:
            writer.run("other", lambda: order.append("other"), user=False)      # 同じ書き手の列に入る（小分けの前後で割り込める）
        return r
    monkeypatch.setattr(source_purge, "_step_books", step)
    source_purge.purge_ndl(False, pause=0, wait=True)
    assert order[:3] == ["books", "other", "books"] or "other" in order[:3]


def test_api_admin_only_confirm_and_replica(client, anon_client):
    seed(client)
    from fastapi.testclient import TestClient

    assert TestClient(client.app).post(P, json={"dry_run": True}).status_code in (401, 403)
    assert cd(client).post(P, json={"dry_run": True}).status_code in (401, 403)      # ControlDeck の連携の鍵には開けない
    assert cd(client).get(P).status_code in (401, 403)
    dry = client.post(P, json={"dry_run": True})
    assert dry.status_code == 200 and dry.json()["books"]["docs"] == 3
    assert client.post(P, json={"dry_run": False}).status_code == 422      # confirm が無い
    assert books_idents() >= {"ndl:1"}
    assert client.get(P).json()["status"]["state"] == "idle"
    replication.save({"role": "replica"})
    assert client.post(P, json={"dry_run": False, "confirm": "ndl"}).status_code == 409      # 写しでは実行しない
    replication.save({"role": "none"})
    r = client.post(P, json={"dry_run": False, "confirm": "ndl"})
    assert r.status_code == 200 and r.json()["state"] in ("running", "done")
    source_purge._thread.join(timeout=60)  # noqa: SLF001
    st = client.get(P).json()
    assert st["status"]["state"] == "done" and st["marker"]["id"] == st["status"]["id"]
    assert client.post(P, json={"dry_run": False, "confirm": "ndl"}).status_code == 200      # 完了後の再実行は何も消さず完了する
    source_purge._thread.join(timeout=60)  # noqa: SLF001


def test_replica_applies_marker_once_and_leaves_news_db(client, monkeypatch):
    """写しの手元の分（分野の文書・原本・jobs）だけを、正本の完了の印を見て 1 度だけ消す。news DB の表（claims・entities ほか）は正本の墓標が正なので触らない。"""
    seed(client)
    assert source_purge.apply_marker() == {"applied": False}      # 印が無い間は何もしない
    mark = json.dumps({"id": "abc123", "at": "2026-12-12T00:00:00Z", "counts": {}})
    with news_db.session() as db:      # 正本の印が同期で届いた状態
        db.add(NewsMeta(key=source_purge.MARKER_KEY, value=mark))
        db.commit()
    before = snapshot()
    res = source_purge.apply_marker()
    assert res["applied"] is True and books_idents() == {"other:1"} and ndl_store.count_all()["files"] == 0
    after = snapshot()
    assert after["jobs"] == 0 and (after["claims"], after["docs"], after["mentions"], after["entities"]) == (before["claims"], before["docs"], before["mentions"], before["entities"])
    assert connectors.conf("ndl_text")["enabled"] is True      # 設定は正本から同期で届く物。手元では触らない
    assert source_purge.apply_marker() == {"applied": False}      # 同じ印では 2 度しない
    new = json.dumps({"id": "def456", "at": "2026-12-13T00:00:00Z", "counts": {}})
    with news_db.session() as db:
        db.get(NewsMeta, source_purge.MARKER_KEY).value = new
        db.commit()
    assert source_purge.apply_marker()["applied"] is True      # 新しい印なら、また 1 度


def test_deleted_books_do_not_come_back_from_the_stream(client):
    """正本の墓標は文書 id ごと。手元で先に消した文書の墓標が来ても落ちない（docmap の行も消える）: 写しから正本へ戻る道は無い（写しの削除は change_log を正本へ送らない）。"""
    seed(client)
    from noesis import peer

    peer._write("t", lambda c: c.execute("INSERT INTO docmap (shard, remote_id, ident) VALUES ('books', 11, 'ndl:2')"))  # noqa: SLF001
    source_purge.purge_ndl(False, pause=0, local_only=True, wait=True)
    assert peer._read(lambda c: c.execute("SELECT COUNT(*) FROM docmap").fetchone()[0]) == 0  # noqa: SLF001


def test_relationships_only_when_ndl_is_the_sole_evidence(client):
    """関係は、根拠が NDL だけのものを消し（その両端の孤児の概念も消える）、NDL 以外の根拠もあるものは残す。"""
    from noesis.db import Relationship

    seed(client)
    with news_db.session() as db:
        ents = {e.name: e.id for e in db.scalars(select(Entity))}
        a = Entity(key="かんけいa", name="かんけいa", type="concept")
        b = Entity(key="かんけいb", name="かんけいb", type="concept")
        other = Document(kind="web", ident="url:https://example.test/x", title="外")
        db.add_all([a, b, other])
        db.flush()
        ndl = db.scalar(select(Document).where(Document.ident == "ndl:2"))
        if ndl is None:
            ndl = Document(kind="book", ident="ndl:2", title="本")
            db.add(ndl)
            db.flush()
        only = Relationship(subject_id=a.id, object_id=b.id, type="related")
        both = Relationship(subject_id=ents["変圧器"], object_id=a.id, type="uses")
        db.add_all([only, both])
        db.flush()
        db.add_all([Evidence(document_id=ndl.id, relationship_id=only.id), Evidence(document_id=ndl.id, relationship_id=both.id), Evidence(document_id=other.id, relationship_id=both.id)])
        db.commit()
    dry = source_purge.purge_ndl(True)
    assert dry["relationships"] == 1
    source_purge.purge_ndl(False, pause=0, wait=True)
    with news_db.session() as db:
        assert n(db, Relationship) == 1 and db.scalar(select(Relationship.type)) == "uses"      # NDL だけの関係は消え、もう 1 つは残る
        names = {e.name for e in db.scalars(select(Entity))}
    assert "かんけいa" in names and "かんけいb" not in names      # a は残る関係に結ばれ、b は孤児で消える

