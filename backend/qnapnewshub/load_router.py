"""負荷の記録の API（/api/v1/load）。loadlog.py。

- GET /load/samples: 点を since（秒）より後から t の順に。**読み取りだけ**で、session か Bearer トークン（追う側の Noesis＝scope=peer も）。点には URL・記事の中身・鍵は含まれない（数と、問い合わせの形〔値は丸める〕・処理の名前だけ）。
- GET /load/summary・GET /load/export: 管理者の画面用（自分の記録の要約・JSON の書き出し）。要約の `io` に 1 時間あたりの書き込み・読み込み（バイト・回数。loadlog.io_hourly）。
"""
from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, Depends
from fastapi.responses import Response

from qnapnewshub import loadlog
from qnapnewshub.auth import AuthUser, current_user, require_admin

router = APIRouter(prefix="/load", tags=["load"])


@router.get("/samples")
async def samples(since: int = 0, limit: int = 2000, user: AuthUser = Depends(current_user)):
    return await asyncio.to_thread(loadlog.feed, max(0, since), limit)


@router.get("/summary")
async def summary(hours: int = 24, days: int = 30, user: AuthUser = Depends(require_admin)):
    def do():
        loadlog.flush_now()
        return loadlog.summarize(loadlog.own_store(), hours=max(1, min(hours, 168)), days=max(1, min(days, 365)))
    return await asyncio.to_thread(do)


@router.get("/export")
async def export(days: int = 30, user: AuthUser = Depends(require_admin)):
    def do():
        loadlog.flush_now()
        return loadlog.export(loadlog.own_store(), days=max(1, min(days, 365)))
    body = json.dumps(await asyncio.to_thread(do), ensure_ascii=False, separators=(",", ":"))
    return Response(body, media_type="application/json", headers={"Content-Disposition": 'attachment; filename="noesis-load.json"'})
