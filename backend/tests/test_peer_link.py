"""Noesis 同士のデータリンク（primary と follower）を、**2 つのプロセスを別のポート・別の置き場で起こして本物の通信で**確かめる。

目的: ①follower は primary へ書かない（トークンは読み取りだけ・データも変わらない） ②差分が追いつく（追加・削除の墓標・reset で取り直し） ③知識の分野の文書が入口を通って写る・削除も伝わる
④金庫の分野は、つないだときの primary の許可（link.allow_vault）が無ければ来ない ⑤機密の辺は許可が無ければ来ない ⑥負荷の記録が同期で届く ⑦つなぎを解く・止める。
根拠: 2026-11-30 利用者の依頼（QNAP を primary・推論 PC を follower に）と、開発スキルの「本物の形で試す」（模擬だけで済ませない）。
上から順に進む 1 つの筋書き（同じ 2 つの Noesis を使い回す）。重いので 1 モジュールで 2 つのプロセスを共有する。
"""
from __future__ import annotations

import json
import sqlite3
import time

import pytest

from tests.peer_nodes import SEED, Node


@pytest.fixture(scope="module")
def duo():
    primary = Node("primary", loops=True, settings={"link": {"allow_confidential": False, "allow_vault": False}})
    follower = Node("follower", settings={"peer": {"shards": []}})
    primary.run_py(SEED % {"n": 5})
    primary.start()
    follower.start()
    primary.login_admin()
    follower.login_admin()
    yield primary, follower
    primary.cleanup()
    follower.cleanup()


def pair(primary: Node, follower: Node, name: str = "pc") -> dict:
    code = primary.api("POST", "/link/pairing").json()["code"]
    r = follower.api("POST", "/peer/pair", json={"url": primary.url, "code": code, "name": name})
    assert r.status_code == 200, r.text
    return r.json()


def sync(follower: Node) -> dict:
    r = follower.api("POST", "/peer/sync")
    assert r.status_code == 200, r.text
    return r.json()


def mirror_counts(follower: Node) -> dict:
    return follower.api("GET", "/peer").json()["counts"]


def test_pair_and_first_sync_brings_news_things_edges(duo):
    primary, follower = duo
    st = pair(primary, follower)
    assert st["paired"] and st["enabled"] and st["peer_fingerprint"]
    assert "token" not in json.dumps(st)      # トークンは状態に出さない
    res = sync(follower)
    assert res["ok"], res
    c = mirror_counts(follower)
    assert c["items"] == 5 and c["entities"] == 4
    assert c["rels"] == 2      # 機密の辺は、機密を許さないつなぎには来ない
    peers = primary.api("GET", "/link").json()["peers"]
    assert peers and peers[0]["kind"] == "noesis"


def test_follower_token_is_read_only_and_primary_is_unchanged(duo):
    primary, follower = duo
    token = json.loads(follower.run_py("""
        import json
        from noesis import secretbox
        print(json.dumps(secretbox.get_secret('peer_token')))
    """))
    import httpx

    h = {"Authorization": f"Bearer {token}"}
    before = primary.api("GET", "/changes", headers=h).json()["latest"]
    with httpx.Client(base_url=primary.url) as c:
        for method, path, body in [("POST", "/api/v1/knowledge/documents", {"shard": "general", "ident": "https://x.example.test/1", "title": "t"}),
                                   ("POST", "/api/v1/link/secret", {"name": "openrouter", "sealed": {}}),
                                   ("POST", "/api/v1/jobs/claim", {}), ("PUT", "/api/v1/artifacts/items/1/image", None),
                                   ("PUT", "/api/v1/news/settings", {}), ("POST", "/api/v1/link/pairing", None)]:
            r = c.request(method, path, headers=h, json=body) if body is not None else c.request(method, path, headers=h)
            assert r.status_code in (401, 403), (method, path, r.status_code)
        assert c.get("/api/v1/diagnostics", headers=h).status_code == 403      # 管理の読み取りも通らない
    assert primary.api("GET", "/changes", headers=h).json()["latest"] == before
    # follower の同期の道具は GET と、写しの操作を送る post（R2。/replication/ops だけ）。put・delete・patch は無い
    import inspect

    from noesis import peer

    assert [m for m in dir(peer._Client) if m in ("post", "put", "delete", "patch")] == ["post"]  # noqa: SLF001
    assert [c for c in __import__("re").findall(r"\.post\(\s*\"([^\"]+)\"", inspect.getsource(__import__("noesis.outbox", fromlist=["x"])))] == ["/api/v1/replication/ops"]      # post を呼ぶのは送り箱の 1 か所だけ


def test_incremental_delete_and_reset(duo):
    primary, follower = duo
    primary.run_py("""
        from noesis import db as news_db, writer
        from sqlalchemy import text
        with news_db.session() as db:
            db.execute(text("DELETE FROM news_items WHERE title = '記事0'"))
            db.commit()
    """)
    primary.run_py(SEED.replace("thing{i}", "more{i}").replace("記事{i}", "追加{i}").replace("/a/{i}", "/b/{i}") % {"n": 3})
    assert sync(follower)["ok"]
    c = mirror_counts(follower)
    assert c["items"] == 5 - 1 + 3      # 墓標で 1 件消え、3 件増えた
    # reset: 相手が作り直された（写しの applied_seq が相手の最新より大きい）→ 全部の取り直し（同じ DB・同じ id の写し。前の DB は 1 世代残る）
    db = sqlite3.connect(follower.data / "news" / "news.sqlite3")
    db.execute("UPDATE repl_meta SET v = '999999999' WHERE k = 'applied_seq'")
    db.commit()
    db.close()
    before = follower.api("GET", "/peer").json()["replication"]["resets"]
    assert sync(follower)["ok"]
    assert mirror_counts(follower)["items"] == 7
    assert follower.api("GET", "/peer").json()["replication"]["resets"] == before + 1


def test_shard_documents_follow_with_tombstone(duo):
    primary, follower = duo
    for i in (1, 2):
        r = primary.api("POST", "/knowledge/documents", json={"shard": "general", "ident": f"https://docs.example.test/{i}", "kind": "note", "title": f"資料{i}", "abstract": "要旨", "body": f"本文{i} ユニークな語{i}"})
        assert r.status_code == 200, r.text
    cfg = follower.api("GET", "/news/settings").json()["settings"]
    cfg["peer"]["shards"] = ["general"]
    assert follower.api("PUT", "/news/settings", json=cfg).status_code == 200
    res = sync(follower)
    assert res["steps"]["shard:general"]["ok"], res
    found = follower.api("POST", "/knowledge/search", json={"q": "資料1", "shards": ["general"], "deep": True}).json()
    assert "資料1" in json.dumps(found, ensure_ascii=False)
    # 相手で消すと、墓標で手元からも消える
    listing = primary.api("GET", "/changes", params={"shard": "general"}).json()["changes"]
    rid = next(c["id"] for c in listing if c["data"]["ident"].endswith("/1"))
    assert primary.api("DELETE", f"/knowledge/documents/general/{rid}").status_code == 200
    assert sync(follower)["ok"]
    after = follower.api("POST", "/knowledge/search", json={"q": "資料1", "shards": ["general"], "deep": True}).json()
    assert "資料1" not in json.dumps(after, ensure_ascii=False)
    assert "資料2" in json.dumps(follower.api("POST", "/knowledge/search", json={"q": "資料2", "shards": ["general"]}).json(), ensure_ascii=False)


def test_vault_shard_needs_primary_permission(duo):
    primary, follower = duo
    assert primary.api("POST", "/knowledge/documents", json={"shard": "ideas_vault", "ident": "https://vault.example.test/1", "title": "秘密の案", "abstract": "守る資料", "body": "秘密の本文"}).status_code == 200
    cfg = follower.api("GET", "/news/settings").json()["settings"]
    cfg["peer"]["shards"] = ["general", "ideas_vault"]
    assert follower.api("PUT", "/news/settings", json=cfg).status_code == 200
    res = sync(follower)
    assert res["steps"]["shard:ideas_vault"]["ok"] is False      # 許可が無ければ来ない（403）
    assert res["steps"]["shard:general"]["ok"] and res["steps"]["news"]["ok"]      # 他の段は進む
    got = follower.api("GET", "/knowledge/shards", params={"detail": "true", "include_vault": "true"}).json()["shards"]
    vault = next((s for s in got if s["id"] == "ideas_vault"), None)
    assert vault is None or (vault.get("counts") or {}).get("docs", 0) == 0
    # primary が金庫を許してつなぎ直すと来る
    primary.put_settings_file({"link": {"allow_confidential": True, "allow_vault": True}})
    assert follower.api("DELETE", "/peer").status_code == 200
    pair(primary, follower)
    res = sync(follower)
    assert res["ok"], res
    docs = follower.api("GET", "/changes", params={"shard": "ideas_vault", "include_vault": "true"}).json()["changes"]
    assert [d["data"]["title"] for d in docs] == ["秘密の案"]
    assert mirror_counts(follower)["rels"] == 6      # 機密を許したつなぎには機密の辺も来る（見本は 3 本×2 回で、機密は 2 本）


def test_load_records_sync_to_follower(duo):
    primary, follower = duo
    time.sleep(2.5)      # primary は 0.3 秒ごとに 1 点
    assert sync(follower)["ok"]
    load = follower.api("GET", "/peer/load").json()
    assert load["info"]["samples"] >= 3
    assert load["series"] and load["cost"]["samples"] >= 3
    own = primary.api("GET", "/load/summary").json()
    assert own["info"]["samples"] >= 3
    exp = follower.api("GET", "/peer/load/export")
    assert exp.status_code == 200 and json.loads(exp.text)["samples"]
    # 追いつき: 次の同期は新しい点だけ
    n1 = follower.api("GET", "/peer/load").json()["info"]["samples"]
    time.sleep(1.5)
    assert sync(follower)["ok"]
    assert follower.api("GET", "/peer/load").json()["info"]["samples"] > n1


def test_pause_and_unpair(duo):
    primary, follower = duo
    assert follower.api("PUT", "/peer/enabled", json={"enabled": False}).json()["fetch_paused"] is False      # 止めている間は自分の取得も止めない
    assert follower.api("PUT", "/peer/enabled", json={"enabled": True}).json()["fetch_paused"] is True
    r = follower.api("DELETE", "/peer", params={"purge": "true"})
    assert r.status_code == 200 and r.json()["paired"] is False
    assert mirror_counts(follower)["items"] == 0
    assert follower.api("POST", "/peer/sync").status_code == 409
