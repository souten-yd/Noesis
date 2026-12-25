"""負荷の計測（1 分ごと・30 日・別の小さな DB）。QNAP の Noesis（primary）の負荷を、推論 PC の開発用 Noesis（follower）が写して改善に使う。

2026-11-30 利用者「QNAP の負荷・メモリ使用量・読み書き頻度と量など負荷計測に十分なデータを QNAP で取得しつつ、推論 PC 側でそのデータを同期取得して改善に役立てる」。

- **何を測るか**（1 分に 1 点・読むだけ。/proc の数行と stat だけで、DB は読まない）:
  CPU（プロセス＝1 コア 100%・機械全体）・メモリ（RSS・機械の総量と空き）・ディスクの読み書き（プロセス `/proc/self/io` の量と回数・機械全体 `/proc/diskstats` の量と回数）・
  DB の大きさ（news.sqlite3＋WAL・知識の分野）・SQLite の問い合わせ（回数・合計の時間・遅いものの上位。ニュース DB の engine にだけフックを付ける）・
  処理ごとの時間と回数（`timed("fetch")` などの印。取得・本文・下ごしらえ・抽出・索引・同期・知識の分野の入り切り）・取得の件数（funnel.py の今日の合計の増え）・待ち行列（未保存の数・仕事の列）。
- **重ならない**: プロセスの読み取りは metrics.py（read_io・rss_bytes・cpu_seconds・loadavg）、取得の件数は funnel.py、書き込みの待ちは writer.py を呼ぶ。metrics の 5 分の点は診断のグラフ（24 時間・メモリだけ）として残り、
  ここは「30 日・ディスクに残る・相手へ配る」記録。同じ値を 2 か所で測らないよう、/proc の読みは metrics のものを使い回す。
- **ディスクの書き方**: お休みモード・HDD の休止を妨げないよう、1 分ごとにはメモリに積むだけ。ファイルへは Write Coordinator のまとめ書き（funnel.py と同じ stage_state。既定 30 分ごと）で 1 回の書き込みにまとめる。
  休止中に積み続けても、メモリの上限（PENDING_MAX 点）で古い方から捨てる。配るとき（follower への API）は、ファイルの分とメモリの分を合わせて返す。
- **保持**: keep_days（既定 30 日）を過ぎた点と、max_mb（既定 64MB）を超える分（古い方から）を、書くときに消す。
- **自分のコスト**: 1 点ごとに、測るのにかかった CPU 時間（self_ms）と、SQL のフックの合計の時間（hook_ms）を残す。診断に「計測の重さ」として出す。
- 保存先 `news/loadlog.sqlite3`（follower では相手の分を `peer/load.sqlite3` に同じ形で。`Store` を共用）。
"""
from __future__ import annotations

import asyncio
import functools
import json
import logging
import os
import re
import sqlite3
import threading
import time
from collections import deque
from pathlib import Path

from noesis import metrics
from noesis.config import data_dir

logger = logging.getLogger("noesis.loadlog")

INTERVAL_SECONDS = 60
PENDING_MAX = 2880          # メモリに積む上限（1 分ごとで 2 日ぶん）。休止中に積み続けても、これを超えたら古い方から捨てる
SLOW_TOP = 3                # 1 点に残す、遅い問い合わせの上位の数
SQL_KEYS_MAX = 300          # 1 分の中で数える問い合わせの種類の上限（超えた分は「(その他)」）
OPS_MAX = 40
KEEP_DAYS_DEFAULT, MAX_MB_DEFAULT = 30, 64
_HEAD_CACHE_CHARS = 4000
SHARD_SIZE_EVERY = 10       # 知識の分野のフォルダの大きさは 10 点（10 分）に 1 回だけ数える
COLS = ("t", "cpu_proc", "cpu_mach", "rss", "mem_total", "mem_avail", "load1", "io_rb", "io_wb", "io_rc", "io_wc", "disk_rb", "disk_wb", "disk_rio", "disk_wio",
        "db_bytes", "shard_bytes", "queue", "sql_n", "sql_ms", "self_ms", "hook_ms")
_INT_COLS = {"t", "rss", "mem_total", "mem_avail", "io_rb", "io_wb", "io_rc", "io_wc", "disk_rb", "disk_wb", "disk_rio", "disk_wio", "db_bytes", "shard_bytes", "queue", "sql_n"}
OTHER = "(その他)"

_lock = threading.Lock()
_pending: deque = deque(maxlen=PENDING_MAX)
_prev: dict = {}
_sql: dict[str, list] = {}          # 問い合わせ → [回数, 合計の秒, 最大の秒]
_sql_hook_ns = [0]
_ops: dict[str, list] = {}          # 処理 → [回数, 合計の秒, 最大の秒]
_n = [0]
_shard_cache = [0]
_funnel_prev: dict = {}


def reset() -> None:
    """試験の後始末。"""
    with _lock:
        _pending.clear()
        _prev.clear()
        _sql.clear()
        _ops.clear()
        _sql_hook_ns[0] = 0
        _n[0] = 0
        _shard_cache[0] = 0
        _funnel_prev.clear()


# ---- 設定 ----

def config() -> dict:
    from noesis import settings

    try:
        return settings.load()["load"]
    except Exception:  # noqa: BLE001 - 設定が読めなくても計測の既定で動かす
        return {"enabled": True, "keep_days": KEEP_DAYS_DEFAULT, "max_mb": MAX_MB_DEFAULT}


def interval() -> float:
    """1 点の間隔（秒）。環境変数 NOESIS_LOAD_INTERVAL は試験・実機の確かめ用（本番では使わない）。"""
    try:
        return max(0.2, float(os.environ.get("NOESIS_LOAD_INTERVAL", INTERVAL_SECONDS)))
    except ValueError:
        return float(INTERVAL_SECONDS)


# ---- 処理ごとの時間（印） ----

def note_op(name: str, seconds: float) -> None:
    with _lock:
        row = _ops.get(name)
        if row is None:
            if len(_ops) >= OPS_MAX:
                name = OTHER
            row = _ops.setdefault(name, [0, 0.0, 0.0])
        row[0] += 1
        row[1] += seconds
        row[2] = max(row[2], seconds)


def timed(name: str):
    """処理の時間と回数を数える印（同期・async のどちらの関数にも付けられる）。数えるのは 2 回の perf_counter と辞書の更新だけ。"""
    def deco(fn):
        if asyncio.iscoroutinefunction(fn):
            @functools.wraps(fn)
            async def awrap(*a, **kw):
                t0 = time.perf_counter()
                try:
                    return await fn(*a, **kw)
                finally:
                    note_op(name, time.perf_counter() - t0)
            return awrap

        @functools.wraps(fn)
        def wrap(*a, **kw):
            t0 = time.perf_counter()
            try:
                return fn(*a, **kw)
            finally:
                note_op(name, time.perf_counter() - t0)
        return wrap
    return deco


# ---- SQLite の問い合わせ ----

_WS = re.compile(r"\s+")
_IN = re.compile(r"\((?:\s*\?\s*,)+\s*\?\s*\)")
_LIT = re.compile(r"'[^']*'|\b\d+\b")


def normalize_sql(statement: str) -> str:
    """問い合わせの種類の見出し。空白をつぶし、IN の並び・リテラルを丸める（値は記録しない）。"""
    return _head(statement) if len(statement or "") <= _HEAD_CACHE_CHARS else _head.__wrapped__(statement)


@functools.lru_cache(maxsize=512)
def _head(statement: str) -> str:
    """問い合わせの文は同じ形が何百万回も来るので、見出しは 1 回だけ作る（フックは 1 回ごとに呼ぶ）。覚えるのは 4,000 字までの文が 512 個＝最大約 2MB。"""
    s = _IN.sub("(?…)", _WS.sub(" ", statement or "").strip())
    return _LIT.sub("?", s)[:120]


def install_sql_hooks(engine) -> None:
    """ニュース DB の engine に、問い合わせの時間を数えるフックを付ける。フック自身の時間も数える（hook_ms）。"""
    from sqlalchemy import event

    @event.listens_for(engine, "before_cursor_execute")
    def _before(conn, cursor, statement, parameters, context, executemany):  # noqa: ANN001
        context._ld_t0 = time.perf_counter()  # noqa: SLF001

    @event.listens_for(engine, "after_cursor_execute")
    def _after(conn, cursor, statement, parameters, context, executemany):  # noqa: ANN001
        t1 = time.perf_counter()
        t0 = getattr(context, "_ld_t0", None)
        if t0 is None:
            return
        dt = t1 - t0
        key = normalize_sql(statement)
        with _lock:
            row = _sql.get(key)
            if row is None:
                row = _sql.setdefault(key if len(_sql) < SQL_KEYS_MAX else OTHER, [0, 0.0, 0.0])
            row[0] += 1
            row[1] += dt
            row[2] = max(row[2], dt)
            _sql_hook_ns[0] += int((time.perf_counter() - t1) * 1e9) + 1500      # 2 回目の時刻の取得と、前のフックの分（実測の目安）をならして足す


# ---- /proc の読み ----

def _cpu_times() -> tuple[int, int]:
    """機械全体の（忙しい jiffies, 全部の jiffies）。"""
    try:
        parts = Path("/proc/stat").read_text().splitlines()[0].split()[1:]
        nums = [int(x) for x in parts]
        idle = nums[3] + (nums[4] if len(nums) > 4 else 0)
        return sum(nums) - idle, sum(nums)
    except (OSError, ValueError, IndexError):
        return 0, 0


def _meminfo() -> tuple[int, int]:
    total = avail = 0
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemTotal:"):
                total = int(line.split()[1]) * 1024
            elif line.startswith("MemAvailable:"):
                avail = int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return total, avail


_phys_cache: dict = {"at": 0.0, "names": frozenset()}


def _physical_disks() -> frozenset[str]:
    """機械の物理のディスク（/sys/block/<名前>/device があるもの。md・dm・loop は元のディスクと二重に数えるので外す）。60 秒だけ覚える。"""
    now = time.monotonic()
    if now - _phys_cache["at"] < 600 and _phys_cache["names"]:
        return _phys_cache["names"]
    try:
        names = frozenset(n for n in os.listdir("/sys/block") if os.path.isdir(f"/sys/block/{n}/device") and not n.startswith(("loop", "ram", "zram", "nbd")))
    except OSError:
        names = frozenset()
    _phys_cache.update(at=now, names=names)
    return names


def _diskstats() -> tuple[int, int, int, int]:
    """機械全体の（読んだバイト・書いたバイト・読みの回数・書きの回数）の累計。"""
    names = _physical_disks()
    rb = wb = rio = wio = 0
    try:
        for line in Path("/proc/diskstats").read_text().splitlines():
            f = line.split()
            if len(f) > 9 and f[2] in names:
                rio += int(f[3])
                rb += int(f[5]) * 512
                wio += int(f[7])
                wb += int(f[9]) * 512
    except (OSError, ValueError, IndexError):
        pass
    return rb, wb, rio, wio


def _size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def _tree_size(root: Path) -> int:
    total = 0
    try:
        for dirpath, _dirs, files in os.walk(root):
            for name in files:
                total += _size(Path(dirpath) / name)
    except OSError:
        pass
    return total


def _db_bytes() -> int:
    from noesis import db as news_db

    base = news_db.path()
    return sum(_size(base.with_name(base.name + suffix)) for suffix in ("", "-wal"))


def _shard_bytes() -> int:
    if _n[0] % SHARD_SIZE_EVERY == 1 or not _shard_cache[0]:
        try:
            from noesis.knowledge import registry

            _shard_cache[0] = _tree_size(registry.root())
        except Exception:  # noqa: BLE001 - 知識の分野が無くても計測は続ける
            _shard_cache[0] = 0
    return _shard_cache[0]


def _funnel_delta() -> dict:
    """funnel.py の今日の合計の、前の点からの増え（日が変わったら今日の分すべて）。"""
    from noesis import funnel

    try:
        cur = funnel.today_totals()
    except Exception:  # noqa: BLE001
        return {}
    day = funnel.today()
    prev = _funnel_prev.get("v") if _funnel_prev.get("day") == day else {}
    _funnel_prev.update(day=day, v=cur)
    return {k: v - (prev or {}).get(k, 0) for k, v in cur.items() if v - (prev or {}).get(k, 0) > 0}


def _queue() -> dict:
    from noesis import writer

    c = writer.get().counts()
    return {"unsaved": c["total"] + c["inflight"]}


# ---- 1 点とる ----

def sample(now: float | None = None) -> dict:
    """1 点とって、メモリに積む（ディスクへは書かない）。読むだけ。測るのにかかった CPU 時間は self_ms に残す。"""
    cpu0 = time.process_time()
    wall = time.time() if now is None else now
    mono = time.monotonic()
    io = metrics.read_io()
    busy, total = _cpu_times()
    drb, dwb, drio, dwio = _diskstats()
    mt, ma = _meminfo()
    proc_cpu = metrics.cpu_seconds()
    cur = {"io_rb": io.get("read_bytes", 0), "io_wb": io.get("write_bytes", 0), "io_rc": io.get("syscr", 0), "io_wc": io.get("syscw", 0),
           "disk_rb": drb, "disk_wb": dwb, "disk_rio": drio, "disk_wio": dwio}
    with _lock:
        _n[0] += 1
        prev = dict(_prev)
        _prev.update(cur)
        _prev.update(mono=mono, proc_cpu=proc_cpu, busy=busy, total=total)
        sql, ops, hook_ns = dict(_sql), dict(_ops), _sql_hook_ns[0]
        _sql.clear()
        _ops.clear()
        _sql_hook_ns[0] = 0
    dt = max(0.001, mono - prev["mono"]) if prev else 0.0
    row: dict = {"t": int(wall), "rss": metrics.rss_bytes(), "mem_total": mt, "mem_avail": ma, "load1": (metrics.loadavg() or [0.0])[0]}
    if prev:
        dtotal = total - prev["total"]
        row["cpu_proc"] = round(max(0.0, (proc_cpu - prev["proc_cpu"]) / dt * 100), 2)
        row["cpu_mach"] = round(max(0.0, (busy - prev["busy"]) / dtotal * 100), 2) if dtotal > 0 else 0.0
        for k, v in cur.items():
            row[k] = max(0, v - prev[k])
    else:      # 最初の 1 点は差が取れない（累計の基準だけ作る）
        row["cpu_proc"] = row["cpu_mach"] = 0.0
        row.update({k: 0 for k in cur})
    row["db_bytes"], row["shard_bytes"] = _db_bytes(), _shard_bytes()
    q = _queue()
    row["queue"] = q["unsaved"]
    row["sql_n"] = sum(v[0] for v in sql.values())
    row["sql_ms"] = round(sum(v[1] for v in sql.values()) * 1000, 2)
    row["hook_ms"] = round(hook_ns / 1e6, 3)
    slow = sorted(sql.items(), key=lambda kv: -kv[1][1])[:SLOW_TOP]
    extra: dict = {}
    if slow:
        extra["slow"] = [[k, v[0], round(v[1] * 1000, 2), round(v[2] * 1000, 2)] for k, v in slow]
    if ops:
        extra["ops"] = {k: [v[0], round(v[1] * 1000, 1), round(v[2] * 1000, 1)] for k, v in ops.items()}
    fd = _funnel_delta()
    if fd:
        extra["fn"] = fd
    row["extra"] = extra
    row["self_ms"] = round((time.process_time() - cpu0) * 1000, 3)
    with _lock:
        _pending.append(row)
    return row


def stage() -> None:
    """積んだ点を、Write Coordinator のまとめ書きで 1 回に書くよう頼む（ここでは書かない）。"""
    from noesis import writer

    writer.get().stage_state("loadlog", _persist)


def _persist() -> None:
    with _lock:
        rows = list(_pending)
        _pending.clear()
    if not rows:
        return
    try:
        Store(_path()).add(rows, **_limits())
    except Exception:  # noqa: BLE001 - 書けなかった点はメモリへ戻す（次のまとめ書きで再び試す）
        with _lock:
            for r in reversed(rows):
                _pending.appendleft(r)
        raise


def _path() -> Path:
    return data_dir() / "news" / "loadlog.sqlite3"


def _limits() -> dict:
    c = config()
    return {"keep_days": int(c.get("keep_days", KEEP_DAYS_DEFAULT)), "max_mb": int(c.get("max_mb", MAX_MB_DEFAULT))}


def pending_rows(since: int = 0) -> list[dict]:
    with _lock:
        return [r for r in _pending if r["t"] > since]


async def loop() -> None:
    """1 分ごとに 1 点とる。切にされていれば何もしない（設定の load.enabled）。"""
    while True:
        try:
            if config().get("enabled", True):
                await asyncio.to_thread(sample)
                stage()
        except Exception:  # noqa: BLE001
            logger.exception("負荷の計測に失敗しました")
        await asyncio.sleep(interval())


# ---- 保存（primary の自分の記録も、follower に写した相手の記録も同じ形） ----

class Store:
    """1 点 = 1 行（数の列＋extra の JSON）。書くのは add だけ（古い点と上限を超えた分も同じ書き込みの中で消す）。"""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def _conn(self, *, write: bool = False) -> sqlite3.Connection | None:
        if not write and not self.path.exists():
            return None
        if write:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        if write:
            cols = ", ".join(f"{c} {'INTEGER' if c in _INT_COLS else 'REAL'}" + (" PRIMARY KEY" if c == "t" else "") for c in COLS)
            conn.execute(f"CREATE TABLE IF NOT EXISTS samples ({cols}, extra TEXT NOT NULL DEFAULT '')")
        return conn

    def add(self, rows: list[dict], *, keep_days: int = KEEP_DAYS_DEFAULT, max_mb: int = MAX_MB_DEFAULT, now: float | None = None) -> dict:
        conn = self._conn(write=True)
        assert conn is not None
        try:
            with conn:
                conn.executemany(f"INSERT OR REPLACE INTO samples ({', '.join(COLS)}, extra) VALUES ({', '.join('?' * (len(COLS) + 1))})",
                                 [tuple(r.get(c, 0) for c in COLS) + (json.dumps(r.get("extra") or {}, ensure_ascii=False, separators=(",", ":")),) for r in rows])
                cut = int((time.time() if now is None else now) - keep_days * 86400)
                old = conn.execute("DELETE FROM samples WHERE t < ?", (cut,)).rowcount
                trimmed = self._trim_size(conn, max_mb)
            return {"added": len(rows), "expired": old, "trimmed": trimmed}
        finally:
            conn.close()

    @staticmethod
    def _trim_size(conn: sqlite3.Connection, max_mb: int) -> int:
        """行の見積り（数の列 約 180 バイト＋extra の長さ）が max_mb を超えたら、古い方から削る（目標は上限の 90%）。"""
        n, extra = conn.execute("SELECT COUNT(*), COALESCE(SUM(LENGTH(extra)), 0) FROM samples").fetchone()
        est = n * 180 + extra
        cap = max_mb * 1024 * 1024
        if est <= cap or n == 0:
            return 0
        drop = int(n * (1 - cap * 0.9 / est)) + 1
        return conn.execute("DELETE FROM samples WHERE t IN (SELECT t FROM samples ORDER BY t LIMIT ?)", (drop,)).rowcount

    def file_bytes(self) -> int:
        return _size(self.path)

    def count(self) -> int:
        conn = self._conn()
        if conn is None:
            return 0
        try:
            return int(conn.execute("SELECT COUNT(*) FROM samples").fetchone()[0])
        finally:
            conn.close()

    def latest(self) -> int:
        conn = self._conn()
        if conn is None:
            return 0
        try:
            return int(conn.execute("SELECT COALESCE(MAX(t), 0) FROM samples").fetchone()[0])
        finally:
            conn.close()

    def rows(self, since: int = 0, limit: int = 2000, until: int | None = None) -> list[dict]:
        conn = self._conn()
        if conn is None:
            return []
        try:
            q = "SELECT * FROM samples WHERE t > ?" + (" AND t <= ?" if until else "") + " ORDER BY t LIMIT ?"
            args = (since, until, limit) if until else (since, limit)
            out = []
            for r in conn.execute(q, args):
                d = {k: r[k] for k in COLS}
                try:
                    d["extra"] = json.loads(r["extra"] or "{}")
                except ValueError:
                    d["extra"] = {}
                out.append(d)
            return out
        finally:
            conn.close()


def own_store() -> Store:
    return Store(_path())


def feed(since: int = 0, limit: int = 2000) -> dict:
    """相手（follower）へ配る点（ファイルの分＋まだ書いていないメモリの分。t の順）。"""
    limit = max(1, min(int(limit), 5000))
    rows = {r["t"]: r for r in own_store().rows(since, limit + 1)}
    for r in pending_rows(since):
        rows.setdefault(r["t"], r)
    ordered = [rows[t] for t in sorted(rows)]
    more = len(ordered) > limit
    ordered = ordered[:limit]
    return {"samples": ordered, "latest": ordered[-1]["t"] if ordered else since, "has_more": more, "interval": interval(), "now": int(time.time())}


# ---- 読み（要約。primary の画面も、follower の「相手の負荷」も同じ関数） ----

def _bucket(rows: list[dict], n: int) -> list[dict]:
    """点を n 個以下の区間にまとめる（平均。メモリ・CPU は区間の最大も）。画面の線の点の数を抑える。"""
    if len(rows) <= n:
        return rows
    size = -(-len(rows) // n)
    out = []
    for i in range(0, len(rows), size):
        chunk = rows[i:i + size]
        m = len(chunk)
        out.append({"t": chunk[-1]["t"], "cpu_proc": round(sum(r["cpu_proc"] for r in chunk) / m, 2), "cpu_mach": round(sum(r["cpu_mach"] for r in chunk) / m, 2),
                    "cpu_max": max(r["cpu_proc"] for r in chunk), "rss": max(r["rss"] for r in chunk), "mem_avail": min(r["mem_avail"] for r in chunk),
                    "io_wb": sum(r["io_wb"] for r in chunk), "io_rb": sum(r["io_rb"] for r in chunk), "disk_wb": sum(r["disk_wb"] for r in chunk), "disk_rb": sum(r["disk_rb"] for r in chunk),
                    "sql_ms": round(sum(r["sql_ms"] for r in chunk), 1), "queue": max(r["queue"] for r in chunk)})
    return out


def summarize(store: Store, *, hours: int = 24, days: int = 30, now: float | None = None) -> dict:
    """{series（直近 hours 時間・最大 144 点）, io（1 時間あたりの書き込み・読み込み。io_hourly）, daily（日ごとの最大・平均・合計）, ops（処理ごとの回数・時間・最大。24 時間）, slow（遅い問い合わせの上位。24 時間）, cost（計測の重さ）, funnel（取得の件数）, info}。"""
    now = time.time() if now is None else now
    recent = store.rows(int(now - hours * 3600), limit=hours * 3600 // 30 + 10)
    series = [{k: r[k] for k in ("t", "cpu_proc", "cpu_mach", "rss", "mem_avail", "io_wb", "io_rb", "disk_wb", "disk_rb", "sql_ms", "queue")} for r in recent]
    series = _bucket([{**s, "cpu_max": s["cpu_proc"]} for s in series] if series else [], 144)
    conn = store._conn()  # noqa: SLF001
    daily: list[dict] = []
    if conn is not None:
        try:
            q = ("SELECT date(t, 'unixepoch', 'localtime') AS day, COUNT(*) AS n, AVG(cpu_proc) AS cpu_avg, MAX(cpu_proc) AS cpu_max, AVG(cpu_mach) AS mach_avg, MAX(cpu_mach) AS mach_max, "
                 "MAX(rss) AS rss_max, AVG(rss) AS rss_avg, MIN(mem_avail) AS avail_min, SUM(io_rb) AS io_rb, SUM(io_wb) AS io_wb, SUM(io_rc) AS io_rc, SUM(io_wc) AS io_wc, "
                 "SUM(disk_rb) AS disk_rb, SUM(disk_wb) AS disk_wb, SUM(disk_rio) AS disk_rio, SUM(disk_wio) AS disk_wio, MAX(db_bytes) AS db_bytes, SUM(sql_n) AS sql_n, SUM(sql_ms) AS sql_ms, "
                 "MAX(queue) AS queue_max, AVG(self_ms) AS self_ms, SUM(self_ms) AS self_ms_sum, SUM(hook_ms) AS hook_ms_sum FROM samples WHERE t > ? GROUP BY day ORDER BY day")
            daily = [{k: (round(v, 2) if isinstance(v, float) else v) for k, v in dict(r).items()} for r in conn.execute(q, (int(now - days * 86400),))]
        finally:
            conn.close()
    day = store.rows(int(now - 86400), limit=1500)
    ops: dict[str, list] = {}
    slow: dict[str, list] = {}
    fn: dict[str, int] = {}
    for r in day:
        for k, v in (r["extra"].get("ops") or {}).items():
            o = ops.setdefault(k, [0, 0.0, 0.0])
            o[0] += v[0]
            o[1] += v[1]
            o[2] = max(o[2], v[2])
        for k, n, tot, mx in r["extra"].get("slow") or []:
            s = slow.setdefault(k, [0, 0.0, 0.0])
            s[0] += n
            s[1] += tot
            s[2] = max(s[2], mx)
        for k, v in (r["extra"].get("fn") or {}).items():
            fn[k] = fn.get(k, 0) + v
    cost = {"samples": len(day), "self_ms_avg": round(sum(r["self_ms"] for r in day) / len(day), 3) if day else 0.0,
            "hook_ms_per_min": round(sum(r["hook_ms"] for r in day) / len(day), 3) if day else 0.0,
            "cpu_share_pct": round((sum(r["self_ms"] + r["hook_ms"] for r in day) / len(day)) / 600, 4) if day else 0.0}      # 1 分 = 60,000ms の何 % か
    return {"series": series, "daily": daily, "ops": sorted(({"name": k, "n": v[0], "ms": round(v[1], 1), "max_ms": v[2]} for k, v in ops.items()), key=lambda x: -x["ms"])[:20],
            "slow": sorted(({"sql": k, "n": v[0], "ms": round(v[1], 1), "max_ms": v[2]} for k, v in slow.items()), key=lambda x: -x["ms"])[:10],
            "funnel": fn, "cost": cost, "io": io_hourly(store, hours=hours, now=now), "info": {"samples": store.count(), "file_bytes": store.file_bytes(), "latest": store.latest()}}


def _io_zero() -> dict:
    return {"samples": 0, "process": {"write_bytes": 0, "write_calls": 0, "read_bytes": 0, "read_calls": 0},
            "disk": {"write_bytes": 0, "write_ops": 0, "read_bytes": 0, "read_ops": 0}, "flushes": 0, "flush_ms": 0.0}


def _io_add(acc: dict, r: dict) -> None:
    acc["samples"] += 1
    p, d = acc["process"], acc["disk"]
    p["write_bytes"] += r["io_wb"]
    p["write_calls"] += r["io_wc"]
    p["read_bytes"] += r["io_rb"]
    p["read_calls"] += r["io_rc"]
    d["write_bytes"] += r["disk_wb"]
    d["write_ops"] += r["disk_wio"]
    d["read_bytes"] += r["disk_rb"]
    d["read_ops"] += r["disk_rio"]
    fl = (r["extra"].get("ops") or {}).get("flush")
    if fl:
        acc["flushes"] += int(fl[0])
        acc["flush_ms"] += float(fl[1])


def io_hourly(store: Store, *, hours: int = 24, now: float | None = None) -> dict:
    """1 時間ごとの書き込み・読み込みの量と回数（QNAP の読み書きを減らす評価の物差し）。
    process = /proc/self/io（このプロセスの block 層への書き込み・読み込みのバイト、write()／read() 系の呼び出し回数）、
    disk = /proc/diskstats（機械全体。物理ディスクの書き込みバイト・書き込み要求の回数）。flushes = まとめ書きの回数（flush_ms はその時間の合計）。
    {hours: [{hour（その時間の始まりの秒）, samples, process, disk, flushes, flush_ms}], last_hour: 直近 60 分の合計, avg_per_hour: 測れた時間あたりの平均, measured_hours}。"""
    now = time.time() if now is None else now
    hours = max(1, min(int(hours), 168))
    rows = store.rows(int(now - hours * 3600), limit=hours * 60 + 10)
    by: dict[int, dict] = {}
    last, total = _io_zero(), _io_zero()
    for r in rows:
        h = int(r["t"] // 3600 * 3600)
        _io_add(by.setdefault(h, {"hour": h, **_io_zero()}), r)
        _io_add(total, r)
        if r["t"] > now - 3600:
            _io_add(last, r)
    span = max(1.0, total["samples"] / 60)      # 実際に測れた時間（時間）
    avg = {"process": {k: round(v / span) for k, v in total["process"].items()}, "disk": {k: round(v / span) for k, v in total["disk"].items()},
           "flushes": round(total["flushes"] / span, 2)}
    out = [by[k] for k in sorted(by)]
    for b in out:
        b["flush_ms"] = round(b["flush_ms"], 1)
    last["flush_ms"] = round(last["flush_ms"], 1)
    return {"hours": out, "last_hour": last, "avg_per_hour": avg, "measured_hours": round(span, 2)}


def export(store: Store, *, days: int = 30, now: float | None = None) -> dict:
    """改善の材料として書き出す JSON（点そのもの＋日ごとの要約）。"""
    now = time.time() if now is None else now
    return {"generated_at": int(now), "interval": INTERVAL_SECONDS, "cols": list(COLS), "samples": store.rows(int(now - days * 86400), limit=days * 1440 + 10),
            "summary": summarize(store, days=days, now=now)}


def flush_now() -> None:
    """積んだ点をいますぐ書く（管理者が画面で見るとき・書き出すとき）。"""
    from noesis import writer

    writer.run("loadlog.flush", _persist, user=True)


def brief(now: float | None = None) -> dict:
    """診断の「計測の重さ」: 24 時間の 1 点あたりの平均（測るのにかかった CPU・SQL フックの時間）と、記録の大きさ。SQL の集計だけ（点の中身は読まない）。"""
    st = own_store()
    cfg = config()
    out = {"enabled": bool(cfg.get("enabled", True)), "keep_days": int(cfg.get("keep_days", KEEP_DAYS_DEFAULT)), "max_mb": int(cfg.get("max_mb", MAX_MB_DEFAULT)),
           "samples": st.count(), "file_bytes": st.file_bytes(), "pending": len(_pending), "io": io_hourly(own_store(), hours=24, now=now), "self_ms_avg": 0.0, "hook_ms_per_min": 0.0, "cpu_share_pct": 0.0}
    conn = st._conn()  # noqa: SLF001
    if conn is not None:
        try:
            r = conn.execute("SELECT COUNT(*), AVG(self_ms), AVG(hook_ms) FROM samples WHERE t > ?", (int((time.time() if now is None else now) - 86400),)).fetchone()
            if r[0]:
                out.update(self_ms_avg=round(r[1] or 0, 3), hook_ms_per_min=round(r[2] or 0, 3), cpu_share_pct=round(((r[1] or 0) + (r[2] or 0)) / 600, 4))
        finally:
            conn.close()
    return out
