"""収集の漏斗（段ごとの件数と、落とした理由）。診断の「収集の漏斗」と、S0（1 週間の測定）の物差し。

2026-11-30 利用者の方針: 収集の段は LLM を使わず、どこで何件落ちたかを数えて、効かない取得先を切る根拠にする（調査 1.4 の表・3.2）。
どの段も今までは数えていなかったので、**数えるだけ**の小さな部品にした（通信も DB の読みもしない。メモリの表を 1 日 1 行ずつ増やすだけ）。

段（STAGES）と、数える場所:
- found     発見: 取得先が返した項目（service._save。connector は conn run_one）。
- dropped   落とした: 理由つき。重複（同じ回の同じ URL・同じ取得先の同じ記事・同じ guid）・すでに保存済み（取り直し＝更新）・予算の上限（connector）。
- saved     保存した: 新しく保存した記事・文書。dup_of の付いた近い重複は理由 near_duplicate を添える（保存はした）。
- metric    数値の点（connector の Metric。found とは別に数える）。
- body_ok / body_fail  本文（bodies.run_once）。失敗は理由つき（bodies.REASONS のキー）。
- prepped / prep_fail  下ごしらえ（prep の要約）。
- extracted 抽出（要素の取り出し）。

**日ごとの流量**であって、同じ記事を追う集団（コホート）ではない（今日の本文は昨日の記事かもしれない）。段どうしの比は、7 日の合計で見る。
保存先は news/connector-state.json と同じ流儀の news/funnel.json（メモリが正。まとめ書きのとき書く）。14 日ぶんだけ持つ。
取得先ごと（source_key）は 1 日 300 件までで、あふれた分は「(その他)」へ入れる（ファイルを太らせない）。
"""
from __future__ import annotations

import json
import logging
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

from qnapnewshub import writer
from qnapnewshub.config import data_dir

logger = logging.getLogger("qnapnewshub.funnel")

STAGES = ("found", "dropped", "saved", "metric", "body_ok", "body_fail", "prepped", "prep_fail", "extracted")
STAGE_LABELS = {"found": "発見", "dropped": "落とした", "saved": "保存", "metric": "数値の点", "body_ok": "本文を取れた", "body_fail": "本文を取れない",
                "prepped": "下ごしらえ（要約）", "prep_fail": "下ごしらえの失敗", "extracted": "抽出"}
REASON_LABELS = {
    "same_batch": "同じ回に同じ URL", "same_source": "同じ取得先で同じ記事（URL）", "same_guid": "同じ取得先で同じ guid", "already_stored": "すでに保存済み（取り直し）",
    "budget": "1 日の予算の上限", "near_duplicate": "近い重複（保存はした）",
}
KEEP_DAYS = 14
MAX_SOURCES = 300
OTHER = "(その他)"

_lock = threading.Lock()
_mem: dict[str, dict] = {}


def _path() -> Path:
    return data_dir() / "news" / "funnel.json"


def today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _days() -> dict:
    key = str(_path())
    found = _mem.get(key)
    if found is None:
        try:
            raw = json.loads(_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = {}
        days = raw.get("days") if isinstance(raw, dict) else None
        found = _mem[key] = {d: v for d, v in (days or {}).items() if isinstance(v, dict)} if isinstance(days, dict) else {}
    return found


def reset_memory() -> None:
    with _lock:
        _mem.clear()


def _bump(row: dict, stage: str, n: int, reason: str) -> None:
    row[stage] = int(row.get(stage, 0)) + n
    if reason:
        reasons = row.setdefault("r", {})
        k = f"{stage}:{reason}"
        reasons[k] = int(reasons.get(k, 0)) + n


def note(stage: str, key: str, n: int = 1, reason: str = "", *, cid: str | None = None) -> None:
    """段 stage に n 件を足す。key は取得先の source_key（connector なら connector の id）。cid が無ければ connectors.for_source で引く。
    数えるだけで、失敗しても呼び出し元の仕事を止めない。"""
    if n <= 0 or stage not in STAGES:
        return
    try:
        if cid is None:
            from qnapnewshub import connectors

            cid = connectors.for_source(key)
        with _lock:
            days = _days()
            day = days.setdefault(today(), {"c": {}, "s": {}})
            _bump(day["c"].setdefault(cid, {}), stage, n, reason)
            if key and key != cid:
                srcs = day["s"]
                row = srcs.get(key)
                if row is None:
                    row = srcs.setdefault(key if len(srcs) < MAX_SOURCES else OTHER, {})
                _bump(row, stage, n, reason)
            for old in sorted(days)[:-KEEP_DAYS]:
                days.pop(old, None)
        _stage()
    except Exception:  # noqa: BLE001 - 数えられなくても取得・本文・下ごしらえは続ける
        logger.exception("収集の漏斗を数えられませんでした")


def _stage() -> None:
    path = _path()
    key = str(path)

    def do() -> None:
        with _lock:
            snapshot = json.dumps({"days": _mem.get(key, {})}, ensure_ascii=False, separators=(",", ":"))
        writer.write_file(path, snapshot, name="funnel.state", mode=0o644, user=False)

    writer.get().stage_state("funnel", do)


# ---- 読み ----

def _sum(rows: list[dict]) -> dict:
    out: dict = {s: 0 for s in STAGES}
    reasons: dict[str, int] = {}
    for row in rows:
        for s in STAGES:
            out[s] += int(row.get(s, 0))
        for k, v in (row.get("r") or {}).items():
            reasons[k] = reasons.get(k, 0) + int(v)
    out["reasons"] = reasons
    return out


def _window(days: int, now: datetime | None = None) -> list[str]:
    base = now or datetime.now(timezone.utc)
    return [(base - timedelta(days=i)).strftime("%Y-%m-%d") for i in range(days)]


def summary(*, days: int = 7, now: datetime | None = None) -> dict:
    """診断用。{today, week, by_day, connectors, sources, labels}。connectors は 7 日の合計の表（件数の多い順）、sources は取得先ごと（上位 30）。"""
    with _lock:
        mem = _days()
        names = _window(days, now)
        by_day = [{"day": d, **{k: v for k, v in _sum([mem.get(d, {}).get("c", {}).get(c, {}) for c in mem.get(d, {}).get("c", {})]).items() if k != "reasons"}} for d in reversed(names)]
        today_rows = list((mem.get(names[0], {}).get("c") or {}).values())
        cids = {c for d in names for c in (mem.get(d, {}).get("c") or {})}
        conns = []
        for c in cids:
            rows = [(mem.get(d, {}).get("c") or {}).get(c, {}) for d in names]
            tot = _sum(rows)
            tot["id"] = c
            tot["days"] = sum(1 for r in rows if r)
            conns.append(tot)
        skeys = {k for d in names for k in (mem.get(d, {}).get("s") or {})}
        srcs = []
        for k in skeys:
            rows = [(mem.get(d, {}).get("s") or {}).get(k, {}) for d in names]
            tot = _sum(rows)
            tot["key"] = k
            tot["days"] = sum(1 for r in rows if r)
            srcs.append(tot)
        week = _sum([(mem.get(d, {}).get("c") or {}).get(c, {}) for d in names for c in (mem.get(d, {}).get("c") or {})])
        today_sum = _sum(today_rows)
    from qnapnewshub import bodies

    conns.sort(key=lambda r: (-r["found"], r["id"]))
    srcs.sort(key=lambda r: (-r["found"], r["key"]))
    return {"today": today_sum, "week": week, "days": days, "by_day": by_day, "connectors": conns, "sources": srcs[:30], "source_count": len(srcs),
            "labels": {"stages": STAGE_LABELS, "reasons": {**bodies.REASONS, "unknown": "理由の記録なし", "invalid_reply": "返事が検査に合わなかった", **REASON_LABELS}}}


def today_totals() -> dict:
    """今日の段ごとの合計（メモリだけ・0 の段は省く）。負荷の計測（loadlog.py）が、1 分ごとの増えを取るのに使う。"""
    with _lock:
        row = _sum((_days().get(today(), {}).get("c") or {}).values())
    return {s: row[s] for s in STAGES if row[s]}


def one_line(sm: dict) -> str:
    """普段の要約 1 行（今日）。例: 発見 1,200 → 落とした 900（重複・保存済み）→ 保存 300 → 本文 80 → 要約 250 → 抽出 240。"""
    t = sm["today"]
    return (f"発見 {t['found']:,} → 落とした {t['dropped']:,} → 保存 {t['saved']:,} → 本文 {t['body_ok']:,}（失敗 {t['body_fail']:,}）"
            f" → 要約 {t['prepped']:,} → 抽出 {t['extracted']:,}")


def flag_no_new(sm: dict, *, min_days: int = 3, min_found: int = 20) -> list[dict]:
    """7 日で十分に観測し（min_days 日以上・発見が min_found 件以上）、**新しく保存した物が 0** の connector（S0 の「新規の件数が少ない connector は切る」の候補）。"""
    return [{"id": c["id"], "found": c["found"], "days": c["days"]} for c in sm["connectors"] if c["days"] >= min_days and c["found"] >= min_found and c["saved"] + c["metric"] == 0]
