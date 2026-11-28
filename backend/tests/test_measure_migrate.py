"""目的: 既存の claims.cond を測定の表へ移すとき、冪等・戻せる・compare の答えが変わらないことを確かめる（C2）。
根拠: MEASUREMENT 2.1（claims.cond を作り直せる形で残す）・2.2（加算だけの移行）・2.7（fingerprint）
・6 章 C2「移行の前後で /metrics/compare の答えが壊れない」・AGENTS.md「既存の API の答えを壊さない」。
外への通信・LLM は使わない。記事・主張・条件は tests/test_kg.py・tests/test_watch_bench.py の合成の手で作る。
"""
from __future__ import annotations

import json

from sqlalchemy import func, select, text

from qnapnewshub import cli, db as news_db, measure_store
from qnapnewshub.db import Claim, Measurement, MeasurementCond, MeasurementConflict
from tests.test_kg import art
from tests.test_watch_bench import fact

URL = "/api/v1/metrics/compare"
PARAMS = {"thing": "Foo", "metric": "tok/s", "cond": "hw:R9700,quant:Q4_K_M"}


def _world() -> None:
    """既存の数値パスと同じ形の主張（条件つき・条件なし）を 2 記事ぶん作る。"""
    art(30, [("Foo", "model")], facts=[
        fact("Foo", "RTX 5090 で 120 tok/s を達成する", "120", hw="RTX 5090", quant="Q4_K_M"),
        fact("Foo", "R9700 で 60 tok/s を達成する", "60", hw="R9700", quant="Q4_K_M"),
        fact("Foo", "R9700 で FP16 は 30 tok/s", "30", hw="R9700", quant="FP16"),
        fact("Foo", "速度は 50 tok/s", "50"),
    ])
    art(5, [("Foo", "model")], facts=[fact("Foo", "R9700 で更新後 75 tok/s", "75", hw="R9700", quant="Q4_K_M")])


def _counts(db) -> tuple:
    return (db.scalar(select(func.count(Measurement.id))), db.scalar(select(func.count(MeasurementCond.id))),
            db.scalar(select(func.count(MeasurementConflict.id))))


# ---- ① compare の答え ----

def test_migrate_keeps_compare_answer_exactly(client):
    """目的: 移行の前後で /metrics/compare の JSON が完全に同じ。測定の表は読ませない（互換）。"""
    _world()
    before = client.get(URL, params=PARAMS).json()
    with news_db.session() as db:
        result = measure_store.migrate_claims(db)
        db.commit()
        assert result == {"scanned": 5, "added": 5, "skipped": 0, "undone": 0}
        assert _counts(db)[0] == 5
    assert client.get(URL, params=PARAMS).json() == before


# ---- ② 冪等 ----

def test_second_run_adds_nothing_and_fingerprints_do_not_grow(client):
    """目的: 2 回流しても added は 0・fingerprint の数も増えない。"""
    _world()
    with news_db.session() as db:
        first = measure_store.migrate_claims(db)
        db.commit()
    with news_db.session() as db:
        fp_before = db.scalars(select(Measurement.fingerprint)).all()
    with news_db.session() as db:
        second = measure_store.migrate_claims(db)
        db.commit()
        assert second["added"] == 0 and second["scanned"] == 5
        assert db.scalars(select(Measurement.fingerprint)).all() == fp_before
    assert first["added"] == 5


def test_mixed_mapped_and_unmapped_articles_are_idempotent(client):
    """目的: 文書に対応済みの記事と未対応の記事が混在しても、1 回目で全部写り 2 回目は added=0。
    根拠: レビューで再現した不具合（2026-11-29）。同期した未対応分だけで docs 辞書を上書きすると、
    対応済み記事の主張が 1 回目に skipped になり 2 回目に足されて冪等性（MEASUREMENT 2.7）を破る。"""
    mapped = art(30, [("Foo", "model")], facts=[fact("Foo", "R9700 で 60 tok/s", "60", hw="R9700")])
    unmapped = art(5, [("Foo", "model")], facts=[fact("Foo", "RTX 5090 で 120 tok/s", "120", hw="RTX 5090")])
    with news_db.session() as db:
        db.execute(text("DELETE FROM news_documents WHERE news_item_id = :aid"), {"aid": unmapped})
        for claim in db.scalars(select(Claim)).all():
            claim.document_id = None      # 古い DB の形（主張に文書 id が無い）
        db.commit()
    with news_db.session() as db:
        first = measure_store.migrate_claims(db)
        db.commit()
        assert first == {"scanned": 2, "added": 2, "skipped": 0, "undone": 0}, first
    with news_db.session() as db:
        second = measure_store.migrate_claims(db)
        db.commit()
        assert second == {"scanned": 2, "added": 0, "skipped": 2, "undone": 0}, second


# ---- ③ 戻し ----

def test_undo_removes_only_measurements_and_keeps_claims_and_compare(client):
    """目的: undo は legacy:claims の測定だけを消す（conds/conflicts も消える）。claims と compare はそのまま。"""
    _world()
    before = client.get(URL, params=PARAMS).json()
    with news_db.session() as db:
        claims_before = db.execute(select(Claim.id, Claim.value, Claim.cond, Claim.sensitivity)).all()
        measure_store.migrate_claims(db)
        db.commit()
        assert _counts(db)[0] > 0
        migrated = _counts(db)[0]
    with news_db.session() as db:
        undone = measure_store.migrate_claims(db, undo=True)
        db.commit()
        assert undone["undone"] == migrated
        assert _counts(db) == (0, 0, 0)
        assert db.execute(select(Claim.id, Claim.value, Claim.cond, Claim.sensitivity)).all() == claims_before
    assert client.get(URL, params=PARAMS).json() == before


# ---- ④ 条件の作り直し ----

def test_conds_are_legacy_and_rebuild_original_claim_cond(client):
    """目的: claims.cond の各欄が measurement_conds に legacy で入り、claim_cond_from_measurements が元と同じ dict を COND_KEYS 順で返す。"""
    _world()
    with news_db.session() as db:
        claim = db.scalar(select(Claim).where(Claim.text.like("RTX%")))
        claim_id, original = claim.id, json.loads(claim.cond)
    assert original == {"quant": "Q4_K_M", "hw": "RTX 5090"} or set(original) == {"hw", "quant"}
    with news_db.session() as db:
        measure_store.migrate_claims(db)
        db.commit()
    with news_db.session() as db:
        rows = db.execute(select(MeasurementCond.key, MeasurementCond.value_text)
                          .join(Measurement, Measurement.id == MeasurementCond.measurement_id)
                          .where(Measurement.claim_id == claim_id)).all()
        assert {k: v for k, v in rows} == original
        assert measure_store.claim_cond_from_measurements(db, claim_id) == original
        assert list(measure_store.claim_cond_from_measurements(db, claim_id)) == [k for k in ("model", "quant", "hw", "engine", "ctx", "version", "backend") if k in original]


# ---- ⑤ 機密の区分 ----

def test_sensitivity_is_copied_as_is(client):
    """目的: 主張の機密の区分・AI_USE をそのまま測定へ写す（区分を緩めない）。"""
    _world()
    with news_db.session() as db:
        claim = db.scalar(select(Claim).order_by(Claim.id))
        claim_id = claim.id
        claim.sensitivity, claim.ai_use = "confidential", "local_only"
        db.commit()
    with news_db.session() as db:
        measure_store.migrate_claims(db)
        db.commit()
    with news_db.session() as db:
        row = db.scalar(select(Measurement).where(Measurement.claim_id == claim_id))
        assert row.sensitivity == "confidential" and row.ai_use == "local_only"


# ---- ⑥ 位置の無い条件は確定に使わない ----

def test_migrated_rows_have_no_spans_and_are_not_marked_confident(client):
    """目的: 移行分は本文の位置が分からない。span を null・doc_hash を空にし、測定も条件も confidence='none' で確定に使わない。"""
    _world()
    with news_db.session() as db:
        claim = db.scalar(select(Claim).order_by(Claim.id))
        claim_id, stated = claim.id, claim.stated_at
    with news_db.session() as db:
        measure_store.migrate_claims(db)
        db.commit()
    with news_db.session() as db:
        row = db.scalar(select(Measurement).where(Measurement.claim_id == claim_id))
        assert row.doc_hash == "" and row.span_start is None and row.span_end is None
        assert row.measured_at is None and row.stated_at == stated
        assert (row.stat, row.method, row.scenario) == ("unknown", "unknown", "unknown")
        assert row.extractor == "legacy:claims" and row.confidence == "none" and row.status == "active"
        conds = db.scalars(select(MeasurementCond).where(MeasurementCond.measurement_id == row.id)).all()
        assert conds and all(c.scope == "legacy" and c.confidence == "none" and c.span_start is None and c.span_end is None for c in conds)
        cond_map = {c.key: c.value_norm for c in conds}
        assert row.fingerprint == measure_store.fingerprint(row.doc_id, row.entity_id, row.subject_text, row.metric_id,
                                                            row.value, row.unit, cond_map, "", None,
                                                            claim_id=row.claim_id)


# ---- ⑦ 同じ値でも別の主張は 1 件にまとめない（要修正 M-1） ----

def test_claims_with_same_value_and_no_cond_stay_separate(client):
    """目的: 同じ物・同じ値・同じ単位・条件が空でも、別々の主張は別の測定として移す。
    同じ主張をもう一度流したときだけ増やさない（claims.cond に位置が無い移行の例外。2.7 の指紋）。

    根拠: 要修正 M-1（2026-11-29）。対象（entity_id）・値・単位・条件が同じで条件が空の 2 つの主張が
    1 件にまとまり、移行で主張が落ちていた（MEASUREMENT 0 章 P1「数値だけで統合しない」）。
    """
    art(30, [("Foo", "model")], facts=[
        fact("Foo", "R9700 で 60 tok/s を達成する", "60"),
        fact("Foo", "R9700 の測定では 60 tok/s だった", "60"),
    ])
    with news_db.session() as db:
        first = measure_store.migrate_claims(db)
        db.commit()
        assert first == {"scanned": 2, "added": 2, "skipped": 0, "undone": 0}, first
        assert db.scalar(select(func.count(Measurement.id))) == 2
        claim_ids = set(db.scalars(select(Measurement.claim_id)).all())
        assert len(claim_ids) == 2
    with news_db.session() as db:
        second = measure_store.migrate_claims(db)
        db.commit()
        assert second == {"scanned": 2, "added": 0, "skipped": 2, "undone": 0}, second
        assert db.scalar(select(func.count(Measurement.id))) == 2


# ---- CLI ----

def test_cli_measure_migrate_prints_japanese_line(client, capsys):
    """目的: hub.sh からそのまま渡る CLI が日本語 1 行で結果を出し、dry-run は書かず undo は測定だけ消す。"""
    _world()
    assert cli.main(["measure-migrate", "--dry-run"]) == 0
    out = capsys.readouterr().out.strip().splitlines()[-1]
    assert out.startswith("確認（書かない）") and "走査" in out and "追加" in out
    with news_db.session() as db:
        assert _counts(db)[0] == 0

    assert cli.main(["measure-migrate", "--limit", "2"]) == 0
    out = capsys.readouterr().out.strip().splitlines()[-1]
    assert out.startswith("移行:") and "追加 2 件" in out
    with news_db.session() as db:
        assert _counts(db)[0] == 2

    assert cli.main(["measure-migrate", "--undo"]) == 0
    out = capsys.readouterr().out.strip().splitlines()[-1]
    assert out.startswith("戻し:") and "戻し 2 件" in out
    with news_db.session() as db:
        assert _counts(db)[0] == 0
        assert db.scalar(select(func.count(Claim.id))) == 5


# ---- ⑧ 旧版の指紋で移行済みでも増やさない（要修正 M-1 の追加） ----

def test_migrate_skips_claims_already_migrated_by_an_older_fingerprint(client):
    """目的: 指紋の式が変わる前（claim_id 無し・6 桁丸め）に移行した DB へ流しても、同じ主張を
    2 件に増やさない。判定は claim_id で行い、--undo の後は再び写せる。

    根拠: レビュー重大（2026-11-29）。M-1 で指紋の式を変えたため、旧版で移行済みの DB では
    指紋の集合による判定が外れ、legacy 行が主張ごとに 2 件になっていた。
    """
    art(31, [("Foo", "model")], facts=[fact("Foo", "R9700 で 60 tok/s を達成する", "60")])
    with news_db.session() as db:
        first = measure_store.migrate_claims(db)
        db.commit()
        assert first == {"scanned": 1, "added": 1, "skipped": 0, "undone": 0}, first
        row = db.scalar(select(Measurement))
        row.fingerprint = "old-format:" + row.fingerprint   # 旧版の指紋（式が違う）を模す
        db.commit()
    with news_db.session() as db:
        second = measure_store.migrate_claims(db)
        db.commit()
        assert second == {"scanned": 1, "added": 0, "skipped": 1, "undone": 0}, second
        assert db.scalar(select(func.count(Measurement.id))) == 1
    with news_db.session() as db:
        measure_store.migrate_claims(db, undo=True)
        db.commit()
    with news_db.session() as db:
        third = measure_store.migrate_claims(db)
        db.commit()
        assert third["added"] == 1 and db.scalar(select(func.count(Measurement.id))) == 1


def test_migrate_does_not_skip_a_new_claim_that_reused_the_id(client):
    """目的: 旧版の移行分と claim_id が同じでも、中身（文書・文・値・単位・指標）が違えば写す。

    根拠: レビュー小（2026-11-29）。claims を作り直すと id が再利用され得る。claim_id だけで skip
    すると、新しい主張を黙って落とす。判定は中身も比べる。
    """
    art(31, [("Foo", "model")], facts=[fact("Foo", "R9700 で 60 tok/s を達成する", "60")])
    with news_db.session() as db:
        assert measure_store.migrate_claims(db)["added"] == 1
        db.commit()
        claim = db.scalar(select(Claim))
        row = db.scalar(select(Measurement))
        row.claim_id = claim.id                       # 同じ id
        row.subject_text = "RTX 5090 で 999 tok/s を達成する"   # 中身は別の主張
        row.value = 999.0
        row.fingerprint = "old-format:" + row.fingerprint       # 旧版の指紋（式が違う）を模す
        db.commit()
    with news_db.session() as db:
        again = measure_store.migrate_claims(db)
        db.commit()
        assert again["added"] == 1 and again["skipped"] == 0, again
        assert db.scalar(select(func.count(Measurement.id))) == 2


# ---- ⑨ 条件だけが変わった主張を移行し直す（再レビュー要修正） ----

def test_migration_is_idempotent_after_units_were_saved_in_an_older_notation(client):
    """目的: 旧版が単位を小文字のまま保存した DB（gb・usd）を、単位を正規化する新版で移行し直しても
    同じ測定を 2 件にしない。

    根拠: 再レビュー要修正（2026-11-29）。移行済みの行を探す鍵に保存済みの単位をそのまま使うと、
    gb→GB・usd→USD の正規化で鍵が変わり、同じ主張を新しい行として足していた（冪等の破れ）。
    """
    art(41, [("Foo", "model")], facts=[
        fact("Foo", "メモリは 32 GB を積む", "32", hw="R9700"),
        fact("Foo", "価格は $699 だった", "699", kind="price"),
    ])
    with news_db.session() as db:
        first = measure_store.migrate_claims(db)
        db.commit()
        assert first["added"] == 2, first
        assert {row.unit for row in db.scalars(select(Measurement))} == {"GB", "USD"}
    # 旧版の保存の形（単位を小文字のままにし、その単位で指紋も計算した）にする。
    with news_db.session() as db:
        for row in db.scalars(select(Measurement)):
            conds = set(db.execute(select(MeasurementCond.key, MeasurementCond.value_norm)
                                   .where(MeasurementCond.measurement_id == row.id)))
            old_unit = row.unit.casefold()
            row.unit = old_unit
            row.fingerprint = measure_store.fingerprint(
                row.doc_id, row.entity_id, row.subject_text, row.metric_id, row.value,
                old_unit, conds, row.block_id, row.span_start, claim_id=row.claim_id)
        db.commit()
        before = _counts(db)
    with news_db.session() as db:
        again = measure_store.migrate_claims(db)
        db.commit()
        assert again == {"scanned": 2, "added": 0, "skipped": 2, "undone": 0}, again
        assert _counts(db) == before


def test_changed_claim_cond_replaces_only_the_migrated_conditions(client):
    """目的: claims.cond だけが後から変わったとき、移行を流し直すと measurement_conds を入れ替える。

    根拠: 再レビュー要修正（2026-11-29）。指紋の判定の前に「同じ claim_id・中身」で skip していたため、
    古い条件が残り、claim_cond_from_measurements が元の主張と食い違っていた。claims は書き換えず、
    移行した測定の条件だけを入れ替える。
    """
    art(30, [("Foo", "model")], facts=[
        fact("Foo", "R9700 で 60 tok/s を達成する", "60", hw="R9700", quant="Q4_K_M")])
    with news_db.session() as db:
        first = measure_store.migrate_claims(db)
        db.commit()
        assert first == {"scanned": 1, "added": 1, "skipped": 0, "undone": 0}, first
        claim = db.scalar(select(Claim))
        claim_id = claim.id
        claim.cond = json.dumps({"hw": "RTX 5090", "quant": "Q4_K_M"}, ensure_ascii=False)
        db.commit()
    with news_db.session() as db:
        second = measure_store.migrate_claims(db)
        db.commit()
        assert second == {"scanned": 1, "added": 1, "skipped": 0, "undone": 0}, second
        assert db.scalar(select(func.count(Measurement.id))) == 1
        assert measure_store.claim_cond_from_measurements(db, claim_id) == {
            "quant": "Q4_K_M", "hw": "RTX 5090"}
        assert db.scalar(select(func.count(MeasurementCond.id))) == 2
    with news_db.session() as db:
        third = measure_store.migrate_claims(db)
        db.commit()
        assert third == {"scanned": 1, "added": 0, "skipped": 1, "undone": 0}, third
        assert db.scalar(select(func.count(MeasurementCond.id))) == 2
        assert db.scalar(select(Claim.cond)) == json.dumps(
            {"hw": "RTX 5090", "quant": "Q4_K_M"}, ensure_ascii=False)   # claims は触らない
