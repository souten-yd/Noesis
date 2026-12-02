"""データの増え方に対する SQLite（記事の表＋ contentless FTS5 2 本）の伸びを測る（段 1・測定の道具）。

実データ（news.sqlite3 の写し）の題・要約を種に、語を混ぜて N 倍の行を作り、サイズ・書き込み速度・検索の時間・常駐を出す。
使い方: python scale_bench.py <news.sqlite3 の写し> <作業ディレクトリ> <倍率...>   （本番の DB は指定しない）
"""
from __future__ import annotations

import os
import random
import resource
import sqlite3
import sys
import time


def rss_mb() -> float:
    for line in open("/proc/self/status"):
        if line.startswith("VmRSS"):
            return int(line.split()[1]) / 1024
    return 0.0


def main() -> None:
    src, work, *mults = sys.argv[1:]
    seeds = [r for r in sqlite3.connect(f"file:{src}?mode=ro", uri=True).execute("SELECT title, coalesce(summary_ja,'')||' '||coalesce(summary,'') FROM news_items")]
    words = [w for t, s in seeds for w in (t + " " + s).split() if 2 <= len(w) <= 30]
    random.seed(1)
    os.makedirs(work, exist_ok=True)
    for m in map(int, mults):
        path = f"{work}/scale-{m}x.sqlite3"
        for ext in ("", "-wal", "-shm"):
            if os.path.exists(path + ext):
                os.remove(path + ext)
        c = sqlite3.connect(path)
        c.execute("PRAGMA journal_mode=WAL"); c.execute("PRAGMA synchronous=NORMAL"); c.execute("PRAGMA cache_size=-24576")
        c.execute("CREATE TABLE items(id INTEGER PRIMARY KEY, title TEXT, summary TEXT, url TEXT, fetched_at TEXT)")
        c.execute("CREATE UNIQUE INDEX ix_url ON items(url)")
        c.execute("CREATE VIRTUAL TABLE f_tri USING fts5(title, summary, content='', contentless_delete=1, tokenize='trigram')")
        c.execute("CREATE VIRTUAL TABLE f_word USING fts5(title, summary, content='', contentless_delete=1, tokenize='porter unicode61')")
        n = len(seeds) * m
        t0 = time.time()
        batch = 500
        for base in range(0, n, batch):
            rows = []
            for i in range(base, min(n, base + batch)):
                t, s = seeds[i % len(seeds)]
                if i >= len(seeds):      # 2 周目以降は語を混ぜて重複を避ける
                    t = " ".join(random.sample(words, 8)); s = " ".join(random.sample(words, 30))
                rows.append((i + 1, t, s, f"https://x/{i}", "2026-12-02"))
            c.executemany("INSERT INTO items VALUES (?,?,?,?,?)", rows)
            c.executemany("INSERT INTO f_tri(rowid,title,summary) VALUES (?,?,?)", [(r[0], r[1], r[2]) for r in rows])
            c.executemany("INSERT INTO f_word(rowid,title,summary) VALUES (?,?,?)", [(r[0], r[1], r[2]) for r in rows])
            c.commit()
        ins = time.time() - t0
        c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        size = os.path.getsize(path) / 2**20
        qs = [w for w in random.sample(words, 40) if len(w) >= 3]
        def timeit(sql_fn):
            ts = []
            for q in qs:
                a = time.perf_counter(); sql_fn(q).fetchall(); ts.append((time.perf_counter() - a) * 1000)
            ts.sort(); return ts[len(ts) // 2], ts[int(len(ts) * 0.95)]
        tri = timeit(lambda q: c.execute("SELECT rowid FROM f_tri WHERE f_tri MATCH ? ORDER BY rank LIMIT 50", ('"' + q.replace('"', '') + '"',)))
        word = timeit(lambda q: c.execute("SELECT rowid FROM f_word WHERE f_word MATCH ? ORDER BY rank LIMIT 50", ('"' + q.replace('"', '') + '"',)))
        a = time.time(); c.execute("INSERT INTO f_tri(f_tri) VALUES('optimize')"); c.commit(); opt = time.time() - a
        print(f"{m:>4}x rows={n:>9,} size={size:8.0f}MB ({size*1024/n:.1f}KB/row) insert={n/ins:7.0f}rows/s  tri p50/p95={tri[0]:.1f}/{tri[1]:.1f}ms  word={word[0]:.1f}/{word[1]:.1f}ms  fts-optimize(tri)={opt:.1f}s  rss={rss_mb():.0f}MB maxrss={resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/1024:.0f}MB", flush=True)
        c.close()
        os.remove(path)


if __name__ == "__main__":
    main()
