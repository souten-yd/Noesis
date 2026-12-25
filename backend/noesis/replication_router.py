"""正本と写しの同期の API（/api/v1/replication）。段 R1。設計は docs/REPLICATION.md 3 章。

つないだ Noesis（追う側。scope=peer のトークン）だけが読める（Authorization: Bearer。GET だけ。書き込みの道は無い）。
- GET /replication/status: 役割・世代・cluster_id・最新の seq・墓標の切れ（floor）・設定の文書の版。
- GET /replication/changes?since=&limit=: 変更の記録の続き（許された区分の外の行は中身を出さず delete）。reset=true は全部の取り直し。
- GET /replication/snapshot: 全部の取り直しの写真（流して返す。seq・sha256・大きさ・表ごとの件数を見出しに付ける）。
- GET /replication/configs: 設定の文書（sources・connectors・channels・prefs・users）の全部。
写しの Noesis はここを配らない（409）。
- POST /replication/ops（段 R2）: 写しが送ってきた操作を当てる（scope=peer のトークンだけ。正本のみ）。
- GET・DELETE /replication/outbox（段 R2）: 写しの送り箱（管理者の session）。
"""
from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from starlette.background import BackgroundTask

from pydantic import BaseModel

from noesis import auth, outbox, replication, replication_files, replication_ops, replication_switch as sw
from noesis.auth import AuthUser, current_user, require_admin
from noesis.auth import peer_user as _peer_user

logger = logging.getLogger("noesis.replication")
router = APIRouter(prefix="/replication", tags=["replication"])


async def peer_user(request: Request, user: AuthUser = Depends(_peer_user)) -> AuthUser:
    """scope=peer の鍵だけ（auth.peer_user）＋相手が付けてきた版を覚える（段 R3。正本が写しの版を知る）。"""
    v = request.headers.get("x-noesis-version")
    if v:
        await asyncio.to_thread(sw.note_peer_version, v)
    return user


async def _run(fn, *a):
    try:
        return await asyncio.to_thread(fn, *a)
    except replication.ReplicationError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from None


async def status_user(request: Request) -> AuthUser:
    """status だけは、つないだ Noesis（scope=peer）に加えて、つないだ ControlDeck（scope=link）も読める（読むだけ・機密を含まない）。changes・snapshot・configs・ops は peer だけ。"""
    token = auth._bearer(request)  # noqa: SLF001
    user = await asyncio.to_thread(auth.token_user, token) if token else None
    if user is None:
        raise HTTPException(status_code=401, detail="トークンが正しくありません（無い・取り消された）")
    if user.scope not in ("peer", "link"):
        raise HTTPException(status_code=403, detail="つないだ Noesis か ControlDeck のトークンが要ります")
    v = request.headers.get("x-noesis-version")
    if v and user.scope == "peer":
        await asyncio.to_thread(sw.note_peer_version, v)
    return user


@router.get("/status")
async def status(user: AuthUser = Depends(status_user)):
    """役割・世代・cluster_id・最新の seq・機械の種類（platform）・版。読むだけ（役割が無い機械を正本にしない）。"""
    return await asyncio.to_thread(replication.status_readonly)


@router.get("/changes")
async def changes(since: int = 0, limit: int = replication.PAGE_DEFAULT, user: AuthUser = Depends(peer_user)):
    return await _run(replication.changes, since, limit, auth.allowed_sensitivities(user), str(user.token_id))


@router.get("/configs")
async def configs(user: AuthUser = Depends(peer_user)):
    replication.ensure_primary()
    return {"configs": await asyncio.to_thread(replication.all_configs)}


def _stream(path: Path):
    with path.open("rb") as f:
        while chunk := f.read(1 << 20):
            yield chunk


@router.get("/snapshot")
async def snapshot(user: AuthUser = Depends(peer_user)):
    snap = await _run(replication.build_snapshot, auth.allowed_sensitivities(user))
    headers = {"Content-Length": str(snap["bytes"]), "X-Repl-Seq": str(snap["seq"]), "X-Repl-Sha256": snap["sha256"], "X-Repl-Bytes": str(snap["bytes"]),
               "X-Repl-Counts": json.dumps(snap["counts"], separators=(",", ":")), "X-Repl-Cluster": snap["cluster_id"], "X-Repl-Epoch": str(snap["epoch"]), "Cache-Control": "no-store"}
    return StreamingResponse(_stream(snap["path"]), media_type="application/octet-stream", headers=headers, background=BackgroundTask(lambda: snap["path"].unlink(missing_ok=True)))


@router.get("/files/images")
async def files_images(user: AuthUser = Depends(peer_user)):
    """画像（artifacts/images）の {名前: 大きさ}。名前が中身の sha256 なので、写しは名前の差分だけ取る（4.7）。"""
    await asyncio.to_thread(replication.ensure_primary)
    return {"images": await asyncio.to_thread(replication_files.image_listing)}


@router.post("/files/images")
async def files_images_get(body: dict, user: AuthUser = Depends(peer_user)):
    """頼まれた画像の中身（base64。1 回に 64 枚・約 4MB まで。入りきらない分は写しが次の回に頼み直す）。"""
    await asyncio.to_thread(replication.ensure_primary)
    names = body.get("names")
    if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
        raise HTTPException(status_code=422, detail="names（文字列の配列）が要ります")
    return {"files": await asyncio.to_thread(replication_files.image_batch, names)}


@router.post("/files/state")
async def files_state(body: dict, user: AuthUser = Depends(peer_user)):
    """取得の状態（fetch-state・connector-state）の、写しが持たない・違う取得先だけと、今日の上限の集計（違うときだけ）。"""
    await asyncio.to_thread(replication.ensure_primary)
    have = body.get("have")
    if not isinstance(have, dict):
        raise HTTPException(status_code=422, detail="have（取得先ごとの hash）が要ります")
    return await asyncio.to_thread(replication_files.state_diff, have, str(body.get("usage_sha") or ""))


@router.post("/ops")
async def ops(body: dict, request: Request, user: AuthUser = Depends(peer_user)):
    """段 R2: 写しが送ってきた操作を当てる（正本だけ）。写しの機械の鍵（scope=peer）でだけ受ける。ほかの鍵・session は peer_user が 403。
    送る操作の表（replication_ops.OPS）にあるものだけ、**通常の書き込みと同じ API**（検査・権限・形）へ通す。同じ id は 2 回当てない。"""
    items = body.get("ops")
    if not isinstance(items, list) or not isinstance(body.get("cluster_id"), str):
        raise HTTPException(status_code=422, detail="cluster_id と ops（配列）が要ります")
    try:
        return await replication_ops.apply_batch(request.app, body["cluster_id"], items)
    except replication.ReplicationError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from None


@router.get("/outbox")
async def get_outbox(user: AuthUser = Depends(require_admin)):
    """写しの送り箱（送る待ち・送れなかった操作）。設定 → 同期の「正本へ送る待ち N 件」が読む。"""
    return {"counts": await asyncio.to_thread(outbox.counts), "ops": await asyncio.to_thread(outbox.listing)}


@router.delete("/outbox/{op_id}")
async def dismiss_outbox(op_id: str, user: AuthUser = Depends(require_admin)):
    """送れなかった操作を、確かめたうえで消す（送る待ちは消せない）。"""
    if not await asyncio.to_thread(outbox.dismiss, op_id):
        raise HTTPException(status_code=404, detail="送れなかった操作に、その id はありません")
    return {"dismissed": True}


# ---- 段 R3: 役割の切り替え・突き合わせ（道は scope=peer の鍵。相手の機械だけが呼ぶ） ----

@router.get("/info")
async def info(user: AuthUser = Depends(peer_user)):
    """役割に関わらず返す、この機械の状態（相手が生存・役割・世代を確かめる）。"""
    return await _run(sw.info)


def _host(request: Request) -> str:
    return request.client.host if request.client else ""


@router.post("/hello")
async def hello(body: dict, request: Request, user: AuthUser = Depends(peer_user)):
    return await _run(sw.hello, _host(request), body)


@router.post("/switch/begin")
async def switch_begin(body: dict, request: Request, user: AuthUser = Depends(peer_user)):
    return await _run(sw.sw_begin, auth.allowed_sensitivities(user), _host(request), body)


@router.get("/switch/status")
async def switch_status(id: str, user: AuthUser = Depends(peer_user)):
    return await _run(sw.sw_status, id)


@router.post("/switch/prepare")
async def switch_prepare(body: dict, user: AuthUser = Depends(peer_user)):
    return await _run(sw.sw_prepare, str(body.get("id", "")), int(body.get("applied_seq", -1)))


@router.post("/switch/finish")
async def switch_finish(body: dict, user: AuthUser = Depends(peer_user)):
    return await _run(sw.sw_finish, str(body.get("id", "")), int(body.get("to_epoch", 0)))


@router.post("/switch/abort")
async def switch_abort(body: dict, user: AuthUser = Depends(peer_user)):
    return await _run(sw.sw_abort, str(body.get("id", "")))


@router.post("/switch/request")
async def switch_request(body: dict, request: Request, user: AuthUser = Depends(peer_user)):
    """正本から「あなたが正本になって」と頼まれる（写し側）。"""
    return await _run(sw.request_from_primary, _host(request), body)


@router.post("/yield")
async def yield_(body: dict, request: Request, user: AuthUser = Depends(peer_user)):
    return await _run(sw.do_yield, _host(request), body)


@router.get("/diverged")
async def diverged(since: int = 0, limit: int = 300, user: AuthUser = Depends(peer_user)):
    return await _run(sw.diverged_page, auth.allowed_sensitivities(user), since, limit)


@router.get("/applied_ops")
async def applied_ops(user: AuthUser = Depends(peer_user)):
    return {"ops": await asyncio.to_thread(replication.applied_ops_export)}


@router.post("/demote")
async def demote(body: dict, user: AuthUser = Depends(peer_user)):
    return await _run(sw.do_demote, body)


@router.post("/prefer")
async def prefer(body: dict, user: AuthUser = Depends(peer_user)):
    return await _run(sw.prefer, body)


# ---- 管理者（画面の「いま切り替える」・好みの正本・自動の昇格までの時間） ----

class SettingsBody(BaseModel):
    preferred: str | None = None      # self・peer・auto
    promote_minutes: int | None = None


@router.get("/banner")
async def banner(user: AuthUser = Depends(current_user)):
    """画面の上の細い帯（この機械は写しです・切り替え中・書き込み停止中）。ログインした利用者なら誰でも（機密を含まない）。"""
    return await asyncio.to_thread(sw.banner)


@router.get("/state")
async def state(user: AuthUser = Depends(require_admin)):
    return await asyncio.to_thread(sw.state)


@router.post("/switch")
async def switch_now(user: AuthUser = Depends(require_admin)):
    return await _run(sw.request_switch)


@router.put("/settings")
async def settings(body: SettingsBody, user: AuthUser = Depends(require_admin)):
    if body.preferred is not None:
        await _run(sw.set_preferred, body.preferred)
    if body.promote_minutes is not None:
        if not 3 <= body.promote_minutes <= 1440:
            raise HTTPException(status_code=422, detail="自動の昇格までの時間は 3〜1440 分です")
        await _run(sw.set_promote_minutes, body.promote_minutes)
    return await asyncio.to_thread(sw.state)


@router.delete("/notice")
async def dismiss_notice(user: AuthUser = Depends(require_admin)):
    from noesis import diagnostics

    await asyncio.to_thread(sw.dismiss_notice)
    diagnostics.forget_notice()
    return {"ok": True}
