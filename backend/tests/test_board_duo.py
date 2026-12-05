"""掲示板の障害の試験を、2 つのプロセス（本物の通信）で確かめる（段 1 の合格の条件）。

目的: ①板の表（書き込み・仕事・取得）が写しへ複製され、写しでは新しい取得・書き込みを断る ②取得したあとに正本を kill -9 → 再起動しても取得は残り、二重に取れない・取得の番号は有効のまま
③予定した切り替え（正本が替わる）のあと、切り替え前の取得の番号は新しい正本でも有効・新しい取得の番号は世代が上がり必ず大きい・旧い正本（いまは写し）は新しい取得を断る
④切り替えで失わない（送り箱の再送で同じ書き込みが 2 回入っても 1 件）。
根拠: ControlDeck docs/PLAN-board-and-skills.md 4 節 段 1 の合格条件（電源断・同時の取得・重複の送り・切り替えで失わない）・10 の 2（取得の番号に世代）・REPLICATION.md 6 章。
同じ 2 つの Noesis を上から順に使う 1 つの筋書き。外へ通信しない。
"""
from __future__ import annotations

import base64
import os
import signal
import uuid

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from tests.test_replication_switch_duo import duo, login, rep, restart, wait  # noqa: F401


def machine(node, name: str = "pc-duo") -> httpx.Client:
    """連携トークンを取って Bearer つきの client を返す（ControlDeck 役）。"""
    code = node.api("POST", "/link/pairing").json()["code"]
    pub = X25519PrivateKey.generate().public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    r = httpx.post(f"{node.url}/api/v1/link/pair", json={"code": code, "name": name, "public_key": base64.b64encode(pub).decode()}, timeout=30)
    assert r.status_code == 200, r.text
    g = node.api("PUT", f"/board/machines/{name}", json={"roles": ["read", "post", "ask", "claim", "dispatch", "gate"]})      # 既定では dispatch・gate は無い。管理者が明示して与える（写しは 409＝正本でだけ変えられる）
    assert g.status_code in (200, 409), g.text
    return httpx.Client(base_url=f"{node.url}/api/v1", headers={"Authorization": f"Bearer {r.json()['token']}"}, timeout=30)


def mk(kind: str, body: dict, **kw) -> dict:
    return {"uid": f"{kind}-{uuid.uuid4().hex[:14]}", "kind": kind, "sens": "public", "schema_v": 1, "author": {"role": "dispatcher"}, "body": body, **kw}


STATE: dict = {}


def test_board_replicates_and_replica_refuses_writes(duo):
    # 目的: 板の表が複製に乗る（同じ uid・同じ中身）。写しは新しい取得も書き込みも 409
    a, b = duo
    ca, cb = machine(a), machine(b)
    t = mk("task", {"goal": "複製の試験", "acceptance": [{"id": "t1", "text": "x"}]})
    assert ca.post("/board/posts", json={"posts": [t]}).json()["results"][0]["status"] == "ok"
    wait(lambda: any(x["uid"] == t["uid"] for x in cb.get("/board/tasks").json()["tasks"]), 90, "仕事が写しへ複製される")
    assert cb.post("/board/claim", json={}).status_code == 409
    assert cb.post("/board/posts", json={"posts": [mk("message", {"text": "x"})]}).status_code == 409
    STATE.update(task=t["uid"], ca=ca, cb=cb)


def test_claim_survives_kill_9_and_cannot_be_taken_twice(duo):
    # 目的: 取得のあとに kill -9 → 再起動しても取得（持ち主・番号・期限）は残り、別の機械は取れない。同じ番号で延長できる。取得の記録は 1 件
    a, b = duo
    ca = STATE["ca"]
    got = ca.post("/board/claim", json={"holder": {"cli": "claude", "role": "worker"}}).json()
    assert got["task"]["uid"] == STATE["task"] and got["token"] >> 32 == rep(a)["epoch"]
    STATE["tok1"] = got["token"]
    os.killpg(os.getpgid(a.proc.pid), signal.SIGKILL)
    a.proc.wait(timeout=20)
    restart(a)
    ca2 = machine(a, "mac-duo")      # 再起動後は別の機械が来る
    again = ca2.post("/board/claim", json={}).json()
    assert again["task"] is None
    tasks = ca2.get("/board/tasks", params={"state": "claimed"}).json()["tasks"]
    assert tasks[0]["token"] == got["token"] and tasks[0]["holder_machine"] == "pc-duo"
    assert ca.post(f"/board/tasks/{STATE['task']}/extend", json={"token": got["token"]}).status_code == 200
    claims = ca2.get("/board/posts", params={"kinds": "claim"}).json()["posts"]
    assert len(claims) == 1
    STATE["ca2"] = ca2


def test_duplicate_send_after_the_crash_is_one_post(duo):
    # 目的: 送り箱の重複の送り（応答が届かず同じ書き込みをもう一度）は 1 件
    a, _ = duo
    m = mk("message", {"text": "一度だけ"})
    r1 = STATE["ca"].post("/board/posts", json={"posts": [m]}).json()["results"][0]
    r2 = STATE["ca"].post("/board/posts", json={"posts": [m]}).json()["results"][0]
    assert (r1["status"], r2["status"]) == ("ok", "duplicate") and r1["id"] == r2["id"]


def test_planned_switch_keeps_old_token_and_raises_the_epoch(duo):
    # 目的: 正本が替わっても、切り替え前に取った番号は新しい正本で有効（取得済みの仕事は続く）。新しい取得の番号は世代が上がり必ず大きい。旧い正本は新しい取得を断る
    a, b = duo
    e0 = rep(a)["epoch"]
    login(b)
    wait(lambda: b.api("GET", "/peer").json()["replication"]["caught_up_at"], 60, "追いつく")
    b.http.post("/api/v1/replication/switch", timeout=30).raise_for_status()
    wait(lambda: rep(b)["role"] == "primary" and rep(a)["role"] == "replica", 90, "役割が入れ替わる")
    assert rep(b)["epoch"] == e0 + 1
    cb = machine(b, "other-duo")      # 別の名前の機械
    cb2 = machine(b, "pc-duo")      # 新しい正本にも同じ名前で繋ぐ（機械の名前＝つないだ名前）
    task = STATE["task"]
    assert cb2.post(f"/board/tasks/{task}/extend", json={"token": STATE["tok1"]}).status_code == 200      # 切り替え前の番号は有効（持ち主の名前も同じ）
    assert cb.post(f"/board/tasks/{task}/extend", json={"token": STATE["tok1"]}).status_code == 409      # 別の名前の機械は延長できない
    assert cb2.post(f"/board/tasks/{task}/transition", json={"to": "resume", "token": STATE["tok1"]}).status_code == 200
    got = cb.post("/board/claim", json={}).json()
    assert got["token"] >> 32 == e0 + 1 and got["token"] > STATE["tok1"]
    assert STATE["ca"].post("/board/claim", json={}).status_code in (401, 409, 403)      # 旧い正本は写しになった（新しい取得は断る。つないだ鍵は機械ごとなので 401 もありうる）
    assert machine(a, "pc-duo").post("/board/claim", json={}).status_code == 409
    wait(lambda: any(x["token"] == got["token"] for x in machine(a, "x1").get("/board/tasks").json()["tasks"]), 60, "新しい取得が旧い正本（写し）へ複製される")
