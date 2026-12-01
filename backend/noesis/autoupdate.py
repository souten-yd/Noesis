"""自動更新（docs/UPDATE.md）: 新しい版が見つかり、検証が通ったら、暇なときに自動で入れる（既定 入）。

利用者（2026-12-01）「ControlDeck のように自動更新するようにして」「ユーザの負担を最小限にしつつ、堅牢性を保って」。

- **暇の条件**（`blockers()` の 1 か所。空なら暇）: 画面の操作が N 分（既定 10）無い・お休みモードでない・夜の重い仕事の時間帯（設定の night_from 時〜6 時）でない・
  取得・分析・同期・ControlDeck が借りた仕事・まとめ書きの途中でない・同期の切り替え／取り直しの最中でない（`sync_blocker()`）。確かめるのは 5 分ごと（新しい版があるときだけ）。
- **堅牢さ**: 入れたあとの起動を health で確かめ、だめなら自動で前の版へ戻す（QPKG は proc.INSTALLER_SCRIPT・Linux は proc.LINUX_WATCH_SCRIPT。サーバーが入れ替わっても続く別の持ち主）。
  戻した版は**自動では入れ直さない（保留）**。同じ版の自動の試みは 1 回まで。保留は診断の要対応に 1 行（`diagnostics`）。手動の「更新する」はいつでも通る。
- **Linux**（`install_mode()=="linux"` で、checkout が git のとき）: 今の版より新しい Release のタグだけ。`git fetch --tags` → `git checkout --detach v<版>` → pip（オフライン）→ npm run build（package-lock が同じときだけ）→
  切り離した systemd-run の見張りで再起動・health の確認・失敗なら前の commit へ戻す。手元に変更・作業ブランチ・未 push のコミットがあれば何もしない（診断に出す）。外への取得は git fetch だけ。
- **同期との関係**: 2 台が同時に入れ替わらないよう、写し（replica）が先・正本はあとに。判定は `sync_blocker()` の 1 か所（R1 の replication が入ったらここで状態を見る）。
- 状態は `updates/auto-update-state.json`（機械ごと・移行しない）（試みた版・保留・入れている最中の印）。**事が起きたときだけ**書く（QNAP の読み書きを増やさない）。設定は `update-settings.json`（auto_update・idle_minutes）。
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import sys
import time
import tomllib
from datetime import datetime
from pathlib import Path

from noesis import proc, timeutil, updater, writer
from noesis.config import data_dir

logger = logging.getLogger("noesis.autoupdate")

TICK_SECONDS = 300                    # 暇かどうかを確かめる間隔（新しい版があるときだけ中身を調べる）
FIRST_TICK_DELAY = 180
DEFAULT_IDLE_MINUTES = 10
IDLE_RANGE = (1, 240)
NIGHT_END_HOUR = 6                    # 夜の重い仕事の時間帯は、設定の night_from 時からこの時まで
PENDING_STALE_SECONDS = 30 * 60       # 入れ始めてから、この時間たっても結果が分からなければ保留にする
PEER_WAIT_HOURS = 1                   # 正本は、写しが新しい版になるのをこの時間まで待つ（届かないときは入れる）
STEP_TIMEOUT = 900
_TAG = re.compile(r"^v\d{1,6}\.\d{1,6}\.\d{1,6}$")      # Linux で追う Release のタグ（正式版だけ。試験版の追い方は手動）
_COMMIT = re.compile(r"^[0-9a-f]{40}$")
_BUSY_PHASES = ("downloading", "verifying", "flushing", "installing")

_lock_state: dict = {"last_activity": time.monotonic(), "waiting": [], "tick_at": "", "linux_skip": "", "linux_skip_at": 0.0, "running": False}

_now_iso = timeutil.now_iso


def reset() -> None:
    """試験の後始末。"""
    _lock_state.update(last_activity=time.monotonic(), waiting=[], tick_at="", linux_skip="", linux_skip_at=0.0, running=False)


# ---- 画面の操作の印（API の利用者の要求） ----

_QUIET = ("/api/v1/health", "/api/v1/update", "/api/v1/replication", "/api/v1/load", "/api/v1/changes", "/api/v1/link", "/api/v1/peer", "/api/v1/qnap", "/api/v1/diagnostics/notice")


def touch() -> None:
    _lock_state["last_activity"] = time.monotonic()


def counts_as_operation(path: str, headers: dict[bytes, bytes]) -> bool:
    """人の操作とみなす要求か。機械どうしの通信（鍵つきの Authorization）・生きているかの確認・更新の画面自身の読み取りは数えない。"""
    return path.startswith("/api/") and not path.startswith(_QUIET) and b"authorization" not in headers


class ActivityMiddleware:
    """要求の道を見るだけの ASGI の層（本文には触らない）。"""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and counts_as_operation(scope.get("path", ""), {k.lower(): v for k, v in scope.get("headers", [])}):
            touch()
        await self.app(scope, receive, send)


# ---- 設定・状態 ----

def enabled() -> bool:
    return bool(updater.read_settings().get("auto_update", True))


def idle_minutes() -> int:
    try:
        value = int(updater.read_settings().get("idle_minutes", DEFAULT_IDLE_MINUTES))
    except (TypeError, ValueError):
        value = DEFAULT_IDLE_MINUTES
    return min(IDLE_RANGE[1], max(IDLE_RANGE[0], value))


def save_settings(*, enabled_: bool | None = None, idle: int | None = None) -> dict:
    patch: dict = {}
    if enabled_ is not None:
        patch["auto_update"] = bool(enabled_)
    if idle is not None:
        patch["idle_minutes"] = min(IDLE_RANGE[1], max(IDLE_RANGE[0], int(idle)))
    updater.save_settings(patch)
    return public()


def _state_path() -> Path:
    return data_dir() / "updates" / "auto-update-state.json"


def read_state() -> dict:
    try:
        raw = json.loads(_state_path().read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_state(patch: dict) -> dict:
    cur = {**read_state(), **patch}
    writer.write_file(_state_path(), json.dumps(cur, ensure_ascii=False), name="update.auto")
    return cur


def _attempt(version: str, **extra) -> None:
    """同じ版の自動の試みは 1 回まで: 試みる前に記録する（途中で落ちても、2 回目は無い）。"""
    st = read_state()
    attempted = {**st.get("attempted", {}), version: _now_iso()}
    for old in sorted(attempted, key=lambda v: updater.parse_version(v) or (0,))[:-5]:      # 古い記録は 5 件だけ残す
        attempted.pop(old, None)
    _save_state({"attempted": attempted, **extra})


def hold(version: str, reason: str) -> None:
    """保留: この版は自動では入れ直さない。診断の要対応に 1 行出る（手動の「更新する」は通る）。"""
    logger.warning("自動更新を保留にしました: %s（%s）", version, reason)
    _save_state({"held": {"version": version, "reason": reason[:300], "at": _now_iso()}, "pending": None})


def held() -> dict | None:
    h = read_state().get("held")
    if not isinstance(h, dict) or not h.get("version"):
        return None
    cur = updater.current_version()
    return None if updater.is_newer(cur, h["version"]) or cur == h["version"] else h      # 手動などでその版以上に追いついたら、保留は済んだもの


# ---- 同期との関係（判定は 1 か所） ----

def peer_info() -> dict:
    """同期の相手との関係（R1 の replication の役割から読む）。role = replica（写し）・primary（正本）・none。
    switching = 写しの差し替え（swap.json がある）か、写しになってまだ一度も追いついていない（最初の取り直しの最中）。
    peer_version・peer_silent_hours: 相手が同期の通信に付けてきた版（X-Noesis-Version）と、最後に届いてからの時間（R3）。まだ届いていなければ None（分からない間は正本も待たない）。"""
    from noesis import replica, replication, replication_switch

    try:
        role = replication.role()
        switching = (replica.rep_dir() / "swap.json").exists() or replication.fenced() or replication_switch.busy()
        if role == "replica" and not replica.runtime().get("caught_up_at"):
            switching = True
        pv, silent = replication_switch.peer_seen()
        return {"role": role if role in ("primary", "replica") else "none", "switching": switching, "peer_version": pv, "peer_silent_hours": silent}
    except Exception:  # noqa: BLE001 - 判定できなければ止めない
        logger.exception("同期の状態を読めませんでした")
    return {"role": "none", "switching": False, "peer_version": None, "peer_silent_hours": None}


def sync_blocker(info: dict | None = None, *, target: str = "") -> str:
    """同期の都合で入れられない理由（空なら入れてよい）。写しが先・正本はあと。"""
    info = peer_info() if info is None else info
    if info.get("switching"):
        return "同期の切り替え・取り込みの最中です"
    if info.get("role") == "primary":
        pv, silent = info.get("peer_version"), info.get("peer_silent_hours")
        if pv is not None and updater.parse_version(pv) is not None and target and updater.is_newer(target, pv):
            return f"写しの Noesis（{pv}）が先に新しい版になるのを待っています"
        if pv is None and silent is not None and silent < PEER_WAIT_HOURS:
            return "写しの Noesis の版が分かるまで待っています"
    return ""


# ---- 暇の判定 ----

def _in_night(at: datetime) -> bool:
    from noesis import settings

    try:
        start = int(settings.load()["llm"]["night_from"])
    except Exception:  # noqa: BLE001
        start = 21
    return at.hour >= start or at.hour < NIGHT_END_HOUR if start > NIGHT_END_HOUR else NIGHT_END_HOUR > at.hour >= start


def _leased_jobs() -> int:
    from sqlalchemy import func, select

    from noesis import db as news_db
    from noesis.db import Job

    with news_db.session() as db:
        return int(db.scalar(select(func.count()).where(Job.status == "leased", Job.lease_until > timeutil.utcnow_naive())) or 0)


def blockers(*, target: str = "", at: datetime | None = None) -> list[str]:
    """いま自動で入れられない理由（空なら暇）。安いものから順に調べる。"""
    from noesis import analysis, rest, service

    out: list[str] = []
    if updater._S["job"]["phase"] in _BUSY_PHASES or _lock_state["running"]:
        return ["更新の途中です"]
    if rest.active():
        out.append("お休みモードの間です")
    if time.monotonic() - _lock_state["last_activity"] < idle_minutes() * 60:
        out.append(f"画面の操作から {idle_minutes()} 分たっていません")
    if _in_night(at or rest.now()):
        out.append("夜の重い仕事の時間帯です")
    if service._running.locked():
        out.append("記事の取得の最中です")
    if analysis._running[0]:
        out.append("夜の分析・取り出しの最中です")
    if writer.get().status()["unsaved"]["inflight"]:
        out.append("まとめ書きの最中です")
    reason = sync_blocker(target=target)
    if reason:
        out.append(reason)
    if not out:      # DB を読むのは、ほかが全部空いているときだけ
        try:
            if _leased_jobs():
                out.append("ControlDeck が借りている仕事があります")
        except Exception:  # noqa: BLE001 - 読めなければ待つ（入れる側に倒さない）
            logger.exception("仕事の列を読めませんでした")
            out.append("仕事の状態を確かめられません")
    return out


# ---- Linux（git の checkout） ----

def repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _which(name: str) -> str | None:
    extra = os.pathsep.join(str(Path.home() / d) for d in (".local/bin", ".nvm/current/bin", ".volta/bin"))
    return shutil.which(name, path=os.environ.get("PATH", "/usr/bin:/bin") + os.pathsep + extra)


def _git(root: Path, *args: str) -> tuple[int, str]:
    exe = _which("git")
    if exe is None:
        return 127, "git が見つかりません"
    return proc.run_allowed([exe, *args], root, env=_tool_env(), timeout=120 if args[0] != "fetch" else 300)


def _tool_env() -> dict:
    return {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(Path.home()), "LANG": "C.UTF-8", "GIT_TERMINAL_PROMPT": "0", "npm_config_offline": "true",
            "npm_config_audit": "false", "npm_config_fund": "false", "XDG_RUNTIME_DIR": os.environ.get("XDG_RUNTIME_DIR", "")}


def linux_skip_reason(root: Path | None = None) -> str:
    """自動で入れてはいけない理由（空なら入れてよい）。開発中の手元を壊さない。"""
    root = root or repo_root()
    if not (root / ".git").exists():
        return "git の checkout ではありません"
    rc, out = _git(root, "status", "--porcelain")
    if rc != 0:
        return "git の状態を読めません"
    if out.strip():
        return "手元に変更があるので自動更新しない"
    if _git(root, "symbolic-ref", "-q", "HEAD")[0] == 0:
        return "作業ブランチにいるので自動更新しない（タグで detach したときだけ）"
    rc, out = _git(root, "branch", "-r", "--contains", "HEAD")
    if rc != 0 or not out.strip():
        if _git(root, "describe", "--exact-match", "--tags", "HEAD")[0] != 0:
            return "push していないコミットがあるので自動更新しない"
    return ""


def _lock_blob(root: Path, rev: str) -> str:
    """frontend の部品の指紋。package-lock.json から自分の版の数字（version）を除いて比べる。
    lock をそのまま比べると、版を上げるたびに「部品が変わった」になり、Linux の自動更新が一度も進まなかった（0.2.7 で止まっていた・2026-12-02）。"""
    rc, out = _git(root, "show", f"{rev}:frontend/package-lock.json")
    if rc != 0:
        return ""
    try:
        lock = json.loads(out)
    except ValueError:
        return out
    lock.pop("version", None)
    root_pkg = (lock.get("packages") or {}).get("")
    if isinstance(root_pkg, dict):
        root_pkg.pop("version", None)
    return json.dumps(lock, sort_keys=True)


def _deps(root: Path, rev: str) -> list | None:
    rc, out = _git(root, "show", f"{rev}:backend/pyproject.toml")
    if rc != 0:
        return None
    try:
        return sorted(tomllib.loads(out).get("project", {}).get("dependencies", []))
    except tomllib.TOMLDecodeError:
        return None


def _python(root: Path) -> str:
    venv = root / ".venv" / "bin" / "python"
    return str(venv) if venv.exists() else sys.executable


def linux_update(release: dict, root: Path | None = None) -> dict:
    """Linux の手順（スレッドで流す）。{"ok", "message", "started"}。started = 見張りを起こした（結果は auto-update の結果ファイルに出る）。"""
    root = root or repo_root()
    tag, version = str(release.get("tag") or ""), release["version"]
    if not _TAG.match(tag) or tag.lstrip("v") != version:
        return {"ok": False, "message": "Release のタグの形が正しくありません", "started": False, "hold": False}
    skip = linux_skip_reason(root)
    if skip:
        return {"ok": False, "message": skip, "started": False, "hold": False}
    npm = _which("npm")
    if npm is None:
        return {"ok": False, "message": "npm が見つかりません。手で更新してください", "started": False, "hold": False}
    rc, prev = _git(root, "rev-parse", "HEAD")
    prev = prev.strip()
    if rc != 0 or not _COMMIT.match(prev):
        return {"ok": False, "message": "今の commit を読めません", "started": False, "hold": False}
    rc, out = _git(root, "fetch", "--tags", "--quiet", "origin")
    if rc != 0:
        return {"ok": False, "message": "git fetch に失敗しました（次の回に試します）", "started": False, "hold": False}
    rc, out = _git(root, "rev-parse", "--verify", f"refs/tags/{tag}^{{commit}}")
    if rc != 0 or not _COMMIT.match(out.strip()):
        return {"ok": False, "message": f"タグ {tag} が見つかりません（次の回に試します）", "started": False, "hold": False}
    new = out.strip()
    cur_lock, new_lock = _lock_blob(root, prev), _lock_blob(root, new)
    if cur_lock != new_lock or _deps(root, prev) != _deps(root, new):
        return {"ok": False, "message": f"{version} は部品（npm・pip）が変わるので、手で ./hub.sh setup と npm ci --offline が要ります", "started": False, "hold": True}
    py = _python(root)
    steps: list[tuple[str, list[str], Path]] = [("pip", [py, "-m", "pip", "install", "-e", "backend", "--no-deps", "--no-build-isolation", "--no-index"], root),
                                                 ("build", [npm, "run", "build"], root / "frontend")]
    _attempt(version)
    rc, out = _git(root, "checkout", "--detach", new)
    failed = f"git checkout に失敗しました: {out.strip()[-200:]}" if rc != 0 else ""
    if not failed:
        for name, cmd, cwd in steps:
            rc, out = proc.run_allowed(cmd, cwd, env=_tool_env(), timeout=STEP_TIMEOUT)
            if rc != 0:
                failed = f"{name} に失敗しました: {out.strip()[-200:]}"
                break
    if failed:
        _git(root, "checkout", "--detach", prev)      # 手元を元へ（サーバーは動いたまま。再起動しない）
        for _, cmd, cwd in steps:
            proc.run_allowed(cmd, cwd, env=_tool_env(), timeout=STEP_TIMEOUT)
        return {"ok": False, "message": failed, "started": False, "hold": True}
    writer.flush("update")      # メモリの記事を書き切ってから入れ替える
    result = data_dir() / "updates" / "linux-last.json"
    _save_state({"pending": {"kind": "linux", "from": updater.current_version(), "to": version, "at": _now_iso(), "prev": prev}})
    (data_dir() / "updates").mkdir(parents=True, exist_ok=True, mode=0o700)
    result.unlink(missing_ok=True)
    unit = f"--unit=noesis-autoupdate-{int(time.time())}"
    cmd = ["systemd-run", "--user", "--collect", "--quiet", unit, f"--setenv=PATH={os.environ.get('PATH', '/usr/bin:/bin')}", "--setenv=npm_config_offline=true",
           "/bin/sh", "-c", proc.LINUX_WATCH_SCRIPT, "sh", str(root), prev, version, updater._health_url(), str(result), py, npm, str(updater.HEALTH_WAIT), updater.current_version()]
    rc, out = proc.run_allowed(cmd, root, env=_tool_env(), timeout=60)
    if rc != 0:      # 見張りを起こせなかった: サーバーは動いたまま。手元は新しい版になっているので、元へ戻す
        _git(root, "checkout", "--detach", prev)
        for _, c, cwd in steps:
            proc.run_allowed(c, cwd, env=_tool_env(), timeout=STEP_TIMEOUT)
        _save_state({"pending": None})
        return {"ok": False, "message": f"再起動の見張りを起こせませんでした: {out.strip()[-200:]}", "started": False, "hold": True}
    return {"ok": True, "message": f"{version} を入れて再起動します", "started": True, "hold": False}


# ---- 結果の読み取り（入れ替えのあと、新しいサーバーが） ----

def _pending_result(pending: dict) -> dict | None:
    """見張り・インストーラーが書いた結果（at が入れ始めより後のもの）。"""
    name = "linux-last.json" if pending.get("kind") == "linux" else "last.json"
    try:
        raw = json.loads((data_dir() / "updates" / name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict) or raw.get("to") != pending.get("to") or not isinstance(raw.get("rc"), int) or str(raw.get("at", "")) < str(pending.get("at", "")):
        return None
    return raw


def reconcile() -> str:
    """入れている最中の印があれば、結果を見て決着をつける。戻り値 = "" なし・"ok"・"held"・"waiting"。"""
    pending = read_state().get("pending")
    if not isinstance(pending, dict) or not pending.get("to"):
        return ""
    to, cur = pending["to"], updater.current_version()
    if cur == to:
        _save_state({"pending": None, "last_auto": {"version": to, "from": pending.get("from", ""), "ok": True, "at": _now_iso()}})
        logger.warning("自動更新を終えました: %s → %s", pending.get("from", ""), to)
        return "ok"
    res = _pending_result(pending)
    if res is not None:
        if res["rc"] == updater.HEALTH_FAILED_RC:
            hold(to, f"{to} を入れましたが起動を確かめられなかったので、前の版（{pending.get('from', '')}）に戻しました")
        else:
            hold(to, f"{to} を入れられませんでした（終了コード {res['rc']}）。前の版（{cur}）で動いています")
        _save_state({"last_auto": {"version": to, "from": pending.get("from", ""), "ok": False, "at": _now_iso()}})
        return "held"
    try:
        age = (datetime.fromisoformat(str(pending.get("at", "")).replace("Z", "+00:00")) - datetime.fromisoformat(_now_iso().replace("Z", "+00:00"))).total_seconds() * -1
    except ValueError:
        age = PENDING_STALE_SECONDS + 1
    if age > PENDING_STALE_SECONDS:
        hold(to, f"{to} を入れ始めましたが、結果を確かめられませんでした。前の版（{cur}）で動いています")
        _save_state({"last_auto": {"version": to, "from": pending.get("from", ""), "ok": False, "at": _now_iso()}})
        return "held"
    return "waiting"


# ---- 1 回の判断 ----

async def tick() -> dict:
    """暇なら、確認ずみの新しい版を自動で入れる。戻り値 = {"state": off|nothing|held|tried|waiting|started|failed, ...}（試験・診断用）。"""
    _lock_state["tick_at"] = _now_iso()
    done = await asyncio.to_thread(reconcile)
    if done == "waiting":
        return {"state": "waiting", "reasons": ["入れ替えの結果を待っています"]}
    if not enabled():
        _lock_state["waiting"] = []
        return {"state": "off"}
    target = updater.latest(prerelease=False)      # 自動は正式版だけ（試験版は手動の「更新する」）
    if target is None:
        _lock_state["waiting"] = []
        return {"state": "nothing"}
    version = target["version"]
    h = held()
    if h is not None and h["version"] == version:
        return {"state": "held", "version": version}
    if version in read_state().get("attempted", {}):
        return {"state": "tried", "version": version}
    mode = updater.install_mode()
    if mode == "linux":
        reason = await asyncio.to_thread(_cached_linux_skip)
        if reason:
            return {"state": "skipped", "reason": reason}
    reasons = await asyncio.to_thread(blockers, target=version)
    _lock_state["waiting"] = reasons
    if reasons:
        return {"state": "waiting", "reasons": reasons}
    _lock_state["running"] = True
    try:
        if mode == "linux":
            res = await asyncio.to_thread(linux_update, target)
            if res["hold"]:
                hold(version, res["message"])
            if not res["ok"]:
                logger.warning("Linux の自動更新: %s", res["message"])
                return {"state": "failed", "message": res["message"]}
            return {"state": "started", "version": version}
        # QPKG: 取得・検査・入れ替え（前の版が手元にあれば、起動を確かめられないとき自分で戻る）
        _attempt(version)
        updater.start_update(version, auto=True)
        _save_state({"pending": {"kind": "qpkg", "from": updater.current_version(), "to": version, "at": _now_iso()}})
        task = updater._S.get("task")
        if task is not None:
            await task
        job = updater._S["job"]
        if job["phase"] == "error":      # 取得・署名・検査で落ちた（入れていない）。同じ版を繰り返さない
            hold(version, job["message"])
            return {"state": "failed", "message": job["message"]}
        return {"state": "started", "version": version}
    except updater.UpdateError as exc:
        hold(version, str(exc))
        return {"state": "failed", "message": str(exc)}
    finally:
        _lock_state["running"] = False


def _cached_linux_skip() -> str:
    """git を呼ぶので、1 分は覚える。"""
    if time.monotonic() - _lock_state["linux_skip_at"] > 60 or not _lock_state["linux_skip_at"]:
        _lock_state.update(linux_skip=linux_skip_reason(), linux_skip_at=time.monotonic())
    return _lock_state["linux_skip"]


async def loop() -> None:
    """起動の少しあとから 5 分ごとに tick する。失敗してもアプリは落とさない。"""
    await asyncio.sleep(FIRST_TICK_DELAY)
    while True:
        try:
            await tick()
        except Exception:  # noqa: BLE001
            logger.exception("自動更新の判断に失敗しました")
        await asyncio.sleep(TICK_SECONDS)


# ---- 状態（画面・診断） ----

def public() -> dict:
    st = read_state()
    h = held()
    out = {"enabled": enabled(), "idle_minutes": idle_minutes(), "held": h, "last_auto": st.get("last_auto"), "waiting": list(_lock_state["waiting"]),
           "tick_at": _lock_state["tick_at"], "attempted": sorted(st.get("attempted", {})), "pending": bool(st.get("pending")), "mode": updater.install_mode()}
    out["linux_skip"] = _lock_state["linux_skip"] if updater.install_mode() == "linux" else ""
    return out
