"""概念の辞書（Wikipedia のダンプから作る。計画 docs/PLAN-knowledge-atlas.md §14 の 1 番）の書き込みと引き。

- 入口は連携の鍵（link_user）だけの `POST /atlas/concepts/bulk`（atlas_router）。ControlDeck の `./deck.sh wiki-concepts push` が 500 件ずつ送る。新しい仕組みは作らず、概念は entities（type=concept）・別名は entity_aliases（既存の名寄せと同じ流儀）に入れる。
  QID・英語版の題・冒頭の定義・出典の URL・as_of・ライセンス・分野の候補だけが concept_dict（entities と 1 対 1）の持ち物。
- **冪等**: 同じ行を何度送っても、概念も別名も増えない（QID → 正規化した題 → 名寄せの記録の順で既存の物を探し、あれば結ぶ）。
- **区分**: 新しい概念は公開・AI 可（ダンプは公開の文書）。既にある物へ結ぶときは区分を変えない（辞書の側が機密を緩めない）。
- 書き込みは writer（書き手のスレッド）を通す。
"""
from __future__ import annotations

import json

from sqlalchemy import select

from noesis import db as news_db
from noesis import ja_normalize
from noesis.db import ConceptDict, Entity, EntityAlias
from noesis.extract import normalize_key

MAX_ALIASES = 60
LICENSE_OK = ("CC BY-SA 4.0",)


def _clip(s, n: int) -> str:
    return str(s or "").strip()[:n]


def _find(db, qid: str, key: str):
    """既存の概念を探す。QID が最優先、次に正規化した題、最後に名寄せの記録。"""
    if qid:
        ent = db.scalar(select(Entity).join(ConceptDict, ConceptDict.entity_id == Entity.id).where(ConceptDict.qid == qid))
        if ent is not None:
            return ent
    ent = db.scalar(select(Entity).where(Entity.key == key))
    if ent is not None:
        return ent
    from noesis import entity_merge

    return entity_merge.resolve_key(db, key)


def put_bulk(rows: list[dict]) -> dict:
    """辞書の行をまとめて書く（書き手のスレッドで 1 回の書き込み）。"""
    from noesis import writer

    def do() -> dict:
        out = {"created": 0, "linked": 0, "updated": 0, "aliases_added": 0, "skipped": []}
        with news_db.session() as db:
            now = news_db.utcnow()
            for i, r in enumerate(rows):
                title = _clip(r.get("title"), 200)
                key = normalize_key(title)
                qid = _clip(r.get("qid"), 20)
                if not key or r.get("license") not in LICENSE_OK:
                    out["skipped"].append({"index": i, "reason": "題が空か、ライセンスが CC BY-SA 4.0 ではありません"})
                    continue
                ent = _find(db, qid, key)
                if ent is None:
                    ent = Entity(key=key, name=title, type="concept", first_seen=now, last_seen=now, sensitivity="public", ai_use="allowed")
                    db.add(ent)
                    db.flush()
                    out["created"] += 1
                else:
                    cd_have = db.get(ConceptDict, ent.id)
                    if cd_have is not None and qid and cd_have.qid and cd_have.qid != qid:
                        out["skipped"].append({"index": i, "reason": f"同じ名前の別の概念（{cd_have.qid}）があります"})
                        continue
                    if ent.type == "other":
                        ent.type = "concept"
                    if cd_have is None:
                        out["linked"] += 1
                have = {a for (a,) in db.execute(select(EntityAlias.alias).where(EntityAlias.entity_id == ent.id))}
                for a in [title] + [str(a) for a in (r.get("aliases") or [])[:MAX_ALIASES]]:
                    a = _clip(a, 200)
                    if a and a != ent.name and a not in have:
                        db.add(EntityAlias(entity_id=ent.id, alias=a))
                        have.add(a)
                        out["aliases_added"] += 1
                vals = dict(qid=qid, en_title=_clip(r.get("en_title"), 255), definition=_clip(r.get("definition"), 1200), source_url=_clip(r.get("source_url"), 500),
                            page_id=int(r.get("page_id") or 0), as_of=_clip(r.get("as_of"), 8), license=_clip(r.get("license"), 24),
                            fields=json.dumps([str(f)[:80] for f in (r.get("fields") or [])[:12]], ensure_ascii=False))
                cd = db.get(ConceptDict, ent.id)
                if cd is None:
                    db.add(ConceptDict(entity_id=ent.id, **vals))
                elif any(getattr(cd, k) != v for k, v in vals.items()):
                    for k, v in vals.items():
                        setattr(cd, k, v)
                    out["updated"] += 1
                db.flush()
            db.commit()
        return out

    return writer.run("atlas.concepts_bulk", do, user=False)


def lookup(name: str, limit: int = 5) -> list[dict]:
    """名前（旧字体・別名・表記ゆれ）から概念を引く。題の正規化キー → 別名（そのまま・新字体へ寄せた形）の順。公開の物だけ。"""
    raw = _clip(name, 200)
    folded = ja_normalize.normalize(raw)
    keys = {k for k in (normalize_key(raw), normalize_key(folded)) if k}
    forms = {f for f in (raw, folded) if f}
    out: list[dict] = []
    with news_db.session() as db:
        ids: list[tuple[int, str]] = [(e.id, "title") for e in db.scalars(select(Entity).where(Entity.key.in_(keys), Entity.type == "concept"))]
        for eid in db.scalars(select(EntityAlias.entity_id).where(EntityAlias.alias.in_(forms))):
            if eid not in [i for i, _ in ids]:
                ids.append((eid, "alias"))
        for eid, via in ids:
            e = db.get(Entity, eid)
            if e is None or e.type != "concept" or e.sensitivity != "public":
                continue
            d = of_entity(db, eid) or {}
            out.append({"id": e.id, "name": e.name, "via": via, **{k: d.get(k, "" if k != "fields" else []) for k in ("qid", "en_title", "definition", "source_url", "as_of", "fields")}})
            if len(out) >= limit:
                break
    return out


def of_entity(db, entity_id: int) -> dict | None:
    cd = db.get(ConceptDict, int(entity_id))
    if cd is None:
        return None
    return {"qid": cd.qid, "en_title": cd.en_title, "definition": cd.definition, "source_url": cd.source_url, "as_of": cd.as_of, "license": cd.license, "fields": json.loads(cd.fields or "[]")}
