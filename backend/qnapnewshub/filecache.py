"""小さな設定ファイルの読み込みをメモリに持つ（QNAP の読み込みを減らす。ARCHITECTURE 9 章「読み込みの削減」）。

settings・channels・hubconf・sources は、取得・書き込み・診断・画面のたびに `load()` で呼ばれる（呼び出しは 50 か所以上）。
そのつどファイルを開いて JSON を解いて検査するのは、設定が変わらないのに読み込みと CPU を使い続ける。
ここでは **ファイルの状態（inode・更新時刻・大きさ）が変わらないあいだは、検査済みの値を返す**。状態の確認は stat 1 回だけで、ファイルの中身は読まない。
- 書き込みは writer.write_file を通るので、書いた直後にここも捨てる（drop）。外から書き換えられても（取り込み・手編集）、状態が変われば次の呼びで読み直す。
- 返す値は deepcopy（呼んだ側が書き換えても、覚えている値は変わらない）。
- 数え（stats）: 読んだ回数・覚えから返した回数。診断と試験が使う。
"""
from __future__ import annotations

import copy
import threading
from collections.abc import Callable
from pathlib import Path

_lock = threading.Lock()
_cache: dict[str, tuple[object, object]] = {}      # path -> (状態, 値)
_stats = {"reads": 0, "hits": 0}


def _sig(path: Path) -> object:
    try:
        st = path.stat()
    except OSError:
        return None      # 無い。無いことも覚える（無いファイルを毎回開きに行かない）
    return (st.st_ino, st.st_mtime_ns, st.st_size)


def get(path: Path, build: Callable[[], object]) -> object:
    """path の状態が前と同じなら覚えた値、違えば build()（ファイルを読んで検査する処理）の結果を覚えて返す。"""
    key = str(path)
    sig = _sig(path)
    with _lock:
        hit = _cache.get(key)
        if hit is not None and hit[0] == sig:
            _stats["hits"] += 1
            return copy.deepcopy(hit[1])
    value = build()
    with _lock:
        _stats["reads"] += 1
        _cache[key] = (sig, copy.deepcopy(value))
    return value


def drop(path: Path | None = None) -> None:
    """覚えを捨てる（path を指定しなければ全部）。"""
    with _lock:
        if path is None:
            _cache.clear()
        else:
            _cache.pop(str(path), None)


def stats() -> dict:
    with _lock:
        return {**_stats, "files": len(_cache)}
