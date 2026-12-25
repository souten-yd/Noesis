"""目的: 画面の上の知らせ（/diagnostics/notice）は、診断の画面の全部（/diagnostics）を作らずに、知らせに要る検査だけを行う。それでも知らせの中身は同じ。
根拠: 2026-12-25 の計測で、notice が SQL 78 本・0.55 秒。全部の画面が定期的に呼ぶ。軽い方の組み立てに項目を足し忘れると、知らせが黙って消える。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from noesis import db as news_db
from noesis import diagnostics, llm
from noesis.db import NewsFetchLog


class _Seen(dict):
    """読まれたキーの道を記録する dict。"""

    def __init__(self, data, path, seen):
        super().__init__({k: _Seen(v, (*path, k), seen) if isinstance(v, dict) else v for k, v in data.items()})
        self._path, self._seen = path, seen

    def __getitem__(self, key):
        self._seen.add((*self._path, key))
        return super().__getitem__(key)

    def get(self, key, default=None):
        self._seen.add((*self._path, key))
        return super().get(key, default)


def _fill(db) -> None:
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    for i in range(4):
        db.add(NewsFetchLog(source_key="rss:https://example.com/feed", at=now - timedelta(minutes=10 * i), ok=False, status=500, count=0, new=0, skipped="", error="HTTP 500"))
    db.commit()


def _has(section: dict, path: tuple) -> bool:
    for key in path:
        if not isinstance(section, dict) or key not in section:
            return False
        section = section[key]
    return True


def test_notice_section_gives_the_same_problems_as_full_build(monkeypatch):
    """目的: 軽い組み立てと診断の全部で、知らせの一覧が同じ。problems が読んだ項目は、軽い組み立てにもある。根拠: 上の冒頭。"""
    monkeypatch.setattr(llm, "key_is_set", lambda: False)
    with news_db.session() as db:
        _fill(db)
        full = diagnostics.build(db)
        brief = diagnostics.notice_section(db)
    seen: set = set()
    expected = diagnostics.problems(_Seen(full, (), seen))
    assert diagnostics.problems(brief) == expected
    missing = sorted(p for p in seen if _has(full, p) and not _has(brief, p))
    assert not missing, f"知らせが読むのに軽い組み立てに無い項目: {missing}"


def test_notice_does_not_build_the_whole_diagnostics(monkeypatch):
    """目的: notice は診断の全部（build）を呼ばない。根拠: 上の冒頭。"""
    monkeypatch.setattr(diagnostics, "build", lambda db: (_ for _ in ()).throw(AssertionError("build を呼んだ")))
    diagnostics.forget_notice()
    with news_db.session() as db:
        out = diagnostics.notice(db)
    assert set(out) == {"message", "level", "count", "items"}
