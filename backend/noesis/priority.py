"""取得先の優先度: 日ごとに溜まる記録から、毎日 1 回、自動で点と段を計算し直す（設計は ARCHITECTURE 10.5）。

点 = 一次情報の重み × 詳細 × (1 − 重複率) × 新しさ × 下流での使われ方。手で並べた一覧ではなく、測った値から決める。
- 一次情報の重み: 出どころの種類（sourcemgr.infer_origin。公式 1.0・論文 0.9・報道 0.65・ブログ 0.5・その他 0.45・コミュニティ 0.35）
  × (0.6 + 0.4 × 集中度)。集中度 = 取得先の記事の URL が 1 つのサイトに集まる割合（原著は 1 に近く、まとめ・転載は散る）。
  アグリゲータの転送 URL が半分を超える取得先は「まとめ」として 0.2。
- 詳細: 0.25 + 0.75 × (本文の取れる割合 0.6 + 抜粋の長さ 0.4)。本文を試した記事が少ない取得先は、抜粋の長さだけ。
- 重複率: 別の取得先が先に出した同じ記事（dup_of が付いた・題が同じ）の割合。件数が少ないほど 0 へ寄せる（(重複数)/(件数+5)）。
- 新しさ: 最後の記事から 3 日以内 1.0・45 日で 0.15（線形）。
- 下流: その取得先の記事が、イベント・主張（知識の抽出）・まとめ（日刊・週刊・ステーション）の出典に使われた・利用者が開いた/star した割合。
  全体の平均に対する比で 0.5〜1.0（平均の 2 倍以上で 1.0・まったく使われなければ 0.5）。件数が少ない取得先は全体の平均へ寄せる。
段（tier）: top ≥0.6 / high ≥0.4 / mid ≥0.2 / low ≥0.08 / lowest。間隔の倍率は 0.5・1・2・4・8、1 回に取る件数の上限は 100・60・30・20・10。
新しい取得先は「試用（trial）」: 中くらいの頻度（倍率 1・上限 50）で、記録が TRIAL_DAYS 日（または件数 MIN_SAMPLE 以上と TRIAL_MIN_DAYS 日）溜まるまで。その後、自動で段を決める。
段の変化は 1 日に 1 段ずつ（急に動かさない）。重複が続く（3 日の重複率 ≥ 0.5 が続く）と、さらに 1.5 倍ずつ（最大 4 回）間隔を伸ばす。減る（< 0.25）と戻る。
最低の頻度は残す: 間隔は 1 日（1440 分）を超えない（元の間隔が長ければそれ）。完全には止めない。
利用者の固定（設定の pins: high=常に top・low=常に lowest）は自動が上書きしない（点と履歴は記録する）。

記録は news/priority.json。メモリが正で、1 日 1 回の計算のとき 1 回だけまとめ書きする（QNAP の書き込みを増やさない）。計算は DB の読みだけ
（直近 7 日の記事の列を 1 回・下流の表を 4 回）。
"""
from __future__ import annotations

import json
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

from noesis import writer
from noesis.config import data_dir

WINDOW_DAYS = 7
STREAK_DAYS = 3
MIN_SAMPLE = 8
TRIAL_DAYS = 7
TRIAL_MIN_DAYS = 3
TRIAL_MAX_DAYS = 14
MAX_MINUTES = 1440
MIN_MINUTES = 10
STREAK_STEP = 1.5
STREAK_MAX = 4
DUP_UP, DUP_DOWN = 0.5, 0.25
HIST_KEEP = 20
MAX_STATES = 5000

ORIGIN_WEIGHT = {"official": 1.0, "paper": 0.9, "press": 0.65, "blog": 0.5, "other": 0.45, "community": 0.35}
AGGREGATOR_WEIGHT = 0.2
TIERS = ("top", "high", "mid", "low", "lowest")
TIER_LABELS = {"top": "最優先", "high": "高", "mid": "中", "low": "低", "lowest": "最低", "trial": "試用"}
THRESHOLDS = (0.6, 0.4, 0.2, 0.08)       # top・high・mid・low の下限
MULT = {"top": 0.5, "high": 1.0, "mid": 2.0, "low": 4.0, "lowest": 8.0, "trial": 1.0}
CAP = {"top": 100, "high": 60, "mid": 30, "low": 20, "lowest": 10, "trial": 50}
PINS = {"high": "top", "low": "lowest"}

_mem: dict[str, dict] = {}


# ---- 置き場 ----

def _path() -> Path:
    return data_dir() / "news" / "priority.json"


def _doc() -> dict:
    key = str(_path())
    found = _mem.get(key)
    if found is None:
        try:
            raw = json.loads(_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = {}
        found = {"meta": raw.get("meta") if isinstance(raw.get("meta"), dict) else {}, "s": raw.get("s") if isinstance(raw.get("s"), dict) else {}}
        _mem[key] = found
    return found


def reset_memory() -> None:
    _mem.clear()


def _stage() -> None:
    path = _path()
    snapshot = json.dumps(_doc(), ensure_ascii=False, separators=(",", ":"))
    writer.get().stage_state("priority", lambda: writer.write_file(path, snapshot, name="priority.state", user=False))


# ---- 純粋な計算（試験が直接呼ぶ） ----

_SECOND = {"co", "com", "ne", "or", "go", "ac", "org", "net", "gov", "edu"}


def site_key(host: str) -> str:
    parts = [p for p in (host or "").lower().strip(".").split(".") if p]
    if len(parts) <= 2:
        return ".".join(parts)
    if len(parts[-1]) == 2 and parts[-2] in _SECOND:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def norm_title(title: str) -> str:
    text = unicodedata.normalize("NFKC", title or "").lower()
    return re.sub(r"[\W_]+", "", text)[:80]


def clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


def freshness(days_since: float | None) -> float:
    if days_since is None:
        return 1.0
    if days_since <= 3:
        return 1.0
    return clamp(1.0 - 0.85 * (days_since - 3) / 42.0, 0.15, 1.0)


def factors(stat: dict, origin: str, global_use: float) -> dict:
    """測った値（stat）から、点の 5 つの因子。stat: n・dups・body_ok・body_fail・alen・conc・agg・use・days_since。"""
    n = int(stat.get("n", 0))
    if float(stat.get("agg", 0)) > 0.5:
        primary = AGGREGATOR_WEIGHT
    else:
        primary = ORIGIN_WEIGHT.get(origin, 0.45) * (0.6 + 0.4 * float(stat.get("conc", 0.5)))
    tried = int(stat.get("body_ok", 0)) + int(stat.get("body_fail", 0))
    length = clamp(float(stat.get("alen", 0)) / 300.0)
    if tried >= 3:
        detail = 0.25 + 0.75 * (0.6 * int(stat["body_ok"]) / tried + 0.4 * length)
    else:
        detail = 0.25 + 0.75 * length
    dup = int(stat.get("dups", 0)) / (n + 5)
    k = 10.0
    use_rate = (int(stat.get("use", 0)) + k * global_use) / (n + k)
    rel = use_rate / max(global_use, 0.01)
    down = 0.5 + 0.5 * min(1.0, rel / 2.0)
    return {"primary": round(primary, 3), "detail": round(detail, 3), "dup": round(dup, 3), "fresh": round(freshness(stat.get("days_since")), 3),
            "down": round(down, 3), "use_rate": round(use_rate, 3)}


def score_of(f: dict) -> float:
    return round(f["primary"] * f["detail"] * (1.0 - f["dup"]) * f["fresh"] * f["down"], 4)


def tier_of(score: float) -> str:
    for name, low in zip(TIERS, THRESHOLDS):
        if score >= low:
            return name
    return TIERS[-1]


def step_tier(current: str, target: str) -> str:
    """段の変化は 1 日 1 段ずつ（試用からは、決まった段へ直接）。"""
    if current not in TIERS:
        return target
    i, j = TIERS.index(current), TIERS.index(target)
    return TIERS[i + (1 if j > i else -1 if j < i else 0)]


def step_streak(streak: int, n: int, dup_rate: float) -> int:
    """重複が続く取得先の段階。3 日の件数が足りなければ動かさない。"""
    if n < MIN_SAMPLE:
        return streak
    if dup_rate >= DUP_UP:
        return min(streak + 1, STREAK_MAX)
    if dup_rate < DUP_DOWN:
        return max(streak - 1, 0)
    return streak


def trial_over(since: str, n: int, today: str) -> bool:
    """試用を終えてよいか: 始めてから TRIAL_DAYS 日、または TRIAL_MIN_DAYS 日たって件数が MIN_SAMPLE 以上、または TRIAL_MAX_DAYS 日。"""
    try:
        days = (datetime.strptime(today, "%Y-%m-%d") - datetime.strptime(since, "%Y-%m-%d")).days
    except ValueError:
        return True
    return days >= TRIAL_MAX_DAYS or days >= TRIAL_DAYS or (days >= TRIAL_MIN_DAYS and n >= MIN_SAMPLE * 3)


def reason_of(tier: str, f: dict | None, *, pinned: str = "", trial_left: int = 0, streak: int = 0, n: int = 0) -> str:
    if pinned:
        return "手で固定（常に優先）" if pinned == "high" else "手で固定（常に低く）"
    if tier == "trial":
        return f"試用中（あと {max(trial_left, 0)} 日。記録が溜まると自動で決まる）"
    if not f:
        return ""
    bits = []
    if f["primary"] >= 0.7:
        bits.append("一次情報")
    elif f["primary"] <= 0.25:
        bits.append("まとめ・転載")
    if f["detail"] >= 0.65:
        bits.append("本文あり")
    elif f["detail"] <= 0.4:
        bits.append("本文が取れにくい")
    if f["dup"] >= 0.3 or streak:
        bits.append("重複が多い")
    if f["fresh"] <= 0.5:
        bits.append("更新が止まっている")
    if f["down"] >= 0.9:
        bits.append("下流でよく使われる")
    elif f["down"] <= 0.55 and n >= MIN_SAMPLE:
        bits.append("下流で使われにくい")
    return "・".join(bits) or "標準"


def minutes_for(base: float, tier: str, streak: int = 0) -> float:
    """段と重複の段階を掛けた基準の間隔（分）。1 日を超えない（元の間隔がそれより長ければ元のまま）。"""
    want = base * MULT.get(tier, 1.0) * (STREAK_STEP ** streak)
    return max(min(want, max(float(MAX_MINUTES), base)), min(float(MIN_MINUTES), base))


# ---- 測る（DB の読みだけ） ----

def measure(db, now: datetime | None = None, *, google=lambda url: False) -> tuple[dict[str, dict], float, int]:
    """直近 WINDOW_DAYS 日の記事から、取得先ごとの測った値。(取得先ごと, 全体の下流の使われ率, 記事の数)。
    google(url) は転送 URL（まとめ）かの判定。"""
    from sqlalchemy import func, select

    from noesis import store
    from noesis.db import Claim, EventArticle, NewsAction, NewsDigest, NewsItem, StationWeek

    now = now or datetime.now(timezone.utc)
    since = (now - timedelta(days=WINDOW_DAYS)).replace(tzinfo=None)
    since3 = (now - timedelta(days=STREAK_DAYS)).replace(tzinfo=None)
    cols = (NewsItem.id, NewsItem.source_key, NewsItem.title, NewsItem.dup_of, NewsItem.fetched_at, NewsItem.published_at, func.length(NewsItem.summary),
            NewsItem.url, NewsItem.body_state)
    seen = store.seen_since(since)      # 中身が同じ取り直しは DB に毎回は書かないので、最後に見た時刻を重ねる
    rows = [tuple(r) for r in db.execute(select(*cols).where(NewsItem.fetched_at >= since, NewsItem.kind != "event"))]
    have = {r[0] for r in rows}
    again = [i for i in seen if i not in have]
    for i in range(0, len(again), 400):
        rows += [tuple(r) for r in db.execute(select(*cols).where(NewsItem.id.in_(again[i:i + 400]), NewsItem.kind != "event"))]
    rows = sorted(((*r[:4], max(r[4], seen.get(r[0], r[4])), *r[5:]) for r in rows), key=lambda r: r[4])
    lo_id = min((r[0] for r in rows), default=0)
    used: set[int] = set()
    for model, col in ((EventArticle, EventArticle.article_id), (Claim, Claim.article_id)):
        used.update(i for (i,) in db.execute(select(col).where(col >= lo_id).distinct()) if i)
    used.update(i for (i,) in db.execute(select(NewsAction.item_id).where(NewsAction.action.in_(("open", "star")), NewsAction.item_id >= lo_id).distinct()))
    day_from = since.strftime("%Y-%m-%d")
    for (text,) in db.execute(select(NewsDigest.item_ids).where(NewsDigest.day >= day_from)):
        used.update(_ids(text))
    for (text,) in db.execute(select(StationWeek.article_ids).where(StationWeek.day >= day_from)):
        used.update(_ids(text))
    first: dict[str, str] = {}
    stats: dict[str, dict] = {}
    hosts: dict[str, dict[str, int]] = {}
    for id_, key, title, dup_of, fetched, published, slen, url, body in rows:
        s = stats.setdefault(key, {"n": 0, "dups": 0, "body_ok": 0, "body_fail": 0, "alen": 0.0, "agg": 0, "use": 0, "n3": 0, "dups3": 0, "last": None})
        tk = norm_title(title)
        dup = bool(dup_of) or (len(tk) >= 12 and first.setdefault(tk, key) != key)
        s["n"] += 1
        s["dups"] += dup
        recent = fetched >= since3
        s["n3"] += recent
        s["dups3"] += dup and recent
        s["body_ok"] += body == 1
        s["body_fail"] += body == 2
        s["alen"] += slen or 0
        s["use"] += id_ in used
        if google(url or ""):
            s["agg"] += 1
        else:
            host = site_key(urlsplit(url or "").hostname or "")
            hosts.setdefault(key, {})[host] = hosts.setdefault(key, {}).get(host, 0) + 1
        if published is not None and (s["last"] is None or published > s["last"]):
            s["last"] = published
    total = sum(s["n"] for s in stats.values())
    global_use = sum(s["use"] for s in stats.values()) / total if total else 0.0
    for key, s in stats.items():
        n = s["n"]
        s["alen"] = s["alen"] / n
        s["agg"] = s["agg"] / n
        counts = hosts.get(key) or {}
        got = sum(counts.values())
        s["conc"] = (max(counts.values()) / got) if got else 0.0
        last = s.pop("last")
        s["days_since"] = None if last is None else max(0.0, (now.replace(tzinfo=None) - (last.replace(tzinfo=None) if last.tzinfo else last)).total_seconds() / 86400.0)
    return stats, global_use, total


def _ids(text: str | None) -> list[int]:
    try:
        data = json.loads(text or "[]")
    except ValueError:
        return []
    return [i for i in data if isinstance(i, int)] if isinstance(data, list) else []


# ---- 毎日の計算 ----

def evaluate(stats: dict[str, dict], global_use: float, listing: list[tuple[str, str]], pins: dict[str, str], today: str, *, state: dict | None = None) -> dict:
    """1 日ぶんの計算。listing は [(source_key, origin)]（いま取っている取得先）。state（既定は常駐の記録）を更新して、変わった物の一覧を返す。"""
    doc = state if state is not None else _doc()
    table = doc["s"]
    changed: list[dict] = []
    for key, origin in listing:
        st = table.setdefault(key, {"since": today, "tier": "trial", "streak": 0, "hist": []})
        stat = stats.get(key) or {"n": 0}
        n = int(stat.get("n", 0))
        f = factors(stat, origin, global_use) if n else None
        sc = score_of(f) if f else None
        old = st.get("tier", "trial")
        pinned = pins.get(key, "")
        if n:
            st["streak"] = step_streak(int(st.get("streak", 0)), int(stat.get("n3", 0)), (stat.get("dups3", 0) / stat["n3"]) if stat.get("n3") else 0.0)
        if pinned in PINS:
            new = PINS[pinned]
        elif old == "trial" and not trial_over(st.get("since", today), n, today):
            new = "trial"
        elif sc is None:
            new = old if old != "trial" else "mid"       # 試用が終わっても記事が 1 件も無い（止まっている）→ 中の入り口から（次の日に新しさで下がる）
        else:
            new = step_tier(old, tier_of(sc)) if old != "trial" else tier_of(sc)
        left = TRIAL_DAYS - _days(st.get("since", today), today)
        why = reason_of(new, f, pinned=pinned, trial_left=left, streak=int(st.get("streak", 0)), n=n)
        st.update(score=sc, f=f, n=n, tier=new, why=why, at=today, pinned=pinned)
        if new != old:
            st["hist"] = ([*st.get("hist", []), {"d": today, "from": old, "to": new, "score": sc, "why": why}])[-HIST_KEEP:]
            changed.append({"key": key, "from": old, "to": new})
    for key in [k for k in table if k not in {k2 for k2, _ in listing}]:
        if table[key].get("at", today) < (datetime.strptime(today, "%Y-%m-%d") - timedelta(days=60)).strftime("%Y-%m-%d"):
            table.pop(key)
    if len(table) > MAX_STATES:
        for k in sorted(table, key=lambda k: table[k].get("at", ""))[: len(table) - MAX_STATES]:
            table.pop(k)
    doc["meta"] = {"last_eval": today, "global_use": round(global_use, 4), "sources": len(listing), "changed": len(changed)}
    return {"changed": changed}


def _days(since: str, today: str) -> int:
    try:
        return (datetime.strptime(today, "%Y-%m-%d") - datetime.strptime(since, "%Y-%m-%d")).days
    except ValueError:
        return 0


def due(today: str | None = None) -> bool:
    today = today or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    return _doc()["meta"].get("last_eval") != today


def run_daily(db, listing: list[tuple[str, str]], pins: dict[str, str], *, now: datetime | None = None, google=lambda url: False) -> dict:
    """見張りが呼ぶ入口（1 日 1 回）。DB を読み、記録を更新して、まとめ書きを 1 回積む。"""
    now = now or datetime.now(timezone.utc)
    stats, global_use, total = measure(db, now, google=google)
    out = evaluate(stats, global_use, listing, pins, now.strftime("%Y-%m-%d"))
    _stage()
    out["items"] = total
    return out


# ---- 取得・画面が読む ----

def get(key: str) -> dict:
    return dict(_doc()["s"].get(key, {}))


def tier(key: str, pins: dict[str, str] | None = None) -> str:
    pin = (pins or {}).get(key, "")
    if pin in PINS:
        return PINS[pin]
    return (_doc()["s"].get(key) or {}).get("tier", "trial")


def adjust_base(key: str, base: float, pins: dict[str, str] | None = None) -> float:
    """取得先の基準の間隔（分）を、段と重複の段階で掛け直す。"""
    st = _doc()["s"].get(key) or {}
    return minutes_for(base, tier(key, pins), int(st.get("streak", 0)))


def cap_for(key: str, pins: dict[str, str] | None = None) -> int:
    return CAP[tier(key, pins)]


def score_for(key: str) -> float:
    st = _doc()["s"].get(key) or {}
    return float(st.get("score") if st.get("score") is not None else 0.3)


def order_items(items: list[dict]) -> list[dict]:
    """重複の判定（dedup.annotate）の前に、点の高い取得先の記事を先に並べる（同じ回の中では先に来た記事が代表＝正本になる）。順序は安定。"""
    return sorted(items, key=lambda i: -score_for(i.get("source_key", "")))


def snapshot(key: str, pins: dict[str, str] | None = None) -> dict:
    """画面用: 段・点・理由・履歴。細かい因子はエキスパートが開く。"""
    st = _doc()["s"].get(key) or {}
    t = tier(key, pins)
    pin = (pins or {}).get(key, "")
    return {"tier": t, "label": TIER_LABELS[t], "score": st.get("score"), "why": st.get("why", "") if not pin else reason_of(t, None, pinned=pin),
            "pinned": pin, "streak": int(st.get("streak", 0)), "factors": st.get("f"), "n": st.get("n", 0), "since": st.get("since", ""), "hist": st.get("hist", []),
            "cap": CAP[t]}
