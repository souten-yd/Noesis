"""目的: C3b の下書きを測定の表へ保存するとき、冪等・取り出し直し・衝突の記録・区分の引き継ぎ・
既存の /metrics/compare への非影響を確かめる（MEASUREMENT 2.2・2.7・6 章 C3b）。

根拠: 2.7「取り出し直しでは古い記録を superseded にして消さない」「食い違いは measurement_conflicts
に残しその欄は確定させない」・8 章「機密は外へ送らず区分を緩めない」・AGENTS.md「既存の API の
答えを壊さない」。外へ通信せず、LLM も呼ばない。記事・文書・主張は合成のデータだけ。
"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import func, select

from noesis import cli, db as news_db, kg, measure_extract, measure_store, ztext
from noesis.db import Document, Measurement, MeasurementCond, MeasurementConflict, NewsBody, NewsItem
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


def test_cli_default_limit_saves_every_measurement(client, capsys):
    """目的: --limit を省いたときは記事の全件を保存する（既定 20 件で黙って切らない）。

    根拠: 再レビュー小（2026-11-29）。既定の 20 件は、それ以上ある記事で後ろの測定を
    表示からも保存からも落とし、--save では失効の判定も部分保存に切り替えていた。
    記事の測定は現実には数百件までなので、既定は全件（0）にする。
    """
    article = art(1, [("Foo", "model")])
    text = "".join(f"R9700 で {v} tok/s が出た。\n" for v in range(60, 90))
    with news_db.session() as db:
        db.add(NewsBody(item_id=article, state=1, body=ztext.pack(text),
                        raw_len=len(text), reason="", at=datetime.now(timezone.utc)))
        db.get(NewsItem, article).body_state = 1
        db.commit()
    assert cli.main(["measure-extract", "--article", str(article), "--save"]) == 0
    out = capsys.readouterr().out
    assert "測定 30 件" in out and "保存:" in out
    with news_db.session() as db:
        rows = db.scalars(select(Measurement)).all()
        assert len(rows) == 30 and all(r.status == "active" for r in rows)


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
    from noesis.db import NewsItem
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


# ---- ⑦ 版を上げた保存で古い行を戻さない（要修正 M-2） ----

def _save(db, doc_id, doc_hash, drafts, extractor="rule:c3"):
    return measure_store.save_drafts(db, doc_id=doc_id, doc_hash=doc_hash,
                                     drafts=drafts, extractor=extractor)


def test_resave_of_old_version_does_not_reactivate_superseded(client):
    """目的: 取り出し直しの後に古い版を保存し直しても、superseded の行を active に戻さない。

    根拠: 要修正 M-2(a)（2026-11-29）。MEASUREMENT 2.7「古い記録を superseded にして消さない」。
    古い版の再保存で行が active に戻ると、版の新しい測定と古い測定が同時に確定してしまう。
    """
    article = art(1, [("Foo", "model")])
    doc_id = _doc_id(article)
    v1 = _drafts("R9700 で 60 tok/s が出た。\n")
    v2 = _drafts("R9700 で 75 tok/s が出た。\n")
    assert v1 and v2
    with news_db.session() as db:
        _save(db, doc_id, "h1", v1)
        db.commit()
    with news_db.session() as db:
        _save(db, doc_id, "h2", v2)
        db.commit()
    with news_db.session() as db:
        again = _save(db, doc_id, "h1", v1)
        db.commit()
        assert again["added"] == 0
        rows = db.scalars(select(Measurement).where(Measurement.doc_id == doc_id)
                          .order_by(Measurement.id)).all()
        assert [(r.value, r.status) for r in rows] == [(60.0, "superseded"), (75.0, "active")]
        assert not any(r.status == "active" and r.value == 60.0 for r in rows)


def test_stale_body_with_new_rows_does_not_supersede_newer_body(client):
    """目的: 古い本文を新しい取り出し器で保存し直して新規行が出ても、新しい本文の active を失効させない。

    根拠: レビュー info（2026-11-29）。同じ回で足した行を「同じ本文」と数えると、古い本文の保存で
    新しい本文の行まで superseded になっていた。失効の判定は保存の前の状態で行う。
    """
    article = art(1, [("Foo", "model")])
    doc_id = _doc_id(article)
    v1 = _drafts("R9700 で 60 tok/s が出た。\n")
    v1_more = _drafts("R9700 で 60 tok/s、90 tok/s が出た。\n")
    v2 = _drafts("R9700 で 75 tok/s が出た。\n")
    with news_db.session() as db:
        _save(db, doc_id, "h1", v1)
        _save(db, doc_id, "h2", v2)
        db.commit()
    with news_db.session() as db:
        result = _save(db, doc_id, "h1", v1_more, extractor="rule:c3b")
        db.commit()
        assert result["added"] == 1 and result["superseded"] == 0
        rows = {r.value: r.status for r in db.scalars(
            select(Measurement).where(Measurement.doc_id == doc_id)).all()}
        assert rows[75.0] == "active" and rows[60.0] == "superseded"


def test_reappearing_old_value_in_new_body_makes_the_latest_extraction_active(client):
    """目的: 新しい本文で以前の値に戻ったら、その取り出しを active にし、前の本文の値を superseded にする。

    根拠: 再レビュー要修正（2026-11-29）。h1:60 → h2:75 → h3:60+追記 で、60 は既存指紋のため
    足されず、未知の doc_hash なので失効も走らず、75 が active のまま残っていた（最新の本文の
    値と食い違う）。指紋が同じ過去の行を最新の本文の行として active に戻し（doc_hash を更新）、
    今回の取り出しに無い active の行を superseded にする。active を空にはしない。
    """
    article = art(1, [("Foo", "model")])
    doc_id = _doc_id(article)
    v1 = _drafts("R9700 で 60 tok/s が出た。\n")
    v2 = _drafts("R9700 で 75 tok/s が出た。\n")
    v3 = _drafts("前置き。R9700 で 60 tok/s が出た。\n")
    assert v3 and v3[0]["value"] == 60.0
    with news_db.session() as db:
        _save(db, doc_id, "h1", v1)
        _save(db, doc_id, "h2", v2)
        db.commit()
    with news_db.session() as db:
        result = _save(db, doc_id, "h3", v3)
        db.commit()
        assert result["added"] == 0 and result["superseded"] == 1
        rows = db.scalars(select(Measurement).where(Measurement.doc_id == doc_id)
                          .order_by(Measurement.id)).all()
        assert [(r.value, r.status, r.doc_hash) for r in rows] == [
            (60.0, "active", "h3"), (75.0, "superseded", "h2")]
        # 戻した行の位置も最新の本文の取り出しに合わせる（古い本文の位置を残さない）。
        revived = next(r for r in rows if r.value == 60.0)
        assert (revived.block_id, revived.span_start, revived.span_end) == (
            v3[0]["block_id"], v3[0]["span_start"], v3[0]["span_end"])
        # 条件の位置も同じ（古い本文の位置を残さない）。
        old_cond = next(c for c in v3[0]["conds"] if c["key"] == "hw")
        cond = db.scalar(select(MeasurementCond).where(
            MeasurementCond.measurement_id == revived.id, MeasurementCond.key == "hw"))
        assert (cond.span_start, cond.span_end) == (old_cond["span_start"], old_cond["span_end"])


def test_resaving_a_body_whose_rows_were_revived_does_not_supersede_the_newest(client):
    """目的: 取り出し直しで行が新しい本文へ移った後、その古い本文を保存し直しても、
    最新の本文の active を失効させない。

    根拠: 再レビュー要修正（2026-11-29）。h1:60 → h2:75 → h3:60+75 の後に h1 を保存し直すと、
    h1 の行はもう h3 に移っているため「記録の無い本文」と誤認し、h3 の 75 を失効させていた。
    active が複数の本文にまたがるときは本文の新旧を順序づけられないので、新しい行を足さない
    保存では失効させない。
    """
    article = art(1, [("Foo", "model")])
    doc_id = _doc_id(article)
    v1 = _drafts("R9700 で 60 tok/s が出た。\n")
    v2 = _drafts("R9700 で 75 tok/s が出た。\n")
    v3 = _drafts("R9700 で 60 tok/s と 75 tok/s が出た。\n")
    with news_db.session() as db:
        _save(db, doc_id, "h1", v1)
        _save(db, doc_id, "h2", v2)
        db.commit()
    with news_db.session() as db:
        _save(db, doc_id, "h3", v3)
        db.commit()
    with news_db.session() as db:
        again = _save(db, doc_id, "h1", v1)
        db.commit()
        assert again["added"] == 0 and again["superseded"] == 0
        rows = db.scalars(select(Measurement).where(Measurement.doc_id == doc_id)
                          .order_by(Measurement.id)).all()
        assert {r.value: r.status for r in rows} == {60.0: "active", 75.0: "active"}


def test_resaving_an_older_body_does_not_supersede_the_newer_body(client):
    """目的: 最新の本文（60 と 75 の両方）を保存した後に古い本文（75 だけ）を保存し直しても、
    最新の本文の 60 を superseded にしない。

    根拠: 再レビュー要修正（2026-11-29）。h1:60 → h2:75 → h3:60+75 の後に h2 を保存し直すと、
    h2 の 75 が active なので「同じ本文の取り出し直し」と判定され、h3 の 60 まで失効していた。
    失効は保存した本文（同じ doc_hash）の行だけに限る。
    """
    article = art(1, [("Foo", "model")])
    doc_id = _doc_id(article)
    v1 = _drafts("R9700 で 60 tok/s が出た。\n")
    v2 = _drafts("R9700 で 75 tok/s が出た。\n")
    v3 = _drafts("R9700 で 60 tok/s と 75 tok/s が出た。\n")
    assert len(v3) == 2
    with news_db.session() as db:
        _save(db, doc_id, "h1", v1)
        _save(db, doc_id, "h2", v2)
        db.commit()
    with news_db.session() as db:
        _save(db, doc_id, "h3", v3)
        db.commit()
    with news_db.session() as db:
        again = _save(db, doc_id, "h2", v2)
        db.commit()
        assert again["added"] == 0 and again["superseded"] == 0
        rows = db.scalars(select(Measurement).where(Measurement.doc_id == doc_id)
                          .order_by(Measurement.id)).all()
        assert {r.value: r.status for r in rows} == {60.0: "active", 75.0: "active"}


def test_subset_reextraction_supersedes_removed_rows(client):
    """目的: 同じ取り出し器で本文が変わって数が減ったとき、消えた数は superseded にする。

    根拠: レビュー要修正（2026-11-29）。失効を「行を足したとき」だけに限ると、記事の修正や
    新版で減った古い誤検出が active のまま残る（C6b の取り出し直しで精度が上がらない）。
    """
    article = art(1, [("Foo", "model")])
    doc_id = _doc_id(article)
    v1 = _drafts("R9700 で 60 tok/s、120 tok/s が出た。\n")
    v2 = _drafts("R9700 で 60 tok/s が出た。\n")
    assert len(v1) == 2 and len(v2) == 1
    with news_db.session() as db:
        _save(db, doc_id, "h1", v1)
        db.commit()
    with news_db.session() as db:
        result = _save(db, doc_id, "h2", v2)
        db.commit()
        assert result["added"] == 0 and result["superseded"] == 1
        rows = db.scalars(select(Measurement).where(Measurement.doc_id == doc_id)
                          .order_by(Measurement.id)).all()
        assert [(r.value, r.status) for r in rows] == [(60.0, "active"), (120.0, "superseded")]


def test_same_drafts_under_raised_extractor_version_do_not_collide(client):
    """目的: 指紋が同じまま extractor の版だけを上げて保存しても、一意の指紋と衝突しない。

    根拠: レビュー重大（2026-11-29）。指紋に extractor が入っていないのに、版ごとに同じ指紋の行を
    足そうとして IntegrityError になった。同じ内容なら行を増やさず、既存の行を失効させない。
    """
    article = art(1, [("Foo", "model")])
    doc_id = _doc_id(article)
    drafts = _drafts("R9700 で 60 tok/s が出た。\n")
    assert drafts
    with news_db.session() as db:
        _save(db, doc_id, "h1", drafts, extractor="rule:c3")
        db.commit()
    with news_db.session() as db:
        raised = _save(db, doc_id, "h1", drafts, extractor="rule:c3b")
        db.commit()
        assert raised["added"] == 0 and raised["skipped"] == len(drafts)
        rows = db.scalars(select(Measurement).where(Measurement.doc_id == doc_id)).all()
        assert [(r.value, r.status) for r in rows] == [(60.0, "active")]


def test_supersede_is_scoped_to_document_and_extractor_family(client):
    """目的: superseded にするのは同じ文書・同じ取り出し器の一族だけ。別の文書・別の一族は触らない。

    根拠: 要修正 M-2(b)（2026-11-29）。版を上げた保存（rule:c3 → rule:c3b）で、古い版の行が
    active のまま残ると同じ測定が二重に確定する。別の記事・別の取り出し器の行は失効させない。
    """
    first = art(1, [("Foo", "model")])
    second = art(2, [("Foo", "model")])
    doc1, doc2 = _doc_id(first), _doc_id(second)
    with news_db.session() as db:
        _save(db, doc1, "h1", _drafts("R9700 で 60 tok/s が出た。\n"), extractor="rule:c3")
        _save(db, doc2, "h1", _drafts("R9700 で 90 tok/s が出た。\n"), extractor="llm:num2")
        db.commit()
    with news_db.session() as db:
        result = _save(db, doc1, "h2", _drafts("R9700 で 75 tok/s が出た。\n"), extractor="rule:c3b")
        db.commit()
        assert result["added"] == 1 and result["superseded"] == 1
        rows = db.scalars(select(Measurement).where(Measurement.doc_id == doc1)
                          .order_by(Measurement.id)).all()
        assert [(r.value, r.status) for r in rows] == [(60.0, "superseded"), (75.0, "active")]
        other = db.scalars(select(Measurement).where(Measurement.doc_id == doc2)).all()
        assert [(r.value, r.status) for r in other] == [(90.0, "active")]


def test_saving_same_batch_twice_keeps_statuses(client):
    """目的: 同じ下書きを 2 回保存しても active／superseded の状態が変わらない。

    根拠: 要修正 M-2(c)（2026-11-29）。2 回目で状態が動くと、夜の取り出し直しが結果を揺らす。
    """
    article = art(1, [("Foo", "model")])
    doc_id = _doc_id(article)
    v1 = _drafts("R9700 で 60 tok/s が出た。\n")
    v2 = _drafts("R9700 で 75 tok/s が出た。\n")
    with news_db.session() as db:
        _save(db, doc_id, "h1", v1)
        _save(db, doc_id, "h2", v2)
        db.commit()
    with news_db.session() as db:
        before = [(r.value, r.status) for r in db.scalars(
            select(Measurement).where(Measurement.doc_id == doc_id).order_by(Measurement.id)).all()]
        again = _save(db, doc_id, "h2", v2)
        db.commit()
        after = [(r.value, r.status) for r in db.scalars(
            select(Measurement).where(Measurement.doc_id == doc_id).order_by(Measurement.id)).all()]
        assert before == after
        assert again["added"] == 0 and again["superseded"] == 0


def test_condition_confidence_is_saved(client):
    """目的: 条件の confidence を実際の一致（exact／aligned）のまま保存する（小 6b）。

    根拠: 小 6b（2026-11-29）。今までは保存側が常に exact にしていた。
    """
    article = art(1, [("Foo", "model")])
    doc_id = _doc_id(article)
    drafts = _drafts("Ｒ９７００ で 60 tok/s が出た。\n")
    assert drafts and drafts[0]["conds"][0]["confidence"] == "aligned"
    with news_db.session() as db:
        _save(db, doc_id, "h1", drafts)
        db.commit()
    with news_db.session() as db:
        conds = db.scalars(select(MeasurementCond)).all()
        assert conds and {c.confidence for c in conds} == {"aligned"}


# ---- ⑧ 指紋は 6 桁で丸めない（小 6c） ----

def test_fingerprint_keeps_more_than_six_significant_digits():
    """目的: 値が 7 桁以上で違う測定を、同じ指紋にしない。

    根拠: 小 6c（2026-11-29）。f"{value:.6g}" は 1234567.1 と 1234567.2 を同じ文字列にする。
    MEASUREMENT 2.7「値が違えば別の測定」。
    """
    def fp(value):
        return measure_store.fingerprint(1, None, "Foo", "hw.memory_size", value, "GB", [], "b", 0)

    assert fp(1234567.1) != fp(1234567.2)
    assert fp(60.0) == fp(60.0)


# ---- ⑨ 失効してよいかの判定も一族の中で（要修正 M-2(b) の追加） ----

def test_body_check_is_scoped_to_extractor_family(client):
    """目的: 「この本文はもう記録にある」の判定を、同じ取り出し器の一族の中だけで行う。

    根拠: レビュー重大（2026-11-29）。対象は一族で絞ってあるのに known_body だけ全一族を見ていたため、
    別の一族（llm:num2）が同じ doc_hash の行を持っていると、rule の古い本文の行が active のまま残った。
    """
    article = art(1, [("Foo", "model")])
    doc_id = _doc_id(article)
    with news_db.session() as db:
        _save(db, doc_id, "h1", _drafts("R9700 で 60 tok/s が出た。\n"), extractor="rule:c3")
        _save(db, doc_id, "h2", _drafts("R9700 で 90 tok/s が出た。\n"), extractor="llm:num2")
        db.commit()
    with news_db.session() as db:
        result = _save(db, doc_id, "h2", _drafts("R9700 で 75 tok/s が出た。\n"), extractor="rule:c3b")
        db.commit()
        assert result["added"] == 1 and result["superseded"] == 1
        rows = db.scalars(select(Measurement).where(Measurement.doc_id == doc_id)
                          .order_by(Measurement.id)).all()
        assert [(r.value, r.status) for r in rows] == [(60.0, "superseded"), (90.0, "active"), (75.0, "active")]


# ---- ⑩ 範囲は下限・上限を保存する（再レビュー小） ----

def test_range_draft_saves_min_and_max(client):
    """目的: 範囲の下書きを、value と value_min / value_max の両方で保存する。

    根拠: 再レビュー小（2026-11-29）。範囲を 1 件として扱うとき、両端を失わない。
    """
    article = art(1, [("Foo", "model")])
    doc_id = _doc_id(article)
    drafts = _drafts("速度は 10〜20 tok/s だった。\n")
    assert len(drafts) == 1
    with news_db.session() as db:
        _save(db, doc_id, "h1", drafts)
        db.commit()
    with news_db.session() as db:
        row = db.scalar(select(Measurement))
        assert (row.value, row.value_min, row.value_max) == (10.0, 10.0, 20.0)
        assert row.unit == "tok/s" and row.value_text == "10〜20"


def test_fingerprint_separates_ranges_with_the_same_lower_bound():
    """目的: 下限が同じでも上限が違う範囲を、同じ指紋にしない（範囲と点も分ける）。

    根拠: 再レビュー小（2026-11-29）。value だけを指紋に入れると 10〜20 と 10〜30 が同じ測定になる。
    """
    def fp(low, high):
        return measure_store.fingerprint(1, None, "Foo", "llm.decode_tps", low, "tok/s", [], "b", 0,
                                         value_min=None if high is None else low, value_max=high)

    assert fp(10.0, 20.0) != fp(10.0, 30.0)
    assert fp(10.0, 20.0) != fp(10.0, None)


def test_saved_unit_is_canonical(client):
    """目的: $ と USD のような表記の違う同じ単位を、同じ正規化した単位で保存する。

    根拠: 再レビュー要修正（2026-11-29）。単位が表記のまま保存されると、同じ量を別の組として扱う。
    """
    article = art(1, [("Foo", "model")])
    doc_id = _doc_id(article)
    drafts = _drafts("価格は $699、別の店では USD 699。\n")
    assert {d["unit"] for d in drafts} == {"USD"}
    with news_db.session() as db:
        _save(db, doc_id, "h1", drafts)
        db.commit()
    with news_db.session() as db:
        assert {r.unit for r in db.scalars(select(Measurement)).all()} == {"USD"}


def test_entity_measurements_merges_table_repeats(client):
    """目的: 同じ記事・物・指標・値・単位・条件の測定（表の繰り返し）を、読む側で 1 つにまとめること。値や条件が違えば別。保存は消さない。
    根拠: 切り替えの比較（2026-12-13）で、物に結んだ測定の約 14% が表の繰り返しの重複だった。"""
    article = art(1, [("Foo", "model")])
    doc_id = _doc_id(article)
    text = "速度は 60 tok/s だった。\n速度は 60 tok/s だった。\n速度は 61 tok/s だった。\n"
    drafts = _drafts(text)
    assert len(drafts) == 3
    with news_db.session() as db:
        ent = db.scalar(select(news_db.Entity.id).where(news_db.Entity.name == "Foo"))
        for d in drafts:
            d["entity_id"] = ent
        measure_store.save_drafts(db, doc_id=doc_id, doc_hash="h1", drafts=drafts)
        db.commit()
        assert db.scalar(select(func.count(Measurement.id))) == 3
        got = measure_store.entity_measurements(db, ent, ["public"])
        assert sorted(m["value"] for m in got) == [60.0, 61.0]


def test_existing_fingerprints_are_looked_up_by_index_not_by_reading_the_whole_table(client):
    """目的: save_drafts が全指紋を読まず（QNAP の読み書きを最小に）、この記事の下書きの指紋だけを一意の索引で引くこと。結果は全件を読む旧い形と同じ（既にある指紋は足さない・別の文書の同じ指紋の行も足さない・500 件を超える下書きでも分けて引く）。
    根拠: 2026-12-14（1 記事ごとに全指紋 約 8.5 万件を読み、300 記事の流しが 85 秒・1,800 万行。索引で引くと 11 秒・520 行）。"""
    article = art(1, [("Foo", "model")])
    doc_id = _doc_id(article)
    drafts = _drafts("R9700 で 60 tok/s が出た。\n")
    with news_db.session() as db:
        measure_store.save_drafts(db, doc_id=doc_id, doc_hash="h1", drafts=drafts)
        db.commit()
        fps = [measure_store._draft_fingerprint(doc_id, d) for d in drafts]
        assert measure_store._existing_fingerprints(db, fps + ["nope"]) == set(fps)
        many = [f"x{i}" for i in range(1203)]
        assert measure_store._existing_fingerprints(db, many + fps) == set(fps)      # 500 件ずつの分割をまたいでも同じ
        assert measure_store._existing_fingerprints(db, []) == set()
        again = measure_store.save_drafts(db, doc_id=doc_id, doc_hash="h1", drafts=drafts)
        assert again["added"] == 0 and again["skipped"] == len(drafts)
