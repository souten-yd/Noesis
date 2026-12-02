"""QNAP の DB の高速化（2026-12-02）の試験。

目的: 索引・SQL の書き換えで、答えが変わらず（前のやり方と同じ結果）、計画が全表走査に戻らないことを守る。
根拠: 実データの写し（記事 4.2 万件）で、一覧・ホーム 80〜840 ms・アーカイブ 540 ms・変更の取り出し 40 ms だった原因（NULL ばかりの列の索引・Python での数え上げ）を直した。
"""
from __future__ import annotations

import json
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, text

from noesis import changes, fetchlog, rcache, store
from noesis import db as news_db
from noesis.db import NewsFetchLog, NewsItem

NOW = datetime.now(timezone.utc).replace(microsecond=0)


def _fill(n: int = 60, start: int = 0) -> None:
    with news_db.session() as db:
        for i in range(start, start + n):
            at = NOW - timedelta(hours=i * 7 + 3, minutes=i % 60)
            names = ["AI", "GPU", 'Q"x'][: i % 4]
            db.add(NewsItem(kind="event" if i % 11 == 0 else "news", source=f"S{i % 4}", source_key=f"rss:s{i % 4}", title=f"t{i}", url=f"https://e.test/{i}",
                            published_at=at, fetched_at=at, topics=json.dumps(names, ensure_ascii=False) if i % 5 else "[]", user_id=(1 if i % 13 == 0 else None),
                            dup_of=(1 if i % 17 == 5 else None)))
        db.commit()
    rcache.reset()


def test_news_items_null_columns_get_partial_indexes_and_old_files_are_migrated():
    news_db.engine()
    with news_db.engine().begin() as conn:
        # 古いファイルの形（全行の索引）へ戻してから開き直すと、部分索引に作り替わる
        conn.exec_driver_sql("DROP INDEX ix_news_items_dup_of")
        conn.exec_driver_sql("CREATE INDEX ix_news_items_dup_of ON news_items (dup_of)")
    news_db.forget_engines()
    with news_db.engine().begin() as conn:
        for name in ("ix_news_items_dup_of", "ix_news_items_user_id"):
            sql = conn.exec_driver_sql("SELECT sql FROM sqlite_master WHERE name = ?", (name,)).scalar()
            assert sql and "WHERE" in sql.upper()
    news_db.forget_engines()      # 2 回目の起動では何もしない（冪等）
    with news_db.engine().begin() as conn:
        assert conn.exec_driver_sql("SELECT count(*) FROM sqlite_master WHERE name IN ('ix_news_items_dup_of', 'ix_news_items_user_id')").scalar() == 2


def test_recent_list_query_walks_the_published_at_index_not_the_whole_table():
    _fill()
    with news_db.session() as db:
        conds = [store.visible(1), NewsItem.kind != "event", NewsItem.published_at >= NOW - timedelta(days=30)]
        stmt = select(NewsItem.id).where(*conds).order_by(NewsItem.published_at.desc(), NewsItem.id.desc()).limit(10)
        sql = str(stmt.compile(compile_kwargs={"literal_binds": True}))
        plan = " ".join(r[3] for r in db.execute(text("EXPLAIN QUERY PLAN " + sql)))
        assert "ix_news_items_published_at" in plan and "TEMP B-TREE" not in plan


def test_dup_lookup_still_uses_the_partial_index():
    _fill()
    with news_db.session() as db:
        plan = " ".join(r[3] for r in db.execute(text("EXPLAIN QUERY PLAN SELECT dup_of, source FROM news_items WHERE dup_of IN (1, 2, 3) ORDER BY id")))
        assert "ix_news_items_dup_of" in plan


def _old_archive(db, user_id):
    counts: Counter[str] = Counter(store.local_day(p) for (p,) in db.execute(select(NewsItem.published_at).where(store.visible(user_id))))
    return {"days": [{"date": d, "count": counts[d]} for d in sorted(counts, reverse=True)], "total": sum(counts.values())}


def test_archive_days_matches_the_per_row_count():
    _fill()
    with news_db.session() as db:
        got = store.archive_days(db, 1)
        want = _old_archive(db, 1)
        assert got["days"] == want["days"] and got["total"] == want["total"]


def test_trends_match_the_per_row_count_and_are_remembered_until_the_db_changes():
    _fill()
    with news_db.session() as db:
        got = store.trends(db, 1, 14)
        start, _ = store.day_range(got["days"][0])
        per: dict[str, Counter] = defaultdict(Counter)
        src: Counter[str] = Counter()
        for pub, raw, source in db.execute(select(NewsItem.published_at, NewsItem.topics, NewsItem.source).where(store.visible(1), NewsItem.kind != "event", NewsItem.published_at >= start)):
            src[source] += 1
            for name in json.loads(raw or "[]"):
                per[name][store.local_day(pub)] += 1
        best = sorted(per, key=lambda t: (-sum(per[t].values()), t))[:8]
        assert [t["topic"] for t in got["topics"]] == best
        assert all(t["counts"] == [per[t["topic"]][d] for d in got["days"]] for t in got["topics"])
        assert dict((s["source"], s["count"]) for s in got["sources"]) == dict(src.most_common(10))
        assert store.trends(db, 1, 14) is got      # 同じ版では同じ値（作り直さない）
    _fill(1, 1000)      # DB が変わると作り直す
    with news_db.session() as db:
        assert store.trends(db, 1, 14) is not got


def test_changes_feed_orders_by_seq_and_filters_kinds():
    _fill()
    with news_db.session() as db:
        out = changes.feed(db, cursor=0, limit=500, kinds=["items"])
        seqs = [c["seq"] for c in out["changes"]]
        assert seqs == sorted(seqs) and {c["kind"] for c in out["changes"]} == {"items"}
        page = changes.feed(db, cursor=0, limit=5, kinds=["items", "entities"])
        assert len(page["changes"]) == 5 and page["has_more"]
        assert changes.feed(db, cursor=page["cursor"], limit=500, kinds=["items"])["changes"][0]["seq"] > page["cursor"]


def test_week_bars_counts_success_rate_per_day():
    with news_db.session() as db:
        today = datetime.now(timezone.utc).replace(hour=1, minute=0, second=0, microsecond=0)
        for i, ok in enumerate([True, True, False, True]):
            db.add(NewsFetchLog(source_key="rss:a", at=today - timedelta(minutes=i), ok=ok, status=200, count=1, new=0, ms=1, error="", skipped=""))
        db.add(NewsFetchLog(source_key="rss:a", at=today - timedelta(days=2), ok=False, status=500, count=0, new=0, ms=1, error="x", skipped=""))
        db.commit()
        bars = fetchlog.week_bars(db, today + timedelta(hours=5))["rss:a"]
        assert bars[-1] == 75 and bars[-3] == 0 and bars[-2] is None


def test_single_kind_list_uses_the_kind_published_at_index_and_old_kind_index_is_dropped():
    _fill()
    with news_db.session() as db:
        stmt = select(NewsItem.id).where(store.visible(1), NewsItem.kind.in_(["news"])).order_by(NewsItem.published_at.desc(), NewsItem.id.desc()).limit(10)
        sql = str(stmt.compile(compile_kwargs={"literal_binds": True}))
        plan = " ".join(r[3] for r in db.execute(text("EXPLAIN QUERY PLAN " + sql)))
        assert "ix_news_items_kind_pub" in plan and "TEMP B-TREE" not in plan
        assert db.execute(text("SELECT 1 FROM sqlite_master WHERE name = 'ix_news_items_kind'")).first() is None
