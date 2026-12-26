"""世代のバックアップの API（/api/v1/backup）。**管理者（session）だけ**。ARCHITECTURE 9 章「世代のバックアップ」。

GET /（設定・置き場・状態・世代の一覧。置き場を読む）・PUT /config・POST /run（いま作る。利用者の操作なのでお休み中でも動く）・POST /restore-test・
POST /restore（世代の名前。今の状態を 1 世代残してから戻しを予約。適用は再起動のとき）。
"""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from noesis import backup
from noesis.auth import AuthUser as User
from noesis.auth import require_admin

router = APIRouter(prefix="/backup", tags=["backup"])


class ConfigBody(BaseModel):
    enabled: bool | None = None
    dir: str | None = None
    time: str | None = None
    daily_keep: int | None = None
    weekly_keep: int | None = None
    include_secrets: bool | None = None


class RestoreBody(BaseModel):
    name: str


def _list() -> dict:
    cfg = backup.load()
    gens = []
    if cfg["dir"]:
        try:
            gens = [{"name": g["name"], "kind": g["kind"], "at": g["at"].strftime("%Y-%m-%dT%H:%M:%S"), "size": g["size"], "source": g["source"]}
                    for g in backup.generations(backup.resolve_dir(cfg["dir"]) / backup.FOLDER)]
        except backup.BackupError:
            gens = []
    return {"dir": cfg["dir"], "diagnostics": backup.diagnostics_section(), "generations": gens}


@router.get("")
async def get_status(user: User = Depends(require_admin)):
    return await asyncio.to_thread(_list)


@router.put("/config")
async def put_config(body: ConfigBody, user: User = Depends(require_admin)):
    try:
        cfg = await asyncio.to_thread(backup.save, body.model_dump(exclude_none=True))
    except backup.BackupError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    return {k: v for k, v in cfg.items() if k != "source_id"}


@router.post("/run")
async def run_now(user: User = Depends(require_admin)):
    out = await asyncio.to_thread(lambda: backup.run(user=True))
    if not out.get("ok"):
        raise HTTPException(status_code=409, detail=out.get("error") or ("置き場が未設定です" if out.get("skipped") == "unconfigured" else "ほかのバックアップが動いています"))
    return out


@router.post("/restore-test")
async def run_test(user: User = Depends(require_admin)):
    out = await asyncio.to_thread(backup.restore_test)
    if not out.get("ok"):
        raise HTTPException(status_code=409, detail=out.get("error") or "試せません（置き場が未設定です）")
    return out


@router.post("/restore")
async def restore(body: RestoreBody, user: User = Depends(require_admin)):
    try:
        out = await asyncio.to_thread(backup.restore, body.name)
    except backup.BackupError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    return {**out, "restart_hint": "予約しました。アプリを再起動すると戻ります（今のデータは restore-backup-<時刻>/ にも退避されます）"}
