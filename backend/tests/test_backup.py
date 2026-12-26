"""目的: 世代のバックアップ（backup.py）が、整合した写しを作り・世代を整理し・戻せ・戻す試験が通り・休止中と未設定では動かないことの試験。
根拠: 2026-12-04 利用者の依頼（掲示板・つまずきの台帳・スキルの台帳の正本＝金庫にする前提。同期は消去・壊れた書き込みもそのまま写すので世代の写しが要る）。ARCHITECTURE 9 章。
  - WAL に未反映の書き込みも写しに入る（ファイルのコピーでは落ちる）。写しは quick_check を通る。
  - 日ごと・週ごとの世代を残し古いものを消す（他の機械の世代は消さない）。戻す前に今の状態を 1 世代残す。
外への通信はしない。データ・置き場は一時のフォルダだけ。
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from noesis import backup, config, db, diagnostics, migration, rest, settings, writer
from noesis.db import NewsItem
from tests.test_migration import populate


def set_dest(tmp_path: Path, **extra) -> Path:
    dest = tmp_path / "other-disk"
    backup.save({"dir": str(dest), **extra})
    return dest


def item_count() -> int:
    con = sqlite3.connect(config.data_dir() / "news" / "news.sqlite3")
    try:
        return con.execute("SELECT COUNT(*) FROM news_items").fetchone()[0]
    finally:
        con.close()


def test_unconfigured_makes_nothing_and_diagnostics_warns(tmp_path):
    populate()
    assert backup.run() == {"ok": False, "skipped": "unconfigured"}
    assert backup.tick(datetime(2026, 12, 4, 12, 0)) == {}
    texts = [p["text"] for p in backup.problems(backup.diagnostics_section())]
    assert any("未設定" in t for t in texts)
    assert not list(tmp_path.glob("**/*.tar.gz"))


def test_dir_must_be_outside_data_dir(tmp_path):
    populate()
    for bad in (str(config.data_dir() / "x"), str(config.data_dir()), str(config.data_dir().parent), "relative/dir"):
        with pytest.raises(backup.BackupError):
            backup.save({"dir": bad})


def test_wal_unflushed_rows_are_in_the_copy(tmp_path):
    """別の接続が WAL にだけ持つ書き込み（本体のファイルには未反映）が、写しに入る。"""
    populate()
    set_dest(tmp_path)
    holder = sqlite3.connect(config.data_dir() / "news" / "news.sqlite3")      # 読みの接続を開いたままにすると WAL が checkpoint されず残る
    holder.execute("SELECT COUNT(*) FROM news_items").fetchone()
    with db.session() as s_:
        s_.add(NewsItem(kind="news", source="s", source_key="k2", title="wal-only", url="https://example.com/w", published_at=db.utcnow()))
        s_.commit()
    wal = config.data_dir() / "news" / "news.sqlite3-wal"
    assert wal.exists() and wal.stat().st_size > 0
    n = item_count()
    raw = sqlite3.connect(f"file:{config.data_dir() / 'news' / 'news.sqlite3'}?immutable=1", uri=True)      # ファイルだけを写した場合（WAL を無視）
    assert raw.execute("SELECT COUNT(*) FROM sqlite_master WHERE name = 'news_items'").fetchone()[0] == 0      # 本体のファイルだけでは、記事の表すら無い
    raw.close()
    out = backup.run(user=True, flush=False)
    holder.close()
    assert out["ok"], out
    folder = tmp_path / "other-disk" / backup.FOLDER
    gen = backup.generations(folder)[0]["path"]
    info = migration.inspect(gen, workdir=tmp_path / "w")
    assert info["tables"]["news/news.sqlite3"]["news_items"] == n
    assert oct((folder / gen.name).stat().st_mode & 0o777) == "0o600"


def test_run_flushes_writer_buffer(tmp_path):
    populate()
    set_dest(tmp_path)
    before = item_count()
    out = backup.run(user=True)      # flush=True: Write Coordinator のバッファを保存してから写す
    assert out["ok"]
    assert out["generations"] == 1 and out["size"] > 0
    assert before >= 1


def test_corrupt_copy_is_not_kept(tmp_path, monkeypatch):
    populate()
    dest = set_dest(tmp_path)

    def boom(*a, **k):
        raise migration.MigrationError("写しの整合の検査に通りません")

    monkeypatch.setattr(migration, "export_archive", boom)
    out = backup.run(user=True, flush=False)
    assert not out["ok"]
    assert not list(dest.glob("**/*.tar.gz")) and not (dest / backup.FOLDER / backup.WORK).exists()
    sec = backup.diagnostics_section()
    assert sec["last_ok"] is False
    assert any(p["level"] == "error" for p in backup.problems(sec))


def _gen(name_day: datetime, sid: str, kind: str = "gen") -> dict:
    return {"name": f"{kind}-{name_day:%Y%m%d-%H%M%S}-{sid}.tar.gz", "kind": kind, "at": name_day, "source": sid, "size": 1, "path": None}


def test_prune_keeps_daily_and_weekly():
    base = datetime(2026, 12, 4, 3, 30)
    gens = [_gen(base - timedelta(days=i), "aaaaaa") for i in range(60)]      # 毎日 60 日分（新しい順）
    gone = {g["name"] for g in backup.to_prune(gens, 7, 4)}
    kept = [g for g in gens if g["name"] not in gone]
    assert len(kept) <= 11 and gens[0] in kept
    assert all(g in kept for g in gens[:7])      # 直近 7 日は全部
    weeks = {g["at"].isocalendar()[:2] for g in kept}
    assert len(weeks) >= 4
    assert gens[59] not in kept


def test_prune_keeps_latest_pre_only_three():
    base = datetime(2026, 12, 4, 3, 30)
    pres = [_gen(base - timedelta(hours=i), "aaaaaa", "pre") for i in range(6)]
    gone = backup.to_prune(pres + [_gen(base, "aaaaaa")], 7, 4)
    assert len(gone) == 3


def test_run_prunes_only_own_generations(tmp_path):
    populate()
    dest = set_dest(tmp_path, daily_keep=2, weekly_keep=0)
    folder = dest / backup.FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    other = folder / "gen-20200101-000000-ffffff.tar.gz"
    other.write_bytes(b"other machine")
    for day in range(1, 5):
        assert backup.run(user=True, flush=False, now=datetime(2026, 12, day, 3, 30))["ok"]
    mine = [g for g in backup.generations(folder, backup.load()["source_id"]) if g["kind"] == "gen"]
    assert len(mine) == 2 and other.exists()
    assert backup.state()["generations"] == 2


def test_due_logic():
    cfg = {"time": "03:30"}
    assert not backup.due(datetime(2026, 12, 4, 3, 0), cfg, {})
    assert backup.due(datetime(2026, 12, 4, 3, 31), cfg, {})
    assert not backup.due(datetime(2026, 12, 4, 9, 0), cfg, {"last_success_day": "2026-12-04"})
    assert backup.due(datetime(2026, 12, 5, 3, 31), cfg, {"last_success_day": "2026-12-04"})


def test_tick_skips_during_rest_and_runs_after(tmp_path, monkeypatch):
    populate()
    set_dest(tmp_path)
    settings.save({"rest": {"enabled": True, "start": "01:00", "end": "06:00", "mode": "stop_all"}})
    rest.invalidate()
    monkeypatch.setattr(rest, "now", lambda: datetime(2026, 12, 4, 4, 0))
    assert rest.active()
    assert backup.tick(datetime(2026, 12, 4, 4, 0)) == {}
    assert backup.run() == {"ok": False, "skipped": "rest"}
    assert not list((tmp_path / "other-disk").glob("**/*.tar.gz"))
    monkeypatch.setattr(rest, "now", lambda: datetime(2026, 12, 4, 7, 0))
    rest.invalidate()
    out = backup.tick(datetime(2026, 12, 4, 7, 0))
    assert out["backup"]["ok"]
    assert out["test"]["ok"]      # 同じ巡回で、その月の戻す試験も 1 回
    assert backup.tick(datetime(2026, 12, 4, 7, 1)) == {}      # 今日は済み・今月の試験も済み


def test_restore_test_counts_and_monthly(tmp_path):
    populate()
    set_dest(tmp_path)
    assert backup.run(user=True, flush=False)["ok"]
    res = backup.restore_test(now=datetime(2026, 12, 4))
    assert res["ok"] and res["counts"]["articles"] >= 1
    assert backup.state()["test"]["month"] == "2026-12"
    assert not (tmp_path / "other-disk" / backup.FOLDER / backup.WORK).exists()
    nxt = backup.tick(datetime(2027, 1, 5, 12, 0))
    assert "test" in nxt      # 月が変われば、成功済みの世代を試す
    assert item_count() >= 1      # 本番は触っていない


def test_restore_test_detects_damage(tmp_path):
    populate()
    dest = set_dest(tmp_path)
    assert backup.run(user=True, flush=False)["ok"]
    gen = backup.generations(dest / backup.FOLDER)[0]["path"]
    raw = bytearray(gen.read_bytes())
    raw[len(raw) // 2] ^= 0xFF
    gen.write_bytes(bytes(raw))
    res = backup.restore_test()
    assert not res["ok"]
    assert any("戻す試験に失敗" in p["text"] for p in backup.problems(backup.diagnostics_section()))


def test_restore_makes_pre_generation_and_stages(tmp_path, monkeypatch):
    populate()
    dest = set_dest(tmp_path)
    assert backup.run(user=True, flush=False)["ok"]
    gen = backup.generations(dest / backup.FOLDER)[0]
    with db.session() as s:      # 戻したい世代より後の変更（戻すと消える）
        s.add(NewsItem(kind="news", source="s", source_key="later", title="後で足した", url="https://example.com/b", published_at=db.utcnow()))
        s.commit()
    after = item_count()
    out = backup.restore(gen["name"], flush=False)
    assert out["pre"].startswith("pre-")
    assert (dest / backup.FOLDER / out["pre"]).is_file()
    assert migration.pending_info() is not None
    writer.forget_all()
    db.forget_engines()
    result = migration.apply_pending()      # 次の起動の最初の適用
    assert result["ok"]
    assert item_count() == after - 1
    pre_info = migration.inspect(dest / backup.FOLDER / out["pre"], workdir=tmp_path / "w")      # 戻す前の状態も世代に残っている
    assert pre_info["tables"]["news/news.sqlite3"]["news_items"] == after


def test_restore_rejects_bad_name(tmp_path):
    populate()
    set_dest(tmp_path)
    for bad in ("../x.tar.gz", "gen-1.tar.gz", "gen-20260101-000000-aaaaaa.tar.gz"):
        with pytest.raises(backup.BackupError):
            backup.restore(bad, flush=False)


def test_two_machines_share_a_folder(tmp_path):
    """正本と写しが同じ置き場へ取っても、互いの世代を消さず壊さない。"""
    populate()
    dest = set_dest(tmp_path, daily_keep=1, weekly_keep=0)
    assert backup.run(user=True, flush=False, now=datetime(2026, 12, 1, 3, 30))["ok"]
    first = backup.load()["source_id"]
    (tmp_path / "data" / backup.CONFIG_FILE).unlink()
    from noesis import filecache

    filecache.drop()
    backup.save({"dir": str(dest), "daily_keep": 1, "weekly_keep": 0})      # 別の機械（別の source_id）
    assert backup.load()["source_id"] != first
    for day in (2, 3):
        assert backup.run(user=True, flush=False, now=datetime(2026, 12, day, 3, 30))["ok"]
    folder = dest / backup.FOLDER
    assert len(backup.generations(folder, first)) == 1
    assert len(backup.generations(folder, backup.load()["source_id"])) == 1


def test_diagnostics_in_build_and_stale(tmp_path):
    populate()
    set_dest(tmp_path)
    backup.run(user=True, flush=False)
    sec = backup.diagnostics_section()
    assert sec["last_ok"] and sec["generations"] == 1 and sec["last_size"] > 0
    later = backup.diagnostics_section(now=datetime.fromisoformat(sec["last_success"].replace("Z", "+00:00")) + timedelta(days=3))
    assert any("日以上たっています" in p["text"] for p in backup.problems(later))
    with db.session() as s:
        assert "backup" in diagnostics.build(s)


def test_api_admin_only_and_flow(tmp_path, anon_client, client):
    from tests.conftest import CSRF_HEADERS

    dest = tmp_path / "other-disk"
    assert client.put("/api/v1/backup/config", json={"dir": str(config.data_dir() / "x")}, headers=CSRF_HEADERS).status_code == 422
    r = client.put("/api/v1/backup/config", json={"dir": str(dest)}, headers=CSRF_HEADERS)
    assert r.status_code == 200 and "source_id" not in r.json()
    assert client.post("/api/v1/backup/run", headers=CSRF_HEADERS).status_code == 200
    listing = client.get("/api/v1/backup").json()
    assert len(listing["generations"]) == 1 and listing["diagnostics"]["last_ok"]
    assert listing["dir"] == backup.load()["dir"] != ""      # 画面がいまの置き場を出せる
    assert client.post("/api/v1/backup/restore-test", headers=CSRF_HEADERS).status_code == 200
    assert client.post("/api/v1/backup/restore", json={"name": "../x"}, headers=CSRF_HEADERS).status_code == 422
    client.cookies.clear()
    assert client.get("/api/v1/backup").status_code in (401, 403)
