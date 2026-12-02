"""取得先が急に減る置き換えを当てない守り（config_guard）と、取得先の数の推移（診断）の試験。

目的: ①項目が半分以下（3 件以上減る）・または 50 件以上減る文書を、同期が手元へ当てない ②記事 0 件の機械の既定の文書が、データのある機械の文書を置き換えない
③止めた文書は捨てず、要対応に出て、利用者が確かめて「当てる」「捨てる」ができる ④取得先の数が最大から急に減ったら診断が要対応にする ⑤小さな変更・増える変更は今までどおり通る。
根拠: 2026-12-02 の事故。移行の途中、空の QNAP が正本になって突き合わせで勝ち、0.2.10 の同期が sources.json をファイル丸ごとで置き換え、推論 PC の取得先が
rss 460 → 2・github 21 → 1・categories 400 → 0 に減った。通信しない。
"""
from __future__ import annotations

import json

from noesis import config_guard as g
from noesis import db as news_db, diagnostics, replica, replication, sources
from noesis.config import data_dir


def big(n_rss=460, n_gh=21) -> dict:
    d = json.loads(json.dumps(sources.DEFAULT_CONFIG))
    d["rss"] = [{"name": f"f{i}", "url": f"https://e{i}.example/feed"} for i in range(n_rss)]
    d["github"] = [f"o/r{i}" for i in range(n_gh)]
    d["categories"] = {f"rss:https://e{i}.example/feed": "分類" for i in range(n_rss)}
    d["intervals"] = {f"rss:https://e{i}.example/feed": 60 for i in range(81)}
    return d


def put(doc: dict) -> None:
    p = data_dir() / "news" / "sources.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    replication.refresh_configs(force=True)


def on_disk() -> dict:
    return json.loads((data_dir() / "news" / "sources.json").read_text(encoding="utf-8"))


def test_shrink_reason_thresholds():
    cur = big(20, 0)
    assert g.shrink_reason("sources", cur, big(8, 0)) is not None                # 半分以下
    assert g.shrink_reason("sources", cur, big(15, 0)) is None                   # 少し減るだけ
    assert g.shrink_reason("sources", big(400, 0), big(340, 0)) is not None      # 半分に届かなくても 50 件減る
    assert g.shrink_reason("sources", cur, big(40, 0)) is None                   # 増える
    assert g.shrink_reason("sources", big(3, 0), big(1, 0)) is None              # 3 件に満たない減り方（小さな設定）


def test_empty_machine_default_doc_does_not_replace_a_machine_with_data(monkeypatch):
    """事故の再現: 手元（推論 PC）は rss 460・github 21。相手（空の正本）は既定（rss 2・github 1）。手元のファイルは変わらず、要対応に出る。"""
    mine = big()
    put(mine)
    incoming = json.dumps(sources.DEFAULT_CONFIG, ensure_ascii=False)
    replica._apply_config("sources", incoming)
    after = on_disk()
    assert len(after["rss"]) == 460 and len(after["github"]) == 21 and len(after["categories"]) == 460      # 減っていない
    held = g.summary()
    assert [h["name"] for h in held] == ["sources"] and held[0]["from"] > 400 and held[0]["to"] <= 6
    with news_db.session() as db:
        probs = diagnostics.build(db)["problems"]
    assert any("取得先が大きく減る変更を止めました" in p["text"] for p in probs)
    replica._apply_config("sources", incoming)      # 何度来ても 1 件のまま
    assert len(g.summary()) == 1


def test_default_doc_with_data_is_blocked_even_for_small_shrink(monkeypatch):
    monkeypatch.setattr(g, "_has_articles", lambda: True)
    cur = big(8, 0)       # 手元 8+1+2=11 件。相手は既定（6 件）= 半分以下ではないが既定の文書
    assert g.shrink_reason("sources", cur, sources.DEFAULT_CONFIG, has_data=True) is not None
    assert g.shrink_reason("sources", cur, sources.DEFAULT_CONFIG, has_data=False) is None


def test_blocked_doc_can_be_applied_or_dismissed():
    put(big())
    incoming = json.dumps(sources.DEFAULT_CONFIG, ensure_ascii=False)
    replica._apply_config("sources", incoming)
    assert g.apply("sources") is True
    assert len(on_disk()["rss"]) == 2 and g.summary() == []                       # 利用者が確かめて当てた
    put(big())
    replica._apply_config("sources", incoming)
    assert g.dismiss("sources") is True and len(on_disk()["rss"]) == 460 and g.summary() == []
    assert g.dismiss("sources") is False and g.apply("sources") is False


def test_normal_changes_still_pass():
    put(big(40, 2))
    replica._apply_config("sources", json.dumps(big(55, 2), ensure_ascii=False))       # 増える
    assert len(on_disk()["rss"]) == 55 and g.summary() == []
    replica._apply_config("sources", json.dumps(big(50, 2), ensure_ascii=False))       # 少し減る
    assert len(on_disk()["rss"]) == 50 and g.summary() == []


def test_channels_and_connectors_are_guarded_too():
    cur = {"channels": [{"id": f"c{i}"} for i in range(8)]}
    assert g.shrink_reason("channels", cur, {"channels": [{"id": "c0"}]}) is not None
    cc = {"connectors": {f"k{i}": {} for i in range(10)}, "promotion": {}}
    assert g.shrink_reason("connectors", cc, {"connectors": {"k0": {}}, "promotion": {}}) is not None
    assert g.shrink_reason("settings", cc, {}) is None


def test_diagnostics_flags_a_sudden_drop_and_blocked_change(monkeypatch):
    put(sources.DEFAULT_CONFIG | {"rss": [{"name": "a", "url": "https://a.example/f"}]})
    monkeypatch.setattr(diagnostics.metrics, "daily_history", lambda: [{"day": "2026-12-01", "sources": 481}])
    s = diagnostics.sources_section()
    assert s["peak"] == 481 and s["dropped"] is True and s["count"] < 10
    with news_db.session() as db:
        probs = diagnostics.build(db)["problems"]
    assert any("取得先の数が急に減っています" in p["text"] for p in probs)
    monkeypatch.setattr(diagnostics.metrics, "daily_history", lambda: [{"day": "2026-12-01", "sources": 8}])
    assert diagnostics.sources_section()["dropped"] is False
