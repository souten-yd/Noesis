"""イベントへの粗いまとめ（ARCHITECTURE 4 章）: 48 時間以内の記事を、同じ出来事ごとにまとめる。

- **イベント**は 2 件以上の記事のつながり（連結成分）。1 件だけの記事は行にしない。表は events・event_articles（db.py）。
- 2 つの記事（公開の時刻が 48 時間以内）を「同じ出来事」とみなす条件（どれか 1 つ。`link()`。しきい値の根拠は docs/DESIGN.md 11 章）:
  1. 近い重複: 取り込みで付いた dup_of、または題＋抜粋の SimHash のハミング距離が HAMMING 以下（別の取得先どうし）
  2. 題の語の重なり（Jaccard）: 同じ言語どうしで、題の語（英数字の語・カタカナ・漢字の 2 文字の組）の Jaccard が JACCARD 以上、重なりが JACCARD_SHARED 語以上
  3. 言語をまたぐ: 片方だけが日本語の題のとき、英数字の語の重なりが CROSS_SHARED 語以上で、少ない方の語の CROSS_COVER 以上（「GPT-6.2」「OpenAI」のような名前は言語に依らない）
  4. 取り出した物（article_entities）の重なり: 種類が model/software/product/game/policy（または名前に数字を含む）の物は重み 1・それ以外は 0.5。
     重みの合計が ENTITY_SUM 以上、または ENTITY_SUM_WITH_TITLE 以上で題の語も TITLE_SHARED 語以上重なる
- イベントの大きさの上限は MAX_EVENT（つなぎすぎて 1 つの巨大なイベントにしない）。上限を超えるつなぎは捨てる。
- **増分**: Write Coordinator のまとめ書きの 1 トランザクションの中で、新しく保存した記事と、物の取り出しが保存された記事（`update`）だけを、前後 48 時間の記事と見比べる。
  **作り直し**（`rebuild`）は、最近 KEEP_DAYS 日の記事を id の小さい順に全部見比べる。関係は 2 記事だけで決まる（記事の数・物の数に依らない）ので、
  同じ入力なら増分と作り直しの分け方は同じ（イベントの id・要約は別。要約は作り直しでも引き継ぐ）。
- 読み（API）はここの関数を使う。書き込みは writer のまとめ書きだけ（`update`・`rebuild_in`・`apply_summaries`・`cleanup`）。
"""
from __future__ import annotations

import json
import re
import unicodedata
import zlib
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

import numpy as np
from sqlalchemy import and_, delete, func, insert, not_, select
from sqlalchemy.orm import Session

from noesis import sources as sources_mod
from noesis.db import ArticleEntity, Entity, Event, EventArticle, NewsItem

_UTC = timezone.utc
WINDOW_HOURS = 48
KEEP_DAYS = 30
MAX_EVENT = 60
HAMMING = 3
JACCARD = 0.5
JACCARD_SHARED = 2
CROSS_SHARED = 2
CROSS_COVER = 0.6
ENTITY_SUM = 1.5
ENTITY_SUM_WITH_TITLE = 1.0
TITLE_SHARED = 3
POSTING_CAP = 150          # 前後 48 時間の中で、これより多くの記事に出る語・物は、つなぐ手がかりにしない（「AI」「OpenAI」のような一般的な語）
STRONG_TYPES = frozenset({"model", "software", "product", "game", "policy"})
TOP_ENTITIES = 5
SUMMARY_MIN_ARTICLES = 3
SUMMARY_MIN_SOURCES = 2
SUMMARY_MAX_TRIES = 3

_LATIN = re.compile(r"[a-z0-9]+(?:[.+#_-][a-z0-9]+)*")
_CJK_RUN = re.compile(r"[぀-ヿ㐀-鿿ー]+")
_KANJI_KATA = re.compile(r"[ァ-ヴー㐀-鿿]+")
_HAS_CJK = re.compile(r"[぀-ヿ㐀-鿿]")


def _naive(value: datetime) -> datetime:
    return (value.astimezone(_UTC) if value.tzinfo else value).replace(tzinfo=None)


def _iso(value: datetime) -> str:
    return _naive(value).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---- 題の語 ----

def _stop() -> frozenset:
    from noesis.analytics import _STOP_EN

    return _STOP_EN


def title_tokens(title: str) -> tuple[frozenset, frozenset, bool]:
    """(題の語の全部, そのうち英数字の語, 日本語の文字を含むか)。英数字の語は記号を除いた形（"GPT-6.2" → "gpt62" と "gpt"）。
    日本語は、漢字・カタカナの連なりの 2 文字の組と、3 文字以上のカタカナの連なり全体（ひらがなは助詞が多いので使わない）。"""
    text = unicodedata.normalize("NFKC", title or "").lower()
    stop = _stop()
    latin: set[str] = set()
    for m in _LATIN.finditer(text):
        raw = m.group(0)
        if raw in stop:
            continue
        whole = re.sub(r"[^a-z0-9]", "", raw)
        if len(whole) >= 3 or (len(whole) == 2 and not whole.isdigit()):
            latin.add(whole)
        for part in re.split(r"[.+#_-]", raw):
            if len(part) >= 3 and not part.isdigit() and part not in stop:
                latin.add(part)
    for m in re.finditer(r"([a-z]{2,})[ -]?(\d{1,3}(?:\.\d+)*)(?![a-z0-9])", text):      # 「qwen 4」「iphone 18」「GPT 6.2」のように語と版が離れた書き方も 1 つの語にする
        if m.group(1) not in stop:
            latin.add(m.group(1) + re.sub(r"[^0-9]", "", m.group(2)))
    cjk: set[str] = set()
    for run in _KANJI_KATA.findall(text):
        for i in range(len(run) - 1):
            cjk.add(run[i:i + 2])
        if re.fullmatch(r"[ァ-ヴー]{3,}", run):
            cjk.add(run)
    return frozenset(latin | cjk), frozenset(latin), bool(_HAS_CJK.search(text))


@dataclass
class _Art:
    id: int
    title: str
    ts: float
    source_key: str
    kind: str
    dup_of: int | None
    simhash: int | None
    toks: frozenset
    latin: frozenset
    cjk: bool
    ents: dict[int, float] = field(default_factory=dict)


def link(a: _Art, b: _Art) -> str:
    """2 つの記事が同じ出来事か。つながる理由（"dup"・"simhash"・"title"・"cross"・"entity"）か、空文字。a・b を入れ替えても同じ。"""
    if abs(a.ts - b.ts) > WINDOW_HOURS * 3600:
        return ""
    if a.dup_of == b.id or b.dup_of == a.id or (a.dup_of is not None and a.dup_of == b.dup_of):
        return "dup"
    if a.simhash is not None and b.simhash is not None and a.source_key != b.source_key and ((a.simhash ^ b.simhash) & 0xFFFFFFFFFFFFFFFF).bit_count() <= HAMMING:
        return "simhash"
    shared = a.toks & b.toks
    union = len(a.toks | b.toks)
    if a.cjk == b.cjk:
        if len(shared) >= JACCARD_SHARED and union and len(shared) / union >= JACCARD:
            return "title"
    else:
        ls = a.latin & b.latin
        small = min(len(a.latin), len(b.latin))
        if small and len(ls) / small >= CROSS_COVER and (len(ls) >= CROSS_SHARED + 1 or (len(ls) >= CROSS_SHARED and len(ls) == small and small >= 3)):
            return "cross"
    common = a.ents.keys() & b.ents.keys()
    if common:
        total = sum(min(a.ents[i], b.ents[i]) for i in common)
        if total >= ENTITY_SUM or (total >= ENTITY_SUM_WITH_TITLE and len(shared) >= TITLE_SHARED):
            return "entity"
    return ""


def entity_weight(kind: str, key: str) -> float:
    return 1.0 if kind in STRONG_TYPES or re.search(r"\d", key or "") else 0.5


# ---- 読み込みと索引 ----

def _eligible():
    """イベントにする記事: 出来事（利用者宛て）でなく、全員宛てで、隠すソースでない。集計（analytics）と同じ。"""
    conds = [NewsItem.kind != "event", NewsItem.user_id.is_(None)]
    for p in sources_mod.HIDDEN_SOURCE_PREFIXES:
        escaped = p.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        conds.append(not_(NewsItem.source_key.like(f"{escaped}%", escape="\\")))
    return and_(*conds)


def load_articles(db: Session, ids) -> dict[int, _Art]:
    """指定した記事を、物つきで読む（link() に渡す形）。"""
    out: dict[int, _Art] = {}
    for part in _chunks(sorted(ids)):
        for i, title, pub, src, kind, dup, sh in db.execute(select(NewsItem.id, NewsItem.title, NewsItem.published_at, NewsItem.source_key, NewsItem.kind, NewsItem.dup_of,
                                                                   NewsItem.simhash).where(NewsItem.id.in_(part), _eligible())):
            toks, latin, cjk = title_tokens(title)
            out[i] = _Art(i, title, _ts(pub), src, kind, dup, sh, toks, latin, cjk)
        for aid, eid, kind, key in db.execute(select(ArticleEntity.article_id, ArticleEntity.entity_id, Entity.type, Entity.key).join(Entity, Entity.id == ArticleEntity.entity_id)
                                              .where(ArticleEntity.article_id.in_(part))):
            if aid in out:
                out[aid].ents[eid] = entity_weight(kind, key)
    return out


# ---- 見比べる相手を探す（鍵の表 event_fts_keys） ----
#
# 前後 48 時間の記事を毎回ぜんぶ読んで題を語に分けると、公開日の古い記事が 1 件混ざるだけで、その日からの全部（中央 17 万件）を読み直す。
# そこで題の語と SimHash の 16 ビットずつを 4 バイトの鍵にして、記事ごとに 1 行だけ持つ（1 行 約 100 バイト）。題・公開日が変わった記事は、
# トリガーが ts を空にして控え、次の update が作り直す。鍵は相手を絞るためだけに使い、同じ出来事かは、残った記事を読んで link() が決める。

KEYS = "event_fts_keys"
_KEY_DAYS = KEEP_DAYS + 2 * WINDOW_HOURS // 24      # イベントに残る記事と、その前後 48 時間
_CHUNK = 2000


def ensure_keys(conn) -> None:
    """鍵の表とトリガーを用意する（冪等。db._open から）。既にある記事は、はじめの update・rebuild が鍵を作る。"""
    fresh = conn.exec_driver_sql("SELECT 1 FROM sqlite_master WHERE name = ?", (KEYS,)).first() is None
    if not fresh:
        return
    conn.exec_driver_sql(f"CREATE TABLE {KEYS} (article_id INTEGER PRIMARY KEY, ts INTEGER, n_title INTEGER NOT NULL DEFAULT 0, "
                         "n_latin INTEGER NOT NULL DEFAULT 0, keys BLOB)")
    conn.exec_driver_sql(f"CREATE INDEX ix_{KEYS}_todo ON {KEYS}(article_id) WHERE ts IS NULL")
    mark = f"DELETE FROM {KEYS} WHERE article_id = new.id; INSERT INTO {KEYS}(article_id) VALUES (new.id);"
    conn.exec_driver_sql(f"CREATE TRIGGER {KEYS}_ai AFTER INSERT ON news_items WHEN new.kind != 'event' BEGIN {mark} END")
    conn.exec_driver_sql(f"CREATE TRIGGER {KEYS}_au AFTER UPDATE OF title, published_at, simhash, source_key, kind ON news_items WHEN new.title IS NOT old.title OR new.published_at IS NOT old.published_at "
                         f"OR new.simhash IS NOT old.simhash OR new.source_key IS NOT old.source_key OR new.kind IS NOT old.kind BEGIN {mark} END")
    # 外部キーではなくトリガーで消す（写しは外部キーを切って取り込むので、ON DELETE CASCADE では行が残る）
    conn.exec_driver_sql(f"CREATE TRIGGER {KEYS}_ad AFTER DELETE ON news_items BEGIN DELETE FROM {KEYS} WHERE article_id = old.id; END")
    conn.exec_driver_sql(f"INSERT INTO {KEYS}(article_id) SELECT id FROM news_items WHERE published_at >= ? AND kind != 'event'", (_db_time(datetime.now(_UTC) - timedelta(days=_KEY_DAYS)),))


def _db_time(value: datetime) -> str:
    return _naive(value).strftime("%Y-%m-%d %H:%M:%S.%f")


def _ts(value: datetime) -> float:
    return _naive(value).replace(tzinfo=_UTC).timestamp()


def _key(space: str, value) -> int:
    return zlib.crc32(f"{space}{value}".encode())


def _keys_of(title: str, simhash: int | None) -> tuple[int, int, bytes]:
    """(題の語の数, そのうち英数字の語の数, 鍵の並び)。並びは 英数字の語・そのほかの語・SimHash の 16 ビットずつ 4 つ（あれば）の順。"""
    toks, latin, _ = title_tokens(title)
    keys = [_key("t", t) for t in sorted(latin)] + [_key("t", t) for t in sorted(toks - latin)]
    if simhash is not None:
        v = simhash & 0xFFFFFFFFFFFFFFFF
        keys += [_key("s", f"{n}:{(v >> (16 * n)) & 0xFFFF}") for n in range(4)]
    return len(toks), len(latin), np.array(keys, dtype=np.uint32).tobytes()


def fill_keys(db: Session) -> int:
    """控えてある記事（新しい・題や公開日が変わった）の鍵を作る。作った件数。"""
    conn, n = db.connection(), 0
    while ids := [r[0] for r in conn.exec_driver_sql(f"SELECT article_id FROM {KEYS} WHERE ts IS NULL LIMIT {_CHUNK}")]:
        made, seen = [], set()
        for part in _chunks(ids):
            for i, title, pub, sh in db.execute(select(NewsItem.id, NewsItem.title, NewsItem.published_at, NewsItem.simhash).where(NewsItem.id.in_(part), _eligible())):
                made.append((int(_ts(pub)), *_keys_of(title, sh), i))
                seen.add(i)
        if made:
            conn.exec_driver_sql(f"UPDATE {KEYS} SET ts = ?, n_title = ?, n_latin = ?, keys = ? WHERE article_id = ?", made)
        if gone := [(i,) for i in ids if i not in seen]:      # イベントにしない記事（隠すソース・人宛て）
            conn.exec_driver_sql(f"DELETE FROM {KEYS} WHERE article_id = ?", gone)
        n += len(ids)
    return n


def trim_keys(db: Session, now: datetime | None = None) -> int:
    """もう見比べない古い記事の鍵を消す（控えのまま残った物も。写しでは控えが使われずに溜まるので、ここで片付く）。"""
    cut = (now or datetime.now(_UTC)) - timedelta(days=_KEY_DAYS)
    conn = db.connection()
    done = conn.exec_driver_sql(f"DELETE FROM {KEYS} WHERE ts < ?", (int(_ts(cut)),)).rowcount
    return done + conn.exec_driver_sql(f"DELETE FROM {KEYS} WHERE ts IS NULL AND article_id IN (SELECT id FROM news_items WHERE published_at < ?)", (_db_time(cut),)).rowcount


def _spans(times: np.ndarray) -> list[tuple[int, int]]:
    """時刻の前後 48 時間を、重なりをまとめた期間の並びにする。"""
    out: list[list[int]] = []
    for t in np.sort(times).tolist():
        lo, hi = t - WINDOW_HOURS * 3600 - 1, t + WINDOW_HOURS * 3600 + 1
        if out and lo <= out[-1][1]:
            out[-1][1] = hi
        else:
            out.append([lo, hi])
    return [(a, b) for a, b in out]


@dataclass
class _Touched:
    ts: int
    n: int
    n_latin: int
    keys: np.ndarray      # 題の語と SimHash の鍵
    ents: dict[int, float] = field(default_factory=dict)


def _postings(db: Session, xs: dict[int, _Touched], need: np.ndarray, weights: dict[int, float]) -> tuple[np.ndarray, np.ndarray, np.ndarray, dict]:
    """xs の前後 48 時間の記事のうち、xs と同じ鍵・同じ物を持つ所の (鍵, 時刻, 記事) と、その記事の {id: (題の語の数, 英数字の語の数)}。
    物の鍵は 2^32 ＋物の id（題の語の鍵と重ならない）。鍵の表は流して読み、要る所だけ残す。"""
    conn = db.connection()
    spans = _spans(np.array([x.ts for x in xs.values()]))
    low = np.zeros(65536, dtype=bool)      # 下 16 ビットでふるってから、本物の鍵と見比べる
    low[need & 0xFFFF] = True
    ks, ts_, ids_, sizes = [], [], [], {}
    for lo, hi in spans:
        cur = conn.exec_driver_sql(f"SELECT article_id, ts, n_title, n_latin, keys FROM {KEYS} WHERE ts >= ? AND ts <= ?", (lo, hi)).cursor
        while rows := cur.fetchmany(20000):
            flat = np.frombuffer(b"".join(r[4] for r in rows), dtype=np.uint32)
            hit = np.flatnonzero(low[flat & 0xFFFF])
            hit = hit[need[np.minimum(np.searchsorted(need, flat[hit]), len(need) - 1)] == flat[hit]] if len(need) else hit[:0]
            ends = np.cumsum([len(r[4]) // 4 for r in rows])
            at = np.searchsorted(ends, hit, side="right")
            ks.append(flat[hit].astype(np.int64))
            ts_.append(np.array([r[1] for r in rows], dtype=np.int64)[at])
            ids_.append(np.array([r[0] for r in rows], dtype=np.int64)[at])
            for n in np.unique(at).tolist():
                sizes[rows[n][0]] = (rows[n][2], rows[n][3])
    for part in _chunks(sorted(weights)):
        marks = ",".join("?" * len(part))
        for lo, hi in spans:
            rows = conn.exec_driver_sql(f"SELECT ae.entity_id, k.ts, ae.article_id, k.n_title, k.n_latin FROM article_entities ae CROSS JOIN {KEYS} k ON k.article_id = ae.article_id "
                                        f"WHERE ae.entity_id IN ({marks}) AND k.ts >= ? AND k.ts <= ?", (*part, lo, hi)).fetchall()
            if rows:
                a = np.array(rows, dtype=np.int64)
                ks.append(a[:, 0] + (1 << 32))
                ts_.append(a[:, 1])
                ids_.append(a[:, 2])
                sizes.update({r[2]: (r[3], r[4]) for r in rows})
    if not ks:
        none = np.zeros(0, dtype=np.int64)
        return none, none, none, {}
    k, t, i = np.concatenate(ks), np.concatenate(ts_), np.concatenate(ids_)
    order = np.lexsort((i, t, k))
    return k[order], t[order], i[order], sizes


def _pairs(db: Session, ids: list[int]) -> set[tuple[int, int]]:
    """ids の記事と、同じ出来事かもしれない記事の組。link() の条件を鍵だけで粗く見て、つながりえない組を落とす（落としすぎない側に倒す）。"""
    conn = db.connection()
    xs: dict[int, _Touched] = {}
    for part in _chunks(ids):
        for i, ts, n, latin, raw in conn.exec_driver_sql(f"SELECT article_id, ts, n_title, n_latin, keys FROM {KEYS} WHERE ts IS NOT NULL AND article_id IN ({','.join('?' * len(part))})", tuple(part)):
            xs[i] = _Touched(ts, n, latin, np.frombuffer(raw, dtype=np.uint32))
    if not xs:
        return set()
    weights: dict[int, float] = {}
    for part in _chunks(sorted(xs)):
        for aid, eid, kind, key in db.execute(select(ArticleEntity.article_id, ArticleEntity.entity_id, Entity.type, Entity.key).join(Entity, Entity.id == ArticleEntity.entity_id)
                                              .where(ArticleEntity.article_id.in_(part))):
            weights[eid] = xs[aid].ents[eid] = entity_weight(kind, key)
    need = np.unique(np.concatenate([x.keys for x in xs.values()]))
    k, t, who, sizes = _postings(db, xs, need, weights)
    out: set[tuple[int, int]] = set()
    if len(k):
        words: dict[int, set[int]] = defaultdict(set)      # 相手の記事 → 持っている鍵（xs のどれかと同じ物だけ）
        first = np.flatnonzero(np.r_[True, k[1:] != k[:-1]])      # 鍵ごとの区切り
        heads, tails = k[first], np.r_[first[1:], len(k)]
        near: dict[int, set[int]] = {}
        window = WINDOW_HOURS * 3600 + 1
        for xid, x in xs.items():
            mine = np.concatenate([x.keys.astype(np.int64), np.array([e + (1 << 32) for e in x.ents], dtype=np.int64)])
            found: list[np.ndarray] = []
            for n in np.searchsorted(heads, mine).tolist():
                a, b = first[n], tails[n]
                lo, hi = a + np.searchsorted(t[a:b], x.ts - window), a + np.searchsorted(t[a:b], x.ts + window, side="right")
                if hi - lo <= POSTING_CAP:
                    found.append(who[lo:hi])
            near[xid] = set(np.unique(np.concatenate(found)).tolist()) - {xid} if found else set()
        wanted = np.array(sorted(set().union(*near.values())), dtype=np.int64)
        if len(wanted):
            keep = np.isin(who, wanted)
            for key, aid in zip(k[keep].tolist(), who[keep].tolist()):
                words[aid].add(key)
        for xid, x in xs.items():
            toks, latin = set(x.keys[:x.n].tolist()), set(x.keys[:x.n_latin].tolist())
            sims = set(x.keys[x.n:].tolist())
            for yid in near[xid]:
                have, (n, n_latin) = words[yid], sizes[yid]
                shared = len(toks & have)
                ok = shared >= JACCARD_SHARED and shared >= JACCARD * (x.n + n - shared)
                if not ok:
                    ls = len(latin & have)
                    ok = ls >= CROSS_SHARED and ls >= CROSS_COVER * min(x.n_latin, n_latin)
                if not ok and sims:
                    ok = bool(sims & have)
                if not ok and x.ents:
                    total = sum(w for e, w in x.ents.items() if e + (1 << 32) in have)
                    ok = total >= ENTITY_SUM or (total >= ENTITY_SUM_WITH_TITLE and shared >= TITLE_SHARED)
                if ok:
                    out.add((min(xid, yid), max(xid, yid)))
    # 近い重複の印（dup_of）は、鍵に依らずつなぐ
    group: dict[int, set[int]] = defaultdict(set)      # 代表 → それを指す記事と代表
    reps: dict[int, int] = {}
    for part in _chunks(sorted(xs)):
        for i, d in db.execute(select(NewsItem.id, NewsItem.dup_of).where(NewsItem.id.in_(part), NewsItem.dup_of.is_not(None))):
            reps[i] = d
    for part in _chunks(sorted(set(reps.values()) | set(xs))):
        for i, d in db.execute(select(NewsItem.id, NewsItem.dup_of).where(NewsItem.dup_of.in_(part))):
            group[d].add(i)
    for xid in xs:
        others = group.get(xid, set()) | ({reps[xid]} | group[reps[xid]] if xid in reps else set())
        out |= {(min(xid, y), max(xid, y)) for y in others if y != xid}
    return out


def find_links(db: Session, touched: set[int]) -> list[tuple[int, int, str]]:
    """touched の記事と、前後 48 時間の記事のつなぎ（id の小さい方, 大きい方, 理由）。鍵で絞った組だけを読んで link() で決める。"""
    out: list[tuple[int, int, str]] = []
    pairs = sorted(_pairs(db, sorted(touched)))
    for part in _chunks(pairs, 5000):
        pool = load_articles(db, {i for p in part for i in p})
        for a, b in part:
            if a in pool and b in pool and (why := link(pool[a], pool[b])):
                out.append((a, b, why))
    return out


# ---- つなぐ（連結成分） ----

class _Union:
    def __init__(self) -> None:
        self.parent: dict[int, int] = {}
        self.size: dict[int, int] = {}

    def add(self, x: int) -> None:
        if x not in self.parent:
            self.parent[x] = x
            self.size[x] = 1

    def find(self, x: int) -> int:
        self.add(x)
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a: int, b: int, *, cap: int = 0) -> bool:
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return True
        if cap and self.size[ra] + self.size[rb] > cap:
            return False
        if ra > rb:
            ra, rb = rb, ra
        self.parent[rb] = ra
        self.size[ra] += self.size[rb]
        return True

    def groups(self) -> dict[int, list[int]]:
        out: dict[int, list[int]] = defaultdict(list)
        for x in self.parent:
            out[self.find(x)].append(x)
        return out


def _chunks(items: list, n: int = 400):
    for i in range(0, len(items), n):
        yield items[i:i + n]


def _origin_of(res, kind: str, source_key: str) -> str:
    return res.origin(kind, source_key)


def _stats(db: Session, groups: list[list[int]], res) -> list[dict]:
    """イベントごとの数字（groups と同じ並び）: 代表・記事の数・出どころの数・一次情報・初報と最終・物の上位。記事と物はまとめて 1 回で引く。"""
    ids = sorted({i for g in groups for i in g})
    arts: dict[int, tuple] = {}
    ents_of: dict[int, list[int]] = defaultdict(list)
    for part in _chunks(ids):
        for r in db.execute(select(NewsItem.id, NewsItem.title, NewsItem.published_at, NewsItem.source_key, NewsItem.kind).where(NewsItem.id.in_(part))):
            arts[r.id] = r
        for aid, eid in db.execute(select(ArticleEntity.article_id, ArticleEntity.entity_id).where(ArticleEntity.article_id.in_(part))):
            ents_of[aid].append(eid)
    tops = []
    for g in groups:
        counts = Counter(e for i in g for e in ents_of.get(i, ()))
        tops.append(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:TOP_ENTITIES])
    names: dict[int, tuple] = {}
    for part in _chunks(sorted({i for top in tops for i, _ in top})):
        names.update({i: (n, t) for i, n, t in db.execute(select(Entity.id, Entity.name, Entity.type).where(Entity.id.in_(part)))})
    out = []
    for g, top in zip(groups, tops):
        rows = [arts[i] for i in g if i in arts]
        primary = [r for r in rows if _origin_of(res, r.kind, r.source_key) == "official"]
        rep = min(primary or rows, key=lambda r: (_naive(r.published_at), r.id))
        out.append({"rep_id": rep.id, "title": rep.title[:400], "n_articles": len(rows), "n_sources": len({r.source_key for r in rows}), "has_primary": bool(primary),
                    "first_at": min(_naive(r.published_at) for r in rows), "last_at": max(_naive(r.published_at) for r in rows),
                    "entities": json.dumps([{"id": i, "name": names[i][0], "type": names[i][1], "n": n} for i, n in top if i in names], ensure_ascii=False)})
    return out


def _merge(db: Session, links: list[tuple[int, int, str]], touched: set[int], res, carry: dict[int, dict] | None = None) -> dict:
    """つなぎを、いまあるイベントの上に重ねて、イベントを作る・合わせる。コミットは呼ぶ側。変わった所だけを書く。"""
    nodes = {i for a, b, _ in links for i in (a, b)} | touched
    prior_event: dict[int, int] = {}
    for part in _chunks(sorted(nodes)):
        prior_event.update(dict(db.execute(select(EventArticle.article_id, EventArticle.event_id).where(EventArticle.article_id.in_(part))).all()))
    involved = sorted(set(prior_event.values()))
    members: dict[int, list[int]] = defaultdict(list)
    evs: dict[int, Event] = {}
    for part in _chunks(involved):
        for aid, eid in db.execute(select(EventArticle.article_id, EventArticle.event_id).where(EventArticle.event_id.in_(part))):
            members[eid].append(aid)
            prior_event[aid] = eid
        evs.update({e.id: e for e in db.scalars(select(Event).where(Event.id.in_(part)))})
    uf = _Union()
    for ids in members.values():
        for other in ids[1:]:
            uf.union(ids[0], other)
        uf.add(ids[0])
    for a, b, _ in links:
        uf.union(a, b, cap=MAX_EVENT)
    groups = [ids for ids in uf.groups().values() if len(ids) >= 2 and not nodes.isdisjoint(ids)]
    made: list[tuple[Event, list[int]]] = []
    moves: list[dict] = []
    gone: list[int] = []
    for ids, stats in zip(groups, _stats(db, groups, res)):
        old_ids = sorted({prior_event[i] for i in ids if i in prior_event})
        keep = evs.get(old_ids[0]) if old_ids else None
        summary = next(({"summary": e.summary, "summary_model": e.summary_model, "summary_at": e.summary_at, "summary_tries": e.summary_tries}
                        for e in (evs.get(i) for i in old_ids) if e is not None and e.summary), None) or next((carry[i] for i in ids if carry and i in carry), {})
        gone += old_ids[1:]
        if keep is None:
            keep = Event(**stats, **summary)
            made.append((keep, ids))
            continue
        for k, v in {**stats, **summary}.items():
            setattr(keep, k, v)
        moves += [{"article_id": i, "event_id": keep.id} for i in ids if prior_event.get(i) != keep.id]
    db.add_all([ev for ev, _ in made])
    db.flush()
    moves += [{"article_id": i, "event_id": ev.id} for ev, ids in made for i in ids]
    for part in _chunks([m["article_id"] for m in moves if m["article_id"] in prior_event]):
        db.execute(delete(EventArticle).where(EventArticle.article_id.in_(part)))
    if moves:
        db.execute(insert(EventArticle), sorted(moves, key=lambda m: m["article_id"]))
    for part in _chunks(gone):
        db.execute(delete(Event).where(Event.id.in_(part)))
    return {"made": len(made), "merged": len(gone), "links": len(links)}


# ---- 書く（まとめ書きの中から） ----

def update(db: Session, article_ids, res=None, now: datetime | None = None) -> dict:
    """新しく保存した記事・物の取り出しが保存された記事を、前後 48 時間の記事と見比べて、イベントへ入れる・合わせる。コミットは呼ぶ側。"""
    ids = {int(i) for i in article_ids}
    if not ids:
        return {"made": 0, "merged": 0, "links": 0}
    if res is None:
        from noesis.analytics import Resolver

        res = Resolver()
    fill_keys(db)
    cut = _naive((now or datetime.now(_UTC)) - timedelta(days=KEEP_DAYS))      # これより古い記事はイベントにしない（作り直しと同じ。作っても cleanup がすぐ消す）
    touched: set[int] = set()
    for part in _chunks(sorted(ids)):
        touched |= set(db.scalars(select(NewsItem.id).where(NewsItem.id.in_(part), _eligible(), NewsItem.published_at >= cut)))
    if not touched:
        return {"made": 0, "merged": 0, "links": 0}
    return _merge(db, find_links(db, touched), touched, res)


def rebuild_in(db: Session, res=None, now: datetime | None = None) -> dict:
    """最近 KEEP_DAYS 日の記事から、イベントを全部作り直す（呼ぶ側のトランザクションの中）。要約は、同じ記事を持つ新しいイベントへ引き継ぐ。"""
    from noesis.analytics import Resolver

    res = res or Resolver()
    now = now or datetime.now(_UTC)
    carry: dict[int, dict] = {}
    for ev in db.scalars(select(Event).where(Event.summary != "")):
        data = {"summary": ev.summary, "summary_model": ev.summary_model, "summary_at": ev.summary_at, "summary_tries": ev.summary_tries}
        for (aid,) in db.execute(select(EventArticle.article_id).where(EventArticle.event_id == ev.id)):
            carry[aid] = data
    db.execute(delete(EventArticle))
    db.execute(delete(Event))
    db.flush()
    fill_keys(db)
    ids = list(db.scalars(select(NewsItem.id).where(_eligible(), NewsItem.published_at >= _naive(now - timedelta(days=KEEP_DAYS)), NewsItem.published_at <= _naive(now + timedelta(hours=1)))
                          .order_by(NewsItem.published_at, NewsItem.id)))
    links: set[tuple[int, int, str]] = set()
    for part in _chunks(ids, _CHUNK):      # 公開日の順に、少しずつ見比べる（全部を一度に持たない）
        links.update(find_links(db, set(part)))
    pool = set(ids)
    info = _merge(db, sorted(k for k in links if k[0] in pool and k[1] in pool), pool, res, carry)
    info["articles"] = len(ids)
    return info


def cleanup(db: Session, now: datetime | None = None) -> int:
    """KEEP_DAYS 日より前に終わったイベント・記事が 2 件未満になったイベントを消す。"""
    now = now or datetime.now(_UTC)
    cut = _naive(now - timedelta(days=KEEP_DAYS))
    old = list(db.scalars(select(Event.id).where(Event.last_at < cut)))
    few = list(db.scalars(select(Event.id).where(select(func.count()).select_from(EventArticle).where(EventArticle.event_id == Event.id).scalar_subquery() < 2)))
    gone = sorted(set(old) | set(few))
    for part in _chunks(gone):
        db.execute(delete(EventArticle).where(EventArticle.event_id.in_(part)))
        db.execute(delete(Event).where(Event.id.in_(part)))
    return len(gone)


def apply_summaries(db: Session, staged: dict[int, dict]) -> int:
    """{イベントの id: {"summary", "model", "at"} または {"tries": 1}}（失敗）を保存する。消えたイベントは飛ばす。"""
    done = 0
    for eid, data in staged.items():
        ev = db.get(Event, eid)
        if ev is None:
            continue
        if data.get("summary"):
            ev.summary, ev.summary_model, ev.summary_at = data["summary"], str(data.get("model", ""))[:200], data.get("at") or datetime.now(_UTC)
            done += 1
        ev.summary_tries = int(ev.summary_tries or 0) + int(data.get("tries", 0))
    return done


# ---- 読む ----

def _entities_of(raw: str) -> list[dict]:
    try:
        rows = json.loads(raw or "[]")
    except ValueError:
        return []
    return [r for r in rows if isinstance(r, dict) and "id" in r]


def _summary_of(ev: Event) -> tuple[str, bool]:
    """(要約, 保存した要約か)。まとめ書きを待っている要約があれば、それを出す。"""
    from noesis import writer

    pending = writer.get().pending_event_summary(ev.id)
    if pending and pending.get("summary"):
        return str(pending["summary"]), True
    return ev.summary or "", bool(ev.summary)


def present(ev: Event) -> dict:
    summary, _ = _summary_of(ev)
    return {"id": ev.id, "rep_id": ev.rep_id, "title": ev.title, "n_articles": ev.n_articles, "n_sources": ev.n_sources, "has_primary": bool(ev.has_primary),
            "first_at": _iso(ev.first_at), "last_at": _iso(ev.last_at), "entities": _entities_of(ev.entities), "summary": summary,
            "summary_model": ev.summary_model if ev.summary else ""}


def list_events(db: Session, *, sort: str = "recent", min_articles: int = 2, primary: bool = False, days: int = 7, entity_id: int = 0, limit: int = 30, offset: int = 0,
                now: datetime | None = None) -> dict:
    """イベントの一覧。sort は recent（最終の記事が新しい順）・size（記事の数）・first（初報が新しい順）。days は最終の記事がその日数以内。"""
    limit = max(1, min(int(limit), 100))
    conds = [Event.n_articles >= max(2, int(min_articles))]
    if days > 0:
        conds.append(Event.last_at >= _naive((now or datetime.now(_UTC)) - timedelta(days=days)))
    if primary:
        conds.append(Event.has_primary.is_(True))
    if entity_id:
        conds.append(Event.id.in_(select(EventArticle.event_id).join(ArticleEntity, ArticleEntity.article_id == EventArticle.article_id).where(ArticleEntity.entity_id == entity_id)))
    order = {"size": [Event.n_articles.desc(), Event.n_sources.desc(), Event.last_at.desc()], "first": [Event.first_at.desc(), Event.id.desc()]}.get(
        sort, [Event.last_at.desc(), Event.id.desc()])
    total = int(db.scalar(select(func.count(Event.id)).where(*conds)) or 0)
    rows = db.scalars(select(Event).where(*conds).order_by(*order).limit(limit).offset(max(0, offset))).all()
    return {"items": [present(e) for e in rows], "total": total}


def detail(db: Session, event_id: int, res=None) -> dict | None:
    """イベントのページ: 関わる記事を時刻順に・出どころの種類（origin）ごとの数。"""
    ev = db.get(Event, event_id)
    if ev is None:
        return None
    if res is None:
        from noesis.analytics import Resolver

        res = Resolver()
    from noesis import store

    arts = db.execute(select(NewsItem).join(EventArticle, EventArticle.article_id == NewsItem.id).where(EventArticle.event_id == ev.id)
                      .order_by(NewsItem.published_at.asc(), NewsItem.id.asc())).scalars().all()
    labels = dict(sources_mod.ORIGIN_LABELS)
    items, by_origin = [], Counter()
    for a in arts:
        origin = res.origin(a.kind, a.source_key)
        by_origin[origin] += 1
        items.append({"id": a.id, "title": a.title, "url": store.safe_url(a.url), "source": a.source, "source_key": a.source_key, "kind": a.kind, "origin": origin,
                      "origin_label": labels.get(origin, origin), "published_at": _iso(a.published_at), "summary": (a.summary_ja or a.summary or "")[:300],
                      "is_rep": a.id == ev.rep_id, "is_dup": bool(a.dup_of)})
    out = present(ev)
    out["articles"] = items
    out["origins"] = [{"origin": k, "label": labels.get(k, k), "n": n} for k, n in sorted(by_origin.items(), key=lambda kv: (-kv[1], kv[0]))]
    out["hours_since_first"] = round((datetime.now(_UTC).replace(tzinfo=None) - _naive(ev.first_at)).total_seconds() / 3600, 1)
    return out


def collapse(db: Session, rows: list[dict], *, enabled: bool = True) -> list[dict]:
    """ニュースの一覧（present した行）で、同じイベントの記事を 1 つにまとめる。代表の記事があればそれ、無ければ先に出た記事を残し、
    event: {id, others（ほかの記事の数＝イベントの記事の数 − 1）, sources} を付ける。ページをまたいだ重複までは見ない。"""
    ids = [r["id"] for r in rows]
    if not ids or not enabled:
        return rows
    found: dict[int, int] = {}
    for part in _chunks(ids):
        found.update(dict(db.execute(select(EventArticle.article_id, EventArticle.event_id).where(EventArticle.article_id.in_(part))).all()))
    if not found:
        return rows
    evs = {e.id: e for e in db.scalars(select(Event).where(Event.id.in_(set(found.values()))))}
    keep: dict[int, int] = {}      # イベント → 残す記事の id
    for r in rows:
        eid = found.get(r["id"])
        if eid is None or eid not in evs:
            continue
        if eid not in keep or (evs[eid].rep_id == r["id"]):
            keep[eid] = r["id"]
    out = []
    for r in rows:
        eid = found.get(r["id"])
        if eid is None or eid not in evs:
            out.append(r)
        elif keep[eid] == r["id"]:
            ev = evs[eid]
            r["event"] = {"id": ev.id, "others": max(0, ev.n_articles - 1), "sources": ev.n_sources, "primary": bool(ev.has_primary)}
            out.append(r)
    return out


def counts(db: Session, since: datetime, until: datetime | None = None) -> dict:
    """独立したイベントの数（記事の公開が since〜until の間）: イベント（2 件以上のまとまり）の数 ＋ どのイベントにも入らない記事の数。
    events は、その間に公開された記事を 1 件以上含むイベント。members は、イベントに入っている記事（その間に公開されたもの）の数。"""
    lo = _naive(since)
    hi = _naive(until) if until else None
    cond = [NewsItem.published_at >= lo, _eligible()] + ([NewsItem.published_at < hi] if hi else [])
    total = int(db.scalar(select(func.count(NewsItem.id)).where(*cond)) or 0)
    j = select(func.count(EventArticle.article_id), func.count(func.distinct(EventArticle.event_id))).join(NewsItem, NewsItem.id == EventArticle.article_id).where(*cond)
    members, events = db.execute(j).one()
    singles = max(0, total - int(members or 0))
    return {"articles": total, "events": int(events or 0), "singles": singles, "independent": int(events or 0) + singles, "members": int(members or 0)}


def summary_targets(db: Session, limit: int = 40) -> list[Event]:
    """要約の対象: 記事が 3 件以上・出どころが 2 以上で、まだ要約が無く、失敗が 3 回未満のイベント（新しい順）。まとめ書きを待っている要約は除く。"""
    from noesis import writer

    rows = db.scalars(select(Event).where(Event.n_articles >= SUMMARY_MIN_ARTICLES, Event.n_sources >= SUMMARY_MIN_SOURCES, Event.summary == "",
                                          Event.summary_tries < SUMMARY_MAX_TRIES).order_by(Event.last_at.desc(), Event.id.desc()).limit(limit + 40)).all()
    coord = writer.get()
    out = []
    for ev in rows:
        pending = coord.pending_event_summary(ev.id)
        if pending and (pending.get("summary") or int(pending.get("tries", 0)) + int(ev.summary_tries or 0) >= SUMMARY_MAX_TRIES):
            continue
        out.append(ev)
    return out[:limit]


def summary_inputs(db: Session, ev: Event, *, max_articles: int = 8) -> list[dict]:
    """要約の材料: イベントの記事（代表が先・古い順）の題・出どころ・概要（LLM の訳があればそれ）。"""
    rows = db.execute(select(NewsItem).join(EventArticle, EventArticle.article_id == NewsItem.id).where(EventArticle.event_id == ev.id)
                      .order_by(NewsItem.published_at.asc(), NewsItem.id.asc())).scalars().all()
    rows.sort(key=lambda a: a.id != ev.rep_id)
    return [{"id": a.id, "title": a.title, "source": a.source, "summary": a.summary_ja or a.summary or ""} for a in rows[:max_articles]]


# ---- 作り直しの入口 ----

META_KEY = "events_v"
VERSION = "1"


def rebuild(reason: str = "manual") -> dict:
    """書き手のスレッドで作り直す（管理者の操作・初回）。"""
    from noesis import analytics, db as news_db, writer

    def do() -> dict:
        with news_db.session() as db:
            info = rebuild_in(db)
            analytics._set_meta(db, META_KEY, VERSION)  # noqa: SLF001
            db.commit()
        return info

    return writer.run(f"news.events:{reason}", do)


def ensure(db: Session) -> None:
    """イベントの表がまだ作られていない（既存のデータ・初回）なら、既存の記事から作る。読みの前に。休止中は作らない。"""
    from noesis import analytics, rest

    if analytics._meta(db, META_KEY) == VERSION or rest.active():  # noqa: SLF001
        return
    rebuild("auto")


def diag(db: Session) -> dict:
    """診断: イベントの数・要約の済んだ数・要約待ち（対象で未）・要約を諦めた数・「今日の傾向」の最新の日。"""
    from noesis import trend

    total = int(db.scalar(select(func.count(Event.id))) or 0)
    done = int(db.scalar(select(func.count(Event.id)).where(Event.summary != "")) or 0)
    eligible = [Event.n_articles >= SUMMARY_MIN_ARTICLES, Event.n_sources >= SUMMARY_MIN_SOURCES, Event.summary == ""]
    waiting = int(db.scalar(select(func.count(Event.id)).where(*eligible, Event.summary_tries < SUMMARY_MAX_TRIES)) or 0)
    gave_up = int(db.scalar(select(func.count(Event.id)).where(*eligible, Event.summary_tries >= SUMMARY_MAX_TRIES)) or 0)
    note = trend.latest(db)
    return {"events": total, "summarized": done, "summary_waiting": waiting, "summary_gave_up": gave_up, "trend_note_day": note["day"] if note else "", "trend_note_slot": note["slot"] if note else None}
