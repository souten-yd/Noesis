"""概念の辞書（Wikipedia のダンプ由来）の書き込みと引き: POST /atlas/concepts/bulk・GET /atlas/concepts/lookup。

目的:
- 連携の鍵（link）だけが書ける・引ける（未ログイン・読み取りのトークンは 401/403）。
- 冪等: 同じ行を 2 回送っても概念・別名・辞書の行が増えない。QID が同じなら、題が変わっても同じ概念に結ぶ。既に同じ名前の物（種類 other）があれば結んで concept にする。
- 区分: 新しい概念は公開・AI 可。既存の機密の物は、辞書の書き込みで公開に緩めない。ライセンスが CC BY-SA 4.0 でない行は断る。
- 引き: 旧字体（變壓器）・別名・題から、字体の寄せを通して正しい概念に当たる。概念の札（/atlas/concepts/{id}）に出典・as_of・ライセンスつきの wiki 欄が出る。
- 同じ QID で題が違う（別の概念）行は結ばず、理由つきで飛ばす。
評価: 小さな行で、件数・別名・区分・引きの結果を確かめる（外へ通信しない）。
対象: route:atlas-concepts-bulk, api:POST /api/v1/atlas/concepts/bulk, api:GET /api/v1/atlas/concepts/lookup, file:backend/noesis/concept_dict.py
根拠: docs/PLAN-knowledge-atlas.md §14（概念の辞書は体系の背骨・旧用語を現行の概念へ結ぶ）。
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from noesis import auth, db as news_db
from noesis.db import ConceptDict, Entity, EntityAlias

A = "/api/v1/atlas"


def cd(client) -> TestClient:
    c = TestClient(client.app)
    c.headers.update({"Authorization": "Bearer " + auth.create_token(1, "cd", scope="link", sens="public")["token"]})
    return c


def row(title="変圧器", **kw):
    return {"title": title, "aliases": ["變壓器", "トランス"], "qid": "Q11019", "en_title": "Transformer", "definition": "電圧を変える機器。",
            "source_url": "https://ja.wikipedia.org/wiki/%E5%A4%89%E5%9C%A7%E5%99%A8", "page_id": 1, "as_of": "20261201", "license": "CC BY-SA 4.0",
            "fields": ["electrical.electrical_electronics"], **kw}


def counts():
    with news_db.session() as db:
        return [db.scalar(select(func.count()).select_from(t)) for t in (Entity, EntityAlias, ConceptDict)]


def test_only_link_token(client):
    anon = TestClient(client.app)
    assert anon.post(f"{A}/concepts/bulk", json={"concepts": [row()]}).status_code in (401, 403)
    assert client.post(f"{A}/concepts/bulk", json={"concepts": [row()]}).status_code in (401, 403)      # session の管理者でも
    assert client.get(f"{A}/concepts/lookup?name=x").status_code in (401, 403)
    assert cd(client).post(f"{A}/concepts/bulk", json={"concepts": [row()]}).status_code == 200


def test_bulk_is_idempotent_and_links_by_qid_and_name(client):
    c = cd(client)
    r1 = c.post(f"{A}/concepts/bulk", json={"concepts": [row()]}).json()
    assert r1["created"] == 1 and r1["aliases_added"] == 2 and r1["skipped"] == []
    base = counts()
    r2 = c.post(f"{A}/concepts/bulk", json={"concepts": [row()]}).json()
    assert r2["created"] == 0 and r2["aliases_added"] == 0 and r2["updated"] == 0 and counts() == base
    # QID が同じなら題が違っても同じ概念（別名が増えるだけ）
    r3 = c.post(f"{A}/concepts/bulk", json={"concepts": [row("トランスフォーマー (電気)")]}).json()
    assert r3["created"] == 0 and counts()[0] == base[0]
    # 同じ名前の既存の物（other）は結んで concept にする
    with news_db.session() as db:
        db.add(Entity(key="誘導電動機", name="誘導電動機", type="other"))
        db.commit()
    r4 = c.post(f"{A}/concepts/bulk", json={"concepts": [row("誘導電動機", qid="Q1", aliases=["感應電動機"])]}).json()
    assert r4["created"] == 0 and r4["linked"] == 1
    with news_db.session() as db:
        e = db.scalar(select(Entity).where(Entity.key == "誘導電動機"))
        assert e.type == "concept" and e.sensitivity == "public" and e.ai_use == "allowed"


def test_license_and_qid_conflicts_are_skipped_and_vault_not_loosened(client):
    c = cd(client)
    bad = c.post(f"{A}/concepts/bulk", json={"concepts": [row("A", license="CC BY-NC 4.0"), row("B", qid="Q2")]}).json()
    assert bad["created"] == 1 and bad["skipped"] and bad["skipped"][0]["index"] == 0
    with news_db.session() as db:
        db.add(Entity(key="秘密の概念", name="秘密の概念", type="concept", sensitivity="confidential", ai_use="local_only"))
        db.commit()
    c.post(f"{A}/concepts/bulk", json={"concepts": [row("秘密の概念", qid="Q9")]})
    with news_db.session() as db:
        e = db.scalar(select(Entity).where(Entity.key == "秘密の概念"))
        assert e.sensitivity == "confidential" and e.ai_use == "local_only"
    assert c.get(f"{A}/concepts/lookup?name=秘密の概念").json()["matches"] == []      # 機密は引きに出さない
    # 同じ題で QID が違う（別の概念）
    c.post(f"{A}/concepts/bulk", json={"concepts": [row("同名", qid="Q10")]})
    again = c.post(f"{A}/concepts/bulk", json={"concepts": [row("同名", qid="Q11")]}).json()
    assert again["skipped"] and "別の概念" in again["skipped"][0]["reason"]
    assert c.post(f"{A}/concepts/bulk", json={"concepts": []}).status_code == 422
    assert c.post(f"{A}/concepts/bulk", json={"concepts": [row()] * 501}).status_code == 422


def test_lookup_old_forms_and_card_wiki(client):
    c = cd(client)
    c.post(f"{A}/concepts/bulk", json={"concepts": [row(aliases=["變壓器", "変圧器", "トランス"])]})
    for q in ("變壓器", "変圧器", "トランス"):
        m = c.get(f"{A}/concepts/lookup", params={"name": q}).json()["matches"]
        assert m and m[0]["name"] == "変圧器" and m[0]["qid"] == "Q11019", q
    only_old = c.post(f"{A}/concepts/bulk", json={"concepts": [row("感応電動機", qid="Q3", aliases=[])]}).json()
    assert c.get(f"{A}/concepts/lookup", params={"name": "感應電動機"}).json()["matches"][0]["name"] == "感応電動機"      # 字体の寄せだけで当たる（別名に旧字体が無くても）
    assert c.get(f"{A}/concepts/lookup", params={"name": "存在しない"}).json()["matches"] == []
    mid = c.get(f"{A}/concepts/lookup", params={"name": "変圧器"}).json()["matches"][0]["id"]
    card = c.get(f"{A}/concepts/{mid}").json()
    assert card["wiki"]["license"] == "CC BY-SA 4.0" and card["wiki"]["as_of"] == "20261201" and card["wiki"]["source_url"].startswith("https://ja.wikipedia.org/")
    assert only_old["created"] == 1
