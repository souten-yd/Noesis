"""取得先の設定の読み込みと保存（2026-12-02）。

本番で、RSS 868 件の中の http の URL 2 件のために、設定全体が既定（RSS 2 件）へ戻り、しかも黙っていた。
その 2 件が同期で QNAP にも配られた。ファイルから読むときは誤りの項目だけを飛ばして理由を残し、
画面から保存するときは従来どおり 1 件でも誤りなら断る。
"""
from __future__ import annotations

import json

import pytest

from noesis import sources


def _write(cfg: dict) -> None:
    path = sources._path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")


def test_one_bad_feed_does_not_drop_the_whole_config(isolated_data):
    feeds = [{"name": f"Feed {i}", "url": f"https://example{i}.com/rss"} for i in range(50)]
    feeds.insert(10, {"name": "CNN Top", "url": "http://rss.cnn.com/rss/edition.rss"})
    _write({**sources.DEFAULT_CONFIG, "rss": feeds, "github": ["octo/one", "bad repo name"]})
    cfg = sources._load_config()
    assert len(cfg["rss"]) == 50                       # 誤りの 1 件だけを飛ばす（既定の 2 件へ戻さない）
    assert cfg["github"] == ["octo/one"]
    problems = sources.LOAD_PROBLEMS
    assert len(problems["skipped"]) == 2 and any("http" in p for p in problems["skipped"]) and problems["error"] == ""


def test_saving_from_the_screen_still_refuses_a_bad_entry(isolated_data):
    with pytest.raises(sources.ConfigError):
        sources.save_config({**sources.DEFAULT_CONFIG, "rss": [{"name": "x", "url": "http://example.com/rss"}]})


def test_a_broken_file_is_reported_not_silent(isolated_data):
    path = sources._path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{ broken", encoding="utf-8")
    cfg = sources._load_config()
    assert cfg["rss"] == sources.normalize(sources.DEFAULT_CONFIG)["rss"]
    assert sources.LOAD_PROBLEMS["error"]               # 既定へ戻したことと理由を status・診断へ出す
