"""分析用の取り出し（2026-11-30 利用者）: 取り出しが済んでいない記事の物・関係を、推論 PC のモデル（Radiance など）へ、空いているときにまとめて流す。

実測（~/ControlDeck-評価/ の「Radiance の並列数と 1 回の記事数」「関係の取り出しのモデル比較」）の採用値:
**取り出しだけ（prep.build_prompt(..., extract_only=True)）・思考オフ・1 回 2 記事・8 並列**。いまの全部入り（訳・話題・取り出しを 1 回）より関係の P 28→66%・R 10→25%・108 記事/分。

- **いつ走るか**（run・5 分ごとに loop が呼ぶ。ControlDeck のチャット・開発を邪魔しない）: ControlDeck の `GET {ゲートウェイ}/status` を見て、
  active_requests==0 かつ last_foreground_at から idle_minutes 以上たっている（null＝前景がまだ無いのも空き）ときだけ: (a) モデルが loaded にあれば走る。(b) 無ければ swap_when_idle が真のとき
  `POST /models/{モデル}/load` で載せてから走る（last_foreground_at が null＝前景がまだ来ていないのも空き）。どちらでもなければ何もしない（次の回へ）。status が 404 など使えないときも走らない（安全側）。
- **対象**: extract_v=0 の記事（下ごしらえ済みでも未済でもよい）を新しい順に max_per_run 件まで。2 記事ずつの塊を asyncio.Semaphore(parallel) で同時に流す。
  合格しない記事だけ strict で 1 回やり直し（prep._run_batches と同じ考え）。それでもだめな記事はこのプロセスの間は選ばない（毎回同じ記事を問わない。夜の仕事・ControlDeck の extract_retry は残る）。
  結果は prep._apply_extract_only（Write Coordinator のまとめ書き）。
- **前景が来たら譲る**: 新しい塊を送る直前に毎回 status を見て、active_requests>0 か last_foreground_at が走り始め（status の now）より新しい、または status が読めないなら、新しい塊を送るのをやめて終わる（送り済みの分は待つ）。
- **ゲートウェイの上限の外**: 同時 1 本・1 分 6 回は ControlDeck の邪魔をしないための決まりだが、分析は X-LLM-Priority: background を付けて（前景として数えられない）自分の parallel で抑える。
  出口・金庫の検査・鍵は llm.py の analysis_complete・gateway_status・gateway_load（呼び出しの入口は llm.py の中だけ）。OpenRouter の 1 日の台帳・割り当てには数えない。
- 分析が入（prep.analysis_active）のとき、ふだんの下ごしらえと夜の取り出し直しは取り出しをしない。ゲートウェイが使えない環境では分析は動かず、今までどおり。
- 診断: 走った回・見送った回・譲った回・載せ替えた回・呼び出し・取り出せた記事を llm.count_extra（analysis_*）と loadlog.timed("analysis")・funnel の extracted に出す。
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone

from sqlalchemy import select

from qnapnewshub import db as news_db
from qnapnewshub import funnel, llm, loadlog, prep, rest, settings, writer
from qnapnewshub.db import NewsItem

logger = logging.getLogger("qnapnewshub.analysis")

INTERVAL_SECONDS = 300          # 仕事の間隔。1 回が長引いたら終わってから数える（重ならない）
FIRST_DELAY_SECONDS = 120
MAX_FAILS_IN_ROW = 3            # 通信の失敗が続いたら、その回はやめる
GAVE_UP_MAX = 5000
_gave_up: set[int] = set()      # やり直しても合格しなかった記事（プロセスの間だけ。メモリだけ）
_running = [False]
LAST: dict = {}                 # 直近の回の結果（診断用。メモリだけ）


def decide(a: dict, st: dict | None) -> str:
    """status から、この回の動き。"run"（載っていて空き）・"load"（空いて久しいので載せ替える）・"skip"（何もしない）。純粋な判定（試験が直接呼ぶ）。"""
    if st is None or st["active_requests"] != 0:
        return "skip"
    last = st["last_foreground_at"]
    if last is not None and st["now"] - last < a["idle_minutes"] * 60:      # 載っていても、前景が idle_minutes 以内に動いていたら走らない（OpenCode の手順の合間は処理中 0 になる。そこへ 8 本を流し込むと次の要求が待たされる）
        return "skip"
    if a["model"] in st["loaded"]:
        return "run"
    return "load" if a["swap_when_idle"] else "skip"


def should_yield(st: dict | None, started_now: float) -> bool:
    """新しい塊を送る前の確認: 前景が動いている・走り始めより新しい前景が来た・status が読めない → 譲る。"""
    if st is None or st["active_requests"] > 0:
        return True
    last = st["last_foreground_at"]
    return last is not None and last > started_now


def _candidates(limit: int) -> list[dict]:
    """取り出しが済んでいない記事（新しい順）。まだ書いていない印（いま取り出したばかり）・まだ DB に無い新着を重ねてから選ぶ。"""
    from qnapnewshub import store

    with news_db.session() as db:
        coord = writer.get()
        rows = db.scalars(select(NewsItem).where(NewsItem.extract_v == 0, NewsItem.kind != "event").order_by(NewsItem.published_at.desc()).limit(limit + len(_gave_up) + 200))
        eff = [coord.effective(r) for r in rows]
        pend = [p for p in coord.pending_items() if p.kind != "event" and not (p.extract_v or 0)]
        merged = sorted([*[r for r in eff if not (r.extract_v or 0)], *pend], key=lambda r: prep.utc_n(r.published_at), reverse=True)
        seen: set[int] = set()
        out = []
        for r in merged:
            if r.id is None or r.id in _gave_up or r.id in seen:
                continue
            seen.add(r.id)
            out.append(store.item_dict(r))
        return out[:limit]


def waiting() -> int:
    """診断用: 取り出しが済んでいない記事の数。"""
    from sqlalchemy import func

    with news_db.session() as db:
        return int(db.scalar(select(func.count(NewsItem.id)).where(NewsItem.extract_v == 0, NewsItem.kind != "event")) or 0)


async def _extract_part(a: dict, part: list[dict], res: dict) -> None:
    """1 塊（2 記事）: 取り出しだけ・思考オフで 1 回、合格しない記事だけ strict で 1 回やり直す。"""
    model = f"{llm.GATEWAY_PREFIX}{a['model']}"
    pending = part
    for attempt in range(2):
        prompt = prep.build_prompt(pending, strict=attempt > 0, extract_only=True)
        messages = [{"role": "system", "content": prep.SYSTEM}, {"role": "user", "content": prompt}]
        text = await llm.analysis_complete(a["model"], messages, max_tokens=max(2000, min(12000, prep.TOKENS_PER_ITEM * len(pending))), thinking=a["thinking"])
        res["calls"] += 1
        llm.count_extra("analysis_calls")
        got = prep._parse_or_empty(text, len(pending), [prep.source_text(i) for i in pending], True)
        good = {n: rec for n, rec in got.items() if rec["extract"] is not None}
        llm.note_quality(model, ja_ok=0, ja_total=0, batch_ok=len(good) * 2 >= len(pending))
        if good:
            n_done = await asyncio.to_thread(prep._apply_extract_only, [i["id"] for i in pending], good, model)
            res["done"] += n_done
            llm.count_extra("analysis_done", n_done)
            for n in good:
                funnel.note("extracted", pending[n - 1].get("source_key", ""), 1)
        pending = [item for n, item in enumerate(pending, 1) if n not in good]
        if not pending:
            return
    if len(_gave_up) >= GAVE_UP_MAX:
        _gave_up.clear()
    _gave_up.update(i["id"] for i in pending)
    res["failed"] += len(pending)


@loadlog.timed("analysis")
async def run() -> dict:
    """1 回の仕事。{"state": off|busy|skipped|loadfail|idle|done|yielded, "done", "calls", "failed", "loaded"}。条件に合わなければ何もしない。"""
    cfg = settings.load()["llm"]
    res = {"state": "off", "done": 0, "calls": 0, "failed": 0, "loaded": False, "yielded": False}
    if not prep.analysis_active(cfg) or rest.blocks_analysis() or writer.get().memory_full():
        return res
    if _running[0]:
        return {**res, "state": "busy"}
    _running[0] = True
    try:
        res = await _run(cfg["analysis"], res)
    finally:
        _running[0] = False
        LAST.clear()
        LAST.update(res, at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    return res


async def _run(a: dict, res: dict) -> dict:
    st = await llm.gateway_status()
    action = decide(a, st)
    if action == "skip":
        llm.count_extra("analysis_skip")
        return {**res, "state": "skipped"}
    todo = await asyncio.to_thread(_candidates, a["max_per_run"])
    if not todo:
        return {**res, "state": "idle"}
    if action == "load":
        if not await llm.gateway_load(a["model"]):
            llm.count_extra("analysis_skip")
            return {**res, "state": "loadfail"}
        res["loaded"] = True
        llm.count_extra("analysis_loaded")
        st = await llm.gateway_status()      # 載せている間に前景が来ていないかを見直す
        if decide(a, st) != "run":
            llm.count_extra("analysis_skip")
            return {**res, "state": "skipped"}
    started_now = st["now"]
    await prep.attach_leads(todo, a["lead_chars"])      # 取り出しは本文をほぼ全部（D1 の実測: 頭 1500 字だと記事の後半の物を拾えない）
    llm.count_extra("analysis_runs")
    sem = asyncio.Semaphore(a["parallel"])
    stop = asyncio.Event()
    fails = [0]

    async def one(part: list[dict]) -> None:
        async with sem:
            if stop.is_set():
                return
            if rest.blocks_analysis() or should_yield(await llm.gateway_status(), started_now):      # 送る直前に毎回見る。送り済みの分は待つ
                if not res["yielded"]:
                    res["yielded"] = True
                    llm.count_extra("analysis_yield")
                stop.set()
                return
            try:
                await _extract_part(a, part, res)
                fails[0] = 0
            except llm.LlmNotAllowed as exc:
                logger.info("分析の取り出しをやめます: %s", exc)
                stop.set()
            except llm.LlmUnavailable as exc:
                fails[0] += 1
                logger.info("分析の取り出しの 1 回が失敗しました（%s）", exc)
                if fails[0] >= MAX_FAILS_IN_ROW:
                    stop.set()

    size = a["batch"]
    await asyncio.gather(*(one(todo[i:i + size]) for i in range(0, len(todo), size)))
    res["state"] = "yielded" if res["yielded"] else "done"
    return res


async def loop() -> None:
    """起動の少し後から INTERVAL_SECONDS ごとに run を呼ぶ。テストでは動かさない（NEWSHUB_AUTO=0）。"""
    await asyncio.sleep(FIRST_DELAY_SECONDS)
    while True:
        try:
            info = await run()
            if info["state"] not in ("off", "busy", "skipped", "idle"):
                logger.info("分析の取り出し: %s（取り出せた %s 件・呼び出し %s 回・失敗 %s 件%s）", info["state"], info["done"], info["calls"], info["failed"], "・モデルを載せ替えた" if info["loaded"] else "")
        except Exception:  # noqa: BLE001 - 1 回の失敗で見張りを止めない
            logger.exception("分析の取り出しに失敗しました")
        await asyncio.sleep(INTERVAL_SECONDS)
