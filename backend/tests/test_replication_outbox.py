"""写しの送り箱（段 R2）を、2 つのプロセスを本物の通信でつないで確かめる。

目的: ①写しの操作が正本に 1 回だけ当たる ②正本が止まっていても写しの画面にすぐ見え、送り箱に溜まり、正本が戻ると 1 回だけ当たる
③送った後・消す前に写しが落ちても二重に当たらない（同じ id は 2 回当てない） ④準備中のまま落ちた操作も失われない ⑤正本が断る操作は「送れなかった操作」として残り診断に出る
⑥写しの機械の鍵（scope=peer）以外の鍵・合言葉の偽造では書けない。
根拠: docs/REPLICATION.md 5 章・13 章 R2、2026-12-01 利用者の方針（負担を最小限にしつつ堅牢に・失わず二重にしない）。外へ通信しない。
"""
from __future__ import annotations

import json
import sqlite3
import uuid

import httpx
import pytest

from tests.peer_nodes import ADMIN, PASSWORD, SEED, Node
from tests.test_replication_duo import db, pair, sync, sync_ok


@pytest.fixture(scope="module")
def duo():
    primary = Node("primary", settings={"link": {"allow_confidential": False, "allow_vault": False}})
    replica = Node("replica", settings={"peer": {"shards": []}})
    primary.run_py(SEED % {"n": 6})
    primary.run_py("""
        from tests.peer_nodes import ADMIN, PASSWORD
        from noesis import auth, writer
        auth.create_user(ADMIN, PASSWORD)
        writer.shutdown()
    """)
    primary.start()
    replica.start()
    login(primary)
    replica.login_admin()
    pair(primary, replica)
    sync_ok(replica)
    login(replica)
    yield primary, replica
    primary.cleanup()
    replica.cleanup()


def login(node: Node) -> None:
    r = node.http.post("/api/v1/auth/login", json={"username": ADMIN, "password": PASSWORD})
    assert r.status_code == 200, r.text


def restart(node: Node, *, kill: bool = False) -> None:
    if kill and node.proc is not None:
        node.proc.kill()
        node.proc.wait(timeout=30)
    else:
        node.stop()
    node.proc = None
    node.http = httpx.Client(base_url=node.url, timeout=30, headers={"X-Requested-With": "Noesis"})
    node.start()
    login(node)


def item_ids(node: Node) -> list[int]:
    con = sqlite3.connect(db(node))
    try:
        return [r[0] for r in con.execute("SELECT id FROM news_items ORDER BY id")]
    finally:
        con.close()


def stars(node: Node) -> set[int]:
    con = sqlite3.connect(db(node))
    try:
        return {r[0] for r in con.execute("SELECT item_id FROM news_actions WHERE action = 'star'")}
    finally:
        con.close()


def outbox_rows(node: Node) -> list[tuple]:
    p = node.data / "replication_outbox.sqlite3"
    if not p.exists():
        return []
    con = sqlite3.connect(p)
    try:
        return con.execute("SELECT id, kind, state, tries FROM ops ORDER BY seq").fetchall()
    finally:
        con.close()


def applied_ops(node: Node) -> list[tuple]:
    con = sqlite3.connect(db(node))
    try:
        return con.execute("SELECT id, kind, state FROM repl_applied_ops ORDER BY at").fetchall()
    finally:
        con.close()


def peer_token(replica: Node) -> str:
    return json.loads(replica.run_py("import json; from noesis import secretbox; print(json.dumps(secretbox.get_secret('peer_token')))"))


def post_ops(primary: Node, token: str, ops: list[dict], cluster: str | None = None) -> httpx.Response:
    cid = cluster if cluster is not None else json.loads((primary.data / "replication.json").read_text())["cluster_id"]
    return httpx.post(f"{primary.url}/api/v1/replication/ops", json={"cluster_id": cid, "ops": ops}, headers={"Authorization": f"Bearer {token}"}, timeout=30)


def star(replica: Node, item_id: int, on: bool = True) -> httpx.Response:
    return replica.api("POST", f"/news/items/{item_id}/action", json={"action": "star", "on": on})


def test_operation_on_replica_reaches_primary_exactly_once(duo):
    primary, replica = duo
    first = item_ids(primary)[0]
    r = star(replica, first)
    assert r.status_code == 200 and r.headers.get("x-noesis-queued")      # 写しの手元に当たり、送り箱に入った
    assert first in stars(replica) and first not in stars(primary)
    assert [x[2] for x in outbox_rows(replica)] == ["pending"]
    res = sync_ok(replica)
    assert res["steps"]["news"]["sent"] == 1
    assert first in stars(primary)
    assert outbox_rows(replica) == []      # 正本が受けたと答えてから消えた
    assert [(k, s) for _, k, s in applied_ops(primary)] == [("news.item.action", "applied")]
    assert first in stars(replica)      # 正本の変更が戻ってきても同じ
    assert replica.api("GET", "/peer").json()["replication"]["outbox"]["pending"] == 0


def test_primary_down_queues_shows_locally_and_applies_once_after_return(duo):
    primary, replica = duo
    ids = item_ids(primary)
    primary.stop()
    assert star(replica, ids[1]).status_code == 200
    assert replica.api("PUT", "/news/prefs", json={"display": {"accent": "#abcdef"}}).status_code == 200
    assert ids[1] in stars(replica)      # 画面にすぐ見える
    assert "#abcdef" in json.dumps(replica.api("GET", "/news/prefs").json())
    assert replica.http.post("/api/v1/peer/sync", timeout=60).status_code != 500      # 正本が止まっていても落ちない（失敗は自動の再試行へ）
    ob = replica.api("GET", "/peer").json()["replication"]["outbox"]
    assert ob["pending"] == 2 and ob["oldest_at"]      # 「正本へ送る待ち N 件」
    assert [x[1] for x in outbox_rows(replica)] == ["news.item.action", "news.prefs.save"]      # 古い順
    primary.proc = None
    primary.http = httpx.Client(base_url=primary.url, timeout=30, headers={"X-Requested-With": "Noesis"})
    primary.start()
    sync_ok(replica)
    assert ids[1] in stars(primary) and outbox_rows(replica) == []
    assert "#abcdef" in (primary.data / "news" / "prefs.json").read_text()
    assert len(applied_ops(primary)) == 3
    assert not any("送れなかった" in p["text"] for p in replica.api("GET", "/diagnostics").json()["problems"])


def test_replica_killed_after_primary_applied_does_not_apply_twice(duo):
    primary, replica = duo
    ids = item_ids(primary)
    assert star(replica, ids[2]).status_code == 200
    (row,) = [r for r in outbox_rows(replica) if r[2] == "pending"]
    con = sqlite3.connect(replica.data / "replication_outbox.sqlite3")
    op = con.execute("SELECT id, method, path, body, user_id FROM ops WHERE id = ?", (row[0],)).fetchone()
    con.close()
    payload = dict(zip(("id", "method", "path", "body", "user_id"), op))
    tok = peer_token(replica)
    r = post_ops(primary, tok, [payload])      # 正本は受けた。写しは「受けた」を見る前に落ちた、の状態
    assert r.json()["results"][0]["result"] == "applied"
    replica.proc.kill()
    replica.proc.wait(timeout=30)
    assert ids[2] in stars(primary)
    sqlite_unstar(primary, ids[2])      # 正本で外した。もし再送で当たり直すと、また付いてしまう
    login(primary)
    restart(replica, kill=True)
    sync_ok(replica)
    assert ids[2] not in stars(primary)      # 当たり直していない
    assert outbox_rows(replica) == []      # 「重複」の答えで消えた
    assert len([a for a in applied_ops(primary) if a[0] == op[0]]) == 1


def sqlite_unstar(node: Node, item_id: int) -> None:
    node.run_py(f"""
        from noesis import db as news_db, writer
        with news_db.engine().begin() as c:
            c.exec_driver_sql("DELETE FROM news_actions WHERE item_id = {item_id} AND action = 'star'")
        writer.shutdown()
    """)


def test_staged_operation_survives_a_crash_and_is_sent(duo):
    primary, replica = duo
    ids = item_ids(primary)
    replica.proc.kill()
    replica.proc.wait(timeout=30)
    con = sqlite3.connect(replica.data / "replication_outbox.sqlite3")      # 写しの API が通ったか未確定のまま落ちた状態
    con.execute("INSERT INTO ops (id, at, kind, method, path, body, user_id, username, state) VALUES (?, '2026-12-01T00:00:00Z', 'news.item.action', 'POST', ?, ?, 1, 'admin', 'staged')",
                (str(uuid.uuid4()), f"/news/items/{ids[3]}/action", json.dumps({"action": "star", "on": True})))
    con.commit()
    con.close()
    restart(replica, kill=True)
    assert [x[2] for x in outbox_rows(replica)] == ["pending"]      # 起動で送る待ちになった
    sync_ok(replica)
    assert ids[3] in stars(primary) and outbox_rows(replica) == []


def test_operation_primary_refuses_is_kept_and_reported(duo):
    primary, replica = duo
    ids = item_ids(primary)
    gone = ids[4]
    primary.run_py(f"""
        from noesis import db as news_db, writer
        from noesis.db import NewsItem
        with news_db.session() as db:
            db.query(NewsItem).filter(NewsItem.id == {gone}).delete()
            db.commit()
        writer.shutdown()
    """)
    assert star(replica, gone).status_code == 200      # 写しはまだその記事を持っている
    sync_ok(replica)
    rows = outbox_rows(replica)
    assert len(rows) == 1 and rows[0][2] == "failed"      # 捨てずに残る
    body = replica.api("GET", "/replication/outbox").json()
    assert body["counts"]["failed"] == 1 and body["counts"]["pending"] == 0
    assert "見つかりません" in body["ops"][0]["detail"] and body["ops"][0]["status"] == 404
    assert any("正本へ送れなかった操作が 1 件" in p["text"] for p in replica.api("GET", "/diagnostics").json()["problems"])
    assert [a[2] for a in applied_ops(primary) if a[1] == "news.item.action"][-1] == "rejected"
    assert replica.api("DELETE", f"/replication/outbox/{body['ops'][0]['id']}").status_code == 200
    assert outbox_rows(replica) == []


def test_only_the_replicas_own_key_can_write(duo):
    primary, replica = duo
    ids = item_ids(primary)
    op = {"id": str(uuid.uuid4()), "method": "POST", "path": f"/news/items/{ids[0]}/action", "body": json.dumps({"action": "like", "on": True}), "user_id": 1}
    # 読み取りのトークン・ログイン・鍵なし・でたらめな鍵
    tok = primary.api("POST", "/auth/tokens", json={"name": "read"}).json()["token"]
    assert post_ops(primary, tok, [op]).status_code == 403
    assert httpx.post(f"{primary.url}/api/v1/replication/ops", json={"cluster_id": "x", "ops": [op]}).status_code == 401
    assert primary.api("POST", "/replication/ops", json={"cluster_id": "x", "ops": [op]}).status_code in (401, 403)
    assert post_ops(primary, "noesis_nope", [op]).status_code == 401
    # 内部の合言葉の偽造
    r = httpx.put(f"{primary.url}/api/v1/news/prefs", json={"display": {"accent": "#000000"}}, headers={"x-noesis-internal": "guess", "x-noesis-as-user": "1", "X-Requested-With": "Noesis"})
    assert r.status_code == 401
    tok_ok = peer_token(replica)
    cluster = json.loads((primary.data / "replication.json").read_text())["cluster_id"]
    assert post_ops(primary, tok_ok, [op], cluster="other").status_code == 409      # 別の組
    # 鍵が正しくても、表に無い操作（鍵・更新・トークンの管理）は当てない
    bad = [{**op, "id": str(uuid.uuid4()), "method": m, "path": p, "body": ""} for m, p in (("POST", "/auth/tokens"), ("PUT", "/news/openrouter-key"), ("POST", "/update/install"), ("PUT", "/hub/settings"), ("POST", "/news/refresh"))]
    res = post_ops(primary, tok_ok, bad).json()["results"]
    assert [x["result"] for x in res] == ["rejected"] * 5 and {x["status"] for x in res} == {403}
    assert not [a for a in applied_ops(primary) if a[1] not in ("news.item.action", "news.prefs.save")]      # 表に無い操作は覚えにも残らない（当てていない）
    # 同じ id は結果も同じ（2 回目は duplicate）
    good = {**op, "id": str(uuid.uuid4())}
    assert post_ops(primary, tok_ok, [good]).json()["results"][0]["result"] == "applied"
    assert post_ops(primary, tok_ok, [good]).json()["results"][0]["result"] == "duplicate"


def test_replica_without_login_or_other_origin_is_not_queued(duo):
    primary, replica = duo
    before = len(outbox_rows(replica))
    anon = httpx.post(f"{replica.url}/api/v1/news/items/1/action", json={"action": "star", "on": True}, headers={"X-Requested-With": "Noesis"})
    assert anon.status_code == 401
    bad = replica.api("POST", "/news/items/1/action", json={"action": "bogus"})
    assert bad.status_code == 422
    assert len(outbox_rows(replica)) == before      # 失敗した操作は送り箱に残らない
    # 送らない操作（通信確認・この機械の設定）
    assert replica.api("POST", "/news/sources/manage/bulk", json={"action": "check", "keys": []}).headers.get("x-noesis-queued") is None


def test_shared_settings_and_sources_sync_by_item_and_machine_ones_stay_and_replica_does_not_translate(duo):
    """目的: settings.json は共有の項目だけ正本→写し（機械ごとは手元のまま）・写しで変えた共有の項目は送り箱で正本へ（正本の機械ごとの項目は変えない）、
    写しで足した取得先は項目ごとに正本へ合わさる（正本が同時に足した物を消さない）、写しは訳さず正本へ頼む（202・送り箱）。根拠: 2026-12-02 利用者の要望（docs/REPLICATION.md 4.5・4.6）。"""
    primary, replica = duo

    def settings_of(n: Node) -> dict:
        return json.loads((n.data / "news" / "settings.json").read_text())
    def sync_until(cond, what: str) -> None:      # 設定の文書の変わりは 5 秒に 1 回見つけて配る
        import time as _t

        for _ in range(20):
            sync_ok(replica)
            if cond():
                return
            _t.sleep(1)
        raise AssertionError(what)
    login(primary)
    cur = primary.api("GET", "/news/settings").json()["settings"]
    assert primary.api("PUT", "/news/settings", json={**cur, "feed_refresh_minutes": 33}).status_code == 200
    sync_until(lambda: settings_of(replica).get("feed_refresh_minutes") == 33, "共有の設定が届かない")
    assert settings_of(replica)["feed_refresh_minutes"] == 33 and settings_of(replica)["peer"]["shards"] == []      # 共有は届く・機械ごとは手元
    assert settings_of(replica).get("link", {}).get("allow_confidential") is not True
    rcur = replica.api("GET", "/news/settings").json()["settings"]
    r = replica.api("PUT", "/news/settings", json={**rcur, "feed_refresh_minutes": 44, "peer": {**rcur["peer"], "interval_minutes": 7}})
    assert r.status_code == 200 and r.headers.get("x-noesis-queued")
    sync_until(lambda: not outbox_rows(replica), "送り箱が空にならない")
    assert settings_of(primary)["feed_refresh_minutes"] == 44 and settings_of(primary)["peer"]["interval_minutes"] != 7 and settings_of(primary)["link"]["allow_confidential"] is False
    # 取得先: 正本が足した物を、写しの操作（古い文書から）が消さない
    scur = primary.api("GET", "/news/sources").json()["config"]
    rs = replica.api("GET", "/news/sources").json()["config"]
    primary.api("PUT", "/news/sources", json={**scur, "github": [*scur["github"], "mm/primary-added"]}).raise_for_status()
    assert replica.api("PUT", "/news/sources", json={**rs, "github": [*rs["github"], "rr/replica-added"]}).headers.get("x-noesis-queued")      # 正本の追加が届く前の文書で操作
    sync_until(lambda: not outbox_rows(replica), "送り箱が空にならない")
    got = primary.api("GET", "/news/sources").json()["config"]["github"]
    assert "mm/primary-added" in got and "rr/replica-added" in got
    sync_until(lambda: {"mm/primary-added", "rr/replica-added"} <= set(replica.api("GET", "/news/sources").json()["config"]["github"]), "合わせた取得先が写しへ届かない")
    # 訳: 写しは訳さない（202・正本へ頼む）。正本が訳したら届く
    first = item_ids(primary)[0]
    t = replica.api("POST", f"/translate/articles/{first}")
    assert t.status_code in (202, 200) and t.headers.get("x-noesis-queued") if t.status_code == 202 else True
    if t.status_code == 202:
        assert t.json()["pending_primary"] is True
    assert replica.run_py("from noesis import translate; print(translate.engine_loaded())").strip() == "False"      # 写しではエンジンを起こしていない
