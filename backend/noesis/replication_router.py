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

from noesis import auth, outbox, replication, replication_ops
from noesis.auth import AuthUser, peer_user, require_admin

logger = logging.getLogger("noesis.replication")
router = APIRouter(prefix="/replication", tags=["replication"])


async def _run(fn, *a):
    try:
        return await asyncio.to_thread(fn, *a)
    except replication.ReplicationError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from None


@router.get("/status")
async def status(user: AuthUser = Depends(peer_user)):
    return await _run(replication.status)


@router.get("/changes")
async def changes(since: int = 0, limit: int = replication.PAGE_DEFAULT, user: AuthUser = Depends(peer_user)):
    return await _run(replication.changes, since, limit, auth.allowed_sensitivities(user))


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
