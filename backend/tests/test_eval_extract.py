"""目的: tools/eval_extract（物・関係・主張の抽出の質の物差し）の一致の判定（名前の正規化・別名・向き・述語）と数え方を、作りもののデータで固定する。

根拠: 2026-11-30 評価「精度の課題と第二の脳への寄与」（物の誤り 38%・関係の誤り 38%・確かさが全部 0.7・物差しが無い）。
物差し自体の判定が曖昧だと前後の比較が意味を失うので、規則を試験で固定する（規則の定義は tools/eval_extract/names.py の 1 か所）。
作りもの（合成）の正解・合成の DB だけを使う。外へ通信しない・LLM は呼ばない・本番の DB に触れない。
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from qnapnewshub import db as ndb
from qnapnewshub import ztext
from tools.eval_extract import __main__ as cli
from tools.eval_extract import dbread, gold, names, report, score

NOW = datetime(2026, 11, 30, tzinfo=timezone.utc)


# ---- 名前の正規化と一致 ----

def test_variants_normalize_case_width_symbols_and_parentheses():
    assert "gpt4o" in names.variants("GPT-4o")
    assert names.variants("ＧＰＴ－４ｏ") == names.variants("gpt 4o")            # 全角・大文字小文字・記号・空白は同じ
    v = names.variants("グランド・セフト・オートVI(GTA6)")
    assert {"グランドセフトオートvi", "gta6"} <= v                                 # 括弧の中を除いた形と括弧の中の両方
    assert "グランドセフトオートvi" in names.variants("グランド・セフト・オートVI（GTA6）")      # 全角括弧も同じ
    assert names.variants("The Old Republic") >= {"theoldrepublic", "oldrepublic"}  # 先頭の冠詞


def test_short_keys_are_never_used():
    assert names.variants("A") == set() and names.variants("") == set()
    assert not names.same_thing(names.variants("AI"), names.variants("A"))


def test_match_is_exact_key_not_substring():
    assert names.same_thing(names.variants("Claude Code"), names.variants("claude-code"))
    assert not names.same_thing(names.variants("Claude"), names.variants("Claude Code"))      # 部分文字列は一致にしない


def test_fragment_compound_and_generic_classification():
    gold_keys = names.surface_keys(["Sony INZONE Buds"])
    assert names.relation_of_keys("inzone", gold_keys) == "fragment"
    assert names.relation_of_keys("sonyinzonebudsgamingearbuds", gold_keys) == "compound"
    assert names.relation_of_keys("nintendo", gold_keys) == ""
    assert names.looks_generic("history") and names.looks_generic("水砲") and not names.looks_generic("GPT-4o")
    assert not names.looks_generic("Claude") and not names.looks_generic("メカニカルキーボード")


# ---- 正解の形の検査 ----

def good_doc(**kw):
    d = {"article_id": 1, "title": "t", "body_sha256": "x", "status": "ok", "lang": "en",
         "entities": [{"name": "Foo", "type": "software", "aliases": []}, {"name": "Bar Inc", "type": "org", "aliases": ["Bar"]}],
         "relations": [{"subject": "Foo", "predicate": "made_by", "object": "Bar Inc", "quote": "Foo by Bar"}], "claims": []}
    d.update(kw)
    return d


def test_gold_validation_catches_vocabulary_and_dangling_names():
    assert gold.validate(good_doc()) == []
    bad = good_doc(entities=[{"name": "Foo", "type": "gadget", "aliases": []}])
    assert any("種類" in e for e in gold.validate(bad))
    assert any("述語" in e for e in gold.validate(good_doc(relations=[{"subject": "Foo", "predicate": "owns", "object": "Bar Inc", "quote": "q"}])))
    assert any("物に無い" in e for e in gold.validate(good_doc(relations=[{"subject": "Foo", "predicate": "uses", "object": "Nope", "quote": "q"}])))
    assert any("根拠" in e for e in gold.validate(good_doc(relations=[{"subject": "Foo", "predicate": "uses", "object": "Bar Inc", "quote": ""}])))


# ---- 突き合わせ ----

def dbe(i, name, typ="software", count=1, aliases=()):
    return {"id": i, "name": name, "type": typ, "article_count": count, "keys": names.surface_keys([name, *aliases]), "own_keys": names.variants(name)}


def dbr(i, s, o, typ, conf=0.7, tier="exact"):
    return {"id": i, "s": s, "o": o, "type": typ, "conf": conf, "status": "extracted", "evidence_count": 1, "tier": tier, "grounded": tier == "exact", "ev_conf": 0.7}


HEAD = {"title": "Foo from Bar Inc", "summary": "Foo is out", "body": "Foo is a tool by Bar Inc and Baz.", "extract_v": 1}


def gold3():
    return good_doc(entities=[{"name": "Foo", "type": "software", "aliases": ["フー"]}, {"name": "Bar Inc", "type": "org", "aliases": ["Bar"]},
                              {"name": "Baz Tool", "type": "software", "aliases": []}],
                    relations=[{"subject": "Foo", "predicate": "made_by", "object": "Bar Inc", "quote": "q"},
                               {"subject": "Foo", "predicate": "competes", "object": "Baz Tool", "quote": "q"}],
                    claims=[{"about": "Foo", "kind": "price", "text": "costs $1,200"}])


def test_entity_matching_alias_type_dup_media_fragment_generic():
    db = {"entities": [dbe(1, "Foo", "tech", 9), dbe(2, "フー", "software", 1), dbe(3, "Bar", "org", 3), dbe(4, "Baz", "software"),
                       dbe(5, "ExampleNews", "org"), dbe(6, "Bar Inc Holdings Ltd", "org"), dbe(7, "gadget", "other")],
          "relations": [], "claims": []}
    a = score.score_article(gold3(), HEAD, db, {"examplenews"})
    cls = {e["name"]: e["class"] for e in a["ents"]}
    assert cls == {"Foo": "一致", "フー": "重複（名寄せ漏れ）", "Bar": "一致", "Baz": "断片", "ExampleNews": "媒体名", "Bar Inc Holdings Ltd": "複合", "gadget": "一般語の疑い"}
    assert next(e for e in a["ents"] if e["name"] == "Foo")["type_ok"] is False         # 種類違いは一致のまま別に数える
    assert a["gold_hit"] == [True, True, False]


def test_entity_prf_and_reach_only_counts_title_and_excerpt():
    db = {"entities": [dbe(1, "Foo"), dbe(2, "Bar Inc", "org")], "relations": [], "claims": []}
    a = score.score_article(gold3(), HEAD, db, set())
    s = score.summarize([a])
    assert s["entity"]["tp"] == 2 and s["entity"]["gold"] == 3 and s["entity"]["db"] == 2
    assert s["entity"]["p"] == 1.0 and round(s["entity"]["r"], 3) == 0.667
    assert s["entity_reach"] == {"gold": 2, "hit": 2, "r": 1.0}                        # Baz Tool は題・抜粋に無いので到達しない物から外す
    assert s["entity_buckets"]["1"]["n"] == 2


def test_relation_direction_predicate_and_missing_end():
    ents = [dbe(1, "Foo"), dbe(2, "Bar Inc", "org"), dbe(3, "Baz Tool"), dbe(4, "Stray")]
    rels = [dbr(10, 1, 2, "made_by"),          # 一致
            dbr(11, 3, 1, "competes"),         # 向きなしの述語は向きが逆でも一致
            dbr(12, 2, 1, "made_by"),          # 向き違い
            dbr(13, 1, 2, "uses"),             # 述語違い（同じ 2 物）
            dbr(14, 1, 4, "uses"),             # 端が正解の物でない
            dbr(15, 3, 2, "uses")]             # 両端は正解の物だが正解に無い関係
    a = score.score_article(gold3(), HEAD, {"entities": ents, "relations": rels, "claims": []}, set())
    cls = {r["id"]: r["class"] for r in a["rels"]}
    assert cls == {10: "一致", 11: "一致", 12: "向き違い", 13: "述語違い", 14: "端が正解の物でない", 15: "正解に無い関係"}
    s = score.summarize([a])
    assert s["relation"]["tp"] == 2 and s["relation"]["gold"] == 2 and s["relation"]["r"] == 1.0
    assert s["relation_both_ends"] == {"n": 5, "tp": 2, "p": 0.4}
    assert s["relation_pair"]["p"] == 4 / 6 and s["relation_pair"]["r"] == 1.0


def test_duplicate_entity_does_not_hide_relation_and_duplicate_relation_counts_once():
    ents = [dbe(1, "Foo"), dbe(2, "フー"), dbe(3, "Bar Inc", "org")]
    rels = [dbr(10, 1, 3, "made_by"), dbr(11, 2, 3, "made_by")]       # 割れた物（フー）が持つ同じ関係
    a = score.score_article(gold3(), HEAD, {"entities": ents, "relations": rels, "claims": []}, set())
    assert [r["class"] for r in a["rels"]] == ["一致", "重複"]


def test_confidence_table_and_tiers_separate_good_from_bad():
    ents = [dbe(1, "Foo"), dbe(2, "Bar Inc", "org"), dbe(3, "Baz Tool")]
    rels = [dbr(10, 1, 2, "made_by", conf=0.9), dbr(11, 1, 3, "uses", conf=0.3, tier="none")]
    a = score.score_article(gold3(), HEAD, {"entities": ents, "relations": rels, "claims": []}, set())
    s = score.summarize([a])
    by_t = {t["t"]: t for t in s["conf_table"]}
    assert by_t[0.0]["n"] == 2 and by_t[0.0]["tp"] == 1 and by_t[0.9]["n"] == 1 and by_t[0.9]["p"] == 1.0
    assert s["relation_ungrounded"] == {"n": 1, "of": 2}
    assert s["tier_table"][0]["n"] == 1 and s["tier_table"][2]["n"] == 2


def test_claim_recall_uses_numbers_only():
    db = {"entities": [], "relations": [], "claims": [{"kind": "price", "text": "Foo is $1,200 today", "value": "1200", "entity_id": 1}]}
    a = score.score_article(gold3(), HEAD, db, set())
    assert (a["claims_total"], a["claims_hit"]) == (1, 1)
    db["claims"][0]["text"] = "Foo is cheap"
    db["claims"][0]["value"] = ""
    assert score.score_article(gold3(), HEAD, db, set())["claims_hit"] == 0


def test_summarize_handles_empty_denominators():
    s = score.summarize([score.score_article(good_doc(entities=[], relations=[], claims=[]), HEAD, {"entities": [], "relations": [], "claims": []}, set())])
    assert s["entity"]["p"] == 0.0 and s["relation"]["r"] == 0.0 and s["conf_table"][0]["n"] == 0


# ---- 合成の DB を読み取り専用で通す（実際の表の形に追従する）----

@pytest.fixture()
def synthetic_db(tmp_path):
    path = tmp_path / "news" / "news.sqlite3"
    path.parent.mkdir()
    engine = create_engine(f"sqlite:///{path}")
    ndb.Base.metadata.create_all(engine)
    body = "Foo is a tool by Bar Inc."
    with Session(engine) as s:
        s.add(ndb.NewsItem(id=1, kind="news", source="ExampleNews", source_key="k", title="Foo from Bar Inc", url="https://example.com/a",
                           summary="Foo is out", published_at=NOW, extract_v=1))
        s.add(ndb.NewsBody(item_id=1, state=1, body=ztext.pack(body), raw_len=len(body)))
        s.add(ndb.Document(id=1, kind="news", ident="n1", sensitivity="public", ai_use="allowed"))
        s.add(ndb.NewsDocument(news_item_id=1, document_id=1))
        s.add_all([ndb.Entity(id=1, key="foo", name="Foo", type="software", article_count=1), ndb.Entity(id=2, key="barinc", name="Bar Incorporated", type="org", article_count=1)])
        s.add(ndb.EntityAlias(entity_id=2, alias="Bar Inc"))
        s.add_all([ndb.ArticleEntity(article_id=1, entity_id=1), ndb.ArticleEntity(article_id=1, entity_id=2)])
        s.add(ndb.Relationship(id=1, subject_id=1, object_id=2, type="made_by", confidence=0.7, status="extracted", evidence_count=1))
        s.add(ndb.Evidence(document_id=1, relationship_id=1, quote="Foo is a tool by Bar Inc", quote_hash="h", grounded=True, confidence=0.7, tier="exact"))
        s.add(ndb.Claim(article_id=1, entity_id=1, kind="price", text="costs $1,200", value="1200"))
        s.commit()
    engine.dispose()
    return path


def write_gold(tmp_path, body, **kw):
    import hashlib

    d = tmp_path / "gold"
    d.mkdir()
    doc = good_doc(body_sha256=hashlib.sha256(body.encode()).hexdigest(), entities=[{"name": "Foo", "type": "software", "aliases": []},
                   {"name": "Bar Inc", "type": "org", "aliases": []}], claims=[{"about": "Foo", "kind": "price", "text": "costs $1,200"}], **kw)
    (d / "1.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    return d


def test_end_to_end_reads_db_read_only_and_writes_markdown(synthetic_db, tmp_path, capsys):
    gdir = write_gold(tmp_path, "Foo is a tool by Bar Inc.")
    before = synthetic_db.read_bytes()
    out = tmp_path / "res.md"
    rc = cli.main(["--data", str(synthetic_db), "--gold", str(gdir), "--out", str(out), "--json", str(tmp_path / "res.json")])
    assert rc == 0 and synthetic_db.read_bytes() == before                                       # 何も書かない
    md = out.read_text(encoding="utf-8")
    assert "一致の判定の規則と限界" in md and "確かさ（confidence）の閾値ごと" in md and "物の記事数別" in md
    res = json.loads((tmp_path / "res.json").read_text(encoding="utf-8"))
    assert res["all"]["entity"]["tp"] == 2 and res["all"]["relation"]["tp"] == 1 and res["all"]["claims"]["hit"] == 1     # 別名 "Bar Inc" で一致
    assert "物 P 1.000" in capsys.readouterr().out


def test_db_is_opened_read_only(synthetic_db):
    conn = dbread.open_ro(synthetic_db)
    with pytest.raises(Exception):
        conn.execute("DELETE FROM entities")
    conn.close()


def test_check_gold_flags_changed_body_and_missing_article(synthetic_db, tmp_path, capsys):
    gdir = write_gold(tmp_path, "different body")
    assert cli.main(["--data", str(synthetic_db), "--gold", str(gdir), "--check-gold"]) == 1
    assert "[1]" in capsys.readouterr().out
    (gdir / "1.json").write_text(json.dumps(good_doc(article_id=99, body_sha256="x")), encoding="utf-8")
    assert cli.main(["--data", str(synthetic_db), "--gold", str(gdir), "--check-gold"]) == 2


def test_hold_articles_are_excluded_from_counts(synthetic_db, tmp_path):
    gdir = write_gold(tmp_path, "Foo is a tool by Bar Inc.", hold_reason="x")
    p = gdir / "1.json"
    doc = json.loads(p.read_text(encoding="utf-8"))
    doc["status"] = "hold"
    p.write_text(json.dumps(doc), encoding="utf-8")
    res = cli.run(synthetic_db, gdir)
    assert res["meta"]["n_ok"] == 0 and res["meta"]["n_hold"] == 1 and res["all"]["articles"] == 0
    assert "対象: 正解 0 記事" in report.render(res)


def test_split_dev_confirm_is_even_odd_by_sorted_id_and_excludes_hold():
    """目的: 過学習を防ぐ分け方（id 昇順の偶数番目＝開発用・奇数番目＝確認用・hold は除く）を固定する。規則は開発用だけを見て作り、確認用は最後に 1 回だけ測る。
    根拠: 2026-11-30 利用者「正解の記事 id を昇順に並べ、偶数番目を開発用・奇数番目を確認用に分ける」。"""
    docs = [{"article_id": i, "status": "ok"} for i in (30, 5, 12, 7, 100)] + [{"article_id": 9, "status": "hold"}]
    dev = [d["article_id"] for d in gold.split(docs, "dev") if d["status"] == "ok"]
    conf = [d["article_id"] for d in gold.split(docs, "confirm") if d["status"] == "ok"]
    assert dev == [30, 5, 100] and conf == [12, 7] or (sorted(dev) == [5, 12, 100] and sorted(conf) == [7, 30])
    assert sorted(dev + conf) == [5, 7, 12, 30, 100] and not set(dev) & set(conf)
    assert len(gold.split(docs, "all")) == len(docs)
    with pytest.raises(gold.GoldError):
        gold.split(docs, "x")
