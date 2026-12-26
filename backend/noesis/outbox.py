"""写しの送り箱（outbox）。写しで押した操作を、正本へ届くまで溜めて古い順に送る。段 R2。設計は docs/REPLICATION.md 5 章、仕組みは replication_ops.py の冒頭。

- 置き場は `data_dir/replication_outbox.sqlite3`（news の DB の外。全部の取り直しで DB が差し替わっても消えない）。WAL・synchronous=FULL（電源断で「送る待ち」を失わない）。
- 状態: staged（準備中。写しの API が通ったか未確定）→ pending（送る待ち）→ 正本が受けた（applied・duplicate・rejected の答えを確かめてから消す）。
  正本が断った操作（rejected）と、何度送っても正本の内部で失敗した操作は failed として**残す**（捨てない）。利用者が確かめて消す（dismiss）。
- 送り方: 古い順に最大 BATCH 件。正本の答えの順に処理する。届かない（通信の失敗）・正本の内部の失敗（error）・同時の処理（busy）はそこで止めて次に回す（順番を守る）。
"""
from __future__ import annotations

import json
import logging
import sqlite3
import threading
import uuid

from noesis import replication, timeutil
from noesis.config import data_dir

logger = logging.getLogger("noesis.outbox")

MAX_TRIES = 20      # 正本が内部の失敗を返し続けた回数（再試行は 30 秒〜5 分の間隔。約 1 時間半）。超えたら送れなかった操作へ
BATCH = 20
_lock = threading.Lock()
_flush_lock = threading.Lock()
_rt = {"last_error": "", "last_ok": "", "sent": 0}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS ops (
  seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL UNIQUE, at TEXT NOT NULL, kind TEXT NOT NULL, method TEXT NOT NULL, path TEXT NOT NULL, body TEXT NOT NULL,
  user_id INTEGER NOT NULL, username TEXT NOT NULL DEFAULT '', state TEXT NOT NULL, tries INTEGER NOT NULL DEFAULT 0, status INTEGER NOT NULL DEFAULT 0, detail TEXT NOT NULL DEFAULT '', failed_at TEXT NOT NULL DEFAULT '')
"""


def _path():
    return data_dir() / "replication_outbox.sqlite3"


def _conn() -> sqlite3.Connection:
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(p, timeout=10)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA synchronous=FULL")
    c.execute(_SCHEMA)
    return c


def _run(fn):
    with _lock:
        c = _conn()
        try:
            with c:
                return fn(c)
        finally:
            c.close()


def stage(kind: str, method: str, path: str, body: str, user_id: int, username: str) -> str:
    op_id = str(uuid.uuid4())
    _run(lambda c: c.execute("INSERT INTO ops (id, at, kind, method, path, body, user_id, username, state) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'staged')",
                             (op_id, timeutil.now_iso(), kind, method, path, body, user_id, username)))
    return op_id


def commit(op_id: str) -> None:
    _run(lambda c: c.execute("UPDATE ops SET state = 'pending' WHERE id = ? AND state = 'staged'", (op_id,)))


def discard(op_id: str) -> None:
    _run(lambda c: c.execute("DELETE FROM ops WHERE id = ? AND state = 'staged'", (op_id,)))


def promote_staged() -> int:
    """起動の最初: 準備中のまま止まった操作（API が通ったか分からない）を送る待ちにする。正本が同じ検査で受けるか断る（失われない）。"""
    return _run(lambda c: c.execute("UPDATE ops SET state = 'pending' WHERE state = 'staged'").rowcount)


def counts() -> dict:
    if not _path().exists():
        return {"pending": 0, "failed": 0, "oldest_at": "", "last_error": _rt["last_error"], "last_ok": _rt["last_ok"]}
    row = _run(lambda c: c.execute("SELECT SUM(state IN ('pending','staged')), SUM(state = 'failed'), MIN(CASE WHEN state IN ('pending','staged') THEN at END) FROM ops").fetchone())
    return {"pending": int(row[0] or 0), "failed": int(row[1] or 0), "oldest_at": row[2] or "", "last_error": _rt["last_error"], "last_ok": _rt["last_ok"]}


def listing(limit: int = 100) -> list[dict]:
    def do(c):
        return [dict(r) for r in c.execute("SELECT id, at, kind, method, path, user_id, username, state, tries, status, detail, failed_at FROM ops WHERE state != 'staged' ORDER BY state = 'failed' DESC, seq LIMIT ?", (limit,))]
    return _run(do) if _path().exists() else []


def dismiss(op_id: str) -> bool:
    """送れなかった操作を、利用者が確かめて消す（failed だけ。送る待ちは消せない）。"""
    return bool(_run(lambda c: c.execute("DELETE FROM ops WHERE id = ? AND state = 'failed'", (op_id,)).rowcount))


def attention() -> str:
    n = counts()["failed"]
    return f"正本へ送れなかった操作が {n} 件あります（正本で消えた記事への操作や、権限の無い操作です）。設定 › つなぐ › 同期で確かめてください" if n else ""


def _mark_failed(c, op_id: str, status: int, detail: str) -> None:
    c.execute("UPDATE ops SET state = 'failed', status = ?, detail = ?, failed_at = ? WHERE id = ?", (status, detail[:300], timeutil.now_iso(), op_id))


def flush(cl) -> dict:
    """送る待ちを古い順に正本へ送る（cl は peer の _Client）。同時に 2 つは走らない。戻りは {sent, failed, left, ok}。"""
    if not _flush_lock.acquire(blocking=False):
        return {"ok": True, "busy": True, "sent": 0, "failed": 0, "left": 0}
    try:
        sent = failed = 0
        while True:
            rows = _run(lambda c: [dict(r) for r in c.execute("SELECT id, kind, method, path, body, user_id FROM ops WHERE state = 'pending' ORDER BY seq LIMIT ?", (BATCH,))])
            if not rows:
                break
            cfg = replication.load()
            try:
                resp = cl.post("/api/v1/replication/ops", {"cluster_id": cfg["cluster_id"], "ops": [{k: r[k] for k in ("id", "method", "path", "body", "user_id")} for r in rows]})
            except Exception as exc:  # noqa: BLE001 - 届かない・正本が断った（別の組など）。残して次に回す
                _rt["last_error"] = getattr(exc, "message", None) or f"送れません（{type(exc).__name__}）"
                return {"ok": False, "sent": sent, "failed": failed, "left": counts()["pending"], "error": _rt["last_error"]}
            stop = False
            for res in resp.get("results", []):
                op_id, result = res.get("id"), res.get("result")
                if result in ("applied", "duplicate"):
                    _run(lambda c: c.execute("DELETE FROM ops WHERE id = ?", (op_id,)))      # 正本が受けたと答えてから消す
                    sent += 1
                elif result == "rejected":
                    _run(lambda c: _mark_failed(c, op_id, int(res.get("status") or 0), str(res.get("detail") or "正本が断りました")))
                    failed += 1
                else:      # error・busy: 順番を守ってここで止める
                    def bump(c):
                        c.execute("UPDATE ops SET tries = tries + 1, detail = ? WHERE id = ?", (str(res.get("detail") or result)[:300], op_id))
                        if (c.execute("SELECT tries FROM ops WHERE id = ?", (op_id,)).fetchone() or [0])[0] >= MAX_TRIES and result == "error":
                            _mark_failed(c, op_id, int(res.get("status") or 500), str(res.get("detail") or "正本の内部の失敗が続きました"))
                    _run(bump)
                    stop = True
                    break
            if stop or not resp.get("results"):
                _rt["last_error"] = "正本が操作を当てられませんでした。自動で再試行します"
                return {"ok": False, "sent": sent, "failed": failed, "left": counts()["pending"], "error": _rt["last_error"]}
        _rt.update(last_error="", last_ok=timeutil.now_iso())
        _rt["sent"] += sent
        return {"ok": True, "sent": sent, "failed": failed, "left": 0}
    finally:
        _flush_lock.release()
