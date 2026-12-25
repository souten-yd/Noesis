"""Noesisの設定の入口（データの置き場・待ち受け）。

- データの置き場は環境変数 NOESIS_DATA（既定 ~/.local/share/noesis）。呼ぶたびに読む（試験が差し替えられる）。
- 置き場の外へは書かない: パスは resolve() で正規化し、置き場の中かを確かめる（inside）。
- 秘密（OpenRouter の鍵・暗号化の鍵）は置き場の中のファイル（0600）に置く。環境変数・ログには出さない。
"""
from __future__ import annotations

import os
from pathlib import Path

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8790
_dirs: dict[str, Path] = {}      # 環境変数の値 → 正規化した置き場


def data_dir() -> Path:
    raw = os.environ.get("NOESIS_DATA", "").strip()
    key = raw or os.environ.get("HOME", "")
    base = _dirs.get(key)      # 1 回の画面の応答で何千回も呼ばれるので、正規化と作成は初回と、置き場が消えたときだけ
    if base is None or not os.path.isdir(base):
        base = (Path(raw).expanduser() if raw else Path.home() / ".local" / "share" / "noesis").resolve()
        base.mkdir(parents=True, exist_ok=True, mode=0o700)
        _dirs[key] = base
    return base


def inside(path: Path) -> Path:
    """path を resolve() して、データの置き場の中なら返す。外なら ValueError。"""
    root = data_dir()
    resolved = Path(path).resolve()
    if resolved != root and root not in resolved.parents:
        raise ValueError("データの置き場の外は使えません")
    return resolved


def platform() -> str:
    """動いている場所。QPKG の起動台本（packaging/qpkg/shared/Noesis.sh）が QNAP_QPKG を渡していれば "qnap"、無ければ "linux"。画面の表示と、相手の判別に使う。"""
    # 起動台本は env -i で環境を空にしてから渡すので、QNAP_QPKG が落ちて QNAP が "linux" と名乗っていた（0.2.7・2026-12-02）。
    # QPKG の導入の印（NOESIS_INSTALL=qpkg）でも見分ける。
    if os.environ.get("QNAP_QPKG", "").strip() or os.environ.get("NOESIS_INSTALL", "").strip().lower() == "qpkg":
        return "qnap"
    return "linux"


def listen() -> tuple[str, int]:
    """待ち受けの host・port。環境変数 NOESIS_HOST・NOESIS_PORT、無ければ hub.json（設定の API で変える）、無ければ 127.0.0.1:8790。"""
    from noesis import hubconf

    conf = hubconf.load()
    host = os.environ.get("NOESIS_HOST") or conf["host"]
    port = int(os.environ.get("NOESIS_PORT") or conf["port"])
    return host, port
