"""Knowledge Atlas の API（/api/v1）。**つないだ ControlDeck の連携の鍵（scope=link）だけ**が読み書きできる（link_user。session・読み取りのトークンは 403）。金庫の文書から来た根拠は、鍵の範囲の外には件数にも出さない。

2026-12-13: 国会図書館（NDL）専用の API（本の一覧・段・優先・選別・ページの画像・需要・項目 claims・分類の書き戻し）は削除した。残したのは概念の入口だけ。
読む: GET /atlas/taxonomy・/atlas/fields/{code}/concepts・/atlas/concepts/{id}・/atlas/concepts/lookup・/atlas/suggest。
書く（冪等）: POST /atlas/mentions（engineering・software の文書の断片を概念へ結ぶ。ControlDeck の simbench）・POST /atlas/concepts/bulk（概念の辞書）。
本文・チャンクの書き込みは既存の POST /knowledge/documents（intake の 1 つの入口）。
"""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from noesis import atlas, concept_dict
from noesis.auth import AuthUser, link_user
from noesis.db import get_news_db
from noesis.knowledge import access
from noesis.knowledge.registry import ShardError

router = APIRouter(tags=["atlas"])

def _err(exc: Exception):
    status = getattr(exc, "status", 422)
    raise HTTPException(status_code=status, detail=getattr(exc, "message", str(exc))) from None


def _vault(user: AuthUser, include_vault: bool) -> bool:
    """読み出しの範囲。既定は公開だけ。金庫の文書から来た根拠も含めるのは、include_vault=true を明示し、かつ連携の鍵に vault が許されているときだけ（無ければ 403）。"""
    try:
        return access.scope_of(user, include_vault).vault
    except ShardError as exc:
        _err(exc)


async def _run(fn, *args, **kwargs):
    try:
        return await asyncio.to_thread(fn, *args, **kwargs)
    except (atlas.AtlasError, ShardError) as exc:
        _err(exc)



@router.get("/atlas/taxonomy")
async def taxonomy(scheme: str = "field", include_vault: bool = False, user: AuthUser = Depends(link_user), db: Session = Depends(get_news_db)):
    return await _run(lambda: atlas.tree(db, scheme, vault=_vault(user, include_vault)))


@router.get("/atlas/fields/{code}/concepts")
async def field_concepts(code: str, limit: int = 50, cursor: str = "", sub: str = "", include_vault: bool = False, user: AuthUser = Depends(link_user), db: Session = Depends(get_news_db)):
    return await _run(lambda: atlas.field_concepts(db, code, limit, cursor=cursor, sub=sub, vault=_vault(user, include_vault)))


class ConceptRow(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    aliases: list[str] = Field(default_factory=list, max_length=60)
    qid: str = Field(default="", max_length=20)
    en_title: str = Field(default="", max_length=255)
    definition: str = Field(default="", max_length=1200)
    source_url: str = Field(default="", max_length=500)
    page_id: int = Field(default=0, ge=0)
    as_of: str = Field(default="", max_length=8)
    license: str = Field(max_length=24)
    fields: list[str] = Field(default_factory=list, max_length=12)


class ConceptsBody(BaseModel):
    concepts: list[ConceptRow] = Field(min_length=1, max_length=500)


@router.post("/atlas/concepts/bulk")
async def concepts_bulk(body: ConceptsBody, user: AuthUser = Depends(link_user)):
    """概念の辞書（Wikipedia のダンプ・CC BY-SA 4.0）を 500 件まで冪等に書く。公開・AI 可。QID → 題の正規化キー → 名寄せの記録の順で既存の概念へ結ぶ。"""
    return await _run(concept_dict.put_bulk, [c.model_dump() for c in body.concepts])


@router.get("/atlas/concepts/lookup")
async def concepts_lookup(name: str, limit: int = 5, user: AuthUser = Depends(link_user)):
    """名前（旧字体・別名・表記ゆれ）から概念の辞書を引く。"""
    return {"matches": await _run(concept_dict.lookup, name, max(1, min(limit, 20)))}


@router.get("/atlas/concepts/{concept_id}")
async def concept(concept_id: int, include_vault: bool = False, user: AuthUser = Depends(link_user), db: Session = Depends(get_news_db)):
    """概念の札（上位・下位・関連・根拠の断片・辞書）。"""
    return await _run(lambda: atlas.concept_card(db, concept_id, vault=_vault(user, include_vault)))


@router.get("/atlas/suggest")
async def suggest(q: str = "", limit: int = 8, include_vault: bool = False, user: AuthUser = Depends(link_user), db: Session = Depends(get_news_db)):
    return await _run(lambda: atlas.suggest(db, q, limit, vault=_vault(user, include_vault)))


class MentionRow(BaseModel):
    doc_ident: str = Field(max_length=300)
    chunk_ord: int = Field(default=0, ge=0)
    entity_id: int | None = None
    concept: str = Field(default="", max_length=200)      # entity_id の代わりに名前（無ければ type=concept の物を作る）
    aliases: list[str] = Field(default_factory=list, max_length=20)      # 名前の対訳・言い換え（日英）。名前で見つからないとき既存の概念を探す手がかりにし、概念の別名（EntityAlias）へ足す
    role: str = Field(default="mention", max_length=16)
    quote: str = Field(default="", max_length=600)
    quote_modern: str = Field(default="", max_length=600)      # 現代語の層の同じ範囲（任意。照合は quote と原文で行う）
    basis: str = Field(default="extracted", max_length=16)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    review_status: str = Field(default="pending", max_length=10)


class MentionsBody(BaseModel):
    shard: str = Field(max_length=31)
    version: str = Field(min_length=1, max_length=16)
    mentions: list[MentionRow] = Field(min_length=1, max_length=500)


@router.post("/atlas/mentions")
async def mentions(body: MentionsBody, user: AuthUser = Depends(link_user)):
    if body.shard not in atlas.MENTION_SHARDS:
        raise HTTPException(status_code=422, detail="結ぶ分野は " + "・".join(atlas.MENTION_SHARDS) + " のどれかです")
    rows = []
    for m in body.mentions:
        if m.role not in atlas.ROLES or m.review_status not in atlas.REVIEW:
            raise HTTPException(status_code=422, detail="role か review_status が正しくありません")
        rows.append({**m.model_dump(), "version": body.version})
    return await _run(atlas.put_mentions, rows, shard=body.shard)
