"""AI の作業の一覧（ai_tasks.py）と、つないだ AONEXIS からの変更（/link/ai）の試験。

目的: ① 入切と行き先が今までの設定の値そのもの（二重に持たない）② まとめて止めている間は LLM へ 1 回も送らない ③ AONEXIS だけにしたら OpenRouter へ回さない
④ 断られたゲートウェイ（メインの Noesis でない 403）を順番から外す ⑤ つないだ AONEXIS は AI の作業だけ変えられ、鍵の本文は返らない。
対象: file:backend/noesis/ai_tasks.py, file:backend/noesis/link_router.py, file:backend/noesis/llm_models.py
根拠: 2026-12-23 利用者「LLM を使う作業の入り切りをまとめて設定」「LLM を使う Noesis はメインのみ」「OpenRouter の LLM も選べる」。
"""
from __future__ import annotations

import asyncio

import pytest

from noesis import ai_tasks, digest, llm, llm_models, secretbox, settings
from tests.conftest import CSRF_HEADERS
from tests.test_link import FakeControlDeck, fake_key

BASE = "http://127.0.0.1:8765/api/v1/llm/v1"


@pytest.fixture(autouse=True)
def _reset():
    llm_models.reset()
    llm.reset_minute_window()
    yield
    llm_models.reset()


def _cd(admin_client) -> FakeControlDeck:
    code = admin_client.post("/api/v1/link/pairing", headers=CSRF_HEADERS).json()["code"]
    cd = FakeControlDeck(admin_client)
    assert cd.pair(code).status_code == 200
    return cd


def test_tasks_are_the_existing_settings(admin_client):
    got = ai_tasks.apply({"tasks": {"digest_daily": False, "gist": True, "analysis": False}, "openrouter_model": "a/b:free"})
    cfg = settings.load()
    assert (cfg["digest_daily"]["enabled"], cfg["llm"]["gist_enabled"], cfg["llm"]["analysis"]["enabled"]) == (False, True, False)
    assert {cfg["llm"][k] for k in ("prep_model", "digest_model", "gist_model")} == {"a/b:free"}
    assert {t["id"]: t["enabled"] for t in got["tasks"]}["gist"] is True
    assert next(t for t in ai_tasks.apply({"tasks": {"prep": False}})["tasks"] if t["id"] == "extract")["blocked"] is True


def test_unknown_names_are_refused(admin_client):
    for bad in ({"tasks": {"nope": True}}, {"route": "x"}, {"route": "aonexis", "base_url": ""}, {"other": 1}):
        with pytest.raises(settings.ConfigError):
            ai_tasks.apply(bad)


@pytest.mark.parametrize("route,up,down", [
    ("openrouter", ["m:free"], ["m:free"]),
    ("aonexis_first", ["gateway:auto", "m:free"], ["m:free"]),
    ("openrouter_first", ["m:free", "gateway:auto"], ["m:free"]),
    ("aonexis", ["gateway:auto"], ["gateway:auto"]),
])
def test_route_decides_the_chain(admin_client, route, up, down):
    assert ai_tasks.apply({"route": route, "base_url": BASE, "openrouter_model": "m:free"})["route"] == route
    conf = settings.load()["llm"]
    assert llm_models.build_chain(conf) == up
    assert llm_models.model_for(conf, "own:free") == (up[0] if up[0].startswith("gateway:") else "own:free")
    llm_models.gateway_down("試験")
    assert llm_models.build_chain(conf) == down


def test_paused_sends_nothing(admin_client, monkeypatch):
    sent = []

    async def post(*a, **k):
        sent.append(a)
        return 200, "{}"

    monkeypatch.setattr(llm, "_post", post)
    monkeypatch.setattr(llm, "_post_gateway", post)
    llm.set_key(fake_key())
    ai_tasks.apply({"paused": True, "base_url": BASE})
    for call in (llm.complete("m:free", [], purpose="prep"), llm.complete("gateway:auto", [], purpose="prep"), llm.analysis_complete("m", [], max_tokens=10)):
        with pytest.raises(llm.LlmNotAllowed):
            asyncio.run(call)
    assert sent == [] and asyncio.run(digest.run_due()) == []


def test_refused_gateway_leaves_the_chain(admin_client, monkeypatch):
    async def post(*a, **k):
        return 403, '{"detail": "メインの Noesis ではありません"}'

    monkeypatch.setattr(llm, "_post_gateway", post)
    ai_tasks.apply({"route": "aonexis_first", "base_url": BASE, "openrouter_model": "m:free"})
    with pytest.raises(llm.LlmUnavailable, match="メイン"):
        asyncio.run(llm.complete("gateway:auto", [], purpose="prep"))
    assert llm_models.build_chain(settings.load()["llm"]) == ["m:free"]


def test_linked_aonexis_changes_only_ai(admin_client, anon_client):
    cd = _cd(admin_client)
    key = fake_key("g")
    assert cd.send_secret("gateway", key).status_code == 200
    assert secretbox.get_secret(llm.GATEWAY_KEY_NAME) == key
    r = cd.http.put("/api/v1/link/ai", headers=cd.h, json={"route": "aonexis", "base_url": BASE, "tasks": {"gist": True}})
    assert r.status_code == 200 and r.json()["aonexis"]["key_set"] is True and key not in r.text
    assert cd.get("/link/ai").json()["route"] == "aonexis"
    assert cd.http.put("/api/v1/link/ai", headers=cd.h, json={"daily_limit": 5000}).status_code == 422
    assert cd.get("/ai").status_code in (401, 403)      # 管理者の口はトークンでは入れない
    assert anon_client.__class__(anon_client.app).get("/api/v1/link/ai").status_code == 401
    assert admin_client.put("/api/v1/ai", headers=CSRF_HEADERS, json={"paused": True}).json()["paused"] is True
