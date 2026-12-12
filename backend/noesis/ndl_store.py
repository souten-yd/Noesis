"""国立国会図書館の原本の置き場（data_dir/artifacts/ndl/<PID>/）。layout.zip・fulltext.zip・ページの画像（page_<コマ 6 桁>.jpg）を、生のまま持つ。

- **取り直せるキャッシュ**: 原本はいつでも NDL から取り直せる。だから大きさに上限（既定は分野 books の artifacts_mb）を持ち、超えたら**最後に使われた順（LRU）**で消す。
  消す順は「ページの画像が先・ZIP は後」（ZIP は本文の取り直しに NDL へ通信が要る。画像は 1 枚だけ取り直せる）。使った印は更新時刻（読んだら touch）。
- **パスは必ず検査**: PID は数字だけ・名前は決まった形だけ。結んだパスを resolve() して、置き場の中かを確かめてから使う（`..`・シンボリックリンクの外は断る）。
- **書き込み**は Write Coordinator（writer.write_file。tmp → 置き換え・同じ中身なら書かない）。ZIP の展開は**メモリの上（BytesIO）**で行い、一時ファイルを作らない（QNAP の読み書き最小）。
- 同期の関数（asyncio.to_thread から呼ぶ）。
"""
from __future__ import annotations

import os
import re
import time
from pathlib import Path

from noesis import writer
from noesis.config import data_dir
from noesis.knowledge import registry

PID = re.compile(r"^\d{1,12}$")
NAME = re.compile(r"^(layout\.zip|fulltext\.zip|page_\d{6}(_w\d{2,4})?\.jpg)$")
KOMA_MAX = 999_999
MB = 1024 * 1024


class StoreError(ValueError):
    pass


def root() -> Path:
    return (data_dir() / "artifacts" / "ndl").resolve()


def pid_dir(pid: str, *, create: bool = False) -> Path:
    """<置き場>/<PID>/。PID の形を確かめ、resolve して置き場の中かを確かめる。"""
    if not PID.match(str(pid)):
        raise StoreError("PID は数字だけです")
    base = root()
    path = (base / str(pid)).resolve()
    if path.parent != base:
        raise StoreError("置き場の外は使えません")
    if create:
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
    return path


def file_path(pid: str, name: str) -> Path:
    if not NAME.match(name):
        raise StoreError("ファイル名が正しくありません")
    d = pid_dir(pid)
    path = (d / name).resolve()
    if path.parent != d:
        raise StoreError("置き場の外は使えません")
    return path


WIDTH_MIN, WIDTH_MAX, WIDTH_DEFAULT = 64, 2400, 1200


def page_name(koma: int, width: int | None = None) -> str:
    """ページの画像の名前。幅（?w=）が既定（1200）でなければ幅つきの別の名前（サムネイルなど。別の大きさは別の物として溜める）。"""
    if not 1 <= int(koma) <= KOMA_MAX:
        raise StoreError("コマの番号が正しくありません")
    if width is not None and int(width) != WIDTH_DEFAULT:
        if not WIDTH_MIN <= int(width) <= WIDTH_MAX:
            raise StoreError(f"幅は {WIDTH_MIN}〜{WIDTH_MAX} です")
        return f"page_{int(koma):06d}_w{int(width)}.jpg"
    return f"page_{int(koma):06d}.jpg"


def max_bytes() -> int:
    """置き場の上限（バイト）。connector ndl_text の設定 image_cache_gb が正（無ければ分野 books の limits）。"""
    try:
        from noesis import connectors

        gb = connectors.conf("ndl_text")["settings"].get("image_cache_gb")
    except Exception:  # noqa: BLE001 - 設定が読めなくても置き場は上限を持つ
        gb = None
    return int(gb) * 1024 * MB if gb else registry.limits("books").get("artifacts_mb", 30720) * MB


def save(pid: str, name: str, data: bytes, *, enforce: bool = True) -> Path:
    """原本を置く。書いたあとで上限を超えていれば、LRU で消す（いま書いたものは消さない）。"""
    path = file_path(pid, name)
    pid_dir(pid, create=True)
    writer.write_file(path, data, name="ndl.artifact", mode=0o600, user=False)
    if enforce:
        evict(max_bytes(), keep=path)
    return path


def read(pid: str, name: str) -> bytes | None:
    """原本を読む（無ければ None）。読んだら使った印（更新時刻）を付ける。"""
    path = file_path(pid, name)
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return None
    try:
        os.utime(path, None)
    except OSError:
        pass
    return data


def entries() -> list[tuple[Path, int, float]]:
    out = []
    base = root()
    if not base.exists():
        return out
    for d in base.iterdir():
        if not (d.is_dir() and not d.is_symlink() and PID.match(d.name)):
            continue
        for f in d.iterdir():
            if f.is_file() and not f.is_symlink() and NAME.match(f.name):
                st = f.stat()
                out.append((f, st.st_size, st.st_mtime))
    return out


def total_bytes() -> int:
    return sum(size for _p, size, _m in entries())


def evict(limit: int, *, keep: Path | None = None) -> dict:
    """上限（バイト）を超えていれば、使われていない順に消す。画像 → ZIP の順。消した数と大きさを返す。"""
    rows = entries()
    total = sum(size for _p, size, _m in rows)
    removed = freed = 0
    if total > limit:
        rows.sort(key=lambda r: (r[0].name.endswith(".zip"), r[2]))      # 画像（False）が先・古い順
        for p, size, _m in rows:
            if total <= limit:
                break
            if keep is not None and p == keep:
                continue
            try:
                p.unlink()
            except OSError:
                continue
            total -= size
            removed += 1
            freed += size
            try:
                p.parent.rmdir()      # 空になった PID のフォルダは消す（空でなければ失敗して残る）
            except OSError:
                pass
    return {"removed": removed, "freed": freed, "total": total, "limit": limit, "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}


def usage() -> dict:
    rows = entries()
    return {"files": len(rows), "bytes": sum(s for _p, s, _m in rows), "limit_bytes": max_bytes()}


def remove_batch(limit: int) -> dict:
    """置き場の PID フォルダを limit 個まで丸ごと消す（国会図書館のデータの取り除き source_purge の 1 回分。書き手のスレッドから）。
    通常のファイルだけを消す（シンボリックリンクは辿らず、置き場の外へは出ない）。消した後にもう一度呼ぶと続きから＝冪等。数は消した PID・ファイル・バイト。"""
    base = root()
    out = {"pids": 0, "files": 0, "bytes": 0}
    if not base.exists():
        return out
    for d in sorted(base.iterdir()):
        if out["pids"] >= limit:
            break
        if d.is_symlink() or not d.is_dir() or not PID.match(d.name) or d.resolve().parent != base:
            continue
        for f in list(d.iterdir()):
            if f.is_symlink() or not f.is_file() or not NAME.match(f.name):
                continue      # 想定外の物は消さない（そのフォルダは残る）
            try:
                size = f.stat().st_size
                f.unlink()
            except OSError:
                continue
            out["files"] += 1
            out["bytes"] += size
        try:
            d.rmdir()
        except OSError:
            out["left"] = out.get("left", 0) + 1      # 想定外の物が残るフォルダ。数えない（呼び続けても止まる）
            continue
        out["pids"] += 1
    return out


def count_all() -> dict:
    """置き場の PID フォルダの数・ファイルの数・バイト（消す前の見積り。読むだけ）。"""
    rows = entries()
    return {"pids": len({p.parent.name for p, _s, _m in rows}), "files": len(rows), "bytes": sum(s for _p, s, _m in rows)}
