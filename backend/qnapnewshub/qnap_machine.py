"""QNAP の機械（QnapAssistant）を推論 PC の Noesis から操作・計測・同期する（追う側）。

2026-11-30 利用者「QNAP の更新を外部から操作できるように。推論 PC からデータ取得や同期も。QNAP の負荷計測やその結果の計測も」。
QnapAssistant（Go の QPKG）の `/api/remote/*`（token 必須。QnapAssistant の docs/REMOTE.md）を呼ぶ。

- **再利用**: 通信は peer の `_Client`（読み取りの GET だけ・LAN の関所 egress.lan_sync_client・大きさの上限）、負荷の保存と要約・書き出しは loadlog の `Store`・`summarize`・`export`
  （QnapAssistant の点は Noesis の loadlog と同じ列名なので、そのまま同じ Store に入る。画面の LoadView もそのまま使う）。トークンは secretbox（`qnap_token`）。
- **書く道は 2 つだけ**: つなぐ POST /api/remote/pair（番号で 1 回）と、更新の POST /api/remote/update（管理者が確認したときだけ。`X-Qnap-Update-Confirm: install`）。ほかは読み取り。
- **同期**: 15 分ごと（失敗したら倍々に・最大 1 時間）。負荷の点は `since` の差分、データ（設定・モデルの一覧・処理の履歴）は /api/remote/export の写しを 1 つのファイルに置く（鍵の類は相手が除いて渡す）。
- QNAP の読み書きを増やさない: 15 分ごとの GET は相手のメモリの点（とまとめ書き済みの日のファイル）を読むだけ。相手が書く間隔は相手の画面（既定 1 時間）。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx

from qnapnewshub import egress, loadlog, secretbox, settings
from qnapnewshub.config import data_dir
from qnapnewshub.peer import PeerError, _Client, normalize_url

logger = logging.getLogger("qnapnewshub.qnap_machine")

TOKEN_NAME = "qnap_token"
TOKEN_PREFIX = "qa_"
INTERVAL_MINUTES = 15
BUDGET_SECONDS = 25.0
HTTP_TIMEOUT = 20.0
PAGE = 2000
HISTORY_KEEP = 20
_run_lock = threading.Lock()
_wake = threading.Event()


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _dir() -> Path:
    p = data_dir() / "qnap"
    p.mkdir(parents=True, exist_ok=True, mode=0o700)
    return p


def load_store() -> loadlog.Store:
    return loadlog.Store(_dir() / "load.sqlite3")


def _state() -> dict:
    try:
        return json.loads((_dir() / "state.json").read_text("utf-8"))
    except (OSError, ValueError):
        return {}


def _save_state(patch: dict) -> dict:
    from qnapnewshub import writer

    cur = {**_state(), **patch}
    writer.write_file(_dir() / "state.json", json.dumps(cur, ensure_ascii=False), name="qnap.state")
    return cur


def paired() -> bool:
    return bool(_state().get("url")) and secretbox.has_secret(TOKEN_NAME)


def enabled() -> bool:
    return paired() and bool(_state().get("enabled", True))


def _log(step: str, ok: bool, detail: str) -> None:
    hist = (_state().get("history") or [])[: HISTORY_KEEP - 1]
    _save_state({"history": [{"at": _now(), "step": step, "ok": 1 if ok else 0, "detail": detail[:300]}, *hist]})


def _fail(exc: httpx.HTTPError | egress.EgressRejected) -> PeerError:
    if isinstance(exc, egress.EgressRejected):
        return PeerError(f"QNAP へは接続しませんでした（{exc}）", 502)
    return PeerError(f"QNAP につながりません（{type(exc).__name__}）。住所と、QnapAssistant が動いているかを確かめてください", 502)


def _detail(r: httpx.Response) -> str:
    try:
        return r.text.strip()[:200]
    except Exception:  # noqa: BLE001
        return ""


DISABLED_MESSAGE = "QNAP 側で遠隔の操作が無効です（QnapAssistant の画面の更新タブでスイッチを入れ、ペアリングし直してください）"


def _explain(base: str, exc: PeerError) -> PeerError:
    """403 のとき、QNAP の遠隔の操作が無効なのか（LAN の外・権限不足と区別する）を、認証の要らない状態の口で確かめて理由を直す。"""
    if exc.status != 403:
        return exc
    try:
        with egress.lan_sync_client(base_url=base, timeout=5) as http:
            r = http.get("/api/remote/enabled")
        if r.status_code == 200 and r.json().get("enabled") is False:
            return PeerError(DISABLED_MESSAGE, 403)
    except (egress.EgressRejected, httpx.HTTPError, ValueError):
        pass
    return exc


# ---- つなぐ・解く ----

def pair(url: str, code: str, name: str = "") -> dict:
    """QNAP の管理画面の 6 桁の番号で、読み取りと更新の token をもらう（1 回だけの POST）。"""
    base = normalize_url(url)
    if not (code or "").isdigit() or len(code) != 6:
        raise PeerError("つなぐ番号は 6 桁の数字です")
    label = " ".join((name or "Noesis").split())[:60]
    try:
        with egress.lan_sync_client(timeout=HTTP_TIMEOUT) as http:
            r = http.post(f"{base}/api/remote/pair", json={"code": code, "name": label, "scopes": ["read", "update"]})
    except (egress.EgressRejected, httpx.HTTPError) as exc:
        raise _fail(exc) from None
    if r.status_code != 200:
        if "disabled" in _detail(r):
            raise PeerError(DISABLED_MESSAGE, 403)
        raise PeerError(f"つなげませんでした（{r.status_code}）。番号が違うか期限切れです。{_detail(r)}"[:200], 403 if r.status_code == 403 else 502)
    body = r.json()
    token = str(body.get("token") or "")
    if not token.startswith(TOKEN_PREFIX):
        raise PeerError("相手が返した token の形が正しくありません（相手は QnapAssistant ではないかもしれません）", 502)
    secretbox.set_secret(TOKEN_NAME, token)
    st = _save_state({"url": base, "name": label, "token_id": str(body.get("id", "")), "scopes": body.get("scopes") or [], "version": str(body.get("version", "")), "paired_at": _now(),
                      "enabled": True, "last_error": "", "cursor_load": 0, "history": []})
    _wake.set()
    return public_status(st)


def unpair() -> dict:
    """token を消す（QNAP 側の取り消しは QnapAssistant の画面の一覧で）。写した負荷の記録・データも消す。"""
    secretbox.delete_secret(TOKEN_NAME)
    (_dir() / "state.json").unlink(missing_ok=True)
    (_dir() / "load.sqlite3").unlink(missing_ok=True)
    (_dir() / "export.json").unlink(missing_ok=True)
    return public_status({})


def set_enabled(on: bool) -> dict:
    if not _state().get("url"):
        raise PeerError("まだ QNAP とつないでいません", 409)
    st = _save_state({"enabled": bool(on)})
    if on:
        _wake.set()
    return public_status(st)


# ---- 同期（読み取りだけ） ----

def _client() -> _Client:
    st, token = _state(), secretbox.get_secret(TOKEN_NAME)
    if not st.get("url") or not token:
        raise PeerError("まだ QNAP とつないでいません", 409)
    return _Client(st["url"], token)


def _sync_load(cl: _Client, deadline: float) -> dict:
    cfg = settings.load()["load"]
    store = load_store()
    since = int(_state().get("cursor_load", 0))
    total = 0
    while True:
        r = cl.get("/api/remote/load", since=since, limit=PAGE)
        rows = r.get("samples") or []
        if since and not rows and int(r.get("now", 0)) and since > int(r["now"]) + 3600:      # 相手の時計が大きく戻った: 取り直す
            since = 0
            continue
        if rows:
            store.add(rows, keep_days=int(cfg["keep_days"]), max_mb=int(cfg["max_mb"]))
            total += len(rows)
            since = int(r["latest"])
            _save_state({"cursor_load": since})
        _save_state({"recorder": r.get("recorder") or {}})
        if not r.get("has_more") or time.monotonic() > deadline:
            return {"applied": total, "cursor": since, "more": bool(r.get("has_more"))}


def _sync_export(cl: _Client) -> dict:
    """相手の設定・モデルの一覧・処理の履歴の写し。中身が変わったときだけ書く。"""
    from qnapnewshub import writer

    data = cl.get("/api/remote/export")
    data.pop("exported_at", None)
    data.pop("load_recorder", None)      # 記録の状態（点の数など）は毎回変わる。写しの比べには入れない
    body = json.dumps(data, ensure_ascii=False, sort_keys=True)
    digest = hashlib.sha256(body.encode()).hexdigest()
    if _state().get("export_digest") == digest:
        return {"changed": False}
    writer.write_file(_dir() / "export.json", json.dumps({"fetched_at": _now(), **data}, ensure_ascii=False), name="qnap.export")
    _save_state({"export_digest": digest, "qnap_version": str(data.get("version", ""))})
    return {"changed": True}


def sync_once() -> dict:
    """1 回の同期（段ごとに成否を返す。同時に 2 つは走らない）。"""
    if not _run_lock.acquire(blocking=False):
        return {"busy": True}
    t0 = time.monotonic()
    out: dict = {"steps": {}}
    try:
        cl = _client()
        try:
            for name, fn in (("load", lambda: _sync_load(cl, t0 + BUDGET_SECONDS)), ("export", lambda: _sync_export(cl))):
                try:
                    out["steps"][name] = {"ok": True, **fn()}
                    r = out["steps"][name]
                    if r.get("applied"):
                        _log(name, True, f"負荷の点 {r['applied']} 件を取り込み")
                except PeerError as exc:
                    exc = _explain(_state().get("url", ""), exc)
                    out["steps"][name] = {"ok": False, "error": exc.message}
                    _log(name, False, exc.message)
                except Exception as exc:  # noqa: BLE001 - 1 つの段の失敗で他の段を止めない
                    logger.exception("QNAP との同期の段が失敗しました: %s", name)
                    out["steps"][name] = {"ok": False, "error": f"内部の失敗（{type(exc).__name__}）。ログを見てください"}
                    _log(name, False, f"内部の失敗（{type(exc).__name__}）")
        finally:
            cl.close()
        failed = [k for k, v in out["steps"].items() if not v["ok"]]
        _save_state({"last_attempt": _now(), "last_ok": _now() if not failed else _state().get("last_ok", ""),
                     "last_error": "; ".join(f"{k}: {out['steps'][k]['error']}" for k in failed)[:300], "last_seconds": round(time.monotonic() - t0, 2)})
        out["ok"] = not failed
        return out
    except PeerError as exc:
        _save_state({"last_attempt": _now(), "last_error": exc.message})
        raise
    finally:
        _run_lock.release()


# ---- 更新（QNAP の QnapAssistant を GitHub の Release へ） ----

def check_update() -> dict:
    """QNAP の今の版・前の版・最新の版・進み具合（読み取り）。最新の版の確認は QNAP が GitHub へ聞く。"""
    cl = _client()
    try:
        return cl.get("/api/remote/update", check="1", refresh="1")
    except PeerError as exc:
        raise _explain(_state().get("url", ""), exc) from None
    finally:
        cl.close()


def update_progress() -> dict:
    cl = _client()
    try:
        return cl.get("/api/remote/update")
    except PeerError as exc:
        raise _explain(_state().get("url", ""), exc) from None
    finally:
        cl.close()


def apply_update(version: str = "") -> dict:
    """更新を始める（確認のあと。管理者の操作だけ）。取得先・検証は QNAP 側（固定のリポジトリの Release・SHA-256）。"""
    v = (version or "").strip()
    parts = v.lstrip("v").split(".")
    if v and not (len(parts) == 3 and all(p.isdigit() for p in parts)):
        raise PeerError("版は 1.2.3 の形で入れてください")
    st, token = _state(), secretbox.get_secret(TOKEN_NAME)
    if not st.get("url") or not token:
        raise PeerError("まだ QNAP とつないでいません", 409)
    try:
        with egress.lan_sync_client(base_url=st["url"], timeout=60, headers={"Authorization": f"Bearer {token}", "X-Qnap-Update-Confirm": "install", "User-Agent": "Noesis-qnap/1"}) as http:
            r = http.post("/api/remote/update", json={"version": v} if v else {})
    except (egress.EgressRejected, httpx.HTTPError) as exc:
        raise _fail(exc) from None
    if r.status_code == 403 and "disabled" in _detail(r):
        raise PeerError(DISABLED_MESSAGE, 403)
    if r.status_code != 200:
        raise PeerError(f"QNAP が更新を始められませんでした（{r.status_code}）: {_detail(r)}"[:240], r.status_code if r.status_code in (403, 409, 503) else 502)
    _log("update", True, f"更新を始めました（{r.json().get('target_version', '')}）")
    return r.json()


# ---- 状態 ----

def public_status(st: dict | None = None) -> dict:
    st = _state() if st is None else st
    ok = bool(st.get("url")) and secretbox.has_secret(TOKEN_NAME)
    store = load_store()
    return {"paired": ok, "enabled": ok and bool(st.get("enabled", True)), "url": st.get("url", "") if ok else "", "name": st.get("name", ""), "scopes": st.get("scopes") or [],
            "qnap_version": st.get("qnap_version") or st.get("version", ""), "paired_at": st.get("paired_at", ""), "last_ok": st.get("last_ok", ""), "last_attempt": st.get("last_attempt", ""),
            "last_error": st.get("last_error", ""), "last_seconds": st.get("last_seconds"), "running": _run_lock.locked(), "interval_minutes": INTERVAL_MINUTES,
            "load": {"samples": store.count(), "latest": store.latest()}, "recorder": st.get("recorder") or {}, "history": (st.get("history") or [])[:12],
            "has_export": (_dir() / "export.json").exists() if ok else False}


def export_snapshot() -> dict:
    try:
        return json.loads((_dir() / "export.json").read_text("utf-8"))
    except (OSError, ValueError):
        return {}


async def loop() -> None:
    """15 分ごとに同期する。失敗したら倍々に待つ（最大 1 時間）。つないでいなければ何もしない。"""
    fails = 0
    while True:
        try:
            from qnapnewshub import rest

            if enabled() and not rest.active():
                last = _state().get("last_attempt", "")
                due = True
                if last:
                    age = (datetime.now(timezone.utc) - datetime.strptime(last, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)).total_seconds()
                    due = age >= min(3600, INTERVAL_MINUTES * 60 * (2 ** min(fails, 2) if fails else 1))
                if due or _wake.is_set():
                    _wake.clear()
                    try:
                        res = await asyncio.to_thread(sync_once)
                        fails = 0 if res.get("ok", True) else fails + 1
                    except PeerError:
                        fails += 1
        except Exception:  # noqa: BLE001
            logger.exception("QNAP との同期の見張りが失敗しました")
        await asyncio.sleep(30.0)
