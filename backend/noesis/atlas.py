"""Knowledge Atlas の概念の入口の読み書き。概念（entities の type=concept）と、分野（engineering・software）の文書の言及（knowledge_mentions）を結ぶ。

2026-12-13: 国会図書館（NDL）専用の部分（本の一覧・段・優先・選別・ページ・需要・項目 claims）は削除した（docs/ATLAS.md）。残したのは次のとおり。
- **knowledge_mentions**: 文書の断片 ⇄ 概念。ControlDeck の simbench が engineering・software の文書を概念へ結ぶ（POST /atlas/mentions）。quote は該当のチャンクの本文に**一字一句**あること（空白は無視）を確かめてから受ける。
- 概念の札。分野の木・分野の概念・名前の提案（taxonomy・fields・suggest）は呼び手が無いので 12/25 に削除した（表 taxonomy・doc_classes は古い DB との互換で残る）。HTTP は atlas_router.py。同期の関数（asyncio.to_thread から呼ぶ）。DB への書き込みは書き手のスレッド（writer.run）で。
"""
from __future__ import annotations

import re
import unicodedata
from datetime import datetime, timezone

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from noesis import db as news_db
from noesis.db import Entity, EntityAlias, KnowledgeMention, Relationship
from noesis.extract import normalize_key
from noesis.knowledge import pool

# 概念への言及（mentions）を結べる分野（ControlDeck の simbench が engineering のベンチマーク・software の参照の実装の索引を概念で引くために使う）
MENTION_SHARDS = ("engineering", "software")
ROLES = ("mention", "defines", "uses", "example", "heading")
REVIEW = ("pending", "confirmed", "rejected")

def sens_of(vault: bool) -> tuple[str, ...]:
    """呼び手の鍵の範囲で見てよい区分。既定は公開だけ。金庫（confidential）の文書から来た根拠は、範囲の外には件数にも入れない。"""
    return ("public", "confidential") if vault else ("public",)


class AtlasError(Exception):
    def __init__(self, message: str, status: int = 422) -> None:
        super().__init__(message)
        self.message = message
        self.status = status


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---- 概念 ----

def concept_card(db: Session, entity_id: int, *, mentions: int = 20, vault: bool = False) -> dict:
    """概念の札: 名前・別名・上位と下位（part_of）・関連・根拠の文書と断片（原文の引用）。"""
    sens = sens_of(vault)
    ent = db.get(Entity, int(entity_id))
    if ent is None or ent.type != "concept" or ent.sensitivity not in sens:
        raise AtlasError("その概念はありません", 404)
    aliases = [a for (a,) in db.execute(select(EntityAlias.alias).where(EntityAlias.entity_id == ent.id)).all()]

    def rels(where):
        return list(db.scalars(select(Relationship).where(where).order_by(Relationship.confidence.desc()).limit(50)))

    names = {}

    def name_of(i: int) -> str:
        if i not in names:
            e = db.get(Entity, i)
            names[i] = e.name if e and e.sensitivity in sens else ""      # 範囲の外の概念は、名前も出さない
        return names[i]

    parents = [{"id": r.object_id, "name": name_of(r.object_id), "status": r.status, "confidence": r.confidence} for r in rels(and_(Relationship.subject_id == ent.id, Relationship.type == "part_of")) if name_of(r.object_id)]
    children = [{"id": r.subject_id, "name": name_of(r.subject_id), "status": r.status, "confidence": r.confidence} for r in rels(and_(Relationship.object_id == ent.id, Relationship.type == "part_of")) if name_of(r.subject_id)]
    other = []
    for r in rels(and_(((Relationship.subject_id == ent.id) | (Relationship.object_id == ent.id)), Relationship.type != "part_of")):
        oid = r.object_id if r.subject_id == ent.id else r.subject_id
        if not name_of(oid):
            continue
        other.append({"id": oid, "name": name_of(oid), "type": r.type, "status": r.status, "confidence": r.confidence})
    live = and_(KnowledgeMention.entity_id == ent.id, KnowledgeMention.review_status != "rejected", KnowledgeMention.sensitivity.in_(sens))
    ms = db.scalars(select(KnowledgeMention).where(live).order_by(KnowledgeMention.confidence.desc(), KnowledgeMention.id).limit(max(1, min(int(mentions), 100)))).all()
    docs = int(db.scalar(select(func.count(func.distinct(KnowledgeMention.doc_ident))).where(live)) or 0)
    from noesis import concept_dict

    return {"id": ent.id, "name": ent.name, "type": ent.type, "aliases": aliases, "parents": parents, "children": children, "related": other, "docs": docs,
            "wiki": concept_dict.of_entity(db, ent.id),      # 概念の辞書（Wikipedia・CC BY-SA 4.0）。無ければ None
            "mentions": [{"shard": m.shard, "doc_ident": m.doc_ident, "chunk_ord": m.chunk_ord, "role": m.role, "quote": m.quote, "quote_modern": m.quote_modern, "basis": m.basis,
                          "confidence": m.confidence, "review_status": m.review_status} for m in ms]}


# ---- 書き戻し（ControlDeck → Noesis）----

def _squash(s: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", s or ""))


def _chunk_texts(shard: str, wanted: dict[str, set[int]]) -> dict[tuple[str, int], str]:
    """(doc_ident, ord) → チャンクの本文（引用の照合用）。文書・チャンクが無ければ入らない。"""
    out: dict[tuple[str, int], str] = {}
    if not wanted:
        return out
    with pool.acquire(shard, pool.PUBLIC, body=True) as (idx, body):
        for ident, ords in wanted.items():
            r = idx.execute("SELECT id FROM docs WHERE ident = ?", (ident,)).fetchone()
            if r is None:
                continue
            for o in ords:
                c = body.execute("SELECT text FROM chunks WHERE doc_id = ? AND ord = ?", (r["id"], o)).fetchone()
                if c is not None:
                    out[(ident, o)] = c["text"]
    return out


def _doc_policies(shard: str, idents: list[str]) -> dict[str, tuple[str, str]]:
    """文書の方針 {ident: (sensitivity, ai_use)}（mentions へ引き継ぐ）。"""
    out: dict[str, tuple[str, str]] = {}
    with pool.acquire(shard, pool.PUBLIC) as (idx, _b):
        for ident in idents:
            r = idx.execute("SELECT sensitivity, ai_use FROM docs WHERE ident = ?", (ident,)).fetchone()
            if r is not None:
                out[ident] = (r["sensitivity"], r["ai_use"])
    return out


ALIASES_MAX = 20


def _find_concept(db: Session, name: str, *, by_alias: bool = False) -> Entity | None:
    """名前 → 既存の概念。正規化キー → 寄せた記録（entity_merge.resolve_key）の順。by_alias のときだけ、別名の表（EntityAlias）の完全一致も見る（別名で探す側が使う）。"""
    key = normalize_key(name)
    if not key:
        return None
    ent = db.scalar(select(Entity).where(Entity.key == key))
    if ent is None:
        from noesis import entity_merge

        ent = entity_merge.resolve_key(db, key)
    if ent is None and by_alias:
        eid = db.scalar(select(EntityAlias.entity_id).join(Entity, Entity.id == EntityAlias.entity_id).where(EntityAlias.alias == name.strip()[:200], Entity.type == "concept").order_by(EntityAlias.id).limit(1))
        ent = db.get(Entity, eid) if eid else None
    return ent


def _add_aliases(db: Session, ent: Entity, names: list[str]) -> None:
    known = set(db.scalars(select(EntityAlias.alias).where(EntityAlias.entity_id == ent.id)))
    for a in names:
        a = a.strip()[:200]
        if a and a != ent.name and a not in known:
            db.add(EntityAlias(entity_id=ent.id, alias=a))
            known.add(a)


def _concept(db: Session, name: str, sens: str = "public", ai_use: str = "allowed", aliases: list[str] | tuple[str, ...] = ()) -> Entity | None:
    """名前（と別名）から概念を解く。無ければ type=concept で作る。aliases（日英の対訳・言い換え）は、名前で見つからないとき既存の概念を探す手がかりにし、
    見つかった・作った概念に無い別名を EntityAlias として足す。aliases が空なら従来と同じ（名前だけ）。"""
    key = normalize_key(name)
    if not key:
        return None
    alias_list = [a.strip()[:200] for a in dict.fromkeys(aliases or ()) if a and a.strip()][:ALIASES_MAX]
    ent = _find_concept(db, name)
    if ent is None:
        for a in alias_list:
            ent = _find_concept(db, a, by_alias=True)
            if ent is not None:
                break
    if ent is None:
        now = news_db.utcnow()
        ent = Entity(key=key, name=name.strip()[:200], type="concept", first_seen=now, last_seen=now, sensitivity=sens, ai_use=ai_use)
        db.add(ent)
        db.flush()
    _add_aliases(db, ent, [name, *alias_list])
    return ent


def put_mentions(rows: list[dict], *, shard: str) -> dict:
    """ControlDeck が文書と概念の結びを書き戻す（冪等・版つき）。quote が該当のチャンクにそのまま（空白を除いて）無い行は断り、理由を返す。書き手のスレッドで書く。"""
    from noesis import writer

    wanted: dict[str, set[int]] = {}
    for r in rows:
        wanted.setdefault(str(r.get("doc_ident") or ""), set()).add(int(r.get("chunk_ord") or 0))
    texts = _chunk_texts(shard, wanted)
    policies = _doc_policies(shard, list(wanted))
    ok_rows, rejected = [], []
    for i, r in enumerate(rows):
        ident, o = str(r.get("doc_ident") or ""), int(r.get("chunk_ord") or 0)
        quote = str(r.get("quote") or "")
        if (ident, o) not in texts:
            rejected.append({"index": i, "reason": "その文書・チャンクがありません"})
        elif quote and _squash(quote) not in _squash(texts[(ident, o)]):
            rejected.append({"index": i, "reason": "quote がチャンクの原文にありません"})
        elif not r.get("entity_id") and not str(r.get("concept") or "").strip():
            rejected.append({"index": i, "reason": "entity_id か concept（名前）が要ります"})
        else:
            ok_rows.append(r)

    def do() -> dict:
        n_new = n_upd = 0
        with news_db.session() as db:
            for r in ok_rows:
                sens, ai_use = policies.get(str(r["doc_ident"]), ("public", "allowed"))      # 元の文書の方針を引き継ぐ
                ent = db.get(Entity, int(r["entity_id"])) if r.get("entity_id") else _concept(db, str(r["concept"]), sens, ai_use, r.get("aliases") or ())
                if ent is not None and r.get("entity_id") and r.get("aliases"):
                    _add_aliases(db, ent, [str(a) for a in list(dict.fromkeys(r["aliases"]))[:ALIASES_MAX]])      # 辞書の概念へ結んだときも、対訳を別名に足す
                if ent is not None and sens == "public" and ent.sensitivity != "public":
                    ent.sensitivity, ent.ai_use = "public", "allowed"      # 公開の文書に出た物は公開（kg の決まり）
                if ent is None:
                    rejected.append({"index": rows.index(r), "reason": "概念を作れません（名前が空）"})
                    continue
                key = dict(shard=shard, doc_ident=str(r["doc_ident"]), chunk_ord=int(r.get("chunk_ord") or 0), entity_id=ent.id, role=r.get("role") or "mention")
                row = db.scalar(select(KnowledgeMention).where(*[getattr(KnowledgeMention, k) == v for k, v in key.items()]))
                vals = dict(quote=str(r.get("quote") or "")[:600], quote_modern=str(r.get("quote_modern") or "")[:600], sensitivity=sens, ai_use=ai_use, basis=str(r.get("basis") or "extracted")[:16], confidence=float(r.get("confidence") or 0.0),
                            version=str(r.get("version") or "")[:16])
                if row is None:
                    db.add(KnowledgeMention(**key, **vals, review_status=r.get("review_status") or "pending", created=_now()))
                    n_new += 1
                else:
                    for k, v in vals.items():
                        setattr(row, k, v)
                    if row.review_status == "pending" and r.get("review_status") in REVIEW:
                        row.review_status = r["review_status"]
                    n_upd += 1
            db.commit()
        return {"created": n_new, "updated": n_upd}
    res = writer.run("atlas.mentions", do, user=False) if ok_rows else {"created": 0, "updated": 0}
    return {**res, "rejected": rejected}
