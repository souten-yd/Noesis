"""2 台構成の試験の子プロセス（noesis.cli run）が、失敗・例外の後に残らないこと。
目的: 2026-12-03 に、試験の後に何時間も残った noesis.cli run が約 2.6GB を使っていた（fixture の準備の失敗・SIGKILL・タイムアウトで子が残る）。
根拠: tests/peer_nodes.py（Node.start は新しいセッション・親の死で SIGKILL・名簿 ALL_NODES・atexit）。"""
from __future__ import annotations

import os
import subprocess
import sys
import time

import pytest

from tests import peer_nodes
from tests.peer_nodes import Node


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    try:      # ゾンビは終わった扱い
        return "Z" not in open(f"/proc/{pid}/stat").read().rsplit(")", 1)[1].split()[0]
    except OSError:
        return False


def test_start_failure_leaves_no_child(monkeypatch):
    """起きなかった（health が通らない）Node の子を残さない。"""
    n = Node("leak-fail")
    n.env["NOESIS_PORT"] = str(peer_nodes.free_port())      # health の port とずらし、応答が来ない状態にする
    n.http.close()
    import httpx
    n.http = httpx.Client(base_url="http://127.0.0.1:1", timeout=1)
    monkeypatch.setattr(time, "sleep", lambda s: None)
    try:
        with pytest.raises(RuntimeError):
            n.start()
        pid = n.procs[0].pid
        assert not alive(pid)
    finally:
        n.cleanup()


def test_fixture_setup_failure_reaps_children():
    """準備が途中で例外になっても reap_nodes が、起こした子とその孫を止める。"""
    before = len(peer_nodes.ALL_NODES)
    n = Node("leak-reap")
    n.proc = subprocess.Popen([sys.executable, "-c", "import subprocess,sys,time; subprocess.Popen([sys.executable,'-c','import time; time.sleep(300)']); time.sleep(300)"],
                              start_new_session=True)
    n.procs.append(n.proc)
    time.sleep(0.5)
    kids = [int(x) for x in subprocess.run(["pgrep", "-P", str(n.proc.pid)], capture_output=True, text=True).stdout.split()]
    assert kids
    peer_nodes.reap_nodes(before)
    time.sleep(0.3)
    assert not alive(n.proc.pid)
    assert not any(alive(k) for k in kids)


def test_child_dies_with_parent_sigkill():
    """親（pytest）が SIGKILL されても、子が残らない（PR_SET_PDEATHSIG）。"""
    code = ("import sys, os; sys.path.insert(0, %r)\n"
            "from tests.peer_nodes import _pdeathsig\nimport subprocess\n"
            "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(300)'], start_new_session=True, preexec_fn=_pdeathsig)\n"
            "print(p.pid, flush=True)\nimport time; time.sleep(300)\n") % str(peer_nodes.BACKEND)
    parent = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True, cwd=peer_nodes.BACKEND)
    child = int(parent.stdout.readline())
    assert alive(child)
    parent.kill()
    parent.wait()
    for _ in range(40):
        if not alive(child):
            break
        time.sleep(0.1)
    assert not alive(child)
