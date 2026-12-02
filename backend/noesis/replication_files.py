"""データベースの外にあって、正本が作る物（画像・取得の状態・上限の集計）を写しへ配る。設計は docs/REPLICATION.md 4.7。

2026-12-02 利用者「同期は、データベースへ投入する全てのデータを想定しているが合っているか？」への答え。DB の表と設定の文書（4.4）だけでは、次の物が写しに無かった。
- 画像 `artifacts/images/<sha256>.<ext>`（ControlDeck が送った記事の画像。DB には URL と表 artifacts の行だけ）→ 中身の sha256 が名前なので、**名前の一覧で差分**（既にあるものは送らない）。
  正本の一覧に無い物は写しでも消す（消すときも伝える）。一覧が空のときは消さない（正本の置き場が空になった事故で写しを空にしない）。
- 取得の状態 `news/fetch-state.json`・`news/connector-state.json`（ETag・間隔・失敗の連続・その日の使用）→ 取得先ごとの短い hash を写しが送り、**変わった取得先だけ**を返す。
- 上限の集計 `news/llm-calls.json`（今日の LLM の回数・割り当ての消費）→ 写しは正本の値と**大きい方**を取る（切り替えた日に 1 日の上限を超えない。減らない）。
- 機械ごとに持つ物（funnel・diag-daily・llm-models-daily・負荷の記録）は配らない（理由は docs/REPLICATION.md の表）。

正本が配り（`POST /replication/files/images`・`/state`）、写しが取る。写しの `replica.sync` が、追いついたあとに間隔（既定 60 秒・全部の取り直しの直後は必ず）で呼ぶ。
失敗しても DB の同期は止めない（次の回に自動で再試行）。QNAP の読み書きは最小: 一覧の差分が無ければ何も書かず、画像はまとめて受け取って 1 枚ずつ原子的に置く・状態はまとめ書きの 1 回。
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import time

from noesis import artifacts, connectors, llm, polling, writer

logger = logging.getLogger("noesis.replication.files")

BATCH_NAMES = 64                      # 1 回に頼む画像の数の上限
BATCH_BYTES = 4 * 1024 * 1024         # 1 回の応答の画像の合計の目安
EVERY_SECONDS = float(os.environ.get("NOESIS_REPL_FILES_EVERY", "60"))      # 写しが確かめる間隔（試験が 0 にする）
_last = [0.0]
_rt: dict = {"images": 0, "deleted": 0, "state_keys": 0, "usage": 0, "error": "", "at": ""}


def runtime() -> dict:
    return dict(_rt)


# ---- 正本（配る側） ----

def image_listing() -> dict[str, int]:
    """正本の画像 {名前: 大きさ}。名前が決まりに合うものだけ（置き場の外・一時ファイルは出さない）。"""
    root = artifacts.images_dir()
    out: dict[str, int] = {}
    if not root.is_dir():
        return out
    with os.scandir(root) as it:
        for e in it:
            if artifacts.NAME.match(e.name) and e.is_file(follow_symlinks=False):
                out[e.name] = e.stat().st_size
    return out


def image_batch(names: list[str]) -> list[dict]:
    """頼まれた画像（名前が決まりに合い、置き場の中にある物だけ）。合計が BATCH_BYTES を超えたら、そこで切る（続きは次の回）。"""
    out, total = [], 0
    for name in names[:BATCH_NAMES]:
        found = artifacts.image_path(str(name))
        if found is None:
            continue
        data = found[0].read_bytes()
        if out and total + len(data) > BATCH_BYTES:
            break
        total += len(data)
        out.append({"name": str(name), "data": base64.b64encode(data).decode("ascii")})
    return out


def _sha(value: object) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:12]


def state_sources() -> dict[str, dict[str, dict]]:
    """取得先ごとの状態をもつファイル（キー → 状態の dict）。"""
    return {"fetch_state": polling.all_states(), "connector_state": {k: dict(v) for k, v in connectors._states().items()}}  # noqa: SLF001


def state_diff(have: dict, usage_sha: str = "") -> dict:
    """写しが持つ {ファイル: {キー: hash}} と比べて、変わった・新しいキーの中身と、もう無いキーを返す。上限の集計は hash が違うときだけ付ける。"""
    out: dict = {}
    for name, states in state_sources().items():
        mine = {k: _sha(v) for k, v in states.items()}
        theirs = have.get(name) if isinstance(have.get(name), dict) else {}
        out[name] = {"changed": {k: states[k] for k, h in mine.items() if theirs.get(k) != h}, "removed": [k for k in theirs if k not in mine]}
    raw = dict(llm._read())  # noqa: SLF001
    sha = _sha(raw)
    out["usage"] = raw if sha != usage_sha else None
    out["usage_sha"] = sha
    return out


# ---- 写し（取る側） ----

def _local_state_hashes() -> dict[str, dict[str, str]]:
    return {name: {k: _sha(v) for k, v in states.items()} for name, states in state_sources().items()}


def sync_images(cl) -> dict:
    listing = cl.get("/api/v1/replication/files/images")["images"]
    root = artifacts.images_dir()
    have = {}
    if root.is_dir():
        with os.scandir(root) as it:
            have = {e.name: e.stat().st_size for e in it if artifacts.NAME.match(e.name) and e.is_file(follow_symlinks=False)}
    want = [n for n, size in listing.items() if have.get(n) != size]
    got = 0
    while want:
        res = cl.post("/api/v1/replication/files/images", {"names": want[:BATCH_NAMES]})
        placed: set[str] = set()
        for f in res.get("files") or []:
            name = f.get("name", "")
            data = base64.b64decode(f.get("data", ""))
            if name not in want or hashlib.sha256(data).hexdigest() != name.split(".")[0]:
                logger.warning("画像の中身が名前の hash と合いません（%s）。取り込みません", name)
                continue
            writer.write_file(root / name, data, name="artifact.image", mode=0o644)
            placed.add(name)
        if not placed:      # 1 枚も置けなかった（正本が返さない・壊れている）: ここで止めて、次の回に再試行する（同じ頼みを繰り返さない）
            break
        got += len(placed)
        want = [n for n in want if n not in placed]
    deleted = 0
    if listing:      # 正本が空の一覧を返したときは消さない（置き場の事故で写しを空にしない）
        for name in set(have) - set(listing):
            try:
                (root / name).unlink()
                deleted += 1
            except OSError:
                pass
    return {"fetched": got, "deleted": deleted, "total": len(listing)}


def apply_states(name: str, changed: dict, removed: list) -> int:
    """正本の取得先の状態を手元へ（変わった取得先だけ。1 回のまとめ書き）。"""
    if name == "fetch_state":
        return polling.apply_remote(changed, removed)
    return connectors.apply_remote(changed, removed)


def sync_state(cl) -> dict:
    res = cl.post("/api/v1/replication/files/state", {"have": _local_state_hashes(), "usage_sha": _sha(dict(llm._read()))})  # noqa: SLF001
    keys = 0
    for name in ("fetch_state", "connector_state"):
        part = res.get(name) or {}
        keys += apply_states(name, {k: v for k, v in (part.get("changed") or {}).items() if isinstance(v, dict) and len(k) <= 600}, [k for k in part.get("removed") or [] if isinstance(k, str)])
    usage = 0
    if isinstance(res.get("usage"), dict):
        usage = int(llm.adopt_usage(res["usage"]))
    return {"keys": keys, "usage": usage}


def run(cl, *, force: bool = False) -> dict:
    """写しが 1 回（間隔が来ていなければ何もしない）。失敗は状態に残して投げない。"""
    now = time.monotonic()
    if not force and now - _last[0] < EVERY_SECONDS:
        return {"skipped": True}
    _last[0] = now
    from noesis import timeutil

    out: dict = {}
    try:
        out["images"] = sync_images(cl)
        out["state"] = sync_state(cl)
        _rt.update(images=_rt["images"] + out["images"]["fetched"], deleted=_rt["deleted"] + out["images"]["deleted"], state_keys=_rt["state_keys"] + out["state"]["keys"],
                   usage=_rt["usage"] + out["state"]["usage"], error="", at=timeutil.now_iso())
    except Exception as exc:  # noqa: BLE001 - DB の同期を止めない。次の回に自動で再試行する
        _last[0] = 0.0
        _rt["error"] = getattr(exc, "message", None) or type(exc).__name__
        logger.warning("画像・状態の同期に失敗しました（次の回に再試行します）: %s", _rt["error"])
        out["error"] = _rt["error"]
    return out
