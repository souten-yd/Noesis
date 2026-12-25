"""取得の実行（同時に 1 回だけ・ソースごとに時間切れと失敗を記録して他を止めない）と、見張り（取得の間隔・日刊・週刊のまとめの時刻）。

取った後の仕事（画像・下ごしらえ・まとめ）は、取得と切り離した背景の 1 本（_drain）が、待っている回をまとめて片づける。
後の仕事が長引いても、次の取得は間隔どおりに始まる。"""
from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
from dataclasses import replace
from datetime import datetime, timezone

from noesis import arxiv, channels, connectors, dedup, funnel, event_llm, fetchlog, kg_job, gist, images, measure_job, memtrim, metrics, numeric, polling, prep, priority, rest, settings, sources, station, store, trend, writer
from noesis import db as news_db
from noesis import net

from noesis import loadlog, peer

logger = logging.getLogger("noesis.service")

FIRST_DELAY_SECONDS = 60
SOURCE_TIMEOUT_SECONDS = 45
MIN_GAP_SECONDS = 30          # 「取り直す」の連打を抑える
CONCURRENCY = 4

_fetching = threading.Lock()      # 取得と保存（後の仕事は含まない）
_queue: list[tuple[dict, asyncio.Future]] = []      # 後の仕事を待っている回（保存の結果, 終わりを知らせる先）
_worker: asyncio.Task | None = None


class _Busy:
    """取得か、取った後の仕事の最中か。自動更新・切り替え・翻訳が、いまは手を出さない目印に見る。"""

    def locked(self) -> bool:
        return _fetching.locked() or (_worker is not None and not _worker.done())

    def acquire(self, blocking: bool = True) -> bool:
        return _fetching.acquire(blocking=blocking)

    def release(self) -> None:
        _fetching.release()


_running = _Busy()
_status: dict[str, dict] = {}
_last_fetch: dict[str, float] = {}      # source_key -> 最後に取りに行った時刻（time.monotonic。見張りが間隔の来たものを選ぶ）
_last: dict = {"started": 0.0, "finished": None, "new": 0, "gist": None, "prep": None}


def status() -> dict:
    """ソースごとの直近の結果（{source_key: {label, kind, ok, skipped, error, count, at}}）と、最後の実行。"""
    return {"sources": [dict(v, source_key=k) for k, v in _status.items()], "last": dict(_last), "running": _fetching.locked()}


def _error_text(exc: BaseException) -> str:
    if isinstance(exc, asyncio.TimeoutError):
        return f"{SOURCE_TIMEOUT_SECONDS} 秒以内に取れませんでした"
    return f"{type(exc).__name__}: {str(exc)[:120]}".rstrip(": ")


async def _fetch_one(source: sources.Source, gate: asyncio.Semaphore) -> tuple[sources.Source, list[dict], dict]:
    at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    async with gate:
        started = time.monotonic()
        etag, last_modified = polling.conditional_headers(source.key)
        meta = sources.FetchMeta(etag=etag, last_modified=last_modified)
        sources.FETCH_META.set(meta)      # gather の中の自分のタスクだけに効く。fetch_rss が条件付きの取得に使う

        def ms() -> int:
            return int((time.monotonic() - started) * 1000)
        cid = connectors.for_source(source.key)
        box = None
        try:
            ok, why = connectors.gate(cid)      # connector の入・切・利用条件・1 日の予算（既存の取得もこの枠組みの下）
            if not ok:
                raise sources.SkippedSource(why)
            box = connectors.begin_count()
            items = await asyncio.wait_for(source.fetch(), SOURCE_TIMEOUT_SECONDS)
            connectors.note_usage(cid, nbytes=box[0], requests=1)      # 件数は保存のあとで、新しく保存した記事だけを数える（_count_new）
            return source, items, {"label": source.label, "kind": source.kind, "ok": True, "skipped": "", "error": "", "count": len(items), "at": at, "ms": ms(),
                                   "status": 304 if meta.not_modified else 200, "not_modified": meta.not_modified, "conditional": meta.conditional,
                                   "etag": meta.new_etag, "last_modified": meta.new_last_modified}
        except sources.SkippedSource as exc:
            return source, [], {"label": source.label, "kind": source.kind, "ok": True, "skipped": str(exc), "error": "", "count": 0, "at": at, "ms": ms(), "status": None}
        except Exception as exc:  # noqa: BLE001 - 1 つのソースの失敗で他を止めない
            if box is not None:      # 失敗しても受け取った量は予算に数える
                connectors.note_usage(cid, nbytes=box[0], requests=1)
            logger.info("ニュースの取得に失敗しました (%s): %s", source.key, exc)
            text = _error_text(exc)
            return source, [], {"label": source.label, "kind": source.kind, "ok": False, "skipped": "", "error": text, "count": 0, "at": at, "ms": ms(),
                                "status": meta.status or fetchlog.status_of(text), "retry_after": meta.retry_after}


def _save(items: list[dict]) -> dict:
    """記事をバッファへ積む（DB へは Write Coordinator が後でまとめて書く。古い記事の削除も、そのまとめ書きの中）。"""
    found = [i["source_key"] for i in items]
    drops: list[tuple[str, str]] = []
    items = priority.order_items(items)      # 点の高い取得先の記事を先に（同じ回の重複は先に来た記事が正本）
    items, result_dedup = dedup.prepare(items, on_drop=lambda item, why: drops.append((item["source_key"], why)))
    result = store.stage_items(items) if items else {"new": 0, "updated": 0, "changed": [], "new_ids": [], "new_urls": []}
    _note_funnel(found, drops, items, set(result.get("new_urls", [])))
    result["pruned"] = 0
    result["dedup"] = result_dedup
    return result


def save_items(items: list[dict]) -> dict:
    """connector（arXiv の補い）が見つけた記事を、RSS の記事と同じ道（重複の判定・まとめ書き）で保存する。"""
    return _save(items)


def _note_funnel(found: list[str], drops: list[tuple[str, str]], kept: list[dict], fresh: set[str]) -> None:
    """収集の漏斗（funnel.py）: 発見・落とした（理由つき）・保存。取得先ごと（source_key）に数える。"""
    from collections import Counter

    for key, n in Counter(found).items():
        funnel.note("found", key, n)
    for (key, why), n in Counter(drops).items():
        funnel.note("dropped", key, n, why)
    saved, known, linked = Counter(), Counter(), Counter()
    for i in kept:
        if i["url"] in fresh:
            saved[i["source_key"]] += 1
            if i.get("dup_of") or i.get("dup_of_url"):
                linked[i["source_key"]] += 1
        else:
            known[i["source_key"]] += 1
    for key, n in saved.items():
        funnel.note("saved", key, n)
    for key, n in linked.items():
        funnel.note("saved", key, n, "near_duplicate")      # 保存はした（数は saved の内数）
    for key, n in known.items():
        funnel.note("dropped", key, n, "already_stored")


def _count_new(results: list, new_urls: list[str]) -> None:
    """1 日の件数の予算には、読んだ項目の数ではなく、**新しく保存した記事の数**を数える（フィードは毎回同じ項目を載せ直すので、読んだ数は予算の意味を持たない）。
    arXiv は論文の文書の数を別に数える（stage_arxiv_papers）ので、ここでは数えない。"""
    fresh = set(new_urls)
    per: dict[str, int] = {}
    for source, got, _ in results:
        cid = connectors.for_source(source.key)
        if cid != "arxiv":
            per[cid] = per.get(cid, 0) + sum(1 for i in got if i["url"] in fresh)
    for cid, n in per.items():
        if n:
            connectors.note_usage(cid, items=n)


def _log_results(results: list, new_urls: list[str]) -> None:
    """取得の履歴（news_fetch_log）へ 1 回ぶんを書く。書けなくても取得は成功（ログだけ）。"""
    fresh = set(new_urls)
    rows = []
    for source, got, info in results:
        at = datetime.strptime(info["at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        rows.append({"source_key": source.key, "at": at, "ok": info["ok"], "status": info.get("status"), "count": info["count"],
                     "new": sum(1 for i in got if i["url"] in fresh), "ms": info.get("ms", 0), "error": info["error"], "skipped": info["skipped"]})
    try:
        writer.get().stage_fetchlog(rows)
    except Exception:  # noqa: BLE001
        logger.exception("取得の履歴を積めませんでした")


def _record_polling(results: list, new_urls: list[str], cfg: dict) -> None:
    """取得の結果を、取得先ごとの状態（ETag・次の間隔・バックオフ）へ。見送り（Reddit の鍵なしなど）は残さない。"""
    fresh = set(new_urls)
    default = channels.load()["interval_minutes"]
    ivs, fixed = cfg.get("intervals", {}), set(cfg.get("fixed", []))
    for source, got, info in results:
        if info.get("skipped"):
            continue
        base = _base_minutes(source.key, float(ivs.get(source.key) or source.interval or default), cfg)
        try:
            polling.record(source.key, base=base, fixed=source.key in fixed, ok=info["ok"], new=sum(1 for i in got if i["url"] in fresh),
                           not_modified=bool(info.get("not_modified")), conditional=bool(info.get("conditional")), etag=info.get("etag", ""),
                           last_modified=info.get("last_modified", ""), status=info.get("status"), retry_after=info.get("retry_after"))
        except Exception:  # noqa: BLE001 - 状態を残せなくても取得は成功
            logger.exception("取得の状態を残せませんでした")


def _no_after() -> dict:
    return {"gist": {"done": 0, "error": ""}, "prep": {"done": 0, "calls": 0, "error": ""}}


@loadlog.timed("after")
async def _after_save(batches: list[dict]) -> dict:
    """取った後の仕事（画像・一言要約・下ごしらえ・まとめ）。batches は待っていた回の保存の結果（古い順）。失敗しても取得の結果は変えない（理由だけ返す）。
    画像と一言要約は 1 回の件数の上限が回ごとなので回の順に、下ごしらえから後はまとめて 1 回（LLM の呼び出しを増やさない）。"""
    info = _no_after()
    for saved in batches:      # 画像の無い新着へ、記事のページの og:image を付ける（失敗しても取得は成功）
        try:
            await images.fill(saved.get("new_ids", []))
        except Exception as exc:  # noqa: BLE001
            logger.warning("記事の画像の取得に失敗しました: %s", exc)
    changed = list({i.get("id"): i for saved in batches for i in saved["changed"]}.values())      # 同じ記事は新しい方
    try:
        for saved in batches:
            got = await gist.enrich(saved["changed"])
            info["gist"] = {"done": info["gist"]["done"] + got["done"], "error": got["error"] or info["gist"]["error"]}
        # 待っている回の記事は、前に失敗した分の拾い直しに混ぜない（次の回で下ごしらえする。二重に呼ばない）
        prepared = await prep.run(changed, hold={i.get("id") for s, _ in _queue for i in s["changed"]})
        info["prep"] = prepared
        late = await prep.run_backfill()      # 夜だけ: 取り出しが済んでいない記事の要素を、使い残した枠で
        info["backfill"] = late
        info["glean"] = await prep.run_gleaning()      # 物が 0〜1 個だった記事だけ、漏れを 1 回問い直す（1 日の上限・prep の割り当ての中）
        info["measure"] = await measure_job.run()      # 測定の取り出し（規則・LLM なし）: 取り出しが済んだ記事の測定を測定の表へ（1 記事 約 12 ms・まとめ書き）
        info["numeric"] = await numeric.run()      # 数値パス: 候補の文のある新しい記事の数値と測定の条件（1 日の上限・prep の割り当ての中）
        info["numeric_backfill"] = await numeric.run_backfill()      # 夜だけ: 古い記事の埋め戻し（件数を絞る・使い残した枠）
        info["events"] = await event_llm.run()      # 記事 3 件以上・出どころ 2 以上のイベントの要約（10 件ずつ・1 回きり）
        info["knowledge"] = await kg_job.run()      # 夜: 文書の対応・「一緒に出る」の集計・知識カードの概要（変化のあった物だけ）
        info["trend"] = await trend.run_due()       # 1 日 1〜2 回の「今日の傾向」
        if prepared["error"] and not info["gist"]["error"]:
            info["gist"]["error"] = prepared["error"]
    except Exception as exc:  # noqa: BLE001
        logger.warning("一言要約・下ごしらえに失敗しました: %s", exc)
        info["gist"]["error"] = _error_text(exc)
    return info


async def _drain() -> None:
    """後の仕事を 1 本で片づける。走っている間に来た回は、次の周でまとめて。"""
    jobs: list[tuple[dict, asyncio.Future]] = []
    try:
        while _queue:
            jobs = _queue[:]
            _queue.clear()
            info = await _after_save([saved for saved, _ in jobs])
            _last.update(gist=info["gist"], prep=info["prep"])
            for _, done in jobs:
                if not done.done():
                    done.set_result(info)
            memtrim.trim("after")
    finally:      # 停止の合図・予期しない失敗: 待っている人を残さない。記事は DB にあり、下ごしらえは次の回が拾う
        for _, done in [*jobs, *_queue]:
            if not done.done():
                done.cancel()
        _queue.clear()


def _queue_after(saved: dict) -> asyncio.Future:
    global _worker
    done = asyncio.get_running_loop().create_future()
    _queue.append((saved, done))
    if _worker is None or _worker.done():
        _worker = asyncio.create_task(_drain())
    return done


async def stop() -> None:
    """停止の合図: 後の仕事を取り消して、終わるのを少し待つ。"""
    if _worker is not None and not _worker.done():
        _worker.cancel()
        await asyncio.wait([_worker], timeout=3)


@loadlog.timed("fetch")
async def refresh(*, force: bool = False, channel_ids: list[str] | None = None, keys: list[str] | None = None, wait: bool = True) -> dict:
    """全ソースを取り直す。実行中・直前に取ったばかりなら取らない（force で間隔だけ無視）。
    channel_ids を渡すと、そのチャンネルの検索（source_key が search:<id>:）だけを取り直す（チャンネルの語を変えた直後。ほかのソースの状態は触らない）。
    keys を渡すと、その source_key のソースだけ取る（見張りが、間隔の来たものだけ取るとき。ほかのソースの状態は触らない）。
    wait=False なら、取った後の仕事の終わりを待たずに返す（"after" は None）。
    {"started": bool, "reason": ..., "new": 件数, "failed": 失敗したソース数}。"""
    if rest.in_update_window():
        return {"started": False, "reason": "update_window"}
    if rest.blocks_fetch():
        return {"started": False, "reason": "rest"}
    if writer.get().memory_full():
        return {"started": False, "reason": "memory_full"}
    if not _fetching.acquire(blocking=False):
        return {"started": False, "reason": "running"}
    try:
        if not force and time.monotonic() - _last["started"] < MIN_GAP_SECONDS:
            return {"started": False, "reason": "recent"}
        _last["started"] = time.monotonic()
        cfg = sources.load_config()
        listing = sources.build_sources(cfg, channels.load()["channels"])
        if channel_ids is not None:
            prefixes = tuple(f"search:{cid}:" for cid in channel_ids)
            listing = [s for s in listing if s.key.startswith(prefixes)]
        if keys is not None:
            wanted = set(keys)
            listing = [s for s in listing if s.key in wanted]
        gate = asyncio.Semaphore(CONCURRENCY)
        results = _cap_items(await asyncio.gather(*[_fetch_one(s, gate) for s in listing]), cfg)
        items = [item for _, got, _ in results for item in got]
        # arXiv の RSS: 同じ arXiv ID は記事も論文の文書も 1 件（分野をまたいで載る）。replace は既存の更新だけ（arxiv.py）。論文の文書は書誌と要旨だけ（まとめ書きに乗る）
        before = sum(1 for i in items if arxiv.is_feed_key(i.get("source_key", "")))
        if before:
            try:
                from noesis import conn_impl

                items, arxiv_papers, astat = await asyncio.to_thread(arxiv.merge_feed_items, items)
                funnel.note("dropped", "arxiv", astat["same_id"], "same_arxiv_id", cid="arxiv")
                funnel.note("dropped", "arxiv", astat["replace_skipped"], "replace_not_stored", cid="arxiv")
                connectors.note_usage("arxiv", items=conn_impl.stage_arxiv_papers(arxiv_papers))
            except Exception:  # noqa: BLE001 - 論文の文書を作れなくても記事の取得は成功
                logger.exception("arXiv の論文の文書を作れませんでした")
        saved = await asyncio.to_thread(_save, items)
        _count_new(results, saved.get("new_urls", []))
        resting = rest.blocks_analysis()      # お休み中は、画像・一言要約・下ごしらえをしない（書き込みも通信も増やさない）
        # 後の仕事はすぐ積む（積む前の新着を、走っている下ごしらえが拾い直さないように）
        pending = None if resting else _queue_after(saved)
        # 設定から外したソースの状態は残さない
        if channel_ids is None and keys is None:
            keep = {s.key for s in listing}
            for key in list(_status):
                if key not in keep:
                    _status.pop(key)
        stamp = time.monotonic()
        for source, _, _ in results:
            _last_fetch[source.key] = stamp
        cfg_now = cfg
        _record_polling(results, saved.get("new_urls", []), cfg_now)
        await asyncio.to_thread(_log_results, results, saved.get("new_urls", []))
        for source, _, info in results:
            # 最後に取れた時刻は、失敗しても前回の値を残す（画面の「最後に取れた」「最後の失敗」）
            info["ok_at"] = info["at"] if info["ok"] and not info["skipped"] else (_status.get(source.key) or {}).get("ok_at", "")
            info["last_error"] = (_status.get(source.key) or {}).get("last_error", "") if info["ok"] else info["error"]
            _status[source.key] = info
        _last.update(finished=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), new=saved["new"])
        metrics.note_fetch(results)
        if resting:
            _last.update(_no_after())
        memtrim.trim("fetch")      # 取得の 1 回で膨らんだ作業領域を OS へ返す（arena の保持を残さない）
        result = {"started": True, "reason": "", "new": saved["new"], "updated": saved["updated"], "pruned": saved["pruned"], "after": _no_after() if resting else None,
                  "failed": sum(1 for _, _, i in results if not i["ok"])}
    finally:
        _fetching.release()
    if wait and pending is not None:      # 手動の更新は、後の仕事まで待って返す（取得の鍵は返した後）
        result["after"] = await asyncio.shield(pending)
    return result


TICK_SECONDS = 60


def _base_minutes(key: str, configured: float, cfg: dict) -> float:
    """取得先の基準の間隔（分）: 設定の値（無ければ既定）を、優先度の段と重複の段階で掛け直した値（priority.py）。「固定」の取得先は設定のまま。"""
    if key in set(cfg.get("fixed", [])):
        return configured
    return priority.adjust_base(key, configured, cfg.get("pins", {}))


def _effective_interval(source: sources.Source, cfg: dict, default: int) -> float:
    """いまの取得の間隔（分）: 基準（優先度で掛け直した値）を、Adaptive Polling とバックオフで伸ばし縮めた値。固定の取得先は基準のまま。
    どれだけ伸びても、1 日（元の間隔がそれより長ければ元の間隔）を超えない＝最低の頻度は残す（失敗のバックオフは別）。"""
    configured = float(source.interval or default)
    fixed = source.key in set(cfg.get("fixed", []))
    base = _base_minutes(source.key, configured, cfg)
    eff = polling.effective_minutes(polling.get(source.key), base, fixed)
    if fixed or polling.get(source.key).get("fails"):
        return eff
    return min(eff, max(float(priority.MAX_MINUTES), configured))


def _cap_items(results: list, cfg: dict) -> list:
    """取得先ごとの 1 回の件数の上限（段による）。新しい順に残す。arXiv の RSS（日ごとにまとめて来る・別の仕組みで束ねる）は対象外。"""
    pins = cfg.get("pins", {})
    out = []
    for source, got, info in results:
        cap = priority.cap_for(source.key, pins)
        if len(got) > cap and not arxiv.is_feed_key(source.key):
            got = sorted(got, key=lambda i: str(i.get("published_at") or ""), reverse=True)[:cap]
        out.append((source, got, info))
    return out


def _seed_last_fetch(listing: list[sources.Source]) -> None:
    """再起動の直後は、前回の取得の時刻（fetch-state.json）から続ける（起動のたびに全部を取りに行かない）。"""
    wall, mono = time.time(), time.monotonic()
    for s in listing:
        if s.key not in _last_fetch:
            last = polling.get(s.key).get("last_at")
            if last:
                _last_fetch[s.key] = mono - max(0.0, wall - float(last))


def due_keys(listing: list[sources.Source], last_fetch: dict[str, float], now: float, default_minutes: int, limit: int = sources.MAX_PER_RUN) -> list[str]:
    """間隔の来たソースの source_key（最後に取ってからの経過が、そのソースの間隔以上。まだ取っていないものも含む）。
    間隔が来てから長く待たされているものを先に、1 回に limit 件まで。"""
    due = []
    for s in listing:
        every = (s.interval or default_minutes) * 60
        last = last_fetch.get(s.key)
        if last is None or now - last >= every:
            bonus = priority.score_for(s.key) * 3600.0      # 点の高い取得先は、同じ遅れなら先に（最大 1 時間ぶん）
            due.append((float("-inf") if last is None else last - every - bonus, s.key))
    due.sort()
    return [key for _, key in due[:limit]]


def _run_priority() -> None:
    from noesis import gnews, sourcemgr

    cfg = sources.load_config()
    listing = [(e["key"], e["origin"]) for e in sourcemgr.entries(cfg) if e["enabled"]]
    with news_db.session() as db:
        out = priority.run_daily(db, listing, cfg.get("pins", {}), google=gnews.is_google_news)
    logger.info("取得先の優先度を計算しました: %s 件・段が変わった %s 件", len(listing), len(out["changed"]))


async def news_loop() -> None:
    """起動の少し後から、1 分ごとに見て、取得の間隔（ソースごと。無ければ設定の既定）が来たソースだけ取り（1 回 MAX_PER_RUN 件まで・同時 CONCURRENCY 件）（取得しない時間帯は除く）、日刊・週刊のまとめの時刻が来ていれば作る。
    テストでは動かさない（NOESIS_AUTO=0）。"""
    from noesis import digest

    try:
        await asyncio.sleep(FIRST_DELAY_SECONDS)
        while True:
            await _tick(digest)
            await asyncio.sleep(TICK_SECONDS)
    finally:
        await stop()


async def _tick(digest) -> None:  # noqa: ANN001
    """見張りの 1 回。"""
    if os.environ.get("NOESIS_AUTO") != "0" and not peer.fetch_paused():      # 写し（replication.json の role=replica）は取得も、ステーション・まとめの作成もしない
        try:
            conf = settings.load()
            if not settings.in_quiet(conf, datetime.now()) and not rest.blocks_fetch() and not peer.fetch_paused():      # 追う側（peer.py）は相手が集めたものを写すので、自分では取りに行かない
                cfg, chans = sources.load_config(), channels.load()
                listing, default = sources.build_sources(cfg, chans["channels"]), chans["interval_minutes"]
                listing = [replace(s, interval=_effective_interval(s, cfg, default)) for s in listing]
                _seed_last_fetch(listing)
                due = due_keys(listing, _last_fetch, time.monotonic(), default)
                if due:
                    result = await refresh(force=True, keys=due, wait=False)
                    if result.get("started"):
                        logger.info("ニュースを取得しました: %s 件のソース・新着 %s 件・失敗 %s 件", len(due), result["new"], result["failed"])
        except Exception:  # noqa: BLE001 - 1 回の失敗で見張りを止めない
            logger.exception("ニュースの取得に失敗しました")
        try:      # 取得先の優先度（日ごとの記録から 1 日 1 回、自動で点と段を計算し直す。priority.py）
            if priority.due():
                await asyncio.to_thread(_run_priority)
        except Exception:  # noqa: BLE001
            logger.exception("取得先の優先度を計算できませんでした")
        try:      # 新しい connector（発見・API・sitemap・変化の検出）。間隔・予算・入切は connectors が見る
            if not settings.in_quiet(settings.load(), datetime.now()) and not rest.blocks_fetch() and not peer.fetch_paused():
                for cid in await connectors.run_due():
                    logger.info("connector を実行しました: %s", cid)
        except Exception:  # noqa: BLE001
            logger.exception("connector の実行に失敗しました")
        try:      # ニュースステーション（分野ごとの今週の流れ・トップニュースカード）。1 日 1 回
            info = await station.run_due()
            if info["made"]:
                logger.info("ニュースステーションを作りました: %s 分野・LLM %s 回・記事の文だけ %s 分野", info["made"], info["calls"], info["fallback"])
        except Exception:  # noqa: BLE001
            logger.exception("ニュースステーションを作れませんでした")
        try:
            for row in ([] if rest.blocks_analysis() else await digest.run_due()):
                logger.info("ニュースのまとめを作りました: %s %s", row.get("period"), row.get("day"))
        except Exception:  # noqa: BLE001
            logger.exception("ニュースのまとめを作れませんでした")
