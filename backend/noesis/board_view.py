"""掲示板の画面（管理者）のための読み取りと、人の操作（答える・閉じる・延長する）。設計の入口は docs/PLAN-board.md「画面」。

- 読むだけの部分（threads・thread・overview・problems）は DB を書かない。機械の「最後に見た時刻」・拒否の数はメモリだけ（board.py の _seen・_stats。QNAP の読み書き最小）。
- スレッドの区切り: 質問・答えは thread（無ければ質問の uid）。仕事に結び付く書き込みは「task:<仕事の uid>」。それ以外は thread か uid。
  種類（category）: task（仕事）・question（質問）・event（出来事＝outcome・stumble・skill_use）・talk（連絡＝それ以外）。
- 人の操作は書き込みなので正本だけ（写し・切り替え中は 409）。書く本文は board_guard で秘密らしい値を断る（機械の書き込みと同じ関所）。
- 通知: problems() を診断の「要対応」（diagnostics.problems）へ足す。Noesis の既存の通知の仕組み（要対応の札・60 秒の覚え）に乗せ、新しい経路は作らない。
"""
from __future__ import annotations

import json

from sqlalchemy import func, or_, select

from noesis import board, board_guard, replication, writer
from noesis import board_story as story
from noesis import db as news_db
from noesis.board import BoardError, _j, epoch_of, iso
from noesis.db import BoardPost, BoardTask

CATEGORIES = ("task", "question", "event", "talk")
CATEGORY_LABEL = {"task": "仕事", "question": "質問", "event": "出来事", "talk": "連絡"}
HUMAN_TO = ("user", "human", "利用者", "人", "人間")      # 質問の宛先がこれなら、人の答えが要る質問として数える
RECENT_POSTS = 1200     # スレッド一覧に使う最近の書き込みの数
STALE_SECONDS = 600     # 取得中で進捗が 10 分無い＝滞留
WAIT_SECONDS = 3600     # 未着手のまま 1 時間＝滞留
CLOSE_TO = ("canceled", "completed")


def _is_human_question(p: BoardPost, body: dict) -> bool:
    return p.kind == "input_required" or (p.kind == "question" and str(body.get("to") or "").strip().lower() in HUMAN_TO)


def _row_work(p: BoardPost, task_work: dict[str, str]) -> str:
    return story.work_of(p.kind, _j(p.body, {}), _j(p.refs, []), p.task_uid, p.uid, p.thread, task_work)


def _task_work_map(posts) -> dict[str, str]:
    """仕事の uid → その仕事が持つ work（明示した書き込みから集める。同じ仕事の他の書き込みも同じスレッドへ入れるため）。"""
    out: dict[str, str] = {}
    for p in posts:
        t = p.task_uid or (p.uid if p.kind == "task" else "")
        if t and t not in out:
            w = story.explicit_work(p.kind, _j(p.body, {}), _j(p.refs, []))
            if w:
                out[t] = w
    return out


def thread_key(p: BoardPost, task_work: dict[str, str] | None = None) -> str:
    return _row_work(p, task_work or {})


def category_of(key: str, root_kind: str) -> str:
    if key.startswith(("task:", "pr:", "branch:", "team:", "work:")) or root_kind in ("task", "checkpoint"):
        return "task"
    if root_kind in ("question", "answer", "input_required"):
        return "question"
    if root_kind in ("outcome", "stumble", "skill_use", "claim"):
        return "event"
    return "talk"


def _title(p: BoardPost) -> str:
    b = _j(p.body, {})
    for k in ("title", "goal", "question", "text", "what", "event", "fingerprint", "skill", "id"):
        v = b.get(k)
        if isinstance(v, str) and v:
            return v[:90]
    return p.kind


def _answered_keys(db, keys: set[str]) -> set[str]:
    if not keys:
        return set()
    return {t for (t,) in db.execute(select(BoardPost.thread).where(BoardPost.kind == "answer", BoardPost.thread.in_(keys)))}


def open_questions(db) -> list[BoardPost]:
    """人の答えが要る質問（答えがまだ無いもの）。隔離は除く。古い順。"""
    qs = [p for p in db.scalars(select(BoardPost).where(BoardPost.kind.in_(("question", "input_required")), BoardPost.quarantined == 0).order_by(BoardPost.id.desc()).limit(300))]
    qs = [p for p in qs if _is_human_question(p, _j(p.body, {}))]
    done = _answered_keys(db, {p.thread or p.uid for p in qs})
    return sorted((p for p in qs if (p.thread or p.uid) not in done), key=lambda p: p.id)


FILTERS = ("", "active", "done", "stumble")      # すべて・進行中（進行中＋関門で待ち）・終わった（マージ済み・失敗・終わった）・つまずきあり


def _subject(rows: list[dict]) -> str:
    """スレッドの題の後ろに付ける一言: 仕事の題 → 決めたこと → 空。"""
    for r in rows:
        b = r["body"]
        if r["kind"] == "outcome" and b.get("title"):      # 関門の記録から送る出来事（post_merge_fix）が運ぶ PR の題
            return str(b["title"])[:70]
        if r["kind"] == "task" and (b.get("title") or b.get("goal")):
            return str(b.get("title") or b.get("goal"))[:70]
    for r in rows:
        if r["kind"] == "decision" and r["body"].get("what"):
            return str(r["body"]["what"])[:70]
    return ""


def _summarize(key: str, ps: list[BoardPost], task_work: dict, task_state: dict, answered: set[str], now: float) -> dict:
    ps = sorted(ps, key=lambda p: p.id)
    rows = [board._post_row(p) for p in ps]  # noqa: SLF001
    said = [story.humanize(r) for r in rows]
    shown = [h for h in said if not h["fold"]] or said
    tuid = next((p.task_uid or p.uid for p in reversed(ps) if p.task_uid or p.kind == "task"), "")
    tstate = task_state.get(tuid, "")
    needs = any(_is_human_question(p, _j(p.body, {})) for p in ps) and not (key in answered or any(p.kind == "answer" for p in ps))
    last = ps[-1]
    status = story.status_of(rows, tstate, epoch_of(last.created_at), now)
    label = story.work_label(key) if key.startswith(("pr:", "branch:", "team:", "work:", "task:")) or key == story.OTHER else None
    subject = _subject(rows)
    title = (f"{label} {subject}".strip() if label is not None else (subject or _title(ps[0])))
    cat = category_of(key, ps[0].kind)
    return {"key": key, "category": cat, "label": CATEGORY_LABEL[cat], "title": title, "n": len(ps), "last_at": last.created_at, "last_id": last.id, "status": status, "status_label": story.STATUS_LABEL[status],
            "summary": shown[-1]["text"][:140], "summary_who": shown[-1]["who"], "has_stumble": any(p.kind == "stumble" and _j(p.body, {}).get("event") != "resolved" for p in ps), "needs_human": bool(needs),
            "machines": sorted({p.machine for p in ps if p.machine not in ("noesis", "human")})[:6], "task_uid": tuid, "task_state": tstate}


def threads(category: str = "", limit: int = 60, filter: str = "") -> dict:  # noqa: A002
    """開発ごとの 1 行（PR・ブランチ・チーム・仕事ごと。鍵が無い古い書き込みは「その他」）。読むだけ。category は旧い絞り込み（仕事・質問・連絡・出来事）。filter は active・done・stumble。"""
    import time

    limit = max(1, min(int(limit), 200))
    now = time.time()
    with news_db.session() as db:
        rows = list(db.scalars(select(BoardPost).where(BoardPost.quarantined == 0).order_by(BoardPost.id.desc()).limit(RECENT_POSTS)))
        task_work = _task_work_map(rows)
        groups: dict[str, list[BoardPost]] = {}
        for p in rows:
            groups.setdefault(_row_work(p, task_work), []).append(p)
        qkeys = {k for k, ps in groups.items() if any(p.kind in ("question", "input_required") for p in ps)}
        answered = _answered_keys(db, {p.thread or p.uid for ps in groups.values() for p in ps if p.kind in ("question", "input_required")} | qkeys)
        tuids = {p.task_uid or p.uid for ps in groups.values() for p in ps if p.task_uid or p.kind == "task"}
        task_state = {u: st for u, st in db.execute(select(BoardTask.uid, BoardTask.state).where(BoardTask.uid.in_(tuids)))} if tuids else {}
        out = []
        for key, ps in groups.items():
            t = _summarize(key, ps, task_work, task_state, answered, now)
            if category and t["category"] != category:
                continue
            out.append(t)
        counts = {c: 0 for c in CATEGORIES}
        for t in out:
            counts[t["category"]] += 1
        fcounts = {"": len(out), "active": sum(t["status"] in ("active", "gate") for t in out), "done": sum(t["status"] in ("merged", "failed", "done") for t in out), "stumble": sum(t["has_stumble"] for t in out)}
        if filter == "active":
            out = [t for t in out if t["status"] in ("active", "gate")]
        elif filter == "done":
            out = [t for t in out if t["status"] in ("merged", "failed", "done")]
        elif filter == "stumble":
            out = [t for t in out if t["has_stumble"]]
        out.sort(key=lambda t: (not t["needs_human"], -t["last_id"]))
    return {"threads": out[:limit], "counts": counts, "filter_counts": fcounts}


def _tail(key: str) -> str:
    return key.split("#")[-1] if "#" in key else key.split(":", 1)[-1]


def thread(key: str) -> dict:
    """1 つのスレッド（開発）の会話（古い順）。仕事なら今の状態も付ける。隔離した書き込みは返さない。
    鍵は本文・refs の中にあるので、鍵の末尾の文字列で絞ってから鍵を計算し直す（新しい表・索引は作らない）。"""
    import time

    key = str(key)[:80]
    with news_db.session() as db:
        q = select(BoardPost).where(BoardPost.quarantined == 0)
        derived = key.startswith(("pr:", "branch:", "team:", "work:")) or key == story.OTHER
        if derived:
            if key == story.OTHER:
                cand = list(db.scalars(q.order_by(BoardPost.id.desc()).limit(RECENT_POSTS)))
            else:
                t = _tail(key)
                like = or_(BoardPost.body.contains(t, autoescape=True), BoardPost.refs.contains(t, autoescape=True), BoardPost.thread == key)
                cand = list(db.scalars(q.where(like).order_by(BoardPost.id.desc()).limit(3000)))
            tw = _task_work_map(cand)
            tuids = {u for u, w in tw.items() if w == key}
            if tuids:
                have = {p.id for p in cand}
                cand += [p for p in db.scalars(q.where((BoardPost.task_uid.in_(tuids)) | (BoardPost.uid.in_(tuids)))) if p.id not in have]
            ps = sorted((p for p in cand if _row_work(p, tw) == key), key=lambda p: p.id)[-300:]
        else:
            if key.startswith("task:"):
                uid = key[5:]
                q = q.where((BoardPost.task_uid == uid) | (BoardPost.uid == uid))
            else:
                q = q.where((BoardPost.thread == key) | (BoardPost.uid == key))
            ps = list(db.scalars(q.order_by(BoardPost.id).limit(300)))
        posts = [board._post_row(p) for p in ps]  # noqa: SLF001
        for r in posts:
            r["trust"] = board.trust_of(r)
            r["said"] = story.humanize(r)
        tuid = next((r["task_uid"] or r["uid"] for r in reversed(posts) if r["task_uid"] or r["kind"] == "task"), key[5:] if key.startswith("task:") else "")
        t = db.get(BoardTask, tuid) if tuid else None
        task = board.task_row(t) if t else None
        if not posts and task is None:
            raise BoardError(404, "スレッドが見つかりません")
        open_q = [p["uid"] for p in posts if p["kind"] in ("question", "input_required") and _is_human_question_row(p)]
        has_answer = any(p["kind"] == "answer" for p in posts)
        last_at = epoch_of(posts[-1]["at"]) if posts else 0.0
        status = story.status_of(posts, task["state"] if task else "", last_at, time.time())
        label = story.work_label(key) if derived or key.startswith("task:") else ""
        oq = [{"uid": p["uid"], "thread": p["thread"] or p["uid"], "text": str((p["body"] or {}).get("question") or (p["body"] or {}).get("text") or "")[:300], "default_action": str((p["body"] or {}).get("default_action") or "")[:200],
               "deadline": str((p["body"] or {}).get("deadline") or ""), "machine": p["machine"], "at": p["at"]}
              for p in posts if p["kind"] in ("question", "input_required") and _is_human_question_row(p) and not has_answer]
        return {"key": key, "open_questions": oq, "label": label, "status": status, "status_label": story.STATUS_LABEL[status], "posts": posts, "task": task, "needs_human": bool(open_q) and not has_answer}


def _is_human_question_row(p: dict) -> bool:
    return p["kind"] == "input_required" or str((p["body"] or {}).get("to") or "").strip().lower() in HUMAN_TO


def _task_buckets(db, now: float) -> dict:
    ts = list(db.scalars(select(BoardTask).where(BoardTask.state.notin_(board.TERMINAL))))
    stalled, expired = [], []
    for t in ts:
        if t.state in board.ACTIVE:
            left = epoch_of(board.effective_lease(t)) - now
            if left < 0:
                expired.append(t.uid)
            if epoch_of(t.last_progress_at or t.claimed_at) + STALE_SECONDS < now and t.state in ("working", "claimed"):
                stalled.append(t.uid)
        elif t.state == "submitted" and epoch_of(t.created_at) + WAIT_SECONDS < now:
            stalled.append(t.uid)
    return {"tasks": ts, "stalled": stalled, "expired": expired}


def overview() -> dict:
    """画面の上の「いま」。要対応（人の答え・期限切れ・再開待ち・隔離・死んだ手紙）・仕事の状態ごとの数・仕事の一覧（終わっていないもの）・機械・板の健康。"""
    import time

    now = time.time()
    with news_db.session() as db:
        b = _task_buckets(db, now)
        tasks = [board.task_row(t) for t in sorted(b["tasks"], key=lambda t: (-t.priority, t.created_at))][:200]
        by_state: dict[str, int] = {}
        for state, n in db.execute(select(BoardTask.state, func.count()).group_by(BoardTask.state)):
            by_state[state] = int(n)
        qs = open_questions(db)
        quarantined_posts = int(db.scalar(select(func.count()).select_from(BoardPost).where(BoardPost.quarantined == 1)) or 0)
        since = iso(now - 86400)
        expired_24h = int(db.scalar(select(func.count()).select_from(BoardPost).where(BoardPost.kind == "outcome", BoardPost.created_at >= since, BoardPost.body.like('%"lease_expired"%'))) or 0)
        n_posts = int(db.scalar(select(func.count()).select_from(BoardPost)) or 0)
        questions = [{"uid": p.uid, "thread": p.thread or p.uid, "task_uid": p.task_uid or "", "kind": p.kind, "text": str(_j(p.body, {}).get("question") or _j(p.body, {}).get("text") or "")[:300],
                      "default_action": str(_j(p.body, {}).get("default_action") or "")[:200], "deadline": str(_j(p.body, {}).get("deadline") or ""), "machine": p.machine, "at": p.created_at} for p in qs[:30]]
    machines = board.list_machines()
    seen = board.seen_map()
    for m in machines:
        m["last_seen"] = seen.get(m["name"], "")
    st = board.stats()
    health = {"expired_now": len(b["expired"]), "expired_24h": expired_24h, "resume_wait": by_state.get("resume_wait", 0), "stalled": len(b["stalled"]), "quarantined_tasks": by_state.get("quarantined", 0),
              "quarantined_posts": quarantined_posts, "rejected": st["rejected"], "rejected_reasons": st["reasons"], "since": st["since"], "posts": n_posts, "open_questions": len(qs)}
    return {"questions": questions, "tasks": tasks, "by_state": by_state, "machines": machines, "health": health, "primary": not replication.is_passive()}


def problems() -> list[dict]:
    """診断の「要対応」（diagnostics.problems の形）。人の答えが要る質問・期限切れ・隔離になった仕事・滞留。何も無ければ空（書かない・軽い読み取りだけ）。"""
    import time

    out: list[dict] = []
    with news_db.session() as db:
        qs = open_questions(db)
        if qs:
            out.append({"area": "board", "level": "warn", "text": f"掲示板に、人の答えが要る質問が {len(qs)} 件あります（{_title(qs[0])[:50]}）。答えが無ければ期限で既定の動きになります"})
        b = _task_buckets(db, time.time())
        if b["expired"]:
            out.append({"area": "board", "level": "warn", "text": f"掲示板の仕事の期限が切れています（{len(b['expired'])} 件。まもなく再開待ちへ戻ります）"})
        n_wait = int(db.scalar(select(func.count()).select_from(BoardTask).where(BoardTask.state == "resume_wait")) or 0)
        n_q = int(db.scalar(select(func.count()).select_from(BoardTask).where(BoardTask.state == "quarantined")) or 0)
        if n_q:
            out.append({"area": "board", "level": "error", "text": f"掲示板の仕事が、失敗が続いて隔離されています（{n_q} 件。司令塔か利用者の判断が要ります）"})
        elif n_wait:
            out.append({"area": "board", "level": "warn", "text": f"掲示板の仕事が再開待ちです（{n_wait} 件。担い手が取り直すのを待っています）"})
    return out


# ---- 人の操作（管理者）。正本だけ ----

def _need_primary() -> None:
    if replication.is_passive():
        raise BoardError(409, "この Noesis は写し（または切り替え中）です。正本で操作してください", "not_primary")


def answer(by: str, key: str, text: str) -> dict:
    """質問に人が答える。答えは thread に書く（質問の担い手が読む）。入力は秘密らしい値を断る。"""
    _need_primary()
    text = str(text or "").strip()
    if not text:
        raise BoardError(422, "答えが空です")
    if len(text) > board.TEXT_MAX:
        raise BoardError(422, f"答えが長すぎます（{board.TEXT_MAX} 文字まで）")
    no, _q = board_guard.inspect_value({"text": text})
    if no:
        raise BoardError(422, no)

    def do() -> dict:
        with news_db.session() as db:
            q = db.scalar(select(BoardPost).where(BoardPost.kind.in_(("question", "input_required")), (BoardPost.thread == key) | (BoardPost.uid == key)).order_by(BoardPost.id).limit(1))
            if q is None:
                raise BoardError(404, "質問が見つかりません")
            p = board.system_post(db, "answer", q.task_uid, {"text": text, "question": q.uid, "by": by}, thread=q.thread or q.uid)
            p.author = json.dumps({"role": "user", "account": by[:40]}, ensure_ascii=False)
            p.machine = "human"
            db.commit()
            return {"id": p.id, "thread": p.thread}
    return writer.run("news.board.answer", do, user=True)


def close(by: str, uid: str, to: str, note: str = "") -> dict:
    """仕事を人が閉じる（canceled＝やめる・completed＝済みにする）。取得中なら手放させる（担い手の次の書き込みは stale_token で断られる）。"""
    _need_primary()
    if to not in CLOSE_TO:
        raise BoardError(422, "閉じ方が正しくありません（canceled か completed）")

    def do() -> dict:
        with news_db.session() as db:
            t = db.get(BoardTask, uid)
            if t is None:
                raise BoardError(404, "仕事が見つかりません", "no_task")
            if t.state in board.TERMINAL:
                raise BoardError(409, "もう終わった仕事です", "terminal")
            prev = t.holder_machine
            board._drop_claim(t)  # noqa: SLF001
            t.state, t.updated_at = to, iso()
            board.system_post(db, "outcome", t.uid, {"event": "closed_by_user", "to": to, "by": by, "machine": prev, "note": str(note)[:300]})
            db.commit()
            return {"state": t.state}
    return writer.run("news.board.close", do, user=True)


def extend(uid: str, minutes: int) -> dict:
    """取得中の仕事の期限を人が延ばす（担い手の取得の番号のまま）。"""
    with news_db.session() as db:
        t = db.get(BoardTask, uid)
        if t is None or t.state not in board.ACTIVE:
            raise BoardError(409, "取得中の仕事ではありません", "not_active")
        machine, token = t.holder_machine, int(t.token)
    return board.extend(machine, uid, token, max(1, min(int(minutes), board.LEASE_MAX // 60)) * 60)
