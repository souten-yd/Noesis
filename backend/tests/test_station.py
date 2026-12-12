"""目的: ニュースステーション（station.py。分野ごとの「今週の流れ」とトップニュースカード）の試験。外へ通信しない（LLM は llm._post の模擬）。
  ①分野の振り分け（取得先の目録の分野・題の語・語の境界・外す語・どれにも当たらない記事は載せない・LLM は呼ばない）
  ②順位（出どころの数 > 記事の数・ウォッチの物の加点・新しさ）と、重複の除去（同じ出来事の束は 1 つ・題がほぼ同じ話題は 1 つ）・カードは時系列
  ③LLM の呼び出し回数（分野ごとに 1 回・同じ日・材料が同じなら 0 回・使えないときは記事の文で作り、あとで LLM の行に置き換わる）
  ④記事に無い数字を書かない（見出し・要約・流れの数字が材料に無ければ記事の文に置き換える／文を捨てる）
  ⑤鎖でつながった巨大なイベントを、直接つながる記事ごとの話題に分ける（見出し・札・件数・開く記事が同じ話題のものだけ）⑥保存と過去の週（週ごと・分野ごと・8 週で古い週を消す）⑥API の認証（読むだけは認証・作り直しと設定は管理者）。
根拠: 利用者 2026-11-30「分野ごとにトップニュースカードを作り、めくっていけば 1 週間に起きたことの流れが分かるニュースステーション」・
同日の「記事にある事実だけ」・AGENTS.md「機能を取り込む条件」（LLM の呼び出しの数を測る）。
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from noesis import events, llm, presets, station, store, writer
from noesis import db as news_db
from noesis.db import Event, NewsItem, StationWeek
from tests.conftest import CSRF_HEADERS, login
from tests.test_events import NOW, item, seed
from tests.test_news_llm_prep import chat, keyed  # noqa: F401  (keyed は fixture)
from tests.test_events import Srv

FLOW = "今週はまず月曜に新しい動きがあり、続けて関係する発表が相次いだ。その後、各社の対応や利用者の反応が広がり、週の後半には影響の見方が整理されていった。" * 6


def answer(messages, n, *, summary="新しい発表があり、関係する各社が対応を進めている。", flow=FLOW):
    text = messages[1]["content"]
    count = len([ln for ln in text.splitlines() if ln.startswith("[") and "] " in ln[:6]])
    return chat(json.dumps({"cards": [{"n": i, "headline": f"注目の動き その{'一二三四五六七八'[i - 1]}", "summary": summary} for i in range(1, count + 1)], "flow": flow}, ensure_ascii=False))


def run(coro):
    return asyncio.run(coro)


def group_key(group: str) -> str:
    p = next(p for p in presets.PRESETS if p["group"] == group and p["kind"] == "rss")
    return f"rss:{p['value']}"


def test_classifier_by_group_words_boundary_and_exclude(client):
    """目的: 取得先の目録の分野（暗号資産の RSS）・題の語・語の境界（AI が mail に当たらない）・外す語・どれにも当たらない記事（分野なし）。LLM を使わず機械で決める。
    根拠: 利用者 2026-11-30「記事の分野は既存の情報から機械的に」。"""
    clf = station.Classifier(station.load()["fields"])
    assert max(clf.scores(group_key("crypto-world"), "Weekly recap", ""), key=lambda k: clf.scores(group_key("crypto-world"), "Weekly recap", "")[k]) == "crypto"
    assert "markets" in clf.scores("x", "日経平均が続伸、円相場は小動き", "")
    assert "ai" not in clf.scores("x", "Send an email to the mail server", "")
    assert "ai" in clf.scores("x", "OpenAI launches a new model", "")
    assert clf.scores("x", "近所のパン屋が新メニューを発表", "") == {}
    fields = [dict(f) for f in station.load()["fields"]]
    fields[0] = {**fields[0], "exclude": ["発表会"]}
    assert "ai" not in station.Classifier(fields).scores("x", "OpenAI 発表会のまとめ", "")


def test_rank_prefers_sources_then_watch_and_freshness():
    """目的: 同じ出来事を報じた出どころの数が多い話題が上位。ウォッチの物は加点・新しい話題は加点。根拠: 利用者の順位の指定（取得先の数・束の大きさ・ウォッチ・新しさ）。"""
    now = datetime.now(timezone.utc)
    last = now.replace(tzinfo=None) - timedelta(days=1)
    many = station.rank(n_sources=5, n_articles=5, has_primary=False, watched=False, last_at=last, now=now)
    few = station.rank(n_sources=1, n_articles=1, has_primary=False, watched=False, last_at=last, now=now)
    assert many > few
    assert station.rank(n_sources=1, n_articles=1, has_primary=False, watched=True, last_at=last, now=now) > few
    assert station.rank(n_sources=2, n_articles=2, has_primary=False, watched=False, last_at=last, now=now) > station.rank(n_sources=2, n_articles=2, has_primary=False, watched=False, last_at=last - timedelta(days=5), now=now)


def test_collect_groups_events_and_orders(client):
    """目的: 同じ出来事の束（イベント）は 1 話題・出どころが多い話題が先・分野ごとに分かれる・どの分野にも当たらない記事は載らない。根拠: 利用者「重複の記事は 1 つに」。"""
    ids = seed(["gpt62", "qwen4", "nvidia-earnings", "misc2"])
    with news_db.session() as db:
        found = station.collect(db, station.load(), datetime.now(timezone.utc))
    ai = found["ai"]
    assert [len(s["members"]) for s in ai][:1] == [4] and ai[0]["n_sources"] == 4 and ai[0]["event_id"] is not None
    assert {s["rep"].id for s in ai} >= {ids["gpt62"][0]}
    assert sum(len(s["members"]) for s in ai) == 4 + 3      
    assert len(ai) <= 3 and ai[0]["score"] > ai[1]["score"]          # Qwen 4 の日本語の記事が別の束になることがある（イベントは粗いまとめ）
    assert "hardware" in found and found["hardware"] and all(s["rep"].id != ids["misc2"][0] for v in found.values() for s in v)


def test_pick_drops_near_duplicate_titles_and_sorts_by_time():
    """目的: イベントにまとまらなかった、題がほぼ同じ話題は 1 つにする。選んだ話題は初報の古い順。根拠: 利用者「重複の記事は 1 つに」「時系列で並ぶ」。"""
    class R:
        def __init__(self, title):
            self.title = title

    base = datetime(2026, 11, 28, 12, 0)

    def story(key, title, hours, score):
        return {"key": key, "rep": R(title), "first_at": base + timedelta(hours=hours), "score": score}

    stories = [story("a", "OpenAI launches GPT-6.2 with longer context", 5, 9), story("b", "OpenAI launches GPT-6.2 with longer context window", 6, 8),
               story("c", "Qwen 4 open weights land on Hugging Face", 1, 7)]
    chosen = station.pick(stories, 5)
    assert [s["key"] for s in chosen] == ["c", "a"]


def test_build_calls_llm_once_per_field_and_not_again(client, monkeypatch, keyed):
    """目的: LLM の呼び出しは分野ごとに 1 回（カードと流れを同じ返事で）。同じ日にもう一度作っても・翌日でも材料が同じなら 0 回。保存した流れ・カードが API で読める。
    根拠: 利用者「呼び出しは分野ごとに 1〜2 回にまとめ、1 日 1 回」。"""
    seed()
    srv = Srv(answer)
    monkeypatch.setattr(llm, "_post", srv)
    info = run(station.build())
    writer.flush("t")
    with news_db.session() as db:
        rows = db.scalars(select(StationWeek)).all()
    assert info["calls"] == len(srv.calls) == len(rows) and 2 <= len(rows) <= 6 and info["fallback"] == 0
    ai = next(r for r in rows if r.field_id == "ai")
    cards = json.loads(ai.cards)
    assert cards[0]["ai"] is True and cards[0]["headline"].startswith("注目の動き") and ai.flow.startswith("今週") and not ai.fallback
    assert cards[0]["url"].startswith("https://") and cards[0]["article_ids"] and cards[0]["n_sources"] >= 2
    assert [c["first_at"] for c in cards] == sorted(c["first_at"] for c in cards)
    again = run(station.build())
    assert again["calls"] == 0 and len(srv.calls) == len(rows)
    now = datetime.now(timezone.utc)
    step = timedelta(hours=20)
    while station.week_of(now + step) != station.week_of(now):      # 日曜に流すと 20 時間後が新しい週になり、週ごとの作り直しで呼ばれる（2026-12-13 に落ちた）。同じ週の中の後の時刻で確かめる
        step -= timedelta(minutes=30)
    nxt = run(station.build(now=now + step))
    assert nxt["calls"] == 0                      # 同じ週の後の時刻（ふだんは翌日）・材料が同じ（署名が同じ）
    forced = run(station.rebuild())
    assert forced["started"] and len(srv.calls) == 2 * len(rows)


def test_numbers_not_in_articles_are_dropped(client, monkeypatch, keyed):
    """目的: 見出し・要約に記事に無い数字があればそのカードは記事の文に置き換える（ai=false）。流れは数字を含む文だけを捨てる。材料にある数字（日付・題の数字）は通す。
    根拠: 利用者「数字は記事に無いものを書かない」・event_llm の検査（extract.numbers_in）と同じ考え。"""
    seed(["gpt62"])
    bad_flow = FLOW + "売上は 987654 台に達した。"
    srv = Srv(lambda m, n: answer(m, n, summary="出荷は 987654 台に達した。", flow=bad_flow))
    monkeypatch.setattr(llm, "_post", srv)
    run(station.build(only="ai"))
    writer.flush("t")
    with news_db.session() as db:
        row = db.scalar(select(StationWeek).where(StationWeek.field_id == "ai"))
    card = json.loads(row.cards)[0]
    assert "987654" not in row.cards and card["ai"] is False and "GPT-6.2" in card["summary"] + card["headline"] + card["title"]
    assert "987654" not in row.flow and len(row.flow) >= station.FLOW_MIN
    assert len(srv.calls) == 1 + 1 or len(srv.calls) == 1             # 全カードが落ちたら 1 回だけやり直す（最大 2 回）
    assert len(srv.calls) <= 2


def test_llm_unavailable_builds_from_articles_then_llm_replaces(client, monkeypatch, keyed):
    """目的: LLM が使えない（上限）とき、記事の文でカードを作り fallback の印を付ける。後で使えたら LLM の行に置き換わる。LLM の行は fallback で置き換えない。
    根拠: digest.py と同じ「使えなければ見出しの一覧」・利用者「記事にある事実だけ」。"""
    seed(["gpt62"])
    srv = Srv(lambda m, n: (429, "rate limit exceeded"))
    monkeypatch.setattr(llm, "_post", srv)
    monkeypatch.setattr(llm, "RETRY_DELAYS", (0.0, 0.0, 0.0))
    from noesis import settings

    cfg = settings.load()
    cfg["llm"]["quota"].update(digest=0, spare=0)
    settings.save(cfg)
    info = run(station.build(only="ai"))
    writer.flush("t")
    assert info["fallback"] == 1 and info["error"] and srv.calls == []
    with news_db.session() as db:
        row = db.scalar(select(StationWeek).where(StationWeek.field_id == "ai"))
        assert row.fallback and row.flow and json.loads(row.cards)[0]["ai"] is False
    cfg["llm"]["quota"].update(digest=20)
    settings.save(cfg)
    monkeypatch.setattr(llm, "_post", Srv(answer))
    run(station.build(only="ai"))
    writer.flush("t")
    with news_db.session() as db:
        row = db.scalar(select(StationWeek).where(StationWeek.field_id == "ai"))
        assert not row.fallback
    monkeypatch.setattr(llm, "_post", Srv(lambda m, n: (500, "boom")))
    run(station.build(only="ai", force=True))
    writer.flush("t")
    with news_db.session() as db:
        assert not db.scalar(select(StationWeek).where(StationWeek.field_id == "ai")).fallback


def row(week: str, field: str = "ai") -> dict:
    return {"week": week, "field_id": field, "field_name": "AI", "day": week, "window_from": week, "window_to": week, "flow": "流れ", "cards": [{"headline": "見出し", "summary": "要約", "article_ids": [1]}],
            "article_ids": [1], "sig": "x", "model": "", "fallback": False, "error": "", "at": datetime.now(timezone.utc)}


def test_weeks_are_kept_per_field_and_old_weeks_pruned(client):
    """目的: 週ごと・分野ごとに 1 行・同じ週の同じ分野は置き換え・8 週より古い週は消す・過去の週を API で引ける。根拠: 利用者「過去の週も数週分残す」。"""
    base = datetime(2026, 1, 5)
    weeks = [(base + timedelta(days=7 * i)).strftime("%Y-%m-%d") for i in range(10)]
    for w in weeks:
        writer.get().stage_station_week(row(w))
    writer.get().stage_station_week({**row(weeks[-1]), "flow": "置き換え"})
    writer.flush("t")
    r = client.get("/api/v1/station/weeks")
    assert r.status_code == 200 and r.json()["weeks"] == sorted(weeks[2:], reverse=True)
    latest = client.get("/api/v1/station").json()
    assert latest["week"] == weeks[-1] and latest["fields"][0]["flow"] == "置き換え"
    past = client.get(f"/api/v1/station?week={weeks[3]}").json()
    assert past["week"] == weeks[3] and past["fields"][0]["cards"][0]["headline"] == "見出し"
    assert client.get("/api/v1/station?week=bad").status_code == 422


def test_api_auth(anon_client, client):
    """目的: 読む API はログインが要る（未ログイン 401）・作り直しと設定は管理者だけ（一般の利用者 403）・設定は検査して保存できる。根拠: AGENTS.md 絶対に守るルール 5。"""
    anon = anon_client.__class__  # noqa: F841
    c = client
    assert c.get("/api/v1/station").status_code == 200
    c.cookies.clear()
    assert c.get("/api/v1/station").status_code == 401
    assert c.post("/api/v1/station/rebuild", json={}, headers=CSRF_HEADERS).status_code in (401, 403)
    login(c)
    cfg = c.get("/api/v1/station/config").json()
    cfg["fields"] = cfg["fields"][:3]
    assert c.put("/api/v1/station/config", json=cfg, headers=CSRF_HEADERS).status_code == 200
    assert [f["id"] for f in station.load()["fields"]] == ["ai", "hardware", "dev"]
    cfg["cards"] = 99
    assert c.put("/api/v1/station/config", json=cfg, headers=CSRF_HEADERS).status_code == 422
    assert c.post("/api/v1/station/rebuild", json={"field": "nope"}, headers=CSRF_HEADERS).status_code == 404


def test_chained_event_is_split_so_card_matches_its_articles(client):
    """目的: 鎖（A-B-C-D-E）でつながっただけのイベントを 1 話題にすると、見出し・要約・物・件数・開く記事が別の出来事のものになる（利用者 2026-12-02 の不具合）。
    直接つながる記事ごとの話題に分け、カードの記事・件数・代表・物がその話題のものだけであること。同じ記事が 2 つの話題に入らないこと。分けなくてよい束は今までどおり 1 話題。
    根拠: 利用者「見出しと内容が異なるバグ」。実データでは 60 件・34 社のイベントで起きていた。"""
    src = group_key("ai-official")
    # 隣どうしだけ題の語が 2/4 重なる鎖（A と C は 1 語しか共通でない）
    titles = ["alphax betax gammax", "betax gammax deltax", "gammax deltax epsilonx", "deltax epsilonx zetax", "epsilonx zetax etax"]
    store.stage_items([item(f"{src}", t, f"{t} の記事。", 40 - 4 * i, key=f"chain{i}") for i, t in enumerate(titles)])
    store.stage_items([item(f"{src}", "alone omegax piex rhox", "ほかの話題。", 3, key="alone")])
    writer.flush("t")
    with news_db.session() as db:
        by_title = {t: i for i, t in db.execute(select(NewsItem.id, NewsItem.title))}
        ev = db.scalars(select(Event)).all()
    assert [e.n_articles for e in ev] == [5]          # 鎖で 1 つのイベントになっている（前提）
    with news_db.session() as db:
        stories = [s for s in station.collect(db, station.load(), datetime.now(timezone.utc))["ai"] if len(s["members"]) > 1 or s["event_id"]]
    assert len(stories) >= 2
    seen: set[int] = set()
    for st in stories:
        ids = {m.id for m in st["members"]}
        assert not ids & seen          # 同じ記事が 2 つの話題に入らない
        seen |= ids
        assert st["rep"].id in ids and st["n_articles"] == len(ids)
        assert st["event_id"] is None and st["event_summary"] == ""          # 分けた話題にイベント全体の要約・題は付けない
        words = {w for m in st["members"] for w in m.title.split()}
        assert st["rep"].title.split()[0] in words
    chain_ids = {by_title[t] for t in titles}
    assert seen == chain_ids          # 鎖の記事は全部、どれかの話題に入る
    ends = [s for s in stories if by_title[titles[0]] in {m.id for m in s["members"]}][0]
    assert by_title[titles[4]] not in {m.id for m in ends["members"]}          # 端どうし（A と E）は同じ話題にしない
