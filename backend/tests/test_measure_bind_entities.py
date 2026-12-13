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


def test_non_thing_subjects_company_and_standard_are_not_bound_and_sentence_product_wins():
    """目的: コードらしい・一般名詞・部品の総称の略語の subject と、会社・規格の種類の物には結ばず、会社にしか当たらないときは同じ文の製品を優先すること。"""
    ents = [(1, "Pixel 10", "pixel10", "product"), (2, "Google", "google", "org"), (3, "SIP", "sip", "tech"), (4, "VRAM", "vram", "product")]
    for sub in ("--n-gpu-layers 9", "unit_price", "VRAM", "white and yellow", "`x`"):
        assert ms.subject_is_not_a_thing(sub), sub
    assert not ms.subject_is_not_a_thing("Pixel 10") and not ms.subject_is_not_a_thing("M5 MacBook Air")
    text = "Google の Pixel 10 は 999 ドルです。SIP は 5 秒です。"
    ds = [{"subject_text": "Google", "span_start": text.index("999")}, {"subject_text": "SIP", "span_start": text.index("5 秒")},
          {"subject_text": "VRAM", "span_start": text.index("999")}]
    ms.bind_entities(ds, ents, text)
    assert ds[0]["entity_id"] == 1 and ds[0]["entity_match"] == "sentence"       # 会社 Google でなく同じ文の製品へ
    assert "entity_id" not in ds[1]                                           # 規格・プロトコル（tech）には結ばない（同じ文に製品も無い）
    assert ds[2]["entity_id"] == 1                                            # 総称の略語は subject では結ばず、同じ文の製品へ
