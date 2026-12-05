"""スキルの台帳の API（/api/v1/skills）。設計は skills.py。

機械（link_user・つないだ ControlDeck）: GET /skills/ledger/state（読む・read の権限）・PUT /skills/ledger/state（変えた分だけ書く・skills の権限・CAS）・
POST /skills/ledger/migrate（移行・skills の権限）・GET /skills/ledger/export（戻すための全部）・POST /skills/ledger/evaluate。
画面（session）: GET /skills（一覧と評価）・GET /skills/snapshots・POST /skills/evaluate（管理者）。
"""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from noesis import board, link, skills
from noesis import db as news_db
from noesis.auth import AuthUser, current_user, link_user, require_admin

router = APIRouter(prefix="/skills", tags=["skills"])


async def _call(fn, *args, **kw):
    try:
        return await asyncio.to_thread(fn, *args, **kw)
    except board.BoardError as exc:
        raise HTTPException(status_code=exc.status, detail=(f"[{exc.code}] " if exc.code else "") + exc.message) from None


async def _machine(user: AuthUser, role: str) -> str:
    name = await asyncio.to_thread(link.peer_name, user.token_id)
    if not name:
        raise HTTPException(status_code=403, detail="機械の名前を決められません（つなぎ直してください）")
    await _call(_check_role, name, role)
    return name


def _check_role(name: str, role: str) -> None:
    with news_db.session() as db:
        m = db.get(board.BoardMachine, name)
        roles = board.roles_of(m) if m is not None else set(board.DEFAULT_ROLES)
        if role not in roles:
            raise board.BoardError(403, f"この機械の鍵には「{role}」の権限がありません（管理者が Noesis で与えます）", "no_role")


@router.get("/ledger/state")
async def ledger_state(user: AuthUser = Depends(link_user)):
    await _machine(user, "read")
    return await _call(skills.get_state)


class PutBody(BaseModel):
    base_rev: int = Field(ge=0)
    changes: dict
    by: str = Field(default="", max_length=60)


@router.put("/ledger/state")
async def ledger_put(body: PutBody, user: AuthUser = Depends(link_user)):
    name = await _machine(user, skills.SKILL_ROLE)
    return await _call(skills.put_state, name, body.base_rev, body.changes, body.by)


class MigrateBody(BaseModel):
    state: dict
    digest: str = Field(min_length=64, max_length=64)
    by: str = Field(default="", max_length=60)
    replace: bool = False


@router.post("/ledger/migrate")
async def ledger_migrate(body: MigrateBody, user: AuthUser = Depends(link_user)):
    name = await _machine(user, skills.SKILL_ROLE)
    return await _call(skills.migrate, name, body.state, body.digest, body.by, body.replace)


@router.get("/ledger/export")
async def ledger_export(user: AuthUser = Depends(link_user)):
    await _machine(user, "read")
    return await _call(skills.export_state)


@router.post("/ledger/evaluate")
async def ledger_evaluate(user: AuthUser = Depends(link_user)):
    name = await _machine(user, skills.SKILL_ROLE)
    return await _call(skills.evaluate, name)


@router.get("")
async def list_skills(user: AuthUser = Depends(current_user)):
    return await _call(skills.list_skills)


@router.get("/snapshots")
async def snapshots(user: AuthUser = Depends(require_admin)):
    return {"snapshots": await _call(skills.snapshots)}


@router.post("/evaluate")
async def evaluate(user: AuthUser = Depends(require_admin)):
    return await _call(skills.evaluate, "", force=True)
