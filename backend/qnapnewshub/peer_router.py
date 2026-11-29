"""追う側（follower）の API（/api/v1/peer）。管理者だけ。peer.py。

GET /peer（状態）・POST /peer/pair（URL と相手の画面の番号でつなぐ）・POST /peer/sync（いますぐ）・PUT /peer/enabled（止める・再開）・POST /peer/resync（取り直し）・
DELETE /peer（つなぎを解く。purge=true で写しも消す）・GET /peer/load（相手の負荷の要約）・GET /peer/load/export（JSON）・GET /peer/rows（写した物・辺・記事の見本）。
primary へ書く道具は無い（つなぐときの POST 1 回を除く）。
"""
from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field

from qnapnewshub import loadlog, peer
from qnapnewshub.auth import AuthUser, require_admin

router = APIRouter(prefix="/peer", tags=["peer"])


async def _run(fn, *a, **kw):
    try:
        return await asyncio.to_thread(fn, *a, **kw)
    except peer.PeerError as exc:
        raise HTTPException(status_code=exc.status if 400 <= exc.status < 600 else 422, detail=exc.message) from None


@router.get("")
async def status(user: AuthUser = Depends(require_admin)):
    return await asyncio.to_thread(peer.public_status)


class PairBody(BaseModel):
    url: str = Field(min_length=8, max_length=200)
    code: str = Field(min_length=6, max_length=6, pattern=r"^\d{6}$")
    name: str = Field(default="", max_length=60)


@router.post("/pair")
async def pair(body: PairBody, user: AuthUser = Depends(require_admin)):
    return await _run(peer.pair, body.url, body.code, body.name)


@router.post("/sync")
async def sync(user: AuthUser = Depends(require_admin)):
    return await _run(peer.sync_once)


class EnabledBody(BaseModel):
    enabled: bool


@router.put("/enabled")
async def enabled(body: EnabledBody, user: AuthUser = Depends(require_admin)):
    return await _run(peer.set_enabled, body.enabled)


@router.post("/resync")
async def resync(user: AuthUser = Depends(require_admin)):
    await asyncio.to_thread(peer.resync)
    return {"ok": True}


@router.delete("")
async def unpair(purge: bool = False, user: AuthUser = Depends(require_admin)):
    return await _run(peer.unpair, purge)


@router.get("/load")
async def load(hours: int = 24, days: int = 30, user: AuthUser = Depends(require_admin)):
    out = await asyncio.to_thread(loadlog.summarize, peer.load_store(), hours=max(1, min(hours, 168)), days=max(1, min(days, 365)))
    out["peer"] = {"name": (await asyncio.to_thread(peer.public_status))["name"]}
    return out


@router.get("/load/export")
async def load_export(days: int = 30, user: AuthUser = Depends(require_admin)):
    body = json.dumps(await asyncio.to_thread(loadlog.export, peer.load_store(), days=max(1, min(days, 365))), ensure_ascii=False, separators=(",", ":"))
    return Response(body, media_type="application/json", headers={"Content-Disposition": 'attachment; filename="noesis-peer-load.json"'})


@router.get("/rows")
async def rows(kind: str = "items", limit: int = 20, user: AuthUser = Depends(require_admin)):
    if kind not in ("items", "entities", "events", "rels"):
        raise HTTPException(status_code=422, detail="kind は items・entities・events・rels です")
    return await asyncio.to_thread(peer.sample_rows, kind, max(1, min(limit, 200)))
