"""目的: 話題のランキングの分野の覚えは、設定が変わらない間は要求をまたいで残る。
根拠: 2026-12-25 の計測で、events/ranking が毎回 1,200 件の記事の分野を決め直していた（station.load が毎回写しを返すのに、同じ物かで比べて覚えを捨てていた）。
"""
from __future__ import annotations

from noesis import ranking


def test_field_memo_survives_while_settings_do_not_change():
    """目的: 設定が同じなら覚えを捨てない。根拠: 上の冒頭。"""
    ranking._memo.update(cfg=None, fields={})  # noqa: SLF001 - 前の試験の覚えを持ち込まない
    ranking._classifier()  # noqa: SLF001
    ranking._memo["fields"][(1, 2)] = "x"  # noqa: SLF001
    ranking._classifier()  # noqa: SLF001
    assert ranking._memo["fields"] == {(1, 2): "x"}  # noqa: SLF001
    ranking._memo.update(cfg=None, fields={})  # noqa: SLF001
