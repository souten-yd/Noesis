"""目的: 利用者ごとの画面の作り `ui`（エキスパートモード `expert`・移動の仕方 `nav_style`）の既定・検査・保存・利用者ごとの分け方の試験。

根拠: docs/UI-REDESIGN.md 2.3「エキスパートは利用者ごとに覚える」・7 章 1「nav_style は menu｜tabs・既定は menu」（2026-12-01 利用者の決定）。
守ること: (1) 既定は expert=False・nav_style="menu"。(2) 範囲外の nav_style は 422。(3) 利用者ごと。
(4) ui を知らない古い画面（display・taste だけを送る）が保存済みの ui を既定へ戻さない（設定の保存のたびに消えると、エキスパートが勝手に切れる）。
"""
from __future__ import annotations

from tests.conftest import CSRF_HEADERS, login


def test_ui_defaults_validation_and_per_user(client):
    a = login(client, "uiprefs-a")
    assert a.get("/api/v1/news/prefs").json()["ui"] == {"expert": False, "nav_style": "menu"}
    saved = a.put("/api/v1/news/prefs", json={"ui": {"expert": True, "nav_style": "tabs"}}, headers=CSRF_HEADERS).json()
    assert saved["ui"] == {"expert": True, "nav_style": "tabs"}
    assert login(client, "uiprefs-b").get("/api/v1/news/prefs").json()["ui"] == {"expert": False, "nav_style": "menu"}      # 利用者ごと
    a = login(client, "uiprefs-a")
    assert a.get("/api/v1/news/prefs").json()["ui"] == {"expert": True, "nav_style": "tabs"}
    for bad in ({"ui": {"nav_style": "drawer"}}, {"ui": {"expert": "false"}}, {"ui": {"nav_style": ["tabs"]}}, {"ui": []}):
        assert a.put("/api/v1/news/prefs", json=bad, headers=CSRF_HEADERS).status_code == 422, bad
    assert a.get("/api/v1/news/prefs").json()["ui"] == {"expert": True, "nav_style": "tabs"}                                  # 不正な保存で変わらない


def test_saving_without_ui_keeps_saved_ui(client):
    a = login(client, "uiprefs-keep")
    a.put("/api/v1/news/prefs", json={"ui": {"expert": True, "nav_style": "tabs"}}, headers=CSRF_HEADERS)
    out = a.put("/api/v1/news/prefs", json={"display": {"design": "magazine"}, "taste": {"strength": 0.7}}, headers=CSRF_HEADERS).json()
    assert out["display"]["design"] == "magazine" and out["ui"] == {"expert": True, "nav_style": "tabs"}
    assert a.get("/api/v1/news/prefs").json()["ui"] == {"expert": True, "nav_style": "tabs"}
    out = a.put("/api/v1/news/prefs", json={"ui": {"expert": False}}, headers=CSRF_HEADERS).json()                           # ui を送れば、足りない項目は既定で補う
    assert out["ui"] == {"expert": False, "nav_style": "menu"}


def test_notice_carries_the_problem_list_for_the_attention_board(monkeypatch):
    """目的: 要対応の板（useAttention）は全部の画面で開くので、重くて管理者だけの /diagnostics ではなく、
    60 秒覚える /diagnostics/notice の items だけを読む（サーバの負荷を増やさない・QNAP の読み書きを最小に）。
    根拠: docs/UI-REDESIGN.md 2.4、2026-12-01 の段 0 のレビュー。重いほうの build は 60 秒に 1 回だけ。
    """
    from noesis import diagnostics

    calls = []
    problems = [{"area": "fetch", "level": "warn", "text": "止まった取得先", "detail": "内部の詳細"},
                {"area": "llm", "level": "error", "text": "AI の鍵が使えません", "detail": "x"}]
    monkeypatch.setattr(diagnostics, "notice_section", lambda db: calls.append(1) or {})
    monkeypatch.setattr(diagnostics, "problems", lambda section: [dict(p) for p in problems])
    monkeypatch.setitem(diagnostics._notice_cache, "value", None)  # noqa: SLF001
    first = diagnostics.notice(None)
    assert first["message"] == "AI の鍵が使えません" and first["count"] == 2
    assert first["items"] == [{"area": "llm", "level": "error", "text": "AI の鍵が使えません"},
                              {"area": "fetch", "level": "warn", "text": "止まった取得先"}]      # 文言・区分・重さだけ（詳細は出さない）
    diagnostics.notice(None)
    assert len(calls) == 1      # 60 秒は覚えを使う
