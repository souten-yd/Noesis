"""正本と写し（段 R1）を、**2 つのプロセスを別のポート・別の置き場で起こして本物の通信で**確かめる。

目的: ①正本で書いた記事・物・関係・利用者・設定の文書が、写しで同じ id・同じ中身になる（全部の表を行ごとの hash で比べる。機密の行は許されたつなぎには来ない）
②取り込みの途中で写しのプロセスを kill -9 → 再開して、抜けも二重も無い（件数と全行の hash） ③墓標の期限切れで全部の取り直し（前の DB を 1 世代残す）
④写しは取得も分析もしない ⑤前の版の peer でつないでいた状態が、つなぎ直しなしで新しい同期へ移る。
根拠: docs/REPLICATION.md 10 章 R1 の「確かめ方」、2026-12-01 利用者の方針（データの安全が最優先・どの時点で止まっても前か次の状態・つなぎ直しを求めない）。
上から順に進む 1 つの筋書き（同じ 2 つの Noesis を使い回す）。外へ通信しない。
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
from pathlib import Path

import pytest

from noesis import replication
from tests.peer_nodes import SEED, Node

BACKEND_SYNC_TABLES_EXTRA = ("news_meta", "ana_meta")      # 各機械が起動のとき自分で書く印（検索の索引の版など）。中身の比べからは外す


@pytest.fixture(scope="module")
def duo():
    primary = Node("primary", settings={"link": {"allow_confidential": False, "allow_vault": False}})
    replica = Node("replica", settings={"peer": {"shards": []}})
    replica.env["NOESIS_REPL_PAGE"] = "50"
    primary.run_py(SEED % {"n": 5})
    primary.run_py("""
        from tests.peer_nodes import ADMIN, PASSWORD
        from noesis import auth, writer
        auth.create_user(ADMIN, PASSWORD)
        auth.create_user('alice', 'alice-password-123')
        writer.shutdown()
    """)      # 外のプロセスが起きている間の認証 DB を書くと、サーバーの接続が 1 回 I/O エラーになる（既存の作り）ので、起こす前に作る
    replica.run_py((SEED.replace("thing{i}", "local{i}").replace("記事{i}", "手元だけ{i}").replace("/a/{i}", "/local/{i}")) % {"n": 3})      # 写しに最初からある別のデータ（取り直しで前の DB へ退避される）
    primary.start()
    replica.start()
    r = primary.http.post("/api/v1/auth/login", json={"username": "admin", "password": __import__("tests.peer_nodes", fromlist=["PASSWORD"]).PASSWORD})
    assert r.status_code == 200, r.text
    replica.login_admin()
    yield primary, replica
    primary.cleanup()
    replica.cleanup()


def pair(primary: Node, replica: Node) -> dict:
    code = primary.api("POST", "/link/pairing").json()["code"]
    r = replica.api("POST", "/peer/pair", json={"url": primary.url, "code": code, "name": "pc"})
    assert r.status_code == 200, r.text
    return r.json()


def sync(replica: Node, timeout: float = 120) -> dict:
    r = replica.http.post("/api/v1/peer/sync", timeout=timeout)
    assert r.status_code == 200, r.text
    return r.json()


def sync_ok(replica: Node) -> dict:
    res = sync(replica)
    assert res["ok"], res
    return res


def tables_of(path: Path) -> dict[str, dict]:
    """同期する全部の表の {件数, 全行の hash}（主キー順。機密の列のある表は public の行だけ）。"""
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=30)
    try:
        tabs = replication.sync_tables(lambda sql, *a: con.execute(sql, a).fetchall())
        out = {}
        for name, tab in tabs.items():
            if name in BACKEND_SYNC_TABLES_EXTRA:
                continue
            order = ", ".join('"%s"' % c for c in tab["pk"]) if not tab["rowid"] else "rowid"
            where = " WHERE sensitivity = 'public'" if tab["sens"] else ""
            h, n = hashlib.sha256(), 0
            for row in con.execute(f'SELECT * FROM "{name}"{where} ORDER BY {order}'):
                h.update(repr(tuple(row)).encode())
                n += 1
            out[name] = {"n": n, "sha": h.hexdigest()}
        return out
    finally:
        con.close()


def terms_of(path: Path) -> list:
    """語の集計（同期しない。写しは届いた記事から自分で作る）の全行。"""
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=30)
    try:
        return [con.execute(f"SELECT * FROM {t} ORDER BY 1, 2, 3, 4, 5, 6").fetchall() for t in ("ana_fts_term", "ana_topic")]
    finally:
        con.close()


def diff(a: Path, b: Path) -> dict:
    ta, tb = tables_of(a), tables_of(b)
    return {t: (ta.get(t), tb.get(t)) for t in sorted(set(ta) | set(tb)) if ta.get(t) != tb.get(t)}


def db(node: Node) -> Path:
    return node.data / "news" / "news.sqlite3"


def applied(node: Node) -> int | None:
    con = sqlite3.connect(f"file:{db(node)}?mode=ro", uri=True, timeout=10)
    try:
        r = con.execute("SELECT v FROM repl_meta WHERE k = 'applied_seq'").fetchone()
        return int(r[0]) if r else None
    except sqlite3.OperationalError:
        return None
    finally:
        con.close()


def test_first_sync_replaces_the_local_db_with_an_exact_copy_and_keeps_the_old_one(duo):
    primary, replica = duo
    assert primary.api("PUT", "/news/prefs", json={"display": {"accent": "#112233"}}).status_code == 200
    st = pair(primary, replica)
    assert st["paired"] and "token" not in json.dumps(st)
    assert replica.api("GET", "/peer").json()["replication"]["role"] == "replica"
    res = sync_ok(replica)
    assert res["steps"]["news"]["resets"] == 1
    assert diff(db(primary), db(replica)) == {}      # 同じ id・同じ中身（全部の表）
    c = replica.api("GET", "/peer").json()
    assert c["counts"]["items"] == 5 and c["counts"]["entities"] == 4 and c["counts"]["rels"] == 2      # 機密の辺は、機密を許さないつなぎには来ない
    # 利用者・設定の文書も同じ（写しで正本の利用者がログインできる）
    assert "#112233" in json.dumps(replica.api("GET", "/news/prefs").json())      # 管理者（id 1）の好みの文書
    r = replica.http.post("/api/v1/auth/login", json={"username": "alice", "password": "alice-password-123"})
    assert r.status_code == 200, r.text
    # 前の DB は 1 世代だけ残る（中に手元だけのデータ）
    befores = sorted((replica.data / "replication").glob("before-*"))
    assert len(befores) == 1
    old = sqlite3.connect(befores[0] / "news.sqlite3")
    assert old.execute("SELECT COUNT(*) FROM news_items WHERE title LIKE '手元だけ%'").fetchone()[0] == 3
    old.close()
    assert not (replica.data / "replication" / "swap.json").exists() and not (replica.data / "replication" / "incoming").exists()


def test_incremental_insert_update_delete_follow(duo):
    primary, replica = duo
    primary.run_py("""
        from datetime import datetime, timezone
        from noesis import db as news_db, sources, store
        from noesis.db import NewsItem
        now = datetime.now(timezone.utc)
        with news_db.session() as db:
            store.upsert_items(db, [sources.make_item(kind="news", source="s", source_key="s", title=f"追加{i}", url=f"https://news.example.test/add/{i}", summary="x", image=None, published=now) for i in range(3)])
            db.commit()
            db.query(NewsItem).filter(NewsItem.title == "記事1").update({"title": "記事1を直した"})
            db.query(NewsItem).filter(NewsItem.title == "記事2").delete()
            db.commit()
        from noesis import writer
        writer.shutdown()
    """)
    res = sync_ok(replica)
    assert res["steps"]["news"]["resets"] == 0 and res["steps"]["news"]["applied"] > 0      # 続きだけ（取り直しではない）
    assert diff(db(primary), db(replica)) == {}
    assert terms_of(db(replica)) == terms_of(db(primary))
    con = sqlite3.connect(db(replica))
    assert con.execute("SELECT COUNT(*) FROM news_items WHERE title = '記事2'").fetchone()[0] == 0      # 墓標で消えた
    assert con.execute("SELECT COUNT(*) FROM news_fts_word WHERE news_fts_word MATCH '記事1を直した OR 追加0'").fetchone()[0] >= 1      # 写しの検索の索引は写しの trigger が作る
    # 取り込みの記録を写しの repl_log に残さない
    assert con.execute("SELECT COUNT(*) FROM repl_log WHERE tbl = 'news_items'").fetchone()[0] == 0
    con.close()
    assert replica.api("GET", "/peer").json()["replication"]["fk_violations"] == 0      # 追いついた後の外部キーの検査


def test_kill_the_replica_midway_then_resume_without_gap_or_duplicate(duo):
    primary, replica = duo
    base = applied(replica)
    primary.run_py("""
        from datetime import datetime, timedelta, timezone
        from noesis import db as news_db, sources, store
        from noesis.db import Entity
        now = datetime.now(timezone.utc)
        with news_db.session() as db:
            for k in range(4):
                store.upsert_items(db, [sources.make_item(kind="news", source="s", source_key=f"s{i % 7}", title=f"大量{k}-{i}", url=f"https://news.example.test/big/{k}/{i}", summary="本文 " * 30, image=None, published=now - timedelta(minutes=i)) for i in range(2500)])
                db.commit()
            db.add_all([Entity(key=f"big{i}", name=f"大物{i}", type="software") for i in range(500)])
            db.commit()
        from noesis import writer
        writer.shutdown()
    """)
    out: list = []
    t = threading.Thread(target=lambda: out.append(_try(lambda: replica.http.post("/api/v1/peer/sync", timeout=120))))
    t.start()
    killed_at = None
    deadline = time.time() + 60
    while time.time() < deadline:      # 写しの DB の applied_seq が進み始めたら、ただちに kill -9（取り込みの最中）
        a = applied(replica)
        if a is not None and a > base + 100:
            replica.proc.kill()
            killed_at = a
            break
        time.sleep(0.003)
    t.join(timeout=60)
    replica.proc.wait(timeout=30)
    assert killed_at is not None, "取り込みの最中に kill できませんでした（取り込みが速すぎる）"
    mid = applied(replica)
    assert base < mid, "kill のあと applied_seq が戻った"
    assert diff(db(primary), db(replica)) != {}      # 途中: まだ揃っていない（kill が効いた）
    con = sqlite3.connect(db(replica))
    assert con.execute("PRAGMA quick_check").fetchall() == [("ok",)]      # DB は壊れていない
    assert con.execute("SELECT COUNT(*) FROM repl_meta WHERE k = 'mute'").fetchone()[0] == 0      # 半端な印を残さない（トランザクションごと戻る）
    con.close()
    replica.start()      # 再起動（同じ置き場）
    res = sync_ok(replica)
    assert res["steps"]["news"]["resets"] == 0      # 続きから（取り直しにならない）
    assert diff(db(primary), db(replica)) == {}      # 件数も全行の hash も同じ（抜けも二重も無い）
    assert applied(replica) == repl_latest(primary)      # 正本の最後の番号まで追いついた


def repl_latest(node: Node) -> int:
    con = sqlite3.connect(f"file:{db(node)}?mode=ro", uri=True, timeout=10)
    try:
        return int(con.execute("SELECT seq FROM sqlite_sequence WHERE name = 'repl_log'").fetchone()[0])
    finally:
        con.close()


def _try(fn):
    try:
        return fn()
    except Exception as exc:  # noqa: BLE001 - kill で通信が切れる
        return exc


def test_expired_tombstones_force_a_full_reset_and_keep_one_previous_db(duo):
    primary, replica = duo
    primary.run_py("""
        from noesis import db as news_db, replication, writer
        from noesis.db import NewsItem
        with news_db.session() as db:
            for r in db.query(NewsItem).order_by(NewsItem.id).limit(4).all():
                db.delete(r)
            db.commit()
        with news_db.engine().begin() as c:
            c.exec_driver_sql("UPDATE repl_log SET at = '2000-01-01T00:00:00Z' WHERE op = 'delete'")
        with news_db.session() as db:
            replication.trim(db)
            db.commit()
        writer.shutdown()
    """)
    before = replica.api("GET", "/peer").json()["replication"]["resets"]
    res = sync_ok(replica)
    assert res["steps"]["news"]["resets"] == 1
    assert replica.api("GET", "/peer").json()["replication"]["resets"] == before + 1
    assert diff(db(primary), db(replica)) == {}
    assert len(list((replica.data / "replication").glob("before-*"))) == 1      # 前の DB は 1 世代だけ


def test_replica_does_not_fetch_or_analyze(duo):
    primary, replica = duo
    peer = replica.api("GET", "/peer").json()
    assert peer["fetch_paused"] is True
    n = db_count(replica)
    r = replica.api("POST", "/news/refresh")
    assert r.status_code == 200 and r.json().get("started") is False
    assert db_count(replica) == n
    out = replica.run_py("""
        from noesis import rest, replication
        print(replication.is_replica(), rest.blocks_fetch(), rest.blocks_analysis())
    """)
    assert out.strip() == "True True True"
    # 写しは配らない（正本の API は 409）
    tok = json.loads(replica.run_py("import json; from noesis import secretbox; print(json.dumps(secretbox.get_secret('peer_token')))"))
    r = replica.http.get("/api/v1/replication/status", headers={"Authorization": f"Bearer {tok}"})
    assert r.status_code in (401, 403, 409)


def db_count(node: Node) -> int:
    con = sqlite3.connect(db(node))
    try:
        return con.execute("SELECT COUNT(*) FROM news_items").fetchone()[0]
    finally:
        con.close()


def test_previous_peer_pairing_moves_to_the_new_sync_without_pairing_again(duo):
    primary, replica = duo
    replica.stop()
    # 前の版の状態を作る: replication.json が無く、mirror に古い rows があり、DB に applied_seq の印が無い
    (replica.data / "replication.json").unlink()
    mirror = sqlite3.connect(replica.data / "peer" / "mirror.sqlite3")
    mirror.execute("CREATE TABLE IF NOT EXISTS rows (kind TEXT, id INTEGER, data TEXT)")
    mirror.execute("INSERT INTO rows VALUES ('items', 1, '{}')")
    mirror.commit()
    mirror.close()
    con = sqlite3.connect(db(replica))
    con.execute("DELETE FROM repl_meta WHERE k IN ('applied_seq', 'cluster_id', 'epoch')")
    con.commit()
    con.close()
    replica.proc = None
    replica.http = type(replica.http)(base_url=replica.url, timeout=30, headers={"X-Requested-With": "Noesis"})
    replica.start()
    cfg = json.loads((replica.data / "replication.json").read_text())
    assert cfg["role"] == "replica" and cfg["peer"]["url"] == primary.url      # つなぎ直しは要らない
    m = sqlite3.connect(replica.data / "peer" / "mirror.sqlite3")
    assert m.execute("SELECT name FROM sqlite_master WHERE name = 'rows'").fetchone() is None      # 写しの写しは捨てた
    m.close()
    replica.login_admin_again() if hasattr(replica, "login_admin_again") else None
    r = replica.http.post("/api/v1/auth/login", json={"username": "admin", "password": __import__("tests.peer_nodes", fromlist=["PASSWORD"]).PASSWORD})
    assert r.status_code == 200, r.text
    res = sync_ok(replica)
    assert res["steps"]["news"]["resets"] == 1      # 最初の取り直し（手元の DB は正本の写しになる）
    assert diff(db(primary), db(replica)) == {}
