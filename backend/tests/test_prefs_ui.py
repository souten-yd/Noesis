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
    for bad in ({"ui": {"nav_style": "drawer"}}, {"ui": {"nav_style": ["tabs"]}}, {"ui": []}):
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
