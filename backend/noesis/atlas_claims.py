"""Atlas の知識の項目（claims）の状態・鮮度・根拠（計画 §12）。**新しい表は作らず、既存の claims・evidences を広げた**（列は db.py。古い DB へは起動時に足し、既存の行は status=unverified・rank=normal）。

- **claims**: status（confirmed・unverified・outdated・disputed・wrong。wrong だけ既定で隠す）・rank（preferred・normal・deprecated。Wikidata と同じ意味）・as_of（本の刊行年）・valid_from・valid_to・superseded_by・
  reason（符号）・confidence（規則で合成。LLM の自己申告は使わない）・evidence_count・independent_book_count（同じ著者・出版社は独立に数えない）・checks（確かめの記録と状態の変更の履歴。JSON の配列で、消さずに足す）。
  区分（sensitivity・ai_use）は元の文書から引き継ぎ、読み出しは鍵の範囲で絞る（mentions と同じ）。
- **evidences**: kind（quote・other_book・wiki・standard）・stance（support・contradict）・ref・quote_modern。tier（exact・paraphrase・none）は A（引用の一字一句の照合）の結果。
- **書き戻し**: `put_claims`（冪等・版つき。quote がチャンクの原文に無ければ断る）・`set_status`（理由と、決めたのが rule・verify・human のどれかが必須。human の判断は規則・検証で上書きしない）。
- **読み出し**: `claims_of`。状態（confirmed > unverified > outdated > disputed）→ as_of の新しい順 → 根拠の数。wrong は既定で返さず、include_hidden のときだけ理由つきで返す。
本の項目は news DB の documents に ident `ndl:<PID>` の文書（種類 book）を 1 つ作って結ぶ（evidences.document_id が要るため）。同期の関数（asyncio.to_thread・書き手のスレッドから）。
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone

from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from noesis import atlas
from noesis import db as news_db
from noesis.db import Claim, Document, Entity, Evidence
from noesis.kg import inherit

STATUSES = ("confirmed", "unverified", "outdated", "disputed", "wrong")
STATUS_ORDER = {s: i for i, s in enumerate(STATUSES)}      # 並べる順（wrong は既定で返さない）
RANKS = ("preferred", "normal", "deprecated")
REASONS = ("legacy_unit", "superseded_standard", "ocr_suspect", "contradicted", "wiki_mismatch", "rule", "human")
DECIDERS = ("rule", "verify", "human")
KINDS = ("definition", "principle", "method", "value", "design", "experiment", "history", "law", "other")
EVIDENCE_KINDS = ("quote", "other_book", "wiki", "standard")
STANCES = ("support", "contradict")
CHECK_KEEP = 200      # checks の長さの上限（古い確かめから落とす。状態の変更の履歴は落とさない）


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _checks(c: Claim) -> list[dict]:
    try:
        out = json.loads(c.checks or "[]")
        return out if isinstance(out, list) else []
    except ValueError:
        return []


def _push(c: Claim, entry: dict) -> None:
    items = _checks(c) + [{**entry, "date": entry.get("date") or _now()}]
    if len(items) > CHECK_KEEP:      # 状態の変更（method=status）は残し、古い確かめだけ落とす
        keep = [e for e in items if e.get("method") == "status"]
        rest = [e for e in items if e.get("method") != "status"][-(CHECK_KEEP - len(keep)):] if len(keep) < CHECK_KEEP else []
        items = sorted(keep + rest, key=lambda e: e.get("date", ""))
    c.checks = json.dumps(items, ensure_ascii=False)


def book_document(db: Session, ident: str, d: dict) -> Document:
    """本（分野 books の文書）に対応する documents の行（無ければ作る。区分は元の文書から）。"""
    doc = db.scalar(select(Document).where(Document.ident == ident))
    sens, use = inherit([(d["sensitivity"], d["ai_use"])])
    if doc is None:
        doc = Document(kind="book", ident=ident, title=d["title"][:400], url=d["url"][:1000], source=d["source"][:120], version=d["version"][:64], sensitivity=sens, ai_use=use)
        db.add(doc)
        db.flush()
    else:
        doc.sensitivity, doc.ai_use = inherit([(doc.sensitivity, doc.ai_use), (sens, use)])
    return doc


def _independent(db: Session, own: dict, ev_rows: list[dict]) -> int:
    """支持する本の独立な数。自分の本＋other_book の ref（本の識別子）。同じ著者・出版社の本は 1 つに数える（引き写し・同じ版を数えない）。解決できない ref は ref ごとに 1。"""
    groups: set = set()
    own_meta = own.get("meta") or {}
    groups.add((tuple(own_meta.get("authors") or ()), own_meta.get("publisher", "")))
    refs = [e["ref"] for e in ev_rows if e["kind"] == "other_book" and e["stance"] == "support" and e["ref"]]
    docs = atlas.docs_by_ident(refs) if refs else {}
    for ref in refs:
        m = (docs.get(ref) or {}).get("meta")
        groups.add((tuple(m.get("authors") or ()), m.get("publisher", "")) if m else ("ref", ref))
    return len(groups)


def confidence_of(*, exact: bool, independent: int, contradict: int, ocr_geta: float = 0.0) -> float:
    """規則で合成する確かさ（LLM の自己申告は使わない）: 引用が原文と一致 0.5、独立の本が増えるごとに +0.15（最大 +0.3）、反対の根拠 1 件ごとに −0.25、〓 の率が高いと下げる。"""
    c = (0.5 if exact else 0.15) + 0.15 * min(max(independent - 1, 0), 2) - 0.25 * contradict - min(ocr_geta * 2, 0.3)
    return round(max(0.0, min(1.0, c)), 3)


def _recount(db: Session, c: Claim, own: dict) -> None:
    rows = db.scalars(select(Evidence).where(Evidence.claim_id == c.id)).all()
    ev = [{"kind": e.kind, "stance": e.stance, "ref": e.ref} for e in rows]
    sup = [e for e in rows if e.stance == "support"]
    con = [e for e in rows if e.stance == "contradict"]
    c.evidence_count = len(sup)
    c.independent_book_count = _independent(db, own, ev) if sup else 0
    geta = float(((own.get("meta") or {}).get("ocr") or {}).get("geta_ratio") or 0.0)
    c.confidence = confidence_of(exact=any(e.kind == "quote" and e.tier == "exact" for e in sup), independent=max(c.independent_book_count, 1), contradict=len(con), ocr_geta=geta)


def put_claims(rows: list[dict], version: str) -> dict:
    """項目と根拠を書き戻す（PC。冪等・版つき）。各行は {doc_ident, chunk_ord, concept|entity_id, kind, text, value, quote, quote_modern, valid_from, valid_to, rank, evidences:[{kind, stance, ref, quote, quote_modern}]}。
    quote は該当チャンクの原文に（空白を除いて）あるものだけ受け、無ければ理由つきで断る。新しい項目の status は unverified（状態は set_status だけが変える）。"""
    from noesis import writer

    wanted: dict[str, set[int]] = {}
    for r in rows:
        wanted.setdefault(str(r.get("doc_ident") or ""), set()).add(int(r.get("chunk_ord") or 0))
    texts = atlas._chunk_texts(atlas.SHARD, wanted)  # noqa: SLF001
    docs = atlas.docs_by_ident(list(wanted))
    ok_rows, rejected = [], []
    for i, r in enumerate(rows):
        ident, o = str(r.get("doc_ident") or ""), int(r.get("chunk_ord") or 0)
        quote = str(r.get("quote") or "")
        if ident not in docs or (ident, o) not in texts:
            rejected.append({"index": i, "reason": "その文書・チャンクがありません"})
        elif not quote or atlas._squash(quote) not in atlas._squash(texts[(ident, o)]):  # noqa: SLF001
            rejected.append({"index": i, "reason": "quote がチャンクの原文にありません（項目には原文の引用が要ります）"})
        elif not str(r.get("text") or "").strip():
            rejected.append({"index": i, "reason": "text が空です"})
        elif not r.get("entity_id") and not str(r.get("concept") or "").strip():
            rejected.append({"index": i, "reason": "entity_id か concept（名前）が要ります"})
        else:
            ok_rows.append((i, r))

    def do() -> dict:
        created = updated = 0
        ids: list[dict] = []
        with news_db.session() as db:
            for i, r in ok_rows:
                ident = r["doc_ident"]
                d = docs[ident]
                doc = book_document(db, ident, d)
                sens, use = inherit([(d["sensitivity"], d["ai_use"])])
                ent = db.get(Entity, int(r["entity_id"])) if r.get("entity_id") else atlas._concept(db, str(r["concept"]), sens, use)  # noqa: SLF001
                if ent is None:
                    rejected.append({"index": i, "reason": "概念を作れません（名前が空）"})
                    continue
                text_ = str(r["text"]).strip()[:2000]
                c = db.scalar(select(Claim).where(Claim.document_id == doc.id, Claim.entity_id == ent.id, Claim.text == text_))
                year = (d.get("meta") or {}).get("year")
                vals = dict(kind=r.get("kind") if r.get("kind") in KINDS else "other", value=str(r.get("value") or "")[:120], prompt_version=version[:16], model=str(r.get("model") or "")[:200],
                            valid_from=str(r.get("valid_from") or "")[:10], valid_to=str(r.get("valid_to") or "")[:10], as_of=int(r["as_of"]) if r.get("as_of") else year)
                if c is None:
                    c = Claim(article_id=None, document_id=doc.id, entity_id=ent.id, text=text_, ai_extracted=True, sensitivity=sens, ai_use=use, created_at=datetime.now(timezone.utc),
                              status="unverified", rank=r.get("rank") if r.get("rank") in RANKS else "normal", checks="[]", **vals)
                    db.add(c)
                    db.flush()
                    created += 1
                else:
                    for k, v in vals.items():
                        setattr(c, k, v)
                    updated += 1
                evs = [{"kind": "quote", "stance": "support", "ref": ident, "quote": str(r["quote"]), "quote_modern": str(r.get("quote_modern") or ""), "exact": True}]
                for e in r.get("evidences") or []:
                    if e.get("kind") in EVIDENCE_KINDS and e.get("stance") in STANCES and e.get("kind") != "quote":
                        evs.append({"kind": e["kind"], "stance": e["stance"], "ref": str(e.get("ref") or "")[:200], "quote": str(e.get("quote") or ""), "quote_modern": str(e.get("quote_modern") or ""), "exact": False})
                for e in evs:
                    q = e["quote"].strip()[:300]
                    qh = hashlib.sha256(q.encode()).hexdigest() if q else ""
                    have = db.scalar(select(Evidence).where(Evidence.claim_id == c.id, Evidence.kind == e["kind"], Evidence.stance == e["stance"], Evidence.ref == e["ref"], Evidence.quote_hash == qh))
                    if have is None:
                        db.add(Evidence(document_id=doc.id, claim_id=c.id, quote=q, quote_hash=qh, quote_modern=e["quote_modern"][:300], kind=e["kind"], stance=e["stance"], ref=e["ref"],
                                        grounded=e["exact"], confidence=0.7 if e["exact"] else 0.3, tier="exact" if e["exact"] else "", page=None))
                    elif e["quote_modern"] and have.quote_modern != e["quote_modern"][:300]:
                        have.quote_modern = e["quote_modern"][:300]
                db.flush()
                _recount(db, c, d)
                ids.append({"index": i, "id": c.id})
            db.commit()
        return {"created": created, "updated": updated, "ids": ids}
    res = writer.run("atlas.claims", do, user=False) if ok_rows else {"created": 0, "updated": 0, "ids": []}
    return {**res, "rejected": rejected}


def _check_status_args(status: str, reason: str, decided_by: str, rank: str = "") -> None:
    if status not in STATUSES:
        raise atlas.AtlasError("status は " + "・".join(STATUSES) + " のどれかです")
    if reason not in REASONS:
        raise atlas.AtlasError("reason は " + "・".join(REASONS) + " のどれかです")
    if decided_by not in DECIDERS:
        raise atlas.AtlasError("decided_by は rule・verify・human のどれかです")
    if rank and rank not in RANKS:
        raise atlas.AtlasError("rank は preferred・normal・deprecated のどれかです")


def _change(c: Claim, *, status: str, reason: str, decided_by: str, note: str = "", rank: str = "", valid_to: str = "", superseded_by: str = "", model: str = "", version: str = "") -> bool:
    """1 件の状態を変える（set_status と一括 set_status_bulk の共通の規則）。変えたら True・同じ変更の繰り返しは False（履歴を増やさない）。人の判断は規則・検証で変えない（409）。"""
    hist = [e for e in _checks(c) if e.get("method") == "status"]
    if hist and hist[-1].get("by") == "human" and decided_by != "human" and hist[-1].get("to") != status:
        raise atlas.AtlasError("人が決めた状態は、規則・検証では変えられません", 409)
    if hist and hist[-1].get("to") == status and hist[-1].get("by") == decided_by and hist[-1].get("reason") == reason and (not rank or rank == c.rank) and (not valid_to or valid_to[:10] == c.valid_to) and (not superseded_by or superseded_by[:120] == c.superseded_by):
        return False
    before = (c.status, c.rank)
    c.status, c.reason = status, reason
    c.rank = rank or ("deprecated" if status == "wrong" else c.rank)
    if valid_to:
        c.valid_to = valid_to[:10]
    if superseded_by:
        c.superseded_by = superseded_by[:120]
    _push(c, {"method": "status", "from": before[0], "to": status, "rank": c.rank, "by": decided_by, "reason": reason, "note": note[:300], "model": model[:80], "version": version[:16]})
    return True


def set_status(claim_id: int, *, status: str, reason: str, decided_by: str, note: str = "", rank: str = "", valid_to: str = "", superseded_by: str = "", model: str = "", version: str = "") -> dict:
    """状態を変える。reason（符号）と decided_by（rule・verify・human）は必須。変更の履歴は checks に消さずに足す。人の判断は規則・検証で上書きしない（409）。"""
    from noesis import writer

    _check_status_args(status, reason, decided_by, rank)

    def do() -> dict:
        with news_db.session() as db:
            c = db.get(Claim, int(claim_id))
            if c is None or c.document_id is None or not (db.get(Document, c.document_id) or Document()).ident.startswith("ndl:"):
                raise atlas.AtlasError("その項目はありません", 404)
            changed = _change(c, status=status, reason=reason, decided_by=decided_by, note=note, rank=rank, valid_to=valid_to, superseded_by=superseded_by, model=model, version=version)
            db.commit()
            out = {"id": c.id, "status": c.status, "rank": c.rank, "changed": changed}
            if changed:
                out["history"] = len([e for e in _checks(c) if e.get("method") == "status"])
            return out
    return writer.run("atlas.claim_status", do, user=False)


BULK_MAX = 5000      # 一括の 1 回の上限（超えた分は remaining に数え、もう一度呼んで続ける）


def book_ident(book: str) -> str:
    """pid（"1234567"）でも ident（"ndl:1234567"）でも受ける。"""
    b = (book or "").strip()
    return b if b.startswith("ndl:") else f"ndl:{b}"


def set_status_bulk(book: str, *, from_status: str, from_reason: str = "", status: str, reason: str, decided_by: str, note: str = "", version: str = "", dry_run: bool = False, limit: int = BULK_MAX) -> dict:
    """1 冊の項目を、今の状態（と今の理由）で選んで、まとめて状態を変える。規則は set_status と同じ（_change）: 履歴を 1 件ずつ checks に足す・人の判断は規則・検証で上書きしない（skipped_human）。
    表で本と結ぶ（claims.document_id → documents.ident = ndl:<pid>）ので、概念ごとの件数の上限（200・50）に左右されない。1 回 limit（上限 BULK_MAX）件まで。dry_run は書かずに件数だけ返す。"""
    from noesis import writer

    _check_status_args(status, reason, decided_by)
    if from_status not in STATUSES:
        raise atlas.AtlasError("from_status は " + "・".join(STATUSES) + " のどれかです")
    if from_reason and from_reason not in REASONS:
        raise atlas.AtlasError("from_reason は " + "・".join(REASONS) + " のどれかです")
    ident = book_ident(book)
    cap = max(1, min(int(limit), BULK_MAX))

    def do() -> dict:
        with news_db.session() as db:
            doc = db.scalar(select(Document).where(Document.ident == ident))
            q = select(Claim).where(Claim.document_id == (doc.id if doc else -1), Claim.status == from_status)
            if from_reason:
                q = q.where(Claim.reason == from_reason)
            rows = db.scalars(q.order_by(Claim.id).limit(cap + 1)).all()
            remaining = max(0, len(rows) - cap)      # 上限を超えた分（1 件多く読んで知る。正確な総数は数えない）
            changed = unchanged = skipped_human = 0
            for c in rows[:cap]:
                try:
                    if _change(c, status=status, reason=reason, decided_by=decided_by, note=note, version=version):
                        changed += 1
                    else:
                        unchanged += 1
                except atlas.AtlasError as exc:
                    if exc.status != 409:
                        raise
                    skipped_human += 1
            if dry_run:
                db.rollback()
            else:
                db.commit()
            return {"book": ident, "matched": min(len(rows), cap), "changed": changed, "unchanged": unchanged, "skipped_human": skipped_human, "has_more": remaining > 0, "dry_run": bool(dry_run)}
    return writer.run("atlas.claim_status_bulk", do, user=False)


def _view(c: Claim, ev: list[Evidence], doc_title: str, *, hidden: bool = False) -> dict:
    hist = [e for e in _checks(c) if e.get("method") == "status"]
    out = {"id": c.id, "kind": c.kind, "text": c.text, "value": c.value, "status": c.status, "rank": c.rank, "as_of": c.as_of, "valid_from": c.valid_from, "valid_to": c.valid_to, "superseded_by": c.superseded_by,
           "reason": c.reason, "confidence": c.confidence, "evidence_count": c.evidence_count, "independent_book_count": c.independent_book_count, "book": doc_title,
           "evidences": [{"kind": e.kind, "stance": e.stance, "ref": e.ref, "quote": e.quote, "quote_modern": e.quote_modern, "tier": e.tier} for e in ev]}
    if hidden or c.status == "wrong":
        out["hidden"] = True
        out["decided_by"] = hist[-1]["by"] if hist else ""
        out["note"] = hist[-1].get("note", "") if hist else ""
    return out


def claims_of(db: Session, entity_id: int, sens: tuple[str, ...], *, include_hidden: bool = False, limit: int = 50) -> dict:
    """概念の項目。既定は wrong を返さない（隠した件数だけ）。include_hidden のときだけ、wrong も理由つきで返す。並びは 状態 → as_of の新しい順 → 根拠の数。"""
    base = and_(Claim.entity_id == entity_id, Claim.sensitivity.in_(sens), Claim.document_id.in_(select(Document.id).where(Document.ident.like("ndl:%"))))
    rows = db.scalars(select(Claim).where(base)).all()
    hidden_n = sum(1 for c in rows if c.status == "wrong")
    shown = [c for c in rows if include_hidden or c.status != "wrong"]
    shown.sort(key=lambda c: (STATUS_ORDER.get(c.status, 9), -(c.as_of or 0), -c.evidence_count, c.id))
    shown = shown[:max(1, min(int(limit), 200))]
    ids = [c.id for c in shown]
    evs: dict[int, list[Evidence]] = {}
    if ids:
        for e in db.scalars(select(Evidence).where(Evidence.claim_id.in_(ids)).order_by(Evidence.id)):
            evs.setdefault(e.claim_id, []).append(e)
    titles = {d.id: d.title for d in db.scalars(select(Document).where(Document.id.in_({c.document_id for c in shown} or {0})))}
    return {"claims": [_view(c, evs.get(c.id, []), titles.get(c.document_id, "")) for c in shown], "hidden_count": hidden_n}
