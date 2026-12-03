"""QNAP 軽量化 段 2（memtrim.py・起動台本・systemd・訳モデルの idle 解放・診断の項目）の試験。

目的: ①起動台本 Noesis.sh（env -i で環境を空にする）と systemd の単位の両方に MALLOC_ARENA_MAX=2・トリム/mmap の閾値 262144 が入り、QNH_/NOESIS_ の環境変数で上書きできる
②大きな処理のあとの trim が呼ばれる（連続は間引く・glibc でなければ何もしない） ③訳のモデルは idle で外れ（unload_model＋trim）、次の get_engine で読み直される・翻訳の最中は外さない
④診断に RssAnon・arena の領域数・スレッド数・DB の空きページ率が出て、目標の 2 倍を 1 時間超えたら注意が出る ⑤QNAP の設定だけ線程池 4 本・接続プール 3＋2。
根拠: 2026-12-02 評価書 QNAP軽量化の抜本策（写しで 5 時間: 既定 1254MB → MALLOC_ARENA_MAX=2＋閾値 481MB・訳モデルは unload_model でも 242MB のまま malloc_trim で 60MB）。利用者「必要な処理は削らず、無駄を減らす」。
"""
from __future__ import annotations

import os
import stat
import subprocess
import time
from pathlib import Path

import pytest

from noesis import db as news_db
from noesis import diagnostics, memtrim, metrics, translate

ROOT = Path(__file__).resolve().parents[2]


# ---- ① 起動台本・systemd ----

def _run_launcher(tmp_path: Path, **env) -> dict:
    """Noesis.sh start を本物の sh で動かし、サーバーに渡る環境（env -i のあと）を拾う。QNAP・実際の Python には触れない。"""
    qroot = tmp_path / "qpkg"
    (qroot / "python/bin").mkdir(parents=True)
    out = tmp_path / "env.txt"
    py = qroot / "python/bin/python3"
    py.write_text(f'#!/bin/sh\nfor a in "$@"; do [ "$a" = noesis.cli ] && {{ env > "{out}"; exit 0; }}; done\nexit 1\n')      # port_busy（-I -c）は 1 = ふさがっていない
    py.chmod(py.stat().st_mode | stat.S_IEXEC)
    conf = tmp_path / "qpkg.conf"
    conf.write_text(f"[Noesis]\nInstall_Path = {qroot}\nEnable = TRUE\nData_Dir = {tmp_path / 'data'}\nVersion = 0.2.14\n")
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    full = {"PATH": os.environ["PATH"], "QNH_QPKG_CONF": str(conf), "QNH_GETCFG": str(ROOT / "packaging/qpkg/test/getcfg"), "QNH_RUN_DIR": str(run_dir), "QNH_LOG_TOOL": "/nonexistent", **env}
    subprocess.run(["sh", str(ROOT / "packaging/qpkg/shared/Noesis.sh"), "start"], env=full, capture_output=True, text=True, timeout=30)
    for _ in range(50):
        if out.exists() and out.stat().st_size:
            break
        time.sleep(0.1)
    return dict(line.split("=", 1) for line in out.read_text().splitlines() if "=" in line) if out.exists() else {}


def test_qpkg_launcher_sets_malloc_env(tmp_path):
    got = _run_launcher(tmp_path)
    assert got.get("MALLOC_ARENA_MAX") == "2" and got.get("MALLOC_TRIM_THRESHOLD_") == "262144" and got.get("MALLOC_MMAP_THRESHOLD_") == "262144"


def test_qpkg_launcher_malloc_env_can_be_overridden(tmp_path):
    got = _run_launcher(tmp_path, QNH_MALLOC_ARENA_MAX="4", QNH_MALLOC_TRIM_THRESHOLD="131072")
    assert got.get("MALLOC_ARENA_MAX") == "4" and got.get("MALLOC_TRIM_THRESHOLD_") == "131072" and got.get("MALLOC_MMAP_THRESHOLD_") == "262144"


def _unit(tmp_path, **env) -> str:
    out = subprocess.run([str(ROOT / "hub.sh"), "print-service"], capture_output=True, text=True, env={**os.environ, "HOME": str(tmp_path), **env})
    assert out.returncode == 0, out.stderr
    return out.stdout


def test_systemd_unit_sets_malloc_env(tmp_path):
    unit = _unit(tmp_path)
    assert "Environment=MALLOC_ARENA_MAX=2" in unit and "Environment=MALLOC_TRIM_THRESHOLD_=262144" in unit and "Environment=MALLOC_MMAP_THRESHOLD_=262144" in unit
    assert "Environment=MALLOC_ARENA_MAX=3" in _unit(tmp_path, NOESIS_MALLOC_ARENA_MAX="3")


# ---- ② trim ----

def test_trim_calls_malloc_trim_and_throttles(monkeypatch):
    calls = []

    class Lib:
        def malloc_trim(self, n):
            calls.append(n)
            return 1

    monkeypatch.setattr(memtrim, "_libc", Lib())
    monkeypatch.setattr(memtrim, "_libc_tried", True)
    monkeypatch.setitem(memtrim._state, "calls", 0)      # noqa: SLF001
    monkeypatch.setitem(memtrim._state, "last_at", 0.0)      # noqa: SLF001
    assert memtrim.trim("a") is True and calls == [0]
    assert memtrim.trim("b") is False and calls == [0]      # MIN_GAP 内は間引く
    assert memtrim.trim("c", force=True) is True and calls == [0, 0]
    assert memtrim.snapshot()["trim"]["last_label"] == "c"


def test_trim_is_noop_without_glibc(monkeypatch):
    monkeypatch.setattr(memtrim, "_libc", None)
    monkeypatch.setattr(memtrim, "_libc_tried", True)
    assert memtrim.trim("x", force=True) is False and memtrim.available() is False


def test_real_trim_runs_here():
    """この環境が glibc なら本物の malloc_trim が例外なく動く（そうでなければ何もしない）。"""
    assert memtrim.trim("real", force=True) is memtrim.available()


# ---- ③ 訳のモデルの idle 解放 ----

class FakeEngine(translate.Engine):
    name = "fake"
    version = "fake"

    def __init__(self):
        self.closed = 0

    def translate(self, sentences):
        return list(sentences)

    def close(self):
        self.closed += 1


@pytest.fixture()
def loaded_engine(monkeypatch):
    eng = FakeEngine()
    trims = []
    monkeypatch.setattr(translate, "_override", None)
    monkeypatch.setitem(translate._eng, "engine", eng)      # noqa: SLF001
    monkeypatch.setitem(translate._eng, "key", ("k",))      # noqa: SLF001
    monkeypatch.setitem(translate._eng, "loaded_at", 1000.0)      # noqa: SLF001
    monkeypatch.setitem(translate._last_used, "at", 1000.0)      # noqa: SLF001
    monkeypatch.setattr(memtrim, "trim", lambda label="", force=False: trims.append(label) or True)
    monkeypatch.delenv("NOESIS_TRANSLATE_IDLE", raising=False)
    yield eng, trims
    translate._eng.update(key=None, engine=None)      # noqa: SLF001


def test_idle_engine_is_unloaded_and_trimmed(loaded_engine):
    eng, trims = loaded_engine
    assert translate.unload_if_idle(now=1000.0 + 599) is False and translate.engine_loaded()      # まだ 10 分たっていない
    assert translate.unload_if_idle(now=1000.0 + 601) is True
    assert eng.closed == 1 and trims == ["translate-idle"] and not translate.engine_loaded()


def test_engine_in_use_is_not_unloaded(loaded_engine):
    eng, _ = loaded_engine
    with translate.run_lock:      # 翻訳の最中
        assert translate.unload_if_idle(now=1000.0 + 5000) is False
    assert eng.closed == 0 and translate.engine_loaded()


def test_idle_unload_can_be_disabled(loaded_engine, monkeypatch):
    monkeypatch.setenv("NOESIS_TRANSLATE_IDLE", "0")
    assert translate.unload_if_idle(now=1000.0 + 99999) is False and translate.engine_loaded()


def test_get_engine_reloads_after_unload(loaded_engine, monkeypatch):
    """外したあと次の get_engine で読み込み直される（初回の遅れは許す）。"""
    translate.unload_if_idle(now=1000.0 + 601)
    made = []
    monkeypatch.setattr(translate, "installed", lambda: True)
    monkeypatch.setattr(translate, "QuickMT", lambda *a, **k: made.append(1) or FakeEngine())
    cfg = {"engine": "quickmt", "threads": 2, "batch": 32, "beam": 2, "cpu_isa": ""}
    assert translate.get_engine(cfg) is not None and made == [1] and translate.engine_loaded()


# ---- ④ 診断 ----

def test_arena_count_from_smaps():
    mb64 = 64 * 1024 * 1024
    text = (f"{mb64:x}-{mb64 * 2:x} rw-p 00000000 00:00 0 \nAnonymous:          1024 kB\n"
            f"{mb64 * 3:x}-{mb64 * 4:x} rw-p 00000000 00:00 0 \nAnonymous:             0 kB\n"
            f"{mb64 * 5 + 4096:x}-{mb64 * 6:x} rw-p 00000000 00:00 0 \nAnonymous:          2048 kB\n"      # 整列していない
            f"{mb64 * 7:x}-{mb64 * 8:x} rw-p 00000000 00:00 0                          /lib/x.so\nAnonymous:  512 kB\n")      # 名前あり
    assert memtrim.arenas(text) == {"count": 1, "bytes": 1024 * 1024}


def test_machine_section_has_memory_fields():
    m = metrics.machine()
    for k in ("rss", "rss_anon", "threads", "arenas", "arena_bytes", "trim", "over_seconds"):
        assert k in m
    assert m["rss_anon"] > 0 and m["threads"] >= 1


def test_attention_when_anon_is_over_twice_target_for_an_hour():
    target = 1024 ** 3
    memtrim.note(int(target * 2.5), target, now=1000.0)
    assert memtrim.over_seconds(now=1000.0 + 3599) == 3599
    memtrim.note(int(target * 2.5), target, now=1000.0 + 3700)      # 続けて超えている（開始時刻は変わらない）
    assert memtrim.over_seconds(now=1000.0 + 3700) == 3700
    memtrim.note(int(target * 1.5), target, now=1000.0 + 3800)      # 下回れば消える
    assert memtrim.over_seconds(now=1000.0 + 3900) == 0


def test_diagnostics_problem_for_sustained_anon(monkeypatch):
    real = metrics.machine()
    monkeypatch.setattr(metrics, "machine", lambda: {**real, "over_seconds": 3700, "arenas": 30})
    with news_db.session() as db:
        built = diagnostics.build(db)
    got = [p for p in built["problems"] if "RssAnon" in p["text"]]
    assert got and got[0]["area"] == "machine" and "MALLOC_ARENA_MAX" in got[0]["text"]
    assert "db_free_pct" in built["storage"]
    monkeypatch.setattr(metrics, "machine", lambda: {**real, "over_seconds": 100})
    with news_db.session() as db:
        assert not [p for p in diagnostics.build(db)["problems"] if "RssAnon" in p["text"]]


def test_db_free_pct_is_number():
    pct = diagnostics.db_free_pct()
    assert pct is None or 0 <= pct <= 100


# ---- ⑤ QNAP の線程池・接続プール ----

def test_qnap_pool_and_threads(monkeypatch):
    monkeypatch.delenv("NOESIS_POOL", raising=False)
    monkeypatch.delenv("NOESIS_THREADS", raising=False)
    monkeypatch.delenv("QNAP_QPKG", raising=False)
    monkeypatch.delenv("NOESIS_INSTALL", raising=False)
    assert news_db._pool_args() == {} and memtrim.executor_size() is None      # noqa: SLF001 - Linux は既定のまま
    monkeypatch.setenv("QNAP_QPKG", "Noesis")
    assert news_db._pool_args() == {"pool_size": 3, "max_overflow": 2} and memtrim.executor_size() == 4      # noqa: SLF001
    monkeypatch.setenv("NOESIS_POOL", "2,1")
    monkeypatch.setenv("NOESIS_THREADS", "6")
    assert news_db._pool_args() == {"pool_size": 2, "max_overflow": 1} and memtrim.executor_size() == 6      # noqa: SLF001


def test_install_executor_limits_default_pool(monkeypatch):
    import asyncio

    monkeypatch.setenv("NOESIS_THREADS", "3")

    async def go():
        n = memtrim.install_executor(asyncio.get_running_loop())
        names = await asyncio.gather(*[asyncio.to_thread(lambda: __import__("threading").current_thread().name) for _ in range(12)])
        return n, set(names)

    n, names = asyncio.run(go())
    assert n == 3 and len(names) <= 3
