"""目的: C3b の下書きを測定の表へ保存するとき、冪等・取り出し直し・衝突の記録・区分の引き継ぎ・
既存の /metrics/compare への非影響を確かめる（MEASUREMENT 2.2・2.7・6 章 C3b）。

根拠: 2.7「取り出し直しでは古い記録を superseded にして消さない」「食い違いは measurement_conflicts
に残しその欄は確定させない」・8 章「機密は外へ送らず区分を緩めない」・AGENTS.md「既存の API の
答えを壊さない」。外へ通信せず、LLM も呼ばない。記事・文書・主張は合成のデータだけ。
"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import func, select

from qnapnewshub import cli, db as news_db, kg, measure_extract, measure_store, ztext
from qnapnewshub.db import Document, Measurement, MeasurementCond, MeasurementConflict, NewsBody, NewsItem
from tests.test_kg import art
from tests.test_watch_bench import fact

URL = "/api/v1/metrics/compare"
PARAMS = {"thing": "Foo", "metric": "tok/s", "cond": "hw:R9700,quant:Q4_K_M"}


def _doc_id(article_id: int) -> int:
    with news_db.session() as db:
        found = kg.docs_of_articles(db, [article_id]).get(article_id)
        assert found is not None
        return found[0]


def _drafts(text: str):
    return measure_extract.analyze(text)["measurements"]


def _counts(db) -> tuple:
    return (db.scalar(select(func.count(Measurement.id))),
            db.scalar(select(func.count(MeasurementCond.id))),
            db.scalar(select(func.count(MeasurementConflict.id))))


# ---- ① 冪等 ----

def test_save_twice_adds_nothing(client):
    """目的: 同じ fingerprint は 2 回目に足さず、条件も重複しない。"""
    article = art(1, [("Foo", "model")])
    doc_id = _doc_id(article)
    drafts = _drafts("R9700 で 60 tok/s が出た。\n")
    assert drafts
    with news_db.session() as db:
        first = measure_store.save_drafts(db, doc_id=doc_id, doc_hash="h1", drafts=drafts)
        db.commit()
        assert first["added"] == len(drafts) and first["skipped"] == 0
    with news_db.session() as db:
        second = measure_store.save_drafts(db, doc_id=doc_id, doc_hash="h1", drafts=drafts)
        db.commit()
        assert second["added"] == 0 and second["skipped"] == len(drafts)
        assert _counts(db)[:2] == (len(drafts), len(drafts[0]["conds"]))


# ---- ② 取り出し直し ----

def test_resave_supersedes_old_rows_without_deleting(client):
    """目的: 値が変わった取り出し直しでは、古い測定を消さず superseded にする（2.7）。"""
    article = art(1, [("Foo", "model")])
    doc_id = _doc_id(article)
    with news_db.session() as db:
        measure_store.save_drafts(db, doc_id=doc_id, doc_hash="h1",
                                  drafts=_drafts("R9700 で 60 tok/s が出た。\n"))
        db.commit()
    with news_db.session() as db:
        result = measure_store.save_drafts(db, doc_id=doc_id, doc_hash="h2",
                                           drafts=_drafts("R9700 で 75 tok/s が出た。\n"))
        db.commit()
        assert result["added"] == 1 and result["superseded"] == 1
        rows = db.scalars(select(Measurement).order_by(Measurement.id)).all()
        assert [(r.value, r.status) for r in rows] == [(60.0, "superseded"), (75.0, "active")]
        assert all(r.doc_hash in ("h1", "h2") for r in rows)


def test_partial_or_empty_save_does_not_supersede(client):
    """目的: --limit で切った下書き・空の下書きを渡しても、本文不変の古い測定を失効させない。

    根拠: 2.7 の superseded は「取り出し直しで版が上がったとき」だけ。レビューで
    50 件保存後に既定の --limit 20 で再実行すると 30 件が誤って superseded になる
    不具合（2026-11-29）を検知する。
    """
    article = art(1, [("Foo", "model")])
    doc_id = _doc_id(article)
    text = "".join(f"R9700 で {value} tok/s が出た。\n" for value in range(60, 70))
    full = _drafts(text)
    assert len(full) == 10
    with news_db.session() as db:
        measure_store.save_drafts(db, doc_id=doc_id, doc_hash="h1", drafts=full)
        db.commit()
    with news_db.session() as db:
        partial = measure_store.save_drafts(db, doc_id=doc_id, doc_hash="h1",
                                            drafts=full[:2], supersede=False)
        empty = measure_store.save_drafts(db, doc_id=doc_id, doc_hash="h1",
                                          drafts=[], supersede=False)
        db.commit()
        assert partial["added"] == 0 and partial["superseded"] == 0
        assert empty == {"added": 0, "skipped": 0, "superseded": 0, "conflicts": 0}
        rows = db.scalars(select(Measurement)).all()
        assert len(rows) == 10 and all(r.status == "active" for r in rows)


def test_cli_limit_does_not_supersede_saved_rows(client, capsys):
    """目的: CLI の --save --limit は追加・重複だけを行い、切られた分を失効させない。"""
    article = art(1, [("Foo", "model")])
    text = "".join(f"R9700 で {v} tok/s が出た。\n" for v in range(60, 70))
    with news_db.session() as db:
        doc_id = _doc_id(article)
        db.add(NewsBody(item_id=article, state=1, body=ztext.pack(text),
                        raw_len=len(text), reason="", at=datetime.now(timezone.utc)))
        db.get(NewsItem, article).body_state = 1
        measure_store.save_drafts(db, doc_id=doc_id, doc_hash="h1", drafts=_drafts(text))
        db.commit()
    assert cli.main(["measure-extract", "--article", str(article), "--save", "--limit", "2"]) == 0
    capsys.readouterr()
    with news_db.session() as db:
        rows = db.scalars(select(Measurement)).all()
        assert len(rows) == 10 and all(r.status == "active" for r in rows)


# ---- ③ 衝突 ----

def test_conflicts_are_saved_and_conflicting_cond_is_dropped(client):
    """目的: 表とキャプションの食い違いを MeasurementConflict に残し、hw の欄は確定させない。"""
    article = art(1, [("Foo", "model")])
    doc_id = _doc_id(article)
    text = "表 1: すべて RTX 5090 で測定\n| Model | Speed |\n| --- | --- |\n| R9700 | 60 tok/s |\n"
    out = measure_extract.analyze(text)
    assert out["conflicts"] and not out["measurements"][0]["conds"]
    with news_db.session() as db:
        result = measure_store.save_drafts(db, doc_id=doc_id, doc_hash="h1",
                                           drafts=out["measurements"], conflicts=out["conflicts"])
        db.commit()
        assert result["conflicts"] == 1
        row = db.scalar(select(Measurement))
        conflict = db.scalar(select(MeasurementConflict))
        assert (conflict.measurement_id, conflict.key, conflict.value_a, conflict.value_b) == (
            row.id, "hw", "R9700", "RTX 5090")
        assert "explicit" in conflict.extractor_a and "shared" in conflict.extractor_b
        assert db.scalars(select(MeasurementCond).where(MeasurementCond.key == "hw")).all() == []


# ---- ④ 区分の引き継ぎ ----

def test_sensitivity_is_inherited_from_document(client):
    """目的: 文書が confidential なら測定・条件も confidential のまま（区分を緩めない）。"""
    article = art(1, [("Foo", "model")])
    doc_id = _doc_id(article)
    with news_db.session() as db:
        doc = db.get(Document, doc_id)
        doc.sensitivity, doc.ai_use = "confidential", "local_only"
        db.commit()
    with news_db.session() as db:
        measure_store.save_drafts(db, doc_id=doc_id, doc_hash="h1",
                                  drafts=_drafts("R9700 で 60 tok/s が出た。\n"))
        db.commit()
    with news_db.session() as db:
        row = db.scalar(select(Measurement))
        assert row.sensitivity == "confidential" and row.ai_use == "local_only"
        assert row.doc_hash == "h1" and row.extractor == "rule:c3"


# ---- ⑤ compare は変わらない ----

def test_compare_answer_is_unchanged(client):
    """目的: 測定を保存しても既存の /metrics/compare の答えはそのまま（互換）。"""
    art(30, [("Foo", "model")], facts=[
        fact("Foo", "R9700 で 60 tok/s を達成する", "60", hw="R9700", quant="Q4_K_M"),
        fact("Foo", "RTX 5090 で 120 tok/s を達成する", "120", hw="RTX 5090", quant="Q4_K_M"),
    ])
    before = client.get(URL, params=PARAMS).json()
    doc_id = _doc_id(_latest_article())
    with news_db.session() as db:
        measure_store.save_drafts(db, doc_id=doc_id, doc_hash="h1",
                                  drafts=_drafts("R9700 で 60 tok/s が出た。\n"))
        db.commit()
    assert client.get(URL, params=PARAMS).json() == before


def _latest_article() -> int:
    from qnapnewshub.db import NewsItem
    with news_db.session() as db:
        return db.scalar(select(NewsItem.id).order_by(NewsItem.id.desc()))


# ---- ⑥ CLI ----

def test_cli_measure_extract_shows_and_saves_japanese(client, capsys):
    """目的: measure-extract は既定で表示だけ、--save のときだけ保存する。"""
    article = art(1, [("Foo", "model")], title="R9700 で 60 tok/s の速度")
    assert cli.main(["measure-extract", "--article", str(article)]) == 0
    out = capsys.readouterr().out
    assert "記事" in out and "測定" in out and "曖昧" in out and "予算" in out
    with news_db.session() as db:
        assert db.scalar(select(func.count(Measurement.id))) == 0

    assert cli.main(["measure-extract", "--article", str(article), "--save"]) == 0
    out = capsys.readouterr().out
    assert "保存:" in out and "追加" in out
    with news_db.session() as db:
        assert db.scalar(select(func.count(Measurement.id))) >= 1

    assert cli.main(["measure-extract", "--article", "999999"]) == 1
    assert "記事が見つかりません" in capsys.readouterr().err
