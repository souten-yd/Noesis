"""目的: MEASUREMENT 3 章の S1（構造を保った本文）・S2（全部の候補）・3.3（適応の予算）を確かめる。

根拠: 2026-11-26 の C1 の実装では「規則は最初の 1 つだけ」「表の行と列を持たない」
「候補の上限が固定（5 か所・1,800 文字）」という問題（MEASUREMENT 0 章 P3・P7・P8）が残っていた。
Codex の下書き（c3-spans など）はそのまま取り込まず、位置・候補・予算の規則だけを
依存なしで書き直す。外部への通信・LLM は使わず、本文は合成のものだけを使う。
"""
from qnapnewshub.measure_blocks import parse_blocks
from qnapnewshub.measure_extract import (
    BUDGET_MAX_CHARS,
    BUDGET_PER_MEASURE,
    budget,
    candidates,
)

TEXT = (
    "# 性能の結果\n"
    "この記事では R9700 と RTX 5090 を比べる。\n"
    "- R9700 は 60 tok/s だった。\n"
    "表 1 測定条件\n"
    "| Model | Speed | Memory |\n"
    "| --- | --- | --- |\n"
    "| R9700 | 60 tok/s | 32 GB |\n"
    "| RTX 5090 | 120 tok/s | 32 GB |\n"
    "生成速度は 12 ms 遅れる。使用率は 95 %、価格は $699 だった。\n"
    "注: 数値はメーカーの公称値。\n"
)

BENCH = (
    "# ベンチ\n"
    "R9700 と RTX 5090 を Q4_K_M と Q4_K_S で比べた。"
    "R9700 の生成速度は 60 tok/s、RTX 5090 は 120 tok/s だった。"
    "遅延は 12 ms、メモリは 32 GB、使用率 95 %、価格 $699。\n"
)


def test_kinds_and_offsets_follow_original_text():
    """目的: 全てのブロックの種類と文字位置が正しく、原文を切り直せること。"""
    blocks = parse_blocks(TEXT)
    assert [b["kind"] for b in blocks] == [
        "heading", "paragraph", "list", "caption",
        "table_row", "table_row", "table_row", "table_row",
        "paragraph", "footnote",
    ]
    for block in blocks:
        assert TEXT[block["start"]:block["end"]] == block["text"]
    assert blocks[0]["level"] == 1
    assert blocks[1]["heading"] == "性能の結果"
    assert blocks[1]["level"] == 1
    assert blocks[-1]["kind"] == "footnote"


def test_list_caption_and_note_section_boundaries():
    """目的: 「* 」の箇条書き・数字の無いキャプション・注の節の終わりを正しく分けること。

    根拠: 2026-11-28 の確認で「* item」が脚注、「表 内容」が見出しに誤分類され、
    注の節の後の見出しが脚注のままになる問題を見つけた（MEASUREMENT 3 章 S1）。
    """
    text = (
        "* R9700 の結果\n"
        "表 内容の一覧\n"
        "注:\n"
        "*1 出典 A\n"
        "\n"
        "# 次の節\n"
    )
    blocks = parse_blocks(text)
    assert [b["kind"] for b in blocks] == [
        "list", "caption", "footnote", "footnote", "heading",
    ]
    for block in blocks:
        assert text[block["start"]:block["end"]] == block["text"]

    rules = parse_blocks("***\n- - -\n# 次の節\n")
    assert [b["kind"] for b in rules] == ["paragraph", "paragraph", "heading"]


def test_table_header_row_col_and_cells():
    """目的: 表の行・列・見出し行・セルが原文の位置とともに取れること。"""
    blocks = parse_blocks(TEXT)
    rows = [b for b in blocks if b["kind"] == "table_row"]
    assert len(rows) == 4
    assert [r["header"] for r in rows] == [True, False, False, False]
    assert [r["row"] for r in rows] == [0, 1, 2, 3]
    assert len({r["table_id"] for r in rows}) == 1
    assert [c["text"] for c in rows[0]["cells"]] == ["Model", "Speed", "Memory"]
    assert rows[2]["cells"][0]["text"] == "R9700"
    assert [c["col"] for c in rows[2]["cells"]] == [0, 1, 2]
    for cell in rows[2]["cells"]:
        assert TEXT[cell["start"]:cell["end"]] == cell["text"]

    # 区切り行が無い表は、数値の無い行を見出し行にする。
    plain = "| Item | Value |\n| R9700 | 60 tok/s |\n"
    plain_rows = [b for b in parse_blocks(plain) if b["kind"] == "table_row"]
    assert [r["header"] for r in plain_rows] == [True, False]


def test_heading_tail_model_params_and_table_cells():
    """目的: 括弧で終わる文・機種の参数・空セルと短い区切り行を正しく扱うこと。

    根拠: 2026-11-29 のレビューで、endswith の引数が文字列で末尾括弧の判定が
    効かなかったこと、モデル名の参数（Llama 3.2 3B）が数値として拾われ、
    空セルで col がずれる指摘を受けた（MEASUREMENT 3 章 S1・S2）。
    """
    assert parse_blocks("同じ環境で行った）\n")[0]["kind"] == "paragraph"

    bench = "Llama 3.2 3B の結果は 60 tok/s。\n"
    got = candidates(parse_blocks(bench))
    assert [n["value"] for n in got["numbers"]] == [60.0]
    assert {s["text"] for s in got["subjects"]} == {"Llama 3.2"}

    tbl = "| A | | C |\n| - | - | - |\n| 1 | 2 | 3 |\n"
    rows = [b for b in parse_blocks(tbl) if b["kind"] == "table_row"]
    assert [r["header"] for r in rows] == [True, False, False]
    assert [c["col"] for c in rows[0]["cells"]] == [0, 1, 2]
    assert rows[0]["cells"][1]["text"] == ""


def test_candidates_collect_every_subject_quant_and_unit():
    """目的: 同じ記事の複数の GPU・量子化と、単位つきの数値を全部拾うこと。"""
    got = candidates(parse_blocks(BENCH), known_names=["R9700", "RTX 5090"])
    assert {s["text"] for s in got["subjects"]} == {"R9700", "RTX 5090"}
    assert {c["value_text"] for c in got["conditions"] if c["key"] == "quant"} == {"Q4_K_M", "Q4_K_S"}
    assert {(n["value"], n["unit"]) for n in got["numbers"]} == {
        (60.0, "tok/s"), (120.0, "tok/s"), (12.0, "ms"),
        (32.0, "GB"), (95.0, "%"), (699.0, "$"),
    }
    for item in got["numbers"]:
        assert BENCH[item["start"]:item["end"]] == item["value_text"]
    assert {"llm.decode_tps", "price.amount"} <= {m["metric_id"] for m in got["metrics"]}


def test_budget_scales_and_caps():
    """目的: 曖昧な測定の数に応じて予算を決め、4,000 文字・1 回で頭打ちにすること。"""
    assert budget(0) == {"ambiguous": 0, "chars": 0, "calls": 0}
    assert budget(1) == {"ambiguous": 1, "chars": BUDGET_PER_MEASURE, "calls": 1}
    assert budget(10) == {"ambiguous": 10, "chars": BUDGET_MAX_CHARS, "calls": 1}
    assert budget(11) == {"ambiguous": 11, "chars": BUDGET_MAX_CHARS, "calls": 1}

    # 表の行の数値は S3 で確定するので、呼び側が曖昧な件数から除く（3.3）。
    blocks = parse_blocks(BENCH + "| Model | Speed |\n| R9700 | 60 tok/s |\n")
    table_ids = {b["id"] for b in blocks if b["kind"] == "table_row"}
    all_numbers = candidates(blocks)["numbers"]
    ambiguous = [n for n in all_numbers if n["block_id"] not in table_ids]
    assert len(all_numbers) == len(ambiguous) + 1
    assert budget(len(ambiguous))["chars"] < BUDGET_MAX_CHARS


def test_sentence_ending_with_period_is_not_a_heading():
    """目的: 英文の文末のピリオドで終わる行を文として扱い、見出しにしない。

    根拠: 最終確認の重大1（2026-11-29）。「The model runs at 120 tok/s.」が見出し扱いに
    なり、直前の節見出し「2.1 Decode performance」の指標の語を引き継げず、120 が
    llm.tps_unspecified に落ちていた。
    """
    blocks = parse_blocks("2.1 Decode performance\nThe model runs at 120 tok/s.\n### 見出し。\n")
    assert [b["kind"] for b in blocks] == ["heading", "paragraph", "heading"]
    assert blocks[1]["heading"] == "2.1 Decode performance"


def test_digits_inside_product_names_are_not_measurements():
    """目的: RTX 4070 Ti の 4070・Q4_K_M の 4 を別の数値として拾わないこと。"""
    text = "RTX 4070 Ti と Q4_K_M について。\n60 tok/s が出た。\n"
    got = candidates(parse_blocks(text))
    assert [n["value"] for n in got["numbers"]] == [60.0]
    assert not any(n["value"] in (4070.0, 4.0) for n in got["numbers"])


def test_code_blocks_and_code_like_lines_are_kind_code():
    """目的: フェンスの中・記号でコードと分かる行（フェンスの無いプレーンテキストのコード）を kind=code にする。

    根拠: 物差し（C6a）で、Swift の `$0`・JSON の thresholdValue・シェルの `$1` が測定（価格・時間）になっていた。
    普通の文・価格（$100）・箇条書きはコードにしない。
    """
    text = ("## 見出し\n"
            "価格は $100 です。\n"
            "```\nx = 300\n```\n"
            " .map { $0.items } // items\n"
            " .asSingle()\n"
            "- 項目 { 3 }\n"
            "通常の文で 12 秒かかった。\n"
            "\"thresholdValue\": 3600,\n"
            "--flag は 3 秒の設定です。\n")
    kinds = [b["kind"] for b in parse_blocks(text)]
    assert kinds == ["heading", "paragraph", "code", "code", "code", "code", "code", "list", "paragraph", "code", "paragraph"]
