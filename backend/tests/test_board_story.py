"""掲示板の「開発ごとのスレッド」と「人の言葉」（board_story.py・board_view.threads/thread）の試験。
目的: ①まとめの鍵（本文の work・refs・仕事の uid・古い stumble の work_id・無ければ「その他」）で 1 つの開発が 1 スレッドになる
②書き込みの種類ごとに人の言葉へ変わる（関門・マージ・つまずき・仕事・担当・質問と答え・延長は畳む） ③状態（進行中・関門で待ち・マージ済み・失敗・終わった）と絞り込み
④鍵の無い古い書き込みが読める形で残る ⑤読むだけで新しい書き込みを作らない。根拠: 利用者の依頼（2026-12-05「1 つの開発では掲示板みたいに見たい」）・docs/PLAN-board.md「スレッド」。外へ通信しない。
"""
from __future__ import annotations

import time

from sqlalchemy import func, select

from noesis import board_story as story
from noesis import db as news_db
from noesis.db import BoardPost
from tests.conftest import CSRF_HEADERS
from tests.test_board import _beats, grant, machine, make_task, p, pc, post, task  # noqa: F401
from tests.test_board_view import get


def row(kind, body, **kw):
    return {"id": 1, "uid": "u-aaaaaa", "kind": kind, "machine": kw.pop("machine", "pc-a"), "author": kw.pop("author", {"role": "worker"}), "task_uid": None, "thread": "", "refs": [], "body": body, "at": "2026-12-05T00:00:00Z", **kw}


def test_work_key_precedence():
    wk = story.work_of
    assert wk("message", {"work": "pr:ControlDeck#964"}, [], None, "m-1", "", {}) == "pr:ControlDeck#964"
    assert wk("message", {}, ["pr#12", "branch:feat/x"], None, "m-1", "", {}) == "branch:feat/x"      # refs の「種類:名前」だけ。pr#12 の形は鍵にしない
    assert wk("claim", {}, [], "t-1", "c-1", "", {"t-1": "team:t0007"}) == "team:t0007"      # 仕事が持つ work を、同じ仕事の書き込みも継ぐ
    assert wk("claim", {}, [], "t-1", "c-1", "", {}) == "task:t-1"
    assert wk("stumble", {"event": "occurred", "source": "gate", "work_id": "964"}, [], None, "s-1", "", {}) == "pr:ControlDeck#964"
    assert wk("stumble", {"event": "resolved", "fix": {"pr": "#964"}}, [], None, "s-2", "", {}) == "pr:ControlDeck#964"
    assert wk("stumble", {"event": "occurred", "source": "test"}, [], None, "s-3", "", {}) == "other"      # 鍵の無い古い書き込み
    assert wk("message", {"work": "bad key with spaces"}, [], None, "m-2", "", {}) == "other"
    assert wk("question", {}, [], None, "q-1", "th-1", {}) == "th-1"      # 質問は自分の thread
    assert story.work_label("pr:ControlDeck#964") == "PR #964（ControlDeck）" and story.work_label("other") == "その他"


def test_humanize_by_kind():
    h = story.humanize
    assert h(row("outcome", {"event": "gate_attempt", "passed": False, "flaky": ["a", "b"]}))["text"] == "関門: 不合格（揺れ 2 件）"
    assert h(row("outcome", {"event": "gate_attempt", "verdict": "pass"}))["text"] == "関門: 合格"
    assert h(row("outcome", {"event": "merged"}))["text"] == "マージしました"
    assert h(row("stumble", {"event": "occurred", "symptom": "ぶつかり: docs/HANDOFF.md", "source": "gate"}))["text"] == "つまずき: ぶつかり: docs/HANDOFF.md"
    assert "直りました" in h(row("stumble", {"event": "resolved", "fix": {"pr": "#9"}}))["text"]
    assert h(row("task", {"goal": "掲示板を作る", "title": "掲示板"}, author={"role": "dispatcher"}))["text"] == "仕事を作りました: 掲示板"
    assert h(row("claim", {"holder_machine": "pc-a"}, machine="noesis", author={"role": "system"}))["text"] == "pc-a が担当しました"
    q, a = h(row("question", {"text": "どちら？", "to": "mac-b"})), h(row("answer", {"text": "A"}, machine="human", author={"role": "user"}))
    assert q["text"] == "質問（mac-b へ）: どちら？" and q["tone"] == "ask" and a["text"] == "答え: A" and a["who"] == "あなた" and a["who_kind"] == "human"
    assert h(row("skill_use", {"skill": "x", "version": "1"}))["fold"] and h(row("outcome", {"event": "extended"}))["fold"]
    assert not h(row("outcome", {"event": "merged"}))["fold"]
    assert h(row("outcome", {"event": "unknown_new"}))["text"].startswith("出来事:")      # 知らない出来事でも落ちない


def test_status():
    now = time.time()
    st = story.status_of
    P = lambda k, b: {"kind": k, "body": b}  # noqa: E731
    assert st([P("outcome", {"event": "merged"})], "", now, now) == "merged"
    assert st([P("outcome", {"event": "gate_attempt", "passed": False})], "working", now, now) == "gate"
    assert st([P("outcome", {"event": "gate_attempt", "passed": False}), P("outcome", {"event": "gate_attempt", "passed": True})], "working", now, now) == "active"
    assert st([], "quarantined", now, now) == "failed" and st([], "completed", now, now) == "done"
    assert st([P("stumble", {"event": "occurred", "source": "gate"})], "", now - 5 * 86400, now) == "done"      # 古い関門のつまずきは終わったものとして畳む


def _stumble_gate(pr: str, symptom: str, uid_tag: str, **body):
    return p("stumble", {"fingerprint": f"pf-{uid_tag}aaaa", "event": "occurred", "source": "gate", "symptom": symptom, "work_id": pr, **body}, author={"cli": "controldeck", "role": "gate"})


def test_threads_group_one_development_and_other(client, pc):
    with news_db.session() as db:
        before = db.scalar(select(func.count()).select_from(BoardPost))
    t = task("関門を直す", work="pr:ControlDeck#964", title="関門の修正")
    assert post(pc, t)[0]["status"] == "ok"
    tid = t["uid"]
    post(pc,
         p("message", {"text": "着手します", "work": "pr:ControlDeck#964"}),
         p("outcome", {"event": "gate_attempt", "passed": False, "flaky": ["x"], "work": "pr:ControlDeck#964"}),
         _stumble_gate("964", "ぶつかり: docs/HANDOFF-board-and-skills.md", "one"),      # 鍵の無い古い形（work_id だけ）でも同じ PR へ
         p("outcome", {"event": "merged", "work": "pr:ControlDeck#964"}),
         p("message", {"text": "鍵の無い連絡"}),
         p("stumble", {"fingerprint": "pf-otherzzzz", "event": "occurred", "source": "test", "symptom": "試験が落ちた"}, author={"role": "gate"}),
         p("message", {"text": "別の開発", "work": "branch:feat/y"}))
    th = get(client, "threads").json()
    by = {x["key"]: x for x in th["threads"]}
    assert set(by) == {"pr:ControlDeck#964", "other", "branch:feat/y"}      # other には、権限を与えた監査（machine）も入る
    pr = by["pr:ControlDeck#964"]
    assert pr["n"] == 5 and pr["status"] == "merged" and pr["status_label"] == "マージ済み" and pr["has_stumble"] and pr["title"].startswith("PR #964（ControlDeck）") and "関門の修正" in pr["title"]
    assert pr["summary"] == "マージしました" and by["other"]["n"] == 3 and by["other"]["has_stumble"]
    assert th["filter_counts"][""] == 3 and th["filter_counts"]["stumble"] == 2 and th["filter_counts"]["done"] == 1
    assert [x["key"] for x in get(client, "threads?filter=stumble").json()["threads"]] and all(x["has_stumble"] for x in get(client, "threads?filter=stumble").json()["threads"])
    assert {x["key"] for x in get(client, "threads?filter=done").json()["threads"]} == {"pr:ControlDeck#964"}
    d = get(client, "thread?key=pr:ControlDeck%23964").json()
    assert [x["said"]["text"] for x in d["posts"]][-1] == "マージしました" and d["status"] == "merged" and d["label"] == "PR #964（ControlDeck）"
    assert any(x["said"]["text"].startswith("関門: 不合格") for x in d["posts"]) and any(x["said"]["text"].startswith("つまずき: ぶつかり") for x in d["posts"])
    assert d["task"]["uid"] == tid
    assert [x["said"]["text"] for x in get(client, "thread?key=other").json()["posts"]][-2:] == ["鍵の無い連絡", "つまずき: 試験が落ちた"]
    with news_db.session() as db:      # 読むだけ: 書き込みは増えない（足したのは今の 8 件だけ）
        assert db.scalar(select(func.count()).select_from(BoardPost)) == (before or 0) + 8


def test_task_claim_joins_work_thread_and_question_opens(client, pc):
    t = task("直す", work="team:t0007")
    assert post(pc, t)[0]["status"] == "ok"
    r = pc.post("/board/claim", {"task_uid": t["uid"]})
    assert r.status_code == 200
    post(pc, p("input_required", {"question": "進めてよいですか", "default_action": "進める"}, task_uid=t["uid"]))
    th = {x["key"]: x for x in get(client, "threads").json()["threads"]}
    assert set(th) == {"team:t0007", "other"} and th["team:t0007"]["needs_human"]
    d = get(client, "thread?key=team:t0007").json()
    assert "が担当しました" in " ".join(x["said"]["text"] for x in d["posts"] if x["kind"] == "claim")
    assert [q["text"] for q in d["open_questions"]] == ["進めてよいですか"]
    q = d["open_questions"][0]
    assert client.post("/api/v1/board/view/answer", json={"thread": q["thread"], "text": "進めて"}, headers=CSRF_HEADERS).status_code == 200
    d = get(client, "thread?key=team:t0007").json()
    assert d["open_questions"] == [] and not d["needs_human"] and d["posts"][-1]["said"]["text"] == "答え: 進めて"


def test_set_machine_audit_external_guard_and_replica(client, pc):
    # 目的: 管理者が機械の権限を切り替えられ、変更が板に監査として残る。外部の機械へ dispatch・gate・skills は付けられない。写しでは 409。根拠: 利用者の依頼（本番の ControlDeck へ権限を与える操作を画面から）
    put = lambda body: client.put("/api/v1/board/machines/pc-a", json=body, headers=CSRF_HEADERS)  # noqa: E731
    r = put({"roles": ["read", "post", "ask", "claim", "dispatch", "gate", "skills"]})
    assert r.status_code == 200 and "skills" in r.json()["roles"]
    d = get(client, "thread?key=other").json()
    said = [x["said"]["text"] for x in d["posts"] if x["kind"] == "machine"]
    assert said and "pc-a の権限を変えました" in said[-1] and "付けた: skills" in said[-1] and not d["posts"][-1]["said"]["fold"]
    n = len(d["posts"])
    assert put({"roles": ["read", "post", "ask", "claim", "dispatch", "gate", "skills"]}).status_code == 200      # 変えなければ監査は増えない
    assert len(get(client, "thread?key=other").json()["posts"]) == n
    bad = put({"trust": "external"})
    assert bad.status_code == 422 and "外部の機械には" in bad.json()["detail"]
    assert put({"roles": ["read", "post"], "trust": "external"}).status_code == 200
    bad = put({"roles": ["read", "gate"]})
    assert bad.status_code == 422 and "gate" in bad.json()["detail"]
    from noesis import replication
    orig = replication.is_passive
    replication.is_passive = lambda: True
    try:
        r = put({"roles": ["read"]})
    finally:
        replication.is_passive = orig
    assert r.status_code == 409 and "not_primary" in r.json()["detail"]


def test_events_py_bodies_read_as_human_text_and_title_the_thread(client, pc):
    # 目的: ControlDeck の events.py が実際に作る本文（ControlDeck #968 の test_board_auto.py と同じ形）が、人の言葉・状態・スレッドの題になる
    fail = {"event": "gate_attempt", "pr": 5, "passed": False, "verdict": "fail", "reason": "この変更で新しく落ちた 3 件・揺れ 2 件", "flaky": 2, "work": "pr:ControlDeck#5"}
    ok = {"event": "gate_attempt", "pr": 5, "passed": True, "verdict": "pass", "reason": "", "work": "pr:ControlDeck#5"}
    merged = {"event": "merged", "pr": 5, "work": "pr:ControlDeck#5"}
    pmf = {"event": "post_merge_fix", "pr": 5, "fix_pr": 6, "title": "機能を足す", "work": "pr:ControlDeck#5"}
    assert story.humanize(row("outcome", fail))["text"] == "関門: 不合格（揺れ 2 件）"
    assert story.humanize(row("outcome", ok))["text"] == "関門: 合格" and story.humanize(row("outcome", merged))["text"] == "マージしました"
    post(pc, *[p("outcome", b, refs=["pr#5"], author={"cli": "controldeck", "role": "gate"}) for b in (fail, ok, merged, pmf)])
    t = {x["key"]: x for x in get(client, "threads").json()["threads"]}["pr:ControlDeck#5"]
    assert t["status"] == "merged" and t["title"] == "PR #5（ControlDeck） 機能を足す" and t["n"] == 4
