"""QNAP の書き込み・メモリの設定の試験（2026-12-02 QNAP 正本の診断: 書き込み 1 時間 256MB〜2.1GB・常駐 2.06GB）。

目的: ①QNAP だけ SQLite のページのキャッシュを小さくする（接続ごとに持つので 256MB だと常駐が膨らむ）②QNAP は checkpoint をまとめ書きのたびにはしない
（WAL が大きい・時間がたつ・停止のときだけ。ページの書き直しをまとめて本体の書き込みを減らす）③中身の変わらない状態ファイルは書き直さない。
根拠: 利用者の必須の決まり「QNAP の Noesis は読み書き最小・環境はメモリに」。外への通信なし。
"""
from __future__ import annotations

import os

from noesis import db as news_db
from noesis import store, writer


def test_sqlite_cache_is_small_on_qnap_only(monkeypatch):
    monkeypatch.delenv("NOESIS_SQLITE_CACHE_MB", raising=False)
    monkeypatch.setenv("NOESIS_INSTALL", "")
    monkeypatch.delenv("QNAP_QPKG", raising=False)
    assert news_db._cache_kb() == 256 * 1024
    monkeypatch.setenv("QNAP_QPKG", "Noesis")
    assert news_db._cache_kb() == news_db.QNAP_CACHE_MB * 1024
    monkeypatch.setenv("NOESIS_SQLITE_CACHE_MB", "64")      # 環境変数があれば QNAP でもそれが勝つ
    assert news_db._cache_kb() == 64 * 1024


def test_qnap_skips_checkpoint_until_wal_is_large_or_old_or_stopping(client, monkeypatch):
    coord = writer.get()
    from tests.test_analytics import mk

    store.stage_items([mk(i) for i in range(5)])
    monkeypatch.setenv("QNAP_QPKG", "Noesis")
    info = coord.flush("t")
    assert info["ok"] and "skipped" in info["checkpoint"]      # 小さい WAL・起動から間もない: しない
    assert coord._checkpoint(force=True).get("passive") is not None      # 停止（force）は必ずする
    coord._last_ckpt -= writer.QNAP_CKPT_MAX_SECONDS + 1      # 時間がたてばする
    store.stage_items([mk(i) for i in range(10, 13)])
    assert coord.flush("t")["checkpoint"].get("passive") is not None
    monkeypatch.delenv("QNAP_QPKG")
    monkeypatch.setenv("NOESIS_INSTALL", "")
    store.stage_items([mk(i) for i in range(20, 23)])
    assert coord.flush("t")["checkpoint"].get("passive") is not None      # QNAP でなければ毎回


def test_write_file_skips_identical_content(client):
    path = news_db.path().parent / "same.json"
    writer.write_file(path, '{"a": 1}', name="t")
    first = os.stat(path).st_ino
    old = os.stat(path).st_mtime_ns
    writer.write_file(path, '{"a": 1}', name="t")
    assert os.stat(path).st_ino == first and os.stat(path).st_mtime_ns == old      # 書き直していない
    writer.write_file(path, '{"a": 2}', name="t")
    assert path.read_text() == '{"a": 2}'
