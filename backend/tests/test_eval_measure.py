"""目的: tools/eval_measure（抽出の独立した物差し・MEASUREMENT 5.1）の数え方と形の検査を確かめる。

根拠: MEASUREMENT 5.1・5.2（正解データは抽出器の出力から作らない・原文に無い条件 0・別の測定の誤った統合 0）。
合成の記事・合成の gold・偽物の LLM だけを使う（外へ通信しない。実データは使わない）。
"""
from __future__ import annotations

import json
import sqlite3

import pytest

from qnapnewshub import ztext
from tools.eval_measure import draft, score, sheet
from tools.eval_measure import sample as smp
from tools.eval_measure.common import body_hash, locate, read_jsonl, write_jsonl

BODY = ("RTX 4090 の decode は 60 tok/s でした。\nR9700 の decode は 45 tok/s でした。\n価格は 1,599 ドルです。\n")


def pos(text: str, needle: str, nth: int = 0) -> tuple[int, int]:
    i = -1
    for _ in range(nth + 1):
        i = text.index(needle, i + 1)
    return i, i + len(needle)


def gm(i, value_text, unit, metric, conds=(), body=BODY, nth=0):
    a, b = pos(body, value_text, nth)
    return {"id": f"a1-{i}", "metric_id": metric, "value": float(value_text.replace(",", "")), "value_text": value_text,
            "unit": unit, "span_start": a, "span_end": b, "review": "ok",
            "conds": [{"key": k, "value_text": t, "span_start": pos(body, t)[0], "span_end": pos(body, t)[1]} for k, t in conds]}


def ex(value_text, unit, metric, conds=(), body=BODY):
    a, b = pos(body, value_text)
    return {"metric_id": metric, "value": float(value_text.replace(",", "")), "value_text": value_text, "unit": unit,
            "span_start": a, "span_end": b,
            "conds": [{"key": k, "value_text": t, "span_start": pos(body, t)[0], "span_end": pos(body, t)[1]} for k, t in conds]}


def run(gold_items, ext_items, body=BODY):
    samples = {1: {"article_id": 1, "body": body, "stratum": "bench"}}
    gold = [{"article_id": 1, "measurements": gold_items}]
    return score.score(samples, gold, lambda _t: {"measurements": ext_items})


def test_exact_match():
    g = [gm(1, "60", "tok/s", "llm.decode_tps", [("hw", "RTX 4090")]), gm(2, "45", "tok/s", "llm.decode_tps", [("hw", "R9700")])]
    e = [ex("60", "tok/s", "llm.decode_tps", [("hw", "RTX 4090")]), ex("45", "tok/s", "llm.decode_tps", [("hw", "R9700")])]
    r = run(g, e)
    assert (r["number_precision"], r["number_recall"], r["cond_precision"], r["binding_accuracy"]) == (1.0, 1.0, 1.0, 1.0)
    assert r["ungrounded_conds"] == 0 and r["merge_errors"] == 0


def test_missed_and_extra():
    g = [gm(1, "60", "tok/s", "llm.decode_tps"), gm(2, "45", "tok/s", "llm.decode_tps")]
    e = [ex("60", "tok/s", "llm.decode_tps"), ex("1,599", "ドル", "price.amount")]   # 45 を取りこぼし・1,599 は gold に無い
    r = run(g, e)
    assert r["matched"] == 1 and r["number_precision"] == 0.5 and r["number_recall"] == 0.5
    assert [m["value_text"] for m in r["details"]["missed"]] == ["45"]
    assert [m["value_text"] for m in r["details"]["extra"]] == ["1,599"]


def test_unit_notation_is_normalized_but_dimension_is_not():
    g = [gm(1, "1,599", "USD", "price.amount")]
    assert run(g, [ex("1,599", "ドル", "price.amount")])["matched"] == 1          # ドル = USD
    assert run(g, [ex("1,599", "円", "price.amount")])["matched"] == 0            # 通貨は換算しない


def test_wrong_condition_lowers_precision_and_binding():
    g = [gm(1, "60", "tok/s", "llm.decode_tps", [("hw", "RTX 4090")])]
    e = [ex("60", "tok/s", "llm.decode_tps", [("hw", "R9700")])]                   # 別の測定の GPU が付いた
    r = run(g, e)
    assert r["cond_precision"] == 0.0 and r["binding_accuracy"] == 0.0 and r["cond_recall"] == 0.0


def test_missing_condition_is_recall_not_binding_error():
    g = [gm(1, "60", "tok/s", "llm.decode_tps", [("hw", "RTX 4090")])]
    r = run(g, [ex("60", "tok/s", "llm.decode_tps")])
    assert r["binding_accuracy"] == 1.0 and r["cond_recall"] == 0.0


def test_wrong_metric_breaks_binding():
    r = run([gm(1, "60", "tok/s", "llm.decode_tps")], [ex("60", "tok/s", "llm.prefill_tps")])
    assert r["matched"] == 1 and r["binding_accuracy"] == 0.0


def test_condition_from_other_measurement_counts_as_merge():
    # 45 の測定に、60 の測定の GPU（RTX 4090）が混ざった = 別の測定の誤った統合
    g = [gm(1, "60", "tok/s", "llm.decode_tps", [("hw", "RTX 4090")]), gm(2, "45", "tok/s", "llm.decode_tps", [("hw", "R9700")])]
    e = [ex("60", "tok/s", "llm.decode_tps", [("hw", "RTX 4090")]), ex("45", "tok/s", "llm.decode_tps", [("hw", "RTX 4090")])]
    r = run(g, e)
    assert r["merge_errors"] == 1 and r["cond_precision"] == 0.5


def test_ungrounded_condition_counted_even_on_unmatched_measurement():
    bad = {"key": "hw", "value_text": "H100", "span_start": 0, "span_end": 3}       # 範囲の中に H100 が無い
    e = [ex("60", "tok/s", "llm.decode_tps"), {**ex("1,599", "ドル", "price.amount"), "conds": [bad]}]   # 2 つ目は gold に無い（対応しない）
    r = run([gm(1, "60", "tok/s", "llm.decode_tps")], e)
    assert r["ungrounded_conds"] == 1


def test_overlap_is_required_and_matching_is_one_to_one():
    g = [gm(1, "60", "tok/s", "llm.decode_tps")]
    other = ex("60", "tok/s", "llm.decode_tps")
    other["span_start"], other["span_end"] = 0, 2                                   # 値は同じでも場所が違う
    assert run(g, [other])["matched"] == 0
    assert run(g, [ex("60", "tok/s", "llm.decode_tps"), ex("60", "tok/s", "llm.decode_tps")])["matched"] == 1


def test_run_writes_json_and_table_with_real_analyze(tmp_path):
    write_jsonl(tmp_path / "s.jsonl", [{"article_id": 1, "title": "t", "body": BODY, "body_hash": body_hash(BODY), "stratum": "bench"}])
    write_jsonl(tmp_path / "g.jsonl", [{"article_id": 1, "measurements": [gm(1, "1,599", "USD", "price.amount")]}])
    r = score.run(tmp_path / "s.jsonl", tmp_path / "g.jsonl", tmp_path / "r.json", tmp_path / "r.md")
    assert r["gold_measurements"] == 1 and r["extracted_measurements"] >= 1
    assert json.loads((tmp_path / "r.json").read_text())["articles"] == 1
    assert "数値 Precision" in (tmp_path / "r.md").read_text()


# ---- draft（偽物の LLM） ----
def fake_reply(items):
    return lambda _messages: "```json\n" + json.dumps({"measurements": items}, ensure_ascii=False) + "\n```"


def llm_item(value_text, quote, conds=()):
    return {"subject": "RTX 4090", "metric_id": "llm.decode_tps", "metric_text": "decode", "value": float(value_text),
            "value_text": value_text, "unit_text": "tok/s", "unit": "tok/s", "quote": quote,
            "conditions": [{"key": k, "value_text": t, "quote": q} for k, t, q in conds]}


def test_draft_grounds_spans_and_flags_mismatch():
    s = {"article_id": 1, "title": "t", "body": BODY, "body_hash": body_hash(BODY)}
    chat = fake_reply([
        llm_item("45", "decode は 45 tok/s", [("hw", "R9700", "R9700 の decode"), ("hw", "H100", "H100 の")]),
        llm_item("60", "decode は 99 tok/s"),                                           # 引用が原文に無い
    ])
    rec = draft.draft_one(s, chat)
    ok, ng = rec["measurements"]
    assert ok["span_ok"] and BODY[ok["span_start"]:ok["span_end"]] == "45"
    assert ok["conds"][0]["span_ok"] and not ok["conds"][1]["span_ok"]                 # 原文に無い条件に印
    assert not ng["span_ok"]


def test_draft_resume_and_error_retry(tmp_path):
    write_jsonl(tmp_path / "s.jsonl", [{"article_id": i, "title": "t", "body": BODY, "body_hash": body_hash(BODY)} for i in (1, 2)])
    calls = []

    def chat(_m):
        calls.append(1)
        if len(calls) == 2:
            raise draft.LlmError("x")
        return json.dumps({"measurements": []})

    st = draft.run(tmp_path / "s.jsonl", tmp_path / "d.jsonl", chat)
    assert st["errors"] == 1
    st = draft.run(tmp_path / "s.jsonl", tmp_path / "d.jsonl", chat)
    assert st["skipped"] == 1 and st["errors"] == 0 and len(read_jsonl(tmp_path / "d.jsonl")) == 2


def test_env_config_and_key_never_in_errors(monkeypatch):
    monkeypatch.delenv("EVAL_MEASURE_LLM_URL", raising=False)
    with pytest.raises(ValueError):
        draft.env_config()
    secret = "-".join(["k", "secret", "value"])
    monkeypatch.setenv("EVAL_MEASURE_LLM_URL", "http://127.0.0.1:9/v1")
    monkeypatch.setenv("EVAL_MEASURE_LLM_MODEL", "m")
    monkeypatch.setenv("EVAL_MEASURE_LLM_KEY", secret)
    with pytest.raises(draft.LlmError) as exc:
        draft.make_chat(draft.env_config(), timeout=1)([{"role": "user", "content": "x"}])
    assert secret not in str(exc.value)


def test_locate_prefers_context_and_flags_ambiguity():
    t = "A 60 tok/s. B 60 tok/s."
    assert locate(t, "60", "B 60 tok/s")[0] == (14, 16)
    assert locate(t, "60")[1] is True
    assert locate(t, "60", "C 60")[0] is None


# ---- verify-sheet・check-gold ----
@pytest.fixture
def work(tmp_path):
    write_jsonl(tmp_path / "s.jsonl", [{"article_id": 1, "title": "題", "stratum": "bench", "body": BODY, "body_hash": body_hash(BODY)}])
    rec = draft.draft_one({"article_id": 1, "title": "t", "body": BODY, "body_hash": body_hash(BODY)},
                          fake_reply([llm_item("60", "decode は 60 tok/s", [("hw", "RTX 4090", "RTX 4090 の")])]))
    write_jsonl(tmp_path / "d.jsonl", [rec])
    return tmp_path


def test_sheet_builds_and_todo_fails_check_until_reviewed(work):
    info = sheet.build(work / "s.jsonl", work / "d.jsonl", work)
    assert info["items"] == 1 and info["span_ng"] == 0
    assert "【60】" in (work / "sheet.md").read_text()
    problems = sheet.check(work / "s.jsonl", work / "gold.todo.jsonl")
    assert any("reviewed" in p for p in problems) and any("review が" in p for p in problems)
    gold = read_jsonl(work / "gold.todo.jsonl")
    gold[0]["reviewed"] = True
    gold[0]["measurements"][0]["review"] = "ok"
    write_jsonl(work / "gold.jsonl", gold)
    assert sheet.check(work / "s.jsonl", work / "gold.jsonl") == []


def test_check_gold_catches_bad_span_vocab_and_missing_article(work):
    sheet.build(work / "s.jsonl", work / "d.jsonl", work)
    gold = read_jsonl(work / "gold.todo.jsonl")
    g = gold[0]
    g["reviewed"] = True
    m = g["measurements"][0]
    m["review"] = "fixed"
    m["span_start"] += 1                                                            # 位置がずれた
    m["conds"][0]["key"] = "gpu_name"                                               # 語彙に無い key
    m["conds"][0]["span_end"] = m["conds"][0]["span_start"] + 1                     # 原文に無い条件
    write_jsonl(work / "gold.jsonl", gold)
    text = "\n".join(sheet.check(work / "s.jsonl", work / "gold.jsonl"))
    assert "value_text と合わない" in text and "語彙に無い" in text and "原文と合わない" in text
    write_jsonl(work / "gold.jsonl", [])
    assert any("gold に無い" in p for p in sheet.check(work / "s.jsonl", work / "gold.jsonl"))


# ---- sample ----
def test_sample_stratifies_and_opens_db_read_only(tmp_path):
    db = tmp_path / "news.sqlite3"
    c = sqlite3.connect(db)
    c.execute("CREATE TABLE news_items (id INTEGER PRIMARY KEY, title TEXT, dup_of INTEGER)")
    c.execute("CREATE TABLE news_body (item_id INTEGER PRIMARY KEY, state INTEGER, body BLOB)")
    pad = "。これは本文の長さを満たすための文です。" * 20
    texts = {i: f"記事{i} decode は {i + 10} tok/s。{pad}" for i in range(1, 7)}
    texts.update({i: f"記事{i} 価格は {i}00 ドル。{pad}" for i in range(7, 13)})
    texts[13] = "数値なし" + pad
    for i, t in texts.items():
        c.execute("INSERT INTO news_items VALUES (?,?,NULL)", (i, f"題{i}"))
        c.execute("INSERT INTO news_body VALUES (?,1,?)", (i, ztext.pack(t)))
    c.commit()
    c.close()
    ratio = smp.parse_ratio("bench=2,price=1")
    info = smp.run(db, tmp_path / "o.jsonl", 6, ratio, 7)
    rows = read_jsonl(tmp_path / "o.jsonl")
    assert info["got"] == {"bench": 4, "price": 2} and len(rows) == 6
    assert all(r["body_hash"] == body_hash(r["body"]) for r in rows) and 13 not in {r["article_id"] for r in rows}
    smp.run(db, tmp_path / "o2.jsonl", 6, ratio, 7)
    assert read_jsonl(tmp_path / "o2.jsonl") == rows                                # 同じ種で同じ選び方
    with pytest.raises(sqlite3.OperationalError):                                   # 読み取り専用で開いている
        smp.open_ro(db).execute("DELETE FROM news_items")
    with pytest.raises(ValueError):
        smp.parse_ratio("nope=1")


def test_gold_metric_outside_the_extractor_vocabulary_is_not_a_binding_error():
    """目的: gold の指標が取り出しの語彙（METRIC_VOCAB）に無い測定は、指標の不一致を結び付けの誤りに数えない。

    根拠: 物差し（C6a）の gold には bandwidth・length・capacity など、取り出しが出し得ない名前がある。
    出せない名前との不一致を誤りにすると、結び付けの正確さが実力でなく名前の差を測ってしまう。
    条件の誤りは語彙の外でも見る。
    """
    g = [gm(1, "60", "tok/s", "llm.bandwidth_unknown")]
    assert run(g, [ex("60", "tok/s", "llm.decode_tps")])["binding_accuracy"] == 1.0
    g = [gm(1, "60", "tok/s", "llm.bandwidth_unknown", [("hw", "RTX 4090")])]
    assert run(g, [ex("60", "tok/s", "llm.decode_tps", [("hw", "R9700")])])["binding_accuracy"] == 0.0
