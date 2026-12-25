"""ニュースの保持の決まり: 古くなった記事を「消さずに縮める」（段下げ）。件数の上限で消す方式の置き換え（2026-12-04 利用者）。

利用者「データとしてはいっぱい持っておきたいが、鮮度が落ちたニュースなどは整理することは許容したい」「保存の上限を上げるのは許可する」。

- **段**（news_items.store_level。上げ戻さない）: 0 全部／1 本文の訳（body_ja）と画像の描写を手放す＝本文は圧縮したまま残る／
  2 本文（news_body）も手放す＝題・URL・日付・要約・要素は残る／3 題・URL・日付だけ（要約・一言要約・話題・画像の URL・要約の訳も手放す）。題・出典・日付・要素の結び付きは最後まで残る＝題・出典で探せ、URL で元の記事へ戻れる。
- **分野**（news_items.store_focus）: 重点分野（設定 focus_categories＝情報源の分類／focus_channels＝チャンネルの語）は段下げが遅い（1 年まで全部・1〜3 年は段 1・3 年〜は段 2）。
  一般は 90 日・1 年・3 年（settings の tier_days）で段 1・2・3。分野は記事が古くなる前（30 日・圧力のときはもっと早く）に 1 回だけ判定して印を付ける。
- **守る記事**（段下げしない）: star・出来事（event_articles）の記事・L4（分析）の記事。要素を取り出した記事（extract_v>0）は段 3 にしない（要素の結び付きは常に残る）。
  知識の表（entities・claims・relationships・events・evidences）には触らない。
- **容量の上限**（settings の max_gb。DB の使用ページ＝空きページを除く）: 90%・100%・110% を超えるたびに、一般の古さの境目を 1/2・1/4・1/10 にして前倒しで縮める（消さない）。重点分野と守る記事は縮めない。
- **取得の記録**（news_fetch_log）: fetch_log_days（30 日）より古い行を消す。
- 書くのは Write Coordinator の 1 トランザクション（まとめ書き）。1 回 BATCH 件まで。対象が無ければ書かない。写し・お休み中は動かない（maintenance.tick）。
  変更は news_items・news_body・news_translation・news_cold の行の更新・削除なので、複製の trigger（repl_log）に載る＝写しへも同じ形で届く。
- 古い DB の件数の上限（channels の archive_keep）は、この決まりが入っているあいだ、最後の安全弁として大きな値でだけ働く（store.prune）。
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import bindparam, delete, func, literal_column, select, text

from noesis import channels as channels_mod
from noesis import db as news_db
from noesis import settings, sources as sources_mod, writer
from noesis.db import NewsAction, NewsFetchLog, NewsItem

logger = logging.getLogger("noesis.retention")

BATCH = 2000
CLASSIFY_DAYS = 30           # 圧力が無いとき、記事がこの日数より古くなったら分野を判定する
MIN_DAYS = 7                 # 圧力で前倒ししても、これより新しい記事は縮めない
GENERAL, FOCUS = 1, 2
MAX_LEVEL = 3
SAFETY_ITEMS = 5_000_000     # 決まりが入っているときの件数の安全弁（archive_keep がこれより小さくてもこの値まで消さない）
META_KEY = "retain_last"
_UTC = timezone.utc
# 圧力: 使用量が上限のこの割合を超えたら、境目に掛ける倍率（上から順に当てはめる）
PRESSURE = ((1.1, 0.1), (1.0, 0.25), (0.9, 0.5))


def config() -> dict:
    return settings.load()["storage"]["retention"]


def used_bytes(conn) -> int:
    """DB の使用量（空きページを除く）。ファイルの大きさではなく、いま中身が使っている分。"""
    size, count, free = (conn.exec_driver_sql(f"PRAGMA {p}").scalar() or 0 for p in ("page_size", "page_count", "freelist_count"))
    return int(size) * max(int(count) - int(free), 0)


def factor_for(used: int, max_gb: int) -> float:
    if max_gb <= 0:
        return 1.0
    ratio = used / (max_gb * 1024 ** 3)
    for over, factor in PRESSURE:
        if ratio > over:
            return factor
    return 1.0


def cutoffs(now: datetime, days: list[int], factor: float = 1.0) -> dict[int, dict[int, datetime]]:
    """{分野: {段: この日時より古ければその段へ}}。一般は段 1〜3、重点は段 1〜2（1 年・3 年から）。圧力の倍率は一般にだけ掛ける。"""
    def at(d: float) -> datetime:
        return now - timedelta(days=d)

    return {GENERAL: {1: at(max(days[0] * factor, MIN_DAYS)), 2: at(max(days[1] * factor, MIN_DAYS)), 3: at(max(days[2] * factor, MIN_DAYS))},
            FOCUS: {1: at(days[1]), 2: at(days[2])}}


# ---- 分野の判定 ----

def _category_parts(name: str) -> set[str]:
    return {name, *[p.strip() for p in name.split("/") if p.strip()]}


def focus_matcher(cfg: dict | None = None):
    """記事 → 重点分野か。情報源の分類（sources.json の categories）か、重点のチャンネルの語に合えば重点。"""
    cfg = cfg or config()
    wanted = set(cfg["focus_categories"])
    keys = {k for k, name in sources_mod.load_config().get("categories", {}).items() if _category_parts(str(name)) & wanted} if wanted else set()
    chans = [c for c in channels_mod.load()["channels"] if c["id"] in set(cfg["focus_channels"])]

    def is_focus(row) -> bool:
        if row.source_key in keys:
            return True
        return any(channels_mod.matches(c, kind=row.kind, source_key=row.source_key, title=row.title, summary=row.summary or "") for c in chans)

    return is_focus


# ---- 対象の選び方 ----

def _protected(db) -> list:
    """段下げしない記事の条件（star・出来事の記事・L4）。どれも副問い合わせは 1 回だけ作られる（相関なし）。
    +kind は kind の索引（ニュースの文書の全部を舐める）を使わせず、段（tier）の索引で L4 だけを引かせるため。"""
    l4_urls = select(literal_column("url")).select_from(text("documents")).where(text("+kind = 'news' AND tier >= 4"))
    return [NewsItem.id.not_in(select(NewsAction.item_id).where(NewsAction.action == "star")),
            NewsItem.id.not_in(select(news_db.EventArticle.article_id)),
            NewsItem.url.not_in(l4_urls)]


def pick(db, now: datetime, cfg: dict, factor: float, limit: int = BATCH) -> dict:
    """この回の仕事を選ぶ（読むだけ）。{"classify": [行], "down": {段: [id]}}。段の高い順に limit 件まで。"""
    cut = cutoffs(now, cfg["tier_days"], factor)
    first = min(now - timedelta(days=CLASSIFY_DAYS), cut[GENERAL][1])
    base = [NewsItem.kind != "event"]
    classify = db.execute(select(NewsItem.id, NewsItem.kind, NewsItem.source_key, NewsItem.title, NewsItem.summary)
                          .where(NewsItem.store_focus == 0, NewsItem.store_level.in_(range(MAX_LEVEL + 1)), NewsItem.published_at < first, *base).order_by(NewsItem.id).limit(limit)).all()
    out: dict = {"classify": classify, "down": {}}
    room = limit
    prot = _protected(db)
    for focus in (GENERAL, FOCUS):
        for level in sorted(cut[focus], reverse=True):
            if room <= 0:
                break
            q = select(NewsItem.id).where(NewsItem.store_focus == focus, NewsItem.store_level.in_(range(level)), NewsItem.published_at < cut[focus][level], *base, *prot)
            if level >= MAX_LEVEL:
                q = q.where(NewsItem.extract_v == 0)      # 要素を取り出した記事は段 3 にしない（段 2 まで）
            ids = list(db.scalars(q.order_by(NewsItem.published_at).limit(room)))
            if ids:
                out["down"].setdefault(level, []).extend(ids)
                room -= len(ids)
    return out


def _chunks(ids: list[int], n: int = 500):
    for i in range(0, len(ids), n):
        yield ids[i:i + n]


def _run(db, sql: str, ids: list[int]) -> None:
    db.execute(text(sql).bindparams(bindparam("ids", expanding=True)), {"ids": ids})


def apply_level(db, ids: list[int], level: int) -> None:
    """ids の記事を level の段へ縮める（低い段の分も含めて冪等）。コミットは呼ぶ側。"""
    for chunk in _chunks(ids):
        _run(db, "UPDATE news_translation SET body_ja = '' WHERE item_id IN :ids AND body_ja != ''", chunk)
        if level >= 2:
            _run(db, "DELETE FROM news_body WHERE item_id IN :ids AND state = 1", chunk)
            _run(db, "UPDATE news_items SET body_state = 3 WHERE id IN :ids AND body_state = 1", chunk)      # 3 = 段下げで本文を手放した（取り直さない・二度と取らない）
        if level >= 3:
            _run(db, "DELETE FROM news_cold WHERE item_id IN :ids", chunk)
            _run(db, "UPDATE news_translation SET summary_ja = '' WHERE item_id IN :ids AND summary_ja != ''", chunk)
            _run(db, "UPDATE news_items SET summary = '', summary_ja = '', gist = '', topics = '[]', image_url = NULL, cold = 0 WHERE id IN :ids", chunk)
        _run(db, f"UPDATE news_items SET img_prompt = '', store_level = {int(level)} WHERE id IN :ids", chunk)


def classify(db, rows, is_focus) -> dict:
    out = {FOCUS: [], GENERAL: []}
    for r in rows:
        out[FOCUS if is_focus(r) else GENERAL].append(r.id)
    for focus, ids in out.items():
        for chunk in _chunks(ids):
            _run(db, f"UPDATE news_items SET store_focus = {focus} WHERE id IN :ids", chunk)
    return {"focus": len(out[FOCUS]), "general": len(out[GENERAL])}


def trim_fetch_log(db, now: datetime, days: int) -> int:
    return db.execute(delete(NewsFetchLog).where(NewsFetchLog.at < now - timedelta(days=days))).rowcount or 0


# ---- 1 回の巡回 ----

def step(now: datetime | None = None, *, limit: int = BATCH) -> dict:
    """段下げを 1 回進める（書き手の 1 トランザクション）。対象が無ければ書かない。{"done", "levels", "classified", "fetch_log", "factor", "used"}。"""
    cfg = config()
    if not cfg["enabled"]:
        return {"done": 0, "enabled": False}
    now = (now or datetime.now(_UTC)).replace(tzinfo=None)
    with news_db.session() as db:
        used = used_bytes(db.connection())
        factor = factor_for(used, cfg["max_gb"])
        plan = pick(db, now, cfg, factor, 1)
        old_log = db.scalar(select(NewsFetchLog.id).where(NewsFetchLog.at < now - timedelta(days=cfg["fetch_log_days"])).limit(1))
    if not plan["classify"] and not plan["down"] and old_log is None:
        return {"done": 0, "factor": factor, "used": used}

    def do() -> dict:
        with news_db.session() as db:
            work = pick(db, now, cfg, factor, limit)
            got = classify(db, work["classify"], focus_matcher(cfg)) if work["classify"] else {"focus": 0, "general": 0}
            levels = {}
            for level, ids in sorted(work["down"].items(), reverse=True):
                apply_level(db, ids, level)
                levels[level] = len(ids)
            logs = trim_fetch_log(db, now, cfg["fetch_log_days"])
            info = {"at": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "levels": levels, "classified": got, "fetch_log": logs, "factor": factor, "used": used}
            if levels or got["focus"] or got["general"] or logs:
                db.execute(text("INSERT INTO news_meta(key, value) VALUES (:k, :v) ON CONFLICT(key) DO UPDATE SET value = :v"), {"k": META_KEY, "v": json.dumps(info)})
            db.commit()
            return {**info, "done": sum(levels.values()) + got["focus"] + got["general"] + logs}

    return writer.run("news.retain", do, user=False)


# ---- 診断 ----

def status(db) -> dict:
    """診断: 設定・使用量と圧力・分野×段の件数・最後の巡回。読むだけ。"""
    cfg = config()
    used = used_bytes(db.connection())
    counts: dict = {}
    by = select(NewsItem.store_focus, NewsItem.store_level, func.count()).group_by(NewsItem.store_focus, NewsItem.store_level)
    events = {(f, lv): n for f, lv, n in db.execute(by.where(NewsItem.kind == "event"))}      # 催しは引き算で除く（kind の条件を付けて数えると、記事の表を全部読む）
    for focus, level, n in db.execute(by):
        if n := int(n) - events.get((focus, level), 0):
            counts.setdefault({0: "unclassified", GENERAL: "general", FOCUS: "focus"}.get(focus, str(focus)), {})[str(level)] = n
    row = db.execute(text("SELECT value FROM news_meta WHERE key = :k"), {"k": META_KEY}).first()
    try:
        last = json.loads(row[0]) if row else None
    except ValueError:
        last = None
    max_bytes = cfg["max_gb"] * 1024 ** 3
    return {"enabled": cfg["enabled"], "max_gb": cfg["max_gb"], "tier_days": cfg["tier_days"], "used_bytes": used, "used_pct": round(used * 100 / max_bytes, 1) if max_bytes else None,
            "factor": factor_for(used, cfg["max_gb"]), "counts": counts, "focus_categories": cfg["focus_categories"], "focus_channels": cfg["focus_channels"], "last": last}
