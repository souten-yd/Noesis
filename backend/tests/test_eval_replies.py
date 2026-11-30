"""目的: `eval-extract --replies`（保存した LLM の返事を本番と同じ検査・後処理に通して採点する道）が、壊れた JSON と正しい JSON を決めた通りに扱うことを、作りものの返事 2 件で固定する。

根拠: 2026-11-30 のモデル比較（関係の取り出し）。返事を保存して同じ検査・後処理に通せば、モデルごとの差が回ごとのぶれに埋もれない（AGENTS.md「LLM の出力の検査を比べるときは返事を保存して各版に通す」）。
前提: 壊れた JSON の塊は「JSON が壊れた塊」に数え、その記事は何も取り出せなかった扱い（再現率が 0）。正しい JSON は本番の検査（prep.parse）を通り、後処理で取得元の名前が外れる。
作りものの DB・返事だけを使う。LLM は呼ばない・通信しない・本番の DB に触れない。
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from qnapnewshub import db as ndb
from tools.eval_extract import replies

NOW = datetime(2026, 11, 30, tzinfo=timezone.utc)
SRC = "Foo from Bar Inc Foo is a tool by Bar Inc."
GOOD = {"1": {"ja": "", "entities": [{"name": "Foo", "type": "software"}, {"name": "Bar Inc", "type": "org"}, {"name": "ExampleNews", "type": "org"}], "facts": [],
              "relations": [{"subject": "Foo", "type": "made_by", "object": "Bar Inc", "quote": "Foo is a tool by Bar Inc."}]}}


def envelope(content: str) -> str:
    return json.dumps({"choices": [{"message": {"content": content}}]})


@pytest.fixture()
def setup(tmp_path):
    path = tmp_path / "news" / "news.sqlite3"
    path.parent.mkdir()
    engine = create_engine(f"sqlite:///{path}")
    ndb.Base.metadata.create_all(engine)
    with Session(engine) as s:
        for i in (1, 2):
            s.add(ndb.NewsItem(id=i, kind="news", source="ExampleNews", source_key=f"k{i}", title="Foo from Bar Inc", url=f"https://example.com/{i}", summary="s", published_at=NOW, extract_v=1))
        s.commit()
    engine.dispose()
    g = tmp_path / "gold"
    g.mkdir()
    for i in (1, 2):
        doc = {"article_id": i, "title": "t", "lang": "en", "body_sha256": hashlib.sha256(b"x").hexdigest(), "status": "ok",
               "entities": [{"name": "Foo", "type": "software", "aliases": []}, {"name": "Bar Inc", "type": "org", "aliases": []}],
               "relations": [{"subject": "Foo", "predicate": "made_by", "object": "Bar Inc", "quote": "Foo is a tool by Bar Inc"}], "claims": []}
        (g / f"{i}.json").write_text(json.dumps(doc), encoding="utf-8")
    raw = {"provider": "openrouter", "model": "fake/model", "parallel": 1, "batch": 1, "wall_seconds": 12.5, "parts": [
        {"ids": [1], "seconds": 1, "error": "", "raw": envelope(json.dumps(GOOD)), "source_texts": [SRC]},
        {"ids": [2], "seconds": 1, "error": "", "raw": envelope('{"1": {"entities": [{"name": "Foo", "type": "soft'), "source_texts": [SRC]}]}
    rp = tmp_path / "raw-fake.json"
    rp.write_text(json.dumps(raw), encoding="utf-8")
    return path, g, rp


def test_broken_json_is_counted_and_good_json_passes_real_checks(setup):
    db, g, rp = setup
    r = replies.evaluate(replies.load_raw(rp), db, g)
    assert (r["parts"], r["failed"], r["broken"], r["no_extract"], r["articles"]) == (2, 0, 1, 1, 2)      # 壊れた塊は失敗ではなく「JSON 壊れ」。その記事は取り出し無し
    before, after = r["splits"]["all"]["before"], r["splits"]["all"]["after"]
    assert before["entity"]["db"] == 3 and before["entity"]["tp"] == 2      # 取得元の名前 ExampleNews も物になる
    assert after["entity"]["db"] == 2 and after["entity"]["p"] == 1.0       # 後処理（thing_filter.reject の source）で外れる
    assert after["entity"]["r"] == 0.5 and after["relation"]["tp"] == 1 and after["relation"]["r"] == 0.5      # 壊れた記事の分だけ再現率が半分
    assert after["relation"]["p"] == 1.0                                    # 確かさが 0.45 以上の根拠つき関係


def test_failed_part_and_cli_output(setup, tmp_path):
    db, g, rp = setup
    raw = json.loads(rp.read_text())
    raw["parts"][1] = {**raw["parts"][1], "error": "HTTP 429", "raw": ""}
    rp.write_text(json.dumps(raw), encoding="utf-8")
    out = tmp_path / "o.md"
    assert replies.main([str(rp)], db, g, out, None) == 0
    text = out.read_text(encoding="utf-8")
    assert "fake/model" in text and "1/2" in text and "未適用" in text      # 失敗した塊 1/2・未適用の一覧が出る


def test_stages_count_dropped_relations_by_stage(setup):
    """目的: 後処理の段ごとの内訳（stages）が、物の除外（題に出ないプラットフォームなど）・確かさが閾値未満で捨てた関係を、前で当たり（TP を失う）かはずれ（FP を消す）かで数え、
    述語の選び直し（rewrite）は前後の分類つきで出す。
    根拠: 2026-12-01 関係の後処理の直し。「後処理が正しい関係を何本失うか」を段ごとに一覧にできなかった（e05 の返事で TP 85 → 59 の内訳が数えられなかった）。"""
    db, g, rp = setup
    data = {"1": {"ja": "", "entities": [{"name": "Foo", "type": "software"}, {"name": "Bar Inc", "type": "org"}, {"name": "Baz", "type": "software"}, {"name": "Qux", "type": "software"}, {"name": "GitHub", "type": "software"}],
                  "facts": [], "relations": [
                      {"subject": "Foo", "type": "made_by", "object": "Bar Inc", "quote": "Foo is a tool by Bar Inc."},
                      {"subject": "Foo", "type": "uses", "object": "GitHub", "quote": "Foo is a tool by Bar Inc."},
                      {"subject": "Baz", "type": "uses", "object": "Qux", "quote": "Foo is a tool by Bar Inc."}]}}
    raw = json.loads(rp.read_text())
    raw["parts"] = [{"ids": [1], "seconds": 1, "error": "", "raw": envelope(json.dumps(data)), "source_texts": [SRC]}]
    parsed = replies.read_parts(raw)
    heads, media, org = replies._db_inputs(db)
    from tools.eval_extract import gold

    docs = [d for d in gold.load(g) if d["article_id"] == 1]
    st = replies.stages(docs, parsed, heads, media, org)
    assert st["before_tp"] == 1 and st["after_tp"] == 1
    assert st["stages"][replies.STAGE_THING] == {"n": 1, "tp_lost": 0, "fp_removed": 1}      # Foo uses GitHub: 題に出ないプラットフォームは物にしない
    assert st["stages"][replies.STAGE_CONF] == {"n": 1, "tp_lost": 0, "fp_removed": 1}      # Baz uses Qux: 引用にも題にも端が出ない
    assert replies.STAGE_TYPES not in st["stages"]
