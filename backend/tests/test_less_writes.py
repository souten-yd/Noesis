"""保存で書く行を、変わった分だけにする試験（取り直した記事・語の集計の記録・写しの集計）。

目的: ①中身が同じ取り直しは記事の行を書かず、「最後に見た時刻」を使う所（重複の判定・取得先の優先度・下ごしらえの待ち）の答えは毎回書いていたときと同じ
②中身が変わった・1 日たった取り直しは書く ③語の集計は同期の記録に載らず、写しは届いた記事から同じ集計を作る ④版の違う 2 台でも、同期が全部の取り直しを繰り返さない。
根拠: 2026-12-25 の本番の計測。1 回の保存 26MB のうち 43% が同期の記録で、取り直した記事 640 件の 87% は fetched_at だけの書き直しだった。
外への通信・LLM は使わない。
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from noesis import dedup, priority, replica, replication, sources, store, writer
from noesis import db as news_db

UTC = timezone.utc


def _item(i: int, *, title: str = "", src: str = "a", hours: float = 1) -> dict:
    return sources.make_item(kind="news", source=src, source_key=src, title=title or f"Quantization update number {i}", url=f"https://x.test/{src}/{i}",
                             summary=f"Article {i} describes how the new quantization method keeps accuracy on long inputs while using less memory than before.", image=None,
                             published=datetime.now(UTC) - timedelta(hours=hours))


def _save(items: list[dict]) -> None:
    store.stage_items(items)
    assert writer.flush("t")["ok"]


def _age(hours: float) -> None:
    """保存した記事を、hours 前に取ったことにする。"""
    with news_db.engine().begin() as c:
        c.exec_driver_sql("UPDATE news_items SET fetched_at = ?", ((datetime.now(UTC) - timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M:%S.%f"),))


def _state() -> tuple:
    with news_db.engine().connect() as c:
        return (c.exec_driver_sql("SELECT id, fetched_at, title FROM news_items ORDER BY id").fetchall(), c.exec_driver_sql("SELECT MAX(seq) FROM repl_log WHERE tbl = 'news_items'").scalar())


def test_refetching_the_same_content_writes_nothing(client):
    items = [_item(i) for i in range(5)]
    _save(items)
    _age(3)
    before = _state()
    res = store.stage_items(items)
    assert res["updated"] == 5 and res["new"] == 0      # 画面に出す数は今までと同じ
    writer.flush("t")
    assert _state() == before


@pytest.mark.parametrize("change, hours", [({"title": "別の題になった Quantization の記事"}, 3), ({}, 25)])
def test_changed_or_day_old_content_is_written(client, change, hours):
    items = [_item(1)]
    _save(items)
    _age(hours)
    before = _state()
    _save([{**items[0], **change}])
    assert _state() != before


def test_last_seen_keeps_the_answers_of_dedup_and_priority(client):
    """窓（48 時間・7 日）の外で保存した記事が、きのう書いてきょうもまだ載っているとき、窓の中として扱う（毎回 DB に書いていたときと同じ）。"""
    items = [_item(i) for i in range(3)]
    _save(items)
    _age(47.5)
    now = datetime.now(UTC)
    later = now + timedelta(hours=1)      # 1 時間後には、DB の時刻だけ見ると窓の外
    with news_db.session() as db:
        assert not dedup.load_known(db, [], [], [], now=later).urls
    for i in _state()[0]:
        store._note_seen(i[0], now)  # noqa: SLF001
    with news_db.session() as db:
        assert dedup.load_known(db, [], [], [], now=later).urls == {i["url"] for i in items}
        stats, _, total = priority.measure(db, later)
        assert total == 3 and stats["a"]["n3"] == 3
    store.forget_seen()
    _age(24 * 6.99)
    with news_db.session() as db:
        assert priority.measure(db, later)[2] == 0      # 見ていなければ窓の外のまま
        store._note_seen(_state()[0][0][0], now)  # noqa: SLF001
        assert priority.measure(db, later)[2] == 1


def _terms() -> list:
    with news_db.engine().connect() as c:
        return [c.exec_driver_sql(f"SELECT * FROM {t} ORDER BY 1, 2, 3, 4, 5, 6").fetchall() for t in ("ana_fts_term", "ana_topic")]


def test_term_counts_are_not_logged_and_a_follower_builds_the_same(client):
    """写しは、正本から届いた新しい記事の行だけから、同じ語の集計を作る。届いた記事の中身の更新（題の直しなど）は、正本と同じく数え直さない。"""
    _save([_item(i, hours=h) for i, h in enumerate((1, 2, 90))])
    with news_db.engine().connect() as c:
        assert not c.exec_driver_sql("SELECT 1 FROM repl_log WHERE tbl IN ('ana_topic', 'ana_fts_term')").first()
    first = _terms()
    assert first[0] and first[1]
    _save([_item(i, hours=h, src="b") for i, h in ((10, 1), (11, 100))])
    want = _terms()
    con = replication.ro()
    names = [r[1] for r in con.execute("PRAGMA table_info(news_items)")]
    rows = [dict(r) for r in con.execute("SELECT * FROM news_items ORDER BY id")]
    con.close()
    added = [r for r in rows if r["source_key"] == "b"]
    assert len(added) == 2 and names[0] == "id"
    with news_db.engine().begin() as c:      # 写しの側: 2 件目の保存が届く前の状態に戻す
        c.exec_driver_sql("DELETE FROM news_items WHERE source_key = 'b'")
        for t, old in zip(("ana_fts_term", "ana_topic"), first):
            c.exec_driver_sql(f"DELETE FROM {t}")
            c.exec_driver_sql(f"INSERT INTO {t} VALUES ({', '.join('?' * len(old[0]))})", [tuple(r) for r in old])
    page = [{"seq": 100 + i, "tbl": "news_items", "pk": [r["id"]], "op": "upsert", "row": {k: replication.enc(v) for k, v in r.items()}} for i, r in enumerate([*added, rows[0]])]
    assert replica.apply_rows(json.loads(json.dumps(page)), 200)["applied"] == 3
    assert _terms() == want
    replica.apply_rows(json.loads(json.dumps(page)), 201)      # 同じページをもう一度受けても 2 重に数えない
    assert _terms() == want


def test_old_log_of_tables_no_longer_shared_goes_away_without_a_reset(client, monkeypatch):
    """前の版が残した語の集計の記録は、少しずつ消える。floor は動かないので、写しは全部の取り直しにならない。"""
    replication.ensure_primary()
    _save([_item(1)])
    with news_db.engine().begin() as c:
        for i in range(5):
            c.exec_driver_sql("INSERT INTO repl_log (tbl, pk, op, at) VALUES ('ana_topic', ?, 'upsert', '2026-12-25T00:00:00Z')", (json.dumps(["h", i]),))
    page = replication.changes(1, 500, frozenset({"public"}))
    assert not page["reset"] and not [r for r in page["rows"] if r["tbl"] == "ana_topic"]      # 記録が残っていても配らない
    monkeypatch.setattr(replication, "STALE_LOG_ROWS", 3)
    left = []
    for _ in range(2):
        with news_db.session() as db:
            replication.trim(db)
            db.commit()
            left.append(db.connection().exec_driver_sql("SELECT COUNT(*) FROM repl_log WHERE tbl = 'ana_topic'").scalar())
    assert left == [2, 0]
    again = replication.changes(1, 500, frozenset({"public"}))
    assert not again["reset"] and [r["pk"] for r in again["rows"]] == [r["pk"] for r in page["rows"]]


def test_snapshot_counts_match_between_versions(client):
    """版の違う 2 台の全部の取り直し: 前の版の写しは ana_topic も数えて突き合わせるので申告に入れ、新しい版の写しは申告に入っていても比べない（比べると、取り直しが永久に失敗する）。"""
    _save([_item(i, hours=90) for i in range(3)])
    snap = replication.build_snapshot(frozenset({"public"}))
    try:
        assert snap["counts"]["ana_topic"] > 0 and "ana_fts_term" not in snap["counts"]
        replica._verify(snap["path"], snap["seq"], {**snap["counts"], "ana_topic_src": 7, "ana_topic": 1})  # noqa: SLF001 - 前の版の正本の申告
        with pytest.raises(replication.ReplicationError):
            replica._verify(snap["path"], snap["seq"], {**snap["counts"], "news_items": 1})  # noqa: SLF001
    finally:
        snap["path"].unlink()
