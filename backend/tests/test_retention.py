"""保持の決まり（段下げ）の試験。

目的: ①一般の記事は 90 日・1 年・3 年で段 1・2・3 へ縮み、題・URL・日付と要素は残り、索引は題で引ける ②重点分野（情報源の分類・チャンネル）は遅い
③star・出来事・要素を取り出した記事は守られる（要素の記事は段 3 にならない） ④容量が上限に近いと一般の境目が前倒しになる（消さない）
⑤件数の安全弁（archive_keep）は決まりが入っているあいだ大きな値でしか働かず、切れば旧の動き ⑥冪等・対象が無ければ書かない ⑦取得の記録は 30 日 ⑧複製の合流が手放した本文を戻さない。
根拠: 2026-12-04 利用者「データとしてはいっぱい持っておきたいが、鮮度が落ちたニュースなどは整理することは許容したい」「保存の上限を上げるのは許可する」。
10 日で 5 万件に達して古い記事が消え始めた不具合。外への通信は無い。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from noesis import db as news_db
from noesis import retention, settings, store, writer, ztext
from noesis.db import NewsAction, NewsBody, NewsCold, NewsFetchLog, NewsItem, NewsTr

NOW = datetime.now(timezone.utc).replace(tzinfo=None)


def add(n: int, age: int, *, source_key="rss:s", focus=0, extract_v=0, body=True) -> int:
    with news_db.session() as db:
        row = NewsItem(kind="news", source="S", source_key=source_key, title=f"題{n}", url=f"https://r.test/{n}", summary=f"抜粋{n}", summary_ja=f"概要{n}", gist="一言",
                       published_at=NOW - timedelta(days=age), fetched_at=NOW, topics='["x"]', store_focus=focus, extract_v=extract_v, img_prompt="p",
                       image_url="https://i.test/a.png", body_state=1 if body else 0)
        db.add(row)
        db.flush()
        if body:
            db.add(NewsBody(item_id=row.id, state=1, body=ztext.pack("本文" * 50), raw_len=300))
        db.add(NewsTr(item_id=row.id, kind="mt", title_ja=f"訳題{n}", summary_ja="訳概要", body_ja="訳本文"))
        db.commit()
        return row.id


def get(i: int) -> NewsItem:
    with news_db.session() as db:
        return db.get(NewsItem, i)


def run_all() -> None:
    while retention.step()["done"]:
        pass


def test_general_tiers_by_age(client):
    """目的: 一般の記事が古さで段 1・2・3 へ縮み、残すものが残る。"""
    ids = {a: add(a, a, focus=1) for a in (10, 100, 400, 1200)}
    run_all()
    assert [get(ids[a]).store_level for a in (10, 100, 400, 1200)] == [0, 1, 2, 3]
    with news_db.session() as db:
        assert db.get(NewsTr, ids[100]).body_ja == "" and db.get(NewsTr, ids[100]).summary_ja == "訳概要" and db.get(NewsBody, ids[100]) is not None and get(ids[100]).img_prompt == ""
        assert db.get(NewsBody, ids[400]) is None and get(ids[400]).body_state == 3 and get(ids[400]).summary == "抜粋400"
        r = get(ids[1200])
        assert (r.title, r.url, r.summary, r.summary_ja, r.gist, r.topics, r.image_url) == ("題1200", "https://r.test/1200", "", "", "", "[]", None)
        assert db.get(NewsTr, ids[1200]).title_ja == "訳題1200" and db.get(NewsTr, ids[1200]).summary_ja == ""
        assert db.get(NewsBody, ids[10]) is not None and get(ids[10]).summary == "抜粋10"
    assert retention.step()["done"] == 0      # 冪等・対象が無ければ書かない


def test_search_still_finds_by_title_after_tier_3(admin_client):
    """目的: 段 3 でも題で探せる（索引から外れるのは要約・本文の訳だけ）。"""
    i = add(7, 1200, focus=1)
    run_all()
    got = [x["id"] for x in admin_client.get("/api/v1/news/items", params={"view": "latest", "q": "題7"}).json()["items"]]
    assert i in got
    got = [x["id"] for x in admin_client.get("/api/v1/news/items", params={"view": "latest", "q": "訳本文"}).json()["items"]]
    assert i not in got


def test_focus_by_category_and_channel(client, monkeypatch):
    """目的: 情報源の分類・チャンネルの語で重点と判定され、段下げが遅い（400 日は段 1・1200 日は段 2）。判定は古くなる前に 1 回だけ付く。"""
    from noesis import sources as sources_mod, channels
    monkeypatch.setattr(sources_mod, "load_config", lambda: {"categories": {"rss:power": "パワエレ / 電力"}})
    st = settings.load()
    st["storage"]["retention"].update(focus_categories=["パワエレ"], focus_channels=["avi"])
    settings.save(st)
    channels.save({"channels": [{"id": "avi", "name": "航空", "include": ["航空機"], "exclude": [], "kinds": [], "lang": "both", "limit": 6}]})
    a = add(1, 400, source_key="rss:power")
    b = add(2, 1200, source_key="rss:power")
    c = add(3, 400)
    d = add(4, 400)
    with news_db.session() as db:
        db.get(NewsItem, c).title = "航空機の新型"
        db.commit()
    run_all()
    assert [get(i).store_focus for i in (a, b, c, d)] == [2, 2, 2, 1]
    assert [get(i).store_level for i in (a, b, c, d)] == [1, 2, 1, 2]


def test_protected_items(client):
    """目的: star・出来事の記事は縮まず、要素を取り出した記事は段 3 にならず段 2 で止まる。"""
    star, ev, ext, plain = (add(i, 1200, focus=1, extract_v=1 if i == 3 else 0) for i in (1, 2, 3, 4))
    with news_db.session() as db:
        db.add(NewsAction(user_id=1, item_id=star, action="star", at=NOW))
        db.commit()
    with news_db.session() as db:
        e = news_db.Event(rep_id=ev, title="t", n_articles=2, n_sources=2, first_at=NOW, last_at=NOW)
        db.add(e)
        db.flush()
        db.add(news_db.EventArticle(article_id=ev, event_id=e.id))
        db.commit()
    run_all()
    assert get(star).store_level == 0 and get(ev).store_level == 0 and get(ext).store_level == 2 and get(plain).store_level == 3


def test_capacity_pressure_brings_tiers_forward(client, monkeypatch):
    """目的: 使用量が上限を超えると一般の境目が前倒しになる（30 日の記事が段 1 になる）。重点・新しすぎる記事は縮めない。消さない。"""
    a, b = add(1, 30, focus=1), add(2, 3, focus=1)
    run_all()
    assert get(a).store_level == 0
    st = settings.load()
    st["storage"]["retention"]["max_gb"] = 1
    settings.save(st)
    monkeypatch.setattr(retention, "used_bytes", lambda conn: int(1.2 * 1024 ** 3))
    assert retention.factor_for(int(1.2 * 1024 ** 3), 1) == 0.1
    run_all()
    assert get(a).store_level == 1 and get(b).store_level == 0 and get(a).title == "題1"


def test_prune_safety_valve(client):
    """目的: 決まりが入っているとき archive_keep は大きな値でしか働かない。切れば旧の動き（古い順に消す・star は残す）。"""
    ids = [add(i, i, focus=1) for i in range(1, 5)]
    with news_db.session() as db:
        assert store.prune(db, 2) == 0
    st = settings.load()
    st["storage"]["retention"]["enabled"] = False
    settings.save(st)
    with news_db.session() as db:
        assert store.prune(db, 2) == 2
        assert {r.id for r in db.query(NewsItem)} == set(ids[:2])


def test_fetch_log_trimmed(client):
    """目的: 取得の記録は 30 日より古い行を消す。"""
    with news_db.session() as db:
        db.add_all([NewsFetchLog(source_key="k", at=NOW - timedelta(days=40)), NewsFetchLog(source_key="k", at=NOW - timedelta(days=1))])
        db.commit()
    run_all()
    with news_db.session() as db:
        assert len(db.scalars(select(NewsFetchLog)).all()) == 1


def test_downgrade_is_replicated(client):
    """目的: 段下げは複製の記録（repl_log）に載る（写しへ同じ形で届く）。"""
    i = add(1, 400, focus=1)
    with news_db.engine().connect() as c:
        before = c.exec_driver_sql("SELECT COALESCE(MAX(seq), 0) FROM repl_log").scalar()
    run_all()
    with news_db.engine().connect() as c:
        rows = c.exec_driver_sql("SELECT tbl, op FROM repl_log WHERE seq > ?", (before,)).fetchall()
    assert ("news_body", "delete") in rows and ("news_items", "upsert") in rows
