"""分野 1 つの DB の形と SQL。索引（index.sqlite3）と本体（body.sqlite3）を別のファイルにする。

- **索引**（小さい・常に開ける）: docs（題・識別子・区分・policy・要旨）・docs_fts（題と要旨の全文検索。trigram＝日本語・部分一致）・docs_fts_word（同じ列の英語の語の索引。porter。ニュースの searchindex と同じ作り）・vecs（チャンクごとの埋め込みの INT8）・change_log（/changes の分野ごとの配り）。
- **本体**（大きい・要るときだけ開く）: bodies（本文）・chunks（チャンク）・chunks_fts（チャンクの全文検索。trigram）・chunks_fts_word（同じ英語の語の索引）。
- **書く関数（write_document・remove_document）は knowledge/intake.py だけが呼ぶ**（tests/test_knowledge_shards.py が入口の外からの呼び出しと、docs などへの書き込みの SQL をコードで検出する）。
- 同じ内容を 2 回書いても結果は同じ（sha が同じなら何もしない。PC の送り待ちの再送のため）。
- 文書は版で積み増す: 同じ識別子への書き込みは上書きし、version と updated_at を更新する。消すときは墓標（change_log の op=delete）。
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone

import numpy as np

from qnapnewshub import searchindex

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
CREATE VIRTUAL TABLE IF NOT EXISTS docs_fts USING fts5(title, abstract, tokenize='trigram');
CREATE VIRTUAL TABLE IF NOT EXISTS docs_fts_word USING fts5(title, abstract, tokenize='porter unicode61 remove_diacritics 2');
CREATE TABLE IF NOT EXISTS vecs (doc_id INTEGER NOT NULL, ord INTEGER NOT NULL, dim INTEGER NOT NULL, scale REAL NOT NULL, vec BLOB NOT NULL, PRIMARY KEY (doc_id, ord)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS change_log (seq INTEGER PRIMARY KEY AUTOINCREMENT, doc_id INTEGER NOT NULL UNIQUE, op TEXT NOT NULL, at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""
BODY_SCHEMA = """
CREATE TABLE IF NOT EXISTS bodies (doc_id INTEGER PRIMARY KEY, text TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS chunks (doc_id INTEGER NOT NULL, ord INTEGER NOT NULL, text TEXT NOT NULL, locator TEXT NOT NULL DEFAULT '{}', PRIMARY KEY (doc_id, ord)) WITHOUT ROWID;
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(text, doc_id UNINDEXED, ord UNINDEXED, tokenize='trigram');
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts_word USING fts5(text, doc_id UNINDEXED, ord UNINDEXED, tokenize='porter unicode61 remove_diacritics 2');
"""


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def connect(path, schema: str) -> sqlite3.Connection:
    """DB を開く（無ければ作る・形を整える）。スレッドをまたいで使うので、呼ぶ側（pool）が分野ごとの鍵で直列にする。"""
    conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.executescript(schema)
    _backfill_word(conn)
    return conn


# 英語の語の索引を足す前の DB（trigram だけ）を開いたとき、既存の行を 1 回だけ語の索引へ写す（trigram の表が正本。空のときだけ・以後は書き込みが両方へ入れる）
_WORD_PAIRS = (("docs_fts", "docs_fts_word", "title, abstract"), ("chunks_fts", "chunks_fts_word", "text, doc_id, ord"))


def _backfill_word(conn: sqlite3.Connection) -> None:
    have = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    for tri, word, cols in _WORD_PAIRS:
        if word in have and conn.execute(f"SELECT 1 FROM {word} LIMIT 1").fetchone() is None and conn.execute(f"SELECT 1 FROM {tri} LIMIT 1").fetchone() is not None:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(f"INSERT INTO {word} (rowid, {cols}) SELECT rowid, {cols} FROM {tri}")
            conn.execute("COMMIT")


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
            idx.execute("DELETE FROM docs_fts WHERE rowid = ?", (doc_id,))
            idx.execute("DELETE FROM docs_fts_word WHERE rowid = ?", (doc_id,))
            idx.execute("DELETE FROM vecs WHERE doc_id = ?", (doc_id,))
        else:
            cur = idx.execute(f"INSERT INTO docs (ident, {', '.join(cols)}, sha, n_chunks, body_chars) VALUES (?, {', '.join('?' * len(cols))}, ?, ?, ?)",
                              (rec["ident"], *vals, sha, len(chunks), n_chars))
            doc_id, created = int(cur.lastrowid), True
        for t in ("docs_fts", "docs_fts_word"):
            idx.execute(f"INSERT INTO {t} (rowid, title, abstract) VALUES (?, ?, ?)", (doc_id, rec.get("title") or "", rec.get("abstract") or ""))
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
            rid = body.execute("INSERT INTO chunks_fts (text, doc_id, ord) VALUES (?, ?, ?)", (c["text"], doc_id, i)).lastrowid
            body.execute("INSERT INTO chunks_fts_word (rowid, text, doc_id, ord) VALUES (?, ?, ?, ?)", (rid, c["text"], doc_id, i))      # 同じ rowid（2 つの索引の点数を足すため）
        body.execute("COMMIT")
    except Exception:
        body.execute("ROLLBACK")
        raise


def _drop_body(body: sqlite3.Connection, doc_id: int) -> None:
    body.execute("DELETE FROM bodies WHERE doc_id = ?", (doc_id,))
    body.execute("DELETE FROM chunks WHERE doc_id = ?", (doc_id,))
    body.execute("DELETE FROM chunks_fts WHERE doc_id = ?", (doc_id,))
    body.execute("DELETE FROM chunks_fts_word WHERE doc_id = ?", (doc_id,))


def remove_document(idx: sqlite3.Connection, body: sqlite3.Connection | None, doc_id: int) -> bool:
    """文書を消して墓標（op=delete）を残す。無ければ False。"""
    if idx.execute("SELECT 1 FROM docs WHERE id = ?", (doc_id,)).fetchone() is None:
        return False
    idx.execute("BEGIN IMMEDIATE")
    try:
        idx.execute("DELETE FROM docs WHERE id = ?", (doc_id,))
        idx.execute("DELETE FROM docs_fts WHERE rowid = ?", (doc_id,))
        idx.execute("DELETE FROM docs_fts_word WHERE rowid = ?", (doc_id,))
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
CANDIDATES_MIN = 50
DOC_BOOST = 0.2         # 題・要旨の一致の重み（本文のチャンクを 1 とする。要旨は本文の抜き書きのことが多く、同じ語を二重に数えると雑音が上がる＝実測で 0.1〜0.2 が最良）
PHRASE_BOOST = 2.0      # 問い全体の句の一致の加点（語がばらばらに当たった文書より、句がそのまま当たった文書を上に）


def _query(q: str) -> str:
    return " ".join(str(q or "").split())[:200]


def _scores(conn: sqlite3.Connection, tri_t: str, word_t: str, q: str, groups: dict, weights: str, limit: int, *, phrase: bool = True) -> dict[int, float]:
    """rowid → 点（大きいほど合う）。問いを語に分けた OR の BM25（最良を 1 に正規化）＋問い全体の句の一致の加点（PHRASE_BOOST）。
    日本語の語（3 文字以上）は trigram・英語の語は porter の語の索引。ニュースの searchindex と同じ分け方・同じ順位づけ（rank_any）を使い回す。
    3 文字未満の語は索引で引けないので、ほかに語があれば使わない（語が全部短いときは呼ぶ側が LIKE）。"""
    lim = max(limit * 5, CANDIDATES_MIN)
    rows = searchindex.rank_any(None, tri_t, word_t, groups["tri"], groups["word"], [], lim, weights=weights, execute=conn.execute)
    out = {rid: sc / rows[0][1] for rid, sc in rows if rows[0][1] > 0}
    if phrase and len(q) >= 3 and not (len(groups["tri"]) == 1 and not groups["word"] and not groups["short"]):      # 日本語の語 1 つだけなら OR がそのまま句。それ以外は句の一致を別に引く（英語の語の途中や記号まじり〔URL など〕は語の索引で引けないので、部分一致のこちらが拾う）
        ph = [(r[0], -float(r[1])) for r in conn.execute(f"SELECT rowid, bm25({tri_t}, {weights}) FROM {tri_t} WHERE {tri_t} MATCH ? ORDER BY 2 LIMIT ?", (searchindex.phrase(q), lim))]
        for rid, sc in ph:
            out[rid] = out.get(rid, 0.0) + PHRASE_BOOST * sc / ph[0][1] if ph[0][1] > 0 else out.get(rid, 0.0)
    return out


def _snippet(text: str, terms: list[str], before: int = 30, after: int = 70) -> str:
    """当たった語の最初の位置の前後を抜く（FTS の snippet() は行ごとに MATCH をやり直して遅いので、取り出した本文から切る）。"""
    low = text.lower()
    pos = [p for p in (low.find(t) for t in terms) if p >= 0]
    start = max(0, min(pos) - before) if pos else 0
    cut = text[start:start + before + after].replace("\n", " ")
    return ("…" if start else "") + cut + ("…" if start + before + after < len(text) else "")


def search_text(idx: sqlite3.Connection, body: sqlite3.Connection | None, q: str, limit: int = 30) -> tuple[list[int], dict[int, str]]:
    """題・要旨（と、body を渡したときは本文のチャンク）を、語に分けた OR＋BM25（日本語は trigram・英語は語）で探し、句の一致を加点して並べる。
    戻り値 (doc id の良い順, {doc id: 当たったチャンクの抜粋})。語が全部 3 文字未満（「認証」だけ）のときは LIKE。"""
    q = _query(q)
    if not q:
        return [], {}
    groups = searchindex.classify(q)
    snips: dict[int, str] = {}
    if not (groups["tri"] or groups["word"]):
        like = _like(q)
        ids = [r[0] for r in idx.execute("SELECT id FROM docs WHERE title LIKE ? ESCAPE '\\' OR abstract LIKE ? ESCAPE '\\' ORDER BY id DESC LIMIT ?", (like, like, limit))]
        if body is not None:
            for r in body.execute("SELECT doc_id, substr(text, 1, 120) AS snip FROM chunks WHERE text LIKE ? ESCAPE '\\' LIMIT ?", (like, limit)):
                snips.setdefault(r["doc_id"], r["snip"])
                if r["doc_id"] not in ids:
                    ids.append(r["doc_id"])
        return ids[:limit], snips
    # 句の一致（trigram で句を引く＝遅い）は、本文を探すときは本文だけで引く（題・要旨は本文の抜き書きで、句が当たるなら本文にも当たる）。索引だけのときは題・要旨で引く
    score = {d: DOC_BOOST * v for d, v in _scores(idx, "docs_fts", "docs_fts_word", q, groups, DOC_WEIGHTS, limit, phrase=body is None).items()}
    best: dict[int, int] = {}      # 文書ごとの最良のチャンクの rowid
    if body is not None:
        chunks = _scores(body, "chunks_fts", "chunks_fts_word", q, groups, CHUNK_WEIGHTS, limit)
        info = {r["rowid"]: r["doc_id"] for r in body.execute(f"SELECT rowid, doc_id FROM chunks_fts WHERE rowid IN ({','.join('?' * len(chunks))})", list(chunks))} if chunks else {}
        top: dict[int, float] = {}
        for rid, v in chunks.items():
            d = info.get(rid)
            if d is not None and v > top.get(d, -1.0):
                top[d], best[d] = v, rid
        for d, v in top.items():
            score[d] = score.get(d, 0.0) + v
    ids = sorted(score, key=lambda k: (-score[k], k))[:limit]
    if best:
        want = [best[d] for d in ids if d in best]
        texts = {r[0]: r[1] for r in body.execute(f"SELECT rowid, text FROM chunks_fts WHERE rowid IN ({','.join('?' * len(want))})", want)}
        terms = [t.lower() for t in groups["tri"] + groups["word"]]
        for d in ids:
            if d in best and best[d] in texts:
                snips[d] = _snippet(texts[best[d]], terms)
    return ids, snips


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
