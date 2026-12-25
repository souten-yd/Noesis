"""分析（集計の表・ホットトピック・API）の試験。

目的: ①増えた分だけ足した集計が、既存の記事からの作り直しと一致する ②近い重複を独立した記事に数えない
③ホットトピックで常に多い語が上位に来ず、急に増えた語が上に来る・新しく出た語は別の枠 ④期間・絞り込み・読み取りのトークン
⑤集計の書き込みはまとめ書きのときだけ（待機中・読むだけで DB が変わらない）。
根拠: 2026-11-24 利用者「1 日 1000 件は全部見られないので分析して…グラフで見たい」。ARCHITECTURE 7・7.5・9 章
（「AI」「ゲーム」が並ぶだけにしない・待機中の書き込み 0）。外への通信・LLM は使わない。
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from noesis import analytics, sources, store, writer
from noesis import db as news_db
from noesis.db import AnaCount, AnaFetch, AnaTerm, AnaTopic, NewsItem

NOW = lambda: datetime.now(timezone.utc)  # noqa: E731


def mk(i: int, *, hours: float = 1, kind="news", src="a", title=None, image=None, topics=None) -> dict:
    it = sources.make_item(kind=kind, source=src, source_key=src, title=title or f"Quantization update number {i}", url=f"https://x.test/{src}/{i}", summary="s",
                           image=image, published=NOW() - timedelta(hours=hours))
    if topics:
        it["extra_topics"] = tuple(topics)
    return it


def dump() -> dict:
    out = {}
    with news_db.session() as db:
        for model in (AnaCount, AnaTerm, AnaTopic, AnaFetch):
            rows = db.execute(select(model)).scalars().all()
            out[model.__tablename__] = sorted(tuple(getattr(r, c.name) for c in model.__table__.columns if c.name != "label") for r in rows)
    return out


def test_incremental_equals_rebuild(client):
    fetch = [{"source_key": "a", "at": NOW(), "ok": True, "status": 200, "count": 3, "new": 3, "ms": 5, "error": "", "skipped": ""},
             {"source_key": "a", "at": NOW(), "ok": True, "status": 304, "count": 0, "new": 0, "ms": 5, "error": "", "skipped": ""}]
    store.stage_items([mk(i, hours=i * 20, image="https://i.test/1.png" if i % 2 else None, topics=["Qwen"]) for i in range(6)])      # 今日から 4 日前まで
    writer.flush("t")         # 集計の表がまだ無いので、ここで作り直しから始まる
    writer.get().stage_fetchlog(fetch[:1])
    store.stage_items([mk(i, hours=i % 5, src="b", title=f"日本語のニュース ロケット打ち上げ {i}") for i in range(10, 15)])
    writer.flush("t")
    writer.get().stage_fetchlog(fetch[1:])
    store.stage_items([mk(20, hours=2, src="a"), mk(21, hours=90, src="a")])
    writer.flush("t")
    inc = dump()
    assert inc["ana_count"] and inc["ana_fts_term"] and inc["ana_topic"] and inc["ana_fetch"]
    analytics.rebuild("test")
    assert dump() == inc


def test_image_gained_later_is_counted(client):
    store.stage_items([mk(1)])
    writer.flush("t")
    with news_db.session() as db:
        item = db.scalar(select(NewsItem))
        item_id = item.id
    writer.get().patch_item(item_id, set={"image_url": "https://i.test/z.png"})
    writer.flush("t")
    inc = dump()
    analytics.rebuild("test")
    assert dump() == inc
    with news_db.session() as db:
        assert analytics.sources_analysis(db)["sources"][0]["image_pct"] == 100.0


def test_near_duplicates_are_not_independent(client):
    # 記事は「今」公開にする（既定の 1 時間前だと、0 時〜1 時に流すと「昨日」に数えられて落ちた。2026-11-25 0:03）
    first = mk(1, hours=0, src="a", title="Same story about a new GPU driver release today")
    store.stage_items([first])
    writer.flush("t")
    with news_db.session() as db:
        rep = db.scalar(select(NewsItem.id))
    dup = mk(2, hours=0, src="b", title="Same story about a new GPU driver release today")
    dup["dup_of"] = rep
    store.stage_items([dup])
    writer.flush("t")
    with news_db.session() as db:
        ov = analytics.overview(db)
        assert ov["today"] == 2 and ov["today_indep"] == 1
        s = analytics.series(db, range_="24h", metric="indep")
        assert s["total"] == 1
        src = {r["key"]: r for r in analytics.sources_analysis(db)["sources"]}
        assert src["b"]["dup_pct"] == 100.0 and src["a"]["dup_pct"] == 0.0


def seed_topics(db, rows: list[tuple[str, float, str, list[str]]]) -> None:
    """(題, 何時間前, 取得先, 話題)。"""
    for n, (title, hours, src, topics) in enumerate(rows):
        db.add(NewsItem(kind="news", source=src, source_key=src, title=title, url=f"https://t.test/{n}", summary="", published_at=NOW() - timedelta(hours=hours),
                        topics=json.dumps(topics, ensure_ascii=False)))
    db.commit()


def test_hot_topics_generic_word_stays_low_and_surge_and_new_word(client):
    rows = []
    for d in range(2, 20):                      # 過去 18 日: AI は毎日 20 件、rocm は毎日 1 件
        rows += [(f"daily ai item {d} {k}", 24 * d + 3 + k * 0.1, f"s{k % 4}", ["AI"]) for k in range(20)]
        rows += [(f"rocm note {d}", 24 * d + 5, "s0", ["ROCm"])]
    rows += [(f"daily ai today {k}", 1 + k * 0.5, f"s{k % 4}", ["AI"]) for k in range(23)]          # 今日の AI は 23 件（少しだけ多い）
    rows += [(f"rocm big news {k}", 1 + k * 0.7, f"s{k % 3}", ["ROCm"]) for k in range(12)]        # rocm は 12 件に急増
    rows += [(f"Zorblax launch {k}", 1 + k * 0.7, f"s{k}", ["Zorblax"]) for k in range(4)]        # 初めて出た語（3 つの出どころ）
    with news_db.session() as db:
        seed_topics(db, rows)
    analytics.rebuild("test")
    with news_db.session() as db:
        hot = analytics.hot_topics(db)
    assert hot["enough_history"]
    labels = [r["label"] for r in hot["top"]]
    assert labels[0] == "ROCm"
    assert "AI" not in labels[:1] and (labels.index("AI") > labels.index("ROCm") if "AI" in labels else True)
    new = [r["label"] for r in hot["new"]]
    assert "Zorblax" in new and "Zorblax" not in labels and "AI" not in new and "ROCm" not in new
    assert hot["new"][0]["sources"] >= 2 and len(hot["new"][0]["spark"]) == 8


def test_filters_and_ranges(client):
    store.stage_items([mk(1, kind="news", hours=1, title="English headline words here"), mk(2, kind="release", hours=30, title="日本語の見出しです"),
                       mk(3, kind="news", hours=24 * 20, title="old English article text")])
    writer.flush("t")
    with news_db.session() as db:
        assert analytics.series(db, range_="24h")["total"] == 1
        assert analytics.series(db, range_="7d")["total"] == 2
        assert analytics.series(db, range_="30d")["total"] == 3
        assert analytics.series(db, range_="30d", lang="ja")["total"] == 1
        assert analytics.series(db, range_="30d", kind="release")["total"] == 1
        by_kind = analytics.series(db, range_="30d", by="kind")
        assert {s["key"] for s in by_kind["series"]} == {"news", "release"}
        assert analytics.compare(db)["total_this"] == 2


def test_api_reads_with_read_token_and_requires_login(client, anon_client):
    store.stage_items([mk(1)])
    writer.flush("t")
    token = client.post("/api/v1/auth/tokens", json={"name": "t"}).json()["token"]
    anon = anon_client.__class__(anon_client.app)
    for path in ("overview", "series?range=7d&by=source", "hot-topics", "sources", "compare", "filters"):
        r = anon.get(f"/api/v1/analytics/{path}", headers={"Authorization": f"Bearer {token}"})
        assert r.status_code == 200, (path, r.text)
        assert anon.get(f"/api/v1/analytics/{path}").status_code == 401
    assert anon.post("/api/v1/analytics/rebuild", headers={"Authorization": f"Bearer {token}"}).status_code == 403
    assert client.post("/api/v1/analytics/rebuild", headers={"X-Requested-With": "Noesis"}).status_code == 200


def test_reads_do_not_write_and_idle_does_not_change_db(client):
    import os
    import time

    store.stage_items([mk(i, hours=i) for i in range(5)])
    assert dump()["ana_count"] == []                      # 積んだだけ（まとめ書きの前）では、集計の表は空
    writer.flush("t")
    base = news_db.path()

    def state():
        wal = base.with_name(base.name + "-wal")
        return (base.stat().st_mtime_ns, base.stat().st_size, wal.stat().st_mtime_ns if wal.exists() else 0, wal.stat().st_size if wal.exists() else 0)
    client.get("/api/v1/analytics/overview")
    before = state()
    time.sleep(1.1)
    for path in ("overview", "series", "hot-topics", "sources", "compare", "filters"):
        assert client.get(f"/api/v1/analytics/{path}").status_code == 200
    assert state() == before and os.path.exists(base)


def test_cache_is_invalidated_only_when_data_changes(client):
    store.stage_items([mk(1)])
    writer.flush("t")
    with news_db.session() as db:
        a = analytics.series(db, range_="7d")
        assert analytics.series(db, range_="7d") is a      # 同じ答え（キャッシュ）
        store.stage_items([mk(2)])
        writer.flush("t")
        b = analytics.series(db, range_="7d")
        assert b is not a and b["total"] == a["total"] + 1


def test_terms_extraction():
    t = analytics.title_terms("Nvidia releases new Blackwell GPU drivers; ゲーム用のカラオケアプリ")
    assert "blackwell" in t and "gpu drivers" in t and "the" not in t and "カラオケアプリ" in t
    assert analytics.lang_of("日本語") == "ja" and analytics.lang_of("English only") == "en"


def test_a_word_covered_by_a_longer_phrase_is_not_listed_twice():
    """目的: 「jensen」「huang」「jensen huang」のように同じ出来事の語が上位を埋めない。
    根拠: 2026-11-24 の実データの撮影で、新しく出てきた語の上位 6 つのうち 4 つが同じ人の名前だった。
    長い語の記事の数が短い語の 8 割以上なら、短い語を外す（ほかの文脈でも多く出る語は残す）。"""
    from noesis.analytics import _drop_subsumed

    rows = [{"term": "jensen", "count": 9}, {"term": "huang", "count": 9}, {"term": "jensen huang", "count": 9},
            {"term": "nvidia", "count": 18}, {"term": "nvidia ceo", "count": 5}]
    assert [r["term"] for r in _drop_subsumed(rows)] == ["jensen huang", "nvidia", "nvidia ceo"]


def test_rebuild_writes_only_changed_rows_and_changes_nothing_when_same(client):
    """目的: 作り直し（取得先の設定の変更で起きる）が、表を空にして入れ直さず、いまの行との差だけを書く（同じなら 0 行）。
    根拠: 2026-12-02 QNAP の診断。作り直しのたびに数百 MB の WAL を書き、同期の記録（repl_log）にも全行が載っていた。"""
    store.stage_items([mk(i, hours=i * 12, image="https://i.test/1.png" if i % 2 else None, topics=["Qwen"]) for i in range(8)])
    writer.flush("t")
    analytics.rebuild("test")
    before = dump()
    with news_db.engine().begin() as c:
        seq0 = c.exec_driver_sql("SELECT seq FROM sqlite_sequence WHERE name = 'repl_log'").scalar()
    analytics.rebuild("test")
    with news_db.engine().begin() as c:
        seq1 = c.exec_driver_sql("SELECT seq FROM sqlite_sequence WHERE name = 'repl_log'").scalar()
    assert dump() == before
    assert seq1 == seq0      # 同じ中身の作り直しは、同期の記録に 1 行も足さない
    with news_db.engine().begin() as c:      # 1 行だけ壊して（余計な行・値の違い・欠け）、作り直しが直すこと
        c.exec_driver_sql("INSERT INTO ana_fetch (day, source_key, runs, ok, s304, new) VALUES ('2000-01-01', 'zz', 1, 1, 0, 0)")
        key = c.exec_driver_sql("SELECT grain, dim, t, kind, lang, key FROM ana_count LIMIT 1").one()
        c.exec_driver_sql("UPDATE ana_count SET n = n + 5 WHERE grain=? AND dim=? AND t=? AND kind=? AND lang=? AND key=?", tuple(key))
        for table in ("ana_topic", "ana_fts_term"):
            c.exec_driver_sql(f"DELETE FROM {table} WHERE term = (SELECT term FROM {table} LIMIT 1)")
    analytics.rebuild("test")
    assert dump() == before


def _days() -> dict:
    """語 × チャンネル × 日 の独立した記事の数（画面が読むのと同じ口）。"""
    out: dict = {}
    with news_db.session() as db:
        terms = [t for (t,) in db.connection().exec_driver_sql("SELECT term FROM ana_topic UNION SELECT term FROM ana_fts_term")]
        for term, ch, day, n in analytics._term_days(db, terms, "2000-01-01", "2999-12-31", [], ""):  # noqa: SLF001
            out[(term, ch, day)] = out.get((term, ch, day), 0) + n
    return out


def test_a_past_day_moves_to_the_daily_table_without_changing_the_numbers(client):
    """目的: 日が変わって、時間ごとの表から日ごとの表へまとめて移しても、日ごとの数が変わらない（移す前・移した後・移した日への書き足し）。
    根拠: 2026-12-25。語の集計を 3 つの表に毎回書いていたのを 1 つにし、日ごとの数は読むときに足す形にした。"""
    store.stage_items([mk(i, hours=i * 9) for i in range(8)])
    writer.flush("t")
    before = _days()
    later = NOW() + timedelta(days=2)
    with news_db.session() as db:
        analytics._prune(db, later, analytics.Resolver().tz, force=True)  # noqa: SLF001
        db.commit()
    assert dump()["ana_fts_term"] == [] and _days() == before      # 全部が日ごとの表へ移った
    store.stage_items([mk(99, hours=1)])      # 移した日の記事があとから来る（時間ごとの表に入り、読むときに足される）
    writer.flush("t")
    after = _days()
    assert sum(after.values()) > sum(before.values()) and all(after[k] >= v for k, v in before.items())


def test_the_previous_layout_is_moved_without_reading_every_article(client, monkeypatch):
    """目的: 前の版の表（日ごと・時間ごと・出どころの組）から移すとき、日ごとの古い数はそのまま使い、昨日と今日だけを記事から作る。前の版の指紋が残っていれば全部は作り直さない。
    根拠: 2026-12-25。QNAP で更新のたびに記事の表を全部読ませない。"""
    store.stage_items([mk(i, hours=i * 20, topics=["Qwen"]) for i in range(6)])
    writer.flush("t")
    want = dump()
    days = _days()
    with news_db.engine().begin() as c:      # 前の版の形: 日ごとは今日の分まで・時間ごとは ana_topic の h・設定の指紋は前の版
        c.exec_driver_sql("INSERT INTO ana_topic SELECT 'd', substr(t, 1, 10), term, kind, lang, channel, SUM(n), SUM(indep), MAX(label) FROM ana_fts_term GROUP BY 2, 3, 4, 5, 6")
        c.exec_driver_sql("INSERT INTO ana_topic SELECT 'h', t, term, kind, lang, channel, SUM(n), SUM(indep), MAX(label) FROM ana_fts_term GROUP BY 2, 3, 4, 5, 6")
        c.exec_driver_sql("DELETE FROM ana_fts_term")
        c.exec_driver_sql("DELETE FROM repl_meta WHERE k = 'terms_sig'")
        c.exec_driver_sql("UPDATE ana_meta SET value = ? WHERE key = 'sig'", (analytics.Resolver().sig(2),))
    monkeypatch.setattr(analytics, "rebuild_in", lambda *a, **k: (_ for _ in ()).throw(AssertionError("全部を作り直した")))
    analytics.bump()
    analytics.ensure()
    assert dump() == want and _days() == days
    with news_db.session() as db:
        assert analytics._stale(db, analytics.Resolver()) == ""  # noqa: SLF001


def test_drop_subsumed_matches_pairwise_comparison():
    """目的: 長い語にほぼ説明される短い語を外す規則（_drop_subsumed）が、行どうしを総当たりで比べた答えと同じ。
    根拠: 2026-12-25 の計測で、総当たりが hot-topics の初回 5 秒超（候補が多い日は 60 秒超）の大半だったので、語の並びの表で引く形に変えた。"""
    import random

    def pairwise(rows, ratio):
        keep = []
        for r in rows:
            a = r["term"].split()
            if not any(len(b := o["term"].split()) > len(a) and any(b[i:i + len(a)] == a for i in range(len(b) - len(a) + 1)) and o["count"] >= ratio * r["count"] for o in rows):
                keep.append(r)
        return keep

    rng = random.Random(1)
    words = ["a", "b", "c", "d"]
    for _ in range(300):
        terms = {" ".join(rng.choices(words, k=rng.randint(1, 4))) for _ in range(rng.randint(1, 25))}
        rows = [{"term": t, "count": rng.randint(0, 6)} for t in sorted(terms)]
        assert analytics._drop_subsumed(rows, 0.8) == pairwise(rows, 0.8)  # noqa: SLF001
