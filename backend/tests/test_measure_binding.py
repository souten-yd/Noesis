"""目的: MEASUREMENT 3.2 の S4（規則で条件を測定へ結ぶ）・3.3 の予算・S6（原文の揃え）を確かめる。

根拠: MEASUREMENT 0 章の P8（表の行と列を持たない）・P9（食い違いを黙って上書きする）・P3
（規則は最初の 1 つだけ）、2.3（価格に製品の仕様を付けない）、2.7（原文に無い条件を作らない）、
6 章 C3「結び付けの正確さ・原文に無い条件 0」。Codex の下書きはそのまま取り込まず、
位置つきの候補（measure_extract.candidates）だけを使う。外へ通信せず、本文は合成のものだけ。
"""
from __future__ import annotations

from noesis import measure_blocks as mb
from noesis import measure_extract as mx
from noesis import measure_vocab as mv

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
    assert _pairs(draft) == {"currency": ("$", "explicit")}       # 製品の仕様（hw）は付けない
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


# ---- ⑫ 単位も指標も無い数は測定にしない（重大 C-1） ----

def test_number_without_unit_and_metric_is_not_a_measurement():
    """目的: MEASUREMENT 2.4 の指標に当たらない数（3 人・2026 年・13 件）を測定にしない。

    根拠: 全体レビューの重大 C-1（2026-11-29）。単位も指標も無い数は比較の組を作れない。
    「数が出てきたから測定」ではなく、2.4 の指標に当たるものだけを測定とする。
    """
    out = mx.analyze("参加者は 3 人、2026 年に 13 件の発表があった。\n")
    assert out["measurements"] == []
    assert out["ambiguous"] == []


def test_number_with_unit_or_metric_is_kept():
    """目的: 単位（tok/s・$・GB）か指標（MMLU）がある数は残す（C-1 の正例）。

    根拠: 重大 C-1（2026-11-29）。捨てるのは単位も指標も無い数だけ。
    """
    text = ("R9700 で 60 tok/s が出た。\n"
            "価格は $699 だった。\n"
            "32 GB を積む。\n"
            "MMLU スコアは 80。\n")
    drafts = mx.analyze(text)["measurements"]
    by_value = {draft["value"]: draft["metric_id"] for draft in drafts}
    assert by_value[60.0].startswith("llm.")
    assert by_value[699.0] == "price.amount"
    assert by_value[32.0] == "hw.memory_size"
    assert by_value[80.0] == "llm.score"


def test_percent_score_keeps_score_metric():
    """目的: スコアを % で書いた数は llm.score のまま（単位 % と指標の語が食い違わない）。

    根拠: レビュー小（2026-11-29）。MMLU スコア 80 % が percent に落ちていた。
    """
    drafts = mx.analyze("MMLU スコアは 80 %。\n")["measurements"]
    assert _by_value(drafts, 80.0)["metric_id"] == "llm.score"


# ---- ⑬ 単位の次元と指標の語を食い違わせない（重大 C-2） ----

def test_metric_word_must_match_unit_dimension():
    """目的: 同じ文の指標の語でも、単位の次元と合わなければ採らず、単位の次元から指標を決める。

    根拠: 重大 C-2（2026-11-29）。「32 GB の decode 版」で 32 GB に llm.decode_tps が付いていた。
    MEASUREMENT 2.4・2.5: 次元の違う量を同じ組にしない。
    """
    drafts = mx.analyze("32 GB の decode 版だった。\n")["measurements"]
    assert _by_value(drafts, 32.0)["metric_id"] == "hw.memory_size"


def test_price_and_speed_in_one_sentence_get_separate_metrics():
    """目的: 同じ文にある価格と速度が、単位の次元どおり別の指標になる。

    根拠: 重大 C-2（2026-11-29）。「速度は 60 tok/s」が、価格の $ の語だけで price.amount に
    なっていた。1 つの数に、その単位と合わない指標を付けない。
    """
    drafts = mx.analyze("価格は $1,599、速度は 60 tok/s だった。\n")["measurements"]
    assert _by_value(drafts, 1599.0)["metric_id"] == "price.amount"
    assert _by_value(drafts, 60.0)["metric_id"] == "llm.tps_unspecified"


# ---- ⑭ 共通候補は記事ごとに 1 回（要修正 M-3） ----

def test_shared_candidates_are_computed_once_per_analyze(monkeypatch):
    """目的: 節・表題・脚注の共通候補を、数値のループの中で作り直さず記事ごとに 1 回だけ作る。

    根拠: 要修正 M-3（2026-11-29）。数値 120 件で同じ走査を 120 回していた。
    """
    calls: list[int] = []
    original = mx._shared_candidates

    def counted(ctx):
        calls.append(1)
        return original(ctx)

    monkeypatch.setattr(mx, "_shared_candidates", counted)
    text = "".join(f"R9700 で {value} tok/s が出た。\n" for value in range(60, 70))
    assert mx.analyze(text)["measurements"]
    assert len(calls) == 1


# ---- ⑮ 条件の原文・確かさ（小 6a・6b） ----

def test_fullwidth_condition_keeps_original_slice_not_nfkc_text():
    """目的: 条件の value_text を NFKC 後の文字列にせず、原文の切片にする（全角を書き換えない）。

    根拠: 小 6a（2026-11-29）。原文の根拠を示す欄は原文のままにする（MEASUREMENT 2.2）。
    """
    text = "Ｒ９７００ で 60 tok/s が出た。\n"
    draft = mx.analyze(text)["measurements"][0]
    cond = next(c for c in draft["conds"] if c["key"] == "hw")
    assert cond["value_text"] == "Ｒ９７００"
    assert text[cond["span_start"]:cond["span_end"]] == "Ｒ９７００"


def test_condition_confidence_separates_exact_and_aligned():
    """目的: 原文と同じ切片で取れた条件は exact、全角などを寄せて揃えた条件は aligned にする。

    根拠: 小 6b（2026-11-29）。MEASUREMENT 2.2 の confidence。今までは常に exact だった。
    """
    exact = mx.analyze("R9700 で 60 tok/s が出た。\n")["measurements"][0]
    assert {c["confidence"] for c in exact["conds"]} == {"exact"}
    folded = mx.analyze("Ｒ９７００ で 60 tok/s が出た。\n")["measurements"][0]
    assert {c["confidence"] for c in folded["conds"]} == {"aligned"}
    ctx = mx.analyze("32K ctx で 60 tok/s が出た。\n")["measurements"][0]
    assert {c["key"]: c["confidence"] for c in ctx["conds"]} == {"ctx": "exact"}


def test_fullwidth_ctx_condition_is_not_marked_exact():
    """目的: 組み立てた値（ctx）でも、原文が全角なら aligned にする（exact にしない）。

    根拠: 小 6b（2026-11-29）。大小の差だけなら exact、全角・空白を寄せて揃えたら aligned。
    ctx も原文を書き換えているので、揃えた一致として扱う。
    """
    full = mx.analyze("３２Ｋコンテキスト で 60 tok/s が出た。\n")["measurements"][0]
    assert {c["key"]: c["confidence"] for c in full["conds"]} == {"ctx": "aligned"}
    lower = mx.analyze("32k ctx で 60 tok/s が出た。\n")["measurements"][0]
    assert {c["key"]: c["confidence"] for c in lower["conds"]} == {"ctx": "exact"}


# ---- ⑯ 単位の無い数は同じ節の指標の語だけを採る（重大 C-1 の追加） ----

def test_unitless_number_does_not_take_a_metric_word_from_another_clause():
    """目的: 単位の無い数（人数）に、同じ文の別の節にある指標の語（decode）を付けない。
    単位も指標も無い数は測定にしない（MEASUREMENT 2.4）。

    根拠: レビュー重大 C-1（2026-11-29）。「参加者は 3 人で、デコードは 60 tok/s」の 3 が
    llm.decode_tps の測定として残っていた。文・ブロックへのフォールバックを unit 付きだけにする。
    """
    drafts = mx.analyze("参加者は 3 人で、デコードは 60 tok/s だった。\n")["measurements"]
    assert [d["value"] for d in drafts] == [60.0]
    assert drafts[0]["metric_id"] == "llm.decode_tps"


def test_date_numbers_do_not_take_the_price_word_of_the_same_sentence():
    """目的: 日付の数（年・月・日）に、同じ文の価格の語（$）を付けない。

    根拠: レビュー重大 C-1（2026-11-29）。「2026年11月29日、価格は $1,999。」の 2026・11・29 が
    price.amount の測定になっていた。
    """
    drafts = mx.analyze("2026年11月29日、価格は $1,999。\n")["measurements"]
    assert [d["value"] for d in drafts] == [1999.0]
    assert drafts[0]["metric_id"] == "price.amount"


def test_heading_metric_does_not_apply_to_a_unitless_value():
    """目的: 単位の無い数は、同じ節（読点まで）に指標の語があるときだけ測定にする。節の見出しの語は付けない。

    根拠: 物差し（C6a・実データ 45 記事）で、見出しの「スコア」が節の全部の単位の無い数（設定値
    VLLM_BATCH_INVARIANT=1・版 Speedometer 3.1・上限「26 択」）に付き、44 件が llm.score の余計な取り出しだった。
    2026-11-29 の旧試験（見出しの「MMLU スコア」→ 80）は、この実データの誤りを見ていなかった。
    """
    assert mx.analyze("## MMLU スコア\nこの結果は 80 だった。\n")["measurements"] == []
    drafts = mx.analyze("## 結果\nMMLU スコアは 80 だった。\n")["measurements"]
    assert [(d["value"], d["metric_id"]) for d in drafts] == [(80.0, "llm.score")]
    # 単位の要る指標（速さ・時間・金額・大きさ）は、見出しからでも単位の無い数に付けない（Claude の評価 2026-11-29:
    # 見出しの「メモリ」「価格」が、引用番号・層の数・設定値に付いていた）
    speed = mx.analyze("## デコード速度\n今回の測定は 60 だった。\n")["measurements"]
    assert speed == []
    memory = mx.analyze("## メモリ\nAlpamayo 1.5 モデル[4][5]は 40 層ある。\n")["measurements"]
    assert memory == []
    # 表のセルは列の見出しが単位を持つので付ける
    table = mx.analyze("| モデル | メモリ (GB) |\n|---|---|\n| A | 32 |\n")["measurements"]
    assert [(d["value"], d["metric_id"]) for d in table] == [(32.0, "hw.memory_size")]


# ---- ⑰ 単位の次元で候補を先に絞る（重大 C-2 の追加） ----

def test_dimension_filter_runs_before_uniqueness():
    """目的: 同じ節に別の次元の指標の語があっても、単位の次元で候補を絞ってから一意に決める。

    根拠: レビュー要修正（2026-11-29）。「メモリ 32 GB でデコードは 60 tok/s」の 60 が、
    一意に決まらないため llm.tps_unspecified に落ちていた。次元で先に絞れば decode のまま。
    """
    drafts = mx.analyze("メモリ 32 GB でデコードは 60 tok/s だった。\n")["measurements"]
    assert _by_value(drafts, 32.0)["metric_id"] == "hw.memory_size"
    assert _by_value(drafts, 60.0)["metric_id"] == "llm.decode_tps"


def test_japanese_unit_followed_by_japanese_text_is_kept():
    """目的: 単位の直後が日本語でも単位として読む（「1.2 秒だった」を C-1 で落とさない）。

    根拠: レビュー要修正（2026-11-29）。単位の後読み (?!\\w) が「秒だった」を拒み、単位なしの数として
    C-1 で捨てていた。
    """
    draft = mx.analyze("応答は 1.2 秒だった。\n")["measurements"][0]
    assert draft["value"] == 1.2 and draft["unit"] == "秒" and draft["metric_id"] == "time"


def test_every_metric_rule_has_a_unit_dimension():
    """目的: METRIC_RULES の指標すべてに単位の次元の対応があることを確かめる。

    根拠: レビュー小（2026-11-29）。_METRIC_DIMS に無い指標は、単位つきの数に付かなくなる（安全側だが
    取りこぼす）。指標を足したら次元も足す、を試験で縛る。
    """
    assert set(mv.METRIC_RULES) <= set(mx._METRIC_DIMS)


# ---- ⑱ 助数詞・日付・見出しの数を測定にしない（再レビュー重大 C-1） ----

def test_counter_and_date_numbers_do_not_borrow_a_metric_from_another_number():
    """目的: 助数詞・日付・章番号の数は、同じ文にある別の数の指標の語を借りて測定にしない。

    根拠: 再レビュー重大 C-1（2026-11-29）。「参加者は 3 人でデコードは 60 tok/s」の 3 が
    llm.decode_tps になり、「2026年11月29日 メモリ 32 GB」の日付の数が hw.memory_size に
    なっていた。個別の語ではなく、助数詞・日付の品詞と「指標は最も近い数に結ぶ」規則で直す。
    """
    people = mx.analyze("参加者は 3 人でデコードは 60 tok/s だった。\n")["measurements"]
    assert [(d["value"], d["metric_id"]) for d in people] == [(60.0, "llm.decode_tps")]

    dated = mx.analyze("2026年11月29日 メモリ 32 GB を積む。\n")["measurements"]
    assert [(d["value"], d["metric_id"]) for d in dated] == [(32.0, "hw.memory_size")]

    chapter = mx.analyze("第3章 のデコードは 60 tok/s だった。\n")["measurements"]
    assert [(d["value"], d["metric_id"]) for d in chapter] == [(60.0, "llm.decode_tps")]

    nearer = mx.analyze("デコードは 3 人で 60 tok/s だった。\n")["measurements"]
    assert [d["value"] for d in nearer] == [60.0]

    slashed = mx.analyze("2026/11/29 メモリ 32 GB を積む。\n")["measurements"]
    assert [(d["value"], d["metric_id"]) for d in slashed] == [(32.0, "hw.memory_size")]
    dashed = mx.analyze("2026-11-29 メモリ 32 GB を積む。\n")["measurements"]
    assert [(d["value"], d["metric_id"]) for d in dashed] == [(32.0, "hw.memory_size")]


def test_heading_numbers_are_not_measurements_but_unit_values_are_kept():
    """目的: 節の見出しの番号（「## 3.2 デコード速度」の 3.2）を測定にしない。

    根拠: 再レビュー重大 C-1（2026-11-29）。見出しの番号が、見出しの指標の語を借りて測定になっていた。
    ただし見出しの中の単位つきの値（「## 32 GB のメモリ」）は仕様の値であり、全部は落とさない
    （再レビューの小）。見出しの指標の語は本文の数にも使う（既存の
    test_heading_metric_still_applies_to_a_unitless_value）。
    """
    section = mx.analyze("## 3.2 デコード速度\n測定は 60 tok/s。\n")["measurements"]
    assert [d["value"] for d in section] == [60.0]
    spec = mx.analyze("## 32 GB のメモリ\n測定は 60 tok/s。\n")["measurements"]
    assert {d["value"] for d in spec} == {32.0, 60.0}
    assert next(d for d in spec if d["value"] == 32.0)["metric_id"] == "hw.memory_size"


def test_plain_text_heading_numbers_are_not_measurements():
    """目的: 記号の無い見出し（プレーンテキストの節の見出し）の節番号を測定にしない。

    根拠: 最終確認の重大1（2026-11-29）。「2.1 Decode performance」の 2.1 が
    llm.decode_tps の値として結び付いていた。Markdown の ``#`` の有無で分けず、
    行頭の節番号（「2.1」「2.1.」「## 3.2」）を一様に外す（単位つきの値は残す）。
    再レビュー（2026-11-29）: 区切り（: ： 、 ・ ））と全角空白・全角の字下げでも外し、
    段落の文頭の値（「75.3 was the MMLU score.」）は落とさないことを縛る。
    """
    for text in ("2.1 Decode performance\nThe model runs at 120 tok/s.\n",
                 "2.1: Decode performance\nThe model runs at 120 tok/s.\n"):
        section = mx.analyze(text)["measurements"]
        assert [(d["value"], d["metric_id"]) for d in section] == [(120.0, "llm.decode_tps")]

    for heading in ("2.1：デコード速度", "2.1　デコード速度", "2.1、デコード速度",
                    "2.1・デコード速度", "2.1）デコード速度", "　2.1 デコード速度"):
        drafts = mx.analyze(heading + "\n測定は 60 tok/s。\n")["measurements"]
        assert [(d["value"], d["metric_id"]) for d in drafts] == [(60.0, "llm.decode_tps")]

    # 末尾ピリオドの見出しも行頭の節番号は値にしない。この入力は節見出しが本文へ
    # 引き継がれない（見出しの無い段落）ため、120 の指標は速度の既定のまま。
    dotted = mx.analyze("2.1. Decode performance.\nThe model runs at 120 tok/s.\n")["measurements"]
    assert [(d["value"], d["metric_id"]) for d in dotted] == [(120.0, "llm.tps_unspecified")]

    # 単位つきの数は、見出しの中でも仕様の値として残す。
    spec = mx.analyze("2.1 Decode performance 120 tok/s\n")["measurements"]
    assert [(d["value"], d["metric_id"]) for d in spec] == [(120.0, "llm.decode_tps")]

    # 節番号でない値は残す（見出しの中の値・段落の文頭の値）。
    for text in ("MMLU スコア 75.3\n", "75.3 was the MMLU score.\n", "75.3 というスコアだった。\n"):
        value = mx.analyze(text)["measurements"]
        assert [(d["value"], d["metric_id"]) for d in value] == [(75.3, "llm.score")]


def test_from_to_change_is_two_values_and_a_shared_metric_word_covers_a_list():
    """目的: 「from 2,397 ms to 725 ms」を 1 つの範囲として捨てず 2 つの値として読み、
    「デコードは 60 tok/s と 75 tok/s」の指標の語を並んだ両方の値に付ける。

    根拠: 再レビュー要修正（2026-11-29）。from-to の両端が範囲として除かれた後に値にも戻らず
    0 件になっていた。また指標の語を「最も近い 1 つ」に限ると、並んだ 2 つ目の値が
    llm.tps_unspecified に落ちていた（C-1 は助数詞・日付の除外だけで解ける）。
    """
    changed = mx.analyze("処理時間は from 2,397 ms to 725 ms に短縮した。\n")["measurements"]
    assert [(d["value"], d["unit"], d["metric_id"]) for d in changed] == [
        (2397.0, "ms", "time"), (725.0, "ms", "time")]

    shared = mx.analyze("デコードは 60 tok/s と 75 tok/s だった。\n")["measurements"]
    assert [(d["value"], d["metric_id"]) for d in shared] == [
        (60.0, "llm.decode_tps"), (75.0, "llm.decode_tps")]

    # 別々の指標の語があるときは、それぞれの語に近い値へ分かれる（まとめて両方に付けない）。
    split = mx.analyze("デコード 60 tok/s とプリフィル 250 tok/s だった。\n")["measurements"]
    assert [(d["value"], d["metric_id"]) for d in split] == [
        (60.0, "llm.decode_tps"), (250.0, "llm.prefill_tps")]

    # 語が値より前に並ぶ並列（「A と B はそれぞれ X と Y」）は、順番で 1 対 1 に結ぶ。
    paired = mx.analyze("TTFT と TPOT はそれぞれ 500 ms と 20 ms だった。\n")["measurements"]
    assert [(d["value"], d["metric_id"]) for d in paired] == [
        (500.0, "llm.ttft_ms"), (20.0, "llm.tpot_ms")]
    speeds = mx.analyze("prefill と decode の速度は 250 tok/s と 60 tok/s だった。\n")["measurements"]
    assert [(d["value"], d["metric_id"]) for d in speeds] == [
        (250.0, "llm.prefill_tps"), (60.0, "llm.decode_tps")]


# ---- ⑲ 位取り・単位の正規化（再レビュー要修正） ----

def test_japanese_grouped_number_is_read_as_one_value():
    """目的: 「5万9800円」を 5 と 9800 に分けず、位取り（万・億・千）を 1 つの数として読む。

    根拠: 再レビュー要修正（2026-11-29）。価格が 2 件に割れ、どちらも正しい値でなくなっていた。
    """
    drafts = mx.analyze("価格は 5万9800円 だった。\n")["measurements"]
    assert [(d["value"], d["unit"], d["metric_id"]) for d in drafts] == [
        (59800.0, "JPY", "price.amount")]
    assert drafts[0]["value_text"] == "5万9800"

    big = mx.analyze("価格は 1億2000万円。\n")["measurements"]
    assert [d["value"] for d in big] == [120000000.0]
    thousand = mx.analyze("価格は 3千500円。\n")["measurements"]
    assert [d["value"] for d in thousand] == [3500.0]

    # 位取りの前の桁区切りも 1 つの係数として読む（「1,234万円」を 234万 にしない）。
    comma = mx.analyze("価格は 1,234万円 だった。\n")["measurements"]
    assert [(d["value"], d["unit"], d["value_text"]) for d in comma] == [
        (12340000.0, "JPY", "1,234万")]

    # 「日本円」の「日」は助数詞ではなく単位の一部（価格を落とさない）。
    nihon = mx.analyze("価格は 1,234日本円 だった。\n")["measurements"]
    assert [(d["value"], d["unit"], d["metric_id"]) for d in nihon] == [
        (1234.0, "JPY", "price.amount")]


def test_units_are_normalized_by_notation_rules():
    """目的: $ / USD / 円 / ¥ と tok/s / tokens/s を同じ単位に揃える。

    根拠: 再レビュー要修正（2026-11-29）。表記ゆれの一覧ではなく、記号・語・大小・全半角の
    規則で正規化する。測定に保存する単位も同じ形にする。
    """
    assert mv.normalize_unit(699, "$") == mv.normalize_unit(699, "USD")
    assert mv.normalize_unit(699, "¥") == mv.normalize_unit(699, "円") == mv.normalize_unit(699, "JPY")
    assert mv.normalize_unit(60, "tokens/s") == mv.normalize_unit(60, "tok/s")
    assert mv.canonical_unit("$") == "USD"
    assert mv.canonical_unit("円") == "JPY"
    assert mv.canonical_unit("tokens/s") == "tok/s"
    assert mv.canonical_unit("tokens/second") == "tok/s"     # /sec を /second より先に置き換えない
    assert mv.canonical_unit("tokens/seconds") == "tok/s"    # 複数形
    assert mv.canonical_unit("tokens/sec") == "tok/s"
    assert mv.canonical_unit("＄") == "USD"                 # 全角の記号
    assert mv.canonical_unit("TOKENS/S") == "tok/s"          # 大小
    assert mv.canonical_unit("ｇｂ") == "GB"                  # 全角の単位
    drafts = mx.analyze("価格は $699、速度は 60 tokens/s。\n")["measurements"]
    assert {d["value"]: d["unit"] for d in drafts} == {699.0: "USD", 60.0: "tok/s"}


def test_unit_scan_uses_the_same_normalization_as_measure_vocab():
    """目的: 数の直後の単位を measure_vocab の正規化（_unit_key・canonical_unit）と同じ規則で
    読み、t/s・tokens/second・tokens per second・msec・sec の表記を取り落とさない。

    根拠: 最終レビュー M-1（2026-11-29）。measure_extract の走査は UNIT_DIM の literal だけを
    並べていたため、120 tokens/second・5 t/s・30 msec が単位なしの測定（または 0 件）に
    なっていた。表記を 1 つずつ辞書へ足さず、走査と正規化を同じ規則に一本化する。
    """
    cases = [
        ("デコードは 120 tokens/second だった。", 120.0, "tok/s"),
        ("デコードは 30 tokens per second だった。", 30.0, "tok/s"),
        ("デコードは 5 t/s だった。", 5.0, "tok/s"),
        ("デコードは 5 tps だった。", 5.0, "tok/s"),
        ("応答は 30 msec だった。", 30.0, "ms"),
        ("応答は 2 sec だった。", 2.0, "s"),
        ("応答は 3 s だった。", 3.0, "s"),
    ]
    for text, value, unit in cases:
        drafts = mx.analyze(text)["measurements"]
        assert [(d["value"], d["unit"]) for d in drafts] == [(value, unit)], text

    # 助数詞は今までどおり単位にしない（数字の直後というだけでは単位にしない）。
    assert mx.analyze("参加者は 3 人だった。\n")["measurements"] == []
    assert mx.analyze("2 回 試した。\n")["measurements"] == []

    # 普通の英語の語も単位にしない（「75.3 was the MMLU score.」の was）。
    draft = mx.analyze("75.3 was the MMLU score.\n")["measurements"][0]
    assert (draft["value"], draft["unit"]) == (75.3, "")

    # 未知の単位は捨てず、その単位だけの次元にする（既知の単位と混ぜない）。
    cand = mx.candidates(mb.parse_blocks("性能は 12 flops だった。\n"))
    assert [(n["value"], n["unit"]) for n in cand["numbers"]] == [(12.0, "flops")]
    assert mv.unit_dim("flops") == "unit:flops"
    assert mv.normalize_unit(12, "flops")[2] != mv.normalize_unit(12, "GB")[2]


def test_unknown_english_words_are_not_units():
    """目的: 数の直後にある普通の英語の語（overall・total・vs）を単位にせず、値と指標を残す。

    根拠: M-1 の実装（1 回目・2026-11-29 のレビュー）が知らない語を「直後が英字でなければ
    単位」としていたため、`75.3 overall.` が `unit:overall` になり、単位と指標の食い違いで
    測定ごと消えていた（直す前は 75.3 を score として残していた）。知らない語は、直後が
    日本語のときだけ単位として採る（「12 flops だった」）。
    """
    out = mx.analyze("MMLU score reaches 75.3 overall.\n")["measurements"]
    assert [(d["value"], d["unit"], d["metric_id"]) for d in out] == [(75.3, "", "llm.score")]

    out = mx.analyze("It costs $100 total.\n")["measurements"]
    assert [(d["value"], d["unit"], d["metric_id"]) for d in out] == [(100.0, "USD", "price.amount")]

    # 「75.3 vs 80.1」の vs も単位にしない（前から測定にならない入力のまま）。
    # 範囲の両端の単位も同じ判定を通す（overall を範囲の単位にしない）。
    out = mx.analyze("The MMLU score is 75 to 80 overall.\n")["measurements"]
    assert [(d["value"], d["unit"], d["metric_id"]) for d in out] == [(75.0, "", "llm.score")]


# ---- ⑳ 範囲・約（再レビュー小） ----

def test_range_is_one_measurement_with_min_and_max():
    """目的: 「10〜20 tok/s」を 2 つの値に分けず、範囲 1 件（下限・上限）として読む。

    根拠: 再レビュー小（2026-11-29）。範囲の両端を捨てて 0 件になっていた。
    """
    drafts = mx.analyze("速度は 10〜20 tok/s だった。\n")["measurements"]
    assert len(drafts) == 1
    draft = drafts[0]
    assert (draft["value"], draft["value_min"], draft["value_max"]) == (10.0, 10.0, 20.0)
    assert draft["unit"] == "tok/s" and draft["value_text"] == "10〜20"


def test_approximation_keeps_the_value_and_marks_the_qualifier():
    """目的: 「約 60 tok/s」を取りこぼさず、値は 60 のまま stat で近似と分かるようにする。

    根拠: 再レビュー小（2026-11-29）。約の付いた数が全部捨てられていた。値そのものは
    変えない（value_norm を変えない）。
    """
    draft = mx.analyze("応答は約 60 tok/s だった。\n")["measurements"][0]
    assert (draft["value"], draft["unit"], draft["stat"]) == (60.0, "tok/s", "approx")


# ---- ㉑ 価格の通貨・税（再レビュー小） ----

def test_price_attaches_currency_and_tax_conditions():
    """目的: 価格の数に、通貨（単位の記号）と税の条件を規則から付ける。

    根拠: 再レビュー小（2026-11-29）。measure_vocab に定義だけあった currency / tax が
    測定の条件に繋がっていなかった。製品の仕様（hw）は付けない（2.3）。
    """
    out = mx.analyze("R9700 の価格は $699（税込）だった。\n")
    draft = _by_value(out["measurements"], 699.0)
    assert draft["metric_id"] == "price.amount"
    assert _pairs(draft) == {"currency": ("$", "explicit"), "tax": ("税込", "explicit")}

    yen = mx.analyze("価格は 9800円（税抜）だった。\n")["measurements"]
    assert _pairs(yen[0]) == {"currency": ("円", "explicit"), "tax": ("税抜", "explicit")}


def test_tax_condition_attaches_to_only_the_nearest_price():
    """目的: 同じ節に価格が 2 つあるとき、「税込」を最も近い 1 つの価格にだけ付ける。

    根拠: 最終レビュー run 12 の verify（2026-11-29）。「$100 と $200 は税込」で同じ
    税の条件が両方の価格に写っていた。条件は原文の位置から 1 対 1 に結ぶ。
    """
    out = mx.analyze("価格は $100 と $200 は税込 だった。\n")
    pairs = {d["value"]: _pairs(d) for d in out["measurements"]}
    assert "tax" not in pairs[100.0]
    assert pairs[200.0]["tax"] == ("税込", "explicit")

    # 読点で節が分かれても、文に 1 つだけの税の語は最も近い価格 1 つにだけ付ける。
    split = mx.analyze("価格は $100、$200 は税込 だった。\n")
    pairs = {d["value"]: _pairs(d) for d in split["measurements"]}
    assert "tax" not in pairs[100.0]
    assert pairs[200.0]["tax"] == ("税込", "explicit")

    # 通貨の印が無い数（200）は価格にしない（単位の要る指標を単位の無い数に付けない・Claude の評価 2026-11-29）。
    unmarked = mx.analyze("価格は $100 と 200 税込 だった。\n")
    assert [d["value"] for d in unmarked["measurements"]] == [100.0]

    # 助数詞（2 年間・3 回・3 台）は価格にしない。税の語は価格 1 つに付く。
    for text in ("価格は 9800円 で 2 年間保証 税込 だった。\n",
                 "価格は $100 と 3 回払い 税込 だった。\n",
                 "価格は $100（3 台セット）税込 だった。\n"):
        pairs = {d["value"]: _pairs(d) for d in mx.analyze(text)["measurements"]}
        assert 2.0 not in pairs and 3.0 not in pairs       # 助数詞は測定にならない
        price = 9800.0 if "9800" in text else 100.0
        assert pairs[price]["tax"] == ("税込", "explicit"), text


# ---- 物差し（C6a）で分かった誤りの直し（2026-11-29）。規則ごとに正例と負例 ----

def _vm(text):
    return [(d["value"], d["metric_id"], d["unit"]) for d in mx.analyze(text)["measurements"]]


def test_numbers_in_code_are_not_measurements():
    """目的: コードの塊・行内のコード・フェンスの無いコードの行の数を測定にしない。

    根拠: 物差し（C6a）の余計な取り出し 217 件の最大の原因。Swift の `$0` が価格 0 ドル・JSON の秒が時間になっていた。
    """
    assert _vm("価格は $100 です。\n") == [(100.0, "price.amount", "USD")]
    assert _vm("```\nprice = $100\n```\n") == []
    assert _vm("設定は `timeout = 300 ms` です。\n") == []
    assert _vm(" .map { $0.items }\n .filter { $1 > 3 }\n") == []
    assert _vm("\"alignmentPeriod\": \"300s\",\n") == []
    # 負例: 普通の文の測定は残す
    assert _vm("デコードは 60 tok/s でした。\n") == [(60.0, "llm.decode_tps", "tok/s")]


def test_unitless_number_needs_a_metric_word_in_the_clause():
    """目的: 単位の無い数は、同じ節に指標の語があるときだけ測定にする。節の見出しの語は付けない。

    根拠: 見出しの「スコア」が設定値（VLLM_BATCH_INVARIANT=1）・版（Speedometer 3.1）・上限（26 択）に付き、44 件
    が llm.score の余計な取り出しだった。単位つきの数は見出しの指標を引き続き使う（「## メモリ」の 32 GB）。
    """
    heading = "## スコアの測定\n"
    assert _vm(heading + "VLLM_BATCH_INVARIANT=1 を付けて起動します。\n") == []
    assert _vm(heading + "Speedometer 3.1 を実行しました。\n") == []
    assert _vm(heading + "上限は 64 問、26 択です。\n") == []
    assert _vm("## 結果\nMMLU スコアは 80 でした。\n") == [(80.0, "llm.score", "")]
    assert _vm("## メモリ\n必要なのは 32 GB です。\n") == [(32.0, "hw.memory_size", "GB")]


def test_version_after_product_name_and_assignment_are_not_values():
    """目的: 単位の無い、製品名の直後の版（Python 3.15・Speedometer 3.1）と代入の右辺（FOO=1）を値にしない。

    負例: 指標の語の直後の数（MMLU 75.3）・単位つきの数は値として残す。
    """
    assert _vm("MMLU スコア Speedometer 3.1 と Python 3.15 を使った。\n") == []
    assert _vm("MMLU スコア: FOO=1 と x = 2 を設定した。\n") == []
    assert _vm("MMLU 75.3 を記録した。\n") == [(75.3, "llm.score", "")]
    assert _vm("Python 3.15 は 12 GB 使う。\n") == [(12.0, "hw.memory_size", "GB")]


def test_decades_are_not_seconds():
    """目的: 「the 30s」「1990s」「'90s」は年代であって秒ではない。負例: 「30s」だけ・「30 s」は時間。"""
    assert _vm("Photos from the 30s and the 1990s and '90s are shown.\n") == []
    assert _vm("The run took 30s.\n") == [(30.0, "time", "s")]


def test_setting_time_is_not_a_measurement_but_other_dimensions_stay():
    """目的: 同じ節に再試行・間隔・タイムアウト・待機・debounce・backoff などの設定の語がある時間は測定にしない。

    負例: 同じ節の別の次元（仕様の 128GB）・指標の語のある時間（TTFT）・設定の語の無い所要時間は残す。
    """
    assert _vm("再試行の間隔は 10 秒です。\n") == []
    assert _vm("The retry interval is 30 s.\n") == []
    assert _vm("debounce は 300ms にした。\n") == []
    assert _vm("最大 128GB のメモリで、再試行は 5 秒おき。\n") == [(128.0, "hw.memory_size", "GB")]
    assert _vm("TTFT は 120 ms でした。\n") == [(120.0, "llm.ttft_ms", "ms")]
    assert _vm("処理に 12 秒かかった。\n") == [(12.0, "time", "秒")]


def test_new_units_become_measurements_with_default_metrics():
    """目的: 倍率・毎秒の回数・画素・通信の速さ・寸法・重さ・電池・効率・明るさが、既定の指標つきの測定になる。

    負例: 240 x 240 の x は倍率にしない（寸法の区切り）。5G の G はグラムにしない。
    """
    cases = {
        "速度は 2.5 倍でした。": (2.5, "ratio"),
        "It is 1.37× faster.": (1.37, "ratio"),
        "It handled 8,348 calls/s.": (8348.0, "rate"),
        "Rendered at 22.5 fps.": (22.5, "rate"),
        "A 200MP main camera.": (200.0, "hw.camera_resolution"),
        "Supports 10Gbps ports.": (10.0, "hw.data_rate"),
        "Memory bandwidth of 13.4 TB/s.": (13.4, "hw.data_rate"),
        "A 6.9-inch display.": (6.9, "hw.display_size"),
        "ディスプレイは約5.4型です。": (5.4, "hw.display_size"),
        "本体は約70mmです。": (70.0, "hw.dimensions"),
        "重さは約260gです。": (260.0, "hw.weight"),
        "It weighs 3,300 pounds.": (3300.0, "hw.weight"),
        "バッテリーは7050mAhです。": (7050.0, "hw.battery_capacity"),
        "At 8.6 tokens per watt.": (8.6, "efficiency"),
        "Up to 2,600 nits of brightness.": (2600.0, "hw.brightness"),
    }
    for text, (value, metric) in cases.items():
        got = [(v, m) for v, m, _u in _vm(text)]
        assert (value, metric) in got, (text, got)
    assert [m for _v, m, _u in _vm("It has a 240 x 240 resolution.")] == []
    assert _vm("ドコモの5Gホームルーター。\n") == []


def test_spec_metrics_do_not_take_benchmark_conditions():
    """目的: 製品の仕様の測定（画面の大きさ・重さ・電池など）に、エンジン・量子化など測定の条件を付けない。

    根拠: 価格に製品の仕様を付けない（2.3）のと同じ。物差しで 6.9-inch に hw=snapdragon8elite が付いていた。
    """
    drafts = mx.analyze("Snapdragon 8 Elite 搭載で、6.9-inch の画面と 5,000mAh の電池を備える。\n")["measurements"]
    assert [d["metric_id"] for d in drafts] == ["hw.display_size", "hw.battery_capacity"]
    assert all(d["conds"] == [] for d in drafts)


def test_hyphenated_unit_in_a_list_item_is_a_product_name():
    """目的: 箇条書きの「13-inch MacBook Air」は製品の名前で、寸法の値にしない。本文の「6.9-inch display」は値。"""
    assert _vm("- 13-inch MacBook Air (M5 chip)\n") == []
    assert [(v, m) for v, m, _u in _vm("It has a 6.9-inch display.\n")] == [(6.9, "hw.display_size")]


def test_rank_ordinal_and_amount_equivalent_numbers_are_not_measurements():
    """目的: 順位（No 1s・#1・1st）と量のたとえ（「テレビ約15秒分」）の数を測定にしないこと。測った 15 秒・No の付かない数は残す。
    根拠: 2026-12-13 の確認表（PINK の「four No 1s」が 1 s、「テレビ約15秒分」が 15 秒の測定になっていた）。語の表でなく形（No/# の直後・時間の単位の直後の「分」）で決める。"""
    for text in ("She has four No 1s on the chart.\n", "It was #1 for weeks.\n", "He finished 1st today.\n", "電力は0.33ワット時（テレビ約15秒分）という。\n"):
        assert all(d["value_text"] not in ("1", "15") for d in mx.analyze(text)["measurements"]), text
    kept = mx.analyze("起動は 15 秒かかった。\n")["measurements"]
    assert [d["value"] for d in kept] == [15.0]
    assert [d["value"] for d in mx.analyze("## 32 GB のメモリ\n")["measurements"]] == [32.0]


def test_unitless_number_in_a_free_text_table_cell_does_not_borrow_the_column_metric():
    """目的: 表の文章のセル（「画像30+動画10参照」）の単位の無い数に、列・行の指標（価格）を付けないこと。数だけのセルは今までどおり。
    根拠: 2026-12-13 の確認表（Seedance の「動画10参照」が price.amount 10 になっていた）。"""
    text = "| モデル | 価格 | 備考 |\n|---|---|---|\n| Foo | 12 | 画像30+動画10参照 |\n"
    got = {d["value_text"] for d in mx.analyze(text, known_names=["Foo"])["measurements"] if d["metric_id"] == "price.amount"}
    assert "10" not in got and "30" not in got


def test_a_foreign_proper_name_between_subject_and_number_marks_the_number_as_not_the_subjects():
    """目的: subject（既知の物）と数値の間に別の固有名（記事の物の表に無い Sonnet・CreepJS）が挟まるとき、その数値に foreign_owner を付けること（物に結ばない）。
    挟まるのが指標・単位・略語・小文字の語のときは付けない。根拠: 2026-12-13 の確認表（Opus の −51% は Sonnet の値）。"""
    text = "出力トークン：Opus は約 −5%、Sonnet は約 −51%\n"
    got = {d["value_text"]: d["foreign_owner"] for d in mx.analyze(text, known_names=["Opus"])["measurements"]}
    assert got["−5"] is False and got["−51"] is True
    plain = mx.analyze("Opus input is $15 and Output $75 on GPU; the output is large\n", known_names=["Opus"])["measurements"]
    assert plain and not any(d["foreign_owner"] for d in plain)


def test_compound_duration_second_part_and_headed_table_other_cell_numbers_are_not_measurements():
    """目的: 「13 min 11 s」の後ろの組を単独の 11 秒にしないこと。見出しのある表で、見出しに指標の語が無い列の単位の無い数（「23/29」）が、同じ行の別のセルの指標（$ の費用）を借りて価格にならないこと。
    根拠: 2026-12-13 の確認表（Lean の 11 s・Opus 5.5 の「23/29」が price.amount 23）。"""
    got = [d["value_text"] for d in mx.analyze("exit 0, 13 min 11 s. then 1h 30m later.\n")["measurements"]]
    assert "11" not in got and "30" not in got
    text = "| モデル | 正解数 | 費用 |\n|---|---|---|\n| Opus 5.5 | 23/29 | $3.07 |\n"
    got = {d["value_text"]: d["metric_id"] for d in mx.analyze(text, known_names=["Opus 5.5"])["measurements"]}
    assert got.get("23") != "price.amount" and got.get("3.07") == "price.amount"


def test_model_number_with_digits_between_subject_and_number_is_a_foreign_name():
    """目的: ハイフンでつながる型番（CK-DC10AM-BM）も別の固有名として数えること。根拠: 2026-12-13 の確認表（「CK-DC08AM-BM が 4880 円、CK-DC10AM-BM が 5380 円」で後ろの値が前の型番に結ばれた）。"""
    text = "セール価格は「CK-DC08AM-BM」が4880円、1.0Lの「CK-DC10AM-BM」が5380円。\n"
    got = {d["value_text"]: d["foreign_owner"] for d in mx.analyze(text, known_names=["CK-DC08AM-BM"])["measurements"] if d["subject_text"]}
    assert got.get("5,380") is True or got.get("5380") is True


def test_build_progress_and_math_dollar_numbers_are_not_measurements():
    """目的: ビルドの進み具合「[100%] Building」と、数式の囲み「$-0.1059...$」の数を測定にしないこと（単独の % の値・普通の価格は残す）。
    根拠: 2026-12-13 の確認表（imatrix の 100%・Python の -0.1059$）。"""
    assert not [d for d in mx.analyze("[100%] Building CXX object foo\n")["measurements"] if d["value_text"] == "100"]
    assert not [d for d in mx.analyze("復元された値は $-0.1059...$ や $0.0341...$ です。\n")["measurements"]]
    assert [d["value"] for d in mx.analyze("精度は 100% でした。価格は $20 です。\n")["measurements"]] == [100.0, 20.0]


def test_number_owned_by_a_part_modifier_or_comparison_partner_is_marked_foreign():
    """目的: 数が名前の持ち物でない形（4 段目）に foreign_owner を付けること。①「S の NP が・も・を 数」（NP は別の主語・目的語）②「S 風の・搭載の NP」③「S と比べ・より …」④「S（…）より大きい <小文字の型番> 数」。
    「S の NP は 数」「S の NP 数」（S の属性の値）と、普通の「S は 数」は付けない。根拠: 2026-12-14 の確認表（GTA6 の主人公の家に似た実在の家が 1億円・Cyberpunk 風・qwen3-14b より大きい deepseek-r1-…（10,065MB））。形だけで決める（語の表で発動させない）。"""
    cases = [
        ("GTA6の主人公の家に似た実在の家が1億円を超えていた", "GTA6", "1億", True),
        ("Foo 搭載の別のノートが12万円で売られた", "Foo", "12万", True),
        ("Foo と比べ、Bar は 30% 速い", "Foo", "30", True),
        ("qwen3-14b より大きい deepseek-r1-distill-qwen-14b（10,065MB）は試していません。", "qwen3-14b", "10,065", True),
        ("Stock Advisor の平均リターン 794%", "Stock Advisor", "794", False),
        ("Claude Code の価格は月額 $20", "Claude Code", "20", False),
        ("Foo は12万円で売られた", "Foo", "12万", False),
    ]
    for text, name, num, foreign in cases:
        got = {d["value_text"]: d["foreign_owner"] for d in mx.analyze(text, known_names=[name])["measurements"]}
        assert got[num] is foreign, text


def test_setting_values_status_codes_and_quoted_options_are_not_measurements():
    """目的: 設定の値（大文字の識別子の直後・既定値）・状態の符号（HTTP 500・500s:）・引用符の中の選択肢（"1hour"）を測定にしないこと。量子化名（Q4_K_M）の表・普通の秒は残す。
    根拠: 2026-12-14 の確認表（SSE_TOKEN_TTL（既定 3600 秒）・Postgres が 500s: could not resize・選択肢 "1hour"）。形で決める。"""
    for text in ("トークンの有効期限（SSE_TOKEN_TTL、既定 3600 秒）を持っています。", "Postgres が 500s: could not resize shared memory", 'switch to the "1hour" cache?', "HTTP 500 が返る。デフォルト 30 秒。", "timeout defaults to 30 s"):
        assert not mx.analyze(text)["measurements"], text
    assert [d["value"] for d in mx.analyze("応答は 1.2 秒でした。Q4_K_M で 60 tok/s。\n")["measurements"]] == [1.2, 60.0]
    assert [d["value"] for d in mx.analyze("RUN_FINISHED SUCCEEDED 104617ms +21/~0/-0\n")["measurements"]] == [104617.0]      # 識別子と数の間に語がある（イベントのログ）は設定でない


def test_scale_words_multiply_the_number():
    """目的: 「9.16 billion ドル」「$2bn」「1.5兆円」の尺度の語を数に掛けること（掛けないと 9.16 ドルになる）。35B・16K のような大きさ・文脈長の記号は掛けない。根拠: 2026-12-14 の確認表（Snowflake の売上高 9.16 billion が $9.16）。"""
    got = {d["value_text"]: d["value"] for d in mx.analyze("Snowflake revenue could jump to $9.16 billion, or $2bn, or 1.5兆円. 16K ctx.\n", known_names=["Snowflake"])["measurements"]}
    assert got["9.16 billion"] == 9.16e9 and got["2bn"] == 2e9 and got["1.5兆"] == 1.5e12
    assert "16" not in got or got["16"] == 16.0


def test_identifier_with_underscore_is_not_a_mention_of_a_known_name():
    """目的: 関数名 sqlite_put_sky_patch の sqlite を物 SQLite の言及にしないこと。根拠: 2026-12-14 の確認表（自作の関数の 36.87 ms が SQLite の値）。"""
    text = "| op | ms |\n|---|---|\n| sqlite_put_sky_patch | 36.87 ms |\n"
    got = mx.analyze(text, known_names=["SQLite", "sqlite"])["measurements"]
    assert got and not any(d["subject_text"] for d in got)


def test_model_size_inside_an_identifier_is_not_a_memory_value():
    """目的: 「ollama:ollama/qwen3.5:9b」「granite-docling-v2-2b」のような識別子の中の大きさ（9b・2b）を、メモリ 9 B の測定にしないこと。普通の「9 B」「16GB」は残す。根拠: 2026-12-14 の確認表（ollama の 9b）。"""
    assert not mx.analyze("I added an entry for ollama:ollama/qwen3.5:9b in model-core.js\n")["measurements"]
    assert not mx.analyze("--hf-path ibm-granite/granite-docling-v2-2b --q-bits 8\n")["measurements"]
    assert [d["value"] for d in mx.analyze("RAM は 16GB です。\n")["measurements"]] == [16.0]
