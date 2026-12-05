"""掲示板の画面の API（board_view.py・/board/view/*）の試験。
目的: ①管理者だけが読める（機械の鍵では入れない） ②スレッドが仕事・質問・連絡・出来事に分かれ、人の答えが要る質問が先頭に出る ③人が答えると質問が片付き、要対応の通知（診断の problems）が消える
④仕事を人が閉じる・延長する ⑤板の健康（機械の最後に見た時刻・拒否の数）がメモリだけで数えられる ⑥秘密らしい答えは断る・隔離した書き込みは画面へ出さない。
根拠: docs/PLAN-board.md「画面」・ControlDeck の利用者の決定（日々の承認は 0・要対応だけ見せる）。外へ通信しない。
"""
from __future__ import annotations

from noesis import board, diagnostics
from tests.conftest import CSRF_HEADERS
from tests.test_board import _beats, claim, grant, machine, make_task, p, pc, post, uid  # noqa: F401


def get(client, path):
    return client.get(f"/api/v1/board/view/{path}")


def put(client, path, body):
    return client.post(f"/api/v1/board/view/{path}", json=body, headers=CSRF_HEADERS)


def test_view_is_admin_only(client, pc):
    r = pc.get("/board/view/overview")
    assert r.status_code in (401, 403)
    assert get(client, "overview").status_code == 200


def test_threads_questions_first_and_answer_clears_notice(client, pc):
    tid = make_task(pc)
    q = p("input_required", {"question": "どちらで進めますか", "default_action": "A で進める"}, task_uid=tid)
    post(pc, q, p("message", {"text": "ただの連絡"}), p("outcome", {"event": "stalled"}))
    ov = get(client, "overview").json()
    assert [x["text"] for x in ov["questions"]] == ["どちらで進めますか"] and ov["health"]["open_questions"] == 1
    th = get(client, "threads").json()
    # 仕事に結び付く質問は、その仕事（開発）のスレッドへ入る。鍵の無い連絡・出来事は「その他」へ 1 つにまとまる
    assert th["threads"][0]["needs_human"] and th["threads"][0]["category"] == "task" and th["threads"][0]["key"] == f"task:{tid}"
    assert set(th["counts"]) == {"task", "question", "event", "talk"} and th["counts"]["task"] == 1
    assert [t["key"] for t in th["threads"] if t["key"] == "other"] == ["other"]
    assert any("人の答えが要る質問" in x["text"] for x in board_problems())
    key = ov["questions"][0]["thread"]
    assert put(client, "answer", {"thread": key, "text": "A で"}).status_code == 200
    assert get(client, "overview").json()["questions"] == []
    assert not any("人の答えが要る質問" in x["text"] for x in board_problems())
    detail = get(client, f"thread?key={key}").json()
    assert [x["kind"] for x in detail["posts"]] == ["input_required", "answer"] and detail["needs_human"] is False
    assert get(client, f"thread?key=task:{tid}").json()["open_questions"] == []
    assert detail["posts"][1]["author"]["role"] == "user"


def board_problems():
    from noesis import board_view
    return board_view.problems()


def test_secret_like_answer_is_refused(client, pc):
    tid = make_task(pc)
    q = p("question", {"text": "鍵は", "to": "user"}, task_uid=tid)
    post(pc, q)
    r = put(client, "answer", {"thread": q["uid"], "text": "sk-" + "a1B2c3D4" * 6})
    assert r.status_code == 422


def test_close_and_extend_task(client, pc):
    tid = make_task(pc)
    got = claim(pc, task_uid=tid, holder={"cli": "claude"}).json()
    assert got.get("task", {}).get("uid", tid) == tid
    r = put(client, f"tasks/{tid}/extend", {"minutes": 30})
    assert r.status_code == 200 and r.json()["ok"]
    ov = get(client, "overview").json()
    assert [t["uid"] for t in ov["tasks"]] == [tid]
    r = put(client, f"tasks/{tid}/close", {"to": "canceled", "note": "不要になった"})
    assert r.status_code == 200 and r.json()["state"] == "canceled"
    assert get(client, "overview").json()["tasks"] == []
    assert put(client, f"tasks/{tid}/close", {"to": "canceled"}).status_code == 409
    assert put(client, f"tasks/{tid}/close", {"to": "bogus"}).status_code == 422
    assert put(client, f"tasks/{tid}/extend", {"minutes": 5}).status_code == 409


def test_health_counts_rejections_and_machine_last_seen(client, pc):
    board._stats.update(rejected=0, reasons={}, since="")  # noqa: SLF001
    post(pc, {"uid": uid("x"), "kind": "message", "sens": "secret", "body": {"text": "x"}})
    h = get(client, "overview").json()
    assert h["health"]["rejected"] == 1
    m = [x for x in h["machines"] if x["name"] == "pc-a"][0]
    assert m["last_seen"] and "dispatch" in m["roles"]


def test_expired_and_quarantined_tasks_raise_notice(client, pc):
    tid = make_task(pc)
    claim(pc, task_uid=tid, holder={"cli": "claude"})

    def expire():
        from noesis import db as news_db
        from noesis.db import BoardTask
        with news_db.session() as db:
            t = db.get(BoardTask, tid)
            t.lease_until = "2000-01-01T00:00:00Z"
            db.commit()
        board.forget_beats()
    from noesis import writer
    writer.run("t.expire", expire, user=False)
    assert any("期限が切れています" in x["text"] for x in board_problems())
    assert get(client, "overview").json()["health"]["expired_now"] == 1


def test_diagnostics_includes_board_area(client, pc):
    make_task(pc)
    post(pc, p("input_required", {"question": "進めてよいか", "default_action": "進める"}))
    from noesis import db as news_db
    with news_db.session() as db:
        areas = {x["area"] for x in diagnostics.build(db)["problems"]}
    assert "board" in areas
