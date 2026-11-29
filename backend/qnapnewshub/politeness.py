"""取得先のホストごとの礼儀の自動調整（Scrapy の AutoThrottle の考え方を真似た小さな実装。依存は足さない）。

2026-11-30 利用者の方針: 取得先に負担をかけない。固定の間隔ではなく、**応答の遅さに合わせて間隔を自動で広げ・縮め**、
429・503 は **Retry-After を守って退く**。robots.txt の Crawl-delay は下限にする。
出典: Scrapy `scrapy/extensions/throttle.py`（BSD-3-Clause。式だけ参照した）。

式（応答 1 回ごと）:
    target = latency / TARGET_CONCURRENCY
    new = max(target, (delay + target) / 2)            # 遅いほど間隔を広げ、速くなれば半分ずつ縮める
    new = min(max(floor, new), MAX_DELAY)              # floor = max(MIN_DELAY, Crawl-delay)
    200 以外の応答では、間隔を縮めない（広げるのだけ）
429・503: Retry-After があればその時刻まで、無ければ間隔の 2 倍の間は送らない（上限 MAX_RETRY_AFTER）。待ちが MAX_WAIT を超えるときは送らずに
HttpError(429, retry_after) を返す（呼び出し側の既存のバックオフ・記録がそれを見る）。

使う場所は net.get の 1 か所（全ての取得がここを通る）。ホストごとの状態はメモリだけ（再起動で初期値に戻る。永続しない）。
robots.txt の Crawl-delay は bodies._robots_for が `set_crawl_delay` で渡す（robots.txt を読んだホストだけ）。
"""
from __future__ import annotations

import asyncio
import threading
import time

START_DELAY = 1.0
MIN_DELAY = 0.5
MAX_DELAY = 30.0
TARGET_CONCURRENCY = 1.0
MAX_RETRY_AFTER = 3600.0
MAX_WAIT = 30.0           # これより長く待つなら、待たずに断る（呼び出し側が次の回へ回す）
MAX_CRAWL_DELAY = 120.0
MAX_HOSTS = 2000

_lock = threading.Lock()
_hosts: dict[str, dict] = {}


class Blocked(Exception):
    """Retry-After などで、まだ送れない（remaining 秒後に）。"""

    def __init__(self, host: str, remaining: float, status: int = 429):
        super().__init__(f"{host} は {int(remaining)} 秒後まで待ちを求めています")
        self.host, self.remaining, self.status = host, remaining, status


async def _sleep(seconds: float) -> None:
    """待つ（試験が差し替える）。"""
    await asyncio.sleep(seconds)


def reset() -> None:
    with _lock:
        _hosts.clear()


def _row(host: str) -> dict:
    row = _hosts.get(host)
    if row is None:
        if len(_hosts) >= MAX_HOSTS:
            _hosts.pop(next(iter(_hosts)))
        row = _hosts[host] = {"delay": START_DELAY, "next_at": 0.0, "blocked_until": 0.0, "crawl": 0.0, "latency": None, "requests": 0, "throttled": 0}
    return row


def floor_of(row: dict) -> float:
    return max(MIN_DELAY, row["crawl"])


def set_crawl_delay(host: str, seconds: float | None) -> None:
    """robots.txt の Crawl-delay（秒）。間隔の下限にする（0・None は無し）。"""
    host = host.lower()
    value = min(max(float(seconds or 0), 0.0), MAX_CRAWL_DELAY)
    with _lock:
        row = _row(host)
        row["crawl"] = value
        row["delay"] = max(row["delay"], floor_of(row))


def next_delay(delay: float, latency: float, *, floor: float, status: int = 200) -> float:
    """AutoThrottle の 1 回ぶんの更新（通信をしない純粋な関数。試験が直接呼ぶ）。"""
    target = latency / TARGET_CONCURRENCY
    new = max(target, (delay + target) / 2.0)
    new = min(max(floor, new), MAX_DELAY)
    if status != 200 and new <= delay:
        return delay
    return new


async def before(host: str, *, now: float | None = None) -> None:
    """送る前。このホストの次の枠まで待つ（枠は先に予約するので、同じホストへ同時に来ても間隔があく）。待ちが MAX_WAIT を超えるなら Blocked。"""
    host = host.lower()
    clock = time.monotonic() if now is None else now
    with _lock:
        row = _row(host)
        if row["blocked_until"] - clock > MAX_WAIT:
            row["throttled"] += 1
            raise Blocked(host, row["blocked_until"] - clock)
        slot = max(clock, row["next_at"], row["blocked_until"])
        row["next_at"] = slot + row["delay"]
        row["requests"] += 1
        wait = slot - clock
    if wait > 0:
        await _sleep(wait)


def after(host: str, latency: float, status: int, retry_after: float | None = None, *, now: float | None = None) -> None:
    """応答のあと。応答時間から間隔を更新し、429・503 は退く。"""
    host = host.lower()
    clock = time.monotonic() if now is None else now
    with _lock:
        row = _row(host)
        row["latency"] = latency if row["latency"] is None else (row["latency"] * 0.7 + latency * 0.3)
        if status in (429, 503):
            row["delay"] = min(max(row["delay"] * 2, floor_of(row)), MAX_DELAY)
            wait = min(float(retry_after), MAX_RETRY_AFTER) if retry_after is not None else row["delay"]
            row["blocked_until"] = max(row["blocked_until"], clock + wait)
            row["throttled"] += 1
            return
        row["delay"] = next_delay(row["delay"], latency, floor=floor_of(row), status=status)


def snapshot(limit: int = 30) -> list[dict]:
    """診断用: ホストごとの今の間隔・応答時間・退いた回数（要求の多い順）。"""
    with _lock:
        rows = [{"host": h, "delay": round(r["delay"], 2), "latency": None if r["latency"] is None else round(r["latency"], 2), "crawl_delay": r["crawl"],
                 "requests": r["requests"], "throttled": r["throttled"]} for h, r in _hosts.items()]
    rows.sort(key=lambda r: -r["requests"])
    return rows[:limit]
