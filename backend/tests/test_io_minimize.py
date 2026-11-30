"""QNAP の読み書きの最小化（settings の選択制のまとめ書き・読み込みのメモリ化・書き込みの測り・停止時の書き出し）の試験。

目的: ①設定ファイルなど頻繁に読む小さなファイルを、変わらないあいだはメモリから返す（読み込みの回数が呼び出しの回数に比例しない。変えたら必ず新しい値が見える）
②まとめ書きの間隔は選択制（既定 1 時間）で、選択肢にない古い値は近い選択肢へ寄る。溜まった量が上限を超えたら間隔を待たずに書く
③未書き出しの量と最後に書いた時刻が状態に出る ④停止（SIGTERM の経路 = writer.shutdown）で、積んだ負荷の点も書き切る ⑤1 時間あたりの書き込み・読み込みの量と回数が集計できる。
根拠: 2026-11-30 利用者「QNAP では読み書きを最小に。まとめ書きの間隔は選択制（既定 1 時間）＋溜まった量の上限」。
測り（前後の読み込み回数）: 計測は test_settings_reads_collapse が数える（以前は呼び出しごとに 1 回の読み込み、いまは変更ごとに 1 回）。
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

from qnapnewshub import channels, filecache, loadlog, settings, sources, writer
from qnapnewshub.config import data_dir
from qnapnewshub.sources import ConfigError


@pytest.fixture()
def read_counter(monkeypatch):
    """Path.read_text のうち、設定ファイル（news/*.json・hub.json）を読んだ回数。"""
    real = Path.read_text
    box = {"n": 0}

    def counting(self, *a, **kw):
        if self.name.endswith(".json") and str(self).startswith(str(data_dir())):
            box["n"] += 1
        return real(self, *a, **kw)

    monkeypatch.setattr(Path, "read_text", counting)
    filecache.drop()
    return box


def test_settings_reads_collapse(read_counter):
    """1,000 回の settings.load() が、ファイルの読み込み 1 回で済む（以前は 1,000 回）。channels・sources も同じ。"""
    settings.save({})
    filecache.drop()
    read_counter["n"] = 0
    for _ in range(2):      # 初回の読み（取得先は初回に既定を書き戻すので 2 回目まで）
        settings.load()
        channels.load()
        sources.load_config()
    warm = read_counter["n"]
    assert 3 <= warm <= 4
    for _ in range(1000):
        settings.load()
        channels.load()
        sources.load_config()
    assert read_counter["n"] == warm      # 1,000 回呼んでも、読み込みは増えない（以前は 3,000 回）
    assert filecache.stats()["hits"] >= 2990


def test_change_is_seen_and_copies_are_independent(read_counter):
    settings.save({})
    cfg = settings.load()
    cfg["storage"]["flush_minutes"] = 5      # 返った値を書き換えても、覚えている値は変わらない
    assert settings.load()["storage"]["flush_minutes"] == settings.FLUSH_DEFAULT
    settings.save({"storage": {"flush_minutes": 15}})      # 書いた直後から新しい値
    assert settings.load()["storage"]["flush_minutes"] == 15
    # 外からの書き換え（取り込み・手編集）も、ファイルの状態が変われば次の呼びで読み直す
    path = data_dir() / "news" / "settings.json"
    other = json.loads(path.read_text())
    other["storage"]["flush_minutes"] = 360
    tmp = path.with_suffix(".x")
    tmp.write_text(json.dumps(other))
    os.replace(tmp, path)
    assert settings.load()["storage"]["flush_minutes"] == 360


def test_missing_and_broken_file_fall_back_and_recover():
    path = data_dir() / "news" / "settings.json"
    assert not path.exists()
    assert settings.load()["storage"]["flush_minutes"] == 60      # 無いことも覚える。既定は 1 時間
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{ 壊れた")
    assert settings.load()["storage"]["flush_minutes"] == 60
    path.write_text(json.dumps({"storage": {"flush_minutes": 15}}))
    assert settings.load()["storage"]["flush_minutes"] == 15


@pytest.mark.parametrize(("given", "want"), [(5, 5), (15, 15), (60, 60), (360, 360), (1, 5), (30, 30), (45, 60), (100, 60), (200, 180), (1100, 1440), (1440, 1440)])
def test_flush_minutes_snap_to_choices(given, want):
    assert settings.normalize({"storage": {"flush_minutes": given}})["storage"]["flush_minutes"] == want
    assert want in settings.FLUSH_CHOICES


def test_flush_minutes_garbage_is_rejected():
    for bad in (0, 1441, "x", None):
        with pytest.raises(ConfigError):
            settings.normalize({"storage": {"flush_minutes": bad}})


def test_coordinator_config_follows_settings():
    settings.save({"storage": {"flush_minutes": 360, "max_items": 200, "max_mb": 32}})
    cfg = writer.get().config()
    assert cfg["flush_seconds"] == 360 * 60 and cfg["max_items"] == 200 and cfg["max_bytes"] == 32 * 1024 * 1024


def test_status_shows_unsaved_and_last_flush():
    settings.save({"storage": {"flush_minutes": 60}})
    coord = writer.get()
    st = coord.status()
    assert st["unsaved"]["total"] == 0 and st["last_flush_at"] is None and st["next_flush_at"] is None and st["interval_minutes"] == 60
    for k in ("a", "b", "c"):
        coord.stage_state(k, lambda: None)
    st = coord.status()
    assert st["unsaved"]["total"] == 3 and st["unsaved"]["bytes"] > 0 and st["next_flush_at"]
    coord.flush("manual")
    st = coord.status()
    assert st["unsaved"]["total"] == 0 and st["unsaved"]["bytes"] == 0 and st["last_flush_at"] and st["last_flush_reason"] == "manual"


def test_shutdown_writes_staged_load_samples():
    """停止（lifespan → writer.shutdown）で、積んだ負荷の点がファイルへ書かれる。まとめ書きの間隔を待たない。"""
    settings.save({"storage": {"flush_minutes": 1440}})
    loadlog.reset()
    now = int(time.time())
    loadlog.sample(now=now - 60)
    loadlog.sample(now=now)
    loadlog.stage()
    store = loadlog.own_store()
    assert store.count() == 0      # まだ書いていない
    writer.get().shutdown()
    assert store.count() == 2


def test_size_limit_flushes_before_interval():
    """間隔が 24 時間でも、件数の上限を超えたら書く（溜まった量の上限）。"""
    settings.save({"storage": {"flush_minutes": 1440, "max_items": 10}})
    coord = writer.get()
    wrote: list[int] = []
    for i in range(12):
        coord.stage_state(f"k{i}", lambda i=i: wrote.append(i))
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and not wrote:
        time.sleep(0.05)
    assert wrote


def test_io_hourly_totals_and_average(tmp_path):
    s = loadlog.Store(tmp_path / "l.sqlite3")
    now = 1_800_003_600
    rows = []
    for i in range(120):      # 2 時間（1 分 1 点）。書き込みは 1 点 1,000 バイト・2 回。まとめ書きは 60 分に 1 回
        t = now - 7200 + 60 * (i + 1)
        rows.append({**{c: 0 for c in loadlog.COLS}, "t": t, "io_wb": 1000, "io_wc": 2, "io_rb": 10, "io_rc": 1, "disk_wb": 4096, "disk_wio": 1,
                     "extra": {"ops": {"flush": [1, 50.0, 50.0]}} if i % 60 == 0 else {}})
    s.add(rows, now=now)
    io = loadlog.io_hourly(s, hours=3, now=now)
    assert io["last_hour"]["process"]["write_bytes"] == 60_000      # t > now - 3600 の 60 点
    assert io["measured_hours"] == 2.0
    assert io["avg_per_hour"]["process"]["write_bytes"] == 60_000 and io["avg_per_hour"]["process"]["write_calls"] == 120
    assert io["avg_per_hour"]["disk"]["write_bytes"] == 60 * 4096 and io["avg_per_hour"]["flushes"] == 1.0
    assert sum(h["flushes"] for h in io["hours"]) == 2
    assert loadlog.summarize(s, hours=3, now=now)["io"]["avg_per_hour"] == io["avg_per_hour"]


def test_flush_is_counted_as_an_op():
    """まとめ書きが処理の印（flush）として数えられ、1 時間あたりの回数の元になる。空のまとめ書きは数えない。"""
    loadlog.reset()
    coord = writer.get()
    coord.flush("manual")      # 空
    coord.stage_state("t", lambda: None)
    coord.flush("manual")
    row = loadlog.sample()
    assert (row["extra"].get("ops") or {}).get("flush", [0])[0] == 1
