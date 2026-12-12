"""取得先のデータをまとめて安全に消す（いまは国立国会図書館 NDL だけ。2026-12-12 利用者「国会図書館の本は古すぎる。知識の構築と取得をやめ、データは削除してよい」）。

文書 1 件ずつの削除（DELETE /knowledge/documents/{shard}/{id}）を約 2.9 万冊に繰り返すと、QNAP に書き込みが集中する（読み書き最小の決まり・前夜は DB の API が止まった）。
そこで、**小分け（BATCH 件ずつ）にして書き手（writer）を通し、小分けの間に他の書き込みへ順番を譲る**。止まっても同じ呼び方でもう一度呼べば続きから消せる（冪等）。

消すもの（NDL のデータ。判定は識別子 `ndl:`・connector `ndl_catalog`・`ndl_text`・jobs.target `doc:books:ndl:`。分野 books の NDL 以外の文書は消さない）
- 分野 books の文書（書誌だけの P0 も全文の P1 以上も。索引・本文・チャンク・埋め込み・墓標）  - 原本の置き場（artifacts/ndl の ZIP・ページの画像）
- 体系の表: news DB の documents（ident ndl:）とその evidences・claims・（NDL だけを根拠にする）relationships、knowledge_mentions・doc_classes・knowledge_demand（pin を含む）
- jobs（atlas の仕事。選別の結果・優先度は文書の meta にあるので文書と一緒に消える）
- 概念（entities）: 「NDL の資料にだけ結ばれた概念（type=concept）」。**NDL の物を無いものとして数えて、なお次のどれにも結ばれていない物**だけ消す:
  concept_dict（Wikipedia 由来の辞書）・article_entities（ニュース）・NDL 以外の claims・NDL 以外の knowledge_mentions・NDL 以外を根拠にする relationships・watch_items・entity_notes（利用者のメモ）・mention_candidates。
  この判定は「いまの DB の中身」だけで決まる（途中の状態に依らない）ので、止まって再開しても、dry_run の見積りと実際の消えるものが一致する。
- connector の状態: 2 つを「切」にし、設定・予算・cursor・使用量・履歴（state）を既定へ戻す。connector のコード自体は残す。

重い後処理（VACUUM・FTS の最適化）は自動でしない。消した分の空きは SQLite のファイルの中に残る（次の書き込みが使う）。ファイルを縮めたいときは、止めた状態で別に行う（docs/HANDOFF.md）。

写し（PC）への反映: 正本の news DB の削除は repl_log の墓標で届く（1 行ずつ）。分野 books の文書は変更記録（change_log）の墓標で届く。それに加えて、**完了の印**を news_meta
（キー purge:ndl・中身 {id, at, counts}）に置く。印は news DB の同期で写しへ届き、写しは peer の同期の最後に `apply_marker()` で**手元だけの取り除き**（分野 books の文書・原本の置き場・jobs・対応表）を
1 度だけ行う。写しは news DB の表を自分では消さない（正本の墓標が正。写しが遅れていると、自分で消した物を正本の更新が戻して食い違うため）。写しから正本へは何も戻らない
（写しの手元の削除は正本の変更記録に載らず、正本は完了済み。完了の前に写しが追いつかせた文書は、正本の墓標が消す）。
"""
from __future__ import annotations

import json
import logging
import threading
import time
import uuid

from sqlalchemy import and_, delete, exists, func, not_, or_, select
from sqlalchemy.orm import Session

from noesis import db as news_db
from noesis import ndl_store, timeutil, writer
from noesis.config import data_dir
from noesis.db import (ArticleEntity, Claim, ConceptDict, DocClass, Document, Entity, EntityNote, Evidence, Job, KnowledgeDemand, KnowledgeMention, MentionCandidate, NewsMeta,
                       Relationship, WatchItem)
from noesis.knowledge import intake, pool, registry
from noesis.knowledge.registry import ShardError

logger = logging.getLogger("noesis.source_purge")

SOURCE = "ndl"
PREFIX = "ndl:"      # 文書の識別子（分野 books・news DB の documents・doc_ident）
SHARD = "books"
JOB_PREFIX = f"doc:{SHARD}:{PREFIX}"      # jobs.target
CONNECTORS = ("ndl_catalog", "ndl_text")
MARKER_KEY = "purge:ndl"      # news_meta（同期で写しへ届く）。完了のたびに新しい id
BATCH = 500      # 1 回の小分けの大きさ（news DB の行・jobs・原本のフォルダ）
SHARD_BATCH = 200      # 分野の文書は本文・チャンク・埋め込みを持つので小さめ
PAUSE = 0.2      # 小分けの間に書き手を空ける秒（他の書き込みがこの間に入る）
PHASES = ("jobs", "books", "documents", "mentions", "classes", "demand", "store", "connectors")
LABELS = {"jobs": "仕事", "books": "分野 books の文書", "documents": "体系の文書・項目・根拠", "mentions": "概念との結び", "classes": "分類", "demand": "需要・pin", "store": "原本の置き場", "connectors": "connector の状態"}


class PurgeError(Exception):
    def __init__(self, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.message = message
        self.status = status


def _hi(prefix: str) -> str:
    return prefix[:-1] + chr(ord(prefix[-1]) + 1)


def _between(col, prefix: str = PREFIX):
    return and_(col >= prefix, col < _hi(prefix))      # LIKE は索引が効かない。範囲なら効く


def _ndl_docs():
    return select(Document.id).where(_between(Document.ident))


def _chunks(items, n: int = BATCH):
    items = list(items)
    for i in range(0, len(items), n):
        yield items[i:i + n]


# ---- 概念の判定（NDL を無いものとして数えて、なお結びがあるか） ----

def _ties(ent_id=Entity.id):
    """概念が NDL の外に結ばれている条件の一覧（どれか 1 つでも真なら残す）。"""
    nd = _ndl_docs()
    ndl_ev = exists(select(1).where(Evidence.relationship_id == Relationship.id, Evidence.document_id.in_(nd)))
    # 守り: document_id は今は NOT NULL だが、空の根拠が入っても「NDL 以外」に数える（NOT IN は空の値で偽になり、NDL だけと見誤るため）
    other_ev = exists(select(1).where(Evidence.relationship_id == Relationship.id, or_(Evidence.document_id.is_(None), Evidence.document_id.not_in(nd))))
    return [
        exists(select(1).where(ConceptDict.entity_id == ent_id)),
        exists(select(1).where(ArticleEntity.entity_id == ent_id)),
        exists(select(1).where(Claim.entity_id == ent_id, or_(Claim.document_id.is_(None), Claim.document_id.not_in(nd)))),
        exists(select(1).where(KnowledgeMention.entity_id == ent_id, not_(and_(KnowledgeMention.shard == SHARD, _between(KnowledgeMention.doc_ident))))),
        exists(select(1).where(or_(Relationship.subject_id == ent_id, Relationship.object_id == ent_id), not_(and_(ndl_ev, not_(other_ev))))),
        exists(select(1).where(WatchItem.entity_id == ent_id)),
        exists(select(1).where(EntityNote.entity_id == ent_id)),
        exists(select(1).where(MentionCandidate.entity_id == ent_id)),
    ]


def _orphans(db: Session, ids) -> list[int]:
    """ids のうち、NDL 以外の結びが無い概念（消してよい物）。"""
    out: list[int] = []
    for part in _chunks(ids):
        q = select(Entity.id).where(Entity.id.in_(part), Entity.type == "concept", *[not_(t) for t in _ties()])
        out += [int(i) for i in db.scalars(q)]
    return out


def _sweep(db: Session, ids) -> int:
    """NDL の行を消した小分けの中で、触れた概念の孤児を消す（外部キーの連鎖で別名・札・地図の配置などが一緒に消える）。"""
    gone = _orphans(db, {i for i in ids if i})
    for part in _chunks(gone):
        db.execute(delete(Entity).where(Entity.id.in_(part)))
    return len(gone)


# ---- 数える（dry_run。読むだけ） ----

def _touched(db: Session) -> set[int]:
    """NDL のデータに触れている概念（結びの言及・項目・NDL だけを根拠にする関係の両端）。"""
    ids = {int(i) for i in db.scalars(select(KnowledgeMention.entity_id).where(KnowledgeMention.shard == SHARD, _between(KnowledgeMention.doc_ident)).distinct())}
    ids |= {int(i) for i in db.scalars(select(Claim.entity_id).where(Claim.document_id.in_(_ndl_docs()), Claim.entity_id.is_not(None)).distinct())}
    for r in db.execute(select(Relationship.subject_id, Relationship.object_id).where(Relationship.id.in_(_ndl_rel_ids(db)))):
        ids |= {int(r[0]), int(r[1])}
    return ids


def _ndl_rel_ids(db: Session):
    """NDL の文書を根拠に持つ関係（の id の選択）。"""
    return select(Evidence.relationship_id).where(Evidence.document_id.in_(_ndl_docs()), Evidence.relationship_id.is_not(None))


def _ndl_only_rels(db: Session) -> int:
    other = select(1).where(Evidence.relationship_id == Relationship.id, or_(Evidence.document_id.is_(None), Evidence.document_id.not_in(_ndl_docs()))).exists()
    return int(db.scalar(select(func.count()).select_from(Relationship).where(Relationship.id.in_(_ndl_rel_ids(db)), not_(other))) or 0)


def count(*, local_only: bool = False) -> dict:
    """消すものの数（何も書かない）。local_only は写しで手元だけ消す分（分野の文書・原本・jobs）。"""
    out: dict = {"source": SOURCE, "local_only": local_only}
    try:
        out["books"] = intake.count_prefix(SHARD, pool.PUBLIC, PREFIX)
        out["books_other"] = _books_other()
    except ShardError as exc:
        if exc.status != 404:
            raise PurgeError(f"分野 {SHARD} を開けません（{exc.message}）。休止中なら状態を戻してから実行してください", exc.status) from None
        out["books"] = {"docs": 0, "body_chars": 0, "stages": {}, "vectors": 0}
        out["books_other"] = 0
    out["store"] = ndl_store.count_all()
    with news_db.session() as db:
        out["jobs"] = int(db.scalar(select(func.count()).select_from(Job).where(_between(Job.target, JOB_PREFIX))) or 0)
        if not local_only:
            out["documents"] = int(db.scalar(select(func.count()).select_from(Document).where(_between(Document.ident))) or 0)
            out["claims"] = int(db.scalar(select(func.count()).select_from(Claim).where(Claim.document_id.in_(_ndl_docs()))) or 0)
            out["evidences"] = int(db.scalar(select(func.count()).select_from(Evidence).where(Evidence.document_id.in_(_ndl_docs()))) or 0)
            out["relationships"] = _ndl_only_rels(db)
            out["mentions"] = int(db.scalar(select(func.count()).select_from(KnowledgeMention).where(KnowledgeMention.shard == SHARD, _between(KnowledgeMention.doc_ident))) or 0)
            out["classes"] = int(db.scalar(select(func.count()).select_from(DocClass).where(DocClass.shard == SHARD, _between(DocClass.doc_ident))) or 0)
            out["demand"] = int(db.scalar(select(func.count()).select_from(KnowledgeDemand).where(KnowledgeDemand.shard == SHARD, _between(KnowledgeDemand.doc_ident))) or 0)
            touched = _touched(db)
            doomed = _orphans(db, touched)
            out["entities"] = {"touched": len(touched), "delete": len(doomed), "keep": len(touched) - len(doomed)}
    out["connectors"] = list(CONNECTORS)
    return out


def _books_other() -> int:
    """分野 books の NDL 以外の文書の数（消さない物。見積りに出して取り違えを防ぐ）。"""
    with pool.acquire(SHARD, pool.PUBLIC) as (idx, _b):
        total = int(idx.execute("SELECT COUNT(*) FROM docs").fetchone()[0])
        mine = int(idx.execute("SELECT COUNT(*) FROM docs WHERE ident >= ? AND ident < ?", (PREFIX, _hi(PREFIX))).fetchone()[0])
    return total - mine


# ---- 1 回分の小分け（書き手のスレッドで 1 回ずつ） ----

def _step_jobs() -> int:
    with news_db.session() as db:
        ids = list(db.scalars(select(Job.id).where(_between(Job.target, JOB_PREFIX)).order_by(Job.id).limit(BATCH)))
        if ids:
            db.execute(delete(Job).where(Job.id.in_(ids)))
            db.commit()
    return len(ids)


def _step_books() -> int:
    return intake.remove_prefix(SHARD, pool.PUBLIC, PREFIX, SHARD_BATCH)


def _step_documents() -> dict:
    """NDL の文書を BATCH 件。根拠・項目・（根拠が無くなった）関係・文書を 1 つの取引で消し、触れた概念の孤児も同じ取引で消す。"""
    with news_db.session() as db:
        docs = [int(i) for i in db.scalars(select(Document.id).where(_between(Document.ident)).order_by(Document.id).limit(BATCH))]
        if not docs:
            return {"n": 0, "entities": 0}
        touch = {int(i) for i in db.scalars(select(Claim.entity_id).where(Claim.document_id.in_(docs), Claim.entity_id.is_not(None)).distinct())}
        rels = {int(i) for i in db.scalars(select(Evidence.relationship_id).where(Evidence.document_id.in_(docs), Evidence.relationship_id.is_not(None)).distinct())}
        claim_ids = select(Claim.id).where(Claim.document_id.in_(docs))
        db.execute(delete(Evidence).where(or_(Evidence.document_id.in_(docs), Evidence.claim_id.in_(claim_ids))))
        db.execute(delete(Claim).where(Claim.document_id.in_(docs)))
        for part in _chunks(rels):
            gone = [int(r[0]) for r in db.execute(select(Relationship.id).where(Relationship.id.in_(part), not_(exists(select(1).where(Evidence.relationship_id == Relationship.id)))))]
            for r in db.execute(select(Relationship.subject_id, Relationship.object_id).where(Relationship.id.in_(gone))):
                touch |= {int(r[0]), int(r[1])}
            db.execute(delete(Relationship).where(Relationship.id.in_(gone)))
        db.execute(delete(Document).where(Document.id.in_(docs)))
        ents = _sweep(db, touch)
        db.commit()
    writer.get().checkpoint_if_large()
    return {"n": len(docs), "entities": ents}


def _step_mentions() -> dict:
    with news_db.session() as db:
        rows = list(db.execute(select(KnowledgeMention.id, KnowledgeMention.entity_id).where(KnowledgeMention.shard == SHARD, _between(KnowledgeMention.doc_ident)).order_by(KnowledgeMention.id).limit(BATCH)))
        if not rows:
            return {"n": 0, "entities": 0}
        db.execute(delete(KnowledgeMention).where(KnowledgeMention.id.in_([r[0] for r in rows])))
        ents = _sweep(db, {int(r[1]) for r in rows})
        db.commit()
    writer.get().checkpoint_if_large()
    return {"n": len(rows), "entities": ents}


def _step_rowid(table: str, key_col: str) -> int:
    """主キーが複合の表（rowid を持つ）を BATCH 行ずつ消す。"""
    lo, hi = PREFIX, _hi(PREFIX)
    with news_db.engine().begin() as conn:
        n = conn.exec_driver_sql(f"DELETE FROM {table} WHERE rowid IN (SELECT rowid FROM {table} WHERE shard = ? AND {key_col} >= ? AND {key_col} < ? LIMIT ?)", (SHARD, lo, hi, BATCH)).rowcount
    writer.get().checkpoint_if_large()
    return int(n or 0)


def _step_store() -> dict:
    return ndl_store.remove_batch(BATCH)


def _reset_connectors() -> dict:
    """2 つの connector を切にし、設定を既定へ・状態（cursor・使用量・履歴・予算の止め）を空へ。コードは残す。"""
    from noesis import conn_ndl, connectors

    cfg = connectors.load()
    conns = dict(cfg["connectors"])
    for cid in CONNECTORS:
        conns[cid] = {"enabled": False}      # normalize が既定の予算・設定を入れる（terms_ack も既定の偽）
    connectors.save({**cfg, "connectors": conns}, user=False)
    states = connectors._states()  # noqa: SLF001
    for cid in CONNECTORS:
        states.pop(cid, None)
    connectors._stage_state()  # noqa: SLF001
    conn_ndl._inflight.clear()  # noqa: SLF001
    conn_ndl._page_last.clear()  # noqa: SLF001
    from noesis import atlas

    atlas._stage_cache.update(at=0.0, map={})  # noqa: SLF001
    return {"enabled": {cid: connectors.conf(cid)["enabled"] for cid in CONNECTORS}}


def _disable_connectors() -> None:
    """消し始める前に取得を止める（消している間に新しい物が入らないように）。"""
    from noesis import connectors

    cfg = connectors.load()
    conns = {cid: ({**row, "enabled": False} if cid in CONNECTORS else row) for cid, row in cfg["connectors"].items()}
    connectors.save({**cfg, "connectors": conns}, user=False)


# ---- 状態（画面・API が読む） ----

_lock = threading.Lock()
_state: dict = {"state": "idle"}
_thread: threading.Thread | None = None


def _state_path():
    return data_dir() / "news" / "purge-state.json"


def _persist() -> None:
    try:
        writer.write_file(_state_path(), json.dumps(_state, ensure_ascii=False), name="source_purge.state", user=False)
    except Exception:  # noqa: BLE001 - 状態の保存の失敗で取り除きを止めない
        logger.warning("取り除きの状態を保存できませんでした", exc_info=True)


def status() -> dict:
    """いまの状態。実行中ならメモリの値。そうでなければ最後の記録（実行中のまま止まっていれば interrupted＝もう一度呼べば続きから）。"""
    with _lock:
        if _thread is not None and _thread.is_alive():
            return json.loads(json.dumps(_state))
        mine = dict(_state)
    if mine.get("state") not in (None, "idle") and mine.get("started_at"):
        return mine
    try:
        saved = json.loads(_state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        saved = {}
    if isinstance(saved, dict) and saved.get("state"):
        if saved["state"] == "running":
            saved = {**saved, "state": "interrupted"}
        return saved
    return {"state": "idle"}


def marker() -> dict | None:
    with news_db.session() as db:
        row = db.get(NewsMeta, MARKER_KEY)
    try:
        return json.loads(row.value) if row is not None else None
    except ValueError:
        return None


def _set(**kv) -> None:
    with _lock:
        _state.update(kv)


def _phase_done(phase: str, n: int, extra: dict | None = None) -> None:
    with _lock:
        ph = _state["phases"][phase]
        ph["done"] += n
        for k, v in (extra or {}).items():
            ph[k] = ph.get(k, 0) + v
        _state["updated_at"] = timeutil.now_iso()


def _loop(phase: str, step, name: str, *, pause: float = PAUSE) -> None:
    """step を書き手のスレッドで 1 回ずつ呼び、0 件になるまで繰り返す。1 回ごとに書き手を空け、進み具合を記録する。"""
    batches = 0
    while True:
        res = writer.run(name, step, user=False)
        n = res["n"] if isinstance(res, dict) and "n" in res else (res["pids"] if isinstance(res, dict) else int(res))
        if not n:
            return
        extra = None
        if isinstance(res, dict):
            extra = {k: v for k, v in res.items() if k not in ("n", "pids") and isinstance(v, int)}
        _phase_done(phase, n, extra)
        batches += 1
        if batches % 20 == 0:
            ph = status()["phases"][phase]
            logger.info("国会図書館の取り除き: %s %d 件（%d 回目）", LABELS[phase], ph["done"], batches)
        time.sleep(pause)      # 他の書き込みがこの間に入れる


def _run(local_only: bool, pause: float) -> dict:
    """本体（同期。スレッドから）。local_only は写しで手元だけ消す分。"""
    t0 = time.monotonic()
    result: dict = {}
    if not local_only:
        _disable_connectors()
    _set(phase="jobs")
    _loop("jobs", _step_jobs, "news.purge.jobs", pause=pause)
    _set(phase="books")
    try:
        _loop("books", _step_books, "knowledge.purge.books", pause=pause)
    except ShardError as exc:
        if exc.status != 404:
            raise
    try:
        from noesis import peer

        result["docmap"] = peer.forget_docs(SHARD, PREFIX)
    except Exception:  # noqa: BLE001 - 対応表が消せなくても同期は墓標で追いつく
        logger.warning("対応表を整理できませんでした", exc_info=True)
    if not local_only:
        _set(phase="documents")
        _loop("documents", _step_documents, "news.purge.documents", pause=pause)
        _set(phase="mentions")
        _loop("mentions", _step_mentions, "news.purge.mentions", pause=pause)
        _set(phase="classes")
        _loop("classes", lambda: _step_rowid("doc_classes", "doc_ident"), "news.purge.classes", pause=pause)
        _set(phase="demand")
        _loop("demand", lambda: _step_rowid("knowledge_demand", "doc_ident"), "news.purge.demand", pause=pause)
    _set(phase="store")
    _loop("store", _step_store, "file.purge.store", pause=pause)
    if not local_only:
        _set(phase="connectors")
        result["connectors"] = writer.run("news.purge.connectors", _reset_connectors, user=False)
        _phase_done("connectors", 1)
    else:
        from noesis import atlas

        atlas._stage_cache.update(at=0.0, map={})  # noqa: SLF001
    result["seconds"] = round(time.monotonic() - t0, 1)
    return result


def _finish(local_only: bool, result: dict, mark_id: str) -> None:
    done = {"id": mark_id, "at": timeutil.now_iso(), "counts": {k: v["done"] for k, v in status()["phases"].items()}}
    if not local_only:
        def put() -> None:
            with news_db.session() as db:
                row = db.get(NewsMeta, MARKER_KEY)
                payload = json.dumps(done, ensure_ascii=False)
                if row is None:
                    db.add(NewsMeta(key=MARKER_KEY, value=payload))
                else:
                    row.value = payload
                db.commit()
        writer.run("news.purge.marker", put, user=False)
    _remember_applied(mark_id)
    writer.flush("source_purge")      # connector の状態（staged）も含めて、いま書き切る
    logger.info("国会図書館のデータの取り除きが終わりました: %s", done["counts"])


def _applied_path():
    return data_dir() / "news" / "purge-applied.json"


def _applied() -> dict:
    try:
        raw = json.loads(_applied_path().read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return {}


def _remember_applied(mark_id: str) -> None:
    writer.write_file(_applied_path(), json.dumps({**_applied(), SOURCE: mark_id}), name="source_purge.applied", user=False)


def _worker(local_only: bool, pause: float, mark_id: str) -> None:
    try:
        result = _run(local_only, pause)
        _finish(local_only, result, mark_id)
        _set(state="done", finished_at=timeutil.now_iso(), result=result, phase="")
    except Exception as exc:  # noqa: BLE001 - 失敗は状態に残す（もう一度呼べば続きから消せる）
        logger.exception("国会図書館のデータの取り除きに失敗しました")
        _set(state="failed", finished_at=timeutil.now_iso(), error=f"{type(exc).__name__}: {str(exc)[:200]}")
    finally:
        _persist()


def start(*, local_only: bool = False, pause: float = PAUSE, wait: bool = False) -> dict:
    """取り除きを始める（裏のスレッド。実行中なら PurgeError 409）。見積りは先に取って状態へ入れる（進み具合の分母）。wait=True は終わるまで待つ（試験・手作業）。"""
    global _thread
    with _lock:
        if _thread is not None and _thread.is_alive():
            raise PurgeError("すでに実行中です。進み具合を見てください")
    plan = count(local_only=local_only)
    totals = {"jobs": plan["jobs"], "books": plan["books"]["docs"], "store": plan["store"]["pids"], "connectors": 1}
    if not local_only:
        totals.update(documents=plan["documents"], mentions=plan["mentions"], classes=plan["classes"], demand=plan["demand"])
    mark_id = uuid.uuid4().hex[:12]
    phases = {p: {"done": 0, "total": totals.get(p, 0)} for p in PHASES if local_only is False or p in ("jobs", "books", "store")}
    with _lock:
        _state.clear()
        _state.update(state="running", local_only=local_only, id=mark_id, started_at=timeutil.now_iso(), updated_at=timeutil.now_iso(), phase="", plan=plan, phases=phases)
        _thread = threading.Thread(target=_worker, args=(local_only, pause, mark_id), name="noesis-source-purge", daemon=True)
    _persist()
    _thread.start()
    if wait:
        _thread.join()
    return status()


def purge_ndl(dry_run: bool = True, *, local_only: bool = False, pause: float = PAUSE, wait: bool = False) -> dict:
    """国会図書館のデータを数える（dry_run。何も書かない）か、消す（裏で小分けに。進み具合は status()）。"""
    if dry_run:
        return {"dry_run": True, **count(local_only=local_only)}
    return {"dry_run": False, **start(local_only=local_only, pause=pause, wait=wait)}


def apply_marker() -> dict:
    """写しの同期の最後に呼ぶ。正本の完了の印（news_meta）が、この機械が済ませた印と違えば、手元だけの取り除きを 1 度だけ行う（実行中・印なし・済みなら何もしない）。"""
    m = marker()
    if not m or not m.get("id") or _applied().get(SOURCE) == m["id"]:
        return {"applied": False}
    with _lock:
        if _thread is not None and _thread.is_alive():
            return {"applied": False, "busy": True}
    start(local_only=True, wait=True)
    _remember_applied(m["id"])
    return {"applied": True, "id": m["id"], "removed": status().get("result", {})}


def reset_for_tests() -> None:
    global _thread
    with _lock:
        _state.clear()
        _state["state"] = "idle"
        _thread = None
