"""取得先（sources・connectors・channels）と詳細設定（settings.json）の項目ごとの同期、写しで訳さない仕組みの単体の試験。

目的: ①検索テーマの id がぶつかったら正本の id を残して相手を振り直し、同じ中身で id だけ違えば 1 つにまとめる（冪等・3 者の合わせで消さない）
②振り直した id を参照する物（記事の source_key・取得の状態・sources.json の取得先ごとの表）が付け替わる ③settings.json は共有の項目だけ配り、機械ごとの項目は手元のまま（新しい項目は分類しないと落ちる）
④写しは訳さない（開いたときは正本へ頼む・訳があれば出す）・高品質の翻訳の仕事も出さない・切り替えのあと訳のある記事を訳し直さない。
根拠: 2026-12-02 利用者「情報の取得先も差分同期して。片方に同じ ID の別取得先があれば、正本を基準に ID の再振り分けを行って。取得設定などの詳細設定も合わせること。OpenRouter で二重翻訳を行わないこと。」
docs/REPLICATION.md 4.5・4.6。通信しない。
"""
from __future__ import annotations

import json

import pytest

from noesis import config_merge as cm
from noesis import db as news_db, jobs, polling, replication, replication_merge, replication_ops, settings, settings_share, translate, translate_flow, writer
from noesis.db import Job, NewsItem, NewsTr
from tests.test_news import add
from tests.test_translate import NOW, Mock, en_item, put_body


def ch(cid: str, name: str, include=("x",), **kw) -> dict:
    return {"id": cid, "name": name, "color": "#f5c518", "include": list(include), "exclude": [], "kinds": [], "lang": "both", "limit": 6, "search": True, **kw}


# ---- 検索テーマの id ----

def test_same_id_different_channel_keeps_primary_id_and_renumbers_the_other():
    mine, theirs = [ch("ch6", "正本の物", ["a"])], [ch("ch6", "写しの物", ["b"])]
    out, remap, lost = cm.merge_channels(mine, theirs)
    assert [c["id"] for c in out] == ["ch6", "ch6-2"] and out[0]["name"] == "正本の物" and out[1]["name"] == "写しの物"
    assert remap == {"ch6": "ch6-2"} and lost == []
    again, remap2, _ = cm.merge_channels(out, theirs)      # 冪等: もう一度合わせても増えず、振り直しの表も同じ
    assert again == out and remap2 == {"ch6": "ch6-2"} == cm.channel_remap(out, theirs)


def test_same_content_with_different_id_is_merged_into_the_primary_id():
    out, remap, _ = cm.merge_channels([ch("a1", "同じ", ["k"])], [ch("zz", "同じ", ["K"], limit=9)])
    assert [c["id"] for c in out] == ["a1"] and remap == {"zz": "a1"}


def test_three_way_respects_deletes_and_edits_and_caps():
    base = [ch("a", "A"), ch("b", "B")]
    mine = [ch("a", "A"), ch("b", "B"), ch("m", "M")]          # 正本が M を足した
    theirs = [ch("a", "A", limit=9)]                            # 写しが B を消し、A の件数を変えた
    out, remap, _ = cm.merge_channels(mine, theirs, base)
    assert [c["id"] for c in out] == ["a", "m"] and out[0]["limit"] == 9 and remap == {}
    full = [ch(f"c{i}", f"N{i}") for i in range(12)]
    out, remap, lost = cm.merge_channels(full, [ch("c0", "別", ["q"])])
    assert len(out) == 12 and lost == ["c0"] and remap == {}      # 上限を超える分は足さず数える


def test_source_keys_are_remapped():
    r = {"ch6": "ch6-2"}
    assert cm.remap_key("search:ch6:gnews-ja", r) == "search:ch6-2:gnews-ja" and cm.remap_key("rss:https://x/", r) == "rss:https://x/" and cm.remap_key("search:ch60:hn", r) == "search:ch60:hn"
    doc = {"intervals": {"search:ch6:hn": 30}, "disabled": ["search:ch6:hn"], "fixed": [], "origins": {}, "categories": {}}
    assert cm.remap_sources(doc, r)["intervals"] == {"search:ch6-2:hn": 30} and cm.remap_sources(doc, r)["disabled"] == ["search:ch6-2:hn"]


def test_sources_are_merged_per_item_and_deletes_follow_base():
    base = {"github": ["a/b", "c/d"], "rss": [{"name": "X", "url": "https://x/"}], "intervals": {"rss:https://x/": 30}}
    mine = {"github": ["a/b", "c/d", "m/m"], "rss": [{"name": "X", "url": "https://x/"}], "intervals": {"rss:https://x/": 30}}
    theirs = {"github": ["a/b", "t/t"], "rss": [{"name": "X2", "url": "https://x/"}, {"name": "Y", "url": "https://y/"}], "intervals": {"rss:https://x/": 60}}
    out, _, info = cm.merge_doc("sources", mine, theirs, base)
    assert out["github"] == ["a/b", "m/m", "t/t"]      # 写しが c/d を消した・正本が m/m・写しが t/t を足した
    assert [f["url"] for f in out["rss"]] == ["https://x/", "https://y/"] and out["rss"][0]["name"] == "X2" and out["intervals"] == {"rss:https://x/": 60} and info["conflicts"] == []
    out2, _, info2 = cm.merge_doc("sources", {"github": ["a"]}, {"github": ["b"]})      # base なし: 和集合
    assert out2["github"] == ["a", "b"]
    _, _, info3 = cm.merge_doc("prefs", {"1": {"a": 1}}, {"1": {"a": 2}})
    assert info3["conflicts"] == ["1/a"]


# ---- 設定の共有 ----

def test_every_setting_is_classified_as_shared_or_machine_local():
    assert settings_share.unclassified(settings.normalize({})) == []
    a = set(settings_share.SHARED) & set(settings_share.LOCAL)
    assert not a


def test_only_shared_settings_travel_and_machine_ones_stay(isolated_data):
    s = settings.save({"link": {"allow_confidential": True}, "peer": {"shards": ["xx"]}, "llm": {"digest_focus": "A"}, "translate": {"threads": 7, "ondemand": True}, "feed_refresh_minutes": 20})
    body = replication._config_body("settings")  # noqa: SLF001
    shared = json.loads(body)
    assert "link" not in shared and "peer" not in shared and "storage" not in shared and "gateway" not in shared["llm"] and "threads" not in shared["translate"]
    assert shared["llm"]["digest_focus"] == "A" and shared["feed_refresh_minutes"] == 20
    other = {**shared, "feed_refresh_minutes": 99, "llm": {**shared["llm"], "digest_focus": "B"}}
    from noesis import replica

    replica._apply_config("settings", json.dumps(other))  # noqa: SLF001
    now = settings.load()
    assert now["feed_refresh_minutes"] == 99 and now["llm"]["digest_focus"] == "B"      # 共有の項目は置き換わる
    assert now["link"]["allow_confidential"] is True and now["peer"]["shards"] == ["xx"] and now["translate"]["threads"] == 7 and now["storage"] == s["storage"]      # 機械ごとはそのまま
    assert "settings" in replication.CONFIGS


def test_replica_op_is_merged_with_primary_current_settings_and_channels(isolated_data):
    from noesis import channels

    channels.save({"channels": [ch("a", "A")]})
    base = json.dumps({**channels.load()})
    channels.save({"channels": [ch("a", "A"), ch("ch6", "正本", ["p"])]})      # 正本が同時に足した
    req = {"channels": [ch("a", "A"), ch("ch6", "写し", ["r"])], "_base": json.loads(base)}      # 写しも同じ id で足した
    got = json.loads(replication_ops.merge_request("news.channels.save", json.dumps(req)))
    assert [c["id"] for c in got["channels"]] == ["a", "ch6", "ch6-2"] and got["channels"][1]["name"] == "正本" and got["channels"][2]["name"] == "写し"
    assert replication_ops.merge_request("news.channels.save", json.dumps({"channels": []})) == json.dumps({"channels": []})      # _base が無ければそのまま
    settings.save({"feed_refresh_minutes": 10, "peer": {"shards": ["mm"]}})
    base_s = settings.load()
    settings.save({**base_s, "feed_refresh_minutes": 30})      # 正本が変えた
    req_s = {**base_s, "llm": {**base_s["llm"], "digest_focus": "写し"}, "peer": {**base_s["peer"], "shards": ["rr"]}, "_base": base_s}
    out = json.loads(replication_ops.merge_request("news.settings.save", json.dumps(req_s)))
    assert out["feed_refresh_minutes"] == 30 and out["llm"]["digest_focus"] == "写し" and out["peer"]["shards"] == ["mm"]      # 共有は 3 者の合わせ・機械ごとは正本の値


# ---- 突き合わせ（正本の側で、負けた側の分を足す） ----

def test_merge_apply_renumbers_channels_and_rebinds_articles_and_fetch_state(isolated_data):
    from noesis import channels, sources

    channels.save({"channels": [ch("ch6", "正本の物", ["a"])]})
    page = {"channels_doc": json.dumps({"channels": [ch("ch6", "負けた側の物", ["b"])], "archive_keep": 50000, "interval_minutes": 30}),
            "fetch_state": {"search:ch6:gnews-ja": {"fails": 3, "interval": 90}, "rss:https://x/": {"fails": 0}}, "configs": [], "items": {"articles": [
                {"url": "https://x.example.test/s", "row": {"kind": "news", "source": "s", "source_key": "search:ch6:gnews-ja", "title": "検索の記事", "url": "https://x.example.test/s", "summary": "", "published_at": "2026-12-01 00:00:00",
                                                           "fetched_at": "2026-12-01 00:00:00", "topics": "[]", "gist": "", "summary_ja": "", "canon_url": "", "guid": ""}, "body": None, "cold": None, "translation": None, "entities": []}]}}
    import copy

    st = replication_merge.apply(copy.deepcopy(page), split_at="2000-01-01T00:00:00Z")
    assert st["channel_remap"] == {"ch6": "ch6-2"}
    assert [c["id"] for c in channels.load()["channels"]] == ["ch6", "ch6-2"]
    with news_db.session() as db:
        assert db.query(NewsItem).one().source_key == "search:ch6-2:gnews-ja"      # 記事の付け替え（行は消さない）
    state = polling.all_states()
    assert state["search:ch6-2:gnews-ja"]["fails"] == 3 and "search:ch6:gnews-ja" not in state      # 連続失敗の記録も付け替わる
    st2 = replication_merge.apply(copy.deepcopy(page), split_at="2000-01-01T00:00:00Z")      # 2 回当てても増えない・振り直しは同じ
    assert st2["channel_remap"] == {"ch6": "ch6-2"} and [c["id"] for c in channels.load()["channels"]] == ["ch6", "ch6-2"] and st2["duplicate"]["news_items"] == 1


# ---- 二重翻訳をしない ----

def test_replica_does_not_translate_but_shows_what_arrived_and_asks_the_primary(isolated_data, monkeypatch):
    eng = Mock()
    translate.use_engine(eng)
    try:
        replication.save({"role": "replica", "cluster_id": "c", "epoch": 1})
        a, b = en_item(1), en_item(2)
        put_body(a, "A long enough paragraph about the new model running on small machines with care.")
        with news_db.session() as db:      # 正本の訳が同期で届いた記事
            db.add(NewsTr(item_id=b, kind="mt", engine="other@1", title_ja="届いた題", body_ja="届いた本文"))
            db.commit()
        with pytest.raises(translate_flow.AskPrimary):
            translate_flow.ondemand(a)
        assert translate_flow.ondemand(b)["row"]["body_ja"] == "届いた本文"
        out = translate_flow.work(settings.load()["translate"])
        assert out["reason"] == "replica" and eng.calls == []      # 訳すエンジンは一度も呼ばれない
        import asyncio

        assert asyncio.run(translate_flow.run_once())["reason"] == "replica"
        with news_db.session() as db:
            assert jobs.create_translate_hq(db) == 0 and db.query(Job).count() == 0
        assert jobs.claim(1, ["translate_hq"], 10, 300)["jobs"] == []
        assert "translate.request" in {o.kind for o in replication_ops.OPS} and replication_ops.match("POST", f"/translate/articles/{a}") is not None
    finally:
        translate.use_engine(None)


def test_new_primary_does_not_retranslate_items_that_already_have_a_translation(isolated_data, monkeypatch):
    """写しが昇格した直後（仕事の列は空・機械ごと）。同期で届いた訳（hq・別設定の mt）がある記事は、仕事も作らず、開いても訳し直さない。"""
    eng = Mock()
    translate.use_engine(eng)
    try:
        a, b, c = en_item(1), en_item(2), en_item(3)
        for i in (a, b, c):
            put_body(i, "A long enough paragraph about the new model running on small machines with care.")
        with news_db.session() as db:
            db.add(NewsTr(item_id=a, kind="hq", engine="hq:m", title_ja="高品質", body_ja="高品質の本文"))
            db.add(NewsTr(item_id=b, kind="mt", engine="quickmt-en-ja@zzz:int8:beam4", title_ja="題", body_ja="別の設定で訳した本文"))
            db.commit()
        monkeypatch.setattr(translate_flow, "importance", lambda db, rows: {r.id: (3.0, "チャンネル") for r in rows})
        with news_db.session() as db:
            assert translate_flow.hq_candidates(db, 10, "thq1") == [b, c]      # hq の訳がある a だけ除く（mt の b は高品質へ上げる候補のまま）
            assert jobs.create_translate_hq(db) == 2
        assert translate_flow.ondemand(a)["row"]["body_ja"] == "高品質の本文" and translate_flow.ondemand(b)["row"]["body_ja"] == "別の設定で訳した本文"
        assert eng.calls == []
        with news_db.session() as db:
            writer.flush("t")
            db.add(Job(kind="translate_hq", ref_id=a, input_v="other", dedup_key="old", status="queued", max_tries=3))
            db.commit()
        got = jobs.claim(1, ["translate_hq"], 10, 300)["jobs"]
        assert a not in [j["ref_id"] for j in got]      # 古い仕事が残っていても、訳のある記事は借りに出さない
    finally:
        translate.use_engine(None)
