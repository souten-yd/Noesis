"""知識の分野の API（/api/v1/knowledge）。計画 N2。

読み取り（session か任意のトークン。**範囲は既定で公開だけ**。金庫は include_vault=true を明示し、かつ本人のログインか連携の鍵のスコープ vault があるときだけ。無ければ 403）:
  GET /knowledge/shards・POST /knowledge/search（POST だが読むだけ）・GET /knowledge/documents/{shard}/{id}・GET /knowledge/manifest/{shard}（文書の目録と中身の指紋。移行の照合用）。
  変更の配りは既存の GET /changes?shard=<分野> を使う（同じ形・分野ごとの cursor。link_router）。
書き込み（本人のログイン `session` か、つないだ ControlDeck の連携の鍵 `link`）: POST /knowledge/documents・DELETE /knowledge/documents/{shard}/{id}。入口は knowledge/intake.py だけ。
管理（session の管理者）: POST /knowledge/shards（分野を足す）・PUT /knowledge/shards/{id}/state（常駐・索引のみ・休止）・PUT /knowledge/options。
"""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from noesis import auth
from noesis.auth import AuthUser, read_user, require_admin
from noesis.knowledge import access, guard, intake, pool, registry
from noesis.knowledge.registry import ShardError

router = APIRouter(prefix="/knowledge", tags=["knowledge"])


async def _run(fn, *args, **kwargs):
    try:
        return await asyncio.to_thread(fn, *args, **kwargs)
    except ShardError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from None


def _scope(user: AuthUser, include_vault: bool) -> pool.Scope:
    try:
        scope = access.scope_of(user, include_vault)
    except ShardError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from None
    if scope.vault:
        guard.mark_read()      # この要求の中では LLM を呼べない
    return scope


async def knowledge_writer(request: Request) -> tuple[AuthUser, str]:
    """書き込める利用者と経路。連携の鍵（link）か、本人のログイン（session。同じ作りの CSRF 検査つき）。"""
    if auth._bearer(request):  # noqa: SLF001
        return await auth.link_user(request), "link"
    user = await auth.current_user(request)
    return await auth.require_admin(user), "session"


# ---- 読む ----

@router.get("/shards")
async def shards(detail: bool = False, include_vault: bool = False, user: AuthUser = Depends(read_user)):
    scope = _scope(user, include_vault)
    return {"shards": await _run(access.list_shards, scope, detail=detail), "options": registry.options(), "states": list(registry.STATES),
            "vault_permitted": access.vault_permitted(user)}


class SearchBody(BaseModel):
    q: str = Field(default="", max_length=200)
    shards: list[str] | None = Field(default=None, max_length=32)
    deep: bool = False
    vector: list[float] | None = Field(default=None, max_length=4096)
    limit: int = Field(default=20, ge=1, le=access.SEARCH_LIMIT_MAX)
    include_vault: bool = False


@router.post("/search")
async def search(body: SearchBody, user: AuthUser = Depends(read_user)):
    scope = _scope(user, body.include_vault)
    return await _run(access.search, scope, body.q, shards=body.shards, deep=body.deep, vector=body.vector, limit=body.limit)


@router.get("/documents/{shard}/{doc_id}")
async def document(shard: str, doc_id: int, body: bool = False, include_vault: bool = False, user: AuthUser = Depends(read_user)):
    scope = _scope(user, include_vault)
    return await _run(access.get_document, scope, shard, doc_id, body=body)


@router.get("/manifest/{shard}")
async def manifest(shard: str, after_id: int = 0, limit: int = access.MANIFEST_LIMIT_MAX, include_vault: bool = False, light: bool = False, user: AuthUser = Depends(read_user)):
    """分野の文書の目録（id・識別子・中身の指紋・meta の指紋・埋め込みの数・区分）。ControlDeck の移行（N4）が件数と中身を照らし合わせ、再開に使う。読むだけ。
    light=true は本体を読まず fp を空で返す（講座の取り込みの「入っているか」の確認用）。"""
    scope = _scope(user, include_vault)
    return await _run(access.manifest, scope, shard, after_id=after_id, limit=limit, light=light)


# ---- 書く（入口 intake だけ） ----

class DocBody(BaseModel):
    shard: str = Field(min_length=2, max_length=31)
    ident: str = Field(min_length=1, max_length=1100)
    kind: str = Field(default="other", max_length=12)
    title: str = Field(default="", max_length=400)
    url: str = Field(default="", max_length=1000)
    source: str = Field(default="", max_length=120)
    published_at: str | None = Field(default=None, max_length=32)
    version: str = Field(default="", max_length=64)
    abstract: str = Field(default="", max_length=6000)
    meta: dict = Field(default_factory=dict)
    body: str | None = None
    chunks: list[dict] = Field(default_factory=list, max_length=intake.CHUNKS_MAX)
    vectors: list[list[float]] | None = Field(default=None, max_length=intake.CHUNKS_MAX)
    policy: dict | None = None      # ControlDeck が判定した policy（規格など needs_policy の分野では必須）。公開・金庫の区分は入口が決める
    include_vault: bool = False


@router.post("/documents")
async def put_document(body: DocBody, who: tuple[AuthUser, str] = Depends(knowledge_writer)):
    user, via = who
    scope = _scope(user, body.include_vault or registry.is_vault_id(body.shard))
    rec = body.model_dump(include={"ident", "kind", "title", "url", "source", "published_at", "version", "abstract", "meta"})

    def go():
        return intake.intake(body.shard, scope, rec, policy=body.policy, via=via, body=body.body, chunks=body.chunks, vectors=body.vectors)
    return await _run(go)


@router.delete("/documents/{shard}/{doc_id}")
async def delete_document(shard: str, doc_id: int, include_vault: bool = False, who: tuple[AuthUser, str] = Depends(knowledge_writer)):
    user, _via = who
    scope = _scope(user, include_vault or registry.is_vault_id(shard))
    return await _run(intake.remove, shard, scope, doc_id)


# ---- 管理 ----

class ShardNew(BaseModel):
    id: str = Field(min_length=2, max_length=31)
    label: str = Field(default="", max_length=40)
    vault: bool = False
    needs_policy: bool = False


@router.post("/shards")
async def add_shard(body: ShardNew, user: AuthUser = Depends(require_admin)):
    sh = await _run(registry.add, body.id, body.label, vault=body.vault, needs_policy=body.needs_policy)
    return sh.public()


class StateBody(BaseModel):
    state: str = Field(max_length=12)


@router.put("/shards/{shard}/state")
async def set_state(shard: str, body: StateBody, user: AuthUser = Depends(require_admin)):
    return (await _run(access.set_state, shard, body.state)).public()


class OptionsBody(BaseModel):
    max_open_bodies: int | None = Field(default=None, ge=1, le=16)
    idle_seconds: int | None = Field(default=None, ge=5, le=3600)


@router.put("/options")
async def set_options(body: OptionsBody, user: AuthUser = Depends(require_admin)):
    return await _run(registry.set_options, **body.model_dump())
