"""掲示板の API（/api/v1/board）。機械の鍵（連携トークン scope=link）で入る。設計は board.py・docs/PLAN-board.md。

機械（link_user）: POST /board/posts（束）・GET /board/posts・GET /board/tasks・POST /board/claim・POST /board/tasks/{uid}/extend・POST /board/tasks/{uid}/transition・POST /board/tasks/{uid}/gate。
管理者（session）: GET /board/machines・PUT /board/machines/{name}（権限・信頼）・GET /board/quarantine・POST /board/quarantine/{id}/resolve。
機械の名前は連携トークンの持ち主から決める（本文の申告は信じない）。写し・切り替え中は書き込みを 409 で断る（正本へ送る）。
"""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from noesis import board, board_view, link
from noesis import pitfalls
from noesis.auth import AuthUser, current_user, link_user, require_admin

router = APIRouter(prefix="/board", tags=["board"])


async def _machine(user: AuthUser) -> str:
    name = await asyncio.to_thread(link.peer_name, user.token_id)
    if not name:
        raise HTTPException(status_code=403, detail="機械の名前を決められません（つなぎ直してください）")
    board.touch(name)
    return name


async def _call(fn, *args, **kw):
    try:
        return await asyncio.to_thread(fn, *args, **kw)
    except board.BoardError as exc:
        raise HTTPException(status_code=exc.status, detail=(f"[{exc.code}] " if exc.code else "") + exc.message) from None


async def _role(user: AuthUser, role: str) -> str:
    name = await _machine(user)
    from noesis import db as news_db

    def check() -> None:
        with news_db.session() as db:
            m = db.get(board.BoardMachine, name)
            if m is not None:
                board.need(m, role)
    await _call(check)
    return name


class PostsBody(BaseModel):
    posts: list[dict] = Field(min_length=1, max_length=board.BATCH_MAX)


@router.post("/posts")
async def post_posts(body: PostsBody, user: AuthUser = Depends(link_user)):
    return {"results": await _call(board.post_many, await _machine(user), body.posts)}


@router.get("/posts")
async def get_posts(after: int = 0, limit: int = 50, kinds: str = "", task: str = "", thread: str = "", user: AuthUser = Depends(link_user)):
    await _role(user, "read")
    return await _call(board.read_posts, after, limit, [k for k in kinds.split(",") if k] or None, task, thread)


@router.get("/tasks")
async def get_tasks(state: str = "", claimable: bool = False, limit: int = 50, user: AuthUser = Depends(link_user)):
    await _role(user, "read")
    return {"tasks": await _call(board.list_tasks, state, claimable, limit)}


class ClaimBody(BaseModel):
    task_uid: str = Field(default="", max_length=64)
    holder: dict = Field(default_factory=dict)
    lease_seconds: int = Field(default=board.LEASE_DEFAULT, ge=board.LEASE_MIN, le=board.LEASE_MAX)


@router.post("/claim")
async def post_claim(body: ClaimBody, user: AuthUser = Depends(link_user)):
    return await _call(board.claim, await _machine(user), body.holder, body.task_uid, body.lease_seconds)


class ExtendBody(BaseModel):
    token: int
    lease_seconds: int = Field(default=board.LEASE_DEFAULT, ge=board.LEASE_MIN, le=board.LEASE_MAX)


@router.post("/tasks/{uid}/extend")
async def post_extend(uid: str, body: ExtendBody, user: AuthUser = Depends(link_user)):
    return await _call(board.extend, await _machine(user), uid, body.token, body.lease_seconds)


class TransitionBody(BaseModel):
    to: str = Field(max_length=16)
    token: int | None = None
    note: str = Field(default="", max_length=300)


@router.post("/tasks/{uid}/transition")
async def post_transition(uid: str, body: TransitionBody, user: AuthUser = Depends(link_user)):
    return await _call(board.transition, await _machine(user), uid, body.to, body.token, body.note)


class GateBody(BaseModel):
    passed: list[str] = Field(default_factory=list, max_length=30)


@router.post("/tasks/{uid}/gate")
async def post_gate(uid: str, body: GateBody, user: AuthUser = Depends(link_user)):
    return await _call(board.gate, await _machine(user), uid, body.passed)


@router.get("/pitfalls")
async def get_pitfalls(fp: str = "", files: str = "", text: str = Query(default="", max_length=1000), limit: int = 5, user: AuthUser = Depends(link_user)):
    """つまずきの台帳を引く（関門の不合格のとき）。指紋（コンマ区切り）の完全一致・同じファイルだけ。text は古い呼び手との互換のため受けるだけで無視する（似た症状は出さない）。結果は信頼しない資料。"""
    await _role(user, "read")
    return await _call(pitfalls.find, [x for x in fp.split(",") if x][:20], [x for x in files.split(",") if x][:30], limit)


@router.get("/pitfalls/overview")
async def get_pitfalls_overview(sort: str = "repeats", status: str = "", limit: int = 100, user: AuthUser = Depends(current_user)):
    """画面用の一覧（再発の多い順・直し方つき）。ログインした人。"""
    return await _call(pitfalls.overview, sort, status, limit)


# ---- 管理者 ----

@router.get("/machines")
async def get_machines(user: AuthUser = Depends(require_admin)):
    return {"machines": await asyncio.to_thread(board.list_machines)}


class MachineBody(BaseModel):
    roles: list[str] | None = None
    trust: str | None = None


@router.put("/machines/{name}")
async def put_machine(name: str, body: MachineBody, user: AuthUser = Depends(require_admin)):
    return await _call(board.set_machine, name, body.roles, body.trust, user.username)


@router.get("/quarantine")
async def get_quarantine(user: AuthUser = Depends(require_admin)):
    return {"posts": await asyncio.to_thread(board.quarantined)}


class ResolveBody(BaseModel):
    release: bool = False


@router.post("/quarantine/{post_id}/resolve")
async def resolve(post_id: int, body: ResolveBody, user: AuthUser = Depends(require_admin)):
    return await _call(board.resolve_quarantine, post_id, body.release)


# ---- 画面（管理者）。読む API と、人の操作（答える・閉じる・延長する） ----

@router.get("/view/overview")
async def view_overview(user: AuthUser = Depends(require_admin)):
    return await asyncio.to_thread(board_view.overview)


@router.get("/view/threads")
async def view_threads(category: str = "", limit: int = 60, filter: str = Query(default="", max_length=12), user: AuthUser = Depends(require_admin)):  # noqa: A002
    """開発ごとの 1 行の一覧。filter は active（進行中）・done（終わった）・stumble（つまずきあり）。"""
    return await asyncio.to_thread(board_view.threads, category, limit, filter)


@router.get("/view/thread")
async def view_thread(key: str = Query(max_length=80), user: AuthUser = Depends(require_admin)):
    return await _call(board_view.thread, key)


class AnswerBody(BaseModel):
    thread: str = Field(max_length=80)
    text: str = Field(max_length=board.TEXT_MAX)


@router.post("/view/answer")
async def view_answer(body: AnswerBody, user: AuthUser = Depends(require_admin)):
    return await _call(board_view.answer, user.username, body.thread, body.text)


class CloseBody(BaseModel):
    to: str = Field(max_length=16)
    note: str = Field(default="", max_length=300)


@router.post("/view/tasks/{uid}/close")
async def view_close(uid: str, body: CloseBody, user: AuthUser = Depends(require_admin)):
    return await _call(board_view.close, user.username, uid, body.to, body.note)


class MinutesBody(BaseModel):
    minutes: int = Field(default=15, ge=1, le=60)


@router.post("/view/tasks/{uid}/extend")
async def view_extend(uid: str, body: MinutesBody, user: AuthUser = Depends(require_admin)):
    return await _call(board_view.extend, uid, body.minutes)
