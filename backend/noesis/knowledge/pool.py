"""開いている DB の持ち主。分野の DB への入口はここだけ（acquire）。

- 状態（registry）: dormant は何も開かず 409。index_only は索引を開いたまま、本体は要るときだけ開いて LRU で閉じる（同時に開く数の上限・使われない時間）。
  resident は索引も本体も開いたまま閉じない。
- 金庫の分野は ``scope.vault`` が無いと 403（公開と金庫を分けた接続の入口）。金庫を開いたら汚染の印（guard.mark_read）を付ける。
- 同じ分野の操作は分野ごとの鍵で直列にする（sqlite の接続をスレッドで共有するため）。同期の関数なので async からは asyncio.to_thread で呼ぶ。
"""
from __future__ import annotations

import sqlite3
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field

from noesis.knowledge import guard, registry, shardstore
from noesis.knowledge.registry import ShardError


@dataclass(frozen=True)
class Scope:
    """読み書きの範囲。既定は公開だけ。金庫は本人のログインか、連携の鍵のスコープ vault だけ（access.scope_of が決める）。"""
    vault: bool = False


PUBLIC = Scope(False)


@dataclass
class _Entry:
    lock: threading.RLock = field(default_factory=threading.RLock)
    index: sqlite3.Connection | None = None
    body: sqlite3.Connection | None = None
    body_used: float = 0.0


_guard = threading.Lock()
_entries: dict[str, _Entry] = {}


def _entry(shard_id: str) -> _Entry:
    with _guard:
        return _entries.setdefault(shard_id, _Entry())


def _close(e: _Entry, *, index: bool = False) -> None:
    if e.body is not None:
        e.body.close()
        e.body = None
    if index and e.index is not None:
        e.index.close()
        e.index = None


def _sweep(skip: str = "") -> None:
    """使われない本体と、上限を超えた本体を閉じる（常駐の分野は閉じない・使用中の分野は飛ばす）。"""
    opt = registry.options()
    shards = registry.load()
    now = time.monotonic()
    with _guard:
        items = list(_entries.items())
    live = []
    for sid, e in items:
        sh = shards.get(sid)
        if e.body is None or sid == skip:
            continue
        if sh is None or sh.state == "dormant":
            continue      # 休止への切り替え（apply_state）が閉じる
        if sh.state == "resident":
            continue
        live.append((e.body_used, sid, e))
    live.sort()
    mine = shards.get(skip)
    over = max(0, len(live) + (1 if mine and mine.state == "index_only" else 0) - opt["max_open_bodies"])
    for n, (used, sid, e) in enumerate(live):
        if n < over or now - used > opt["idle_seconds"]:
            if e.lock.acquire(blocking=False):      # 使用中なら閉じない
                try:
                    _close(e)
                finally:
                    e.lock.release()


def apply_state(shard_id: str) -> None:
    """状態を変えたあとに呼ぶ。休止なら全部閉じる。"""
    sh = registry.get(shard_id)
    e = _entry(shard_id)
    with e.lock:
        if sh.state == "dormant":
            _close(e, index=True)
        elif sh.state == "index_only" and e.body is not None:
            e.body_used = 0.0      # 常駐でなくなった本体は、次の掃除で上限・時間に従って閉じられる
    _sweep()


def close_all() -> None:
    with _guard:
        items = list(_entries.values())
    for e in items:
        with e.lock:
            _close(e, index=True)
    with _guard:
        _entries.clear()


def open_bodies() -> list[str]:
    with _guard:
        return sorted(sid for sid, e in _entries.items() if e.body is not None)


def open_indexes() -> list[str]:
    with _guard:
        return sorted(sid for sid, e in _entries.items() if e.index is not None)


@contextmanager
def acquire(shard_id: str, scope: Scope, *, body: bool = False):
    """分野の DB を開いて (索引, 本体 or None) を渡す。本体は body=True のときだけ開く。休止は 409・金庫でスコープ無しは 403。"""
    sh = registry.get(shard_id)
    if sh.vault:
        if not scope.vault:
            raise ShardError("守る資料の分野です。本人のログインか、AONEXIS の連携の鍵（vault）が要ります", 403)
        guard.mark_read()
    if sh.state == "dormant":
        raise ShardError("その分野は休止中です。設定 › 時間と保存 › 知識の置き場の分け方で状態を切り替えてください", 409)
    e = _entry(shard_id)
    with e.lock:
        if registry.get(shard_id).state == "dormant":      # 鍵を待つ間に休止にされた
            raise ShardError("その分野は休止中です。設定 › 時間と保存 › 知識の置き場の分け方で状態を切り替えてください", 409)
        d = registry.shard_dir(shard_id)
        if e.index is None:
            e.index = shardstore.connect(d / shardstore.INDEX_FILE, shardstore.INDEX_SCHEMA)
        if body and e.body is None:
            e.body = shardstore.connect(d / shardstore.BODY_FILE, shardstore.BODY_SCHEMA)
        if body:
            e.body_used = time.monotonic()
        try:
            yield e.index, (e.body if body else None)
        finally:
            if body:
                e.body_used = time.monotonic()
    if body:
        _sweep(skip=shard_id)
