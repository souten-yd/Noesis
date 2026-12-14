"""目的: 測定の取り出しの仕事（measure_job）が、取り出しの済んだ記事から測定を 1 記事 1 回・まとめて保存し、物に結び付け、再実行で増えず、
設定 measure.read_compare・read_entity で /metrics/compare と変化と矛盾の読む元が切り替わる（取り出しの済んだ文書の claims は読まない＝二重に並ばない）こと。
根拠: MEASUREMENT.md §6（接続）・利用者の指示（既定は claims のまま・切り替えは写しで確かめてから）。合成のデータだけ・LLM なし・外へ通信しない。"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select

from noesis import db as news_db, extract, kg, measure_job, settings, ztext
from noesis.db import Measurement, NewsBody, NewsItem
from tests.test_kg import art
from tests.test_watch_bench import fact

URL = "/api/v1/metrics/compare"
BODY = "Foo は R9700 で 60 tok/s が出た。\n"


def _article():
    aid = art(1, [("Foo", "model")], facts=[fact("Foo", "Foo は 55 tok/s", "55 tok/s")])
    with news_db.session() as db:
        db.add(NewsBody(item_id=aid, state=1, body=ztext.pack(BODY), raw_len=len(BODY), reason="", at=datetime.now(timezone.utc)))
        db.get(NewsItem, aid).body_state = 1
        db.get(NewsItem, aid).extract_v = extract.EXTRACT_VERSION      # 取り出し済み（この仕事の対象）
        db.commit()
    return aid


def _groups(client):
    r = client.get(URL, params={"thing": "Foo", "metric": "tok/s"})
    assert r.status_code == 200, r.text
    return [(p["value"], p.get("measurement_id") is not None) for g in r.json()["things"][0]["groups"] for p in g["points"]]


def test_job_saves_binds_and_is_idempotent(client):
    aid = _article()
    arts = [a for a in measure_job.pick(10) if a["id"] == aid]
    assert arts and arts[0]["level"] == measure_job.DONE_BODY
    info = measure_job.process(arts)
    assert info["articles"] == 1 and info["added"] == 1 and info["bound"] == 1
    with news_db.session() as db:
        m = db.scalars(select(Measurement)).one()
        assert (m.value, m.status) == (60.0, "active") and m.entity_id is not None
    again = measure_job.process(arts)
    assert again["added"] == 0 and again["skipped"] == 1


def test_read_from_switches_source_without_double_counting(client):
    aid = _article()
    measure_job.process([a for a in measure_job.pick(10) if a["id"] == aid])
    assert settings.load()["measure"]["read_compare"] == settings.load()["measure"]["read_entity"] == "claims"
    assert _groups(client) == [(55.0, False)]                      # 既定は claims のまま（測定の表は読まない）
    cfg = settings.load()
    settings.save({**cfg, "measure": {"extract_enabled": True, "read_compare": "measurements", "read_entity": "claims"}})
    assert _groups(client) == [(60.0, True)]                       # 取り出しの済んだ文書の claims（55）は読まない
    settings.save({**cfg, "measure": {"extract_enabled": True, "read_compare": "claims", "read_entity": "claims"}})
    assert _groups(client) == [(55.0, False)]                      # 戻せる


def test_history_reads_measurements_when_switched(client):
    aid = _article()
    measure_job.process([a for a in measure_job.pick(10) if a["id"] == aid])
    with news_db.session() as db:
        ent = measure_job.measure_store.entity_measurements  # noqa: F841 - 公開の関数があること
        eid = db.scalar(select(Measurement.entity_id))
        before = kg.history(db, eid)
    cfg = settings.load()
    settings.save({**cfg, "measure": {"extract_enabled": True, "read_compare": "measurements", "read_entity": "claims"}})
    with news_db.session() as db:
        assert [e["value"] for s in kg.history(db, eid)["series"] for e in s["entries"]] == ["55 tok/s"]      # 比べる側だけの切り替えでは、物の側は claims のまま
    settings.save({**cfg, "measure": {"extract_enabled": True, "read_compare": "measurements", "read_entity": "measurements"}})
    with news_db.session() as db:
        after = kg.history(db, eid)
    assert [e["value"] for s in before["series"] for e in s["entries"]] == ["55 tok/s"]
    assert [e["value"] for s in after["series"] for e in s["entries"]] == ["60tok/s"]


def test_numeric_llm_pass_stops_when_entity_side_reads_measurements(client):
    """目的: 読む元が測定の表に切り替わったら、LLM の数値パス（numeric）は止まる（二重に取り出さない）。既定（claims）では動く設定のまま。"""
    from noesis import numeric

    cfg = settings.load()
    assert numeric._enabled(cfg["llm"]) is True      # noqa: SLF001
    settings.save({**cfg, "measure": {"extract_enabled": True, "read_compare": "measurements", "read_entity": "claims"}})
    assert numeric._enabled(settings.load()["llm"]) is True      # 比べる側だけの切り替えでは、claims を読む側が残るので numeric は続く
    settings.save({**cfg, "measure": {"extract_enabled": True, "read_compare": "measurements", "read_entity": "measurements"}})
    assert numeric._enabled(settings.load()["llm"]) is False      # noqa: SLF001


def test_legacy_marks_are_picked_again_to_fix_binding(client):
    """目的: 結び付けの旧い版の印（meas_v 1・2・11・12・13・14）の記事を、もう一度流して結び付けを直すこと（版 4 の本文の印 16 は流さない。抜粋の印 11 は本文が取れていれば流す）。根拠: 評価 2026-12-13（subject に合わない物へ結ばない・3 段目の別の固有名・順位とたとえの数）。"""
    aid = _article()
    for mark, expect in ((1, True), (2, True), (11, True), (12, True), (13, True), (14, True), (measure_job.DONE_EXCERPT, True), (measure_job.DONE_BODY, False)):
        with news_db.session() as db:
            db.get(NewsItem, aid).meas_v = mark
            db.commit()
        assert (aid in [a["id"] for a in measure_job.pick(10)]) is expect, mark


def test_measure_settings_save_roundtrip_and_reject_invalid(client):
    # 目的: 設定の画面から送る 3 つの値（extract_enabled・read_compare・read_entity）が保存の往復で保たれ、不正な読む元は 422 で拒否され設定は変わらない
    cfg = settings.load()
    body = {**cfg, "measure": {"extract_enabled": False, "read_compare": "measurements", "read_entity": "measurements"}}
    r = client.put("/api/v1/news/settings", json=body)
    assert r.status_code == 200
    assert client.get("/api/v1/news/settings").json()["settings"]["measure"] == {"extract_enabled": False, "read_compare": "measurements", "read_entity": "measurements"}
    bad = client.put("/api/v1/news/settings", json={**cfg, "measure": {"extract_enabled": True, "read_compare": "bogus", "read_entity": "claims"}})
    assert bad.status_code == 422
    assert settings.load()["measure"]["read_compare"] == "measurements"
