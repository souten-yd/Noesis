"""分散の掲示板（段 1）の中身: 書き込み・読み取り・仕事の取得（claim）・期限（lease）の延長・手放す・期限切れの回収・突き合わせ。
設計の正は ControlDeck の docs/PLAN-board-and-skills.md（3.1・6.3・7・9・10・11.1）と Noesis の docs/PLAN-board.md。

- **正本は Noesis（QNAP が正本・PC は複製）**。表は news DB の board_posts・board_tasks・board_machines。同期する表なので既存の複製（repl_log の trigger）にそのまま乗る。
  書くのは正本だけ（写し・書き込みを止めている正本の新しい取得は 409）。書き込みはすべて Write Coordinator（writer.run）＝1 本の書き手なので、取得は原子的。
- **書き込み**: 送り手（各機械の送り箱）が付ける uid で冪等（同じ uid の再送は何も変えず duplicate）。順序は Noesis が振る id。機械の名前は連携トークンの持ち主から決める（本文の申告は信じない）。
  区分（sens）は public だけを受ける。区分が無い・分からない・public でないものは断る（秘密・守る資料の区分のデータは板に書かない）。
  秘密らしい値は断り、指示らしい文は隔離する（board_guard）。必須の欄が足りない書き込みも断る（9.5）。心拍は保存しない（メモリだけ）。
- **取得の番号（fencing token）** = 正本の世代 << 32 | 仕事ごとの取得の回数。取るたびに増える。仕事に結び付く書き込み（checkpoint など）・延長・手放すは、今の取得の番号と一致するときだけ通す（古い持ち主は 409 stale_token）。
  世代が高い側の取得は常に番号が大きいので、分かれた状態の突き合わせでは世代の高い側が勝つ。作業のブランチ名は「仕事の id＋取得の番号」（古い持ち主は自分のブランチにしか書けない）。
- **期限（lease）**: 既定 15 分。延長は心拍としてメモリに持ち、DB へ書くのは期限が大きく動くときだけ（QNAP の読み書き最小）。回収は期限＋猶予を過ぎたもの→再開待ち（試行が上限なら隔離）。
- **切り替え中**（fence）は新しい取得だけ止める。取得済みの延長は通す（WriteFence の例外）。回収は正本が替わった直後の猶予で見送る。
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from noesis import board_guard, pitfalls, replication, writer
from noesis import db as news_db
from noesis.db import BoardMachine, BoardPost, BoardTask

logger = logging.getLogger("noesis.board")

SCHEMA_V = 1
KINDS = ("task", "checkpoint", "message", "question", "answer", "input_required", "decision", "contract", "outcome", "stumble", "skill_use", "env", "cost", "machine", "claim")
SERVER_KINDS = ("claim",)      # サーバーだけが書く（機械は書けない）
TASK_STATES = ("submitted", "claimed", "working", "input_required", "blocked", "review", "completed", "failed", "canceled", "rejected", "resume_wait", "quarantined")
ACTIVE = ("claimed", "working", "input_required", "blocked", "review")
HOLDER_MOVES = ("working", "input_required", "blocked", "review")
TERMINAL = ("completed", "failed", "canceled", "rejected")
ROLES = ("read", "post", "ask", "claim", "dispatch", "gate", "skills")      # skills＝スキルの台帳へ書く（skills.py。既定には入れない）
DEFAULT_ROLES = ["read", "post", "ask", "claim"]      # 新しくつないだ機械の既定。dispatch（仕事を配る）・gate（完了を決める）は管理者が PUT /board/machines/{name} で明示して与えたときだけ（11.1）
OUTCOME_EVENTS = ("gate_attempt", "review_rejected", "user_correction", "merged", "post_merge_fix", "lease_expired", "duplicate_work", "stalled", "gave_up")
GATE_SOURCES = ("gate", "merge")      # この出来事の書き手は gate の権限が要る（担い手の自己申告にしない）
LEASE_DEFAULT, LEASE_MIN, LEASE_MAX = 900, 60, 3600
GRACE_SECONDS = 30
STALL_SECONDS = 1800
BATCH_MAX = 50
BODY_MAX = 20_000
TEXT_MAX = 4000
READ_MAX = 200
UID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{5,63}$")
REF_RE = re.compile(r"^[A-Za-z0-9_.:/#-]{1,120}$")
_AUTHOR_KEYS = ("cli", "model", "role", "account")

_lock = threading.Lock()
_seen: dict[str, str] = {}      # 機械の名前 → 最後に見た時刻（メモリだけ。画面用・DB へは書かない）
_stats: dict = {"rejected": 0, "reasons": {}, "since": ""}      # 断った書き込みの数と理由（メモリだけ・再起動で 0）
_beats: dict[str, tuple[int, float]] = {}      # 仕事 uid → (取得の番号, 期限のエポック秒)。心拍はメモリだけ


class BoardError(Exception):
    def __init__(self, status: int, message: str, code: str = "") -> None:
        super().__init__(message)
        self.status, self.message, self.code = status, message, code


def _now() -> float:
    return time.time()


def iso(ts: float | None = None) -> str:
    return datetime.fromtimestamp(_now() if ts is None else ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def epoch_of(value: str) -> float:
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
    except (ValueError, TypeError):
        return 0.0


def _j(value, default):
    try:
        out = json.loads(value) if isinstance(value, str) else value
    except ValueError:
        return default
    return out if isinstance(out, type(default)) else default


def touch(machine: str) -> None:
    """機械が最後に来た時刻を覚える（メモリだけ）。"""
    _seen[machine] = iso()


def seen_map() -> dict[str, str]:
    return dict(_seen)


def _count_reject(reason: str) -> None:
    if not _stats["since"]:
        _stats["since"] = iso()
    _stats["rejected"] += 1
    key = re.sub(r"[:：（(].*$", "", reason)[:40] or "その他"
    r = _stats["reasons"]
    r[key] = r.get(key, 0) + 1
    if len(r) > 20:
        r.pop(next(iter(r)))


def stats() -> dict:
    return {"rejected": _stats["rejected"], "reasons": dict(_stats["reasons"]), "since": _stats["since"] or iso()}


def epoch_now() -> int:
    return int(replication.load().get("epoch") or 0)


def make_token(epoch: int, n: int) -> int:
    return (int(epoch) << 32) | int(n)


# ---- 機械と権限 ----

def machine_for(db, name: str, kind: str = "controldeck") -> BoardMachine:
    """機械の行（無ければ既定の権限で作る）。書き込みは呼ぶ側のトランザクション。"""
    m = db.get(BoardMachine, name)
    if m is None:
        m = BoardMachine(name=name, roles=json.dumps(DEFAULT_ROLES), trust="internal", created_at=iso(), updated_at=iso())
        db.add(m)
        db.flush()
    return m


def roles_of(m: BoardMachine) -> set[str]:
    return {r for r in _j(m.roles, []) if r in ROLES}


def need(m: BoardMachine, role: str) -> None:
    if role not in roles_of(m):
        raise BoardError(403, f"この機械の鍵には「{role}」の権限がありません", "no_role")


PRIVILEGED = ("dispatch", "gate", "skills")      # 仕事を配る・関門／マージの出来事を書く・スキルの台帳へ書く。外部（trust=external）の機械には付けない


def set_machine(name: str, roles: list[str] | None, trust: str | None, by: str = "") -> dict:
    """機械の権限・信頼の変更（管理者の操作・正本だけ）。変えたら監査として、板へ system の machine 書き込み（roles_changed）を同じ書き込みの中で残す（追記だけ・複製される）。
    外部（trust=external）の機械へ dispatch・gate・skills は付けられない（信頼を外部にするときも、それらを外してからにする）。"""
    if replication.is_passive():
        raise BoardError(409, "この Noesis は写し（または切り替え中）です。正本で操作してください", "not_primary")
    if roles is not None and any(r not in ROLES for r in roles):
        raise BoardError(422, "権限の名前が正しくありません")
    if trust is not None and trust not in ("internal", "external"):
        raise BoardError(422, "trust は internal か external です")

    def do() -> dict:
        with news_db.session() as db:
            m = machine_for(db, name)
            before, was = sorted(roles_of(m)), m.trust
            new_roles = sorted(set(roles)) if roles is not None else before
            new_trust = trust if trust is not None else m.trust
            bad = [r for r in new_roles if r in PRIVILEGED]
            if new_trust == "external" and bad:
                raise BoardError(422, f"外部の機械には {'・'.join(bad)} の権限を付けられません（仕事を配る・完了を決める・スキルを書くのは内部の機械だけです）", "external_privileged")
            m.roles, m.trust, m.updated_at = json.dumps(new_roles), new_trust, iso()
            if new_roles != before or new_trust != was:
                system_post(db, "machine", None, {"event": "roles_changed", "machine": name, "by": by[:40] or "admin", "added": sorted(set(new_roles) - set(before)), "removed": sorted(set(before) - set(new_roles)),
                                                  "trust": new_trust, "trust_was": was})
                logger.warning("掲示板の機械の権限を変えました: %s by=%s 付けた=%s 外した=%s trust=%s", name, by or "admin", sorted(set(new_roles) - set(before)), sorted(set(before) - set(new_roles)), new_trust)
            db.commit()
            return {"name": m.name, "roles": new_roles, "trust": m.trust}
    return writer.run("news.board.machine", do, user=False)


def list_machines() -> list[dict]:
    with news_db.session() as db:
        return [{"name": m.name, "roles": sorted(roles_of(m)), "trust": m.trust} for m in db.scalars(select(BoardMachine).order_by(BoardMachine.name))]


# ---- 書き込みの検査 ----

def _clean_author(raw) -> dict:
    a = raw if isinstance(raw, dict) else {}
    return {k: " ".join(str(a.get(k) or "").split())[:60] for k in _AUTHOR_KEYS if a.get(k)}


def _req(body: dict, *keys: str) -> str:
    for k in keys:
        v = body.get(k)
        if v in (None, "", [], {}):
            return k
    return ""


def validate(raw: dict, m: BoardMachine) -> tuple[dict | None, str, str]:
    """1 件の書き込みを検査。(整えた形, 状態, 理由)。状態: ok｜rejected｜retry｜quarantine。整えた形は ok と quarantine のとき。"""
    if not isinstance(raw, dict):
        return None, "rejected", "書き込みの形が正しくありません"
    uid = str(raw.get("uid") or "")
    if not UID_RE.match(uid):
        return None, "rejected", "uid が正しくありません（6〜64 文字の英数字・._:-）"
    kind = str(raw.get("kind") or "")
    if kind not in KINDS or kind in SERVER_KINDS:
        return None, "rejected", f"種類が正しくありません: {kind[:20]}"
    sens = str(raw.get("sens") or "")
    if sens != "public":
        return None, "rejected", "区分が public でない（または分からない）ものは板に書けません"
    try:
        v = int(raw.get("schema_v") or 1)
    except (TypeError, ValueError):
        return None, "rejected", "schema_v が正しくありません"
    if v > SCHEMA_V:
        return None, "retry", f"この Noesis は形の版 {SCHEMA_V} までです（送り手の版 {v}）。Noesis を更新すると受けられます"
    body = raw.get("body") if isinstance(raw.get("body"), dict) else {}
    if raw.get("body") is not None and not isinstance(raw.get("body"), dict):
        return None, "rejected", "body はオブジェクトです"
    refs = raw.get("refs") or []
    if not isinstance(refs, list) or len(refs) > 20 or any(not isinstance(r, str) or not REF_RE.match(r) for r in refs):
        return None, "rejected", "refs は ID だけの文字列（最大 20 個）です。本文・URL は書けません"
    if len(json.dumps(body, ensure_ascii=False)) > BODY_MAX:
        return None, "rejected", f"本文が大きすぎます（{BODY_MAX} 文字まで。ログの本体は参照だけにする）"
    for t in board_guard.walk_text(body):
        if len(t) > TEXT_MAX:
            return None, "rejected", f"1 つの文が長すぎます（{TEXT_MAX} 文字まで）"
    task_uid = raw.get("task_uid")
    if task_uid is not None and not (isinstance(task_uid, str) and UID_RE.match(task_uid)):
        return None, "rejected", "task_uid が正しくありません"
    thread = str(raw.get("thread") or "")[:64]
    miss = ""
    role = "post"
    if kind == "task":
        miss = _req(body, "goal", "acceptance")
        role = "dispatch"
        acc = body.get("acceptance")
        if not miss and (not isinstance(acc, list) or any(not isinstance(a, dict) or not a.get("id") or not a.get("text") for a in acc)):
            miss = "acceptance（id と text の一覧）"
    elif kind == "checkpoint":
        miss = _req(body, "branch", "commit", "done", "next") if not task_uid else _req(body, "branch", "commit", "next")
        miss = miss or ("" if task_uid else "task_uid")
        if not miss and raw.get("token") is None:
            miss = "token"
    elif kind == "question":
        miss = _req(body, "text", "to")
        role = "ask"
    elif kind == "answer":
        miss = _req(body, "text") or ("" if thread else "thread")
    elif kind == "input_required":
        miss = _req(body, "question", "default_action")
        role = "ask"
    elif kind == "decision":
        miss = _req(body, "what", "why")
    elif kind == "contract":
        miss = _req(body, "id", "ver", "hash")
    elif kind == "outcome":
        ev = body.get("event")
        if ev not in OUTCOME_EVENTS:
            return None, "rejected", f"outcome の event が正しくありません: {str(ev)[:30]}"
        if ev in ("gate_attempt", "merged", "post_merge_fix"):
            role = "gate"
    elif kind == "stumble":
        miss = pitfalls.require(body)
    elif kind == "skill_use":
        miss = _req(body, "skill", "version")
    elif kind == "message":
        miss = _req(body, "text")
    if miss:
        return None, "rejected", f"必須の欄が足りません: {miss}"
    try:
        need(m, role)
    except BoardError as exc:
        return None, "rejected", exc.message
    why_no, why_q = board_guard.inspect_value({"body": body, "thread": thread, "title": raw.get("title")})
    if why_no:
        return None, "rejected", why_no
    clean = {"uid": uid, "kind": kind, "sens": "public", "schema_v": v, "body": body, "refs": refs, "task_uid": task_uid, "thread": thread, "author": _clean_author(raw.get("author")),
             "client_ts": str(raw.get("ts") or "")[:24], "token": raw.get("token")}
    if why_q:
        return clean, "quarantine", why_q
    return clean, "ok", ""


def trust_of(row: dict) -> str:
    """読み手へ渡すときの信頼。指示になるのは利用者か配り手（dispatch の権限）が作った仕事の定義だけ。他は「信頼しない資料」。"""
    if row["kind"] == "task" and (row.get("author") or {}).get("role") in ("user", "dispatcher", "leader") and not row.get("quarantined"):
        return "instruction"
    return "untrusted_material"


# ---- 書く ----

def _post_row(p: BoardPost) -> dict:
    return {"id": p.id, "uid": p.uid, "kind": p.kind, "machine": p.machine, "author": _j(p.author, {}), "task_uid": p.task_uid, "thread": p.thread, "refs": _j(p.refs, []),
            "schema_v": p.schema_v, "body": _j(p.body, {}), "at": p.created_at, "quarantined": p.quarantined}


def _insert_post(db, clean: dict, machine: str, *, quarantined: str = "") -> BoardPost:
    p = BoardPost(uid=clean["uid"], kind=clean["kind"], machine=machine, author=json.dumps(clean["author"], ensure_ascii=False), task_uid=clean["task_uid"], thread=clean["thread"],
                  sens="public", refs=json.dumps(clean["refs"]), schema_v=clean["schema_v"], body=json.dumps(clean["body"], ensure_ascii=False), client_ts=clean["client_ts"],
                  created_at=iso(), quarantined=1 if quarantined else 0, q_reason=quarantined[:160])
    db.add(p)
    db.flush()
    return p


def _create_task(db, clean: dict, machine: str) -> None:
    b = clean["body"]
    deps = [d for d in (b.get("depends_on") or []) if isinstance(d, str)][:20]
    scope = b.get("scope") if isinstance(b.get("scope"), dict) else {}
    scope = {"paths": [s for s in (scope.get("paths") or []) if isinstance(s, str)][:50], "contracts": [s for s in (scope.get("contracts") or []) if isinstance(s, str)][:20]}
    acc = [{"id": str(a["id"])[:40], "text": str(a["text"])[:400], "passed": False} for a in b["acceptance"]][:30]
    trust = b.get("trust") if b.get("trust") in ("any", "internal") else "any"
    db.add(BoardTask(uid=clean["uid"], state="submitted", title=str(b.get("title") or b["goal"])[:200], priority=int(b.get("priority") or 0), depends_on=json.dumps(deps), scope=json.dumps(scope),
                     trust=trust, acceptance=json.dumps(acc, ensure_ascii=False), budget=json.dumps(b.get("budget") if isinstance(b.get("budget"), dict) else {}),
                     parent=str(b.get("parent") or "")[:64], escalation=int(b.get("escalation") or 0), max_attempts=max(1, min(int(b.get("max_attempts") or 3), 10)),
                     created_by=machine, created_at=iso(), updated_at=iso()))


def _check_token(db, task_uid: str | None, token, machine: str) -> BoardTask:
    t = db.get(BoardTask, task_uid) if task_uid else None
    if t is None:
        raise BoardError(404, "仕事が見つかりません", "no_task")
    try:
        tok = int(token)
    except (TypeError, ValueError):
        raise BoardError(422, "取得の番号（token）が正しくありません") from None
    if t.state not in ACTIVE or tok != int(t.token) or t.holder_machine != machine:
        raise BoardError(409, "取得の番号が古い（別の担い手が取り直した・期限が切れた・手放した）ため書けません。取り直してください", "stale_token")
    return t


def post_many(machine: str, posts: list) -> list[dict]:
    """書き込みの束（送り箱の 1 回分）を 1 回の書き込みで。結果は入力と同じ順（uid・状態・id・理由）。"""
    if replication.is_passive():
        raise BoardError(409, "この Noesis は写し（または切り替え中）です。正本へ送ってください", "not_primary")
    if not isinstance(posts, list) or not posts or len(posts) > BATCH_MAX:
        raise BoardError(422, f"1 回に送れるのは 1〜{BATCH_MAX} 件です")

    def do() -> list[dict]:
        out: list[dict] = []
        with news_db.session() as db:
            m = machine_for(db, machine)
            need(m, "post")
            for raw in posts:
                uid = str(raw.get("uid") or "") if isinstance(raw, dict) else ""
                clean, state, why = validate(raw, m)
                if clean is None:
                    out.append({"uid": uid, "status": state, "reason": why})
                    if state == "rejected":
                        _count_reject(why)
                    continue
                have = db.scalar(select(BoardPost).where(BoardPost.uid == clean["uid"]))
                if have is not None:
                    out.append({"uid": uid, "status": "duplicate", "id": have.id})
                    continue
                try:
                    if clean["kind"] == "checkpoint":
                        t = _check_token(db, clean["task_uid"], clean["token"], machine)
                    elif clean["kind"] == "task" and state == "ok":
                        t = None
                    else:
                        t = None
                    if clean["task_uid"] and clean["kind"] != "task" and db.get(BoardTask, clean["task_uid"]) is None:
                        raise BoardError(404, "仕事が見つかりません", "no_task")
                except BoardError as exc:
                    out.append({"uid": uid, "status": exc.code or "rejected", "reason": exc.message})
                    continue
                if clean["kind"] == "task" and state == "ok":
                    if clean["uid"] in {x[0] for x in db.execute(select(BoardTask.uid).where(BoardTask.uid == clean["uid"]))}:
                        out.append({"uid": uid, "status": "duplicate"})
                        continue
                    _create_task(db, clean, machine)
                p = _insert_post(db, clean, machine, quarantined=why if state == "quarantine" else "")
                if clean["kind"] == "checkpoint" and t is not None:
                    t.checkpoint = json.dumps({**clean["body"], "post_id": p.id, "at": p.created_at}, ensure_ascii=False)
                    t.last_progress_at, t.stall_asked_at, t.updated_at = iso(), "", iso()
                out.append({"uid": uid, "status": "quarantined" if state == "quarantine" else "ok", "id": p.id, **({"reason": why} if why else {})})
            db.commit()
        return out
    return writer.run("news.board.post", do, user=False)


def system_post(db, kind: str, task_uid: str | None, body: dict, thread: str = "") -> BoardPost:
    """サーバーが書く出来事（claim・期限切れ・既定の答え）。機械は noesis。"""
    uid = f"sys-{int(_now() * 1000)}-{time.monotonic_ns() % 1_000_000}"
    return _insert_post(db, {"uid": uid, "kind": kind, "author": {"role": "system"}, "task_uid": task_uid, "thread": thread, "refs": [], "schema_v": SCHEMA_V, "body": body, "client_ts": ""}, "noesis")


# ---- 読む ----

def read_posts(after: int = 0, limit: int = 50, kinds: list[str] | None = None, task: str = "", thread: str = "", include_quarantined: bool = False) -> dict:
    limit = max(1, min(int(limit), READ_MAX))
    with news_db.session() as db:
        q = select(BoardPost).where(BoardPost.id > int(after))
        if not include_quarantined:
            q = q.where(BoardPost.quarantined == 0)
        if kinds:
            q = q.where(BoardPost.kind.in_(kinds))
        else:
            q = q.where(BoardPost.kind != "machine")      # 権限変更の監査（set_machine）は、種類を指定したときだけ機械へ返す。画面は board_view が読む
        if task:
            q = q.where(BoardPost.task_uid == task)
        if thread:
            q = q.where(BoardPost.thread == thread)
        rows = [_post_row(p) for p in db.scalars(q.order_by(BoardPost.id).limit(limit))]
    for r in rows:
        r["trust"] = trust_of(r)
    return {"posts": rows, "next": rows[-1]["id"] if rows else int(after)}


def task_row(t: BoardTask) -> dict:
    return {"uid": t.uid, "state": t.state, "title": t.title, "priority": t.priority, "depends_on": _j(t.depends_on, []), "scope": _j(t.scope, {}), "trust": t.trust,
            "acceptance": _j(t.acceptance, []), "escalation": t.escalation, "attempts": t.attempts, "max_attempts": t.max_attempts, "holder": _j(t.holder, {}), "holder_machine": t.holder_machine,
            "token": int(t.token), "lease_until": effective_lease(t), "claimed_at": t.claimed_at, "last_progress_at": t.last_progress_at, "checkpoint": _j(t.checkpoint, {}),
            "dup_work": _j(t.dup_work, []), "created_at": t.created_at}


def list_tasks(state: str = "", claimable: bool = False, limit: int = 50) -> list[dict]:
    with news_db.session() as db:
        q = select(BoardTask)
        if state:
            q = q.where(BoardTask.state == state)
        rows = list(db.scalars(q.order_by(BoardTask.priority.desc(), BoardTask.created_at).limit(500)))
        if claimable:
            done = _done_set(db)
            rows = [t for t in rows if t.state in ("submitted", "resume_wait") and all(d in done for d in _j(t.depends_on, []))]
        return [task_row(t) for t in rows[: max(1, min(int(limit), READ_MAX))]]


def _done_set(db) -> set[str]:
    return {u for (u,) in db.execute(select(BoardTask.uid).where(BoardTask.state == "completed"))}


def effective_lease(t: BoardTask) -> str:
    """期限（DB の値とメモリの心拍の大きい方）。"""
    if t.state not in ACTIVE:
        return ""
    base = epoch_of(t.lease_until)
    b = _beats.get(t.uid)
    if b and b[0] == int(t.token):
        base = max(base, b[1])
    return iso(base) if base else ""


# ---- 取得（claim） ----

def _overlap(a: dict, b: dict) -> bool:
    for pa in a.get("paths", []):
        for pb in b.get("paths", []):
            x, y = pa.rstrip("/"), pb.rstrip("/")
            if x == y or x.startswith(y + "/") or y.startswith(x + "/"):
                return True
    return bool(set(a.get("contracts", [])) & set(b.get("contracts", [])))


def _holder(raw) -> dict:
    return _clean_author(raw)


def claim(machine: str, holder: dict | None = None, task_uid: str = "", lease_seconds: int = LEASE_DEFAULT) -> dict:
    """仕事を 1 つ取る。task_uid を省くと claim_next（優先度の高い・依存が済んだ・担当の範囲が他の取得と重ならない・この機械が取れる）。取れる物が無ければ task=None。"""
    if replication.is_passive():
        raise BoardError(409, "この Noesis は写し（または切り替え中）なので、新しい取得はできません。正本へ送ってください", "not_primary")
    lease = max(LEASE_MIN, min(int(lease_seconds), LEASE_MAX))

    def do() -> dict:
        with news_db.session() as db:
            m = machine_for(db, machine)
            need(m, "claim")
            _reap(db)
            done = _done_set(db)
            busy = [_j(t.scope, {}) for t in db.scalars(select(BoardTask).where(BoardTask.state.in_(ACTIVE)))]
            if task_uid:
                cand = [db.get(BoardTask, task_uid)]
                if cand[0] is None:
                    raise BoardError(404, "仕事が見つかりません", "no_task")
            else:
                cand = list(db.scalars(select(BoardTask).where(BoardTask.state.in_(("submitted", "resume_wait"))).order_by(BoardTask.priority.desc(), BoardTask.created_at, BoardTask.uid).limit(200)))
            chosen = None
            why = ""
            for t in cand:
                if t.state not in ("submitted", "resume_wait"):
                    why = f"この仕事は取れる状態ではありません（{t.state}）"
                    continue
                if any(d not in done for d in _j(t.depends_on, [])):
                    why = "依存する仕事がまだ済んでいません"
                    continue
                if t.trust == "internal" and m.trust != "internal":
                    why = "この機械の信頼では取れない仕事です"
                    continue
                if any(_overlap(_j(t.scope, {}), b) for b in busy):
                    why = "担当の範囲が、取得済みの別の仕事と重なります"
                    continue
                chosen = t
                break
            if chosen is None:
                if task_uid:
                    raise BoardError(409, why or "取れません", "not_claimable")
                return {"task": None}
            n = int(chosen.n) + 1
            token = max(make_token(epoch_now(), n), int(chosen.token) + 1)
            now = _now()
            chosen.n, chosen.token, chosen.state = n, token, "claimed"
            chosen.holder, chosen.holder_machine = json.dumps(_holder(holder), ensure_ascii=False), machine
            chosen.lease_until, chosen.claimed_at, chosen.last_progress_at, chosen.stall_asked_at = iso(now + lease), iso(now), iso(now), ""
            chosen.attempts, chosen.updated_at = chosen.attempts + 1, iso(now)
            system_post(db, "claim", chosen.uid, {"holder_machine": machine, "token": token, "epoch": token >> 32, "n": n, "lease_until": chosen.lease_until, "attempt": chosen.attempts})
            defn = db.scalar(select(BoardPost).where(BoardPost.uid == chosen.uid, BoardPost.kind == "task", BoardPost.quarantined == 0))
            db.commit()
            _beats[chosen.uid] = (token, now + lease)
            return {"task": task_row(chosen), "definition": _j(defn.body, {}) if defn is not None else {}, "token": token, "epoch": token >> 32, "lease_until": chosen.lease_until, "branch": f"task/{chosen.uid[:24]}-{token}"}
    return writer.run("news.board.claim", do, user=False)


def extend(machine: str, task_uid: str, token, lease_seconds: int = LEASE_DEFAULT) -> dict:
    """期限の延長（心拍）。メモリに持ち、DB へは期限が半分以上動くときだけ書く。切り替え中も通る。"""
    if replication.is_replica():
        raise BoardError(409, "この Noesis は写しです。正本へ送ってください", "not_primary")
    lease = max(LEASE_MIN, min(int(lease_seconds), LEASE_MAX))

    def do() -> dict:
        with news_db.session() as db:
            t = _check_token(db, task_uid, token, machine)
            until = _now() + lease
            _beats[t.uid] = (int(t.token), until)
            if until - epoch_of(t.lease_until) >= lease / 2:
                t.lease_until, t.updated_at = iso(until), iso()
                db.commit()
            return {"ok": True, "lease_until": iso(until), "token": int(t.token)}
    return writer.run("news.board.extend", do, user=False)


def transition(machine: str, task_uid: str, to: str, token=None, note: str = "") -> dict:
    """状態の変更。担い手（取得の番号つき）は working｜input_required｜blocked｜review｜failed、手放す（resume｜giveup）。completed は gate の権限だけ（transition_gate）。
    canceled・rejected は dispatch の権限。"""
    if replication.is_passive():
        raise BoardError(409, "この Noesis は写し（または切り替え中）です。正本へ送ってください", "not_primary")

    def do() -> dict:
        with news_db.session() as db:
            m = machine_for(db, machine)
            now = iso()
            if to in ("canceled", "rejected"):
                need(m, "dispatch")
                t = db.get(BoardTask, task_uid)
                if t is None:
                    raise BoardError(404, "仕事が見つかりません", "no_task")
                if t.state in TERMINAL:
                    raise BoardError(409, "もう終わった仕事です", "terminal")
                _drop_claim(t)
                t.state, t.updated_at = to, now
                db.commit()
                return {"state": t.state}
            if to == "completed":
                raise BoardError(403, "completed は関門（gate の権限）だけが変えます。担い手は review までです", "gate_only")
            t = _check_token(db, task_uid, token, machine)
            if to in HOLDER_MOVES:
                t.state, t.last_progress_at, t.stall_asked_at, t.updated_at = to, now, "", now
            elif to in ("resume", "giveup", "failed"):
                _release(db, t, to, note)
            else:
                raise BoardError(422, f"状態が正しくありません: {to}")
            db.commit()
            return {"state": t.state, "attempts": t.attempts, "escalation": t.escalation}
    return writer.run("news.board.transition", do, user=False)


def _drop_claim(t: BoardTask) -> None:
    _beats.pop(t.uid, None)
    t.holder, t.holder_machine, t.lease_until, t.stall_asked_at = "{}", "", "", ""


def _release(db, t: BoardTask, how: str, note: str) -> None:
    """手放す。resume＝続きを別の担い手へ（再開待ち）・giveup＝大きすぎる/難しすぎる（途中の記録を残して格上げの段を上げ、再開待ち）・failed＝失敗（試行の上限なら隔離）。"""
    prev = t.holder_machine
    _drop_claim(t)
    if how == "giveup":
        t.escalation += 1
    if how == "failed" and t.attempts >= t.max_attempts:
        t.state = "quarantined"
    else:
        t.state = "resume_wait"
    t.updated_at = iso()
    system_post(db, "outcome", t.uid, {"event": "gave_up" if how == "giveup" else ("lease_expired" if how == "expired" else how), "machine": prev, "note": str(note)[:300], "attempts": t.attempts, "state": t.state})


def gate(machine: str, task_uid: str, passed: list[str], all_passed: bool = False) -> dict:
    """合格の条件の合否を変えられるのは gate の権限だけ。全部通れば completed。"""
    if replication.is_passive():
        raise BoardError(409, "この Noesis は写し（または切り替え中）です。正本へ送ってください", "not_primary")

    def do() -> dict:
        with news_db.session() as db:
            m = machine_for(db, machine)
            need(m, "gate")
            t = db.get(BoardTask, task_uid)
            if t is None:
                raise BoardError(404, "仕事が見つかりません", "no_task")
            acc = _j(t.acceptance, [])
            ids = set(passed or [])
            for a in acc:
                if a["id"] in ids:
                    a["passed"] = True
            t.acceptance = json.dumps(acc, ensure_ascii=False)
            if acc and all(a["passed"] for a in acc) and t.state in ("review", "working", "claimed", "input_required", "blocked"):
                _drop_claim(t)
                t.state = "completed"
            t.updated_at = iso()
            db.commit()
            return {"state": t.state, "acceptance": acc}
    return writer.run("news.board.gate", do, user=False)


# ---- 回収 ----

def _reap(db) -> int:
    """期限切れの取得を再開待ち（試行が上限なら隔離）へ。期限の延長のメモリ分も見る。止まった仕事（心拍はあるが進捗が無い）は 1 回問い合わせ、続けば再開待ちへ。書き手のスレッドの中で。"""
    now = _now()
    n = 0
    for t in db.scalars(select(BoardTask).where(BoardTask.state.in_(ACTIVE))):
        until = epoch_of(effective_lease(t))
        if until + GRACE_SECONDS < now:
            prev = t.holder_machine
            _drop_claim(t)
            t.state = "quarantined" if t.attempts >= t.max_attempts else "resume_wait"
            t.updated_at = iso(now)
            system_post(db, "outcome", t.uid, {"event": "lease_expired", "machine": prev, "attempts": t.attempts, "state": t.state})
            n += 1
        elif t.state in ("working", "claimed") and epoch_of(t.last_progress_at) + STALL_SECONDS < now:
            if not t.stall_asked_at:
                t.stall_asked_at = iso(now)
                system_post(db, "question", t.uid, {"text": "進捗が止まっています。続けていますか（checkpoint を書いてください）", "to": t.holder_machine, "default_action": "再開待ちへ戻します"}, thread=f"stall-{t.uid[:20]}")
            elif epoch_of(t.stall_asked_at) + STALL_SECONDS < now:
                prev = t.holder_machine
                _drop_claim(t)
                t.state = "quarantined" if t.attempts >= t.max_attempts else "resume_wait"
                t.updated_at = iso(now)
                system_post(db, "outcome", t.uid, {"event": "stalled", "machine": prev, "attempts": t.attempts, "state": t.state})
                n += 1
    for q in db.scalars(select(BoardPost).where(BoardPost.kind.in_(("question", "input_required")), BoardPost.quarantined == 0)):
        body = _j(q.body, {})
        dl = epoch_of(str(body.get("deadline") or ""))
        if dl and dl < now:
            ans = db.scalar(select(BoardPost.id).where(BoardPost.kind == "answer", BoardPost.thread == (q.thread or q.uid)).limit(1))
            if ans is None:
                system_post(db, "answer", q.task_uid, {"text": str(body.get("default_action") or "期限が過ぎたので既定の動きにします")[:300], "default": True, "question": q.uid}, thread=q.thread or q.uid)
                n += 1
    return n


def due() -> bool:
    """回収する物があるか（読むだけ。無ければ書かない）。"""
    now = _now()
    with news_db.session() as db:
        for t in db.scalars(select(BoardTask).where(BoardTask.state.in_(ACTIVE))):
            if epoch_of(effective_lease(t)) + GRACE_SECONDS < now or (t.state in ("working", "claimed") and epoch_of(t.last_progress_at) + STALL_SECONDS < now):
                return True
        for q in db.scalars(select(BoardPost).where(BoardPost.kind.in_(("question", "input_required")), BoardPost.quarantined == 0)):
            dl = epoch_of(str(_j(q.body, {}).get("deadline") or ""))
            if dl and dl < now and db.scalar(select(BoardPost.id).where(BoardPost.kind == "answer", BoardPost.thread == (q.thread or q.uid)).limit(1)) is None:
                return True
    return False


def reap() -> int:
    if replication.is_passive() or not due():
        return 0
    return writer.run("news.board.reap", lambda: _reap_commit(), user=False)


def _reap_commit() -> int:
    with news_db.session() as db:
        n = _reap(db)
        db.commit()
        return n


async def reaper_loop(interval: float = 30.0) -> None:
    import asyncio

    while True:
        try:
            await asyncio.to_thread(reap)
        except Exception:  # noqa: BLE001
            logger.exception("掲示板の期限切れの回収に失敗しました")
        await asyncio.sleep(interval)


def forget_beats() -> None:
    _beats.clear()


# ---- 隔離の扱い（管理者） ----

def quarantined(limit: int = 50) -> list[dict]:
    with news_db.session() as db:
        return [{**_post_row(p), "reason": p.q_reason} for p in db.scalars(select(BoardPost).where(BoardPost.quarantined == 1).order_by(BoardPost.id).limit(limit))]


def resolve_quarantine(post_id: int, release: bool) -> dict:
    """隔離した書き込みを、確かめた上で放す（読み手へ返す・仕事の定義なら仕事を作る）か、捨てずに残したまま（discard＝隔離のまま）にする。"""
    def do() -> dict:
        with news_db.session() as db:
            p = db.get(BoardPost, post_id)
            if p is None or not p.quarantined:
                raise BoardError(404, "隔離中の書き込みが見つかりません")
            if release:
                p.quarantined, p.q_reason = 0, ""
                if p.kind == "task" and db.get(BoardTask, p.uid) is None:
                    _create_task(db, {"uid": p.uid, "body": _j(p.body, {})}, p.machine)
            else:
                p.q_reason = (p.q_reason + "（確認済み・隔離のまま）")[:160]
            db.commit()
            return {"id": p.id, "released": bool(release)}
    return writer.run("news.board.quarantine", do, user=False)


# ---- 突き合わせ（分かれた状態の後。replication_merge から） ----

def merge_bundle(con, since_ids_posts: list[int], task_uids: list[str]) -> dict:
    """負けた側が配る形（読み取りの接続 con）。投稿は uid が鍵・仕事は uid が鍵。id は信用しない。"""
    posts, tasks = [], []
    for pid in since_ids_posts:
        r = con.execute("SELECT * FROM board_posts WHERE id = ?", (pid,)).fetchone()
        if r is not None:
            d = dict(r)
            d.pop("id", None)
            posts.append(d)
    for uid in task_uids:
        r = con.execute("SELECT * FROM board_tasks WHERE uid = ?", (uid,)).fetchone()
        if r is not None:
            tasks.append(dict(r))
    return {"posts": posts, "tasks": tasks}


def merge_apply(c, bundle: dict, add, dup, lost) -> None:
    """勝った側へ足す（生のカーソル c・冪等）。投稿は uid が無いものだけ新しい id で足す。仕事は無ければ足し、有れば取得の番号の大きい側を採る
    （世代の高い側が必ず大きい）。負けた側にだけ取得の跡があるのに勝った側の持ち主が違う＝同じ仕事の二重の取得: 勝った側を残し、負けた側の持ち主を重複の作業として記録する。"""
    cols_p = [r[1] for r in c.execute("PRAGMA table_info(board_posts)")]
    cols_t = [r[1] for r in c.execute("PRAGMA table_info(board_tasks)")]

    def ins(table: str, row: dict, cols: list[str], skip: tuple[str, ...] = ()) -> None:
        vals = {k: v for k, v in row.items() if k in cols and k not in skip}
        c.execute(f"INSERT INTO {table} ({', '.join(vals)}) VALUES ({', '.join('?' * len(vals))})", list(vals.values()))

    for p in bundle.get("posts", []):
        if c.execute("SELECT 1 FROM board_posts WHERE uid = ?", (p["uid"],)).fetchone():
            dup("board_posts")
        else:
            ins("board_posts", p, cols_p, ("id",))
            add("board_posts")
    for t in bundle.get("tasks", []):
        mine = c.execute("SELECT token, holder_machine, state, updated_at, dup_work FROM board_tasks WHERE uid = ?", (t["uid"],)).fetchone()
        if mine is None:
            ins("board_tasks", t, cols_t)
            add("board_tasks")
            continue
        my_tok, theirs = int(mine[0] or 0), int(t.get("token") or 0)
        if theirs > my_tok:      # 負けた側の方が番号が大きい（勝った側に取得の跡が無かった等）: 負けた側の状態を採る
            sets = {k: v for k, v in t.items() if k in cols_t and k != "uid"}
            c.execute(f"UPDATE board_tasks SET {', '.join(k + ' = ?' for k in sets)} WHERE uid = ?", [*sets.values(), t["uid"]])
            add("board_tasks(更新)")
        elif theirs < my_tok and t.get("holder_machine") and (theirs >> 32) != (my_tok >> 32):      # 世代違いで別々に取った＝二重の作業
            lst = json.loads(mine[4] or "[]")
            lst.append({"machine": t["holder_machine"], "token": theirs, "state": t.get("state"), "branch": f"task/{t['uid'][:24]}-{theirs}"})
            c.execute("UPDATE board_tasks SET dup_work = ? WHERE uid = ?", (json.dumps(lst), t["uid"]))
            add("board_tasks(重複の作業)")
        else:
            dup("board_tasks")
