"""目的: 話題のランキング（ranking.py・GET /api/v1/events/ranking）の試験。外へ通信しない・LLM を使わない。
  ①並べ方（記事が多い・出どころが多い・新しい）②伸び（直近 24 時間 − 前の 24 時間・1 つの出どころの連投は出さない）③分野の絞り込み（ステーションと同じ決め方）
  ④期間 ⑤件数と続き（offset・has_more）⑥日本語の題の訳 ⑦認証。
根拠: 利用者 2026-12-13「上位人気もしくは記事が多い議題を 20 件ずつ、カテゴリなど指定に応じて再ソートして表示」。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from noesis import db as news_db
from noesis import ranking, station
from noesis.db import Event, EventArticle, NewsItem, NewsTr

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)


def _naive(v):
    return v.replace(tzinfo=None)


def add(db, name, sources, n, hours_ago_list, *, title=None):
    """イベント 1 つ: n 件の記事（出どころは sources 個に分ける）。hours_ago_list は記事ごとの公開の何時間前か（n に足りなければ繰り返す）。"""
    ids = []
    for i in range(n):
        h = hours_ago_list[i % len(hours_ago_list)]
        it = NewsItem(kind="news", source=f"s{i % sources}", source_key=f"x{i % sources}", title=f"{name} {i}", url=f"https://t.test/{name}/{i}", summary=title or name,
                      published_at=_naive(NOW - timedelta(hours=h)), fetched_at=_naive(NOW), topics="[]", gist="", summary_ja="")
        db.add(it)
        db.flush()
        ids.append(it.id)
    ev = Event(rep_id=ids[0], title=title or name, n_articles=n, n_sources=sources, first_at=_naive(NOW - timedelta(hours=max(hours_ago_list))),
               last_at=_naive(NOW - timedelta(hours=min(hours_ago_list))), entities="[]", summary="")
    db.add(ev)
    db.flush()
    for a in ids:
        db.add(EventArticle(article_id=a, event_id=ev.id))
    return ev.id


def seed(client):
    ranking._surge.update(at=0.0, key=None, rows={})  # noqa: SLF001
    with news_db.session() as db:
        e = {
            "big": add(db, "big", 2, 10, [30, 40]),                   # 多いが昨日以前
            "wide": add(db, "wide", 6, 6, [1, 30]),                  # 出どころが多い
            "hot": add(db, "hot", 4, 8, [1, 2, 3]),                  # 直近に集中
            "spam": add(db, "spam", 1, 30, [1, 2]),                  # 1 つの出どころの連投
            "gpu": add(db, "NVIDIA GPU 新製品 発表", 3, 4, [200], title="NVIDIA GPU 新製品 発表"),
            "old": add(db, "old", 3, 4, [24 * 20]),
        }
        db.add(NewsTr(item_id=db.scalar(Event.__table__.select().with_only_columns(Event.rep_id).where(Event.id == e["wide"])), kind="mt", title_ja="広い話題"))
        db.commit()
    return e


def titles(r):
    return [i["id"] for i in r["items"]]


def test_sorts_period_and_single_source_excluded(client):
    e = seed(client)
    with news_db.session() as db:
        size = ranking.ranking(db, sort="size", days=30, now=NOW)
        assert titles(size)[:2] == [e["big"], e["hot"]] and e["spam"] not in titles(size)       # 1 つの出どころは出さない
        assert titles(ranking.ranking(db, sort="sources", days=30, now=NOW))[0] == e["wide"]
        assert titles(ranking.ranking(db, sort="recent", days=30, now=NOW))[0] in (e["wide"], e["hot"])
        assert e["old"] not in titles(ranking.ranking(db, sort="size", days=7, now=NOW)) and e["old"] in titles(ranking.ranking(db, sort="size", days=30, now=NOW))
        assert e["gpu"] not in titles(ranking.ranking(db, sort="size", days=1, now=NOW))


def test_surge_counts_last_24h_minus_previous(client):
    e = seed(client)
    with news_db.session() as db:
        r = ranking.ranking(db, sort="surge", days=7, now=NOW)
    assert titles(r)[0] == e["hot"] and r["items"][0]["n_24h"] == 8 and r["items"][0]["n_prev_24h"] == 0
    assert e["big"] not in titles(r) and e["spam"] not in titles(r)       # 直近に記事が無い・連投


def test_field_filter_uses_station_classifier_and_paging(client):
    e = seed(client)
    with news_db.session() as db:
        r = ranking.ranking(db, sort="size", field="hardware", days=30, now=NOW)
        assert titles(r) == [e["gpu"]] and r["items"][0]["field"]["id"] == "hardware" and r["total"] is None
        assert ranking.ranking(db, field="nope", now=NOW)["unknown_field"] is True
        page = ranking.ranking(db, sort="size", days=30, limit=2, now=NOW)
        assert len(page["items"]) == 2 and page["has_more"] is True and page["total"] == 5
        rest = ranking.ranking(db, sort="size", days=30, limit=2, offset=4, now=NOW)
        assert len(rest["items"]) == 1 and rest["has_more"] is False


def test_japanese_title_and_api(client):
    e = seed(client)
    with news_db.session() as db:
        row = next(i for i in ranking.ranking(db, sort="sources", days=30, now=NOW)["items"] if i["id"] == e["wide"])
    assert row["title"] == "広い話題" and row["title_original"] == "wide" and row["url"].startswith("https://t.test/wide")
    got = client.get("/api/v1/events/ranking?sort=sources&days=30").json()
    assert got["fields"] and got["items"] and got["sort"] == "sources"
    assert client.get("/api/v1/events/ranking?sort=bad").status_code == 422
    client.cookies.clear()
    assert client.get("/api/v1/events/ranking").status_code == 401


def test_importance_sort_parts_and_weights(client):
    """目的: 重要度の点（出どころ・記事・一次情報・伸び・新しさ。ホットトピックの 2 項は無いとき 0）が、連投（出どころ 1）を出さず、出どころが多く新しい出来事を先に並べ、
    点の内訳 parts の和が点になる（理由の 1 行の材料）。重みは WEIGHTS の 1 か所で変わる。根拠: 利用者 2026-12-13「読むべきニュースを抽出」。"""
    e = seed(client)
    with news_db.session() as db:
        r = ranking.ranking(db, sort="importance", days=30, now=NOW)
        assert titles(r)[0] in (e["wide"], e["hot"]) and e["spam"] not in titles(r) and e["old"] in titles(r)
        assert titles(r).index(e["old"]) > titles(r).index(e["hot"])
        row = r["items"][0]
        assert abs(sum(row["parts"].values()) - row["importance"]) < 0.01 and set(row["parts"]) == set(ranking.WEIGHTS) and "n_24h" in row
    score, parts = ranking.importance(n_sources=5, n_articles=5, has_primary=True, surge=3, hot_z=8, has_new=True, age_hours=0)
    low, _ = ranking.importance(n_sources=5, n_articles=5, has_primary=True, surge=3, hot_z=8, has_new=True, age_hours=240, weights={**ranking.WEIGHTS, "fresh": 0.0})
    assert low < score


def test_seen_records_view_and_open_in_news_actions(client):
    """目的: 話題の画面の「表示した・開いた」を news_actions へまとめて記録する（つないだ ControlDeck の鍵だけ・出来事は代表の記事へ・同じ組は時刻だけ更新・見つからない記事は数える）。
    view は好みの計算（profile）に入れない。根拠: 利用者 2026-12-13「読んだ記録を残す」（記録が 9 件しか無く、評価・学習ができない）。"""
    from noesis import auth, profile
    from noesis.db import NewsAction

    e = seed(client)
    body = {"items": [{"event_id": e["wide"], "action": "view"}, {"event_id": e["hot"], "action": "view"}, {"event_id": e["hot"], "action": "open"}, {"event_id": 999999, "action": "view"}, {"event_id": e["big"], "action": "like"}]}
    assert client.post("/api/v1/events/seen", json=body).status_code in (401, 403)      # session（鍵なし）は書けない
    client.headers.update({"Authorization": "Bearer " + auth.create_token(1, "cd", scope="link", sens="public")["token"]})
    out = client.post("/api/v1/events/seen", json=body).json()
    assert out == {"recorded": 3, "skipped": 1}
    assert client.post("/api/v1/events/seen", json=body).json()["recorded"] == 3
    with news_db.session() as db:
        rows = db.query(NewsAction).all()
        assert sorted(a.action for a in rows) == ["open", "view", "view"]      # 2 回送っても増えない
        assert {a.item_id for a in rows} == {db.get(Event, e["wide"]).rep_id, db.get(Event, e["hot"]).rep_id}
        assert profile.ACTION_WEIGHTS.get("view") is None
