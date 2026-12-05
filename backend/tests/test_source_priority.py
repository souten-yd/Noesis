"""取得先の優先度（priority.py）の試験。

目的: 点が測った値（一次情報・本文・重複・新しさ・下流の使われ方）から決まること、段が 1 日 1 段ずつ動くこと、試用から本決まりになること、
重複が続くと間隔が伸びて減ると戻ること、最低の頻度が残ること、手で固定した物は自動が動かさないこと、同じ記事の正本が点の高い取得先になること。
根拠: 2026-12-05 利用者「優先度を日ごとの記録から自動で判断」「重複を出すサイトは順次下げる」「一次情報・詳細が取れるサイトを優先」。外へ通信しない。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from noesis import db as news_db
from noesis import gnews, priority, service, sources
from noesis.db import Claim, NewsItem

NOW = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)
GOOD = {"n": 30, "dups": 0, "body_ok": 10, "body_fail": 0, "alen": 300, "conc": 1.0, "agg": 0, "use": 15, "days_since": 0.5}


def _score(stat, origin="official", gu=0.3):
    return priority.score_of(priority.factors(stat, origin, gu))


def test_score_prefers_primary_with_body_and_penalizes_duplicates_aggregators_and_stale():
    base = _score(GOOD)
    assert base > 0.6 and priority.tier_of(base) == "top"
    assert _score({**GOOD, "dups": 20}) < base * 0.5                       # 別の取得先が先に出した記事が多い
    assert _score({**GOOD, "agg": 0.9, "conc": 0.0, "alen": 0, "body_ok": 0}) < 0.1                  # まとめ（転送の URL）は最低に近い
    assert _score(GOOD, origin="community") < base                          # 一次の重み
    assert _score({**GOOD, "body_ok": 0, "body_fail": 10, "alen": 20}) < base * 0.5     # 本文が取れない・抜粋が短い
    assert _score({**GOOD, "days_since": 60}) < base * 0.25                 # 更新が止まっている
    assert _score({**GOOD, "use": 0}) < base                                # 下流で使われない


def test_downstream_use_raises_score_and_small_samples_move_to_the_average():
    unused = _score({**GOOD, "use": 0}, gu=0.3)
    used = _score({**GOOD, "use": 25}, gu=0.3)
    assert used > unused
    tiny = priority.factors({**GOOD, "n": 1, "use": 0}, "official", 0.3)
    assert 0.5 < tiny["down"] < 1.0                                         # 1 件だけ使われなくても、平均へ寄せる（最低にはしない）


def test_tier_moves_one_step_per_day_and_trial_jumps_to_the_decided_tier():
    assert priority.step_tier("top", "lowest") == "high" and priority.step_tier("lowest", "top") == "low"
    assert priority.step_tier("mid", "mid") == "mid"
    assert priority.step_tier("trial", "low") == "low"


def test_streak_goes_up_with_duplicates_down_when_they_stop_and_holds_on_small_samples():
    s = 0
    for _ in range(6):
        s = priority.step_streak(s, 20, 0.8)
    assert s == priority.STREAK_MAX
    assert priority.step_streak(s, 3, 0.9) == s and priority.step_streak(s, 20, 0.35) == s     # 件数不足・中間は動かさない
    for _ in range(6):
        s = priority.step_streak(s, 20, 0.1)
    assert s == 0                                                          # 減ると戻る


def test_minutes_keep_a_minimum_frequency_and_never_stop():
    assert priority.minutes_for(60, "lowest", 4) == priority.MAX_MINUTES      # 8 倍 × 1.5^4 でも 1 日に 1 回は取る
    assert priority.minutes_for(60, "top") == 30 and priority.minutes_for(60, "trial") == 60
    assert priority.minutes_for(3000, "lowest", 2) == 3000                    # 元の間隔が長ければそれ
    assert priority.minutes_for(15, "top") == 10                              # 速くしすぎない
    assert priority.minutes_for(60, "lowest", 1) > priority.minutes_for(60, "lowest", 0)


def test_trial_ends_after_enough_days_or_enough_records():
    assert not priority.trial_over("2026-12-01", 5, "2026-12-03")
    assert priority.trial_over("2026-12-01", 5, "2026-12-08")                  # 7 日
    assert priority.trial_over("2026-12-01", 40, "2026-12-04")                 # 3 日たって記録が十分
    assert priority.trial_over("2026-11-01", 0, "2026-12-04")                  # 長く 0 件でも上限で終わる


def _add(db, key, title, url, *, dup_of=None, summary="x" * 300, body=0, age_h=2, published_h=2):
    row = NewsItem(kind="news", source="S", source_key=key, title=title, url=url, summary=summary, published_at=NOW - timedelta(hours=published_h),
                   fetched_at=NOW - timedelta(hours=age_h), topics="[]", dup_of=dup_of, body_state=body)
    db.add(row)
    db.flush()
    return row.id


def _seed(db):
    for i in range(20):
        _add(db, "rss:https://good.example/feed", f"独自の記事 {i} について詳しく", f"https://good.example/a{i}", body=1)
        _add(db, "rss:https://copy.example/feed", f"独自の記事 {i} について詳しく", f"https://copy.example/b{i}")        # 同じ題を後から出す（別の取得先）
        _add(db, "rss:https://news.google.com/rss/search?q=x", f"Google 経由 {i} の見出し", f"https://news.google.com/rss/articles/zz{i}", summary="")
    db.commit()


def test_measure_counts_title_duplicates_across_sources_not_within_and_google_as_aggregator():
    with news_db.session() as db:
        _seed(db)
        stats, gu, total = priority.measure(db, NOW, google=gnews.is_google_news)
    assert total == 60
    assert stats["rss:https://good.example/feed"]["dups"] == 0 and stats["rss:https://copy.example/feed"]["dups"] == 20
    g = stats["rss:https://news.google.com/rss/search?q=x"]
    assert g["agg"] == 1.0 and stats["rss:https://good.example/feed"]["conc"] == 1.0


def test_daily_evaluation_trial_then_decided_then_one_step_and_history(tmp_path):
    with news_db.session() as db:
        _seed(db)
        stats, gu, _ = priority.measure(db, NOW, google=gnews.is_google_news)
    listing = [("rss:https://good.example/feed", "official"), ("rss:https://copy.example/feed", "press"), ("rss:https://news.google.com/rss/search?q=x", "press"),
               ("rss:https://new.example/feed", "other")]
    doc = {"meta": {}, "s": {}}
    priority.evaluate(stats, gu, listing, {}, "2026-12-01", state=doc)
    assert {st["tier"] for st in doc["s"].values()} == {"trial"}                              # 初日は全部 試用（中くらいの頻度）
    priority.evaluate(stats, gu, listing, {}, "2026-12-03", state=doc)
    assert doc["s"]["rss:https://good.example/feed"]["tier"] == "trial"                       # 記録が足りても 3 日はたたない
    priority.evaluate(stats, gu, listing, {}, "2026-12-09", state=doc)                        # 試用が終わる → 点の段へ直接
    good, copy, goog = (doc["s"][k[0]] for k in listing[:3])
    assert good["tier"] in ("top", "high") and "一次情報" in good["why"] and "本文あり" in good["why"]
    assert goog["tier"] in ("lowest", "low") and "まとめ・転載" in goog["why"]
    assert priority.TIERS.index(copy["tier"]) > priority.TIERS.index(good["tier"]) and "重複が多い" in copy["why"]
    assert good["hist"][-1] == {"d": "2026-12-09", "from": "trial", "to": good["tier"], "score": good["score"], "why": good["why"]}
    assert doc["s"]["rss:https://new.example/feed"]["tier"] == "mid"                          # 記事が 1 件も無いまま試用が終わった物は中の入り口
    before = good["tier"]
    priority.evaluate({**stats, "rss:https://good.example/feed": {**GOOD, "n": 30, "dups": 30, "body_ok": 0, "alen": 0, "days_since": 40, "use": 0}},
                      gu, listing, {}, "2026-12-10", state=doc)
    after = doc["s"]["rss:https://good.example/feed"]["tier"]
    assert priority.TIERS.index(after) == priority.TIERS.index(before) + 1 if before != "lowest" else after == "lowest"                    # 悪くなっても 1 日に 1 段だけ


def test_pinned_sources_are_not_moved_by_the_automatic_calculation():
    with news_db.session() as db:
        _seed(db)
        stats, gu, _ = priority.measure(db, NOW, google=gnews.is_google_news)
    listing = [("rss:https://copy.example/feed", "press"), ("rss:https://good.example/feed", "official")]
    pins = {"rss:https://copy.example/feed": "high", "rss:https://good.example/feed": "low"}
    doc = {"meta": {}, "s": {}}
    for day in ("2026-12-01", "2026-12-09", "2026-12-10"):
        priority.evaluate(stats, gu, listing, pins, day, state=doc)
    assert doc["s"]["rss:https://copy.example/feed"]["tier"] == "top" and doc["s"]["rss:https://good.example/feed"]["tier"] == "lowest"
    assert "手で固定" in doc["s"]["rss:https://copy.example/feed"]["why"] and doc["s"]["rss:https://copy.example/feed"]["score"] is not None     # 点は記録する
    priority._doc()["s"].update(doc["s"])      # noqa: SLF001
    assert priority.tier("rss:https://good.example/feed", pins) == "lowest" and priority.tier("rss:https://good.example/feed", {}) == "lowest"
    assert priority.tier("rss:https://good.example/feed", {"rss:https://good.example/feed": "high"}) == "top"      # 固定は設定の値が先


def test_source_used_downstream_ranks_higher_than_the_same_source_unused():
    with news_db.session() as db:
        ids = {}
        for key in ("rss:https://a.example/f", "rss:https://b.example/f"):
            ids[key] = [_add(db, key, f"{key[12]} 記事 {i} の本題はこちら", f"https://{key[12]}.example/{i}") for i in range(20)]
        db.add_all([Claim(article_id=i, kind="other", text="t") for i in ids["rss:https://a.example/f"]])
        db.commit()
        stats, gu, _ = priority.measure(db, NOW)
    assert stats["rss:https://a.example/f"]["use"] == 20 and stats["rss:https://b.example/f"]["use"] == 0
    assert _score(stats["rss:https://a.example/f"], "other", gu) > _score(stats["rss:https://b.example/f"], "other", gu)


def test_run_daily_writes_once_and_is_due_only_once_a_day(monkeypatch):
    priority.reset_memory()
    with news_db.session() as db:
        _seed(db)
        assert priority.due("2026-12-05")
        out = priority.run_daily(db, [("rss:https://good.example/feed", "official")], {}, now=NOW)
    assert out["items"] == 60 and not priority.due("2026-12-05") and priority.due("2026-12-06")
    from noesis import writer

    writer.get().flush() if hasattr(writer.get(), "flush") else None
    assert priority.snapshot("rss:https://good.example/feed")["why"].startswith("試用中")


def test_canonical_is_the_primary_source_with_body_and_ordering_puts_it_first():
    priority.reset_memory()
    priority._doc()["s"].update({"a": {"score": 0.8}, "g": {"score": 0.05}})      # noqa: SLF001
    assert priority.pick_canonical({"score": 0.05, "body": True, "at": 1}, {"score": 0.8, "body": False, "at": 5})["score"] == 0.8
    assert priority.pick_canonical({"score": 0.5, "body": False, "at": 1}, {"score": 0.5, "body": True, "at": 5})["body"]
    assert priority.pick_canonical({"score": 0.5, "body": True, "at": 9}, {"score": 0.5, "body": True, "at": 5})["at"] == 5
    ordered = priority.order_items([{"source_key": "g", "url": "1"}, {"source_key": "a", "url": "2"}])
    assert [i["url"] for i in ordered] == ["2", "1"]


def test_due_keys_serves_high_score_first_when_equally_late():
    priority.reset_memory()
    priority._doc()["s"].update({"hi": {"score": 0.9}, "lo": {"score": 0.02}})      # noqa: SLF001
    listing = [sources.Source("lo", "l", "news", None, 15), sources.Source("hi", "h", "news", None, 15)]
    assert service.due_keys(listing, {"lo": 0.0, "hi": 0.0}, 6000.0, 30) == ["hi", "lo"]


def test_effective_interval_applies_tier_and_streak_but_not_to_fixed_sources():
    priority.reset_memory()
    key = "rss:https://news.google.com/rss/search?q=x"
    priority._doc()["s"].update({key: {"tier": "lowest", "streak": 4}, "rss:https://t.example/f": {"tier": "top"}})      # noqa: SLF001
    cfg = sources.normalize({})
    src = sources.Source(key, "g", "news", None, 60)
    assert service._effective_interval(src, cfg, 30) == priority.MAX_MINUTES      # noqa: SLF001   8 倍 × 1.5^4 でも 1 日 1 回
    fixed = sources.normalize({"fixed": [key]})
    assert service._effective_interval(src, fixed, 30) == 60                       # noqa: SLF001   固定は設定のまま
    top = sources.Source("rss:https://t.example/f", "t", "news", None, 60)
    assert service._effective_interval(top, cfg, 30) == 30                         # noqa: SLF001   最優先は倍の頻度
    pinned = sources.normalize({"pins": {"rss:https://t.example/f": "low"}})
    assert service._effective_interval(top, pinned, 30) == 480   # noqa: SLF001   手で「常に低く」（8 倍）
