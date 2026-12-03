"""データの移行（デスクトップ → QNAP など、全データごと別の機械へ移す）。ARCHITECTURE 14.5。

- **書き出し**（export_archive）: data_dir の「移すもの」を 1 つの tar.gz にする。形は `manifest.json`（先頭）＋ `data/<相対パス>`。
  SQLite は **sqlite3 の backup API** で写す（WAL でも一貫した写し。表を選ばず、ファイル丸ごと）。写す前に Write Coordinator のバッファを保存する。
  auth の sessions は写しから消す（ログインの状態は持ち越さない）。`include_secrets=False` なら secret.key・secrets.json と、api_tokens・link_peers・link_secrets を外す。
- **検査**（inspect）: 何も data_dir へ書かない（作業は restore-work/ の一時の置き場で、終われば消す）。tar の各要素が通常のファイルで、絶対パス・`..`・リンク・デバイスが無いこと、
  manifest との一致（sha256・大きさ）、大きさ・件数・展開後の合計の上限（tar 爆弾）、形式の版、新しすぎるアプリの版、SQLite の integrity_check。
- **予約**（stage）: 検査に通ったものを data_dir/restore-pending/ に置く。**適用**（apply_pending）は起動の最初（DB を開く前）に 1 回だけ:
  今のデータを data_dir/restore-backup-<時刻>/ へ移し、写しを置く。hub.json（待ち受け・機械ごと）は残す。失敗したら元へ戻す。
  取り込んだ DB が古い版でも、通常の起動の移行（db._open の列の追加など）がそのまま効く。
- **照合**（verify）: 書き出したファイルと、取り込んだ先の data_dir を、全表の行数と中身のハッシュ（順序によらない）・JSON と画像のファイルの sha256 で比べる。
- 漏れの防ぎ方: DB はファイル丸ごと（news/・auth の *.sqlite3 を列挙して backup API）。news/・artifacts/・knowledge/ はディレクトリごと列挙する。data_dir 直下の名前は
  TOP の表で「移す／移さない（理由）」を決め、コードが data_dir() / "名前" を新しく使ったら試験（test_migration の表の網羅）が落ちる。
"""
from __future__ import annotations

import fcntl
import hashlib
import io
import json
import logging
import os
import re
import shutil
import sqlite3
import tarfile
import tempfile
import time
import zlib
from pathlib import Path
from typing import Callable

from noesis import timeutil
from noesis import __version__
from noesis.config import data_dir

logger = logging.getLogger("noesis.migration")

FORMAT = 1
KIND = "qnapnewshub-backup"      # 書き出しファイルの種類の印。旧い版の書き出しを取り込めるよう改名しない（2026-12-01）
MANIFEST = "manifest.json"
PENDING = "restore-pending"
WORK = "restore-work"
LAST = "restore-last.json"
LOCK = "restore.lock"
MAX_MANIFEST_BYTES = 64 * 1024 * 1024
MAX_MEMBERS = 1_000_000
MAX_MEMBER_BYTES = 64 * 1024 ** 3
MAX_TOTAL_BYTES = 256 * 1024 ** 3
DEFAULT_UPLOAD_MB = 2048
DB_SUFFIXES = (".sqlite3", ".sqlite", ".db")
DB_SIDE = ("-wal", "-shm", "-journal")
SQLITE_MAGIC = b"SQLite format 3\x00"
AUTH_DB = "auth.sqlite3"
# 秘密を含む表（auth.sqlite3）。--no-secrets では中身を消す（link_peers・link_secrets は api_tokens に従属）
SECRET_TABLES = ("api_tokens", "link_peers", "link_secrets")
SECRET_FILES = ("secret.key", "secrets.json")

# data_dir 直下の名前の表: 名前 → (移すか, 理由)。docs/ARCHITECTURE.md 14.5 の表と同じ（試験が突き合わせる）。
TOP: dict[str, tuple[bool, str]] = {
    "auth.sqlite3": (True, "利用者・API トークン・つないだ ControlDeck の記録（sessions は写しから消す）"),
    "secret.key": (True, "暗号化の鍵（秘密。「鍵を含めない」では外す）"),
    "secrets.json": (True, "暗号化した秘密（OpenRouter の鍵など。鍵が無いと読めない。「鍵を含めない」では外す）"),
    "update-settings.json": (True, "更新の確認の設定（利用者の設定）"),
    "news": (True, "記事 DB（news.sqlite3）と設定・取得先・取得の状態などの JSON"),
    "artifacts": (True, "ControlDeck から受け取った画像"),
    "knowledge": (True, "知識の分野の DB（分野ごとの index.sqlite3・body.sqlite3。金庫の分野を含む）と分野の設定（shards.json）。世代のバックアップの対象（2026-12-04 から。それまで移行・書き出しから漏れていた）"),
    "hub.json": (False, "待ち受けの host・port（機械ごとに違う）"),
    "setup-token.txt": (False, "最初の管理者を作る一回限りの番号（その機械だけのもの）"),
    "updates": (False, "更新の作業の置き場（この機械に入れた版のもの）"),
    "logs": (False, "この機械のログ"),
    "peer": (False, "追う側（follower）の写し（相手から取り直せる。相手とのつなぎの状態もここなので、移した先では、つなぎ直す）"),
    "backup.json": (False, "世代のバックアップの設定（置き場・時刻・世代数。機械ごと。移した先で決め直す）"),
    "backup-state.json": (False, "世代のバックアップの状態（最後の時刻・成否・戻す試験。機械ごと）"),
    "replication.json": (False, "正本・写しの役割・世代・相手の URL（機械ごと。移した先では役割 none から始める）"),
    "replication_outbox.sqlite3": (False, "写しの送り箱（正本へ送る待ちの操作・送れなかった操作。機械ごと。移さない）"),
    "replication": (False, "写しの取り直しの作業の置き場（受け取りの途中・差し替え前の DB 1 世代・配る写真。機械ごと）"),
    "qnap": (False, "QNAP の機械（QnapAssistant）の写し（負荷の記録・設定の写し。QNAP から取り直せる。token は secrets にあるが、移した先ではつなぎ直す）"),
    "models": (False, "翻訳モデル（大きい・取得し直せる。移したあと設定の「翻訳」で取得する）"),
    PENDING: (False, "取り込みの予約（移行の作業用）"),
    WORK: (False, "移行の一時の置き場"),
    LAST: (False, "最後の取り込みの結果（移行の記録）"),
    LOCK: (False, "取り込みの排他（移行の作業用）"),
}
TOP_PREFIX_SKIP: tuple[tuple[str, str], ...] = (
    ("restore-backup-", "取り込みで退避した前のデータ"),
    ("restore-failed-", "適用に失敗した予約"),
    ("hub.json.", "待ち受けの設定の控え（機械ごと）"),
)


class MigrationError(ValueError):
    """断る理由（利用者に見せてよい文）。"""


_now = timeutil.utcnow


def classify_top(name: str) -> tuple[bool, str]:
    """data_dir 直下の名前（ファイル・フォルダ）を移すか。DB の -wal・-shm・-journal は本体に従う。"""
    base = name
    for side in DB_SIDE:
        if name.endswith(side) and name[:-len(side)] in TOP:
            base = name[:-len(side)]
    if base in TOP:
        return (False, "DB の付随ファイル（backup API が一貫して写す）") if base != name else TOP[base]
    for prefix, why in TOP_PREFIX_SKIP:
        if name.startswith(prefix):
            return False, why
    return False, "分類されていない名前（移さない。TOP の表に足す）"


def _skip_inside(name: str) -> str:
    """news/・artifacts/・knowledge/ の中で移さないもの（理由）。空なら移す。"""
    if name.endswith(".tmp"):
        return "書きかけの一時ファイル"
    if any(name.endswith(side) for side in DB_SIDE):
        return "DB の付随ファイル（backup API が一貫して写す）"
    return ""


def _is_db(path: Path) -> bool:
    if path.suffix not in DB_SUFFIXES:
        return False
    try:
        with path.open("rb") as handle:
            return handle.read(16) == SQLITE_MAGIC
    except OSError:
        return False


def enumerate_files(root: Path | None = None) -> tuple[list[tuple[str, Path]], list[dict]]:
    """data_dir の下を実際に列挙して、(移す [(相対パス, 実体)], 移さない [{path, reason}]) を返す。リンクは辿らない（移さない）。"""
    root = root or data_dir()
    take: list[tuple[str, Path]] = []
    skip: list[dict] = []
    for top in sorted(root.iterdir(), key=lambda p: p.name):
        include, why = classify_top(top.name)
        if top.is_symlink():
            skip.append({"path": top.name, "reason": "リンク"})
        elif not include:
            skip.append({"path": top.name + ("/" if top.is_dir() else ""), "reason": why})
        elif top.is_dir():
            for base, dirs, files in os.walk(top, followlinks=False):
                dirs.sort()
                for name in sorted(files):
                    full = Path(base) / name
                    rel = full.relative_to(root).as_posix()
                    if full.is_symlink() or not full.is_file():
                        skip.append({"path": rel, "reason": "通常のファイルではない"})
                    elif (reason := _skip_inside(name)):
                        skip.append({"path": rel, "reason": reason})
                    else:
                        take.append((rel, full))
        elif top.is_file():
            take.append((top.name, top))
    return take, skip


# ---- 表のハッシュ ----

def _q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def table_digests(conn: sqlite3.Connection, columns: dict[str, list[str]] | None = None) -> dict[str, dict]:
    """表ごとの {rows, cols, hash}。hash は各行の sha256 を足した順序によらない値（行の順・rowid の振り直しに依らない中身の指紋）。
    columns を渡すと、その表のその列だけで数える（取り込んだ先で列が増えていても比べられる）。"""
    out: dict[str, dict] = {}
    names = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    for name in names:
        try:
            have = [r[1] for r in conn.execute(f"PRAGMA table_info({_q(name)})")]
            cols = [c for c in (columns or {}).get(name, have) if c in have] if columns else have
            total = 0
            count = 0
            for row in conn.execute(f"SELECT {', '.join(_q(c) for c in cols) or '1'} FROM {_q(name)}"):
                total = (total + int.from_bytes(hashlib.sha256(repr(row).encode("utf-8", "surrogatepass")).digest(), "big")) % (1 << 256)
                count += 1
            out[name] = {"rows": count, "cols": cols, "hash": format(total, "064x")}
        except sqlite3.Error as exc:      # 仮想表（全文検索の索引）で読めないものがあっても、他の表を止めない
            out[name] = {"rows": -1, "cols": [], "hash": "", "error": type(exc).__name__}
    return out


def _schema_hash(conn: sqlite3.Connection) -> str:
    rows = conn.execute("SELECT type, name, tbl_name, COALESCE(sql, '') FROM sqlite_master ORDER BY type, name").fetchall()
    return hashlib.sha256(json.dumps(rows, ensure_ascii=False).encode("utf-8")).hexdigest()


def _open_ro(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=30)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _copy_db(src: Path, dst: Path, *, drop: dict[str, str] | None = None, empty: tuple[str, ...] = (), check: bool = False) -> None:
    """sqlite3 の backup API で一貫した写しを作る。drop: {表: 理由}（行を全部消す）。写しの journal は DELETE にして単独のファイルにする。"""
    dst.parent.mkdir(parents=True, exist_ok=True)
    source = _open_ro(src)
    try:
        target = sqlite3.connect(dst, timeout=30)
        try:
            source.backup(target)
            target.execute("PRAGMA journal_mode=DELETE")
            existing = {r[0] for r in target.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            for table in list((drop or {})) + list(empty):
                if table in existing:
                    target.execute(f"DELETE FROM {_q(table)}")
            target.commit()
            if check:      # 写し側で整合を確かめる（世代のバックアップ。壊れた写しを世代として残さない）
                verdict = [r[0] for r in target.execute("PRAGMA quick_check")]
                if verdict != ["ok"]:
                    raise MigrationError(f"写しの整合の検査に通りません（{src.name}）: {str(verdict[0])[:120]}")
        finally:
            target.close()
    finally:
        source.close()
    os.chmod(dst, 0o600)


# ---- 書き出し ----

def _noise(info: tarfile.TarInfo) -> tarfile.TarInfo:
    info.uid = info.gid = 0
    info.uname = info.gname = ""
    info.mode = 0o600
    return info


def export_archive(out: Path | str, include_secrets: bool = True, *, flush: bool = True, progress: Callable[[str], None] | None = None, workdir: Path | str | None = None,
                   check: bool = False, compresslevel: int = 9) -> dict:
    """data_dir の移すものを tar.gz へ。check=True は各 DB の写しに quick_check をかける（世代のバックアップ）。compresslevel は gzip の段（バックアップは軽くする）。戻り値は manifest（秘密の中身は入らない）。flush=False は、動いているハブが無い CLI 用（そのプロセスにはバッファが無く、DB を開かせない）。"""
    out = Path(out)
    if out.exists():
        raise MigrationError("書き出し先のファイルがすでにあります")
    root = data_dir()
    if flush:
        from noesis import writer

        info = writer.flush("manual")      # 利用者の操作（お休みモード中でも書く）。メモリにだけある記事を落とさない
        if not info.get("ok", True):
            raise MigrationError("未保存の分を保存できなかったので書き出しを止めました（診断の画面で原因を確かめてください）")
    work = Path(workdir) if workdir else root / WORK      # workdir: data_dir に何も作りたくないとき（本物のデータを読むだけにする）
    work.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = Path(tempfile.mkdtemp(prefix="export-", dir=work))
    try:
        take, skipped = enumerate_files(root)
        files: list[dict] = []
        tables: dict[str, dict] = {}
        schema: dict[str, dict] = {}
        for rel, src in take:
            if not include_secrets and rel in SECRET_FILES:
                skipped.append({"path": rel, "reason": "「鍵を含めない」を選んだ"})
                continue
            dst = tmp / "data" / rel
            kind = "file"
            if _is_db(src):
                kind = "sqlite"
                if rel == AUTH_DB:
                    drop = {"sessions": "ログインの状態は持ち越さない"}
                    _copy_db(src, dst, drop=drop, empty=() if include_secrets else SECRET_TABLES, check=check)
                else:
                    _copy_db(src, dst, check=check)
                conn = _open_ro(dst)
                try:
                    tables[rel] = table_digests(conn)
                    schema[rel] = {"hash": _schema_hash(conn), "user_version": conn.execute("PRAGMA user_version").fetchone()[0]}
                finally:
                    conn.close()
            else:
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, dst)
                os.chmod(dst, 0o600)
            files.append({"path": rel, "size": dst.stat().st_size, "sha256": _sha256_file(dst), "kind": kind})
            if progress:
                progress(rel)
        manifest = {
            "kind": KIND, "format": FORMAT, "app_version": __version__, "created_at": _now().strftime("%Y-%m-%dT%H:%M:%SZ"),
            "includes_secrets": bool(include_secrets), "files": files, "tables": tables, "schema": schema, "skipped": skipped,
            "excluded": ["sessions（ログインの状態）"] + ([] if include_secrets else ["secret.key・secrets.json・api_tokens・link_peers・link_secrets（鍵を含めない）"]),
        }
        raw = json.dumps(manifest, ensure_ascii=False, indent=1).encode("utf-8")
        partial = out.with_name(out.name + ".partial")
        fd = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "wb") as handle, tarfile.open(fileobj=handle, mode="w:gz", format=tarfile.PAX_FORMAT, compresslevel=compresslevel) as tar:
                head = tarfile.TarInfo(MANIFEST)
                head.size = len(raw)
                head.mtime = int(time.time())
                tar.addfile(_noise(head), io.BytesIO(raw))
                for entry in files:
                    tar.add(tmp / "data" / entry["path"], arcname=f"data/{entry['path']}", recursive=False, filter=_noise)
            os.replace(partial, out)
        except BaseException:
            partial.unlink(missing_ok=True)
            raise
        return manifest
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        if not workdir:
            try:
                work.rmdir()
            except OSError:
                pass


# ---- 検査・展開 ----

_PART = re.compile(r"^[^\x00/\\]+$")


def _valid_path(path: str) -> str:
    """manifest・tar の相対パスの検査。`data/` の下の、正規化済みで `..`・絶対・バックスラッシュの無い名前だけ。移す名前（TOP）の下に限る。"""
    if not isinstance(path, str) or not path or path.startswith("/") or "\\" in path or "\x00" in path:
        raise MigrationError(f"安全でない名前が含まれています: {path!r}")
    parts = path.split("/")
    if any(p in ("", ".", "..") or not _PART.match(p) for p in parts):
        raise MigrationError(f"安全でない名前が含まれています: {path!r}")
    include, _ = classify_top(parts[0])
    if not include or (len(parts) == 1 and parts[0] in ("news", "artifacts", "knowledge")):
        raise MigrationError(f"取り込めない名前です（移す対象ではありません）: {path!r}")
    if len(parts) > 1 and parts[0] not in ("news", "artifacts", "knowledge"):
        raise MigrationError(f"取り込めない名前です: {path!r}")
    return path


def _ver(text: str) -> tuple[int, ...]:
    try:
        return tuple(int(x) for x in re.findall(r"\d+", str(text))[:4])
    except ValueError:
        return (0,)


def _check_manifest(raw: bytes) -> dict:
    try:
        manifest = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise MigrationError("manifest.json を読めません（壊れたファイルです）") from None
    if not isinstance(manifest, dict) or manifest.get("kind") != KIND:
        raise MigrationError("Noesisの書き出しファイルではありません")
    fmt = manifest.get("format")
    if not isinstance(fmt, int) or fmt < 1:
        raise MigrationError("形式の版が読めません")
    if fmt > FORMAT:
        raise MigrationError(f"このアプリより新しい形式（{fmt}）のファイルです。アプリを更新してから取り込んでください")
    if _ver(manifest.get("app_version", "")) > _ver(__version__):
        raise MigrationError(f"書き出したアプリの版（{manifest.get('app_version')}）がこのアプリ（{__version__}）より新しいので取り込めません。先にアプリを更新してください")
    files = manifest.get("files")
    if not isinstance(files, list):
        raise MigrationError("manifest に files がありません")
    seen: set[str] = set()
    for entry in files:
        if not isinstance(entry, dict) or not isinstance(entry.get("size"), int) or entry["size"] < 0 or not re.fullmatch(r"[0-9a-f]{64}", str(entry.get("sha256", ""))):
            raise MigrationError("manifest の files の形が正しくありません")
        _valid_path(entry.get("path"))
        if entry["path"] in seen:
            raise MigrationError(f"manifest に同じ名前が 2 回あります: {entry['path']}")
        seen.add(entry["path"])
    return manifest


def _unpack(archive: Path, dest: Path | None, *, max_member: int, max_total: int, max_members: int) -> dict:
    """tar.gz を 1 回だけ前から読み、検査しながら dest へ展開する（dest が None なら検査だけ）。通常のファイル以外・manifest に無い名前・sha 不一致は断る。"""
    try:
        tar = tarfile.open(archive, mode="r|gz")
    except (tarfile.TarError, OSError, EOFError) as exc:
        raise MigrationError("tar.gz として開けません（壊れたファイルです）") from exc
    manifest: dict | None = None
    wanted: dict[str, dict] = {}
    done: set[str] = set()
    total = count = 0
    try:
        with tar:
            for member in tar:
                count += 1
                if count > max_members:
                    raise MigrationError("ファイルの数が多すぎます")
                if not member.isreg():
                    raise MigrationError(f"通常のファイル以外（リンク・デバイスなど）が含まれています: {member.name!r}")
                if member.size > max_member:
                    raise MigrationError(f"1 つのファイルが大きすぎます: {member.name!r}")
                if manifest is None:
                    if member.name != MANIFEST:
                        raise MigrationError("先頭が manifest.json ではありません")
                    if member.size > MAX_MANIFEST_BYTES:
                        raise MigrationError("manifest.json が大きすぎます")
                    handle = tar.extractfile(member)
                    raw = handle.read(member.size) if handle else b""
                    manifest = _check_manifest(raw)
                    wanted = {e["path"]: e for e in manifest["files"]}
                    declared = sum(e["size"] for e in wanted.values())
                    if declared > max_total:
                        raise MigrationError("展開後の大きさが上限を超えます")
                    if dest is not None:
                        free = shutil.disk_usage(dest.parent).free
                        if declared * 1.05 + (256 << 20) > free:
                            raise MigrationError("空き容量が足りません（展開後の大きさが空きを超えます）")
                        dest.mkdir(parents=True, exist_ok=True, mode=0o700)
                        (dest / MANIFEST).write_bytes(raw)
                    continue
                name = member.name
                if not name.startswith("data/"):
                    raise MigrationError(f"data/ の外の名前が含まれています: {name!r}")
                rel = _valid_path(name[5:])
                entry = wanted.get(rel)
                if entry is None or rel in done:
                    raise MigrationError(f"manifest に無い（または重複した）ファイルが含まれています: {name!r}")
                if member.size != entry["size"]:
                    raise MigrationError(f"大きさが manifest と違います: {rel}")
                total += member.size
                if total > max_total:
                    raise MigrationError("展開後の大きさが上限を超えます")
                handle = tar.extractfile(member)
                digest = hashlib.sha256()
                remaining = member.size
                sink = None
                if dest is not None:
                    target = dest / "data" / rel
                    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                    sink = open(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb")
                try:
                    while remaining > 0:
                        chunk = handle.read(min(1 << 20, remaining)) if handle else b""
                        if not chunk:
                            raise MigrationError(f"ファイルが途中で切れています: {rel}")
                        digest.update(chunk)
                        remaining -= len(chunk)
                        if sink:
                            sink.write(chunk)
                finally:
                    if sink:
                        sink.close()
                if digest.hexdigest() != entry["sha256"]:
                    raise MigrationError(f"sha256 が manifest と一致しません（壊れたか書き換えられています）: {rel}")
                done.add(rel)
    except (tarfile.TarError, EOFError, OSError, zlib.error) as exc:
        if isinstance(exc, MigrationError):
            raise
        raise MigrationError(f"tar.gz を最後まで読めません（壊れたファイルです: {type(exc).__name__}）") from exc
    if manifest is None:
        raise MigrationError("manifest.json がありません")
    missing = sorted(set(wanted) - done)
    if missing:
        raise MigrationError(f"manifest にあるファイルが入っていません: {missing[0]}")
    return manifest



def _integrity(data_root: Path, manifest: dict) -> tuple[dict, list[str]]:
    """展開したものの SQLite を検査する。戻り値: ({db: {表: 行数}}, 警告)。"""
    counts: dict[str, dict] = {}
    for entry in manifest["files"]:
        if entry.get("kind") != "sqlite":
            continue
        path = data_root / entry["path"]
        try:
            conn = _open_ro(path)
            try:
                verdict = [r[0] for r in conn.execute("PRAGMA integrity_check")]
                if verdict != ["ok"]:
                    raise MigrationError(f"SQLite の検査に通りません（{entry['path']}）: {verdict[0][:120]}")
                names = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
                got = {}
                for name in names:
                    try:
                        got[name] = conn.execute(f"SELECT COUNT(*) FROM {_q(name)}").fetchone()[0]
                    except sqlite3.Error:
                        got[name] = -1
            finally:
                conn.close()
        except sqlite3.Error as exc:
            raise MigrationError(f"SQLite を開けません（{entry['path']}: {type(exc).__name__}）") from exc
        expect = {t: v.get("rows") for t, v in (manifest.get("tables", {}).get(entry["path"]) or {}).items()}
        for name, rows in got.items():
            if name in expect and expect[name] >= 0 and rows >= 0 and expect[name] != rows:
                raise MigrationError(f"表の行数が manifest と違います（{entry['path']} の {name}）")
        counts[entry["path"]] = got
    return counts, []


def _sources_count(data_root: Path) -> int:
    try:
        raw = json.loads((data_root / "news" / "sources.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0
    return sum(len(raw.get(k) or []) for k in ("rss", "pages", "github", "codeberg", "discourse", "reddit") if isinstance(raw, dict))


_HIGHLIGHTS = (("articles", "news.sqlite3", "news_items", "記事"), ("entities", "news.sqlite3", "entities", "Things"), ("events", "news.sqlite3", "events", "イベント"),
               ("documents", "news.sqlite3", "documents", "文書"), ("claims", "news.sqlite3", "claims", "主張"), ("measurements", "news.sqlite3", "measurements", "測定"),
               ("map_layout", "news.sqlite3", "map_layout", "地図の配置"), ("translations", "news.sqlite3", "news_translation", "翻訳"),
               ("artifacts", "news.sqlite3", "artifacts", "画像の記録"), ("users", AUTH_DB, "users", "利用者"))


def _summary(manifest: dict, counts: dict, data_root: Path) -> dict:
    items = []
    for key, db, table, label in _HIGHLIGHTS:
        rows = (counts.get("news/" + db if db != AUTH_DB else db) or {}).get(table)
        if rows is not None:
            items.append({"key": key, "label": label, "count": rows})
    images = sum(1 for e in manifest["files"] if e["path"].startswith("artifacts/"))
    items.append({"key": "images", "label": "画像のファイル", "count": images})
    items.append({"key": "sources", "label": "取得先", "count": _sources_count(data_root)})
    return {"highlights": items, "has_settings": any(e["path"] == "news/settings.json" for e in manifest["files"])}


def _result(manifest: dict, counts: dict, data_root: Path) -> dict:
    return {
        "ok": True, "format": manifest["format"], "app_version": manifest["app_version"], "created_at": manifest.get("created_at", ""),
        "includes_secrets": bool(manifest.get("includes_secrets")), "files": len(manifest["files"]), "bytes": sum(e["size"] for e in manifest["files"]),
        "tables": counts, "skipped": manifest.get("skipped", []), "excluded": manifest.get("excluded", []), **_summary(manifest, counts, data_root),
    }


def _limits(max_member: int | None, max_total: int | None, max_members: int | None) -> dict:
    return {"max_member": max_member or MAX_MEMBER_BYTES, "max_total": max_total or MAX_TOTAL_BYTES, "max_members": max_members or MAX_MEMBERS}


def inspect(archive: Path | str, *, max_member: int | None = None, max_total: int | None = None, max_members: int | None = None, workdir: Path | str | None = None) -> dict:
    """中身の検査（data_dir へは何も残さない。作業は restore-work/ で、終われば消す）。通らなければ MigrationError。"""
    archive = Path(archive)
    work = Path(workdir) if workdir else data_dir() / WORK
    work.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = Path(tempfile.mkdtemp(prefix="inspect-", dir=work))
    try:
        manifest = _unpack(archive, tmp / "x", **_limits(max_member, max_total, max_members))
        counts, _ = _integrity(tmp / "x" / "data", manifest)
        return _result(manifest, counts, tmp / "x" / "data")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        if not workdir:
            try:
                work.rmdir()
            except OSError:
                pass


def pending_dir() -> Path:
    return data_dir() / PENDING


def stage(archive: Path | str, *, max_member: int | None = None, max_total: int | None = None, max_members: int | None = None) -> dict:
    """検査に通ったものを restore-pending/ に置く（すでに予約があれば置き換える）。適用は次の起動の最初。"""
    archive = Path(archive)
    root = data_dir()
    partial = root / (PENDING + ".partial")
    shutil.rmtree(partial, ignore_errors=True)
    try:
        manifest = _unpack(archive, partial, **_limits(max_member, max_total, max_members))
        counts, _ = _integrity(partial / "data", manifest)
        result = _result(manifest, counts, partial / "data")
        (partial / "staged.json").write_text(json.dumps({"staged_at": _now().strftime("%Y-%m-%dT%H:%M:%SZ"), "result": result}, ensure_ascii=False), encoding="utf-8")
        shutil.rmtree(pending_dir(), ignore_errors=True)
        os.replace(partial, pending_dir())
        return result
    except BaseException:
        shutil.rmtree(partial, ignore_errors=True)
        raise


def pending_info() -> dict | None:
    """予約の中身（検査の結果と予約した時刻）。無ければ None。"""
    try:
        return json.loads((pending_dir() / "staged.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def cancel_pending() -> bool:
    if not pending_dir().exists():
        return False
    shutil.rmtree(pending_dir(), ignore_errors=True)
    return True


def last_result() -> dict | None:
    try:
        return json.loads((data_dir() / LAST).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _write_last(payload: dict) -> None:
    path = data_dir() / LAST
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


# ---- 適用（起動の最初・DB を開く前） ----

def _managed_names(root: Path, includes_secrets: bool) -> list[str]:
    """いまの data_dir の、置き換わる直下の名前（DB の付随ファイルも）。鍵を含めない写しのときは、この機械の鍵・秘密は残す。"""
    names = []
    for entry in sorted(root.iterdir(), key=lambda p: p.name):
        include, _ = classify_top(entry.name)
        base = entry.name
        for side in DB_SIDE:
            if base.endswith(side):
                base = base[:-len(side)]
        if (include or (base != entry.name and TOP.get(base, (False, ""))[0])) and (includes_secrets or base not in SECRET_FILES):
            names.append(entry.name)
    return names


def apply_pending() -> dict | None:
    """予約があれば適用する（起動の最初に 1 回。DB を開く前）。無ければ None。失敗したら元へ戻して、結果を restore-last.json に残す（例外は出さない）。"""
    root = data_dir()
    pending = root / PENDING
    if not pending.is_dir():
        return None
    lock = os.open(root / LOCK, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            logger.warning("取り込みの適用はほかのプロセスが行っています")
            return None
        stamp = _now().strftime("%Y%m%d-%H%M%S")
        backup = root / f"restore-backup-{stamp}"
        moved: list[tuple[Path, Path]] = []      # (元の場所, 退避先)
        placed: list[Path] = []
        try:
            manifest = _check_manifest((pending / MANIFEST).read_bytes())
            for entry in manifest["files"]:      # 置く前にもう一度、中身を確かめる（予約のあいだに壊れた・書き換えられた）
                path = pending / "data" / entry["path"]
                if not path.is_file() or path.stat().st_size != entry["size"] or _sha256_file(path) != entry["sha256"]:
                    raise MigrationError(f"予約したファイルが壊れています: {entry['path']}")
            secrets = bool(manifest.get("includes_secrets"))
            backup.mkdir(mode=0o700)
            for name in _managed_names(root, secrets):
                os.replace(root / name, backup / name)
                moved.append((root / name, backup / name))
            for top in sorted(p.name for p in (pending / "data").iterdir()):
                os.replace(pending / "data" / top, root / top)
                placed.append(root / top)
            for path in [root / n for n in ("news", "artifacts", "knowledge")]:
                if path.is_dir():
                    os.chmod(path, 0o700)
            shutil.rmtree(pending, ignore_errors=True)
            result = {"ok": True, "at": _now().strftime("%Y-%m-%dT%H:%M:%SZ"), "backup": backup.name, "app_version": manifest.get("app_version"),
                      "created_at": manifest.get("created_at"), "includes_secrets": secrets, "files": len(manifest["files"])}
            _write_last(result)
            logger.warning("データの取り込みを適用しました（前のデータは %s へ退避）", backup.name)
            return result
        except Exception as exc:  # noqa: BLE001 - 元へ戻す
            logger.exception("データの取り込みの適用に失敗しました。元へ戻します")
            for path in reversed(placed):
                try:
                    os.replace(path, pending / "data" / path.name)
                except OSError:
                    logger.exception("置いたものを予約へ戻せませんでした: %s", path.name)
            for original, saved in reversed(moved):
                try:
                    os.replace(saved, original)
                except OSError:
                    logger.exception("退避したものを元へ戻せませんでした: %s", original.name)
            try:
                backup.rmdir()
            except OSError:
                pass
            failed = root / f"restore-failed-{stamp}"
            try:
                os.replace(pending, failed)
            except OSError:
                shutil.rmtree(pending, ignore_errors=True)
            reason = str(exc) if isinstance(exc, MigrationError) else f"{type(exc).__name__}"
            result = {"ok": False, "at": _now().strftime("%Y-%m-%dT%H:%M:%SZ"), "error": reason, "failed": failed.name}
            _write_last(result)
            return result
    finally:
        os.close(lock)


# ---- 照合 ----

def verify(archive: Path | str, target: Path | str) -> dict:
    """書き出したファイルと、取り込んだ先の data_dir を比べる。DB は全表の行数と中身のハッシュ（manifest の列だけで数える）、それ以外のファイルは sha256。
    取り込んだ先は **開かずに** 読む（mode=ro）。ハブを起動して取得が進んだあとは、記事の表などが違って当然（起動の前か、退避した写しで比べる）。"""
    archive, target = Path(archive), Path(target)
    try:
        tar = tarfile.open(archive, mode="r|gz")
    except (tarfile.TarError, OSError, EOFError) as exc:
        raise MigrationError("tar.gz として開けません") from exc
    with tar:
        first = next(iter(tar), None)
        if first is None or first.name != MANIFEST or not first.isreg() or first.size > MAX_MANIFEST_BYTES:
            raise MigrationError("先頭が manifest.json ではありません")
        handle = tar.extractfile(first)
        manifest = _check_manifest(handle.read(first.size) if handle else b"")
    rows: list[dict] = []
    for entry in manifest["files"]:
        path = target / entry["path"]
        if not path.is_file():
            rows.append({"kind": "file", "name": entry["path"], "expected": entry["sha256"][:12], "actual": "（無い）", "ok": False})
            continue
        if entry.get("kind") == "sqlite":
            expect = manifest.get("tables", {}).get(entry["path"], {})
            try:
                conn = _open_ro(path)
            except sqlite3.Error:
                rows.append({"kind": "db", "name": entry["path"], "expected": "開ける", "actual": "開けない", "ok": False})
                continue
            try:
                got = table_digests(conn, {t: v.get("cols", []) for t, v in expect.items()})
            finally:
                conn.close()
            for table in sorted(expect):
                e, g = expect[table], got.get(table)
                if g is None:
                    rows.append({"kind": "table", "name": f"{entry['path']}:{table}", "expected": f"{e['rows']} 行", "actual": "（表が無い）", "ok": False})
                    continue
                ok = e["rows"] == g["rows"] and e["hash"] == g["hash"]
                rows.append({"kind": "table", "name": f"{entry['path']}:{table}", "expected": f"{e['rows']} 行 {e['hash'][:8]}", "actual": f"{g['rows']} 行 {g['hash'][:8]}", "ok": ok})
        else:
            actual = _sha256_file(path)
            rows.append({"kind": "file", "name": entry["path"], "expected": entry["sha256"][:12], "actual": actual[:12], "ok": actual == entry["sha256"]})
    bad = [r for r in rows if not r["ok"]]
    return {"ok": not bad, "checked": len(rows), "mismatched": len(bad), "rows": rows}


def format_verify(report: dict) -> str:
    """verify の結果の表（不一致を先に）。"""
    lines = [f"{'結果':<4} {'種類':<6} {'名前':<48} {'書き出し':<22} 取り込み先"]
    for r in sorted(report["rows"], key=lambda r: r["ok"]):
        if r["ok"] and len(report["rows"]) > 60 and r["kind"] == "file":
            continue
        lines.append(f"{'一致' if r['ok'] else '不一致':<4} {r['kind']:<6} {r['name']:<48} {r['expected']:<22} {r['actual']}")
    lines.append(f"確認 {report['checked']} 件・不一致 {report['mismatched']} 件")
    return "\n".join(lines)


def max_upload_bytes() -> int:
    """取り込みのアップロードの大きさの上限（設定 storage.import_max_mb。既定 2GB）。"""
    from noesis import settings

    try:
        mb = int(settings.load()["storage"].get("import_max_mb", DEFAULT_UPLOAD_MB))
    except Exception:  # noqa: BLE001
        mb = DEFAULT_UPLOAD_MB
    return mb * 1024 * 1024
