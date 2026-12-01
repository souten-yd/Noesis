"""写しで押した操作を正本へ送る（段 R2。設計は docs/REPLICATION.md 5 章）。この文書は「何を送るか」の表・正本で当てる側・写しで受ける側の ASGI の層を持つ。

- **送る操作の表（OPS）**: 正本の DB・共有の設定（sources・connectors・channels・prefs・users）を書く API だけ。写しの機械ごとのもの（鍵・取得の実行・更新・設定 settings.json・トークン）は載せない。
- **写し**（ReplicaOutbox: ASGI の層）: role=replica のとき、表にある書き込みの要求を、ログイン（session・同じオリジン）を確かめたうえで **先に送り箱へ「準備中」で入れてから**、写し自身の API で仮に当てる（画面にすぐ見える）。
  成功（2xx）なら「送る待ち」にし、失敗なら取り消す。途中で電源が落ちても「準備中」は次の起動で「送る待ち」になる（正本が同じ検査で受け・断る。失われない）。
- **正本**（apply_batch）: 受けた操作を、写しからの鍵（scope=peer）でだけ受け、`repl_applied_ops` に id を先に書いてから、**通常の書き込みと同じ API**（検査・権限・形）へプロセスの中で通す（auth の合言葉つき）。
  同じ id は 2 回当てない（結果を覚えていて同じ答えを返す）。途中で止まって「当て中」が残った id は、同じ結果になる操作（idem）なら当て直し、そうでなければ当たったものとして扱う（二重より安全。detail に印を残す）。
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import threading
from dataclasses import dataclass
from typing import Callable
from urllib.parse import urlsplit

from noesis import auth, config_merge, replication, timeutil, writer

logger = logging.getLogger("noesis.replication.ops")

MAX_BODY = 4 * 1024 * 1024
BATCH = 20
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
API_PREFIX = "/api/v1"


@dataclass(frozen=True)
class Op:
    kind: str
    method: str
    pattern: re.Pattern
    idem: bool      # 同じ操作を 2 回当てても結果が同じ（状態を指定する操作）。False は 2 回目が別の結果になりうる（作る・確定する）
    when: Callable[[dict | None], bool] | None = None      # 本文が条件に合うときだけ送る（通信確認だけの操作は送らない）


def _o(kind: str, method: str, path: str, idem: bool = True, when=None) -> Op:
    return Op(kind, method, re.compile(path), idem, when)


def _not_check(body) -> bool:
    return not (isinstance(body, dict) and body.get("action") == "check")


OPS: tuple[Op, ...] = (
    _o("news.item.action", "POST", r"/news/items/\d+/action"),
    _o("news.profile.mute", "PUT", r"/news/profile/mute"),
    _o("news.sources.save", "PUT", r"/news/sources"),
    _o("news.sources.bulk", "POST", r"/news/sources/manage/bulk", when=_not_check),
    _o("news.sources.add", "POST", r"/news/sources/manage/add"),
    _o("news.sources.import", "POST", r"/news/sources/import/commit"),
    _o("news.channels.save", "PUT", r"/news/channels"),
    _o("news.prefs.save", "PUT", r"/news/prefs"),
    _o("news.settings.save", "PUT", r"/news/settings"),
    _o("translate.request", "POST", r"/translate/articles/\d+"),      # 写しでは訳さない。正本が訳して、訳は次の取り込みで届く（translate_router）
    _o("watch.add", "POST", r"/watch"),
    _o("watch.remove", "DELETE", r"/watch/\d+"),
    _o("watch.seen", "POST", r"/watch/seen"),
    _o("things.merge.confirm", "POST", r"/things/merge-candidates/\d+/confirm", idem=False),
    _o("things.merge.dismiss", "POST", r"/things/merge-candidates/\d+/dismiss"),
    _o("things.merge.undo", "POST", r"/things/merges/\d+/undo", idem=False),
    _o("things.mention.confirm", "POST", r"/things/\d+/mentions/\d+/confirm"),
    _o("things.mention.dismiss", "POST", r"/things/\d+/mentions/\d+/dismiss"),
    _o("kg.note", "PUT", r"/kg/entities/\d+/note"),
    _o("kg.document.add", "POST", r"/kg/documents", idem=False),
    _o("kg.claim.add", "POST", r"/kg/claims", idem=False),
    _o("kg.relationship.add", "POST", r"/kg/relationships", idem=False),
    _o("station.config", "PUT", r"/station/config"),
    _o("connectors.save", "PUT", r"/connectors/(?!promotion$)[^/]+"),
    _o("connectors.promotion", "PUT", r"/connectors/promotion"),
    _o("documents.promote", "POST", r"/documents/\d+/promote", idem=False),
)


# 文書ごとまるごと送る操作は、写しが操作したときの文書（_base）を添えて送り、正本が項目ごとに合わせる（config_merge。他方が同時に足した項目を消さない・id がぶつかれば正本の id を残す）
MERGE_KINDS = {"news.sources.save": "sources", "news.channels.save": "channels", "news.settings.save": "settings"}


def with_base(kind: str, raw: str) -> str:
    """写しで送り箱へ入れる本文に、いまの文書（_base）を添える（写しの API が当てる前の物）。"""
    name = MERGE_KINDS.get(kind)
    try:
        body = json.loads(raw) if raw else None
        if name is None or not isinstance(body, dict):
            return raw
        from noesis import channels, settings, sources

        cur = {"sources": sources.load_config, "channels": channels.load, "settings": settings.load}[name]()      # ファイルが無いときは既定（正本も同じ既定から始まる）
        return json.dumps({**body, "_base": cur}, ensure_ascii=False)
    except ValueError:
        return raw


def merge_request(kind: str, raw: str) -> str:
    """正本で当てる前に、_base つきの本文を正本のいまの文書と項目ごとに合わせた本文へ直す（_base が無い・形が違うなら本文のまま）。"""
    name = MERGE_KINDS.get(kind)
    try:
        body = json.loads(raw) if raw else None
        if name is None or not isinstance(body, dict):
            return raw
        base = body.pop("_base", None)
        if base is None:
            return raw
        from noesis import channels, settings, settings_share, sources

        if name == "sources":
            merged, _, _ = config_merge.merge_doc("sources", sources.load_config(), sources.normalize(body), sources.normalize(base))
        elif name == "channels":
            merged, _, _ = config_merge.merge_channels_doc(channels.load(), channels.normalize(body), channels.normalize(base))
        else:
            mine = settings.load()
            shared = config_merge.merge_value(settings_share.shared_part(settings.normalize(base)), settings_share.shared_part(mine), settings_share.shared_part(settings.normalize(body)))
            merged = settings_share.overlay(mine, shared)
        return json.dumps(merged, ensure_ascii=False)
    except ValueError:      # ConfigError も ValueError。形が悪い本文は通常の API が 422 で断る
        return raw


def match(method: str, path: str, body=None) -> Op | None:
    """/api/v1 より後ろの道（クエリなし）と本文が、送る操作の表にあるか。"""
    if len(path) > 300 or ".." in path or "%" in path:
        return None
    for op in OPS:
        if op.method == method and op.pattern.fullmatch(path):
            return op if op.when is None or op.when(body) else None
    return None


# ---- 写しの側: ASGI の層 ----

class ReplicaOutbox:
    """role=replica のとき、送る操作の表にある書き込みを送り箱へ入れる（上の説明）。写しでなければ素通し。"""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] not in ("POST", "PUT", "DELETE") or not scope["path"].startswith(API_PREFIX + "/") or not replication.is_replica():
            return await self.app(scope, receive, send)
        rel = scope["path"][len(API_PREFIX):]
        if match(scope["method"], rel, {"action": "x"}) is None:      # 本文を読む前に、道だけで絞る（本文の条件は読んでから）
            return await self.app(scope, receive, send)
        from starlette.requests import Request

        user = await asyncio.to_thread(self._session, Request(scope))
        if user is None:      # ログインが無い・別のオリジン: 通常の API が 401・403 を返す（記録しない）
            return await self.app(scope, receive, send)
        chunks, more = [], True
        while more:
            msg = await receive()
            if msg["type"] != "http.request":
                return
            chunks.append(msg.get("body", b""))
            more = msg.get("more_body", False)
            if sum(map(len, chunks)) > MAX_BODY:
                return await _reply(send, 413, "操作の中身が大きすぎます")
        raw = b"".join(chunks)
        try:
            body = json.loads(raw) if raw else None
        except ValueError:
            body = None
        op = match(scope["method"], rel, body)
        if op is None:
            return await self.app(scope, _replay(raw, receive), send)
        from noesis import outbox

        staged = await asyncio.to_thread(with_base, op.kind, raw.decode("utf-8", "replace") if raw else "")
        op_id = await asyncio.to_thread(outbox.stage, op.kind, scope["method"], rel, staged, user.id, user.username)
        status = {"v": 0}

        async def wrapped(message):
            if message["type"] == "http.response.start":
                status["v"] = int(message["status"])
                if status["v"] < 300:      # 写しの API が通った: 利用者に答える前に「送る待ち」へ（答えを見た後に落ちても失われない）
                    await asyncio.to_thread(outbox.commit, op_id)
                    message = {**message, "headers": [*message.get("headers", []), (b"x-noesis-queued", op_id.encode())]}
                else:      # 通らなかった操作は、答える前に取り消す
                    await asyncio.to_thread(outbox.discard, op_id)
            await send(message)

        try:
            await self.app(scope, _replay(raw, receive), wrapped)
        except BaseException:
            await asyncio.to_thread(outbox.discard, op_id)
            raise
        if 200 <= status["v"] < 300:
            from noesis import replica

            replica.wake()
        elif status["v"] == 0:      # 答えを返さずに終わった
            await asyncio.to_thread(outbox.discard, op_id)

    @staticmethod
    def _session(request) -> "auth.AuthUser | None":
        cookie = request.cookies.get(auth.COOKIE, "")
        if not cookie or not auth._same_origin(request):  # noqa: SLF001
            return None
        return auth.session_user(cookie)


def _replay(raw: bytes, receive):
    sent = {"v": False}

    async def rx():
        if not sent["v"]:
            sent["v"] = True
            return {"type": "http.request", "body": raw, "more_body": False}
        return await receive()
    return rx


async def _reply(send, code: int, detail: str) -> None:
    body = json.dumps({"detail": detail}, ensure_ascii=False).encode()
    await send({"type": "http.response.start", "status": code, "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
    await send({"type": "http.response.body", "body": body})


# ---- 正本の側: 受けた操作を当てる ----

_inflight: set[str] = set()
_inflight_lock = threading.Lock()


def _claim(op_id: str, kind: str, user_id: int) -> tuple | None:
    """id を覚える（書き手のスレッドで 1 回）。新しければ None、すでにあれば (state, status, detail)。"""
    from noesis import db as news_db

    def do():
        with news_db.engine().begin() as c:
            row = c.exec_driver_sql("SELECT state, status, detail FROM repl_applied_ops WHERE id = ?", (op_id,)).first()
            if row is not None:
                return tuple(row)
            c.exec_driver_sql("INSERT INTO repl_applied_ops (id, at, kind, user_id, state) VALUES (?, ?, ?, ?, 'applying')", (op_id, timeutil.now_iso(), kind, user_id))
            return None
    return writer.run("news.replication.claim", do, user=False)


def _finish(op_id: str, state: str | None, status: int = 0, detail: str = "") -> None:
    """state=None は覚えを消す（5xx。もう一度当てられるように）。"""
    from noesis import db as news_db

    def do():
        with news_db.engine().begin() as c:
            if state is None:
                c.exec_driver_sql("DELETE FROM repl_applied_ops WHERE id = ?", (op_id,))
            else:
                c.exec_driver_sql("UPDATE repl_applied_ops SET state = ?, status = ?, detail = ? WHERE id = ?", (state, status, detail[:300], op_id))
    writer.run("news.replication.finish", do, user=False)


async def call_app(app, method: str, path: str, body: bytes, user_id: int) -> tuple[int, bytes]:
    """正本の API をプロセスの中で呼ぶ（通常の検査・権限・形をそのまま通る。auth の合言葉で、その利用者として）。"""
    headers = [(b"host", b"localhost"), (b"x-requested-with", b"Noesis"), (auth.INTERNAL_HEADER.encode(), auth.internal_secret().encode()), (auth.INTERNAL_USER_HEADER.encode(), str(user_id).encode())]
    if body:
        headers += [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]
    full = API_PREFIX + path
    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method, "scheme": "http", "path": full, "raw_path": full.encode(), "query_string": b"",
             "root_path": "", "headers": headers, "client": ("127.0.0.1", 0), "server": ("localhost", 80)}
    state = {"sent": False, "status": 500, "out": bytearray()}

    async def receive():
        if not state["sent"]:
            state["sent"] = True
            return {"type": "http.request", "body": body, "more_body": False}
        await asyncio.sleep(3600)
        return {"type": "http.disconnect"}

    async def send(message):
        if message["type"] == "http.response.start":
            state["status"] = int(message["status"])
        elif message["type"] == "http.response.body" and len(state["out"]) < 65536:
            state["out"] += message.get("body", b"")
    await app(scope, receive, send)
    return state["status"], bytes(state["out"])


def _detail(raw: bytes) -> str:
    try:
        d = json.loads(raw).get("detail", "")
        return d if isinstance(d, str) else json.dumps(d, ensure_ascii=False)[:200]
    except (ValueError, AttributeError):
        return ""


async def apply_one(app, o: dict) -> dict:
    op_id = str(o.get("id", ""))
    out = {"id": op_id}
    if not _UUID.match(op_id):
        return {**out, "result": "rejected", "status": 422, "detail": "操作の id の形が正しくありません"}
    method, path, user_id = str(o.get("method", "")), str(o.get("path", "")), o.get("user_id")
    raw_body = o.get("body") or ""
    if not isinstance(user_id, int) or not isinstance(raw_body, str) or len(raw_body) > MAX_BODY:
        return {**out, "result": "rejected", "status": 422, "detail": "操作の形が正しくありません"}
    try:
        body = json.loads(raw_body) if raw_body else None
    except ValueError:
        return {**out, "result": "rejected", "status": 422, "detail": "操作の中身が JSON ではありません"}
    op = match(method, path, body)
    if op is None or urlsplit(path).query:
        return {**out, "result": "rejected", "status": 403, "detail": "この操作は写しからは送れません"}
    with _inflight_lock:
        if op_id in _inflight:
            return {**out, "result": "busy"}
        _inflight.add(op_id)
    try:
        seen = await asyncio.to_thread(_claim, op_id, op.kind, user_id)
        if seen is not None:
            state, status, detail = seen
            if state in ("applied", "rejected"):
                return {**out, "result": "duplicate", "state": state, "status": status, "detail": detail}
            if not op.idem:      # 当て中のまま止まった（電源断）。結果が同じにならない操作は当て直さず、当たったものとして扱う
                note = "前の途中で止まったため、当たったものとして扱いました"
                await asyncio.to_thread(_finish, op_id, "applied", 0, note)
                return {**out, "result": "duplicate", "state": "applied", "status": 0, "detail": note}
        try:
            send_body = await asyncio.to_thread(merge_request, op.kind, raw_body)
            status, raw = await call_app(app, method, path, send_body.encode("utf-8"), user_id)
        except Exception:  # noqa: BLE001
            logger.exception("写しの操作を当てられませんでした（%s）", op.kind)
            status, raw = 500, b""
        if op.kind == "translate.request" and status in (404, 409):      # 訳せない理由（切・モデル無し・記事が無い）は正本の設定の話。要対応に積み続けない
            status = 200
        if status >= 500:
            await asyncio.to_thread(_finish, op_id, None)
            return {**out, "result": "error", "status": status, "detail": _detail(raw) or "正本の内部の失敗"}
        if status < 300:
            await asyncio.to_thread(_finish, op_id, "applied", status)
            return {**out, "result": "applied", "status": status}
        detail = _detail(raw) or f"正本が {status} を返しました"
        await asyncio.to_thread(_finish, op_id, "rejected", status, detail)
        return {**out, "result": "rejected", "status": status, "detail": detail}
    finally:
        with _inflight_lock:
            _inflight.discard(op_id)


async def apply_batch(app, cluster_id: str, ops: list) -> dict:
    """古い順に当てる。error・busy が出たらそこで止める（順番を守る。残りは写しが次に送る）。"""
    cfg = await asyncio.to_thread(replication.ensure_primary)
    if cluster_id != cfg["cluster_id"]:
        raise replication.ReplicationError("別の組の Noesis からの操作は受けません", 409)
    results = []
    for o in ops[:BATCH]:
        if not isinstance(o, dict):
            break
        r = await apply_one(app, o)
        results.append(r)
        if r["result"] in ("error", "busy"):
            break
    return {"results": results}
