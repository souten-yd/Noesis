"""常駐メモリの無駄を返す・測る（QNAP 軽量化 段 2。評価書 2026-12-02-QNAP軽量化の抜本策）。

背景: スレッドが多い Python は glibc の arena（スレッドごとの 64MB の heap）に空きを持ち続け、free しても OS に返らない。
手元の写しで 5 時間回すと 1254MB（既定）→ 481MB（MALLOC_ARENA_MAX=2＋閾値 262144）。訳のモデルは unload_model しても 242MB のまま、malloc_trim(0) で 60MB になった。
- 環境変数（起動台本 Noesis.sh・systemd の単位）で arena を絞る。ここでは「大きな処理のあと」に trim する（trim）・線程池を絞る（executor_size）・測る（snapshot）。
- glibc でない（musl など）・ctypes が使えないときは何もしない。
"""
from __future__ import annotations

import logging
import os
import re
import threading
import time
from pathlib import Path

logger = logging.getLogger(__name__)

ARENA = 64 * 1024 * 1024
QNAP_THREADS = 4      # QNAP の既定の線程池（cpu+4 = 8 の半分）。NOESIS_THREADS で変える
MIN_GAP = 20.0      # 続けて呼ばれても、この秒数より短い間隔では trim しない（trim は全 arena を走査する）
OVER_FACTOR = 2      # RssAnon が目標のこの倍を ... 
OVER_SECONDS = 3600      # ... この秒数超えたら注意

_lock = threading.Lock()
_state: dict = {"calls": 0, "skipped": 0, "last_at": 0.0, "last_label": "", "last_ms": 0.0, "over_since": 0.0}
_libc = None
_libc_tried = False


def _load_libc():
    """glibc の malloc_trim。無ければ None（musl・別の OS・試験の差し替え）。"""
    global _libc, _libc_tried
    if _libc_tried:
        return _libc
    _libc_tried = True
    try:
        import ctypes

        lib = ctypes.CDLL("libc.so.6")
        lib.gnu_get_libc_version  # noqa: B018 - glibc にだけある
        lib.malloc_trim.argtypes = [ctypes.c_size_t]
        lib.malloc_trim.restype = ctypes.c_int
        _libc = lib
    except (OSError, AttributeError):
        _libc = None
    return _libc


def available() -> bool:
    return _load_libc() is not None


def trim(label: str = "", *, force: bool = False) -> bool:
    """大きな処理のあとに呼ぶ。空いている heap を OS へ返す（malloc_trim(0)）。返した（呼んだ）なら True。"""
    lib = _load_libc()
    now = time.monotonic()
    with _lock:
        if lib is None or (not force and now - _state["last_at"] < MIN_GAP and _state["calls"]):
            _state["skipped"] += 1
            return False
        _state["last_at"] = now
    t0 = time.perf_counter()
    try:
        lib.malloc_trim(0)
    except Exception:  # noqa: BLE001 - 返せなくても処理は続ける
        logger.debug("malloc_trim に失敗しました", exc_info=True)
        return False
    with _lock:
        _state.update(calls=_state["calls"] + 1, last_label=label, last_ms=round((time.perf_counter() - t0) * 1000, 1))
    return True


def executor_size() -> int | None:
    """既定の線程池の本数。NOESIS_THREADS が先。QNAP は QNAP_THREADS、それ以外は None（asyncio の既定のまま）。"""
    from noesis.config import platform

    raw = os.environ.get("NOESIS_THREADS", "").strip()
    if raw.isdigit() and int(raw) >= 1:
        return int(raw)
    return QNAP_THREADS if platform() == "qnap" else None


def install_executor(loop) -> int | None:  # noqa: ANN001
    """線程池を絞る（スレッドが減ると arena も減る）。絞らないときは None。"""
    n = executor_size()
    if n is None:
        return None
    from concurrent.futures import ThreadPoolExecutor

    loop.set_default_executor(ThreadPoolExecutor(max_workers=n, thread_name_prefix="asyncio"))
    return n


# ---- 測る ----

def rss_anon() -> int:
    """匿名メモリ（RssAnon・バイト）。ファイルの写し（RssFile）を除いた、本当に持っている量。"""
    try:
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith("RssAnon:"):
                return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return 0


def threads() -> int:
    try:
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith("Threads:"):
                return int(line.split()[1])
    except (OSError, ValueError, IndexError):
        pass
    return 0


_HEAD = re.compile(r"^([0-9a-f]+)-([0-9a-f]+) \S+ \S+ \S+ \S+\s*(.*)$")


def arenas(text: str | None = None) -> dict:
    """smaps から、64MB 整列で名前の無い匿名の領域（= glibc のスレッド別 arena の heap）の数と、その匿名メモリ（バイト）。"""
    if text is None:
        try:
            text = Path("/proc/self/smaps").read_text()
        except OSError:
            return {"count": 0, "bytes": 0}
    count = size = 0
    cur: tuple[bool] | None = None
    for line in text.splitlines():
        m = _HEAD.match(line)
        if m:
            cur = (not m.group(3) and int(m.group(1), 16) % ARENA == 0,)
            continue
        if cur and cur[0] and line.startswith("Anonymous:"):
            kb = int(line.split()[1])
            if kb > 0:
                count += 1
                size += kb * 1024
    return {"count": count, "bytes": size}


def note(anon: int, target: int, now: float | None = None) -> None:
    """定期の点（metrics.sample）から呼ぶ。RssAnon が目標の OVER_FACTOR 倍を超え始めた時刻を覚える（下回れば消す）。"""
    now = time.time() if now is None else now
    with _lock:
        if anon > target * OVER_FACTOR:
            _state["over_since"] = _state["over_since"] or now
        else:
            _state["over_since"] = 0.0


def over_seconds(now: float | None = None) -> int:
    now = time.time() if now is None else now
    with _lock:
        return int(now - _state["over_since"]) if _state["over_since"] else 0


def snapshot() -> dict:
    """診断の machine へ足す値。"""
    with _lock:
        st = {k: _state[k] for k in ("calls", "skipped", "last_label", "last_ms")}
        st["last_ago"] = int(time.monotonic() - _state["last_at"]) if _state["last_at"] else None
    a = arenas()
    return {"rss_anon": rss_anon(), "threads": threads(), "arenas": a["count"], "arena_bytes": a["bytes"], "trim": {**st, "available": available()},
            "malloc_arena_max": os.environ.get("MALLOC_ARENA_MAX", ""), "over_seconds": over_seconds()}
