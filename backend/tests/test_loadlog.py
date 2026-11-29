"""負荷の計測（loadlog.py）と、追う側の周辺（取得の停止・辺の差分）の試験。

目的: ①保持（日数・大きさの上限）が守られる ②計測そのものが軽い（1 点・1 問い合わせあたりの時間の上限）③SQL・処理の時間と回数が数えられ、値（利用者のデータ）は記録されない
④追う側では自分の自動取得を止める設定が効く（既定は止める＝同じ記事を 2 回取りに行かない）⑤辺（rels）は名指しのときだけ配られ、前の版の DB にも変更の記録が足される・機密は許可が無ければ出ない。
根拠: 2026-11-30 利用者の依頼（QNAP は低い CPU。「計測の自分のコストも記録する」・「follower にしたら自分の取得を止めるかを設定で選ぶ。既定は止める」）。
"""
from __future__ import annotations

import asyncio
import json
import time

import pytest

from qnapnewshub import changes, loadlog, peer, service, settings
from qnapnewshub import db as news_db
from qnapnewshub.db import Entity, Relationship


def _row(t: int, extra: dict | None = None, **kw) -> dict:
    base = {c: 0 for c in loadlog.COLS}
    base.update(t=t, cpu_proc=1.5, cpu_mach=3.0, rss=100, extra=extra or {})
    base.update(kw)
    return base


def test_retention_by_days(tmp_path):
    s = loadlog.Store(tmp_path / "l.sqlite3")
    now = 1_800_000_000
    s.add([_row(now - 40 * 86400), _row(now - 29 * 86400), _row(now)], keep_days=30, now=now)
    assert [r["t"] for r in s.rows()] == [now - 29 * 86400, now]


def test_size_limit_drops_oldest_first(tmp_path):
    s = loadlog.Store(tmp_path / "l.sqlite3")
    now = 1_800_000_000
    big = {"slow": [["SELECT " + "x" * 100, 1, 1.0, 1.0]] * 3, "ops": {f"op{i}": [1, 2.0, 2.0] for i in range(30)}}
    trimmed = 0
    for b in range(0, 5000, 30):      # 実際のまとめ書きは 30 分ぶん（30 点）ずつ
        trimmed += s.add([_row(now - 5000 + i, big) for i in range(b, min(b + 30, 5000))], keep_days=30, max_mb=1, now=now)["trimmed"]
    assert trimmed > 0
    left = s.rows(limit=10_000)
    assert left and left[-1]["t"] == now - 1      # 新しい方が残る
    est = len(left) * 180 + sum(len(json.dumps(r["extra"], separators=(",", ":"))) for r in left)
    assert est <= 1024 * 1024
    assert s.file_bytes() < 3 * 1024 * 1024      # ファイルも上限の数倍に太らない


def test_sample_fields_and_self_cost():
    loadlog.reset()
    first = loadlog.sample()
    time.sleep(0.05)
    row = loadlog.sample()
    assert set(loadlog.COLS) <= set(row) and row["rss"] > 0 and row["mem_total"] > 0 and row["cpu_proc"] >= 0
    assert first["cpu_proc"] == 0 and first["t"] <= row["t"]
    assert row["self_ms"] >= 0
    # 計測の重さ: 1 点が 1 回あたり平均 10ms を超えない（低い CPU の QNAP でも 1 分に 10ms は 0.02%）
    t0 = time.process_time()
    for _ in range(200):
        loadlog.sample()
    per = (time.process_time() - t0) / 200 * 1000
    assert per < 10, per


def test_sql_hook_counts_without_values_and_is_cheap(client):
    loadlog.reset()
    from sqlalchemy import text

    eng = news_db.engine()
    t0 = time.perf_counter()
    with eng.connect() as conn:
        for i in range(3000):
            conn.execute(text("SELECT :v + 1 AS secret_marker_value"), {"v": 424242 + i}).all()
    elapsed = time.perf_counter() - t0
    row = loadlog.sample()
    assert row["sql_n"] >= 3000 and row["sql_ms"] > 0
    assert "424242" not in json.dumps(row["extra"], ensure_ascii=False)      # 値は記録しない
    assert row["extra"]["slow"][0][0].startswith("SELECT ?")
    # フックの自分の時間: 問い合わせ 1 回あたり 100µs 未満（見積り）で、全体の時間の 1/3 を超えない
    assert row["hook_ms"] / 3000 < 0.1, row["hook_ms"]
    assert row["hook_ms"] / 1000 < elapsed / 3


def test_normalize_sql_collapses_lists_and_literals():
    a = loadlog.normalize_sql("SELECT *  FROM t WHERE id IN (?, ?, ?, ?) AND name = 'abc' AND n > 12")
    assert a == "SELECT * FROM t WHERE id IN (?…) AND name = ? AND n > ?"


def test_timed_counts_sync_and_async():
    loadlog.reset()

    @loadlog.timed("t_sync")
    def f():
        return 3

    @loadlog.timed("t_async")
    async def g():
        await asyncio.sleep(0.01)
        return 4

    assert f() == 3 and asyncio.run(g()) == 4
    row = loadlog.sample()
    ops = row["extra"]["ops"]
    assert ops["t_sync"][0] == 1 and ops["t_async"][0] == 1 and ops["t_async"][1] >= 9


def test_pending_is_capped_in_memory_during_rest():
    loadlog.reset()
    for i in range(loadlog.PENDING_MAX + 50):
        loadlog._pending.append(_row(i))  # noqa: SLF001
    assert len(loadlog.pending_rows()) == loadlog.PENDING_MAX


def test_feed_merges_file_and_memory(client):
    loadlog.reset()
    loadlog.Store(loadlog._path()).add([_row(1000), _row(1001)], keep_days=100000)  # noqa: SLF001
    loadlog._pending.append(_row(1002))  # noqa: SLF001
    r = loadlog.feed(1000, 10)
    assert [x["t"] for x in r["samples"]] == [1001, 1002] and r["latest"] == 1002 and not r["has_more"]


def test_summary_has_daily_ops_slow_and_cost(tmp_path):
    s = loadlog.Store(tmp_path / "l.sqlite3")
    now = int(time.time())
    s.add([_row(now - 60 * i, {"ops": {"fetch": [2, 300.0, 200.0]}, "slow": [["SELECT ?", 5, 40.0, 20.0]], "fn": {"saved": 3}}, self_ms=2.0, hook_ms=1.0) for i in range(10)], keep_days=30)
    sm = loadlog.summarize(s, now=now)
    assert sm["ops"][0]["name"] == "fetch" and sm["ops"][0]["n"] == 20
    assert sm["slow"][0]["n"] == 50 and sm["funnel"]["saved"] == 30
    assert sm["daily"] and sm["cost"]["self_ms_avg"] == 2.0
    assert sm["series"]


def test_fetch_is_paused_by_default_when_following(client, monkeypatch):
    assert settings.load()["peer"]["stop_own_fetch"] is True      # 既定は止める
    assert peer.fetch_paused() is False      # つないでいなければ止めない（従来どおり）
    monkeypatch.setattr(peer, "enabled", lambda: True)
    assert peer.fetch_paused() is True
    cfg = settings.load()
    cfg["peer"]["stop_own_fetch"] = False
    settings.save(cfg)
    assert peer.fetch_paused() is False      # 設定で自分の取得も続けられる


@pytest.mark.parametrize("paused", [True, False])
def test_news_loop_skips_fetch_only_when_paused(client, monkeypatch, paused):
    calls: list = []

    async def fake_refresh(**kw):
        calls.append(kw)
        return {"started": True, "new": 0, "failed": 0}

    real_sleep = asyncio.sleep

    async def fake_sleep(s):
        if s:      # 1 巡したあとの待ちで止める
            raise asyncio.CancelledError
        await real_sleep(0)

    async def none(*a, **k):
        return []

    monkeypatch.setenv("NEWSHUB_AUTO", "1")
    monkeypatch.setattr(service, "refresh", fake_refresh)
    monkeypatch.setattr(service, "due_keys", lambda *a, **k: ["k"])
    monkeypatch.setattr(service, "FIRST_DELAY_SECONDS", 0)
    monkeypatch.setattr(peer, "fetch_paused", lambda: paused)
    monkeypatch.setattr(service.connectors, "run_due", none)
    import qnapnewshub.digest as digest

    monkeypatch.setattr(digest, "run_due", none)
    monkeypatch.setattr(service.asyncio, "sleep", fake_sleep)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(service.news_loop())
    assert (len(calls) == 0) == paused


def _seed_graph():
    with news_db.session() as db:
        es = [Entity(key=f"k{i}", name=f"n{i}", type="software") for i in range(3)]
        db.add_all(es)
        db.flush()
        db.add_all([Relationship(subject_id=es[0].id, object_id=es[1].id, type="uses", status="extracted", confidence=0.9),
                    Relationship(subject_id=es[1].id, object_id=es[2].id, type="uses", status="extracted", confidence=0.9, sensitivity="confidential")])
        db.commit()


def test_rels_only_when_named_and_sensitivity_filtered(client):
    _seed_graph()
    with news_db.session() as db:
        assert {c["kind"] for c in changes.feed(db)["changes"]} == {"entities"}      # 既定（ControlDeck）の形は変えない
        pub = changes.feed(db, kinds=["rels"], sens=frozenset({"public"}))["changes"]
        every = changes.feed(db, kinds=["rels"])["changes"]
    assert len(pub) == 1 and len(every) == 2
    assert {"subject_id", "object_id", "type", "confidence", "sensitivity"} <= set(every[0]["data"])


def test_rels_are_seeded_for_a_db_from_an_older_version(client):
    from sqlalchemy import text

    _seed_graph()
    with news_db.engine().begin() as conn:
        conn.execute(text("DELETE FROM change_log WHERE kind = 'rels'"))      # 辺の記録が無かった版の DB
        changes.install(conn)
        assert conn.execute(text("SELECT COUNT(*) FROM change_log WHERE kind = 'rels'")).scalar() == 2
        conn.execute(text("DELETE FROM relationships WHERE type = 'uses' AND confidence > 0"))
    with news_db.session() as db:
        ch = changes.feed(db, kinds=["rels"])["changes"]
    assert {c["op"] for c in ch} == {"delete"}      # 消えた辺は墓標で伝わる
