"""時刻の扱いを 1 か所に（重複の整理・2026-12-01）。

決まり:
- 内部の時刻は UTC。「時間帯の付いた時刻」（aware）は utcnow()、DB の列に入れる「時間帯なしの UTC」（naive）は utcnow_naive()。
- 画面・API・ファイルへ出す文字は iso() / now_iso() の `YYYY-MM-DDTHH:MM:SSZ`。
- iso() は、時間帯なしの値は UTC とみなし、時間帯のある値は UTC へ直してから書く（他の時間帯の値に Z を付けて日付がずれるのを防ぐ）。
"""
from __future__ import annotations

from datetime import datetime, timezone

UTC = timezone.utc
ISO_Z = "%Y-%m-%dT%H:%M:%SZ"


def utcnow() -> datetime:
    """いまの UTC（時間帯つき）。"""
    return datetime.now(UTC)


def utcnow_naive() -> datetime:
    """いまの UTC（時間帯なし。SQLite の列は時間帯を持たないので、DB と比べる値はこれ）。"""
    return datetime.now(UTC).replace(tzinfo=None)


def iso(value: datetime | str | None) -> str:
    """`YYYY-MM-DDTHH:MM:SSZ`。None は空、文字はそのまま、時間帯なしは UTC とみなす。"""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if value.tzinfo is not None:
        value = value.astimezone(UTC)
    return value.strftime(ISO_Z)


def now_iso() -> str:
    """いまの UTC を `YYYY-MM-DDTHH:MM:SSZ` で。"""
    return datetime.now(UTC).strftime(ISO_Z)
