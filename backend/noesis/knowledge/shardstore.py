"""分野 1 つの DB の形と SQL。索引（index.sqlite3）と本体（body.sqlite3）を別のファイルにする。

- **索引**（小さい・常に開ける）: docs（題・識別子・区分・policy・要旨）・docs_bi（題と要旨の全文検索。**2 文字ずつ（bigram）の 1 つの索引**＝日本語は 2 文字以上の部分一致・英数字は語〔porter〕。中身を持たない FTS5）・vecs（チャンクごとの埋め込みの INT8）・change_log（/changes の分野ごとの配り）。
- **本体**（大きい・要るときだけ開く）: bodies（本文）・chunks（チャンク）・chunks_bi（チャンクの全文検索。同じ bigram の 1 つの索引。rowid = doc_id * 2^24 + ord）。
- **書く関数（write_document・remove_document）は knowledge/intake.py だけが呼ぶ**（tests/test_knowledge_shards.py が入口の外からの呼び出しと、docs などへの書き込みの SQL をコードで検出する）。
- 同じ内容を 2 回書いても結果は同じ（sha が同じなら何もしない。PC の送り待ちの再送のため）。
- 古い DB（trigram の docs_fts・chunks_fts と `*_fts_word`）は、開くとき 1 回だけ正本（docs・chunks の行）から bigram の索引を作り直して古い表を捨てる（1 つの取引＝途中で落ちたら元のまま・次に開くとき再開。meta の fts が印）。
- 文書は版で積み増す: 同じ識別子への書き込みは上書きし、version と updated_at を更新する。消すときは墓標（change_log の op=delete）。
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3

import numpy as np

from noesis import timeutil
from noesis import ja_normalize, searchindex

# 日本語の全文検索は bigram（CJK の連なりを Python で 2 文字ずつに切り、空白で区切って unicode61 に入れる）。実測（ニュースの写し 13,302 件・2026-11-30）で trigram より
# 2 字の語が引ける（Recall@10 0.00→0.99）・索引が約 3 分の 1・p50 約 1 ms。英数字の語はそのまま語（porter の語幹）として入る。
TOKENIZE = "porter unicode61 remove_diacritics 2"
FTS_VERSION = "bi2"      # bi2: 新旧字体・字の間の空白の寄せ（ja_normalize）を入れた。古い索引は開くとき 1 回だけ作り直す
CHUNK_SPAN = 1 << 24        # チャンクの索引の rowid = doc_id * CHUNK_SPAN + ord（中身を持たない表なので、消すときに rowid が要る）
_CJK = "぀-ヿ㐀-鿿ｦ-ﾟ々ー"
_RUN = re.compile(f"[{_CJK}]+")
_TOKEN = re.compile(r"\w")

INDEX_FILE, BODY_FILE = "index.sqlite3", "body.sqlite3"
CHANGE_LIMIT_DEFAULT, CHANGE_LIMIT_MAX = 200, 1000
VEC_BATCH = 4000
VEC_DIM_MAX = 4096
_NOW = "strftime('%Y-%m-%dT%H:%M:%SZ','now')"

INDEX_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS docs (
  id INTEGER PRIMARY KEY, ident TEXT NOT NULL UNIQUE, kind TEXT NOT NULL, title TEXT NOT NULL DEFAULT '', url TEXT NOT NULL DEFAULT '',
  source TEXT NOT NULL DEFAULT '', published_at TEXT, version TEXT NOT NULL DEFAULT '',
  sensitivity TEXT NOT NULL, ai_use TEXT NOT NULL, store_fulltext INTEGER NOT NULL DEFAULT 1,
  policy TEXT NOT NULL DEFAULT '{{}}', basis TEXT NOT NULL DEFAULT '', abstract TEXT NOT NULL DEFAULT '', meta TEXT NOT NULL DEFAULT '{{}}',
  sha TEXT NOT NULL DEFAULT '', n_chunks INTEGER NOT NULL DEFAULT 0, body_chars INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL DEFAULT ({_NOW}), updated_at TEXT NOT NULL DEFAULT ({_NOW}));
CREATE INDEX IF NOT EXISTS ix_docs_kind ON docs(kind);
CREATE VIRTUAL TABLE IF NOT EXISTS docs_bi USING fts5(title, abstract, content='', contentless_delete=1, tokenize='{TOKENIZE}');
CREATE TABLE IF NOT EXISTS vecs (doc_id INTEGER NOT NULL, ord INTEGER NOT NULL, dim INTEGER NOT NULL, scale REAL NOT NULL, vec BLOB NOT NULL, PRIMARY KEY (doc_id, ord)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS change_log (seq INTEGER PRIMARY KEY AUTOINCREMENT, doc_id INTEGER NOT NULL UNIQUE, op TEXT NOT NULL, at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""
BODY_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS bodies (doc_id INTEGER PRIMARY KEY, text TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS chunks (doc_id INTEGER NOT NULL, ord INTEGER NOT NULL, text TEXT NOT NULL, locator TEXT NOT NULL DEFAULT '{{}}', PRIMARY KEY (doc_id, ord)) WITHOUT ROWID;
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_bi USING fts5(text, content='', contentless_delete=1, tokenize='{TOKENIZE}');
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


_now = timeutil.now_iso


def connect(path, schema: str) -> sqlite3.Connection:
    """DB を開く（無ければ作る・形を整える）。スレッドをまたいで使うので、呼ぶ側（pool）が分野ごとの鍵で直列にする。古い DB（trigram の索引）は 1 回だけ bigram へ作り直す。"""
    conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.executescript(schema)
    _migrate_bigram(conn)
    return conn


def norm(text: str) -> str:
    """索引・問い合わせの寄せ（NFKC・小文字・新旧字体・字の間の空白。ja_normalize の 1 つの関数）。"""
    return ja_normalize.normalize(text, fold_case=True)


def bigrams(text: str) -> str:
    """索引・問いに入れる形。CJK の連なりは 2 文字ずつ（1 文字の連なりはそのまま）、ほかはそのまま（unicode61 が語に切る）。NFKC・小文字にそろえる。"""
    text = norm(text)
    out, pos = [], 0
    for m in _RUN.finditer(text):
        out.append(text[pos:m.start()])
        s = m.group()
        out.append(" ".join(s[i:i + 2] for i in range(len(s) - 1)) if len(s) > 1 else s)
        pos = m.end()
    out.append(text[pos:])
    return " ".join(out)


# 古い DB（trigram の docs_fts・chunks_fts と *_fts_word）を開いたとき、正本（docs・chunks の行）から bigram の索引を 1 回だけ作り直して古い表を捨てる。
# 1 つの取引（落ちたら元のまま・次に開くとき最初から。新しい索引は印が付くまで空として扱うので、半端な索引で引かない）。印は meta の fts。
_LEGACY = {"docs_fts", "docs_fts_word", "chunks_fts", "chunks_fts_word"}


def _migrate_bigram(conn: sqlite3.Connection) -> None:
    if (conn.execute("SELECT value FROM meta WHERE key = 'fts'").fetchone() or [None])[0] == FTS_VERSION:
        return
    have = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    conn.execute("BEGIN IMMEDIATE")
    try:
        if "docs" in have:
            conn.execute("DELETE FROM docs_bi")
            conn.executemany("INSERT INTO docs_bi (rowid, title, abstract) VALUES (?, ?, ?)",
                             ((r[0], bigrams(r[1]), bigrams(r[2])) for r in conn.execute("SELECT id, title, abstract FROM docs")))
        if "chunks" in have:
            conn.execute("DELETE FROM chunks_bi")
            conn.executemany("INSERT INTO chunks_bi (rowid, text) VALUES (?, ?)",
                             ((r[0] * CHUNK_SPAN + r[1], bigrams(r[2])) for r in conn.execute("SELECT doc_id, ord, text FROM chunks")))
        for t in sorted(_LEGACY & have):
            conn.execute(f"DROP TABLE {t}")
        conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('fts', ?)", (FTS_VERSION,))
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise


# ---- 埋め込み（INT8） ----

def quantize(vec) -> tuple[float, bytes]:
    """float のベクトルを INT8 へ（scale = 最大の絶対値 / 127）。"""
    a = np.asarray(vec, dtype=np.float32)
    if a.ndim != 1 or not 1 <= a.size <= VEC_DIM_MAX or not np.all(np.isfinite(a)):
        raise ValueError("埋め込みの形が正しくありません")
    peak = float(np.max(np.abs(a))) or 1.0
    scale = peak / 127.0
    return scale, np.clip(np.rint(a / scale), -127, 127).astype(np.int8).tobytes()


def vec_search(idx: sqlite3.Connection, query, limit: int = 20) -> list[tuple[int, int, float]]:
    """総当たりのコサイン類似（INT8 を戻して比べる）。[(doc_id, ord, score)]。PC が止まっていても動く・遅くてよい前提。"""
    q = np.asarray(query, dtype=np.float32)
    norm = float(np.linalg.norm(q))
    if q.ndim != 1 or not 1 <= q.size <= VEC_DIM_MAX or norm == 0 or not np.isfinite(norm):
        raise ValueError("問いの埋め込みの形が正しくありません")
    q = q / norm
    best: list[tuple[float, int, int]] = []
    last = (-1, -1)
    while True:
        rows = idx.execute("SELECT doc_id, ord, dim, scale, vec FROM vecs WHERE (doc_id, ord) > (?, ?) ORDER BY doc_id, ord LIMIT ?", (*last, VEC_BATCH)).fetchall()
        if not rows:
            break
        last = (rows[-1][0], rows[-1][1])
        for r in rows:
            if r["dim"] != q.size:
                continue
            v = np.frombuffer(r["vec"], dtype=np.int8).astype(np.float32)
            n = float(np.linalg.norm(v))
            if n:
                best.append((float(v @ q) / n, r["doc_id"], r["ord"]))
        best = sorted(best, reverse=True)[:limit]
    return [(d, o, s) for s, d, o in best]


# ---- 書く（intake だけが呼ぶ） ----

def content_sha(rec: dict, body: str | None, chunks: list[dict], vectors: list | None) -> str:
    h = hashlib.sha256()
    h.update(json.dumps({k: rec.get(k) for k in ("kind", "title", "url", "source", "published_at", "version", "sensitivity", "ai_use", "store_fulltext", "policy", "basis", "abstract", "meta")},
                        ensure_ascii=False, sort_keys=True, default=str).encode())
    h.update((body or "").encode())
    for c in chunks:
        h.update(json.dumps([c["text"], c.get("locator") or {}], ensure_ascii=False, sort_keys=True).encode())
    for v in vectors or []:
        h.update(np.asarray(v, dtype=np.float32).tobytes())
    return h.hexdigest()


def write_document(idx: sqlite3.Connection, body: sqlite3.Connection | None, rec: dict, *, text_body: str | None, chunks: list[dict], vectors: list | None) -> dict:
    """文書を 1 件書く（索引と本体）。同じ内容なら何もしない。戻り値 {"id", "created", "unchanged"}。呼び出し側（intake）が分野の鍵を持っている前提。
    body が None のときは本体を書かない（rec["store_fulltext"] が偽のとき。保存が許されない文書）。"""
    sha = content_sha(rec, text_body, chunks, vectors)
    row = idx.execute("SELECT id, sha FROM docs WHERE ident = ?", (rec["ident"],)).fetchone()
    if row and row["sha"] == sha:
        return {"id": row["id"], "created": False, "unchanged": True}
    packed = []
    for i, v in enumerate(vectors or []):
        scale, blob = quantize(v)
        packed.append((i, len(blob), scale, blob))
    idx.execute("BEGIN IMMEDIATE")
    try:
        cols = ("kind", "title", "url", "source", "published_at", "version", "sensitivity", "ai_use", "store_fulltext", "policy", "basis", "abstract", "meta")
        vals = [rec.get(c) for c in cols]
        vals[cols.index("store_fulltext")] = 1 if rec.get("store_fulltext") else 0
        for c in ("policy", "meta"):
            vals[cols.index(c)] = json.dumps(rec.get(c) or {}, ensure_ascii=False, sort_keys=True)
        n_chars = len(text_body or "")
        if row:
            doc_id, created = row["id"], False
            idx.execute(f"UPDATE docs SET {', '.join(c + ' = ?' for c in cols)}, sha = ?, n_chunks = ?, body_chars = ?, updated_at = {_NOW} WHERE id = ?",
                        (*vals, sha, len(chunks), n_chars, doc_id))
            idx.execute("DELETE FROM docs_bi WHERE rowid = ?", (doc_id,))
            idx.execute("DELETE FROM vecs WHERE doc_id = ?", (doc_id,))
        else:
            cur = idx.execute(f"INSERT INTO docs (ident, {', '.join(cols)}, sha, n_chunks, body_chars) VALUES (?, {', '.join('?' * len(cols))}, ?, ?, ?)",
                              (rec["ident"], *vals, sha, len(chunks), n_chars))
            doc_id, created = int(cur.lastrowid), True
        idx.execute("INSERT INTO docs_bi (rowid, title, abstract) VALUES (?, ?, ?)", (doc_id, bigrams(rec.get("title") or ""), bigrams(rec.get("abstract") or "")))
        idx.executemany("INSERT INTO vecs (doc_id, ord, dim, scale, vec) VALUES (?, ?, ?, ?, ?)", [(doc_id, o, d, s, b) for o, d, s, b in packed])
        idx.execute("INSERT OR REPLACE INTO change_log (doc_id, op, at) VALUES (?, 'upsert', ?)", (doc_id, _now()))
        if body is not None:
            _write_body(body, doc_id, text_body, chunks)
        idx.execute("COMMIT")
    except Exception:
        idx.execute("ROLLBACK")
        raise
    return {"id": doc_id, "created": created, "unchanged": False}


def _write_body(body: sqlite3.Connection, doc_id: int, text_body: str | None, chunks: list[dict]) -> None:
    body.execute("BEGIN IMMEDIATE")
    try:
        _drop_body(body, doc_id)
        if text_body:
            body.execute("INSERT INTO bodies (doc_id, text) VALUES (?, ?)", (doc_id, text_body))
        for i, c in enumerate(chunks):
            body.execute("INSERT INTO chunks (doc_id, ord, text, locator) VALUES (?, ?, ?, ?)", (doc_id, i, c["text"], json.dumps(c.get("locator") or {}, ensure_ascii=False, sort_keys=True)))
            body.execute("INSERT INTO chunks_bi (rowid, text) VALUES (?, ?)", (doc_id * CHUNK_SPAN + i, bigrams(c["text"])))
        body.execute("COMMIT")
    except Exception:
        body.execute("ROLLBACK")
        raise


def _drop_body(body: sqlite3.Connection, doc_id: int) -> None:
    body.executemany("DELETE FROM chunks_bi WHERE rowid = ?", [(doc_id * CHUNK_SPAN + r[0],) for r in body.execute("SELECT ord FROM chunks WHERE doc_id = ?", (doc_id,))])      # 索引は中身を持たない＝行から rowid を作って消す
    body.execute("DELETE FROM bodies WHERE doc_id = ?", (doc_id,))
    body.execute("DELETE FROM chunks WHERE doc_id = ?", (doc_id,))


def remove_document(idx: sqlite3.Connection, body: sqlite3.Connection | None, doc_id: int) -> bool:
    """文書を消して墓標（op=delete）を残す。無ければ False。"""
    if idx.execute("SELECT 1 FROM docs WHERE id = ?", (doc_id,)).fetchone() is None:
        return False
    idx.execute("BEGIN IMMEDIATE")
    try:
        idx.execute("DELETE FROM docs WHERE id = ?", (doc_id,))
        idx.execute("DELETE FROM docs_bi WHERE rowid = ?", (doc_id,))
        idx.execute("DELETE FROM vecs WHERE doc_id = ?", (doc_id,))
        idx.execute("INSERT OR REPLACE INTO change_log (doc_id, op, at) VALUES (?, 'delete', ?)", (doc_id, _now()))
        if body is not None:
            body.execute("BEGIN IMMEDIATE")
            _drop_body(body, doc_id)
            body.execute("COMMIT")
        idx.execute("COMMIT")
    except Exception:
        idx.execute("ROLLBACK")
        raise
    return True


def prefix_bounds(prefix: str) -> tuple[str, str]:
    """識別子の前方一致を、索引の効く範囲（lo <= ident < hi）にする。LIKE は大文字小文字を区別せず索引が効かないので使わない。"""
    return prefix, prefix[:-1] + chr(ord(prefix[-1]) + 1)


def prefix_ids(idx: sqlite3.Connection, prefix: str, limit: int) -> list[int]:
    """識別子が prefix で始まる文書の id（小さい順・limit 件）。消した後にもう一度呼ぶと続きが返る（途中で止まっても同じ呼び方で再開できる）。"""
    lo, hi = prefix_bounds(prefix)
    return [int(r[0]) for r in idx.execute("SELECT id FROM docs WHERE ident >= ? AND ident < ? ORDER BY id LIMIT ?", (lo, hi, int(limit)))]


def prefix_counts(idx: sqlite3.Connection, prefix: str) -> dict:
    """識別子が prefix で始まる文書の数と、段（meta.stage）ごとの数・本文の字数・埋め込みの数（消す前の見積り。読むだけ）。"""
    lo, hi = prefix_bounds(prefix)
    r = idx.execute("SELECT COUNT(*) AS n, COALESCE(SUM(body_chars), 0) AS chars FROM docs WHERE ident >= ? AND ident < ?", (lo, hi)).fetchone()
    stages = {(x[0] or "P0"): x[1] for x in idx.execute("SELECT json_extract(meta, '$.stage'), COUNT(*) FROM docs WHERE ident >= ? AND ident < ? GROUP BY 1", (lo, hi))}
    vecs = idx.execute("SELECT COUNT(*) FROM vecs WHERE doc_id IN (SELECT id FROM docs WHERE ident >= ? AND ident < ?)", (lo, hi)).fetchone()[0]
    return {"docs": r["n"], "body_chars": r["chars"], "stages": stages, "vectors": vecs}


def remove_many(idx: sqlite3.Connection, body: sqlite3.Connection | None, doc_ids: list[int]) -> int:
    """文書をまとめて消して墓標を残す（remove_document の複数版。索引・本体それぞれ 1 つの取引）。消した数を返す。無い id は飛ばす。"""
    ids = [int(i) for i in doc_ids]
    if not ids:
        return 0
    marks = ",".join("?" * len(ids))
    have = [int(r[0]) for r in idx.execute(f"SELECT id FROM docs WHERE id IN ({marks})", ids)]
    if not have:
        return 0
    idx.execute("BEGIN IMMEDIATE")
    try:
        at = _now()
        for doc_id in have:
            idx.execute("DELETE FROM docs WHERE id = ?", (doc_id,))
            idx.execute("DELETE FROM docs_bi WHERE rowid = ?", (doc_id,))
            idx.execute("DELETE FROM vecs WHERE doc_id = ?", (doc_id,))
            idx.execute("INSERT OR REPLACE INTO change_log (doc_id, op, at) VALUES (?, 'delete', ?)", (doc_id, at))
        if body is not None:
            body.execute("BEGIN IMMEDIATE")
            try:
                for doc_id in have:
                    _drop_body(body, doc_id)
                body.execute("COMMIT")
            except Exception:
                body.execute("ROLLBACK")
                raise
        idx.execute("COMMIT")
    except Exception:
        idx.execute("ROLLBACK")
        raise
    return len(have)


# ---- 読む ----

def doc_row(r: sqlite3.Row) -> dict:
    return {"id": r["id"], "ident": r["ident"], "kind": r["kind"], "title": r["title"], "url": r["url"], "source": r["source"], "published_at": r["published_at"],
            "version": r["version"], "sensitivity": r["sensitivity"], "ai_use": r["ai_use"], "store_fulltext": bool(r["store_fulltext"]), "policy": json.loads(r["policy"] or "{}"),
            "basis": r["basis"], "abstract": r["abstract"], "meta": json.loads(r["meta"] or "{}"), "n_chunks": r["n_chunks"], "body_chars": r["body_chars"],
            "created_at": r["created_at"], "updated_at": r["updated_at"]}


def get_doc(idx: sqlite3.Connection, doc_id: int) -> dict | None:
    r = idx.execute("SELECT * FROM docs WHERE id = ?", (doc_id,)).fetchone()
    return doc_row(r) if r else None


def get_docs(idx: sqlite3.Connection, ids: list[int]) -> dict[int, dict]:
    out: dict[int, dict] = {}
    for i in range(0, len(ids), 400):
        part = ids[i:i + 400]
        for r in idx.execute(f"SELECT * FROM docs WHERE id IN ({','.join('?' * len(part))})", part):
            out[r["id"]] = doc_row(r)
    return out


def _like(q: str) -> str:
    return "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


DOC_WEIGHTS, CHUNK_WEIGHTS = "4.0, 1.0", "1.0"      # bm25 の列の重み（題 > 要旨。チャンクは本文 1 列）
TERMS_MAX = 8           # 1 つの問いで使う語の数
PER_TERM = 2000         # 語ごとに集める候補の上限（BM25 の良い順。ありふれた語で候補が膨らまない上限）
DOC_BOOST = 0.2         # 題・要旨の一致の重み（本文のチャンクを 1 とする。要旨は本文の抜き書きのことが多く、同じ語を二重に数えると雑音が上がる＝実測で 0.1〜0.2 が最良）
PHRASE_BOOST = 2.0      # 問い全体の句の一致の加点（語がばらばらに当たった文書より、句がそのまま当たった文書を上に）
SHORT_BOOST = 0.3       # 1 字の語が候補に含まれるときの小さな加点（含む語の数には数える）
LIKE_ROWS = 2000        # 語が全部 1 字のときに LIKE で見る行の上限（新しい順）


def _query(q: str) -> str:
    return " ".join(str(q or "").split())[:200]


def _phrase(term: str) -> str:
    """FTS5 の句。ニュースの searchindex と同じ作り（searchindex.phrase）。"""
    return searchindex.phrase(term)


def _split(q: str) -> tuple[list[str], list[str]]:
    """問いを語に分ける（NFKC・小文字・空白で区切る・重複なし・最大 TERMS_MAX）。(索引で引く語, 1 字の語)。
    索引で引く語は bigram の並び（CJK は 2 文字ずつの句・英数字は語）に直した文字列。1 字の語・記号だけの語は索引で引かない（本文・題・要旨に含まれるかを後で見る）。"""
    seen: list[str] = []
    for t in (norm(x) for x in q.split()):      # 語に分けてから寄せる（寄せは CJK の間の空白を除くので、先に norm すると語がつながる）
        if t and t not in seen:
            seen.append(t)
    keyed, short = [], []
    for t in seen[:TERMS_MAX]:
        b = bigrams(t)
        (keyed if len(t) >= 2 and _TOKEN.search(b) else short).append(t)
    return keyed, short


def _per_term(conn: sqlite3.Connection, table: str, terms: list[str], weights: str) -> dict[str, dict[int, float]]:
    """語ごとの {rowid: 点}（その語の最良を 1 に正規化。大きいほど合う）。"""
    out: dict[str, dict[int, float]] = {}
    for t in terms:
        rows = conn.execute(f"SELECT rowid, -bm25({table}, {weights}) FROM {table} WHERE {table} MATCH ? ORDER BY 2 DESC LIMIT ?", (_phrase(bigrams(t)), PER_TERM)).fetchall()
        top = rows[0][1] if rows else 0.0
        out[t] = {r[0]: (r[1] / top if top > 0 else 0.0) for r in rows}
    return out


def _combine(per: dict[str, dict[int, float]]) -> tuple[dict[int, float], dict[int, set[str]]]:
    """語ごとの点を足した点と、合った語の集まり（rowid ごと）。"""
    score: dict[int, float] = {}
    hit: dict[int, set[str]] = {}
    for t, m in per.items():
        for rid, v in m.items():
            score[rid] = score.get(rid, 0.0) + v
            hit.setdefault(rid, set()).add(t)
    return score, hit


def _phrase_boost(conn: sqlite3.Connection, table: str, keyed: list[str], weights: str, score: dict[int, float]) -> None:
    """語が 2 つ以上のとき、問い全体が空白どおりの並びで当たる行に PHRASE_BOOST を足す（語が 1 つなら句はもう語そのもの）。"""
    if len(keyed) < 2:
        return
    rows = conn.execute(f"SELECT rowid, -bm25({table}, {weights}) FROM {table} WHERE {table} MATCH ? ORDER BY 2 DESC LIMIT ?", (_phrase(bigrams(" ".join(keyed))), PER_TERM)).fetchall()
    if rows and rows[0][1] > 0:
        for rid, v in rows:
            score[rid] = score.get(rid, 0.0) + PHRASE_BOOST * v / rows[0][1]


def _snippet(text: str, terms: list[str], before: int = 30, after: int = 70) -> str:
    """当たった語の最初の位置の前後を抜く（FTS の snippet() は行ごとに MATCH をやり直して遅いので、取り出した本文から切る）。"""
    low = text.lower()
    pos = [p for p in (low.find(t) for t in terms) if p >= 0]
    if not pos and terms:        # 全角・半角などの違いで見つからないとき（索引は NFKC）は、そろえた本文で
        text = low = norm(text)
        pos = [p for p in (low.find(t) for t in terms) if p >= 0]
    start = max(0, min(pos) - before) if pos else 0
    cut = text[start:start + before + after].replace("\n", " ")
    return ("…" if start else "") + cut + ("…" if start + before + after < len(text) else "")


def _rows_by_id(conn: sqlite3.Connection, sql: str, ids: list[int]) -> list[sqlite3.Row]:
    out: list[sqlite3.Row] = []
    for i in range(0, len(ids), 400):
        part = ids[i:i + 400]
        out += conn.execute(sql.format(",".join("?" * len(part))), part).fetchall()
    return out


def _short_in(text: str, short: list[str]) -> set[str]:
    low = norm(text)
    return {t for t in short if t in low}


def search_text(idx: sqlite3.Connection, body: sqlite3.Connection | None, q: str, limit: int = 30) -> tuple[list[int], dict[int, str]]:
    """題・要旨（と、body を渡したときは本文のチャンク）を、bigram の 1 つの索引で探して並べる。戻り値 (doc id の良い順, {doc id: 当たったチャンクの抜粋})。
    問いは空白で語に分ける。語ごとに BM25（最良を 1 に正規化）を足した点で、**合う語の数が多い順 → 点の順**に並べる（全部の語を含む文書が無くても 0 件にしない）。
    問い全体の句の一致は加点（PHRASE_BOOST）・題要旨は本文の補助（DOC_BOOST）。1 字の語は索引で引かず、候補に含まれるかで数える（全部が 1 字なら LIKE）。"""
    q = _query(q)
    keyed, short = _split(q)
    if not (keyed or short):
        return [], {}
    snips: dict[int, str] = {}
    terms = keyed + short
    if not keyed:
        return _like_search(idx, body, short, limit)
    dscore, dhit = _combine(_per_term(idx, "docs_bi", keyed, DOC_WEIGHTS))
    if body is None:      # 句の一致は、本文を探すときは本文だけで引く（題・要旨は本文の抜き書きで、句が当たるなら本文にも当たる）。索引だけのときは題・要旨で引く
        _phrase_boost(idx, "docs_bi", keyed, DOC_WEIGHTS, dscore)
    score = {d: DOC_BOOST * v for d, v in dscore.items()}
    hit: dict[int, set[str]] = {d: set(h) for d, h in dhit.items()}
    best: dict[int, int] = {}      # 文書ごとの最良のチャンクの rowid
    if body is not None:
        cscore, chit = _combine(_per_term(body, "chunks_bi", keyed, CHUNK_WEIGHTS))
        _phrase_boost(body, "chunks_bi", keyed, CHUNK_WEIGHTS, cscore)
        top: dict[int, float] = {}
        for rid, v in cscore.items():
            d = rid // CHUNK_SPAN
            hit.setdefault(d, set()).update(chit.get(rid, ()))
            if v > top.get(d, -1.0):
                top[d], best[d] = v, rid
        for d, v in top.items():
            score[d] = score.get(d, 0.0) + v
    texts: dict[int, str] = {}      # 最良のチャンクの本文（rowid → 本文）
    if short and score:
        for r in _rows_by_id(idx, "SELECT id, title || ' ' || abstract AS t FROM docs WHERE id IN ({})", list(score)):
            m = _short_in(r["t"], short) - hit.get(r["id"], set())
            if m:
                hit.setdefault(r["id"], set()).update(m)
                score[r["id"]] += SHORT_BOOST * len(m)
        if best:
            for rid, text in _chunk_texts(body, list(best.values())).items():
                texts[rid] = text
                d = rid // CHUNK_SPAN
                m = _short_in(text, short) - hit.get(d, set())
                if m:
                    hit.setdefault(d, set()).update(m)
                    score[d] += SHORT_BOOST * len(m)
    ids = sorted(score, key=lambda k: (-len(hit.get(k, ())), -score[k], k))[:limit]
    want = [best[d] for d in ids if d in best and best[d] not in texts]
    if want:
        texts.update(_chunk_texts(body, want))
    for d in ids:
        if d in best and best[d] in texts:
            snips[d] = _snippet(texts[best[d]], terms)
    return ids, snips


def _chunk_texts(body: sqlite3.Connection, rowids: list[int]) -> dict[int, str]:
    """チャンクの本文（索引は中身を持たないので chunks の行から取る）。"""
    out: dict[int, str] = {}
    for rid in rowids:
        r = body.execute("SELECT text FROM chunks WHERE doc_id = ? AND ord = ?", (rid // CHUNK_SPAN, rid % CHUNK_SPAN)).fetchone()
        if r:
            out[rid] = r[0]
    return out


def _like_search(idx: sqlite3.Connection, body: sqlite3.Connection | None, short: list[str], limit: int) -> tuple[list[int], dict[int, str]]:
    """語が全部 1 字（索引で引けない）のとき: どれかを含む文書を LIKE で探し、含む語の数の多い順（同数なら新しい順）に並べる。"""
    cond = " OR ".join("title LIKE ? ESCAPE '\\' OR abstract LIKE ? ESCAPE '\\'" for _ in short)
    args = [x for t in short for x in (_like(t), _like(t))]
    hit: dict[int, set[str]] = {}
    for r in idx.execute(f"SELECT id, title, abstract FROM docs WHERE {cond} ORDER BY id DESC LIMIT ?", (*args, LIKE_ROWS)):
        hit[r["id"]] = _short_in(r["title"] + " " + r["abstract"], short)
    titled = set(hit)
    snips: dict[int, str] = {}
    if body is not None:
        cc = " OR ".join("text LIKE ? ESCAPE '\\'" for _ in short)
        for r in body.execute(f"SELECT doc_id, text FROM chunks WHERE {cc} LIMIT ?", ([_like(t) for t in short] + [LIKE_ROWS])):
            m = _short_in(r["text"], short)
            hit.setdefault(r["doc_id"], set()).update(m)
            if r["doc_id"] not in snips:
                snips[r["doc_id"]] = _snippet(r["text"], short)
        for r in _rows_by_id(idx, "SELECT id, title, abstract FROM docs WHERE id IN ({})", [d for d in hit if d not in titled]):      # 本文だけで当たった文書も、題・要旨に含まれる語を数える
            hit[r["id"]] |= _short_in(r["title"] + " " + r["abstract"], short)
    ids = sorted(hit, key=lambda d: (-len(hit[d]), -d))[:limit]
    return ids, {d: snips[d] for d in ids if d in snips}


def read_body(body: sqlite3.Connection, doc_id: int) -> dict:
    t = body.execute("SELECT text FROM bodies WHERE doc_id = ?", (doc_id,)).fetchone()
    chunks = [{"ord": r["ord"], "text": r["text"], "locator": json.loads(r["locator"] or "{}")} for r in body.execute("SELECT ord, text, locator FROM chunks WHERE doc_id = ? ORDER BY ord", (doc_id,))]
    return {"text": t["text"] if t else None, "chunks": chunks}


def doc_fingerprint(kind: str, title: str, url: str, source: str, body: str | None, chunks: list[dict]) -> str:
    """文書の中身の指紋（sha256）。**ControlDeck の移行（knowledge/noesis_migrate.py）と同じ作り**で、元と Noesis の中身を突き合わせる（N4 の照合）。
    対象は種類・題・URL・出どころ・本文・チャンク（text と locator）。区分・policy・埋め込みは入れない（別に照合する）。"""
    payload = {"k": kind, "t": title, "u": url, "s": source, "b": body or "", "c": [{"x": c["text"], "l": c.get("locator") or {}} for c in chunks]}
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def meta_fingerprint(meta: dict) -> str:
    return hashlib.sha256(json.dumps(meta or {}, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def manifest(idx: sqlite3.Connection, body: sqlite3.Connection | None, after_id: int, limit: int) -> list[dict]:
    """文書の目録（id の順・after_id より後 limit 件）。件数と中身の指紋（fp）・meta の指紋・埋め込みの数・区分。本体を開けないとき（body が None）は fp が空。
    移行の照合と、途中から再開するときの「もう同じ内容が入っている」の判定に使う（読むだけ）。"""
    out = []
    rows = idx.execute("SELECT * FROM docs WHERE id > ? ORDER BY id LIMIT ?", (int(after_id), int(limit))).fetchall()
    for r in rows:
        d = doc_row(r)
        fp = ""
        if body is not None:
            data = read_body(body, d["id"])
            fp = doc_fingerprint(d["kind"], d["title"], d["url"], d["source"], data["text"], data["chunks"])
        n_vecs = idx.execute("SELECT COUNT(*) FROM vecs WHERE doc_id = ?", (d["id"],)).fetchone()[0]
        out.append({"id": d["id"], "ident": d["ident"], "fp": fp, "meta_fp": meta_fingerprint(d["meta"]), "n_chunks": d["n_chunks"], "n_vecs": n_vecs, "body_chars": d["body_chars"],
                    "store_fulltext": d["store_fulltext"], "sensitivity": d["sensitivity"], "ai_use": d["ai_use"], "updated_at": d["updated_at"]})
    return out


def latest_seq(idx: sqlite3.Connection) -> int:
    r = idx.execute("SELECT seq FROM sqlite_sequence WHERE name = 'change_log'").fetchone()
    return int(r[0]) if r else 0


def feed_rows(idx: sqlite3.Connection, cursor: int, limit: int) -> tuple[list[sqlite3.Row], bool]:
    rows = idx.execute("SELECT seq, doc_id, op FROM change_log WHERE seq > ? ORDER BY seq LIMIT ?", (cursor, limit + 1)).fetchall()
    return rows[:limit], len(rows) > limit


def counts(idx: sqlite3.Connection) -> dict:
    r = idx.execute("SELECT COUNT(*) AS n, COALESCE(SUM(body_chars), 0) AS chars, COALESCE(SUM(store_fulltext = 0), 0) AS meta_only FROM docs").fetchone()
    v = idx.execute("SELECT COUNT(*) FROM vecs").fetchone()[0]
    kinds = {x["kind"]: x["n"] for x in idx.execute("SELECT kind, COUNT(*) AS n FROM docs GROUP BY kind")}
    return {"docs": r["n"], "body_chars": r["chars"], "meta_only": r["meta_only"], "vectors": v, "kinds": kinds, "latest_seq": latest_seq(idx)}
