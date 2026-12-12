"""Knowledge Atlas の API（/api/v1。計画 §10 の契約）。**つないだ ControlDeck の連携の鍵（scope=link）だけ**が読み書きできる（link_user。session・読み取りのトークンは 403）。

読む: GET /atlas/taxonomy・/atlas/fields/{code}/concepts・/atlas/concepts/{id}・/atlas/books・/atlas/progress、GET /knowledge/books/{pid}/page/{koma}（原本の置き場 → 無ければ IIIF から 1 枚）。
書く（冪等）: POST /knowledge/demand（引かれた文書）・/atlas/mentions・/atlas/classes（PC が P3・P5 の結果を書き戻す）。
本文・チャンク・埋め込みの書き込みは既存の POST /knowledge/documents（intake の 1 つの入口）。仕事は既存の POST /jobs/claim・/jobs/complete（種類 atlas.p2〜p5）。
"""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from noesis import atlas, atlas_claims, concept_dict, conn_ndl, ndl_store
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
    except (atlas.AtlasError, ShardError, ndl_store.StoreError) as exc:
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
async def concept(concept_id: int, include_vault: bool = False, include_hidden: int = 0, user: AuthUser = Depends(link_user), db: Session = Depends(get_news_db)):
    """概念の札。項目（claims）は状態 → as_of の新しい順 → 根拠の数。status=wrong は既定で返さず、include_hidden=1 のときだけ理由つきで返す。"""
    return await _run(lambda: atlas.concept_card(db, concept_id, vault=_vault(user, include_vault), include_hidden=bool(include_hidden)))


@router.get("/atlas/books")
async def books(field: str = "", sub: str = "", q: str = "", stage: str = "", cursor: str = "", limit: int = 50, user: AuthUser = Depends(link_user), db: Session = Depends(get_news_db)):
    return await _run(lambda: atlas.books(db, field=sub or field, q=q, stage=stage, cursor=cursor, limit=limit))


@router.get("/atlas/progress")
async def progress(user: AuthUser = Depends(link_user), db: Session = Depends(get_news_db)):
    return await _run(atlas.progress, db)


@router.get("/atlas/status")
async def status(user: AuthUser = Depends(link_user), db: Session = Depends(get_news_db)):
    return await _run(atlas.status, db)


@router.get("/atlas/suggest")
async def suggest(q: str = "", limit: int = 8, include_vault: bool = False, user: AuthUser = Depends(link_user), db: Session = Depends(get_news_db)):
    return await _run(lambda: atlas.suggest(db, q, limit, vault=_vault(user, include_vault)))


@router.get("/atlas/concepts/{concept_id}/books")
async def concept_books(concept_id: int, decade: int | None = None, cursor: str = "", limit: int = 50, include_vault: bool = False, user: AuthUser = Depends(link_user),
                        db: Session = Depends(get_news_db)):
    return await _run(lambda: atlas.concept_books(db, concept_id, decade=decade, cursor=cursor, limit=limit, vault=_vault(user, include_vault)))


@router.get("/atlas/books/{pid}")
async def book_one(pid: str, user: AuthUser = Depends(link_user)):
    if not pid.isdigit():
        raise HTTPException(status_code=422, detail="PID は数字だけです")
    return await _run(atlas.book_one, pid)


@router.get("/atlas/books/{pid}/concepts")
async def book_concepts(pid: str, include_vault: bool = False, user: AuthUser = Depends(link_user), db: Session = Depends(get_news_db)):
    if not pid.isdigit():
        raise HTTPException(status_code=422, detail="PID は数字だけです")
    return await _run(lambda: atlas.book_concepts(db, pid, vault=_vault(user, include_vault)))


class PriorityBody(BaseModel):
    target: str = Field(default="P5", max_length=2)


@router.post("/atlas/books/{pid}/priority")
async def priority_set(pid: str, body: PriorityBody | None = None, user: AuthUser = Depends(link_user), db: Session = Depends(get_news_db)):
    """「この本を深く読む」（最優先の列へ）。応答に列の位置。"""
    if not pid.isdigit():
        raise HTTPException(status_code=422, detail="PID は数字だけです")
    return await _run(atlas.priority_set, db, pid, (body or PriorityBody()).target)


@router.delete("/atlas/books/{pid}/priority")
async def priority_unset(pid: str, user: AuthUser = Depends(link_user), db: Session = Depends(get_news_db)):
    if not pid.isdigit():
        raise HTTPException(status_code=422, detail="PID は数字だけです")
    return await _run(atlas.priority_unset, db, pid)


@router.get("/knowledge/books/{pid}/page/{koma}/text")
async def page_text(pid: str, koma: int, user: AuthUser = Depends(link_user), db: Session = Depends(get_news_db)):
    """ページの原文（行の type・bbox・conf・text・text_norm、ページの寸法、章・節）。"""
    try:
        ndl_store.pid_dir(pid)
        ndl_store.page_name(koma)
    except ndl_store.StoreError as exc:
        _err(exc)
    return await _run(atlas.page_text, db, pid, koma)


@router.get("/knowledge/books/{pid}/page/{koma}")
async def page(pid: str, koma: int, w: int | None = None, cached_only: int = 0, user: AuthUser = Depends(link_user)):
    """ページの画像（JPEG）。w は幅（64〜2400。既定 1200）。cached_only=1 は置き場だけを見て、無ければ 204。取りに行っているあいだは 202（Retry-After）。
    置き場に無ければ IIIF から 1 枚取って溜める（connector ndl_text の礼儀・予算の下）。"""
    try:
        ndl_store.pid_dir(pid)
        ndl_store.page_name(koma, w)
    except ndl_store.StoreError as exc:
        _err(exc)
    try:
        data = await conn_ndl.fetch_page(pid, koma, w, cached_only=bool(cached_only))
    except conn_ndl.PageBusy:
        return Response(status_code=202, headers={"Retry-After": "2"})
    except conn_ndl.PageError as exc:
        _err(exc)
    if data is None:
        return Response(status_code=204)
    return Response(content=data, media_type="image/jpeg", headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private, max-age=86400"})


class DemandBody(BaseModel):
    idents: list[str] = Field(min_length=1, max_length=200)
    source: str = Field(default="search", max_length=12)
    shard: str = Field(default="books", max_length=31)


@router.post("/knowledge/demand")
async def demand(body: DemandBody, user: AuthUser = Depends(link_user)):
    if body.shard != atlas.SHARD:
        raise HTTPException(status_code=422, detail="需要を数える分野は books だけです")
    return await _run(atlas.record_demand, body.idents, body.source, shard=body.shard)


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
    shard: str = Field(default="books", max_length=31)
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


class TriageBody(BaseModel):
    verdict: str = Field(max_length=8)
    reason: str = Field(default="", max_length=300)
    summary: str = Field(default="", max_length=1500)
    kinds: list[str] = Field(default_factory=list, max_length=10)
    fields: list[str] = Field(default_factory=list, max_length=10)
    model: str = Field(default="", max_length=80)
    version: str = Field(default="", max_length=16)


@router.post("/atlas/books/{pid}/triage")
async def triage(pid: str, body: TriageBody, user: AuthUser = Depends(link_user)):
    """選別（P1.5）の結果を書き戻す（verdict = include・hold・exclude）。meta.triage に保存し、text_status を ok・hold・excluded にする。冪等。人の判断（include・pin）は上書きしない。"""
    if not pid.isdigit():
        raise HTTPException(status_code=422, detail="PID は数字だけです")
    return await _run(atlas.triage_set, pid, body.model_dump())


@router.post("/atlas/books/{pid}/include")
async def include(pid: str, user: AuthUser = Depends(link_user)):
    """判定を「取り込む」に上書きする（hold・exclude の本を流れに戻す）。"""
    if not pid.isdigit():
        raise HTTPException(status_code=422, detail="PID は数字だけです")
    return await _run(atlas.include_book, pid)


class RedoBody(BaseModel):
    from_stage: str = Field(default="p2", alias="from", max_length=4)      # いまは "p2"（分割から）だけ


@router.post("/atlas/books/{pid}/redo")
async def redo(pid: str, body: RedoBody | None = None, user: AuthUser = Depends(link_user)):
    """分割の版が上がった本を P2（分割）から作り直す: 段を P1 へ戻し（選別の判定は残す）、機械が作った項目・言及を消し（人の判断が付いたものは残す）、atlas.p2 の仕事を作る。冪等。"""
    if not pid.isdigit():
        raise HTTPException(status_code=422, detail="PID は数字だけです")
    if body is not None and body.from_stage != "p2":
        raise HTTPException(status_code=422, detail="from は p2 だけです")
    return await _run(atlas.redo_from_p2, pid)


class EvidenceRow(BaseModel):
    kind: str = Field(max_length=12)
    stance: str = Field(default="support", max_length=10)
    ref: str = Field(default="", max_length=200)
    quote: str = Field(default="", max_length=300)
    quote_modern: str = Field(default="", max_length=300)


class ClaimRow(BaseModel):
    doc_ident: str = Field(max_length=300)
    chunk_ord: int = Field(default=0, ge=0)
    entity_id: int | None = None
    concept: str = Field(default="", max_length=200)
    kind: str = Field(default="other", max_length=16)
    text: str = Field(min_length=1, max_length=2000)
    value: str = Field(default="", max_length=120)
    quote: str = Field(min_length=1, max_length=300)      # 本の原文の引用（チャンクにそのまま無ければ断る）
    quote_modern: str = Field(default="", max_length=300)
    as_of: int | None = Field(default=None, ge=0, le=3000)
    valid_from: str = Field(default="", max_length=10)
    valid_to: str = Field(default="", max_length=10)
    rank: str = Field(default="normal", max_length=12)
    model: str = Field(default="", max_length=200)
    evidences: list[EvidenceRow] = Field(default_factory=list, max_length=20)


class ClaimsBody(BaseModel):
    version: str = Field(min_length=1, max_length=16)
    claims: list[ClaimRow] = Field(min_length=1, max_length=200)


@router.post("/atlas/claims")
async def claims(body: ClaimsBody, user: AuthUser = Depends(link_user)):
    """知識の項目と根拠の書き戻し（冪等・版つき）。quote が原文に無い行は理由つきで断る。新しい項目は status=unverified。"""
    for c in body.claims:
        if c.rank not in atlas_claims.RANKS or any(e.kind not in atlas_claims.EVIDENCE_KINDS or e.stance not in atlas_claims.STANCES for e in c.evidences):
            raise HTTPException(status_code=422, detail="rank・根拠の kind・stance が正しくありません")
    return await _run(atlas_claims.put_claims, [c.model_dump() for c in body.claims], body.version)


class StatusBody(BaseModel):
    status: str = Field(max_length=12)
    reason: str = Field(max_length=24)      # 符号: legacy_unit・superseded_standard・ocr_suspect・contradicted・wiki_mismatch・rule・human
    decided_by: str = Field(max_length=8)      # rule・verify・human
    note: str = Field(default="", max_length=300)
    rank: str = Field(default="", max_length=12)
    valid_to: str = Field(default="", max_length=10)
    superseded_by: str = Field(default="", max_length=120)
    model: str = Field(default="", max_length=80)
    version: str = Field(default="", max_length=16)


@router.post("/atlas/claims/{claim_id}/status")
async def claim_status(claim_id: int, body: StatusBody, user: AuthUser = Depends(link_user)):
    """項目の状態を変える（理由と、決めたのが rule・verify・human のどれかは必須）。変更の履歴は消さずに残る。"""
    return await _run(lambda: atlas_claims.set_status(claim_id, **body.model_dump()))


class StatusBulkBody(BaseModel):
    book: str = Field(min_length=1, max_length=300)      # pid か doc_ident（ndl:<pid>）
    from_status: str = Field(max_length=12)      # 今の状態
    from_reason: str = Field(default="", max_length=24)      # 今の理由（空＝問わない）
    status: str = Field(max_length=12)
    reason: str = Field(max_length=24)
    decided_by: str = Field(max_length=8)
    note: str = Field(default="", max_length=300)
    version: str = Field(default="", max_length=16)
    dry_run: bool = False
    limit: int = Field(default=atlas_claims.BULK_MAX, ge=1, le=atlas_claims.BULK_MAX)


@router.post("/atlas/claims/status-bulk")
async def claims_status_bulk(body: StatusBulkBody, user: AuthUser = Depends(link_user)):
    """1 冊の項目を、今の状態・理由で選んでまとめて状態を変える（誤った印の外し）。1 回の上限 5,000 件（has_more なら続けて呼ぶ）。履歴は 1 件ずつ残り、人の判断は上書きしない（skipped_human）。dry_run は件数だけ。"""
    return await _run(lambda: atlas_claims.set_status_bulk(**body.model_dump()))


class ClassRow(BaseModel):
    doc_ident: str = Field(max_length=300)
    scheme: str = Field(max_length=12)
    code: str = Field(min_length=1, max_length=80)
    basis: str = Field(default="inferred", max_length=12)


class ClassesBody(BaseModel):
    version: str = Field(min_length=1, max_length=16)
    classes: list[ClassRow] = Field(min_length=1, max_length=500)


@router.post("/atlas/classes")
async def classes(body: ClassesBody, user: AuthUser = Depends(link_user)):
    for c in body.classes:
        if c.scheme not in atlas.SCHEMES or c.basis not in atlas.BASES:
            raise HTTPException(status_code=422, detail="scheme か basis が正しくありません")
    return await _run(atlas.put_classes_api, [c.model_dump() for c in body.classes])
