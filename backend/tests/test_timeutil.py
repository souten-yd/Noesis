"""時刻の扱いの共通（qnapnewshub.timeutil）。

目的と根拠: `_now`・`_iso` の同じ関数が 20 か所以上に重複し、時間帯の付いた時刻と付いていない時刻が混ざっていた
（2026-12-01 の重複の点検）。とくに translate・jobs の `_iso` は、時間帯のある値に UTC の札を貼り替えるだけで、
日本時間の値を渡すと 9 時間ずれた文字になった。1 か所にまとめ、どの時間帯でも UTC へ直して書く。
"""
from datetime import datetime, timedelta, timezone

from qnapnewshub import auth, db, diagnostics, jobs, translate, timeutil

JST = timezone(timedelta(hours=9))


def test_iso_converts_other_zones_to_utc():
    assert timeutil.iso(datetime(2026, 12, 1, 9, 0, tzinfo=JST)) == "2026-12-01T00:00:00Z"
    assert timeutil.iso(datetime(2026, 12, 1, 0, 0)) == "2026-12-01T00:00:00Z"            # 時間帯なしは UTC
    assert timeutil.iso(None) == "" and timeutil.iso("2026-01-01T00:00:00Z") == "2026-01-01T00:00:00Z"


def test_old_helpers_are_the_shared_ones():
    assert translate._iso is timeutil.iso and jobs._iso is timeutil.iso and auth._iso is timeutil.iso  # noqa: SLF001
    assert diagnostics._iso is timeutil.iso  # noqa: SLF001
    assert jobs._now is timeutil.utcnow_naive and db.utcnow is timeutil.utcnow  # noqa: SLF001
    assert translate._iso(datetime(2026, 12, 1, 9, 0, tzinfo=JST)) == "2026-12-01T00:00:00Z"  # noqa: SLF001  以前は 09:00:00Z


def test_now_forms():
    assert timeutil.utcnow().tzinfo is timezone.utc
    assert timeutil.utcnow_naive().tzinfo is None
    assert abs((timeutil.utcnow().replace(tzinfo=None) - timeutil.utcnow_naive()).total_seconds()) < 2
    assert timeutil.now_iso().endswith("Z") and len(timeutil.now_iso()) == 20
