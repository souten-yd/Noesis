"""スキルの台帳（skills.py・skills_router.py）の試験。1 つのプロセスの中（模擬の機械は FakeControlDeck と同じ連携トークン）。

目的: ①台帳は skills の権限のある機械だけが書け、秘密らしい値・形の誤りは断る ②比較して書く（古い rev は 409）・変わりが無ければ rev を増やさない
③ダウンロードしたスキルの同じ版の中身は変えられず、自作は上書きできる（rewrites） ④移行は一度だけ・同じ内容の 2 回目は何もしない・別の内容は replace が要り、直前の台帳を写しに残す・export で戻せる
⑤使った記録（板の skill_use）から、よく失敗する印・つまずきとの結び付き・自作の磨き込みの候補を客観の信号だけで出す（仕事の状態からも結果を読む）
⑥分かれた状態の突き合わせで rev の大きい側が勝つ。
根拠: ControlDeck docs/PLAN-board-and-skills.md の 3.4・10 の 7・12（利用者の決定 2026-12-03・12-05「スキルの台帳は Noesis の中・ダウンロードしたものは変えない・自作は磨き込み可・使った結果を記録して再評価」）。外へ通信しない。
"""
from __future__ import annotations

import sqlite3
import uuid

import pytest

from noesis import skills
from tests.conftest import CSRF_HEADERS
from tests.test_board import ALL_ROLES, grant, machine, task, uid


def installed(version="1.0+abc", tree="a" * 64, source="git", verdict="合格", **kw):
    return {"version": version, "enabled": True, "installed_at": "2026-12-05T00:00:00Z", "source": source, "ref": "abc", "tree_sha256": tree,
            "scan": {"verdict": verdict}, "grants": {"scope": ["opencode"], "scripts": False}, "approved_by": "souten", **kw}


@pytest.fixture()
def pc(client):
    m = machine(client, "pc-a")
    grant(client, "pc-a", [*ALL_ROLES, "skills"])
    return m


def state(m):
    r = m.get("/skills/ledger/state")
    assert r.status_code == 200, r.text
    return r.json()


def put(m, changes, rev=None):
    return m.http.put("/api/v1/skills/ledger/state", headers=m.h, json={"base_rev": state(m)["rev"] if rev is None else rev, "changes": changes, "by": "t"})


def test_write_needs_skills_role_and_default_machine_has_none(client):
    # 目的: 台帳へ書く権限は既定に入れず、管理者が与えた機械だけが書ける（読むのは read で足りる）
    m = machine(client, "fresh-x")
    assert m.get("/skills/ledger/state").status_code == 200
    r = put(m, {"installed": {"a": installed()}}, rev=0)
    assert r.status_code == 403 and "no_role" in r.text
    grant(client, "fresh-x", [*ALL_ROLES, "skills"])
    assert put(m, {"installed": {"a": installed()}}, rev=0).status_code == 200


def test_put_cas_and_noop_does_not_bump_rev(pc):
    # 目的: 古い rev の書き込みは 409。変わりの無い書き込みは rev を増やさない（QNAP の書き込み最小）
    assert put(pc, {"custom": {"c": {"id": "c", "source": "folder", "version": "1"}}}).json() == {"rev": 1, "changed": 1}
    assert put(pc, {"custom": {"c": {"id": "c", "source": "folder", "version": "1"}}}).json() == {"rev": 1, "changed": 0}
    r = put(pc, {"custom": {"c": None}}, rev=0)
    assert r.status_code == 409 and "stale_rev" in r.text
    assert put(pc, {"custom": {"c": None}}).json()["rev"] == 2
    assert state(pc)["sections"]["custom"] == {}


def test_secret_and_bad_shapes_refused(pc):
    # 目的: 秘密らしい値・知らない区画・形の誤りは台帳に残さない
    key = "sk-" + "a1b2c3d4e5" * 4
    assert put(pc, {"installed": {"a": installed(note=key)}}).status_code == 422
    assert put(pc, {"nope": {"a": {}}}).status_code == 422
    assert put(pc, {"installed": {"bad key!": installed()}}).status_code == 422
    assert put(pc, {"installed": {"a": "x"}}).status_code == 422
    assert state(pc)["rev"] == 0


def test_downloaded_version_is_immutable_but_own_can_be_polished(pc):
    # 目的: ダウンロードした（git）スキルの同じ版の中身は変えられない。自作（folder・bundled）は上書きでき rewrites が残る
    assert put(pc, {"installed": {"dl": installed(tree="a" * 64), "own": installed(source="folder", tree="b" * 64)}}).status_code == 200
    r = put(pc, {"installed": {"dl": installed(tree="c" * 64)}})
    assert r.status_code == 409 and "immutable_version" in r.text
    assert put(pc, {"installed": {"own": installed(source="folder", tree="d" * 64)}}).status_code == 200
    rows = {s["id"]: s for s in pc.http.get("/api/v1/skills", headers=pc.h).json()["skills"]}
    assert rows["own"]["versions"][0]["rewrites"] == 1 and rows["dl"]["versions"][0]["rewrites"] == 0
    assert rows["dl"]["origin"] == "download" and rows["own"]["origin"] == "own"
    assert rows["dl"]["versions"][0]["tree_sha256"] == "a" * 12      # 拒まれた書き込みは残らない


def test_migrate_once_idempotent_replace_and_export(pc):
    # 目的: 移行は一度だけ（同じ内容は何もしない）・別の内容は replace の明示が要り、直前の台帳は写しに残る・export で全部取り出せる（戻せる）
    st = {"installed": {"a": installed()}, "custom": {"c": {"id": "c", "source": "folder", "version": "1"}}, "candidates": {}, "deep_ng": {}, "kill_switch": {}}
    dg = skills.digest_of(st)
    body = {"state": st, "digest": dg, "by": "t"}
    r = pc.post("/skills/ledger/migrate", body)
    assert r.status_code == 200 and r.json()["status"] == "migrated"
    assert pc.post("/skills/ledger/migrate", body).json()["status"] == "already"
    assert pc.post("/skills/ledger/migrate", {**body, "digest": "0" * 64}).status_code == 422
    st2 = {**st, "installed": {"b": installed(tree="e" * 64)}}
    b2 = {"state": st2, "digest": skills.digest_of(st2), "by": "t"}
    r = pc.post("/skills/ledger/migrate", b2)
    assert r.status_code == 409 and "ledger_not_empty" in r.text
    assert pc.post("/skills/ledger/migrate", {**b2, "replace": True}).json()["status"] == "migrated"
    assert set(state(pc)["sections"]["installed"]) == {"b"}
    snaps = pc.get("/skills/ledger/export").json()
    assert snaps["digest"] == skills.digest_of(st2)
    assert len(skills.snapshots()) == 1
    # 写しの中に元の台帳が丸ごと残る
    from noesis import db as news_db
    from noesis.db import SkillDoc
    import json
    with news_db.session() as db:
        row = db.scalars(__import__("sqlalchemy").select(SkillDoc).where(SkillDoc.section == "_snapshot")).one()
        assert "a" in json.loads(row.body)["state"]["installed"]


def post_use(m, skill, version, run, outcome=None, stumble=None, task_uid=None):
    body = {"skill": skill, "version": version, "run": run, "agent": "opencode"}
    if outcome:
        body["outcome"] = outcome
    if stumble:
        body["stumble"] = stumble
    p = {"uid": uid("su"), "kind": "skill_use", "sens": "public", "body": body}
    if task_uid:
        p["task_uid"] = task_uid
    r = m.post("/board/posts", {"posts": [p]})
    assert r.status_code == 200 and r.json()["results"][0]["status"] == "ok", r.text


def test_evaluation_flags_failures_stumbles_and_polish(pc):
    # 目的: 失敗が多いスキルに印・同じつまずきに結び付くスキルに印・自作なら磨き込みの候補。ダウンロードは「変えない」ので見直しの案内だけ。成功だけのスキルには印が付かない
    assert put(pc, {"installed": {"own": installed(source="folder", tree="b" * 64), "dl": installed(tree="a" * 64), "good": installed(tree="f" * 64, source="bundled")}}).status_code == 200
    for i in range(6):
        post_use(pc, "own", "1.0+abc", f"r{i}", "failure" if i < 4 else "success", stumble="fp-tests-1" if i < 4 else None)
        post_use(pc, "dl", "1.0+abc", f"d{i}", "failure" if i < 4 else "success")
        post_use(pc, "good", "1.0+abc", f"g{i}", "success")
    rows = {s["id"]: s for s in pc.http.get("/api/v1/skills", headers=pc.h).json()["skills"]}
    own = {f["kind"] for f in rows["own"]["flags"]}
    assert {"often_fails", "stumble_linked", "polish_candidate"} <= own
    assert {f["kind"] for f in rows["dl"]["flags"]} == {"often_fails", "review_only"}
    assert rows["good"]["flags"] == [] and rows["good"]["stats"]["failure_rate"] == 0
    assert rows["own"]["stats"]["stumbles"] == {"fp-tests-1": 4}
    out = pc.post("/skills/ledger/evaluate", {}).json()
    assert out["flagged"] == ["dl", "own"]
    assert pc.post("/skills/ledger/evaluate", {}).json()["changed"] == 0      # 印が変わらなければ書かない


def test_result_read_from_task_state_and_explicit_beats_it(pc):
    # 目的: 明示の結果が無い使用は、仕事の状態（客観）から success/failure を読む。明示の失敗は仕事が完了でも失敗のまま
    assert put(pc, {"installed": {"s": installed(tree="a" * 64)}}).status_code == 200
    t = task()
    assert pc.post("/board/posts", {"posts": [t]}).json()["results"][0]["status"] == "ok"
    post_use(pc, "s", "1.0+abc", "x1", task_uid=t["uid"])
    post_use(pc, "s", "1.0+abc", "x2", outcome="failure", task_uid=t["uid"])
    from noesis import db as news_db
    from noesis.db import BoardTask
    with news_db.session() as db:
        db.get(BoardTask, t["uid"]).state = "completed"
        db.commit()
    s = {x["id"]: x for x in pc.http.get("/api/v1/skills", headers=pc.h).json()["skills"]}["s"]
    assert s["stats"]["success"] == 1 and s["stats"]["failure"] == 1


def test_merge_prefers_higher_rev_and_adds_missing_versions(client):
    # 目的: 分かれた状態の突き合わせ。rev の大きい文書を採り、無い版は足し、ダウンロードの版は今の側を変えない
    con = sqlite3.connect(":memory:")
    for ddl in ("CREATE TABLE skill_docs (section TEXT, key TEXT, body TEXT, rev INT, updated_at TEXT, updated_by TEXT, PRIMARY KEY (section, key))",
                "CREATE TABLE skill_versions (skill_id TEXT, version TEXT, origin TEXT, source TEXT, ref TEXT, tree_sha256 TEXT, verdict TEXT, scan TEXT, grants TEXT, approved_by TEXT, approved_at TEXT, rewrites INT, machine TEXT, created_at TEXT, PRIMARY KEY (skill_id, version))"):
        con.execute(ddl)
    con.execute("INSERT INTO skill_docs VALUES ('installed','a','{\"v\":1}',3,'2026-12-05T00:00:00Z','x')")
    con.execute("INSERT INTO skill_versions VALUES ('a','1','download','git','','t1','','{}','{}','',' ',0,'m','')")
    log = {"add": [], "dup": []}
    skills.merge_apply(con, {"docs": [{"section": "installed", "key": "a", "body": "{\"v\":2}", "rev": 2, "updated_at": "z", "updated_by": "y"},
                                      {"section": "installed", "key": "b", "body": "{\"v\":9}", "rev": 1, "updated_at": "z", "updated_by": "y"}],
                            "versions": [{"skill_id": "a", "version": "1", "origin": "download", "tree_sha256": "other", "rewrites": 5}, {"skill_id": "a", "version": "2", "origin": "download", "tree_sha256": "t2", "rewrites": 0}]},
                       log["add"].append, log["dup"].append, lambda *a: None)
    assert con.execute("SELECT body FROM skill_docs WHERE key='a'").fetchone()[0] == '{"v":1}'
    assert con.execute("SELECT 1 FROM skill_docs WHERE key='b'").fetchone()
    assert con.execute("SELECT tree_sha256 FROM skill_versions WHERE version='1'").fetchone()[0] == "t1"
    assert con.execute("SELECT 1 FROM skill_versions WHERE version='2'").fetchone()
