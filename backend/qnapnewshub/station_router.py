"""ニュースステーションの API（/api/v1/station）。読む API は session か読み取りのトークン（GET だけ）。作り直し・設定の変更は管理者だけ。"""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from qnapnewshub import station
from qnapnewshub.auth import AuthUser as User
from qnapnewshub.auth import read_user, require_admin
from qnapnewshub.db import get_news_db
from qnapnewshub.sources import ConfigError

router = APIRouter(prefix="/station", tags=["station"])


class RebuildIn(BaseModel):
    field: str = Field("", max_length=30)


@router.get("")
def get_station(week: str = Query("", pattern=r"^(\d{4}-\d{2}-\d{2})?$"), user: User = Depends(read_user), db: Session = Depends(get_news_db)):
    """今週（既定は最新の週）の分野ごとの「今週の流れ」とトップニュースカード。week（その週の月曜 YYYY-MM-DD）で過去の週。読むだけ。"""
    return station.view(db, week)


@router.get("/weeks")
def get_weeks(user: User = Depends(read_user), db: Session = Depends(get_news_db)):
    return {"weeks": station.weeks(db)}


@router.get("/config")
def get_config(user: User = Depends(require_admin)):
    return station.load()


@router.put("/config")
async def put_config(body: dict, user: User = Depends(require_admin)):
    try:
        return await asyncio.to_thread(station.save, body)
    except ConfigError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


@router.post("/rebuild")
async def rebuild(body: RebuildIn, tasks: BackgroundTasks, user: User = Depends(require_admin)):
    """作り直す（管理者）。時間がかかるので裏で動かし、すぐ返す。進み具合は GET /station の running。"""
    if station.is_running():
        return {"started": False, "reason": "running"}
    cfg = station.load()
    if body.field and body.field not in {f["id"] for f in cfg["fields"]}:
        raise HTTPException(status_code=404, detail="その分野はありません")
    tasks.add_task(station.rebuild, body.field)
    return {"started": True}
