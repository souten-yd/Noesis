"""Knowledge Atlas の優先度（計画 §4.1）と、段 P2〜P5 の仕事（jobs の種類 atlas.p2〜p5）の作り手。

`score = 分野の重み × w.field + 需要 × w.demand + つながり × w.links + 質 × w.quality`
- 分野の重み: 本の NDC から決まる分野（atlas.FIELDS）の重み（利用者が指定。`field_weights`。指定が無い分野は 1.0・分野に当たらない本は 0）。
- 需要: 検索・AI アシスタント・調査で引かれた回数の減衰つきの和（atlas.record_demand）。利用者が「この本を深く読む」（pin）を押した本は PIN_SCORE が足され、最高の優先度。
- つながり: その本から取り出されて、概念に結ばれた断片の数（knowledge_mentions。P3 の後）。
- 質: OCR の CONF の平均 ×（1 − 〓 の率）。P1 の後（P0 は 0）。
重み（w.*・field_weights）は connector `ndl_text` の設定（connectors.json）で持つ。Noesis が P1 の取得順と、jobs の発行の順に使う。
同期の関数（asyncio.to_thread・書き手のスレッドから）。
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from noesis import atlas
from noesis import db as news_db
from noesis.db import Job, KnowledgeDemand, KnowledgeMention
from noesis.knowledge import pool

SHARD = atlas.SHARD
ATLAS_KINDS = ("atlas.triage", "atlas.p2", "atlas.p3", "atlas.p4", "atlas.p5")
INPUT_V = {"atlas.triage": "triage1", "atlas.p2": "split1", "atlas.p3": "extract1", "atlas.p4": "figure1", "atlas.p5": "link1"}
# どの段の本に、どの仕事を作るか（meta.stage が条件。段を進めるのは、その段の結果を書き戻した PC＝文書の meta.stage を更新する）
FROM_STAGE = {"atlas.triage": ("P1",), "atlas.p2": ("P1",), "atlas.p3": ("P2",), "atlas.p4": ("P3",), "atlas.p5": ("P3", "P4")}
# 設定 depth（どこまで読み込むか）が許す仕事。P1＝本文まで・P3＝知識まで・P4＝深く
DEPTH_KINDS = {"P1": ("atlas.triage", "atlas.p2"), "P3": ("atlas.triage", "atlas.p2", "atlas.p3"), "P4": ATLAS_KINDS}
DEMAND_BYPASS = 3.0
OPENING_CHARS = 6000
P4_MIN_GETA = 0.01      # 〓 がこの率以上の本から数式・図の読み直し（P4）へ
SCAN_MAX = 20000
DEFAULT_WEIGHTS = {"field": 1.0, "demand": 1.0, "links": 0.1, "quality": 0.5}


def weights() -> tuple[dict, dict]:
    from noesis import connectors

    s = connectors.conf("ndl_text")["settings"]
    return {**DEFAULT_WEIGHTS, **(s.get("weights") or {})}, dict(s.get("field_weights") or {})


def score_book(meta: dict, *, demand: float, pinned: bool, links: int, w: dict, field_weights: dict) -> float:
    fields = atlas.fields_of([meta.get("ndc", ""), meta.get("ndc9", "")])
    fw = max((float(field_weights.get(f, 1.0)) for f in fields), default=0.0)
    ocr = meta.get("ocr") or {}
    conf = ocr.get("conf_mean")
    quality = float(conf) * (1.0 - float(ocr.get("geta_ratio") or 0.0)) if conf is not None else 0.0
    d = float(demand) + (atlas.PIN_SCORE if pinned else 0.0)
    return w["field"] * fw + w["demand"] * d + w["links"] * links + w["quality"] * quality


def _scan(stages: tuple[str, ...], *, fulltext_only: bool = True, text_unset: bool = False) -> list[dict]:
    marks = ",".join("?" * len(stages))
    sql = f"SELECT id, ident, meta FROM docs WHERE kind = 'book' AND json_extract(meta, '$.stage') IN ({marks})" + (" AND store_fulltext = 1" if fulltext_only else "")
    if text_unset:
        sql += " AND (json_extract(meta, '$.text_status') IS NULL OR json_extract(meta, '$.text_status') = 'queued')"
    out = []
    with pool.acquire(SHARD, pool.PUBLIC) as (idx, _b):
        for r in idx.execute(sql + f" LIMIT {SCAN_MAX}", stages):
            try:
                out.append({"id": r["id"], "ident": r["ident"], "meta": json.loads(r["meta"] or "{}")})
            except ValueError:
                continue
    return out


def ranked(stages: tuple[str, ...], *, text_unset: bool = False, ndc_prefixes: list[str] | None = None, min_geta: float = 0.0, need_links: bool = False,
           fields: list[str] | None = None, triage: str | None = None) -> list[dict]:
    """段が stages の本を、優先度の高い順に。{id, ident, pid, score, meta}。"""
    rows = _scan(stages, text_unset=text_unset)
    if ndc_prefixes:
        rows = [r for r in rows if any(c.startswith(p) for c in (r["meta"].get("ndc", ""), r["meta"].get("ndc9", "")) for p in ndc_prefixes)]
    if triage == "undecided":      # 選別の判定が無い本（triage が先）
        rows = [r for r in rows if not r["meta"].get("triage")]
    elif triage == "include":      # 選別が「取り込む」の本（pin は判定を越える）
        rows = [r for r in rows if (r["meta"].get("triage") or {}).get("verdict") == "include"]
    if fields:      # 取り込む分野の選び（小分野も可）
        want = set(fields)
        rows = [r for r in rows if want & set(atlas.fields_of([r["meta"].get("ndc", ""), r["meta"].get("ndc9", "")], subs=True))]
    if min_geta:
        rows = [r for r in rows if float((r["meta"].get("ocr") or {}).get("geta_ratio") or 0.0) >= min_geta]
    if not rows:
        return []
    w, fw = weights()
    now = datetime.now(timezone.utc)
    with news_db.session() as db:
        demand = {i: (atlas.decayed(sc, at, now), pin) for i, sc, at, pin in db.execute(select(KnowledgeDemand.doc_ident, KnowledgeDemand.score, KnowledgeDemand.at, KnowledgeDemand.pinned)
                                                                                      .where(KnowledgeDemand.shard == SHARD)).all()}
        links = dict(db.execute(select(KnowledgeMention.doc_ident, func.count()).where(KnowledgeMention.shard == SHARD, KnowledgeMention.review_status != "rejected")
                                .group_by(KnowledgeMention.doc_ident)).all())
    out = []
    for r in rows:
        if need_links and not links.get(r["ident"]):
            continue
        dm, pin = demand.get(r["ident"], (0.0, False))
        out.append({**r, "pinned": pin, "demand": dm, "pid": r["meta"].get("pid") or r["ident"].split(":", 1)[-1], "score": score_book(r["meta"], demand=dm, pinned=pin, links=int(links.get(r["ident"], 0)), w=w, field_weights=fw)})
    out.sort(key=lambda r: (-r["score"], r["ident"]))
    return out


def pick_for_text(limit: int, settings: dict) -> list[dict]:
    """P1（全文の取得）の対象: 段 P0・全文を持てる（保護期間満了）・「全文なし」の記録の無い本を、優先度の高い順に limit 冊。"""
    if limit <= 0:
        return []
    return ranked(("P0",), text_unset=True, ndc_prefixes=list(settings.get("ndc_prefixes") or []), fields=list(settings.get("fields") or []))[:limit]


# ---- jobs（atlas.p2〜p5）----

def enqueue_target(db: Session, kind: str, target: str, input_v: str) -> bool:
    from sqlalchemy.dialects.sqlite import insert as sqlite_insert

    from noesis import jobs

    now = jobs._now()      # noqa: SLF001
    res = db.execute(sqlite_insert(Job).values(kind=kind, ref_id=0, target=target, input_v=input_v, dedup_key=f"{kind}:{target}:{input_v}", status="queued", tries=0, max_tries=jobs.MAX_TRIES,
                                               created_at=now, updated_at=now).on_conflict_do_nothing(index_elements=["dedup_key"]))
    return bool(res.rowcount)


_created_at: dict[str, float] = {}


def create_jobs(db: Session, kind: str, limit: int = 100, *, throttle: float = 60.0) -> int:
    """段の条件に合う本へ仕事を作る（優先度の高い順。同じ入力の版の仕事は 1 つだけ）。書き手のスレッドで。作った数。
    分野の DB を全部見るので、claim のたびには作らない（throttle 秒に 1 回まで）。"""
    import time

    if kind not in FROM_STAGE:
        raise ValueError(f"atlas の仕事の種類ではありません: {kind}")
    if throttle and time.monotonic() - _created_at.get(kind, -1e9) < throttle:
        return 0
    _created_at[kind] = time.monotonic()
    from noesis import connectors

    s = connectors.conf("ndl_text")["settings"]
    # triage は判定の無い P1 の本だけ。p2 は判定が「取り込む」の P1 の本だけ（p3 以降は P2 以上＝すでに通った本）。pin した本は判定を越える
    rows = ranked(FROM_STAGE[kind], min_geta=P4_MIN_GETA if kind == "atlas.p4" else 0.0, need_links=kind == "atlas.p5", fields=list(s.get("fields") or []),
                  triage="undecided" if kind == "atlas.triage" else None)
    if kind == "atlas.p2":
        rows = [r for r in rows if (r["meta"].get("triage") or {}).get("verdict") == "include" or r["pinned"]]
    depth_ok = DEPTH_KINDS.get(s.get("depth", "P3"), ATLAS_KINDS)
    v = INPUT_V[kind]
    made = 0
    for r in rows:
        if made >= limit:
            break
        if kind not in depth_ok and not (r["pinned"] or r["demand"] >= DEMAND_BYPASS):      # 設定の深さより先へは、pin した本・よく引かれる本だけ進む
            continue
        made += enqueue_target(db, kind, f"doc:{SHARD}:{r['ident']}", v)
    return made


def payload(job: Job) -> dict:
    """ControlDeck へ渡す入力（本の書誌と、本文・チャンクを読む API の道。本文そのものは大きいので渡さない）。"""
    parts = (job.target or "").split(":", 2)
    if len(parts) != 3 or parts[0] != "doc":
        return {"missing": True}
    shard, ident = parts[1], parts[2]
    with pool.acquire(shard, pool.PUBLIC) as (idx, _b):
        r = idx.execute("SELECT id, title, meta, store_fulltext, n_chunks FROM docs WHERE ident = ?", (ident,)).fetchone()
    if r is None:
        return {"missing": True}
    meta = json.loads(r["meta"] or "{}")
    extra = {}
    if job.kind == "atlas.triage":      # 書誌・目次・冒頭（上限 6,000 字）だけ渡す。全文は渡さない
        with pool.acquire(shard, pool.PUBLIC, body=True) as (_idx, body):
            from noesis.knowledge import shardstore

            text = (shardstore.read_body(body, r["id"]).get("text") or "")
        extra = {"opening": text[:OPENING_CHARS], "authors": meta.get("authors", []), "ndc": meta.get("ndc", ""), "ndc9": meta.get("ndc9", ""), "ndlsh": meta.get("ndlsh", []), "year": meta.get("year"),
                 "post": f"/api/v1/atlas/books/{meta.get('pid', '')}/triage"}
    return {**extra, "target": job.target, "shard": shard, "ident": ident, "doc_id": r["id"], "title": r["title"], "pid": meta.get("pid", ""), "stage": meta.get("stage", "P0"),
            "text_format": meta.get("text_format", ""), "ocr": meta.get("ocr", {}), "toc": meta.get("toc", []), "n_chunks": r["n_chunks"], "store_fulltext": bool(r["store_fulltext"]),
            "read": f"/api/v1/knowledge/documents/{shard}/{r['id']}?body=true", "page": f"/api/v1/knowledge/books/{meta.get('pid', '')}/page/{{koma}}", "attribution": meta.get("attribution", "")}
