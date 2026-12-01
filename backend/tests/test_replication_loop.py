"""写しの自動の追いつき（replica.loop）を、2 つのプロセスで確かめる。利用者の操作は「最初につなぐ」だけ（手動の同期を押さない）。

目的: つないだだけで、写しが自動で全部の取り直しをして追いつき、その後の正本の変更も自動で届く（手動の /peer/sync を一度も呼ばない）。写しは取得もしない。
根拠: 2026-12-01 利用者の方針「ユーザの負担を最小限に」（役割・取り込み・取り直し・遅れの回復は全部自動）。
"""
from __future__ import annotations

import sqlite3
import time

import pytest

from tests.peer_nodes import SEED, Node
from tests.test_replication_duo import db, diff, pair, repl_latest


@pytest.fixture(scope="module")
def duo():
    primary = Node("loop-primary", settings={"link": {"allow_confidential": False}})
    replica = Node("loop-replica", loops=True, settings={"peer": {"shards": []}})
    replica.env["NOESIS_REPL_IDLE"] = "2"
    primary.run_py(SEED % {"n": 5})
    primary.start()
    replica.start()
    primary.login_admin()
    replica.login_admin()
    yield primary, replica
    primary.cleanup()
    replica.cleanup()


def wait_equal(primary: Node, replica: Node, timeout: float = 60.0) -> None:
    end = time.time() + timeout
    while time.time() < end:
        try:
            if diff(db(primary), db(replica)) == {}:
                return
        except sqlite3.Error:
            pass      # 差し替えの瞬間
        time.sleep(0.5)
    raise AssertionError(f"自動では追いつきませんでした: {diff(db(primary), db(replica))}")


def test_pairing_alone_makes_the_replica_follow_automatically(duo):
    primary, replica = duo
    pair(primary, replica)      # 利用者の操作はこれだけ
    wait_equal(primary, replica)
    assert replica.api("GET", "/peer").json()["replication"]["resets"] == 1
    primary.run_py("""
        from datetime import datetime, timezone
        from noesis import db as news_db, sources, store, writer
        with news_db.session() as db:
            store.upsert_items(db, [sources.make_item(kind="news", source="s", source_key="s", title="あとから", url="https://news.example.test/later", summary="x", image=None, published=datetime.now(timezone.utc))])
            db.commit()
        writer.shutdown()
    """)
    wait_equal(primary, replica)      # 手動の同期なしで、続きが届く
    assert replica.api("GET", "/peer").json()["replication"]["resets"] == 1
    st = replica.api("GET", "/peer").json()
    assert st["fetch_paused"] is True and st["attention"] == "" and st["lag"]["news"] == 0
    assert st["replication"]["fk_violations"] == 0
    assert repl_latest(primary) >= 1
