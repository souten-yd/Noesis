"""別の測定の条件を借りない直し（MEASUREMENT 0 章 P4）の固定。目的: 英文の文末・別の節の数値を持つ条件・コマンドの引数の「all」・機材の台数「8×」で、誤った統合と余計な測定が出ないこと。根拠: 評価用の記事（3446・3168）の型。"""
from noesis import measure_extract as mx


def _conds(text):
    return {m["value_text"]: {c["key"]: c["value_text"] for c in m["conds"]} for m in mx.analyze(text)["measurements"]}


def test_english_sentences_do_not_share_a_condition():
    got = _conds("The block on H200 took 725 ms. The latest main is 2.75× faster with all options.")
    assert got.get("725", {}).get("hw") == "H200"
    assert "hw" not in got.get("2.75", {})


def test_condition_clause_owned_by_another_number_is_not_borrowed():
    got = _conds("A prefill took 939 ms on 8× RTX PRO 5000, decode read weights at 98% of the peak.")
    assert got.get("939", {}).get("hw") == "RTX PRO 5000"
    assert "hw" not in got.get("98", {})


def test_command_argument_all_is_not_a_shared_phrase():
    text = "## Setup\n```\ndocker run --name vllm-x --gpus all image\n```\nThe request took 12.5 ms.\n"
    assert "engine" not in _conds(text).get("12.5", {})


def test_hardware_count_is_not_a_ratio():
    values = [m["value_text"] for m in mx.analyze("It ran on 4× H200 and was 2.5× faster than before.")["measurements"]]
    assert "4" not in values and "2.5" in values
