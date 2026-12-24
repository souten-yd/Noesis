"""自動更新の試験（docs/UPDATE.md「自動更新」）。

目的: 暇なときだけ入れる・同じ版は 1 回・失敗は戻して保留（自動で入れ直さない）・Linux の git の手順の呼ばれ方・手元に変更があれば何もしない・後戻りしない・
正本と写しの順番、を壊さないこと。外への通信・pip・npm・systemctl は偽物（git だけ一時のリポジトリで本物を使う）。
根拠: 2026-12-01 利用者「ControlDeck のように自動更新するようにして」「ユーザの負担を最小限にしつつ、堅牢性を保って」。
"""
from __future__ import annotations

import asyncio
import json
import subprocess
import time
from pathlib import Path

import pytest

from noesis import autoupdate, proc, rest, updater
from noesis.config import data_dir
from tests.conftest import ADMIN_NAME, ADMIN_PASSWORD

HDR = {"X-Requested-With": "Noesis"}
REAL_RUN = proc.run_allowed


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    updater.reset()
    autoupdate.reset()
    monkeypatch.delenv("NOESIS_INSTALL", raising=False)
    monkeypatch.setattr(updater, "current_version", lambda: "0.1.0")
    yield
    updater.reset()
    autoupdate.reset()


def release(version="0.1.1", pre=False):
    return {"version": version, "tag": "v" + version, "prerelease": pre, "notes": "", "url": "", "published_at": "", "assets": []}


def run(coro):
    return asyncio.run(coro)


def idle_everything(monkeypatch):
    """暇の条件を全部満たす状態にする。"""
    autoupdate._lock_state["last_activity"] = time.monotonic() - 3600
    monkeypatch.setattr(autoupdate, "_in_night", lambda at: False)
    monkeypatch.setattr(autoupdate, "_leased_jobs", lambda: 0)
    monkeypatch.setattr(autoupdate, "peer_info", lambda: {"role": "none", "switching": False, "peer_version": None, "peer_silent_hours": None})


# ---- 暇の判定 ----

def test_blockers_empty_when_idle(monkeypatch):
    idle_everything(monkeypatch)
    assert autoupdate.blockers() == []


def test_blockers_each_reason(monkeypatch):
    from noesis import analysis, service

    idle_everything(monkeypatch)
    autoupdate.touch()
    assert any("画面の操作" in r for r in autoupdate.blockers())
    idle_everything(monkeypatch)
    monkeypatch.setattr(autoupdate, "_in_night", lambda at: True)
    assert any("夜" in r for r in autoupdate.blockers())
    idle_everything(monkeypatch)
    monkeypatch.setattr(rest, "active", lambda: True)
    assert any("お休み" in r for r in autoupdate.blockers())
    monkeypatch.undo()
    idle_everything(monkeypatch)
    monkeypatch.setattr(updater, "current_version", lambda: "0.1.0")
    assert service._running.acquire(blocking=False)
    try:
        assert any("取得" in r for r in autoupdate.blockers())
    finally:
        service._running.release()
    analysis._running[0] = True
    try:
        assert any("分析" in r for r in autoupdate.blockers())
    finally:
        analysis._running[0] = False
    monkeypatch.setattr(autoupdate, "_leased_jobs", lambda: 2)
    assert any("ControlDeck" in r for r in autoupdate.blockers())
    monkeypatch.setattr(autoupdate, "_leased_jobs", lambda: 0)
    monkeypatch.setattr(autoupdate, "peer_info", lambda: {"role": "replica", "switching": True, "peer_version": None, "peer_silent_hours": None})
    assert any("同期" in r for r in autoupdate.blockers())


def test_night_window(monkeypatch):
    from datetime import datetime

    assert autoupdate._in_night(datetime(2026, 12, 1, 22, 0)) and autoupdate._in_night(datetime(2026, 12, 1, 3, 0))
    assert not autoupdate._in_night(datetime(2026, 12, 1, 7, 0)) and not autoupdate._in_night(datetime(2026, 12, 1, 14, 0))


def test_leased_jobs_reads_real_db():
    assert autoupdate._leased_jobs() == 0


def test_activity_counts_only_human_operations():
    c = autoupdate.counts_as_operation
    assert c("/api/v1/news/items", {}) is True
    assert c("/api/v1/health", {}) is False
    assert c("/api/v1/update", {}) is False
    assert c("/api/v1/news/items", {b"authorization": b"Bearer x"}) is False      # 機械どうしの通信
    assert c("/assets/x.js", {}) is False


def test_activity_middleware_touches():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()

    @app.get("/api/v1/x")
    def x():
        return {}

    app.add_middleware(autoupdate.ActivityMiddleware)
    autoupdate._lock_state["last_activity"] = 0.0
    TestClient(app).get("/api/v1/x")
    assert autoupdate._lock_state["last_activity"] > 0.0


# ---- 同期（写しが先・正本はあと） ----

def test_sync_blocker_replica_first():
    assert autoupdate.sync_blocker({"role": "replica", "switching": False}) == ""
    assert "切り替え" in autoupdate.sync_blocker({"role": "replica", "switching": True})
    assert "先に" in autoupdate.sync_blocker({"role": "primary", "switching": False, "peer_version": "0.1.0", "peer_silent_hours": 0}, target="0.1.1")
    assert autoupdate.sync_blocker({"role": "primary", "switching": False, "peer_version": "0.1.1", "peer_silent_hours": 0}, target="0.1.1") == ""
    assert autoupdate.sync_blocker({"role": "primary", "switching": False, "peer_version": None, "peer_silent_hours": 5}, target="0.1.1") == ""      # 1 時間以上届かない
    assert autoupdate.sync_blocker({"role": "primary", "switching": False, "peer_version": None, "peer_silent_hours": 0.2}, target="0.1.1") != ""
    assert autoupdate.sync_blocker({"role": "none"}, target="0.1.1") == ""


def test_sync_blocker_forgets_a_peer_that_went_silent():
    """目的: 同期が切れた相手の古い版を覚えたまま、いつまでも待たない。根拠: 2026-12-24、2 台とも正本になり、更新済みの相手を 4 日前の版だと思って待ち続けた。"""
    info = {"role": "primary", "switching": False, "peer_version": "0.1.0"}
    assert autoupdate.sync_blocker({**info, "peer_silent_hours": autoupdate.PEER_STALE_HOURS}, target="0.1.1") == ""
    assert "先に" in autoupdate.sync_blocker({**info, "peer_silent_hours": 1.5}, target="0.1.1")      # 1 時間に 1 回しか書かないので、少しの間は待つ


# ---- 1 回の判断（QPKG） ----

def qpkg_ready(monkeypatch):
    monkeypatch.setenv("NOESIS_INSTALL", "qpkg-sim")
    idle_everything(monkeypatch)
    updater._S["releases"] = [release()]
    monkeypatch.setattr(updater, "latest", lambda releases=None, *, prerelease=None: release())
    calls = []

    def fake_start(version, *, auto=False):
        calls.append((version, auto))
        updater._S["task"] = None
        return {}

    monkeypatch.setattr(updater, "start_update", fake_start)
    return calls


def test_tick_installs_when_idle_once_per_version(monkeypatch):
    calls = qpkg_ready(monkeypatch)
    assert run(autoupdate.tick())["state"] == "started"
    assert calls == [("0.1.1", True)]
    st = autoupdate.read_state()
    assert "0.1.1" in st["attempted"] and st["pending"]["to"] == "0.1.1"
    monkeypatch.setattr(updater, "current_version", lambda: "0.1.0")
    st2 = run(autoupdate.tick())
    assert st2["state"] in ("waiting", "tried")      # 入れ替えの結果待ち。2 回目は入れない
    autoupdate._save_state({"pending": None})
    assert run(autoupdate.tick())["state"] == "tried"
    assert calls == [("0.1.1", True)]


def test_tick_waits_when_busy_and_off(monkeypatch):
    calls = qpkg_ready(monkeypatch)
    autoupdate.touch()
    r = run(autoupdate.tick())
    assert r["state"] == "waiting" and calls == []
    assert autoupdate.public()["waiting"]
    idle_everything(monkeypatch)
    autoupdate.save_settings(enabled_=False)
    assert run(autoupdate.tick())["state"] == "off" and calls == []
    assert autoupdate.public()["enabled"] is False


def test_tick_skips_prerelease_and_nothing(monkeypatch):
    monkeypatch.setenv("NOESIS_INSTALL", "qpkg-sim")
    idle_everything(monkeypatch)
    updater._S["releases"] = [release("0.2.0-rc1", pre=True)]
    assert run(autoupdate.tick())["state"] == "nothing"


def test_held_version_is_not_retried_but_newer_is(monkeypatch):
    calls = qpkg_ready(monkeypatch)
    autoupdate.hold("0.1.1", "起動を確かめられず戻した")
    assert run(autoupdate.tick())["state"] == "held" and calls == []
    assert autoupdate.held()["version"] == "0.1.1"
    monkeypatch.setattr(updater, "latest", lambda releases=None, *, prerelease=None: release("0.1.2"))
    assert run(autoupdate.tick())["state"] == "started" and calls == [("0.1.2", True)]
    monkeypatch.setattr(updater, "current_version", lambda: "0.1.1")      # 手動で追いついたら保留は済んだもの
    assert autoupdate.held() is None


def test_tick_verification_failure_holds(monkeypatch):
    qpkg_ready(monkeypatch)

    def bad(version, *, auto=False):
        updater._S["task"] = None
        updater._S["job"] = {**updater._idle(), "phase": "error", "message": "署名が正しくありません。入れません"}
        return {}

    monkeypatch.setattr(updater, "start_update", bad)
    r = run(autoupdate.tick())
    assert r["state"] == "failed" and autoupdate.held()["version"] == "0.1.1"


# ---- 入れ替えのあとの決着 ----

def write_last(rc, to="0.1.1", at="2999-01-01T00:00:00Z", name="last.json", kind="update"):
    d = data_dir() / "updates"
    d.mkdir(parents=True, exist_ok=True)
    (d / name).write_text(json.dumps({"kind": kind, "from": "0.1.0", "to": to, "rc": rc, "at": at}))


def test_reconcile_success_when_version_reached(monkeypatch):
    autoupdate._save_state({"pending": {"kind": "qpkg", "from": "0.1.0", "to": "0.1.1", "at": "2026-12-01T00:00:00Z"}})
    monkeypatch.setattr(updater, "current_version", lambda: "0.1.1")
    assert autoupdate.reconcile() == "ok"
    st = autoupdate.read_state()
    assert st["pending"] is None and st["last_auto"]["ok"] is True and autoupdate.held() is None


def test_reconcile_health_failure_holds_and_reports(monkeypatch):
    autoupdate._save_state({"pending": {"kind": "qpkg", "from": "0.1.0", "to": "0.1.1", "at": "2026-12-01T00:00:00Z"}})
    write_last(updater.HEALTH_FAILED_RC)
    assert autoupdate.reconcile() == "held"
    h = autoupdate.held()
    assert h["version"] == "0.1.1" and "戻しました" in h["reason"]
    assert updater.last_result()["message"].startswith("0.1.1 に更新しましたが")


def test_reconcile_installer_failure_and_stale(monkeypatch):
    autoupdate._save_state({"pending": {"kind": "qpkg", "from": "0.1.0", "to": "0.1.1", "at": "2026-12-01T00:00:00Z"}})
    write_last(1)
    assert autoupdate.reconcile() == "held"
    autoupdate._save_state({"held": None, "pending": {"kind": "qpkg", "from": "0.1.0", "to": "0.1.2", "at": "2020-01-01T00:00:00Z"}})
    assert autoupdate.reconcile() == "held" and autoupdate.held()["version"] == "0.1.2"


def test_reconcile_waits_for_fresh_pending():
    autoupdate._save_state({"pending": {"kind": "qpkg", "from": "0.1.0", "to": "0.1.1", "at": updater._now_iso()}})
    assert autoupdate.reconcile() == "waiting"


def test_launch_passes_safety_net(monkeypatch):
    monkeypatch.setenv("NOESIS_INSTALL", "qpkg-sim")
    d = updater.updates_dir()
    d.mkdir(parents=True)
    new, old = d / "Noesis_0.1.1_x86_64.qpkg", d / "Noesis_0.1.0_x86_64.qpkg"
    new.write_bytes(b"n")
    old.write_bytes(b"o")
    seen = []
    monkeypatch.setattr(updater, "_spawn", lambda cmd, env, cwd: seen.append(cmd))
    updater._launch(new, "update", "0.1.0", "0.1.1", safety_net=old)
    cmd = seen[0]
    assert cmd[11] == str(old.resolve()) and cmd[12].endswith("/api/v1/health") and cmd[13] == str(updater.HEALTH_WAIT)
    updater._launch(new, "update", "0.1.0", "0.1.1")
    assert seen[1][11] == "" and seen[1][12] == ""
    with pytest.raises(updater.UpdateError):
        updater._launch(new, "update", "0.1.0", "0.1.1", safety_net=Path("/etc/passwd"))


def test_installer_script_rolls_back_on_failed_health(tmp_path):
    """台本そのものの確かめ: 新しい版が health に出なければ前の版を入れ直し、rc=90 を書く。出れば rc はそのまま。"""
    root = tmp_path / "root"
    root.mkdir()
    (root / "Noesis.sh").write_text("#!/bin/sh\nexit 0\n")
    (root / "Noesis.sh").chmod(0o755)
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    curl = bin_ / "curl"
    curl.write_text('#!/bin/sh\nv=$(cat %s/ver)\necho "{\\"status\\":\\"ok\\",\\"version\\":\\"$v\\"}"\n' % tmp_path)
    curl.chmod(0o755)
    (tmp_path / "new.qpkg").write_text("echo new >> %s/log; echo 0.1.0 > %s/ver\nexit 10\n" % (tmp_path, tmp_path))      # 入れたのに版が上がらない（起動しない版の模擬）
    (tmp_path / "old.qpkg").write_text("echo old >> %s/log; echo 0.1.0 > %s/ver\nexit 10\n" % (tmp_path, tmp_path))
    env = {"PATH": f"{bin_}:/usr/bin:/bin"}

    def go(ver_after):
        (tmp_path / "log").write_text("")
        (tmp_path / "new.qpkg").write_text("echo new >> %s/log; echo %s > %s/ver\nexit 10\n" % (tmp_path, ver_after, tmp_path))
        subprocess.run(["/bin/sh", "-c", proc.INSTALLER_SCRIPT, "sh", str(tmp_path / "new.qpkg"), str(tmp_path / "i.log"), str(tmp_path / "last.json"), "update", "0.1.0", "0.1.1", str(root),
                        str(tmp_path / "old.qpkg"), "http://127.0.0.1:1/api/v1/health", "3"], env=env, check=True, timeout=60)
        return (tmp_path / "log").read_text().split(), json.loads((tmp_path / "last.json").read_text())

    log, last = go("0.1.0")
    assert log == ["new", "old"] and last["rc"] == 90
    log, last = go("0.1.1")
    assert log == ["new"] and last["rc"] == 10


# ---- 決まった命令の形 ----

def test_run_allowed_refuses_other_forms(tmp_path):
    for argv in (["rm", "-rf", "/"], ["git", "push", "origin", "main"], ["git", "-c", "core.x=1", "status"], ["git", "fetch", "--upload-pack=x"], ["git", "checkout", "main"],
                 ["npm", "install"], ["python3", "-c", "print(1)"], ["systemd-run", "--user", "sh"], ["git", "status; ls"]):
        with pytest.raises(proc.CommandRefused):
            REAL_RUN(argv, tmp_path)
    rc, out = REAL_RUN(["git", "status", "--porcelain"], tmp_path)      # 形は通る（リポジトリでなければ失敗するだけ）
    assert isinstance(rc, int)


# ---- Linux（git の checkout） ----

def git(cwd, *args):
    env = {"PATH": "/usr/bin:/bin", "HOME": str(cwd), "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.test", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.test"}
    return subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True, text=True).stdout.strip()


PYPROJECT = '[project]\nname = "noesis"\nversion = "%s"\ndependencies = ["httpx"]\n'


def commit_version(wd, version, lock="L1", deps_extra=""):
    (wd / "backend").mkdir(exist_ok=True)
    (wd / "frontend").mkdir(exist_ok=True)
    (wd / "backend" / "pyproject.toml").write_text((PYPROJECT % version).replace('"httpx"', '"httpx"' + deps_extra))
    (wd / "frontend" / "package-lock.json").write_text(lock)
    git(wd, "add", "-A")
    git(wd, "commit", "-qm", f"v{version}")
    git(wd, "tag", f"v{version}")


@pytest.fixture()
def repo(tmp_path, monkeypatch):
    origin, work, clone = tmp_path / "origin.git", tmp_path / "work", tmp_path / "clone"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    git(tmp_path, "init", "-q", "-b", "main", str(work))
    git(work, "remote", "add", "origin", str(origin))
    commit_version(work, "0.1.0")
    git(work, "push", "-q", "origin", "main", "--tags")
    git(tmp_path, "clone", "-q", str(origin), str(clone))
    git(clone, "checkout", "-q", "--detach", "v0.1.0")
    calls: list[list[str]] = []

    def fake(argv, cwd, *, env=None, timeout=600.0):
        if Path(argv[0]).name == "git":
            return REAL_RUN(argv, cwd, env={**(env or {}), "HOME": str(tmp_path)}, timeout=timeout)
        calls.append([Path(argv[0]).name, *argv[1:]] if Path(argv[0]).name != "systemd-run" else argv)
        return 0, ""

    monkeypatch.setattr(proc, "run_allowed", fake)
    monkeypatch.setattr(autoupdate, "_which", lambda name: {"npm": "/fake/npm", "git": "/usr/bin/git"}.get(name))
    monkeypatch.setattr(autoupdate, "repo_root", lambda: clone)
    monkeypatch.setattr(autoupdate.writer, "flush", lambda reason="": {})
    return work, clone, origin, calls


def push_release(work, version, **kw):
    commit_version(work, version, **kw)
    git(work, "push", "-q", "origin", "main", "--tags")


def test_linux_update_steps_in_order(repo):
    work, clone, _, calls = repo
    push_release(work, "0.1.1")
    res = autoupdate.linux_update(release(), clone)
    assert res["ok"] and res["started"]
    assert git(clone, "describe", "--tags", "--exact-match", "HEAD") == "v0.1.1"
    assert "pip" in c_join(calls[0]) and "--no-index" in calls[0] and "--no-deps" in calls[0]
    assert calls[1] == ["npm", "run", "build"]
    unit = calls[2]
    assert unit[0] == "systemd-run" and "--user" in unit and any(a.startswith("--unit=noesis-autoupdate-") for a in unit)
    assert "0.1.1" in unit      # 見張りに先の版・前の commit が渡る
    pend = autoupdate.read_state()["pending"]
    assert pend["to"] == "0.1.1" and len(pend["prev"]) == 40
    assert pend["prev"] in unit
    assert "0.1.1" in autoupdate.read_state()["attempted"]


def _press_update(version="0.1.1"):
    async def go():
        updater._S["releases"] = [release(version)]
        updater.start_update(version)
        await updater._S["task"]
    asyncio.run(go())
    return updater._S["job"]


def test_linux_button_uses_the_same_steps_as_auto(repo, monkeypatch):
    """目的: Linux でも「更新する」で入る。自動更新と同じ手順で、暇・夜は見ない。根拠: 2026-12-24 利用者「ボタンあるけど更新出来ない」。"""
    work, clone, _, calls = repo
    push_release(work, "0.1.1")
    monkeypatch.setattr(autoupdate, "blockers", lambda **kw: ["夜の重い仕事の時間帯です"])
    job = _press_update()
    assert job["phase"] == "installing" and "再起動" in job["message"]
    assert git(clone, "describe", "--tags", "--exact-match", "HEAD") == "v0.1.1"
    assert [c[0] for c in calls][-1] == "systemd-run" and autoupdate.read_state()["pending"]["to"] == "0.1.1"
    assert autoupdate._lock_state["running"] is False


def test_linux_button_reports_why_it_could_not_install(repo, monkeypatch):
    """目的: 手元に変更があるとき・同期の切り替え中は、入れずに理由を出す。"""
    work, clone, _, calls = repo
    push_release(work, "0.1.1")
    (clone / "note.txt").write_text("x")
    job = _press_update()
    assert job["phase"] == "error" and "手元に変更" in job["message"] and calls == []
    updater.reset()
    monkeypatch.setattr(autoupdate, "peer_info", lambda: {"role": "replica", "switching": True, "peer_version": None, "peer_silent_hours": None})
    with pytest.raises(updater.UpdateError, match="切り替え"):
        _press_update()


def c_join(call):
    return " ".join(call)


def test_linux_dirty_tree_does_nothing(repo):
    work, clone, _, calls = repo
    push_release(work, "0.1.1")
    (clone / "frontend" / "package-lock.json").write_text("edited")
    before = git(clone, "rev-parse", "HEAD")
    res = autoupdate.linux_update(release(), clone)
    assert not res["ok"] and "手元に変更" in res["message"] and res["hold"] is False
    assert git(clone, "rev-parse", "HEAD") == before and calls == []
    assert "attempted" not in autoupdate.read_state()


def test_linux_branch_and_unpushed_do_nothing(repo):
    work, clone, _, calls = repo
    push_release(work, "0.1.1")
    git(clone, "checkout", "-q", "main")
    assert "作業ブランチ" in autoupdate.linux_update(release(), clone)["message"]
    git(clone, "checkout", "-q", "--detach", "v0.1.0")
    (clone / "x.txt").write_text("x")
    git(clone, "add", "-A")
    git(clone, "commit", "-qm", "local")
    msg = autoupdate.linux_update(release(), clone)["message"]
    assert "push していない" in msg and calls == []


def test_linux_never_goes_backwards(repo, monkeypatch):
    work, clone, _, calls = repo
    push_release(work, "0.1.1")
    monkeypatch.setattr(updater, "current_version", lambda: "0.2.0")      # 開発でコードがすでに新しい
    monkeypatch.setenv("NOESIS_INSTALL", "")
    idle_everything(monkeypatch)
    updater._S["releases"] = [release()]
    assert run(autoupdate.tick())["state"] == "nothing" and calls == []


def test_linux_lockfile_change_asks_manual(repo):
    work, clone, _, calls = repo
    push_release(work, "0.1.1", lock="L2")
    res = autoupdate.linux_update(release(), clone)
    assert not res["ok"] and "手で" in res["message"] and res["hold"] is True and calls == []
    assert git(clone, "describe", "--tags", "--exact-match", "HEAD") == "v0.1.0"


def test_linux_dependency_change_asks_manual(repo):
    work, clone, _, calls = repo
    push_release(work, "0.1.1", deps_extra=', "newlib"')
    res = autoupdate.linux_update(release(), clone)
    assert not res["ok"] and res["hold"] and calls == []


def test_linux_unknown_tag_and_bad_tag(repo):
    work, clone, _, calls = repo
    assert not autoupdate.linux_update({**release(), "tag": "main"}, clone)["ok"]
    assert "見つかりません" in autoupdate.linux_update(release("0.9.9"), clone)["message"]
    assert calls == []


def test_linux_build_failure_restores_previous(repo, monkeypatch):
    work, clone, origin, calls = repo
    push_release(work, "0.1.1")
    inner = proc.run_allowed

    def failing(argv, cwd, *, env=None, timeout=600.0):
        if Path(argv[0]).name == "npm" and not any(c and c[0] == "npm" for c in calls):
            calls.append(["npm", "run", "build"])
            return 1, "build error"
        return inner(argv, cwd, env=env, timeout=timeout)

    monkeypatch.setattr(proc, "run_allowed", failing)
    res = autoupdate.linux_update(release(), clone)
    assert not res["ok"] and "build に失敗" in res["message"] and res["hold"]
    assert git(clone, "describe", "--tags", "--exact-match", "HEAD") == "v0.1.0"      # 手元は元へ
    assert not any(c[0] == "systemd-run" for c in calls)      # 再起動しない


def test_linux_tick_holds_on_failure_and_skips_dirty_without_attempt(repo, monkeypatch):
    work, clone, _, calls = repo
    push_release(work, "0.1.1")
    idle_everything(monkeypatch)
    updater._S["releases"] = [release()]
    (clone / "frontend" / "package-lock.json").write_text("edited")
    r = run(autoupdate.tick())
    assert r["state"] == "skipped" and "手元に変更" in r["reason"] and autoupdate.held() is None
    assert "手元に変更" in autoupdate.public()["linux_skip"]
    assert calls == []


def test_linux_watch_script_rolls_back(tmp_path):
    """見張りの台本そのもの: health に先の版が出なければ前の commit へ戻して build・再起動し、rc=90 を書く。"""
    repo_ = tmp_path / "r"
    (repo_ / "frontend").mkdir(parents=True)
    git(tmp_path, "init", "-q", "-b", "main", str(repo_))
    (repo_ / "backend").mkdir()
    (repo_ / "a").write_text("1")
    git(repo_, "add", "-A")
    git(repo_, "commit", "-qm", "a")
    prev = git(repo_, "rev-parse", "HEAD")
    (repo_ / "a").write_text("2")
    git(repo_, "commit", "-qam", "b")
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    for name in ("systemctl", "npm"):
        (bin_ / name).write_text('#!/bin/sh\necho "$0 $@" >> %s/calls\nexit 0\n' % tmp_path)
        (bin_ / name).chmod(0o755)
    py = tmp_path / "bin" / "py"
    py.write_text("#!/bin/sh\nexit 1\n")      # health が先の版を返さない
    py.chmod(0o755)
    (bin_ / "git").write_text('#!/bin/sh\nexec /usr/bin/git "$@"\n')
    (bin_ / "git").chmod(0o755)
    env = {"PATH": f"{bin_}:/usr/bin:/bin", "HOME": str(tmp_path)}
    res = tmp_path / "linux-last.json"
    subprocess.run(["/bin/sh", "-c", proc.LINUX_WATCH_SCRIPT, "sh", str(repo_), prev, "0.1.1", "http://127.0.0.1:1/h", str(res), str(py), str(bin_ / "npm"), "3", "0.1.0"], env=env, check=True, timeout=60)
    assert git(repo_, "rev-parse", "HEAD") == prev
    assert json.loads(res.read_text())["rc"] == 90
    assert (tmp_path / "calls").read_text().count("systemctl") == 2      # 再起動 → 戻して再起動
    assert "run build" in (tmp_path / "calls").read_text()


# ---- API・画面の状態 ----

def test_api_auto_settings_admin_only(anon_client):
    assert anon_client.put("/api/v1/update/auto", json={"enabled": False}, headers=HDR).status_code in (401, 403)
    anon_client.post("/api/v1/auth/setup", json={"username": ADMIN_NAME, "password": ADMIN_PASSWORD})
    r = anon_client.put("/api/v1/update/auto", json={"enabled": False, "idle_minutes": 30}, headers=HDR)
    assert r.status_code == 200 and r.json()["auto"]["enabled"] is False and r.json()["auto"]["idle_minutes"] == 30
    assert anon_client.put("/api/v1/update/auto", json={"idle_minutes": 0}, headers=HDR).status_code == 422


def test_status_has_auto_and_defaults_on():
    s = updater.status()
    assert s["auto"]["enabled"] is True and s["auto"]["idle_minutes"] == 10 and s["auto"]["held"] is None
    assert updater.check_minutes() == 10 and autoupdate.quiet_after_minutes() == 60 and autoupdate.window_gap_minutes() == 60
    autoupdate.save_settings(idle=500)
    assert autoupdate.idle_minutes() == 240
    autoupdate.save_settings(enabled_=False)
    assert updater.status()["auto"]["enabled"] is False and updater.include_prerelease() is False


# ---- 自動更新の通し（QPKG の模擬の feed・本物の署名の検査・入れ替えの起動は偽物） ----

def _feed(tmp_path, monkeypatch, *, good=True):
    import base64
    import importlib.util

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    spec = importlib.util.spec_from_file_location("sign", Path(__file__).resolve().parents[2] / "packaging" / "release" / "sign.py")
    sign = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sign)
    k, other = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    monkeypatch.setenv("NOESIS_INSTALL", "qpkg-sim")
    monkeypatch.setenv("NOESIS_UPDATE_TEST_PUBKEY", base64.b64encode(k.public_key().public_bytes_raw()).decode())
    feed = tmp_path / "feed"
    feed.mkdir()
    q = feed / "Noesis_0.1.1_x86_64.qpkg"
    q.write_bytes(b"Q" * 3000)
    sign.sign_qpkg(q, k if good else other)
    assets = [{"name": n, "size": (feed / n).stat().st_size, "browser_download_url": n} for n in (q.name, q.name + ".manifest.json", q.name + ".manifest.sig")]
    (feed / "releases.json").write_text(json.dumps([{"tag_name": "v0.1.1", "prerelease": False, "draft": False, "body": "", "html_url": "", "published_at": "", "assets": assets}]))
    monkeypatch.setenv("NOESIS_UPDATE_TEST_FEED", str(feed))
    return sign, k


async def _check_and_tick():
    await updater.check()
    return await autoupdate.tick()


def test_auto_update_end_to_end_with_safety_net(tmp_path, monkeypatch):
    sign, k = _feed(tmp_path, monkeypatch)
    idle_everything(monkeypatch)
    monkeypatch.setattr(autoupdate.writer, "flush", lambda reason="": {})
    seen = []
    monkeypatch.setattr(updater, "_spawn", lambda cmd, env, cwd: seen.append(cmd))
    d = updater.updates_dir()
    d.mkdir(parents=True)
    prev = d / "Noesis_0.0.9_x86_64.qpkg"      # 前の版が手元に残っている（安全網。同じ鍵で署名したもの）
    prev.write_bytes(b"P" * 2000)
    sign.sign_qpkg(prev, k)
    r = asyncio.run(_check_and_tick())
    assert r["state"] == "started", r
    assert len(seen) == 1 and seen[0][11] == str(prev.resolve()) and seen[0][12].endswith("/api/v1/health")
    assert updater._S["job"]["phase"] == "installing" and updater._S["job"]["auto"] is True
    assert autoupdate.read_state()["pending"]["to"] == "0.1.1"


def test_auto_update_without_previous_version_still_installs_without_net(tmp_path, monkeypatch):
    _feed(tmp_path, monkeypatch)
    idle_everything(monkeypatch)
    monkeypatch.setattr(autoupdate.writer, "flush", lambda reason="": {})
    seen = []
    monkeypatch.setattr(updater, "_spawn", lambda cmd, env, cwd: seen.append(cmd))
    assert asyncio.run(_check_and_tick())["state"] == "started"
    assert seen[0][11] == "" and seen[0][12] == ""


def test_auto_update_bad_signature_is_held_not_installed(tmp_path, monkeypatch):
    _feed(tmp_path, monkeypatch, good=False)
    idle_everything(monkeypatch)
    seen = []
    monkeypatch.setattr(updater, "_spawn", lambda cmd, env, cwd: seen.append(cmd))
    r = asyncio.run(_check_and_tick())
    assert r["state"] == "failed" and "署名" in r["message"] and seen == []
    assert autoupdate.held()["version"] == "0.1.1"
    assert asyncio.run(autoupdate.tick())["state"] == "held"


def test_peer_info_reads_replication_role_and_waits_until_replica_caught_up(monkeypatch, tmp_path):
    """目的: 自動更新は同期の写しが最初の取り直し・差し替えの最中は入れない（R1 の replication の状態を読む）。
    根拠: docs/REPLICATION.md・UPDATE.md「同期との関係」（2026-12-01）。写しが追いつく前に再起動すると取り直しをやり直すことになる。"""
    from noesis import replica, replication

    monkeypatch.setattr(replica, "rep_dir", lambda: tmp_path)
    monkeypatch.setattr(replication, "role", lambda: "replica")
    monkeypatch.setattr(replica, "runtime", lambda: {"caught_up_at": ""})
    info = autoupdate.peer_info()
    assert info["role"] == "replica" and info["switching"] is True
    assert autoupdate.sync_blocker(info)
    monkeypatch.setattr(replica, "runtime", lambda: {"caught_up_at": "2026-12-01T00:00:00Z"})
    assert autoupdate.peer_info()["switching"] is False
    (tmp_path / "swap.json").write_text("{}")
    assert autoupdate.peer_info()["switching"] is True
    monkeypatch.setattr(replication, "role", lambda: "none")
    (tmp_path / "swap.json").unlink()
    assert autoupdate.peer_info() == {"role": "none", "switching": False, "peer_version": None, "peer_silent_hours": None}


def test_lock_fingerprint_ignores_only_our_own_version(tmp_path):
    """目的: 版を上げただけ（package-lock の自分の version だけが違う）なら部品は同じと見る。lock をそのまま比べて
    Linux の自動更新が 0.2.7 から一度も進まなかった（2026-12-02）。依存が変われば違うと見る。"""
    import json as _json
    import subprocess

    from noesis import autoupdate

    repo = tmp_path / "r"
    (repo / "frontend").mkdir(parents=True)
    def commit(version: str, dep: str) -> str:
        lock = {"name": "n", "version": version, "lockfileVersion": 3, "packages": {"": {"name": "n", "version": version}, "node_modules/x": {"version": dep}}}
        (repo / "frontend" / "package-lock.json").write_text(_json.dumps(lock), encoding="utf-8")
        subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", version], cwd=repo, check=True)
        return subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    a = commit("0.2.7", "1.0.0")
    b = commit("0.2.10", "1.0.0")
    c = commit("0.2.11", "2.0.0")
    assert autoupdate._lock_blob(repo, a) == autoupdate._lock_blob(repo, b)
    assert autoupdate._lock_blob(repo, b) != autoupdate._lock_blob(repo, c)


# ---- 見送りの数え・更新の窓（2026-12-14 利用者「QNAP の Noesis が毎回自動でアップデートされない」） ----
# 目的: 取得・仕事で常に忙しい正本でも、窓で必ず入る。窓の間は新しい取得を始めず仕事を貸さない・15 分で閉じる・1 日 1 回・入れたら元に戻る。

def busy_fetch(monkeypatch):
    """取得の最中が続く状態（QNAP）。窓の間は、取得の回が終わる（ここでは窓が開いたら終わる）まで待つ。"""
    from noesis import service

    class L:
        def __init__(self): self.on = True
        def locked(self): return self.on
        def acquire(self, blocking=True): return not self.on
        def release(self): pass
    lock = L()
    monkeypatch.setattr(service, "_running", lock)
    return lock


def test_skips_counted_without_window_before_quiet_after(monkeypatch):
    calls = qpkg_ready(monkeypatch)
    busy_fetch(monkeypatch)
    for _ in range(3):
        assert run(autoupdate.tick())["state"] == "waiting"
    st = autoupdate.stalled(updater.latest(prerelease=False))
    assert st["reasons"][0]["reason"] == "記事の取得の最中です" and st["reasons"][0]["count"] == 3 and not autoupdate.window_open() and calls == []
    assert "新しい版 0.1.1" in st["line"]


def test_window_opens_after_quiet_hours_blocks_fetch_and_jobs_then_installs(monkeypatch):
    from noesis import jobs, service

    calls = qpkg_ready(monkeypatch)
    lock = busy_fetch(monkeypatch)
    autoupdate.save_settings(quiet_after=10)
    autoupdate._win["found"]["0.1.1"] = time.time() - 2 * 3600
    flushed = []
    monkeypatch.setattr(autoupdate.writer, "flush", lambda reason="manual": flushed.append(reason))
    r = run(autoupdate.tick())
    assert r["state"] == "waiting" and r["window"] is True and autoupdate.window_open()      # 取得の最中なので、窓を開いて待つ
    assert flushed == ["update-window"] and autoupdate.read_state()["window_at"]
    assert rest.in_update_window()
    assert run(service.refresh(force=True)) == {"started": False, "reason": "update_window"}      # 新しい取得の回は始めない
    got = jobs.claim(1, None, 5, 300)
    assert got["jobs"] == [] and got["reason"] == "update_window"
    assert "夜" not in "".join(autoupdate.blockers(window=True))
    lock.on = False      # 途中の取得が終わった
    assert run(autoupdate.tick())["state"] == "started" and calls == [("0.1.1", True)]
    assert not autoupdate.window_open() and not rest.in_update_window()      # 入れたら元に戻る
    assert run(service.refresh(force=True)).get("reason") != "update_window"


def test_window_closes_after_15_minutes_and_only_once_a_day(monkeypatch):
    calls = qpkg_ready(monkeypatch)
    busy_fetch(monkeypatch)
    monkeypatch.setattr(autoupdate.writer, "flush", lambda reason="manual": None)
    autoupdate.save_settings(quiet_after=10)
    autoupdate._win["found"]["0.1.1"] = time.time() - 2 * 3600
    run(autoupdate.tick())
    assert autoupdate.window_open()
    autoupdate._win["since"] = time.monotonic() - autoupdate.WINDOW_MAX_SECONDS - 1
    assert run(autoupdate.tick())["state"] == "waiting"
    assert not autoupdate.window_open() and not rest.in_update_window() and autoupdate._win["last_close"]["reason"]
    run(autoupdate.tick())
    assert not autoupdate.window_open() and calls == []      # 版ごとに 1 回: 同じ版では間があいても二度は開かない
    autoupdate._save_state({"window_at": "2020-01-01T00:00:00Z"})
    run(autoupdate.tick())
    assert not autoupdate.window_open()
    assert autoupdate.next_window_epoch({"version": "0.1.2", "published_at": "2020-01-01T00:00:00Z"}) < time.time()      # 別の版なら開ける


def test_window_not_opened_before_quiet_hours_or_during_rest_or_operation(monkeypatch):
    qpkg_ready(monkeypatch)
    autoupdate.save_settings(quiet_after=360)
    autoupdate._win["found"]["0.1.1"] = time.time() - 3600
    autoupdate.touch()
    run(autoupdate.tick())
    assert not autoupdate.window_open()      # 見つけてから 6 時間たっていない
    autoupdate._win["found"]["0.1.1"] = time.time() - 7 * 3600
    run(autoupdate.tick())
    assert autoupdate.window_open()
    assert "画面の操作" in "".join(autoupdate.blockers(window=True))      # 画面の操作中は窓でも入れない（待つ）
    autoupdate.reset()
    autoupdate.touch()
    monkeypatch.setattr(rest, "active", lambda: True)
    autoupdate._win["found"]["0.1.1"] = time.time() - 7 * 3600
    run(autoupdate.tick())
    assert not autoupdate.window_open()      # お休みモード中は開けない


def test_stalled_alert_only_after_two_days_and_public_line(monkeypatch):
    qpkg_ready(monkeypatch)
    autoupdate.touch()
    autoupdate._win["found"]["0.1.1"] = time.time() - 10 * 3600
    st = autoupdate.public()["stalled"]
    assert st["alert"] is False and "10 時間" in st["line"]      # 診断の要対応は alert のときだけ（diagnostics.problems）
    autoupdate._win["found"]["0.1.1"] = time.time() - 50 * 3600
    assert autoupdate.public()["stalled"]["alert"] is True


# 目的: 開発中の既定（確認 10 分・窓 60 分）と範囲・旧設定（時間）の読み替え・ループが値を読み直すこと・窓の間隔を守ること。
def test_interval_settings_defaults_ranges_and_legacy():
    assert updater.check_minutes() == 10 and autoupdate.quiet_after_minutes() == 60 and autoupdate.window_gap_minutes() == 60
    autoupdate.save_settings(check_minutes=1, quiet_after=1, window_gap=99999)
    assert updater.check_minutes() == 5 and autoupdate.quiet_after_minutes() == 10 and autoupdate.window_gap_minutes() == 4320
    autoupdate.save_settings(check_minutes=99999, quiet_after=99999)
    assert updater.check_minutes() == 1440 and autoupdate.quiet_after_minutes() == 4320
    updater.save_settings({"check_minutes": "x"})
    assert updater.check_minutes() == 10      # 読めない値は既定
    updater.save_settings({"quiet_after_minutes": 0})
    assert autoupdate.quiet_after_minutes() == 10      # 0 は範囲の下限へ
    assert autoupdate.public()["check_minutes"] == 10


def test_legacy_quiet_after_hours_is_read_as_minutes(tmp_path, monkeypatch):
    monkeypatch.setattr(updater, "read_settings", lambda: {"quiet_after_hours": 6})
    assert autoupdate.quiet_after_minutes() == 360
    monkeypatch.setattr(updater, "read_settings", lambda: {"quiet_after_hours": 6, "quiet_after_minutes": 30})
    assert autoupdate.quiet_after_minutes() == 30      # 新しい設定が優先


def test_check_loop_rereads_interval_each_round(monkeypatch):
    sleeps: list[float] = []
    checks: list[int] = []
    values = iter([10, 5, 1440])

    async def fake_sleep(sec):
        sleeps.append(sec)
        if len(sleeps) > 3:
            raise asyncio.CancelledError

    async def fake_check(*a, **k):
        checks.append(1)

    monkeypatch.setattr(updater.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(updater, "check", fake_check)
    monkeypatch.setattr(updater, "check_minutes", lambda: next(values))
    monkeypatch.setattr(rest, "active", lambda: False)
    with pytest.raises(asyncio.CancelledError):
        run(updater.loop())
    assert sleeps[1:] == [600, 300, 86400] and len(checks) == 3      # 初回の待ちのあと、毎回読み直した分


def test_window_respects_gap_since_previous_window(monkeypatch):
    qpkg_ready(monkeypatch)
    autoupdate._win["found"]["0.2.0"] = time.time() - 5 * 3600
    target = {"version": "0.2.0", "published_at": ""}
    autoupdate._save_state({"window_at": autoupdate._now_iso(), "window_for": "0.1.9", "window_versions": ["0.1.9"]})
    assert autoupdate.next_window_epoch(target) >= time.time() + 59 * 60      # 前の窓から 60 分あける
    autoupdate.save_settings(window_gap=10)
    assert autoupdate.next_window_epoch(target) <= time.time() + 11 * 60
