"""保守の仕事（1 分ごとの巡回）: 検索の索引の作り直し・古い記事の抜粋の圧縮・本文の取り出し。

- 書くのは必ず Write Coordinator の書き手（writer.run）の 1 トランザクション単位（まとめ書き）。お休み中（rest.blocks_analysis）は何もしない。
- 索引の作り直しは 1 回 2 万件・圧縮は 1 回 2,000 件。終わるまで次の巡回で続ける（待機中の CPU・書き込みは、仕事が無ければ 0）。
- 本文の取り出しは bodies.run_once（1 分の上限・1 日の上限・robots）。
- 軽い翻訳は translate_flow.run_once（時間の枠つき。取得の最中・お休み中は動かない）。
"""
from __future__ import annotations

import asyncio
import logging
import os
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, text

from noesis import backup, bodies, rest, retention, searchindex, settings, translate, translate_flow, writer, ztext
from noesis import db as news_db
from noesis.db import NewsCold, NewsItem

from noesis import loadlog

logger = logging.getLogger("noesis.maintenance")

COMPACT_ROWS = 2000
TICK_SECONDS = 60
_UTC = timezone.utc


@loadlog.timed("index")
def index_step(rows: int = searchindex.BATCH_ROWS) -> dict:
    """索引の作り直しを 1 バッチ進める（書き手のスレッドで 1 トランザクション）。作り直し中でなければ何もしない（書かない）。"""
    with news_db.engine().connect() as conn:
        if not searchindex.has_index(conn) or not searchindex.progress(conn)["building"]:
            return {"done": 0, "building": False}

    def do() -> dict:
        with news_db.engine().begin() as conn:
            got = searchindex.backfill_batch(conn, rows)
        writer.get().checkpoint_if_large()      # 作り直しの途中で WAL を膨らませない
        return got

    return writer.run("news.index", do, user=False)


@loadlog.timed("compact")
def compact_step(years: int | None = None, rows: int = COMPACT_ROWS, now: datetime | None = None) -> dict:
    """years 年より古い記事の抜粋を圧縮して news_cold へ移し、索引からも外す（1 バッチ・1 トランザクション）。対象が無ければ書かない。"""
    years = settings.load()["storage"]["compress_years"] if years is None else years
    if years <= 0:
        return {"done": 0}
    cutoff = ((now or datetime.now(_UTC)) - timedelta(days=365 * years)).replace(tzinfo=None)
    with news_db.session() as db:
        if db.scalar(select(NewsItem.id).where(NewsItem.cold == 0, NewsItem.summary != "", NewsItem.kind != "event", NewsItem.published_at < cutoff).limit(1)) is None:
            return {"done": 0}

    def do() -> dict:
        with news_db.session() as db:
            rows_ = db.execute(select(NewsItem.id, NewsItem.summary).where(NewsItem.cold == 0, NewsItem.summary != "", NewsItem.kind != "event",
                                                                          NewsItem.published_at < cutoff).order_by(NewsItem.id).limit(rows)).all()
            for item_id, summary in rows_:
                db.merge(NewsCold(item_id=item_id, z=ztext.pack(summary), raw_len=len(summary.encode("utf-8"))))
                db.execute(text("UPDATE news_items SET summary = '', cold = 1 WHERE id = :i"), {"i": item_id})      # トリガーが索引から抜粋を外す
            db.commit()
            return {"done": len(rows_)}

    return writer.run("news.compact", do, user=False)


async def tick() -> dict:
    """1 回の巡回。{"index", "compact", "bodies"}。"""
    out: dict = {}
    from noesis import replication

    try:
        out["translate_unloaded"] = await asyncio.to_thread(translate.unload_if_idle)      # 使われない訳のモデル（約 240MB）を外す
    except Exception:  # noqa: BLE001
        logger.exception("訳のモデルの解放に失敗しました")
    try:      # 世代のバックアップ。写し（passive）でも取る。設定が無い・時刻前・休止中は stat だけで戻る（読み書きしない）
        got_backup = await asyncio.to_thread(backup.tick)
        if got_backup:
            out["backup"] = got_backup
    except Exception:  # noqa: BLE001 - バックアップの失敗で巡回を止めない
        logger.exception("バックアップの巡回に失敗しました")
    if replication.is_passive():      # 写し・書き込みを止めている正本は保守もしない（正本が作ったものを写す）。バックアップだけは上で済ませた
        return {"replica": True, **({"backup": out["backup"]} if "backup" in out else {})}
    if not rest.blocks_analysis():
        out["index"] = await asyncio.to_thread(index_step)
        out["compact"] = await asyncio.to_thread(compact_step)
        try:
            out["retention"] = await asyncio.to_thread(retention.step)      # 古い記事の段下げ（消さずに縮める）。対象が無ければ書かない
        except Exception:  # noqa: BLE001 - 段下げの失敗で巡回を止めない
            logger.exception("保持の段下げに失敗しました")
    out["bodies"] = await bodies.run_once()
    try:
        out["translate"] = await translate_flow.run_once()      # 軽い翻訳（QuickMT）。切・お休み・モデル無し・取得の最中は何もしない
    except Exception:  # noqa: BLE001 - 翻訳の失敗で巡回を止めない
        logger.exception("翻訳の巡回に失敗しました")
    return out


async def loop() -> None:
    await asyncio.sleep(90)
    while True:
        if os.environ.get("NOESIS_AUTO") != "0":
            try:
                got = await tick()
                if got.get("bodies", {}).get("tried"):
                    logger.info("本文を取り出しました: %s", {k: got["bodies"][k] for k in ("tried", "ok", "failed", "deferred")})
            except Exception:  # noqa: BLE001 - 1 回の失敗で巡回を止めない
                logger.exception("保守の巡回に失敗しました")
        await asyncio.sleep(TICK_SECONDS)
