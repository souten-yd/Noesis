"""測定を物に結ぶ小さな処理の固定。目的: subject が記事の物と同じキーのときだけ（または一番長い部分一致が 1 つのときだけ）entity_id を入れ、当たらない・曖昧なときは結ばないこと。根拠: measure_store.bind_entities の docstring。"""
from noesis import measure_store as ms

ENTS = [(1, "RTX 4090", "rtx4090"), (2, "Llama 3", "llama3"), (3, "Llama 3.1", "llama31"), (4, "GPU", "gpu")]


def test_exact_and_contained_and_none():
    ds = [{"subject_text": "RTX 4090"}, {"subject_text": "Llama 3.1 70B"}, {"subject_text": "Foo"}, {"subject_text": ""}]
    st = ms.bind_entities(ds, ENTS)
    assert ds[0]["entity_id"] == 1 and ds[0]["entity_match"] == "exact"
    assert ds[1]["entity_id"] == 3 and ds[1]["entity_match"] == "contained"       # llama3 と llama31 のうち長いほう
    assert "entity_id" not in ds[2] and "entity_id" not in ds[3]
    assert st["exact"] == 1 and st["contained"] == 1 and st["none"] == 2


def test_ambiguous_same_length_is_not_bound():
    ds = [{"subject_text": "Alpha Delta"}]
    st = ms.bind_entities(ds, [(1, "Alpha", "alpha"), (2, "Delta", "delta")])
    assert "entity_id" not in ds[0] and st["ambiguous"] == 1


def test_short_keys_are_not_contained_matches():
    ds = [{"subject_text": "GPU cluster"}]
    ms.bind_entities(ds, [(4, "GPU", "gpu")])
    assert "entity_id" not in ds[0]
