"""目的: 保存を軽くした直し（全文索引の入れ直しは確定の直前に 1 回・同期の記録の片付け・集計の期限切れ・出来事の相手探し・索引の片付け）が、結果を変えず、要る物を消さないこと。
根拠: 利用者 2026-12-25「無駄な処理をなくして極力軽量高効率」。同じ記事の索引を最大 4 回入れ直し、同期の記録が DB で最大の表になり、出来事のまとめが
新着のたびに中央 17 万件の記事を読み直していた。軽くするときに、突き合わせ（replication_merge）に要る記録まで消さないことも確かめる。
"""
from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone
from itertools import combinations

from sqlalchemy import event, text

from noesis import analytics, auth, events, replication, searchindex, sources, store, writer
from noesis import db as news_db
from noesis.db import ArticleEntity, Entity, NewsItem

NOW = datetime.now(timezone.utc)


def _item(n: int, title: str = "", *, hours: float = 1, key: str = "") -> dict:
    src = key or f"src{n % 5}"
    return sources.make_item(kind="news", source=src, source_key=src, title=title or f"記事{n}", url=f"https://l.example.test/{n}", summary=f"要約{n}", image=None, published=NOW - timedelta(hours=hours))


def _save(rows: list[dict]) -> list[int]:
    store.stage_items(rows)
    writer.flush("t")
    with news_db.session() as db:
        urls = {u: i for i, u in db.query(NewsItem.id, NewsItem.url)}
    return [urls[r["url"]] for r in rows]


def _peer_token(name: str) -> str:
    uid = auth._db().execute("SELECT id FROM users LIMIT 1").fetchone()[0]  # noqa: SLF001
    auth.create_token(uid, name, scope="peer")
    return str(auth._db().execute("SELECT MAX(id) FROM api_tokens").fetchone()[0])  # noqa: SLF001


# ---- 全文索引 ----

def test_search_index_is_rewritten_once_per_commit_and_matches_the_final_row(isolated_data):
    """目的: 1 回の保存で題を何度変えても、索引の入れ直しは確定の直前の 1 回だけで、最後の中身と一致する。戻した（rollback）変更は載らない。"""
    [aid] = _save([_item(1, "アルファの発表")])
    puts: list[str] = []
    with news_db.session() as db:
        raw = db.connection().connection.dbapi_connection
        raw.set_trace_callback(lambda s: puts.append(s) if f"INSERT INTO {searchindex.TRI}(" in s else None)
        for title in ("ベータの発表", "ガンマの発表", "デルタの発表"):
            db.execute(text("UPDATE news_items SET title = :t WHERE id = :i"), {"t": title, "i": aid})
        db.commit()
        raw.set_trace_callback(None)
        assert len(puts) == 1 and db.execute(text(f"SELECT COUNT(*) FROM {searchindex.DIRTY}")).scalar() == 0

        def hit(word: str) -> list[int]:
            return [r[0] for r in db.execute(text(f"SELECT rowid FROM {searchindex.TRI} WHERE {searchindex.TRI} MATCH :q"), {"q": f'"{word}"'})]
        assert hit("デルタ") == [aid] and hit("アルファ") == [] and hit("ベータの") == []
        db.execute(text("UPDATE news_items SET title = 'イプシロン' WHERE id = :i"), {"i": aid})
        db.rollback()
        assert hit("イプシロン") == [] and hit("デルタ") == [aid]


# ---- 同期の記録 ----

def _aged(seq_until: int) -> None:
    with news_db.engine().begin() as c:
        c.exec_driver_sql("UPDATE repl_log SET at = ? WHERE seq <= ?", ((NOW - timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%SZ"), seq_until))


def _log(where: str = "1") -> set[str]:
    with news_db.engine().connect() as c:
        return {r[0] for r in c.exec_driver_sql(f"SELECT DISTINCT tbl FROM repl_log WHERE {where}")}


def _trim() -> int:
    with news_db.session() as db:
        n = replication.trim(db)
        db.commit()
    return n


def test_trim_waits_for_every_live_follower_and_keeps_what_a_later_merge_reads(client, monkeypatch):
    """目的: 記録は、生きている写し全部が受け取るまで消さない。消すときも、分かれた 2 台の突き合わせが読む表（記事など）の記録は残す。
    根拠: 受け取り済みを全部消すと、負けた側だけが持つ記事が突き合わせで黙って落ちる。"""
    monkeypatch.setattr(replication, "_acks", {})
    _save([_item(n) for n in range(4)])
    replication.ensure_primary()
    latest = replication.status()["latest"]
    _aged(latest)
    assert "ana_topic" in _log() or "ana_count" in _log()
    derived = {t for t in _log() if t.startswith("ana_")}
    assert _trim() == 0 and derived <= _log()      # 写しがまだ来ていない
    a, b = _peer_token("a"), _peer_token("b")
    replication.note_ack(a, latest)
    assert _trim() == 0 and derived <= _log()      # b がまだ受け取っていない
    replication.note_ack(b, 1)
    _trim()
    assert derived <= _log()      # b は 1 までしか受け取っていない
    replication.note_ack(b, latest)
    assert _trim() > 0
    left = _log()
    assert not derived & left and "news_items" in left      # 使い終えた集計の記録は消え、突き合わせに要る記事の記録は残る
    assert replication.changes(latest, 10, frozenset({"public"}))["reset"] is False      # 追いついている写しは、そのまま続きから


def test_a_revoked_follower_does_not_hold_the_log(client, monkeypatch):
    """目的: 取り消した鍵の写しを待って、記録が溜まり続けない。"""
    monkeypatch.setattr(replication, "_acks", {})
    _save([_item(n) for n in range(2)])
    replication.ensure_primary()
    latest = replication.status()["latest"]
    _aged(latest)
    a, gone = _peer_token("a"), _peer_token("gone")
    replication.note_ack(a, latest)
    replication.note_ack(gone, 1)
    auth._db().execute("UPDATE api_tokens SET revoked_at = '2026-01-01T00:00:00Z' WHERE id = ?", (int(gone),))  # noqa: SLF001
    assert _trim() > 0


def test_expired_counts_leave_no_tombstone_and_a_follower_expires_its_own(isolated_data, monkeypatch):
    """目的: 期限で消える集計の行は、正本では墓標を残さずに消え、写しは同じ決まりで自分で消す（溜まり続けない）。"""
    _save([_item(n, "NVIDIA が Rubin の GPU を発表") for n in range(3)])
    old = "2020-01-01T00"
    with news_db.engine().begin() as c:
        cols = [r[1] for r in c.exec_driver_sql("PRAGMA table_info(ana_topic)")]
        row = dict(zip(cols, c.exec_driver_sql("SELECT * FROM ana_topic LIMIT 1").fetchone()))
        row.update(grain="h", t=old)
        put = f"INSERT INTO ana_topic ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})"
        c.exec_driver_sql(put, tuple(row.values()))

    def rows() -> int:
        with news_db.engine().connect() as c:
            return c.exec_driver_sql("SELECT COUNT(*) FROM ana_topic WHERE t = ?", (old,)).scalar()
    with news_db.session() as db:
        analytics._prune(db, NOW, analytics.Resolver().tz, force=True)  # noqa: SLF001
        db.commit()
    assert rows() == 0 and not _log(f"tbl = 'ana_topic' AND pk LIKE '%{old}%'")
    with news_db.engine().begin() as c:
        c.exec_driver_sql(put, tuple(row.values()))
    monkeypatch.setitem(analytics._last_prune, "at", -1e9)  # noqa: SLF001
    analytics.expire_replica()
    assert rows() == 0


# ---- 出来事の相手探し ----

WORDS = "nvidia rubin gpu 発表 価格 openai gpt-6 qwen4 日銀 金利 利上げ 半導体 工場 熊本 tsmc ロボット 人型 tesla 量産 決算".split()


def test_candidate_keys_find_exactly_what_comparing_every_pair_finds(isolated_data):
    """目的: 鍵で相手を絞っても、つなぎは全部の組を link() で見比べたときと同じ（題・言語またぎ・SimHash・重複の印・物・48 時間の外）。"""
    rnd = random.Random(5)
    rows = [_item(n, " ".join(rnd.sample(WORDS, rnd.randint(3, 6))), hours=rnd.uniform(0, 24 * 9), key=f"k{n % 7}") for n in range(160)]
    ids = _save(rows)
    with news_db.session() as db:
        ents = [Entity(key=f"e{n}", name=f"E{n}", type="model" if n % 2 else "company", sensitivity="public", article_count=1, first_seen=NOW, last_seen=NOW) for n in range(12)]
        db.add_all(ents)
        db.flush()
        db.add_all([ArticleEntity(article_id=i, entity_id=e.id) for i in ids[::2] for e in rnd.sample(ents, 3)])
        db.execute(text("UPDATE news_items SET dup_of = :d WHERE id = :i"), {"d": ids[3], "i": ids[9]})
        db.execute(text("UPDATE news_items SET dup_of = :d WHERE id = :i"), {"d": ids[3], "i": ids[11]})
        db.commit()
        pool = events.load_articles(db, ids)
        want = {(a, b, why) for a, b in combinations(sorted(pool), 2) if (why := events.link(pool[a], pool[b]))}
        events.fill_keys(db)
        assert {why for _, _, why in want} >= {"title", "entity"} and set(events.find_links(db, set(ids))) == want
        some = set(ids[:20])
        assert set(events.find_links(db, some)) == {k for k in want if k[0] in some or k[1] in some}


def test_changed_title_is_rekeyed_and_the_key_table_is_not_replicated(isolated_data):
    """目的: 題が変わった記事は鍵を作り直す（古い題で相手を探さない）。鍵の表は同期しない（写しへ配る量を増やさない）。"""
    a, b = _save([_item(1, "nvidia rubin gpu 発表", key="x"), _item(2, "日銀 金利 利上げ 決定", key="y")])
    with news_db.session() as db:
        events.fill_keys(db)
        assert events.find_links(db, {b}) == []
        db.execute(text("UPDATE news_items SET title = 'nvidia rubin gpu 発表 価格' WHERE id = :i"), {"i": b})
        assert events.fill_keys(db) == 1 and [k[:2] for k in events.find_links(db, {b})] == [(a, b)]
        assert events.fill_keys(db) == 0
        db.commit()
    assert events.KEYS not in _log()


def test_an_old_article_in_the_batch_does_not_make_us_read_the_days_between(isolated_data):
    """目的: 公開日の古い記事が 1 件混ざっても、その間の記事の題を読み直さない。根拠: 新着の 1 割は公開から 3 日より古く、1 件でその日からの全部を読んでいた。"""
    _save([_item(n, f"とても離れた話題その{n}", hours=24 * 8 + n) for n in range(100, 160)])
    new = _save([_item(1, "nvidia rubin gpu 発表", hours=1), _item(2, "日銀 金利 利上げ", hours=24 * 20)])
    read: list[int] = []

    def seen(conn, cur, stmt, params, ctx, many):  # noqa: ANN001
        if "news_items.title" in stmt:
            read.append(len(params))
    event.listen(news_db.engine(), "before_cursor_execute", seen)
    try:
        with news_db.session() as db:
            events.update(db, new)
    finally:
        event.remove(news_db.engine(), "before_cursor_execute", seen)
    assert sum(read) < 20


def test_old_keys_are_dropped_and_old_articles_do_not_make_events(isolated_data):
    """目的: もう見比べない日数の鍵は残さない。30 日より古い記事はイベントにしない（作り直しと同じ）。"""
    ids = _save([_item(1, "nvidia rubin gpu 発表", hours=24 * 60, key="x"), _item(2, "nvidia rubin gpu 発表", hours=24 * 60 + 1, key="y"), _item(3, "別の話", hours=1)])
    with news_db.session() as db:
        assert events.update(db, ids)["made"] == 0 and events.trim_keys(db) == 0      # 保存のときの片付けで、もう消えている
        assert [r[0] for r in db.execute(text(f"SELECT article_id FROM {events.KEYS}"))] == [ids[2]]


# ---- 索引の片付け ----

def test_opening_an_older_file_drops_the_harmful_indexes_and_adds_the_new_ones(isolated_data):
    """目的: 前の版のファイルを開いたとき、選ばれると遅い索引・二重の索引が消え、代わりの索引が付く。新しく作ったファイルにも残らない。"""
    def names() -> set[str]:
        with news_db.engine().connect() as c:
            return {r[0] for r in c.exec_driver_sql("SELECT name FROM sqlite_master WHERE type = 'index'")}
    assert not set(news_db._DROP_INDEXES) & names()  # noqa: SLF001
    with news_db.engine().begin() as c:
        c.exec_driver_sql("CREATE INDEX ix_documents_sensitivity ON documents (sensitivity)")
        c.exec_driver_sql("CREATE INDEX ix_documents_kind ON documents (kind)")
        c.exec_driver_sql("DROP INDEX ix_documents_kind_tier")
    news_db.forget_engines()
    assert not set(news_db._DROP_INDEXES) & names() and {"ix_documents_kind_tier", "ix_news_items_image_todo", "ix_news_items_image_url"} <= names()  # noqa: SLF001


# ---- 遅くなったら知らせる ----

def test_slow_saves_are_reported_but_one_slow_save_is_not(client):
    """目的: 保存がふだんから遅いとき（中央値 20 秒以上）は要対応に出し、1 回だけ遅いとき・回数が足りないときは出さない。
    根拠: 2026-12-20 の QNAP は保存 1 回が平均 66 秒だったのに、画面のどこにも出ていなかった。"""
    from noesis import diagnostics

    coord = writer.get()

    def told(ms: list[int]) -> bool:
        coord.flush_history.clear()
        coord.flush_history.extend({"ok": True, "items": 5, "reason": "interval", "ms": m} for m in ms)
        with news_db.session() as db:
            full, brief = diagnostics.build(db)["problems"], diagnostics.problems(diagnostics.notice_section(db))
        hit = [any(p["area"] == "storage" and "秒かかって" in p["text"] for p in rows) for rows in (full, brief)]
        assert hit[0] == hit[1]
        return hit[0]
    assert told([30_000] * 6) and not told([90_000, 1000, 1200, 900, 1500, 1100]) and not told([90_000] * 3)
    assert not told([60_000] * 12 + [800] * 10)      # 直ったら消える


# ---- 診断の数え方 ----

def test_counts_by_subtraction_match_counting_directly(isolated_data):
    """目的: 診断の「取り出し待ち」と「分野×段」は引き算で数える（17 万件の表を 30 秒ごとに読まない）。直に数えた値と同じで、催し（event）は入らない。
    根拠: 12/25 の実測で、条件 kind != 'event' を付けた数え方は索引だけで済まず、診断の SQL の半分以上を占めた。"""
    from noesis import analysis, retention

    ids = _save([_item(n) for n in range(12)])
    with news_db.session() as db:
        for i, aid in enumerate(ids):
            db.execute(text("UPDATE news_items SET kind = :k, extract_v = :v, store_focus = :f, store_level = :l WHERE id = :i"),
                       {"k": "event" if i % 4 == 0 else "news", "v": i % 3, "f": i % 3, "l": i % 2, "i": aid})
        db.commit()
        direct = db.execute(text("SELECT COUNT(*) FROM news_items WHERE extract_v = 0 AND kind <> 'event'")).scalar()
        groups = db.execute(text("SELECT store_focus, store_level, COUNT(*) FROM news_items WHERE kind <> 'event' GROUP BY 1, 2")).all()
        got = retention.status(db)["counts"]
    assert analysis.waiting() == direct > 0
    assert sorted(n for by in got.values() for n in by.values()) == sorted(n for _f, _l, n in groups) and sum(n for *_g, n in groups) == 9
