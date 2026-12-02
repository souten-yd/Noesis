"""役割の切り替え（段 R3）を、**2 つのプロセスを別のポート・別の置き場で起こして本物の通信で**確かめる。

目的: ①予定した切り替え（両方動いている）でデータが失われず、世代が +1・役割が入れ替わり・送り箱が空になる ②切り替えの途中で止まれば、元の正本が書き込みを再開する
③正本が落ちたら写しが自動で昇格し、取得・分析を始める ④通信だけが切れて両方が書いた（分かれた）あと、戻ると 1 つに合う（重複なし・足りない記事なし・負けた側の前の DB が残る）
⑤好みの正本が写しなら、追いついて一定時間後に自動で戻す。
根拠: docs/REPLICATION.md 6 章・15 章（R3）、2026-12-01 利用者の方針（落ちたら自動で昇格・ユーザの負担は最小限・データの安全が最優先）。
上から順に進む 1 つの筋書き（同じ 2 つの Noesis を使い回す）。時間は環境変数で短くしてある。外へ通信しない。
"""
from __future__ import annotations

import json
import sqlite3
import time

import httpx
import pytest

from tests.peer_nodes import ADMIN, PASSWORD, SEED, Node
from tests.test_replication_duo import db, diff, pair, sync_ok

KNOBS = {"NOESIS_REPL_TICK": "1", "NOESIS_REPL_IDLE": "1", "NOESIS_REPL_PROMOTE_SECONDS": "8", "NOESIS_REPL_SWITCH_SECONDS": "25", "NOESIS_REPL_RETURN_SECONDS": "6"}

ADD = """
from datetime import datetime, timezone
from noesis import db as news_db, sources, store
from noesis.db import Entity, Relationship
now = datetime.now(timezone.utc)
with news_db.session() as db:
    store.upsert_items(db, [sources.make_item(kind="news", source="s", source_key="s", title=t, url=u, summary="要約", image=None, published=now) for t, u in %(items)r])
    old = db.query(Entity).filter(Entity.key == 'thing0').one()
    es = [Entity(key=k, name=k, type="software") for k in %(ents)r]
    db.add_all(es)
    db.flush()
    db.add_all([Relationship(subject_id=old.id, object_id=e.id, type="uses", status="extracted", confidence=0.5) for e in es])
    db.commit()
from noesis import writer
writer.shutdown()
"""


def wait(fn, timeout: float = 60, what: str = ""):
    end = time.monotonic() + timeout
    last = None
    while time.monotonic() < end:
        try:
            last = fn()
            if last:
                return last
        except Exception as exc:  # noqa: BLE001
            last = exc
        time.sleep(0.4)
    raise AssertionError(f"待っても条件になりません: {what} 最後の値={last!r}")


def rep(node: Node) -> dict:
    return json.loads((node.data / "replication.json").read_text())


def login(node: Node) -> None:
    r = node.http.post("/api/v1/auth/login", json={"username": ADMIN, "password": PASSWORD})
    assert r.status_code == 200, r.text


def restart(node: Node) -> None:
    node.proc = None
    node.http = httpx.Client(base_url=node.url, timeout=30, headers={"X-Requested-With": "Noesis"})
    node.start()
    login(node)


def urls(node: Node) -> list[str]:
    con = sqlite3.connect(db(node))
    try:
        return [r[0] for r in con.execute("SELECT url FROM news_items")]
    finally:
        con.close()


def keys(path) -> list[str]:
    con = sqlite3.connect(path)
    try:
        return [r[0] for r in con.execute("SELECT key FROM entities")]
    finally:
        con.close()


def peer_token(node: Node) -> str:
    return json.loads(node.run_py("import json; from noesis import secretbox; print(json.dumps(secretbox.get_secret('peer_token')))"))


@pytest.fixture(scope="module")
def duo():
    a = Node("primary", loops=True, settings={"link": {"allow_confidential": True, "allow_vault": False}})
    b = Node("replica", loops=True, settings={"peer": {"shards": []}})
    for n in (a, b):
        n.env.update(KNOBS)
    a.run_py(SEED % {"n": 6})
    a.run_py("""
        from tests.peer_nodes import ADMIN, PASSWORD
        from noesis import auth, writer
        auth.create_user(ADMIN, PASSWORD)
        writer.shutdown()
    """)
    a.start()
    b.start()
    login(a)
    b.login_admin()
    pair(a, b)
    wait(lambda: rep(b)["cluster_id"] and b.api("GET", "/peer").json()["replication"]["caught_up_at"], 60, "最初の取り直し")
    wait(lambda: a.api("GET", "/peer").json()["paired"], 60, "正本も相手の道（hello で届く）を持つ")      # 持つ前に「いま切り替える」を押すと 409
    login(b)
    yield a, b
    a.cleanup()
    b.cleanup()


def test_planned_switch_loses_nothing_and_swaps_roles(duo):
    p, r = duo
    first_epoch = rep(p)["epoch"]
    assert first_epoch == 1
    star = r.api("POST", "/news/items/1/action", json={"action": "star", "on": True})      # 写しの操作（送り箱）
    assert star.status_code == 200
    p.run_py(ADD % {"items": [("新記事A", "https://n.example.test/pre/a")], "ents": ["pre-ent"]})      # 正本だけにある最新の書き込み
    r.http.post("/api/v1/replication/switch", timeout=30).raise_for_status()
    wait(lambda: rep(r)["role"] == "primary" and rep(p)["role"] == "replica", 90, "役割が入れ替わる")
    assert rep(r)["epoch"] == 2 and rep(p)["epoch"] == 2      # 世代 +1
    assert "https://n.example.test/pre/a" in urls(r)      # 切り替えの前に正本にあった書き込みが失われていない
    con = sqlite3.connect(db(r))
    assert con.execute("SELECT COUNT(*) FROM news_actions WHERE item_id = 1 AND action = 'star'").fetchone()[0] == 1      # 送り箱の操作が 1 回だけ当たっている
    con.close()
    assert not (r.data / "replication_outbox.sqlite3").exists() or sqlite3.connect(r.data / "replication_outbox.sqlite3").execute("SELECT COUNT(*) FROM ops WHERE state='pending'").fetchone()[0] == 0
    r.api("PUT", "/news/prefs", json={"display": {"accent": "#334455"}}).raise_for_status()      # 新しい正本で書ける
    wait(lambda: diff(db(r), db(p)) == {}, 60, "旧い正本が写しとして同じ中身になる")
    assert rep(p)["peer"]["url"] == r.url and rep(p)["fence"] is None      # 旧い正本は止まりを引きずらない（切り替えの途中の見張りが古い読みで止め直す競合の回帰）
    assert p.api("PUT", "/news/prefs", json={"display": {"accent": "#111111"}}).status_code in (200, 401, 403)      # 写しの操作は送り箱へ（正本へ届く）


def test_interrupted_switch_resumes_the_original_primary(duo):
    p, r = duo      # いまの正本は r・写しは p。r の側から始めた切り替えの途中で、相手（p）が落ちたつもりで、手順の中ほどで止める
    tok = peer_token(p)      # 写し p が正本 r へ持つ鍵（r が p へ持つ鍵は、同じ道の逆向き＝変えずに渡す）
    cfg = rep(r)
    body = {"cluster_id": cfg["cluster_id"], "epoch": cfg["epoch"], "auto": False, "port": p.port, "name": "t", "token": peer_token(r), "fingerprint": "f"}
    res = httpx.post(f"{r.url}/api/v1/replication/switch/begin", json=body, headers={"Authorization": f"Bearer {tok}"}, timeout=30)
    assert res.status_code == 200, res.text
    blocked = r.api("PUT", "/news/prefs", json={"display": {"accent": "#999999"}})
    assert blocked.status_code == 503      # 書き込みを止めている（読むだけ）
    assert r.api("GET", "/news/prefs").status_code == 200
    wait(lambda: r.api("PUT", "/news/prefs", json={"display": {"accent": "#888888"}}).status_code == 200, 60, "時間切れで元の正本が再開する")
    wait(lambda: rep(r)["fence"] is None, 20, "止めの印が片づく")      # 見張りが次の周期で消す（効き目は期限の時点で切れている）
    assert rep(r)["role"] == "primary" and rep(r)["epoch"] == 2


def test_primary_down_replica_promotes_automatically_and_starts_fetching(duo):
    p, r = duo      # 正本は r。r を落とし、写し p が自動で正本になる
    wait(lambda: p.api("GET", "/peer").json()["replication"]["caught_up_at"], 30)
    r.proc.kill()
    r.proc.wait(timeout=30)
    wait(lambda: rep(p)["role"] == "primary", 60, "写しが昇格する")
    cfg = rep(p)
    assert cfg["epoch"] == 3 and cfg["promoted_at"] and cfg["last_seen_primary_seq"] > 0
    out = p.run_py("from noesis import rest, replication; print(rest.blocks_fetch(), rest.blocks_analysis(), replication.is_passive())")
    assert out.strip() == "False False False"      # 取得・分析を始める
    notes = p.api("GET", "/peer").json()["replication"]["switch"]["attention"]
    assert any("正本になりました" in n for n in notes)      # 要対応に知らせの 1 行
    assert p.api("PUT", "/news/prefs", json={"display": {"accent": "#777777"}}).status_code == 200


def test_split_brain_is_merged_into_one_without_loss_or_duplicates(duo):
    p, r = duo      # p は世代 3 の正本。r は世代 2 の正本のまま落ちている（通信が切れて両方が書いた状態を、書き込みを済ませてから戻して作る）
    shared = ("共通の記事", "https://n.example.test/split/shared")
    p.run_py(ADD % {"items": [("勝ち側の記事", "https://n.example.test/split/winner"), shared], "ents": ["winner-ent", "shared-ent"]})
    r.run_py(ADD % {"items": [("負け側の記事", "https://n.example.test/split/loser"), shared], "ents": ["loser-ent", "shared-ent"]})
    # 両方が検索テーマを足し、同じ id（ch9）がぶつかる（2026-12-02 利用者: 取得先の差分同期。正本＝勝った側の id を残し、相手を振り直す）
    CH = """
from datetime import datetime, timezone
from noesis import channels, db as news_db, sources, store, writer
cfg = channels.load()
channels.save({**cfg, "channels": cfg["channels"][:3] + [{"id": "ch9", "name": %(name)r, "color": "#38bdf8", "include": [%(name)r], "exclude": [], "kinds": [], "lang": "both", "limit": 6, "search": True}]})
with news_db.session() as db:
    store.upsert_items(db, [sources.make_item(kind="news", source="s", source_key="search:ch9:hn", title="検索の記事", url=%(url)r, summary="", image=None, published=datetime.now(timezone.utc))])
    db.commit()
writer.shutdown()
"""
    p.run_py(CH % {"name": "勝ち側のテーマ", "url": "https://n.example.test/split/ch-winner"})
    r.run_py(CH % {"name": "負け側のテーマ", "url": "https://n.example.test/split/ch-loser"})
    r_before = urls(r)
    restart(r)      # 戻ってくる（世代 2 のまま正本）
    wait(lambda: rep(r)["role"] == "replica" and rep(p)["last"] and rep(p)["last"]["kind"] == "merge", 120, "突き合わせが終わる")
    wait(lambda: r.api("GET", "/peer").json()["replication"]["caught_up_at"] and diff(db(p), db(r)) == {}, 120, "負けた側が写しとして同じ中身になる")
    got = urls(p)
    assert len(got) == len(set(got))      # 重複なし
    assert set(got) >= set(r_before) | {"https://n.example.test/split/winner", "https://n.example.test/split/shared"}      # 足りない記事なし（負けた側の分も勝った側にある）
    assert got.count("https://n.example.test/split/shared") == 1
    ks = keys(db(p))
    assert {"winner-ent", "loser-ent", "shared-ent"} <= set(ks) and len(ks) == len(set(ks))
    con = sqlite3.connect(db(p))
    assert con.execute("SELECT COUNT(*) FROM relationships r JOIN entities e ON e.id = r.object_id WHERE e.key = 'loser-ent'").fetchone()[0] == 1      # 関係も、鍵で付け替えて足された
    con.close()
    kept = sorted(r.data.glob("replication/diverged-*/news.sqlite3"))
    assert kept and "https://n.example.test/split/loser" in [x[0] for x in sqlite3.connect(kept[-1]).execute("SELECT url FROM news_items")]      # 負けた側の前の DB が残る
    assert p.api("GET", "/peer").json()["replication"]["switch"]["last"]["kind"] == "merge"
    assert rep(r)["epoch"] == rep(p)["epoch"] == 3
    chans = json.loads((p.data / "news" / "channels.json").read_text())["channels"]
    by = {c["id"]: c["name"] for c in chans}
    assert by["ch9"] == "勝ち側のテーマ" and by["ch9-2"] == "負け側のテーマ"      # 正本の id を残し、負けた側は新しい id
    con = sqlite3.connect(db(p))
    keys_of = dict(con.execute("SELECT url, source_key FROM news_items WHERE url LIKE 'https://n.example.test/split/ch-%'").fetchall())
    con.close()
    assert keys_of == {"https://n.example.test/split/ch-winner": "search:ch9:hn", "https://n.example.test/split/ch-loser": "search:ch9-2:hn"}      # 記事の参照も付け替わる
    wait(lambda: json.loads((r.data / "news" / "channels.json").read_text()) == json.loads((p.data / "news" / "channels.json").read_text()), 60, "負けた側（写し）にも合わせた設定が届く")


def test_preferred_primary_gets_the_role_back_automatically(duo):
    p, r = duo      # 好みの正本を r にする → r が追いついたまま一定時間たつと、自動で正本へ戻る
    login(r)
    r.api("PUT", "/replication/settings", json={"preferred": "self"}).raise_for_status()
    wait(lambda: rep(r)["role"] == "primary" and rep(p)["role"] == "replica", 120, "好みの正本へ自動で戻る")
    assert rep(r)["epoch"] == 4
    assert rep(p)["preferred"] == rep(r)["preferred"] != ""      # 好みは相手へも伝わる
    wait(lambda: diff(db(r), db(p)) == {}, 60, "同じ中身")


def test_switch_killed_at_any_point_ends_with_exactly_one_primary_and_no_loss(duo):
    p, r = duo      # 正本は r・写しは p。写し（切り替えを動かす側）を、正本が書き込みを止めた直後に kill -9 する（途中のどこかで落ちた状態）
    login(p)
    before = set(urls(r))
    p.must_ok(p.http.post("/api/v1/replication/switch", timeout=30))
    wait(lambda: rep(r)["fence"] is not None or rep(p)["role"] == "primary", 30, "切り替えが始まる")
    p.proc.kill()
    p.proc.wait(timeout=30)
    time.sleep(1)
    restart(p)

    def settled() -> bool:
        a, b = rep(p), rep(r)
        return {a["role"], b["role"]} == {"primary", "replica"} and a["fence"] is None and b["fence"] is None and a["epoch"] == b["epoch"]
    wait(settled, 150, "どちらか 1 つだけが正本に戻る")
    prim, back = (p, r) if rep(p)["role"] == "primary" else (r, p)
    wait(lambda: back.api("GET", "/peer").json()["replication"]["caught_up_at"] and diff(db(prim), db(back)) == {}, 120, "同じ中身")
    got = urls(prim)
    assert len(got) == len(set(got)) and set(got) >= before      # 失われない・重複しない


def test_pairing_a_long_idle_empty_machine_does_not_promote_during_the_first_copy_and_then_switches_as_planned():
    """R5 の実機（2026-12-02）: 長く動いていた空の QNAP を、データのある PC につないだら、2 分で「届かないため正本になりました」。
    ペアリング直後・最初の取り直しの最中に正本へ一時届かなくても昇格せず、追いついたあと予定した切り替えで好みの正本（空だった側）へ移る。"""
    import os
    import signal

    a = Node("r5-primary", loops=True, settings={"link": {"allow_confidential": True, "allow_vault": False}})
    b = Node("r5-empty", loops=True, settings={"peer": {"shards": []}})
    for n in (a, b):
        n.env.update(KNOBS)
    try:
        a.run_py(SEED % {"n": 6})
        a.run_py("""
            from tests.peer_nodes import ADMIN, PASSWORD
            from noesis import auth, writer
            auth.create_user(ADMIN, PASSWORD)
            writer.shutdown()
        """)
        a.start()
        b.start()
        login(a)
        b.login_admin()
        time.sleep(10)      # 昇格の時間（8 秒）より長く、空のまま動き続けていた機械
        pair(a, b)
        os.kill(a.proc.pid, signal.SIGSTOP)      # 最初の取り直しの最中に、正本が一時答えない（大きな写真を作っている）
        time.sleep(4)
        os.kill(a.proc.pid, signal.SIGCONT)
        wait(lambda: rep(b)["cluster_id"] and b.api("GET", "/peer").json()["replication"]["caught_up_at"], 90, "最初の取り直し")
        assert rep(b)["role"] == "replica" and rep(a)["role"] == "primary" and rep(b)["epoch"] <= rep(a)["epoch"]      # 昇格していない
        login(b)
        b.api("PUT", "/replication/settings", json={"preferred": "self"}).raise_for_status()
        wait(lambda: rep(b)["role"] == "primary" and rep(a)["role"] == "replica", 120, "追いついたあと予定した切り替えで好みの正本になる")
        assert (rep(b)["last"] or {}).get("reason") != "auto"      # 届かない昇格ではない
        wait(lambda: diff(db(a), db(b)) == {}, 60, "同じ中身")
    finally:
        a.cleanup()
        b.cleanup()
