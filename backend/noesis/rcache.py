"""検索の道具（/retrieve/*・/graph/*・/research）の共通の土台: メモリのキャッシュ（版つき）・時間の上限・応答の大きさの上限。v0.6。

- **キャッシュ**: 同じ要求（道具の名前・区分の範囲・本文の JSON）の応答を、JSON の bytes のままメモリに持つ（LRU・全体で 32MB・1 件 1MB まで・5 分）。
  **版**は SQLite の `PRAGMA data_version`（別の接続がコミットすると値が変わる）。キャッシュ専用の接続を 1 本だけ持ち、書き込みは 1 度もしない。
  Write Coordinator のまとめ書き・仕事の取り込み・画面の操作など、**どの経路で DB が変わっても**版が変わり、古い応答は返らない（版の違うキーは使われず、次の追加で捨てる）。
  まだ保存していない（バッファの）変更は DB にまだ無いので、応答にも入らない（DB の中身と同じ）。
  区分の範囲（scopes）はキーに入る＝別の区分の応答を取り違えない。認証はキャッシュの前（依存）で済んでいる。
- **時間の上限**: `Budget`（時計の期限）。段の間・ループの中で `expired()` を見て、いまの結果で止める（応答に truncated と理由）。
  それとは別に、SQLite が 1 つの SQL に長くかかったら止める（progress handler。期限の 3 倍で 503）＝重い問い合わせが居座らない。
- **応答の大きさ**: 道具ごとの件数の上限（各 API の定数）と、応答の JSON が MAX_RESPONSE_BYTES（1MB）を超えたら 413 にせず、件数を減らして truncated を立てる（`fit`）。
"""
from __future__ import annotations

import gzip
import hashlib
import json
import sqlite3
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from contextlib import contextmanager

from fastapi import HTTPException, Request
from fastapi.responses import Response

from noesis import db as news_db

MAX_RESPONSE_BYTES = 1_000_000
CACHE_TOTAL_BYTES = 32_000_000
CACHE_TTL = 300.0
BUDGET_DEFAULT_MS, BUDGET_MAX_MS = 400, 3000
HARD_FACTOR = 3.0

_lock = threading.Lock()
_probe: dict = {"path": "", "conn": None}
_store: OrderedDict[tuple, tuple[float, bytes, bytes | None, str]] = OrderedDict()      # 時刻・JSON・gzip（作り置き。要求が request つきで 4KB 以上のときだけ）・ETag
GZIP_MIN_BYTES = 4096
GZIP_LEVEL = 6      # 9 は 2〜3 倍遅く、縮みは 1〜2% しか違わない（点 3 万の地図で実測）
_bytes = [0]
stats = {"hit": 0, "miss": 0, "evicted": 0, "uncacheable": 0}


# ---- 版 ----

def data_version() -> int:
    """DB の版（別の接続のコミットで変わる整数）。キャッシュ専用の接続で読む（その接続は書かない）。DB のファイルが変わったら（試験・作り直し）開き直す。"""
    path = str(news_db.path())
    with _lock:
        ident = news_db._file_ident(path)  # noqa: SLF001
        if _probe["path"] != path or _probe["conn"] is None or _probe.get("ident") != ident:      # 別のファイルに差し替わったら開き直す
            if _probe["conn"] is not None:
                try:
                    _probe["conn"].close()
                except sqlite3.Error:
                    pass
            news_db.engine()      # ファイルと表を用意してから開く
            _probe["conn"] = sqlite3.connect(path, timeout=10, check_same_thread=False, isolation_level=None)
            _probe["path"] = path
            _probe["ident"] = news_db._file_ident(path)  # noqa: SLF001
            _store.clear()
            _memo.clear()
            _bytes[0] = 0
        return int(_probe["conn"].execute("PRAGMA data_version").fetchone()[0])


def reset() -> None:
    """試験用: キャッシュと版の接続を捨てる。"""
    with _lock:
        if _probe["conn"] is not None:
            try:
                _probe["conn"].close()
            except sqlite3.Error:
                pass
        _probe.update(path="", conn=None)
        _store.clear()
        _memo.clear()
        _bytes[0] = 0
        for k in stats:
            stats[k] = 0


def snapshot() -> dict:
    with _lock:
        return {**stats, "entries": len(_store), "bytes": _bytes[0]}


# ---- 時間 ----

class Budget:
    """時計の期限。ms ミリ秒後。`expired()` を見て止める。`hit` は期限で止めた印（応答の truncated の理由）。"""

    def __init__(self, ms: int) -> None:
        self.ms = max(10, min(int(ms), BUDGET_MAX_MS))
        self.start = time.monotonic()
        self.deadline = self.start + self.ms / 1000
        self.hit = False

    def expired(self) -> bool:
        if time.monotonic() > self.deadline:
            self.hit = True
        return self.hit

    def elapsed_ms(self) -> float:
        return round((time.monotonic() - self.start) * 1000, 1)


@contextmanager
def hard_limit(db, budget: Budget):
    """SQLite の 1 つの SQL が期限の HARD_FACTOR 倍を超えたら止める（OperationalError の interrupted を 503 にする）。接続は元に戻す。"""
    raw = db.connection().connection.driver_connection
    limit = budget.start + budget.ms / 1000 * HARD_FACTOR
    raw.set_progress_handler(lambda: 1 if time.monotonic() > limit else 0, 20000)
    try:
        yield
    except Exception as exc:  # noqa: BLE001
        if "interrupt" in str(exc).lower():
            raise HTTPException(status_code=503, detail=f"時間の上限（{budget.ms}ms の {HARD_FACTOR:g} 倍）を超えたので止めました。条件を絞ってください") from None
        raise
    finally:
        raw.set_progress_handler(None, 0)


# ---- 応答の大きさ ----

def fit(payload: dict, lists: list[tuple[dict, str]], max_bytes: int = MAX_RESPONSE_BYTES) -> dict:
    """payload の JSON が max_bytes を超えるなら、lists（(辞書, キー)＝長い配列の置き場）の最も長いものから半分ずつ減らして収める。減らしたら payload["truncated"]・
    payload["size_limited"] を立てる。配列の先頭ほど良い順＝減らすのは後ろ。"""
    guard = 0
    while guard < 40:
        size = len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        if size <= max_bytes:
            return payload
        holder, key = max(lists, key=lambda hk: len(hk[0].get(hk[1], [])))
        n = len(holder.get(key, []))
        if n <= 1:
            break
        holder[key] = holder[key][: max(1, n // 2)]
        payload["truncated"] = True
        payload["size_limited"] = True
        guard += 1
    return payload


# ---- Python の値のキャッシュ（版つき） ----

_memo: OrderedDict[tuple, tuple[float, object]] = OrderedDict()
MEMO_MAX = 64
MEMO_TTL = 300.0


def memo(name: str, key: tuple, compute: Callable[[], object], *, ttl: float = MEMO_TTL):
    """compute() の結果（読むだけの dict・list）を、(名前・key・DB の版) で覚える。応答の JSON でなく Python の値を覚えるので、ホームのように
    別の応答へ組み込まれる集計（話題の動きなど）にも使える。**返した値は書き換えない**こと。DB が変わる（版が変わる）か ttl 秒で作り直す。
    まだ書いていない（バッファの）変更は DB に無いので、バッファを見る計算には使わない。"""
    version = data_version()
    full = (str(news_db.path()), name, key, version)
    now = time.monotonic()
    with _lock:
        found = _memo.get(full)
        if found is not None and now - found[0] < ttl:
            _memo.move_to_end(full)
            stats["hit"] += 1
            return found[1]
    value = compute()
    if data_version() == version:
        with _lock:
            for k in [k for k in _memo if k[-1] != version]:
                _memo.pop(k)
            _memo[full] = (now, value)
            while len(_memo) > MEMO_MAX:
                _memo.popitem(last=False)
    return value


# ---- キャッシュつきの実行 ----

def _etag(data: bytes) -> str:
    """応答の中身から決める ETag（版や再起動に依らず、中身が同じなら同じ。弱い印: gzip と素の両方に同じ印を使う）。"""
    return 'W/"' + hashlib.sha1(data).hexdigest()[:24] + '"'


def _wants_gzip(request: Request | None) -> bool:
    return request is not None and "gzip" in request.headers.get("accept-encoding", "").lower()


def _respond(request: Request | None, data: bytes, gz: bytes | None, etag: str, headers: dict[str, str]) -> Response:
    """request つきなら ETag・If-None-Match（304）・gzip（作り置きをそのまま返す＝都度は圧縮しない）。request なし（従来の道具）は従来どおりの素の応答。"""
    if request is None:
        return Response(data, media_type="application/json", headers=headers)
    h = {**headers, "ETag": etag, "Cache-Control": "private, no-cache", "Vary": "Accept-Encoding"}
    inm = request.headers.get("if-none-match", "")
    if inm and (inm.strip() == "*" or etag in {t.strip() for t in inm.split(",")} or etag[2:] in {t.strip() for t in inm.split(",")}):
        return Response(status_code=304, headers=h)
    if gz is not None and _wants_gzip(request):
        return Response(gz, media_type="application/json", headers={**h, "Content-Encoding": "gzip"})
    return Response(data, media_type="application/json", headers=h)


def json_response(request: Request, payload: dict | list) -> Response:
    """キャッシュしない大きな応答（数十〜数百 KB の一覧・詳細）の返し方: 素の辞書だけなので FastAPI の型の変換を通さず直列化し、gzip と ETag（変わりなければ 304）を付ける。
    中身の JSON は同じ。日時などの物が混じっていれば TypeError で気づける（default は付けない）。"""
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    gz = gzip.compress(data, GZIP_LEVEL, mtime=0) if len(data) >= GZIP_MIN_BYTES and _wants_gzip(request) else None
    return _respond(request, data, gz, _etag(data), {})


def cached(tool: str, scopes: list[str], body: dict, compute: Callable[[], dict], *, max_bytes: int = MAX_RESPONSE_BYTES, request: Request | None = None) -> Response:
    """compute() の結果（JSON にできる辞書）を、(道具・区分・本文・DB の版) をキーにキャッシュして JSON で返す。
    応答のヘッダ: X-Cache（hit・miss）・X-Data-Version。本文の meta は計算したときのもの（elapsed_ms は計算にかかった時間）。
    request を渡した道具（大きな地図）は、計算したときに gzip と ETag を 1 回だけ作ってキャッシュに持つ（QNAP の CPU を毎回使わない）。
    同じ中身なら If-None-Match で 304（本文を送らない）。"""
    version = data_version()
    key = (str(news_db.path()), tool, tuple(scopes), json.dumps(body, sort_keys=True, ensure_ascii=False, default=str), version)
    now = time.monotonic()
    with _lock:
        found = _store.get(key)
        if found is not None and now - found[0] < CACHE_TTL:
            _store.move_to_end(key)
            stats["hit"] += 1
            return _respond(request, found[1], found[2], found[3], {"X-Cache": "hit", "X-Data-Version": str(version)})
    payload = compute()
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str).encode("utf-8")
    gz = gzip.compress(data, GZIP_LEVEL, mtime=0) if request is not None and len(data) >= GZIP_MIN_BYTES else None
    etag = _etag(data) if request is not None else ""
    with _lock:
        stats["miss"] += 1
        # 計算のあいだに DB が変わっていたら（版が違う）入れない＝古い応答を新しい版の名前で持たない
        cacheable = len(data) <= max_bytes and not payload.get("no_cache")
    if cacheable and data_version() == version:
        size = len(data) + (len(gz) if gz else 0)
        with _lock:
            old = _store.pop(key, None)
            if old is not None:
                _bytes[0] -= len(old[1]) + (len(old[2]) if old[2] else 0)
            for k in [k for k in _store if k[-1] != version]:      # 版の古いものは使われない
                dropped = _store.pop(k)
                _bytes[0] -= len(dropped[1]) + (len(dropped[2]) if dropped[2] else 0)
                stats["evicted"] += 1
            _store[key] = (now, data, gz, etag)
            _bytes[0] += size
            while _bytes[0] > CACHE_TOTAL_BYTES and _store:
                _, (_, dropped_data, dropped_gz, _e) = _store.popitem(last=False)
                _bytes[0] -= len(dropped_data) + (len(dropped_gz) if dropped_gz else 0)
                stats["evicted"] += 1
    else:
        stats["uncacheable"] += 1
    return _respond(request, data, gz, etag, {"X-Cache": "miss", "X-Data-Version": str(version)})
