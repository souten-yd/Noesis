"""世代のバックアップ（金庫の前提。ARCHITECTURE 9 章「世代のバックアップ」）。

目的: 同期（REPLICATION）は消去・壊れた書き込みもそのまま写す。ここは「ある時点の整合した写し」を N 世代、別のディスクへ残す。
- **何を**: 移行の書き出し（migration.export_archive）と同じ。DB はファイルの写しではなく sqlite3 の backup API（WAL の未反映分も入る）。
  写した DB には quick_check をかけ、通らなければ世代にしない。設定・状態の JSON・画像・知識の分野（金庫を含む）・鍵（既定で含む。0600・置き場は 0700）。
  1 世代は 1 つの tar.gz（manifest に sha256・表の行数）。再発明せず、移行の検査（inspect）・予約（stage）・適用（apply_pending）をそのまま使う。
- **いつ**: 保守の巡回（maintenance.tick）が 1 日 1 回、設定の時刻（既定 03:30）を過ぎてから。お休みモードの休止中は動かない（利用者が押したときだけ）。
  動く前に Write Coordinator のバッファを保存する（まとめ書きの 1 回に相乗り）。無ければ何も読み書きしない（設定は stat 1 回）。
- **どこへ**: 設定 `backup.json`（data_dir 直下・機械ごと）の dir。**データの置き場の外**だけ（中・親は断る）。未設定なら作らず、診断が知らせる。
- **何世代**: 日ごとの最新を daily_keep 日分（既定 7）＋週ごとの最新を weekly_keep 週分（既定 4）。戻す前の世代（pre）は新しい 3 つ。
  消すのは新しい世代が検査に通った後で、自分（source_id）が作った世代だけ（正本と写しが同じ置き場を使っても、互いのを消さない）。
- **戻す**: restore() は戻す前に今の状態を pre の 1 世代にして、migration.stage で予約する。適用は次の起動の最初（DB を開く前。今のデータは restore-backup-<時刻>/ へ退避）。
- **戻す試験**: 月 1 回、最新の世代を置き場の一時の場所へ展開して開き、integrity_check と全表の行数・sha256 を manifest と照らす。本番は置き換えない。
- 状態は `backup-state.json`（診断はこれだけを読む。置き場のディスクを起こさない）。
"""
from __future__ import annotations

import fcntl
import json
import logging
import os
import re
import secrets
import shutil
import time
from datetime import datetime, timedelta
from pathlib import Path

from noesis import filecache, migration, rest, timeutil, writer
from noesis.config import data_dir

logger = logging.getLogger("noesis.backup")

CONFIG_FILE = "backup.json"
STATE_FILE = "backup-state.json"
FOLDER = "noesis-backup"
WORK = ".work"
LOCK = ".lock"
DEFAULT = {"enabled": True, "dir": "", "time": "03:30", "daily_keep": 7, "weekly_keep": 4, "include_secrets": True, "source_id": ""}
KEEP_PRE = 3
RETRY_SECONDS = 3600
STALE_HOURS = 36      # 最後の成功がこれより古ければ診断が注意を出す（1 日 1 回のはずが 1 日半抜けた）
TEST_STALE_DAYS = 40      # 戻す試験は月 1 回。40 日過ぎたら注意
COMPRESS_LEVEL = 3      # gzip は軽く（QNAP の CPU。記事の DB は軽くても十分縮む）
MIN_FREE_MARGIN = 256 << 20
_GEN = re.compile(r"^(gen|pre)-(\d{8})-(\d{6})-([0-9a-f]{6})\.tar\.gz$")
_CLOCK = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


class BackupError(ValueError):
    """断る理由（利用者に見せてよい文）。"""


# ---- 設定・状態 ----

def config_path() -> Path:
    return data_dir() / CONFIG_FILE


def state_path() -> Path:
    return data_dir() / STATE_FILE


def _read_json(path: Path, build) -> dict:
    def go() -> dict:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = {}
        return build(raw if isinstance(raw, dict) else {})

    return filecache.get(path, go)       # type: ignore[return-value]


def _clean(raw: dict) -> dict:
    out = dict(DEFAULT)
    out["enabled"] = bool(raw.get("enabled", True))
    out["dir"] = str(raw.get("dir") or "").strip()
    clock = str(raw.get("time") or DEFAULT["time"])
    out["time"] = clock if _CLOCK.match(clock) else DEFAULT["time"]
    for key, low, high in (("daily_keep", 1, 60), ("weekly_keep", 0, 52)):
        try:
            out[key] = min(high, max(low, int(raw.get(key, DEFAULT[key]))))
        except (TypeError, ValueError):
            out[key] = DEFAULT[key]
    out["include_secrets"] = bool(raw.get("include_secrets", True))
    out["source_id"] = str(raw.get("source_id") or "") if re.fullmatch(r"[0-9a-f]{6}", str(raw.get("source_id") or "")) else ""
    return out


def load() -> dict:
    return _read_json(config_path(), _clean)


def save(patch: dict) -> dict:
    """設定を保存する（検査つき。置き場はデータの置き場の外・書ける場所だけ）。source_id は初回に作って以後変えない。"""
    cur = load()
    new = _clean({**cur, **{k: v for k, v in patch.items() if k in DEFAULT and k != "source_id"}})
    if patch.get("time") is not None and not _CLOCK.match(str(patch["time"])):
        raise BackupError("時刻は HH:MM の形です")
    if new["dir"]:
        resolve_dir(new["dir"])
    new["source_id"] = cur["source_id"] or secrets.token_hex(3)
    writer.write_file(config_path(), json.dumps(new, ensure_ascii=False, indent=1), name="backup.config", user=True)
    return new


def state() -> dict:
    def build(raw: dict) -> dict:
        return raw

    return _read_json(state_path(), build)


def _save_state(patch: dict) -> dict:
    new = {**state(), **patch}
    writer.write_file(state_path(), json.dumps(new, ensure_ascii=False, indent=1), name="backup.state", user=False)
    return new


def resolve_dir(raw: str) -> Path:
    """置き場の検査。データの置き場の外（中でも親でもない）の、絶対パスのフォルダだけ。作れて書けること。"""
    if not raw or "\x00" in raw:
        raise BackupError("バックアップの置き場が未設定です")
    path = Path(raw).expanduser()
    if not path.is_absolute():
        raise BackupError("置き場は絶対パスで指定してください")
    path = path.resolve()
    root = data_dir()
    if path == root or root in path.parents or path in root.parents:
        raise BackupError("置き場はデータの置き場の外（別のディスク）にしてください")
    try:
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
    except OSError as exc:
        raise BackupError(f"置き場を作れません（{type(exc).__name__}）") from None
    if not os.access(path, os.W_OK):
        raise BackupError("置き場に書けません")
    return path


def _folder(cfg: dict) -> Path:
    base = resolve_dir(cfg["dir"])
    folder = base / FOLDER
    folder.mkdir(mode=0o700, exist_ok=True)
    return folder


# ---- 世代の一覧と整理 ----

def _stamp(now: datetime) -> str:
    return now.strftime("%Y%m%d-%H%M%S")


def generations(folder: Path, source_id: str | None = None) -> list[dict]:
    """置き場の世代（新しい順）。名前から読む（中身は開かない）。source_id を渡すとその機械が作ったものだけ。"""
    out: list[dict] = []
    try:
        entries = list(folder.iterdir())
    except OSError:
        return out
    for path in entries:
        m = _GEN.match(path.name)
        if not m or not path.is_file():
            continue
        if source_id is not None and m.group(4) != source_id:
            continue
        try:
            size = path.stat().st_size
        except OSError:
            continue
        at = datetime.strptime(m.group(2) + m.group(3), "%Y%m%d%H%M%S")
        out.append({"name": path.name, "kind": m.group(1), "at": at, "source": m.group(4), "size": size, "path": path})
    out.sort(key=lambda g: (g["at"], g["name"]), reverse=True)
    return out


def to_prune(gens: list[dict], daily_keep: int, weekly_keep: int) -> list[dict]:
    """消す世代。gen は 日ごとの最新を daily_keep 日分・週ごとの最新を weekly_keep 週分だけ残す（新しい順に数える）。pre は新しい KEEP_PRE 個。"""
    keep: set[str] = set()
    days: list[str] = []
    weeks: list[str] = []
    for g in (x for x in gens if x["kind"] == "gen"):      # 新しい順
        day = g["at"].strftime("%Y-%m-%d")
        iso = g["at"].isocalendar()
        week = f"{iso[0]}-{iso[1]:02d}"
        if day not in days and len(days) < daily_keep:
            days.append(day)
            keep.add(g["name"])
        if week not in weeks and len(weeks) < weekly_keep:
            weeks.append(week)
            keep.add(g["name"])
    pres = [x for x in gens if x["kind"] == "pre"]
    keep.update(g["name"] for g in pres[:KEEP_PRE])
    latest = next((g for g in gens if g["kind"] == "gen"), None)
    if latest:
        keep.add(latest["name"])      # 最新は必ず残す
    return [g for g in gens if g["name"] not in keep]


# ---- 作る ----

def _data_bytes() -> int:
    take, _ = migration.enumerate_files()
    total = 0
    for _, path in take:
        try:
            total += path.stat().st_size
        except OSError:
            pass
    return total


def run(*, user: bool = False, label: str = "gen", flush: bool = True, now: datetime | None = None) -> dict:
    """1 世代を作る。戻り値 {ok, skipped?, name, size, files, seconds, generations, error?}。例外は出さない（失敗は状態に残す）。
    user=False（巡回）はお休みの休止中・置き場が未設定のとき何もしない。label="pre" は戻す前の世代。"""
    cfg = load()
    if not cfg["dir"]:
        return {"ok": False, "skipped": "unconfigured"}
    if not user and rest.active():
        return {"ok": False, "skipped": "rest"}
    now = now or rest.now()
    started = time.monotonic()
    try:
        folder = _folder(cfg)
        lock = os.open(folder / LOCK, os.O_CREAT | os.O_RDWR, 0o600)
    except (BackupError, OSError) as exc:
        return _failed(now, str(exc) if isinstance(exc, BackupError) else f"置き場を開けません（{type(exc).__name__}）", started)
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return {"ok": False, "skipped": "busy"}
        return _run_locked(cfg, folder, user, label, flush, now, started)
    finally:
        os.close(lock)


def _failed(now: datetime, message: str, started: float) -> dict:
    _save_state({"last_attempt": timeutil.now_iso(), "last_attempt_day": now.strftime("%Y-%m-%d"), "last_ok": False, "last_error": message[:300],
                 "last_seconds": round(time.monotonic() - started, 1)})
    logger.warning("世代のバックアップに失敗しました: %s", message[:200])
    return {"ok": False, "error": message}


def _run_locked(cfg: dict, folder: Path, user: bool, label: str, flush: bool, now: datetime, started: float) -> dict:
    sid = cfg["source_id"] or save({})["source_id"]
    work = folder / WORK
    shutil.rmtree(work, ignore_errors=True)      # 前回の中断の残り
    name = f"{label}-{_stamp(now)}-{sid}.tar.gz"
    out = folder / name
    try:
        need = int(_data_bytes() * 1.2) + MIN_FREE_MARGIN
        free = shutil.disk_usage(folder).free
        if free < need:
            raise BackupError(f"置き場の空きが足りません（要る目安 {need >> 20}MB・空き {free >> 20}MB）")
        if flush:
            info = writer.flush("backup")      # メモリにだけある記事も入れる。まとめ書きに相乗り（巡回の時刻だけ）
            if not info.get("ok", True):
                raise BackupError("未保存の分を保存できなかったので止めました（診断で原因を確かめてください）")
        manifest = migration.export_archive(out, include_secrets=cfg["include_secrets"], flush=False, workdir=work, check=True, compresslevel=COMPRESS_LEVEL)
        migration._unpack(out, None, **migration._limits(None, None, None))      # noqa: SLF001 - 書いた tar.gz を読み戻して sha256 を照らす（何も書かない）
    except (BackupError, migration.MigrationError, OSError) as exc:
        out.unlink(missing_ok=True)
        return _failed(now, str(exc) if not isinstance(exc, OSError) else f"書けませんでした（{type(exc).__name__}: {exc.strerror or ''}）", started)
    except Exception as exc:  # noqa: BLE001 - 巡回を止めない
        logger.exception("世代のバックアップで予期しない失敗")
        out.unlink(missing_ok=True)
        return _failed(now, f"予期しない失敗（{type(exc).__name__}）", started)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    removed = 0
    if label == "gen" or label == "pre":
        mine = generations(folder, sid)
        for g in to_prune(mine, cfg["daily_keep"], cfg["weekly_keep"]):
            try:
                g["path"].unlink()
                removed += 1
            except OSError:
                logger.warning("古い世代を消せませんでした: %s", g["name"])
    left = generations(folder, sid)
    result = {"ok": True, "name": name, "size": out.stat().st_size, "files": len(manifest["files"]), "seconds": round(time.monotonic() - started, 1),
              "generations": len([g for g in left if g["kind"] == "gen"]), "pre_generations": len([g for g in left if g["kind"] == "pre"]), "removed": removed,
              "includes_secrets": bool(manifest.get("includes_secrets"))}
    patch = {"last_attempt": timeutil.now_iso(), "last_attempt_day": now.strftime("%Y-%m-%d"), "last_ok": True, "last_error": "", "last_seconds": result["seconds"],
             "generations": result["generations"], "pre_generations": result["pre_generations"], "total_bytes": sum(g["size"] for g in left)}
    if label == "gen":
        patch.update(last_name=name, last_size=result["size"], last_files=result["files"], last_success=timeutil.now_iso(), last_success_day=now.strftime("%Y-%m-%d"))
    _save_state(patch)
    logger.info("世代のバックアップを作りました: %s", {k: result[k] for k in ("name", "size", "files", "seconds", "generations", "removed")})
    return result


# ---- 戻す試験 ----

def restore_test(*, now: datetime | None = None) -> dict:
    """最新の世代を置き場の一時の場所へ展開して開く。integrity_check・sha256・全表の行数（manifest と照合）。本番のデータは見ない・置き換えない。"""
    cfg = load()
    now = now or rest.now()
    started = time.monotonic()
    if not cfg["dir"]:
        return {"ok": False, "skipped": "unconfigured"}
    try:
        folder = _folder(cfg)
        gens = [g for g in generations(folder, cfg["source_id"] or None) if g["kind"] == "gen"]
        if not gens:
            raise BackupError("試す世代がありません")
        work = folder / WORK
        shutil.rmtree(work, ignore_errors=True)
        try:
            info = migration.inspect(gens[0]["path"], workdir=work)
        finally:
            shutil.rmtree(work, ignore_errors=True)
        result = {"ok": True, "name": gens[0]["name"], "seconds": round(time.monotonic() - started, 1),
                  "counts": {h["key"]: h["count"] for h in info["highlights"]}, "files": info["files"], "bytes": info["bytes"]}
    except (BackupError, migration.MigrationError, OSError) as exc:
        result = {"ok": False, "error": str(exc)[:300] if not isinstance(exc, OSError) else f"読めませんでした（{type(exc).__name__}）"}
        logger.warning("戻す試験に失敗しました: %s", result["error"])
    _save_state({"test": {**result, "at": timeutil.now_iso(), "month": now.strftime("%Y-%m")}})
    return result


# ---- 戻す ----

def find(name: str, *, folder: Path | None = None) -> Path:
    cfg = load()
    folder = folder or _folder(cfg)
    if not _GEN.match(name or ""):
        raise BackupError("世代の名前の形が違います")
    path = folder / name
    if not path.is_file():
        raise BackupError("その世代はありません")
    return path


def restore(name: str, *, flush: bool = True) -> dict:
    """指定の世代を戻すために予約する。先に今の状態を pre の 1 世代にする（作れなければ戻さない）。適用は次の起動の最初（migration.apply_pending）。"""
    path = find(name)
    pre = run(user=True, label="pre", flush=flush)
    if not pre.get("ok"):
        raise BackupError(f"戻す前の今の状態を残せなかったので止めました: {pre.get('error') or pre.get('skipped')}")
    try:
        info = migration.stage(path)
    except migration.MigrationError as exc:
        raise BackupError(f"その世代は戻せません（検査に通りません）: {exc}") from None
    return {"staged": name, "pre": pre["name"], "inspect": info}


# ---- 巡回 ----

def due(now: datetime, cfg: dict, st: dict) -> bool:
    """今日の設定の時刻を過ぎていて、今日まだ成功していない。失敗は 1 時間あけて再試行。"""
    hh, mm = int(cfg["time"][:2]), int(cfg["time"][3:])
    if now < now.replace(hour=hh, minute=mm, second=0, microsecond=0):
        return False
    if st.get("last_success_day") == now.strftime("%Y-%m-%d"):
        return False
    last = st.get("last_attempt")
    if last and st.get("last_ok") is False and st.get("last_attempt_day") == now.strftime("%Y-%m-%d"):
        try:
            if (timeutil.utcnow() - datetime.fromisoformat(last.replace("Z", "+00:00"))).total_seconds() < RETRY_SECONDS:
                return False
        except ValueError:
            pass
    return True


def tick(now: datetime | None = None) -> dict:
    """保守の巡回から（1 分ごと）。未設定・切・休止中・時刻前は stat 1 回だけで戻る。作ったあと、その月の戻す試験がまだなら続けて試す。"""
    cfg = load()
    if not cfg["enabled"] or not cfg["dir"] or rest.active():
        return {}
    now = now or rest.now()
    st = state()
    out: dict = {}
    if due(now, cfg, st):
        out["backup"] = run(now=now)
        st = state()
    test = st.get("test") or {}
    if st.get("last_success") and st.get("generations") and test.get("month") != now.strftime("%Y-%m"):
        out["test"] = restore_test(now=now)      # 月 1 回（その月に試験がまだ無いとき）
    return out


# ---- 診断 ----

def diagnostics_section(now: datetime | None = None) -> dict:
    """診断用（置き場のディスクは読まない。設定と状態のファイルだけ）。"""
    cfg = load()
    st = state()
    now_utc = now or timeutil.utcnow()
    test = st.get("test") or {}

    def age_h(value: str | None) -> float | None:
        try:
            return (now_utc - datetime.fromisoformat(str(value).replace("Z", "+00:00"))).total_seconds() / 3600 if value else None
        except ValueError:
            return None

    return {"configured": bool(cfg["dir"]), "enabled": cfg["enabled"], "time": cfg["time"], "daily_keep": cfg["daily_keep"], "weekly_keep": cfg["weekly_keep"],
            "include_secrets": cfg["include_secrets"], "dir_set": bool(cfg["dir"]),
            "last_success": st.get("last_success"), "last_attempt": st.get("last_attempt"), "last_ok": st.get("last_ok"), "last_error": st.get("last_error", ""),
            "last_size": st.get("last_size"), "last_seconds": st.get("last_seconds"), "generations": st.get("generations", 0), "pre_generations": st.get("pre_generations", 0),
            "total_bytes": st.get("total_bytes", 0), "success_age_hours": age_h(st.get("last_success")),
            "test": {"at": test.get("at"), "ok": test.get("ok"), "error": test.get("error", ""), "name": test.get("name"), "counts": test.get("counts"), "age_days": (age_h(test.get("at")) or 0) / 24 if test.get("at") else None}}


def problems(sec: dict) -> list[dict]:
    """診断の「要対応」（diagnostics.problems の形）。"""
    out: list[dict] = []
    if not sec["enabled"]:
        return out
    if not sec["configured"]:
        out.append({"area": "backup", "level": "warn", "text": "世代のバックアップの置き場が未設定です（設定 › 時間と保存 › バックアップ。別のディスクを指定するまで、バックアップは作りません）"})
        return out
    if sec["last_ok"] is False:
        out.append({"area": "backup", "level": "error", "text": f"世代のバックアップに失敗しています（{sec['last_error'][:100]}）"})
    elif sec["last_success"] is None:
        out.append({"area": "backup", "level": "warn", "text": "世代のバックアップはまだ 1 度も成功していません（設定の時刻を過ぎると作ります）"})
    elif sec["success_age_hours"] is not None and sec["success_age_hours"] > STALE_HOURS:
        out.append({"area": "backup", "level": "warn", "text": f"最後のバックアップから {int(sec['success_age_hours'] // 24)} 日以上たっています"})
    t = sec["test"]
    if t["ok"] is False:
        out.append({"area": "backup", "level": "error", "text": f"バックアップの戻す試験に失敗しました（{t['error'][:100]}）"})
    elif sec["last_success"] and (t["at"] is None or (t["age_days"] or 0) > TEST_STALE_DAYS):
        out.append({"area": "backup", "level": "warn", "text": "バックアップの戻す試験が 40 日以上行われていません"})
    return out
