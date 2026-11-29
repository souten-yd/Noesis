"""目的: MEASUREMENT 2.3〜2.5 の条件・指標・単位・名寄せの定義が measure_vocab に集まり、
bench が既存の挙動を変えずにそこへ委譲していることを確かめる（C2a の土台）。
根拠: docs/MEASUREMENT.md 2.3（分野ごとの条件・完全一致の名寄せ）・2.4（metric_id の区別）
・2.5（次元つきの単位・通貨は換算しない）。外部への通信・LLM は使わない。
"""
from __future__ import annotations

from pathlib import Path

import pytest

from qnapnewshub import bench, measure_vocab as mv


def test_domains_have_all_fields_from_measurement_2_3():
    """目的: llm_perf・price の欄が設計の表を漏れなく持つ。price の貴重な欄は定義だけ。"""
    assert set(mv.DOMAINS["llm_perf"]) == set(
        "model model_params quant quant_variant hw hw_count vram cpu cpu_threads ram mem_bw "
        "engine backend engine_version prompt_tokens gen_tokens ctx concurrency batch ubatch "
        "offload speculative flash_attn kv_type power power_limit benchmark".split()
    )
    assert set(mv.DOMAINS["price"]) == set("currency region edition channel tax period".split())


def test_condition_candidates_at_keeps_positions_and_bench_shape():
    """目的: 条件を位置つきで全部拾い、bench.cond_candidates は今と同じ {key: {norm: value}} を返す。"""
    text = "RTX 4070 Q4_K_M; RTX 4070 Ti Q8_0"
    cands = mv.condition_candidates_at(text)
    hw = [c for c in cands if c["key"] == "hw"]
    assert [(c["text"], c["norm"]) for c in hw] == [("RTX 4070", "rtx4070"), ("RTX 4070 Ti", "rtx4070ti")]
    assert all(text[c["start"]:c["end"]] == c["text"] for c in cands)
    assert bench.cond_candidates(text) == {
        "quant": {"q4km": "Q4_K_M", "q80": "Q8_0"},
        "hw": {"rtx4070": "RTX 4070", "rtx4070ti": "RTX 4070 Ti"},
    }
    assert bench.parse_cond("RTX 4070 Q4_K_M; RTX 4070 Ti Q8_0") == {}      # 複数候補は確定しない


def test_ctx_and_version_keep_existing_value_shapes():
    """目的: ctx は "32K"、version は "b1234"（小数の版はそのまま）という今の形を保つ。"""
    text = "Qwen3 llama.cpp b1234 32k ctx"
    cands = mv.condition_candidates_at(text)
    assert [c["text"] for c in cands if c["key"] == "ctx"] == ["32K"]
    assert [c["text"] for c in cands if c["key"] == "version"] == ["b1234"]
    assert bench.cond_candidates(text)["ctx"] == {"32k": "32K"}
    assert bench.cond_candidates(text)["version"] == {"b1234": "b1234"}
    assert bench.cond_candidates("llama.cpp v2.0.1 release")["version"] == {"2.0.1": "2.0.1"}


def test_exact_condition_names_and_explicit_aliases():
    """目的: 似た SKU・量子化は別、明示の別名だけ同じ（部分一致しない）。RTX 4070 ≠ 4070 Ti・Q4_K_M ≠ Q4_K_S。"""
    assert mv.normalize_condition("hw", "Radeon AI PRO R9700") == "r9700"
    assert bench.cond_key("hw", "AMD Radeon R9700") == "r9700"
    assert mv.normalize_condition("hw", "RTX 4070") != mv.normalize_condition("hw", "RTX 4070 Ti")
    assert mv.normalize_condition("quant", "Q4_K_M") != mv.normalize_condition("quant", "Q4_K_S")
    assert mv.normalize_condition("quant", "UD-Q4_K_M") != mv.normalize_condition("quant", "Q4_K_M")
    assert mv.normalize_condition("hw", "R9700X") != "r9700"      # 部分一致で寄せない
    assert bench.cond_status({"hw": "RTX 4070"}, {"hw": "RTX 4070 Ti"}) == "other"
    assert bench.cond_status({"quant": "Q4"}, {"quant": "Q4_K_M"}) == "other"
    assert bench.cond_status({"hw": "R9700"}, {"hw": "AMD Radeon AI PRO R9700"}) == "matching"


def test_metric_rules_cover_the_vocabulary():
    """目的: 速度以外の指標（TTFT・TPOT・ITL・点・価格・容量）も定義として持つ。"""
    assert set("llm.decode_tps llm.prefill_tps llm.throughput_total_tps "
               "llm.throughput_per_user_tps llm.throughput_per_request_tps llm.tps_unspecified "
               "llm.ttft_ms llm.tpot_ms llm.itl_ms llm.score price.amount hw.memory_size".split()) <= set(mv.METRIC_RULES)


def test_metric_id_distinguishes_prefill_decode_total_and_unknown():
    """目的: prefill・decode・合計・不明を混ぜず、per-user/per-request と競合すれば不明（今の判定を保つ）。"""
    cases = [
        ("decode 60 tok/s", "llm.decode_tps"),
        ("prefill 420 tok/s", "llm.prefill_tps"),
        ("total throughput 180 tok/s", "llm.throughput_total_tps"),
        ("60 tok/s", "llm.tps_unspecified"),
        ("prefill and decode 60 tok/s", "llm.tps_unspecified"),
        ("60 tok/s per user", "llm.throughput_per_user_tps"),
        ("60 tok/s per request", "llm.throughput_per_request_tps"),
        ("aggregate 60 tok/s per user", "llm.tps_unspecified"),
    ]
    for text, want in cases:
        assert mv.metric_id("benchmark", text, "tok/s") == want
        assert bench.metric_id("benchmark", text, "tok/s") == want
    assert mv.metric_id("price", "$100", "USD") == "price"      # 既存の判定を壊さない


def test_normalize_unit_converts_within_dimension():
    """目的: 同じ次元は基準の単位に揃える（ms→s・GB→B・GiB→B・tok/min→tok/s）。"""
    assert mv.normalize_unit(1, "s") == (1.0, "s", "time")
    assert mv.normalize_unit(1000, "ms") == (1.0, "s", "time")
    assert mv.normalize_unit(1, "GB") == (1e9, "B", "bytes")
    assert mv.normalize_unit(1, "GiB") == (1024.0 ** 3, "B", "bytes")     # GB と GiB は別の倍率
    assert mv.normalize_unit(60, "tok/min") == (1.0, "tok/s", "speed")
    assert mv.normalize_unit(0.3, "kW") == (300.0, "W", "power")
    assert mv.normalize_unit(1, "GHz") == (1e9, "Hz", "frequency")


def test_dimensions_and_currencies_are_not_comparable():
    """目的: 次元の違う量・別の通貨を比べない。通貨は換算しない。未知の単位は固有の次元。"""
    assert mv.normalize_unit(1000, "ms")[2] != mv.normalize_unit(1, "GB")[2]
    assert mv.normalize_unit(1, "GB")[0] != mv.normalize_unit(1, "GiB")[0]
    assert mv.normalize_unit(100, "JPY")[2] == "money:JPY"
    assert mv.normalize_unit(100, "USD")[2] == "money:USD"
    assert mv.normalize_unit(100, "JPY")[0] == 100.0
    assert mv.normalize_unit(5, "furlong") == (5.0, "furlong", "unit:furlong")
    with pytest.raises(ValueError):      # 数として読めない値は握りつぶさない
        mv.normalize_unit("なし", "ms")


def test_price_patterns_only_for_written_fields():
    """目的: 通貨と税だけ規則を持ち、書かれていない地域・版・店・期間は作らない。"""
    cur, tax = mv.PRICE_PATTERNS["currency"], mv.PRICE_PATTERNS["tax"]
    assert all(cur.search(x) for x in ("$100", "USD 9.99", "1,000 円", "€5", "£5", "500 JPY"))
    assert not cur.search("32K ctx")
    assert all(tax.search(x) for x in ("税込", "税抜", "before tax", "tax included"))
    assert not tax.search("prefill 420 tok/s")
    assert not ((set(mv.DOMAINS["price"]) - {"currency", "tax"}) & set(mv.PRICE_PATTERNS))


def test_unit_key_normalizes_notation_and_unit_dim_is_shared():
    """目的: 速さ・時間の表記ゆれを記号の規則で寄せ、単位の次元の判定を 1 か所に集める。

    根拠: 最終レビュー M-1（2026-11-29）。走査（measure_extract）が UNIT_DIM の literal を
    並べていたため、t/s・sec・msec を取り落としていた。表記を足すのではなく、走査も
    canonical_unit・unit_dim と同じ正規化を通す。
    """
    assert mv.canonical_unit("t/s") == "tok/s"
    assert mv.canonical_unit("T/S") == "tok/s"
    assert mv.canonical_unit("tokens per second") == "tok/s"
    assert mv.canonical_unit("tokens/minute") == "tok/min"
    assert mv.canonical_unit("tokens per minute") == "tok/min"
    assert mv.canonical_unit("sec") == "s"
    assert mv.canonical_unit("seconds") == "s"
    assert mv.canonical_unit("msec") == "ms"
    assert mv.canonical_unit("milliseconds") == "ms"
    assert mv.unit_dim("GB") == "bytes"
    assert mv.unit_dim("sec") == "time"
    assert mv.unit_dim("") == ""
    assert mv.unit_dim("flops") == "unit:flops"      # 未知は捨てず、その単位だけの次元
    assert mv.canonical_unit("us") == "μs"
    assert mv.canonical_unit("µs") == "μs"
    assert mv.canonical_unit("μs") == "μs"
    # 同じ単位は同じ鍵（早見を通っても等価比較が壊れない）。
    assert mv._unit_key("us") == mv._unit_key("µs") == mv._unit_key("μs")
    assert mv._unit_key("tokens/s") == mv._unit_key("tok/s")
    # 正規化は 2 回通しても変わらない（保存した単位を再抽出で同じ指紋にする）。
    for unit in ("us", "μs", "msec", "t/s", "tokens per second", "円"):
        once = mv.canonical_unit(unit)
        assert mv.canonical_unit(once) == once, unit


def test_measure_vocab_does_not_import_bench():
    """目的: 循環輸入を作らない（measure_vocab は標準ライブラリだけ、bench が委譲する側）。"""
    src = Path(mv.__file__).read_text(encoding="utf-8")
    assert "from qnapnewshub import bench" not in src
    assert "import qnapnewshub.bench" not in src


def test_new_unit_families_share_dimension_and_base():
    """目的: 倍率・毎秒の回数・画素・通信の速さ・寸法・重さ・電池・効率・明るさの単位が、同じ次元・同じ基準に寄る。

    根拠: 物差し（C6a）の取りこぼし 133 件のうち、単位の語彙に無かったもの。gold の単位表記（x・calls/s・Gbps・inch・
    lb・mAh・tok/W・nits）と取り出しの表記（×・倍・pixels・インチ・型・pounds・tokens per watt）が
    normalize_unit で同じ次元・同じ基準の値になる。
    """
    def same(a, b):
        va, ua, da = mv.normalize_unit(1, a)
        vb, ub, db = mv.normalize_unit(1, b)
        assert (round(va, 6), ua, da) == (round(vb, 6), ub, db), (a, b)
        assert not da.startswith("unit:"), a

    same("x", "×")
    same("x", "倍")
    same("calls/s", "cps")
    same("calls/s", "/sec")
    same("px", "pixels")
    same("MP", "メガピクセル")
    same("Gbps", "gbps")
    assert mv.normalize_unit(1, "GB/s") == (8e9, "bit/s", "datarate")        # バイト毎秒はビット毎秒の 8 倍
    assert mv.normalize_unit(1, "TB/s")[0] == 8e12
    same("inch", "インチ")
    same("inch", "型")
    assert mv.normalize_unit(1, "cm") == (10.0, "mm", "length")
    same("lb", "pounds")
    assert mv.normalize_unit(2, "kg") == (2000.0, "g", "mass")
    same("mAh", "mah")
    assert mv.normalize_unit(1, "Ah")[0] == 1000.0
    same("tok/W", "tokens per watt")
    same("nits", "nit")
    # 次元の違う量は比べない
    assert mv.unit_dim("GB/s") != mv.unit_dim("GB")
    assert mv.unit_dim("mm") != mv.unit_dim("g")


def test_unit_with_denominator_and_case_sensitive_g():
    """目的: calls/s/vCPU は合計の calls/s と別の次元にする。5G（世代）や大文字の G を g（グラム）にしない。"""
    assert mv.unit_dim("calls/s") == "rate"
    assert mv.unit_dim("calls/s/vCPU") == "rate:vcpu"
    assert mv.unit_dim("calls/s/vCPU") != mv.unit_dim("calls/s")
    assert mv.unit_dim("g") == "mass"
    assert mv.unit_dim("G").startswith("unit:")


def test_default_metric_from_unit():
    """目的: 指標の語が無いとき、単位から既定の指標が決まる。inch は画面、MP はカメラ。未知の単位は決めない。"""
    assert mv.default_metric("inch") == "hw.display_size"
    assert mv.default_metric("型") == "hw.display_size"
    assert mv.default_metric("mm") == "hw.dimensions"
    assert mv.default_metric("MP") == "hw.camera_resolution"
    assert mv.default_metric("px") == "hw.resolution"
    assert mv.default_metric("Gbps") == "hw.data_rate"
    assert mv.default_metric("lb") == "hw.weight"
    assert mv.default_metric("mAh") == "hw.battery_capacity"
    assert mv.default_metric("tok/W") == "efficiency"
    assert mv.default_metric("x") == "ratio"
    assert mv.default_metric("calls/s") == "rate"
    assert mv.default_metric("flops") == ""
    assert mv.default_metric("") == ""
    assert {"hw.display_size", "hw.weight", "rate", "ratio", "efficiency"} <= mv.METRIC_VOCAB
