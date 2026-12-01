"""Noesis どうしのデータリンク（追う側 = follower）。QNAP の Noesis（primary）の差分を、推論 PC の開発用 Noesis が取り込む。

2026-11-30 利用者「Noesis 同士でデータリンクできる機能を。QNAP で起動するが、推論 PC 側と差分データ同期しておき、QNAP の負荷…を推論 PC 側で同期取得して改善に役立てる」。

- **向きは一方向**: primary が正本。follower は primary の **読み取りの API だけ**を GET で呼ぶ（`_Client` に書き込みの道具が無い。つなぐ POST /link/pair は 1 回だけで、データは送らない）。
  primary のデータへ書き戻す機能は作らない（開発中の不具合で本番のデータを壊さない）。
- **連携は既存の鍵つきの仕組み**: つなぐ番号（link.py）で POST /link/pair に `kind=noesis` を送ると、primary が **読み取りだけ**のトークン（scope=peer。link_user・書き込みの API は通さない）を返す。
  トークンは secretbox（`peer_token`）に暗号化して置き、設定・ログ・画面には出さない。機密・金庫の範囲は、つなぐときの primary の設定（link.allow_confidential・link.allow_vault）で決まる（無ければ primary が 403）。
- **何を取り込むか**: ①ニュース・物（Things）・イベント・辺: `GET /changes?kinds=items,entities,events,rels`（cursor の続き。reset なら取り直す）→ 手元の `peer/mirror.sqlite3` の rows へ。
  自分の記事の DB には**混ぜない**（id が衝突する・開発用の自分のデータを壊さない）。 ②知識の分野（settings.peer.shards の分野だけ）: `GET /changes?shard=`（分野ごとの cursor・墓標・reset）→
  **入口 intake.py を通して**手元の同じ名前の分野へ（索引・全文検索が使える）。埋め込みは配られないので手元で作る。 ③負荷の記録: `GET /load/samples` → `peer/load.sqlite3`（loadlog.Store と同じ形）。
- **取得の重複を避ける**: つないで有効の間、自分の自動の取得（ニュース・connector）は止める（settings.peer.stop_own_fetch の既定 true。service.news_loop が `fetch_paused()` を見る）。
- 同期は 1 回ごとに時間の枠（BUDGET_SECONDS）。残りは次の回で続ける。失敗は握りつぶさず、段ごとに履歴へ残す（片方が失敗しても他の段は進める）。
"""
from __future__ import annotations

import asyncio
import json
import logging
import socket
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from noesis import timeutil
from noesis import egress, link, loadlog, secretbox, settings, writer
from noesis import config
from noesis.config import data_dir
from noesis.knowledge import intake, pool, registry
from noesis.knowledge.registry import ShardError

logger = logging.getLogger("noesis.peer")

TOKEN_NAME = "peer_token"
NEWS_KINDS = "items,entities,events,rels"
PAGE = 1000
BUDGET_SECONDS = 25.0
HTTP_TIMEOUT = 20.0
MAX_BODY = 64 * 1024 * 1024
HISTORY_KEEP = 40
_run_lock = threading.Lock()
_wake = threading.Event()


class PeerError(Exception):
    """利用者に見せてよい理由つきの失敗。"""

    def __init__(self, message: str, status: int = 422) -> None:
        super().__init__(message)
        self.message = message
        self.status = status


_now = timeutil.now_iso


def _dir() -> Path:
    p = data_dir() / "peer"
    p.mkdir(parents=True, exist_ok=True, mode=0o700)
    return p


# ---- 手元の写し（mirror） ----

def _conn() -> sqlite3.Connection:
    c = sqlite3.connect(_dir() / "mirror.sqlite3", timeout=10)
    c.row_factory = sqlite3.Row
    c.executescript("""
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS rows (kind TEXT NOT NULL, id INTEGER NOT NULL, data TEXT NOT NULL, PRIMARY KEY (kind, id));
CREATE TABLE IF NOT EXISTS docmap (shard TEXT NOT NULL, remote_id INTEGER NOT NULL, ident TEXT NOT NULL, PRIMARY KEY (shard, remote_id));
CREATE TABLE IF NOT EXISTS history (id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, step TEXT NOT NULL, ok INTEGER NOT NULL, detail TEXT NOT NULL);
""")
    return c


def _kv(key: str, default: str = "") -> str:
    path = _dir() / "mirror.sqlite3"
    if not path.exists():
        return default
    c = _conn()
    try:
        r = c.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
        return r["value"] if r else default
    finally:
        c.close()


def _kv_set(c: sqlite3.Connection, key: str, value: str) -> None:
    c.execute("INSERT INTO kv (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))


def _write(name: str, fn):
    """mirror への書き込みは Write Coordinator の書き手のスレッドで（1 回 = 1 トランザクション）。"""
    def do():
        c = _conn()
        try:
            with c:
                return fn(c)
        finally:
            c.close()
    return writer.run(f"peer.{name}", do, user=False)


def _read(fn):
    c = _conn()
    try:
        return fn(c)
    finally:
        c.close()


def load_store() -> loadlog.Store:
    return loadlog.Store(_dir() / "load.sqlite3")


# ---- 状態 ----

def _state() -> dict:
    raw = _kv("state")
    try:
        return json.loads(raw) if raw else {}
    except ValueError:
        return {}


def _save_state(patch: dict) -> dict:
    cur = {**_state(), **patch}
    _write("state", lambda c: _kv_set(c, "state", json.dumps(cur, ensure_ascii=False)))
    return cur


def paired() -> bool:
    return bool(_state().get("url")) and secretbox.has_secret(TOKEN_NAME)


def enabled() -> bool:
    st = _state()
    return bool(st.get("url")) and bool(st.get("enabled", True)) and secretbox.has_secret(TOKEN_NAME)


def fetch_paused() -> bool:
    """自分の自動の取得（ニュース・connector）を止めるか: つないで有効、かつ設定 peer.stop_own_fetch。"""
    try:
        return enabled() and bool(settings.load()["peer"]["stop_own_fetch"])
    except Exception:  # noqa: BLE001 - 判定できなければ止めない（従来どおり）
        return False


def normalize_url(raw: str) -> str:
    """相手の URL（http/https の origin だけ）。利用者情報・パス・問い合わせは受けない。LAN の相手が前提なので内部のアドレスは許す（管理者の操作だけ）。"""
    try:
        p = urlsplit(str(raw or "").strip())
        port = p.port
    except ValueError:
        raise PeerError("相手の URL の形が正しくありません") from None
    if p.scheme not in ("http", "https") or not p.hostname or p.username or p.password or p.query or p.fragment or p.path not in ("", "/"):
        raise PeerError("相手の URL は http://ホスト:ポート の形で入れてください（パス・利用者情報は付けません）")
    host = f"[{p.hostname}]" if ":" in p.hostname else p.hostname
    return f"{p.scheme}://{host}" + (f":{port}" if port else "")


# ---- 通信（読み取りだけ） ----

class _Client:
    """相手への GET だけ。書き込みの道具を持たない（follower は primary へ書かない）。つなぐときの POST は pair() が別に 1 回だけ行う。"""

    def __init__(self, base: str, token: str) -> None:
        self._http = egress.lan_sync_client(base_url=base, timeout=HTTP_TIMEOUT, headers={"Authorization": f"Bearer {token}", "User-Agent": "Noesis-peer/1"})

    def get(self, path: str, **params) -> dict:
        try:
            with self._http.stream("GET", path, params={k: v for k, v in params.items() if v is not None}) as r:
                data = bytearray()
                for chunk in r.iter_bytes():
                    data += chunk
                    if len(data) > MAX_BODY:
                        raise PeerError("相手の応答が大きすぎます")
                if r.status_code >= 400:
                    detail = ""
                    try:
                        detail = str(json.loads(data).get("detail", ""))[:200]
                    except (ValueError, AttributeError):
                        pass
                    raise PeerError(f"相手が {r.status_code} を返しました{('：' + detail) if detail else ''}", r.status_code)
                return json.loads(data)
        except egress.EgressRejected as exc:
            raise PeerError(f"相手へは接続しませんでした（{exc}）", 502) from None
        except httpx.HTTPError as exc:
            raise PeerError(f"相手につながりません（{type(exc).__name__}）。URL と、相手が起きているかを確かめてください", 502) from None

    def close(self) -> None:
        self._http.close()


def pair(url: str, code: str, name: str = "") -> dict:
    """つなぐ番号（primary の画面で出した 6 桁）で、読み取りだけのトークンをもらう。"""
    base = normalize_url(url)
    if not (code or "").isdigit() or len(code) != 6:
        raise PeerError("つなぐ番号は 6 桁の数字です")
    me = link.hub_identity()
    label = " ".join((name or socket.gethostname() or "follower").split())[:60]
    try:
        with egress.lan_sync_client(timeout=HTTP_TIMEOUT) as http:
            r = http.post(f"{base}/api/v1/link/pair", json={"code": code, "name": label, "public_key": me["public_key"], "kind": "noesis"})
    except egress.EgressRejected as exc:
        raise PeerError(f"相手へは接続しませんでした（{exc}）", 502) from None
    except httpx.HTTPError as exc:
        raise PeerError(f"相手につながりません（{type(exc).__name__}）", 502) from None
    if r.status_code != 200:
        detail = ""
        try:
            detail = str(r.json().get("detail", ""))[:200]
        except ValueError:
            pass
        raise PeerError(detail or f"つなげませんでした（{r.status_code}）", r.status_code if r.status_code in (403, 422, 429) else 502)
    body = r.json()
    token = str(body.get("token") or "")
    if not token.startswith(link.auth.TOKEN_PREFIX):
        raise PeerError("相手が返したトークンの形が正しくありません（相手は Noesis ではないかもしれません）", 502)
    secretbox.set_secret(TOKEN_NAME, token)
    st = _save_state({"url": base, "name": label, "peer_fingerprint": str(body.get("fingerprint", "")), "my_fingerprint": me["fingerprint"], "paired_at": _now(),
                      "sensitivities": body.get("sensitivities") or ["public"], "enabled": True, "last_error": ""})
    _write("reset_cursors", lambda c: c.execute("DELETE FROM kv WHERE key LIKE 'cur:%'"))
    logger.info("相手の Noesis とつなぎました（追う側）")
    _wake.set()
    return public_status(st)


def unpair(purge: bool = False) -> dict:
    """つなぎを解く（トークンを消す。相手側のトークンの取り消しは相手の画面で）。purge なら取り込んだ写しも消す。"""
    secretbox.delete_secret(TOKEN_NAME)

    def do(c: sqlite3.Connection) -> None:
        c.execute("DELETE FROM kv WHERE key IN ('state') OR key LIKE 'cur:%'")
        if purge:
            c.execute("DELETE FROM rows")
            c.execute("DELETE FROM docmap")
    _write("unpair", do)
    if purge:
        for p in (_dir() / "load.sqlite3",):
            p.unlink(missing_ok=True)
    return public_status({})


def set_enabled(on: bool) -> dict:
    if not _state().get("url"):
        raise PeerError("まだ相手とつないでいません", 409)
    st = _save_state({"enabled": bool(on)})
    if on:
        _wake.set()
    return public_status(st)


# ---- 同期 ----

def _log(step: str, ok: bool, detail: str) -> None:
    def do(c: sqlite3.Connection) -> None:
        c.execute("INSERT INTO history (at, step, ok, detail) VALUES (?, ?, ?, ?)", (_now(), step, 1 if ok else 0, detail[:300]))
        c.execute("DELETE FROM history WHERE id NOT IN (SELECT id FROM history ORDER BY id DESC LIMIT ?)", (HISTORY_KEEP,))
    _write("history", do)


def _apply_news(changes: list[dict]) -> int:
    def do(c: sqlite3.Connection) -> int:
        n = 0
        for ch in changes:
            kind, rid = ch["kind"], int(ch["id"])
            if ch["op"] == "upsert" and ch.get("data") is not None:
                c.execute("INSERT OR REPLACE INTO rows (kind, id, data) VALUES (?, ?, ?)", (kind, rid, json.dumps(ch["data"], ensure_ascii=False, separators=(",", ":"))))
            else:      # delete・archive（重複として畳まれた記事）は写しからも外す
                c.execute("DELETE FROM rows WHERE kind = ? AND id = ?", (kind, rid))
            n += 1
        return n
    return _write("news", do)


def _sync_news(cl: _Client, deadline: float, cfg: dict) -> dict:
    cur = int(_kv("cur:news", "0"))
    kinds = ",".join(k for k, on in (("items", cfg["sync_news"]), ("entities", cfg["sync_things"] or cfg["sync_news"]), ("events", cfg["sync_news"]), ("rels", cfg["sync_things"])) if on)
    if not kinds:
        return {"applied": 0, "skipped": True}
    total = 0
    while True:
        r = cl.get("/api/v1/changes", cursor=cur, limit=PAGE, kinds=kinds)
        if r.get("reset"):      # 相手のデータが作り直された: 写しを空にして最初から
            _write("reset_news", lambda c: (c.execute("DELETE FROM rows"), _kv_set(c, "cur:news", "0")))
            cur = 0
            _log("news", True, "相手のデータが作り直されたので、写しを取り直します")
            continue
        total += _apply_news(r["changes"])
        cur = int(r["cursor"])
        _write("cur_news", lambda c, v=cur: _kv_set(c, "cur:news", str(v)))
        _write("latest_news", lambda c, v=int(r["latest"]): _kv_set(c, "latest:news", str(v)))
        if not r.get("has_more") or time.monotonic() > deadline:
            return {"applied": total, "cursor": cur, "latest": int(r["latest"]), "more": bool(r.get("has_more"))}


def _ensure_local_shard(cl: _Client, sid: str) -> registry.Shard:
    try:
        return registry.get(sid)
    except ShardError:
        info = next((s for s in cl.get("/api/v1/knowledge/shards", include_vault="true" if registry.is_vault_id(sid) else None).get("shards", []) if s["id"] == sid), None)
        if info is None:
            raise PeerError(f"相手に分野 {sid} がありません", 404) from None
        return registry.add(sid, info.get("label") or sid, vault=bool(info.get("vault")), needs_policy=bool(info.get("needs_policy")))


def _doc_args(shard: registry.Shard, d: dict) -> tuple[dict, dict]:
    pol = {"ai_use": d.get("ai_use") or "allowed", "store_fulltext": bool(d.get("store_fulltext")),
           "basis": d.get("basis") or "primary の Noesis から複製", "decision": (d.get("policy") or {}).get("decision") or {}}
    if not shard.vault:
        pol["sensitivity"] = "public"
    body = d.get("body") or {}
    rec = {k: d.get(k) for k in ("ident", "kind", "title", "url", "source", "published_at", "version", "abstract", "meta")}
    return rec, {"policy": pol, "body": body.get("text"), "chunks": [{"text": c["text"], "locator": c.get("locator") or {}} for c in body.get("chunks") or []]}


def _local_doc_id(sid: str, scope: pool.Scope, ident: str) -> int | None:
    with pool.acquire(sid, scope, body=False) as (idx, _b):
        r = idx.execute("SELECT id FROM docs WHERE ident = ?", (ident,)).fetchone()
    return int(r["id"]) if r else None


def _sync_shard(cl: _Client, sid: str, deadline: float) -> dict:
    sh = _ensure_local_shard(cl, sid)
    scope = pool.Scope(True) if sh.vault else pool.PUBLIC
    key = f"cur:shard:{sid}"
    cur = int(_kv(key, "0"))
    applied = removed = skipped = 0
    seen_reset: set[int] | None = None
    while True:
        r = cl.get("/api/v1/changes", shard=sid, cursor=cur, limit=200, include_vault="true" if sh.vault else None)
        if r.get("reset"):
            cur, seen_reset = 0, set()
            _log(f"shard:{sid}", True, "相手の分野が作り直されたので、取り直します")
            continue
        for ch in r["changes"]:
            rid = int(ch["id"])
            if ch["op"] == "delete":
                row = _read(lambda c, a=rid: c.execute("SELECT ident FROM docmap WHERE shard = ? AND remote_id = ?", (sid, a)).fetchone())
                if row is not None:
                    local = _local_doc_id(sid, scope, row["ident"])
                    if local is not None:
                        intake.remove(sid, scope, local)
                        removed += 1
                _write("docmap_del", lambda c, a=rid: c.execute("DELETE FROM docmap WHERE shard = ? AND remote_id = ?", (sid, a)))
                continue
            d = ch["data"]
            rec, kw = _doc_args(sh, d)
            try:
                intake.intake(sid, scope, rec, via="link", **kw)
            except ShardError as exc:
                if exc.status == 409:      # 休止中の分野には書かない（手元で状態を変えれば次の回で追いつく）
                    raise PeerError(exc.message, 409) from None
                skipped += 1
                _log(f"shard:{sid}", False, f"文書 {rid} を取り込めません: {exc.message}")
                continue
            _write("docmap_put", lambda c, a=rid, i=d["ident"]: c.execute("INSERT OR REPLACE INTO docmap (shard, remote_id, ident) VALUES (?, ?, ?)", (sid, a, i)))
            if seen_reset is not None:
                seen_reset.add(rid)
            applied += 1
        cur = int(r["cursor"])
        _write("cur_shard", lambda c, v=cur: _kv_set(c, key, str(v)))
        if not r.get("has_more"):
            if seen_reset is not None:      # reset のあとの取り直しが終わった: 相手に無くなった文書を手元からも消す
                gone = _read(lambda c: [dict(x) for x in c.execute("SELECT remote_id, ident FROM docmap WHERE shard = ?", (sid,))])
                for g in gone:
                    if g["remote_id"] not in seen_reset:
                        local = _local_doc_id(sid, scope, g["ident"])
                        if local is not None:
                            intake.remove(sid, scope, local)
                            removed += 1
                        _write("docmap_del", lambda c, a=g["remote_id"]: c.execute("DELETE FROM docmap WHERE shard = ? AND remote_id = ?", (sid, a)))
            return {"applied": applied, "removed": removed, "skipped": skipped, "cursor": cur, "latest": int(r["latest"]), "more": False}
        if time.monotonic() > deadline:
            return {"applied": applied, "removed": removed, "skipped": skipped, "cursor": cur, "latest": int(r["latest"]), "more": True}


@loadlog.timed("peer_sync")
def sync_once(*, only: str = "") -> dict:
    """1 回の同期（同期の関数。async からは to_thread）。段ごとに成否を返す。同時に 2 つは走らない（走っていれば busy）。"""
    if not _run_lock.acquire(blocking=False):
        return {"busy": True}
    t0 = time.monotonic()
    out: dict = {"steps": {}}
    try:
        st = _state()
        token = secretbox.get_secret(TOKEN_NAME)
        if not st.get("url") or not token:
            raise PeerError("まだ相手とつないでいません", 409)
        cfg = settings.load()
        deadline = t0 + BUDGET_SECONDS
        cl = _Client(st["url"], token)
        try:
            try:      # 相手が QNAP か Linux か（health は認証なし。取れなくても同期は続ける）
                plat = str(cl.get("/api/v1/health").get("platform", ""))
                if plat in ("qnap", "linux") and plat != st.get("peer_platform"):
                    st = _save_state({"peer_platform": plat})
            except PeerError:
                pass
            steps: list[tuple[str, object]] = []
            if cfg["peer"]["sync_news"] or cfg["peer"]["sync_things"]:
                steps.append(("news", lambda: _sync_news(cl, deadline, cfg["peer"])))
            for sid in cfg["peer"]["shards"]:
                steps.append((f"shard:{sid}", lambda sid=sid: _sync_shard(cl, sid, deadline)))
            if cfg["peer"]["sync_load"]:
                steps.append(("load", lambda: _sync_load(cl, deadline, cfg["load"])))
            for name, fn in steps:
                if only and not name.startswith(only):
                    continue
                try:
                    out["steps"][name] = {"ok": True, **fn()}
                    r = out["steps"][name]
                    if r.get("applied") or r.get("removed"):
                        _log(name, True, f"取り込み {r.get('applied', 0)} 件・削除 {r.get('removed', 0)} 件")
                except PeerError as exc:
                    out["steps"][name] = {"ok": False, "error": exc.message}
                    _log(name, False, exc.message)
                except Exception as exc:  # noqa: BLE001 - 1 つの段の失敗で他の段を止めない
                    logger.exception("相手との同期の段が失敗しました: %s", name)
                    out["steps"][name] = {"ok": False, "error": f"内部の失敗（{type(exc).__name__}）。ログを見てください"}
                    _log(name, False, f"内部の失敗（{type(exc).__name__}）")
        finally:
            cl.close()
        failed = [k for k, v in out["steps"].items() if not v["ok"]]
        _save_state({"last_attempt": _now(), "last_ok": _now() if not failed else st.get("last_ok", ""), "last_error": "; ".join(f"{k}: {out['steps'][k]['error']}" for k in failed)[:300],
                     "last_seconds": round(time.monotonic() - t0, 2)})
        out["ok"] = not failed
        return out
    except PeerError as exc:
        _save_state({"last_attempt": _now(), "last_error": exc.message})
        _log("sync", False, exc.message)
        raise
    finally:
        _run_lock.release()


def _sync_load(cl: _Client, deadline: float, load_cfg: dict) -> dict:
    store = load_store()
    since = int(_kv("cur:load", "0"))
    total = 0
    while True:
        r = cl.get("/api/v1/load/samples", since=since, limit=2000)
        rows = r.get("samples") or []
        if since and not rows and int(r.get("now", 0)) and since > int(r["now"]) + 3600:      # 相手の時計が大きく戻った/作り直し: 取り直す
            since = 0
            _write("reset_load", lambda c: _kv_set(c, "cur:load", "0"))
            continue
        if rows:
            store.add(rows, keep_days=int(load_cfg["keep_days"]), max_mb=int(load_cfg["max_mb"]))
            total += len(rows)
            since = int(r["latest"])
            _write("cur_load", lambda c, v=since: _kv_set(c, "cur:load", str(v)))
        if not r.get("has_more") or time.monotonic() > deadline:
            return {"applied": total, "cursor": since, "more": bool(r.get("has_more"))}


def resync() -> None:
    """全部取り直す（カーソルを戻す。取り込み済みの文書は同じ内容なら何もしない）。"""
    _write("resync", lambda c: (c.execute("DELETE FROM kv WHERE key LIKE 'cur:%'"), c.execute("DELETE FROM rows")))
    _wake.set()


# ---- 状態の表示 ----

def counts() -> dict:
    path = _dir() / "mirror.sqlite3"
    if not path.exists():
        return {"items": 0, "entities": 0, "events": 0, "rels": 0, "docs": 0}
    c = _conn()
    try:
        out = {k: 0 for k in ("items", "entities", "events", "rels")}
        for r in c.execute("SELECT kind, COUNT(*) AS n FROM rows GROUP BY kind"):
            out[r["kind"]] = r["n"]
        out["docs"] = c.execute("SELECT COUNT(*) FROM docmap").fetchone()[0]
        return out
    finally:
        c.close()


def public_status(st: dict | None = None) -> dict:
    st = _state() if st is None else st
    ok = bool(st.get("url")) and secretbox.has_secret(TOKEN_NAME)
    cfg = settings.load()
    cur, latest = int(_kv("cur:news", "0")), int(_kv("latest:news", "0"))
    hist: list[dict] = []
    if (_dir() / "mirror.sqlite3").exists():
        c = _conn()
        try:
            hist = [dict(r) for r in c.execute("SELECT at, step, ok, detail FROM history ORDER BY id DESC LIMIT 12")]
        finally:
            c.close()
    store = load_store()
    return {"paired": ok, "enabled": ok and bool(st.get("enabled", True)), "url": st.get("url", "") if ok else "", "name": st.get("name", ""), "peer_fingerprint": st.get("peer_fingerprint", ""),
            "my_fingerprint": st.get("my_fingerprint", ""), "peer_platform": st.get("peer_platform", ""), "my_platform": config.platform(), "paired_at": st.get("paired_at", ""), "sensitivities": st.get("sensitivities") or [], "last_ok": st.get("last_ok", ""),
            "last_attempt": st.get("last_attempt", ""), "last_error": st.get("last_error", ""), "last_seconds": st.get("last_seconds"), "running": _run_lock.locked(),
            "stop_own_fetch": bool(cfg["peer"]["stop_own_fetch"]), "fetch_paused": ok and bool(st.get("enabled", True)) and bool(cfg["peer"]["stop_own_fetch"]),
            "lag": {"news": max(0, latest - cur)}, "cursors": {"news": cur, "load": int(_kv("cur:load", "0"))}, "counts": counts(),
            "load": {"samples": store.count(), "latest": store.latest()}, "history": hist, "settings": cfg["peer"]}


async def loop() -> None:
    """設定の間隔（既定 15 分）ごとに同期する。失敗したら、間隔を倍々にして（最大 1 時間）待つ。つないでいなければ何もしない。"""
    fails = 0
    while True:
        wait = 30.0
        try:
            from noesis import rest

            if enabled() and not rest.active():      # お休み中は書き込まない（お休みモードの決まり）
                cfg = settings.load()["peer"]
                last = _state().get("last_attempt", "")
                due = True
                if last:
                    age = (datetime.now(timezone.utc) - datetime.strptime(last, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)).total_seconds()
                    due = age >= min(3600, cfg["interval_minutes"] * 60 * (2 ** min(fails, 3) if fails else 1))
                if due or _wake.is_set():
                    _wake.clear()
                    try:
                        res = await asyncio.to_thread(sync_once)
                        fails = 0 if res.get("ok", True) else fails + 1
                    except PeerError:
                        fails += 1
        except Exception:  # noqa: BLE001
            logger.exception("相手との同期の見張りが失敗しました")
        await asyncio.sleep(wait)


def sample_rows(kind: str, limit: int) -> dict:
    """写した物・辺・記事の新しい順の見本（開発の確かめ用）。"""
    if not (_dir() / "mirror.sqlite3").exists():
        return {"kind": kind, "rows": []}
    c = _conn()
    try:
        return {"kind": kind, "rows": [json.loads(r["data"]) for r in c.execute("SELECT data FROM rows WHERE kind = ? ORDER BY id DESC LIMIT ?", (kind, limit))]}
    finally:
        c.close()
