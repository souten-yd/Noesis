"""分野の容量の上限と、大きさの記録（books など上限を持つ分野だけ。上限は registry.LIMIT_DEFAULTS・設定で変える）。

- 測るもの: 分野の DB（索引＋本体のファイル）と、原本の置き場（data_dir/artifacts/<分野ごとの名前>）。ファイルの大きさを足すだけで、DB は開かない（stat のみ）。
- connector は書く前に `has_room` を見る。上限に達したら取らずに止まり、理由を診断に出す。記録（`measure`）は connector の 1 回の終わりに 1 回だけ書く（QNAP の書き込みを増やさない）。
- 同期の関数（asyncio.to_thread から呼ぶ）。
"""
from __future__ import annotations

import time
from pathlib import Path

from noesis.config import data_dir
from noesis.knowledge import registry, shardstore

MB = 1024 * 1024
ARTIFACT_DIRS = {"books": "ndl"}      # 分野 → data_dir/artifacts/<名前>


def artifacts_dir(shard_id: str) -> Path | None:
    name = ARTIFACT_DIRS.get(shard_id)
    return data_dir() / "artifacts" / name if name else None


def _tree_bytes(root: Path) -> int:
    total = 0
    try:
        for p in root.rglob("*"):
            try:
                if p.is_file() and not p.is_symlink():
                    total += p.stat().st_size
            except OSError:
                continue
    except OSError:
        return 0
    return total


def sizes(shard_id: str) -> dict:
    d = registry.root() / shard_id
    db = sum((d / n).stat().st_size for n in (shardstore.INDEX_FILE, shardstore.BODY_FILE) if (d / n).exists())
    art = artifacts_dir(shard_id)
    return {"db_bytes": db, "artifacts_bytes": _tree_bytes(art) if art and art.exists() else 0}


def status(shard_id: str) -> dict:
    """上限・いまの大きさ・余裕。上限の無い分野は空。"""
    lim = registry.limits(shard_id)
    if not lim:
        return {}
    if shard_id == "books":      # 原本の置き場の上限は connector ndl_text の設定 image_cache_gb が正
        from noesis import ndl_store

        lim = {**lim, "artifacts_mb": ndl_store.max_bytes() // MB}
    s = sizes(shard_id)
    return {"limits_mb": lim, **s, "db_full": s["db_bytes"] >= lim["db_mb"] * MB, "artifacts_full": s["artifacts_bytes"] >= lim["artifacts_mb"] * MB}


def has_room(shard_id: str) -> tuple[bool, str]:
    """DB に書き足してよいか。上限を持たない分野は常に True。"""
    st = status(shard_id)
    if st and st["db_full"]:
        return False, f"分野 {shard_id} の DB が容量の上限（{st['limits_mb']['db_mb']} MB）に達したため止めています"
    return True, ""


def measure(shard_id: str) -> dict:
    """いまの大きさを測って、分野の設定へ記録する（最後に測った時刻つき）。"""
    st = status(shard_id)
    if not st:
        return {}
    rec = {"db_bytes": st["db_bytes"], "artifacts_bytes": st["artifacts_bytes"], "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    old = registry.usage(shard_id)
    if old.get("at") and old.get("db_bytes") == rec["db_bytes"] and old.get("artifacts_bytes") == rec["artifacts_bytes"]:
        return st      # 変わっていなければ書かない
    registry.record_usage(shard_id, rec)
    return st
