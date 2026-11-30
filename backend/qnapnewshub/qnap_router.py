"""QNAP の機械（QnapAssistant）の API（/api/v1/qnap）。管理者だけ。qnap_machine.py。

GET /qnap（状態）・POST /qnap/pair（URL と QNAP の画面の番号でつなぐ）・POST /qnap/sync・PUT /qnap/enabled・DELETE /qnap・
GET /qnap/load（負荷の要約）・GET /qnap/load/export（JSON）・GET /qnap/data（相手の設定・モデル・履歴の写し）・
GET /qnap/update（QNAP の版と最新の版）・GET /qnap/update/progress・POST /qnap/update（確認つき。confirm=true が要る）。
"""
from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field

from qnapnewshub import loadlog, qnap_machine
from qnapnewshub.auth import AuthUser, require_admin
from qnapnewshub.peer import PeerError

router = APIRouter(prefix="/qnap", tags=["qnap"])


async def _run(fn, *a, **kw):
    try:
        return await asyncio.to_thread(fn, *a, **kw)
    except PeerError as exc:
        raise HTTPException(status_code=exc.status if 400 <= exc.status < 600 else 422, detail=exc.message) from None


@router.get("")
async def status(user: AuthUser = Depends(require_admin)):
    return await asyncio.to_thread(qnap_machine.public_status)


class PairBody(BaseModel):
    url: str = Field(min_length=8, max_length=200)
    code: str = Field(min_length=6, max_length=6, pattern=r"^\d{6}$")
    name: str = Field(default="", max_length=60)


@router.post("/pair")
async def pair(body: PairBody, user: AuthUser = Depends(require_admin)):
    return await _run(qnap_machine.pair, body.url, body.code, body.name)


@router.post("/sync")
async def sync(user: AuthUser = Depends(require_admin)):
    return await _run(qnap_machine.sync_once)


class EnabledBody(BaseModel):
    enabled: bool


@router.put("/enabled")
async def enabled(body: EnabledBody, user: AuthUser = Depends(require_admin)):
    return await _run(qnap_machine.set_enabled, body.enabled)


@router.delete("")
async def unpair(user: AuthUser = Depends(require_admin)):
    return await _run(qnap_machine.unpair)


@router.get("/load")
async def load(hours: int = 24, days: int = 30, user: AuthUser = Depends(require_admin)):
    out = await asyncio.to_thread(loadlog.summarize, qnap_machine.load_store(), hours=max(1, min(hours, 168)), days=max(1, min(days, 365)))
    out["peer"] = {"name": (await asyncio.to_thread(qnap_machine.public_status))["name"]}
    return out


@router.get("/load/export")
async def load_export(days: int = 30, user: AuthUser = Depends(require_admin)):
    body = json.dumps(await asyncio.to_thread(loadlog.export, qnap_machine.load_store(), days=max(1, min(days, 365))), ensure_ascii=False, separators=(",", ":"))
    return Response(body, media_type="application/json", headers={"Content-Disposition": 'attachment; filename="qnap-machine-load.json"'})


@router.get("/data")
async def data(user: AuthUser = Depends(require_admin)):
    return await asyncio.to_thread(qnap_machine.export_snapshot)


@router.get("/update")
async def update_check(user: AuthUser = Depends(require_admin)):
    return await _run(qnap_machine.check_update)


@router.get("/update/progress")
async def update_progress(user: AuthUser = Depends(require_admin)):
    return await _run(qnap_machine.update_progress)


class UpdateBody(BaseModel):
    confirm: bool = False
    version: str = Field(default="", max_length=20)


@router.post("/update")
async def update_apply(body: UpdateBody, user: AuthUser = Depends(require_admin)):
    if not body.confirm:
        raise HTTPException(status_code=400, detail="更新には確認（confirm=true）が要ります")
    return await _run(qnap_machine.apply_update, body.version)
