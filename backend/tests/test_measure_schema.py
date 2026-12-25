"""目的: 測定の 3 つの表が古い DB を開いたときに加算で作られ、既存の claims が一切変わらないことを確かめる（C2 の土台）。
根拠: MEASUREMENT 2.2「加算だけの移行。既存の表は消さない・書き換えない」・6 章 C2（移行の前後で compare の答えが壊れない）。
外への通信・LLM は使わない。評価用の実データは使わず、合成の 1 行だけを使う。
"""
from __future__ import annotations

from sqlalchemy import create_engine, inspect, text

from noesis import db as news_db


def _old_db(path) -> None:
    """測定の表が無い古い DB を模擬する（claims には 1 行入れる）。"""
    eng = create_engine(f"sqlite:///{path}")
    news_db.Base.metadata.create_all(eng)
    with eng.begin() as conn:
        conn.execute(text("INSERT INTO claims (id, article_id, entity_id, kind, text, value, model, prompt_version, created_at, "
                          "cond, document_id, sensitivity, ai_use) VALUES (7, 11, 3, 'benchmark', 'R9700 で 60 tok/s', '60', "
                          "'m/x', 'ex4', '2026-01-01 00:00:00', '{\"hw\": \"R9700\"}', 2, 'public', 'allowed')"))
        for table in ("measurement_conflicts", "measurement_conds", "measurements"):
            conn.execute(text(f"DROP TABLE {table}"))
    eng.dispose()


def test_opening_old_db_adds_three_tables_and_keeps_claims(tmp_path):
    """目的: measurements の無いファイルを開くと 3 表・列・索引ができ、measure_domains は作らず、claims の行はそのまま。2 回開いても増えない。"""
    file = tmp_path / "old.sqlite3"
    _old_db(file)
    eng = news_db._open(file)  # noqa: SLF001
    try:
        info = inspect(eng)
        names = set(info.get_table_names())
        assert {"measurements", "measurement_conds", "measurement_conflicts"} <= names
        assert "measure_domains" not in names      # 分野は measure_vocab.DOMAINS の辞書で足りる

        cols = {c["name"] for c in info.get_columns("measurements")}
        assert set("id doc_id doc_hash claim_id entity_id subject_text metric_id metric_text value value_min value_max "
                   "value_text unit unit_text stat method scenario measured_at stated_at sensitivity ai_use span_start "
                   "span_end block_id extractor confidence status fingerprint created_at".split()) <= cols
        fks = {f["referred_table"]: f["options"].get("ondelete") for f in info.get_foreign_keys("measurements")}
        assert fks["documents"] == "CASCADE" and fks["entities"] == "SET NULL"
        assert all(f["referred_table"] != "claims" for f in info.get_foreign_keys("measurements"))
        indexes = [set(i["column_names"]) for i in info.get_indexes("measurements")]
        assert {"entity_id", "metric_id"} in indexes
        assert any({"doc_id"} == i for i in indexes)
        # 区分・状態はほぼ全行が同じ値。全行の索引があると SQLite がこれを選び、物で引けば数行の所を全件なめる（2026-12-25）。公開でない行だけの索引はよい
        whole = [set(i["column_names"]) for i in info.get_indexes("measurements") if "sqlite_where" not in (i.get("dialect_options") or {})]
        assert not any(i in ({"sensitivity"}, {"status"}) for i in whole) and "ix_measurements_restricted" in {i["name"] for i in info.get_indexes("measurements")}
        uniques = [u["column_names"] for u in info.get_unique_constraints("measurements")]
        assert ["fingerprint"] in uniques

        ccols = {c["name"] for c in info.get_columns("measurement_conds")}
        assert set("id measurement_id key value_text value_norm scope span_start span_end extractor confidence".split()) <= ccols
        assert {tuple(i["column_names"]) for i in info.get_indexes("measurement_conds")} >= {("key", "value_norm")}      # measurement_id は一意の制約 (measurement_id, key) の索引で引ける
        fcols = {c["name"] for c in info.get_columns("measurement_conflicts")}
        assert set("id measurement_id key value_a value_b extractor_a extractor_b created_at".split()) <= fcols

        with eng.connect() as conn:
            assert conn.execute(text("SELECT id, value, cond, sensitivity, ai_use FROM claims")).all() == [
                (7, "60", '{"hw": "R9700"}', "public", "allowed")]
    finally:
        eng.dispose()

    again = news_db._open(file)  # noqa: SLF001
    try:
        assert {t for t in inspect(again).get_table_names() if t.startswith("measurement")} == {
            "measurements", "measurement_conds", "measurement_conflicts"}
    finally:
        again.dispose()
