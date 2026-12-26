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
from datetime import datetime, timezone
from pathlib import Path

from noesis import proc, rest, timeutil, updater, writer
from noesis.config import data_dir

logger = logging.getLogger("noesis.autoupdate")

TICK_SECONDS = 300                    # 暇かどうかを確かめる間隔（新しい版があるときだけ中身を調べる）
FIRST_TICK_DELAY = 180
DEFAULT_IDLE_MINUTES = 10
IDLE_RANGE = (1, 240)
NIGHT_END_HOUR = 6                    # 夜の重い仕事の時間帯は、設定の night_from 時からこの時まで
PENDING_STALE_SECONDS = 30 * 60       # 入れ始めてから、この時間たっても結果が分からなければ保留にする
PEER_STALE_HOURS = 3                  # 相手からこの時間より長く届いていなければ、覚えている相手の版を当てにしない（版は 1 時間に 1 回だけ書くので、それより十分長く）
PEER_WAIT_HOURS = 1                   # 正本は、写しが新しい版になるのをこの時間まで待つ（届かないときは入れる）
STEP_TIMEOUT = 900
DEFAULT_QUIET_AFTER_MINUTES = 60      # 新しい版を見つけてから、この分たっても入れられないときは「窓」を作る（設定 quiet_after_minutes・エキスパート。開発中は短く・落ち着いたら 360 など）
QUIET_RANGE = (10, 4320)              # 分。旧設定 quiet_after_hours（時間）があれば 60 倍して読み替える
DEFAULT_WINDOW_GAP_MINUTES = 60       # 前の窓から最低この分あける（設定 window_gap_minutes）
WINDOW_GAP_RANGE = (10, 4320)
WINDOW_MAX_SECONDS = 15 * 60          # 窓は最大 15 分。途中の処理が終わるのを待つ（借りている仕事は期限で戻る・返却を待つ。延長はさせない）
# 窓は「版ごとに 1 回」＋前の窓から window_gap_minutes 以上（開発中は 1 日に何度も Release するため。同じ版では 15 分で入れられずに閉じても次の窓は開けない）
STALL_HOURS = 48                      # これだけ入らないときだけ、診断の要対応に出す
_TAG = re.compile(r"^v\d{1,6}\.\d{1,6}\.\d{1,6}$")      # Linux で追う Release のタグ（正式版だけ。試験版の追い方は手動）
_COMMIT = re.compile(r"^[0-9a-f]{40}$")
_BUSY_PHASES = ("downloading", "verifying", "flushing", "installing")

_lock_state: dict = {"last_activity": time.monotonic(), "waiting": [], "tick_at": "", "linux_skip": "", "linux_skip_at": 0.0, "running": False}
# 見送りの数え（メモリだけ・読み書き最小）と窓の状態。skips = 理由 → 回数（版が変わったら数え直す）・found = 版 → 見つけた時刻（epoch）・open = 窓が開いている・since = 開いた monotonic
_win: dict = {"skips": {}, "ticks": 0, "version": "", "found": {}, "open": False, "since": 0.0, "last_close": None}

_now_iso = timeutil.now_iso


def reset() -> None:
    """試験の後始末。"""
    _lock_state.update(last_activity=time.monotonic(), waiting=[], tick_at="", linux_skip="", linux_skip_at=0.0, running=False)
    _win.update(skips={}, ticks=0, version="", found={}, open=False, since=0.0, last_close=None)
    rest.set_update_window(False)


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


def _int_setting(key: str, default: int, rng: tuple[int, int]) -> int:
    try:
        value = int(updater.read_settings().get(key, default))
    except (TypeError, ValueError):
        value = default
    return min(rng[1], max(rng[0], value))


def quiet_after_minutes() -> int:
    st = updater.read_settings()
    if "quiet_after_minutes" not in st and "quiet_after_hours" in st:      # 互換: 旧設定（時間）
        try:
            return min(QUIET_RANGE[1], max(QUIET_RANGE[0], int(st["quiet_after_hours"]) * 60))
        except (TypeError, ValueError):
            pass
    return _int_setting("quiet_after_minutes", DEFAULT_QUIET_AFTER_MINUTES, QUIET_RANGE)


def window_gap_minutes() -> int:
    return _int_setting("window_gap_minutes", DEFAULT_WINDOW_GAP_MINUTES, WINDOW_GAP_RANGE)


def save_settings(*, enabled_: bool | None = None, idle: int | None = None, quiet_after: int | None = None,
                  window_gap: int | None = None, check_minutes: int | None = None) -> dict:
    patch: dict = {}
    if quiet_after is not None:
        patch["quiet_after_minutes"] = min(QUIET_RANGE[1], max(QUIET_RANGE[0], int(quiet_after)))
    if window_gap is not None:
        patch["window_gap_minutes"] = min(WINDOW_GAP_RANGE[1], max(WINDOW_GAP_RANGE[0], int(window_gap)))
    if check_minutes is not None:
        patch["check_minutes"] = min(updater.CHECK_RANGE[1], max(updater.CHECK_RANGE[0], int(check_minutes)))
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
        if pv is not None and silent is not None and silent >= PEER_STALE_HOURS:
            return ""      # 同期が切れている。古い版を覚えたまま待つと、二度と入らない（2026-12-24・両方が正本になった 2 台で起きた）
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


def blockers(*, target: str = "", at: datetime | None = None, window: bool = False) -> list[str]:
    """いま自動で入れられない理由（空なら暇）。安いものから順に調べる。window = 窓が開いている間（夜の時間帯は守らない。お休みモード・画面の操作中・同期の都合は窓でも守る）。"""
    from noesis import analysis, rest, service

    out: list[str] = []
    if updater._S["job"]["phase"] in _BUSY_PHASES or _lock_state["running"]:
        return ["更新の途中です"]
    if rest.active():
        out.append("ディスクを休ませる時間の間です")
    if time.monotonic() - _lock_state["last_activity"] < idle_minutes() * 60:
        out.append(f"画面の操作から {idle_minutes()} 分たっていません")
    if not window and _in_night(at or rest.now()):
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
                out.append("AONEXIS が借りている仕事があります")
        except Exception:  # noqa: BLE001 - 読めなければ待つ（入れる側に倒さない）
            logger.exception("仕事の列を読めませんでした")
            out.append("仕事の状態を確かめられません")
    return out


# ---- 見送りの数え・更新の窓 ----
# 原因（2026-12-14 利用者「QNAP の Noesis が毎回自動でアップデートされない」）: 暇の判定は 5 分ごとの「いま」の瞬間の値で、全部が同時に空かないと入れない。
# QNAP（正本）は 1 日中ニュースを取得し（記事の取得の最中）・ControlDeck が仕事を借り続け（借りている仕事）・講座の文書の送り込みでまとめ書きが続き、
# 5 分の瞬間にほとんど空かない（PC の写しは自分で取得しないので入る）。そこで、見つけてから quiet_after_minutes たっても入れられなければ、
# Noesis が自分で「窓」を作る: 新しい取得の回・分析・仕事の貸し出しを止めて（rest.set_update_window）途中の処理が終わるのを最大 15 分待ち、入れる。
# 送り込み（ControlDeck からの書き込み）の受け付けは止めない（止めるとデータが落ちる）。窓の入りでまとめ書きを flush する。窓は版ごとに 1 回（前の窓から window_gap_minutes 以上）。

_REASON_NORM = re.compile(r"[（(].*?[）)]|\d+ ?分")


def _reason_key(reason: str) -> str:
    return _REASON_NORM.sub("", reason).strip()


def _record_skips(version: str, reasons: list[str]) -> None:
    if _win["version"] != version:
        _win.update(version=version, skips={}, ticks=0)
    _win["ticks"] += 1
    for r in reasons:
        k = _reason_key(r)
        _win["skips"][k] = _win["skips"].get(k, 0) + 1


def _published_epoch(target: dict) -> float | None:
    try:
        return datetime.fromisoformat(str(target.get("published_at") or "").replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def found_at(target: dict) -> float:
    """新しい版を見つけた時刻（epoch）。Release の公開時刻（再起動で消えない）・無ければこの機械が最初に見た時刻。"""
    version = target["version"]
    first = _win["found"].setdefault(version, time.time())
    pub = _published_epoch(target)
    return min(first, pub) if pub else first


def _last_window_epoch() -> float:
    try:
        return datetime.fromisoformat(str(read_state().get("window_at") or "").replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def window_open() -> bool:
    return bool(_win["open"])


def window_done(version: str) -> bool:
    """この版では、もう窓を開けた（版ごとに 1 回）。"""
    st = read_state()
    return version in (st.get("window_versions") or []) or (st.get("window_for") == version and bool(st.get("window_at")))


def next_window_epoch(target: dict) -> float:
    """次に窓を開けられる最も早い時刻（epoch）。この版で開け済みなら無限（inf）。"""
    if window_done(target["version"]):
        return float("inf")
    return max(found_at(target) + quiet_after_minutes() * 60, _last_window_epoch() + window_gap_minutes() * 60)


def _open_window(version: str) -> None:
    _win.update(open=True, since=time.monotonic())
    rest.set_update_window(True)
    try:
        done = [*(read_state().get("window_versions") or []), version][-10:]
        _save_state({"window_at": _now_iso(), "window_for": version, "window_versions": done})      # 事が起きたときだけ書く（窓を開けたとき）
    except Exception:  # noqa: BLE001
        logger.exception("窓の記録を書けませんでした")
    logger.warning("自動更新の窓を開きました: %s（新しい取得・分析・仕事の貸し出しを止め、途中の処理が終わるのを最大 %d 分待ちます）", version, WINDOW_MAX_SECONDS // 60)


def _close_window(reason: str) -> None:
    if not _win["open"]:
        return
    _win.update(open=False, since=0.0, last_close={"at": _now_iso(), "reason": reason})
    rest.set_update_window(False)
    logger.warning("自動更新の窓を閉じました（%s）", reason)


def _window_step(target: dict) -> bool:
    """窓の開け閉めを判断する（tick から 1 回）。戻り値 = 新しく開けた。"""
    if _win["open"]:
        if time.monotonic() - _win["since"] >= WINDOW_MAX_SECONDS:
            _close_window("15 分たっても入れられませんでした")
        return False
    if rest.active() or time.time() < next_window_epoch(target):
        return False
    _open_window(target["version"])
    return True


def stalled(target: dict | None) -> dict | None:
    """新しい版が入っていないときの 1 行の元（画面・診断）。"""
    if target is None or not enabled():
        return None
    hours = max(0.0, (time.time() - found_at(target)) / 3600)
    top = sorted(_win["skips"].items(), key=lambda kv: -kv[1])[:3] if _win["version"] == target["version"] else []
    nxt = next_window_epoch(target)
    nxt_iso = "" if nxt == float("inf") else datetime.fromtimestamp(nxt, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    reasons = "・".join(f"{k}（{n} 回）" for k, n in top) or "理由はまだ数えていません"
    nxt_txt = "窓を開いています" if _win["open"] else ("この版の窓は開け済みです（次の版まで開けません）" if nxt == float("inf") else "次の確認で窓を開きます" if nxt <= time.time() else f"次の窓は {datetime.fromtimestamp(nxt).strftime('%m/%d %H:%M')} 以降")
    line = f"新しい版 {target['version']} が {int(hours)} 時間入っていません。主な理由: {reasons}。{nxt_txt}"
    return {"version": target["version"], "hours": round(hours, 1), "reasons": [{"reason": k, "count": n} for k, n in top], "ticks": _win["ticks"],
            "window_open": bool(_win["open"]), "next_window_at": nxt_iso, "line": line, "alert": hours >= STALL_HOURS}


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
    """1 回の判断（窓の後始末つき）。窓が開いている間は「待っている」以外の結果になったら（入れた・失敗・版が消えた）窓を閉じる。"""
    try:
        res = await _tick()
    except BaseException:
        _close_window("エラー")
        raise
    if res.get("state") != "waiting" or res.get("reasons") == ["入れ替えの結果を待っています"]:
        _close_window(f"結果: {res.get('state')}")
    return res


async def _tick() -> dict:
    """暇なら、確認ずみの新しい版を自動で入れる。戻り値 = {"state": off|nothing|held|tried|waiting|started|failed, ...}（試験・診断用）。"""
    _lock_state["tick_at"] = _now_iso()
    done = await asyncio.to_thread(reconcile)
    if done == "waiting":
        return {"state": "waiting", "reasons": ["入れ替えの結果を待っています"]}
    if done == "held" and updater._S["job"]["phase"] == "installing":      # 手で始めた更新の見張りが結果を残さず終わった。画面を待たせ続けない
        updater._fail((held() or {}).get("reason") or "更新の結果を確かめられませんでした")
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
    reasons = await asyncio.to_thread(blockers, target=version, window=_win["open"])
    _lock_state["waiting"] = reasons
    if reasons:
        _record_skips(version, reasons)
        if await asyncio.to_thread(_window_step, target):      # 見つけてから長くたつのに入れられない: 窓を作る（入りでまとめ書きを書き切る）
            await asyncio.to_thread(writer.flush, "update-window")
        elif not _win["open"]:
            return {"state": "waiting", "reasons": reasons}
        reasons = await asyncio.to_thread(blockers, target=version, window=_win["open"])
        _lock_state["waiting"] = reasons
        if reasons:
            return {"state": "waiting", "reasons": reasons, "window": _win["open"]}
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


def manual_blocker() -> str:
    """Linux の「更新する」を断る理由（空なら入れてよい）。暇や夜は見ない（人が押した）。データを壊しうるものだけ。"""
    if _lock_state["running"]:
        return "いま自動更新の途中です"
    if peer_info().get("switching"):
        return "同期の切り替え・取り込みの最中です。終わってからにしてください"
    return ""


def linux_manual(release: dict) -> dict:
    """「更新する」（Linux）。自動更新と同じ linux_update を通す。落ちたら自動でも入れ直さないように保留にする。"""
    _lock_state["running"] = True
    try:
        res = linux_update(release)
        if res["hold"]:
            hold(release["version"], res["message"])
        return res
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
           "tick_at": _lock_state["tick_at"], "attempted": sorted(st.get("attempted", {})), "pending": bool(st.get("pending")), "mode": updater.install_mode(), "quiet_after_minutes": quiet_after_minutes(), "window_gap_minutes": window_gap_minutes(), "check_minutes": updater.check_minutes(), "window_open": bool(_win["open"]), "window_last": _win["last_close"]}
    out["stalled"] = stalled(updater.latest(prerelease=False))
    out["linux_skip"] = _lock_state["linux_skip"] if updater.install_mode() == "linux" else ""
    return out
