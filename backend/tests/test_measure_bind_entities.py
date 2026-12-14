"""測定を物に結ぶ小さな処理の固定。目的: subject が記事の物と同じキーのときだけ（または一番長い部分一致が 1 つのときだけ）entity_id を入れ、当たらない・曖昧なときは結ばないこと。根拠: measure_store.bind_entities の docstring。"""
from noesis import measure_store as ms

ENTS = [(1, "RTX 4090", "rtx4090", "product"), (2, "Llama 3", "llama3", "model"), (3, "Llama 3.1", "llama31", "model"), (4, "GPU", "gpu", "product")]


def test_exact_and_contained_and_none():
    ds = [{"subject_text": "RTX 4090"}, {"subject_text": "Llama 3.1 70B"}, {"subject_text": "Foo"}, {"subject_text": ""}]
    st = ms.bind_entities(ds, ENTS)
    assert ds[0]["entity_id"] == 1 and ds[0]["entity_match"] == "exact"
    assert ds[1]["entity_id"] == 3 and ds[1]["entity_match"] == "contained"       # llama3 と llama31 のうち長いほう
    assert "entity_id" not in ds[2] and "entity_id" not in ds[3]
    assert st["exact"] == 1 and st["contained"] == 1 and st["none"] == 2


def test_ambiguous_same_length_is_not_bound():
    ds = [{"subject_text": "Alpha Delta"}]
    st = ms.bind_entities(ds, [(1, "Alpha", "alpha", "product"), (2, "Delta", "delta", "product")])
    assert "entity_id" not in ds[0] and st["ambiguous"] == 1


def test_short_keys_are_not_contained_matches():
    ds = [{"subject_text": "GPU cluster"}]
    ms.bind_entities(ds, [(4, "GPU", "gpu", "product")])
    assert "entity_id" not in ds[0]


def test_non_thing_subjects_use_the_sentence_product_but_company_and_standard_subjects_do_not():
    """目的: 物の名前でない subject（コード・一般名詞・部品の総称の略語）と空の subject だけが、同じ文の製品に結ばれること。subject が会社・規格に当たったときは、近さで別の物に結ばない（評価 2026-12-13: 一覧で別の商品の値が 1 つの物に並んだ）。"""
    ents = [(1, "Pixel 10", "pixel10", "product"), (2, "Google", "google", "org"), (3, "SIP", "sip", "tech"), (4, "VRAM", "vram", "product")]
    for sub in ("--n-gpu-layers 9", "unit_price", "VRAM", "white and yellow", "`x`"):
        assert ms.subject_is_not_a_thing(sub), sub
    assert not ms.subject_is_not_a_thing("Pixel 10") and not ms.subject_is_not_a_thing("M5 MacBook Air")
    text = "Google の Pixel 10 は 999 ドルです。SIP は 5 秒です。"
    ds = [{"subject_text": "Google", "span_start": text.index("999")}, {"subject_text": "SIP", "span_start": text.index("5 秒")},
          {"subject_text": "VRAM", "span_start": text.index("999")}]
    ms.bind_entities(ds, ents, text)
    assert "entity_id" not in ds[0]                                           # 会社 Google は結ばず、近さでも結ばない（subject があるので）
    assert "entity_id" not in ds[1]                                           # 規格・プロトコル（tech）には結ばない（同じ文に製品も無い）
    assert ds[2]["entity_id"] == 1                                            # 総称の略語は subject では結ばず、同じ文の製品へ


def test_named_subject_that_matches_no_thing_is_not_bound_by_proximity():
    """目的: 一覧の記事で「JoyBuggy 42.24$」のような別の商品の値が、同じ文にたまたま出た記事の物（Epic Game Store）に結ばれないこと。subject が空のときだけ近さで結ぶ。"""
    ents = [(1, "Epic Game Store", "epicgamestore", "software")]
    text = "Epic Game Store の安売り: JoyBuggy 42.24$ / Playsum 25.98$"
    ds = [{"subject_text": "JoyBuggy", "span_start": text.index("42.24")}, {"subject_text": "", "span_start": text.index("42.24")}]
    ms.bind_entities(ds, ents, text)
    assert "entity_id" not in ds[0]
    assert ds[1]["entity_id"] == 1 and ds[1]["entity_match"] == "sentence"


def test_derivative_subjects_are_not_contained_matches():
    """目的: 「MiniMax-H3-Lite」「zai-org/glm-5.3-uncensored」のような派生を本体の物に結ばず、「Llama 3.1 70B」のような大きさつきは結ぶこと。"""
    ents = [(1, "MiniMax-H3", "minimaxh3", "model"), (2, "GLM-5.3", "glm53", "model"), (3, "Llama 3.1", "llama31", "model")]
    ds = [{"subject_text": "MiniMax-H3-Lite"}, {"subject_text": "zai-org/glm-5.3-uncensored"}, {"subject_text": "Llama 3.1 70B"}, {"subject_text": "MiniMax-H3 の API"}]
    ms.bind_entities(ds, ents)
    assert "entity_id" not in ds[0] and "entity_id" not in ds[1]
    assert ds[2]["entity_id"] == 3 and ds[3]["entity_id"] == 1


def test_table_row_only_binds_the_number_cell_or_the_row_head():
    """目的: 「炊飯器 | ChatGPT | 10回中9回 | 約23,800円」の価格を、別の列にある ChatGPT に結ばないこと。同じセル・行頭のセルの物は結ぶ。"""
    ents = [(1, "ChatGPT", "chatgpt", "software"), (2, "Pixel 10", "pixel10", "product")]
    text = "| 品目 | AI | 回数 | 価格 |\n|---|---|---|---|\n| 炊飯器 | ChatGPT | 10回中9回 | 約23,800円 |\n| Pixel 10 | x | y | 999ドル |\n"
    ds = [{"subject_text": "", "span_start": text.index("23,800")}, {"subject_text": "", "span_start": text.index("999")}]
    ms.bind_entities(ds, ents, text)
    assert "entity_id" not in ds[0]
    assert ds[1]["entity_id"] == 2


def test_mention_inside_a_word_is_not_a_mention():
    """目的: 「macOS 14+」の mac を物の Mac の言及にしないこと。"""
    ents = [(1, "Mac", "mac", "product")]
    text = "It is $15 lifetime Pro on macOS 14+."
    ds = [{"subject_text": "", "span_start": text.index("15")}]
    ms.bind_entities(ds, ents, text)
    assert "entity_id" not in ds[0]


def test_venue_after_the_number_and_variant_names_are_not_the_owner():
    """目的: 「$19.50 (-30%) on Steam」の Steam（売り場）と、「Seedance 2.5 Flash」「S2725DSM-A」のような派生の型番の前半を、数値の持ち主にしないこと。
    根拠: 切り替えの確認表（2026-12-13）で、売り場・派生への誤結び付けが × の大半だった。型番でも「X10 12GB」のように数字が続くものは持ち主のまま。"""
    ents = [(1, "Steam", "steam", "software"), (2, "Seedance 2.5", "seedance25", "model"), (3, "S2725DSM", "s2725dsm", "product"), (4, "OPPO Find X10", "oppofindx10", "product")]
    cases = [("Dune $10.59 ( -23% ) on Steam", "Steam", "10.59", False), ("Seedance 2.5 Flash | 約 ¥74", "Seedance 2.5", "74", False), ("S2725DSM-A が 2万9682円", "S2725DSM", "2", False),
             ("OPPO Find X10 の 12GB＋256GB モデルが 17万9800円", "OPPO Find X10", "17", True), ("Seedance 2.5 が $0.30", "Seedance 2.5", "0.30", True),
             ("17万8000円、「OPPO Find X10」が 24万円", "OPPO Find X10", "17", False), ("$24.15 ( -45% ) on Steam $43.91 ( -0% ) on Other", "Steam", "43.91", False)]
    for text, name, num, bound in cases:
        s = text.index(name)
        ds = [{"subject_text": name, "subject_start": s, "subject_end": s + len(name), "span_start": text.index(num), "span_end": text.index(num) + len(num)}]
        ms.bind_entities(ds, ents, text)
        assert ("entity_id" in ds[0]) is bound, text


def test_foreign_owner_and_lowercase_generic_subjects_are_not_bound():
    """目的: 数値の持ち主が別の固有名（foreign_owner）のときと、subject が小文字の一般名詞（table）のときは、同じ文の物に近さでも結ばないこと。
    コード・部品の総称の略語（VRAM）は今までどおり同じ文の製品へ。根拠: 2026-12-13 の確認表（Opus の −51% は Sonnet の値・「table … 1% nonzero」が skbio の関数に結ばれた）。"""
    ents = [(1, "Opus", "opus", "model"), (2, "alpha_diversity", "alphadiversity", "software"), (3, "table", "table", "other"), (4, "imatrix", "imatrix", "software")]
    text = "Opus は約 −5%、Sonnet は約 −51%。alpha_diversity(table) で table が 1% nonzero。"
    ds = [{"subject_text": "Opus", "foreign_owner": True, "span_start": text.index("−51")},
          {"subject_text": "table", "span_start": text.index("1% nonzero")},
          {"subject_text": "", "span_start": text.index("1% nonzero")}]
    ms.bind_entities(ds, ents, text)
    assert "entity_id" not in ds[0] and "entity_id" not in ds[1]
    assert ds[2]["entity_id"] == 2 and ds[2]["entity_match"] == "sentence"
    own = [{"subject_text": "imatrix", "span_start": text.index("1% nonzero")}]
    ms.bind_entities(own, ents, text)
    assert own[0]["entity_id"] == 4                                       # 小文字でも記事の物そのもの（製品の種類）はその物に結ぶ


def test_mention_after_the_number_is_not_the_owner_unless_joined_and_lowercase_exact_subject_is_checked():
    """目的: 数値より後ろにある製品の言及（「32MB SPI NOR flash … Ubuntu 26.04」）を近さで持ち主にしないこと。「1,599 ドルの MacBook」「$20 for Claude」のようにつながるときだけ持ち主。
    subject が小文字の記事の物そのもの（llama.cpp）でも、数値より後ろにあれば（「234.1 KiB … vs 12 MB llama.cpp」）結ばないこと。根拠: 2026-12-14 の確認表（Ubuntu 32MB・llama.cpp 234.1KiB）。"""
    ents = [(1, "Ubuntu", "ubuntu", "software"), (2, "MacBook", "macbook", "product"), (3, "Claude", "claude", "software"), (4, "llama.cpp", "llamacpp", "software")]
    for text, num, name, bound in (("Winbond W25Q256JW 32MB SPI NOR flash, drivers in use * Ubuntu 26.04.1 LTS", "32", "", False),
                                   ("お得な 1,599 ドルの MacBook が登場", "1,599", "", True), ("only $20 for Claude today", "20", "", True)):
        ds = [{"subject_text": name, "span_start": text.index(num), "span_end": text.index(num) + len(num)}]
        ms.bind_entities(ds, ents, text)
        assert ("entity_id" in ds[0]) is bound, text
    text = "SPU .text (234.1 KiB / 256 KiB Local Store) vs 12 MB stripped llama.cpp"
    s = text.index("llama.cpp")
    ds = [{"subject_text": "llama.cpp", "subject_start": s, "subject_end": s + 9, "span_start": text.index("234.1"), "span_end": text.index("234.1") + 5}]
    ms.bind_entities(ds, ents, text)
    assert "entity_id" not in ds[0]


def test_named_subject_too_far_from_the_number_is_not_bound():
    """目的: subject（物の名前の形）の終わりから数値までが NAMED_MAX_GAP 文字を超えるとき（長い列挙・機器の一覧）は結ばないこと。近いときと表の行は結ぶ。根拠: 2026-12-14（200 文字以上離れた結び付けはほぼ全部が誤り・inxi の出力の 1,800 文字先の値が CPU に結ばれた）。"""
    ents = [(1, "Ryzen 7", "ryzen7", "product")]
    far = "x" * (ms.NAMED_MAX_GAP + 5)
    for gap, bound in ((" は ", True), (far, False)):
        text = f"Ryzen 7{gap}4 GiB"
        at = text.index("4 GiB")
        ds = [{"subject_text": "Ryzen 7", "subject_start": 0, "subject_end": 7, "span_start": at, "span_end": at + 1}]
        ms.bind_entities(ds, ents, text)
        assert ("entity_id" in ds[0]) is bound, gap


def test_mention_inside_an_identifier_with_underscore_is_not_a_mention():
    """目的: 表の行頭のセルが関数名 `sqlite_put_sky_patch` のとき、その中の sqlite を物 SQLite の言及にしないこと。根拠: 2026-12-14（自作パイプラインの操作の時間が SQLite の値になっていた）。"""
    ents = [(1, "SQLite", "sqlite", "software")]
    text = "| op | ms |\n|---|---|\n| sqlite_put_sky_patch | 36.87 ms |\n| SQLite | 5 ms |\n"
    ds = [{"subject_text": "", "span_start": text.index("36.87")}, {"subject_text": "", "span_start": text.index("5 ms")}]
    ms.bind_entities(ds, ents, text)
    assert "entity_id" not in ds[0]
    assert ds[1]["entity_id"] == 1
