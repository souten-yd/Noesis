"""QPKG の起動の台本 ram-stage.sh（Python・依存・サーバー・画面をメモリ〔tmpfs〕へ展開する）の試験。Linux の上で、本物の sh で動かす。QNAP への導入はしない。

目的: ①展開すると python・site・app・web がメモリの置き場に揃い、RUN_ROOT がそこを指す ②同じ版の再起動はコピーし直さない ③新しい版では古い展開を消す
④領域が足りない・Python が起動できない・切（QNH_RAM=0）のときは、ディスクのまま動く（RUN_ROOT = QPKG の置き場。アプリを止めない）。
根拠: 2026-11-30 利用者「QNAP では読み書きを最小に。Python など実行の環境はメモリ（tmpfs）に作る」。
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "packaging" / "qpkg" / "shared" / "ram-stage.sh"


def make_qpkg(root: Path, *, python_ok: bool = True) -> Path:
    for part in ("python/bin", "site/pkg", "app/qnapnewshub", "web/assets"):
        (root / part).mkdir(parents=True, exist_ok=True)
    (root / "python/bin/python3").write_text("#!/bin/sh\n" + ("exit 0\n" if python_ok else "exit 1\n"))
    (root / "python/bin/python3").chmod(0o755)
    (root / "site/pkg/mod.py").write_text("x = 1\n" * 100)
    (root / "app/qnapnewshub/__init__.py").write_text("")
    (root / "web/index.html").write_text("<html></html>")
    (root / "web/assets/a.js").write_text("a")
    (root / "web/link").symlink_to("index.html")
    return root


def stage(qpkg: Path, ram: Path, ver: str = "0.1.1", **env) -> dict:
    cmd = f'. "{SCRIPT}"; ram_stage "{qpkg}" "{ver}"; echo "ROOT=$RUN_ROOT"; echo "TMP=$RUN_TMP"'
    out = subprocess.run(["sh", "-c", cmd], capture_output=True, text=True, env={"PATH": os.environ["PATH"], "QNH_RAM_DIR": str(ram), **env}, check=True)
    got = {k: v for k, v in (line.split("=", 1) for line in out.stdout.splitlines() if line.startswith(("ROOT=", "TMP=")))}
    got["log"] = out.stdout
    return got


def test_stages_everything_into_ram(tmp_path):
    q, ram = make_qpkg(tmp_path / "qpkg"), tmp_path / "ram"
    r = stage(q, ram)
    assert r["ROOT"] == str(ram / "run-0.1.1") and r["TMP"] == str(ram / "tmp")
    for rel in ("python/bin/python3", "site/pkg/mod.py", "app/qnapnewshub/__init__.py", "web/index.html", "web/assets/a.js"):
        assert (ram / "run-0.1.1" / rel).is_file()
    assert (ram / "run-0.1.1" / "web/link").is_symlink()
    assert os.access(ram / "run-0.1.1/python/bin/python3", os.X_OK)
    assert oct((ram).stat().st_mode & 0o777) == "0o700"
    assert not list(ram.glob("stage.*"))


def test_same_version_is_not_copied_again(tmp_path):
    q, ram = make_qpkg(tmp_path / "qpkg"), tmp_path / "ram"
    stage(q, ram)
    f = ram / "run-0.1.1/site/pkg/mod.py"
    ino = f.stat().st_ino
    (q / "site/pkg/mod.py").write_text("changed")      # ディスク側が変わっても、同じ版の展開は使い回す（版が変わったら入れ直される）
    r = stage(q, ram)
    assert r["ROOT"] == str(ram / "run-0.1.1") and f.stat().st_ino == ino and "展開済み" in r["log"]


def test_new_version_replaces_old(tmp_path):
    q, ram = make_qpkg(tmp_path / "qpkg"), tmp_path / "ram"
    stage(q, ram, "0.1.1")
    r = stage(q, ram, "0.2.0")
    assert r["ROOT"] == str(ram / "run-0.2.0") and not (ram / "run-0.1.1").exists()


@pytest.mark.parametrize("why", ["off", "no_space", "python_fails", "missing_part"])
def test_falls_back_to_disk_without_stopping(tmp_path, why):
    q, ram = make_qpkg(tmp_path / "qpkg", python_ok=why != "python_fails"), tmp_path / "ram"
    env: dict = {}
    if why == "off":
        env["QNH_RAM"] = "0"
    if why == "no_space":
        fake = tmp_path / "df"
        fake.write_text("#!/bin/sh\necho 'Filesystem 1024-blocks Used Available Capacity Mounted'\necho 'tmpfs 100 99 1 99% /x'\n")
        fake.chmod(0o755)
        env["QNH_DF"] = str(fake)
    if why == "missing_part":
        (q / "site/pkg/mod.py").unlink()
        (q / "site/pkg").rmdir()
        (q / "site").rmdir()
    r = stage(q, ram, **env)
    assert r["ROOT"] == str(q) and r["TMP"] == ""
    assert not (ram / "run-0.1.1").exists() and not list(ram.glob("stage.*"))


def test_clean_removes_everything(tmp_path):
    q, ram = make_qpkg(tmp_path / "qpkg"), tmp_path / "ram"
    stage(q, ram)
    subprocess.run(["sh", "-c", f'. "{SCRIPT}"; ram_clean'], env={"PATH": os.environ["PATH"], "QNH_RAM_DIR": str(ram)}, check=True)
    assert not ram.exists()


def test_start_script_uses_the_staged_root():
    """QnapNewsHub.sh が、展開した置き場（RUN_ROOT）から python・依存・画面・一時ファイルを使う（ディスクの置き場を直に指さない）。"""
    sh = (SCRIPT.parent / "QnapNewsHub.sh").read_text()
    assert 'PY="$RUN_ROOT/python/bin/python3"' in sh and 'PYTHONPATH="$RUN_ROOT/app:$RUN_ROOT/site"' in sh and 'NEWSHUB_WEB="$RUN_ROOT/web"' in sh
    assert "TMPDIR" in sh and "SQLITE_TMPDIR" in sh and "ram_clean" in sh
    assert 'NEWSHUB_QPKG_ROOT="$QPKG_ROOT"' in sh      # 更新（入れ替え）はディスクの置き場に対して行う
