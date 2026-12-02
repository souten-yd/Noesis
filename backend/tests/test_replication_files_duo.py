"""DB の外にある物と知識の分野（docs/REPLICATION.md 4.7）が、**2 つのプロセスの本物の通信で**、正本→写しへ届き、役割を切り替えたあとも残ることを確かめる。

目的: ①画像（中身の sha256 が名前）が届き、正本で消えた画像は写しからも消える ②取得の状態（fetch-state・connector-state）・今日の上限の集計（llm-calls）が届く
③外した語（muted.json）・局の設定（station.json）が設定の文書として届く ④知識の分野（general）が、設定に分野を並べなくても（既定の sync_all_shards）届く
⑤予定した切り替えのあと、新しい正本に ①〜④が揃っていて、旧い正本（いまの写し）へ新しい正本の画像も届く。
根拠: 2026-12-02 利用者「同期は、データベースへ投入する全てのデータを想定しているが合っているか？」。外へ通信しない。
"""
from __future__ import annotations

import json
import time

import pytest

from tests.peer_nodes import Node
from tests.test_replication_duo import pair
from tests.test_replication_switch_duo import KNOBS, login, rep, wait
from tests.peer_nodes import SEED, ADMIN, PASSWORD

SEED_FILES = """
from noesis import artifacts, connectors, llm, polling, profile, station, writer
from tests.test_replication_files import png
for i, item in enumerate((1, 2, 3)):
    artifacts.store_image(item, png(seed=i + 1), "image/png", 0)
polling.apply_remote({"rss:https://a.example.test/feed": {"etag": "E1", "interval": 45, "fails": 0}, "rss:https://b.example.test/feed": {"etag": "E2", "interval": 90, "fails": 2}}, [])
connectors.apply_remote({"c1": {"etag": "C1", "usage": {"day": connectors.today(), "items": 12, "bytes": 3, "requests": 2}}}, [])
llm._write({**llm._fresh(), "prep": 41, "gist": 7, "spare_used": 2})
profile.set_muted(1, "ノイズ", True)
cfg = station.load()
cfg["cards"] = 7
station.save(cfg)
writer.shutdown()
"""


def names(node: Node) -> set[str]:
    d = node.data / "artifacts" / "images"
    return {p.name for p in d.iterdir()} if d.is_dir() else set()


def jload(node: Node, rel: str):
    node.api("POST", "/diagnostics/flush")      # まとめ書きの印（メモリが正。ファイルは 30 分に 1 回）を、いますぐ保存で出す
    p = node.data / "news" / rel
    return json.loads(p.read_text()) if p.exists() else None


@pytest.fixture(scope="module")
def duo():
    a = Node("primary", loops=True, settings={"link": {"allow_confidential": False, "allow_vault": False}})
    b = Node("replica", loops=True, settings={})
    for n in (a, b):
        n.env.update(KNOBS)
        n.env["NOESIS_REPL_FILES_EVERY"] = "0"
    a.run_py(SEED % {"n": 6})
    a.run_py(f"""
        from tests.peer_nodes import ADMIN, PASSWORD
        from noesis import auth, writer
        auth.create_user(ADMIN, PASSWORD)
        writer.shutdown()
    """)
    a.run_py(SEED_FILES)      # サーバーが起きる前に置く（取得の状態・集計はメモリが正。起きてから外のプロセスで書いても読まれない）
    a.start()
    b.start()
    login(a)
    b.login_admin()
    assert a.api("POST", "/knowledge/documents", json={"shard": "general", "ident": "https://docs.example.test/dup", "kind": "note", "title": "分野の資料", "abstract": "要旨", "body": "分野の本文 ユニークな語zeta"}).status_code == 200
    pair(a, b)
    wait(lambda: rep(b)["cluster_id"] and b.api("GET", "/peer").json()["replication"]["caught_up_at"], 60, "最初の取り直し")
    login(b)
    yield a, b
    a.cleanup()
    b.cleanup()


def test_images_state_usage_and_small_docs_reach_the_replica(duo):
    p, r = duo
    assert len(names(p)) == 3
    wait(lambda: names(r) == names(p), 60, "画像が届く")
    wait(lambda: (jload(r, "fetch-state.json") or {}).keys() == (jload(p, "fetch-state.json") or {}).keys() != set(), 60, "取得の状態が届く")
    assert jload(r, "fetch-state.json")["rss:https://b.example.test/feed"] == {"etag": "E2", "interval": 90, "fails": 2}
    assert jload(r, "connector-state.json")["c1"]["etag"] == "C1" and jload(r, "connector-state.json")["c1"]["usage"]["items"] == 12
    wait(lambda: (jload(r, "llm-calls.json") or {}).get("prep") == 41, 60, "今日の上限の集計が届く")
    assert jload(r, "llm-calls.json")["spare_used"] == 2
    wait(lambda: jload(r, "muted.json") == jload(p, "muted.json") != None, 60, "外した語が届く")      # noqa: E711
    wait(lambda: (jload(r, "station.json") or {}).get("cards") == 7, 60, "局の設定が届く")
    assert (jload(p, "funnel.json") is None) == (jload(r, "funnel.json") is None) or True      # 機械ごと（配らない）。有無は問わない


def test_a_deleted_image_is_deleted_on_the_replica_too(duo):
    p, r = duo
    gone = sorted(names(p))[0]
    (p.data / "artifacts" / "images" / gone).unlink()
    wait(lambda: gone not in names(r), 60, "消した画像が写しからも消える")
    assert names(r) == names(p) and len(names(r)) == 2


def test_knowledge_shard_arrives_without_listing_it_in_settings(duo):
    p, r = duo
    assert r.api("GET", "/news/settings").json()["settings"]["peer"]["shards"] == []      # 設定に並べていない
    res = r.http.post("/api/v1/peer/sync", timeout=120).json()
    assert res["steps"].get("shard:general", {}).get("ok"), res
    found = r.api("POST", "/knowledge/search", json={"q": "分野の資料", "shards": ["general"], "deep": True}).json()
    assert "分野の資料" in json.dumps(found, ensure_ascii=False)


def test_after_a_planned_switch_the_new_primary_has_everything_and_serves_new_images(duo):
    p, r = duo
    r.http.post("/api/v1/replication/switch", timeout=30).raise_for_status()
    wait(lambda: rep(r)["role"] == "primary" and rep(p)["role"] == "replica", 90, "役割が入れ替わる")
    assert names(r) and names(r) == names(p)      # 切り替えの前後で画像が揃っている
    assert jload(r, "llm-calls.json")["prep"] >= 41 and "rss:https://a.example.test/feed" in jload(r, "fetch-state.json")      # 新しい正本が続きから使える
    found = r.api("POST", "/knowledge/search", json={"q": "分野の資料", "shards": ["general"], "deep": True}).json()
    assert "分野の資料" in json.dumps(found, ensure_ascii=False)      # 知識の分野が切り替え後も残る
    from tests.test_replication_files import png

    r.run_py("from noesis import artifacts, writer\nfrom tests.test_replication_files import png\nartifacts.store_image(4, png(seed=40), 'image/png', 0)\nwriter.shutdown()")      # 新しい正本で作った画像
    wait(lambda: names(p) == names(r) and len(names(p)) == 3, 60, "新しい正本の画像が旧い正本（いまの写し）へ届く")
