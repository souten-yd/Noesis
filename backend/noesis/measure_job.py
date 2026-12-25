"""測定の取り出しの仕事（規則・LLM なし・外へ通信しない。MEASUREMENT.md §6・ARCHITECTURE 12.1）。

取り込みの後（service._after_save）に、取り出し（extract）が済んだ記事の本文から `measure_extract.analyze` を 1 記事 1 回流し、
測定の表（measurements・measurement_conds・measurement_conflicts）へ**まとめて 1 回の書き込み**で保存する。
- 対象: extract_v が最新・event でない・代表の記事（dup_of なし）・meas_v が 0（または 15 で本文が取れた・旧い版の 1・2・11・12・13・14＝結び付けのやり直し）。印は news_items.meas_v（15＝題・抜粋・16＝本文。版 1 は 1・2、版 2 は 11・12、版 3 は 13・14）。
- 取り直し: 本文の hash（doc_hash）が前と違うときだけ（save_drafts が supersede する）。同じ hash の再保存は何も足さない（冪等）。
- CPU: 1 記事 約 12 ms（この PC。QNAP は MEASUREMENT.md に実測）。1 回の実行は MAX_PER_RUN 記事まで。LLM の枠・用途の割り当ては使わない。
- 設定 measure.extract_enabled（既定 入）。読む側の切り替え（measure.read_from）とは別。取り出しは加算だけなので、claims の答えは変わらない。
- 物への結び付けは measure_store.bind_entities（subject が物の名前の形のとき・製品の種類の物にだけ。同じ文の製品を優先。当たらなければ結ばず測定だけ持つ）。
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from noesis import extract, kg, measure_extract, measure_store, rest, settings, writer
from noesis import db as news_db
from noesis.db import EXTRACTED, NewsBody, NewsItem

logger = logging.getLogger("noesis.measure")

BATCH = 50                      # 1 回の書き込み（1 トランザクション）にまとめる記事の数
MAX_PER_RUN = 300               # 1 回の実行で見る記事の上限（約 4 秒の CPU・この PC）
SCAN_MAX = 600
DONE_EXCERPT, DONE_BODY = 15, 16          # 結び付けの版 4（2026-12-14: 数の持ち主が部品・修飾・比べる相手の値・設定値と状態の符号と選択肢の数・尺度の語〔billion・兆〕を掛ける・数値より後ろの言及を持ち主にしない）。版 1 の印は 1・2、版 2 は 11・12、版 3 は 13・14 で、もう一度流して結び付けを直す（指紋が違う行は superseded になる）
LEGACY_DONE = (1, 2, 11, 12, 13, 14)
EXTRACTOR = "rule:c3"


def _enabled(cfg: dict) -> bool:
    return bool(cfg["llm"]["extract_enabled"] and cfg["measure"]["extract_enabled"]) and not rest.blocks_analysis()


def full_bodies(ids: list[int]) -> dict[int, str]:
    """本文（取り出し済みの全文）。無い記事は含まれない。"""
    from noesis import ztext

    out: dict[int, str] = {}
    if not ids:
        return out
    with news_db.session() as db:
        for item_id, blob in db.execute(select(NewsBody.item_id, NewsBody.body).where(NewsBody.item_id.in_(ids), NewsBody.state == 1)):
            try:
                out[item_id] = ztext.unpack(blob)
            except ValueError:
                continue
    return out


def article_text(title: str, summary: str, body: str) -> str:
    """取り出す元の文章: 本文の全体（あれば）、無ければ題と抜粋。"""
    return body if body else "\n".join([title or "", summary or ""])


def _marked(row) -> bool:
    v = row.meas_v or 0
    return v >= DONE_BODY or (v == DONE_EXCERPT and not row.body_state)      # 旧い版の印（1・2・11〜14）は済みでない＝結び付けをやり直す


def pick(limit: int, *, newer_than: datetime | None = None, skip: set[int] | None = None) -> list[dict]:
    """対象の記事を最大 limit 件: {"id", "text", "level", "hash"}。"""
    from noesis import store

    q = select(NewsItem).where(EXTRACTED, NewsItem.extract_v >= extract.EXTRACT_VERSION, NewsItem.kind != "event", NewsItem.dup_of.is_(None),
                               (NewsItem.meas_v == 0) | NewsItem.meas_v.in_(LEGACY_DONE) | ((NewsItem.meas_v == DONE_EXCERPT) & (NewsItem.body_state == 1)))
    if newer_than is not None:
        q = q.where(NewsItem.published_at >= newer_than)
    skip_ids = skip or set()
    if 0 < len(skip_ids) <= 900:
        q = q.where(NewsItem.id.notin_(skip_ids))      # 済みの記事は SQL で除く（毎回、済みの数だけ余分に読み直さない）
        scan = SCAN_MAX
    else:
        scan = SCAN_MAX + len(skip_ids)               # 済みが多い（--all の後半）ときは従来どおり多めに読んで除く
    with news_db.session() as db:
        coord = writer.get()
        rows = db.scalars(q.order_by(NewsItem.published_at.desc()).limit(scan)).all()
        items = [store.item_dict(r) for r in rows if r.id not in (skip or set()) and not _marked(coord.effective(r))][:limit]
    bodies = full_bodies([i["id"] for i in items])
    out = []
    for item in items:
        body = bodies.get(item["id"], "")
        text = article_text(item["title"], item.get("summary") or "", body)
        out.append({"id": item["id"], "text": text, "level": DONE_BODY if body else DONE_EXCERPT,
                    "hash": hashlib.sha256(text.encode("utf-8")).hexdigest()})
    return out


def compute(arts: list[dict]) -> dict[int, dict]:
    """CPU の部分（書き込みはしない）。物の名前は DB から読む。{記事の id: {"drafts", "conflicts", "entities"}}。"""
    out: dict[int, dict] = {}
    with news_db.session() as db:
        for a in arts:
            ents = measure_store.article_entity_names(db, a["id"])      # (id, 名前, キー, 種類)
            res = measure_extract.analyze(a["text"], known_names=sorted({e[1] for e in ents}))
            stat = measure_store.bind_entities(res["measurements"], ents, a["text"])
            out[a["id"]] = {"drafts": res["measurements"], "conflicts": res["conflicts"], "bind": stat}
    return out


def _do_save(arts: list[dict], got: dict[int, dict]) -> dict:
    """書き手のスレッドで。まとめて 1 回の commit。"""
    info = {"articles": 0, "added": 0, "skipped": 0, "superseded": 0, "no_doc": 0, "bound": 0}
    with news_db.session() as db:
        ids = [a["id"] for a in arts]
        docs = kg.docs_of_articles(db, ids)
        missing = [i for i in ids if i not in docs]
        if missing:
            kg.sync_documents(db, missing)
            docs = kg.docs_of_articles(db, ids)
        for a in arts:
            found = docs.get(a["id"])
            if found is None:
                info["no_doc"] += 1
                continue
            r = got[a["id"]]
            saved = measure_store.save_drafts(db, doc_id=found[0], doc_hash=a["hash"], drafts=r["drafts"], conflicts=r["conflicts"],
                                              extractor=EXTRACTOR, supersede=bool(r["drafts"]))
            info["articles"] += 1
            info["bound"] += sum(1 for d in r["drafts"] if d.get("entity_id"))
            for k in ("added", "skipped", "superseded"):
                info[k] += saved[k]
        db.commit()
    return info


def process(arts: list[dict]) -> dict:
    """記事の一覧を取り出して保存し、印を付ける（同期。試験・CLI からも使う）。"""
    got = compute(arts)
    info = writer.run("news.measure.apply", lambda: _do_save(arts, got), user=False) if arts else {"articles": 0, "added": 0}
    coord = writer.get()
    for a in arts:
        coord.patch_item(a["id"], set={"meas_v": a["level"]})
    return info


def _run_sync(limit: int, newer_than: datetime | None) -> dict:
    total = {"done": 0, "measurements": 0, "seconds": 0.0, "error": ""}
    seen: set[int] = set()
    t0 = time.perf_counter()
    while total["done"] < limit:
        arts = pick(min(BATCH, limit - total["done"]), newer_than=newer_than, skip=seen)
        if not arts:
            break
        seen.update(a["id"] for a in arts)
        info = process(arts)
        total["done"] += len(arts)
        total["measurements"] += info.get("added", 0)
    total["seconds"] = round(time.perf_counter() - t0, 2)
    return total


async def run(*, limit: int = MAX_PER_RUN, days: int = 30) -> dict:
    """取り込みの後の実行。新しい記事（days 日以内）から。設定が切・お休み中なら何もしない。"""
    cfg = settings.load()
    if not _enabled(cfg):
        return {"done": 0, "measurements": 0, "seconds": 0.0, "error": ""}
    since = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=days)
    try:
        return await asyncio.to_thread(_run_sync, limit, since)
    except Exception as exc:  # noqa: BLE001 - 取り込みの結果は変えない
        logger.warning("測定の取り出しに失敗しました: %s", exc)
        return {"done": 0, "measurements": 0, "seconds": 0.0, "error": str(exc)[:200]}


def run_all(limit: int = 0) -> dict:
    """既存の全記事（古い記事も）。CLI（measure-extract --all）から。印があるので、止めても続きから。limit 0 は全部。"""
    return _run_sync(limit or 10**9, None)
