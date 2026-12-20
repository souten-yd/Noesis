"""最初の管理者の一回限りの番号（setup-token.txt）が、動いている間に置き場が消えても用意される・すぐ書かれる・起動台本が見つけられることの試験。

目的: ①利用者が 0 人になった（置き場が消えた）のを画面が見たら、番号のファイルをサーバーが作る ②番号の書き込みは fsync つきですぐ ③台本の `token` と起動後の待ちが、番号を見つけて QTS のログに 1 度だけ出す。
根拠: 2026-12-20 の QNAP で、動いている間にデータの置き場が空になり（原因は外。docs/HANDOFF.md）、利用者が 0 人で「最初の管理者を作る」画面が出たが、番号は起動のときの 1 回しか作らないため
setup-token.txt が無く、QTS のログにも出ず、画面から管理者を作れなかった（番号が無いと必ず 403）。番号の書き込み自体は書き手が即時に書く（まとめ書きではない）。
"""
from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

from fastapi.testclient import TestClient

from noesis import auth, writer
from noesis.config import data_dir

SCRIPT = Path(__file__).resolve().parents[2] / "packaging" / "qpkg" / "shared" / "Noesis.sh"
GETCFG = Path(__file__).resolve().parents[2] / "packaging" / "qpkg" / "test" / "getcfg"


def test_status_recreates_the_token_after_the_data_was_wiped_while_running(isolated_data, monkeypatch):
    from noesis.main import app

    monkeypatch.setenv("NOESIS_SETUP_TOKEN", "1")
    with TestClient(app) as c:
        path = auth.setup_token_path()
        assert path.is_file()
        auth.create_admin("admin-a", "correct horse battery 1")
        auth.clear_setup_token()
        assert not path.exists()
        for name in ("auth.sqlite3", "auth.sqlite3-wal", "auth.sqlite3-shm"):      # 動いている間に置き場の中身が消えた
            (data_dir() / name).unlink(missing_ok=True)
        body = c.get("/api/v1/auth/status").json()
        assert body["setup_needed"] is True and body["setup_token_required"] is True
        assert path.is_file() and stat.S_IMODE(os.stat(path).st_mode) == 0o600
        token = path.read_text(encoding="utf-8").strip()
        body = {"username": "admin-b", "password": "correct horse battery 2", "setup_token": token}
        assert c.post("/api/v1/auth/setup", json=body).status_code == 200
        assert not path.exists()


def test_status_does_not_create_a_token_when_not_required_or_when_users_exist(isolated_data, monkeypatch):
    from noesis.main import app

    with TestClient(app) as c:      # 番号が要らない設定（Linux）: 作らない
        assert c.get("/api/v1/auth/status").json()["setup_needed"] is True
        assert not auth.setup_token_path().exists()
    monkeypatch.setenv("NOESIS_SETUP_TOKEN", "1")
    auth.create_admin("admin-a", "correct horse battery 1")
    with TestClient(app) as c:      # 管理者がいる: 作らない
        assert c.get("/api/v1/auth/status").json()["setup_needed"] is False
        assert not auth.setup_token_path().exists()


def test_write_file_durable_syncs_the_file_and_its_directory(isolated_data, monkeypatch):
    synced: list[int] = []
    real = os.fsync
    monkeypatch.setattr(os, "fsync", lambda fd: (synced.append(fd), real(fd))[1])
    writer.write_file(data_dir() / "a.txt", "x", name="t.plain")
    assert synced == []
    writer.write_file(data_dir() / "b.txt", "x", name="t.durable", durable=True)
    assert len(synced) == 2 and (data_dir() / "b.txt").read_text() == "x"      # ファイルと置き場


def _fake_qnap(tmp: Path, *, server: str) -> dict:
    """QTS の模擬: getcfg の設定・実行中の印（pid）・python の代わり（server=need|none|down）。"""
    root, data, run = tmp / "qpkg", tmp / "data", tmp / "run"
    (root / "python/bin").mkdir(parents=True)
    data.mkdir()
    run.mkdir()
    conf = tmp / "qpkg.conf"
    conf.write_text(f"[Noesis]\nInstall_Path = {root}\nData_Dir = {data}\nWeb_Port = 18790\nEnable = TRUE\n")
    sleeper = subprocess.Popen(["sleep", "60"])
    (run / "noesis.pid").write_text(str(sleeper.pid))
    py = root / "python/bin/python3"
    # 「サーバー」: need = 管理者がいない（番号のファイルを作って終了コード 0）・none = 管理者がいる（1）・down = 答えない（2）
    code = {"need": f'printf "AAAA-BBBB-CCCC\\n" > "{data}/setup-token.txt"; exit 0', "none": "exit 1", "down": "exit 2"}[server]
    py.write_text(f"#!/bin/sh\n{code}\n")
    py.chmod(0o755)
    log = tmp / "log_tool.out"
    tool = tmp / "log_tool"
    tool.write_text(f'#!/bin/sh\nwhile [ $# -gt 0 ]; do case "$1" in -a) shift; echo "$*" >> "{log}"; exit 0;; *) shift;; esac; done\n')
    tool.chmod(0o755)
    env = {"PATH": os.environ["PATH"], "QNH_QPKG_CONF": str(conf), "QNH_GETCFG": str(GETCFG), "QNH_LOG_TOOL": str(tool), "QNH_RUN_DIR": str(run), "QNH_TOKEN_WAIT": "6"}
    return {"env": env, "log": log, "data": data, "sleeper": sleeper}


def _run(tmp_path, server: str):
    f = _fake_qnap(tmp_path, server=server)
    try:
        r = subprocess.run(["sh", str(SCRIPT), "token"], env=f["env"], capture_output=True, text=True, timeout=30)
        r2 = subprocess.run(["sh", str(SCRIPT), "token"], env=f["env"], capture_output=True, text=True, timeout=30)
    finally:
        f["sleeper"].kill()
    return f, r, r2


def test_token_command_asks_the_server_for_the_token_and_logs_it_once(tmp_path):
    f, r, r2 = _run(tmp_path, "need")
    assert r.returncode == 0 and r.stdout.strip() == "AAAA-BBBB-CCCC", (r.stdout, r.stderr)
    assert r2.returncode == 0 and r2.stdout.strip() == "AAAA-BBBB-CCCC"
    assert f["log"].read_text().count("AAAA-BBBB-CCCC") == 1      # 同じ番号は QTS のログに 1 度だけ


def test_token_command_says_no_token_is_needed_when_an_admin_exists(tmp_path):
    f, r, _ = _run(tmp_path, "none")
    assert r.returncode == 0 and "すでにいます" in r.stdout and not f["log"].exists()


def test_token_command_reports_a_server_that_does_not_answer_yet(tmp_path):
    f, r, _ = _run(tmp_path, "down")
    assert r.returncode == 1 and "まだ答えません" in r.stdout and not f["log"].exists()
