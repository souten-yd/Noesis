"""データの移行の API（/api/v1/migration）。**管理者（session）だけ**。ARCHITECTURE 14.5。

流れ: POST /export（作る）→ GET /export/{id}（ダウンロード・ストリーミング・済んだら消す）。
取り込みは POST /upload（本文そのもの＝application/octet-stream を、メモリに載せずディスクへ流す。上限は設定 storage.import_max_mb）→ 検査の結果 →
POST /stage（予約）→ アプリを再起動すると適用される。DELETE /pending で予約を取り消す。
"""
from __future__ import annotations

import asyncio
import os
import re
import secrets
import shutil
import time

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel
from starlette.background import BackgroundTask

from qnapnewshub import migration
from qnapnewshub.auth import AuthUser as User
from qnapnewshub.auth import require_admin
from qnapnewshub.config import data_dir

router = APIRouter(prefix="/migration", tags=["migration"])
_ID = re.compile(r"^[0-9a-f]{32}$")
_STALE = 3600.0


class ExportBody(BaseModel):
    include_secrets: bool = True


class StageBody(BaseModel):
    id: str


def _work():
    path = data_dir() / migration.WORK
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    return path


def _sweep() -> None:
    """1 時間たった書き出し・アップロードの一時ファイルを消す。"""
    path = data_dir() / migration.WORK
    if not path.is_dir():
        return
    for item in path.iterdir():
        if item.name.startswith(("export-", "upload-")) and time.time() - item.stat().st_mtime > _STALE:
            item.unlink(missing_ok=True) if item.is_file() else shutil.rmtree(item, ignore_errors=True)


def _file(prefix: str, ident: str):
    if not _ID.match(ident):
        raise HTTPException(status_code=404, detail="見つかりません")
    path = _work() / f"{prefix}-{ident}.tar.gz"
    if not path.is_file():
        raise HTTPException(status_code=404, detail="見つかりません（時間がたって消えたかもしれません）")
    return path


@router.get("")
async def status(user: User = Depends(require_admin)):
    pending = await asyncio.to_thread(migration.pending_info)
    last = await asyncio.to_thread(migration.last_result)
    return {"pending": pending, "last": last, "max_upload_bytes": migration.max_upload_bytes(), "format": migration.FORMAT,
            "restart_hint": "QNAP は App Center でこのアプリを停止してから開始してください（再起動で適用されます）"}


@router.post("/export")
async def make_export(body: ExportBody, user: User = Depends(require_admin)):
    await asyncio.to_thread(_sweep)
    ident = secrets.token_hex(16)
    path = _work() / f"export-{ident}.tar.gz"
    try:
        manifest = await asyncio.to_thread(migration.export_archive, path, body.include_secrets)
    except migration.MigrationError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    return {"id": ident, "size": path.stat().st_size, "files": len(manifest["files"]), "includes_secrets": manifest["includes_secrets"],
            "name": f"newshub-backup-{manifest['created_at'][:10]}.tar.gz"}


@router.get("/export/{ident}")
async def download(ident: str, user: User = Depends(require_admin)):
    path = _file("export", ident)
    return FileResponse(path, media_type="application/gzip", filename=f"newshub-backup-{time.strftime('%Y%m%d-%H%M%S')}.tar.gz",
                        headers={"Cache-Control": "no-store"}, background=BackgroundTask(lambda: path.unlink(missing_ok=True)))


@router.post("/upload")
async def upload(request: Request, user: User = Depends(require_admin)):
    limit = migration.max_upload_bytes()
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > limit:
        raise HTTPException(status_code=413, detail=f"ファイルが大きすぎます（上限 {limit // (1024 * 1024)}MB。設定で変えられます）")
    await asyncio.to_thread(_sweep)
    ident = secrets.token_hex(16)
    path = _work() / f"upload-{ident}.tar.gz"
    size = 0
    handle = open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb")
    try:
        async for chunk in request.stream():
            size += len(chunk)
            if size > limit:
                raise HTTPException(status_code=413, detail=f"ファイルが大きすぎます（上限 {limit // (1024 * 1024)}MB。設定で変えられます）")
            await asyncio.to_thread(handle.write, chunk)
        handle.close()
        info = await asyncio.to_thread(migration.inspect, path)
    except migration.MigrationError as exc:
        handle.close()
        path.unlink(missing_ok=True)
        raise HTTPException(status_code=422, detail=str(exc)) from None
    except BaseException:
        handle.close()
        path.unlink(missing_ok=True)
        raise
    return {"id": ident, "size": size, "inspect": info}


@router.post("/stage")
async def stage(body: StageBody, user: User = Depends(require_admin)):
    path = _file("upload", body.id)
    try:
        result = await asyncio.to_thread(migration.stage, path)
    except migration.MigrationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    path.unlink(missing_ok=True)
    return {"pending": await asyncio.to_thread(migration.pending_info), "inspect": result}


@router.delete("/upload/{ident}")
async def drop_upload(ident: str, user: User = Depends(require_admin)):
    _file("upload", ident).unlink(missing_ok=True)
    return {"ok": True}


@router.delete("/pending")
async def cancel(user: User = Depends(require_admin)):
    return {"cancelled": await asyncio.to_thread(migration.cancel_pending)}
