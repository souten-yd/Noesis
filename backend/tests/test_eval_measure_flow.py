"""eval_measure.flow の変換（claims → 測定の形）の固定。目的: 流れの出力と measure_extract を同じ物差しで測る変換が、位置・単位・条件を決めどおりに作ること。根拠: flow.py の docstring。"""
from tools.eval_measure import flow

BODY = "Foo-7B reaches 120.5 tok/s on an RTX 9999 with llama.cpp. Price is $1,299."


def _claim(value, text, cond="", kind="benchmark", ver="num3"):
    return {"value": value, "text": text, "cond": cond, "kind": kind, "prompt_version": ver}


def test_claim_is_located_by_quote_and_unit_parsed():
    c = _claim("120.5 tok/s", "生成速度: 120.5 tok/s（Foo-7B reaches 120.5 tok/s on an RTX 9999 with llama.cpp）", '{"hw": "RTX 9999"}')
    ms, st = flow.claims_to_measurements(BODY, [c])
    assert st["unlocated"] == 0 and len(ms) == 1
    m = ms[0]
    assert BODY[m["span_start"]:m["span_end"]] == "120.5" and m["unit"] == "tok/s"
    assert any(x["key"] == "hw" and x["span_start"] is not None for x in m["conds"])


def test_duplicate_claims_are_merged_and_unreadable_dropped():
    c = _claim("120.5 tok/s", "x（Foo-7B reaches 120.5 tok/s）")
    ms, _ = flow.claims_to_measurements(BODY, [c, c])
    assert len(ms) == 1
    ms, st = flow.claims_to_measurements(BODY, [_claim("11月20日", "発売日", kind="date")])
    assert ms == [] and st["unreadable"] == 1
