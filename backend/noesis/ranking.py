"""話題のランキング（GET /api/v1/events/ranking）: 出来事（イベント）を、並べ方・分野・期間で並べ直して上位を返す。読むだけ・LLM を使わない。

2026-12-13 利用者「News の内容を読み切れない。上位人気もしくは記事が多い議題を 20 件ずつ、カテゴリなど指定に応じて再ソートして表示したい」。
- 並べ方（sort）:
  size    記事の多い順（n_articles → n_sources → 新しさ）
  sources 出どころの多い順（多くの媒体が取り上げた＝人気の代わり。n_sources → n_articles → 新しさ）
  surge   伸び: 直近 24 時間の記事の数 − その前の 24 時間の記事の数（増えた順。同点は直近の数 → 出どころ）。直近 24 時間に記事があるものだけ。
          1 つの出どころの連投（気象警報など）で膨らまないよう、伸びは出どころの数 × SURGE_PER_SOURCE を上限にする
  出どころが MIN_SOURCES（2）未満のイベント（1 つの媒体の連投）は、どの並べ方でも出さない
  recent  新しい順（最後の記事が新しい順）
  importance  重要度の点（下の WEIGHTS。LLM なし。ControlDeck の「おすすめ」はこの上位 200 件を受け取って関心との近さで並べ直す）
- 期間（days）: 最後の記事がその日数以内のイベント（24 時間＝1・7 日・30 日）。
- 分野（field）: ステーションの分野（station.py。設定で増減）。イベントの記事ごとの得点（取得先の目録の分野＋題・抜粋の語）を足して決める
  （station.best_field・MIN_SCORE。ステーションと同じ決め方で、決め方はそこ 1 か所）。どの分野にも当たらないイベントは分野なし（絞り込みでは出ない）。
- 軽さ: イベントの表と索引だけで引く（記事の本文は読まない）。分野の判定はイベント id＋記事の数の組ごとにメモリへ覚える（上限つき）。
  伸びの集計（48 時間の記事の数）は 60 秒だけメモリに覚える。分野で絞るときは、並べ順に CHUNK 件ずつ判定して、必要な件数がそろったら止める。
"""
from __future__ import annotations

import math
import time
from datetime import datetime, timedelta, timezone

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from noesis import events, station, store
from noesis.db import Event, EventArticle, NewsItem, NewsTr

_UTC = timezone.utc
SORTS = ("size", "sources", "surge", "recent", "importance")
LIMIT_DEFAULT, LIMIT_MAX = 20, 200
CHUNK = 200
MEMO_MAX = 40_000
SURGE_TTL = 60.0
SUMMARY_CHARS = 160
MIN_SOURCES = 2
SURGE_PER_SOURCE = 3

# 重要度の点の重み（調整は**この表だけ**）。点 = Σ 重み × 各項（各項は 0〜約 4 に収める）。評価（ControlDeck-評価/2026-12-13-読むべきニュースの抽出）の結果で直す。
WEIGHTS = {
    "sources": 2.0,      # log2(1 + 出どころの数)：多くの媒体が取り上げた（Techmeme と同じ考え方）
    "articles": 0.7,     # log2(1 + 記事の数)：同じ媒体の連投より弱く
    "primary": 1.5,      # 一次情報（公式の発表など）がある
    "surge": 1.5,        # log2(1 + 24 時間の伸び)：直近 24 時間 − その前 24 時間（出どころ数 × SURGE_PER_SOURCE を上限）
    "hot": 1.5,          # ホットトピックの物の z 値（min(z, HOT_Z_CAP) / HOT_Z_CAP）と重なる
    "new": 1.5,          # 新しく出てきた物（過去の基準が無く複数の出どころが取り上げ始めた物）が出てくる
    "fresh": 3.0,        # 新しさ：0.5 ** (最後の記事からの時間 / FRESH_HALF_HOURS)
}
HOT_Z_CAP = 8.0
FRESH_HALF_HOURS = 24.0
CANDIDATES = 200       # ControlDeck の「おすすめ」が受け取る上位の数（limit の上限と同じ）

_memo: dict = {"cfg": None, "clf": None, "fields": {}}       # 分野の判定の覚え {(event_id, n_articles): field_id | ""}
_surge: dict = {"at": 0.0, "key": None, "rows": {}}


def _classifier():
    cfg = station.load()
    if _memo["cfg"] != cfg:      # load は毎回写しを返すので、同じ物かではなく中身で比べる（is だと要求のたびに分野の覚えを捨てていた）
        _memo.update(cfg=cfg, clf=station.Classifier(cfg["fields"]), fields={})
    return _memo["clf"]


def field_list() -> list[dict]:
    return [{"id": f["id"], "name": f["name"], "color": f.get("color", "")} for f in station.load()["fields"] if f.get("enabled", True)]


def _fields_of(db: Session, evs: list[Event]) -> dict[int, str]:
    """イベント → 分野の id（無ければ ""）。覚えていないものだけ、記事を読んで決める。"""
    clf = _classifier()
    memo = _memo["fields"]
    out: dict[int, str] = {}
    todo = []
    for e in evs:
        got = memo.get((e.id, e.n_articles))
        if got is None:
            todo.append(e)
        else:
            out[e.id] = got
    if todo:
        totals: dict[int, dict[str, float]] = {e.id: {} for e in todo}
        ids = [e.id for e in todo]
        rows = db.execute(select(EventArticle.event_id, NewsItem.source_key, NewsItem.title, NewsItem.summary)
                          .join(NewsItem, NewsItem.id == EventArticle.article_id).where(EventArticle.event_id.in_(ids)))
        for eid, key, title, summary in rows:
            tot = totals[eid]
            for fid, s in clf.scores(key, title, summary or "").items():
                tot[fid] = tot.get(fid, 0.0) + s
        if len(memo) > MEMO_MAX:
            memo.clear()
        for e in todo:
            good = {k: v for k, v in totals[e.id].items() if v >= station.MIN_SCORE}
            fid = station.best_field(good, clf) if good else ""
            memo[(e.id, e.n_articles)] = out[e.id] = fid
    return out


def _surge_counts(db: Session, now: datetime) -> dict[int, tuple[int, int]]:
    """イベント → (直近 24 時間の記事の数, その前の 24 時間の記事の数)。60 秒覚える。"""
    key = now.replace(second=0, microsecond=0)
    if _surge["key"] == key or (time.monotonic() - _surge["at"] < SURGE_TTL and _surge["rows"]):
        return _surge["rows"]
    t24 = events._naive(now - timedelta(hours=24))  # noqa: SLF001
    t48 = events._naive(now - timedelta(hours=48))  # noqa: SLF001
    recent = case((NewsItem.published_at >= t24, 1), else_=0)
    rows = db.execute(select(EventArticle.event_id, func.sum(recent), func.count()).join(NewsItem, NewsItem.id == EventArticle.article_id)
                      .where(NewsItem.published_at >= t48).group_by(EventArticle.event_id)).all()
    got = {int(eid): (int(n24 or 0), int(total) - int(n24 or 0)) for eid, n24, total in rows}
    _surge.update(at=time.monotonic(), key=key, rows=got)
    return got


def hot_entities(db: Session) -> tuple[dict[int, float], set[int]]:
    """ホットトピックの物: ({物の id: z 値}, 新しく出てきた物の id の集合)。analytics.hot_topics（1 時間覚える）から取る。今の時点のものだけ（過去の日の再現はできない）。"""
    from noesis import analytics

    try:
        got = analytics.hot_topics(db)
    except Exception:  # noqa: BLE001  # 集計が無い・壊れていても重要度は他の項で出す
        return {}, set()
    hot = {int(r["entity_id"]): float(r.get("score") or 0.0) for r in got.get("top", []) if r.get("kind") == "entity" and r.get("entity_id")}
    new = {int(r["entity_id"]) for r in got.get("new", []) if r.get("kind") == "entity" and r.get("entity_id")}
    return hot, new


def importance(*, n_sources: int, n_articles: int, has_primary: bool, surge: float, hot_z: float, has_new: bool, age_hours: float, weights: dict | None = None) -> tuple[float, dict]:
    """重要度の点と、項ごとの寄与（理由の 1 行を作る材料。点 = 寄与の和）。"""
    w = weights or WEIGHTS
    parts = {"sources": w["sources"] * math.log2(1 + max(0, n_sources)), "articles": w["articles"] * math.log2(1 + max(0, n_articles)), "primary": w["primary"] if has_primary else 0.0,
             "surge": w["surge"] * math.log2(1 + max(0.0, surge)), "hot": w["hot"] * min(max(hot_z, 0.0), HOT_Z_CAP) / HOT_Z_CAP, "new": w["new"] if has_new else 0.0,
             "fresh": w["fresh"] * 0.5 ** (max(0.0, age_hours) / FRESH_HALF_HOURS)}
    return sum(parts.values()), parts


def _scores(db: Session, evs: list[Event], now: datetime) -> dict[int, tuple[float, dict]]:
    counts = _surge_counts(db, now)
    hot, new = hot_entities(db)
    out = {}
    for e in evs:
        n24, p24 = counts.get(e.id, (0, 0))
        ids = [int(x["id"]) for x in events._entities_of(e.entities)]  # noqa: SLF001
        age = (events._naive(now) - events._naive(e.last_at)).total_seconds() / 3600  # noqa: SLF001
        out[e.id] = importance(n_sources=e.n_sources, n_articles=e.n_articles, has_primary=bool(e.has_primary), surge=max(0, min(n24 - p24, SURGE_PER_SOURCE * e.n_sources)),
                               hot_z=max((hot.get(i, 0.0) for i in ids), default=0.0), has_new=any(i in new for i in ids), age_hours=age)
    return out


def _chunks(db: Session, conds: list, sort: str, now: datetime):
    """(総数 | None, 取り出す関数 get(start, n) -> [Event])。size/sources/recent は SQL の並べ順、surge は集計から Python で並べる。"""
    if sort not in ("surge", "importance"):
        order = {"size": [Event.n_articles.desc(), Event.n_sources.desc(), Event.last_at.desc(), Event.id.desc()],
                 "sources": [Event.n_sources.desc(), Event.n_articles.desc(), Event.last_at.desc(), Event.id.desc()]}.get(sort, [Event.last_at.desc(), Event.id.desc()])
        total = int(db.scalar(select(func.count(Event.id)).where(*conds)) or 0)
        return total, lambda start, n: list(db.scalars(select(Event).where(*conds).order_by(*order).limit(n).offset(start))), {}
    if sort == "importance":
        evs = list(db.scalars(select(Event).where(*conds)))
        sc = _scores(db, evs, now)
        evs.sort(key=lambda e: (-sc[e.id][0], -e.n_sources, e.id))
        return len(evs), lambda start, n: evs[start:start + n], sc
    counts = {k: v for k, v in _surge_counts(db, now).items() if v[0] > 0}
    evs = [e for part in events._chunks(list(counts), 400) for e in db.scalars(select(Event).where(Event.id.in_(part), *conds))]  # noqa: SLF001
    evs.sort(key=lambda e: (-min(counts[e.id][0] - counts[e.id][1], SURGE_PER_SOURCE * e.n_sources), -counts[e.id][0], -e.n_sources, -e.last_at.timestamp(), e.id))
    return len(evs), lambda start, n: evs[start:start + n], {}


def ranking(db: Session, *, sort: str = "size", field: str = "", days: int = 7, limit: int = LIMIT_DEFAULT, offset: int = 0, now: datetime | None = None) -> dict:
    now = now or datetime.now(_UTC)
    sort = sort if sort in SORTS else "size"
    limit = max(1, min(int(limit), LIMIT_MAX))
    offset = max(0, int(offset))
    days = max(1, min(int(days), 60))
    fields = field_list()
    if field and field not in {f["id"] for f in fields}:
        return {"items": [], "total": 0, "has_more": False, "sort": sort, "field": field, "days": days, "fields": fields, "unknown_field": True}
    conds = [Event.n_articles >= 2, Event.n_sources >= MIN_SOURCES, Event.last_at >= events._naive(now - timedelta(days=days))]  # noqa: SLF001
    total, get, scored = _chunks(db, conds, sort, now)
    picked: list[tuple[Event, str]] = []
    if not field:
        rows = get(offset, limit + 1)
        picked = [(e, "") for e in rows[:limit]]
        more = len(rows) > limit
        names = _fields_of(db, [e for e, _ in picked])
        picked = [(e, names.get(e.id, "")) for e, _ in picked]
    else:
        total, matched, pos, more = None, 0, 0, False
        while True:
            part = get(pos, CHUNK)
            if not part:
                break
            pos += len(part)
            names = _fields_of(db, part)
            for e in part:
                if names.get(e.id) != field:
                    continue
                matched += 1
                if matched <= offset:
                    continue
                if len(picked) < limit:
                    picked.append((e, field))
                else:
                    more = True
                    break
            if more:
                break
    return {"items": _present(db, picked, sort, now, fields, scored), "total": total, "has_more": more, "sort": sort, "field": field, "days": days, "fields": fields}


def _present(db: Session, picked: list[tuple[Event, str]], sort: str, now: datetime, fields: list[dict], scored: dict) -> list[dict]:
    if not picked:
        return []
    reps = {r.id: r for r in db.scalars(select(NewsItem).where(NewsItem.id.in_([e.rep_id for e, _ in picked])))}
    ja = dict(db.execute(select(NewsTr.item_id, NewsTr.title_ja).where(NewsTr.item_id.in_(list(reps)), NewsTr.title_ja != "")).all())
    names = {f["id"]: f for f in fields}
    counts = _surge_counts(db, now) if sort in ("surge", "importance") else {}
    out = []
    for e, fid in picked:
        rep = reps.get(e.rep_id)
        summary = events._summary_of(e)[0]  # noqa: SLF001
        if not summary and rep is not None:
            summary = (rep.summary_ja or rep.summary or "")
        row = {"id": e.id, "rep_id": e.rep_id, "title": ja.get(e.rep_id) or e.title, "title_original": e.title if ja.get(e.rep_id) else "",
               "summary": summary[:SUMMARY_CHARS], "n_articles": e.n_articles, "n_sources": e.n_sources, "has_primary": bool(e.has_primary),
               "first_at": events._iso(e.first_at), "last_at": events._iso(e.last_at),  # noqa: SLF001
               "url": (store.safe_url(rep.url) if rep is not None else None), "source": rep.source if rep is not None else "",
               "field": ({"id": fid, "name": names[fid]["name"], "color": names[fid]["color"]} if fid in names else None),
               "entities": [x.get("name", "") for x in events._entities_of(e.entities)[:3]]}  # noqa: SLF001
        if sort == "importance" and e.id in scored:
            sc, parts = scored[e.id]
            row["importance"], row["parts"] = round(sc, 3), {k: round(v, 3) for k, v in parts.items()}
        if sort == "surge":
            n24, p24 = counts.get(e.id, (0, 0))
            row["n_24h"], row["n_prev_24h"] = n24, p24
        elif sort == "importance":
            row["n_24h"], row["n_prev_24h"] = counts.get(e.id, (0, 0))
        out.append(row)
    return out
