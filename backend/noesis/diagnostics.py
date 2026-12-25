"""診断（ARCHITECTURE 9.5）。GET /api/v1/diagnostics・自己点検・診断の束・ホームの一行の知らせの元。

- 管理者だけ（router 側）。鍵・トークン・パスワード・URL の秘密の部分（問い合わせ・利用者情報）は出さない（redact_url・logbuf.redact）。
- 数値はメモリ（metrics）から。DB へは読みに行くだけで、診断が書き込みを起こさない。
"""
from __future__ import annotations

import logging
import re
import shutil
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

from sqlalchemy import case, func, select, text

from noesis import timeutil
from noesis import backup, board_view, analysis, connectors, filecache, jobs, loadlog, memtrim, funnel as funnel_mod, auto_resolve, bodies as bodies_mod, kg_job, searchindex, channels, entities as entities_mod, events as events_mod, fetchlog, llm, llm_models, logbuf, metrics, polling, prep, rcache, rest, retention, service, settings, sourcemgr, sources, store, translate as translate_mod, translate_flow, updater, writer
from noesis import db as news_db
from noesis.config import data_dir
from noesis.db import NewsBody, NewsFetchLog, NewsItem

logger = logging.getLogger("noesis.diagnostics")

FAIL_STREAK = 3
STALE_DAYS = 7
MIN_WATCH_DAYS = 3      # 「新着なし」と言うには、少なくともこの日数は観測してから（追加した日・週末に空の取得先を、止まったと言わない）
MIN_FREE_BYTES = 1 << 30
RSS_TARGET = 1024 * 1024 * 1024   # 利用者の決定（2026-11-29）: 512MB から、まず 1GB に上げる
_UTC = timezone.utc
_REASONS = (("robots", re.compile(r"robots", re.I)), ("timeout", re.compile(r"時間|timeout|timed out", re.I)), ("http", re.compile(r"HTTP|40\d|50\d|429", re.I)),
            ("xml", re.compile(r"xml|parse|解析|形", re.I)))
_notice_cache: dict = {"at": 0.0, "value": None}


def redact_url(value: str) -> str:
    """URL から、利用者情報・問い合わせ・断片を落とす（秘密が URL に入っていることがある）。"""
    try:
        p = urlsplit(value)
    except ValueError:
        return "（読めない URL）"
    if not p.scheme or not p.hostname:
        return value[:80]
    port = f":{p.port}" if p.port else ""
    return f"{p.scheme}://{p.hostname}{port}{p.path}" + ("?…" if p.query else "")


def redact_key(key: str) -> str:
    head, _, rest_ = key.partition(":")
    return f"{head}:{redact_url(rest_)}" if rest_.startswith("http") else key[:120]


def reason_of(error: str) -> str:
    for name, rx in _REASONS:
        if rx.search(error or ""):
            return name
    return "other" if error else ""


_iso = timeutil.iso


def _size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


# ---- 区分 ----

def fetch_section(db) -> dict:
    cfg = sources.load_config()
    stats = fetchlog.summary(db)
    default_min = channels.load()["interval_minutes"]
    mem = {s["source_key"]: s for s in service.status()["sources"]}
    since = datetime.now(_UTC) - timedelta(days=STALE_DAYS)
    since_n = since.replace(tzinfo=None)
    # 取得の履歴は 1 回の走査で数える: 新着の数・実際に取りに行った回（見送りを除く）・予算で見送った回・最初に記録のある時刻（観測の長さ）。「新着なし」は、十分に観測してから言う
    news, runs, budget_skips, first_at = {}, {}, {}, {}
    log = NewsFetchLog
    for k, new, taken, skips, first in db.execute(select(log.source_key, func.sum(log.new), func.sum(case((log.skipped == "", 1), else_=0)),
                                                         func.sum(case((log.skipped.like("%予算%"), 1), else_=0)), func.min(log.at)).where(log.at >= since_n).group_by(log.source_key)):
        news[k], runs[k], budget_skips[k], first_at[k] = int(new or 0), int(taken or 0), int(skips or 0), first
    streaks = _streaks(db)
    rows, stalled, blocked, hits, conds = [], 0, 0, 0, 0
    for e in sourcemgr.entries(cfg):
        if not e["enabled"] or sources.covered_by_release(cfg, e["key"]):      # 取っていないもの（止め・Release の取得と同じ物の Atom）は数えない
            continue
        st, live = stats.get(e["key"]) or {}, mem.get(e["key"]) or {}
        snap = polling.snapshot(e["key"], float(e["interval"] or default_min), e["fixed"])
        every = snap["interval"] * 60      # いまの間隔（自動で伸びていれば、その値。伸びた分を「止まった」と見なさない）
        hits += snap["hits"]
        conds += snap["conditional"]
        last_ok = st.get("last_ok_at") or live.get("ok_at") or ""
        error = st.get("last_error") or live.get("error") or ""
        problems, budget_problems = [], []
        streak = streaks.get(e["key"], 0)
        skipped_by_budget = budget_skips.get(e["key"], 0)
        if streak >= FAIL_STREAK:
            problems.append(f"失敗が {streak} 回続いています")
        first = first_at.get(e["key"])
        watched_days = ((datetime.now(_UTC).replace(tzinfo=None) - first).total_seconds() / 86400) if first else 0
        if news.get(e["key"], 0) == 0 and not streak:
            if skipped_by_budget:      # 予算で見送った回がある: 新着が無いのは、取りに行けなかったから（取得先の不具合ではない）
                budget_problems.append(f"予算の上限で {skipped_by_budget} 回見送ったため、{STALE_DAYS} 日新着が取れていません（予算を上げるか、取得先を減らしてください）")
            elif runs.get(e["key"], 0) >= 3 and watched_days >= MIN_WATCH_DAYS:      # 観測し始めたばかり（追加した日）は、新着が無くても止まったとは言わない
                problems.append(f"{STALE_DAYS} 日新着がありません")
        if last_ok:
            try:
                age = (datetime.now(_UTC) - datetime.strptime(last_ok, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=_UTC)).total_seconds()
                if age > max(every * 6, 6 * 3600):
                    (budget_problems if skipped_by_budget else problems).append("最後に成功してからだいぶ経っています" + ("（予算で見送ったため）" if skipped_by_budget else ""))
            except ValueError:
                pass
        stalled += bool(problems)
        blocked += bool(budget_problems) and not problems
        rows.append({"key": redact_key(e["key"]), "name": e["name"], "kind": e["kind"], "ok": st.get("last_ok", live.get("ok")), "reason": reason_of(error),
                     "error": logbuf.redact(error)[:160], "last_ok_at": last_ok, "last_at": st.get("last_at") or live.get("at", ""), "interval_min": snap["interval"], "interval_auto": snap["auto"], "backoff": snap["backoff"], "hit_rate": snap["hit_rate"], "hits_304": snap["hits"],
                     "conditional": snap["conditional"],
                     "new_7d": news.get(e["key"], 0), "fail_streak": streak, "stalled": bool(problems), "problems": problems,
                     "budget_blocked": bool(budget_problems) and not problems, "budget_problems": budget_problems, "budget_skips_7d": skipped_by_budget,
                     "fix": "取得先の管理で URL を確かめるか、無効にしてください" if problems else ("設定の connector で 1 日の予算を上げてください" if budget_problems else "")})
    rows.sort(key=lambda r: (not r["stalled"], not r["budget_blocked"], r["name"]))
    return {"total": len(rows), "stalled": stalled, "budget_blocked": blocked, "hit_rate": round(hits * 100 / conds) if conds else None, "hits_304": hits, "conditional": conds,
            "backoff": sum(1 for r in rows if r["backoff"]), "sources": rows[:300]}


def _streaks(db) -> dict[str, int]:
    """ソースごとの、いまの失敗の連続回数（最新から数える）。"""
    log = NewsFetchLog
    out: dict[str, int] = {}
    seen: set[str] = set()
    for key, ok in db.execute(select(log.source_key, log.ok).order_by(log.id.desc()).limit(20000)):
        if key in seen:
            continue
        if ok:
            seen.add(key)
        else:
            out[key] = out.get(key, 0) + 1
    return out


def analysis_diag(cfg: dict) -> dict:
    """分析用の取り出し（analysis.py）。働く設定か・今日の回数（走った・見送った・譲った・載せ替えた・呼び出し・取り出せた記事）・待っている記事の数・直近の回の結果。"""
    a = cfg["analysis"]
    return {"enabled": a["enabled"], "active": prep.analysis_active(cfg), "model": a["model"], "waiting": analysis.waiting(), "body_use": analysis.body_use(),
            **{k: llm.extra_today(f"analysis_{k}") for k in ("runs", "skip", "yield", "loaded", "calls", "done")},
            "relation_pass": a["relation_pass"], "verify": a["verify"], "verify_add": a["verify_add"],      # 塊ごとの呼び出し数と時間（ミリ秒の合計）。①取り出し・②関係を重く見た取り出し・③全文の判定
            **{k: llm.extra_today(f"analysis_{k}") for k in ("calls1", "calls2", "calls3", "ms1", "ms2", "ms3", "verdict_yes", "verdict_partial", "verdict_no", "rel_added", "verify_fail", "rel_fail")},
            "last": dict(analysis.LAST)}


def llm_section(db, brief: bool = False) -> dict:
    cfg = settings.load()["llm"]
    st = llm.stats(cfg["daily_limit"], cfg["minute_limit"])
    models = []
    for name, row in sorted(llm.MODEL_STATS.items()):
        total = row["ok"] + row["fail"]
        models.append({"model": name, "ok": row["ok"], "fail": row["fail"], "success_pct": round(row["ok"] * 100 / total) if total else None,
                       "rate_limited": row["rate_limited"], "avg_ms": int(row["ms_total"] / total) if total else 0,
                       "ja_pct": round(row["ja_ok"] * 100 / row["ja_total"]) if row["ja_total"] else None, "quality_fail": row.get("quality_fail", 0), "truncated": row.get("truncated", 0),
                       "paid": not llm_models.is_free(name), "provider": "gateway" if llm.is_gateway(name) else "openrouter", "last_ok_at": row.get("last_ok", "")})
    since = (datetime.now(_UTC) - timedelta(days=prep.RETRY_WINDOW_DAYS)).replace(tzinfo=None)
    head = {"day": st["day"], "calls": st["calls"], "total": st["total"], "daily_limit": st["daily_limit"], "minute_limit": st["minute_limit"], "failed": st["failed"],
            "last_error": logbuf.redact(st["last_error"]), "key_set": st["key_set"], "models": models, "rate_limited": sum(m["rate_limited"] for m in models),
            "prep_enabled": cfg["prep_enabled"], "prep_model": cfg["prep_model"],
            "gateway": {"enabled": cfg["gateway"]["enabled"], "base_set": bool(cfg["gateway"]["base_url"]), "key_set": st["gateway_key_set"], "calls": st["gateway_calls"],
                        "model": cfg["gateway"]["model"], "batch": cfg["gateway"]["batch"]}}

    def unprocessed() -> int:
        # 診断を開くたびに記事の表を数え直さない（DB の版・60 秒で作り直す）。まだ書いていない分は下で足す
        n = rcache.memo("diag_waiting", (since.strftime("%Y-%m-%d %H"),), lambda: int(db.scalar(select(func.count(NewsItem.id)).where(
            NewsItem.prep_tries < prep.MAX_TRIES, NewsItem.kind != "event", NewsItem.published_at >= since)) or 0), ttl=60)
        return int(n + sum(1 for p in writer.get().pending_items() if (p.prep_tries or 0) < prep.MAX_TRIES and p.kind != "event"))

    if brief:      # 知らせ（problems）が読む分だけ。未処理の数は、鍵もゲートウェイも無いときの知らせにしか使わない
        stuck = cfg["prep_enabled"] and not st["key_set"] and not cfg["gateway"]["enabled"]
        return {**head, "unprocessed": unprocessed() if stuck else 0, "chain": llm_models.status(), "cards": kg_job.diag(db)}
    extract_waiting = rcache.memo("diag_extract_waiting", (since.strftime("%Y-%m-%d %H"),), lambda: int(db.scalar(select(func.count(NewsItem.id)).where(
        NewsItem.prep_tries >= prep.PREP_DONE, NewsItem.extract_v == 0, NewsItem.kind != "event", NewsItem.published_at >= since)) or 0), ttl=60)
    return {**head, "unprocessed": unprocessed(),
            # 用途ごとの今日の使い方（割り当て・使った回数・予備から借りた数・夜の後回しに使える残り）と、モデルの順番の今の状態・要素の取り出しの件数
            "quota": st["quota"], "spare_used": st["spare_used"], "leftover": st["leftover"], "night_from": st["night_from"],
            "chain": llm_models.status(), "daily_models": llm_models.load_daily(), "extract_enabled": cfg["extract_enabled"],
            "analysis": analysis_diag(cfg),
            "knowledge": entities_mod.summary(db), "cards": kg_job.diag(db), "resolve": auto_resolve.diag(db), "extract_waiting": int(extract_waiting), "events": events_mod.diag(db)}


def translate_section(db) -> dict:
    """軽い翻訳（translate.py）: エンジン・モデルの有無・保存した件数・今日の件数・時間・キャッシュの当たり・検査で落ちた率・落ちた理由。読むだけ。"""
    cfg = settings.load()["translate"]
    st = translate_mod.stats()
    return {"engine": cfg["engine"], "installed": translate_mod.installed(), "loaded": translate_mod.engine_loaded(), "threads": cfg["threads"], "batch": cfg["batch"], "beam": cfg["beam"],
            "cpu_isa": cfg["cpu_isa"], "counts": translate_mod.counts(db), "llm_state": translate_flow.llm_state(db, cfg), "body_per_day": cfg["body_per_day"],
            "run": {k: st[k] for k in ("units", "cache_hits", "cache_hit_pct", "checked", "failed", "fail_pct", "reasons", "chars", "seconds", "chars_per_sec", "items", "ondemand",
                                       "load_ms", "load_error", "last_at", "recent")},
            "download": translate_mod.download_state()}


def db_free_pct() -> float | None:
    """news.sqlite3 の空きページの割合（%）。VACUUM で縮められる量の目安（読むだけ・失敗は None）。"""
    try:
        with news_db.session() as db:
            free = db.connection().exec_driver_sql("PRAGMA freelist_count").scalar() or 0
            total = db.connection().exec_driver_sql("PRAGMA page_count").scalar() or 0
        return round(free * 100 / total, 1) if total else 0.0
    except Exception:  # noqa: BLE001
        return None


def storage_section() -> dict:
    coord = writer.get()
    io = metrics.read_io()
    cfg = coord.config()
    ws = coord.status()
    nxt = ws["next_flush_at"]
    path = news_db.path()
    free = shutil.disk_usage(data_dir())
    st = rest.state()
    app_rest = [w for w in coord.rest_writes if not w["user"]]
    return {"io": {k: io.get(k, 0) for k in ("rchar", "wchar", "read_bytes", "write_bytes", "syscw")}, "series": metrics.series(),
            "last_flush": {**coord.last_flush_info} if coord.last_flush_info else None, "last_flush_at": _iso(coord.last_flush_at), "next_flush_at": nxt,
            "flush_minutes": cfg["flush_seconds"] // 60, "limits": {"items": cfg["max_items"], "mb": cfg["max_bytes"] // (1024 * 1024)},
            "unsaved": {**coord.counts(), "estimated_bytes": ws["unsaved"]["bytes"], "oldest_seconds": ws["unsaved"]["oldest_seconds"]}, "filecache": filecache.stats(), "flush_failures": coord.failures, "flush_usual_ms": coord.usual_flush_ms(), "last_error": logbuf.redact(coord.last_error),
            "files": {"db": _size(path), "wal": _size(Path(str(path) + "-wal")), "auth_db": _size(data_dir() / "auth.sqlite3"),
                      "auth_wal": _size(data_dir() / "auth.sqlite3-wal")},
            "disk": {"free": free.free, "total": free.total}, "db_free_pct": db_free_pct(), "rest": st, "rest_writes": list(coord.rest_writes)[-30:],
            "rest_app_writes": len(app_rest), "writes_by_name": dict(coord.writes.most_common(20)), "flush_history": list(coord.flush_history)[-10:],
            "daily": metrics.daily_history()}


def search_section(db) -> dict:
    """検索の索引・本文の取り出し・保存の圧縮の状態（読むだけ）。"""
    conn = db.connection()
    prog = searchindex.progress(conn)
    have = searchindex.has_index(conn)
    n_items = db.scalar(select(func.count(NewsItem.id))) or 0
    info = bodies_mod.stats(db)
    return {"index": {"available": have, "building": prog["building"], "cursor": prog["cursor"], "hi": prog["hi"], "articles": int(n_items),
                      **({"docs": searchindex.counts(conn)} if have else {})},
            "body": info, "compress_years": settings.load()["storage"]["compress_years"], "retention": retention.status(db)}


def link_section(db) -> dict:
    """つないだ ControlDeck（DESIGN 3 章）: 相手・最後に来た時刻・借りている仕事・期限切れ・受け取った鍵の名前（値は出さない）。読むだけ。"""
    from noesis import changes, link
    from noesis.db import Artifact, ResearchRecord

    peers = [p for p in link.list_peers() if not p["revoked"]]
    seen = max((p["last_seen_at"] for p in peers), default="")
    from noesis import rcache      # retrieval_cache: 検索の道具のキャッシュ（hit・miss・件数・バイト数。miss ばかりなら DB が頻繁に変わっている）

    return {"peers": [{"id": p["id"], "name": p["name"], "last_seen_at": p["last_seen_at"], "sensitivities": p.get("sensitivities", ["public"])} for p in peers], "last_seen_at": seen,
            "retrieval_cache": rcache.snapshot(), "jobs": jobs.summary(db),
            "secrets": [{"name": x["name"], "received_at": x["received_at"]} for x in link.list_secrets()], "change_seq": changes.latest_seq(db),
            "artifacts": int(db.scalar(select(func.count()).select_from(Artifact)) or 0), "research": int(db.scalar(select(func.count()).select_from(ResearchRecord)) or 0)}


def connector_section(db) -> dict:
    """connector（収集の枠組み。v0.7）: 入の数・予算で止まったもの・最後の失敗・未確認なのに入のもの・文書の段の数。読むだけ。"""
    from noesis import docstore

    out = connectors.diagnostics()
    out["tiers"] = docstore.tier_counts(db)
    return out


def funnel_section() -> dict:
    """収集の漏斗（funnel.py）: 今日・7 日の段ごとの件数と落とした理由・connector ごと・取得先ごと（上位）。メモリだけを読む。"""
    sm = funnel_mod.summary()
    sm["line"] = funnel_mod.one_line(sm)
    sm["no_new"] = funnel_mod.flag_no_new(sm)
    from noesis import politeness

    sm["hosts"] = politeness.snapshot(20)      # ホストごとの今の間隔・応答時間・退いた回数（再起動で初期値に戻る）
    return sm


def peer_section() -> dict:
    """追う側（follower）の要約（つないでいなければ paired: false だけ）。相手の負荷そのものは /peer/load。"""
    from noesis import peer

    st = peer.public_status()
    return {**{k: st[k] for k in ("paired", "enabled", "name", "last_ok", "last_attempt", "last_error", "lag", "fetch_paused", "stop_own_fetch", "attention")}, "replication": st["replication"]}


def qnap_section() -> dict:
    """QNAP の機械（QnapAssistant。qnap_machine.py）の要約。つないでいなければ paired: false だけ。負荷そのものは /qnap/load。"""
    from noesis import qnap_machine

    st = qnap_machine.public_status()
    return {k: st[k] for k in ("paired", "enabled", "name", "qnap_version", "last_ok", "last_attempt", "last_error")}


SLOW_FLUSH_MS = 20_000      # 保存 1 回のふだんの時間（最近の中央値）がこれ以上なら知らせる


def problems(section: dict) -> list[dict]:
    """自動の判定（level: error / warn）。ホームの一行の知らせもここから。"""
    out: list[dict] = []
    f, l, s, m = section["fetch"], section["llm"], section["storage"], section["machine"]
    if f["stalled"]:
        out.append({"area": "fetch", "level": "warn", "text": f"取得が止まった可能性のある取得先が {f['stalled']} 件あります"})
    if f.get("budget_blocked"):
        out.append({"area": "fetch", "level": "warn", "text": f"1 日の予算の上限で見送ったため、新着が取れていない取得先が {f['budget_blocked']} 件あります（取得先の不具合ではありません。設定の connector で予算を上げてください）"})
    if l["prep_enabled"] and not l["key_set"] and not l["gateway"]["enabled"] and l["unprocessed"]:
        out.append({"area": "llm", "level": "warn", "text": "OpenRouter の鍵が未設定のため、下ごしらえが進みません"})
    if l["gateway"]["enabled"] and l["chain"].get("gateway_down_in_seconds") is not None:
        out.append({"area": "llm", "level": "warn", "text": f"ControlDeck のゲートウェイにつながらないため、あと約 {l['chain']['gateway_down_in_seconds'] // 60 + 1} 分は OpenRouter を使います"})
    if l["total"] >= l["daily_limit"]:
        out.append({"area": "llm", "level": "warn", "text": "LLM の 1 日の回数の上限に達しました"})
    for mod in l["models"]:
        if mod["paid"] and mod["ok"] + mod["fail"] > 0:
            out.append({"area": "llm", "level": "warn", "text": f"有料のモデル（{mod['model']}）を使っています。OpenRouter の残高が減ります"})
        if mod["success_pct"] is not None and mod["ok"] + mod["fail"] >= 5 and mod["success_pct"] < 50:
            out.append({"area": "llm", "level": "warn", "text": f"{mod['model']} の成功率が {mod['success_pct']}% です。別のモデルへの切り替えを検討してください"})
    cd = l.get("cards") or {}
    last = cd.get("last") or {}
    if last.get("error"):
        out.append({"area": "llm", "level": "warn", "text": f"知識カードの概要を作れませんでした（{last['error'][:80]}）。次の夜の回でやり直します"})
    elif last.get("failed") and last["failed"] >= max(3, last.get("todo", 0) // 2):
        out.append({"area": "llm", "level": "warn", "text": f"知識カードの返事が検査に落ちた物が {last['failed']} 件あります（同じ材料では {cd['max_tries']} 回で諦めます）"})
    tr = section.get("translate") or {}
    if tr.get("run", {}).get("load_error"):
        out.append({"area": "translate", "level": "warn", "text": f"翻訳のモデルを読み込めません（{tr['run']['load_error']}）"})
    if (tr.get("run", {}).get("checked") or 0) >= 50 and (tr["run"].get("fail_pct") or 0) > 30:
        out.append({"area": "translate", "level": "warn", "text": f"翻訳の検査で落ちる文が {tr['run']['fail_pct']}% あります（落ちた文は原文のまま残しています）"})
    if s["rest_app_writes"]:
        out.append({"area": "storage", "level": "error", "text": f"お休み中にアプリが原因の書き込みがありました（{s['rest_app_writes']} 回）"})
    if s["disk"]["free"] < MIN_FREE_BYTES:
        out.append({"area": "storage", "level": "error", "text": "ディスクの空きが 1GB を切りました"})
    lk = section.get("link") or {}
    if lk.get("jobs", {}).get("expired"):
        out.append({"area": "link", "level": "warn", "text": f"ControlDeck が借りた仕事の期限が切れています（{lk['jobs']['expired']} 件。次に借りるとき列に戻ります）"})
    if lk.get("jobs", {}).get("dead"):
        out.append({"area": "link", "level": "warn", "text": f"終わらなかった仕事が {lk['jobs']['dead']} 件あります（試行の上限）"})
    if s["flush_usual_ms"] >= SLOW_FLUSH_MS:      # 2026-12-25: QNAP の 1 回が平均 66 秒になっていたのに、誰も気づけなかった
        out.append({"area": "storage", "level": "warn", "text": f"保存 1 回に {s['flush_usual_ms'] // 1000} 秒かかっています（ふだんは数秒）。負荷の画面の「仕事」と「遅い問い合わせ」で、重い所を確かめてください"})
    if s["flush_failures"]:
        out.append({"area": "storage", "level": "error", "text": "まとめ書きに失敗しています（メモリに残しています）"})
    se = section.get("search") or {}
    if se.get("index", {}).get("building"):
        out.append({"area": "search", "level": "warn", "text": "検索の索引を作り直しています（終わるまで、新しい検索の一部は遅くなります）"})
    bd = se.get("body") or {}
    if bd.get("enabled") and bd.get("ok", 0) + bd.get("failed", 0) >= 20 and bd.get("ok", 0) * 10 < bd.get("failed", 0):
        out.append({"area": "search", "level": "warn", "text": "本文の取り出しが取れない記事ばかりです（取得先の許可・制限を確かめてください）"})
    up = section.get("update") or {}
    if up.get("last") and not up["last"]["ok"] and not up["last"].get("superseded"):
        out.append({"area": "update", "level": "warn", "text": up["last"]["message"]})
    ah = (up.get("auto") or {}).get("held")
    if ah:
        out.append({"area": "update", "level": "warn", "text": f"自動更新を保留にしています（{ah['version']}）: {ah['reason']}。いまの版で動いています。入れ直さないので、直ったら「更新する」で手動で入れてください"})
    st = (up.get("auto") or {}).get("stalled")
    if st and st.get("alert") and not ah:
        out.append({"area": "update", "level": "warn", "text": st["line"]})
    cn = section.get("connectors") or {}
    for stop in cn.get("budget_stops", []):
        out.append({"area": "connectors", "level": "warn", "text": f"{stop['label']}: {stop['reason']}"})
    for bad in cn.get("failing", []):
        out.append({"area": "connectors", "level": "warn", "text": f"{bad['label']} の取得に失敗しました（{bad['error'][:80]}）"})
    for unc in cn.get("unconfirmed_on", []):
        out.append({"area": "connectors", "level": "warn", "text": f"{unc['label']} は利用条件が未確認のまま入になっています"})
    for bad in (section.get("funnel") or {}).get("no_new", []):
        out.append({"area": "funnel", "level": "warn", "text": f"{bad['id']} は {bad['days']} 日で {bad['found']} 件見つけましたが、新しく保存した物が 0 件です（効果が無ければ切ってください）"})
    if m.get("over_seconds", 0) >= memtrim.OVER_SECONDS:
        out.append({"area": "machine", "level": "warn", "text": f"匿名メモリ（RssAnon）が目標の {memtrim.OVER_FACTOR} 倍（{RSS_TARGET * memtrim.OVER_FACTOR // (1024 * 1024)}MB）を {m['over_seconds'] // 60} 分超えています（arena {m.get('arenas', 0)} 領域・スレッド {m.get('threads', 0)}。MALLOC_ARENA_MAX が効いているか確かめてください）"})
    if m["rss"] > RSS_TARGET:
        out.append({"area": "machine", "level": "warn", "text": f"常駐のメモリが目標の {RSS_TARGET // (1024 * 1024)}MB を超えています"})
    so = section.get("sources") or {}
    for b in so.get("blocked", []):      # 同期が持ってきた「取得先が大きく減る」文書。止めて残してある（設定 → 診断で確かめて当てる／捨てる）
        out.append({"area": "sources", "level": "warn", "text": f"取得先が大きく減る変更を止めました（{b['name']}: {b['reason']}）。確かめて、当てるか捨ててください"})
    if so.get("dropped"):
        out.append({"area": "sources", "level": "warn", "text": f"取得先の数が急に減っています（最大 {so['peak']} 件 → いま {so['count']} 件）。設定の取り違えか同期の上書きかもしれません"})
    p = section.get("peer") or {}
    if p.get("attention"):      # 自分で直せない（自動の再試行が続けて失敗・ディスクの空き・別の組）ときだけ。何が起きたか・どうなるかを 1 行で
        out.append({"area": "peer", "level": "warn", "text": f"正本の Noesis の写しを取り込めません: {p['attention'][:110]}"})
    ob = (p.get("replication") or {}).get("outbox") or {}
    if ob.get("failed"):      # 正本が断った操作（消えた記事への操作・権限の無い操作）。捨てずに残してある
        out.append({"area": "peer", "level": "warn", "text": f"正本へ送れなかった操作が {ob['failed']} 件あります（捨てずに残しています。設定 → 同期で確かめて消せます）"})
    for line in ((p.get("replication") or {}).get("switch") or {}).get("attention", []):      # 自動の昇格・切り替え・突き合わせの結果の知らせ（段 R3）
        out.append({"area": "peer", "level": "warn", "text": line})
    if p.get("enabled") and p.get("last_error"):
        out.append({"area": "peer", "level": "warn", "text": f"相手の Noesis との同期に失敗しています（{p['last_error'][:80]}）"})
    q = section.get("qnap") or {}
    if q.get("enabled") and q.get("last_error"):
        out.append({"area": "qnap", "level": "warn", "text": f"QNAP の機械との同期に失敗しています（{q['last_error'][:80]}）"})
    out.extend(backup.problems(section["backup"]) if section.get("backup") else [])
    out.extend(board_view.problems())      # 掲示板: 人の答えが要る質問・期限切れ・隔離（読むだけ）
    return out


SOURCE_DROP_RATIO, SOURCE_DROP_COUNT = 0.5, 50      # 直近の最大から、半分以下・または 50 件以上減ったら要対応


def sources_section(db=None) -> dict:
    """取得先の数の推移（1 日 1 回の要約に積んだ数）と、いまの数。止めた置き換え（config_guard）も載せる。"""
    from noesis import config_guard

    now = config_guard.item_count("sources", sources.load_config())
    hist = [{"day": r["day"], "count": r["sources"]} for r in metrics.daily_history() if isinstance(r.get("sources"), int) and r["sources"] > 0]
    seen = 0      # 直近 14 日に実際に取りに行った取得先の数（日々の要約が無い間も、減ったことが分かる）
    if db is not None:
        since = (datetime.now(_UTC) - timedelta(days=14)).replace(tzinfo=None)
        seen = sum(1 for (k,) in db.execute(select(NewsFetchLog.source_key).where(NewsFetchLog.at >= since).distinct()) if k.split(":", 1)[0] in ("rss", "pages", "github", "codeberg", "reddit", "discourse"))
    peak = max([h["count"] for h in hist] + [now, seen])
    dropped = peak - now >= SOURCE_DROP_COUNT or (peak >= 4 and now <= peak * SOURCE_DROP_RATIO and peak - now >= config_guard.HALF_AND_AT_LEAST)
    return {"count": now, "peak": peak, "seen_14d": seen, "dropped": dropped, "history": hist[-14:], "blocked": config_guard.summary()}


def build(db) -> dict:
    section = {"generated_at": _iso(datetime.now(_UTC)), "fetch": fetch_section(db), "llm": llm_section(db), "storage": storage_section(), "machine": metrics.machine(), "update": updater.summary(), "search": search_section(db), "link": link_section(db), "connectors": connector_section(db), "translate": translate_section(db), "funnel": funnel_section(), "load": loadlog.brief(), "peer": peer_section(), "qnap": qnap_section(), "sources": sources_section(db), "backup": backup.diagnostics_section()}
    section["problems"] = problems(section)
    return section


def notice_section(db) -> dict:
    """知らせ（problems）が読む分だけの診断。画面の上の一行は全部の画面が定期的に呼ぶので、診断の画面の数字（索引の件数・保存の段・文書の段・知識の件数など）は数えない。
    problems が読む項目を増やしたら、ここにも足す（tests/test_diag_notice.py が build との一致を確かめる）。"""
    coord = writer.get()
    body = bodies_mod.config()
    ok, failed = (db.scalar(select(func.count()).select_from(NewsBody).where(NewsBody.state == n)) or 0 for n in (1, 2))
    return {"fetch": fetch_section(db), "llm": llm_section(db, brief=True),
            "storage": {"rest_app_writes": sum(1 for w in coord.rest_writes if not w["user"]), "disk": {"free": shutil.disk_usage(data_dir()).free}, "flush_failures": coord.failures, "flush_usual_ms": coord.usual_flush_ms()},
            "machine": metrics.machine(), "update": updater.summary(),
            "search": {"index": {"building": searchindex.progress(db.connection())["building"]}, "body": {"enabled": body["enabled"], "ok": int(ok), "failed": int(failed)}},
            "link": {"jobs": jobs.summary(db)}, "connectors": connectors.diagnostics(), "translate": {"run": translate_mod.stats()},
            "funnel": {"no_new": funnel_mod.flag_no_new(funnel_mod.summary())}, "peer": peer_section(), "qnap": qnap_section(), "sources": sources_section(db), "backup": backup.diagnostics_section()}


def forget_notice() -> None:
    """60 秒の覚えを捨てる（要対応を既読にしたとき、印がすぐ消えるように）。"""
    _notice_cache.update(at=0.0, value=None)


def notice(db) -> dict:
    """ホームの上に出す一行（問題のあるときだけ）。60 秒覚える（ホームを開くたびに調べない）。"""
    now = time.monotonic()
    if _notice_cache["value"] is not None and now - _notice_cache["at"] < 60 and _notice_cache.get("key") == str(data_dir()):
        return _notice_cache["value"]
    items = problems(notice_section(db))
    items.sort(key=lambda p: p["level"] != "error")
    value = {"message": items[0]["text"] if items else None, "level": items[0]["level"] if items else None, "count": len(items),
             # 要対応の板（useAttention）が全部の画面で読む。文言・区分・重さだけ（診断の詳細は管理者の /diagnostics）。60 秒の覚えを共有する
             "items": [{"area": p["area"], "level": p["level"], "text": p["text"]} for p in items[:20]]}
    _notice_cache.update(at=now, value=value, key=str(data_dir()))
    return value


# ---- 自己点検 ----

def selfcheck() -> dict:
    """ボタンで: DB の整合・FTS の整合・LLM の鍵・時計。外へは通信しない。読むだけ（書き込みを起こさない）。"""
    checks = []

    def add(name: str, ok: bool, detail: str, fix: str = "") -> None:
        checks.append({"name": name, "ok": ok, "detail": detail, "fix": "" if ok else fix})

    path = news_db.path()
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)
        try:
            res = con.execute("PRAGMA quick_check").fetchall()
            add("DB の整合（PRAGMA quick_check）", res == [("ok",)], "ok" if res == [("ok",)] else "; ".join(str(r[0]) for r in res[:3]),
                "バックアップから戻すか、記事を書き出して作り直してください")
        finally:
            con.close()
    except sqlite3.Error as exc:
        add("DB の整合（PRAGMA quick_check）", False, f"開けません: {type(exc).__name__}", "データの置き場とディスクを確かめてください")
    try:
        with news_db.engine().connect() as conn:
            if not searchindex.has_index(conn):
                add("全文検索（FTS）の整合", True, "FTS5 は使っていません（LIKE で検索します）")
            else:
                n_items = conn.execute(text("SELECT count(*) FROM news_items")).scalar() or 0
                docs = searchindex.counts(conn)
                prog = searchindex.progress(conn)
                if prog["building"]:
                    add("全文検索（FTS）の整合", True, f"索引を作り直し中です（{prog['cursor']}/{prog['hi']}）")
                else:
                    add("全文検索（FTS）の整合", docs["tri"] == n_items and docs["word"] == n_items, f"記事 {n_items} 件・索引 {docs['tri']}（trigram）/ {docs['word']}（英語）件",
                        "索引の作り直しが要ります（診断の「検索の索引」から）")
    except Exception as exc:  # noqa: BLE001
        add("全文検索（FTS）の整合", False, f"確かめられません: {type(exc).__name__}", "DB の整合の結果を先に直してください")
    add("LLM の鍵", llm.key_is_set(), "入っています" if llm.key_is_set() else "未設定です", "設定の AI の欄で OpenRouter の鍵を入れてください")
    newest = None
    try:
        with news_db.session() as db:
            newest = db.scalar(select(func.max(NewsItem.fetched_at)))
    except Exception:  # noqa: BLE001
        pass
    now = datetime.now(_UTC)
    year_ok = now.year >= 2024
    future = False
    if newest is not None:
        future = (newest if newest.tzinfo else newest.replace(tzinfo=_UTC)) > now + timedelta(minutes=5)
    drift = abs((time.time() - metrics.STARTED) - (time.monotonic() - _MONO0))
    add("時計", year_ok and not future and drift < 120,
        f"{now.strftime('%Y-%m-%d %H:%M')} UTC・起動後のずれ {drift:.1f} 秒" + ("・取得の記録が未来の時刻" if future else ""),
        "本体の時計（NTP）を合わせてください")
    return {"at": _iso(now), "ok": all(c["ok"] for c in checks), "checks": checks}


_MONO0 = time.monotonic()


def bundle(db) -> dict:
    """診断の束（不具合の相談用）。秘密を除いた JSON。"""
    from noesis import __version__

    data = build(db)
    data["bundle"] = {"version": __version__, "settings": _safe_settings(), "logs": [{**r, "t": datetime.fromtimestamp(r["t"], _UTC).strftime("%H:%M:%S")} for r in logbuf.recent(200)],
                      "selfcheck": selfcheck()}
    return data


def _safe_settings() -> dict:
    s = settings.load()
    s["llm"] = {k: v for k, v in s["llm"].items() if k != "digest_focus"}      # 利用者が書いた自由記述は出さない
    if s["llm"].get("gateway", {}).get("base_url"):
        s["llm"]["gateway"] = {**s["llm"]["gateway"], "base_url": "（設定あり。家の中のアドレスなので書き出さない）"}
    return s
