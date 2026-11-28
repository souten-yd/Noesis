"""目的: MEASUREMENT 3.2 の S4（規則で条件を測定へ結ぶ）・3.3 の予算・S6（原文の揃え）を確かめる。

根拠: MEASUREMENT 0 章の P8（表の行と列を持たない）・P9（食い違いを黙って上書きする）・P3
（規則は最初の 1 つだけ）、2.3（価格に製品の仕様を付けない）、2.7（原文に無い条件を作らない）、
6 章 C3「結び付けの正確さ・原文に無い条件 0」。Codex の下書きはそのまま取り込まず、
位置つきの候補（measure_extract.candidates）だけを使う。外へ通信せず、本文は合成のものだけ。
"""
from __future__ import annotations

from qnapnewshub import measure_extract as mx
from qnapnewshub import measure_vocab as mv

TABLE = (
    "# 結果\n"
    "| Model | Speed | VRAM |\n"
    "| --- | --- | --- |\n"
    "| R9700 | 60 tok/s | 32 GB |\n"
    "| RTX 5090 | 120 tok/s | 32 GB |\n"
)
SHARED = (
    "表 1: すべて R9700 の結果\n"
    "| Quant | Speed |\n"
    "| --- | --- |\n"
    "| Q4_K_M | 60 tok/s |\n"
    "注: すべて Q4_K_M の値。\n"
)


def _by_value(drafts, value):
    found = [d for d in drafts if d["value"] == value]
    assert len(found) == 1, (value, [(d["value"], d["metric_id"]) for d in drafts])
    return found[0]


def _pairs(draft):
    return {c["key"]: (c["value_text"], c["scope"]) for c in draft["conds"]}


# ---- ① 表の行の見出しと列の見出し ----

def test_table_row_header_binds_each_row_separately():
    """目的: 行の見出し（R9700 / RTX 5090）を explicit として行ごとに分け、別の行の条件を混ぜない。"""
    drafts = mx.analyze(TABLE)["measurements"]
    assert _pairs(_by_value(drafts, 60.0))["hw"] == ("R9700", "explicit")
    assert _pairs(_by_value(drafts, 120.0))["hw"] == ("RTX 5090", "explicit")
    # 同じ表の別の列（VRAM）の数値も、その行の条件だけを持つ。
    memory = [d for d in drafts if d["unit"] == "GB"]
    assert len(memory) == 2
    assert {d["metric_id"] for d in memory} == {"hw.memory_size"}
    assert {_pairs(d)["hw"][0] for d in memory} == {"R9700", "RTX 5090"}


# ---- ② 同じ文の同じ節 ----

def test_clause_binding_inside_one_sentence():
    """目的: 「R9700 で 60 tok/s、RTX 5090 では 120 tok/s」で読点をはさんで条件を分ける。"""
    text = "R9700 で 60 tok/s、RTX 5090 では 120 tok/s だった。\n"
    drafts = mx.analyze(text)["measurements"]
    assert _pairs(_by_value(drafts, 60.0))["hw"] == ("R9700", "explicit")
    assert _pairs(_by_value(drafts, 120.0))["hw"] == ("RTX 5090", "explicit")


# ---- ③ 同じ文に同じ key の値が 1 つだけ ----

def test_single_condition_in_sentence_binds_across_clauses():
    """目的: 数値と違う節にあるが、同じ文に同じ key の値が 1 つだけなら付ける。"""
    drafts = mx.analyze("R9700 を使い、60 tok/s が出た。\n")["measurements"]
    assert _pairs(_by_value(drafts, 60.0))["hw"] == ("R9700", "explicit")


# ---- ④ キャプション・脚注の共通の設定 ----

def test_shared_setting_from_caption_and_footnote():
    """目的: 表の題・脚注の「すべて …」は、記事全体でその key の値が 1 つなら shared で付ける。"""
    out = mx.analyze(SHARED)
    draft = _by_value(out["measurements"], 60.0)
    assert _pairs(draft) == {"quant": ("Q4_K_M", "explicit"), "hw": ("R9700", "shared")}
    assert not out["ambiguous"] and not out["conflicts"]


# ---- ⑤ 同じ key の値が近くに複数 ----

def test_multiple_nearby_values_are_ambiguous_and_not_guessed():
    """目的: 同じ key の値が近くに 2 つあるときは推測せず、条件を付けず曖昧に入れる。"""
    out = mx.analyze("R9700 と RTX 5090 を比べた。60 tok/s が出た。\n")
    draft = _by_value(out["measurements"], 60.0)
    assert draft["conds"] == []
    assert len(out["ambiguous"]) == 1
    assert out["ambiguous"][0]["keys"]["hw"] == ["R9700", "RTX 5090"]


# ---- ⑥ 表とキャプションの食い違い ----

def test_conflict_between_row_and_caption_is_recorded_not_guessed():
    """目的: 行の R9700 とキャプションの「すべて RTX 5090」は食い違いとして残し、欄を確定しない（P9）。"""
    text = ("表 1: すべて RTX 5090 で測定\n"
            "| Model | Speed |\n| --- | --- |\n| R9700 | 60 tok/s |\n")
    out = mx.analyze(text)
    assert _by_value(out["measurements"], 60.0)["conds"] == []
    assert len(out["conflicts"]) == 1
    conflict = out["conflicts"][0]
    assert {k: conflict[k] for k in ("key", "value_a", "value_b", "scope_a", "scope_b")} == {
        "key": "hw", "value_a": "R9700", "value_b": "RTX 5090",
        "scope_a": "explicit", "scope_b": "shared",
    }


# ---- ⑦ 価格には製品の仕様を付けない ----

def test_price_does_not_inherit_hardware_spec():
    """目的: 2.3 の決まりで、price.amount の数値に hw などの仕様を条件として付けない。"""
    out = mx.analyze("R9700 の価格は $699 だった。\n")
    draft = _by_value(out["measurements"], 699.0)
    assert draft["metric_id"] == "price.amount"
    assert draft["conds"] == []
    assert not out["ambiguous"] and not out["conflicts"]


# ---- ⑧ 原文に無い条件 0 ----

def test_every_condition_span_matches_original_text():
    """目的: すべての条件・数値の span が原文を指し、原文に無い条件が 1 つも無いこと。"""
    text = TABLE + "生成速度は 12 ms、使用率は 95 %。\n" + SHARED
    out = mx.analyze(text)
    assert out["measurements"]
    for draft in out["measurements"]:
        assert text[draft["span_start"]:draft["span_end"]] == draft["value_text"]
        for cond in draft["conds"]:
            assert mv.fold(text[cond["span_start"]:cond["span_end"]]) == mv.fold(cond["value_text"])


# ---- ⑨ 全角数字・空白の揃え ----

def test_fullwidth_digits_and_spaces_align_back_to_source():
    """目的: NFKC・大文字小文字・空白を寄せて揃え、位置は元の（全角の）本文へ戻す。"""
    text = "Ｒ９７００ で ６０ ｔｏｋ／ｓ が出た。\n"
    out = mx.analyze(text)
    draft = _by_value(out["measurements"], 60.0)
    assert draft["unit"] == "tok/s"
    assert draft["value_text"] == "６０"
    cond = next(c for c in draft["conds"] if c["key"] == "hw")
    assert text[cond["span_start"]:cond["span_end"]] == "Ｒ９７００"


# ---- ⑩ 揃わない条件は捨てる ----

def test_unaligned_condition_is_discarded(monkeypatch):
    """目的: 原文に揃わない条件は draft.conds に入れず、数値も揃わなければ draft を捨てる。

    根拠: S6（MEASUREMENT 3 章）。候補は必ず原文の位置を持つが、一本化の過程で
    原文に無い値が混ざったときは確定させない（2.7「原文に無い条件 0」）。
    """
    text = "R9700 で 60 tok/s が出た。\n"
    assert mx.align(text, "存在しない機材") is None
    original = mx.candidates

    def with_bogus(blocks, known_names=None):
        got = original(blocks, known_names)
        got["conditions"].append({
            "key": "hw", "value_text": "存在しない機材",
            "value_norm": mv.normalize_condition("hw", "存在しない機材"),
            "start": 0, "end": 0, "block_id": blocks[0]["id"],
        })
        return got

    monkeypatch.setattr(mx, "candidates", with_bogus)
    drafts = mx.analyze(text)["measurements"]
    assert drafts and all(c["value_text"] != "存在しない機材"
                          for d in drafts for c in d["conds"])


# ---- ⑪ 予算の上限 ----

def test_budget_counts_ambiguous_and_caps_at_one_call():
    """目的: 曖昧な測定の数だけ予算を決め、4,000 文字・LLM 1 回分で頭打ちにする（3.3）。"""
    text = "R9700 と RTX 5090 を比べた。" + "60 tok/s が出た。" * 12 + "\n"
    out = mx.analyze(text)
    assert len(out["ambiguous"]) == 12
    assert out["budget"] == {"ambiguous": 12, "chars": mx.BUDGET_MAX_CHARS, "calls": 1}
    assert mx.analyze("60 tok/s が出た。\n")["budget"] == {"ambiguous": 0, "chars": 0, "calls": 0}


def test_shared_setting_with_another_value_is_ambiguous_not_confirmed():
    """目的: 「共通の設定」でも記事全体に同じ key の違う値があれば shared で確定せず曖昧にする。

    根拠: 3.2-4 の「記事全体でその key の値が 1 つだけのとき」と P9（推測で確定しない）。
    レビューで「すべて R9700」＋離れた所の「RTX 5090 も試した」が R9700 として
    確定していた不具合（2026-11-29）を検知する。
    """
    text = "すべて R9700 で測定した。60 tok/s が出た。RTX 5090 も試した。\n"
    out = mx.analyze(text)
    draft = _by_value(out["measurements"], 60.0)
    assert draft["conds"] == []
    assert out["conflicts"] == []
    assert out["ambiguous"][0]["keys"]["hw"] == ["R9700", "RTX 5090"]


def test_align_prefers_exact_then_folded_and_uses_hint():
    """目的: 完全一致・寄せた一致の両方で元の位置を返し、hint より前の同じ語は拾わない。"""
    assert mx.align("abc abc", "abc") == (0, 3)
    assert mx.align("abc abc", "abc", 4) == (4, 7)
    assert mx.align("ＡＢＣ", "abc") == (0, 3)
    assert mx.align("R9700 と R9700", "R9700", 3) == (8, 13)
    assert mx.align("abc", "") is None


def test_align_keeps_source_offsets_when_nfkc_expands_a_character():
    """目的: ﬁ / ﬂ のように NFKC で 1 文字が 2 文字に伸びても、位置は元の本文を指す。

    根拠: レビューで align('ﬂ … R9700', 'r9700') が '9700 ' を返す位置ずれが見つかった
    （2026-11-29）。S6 の「位置は元の text に戻す」を守る。
    """
    text = "ﬂ 印のある文で R9700 が出た。\n"
    start, end = mx.align(text, "r9700")
    assert text[start:end] == "R9700"
