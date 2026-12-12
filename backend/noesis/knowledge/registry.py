"""分野（shard）の一覧と状態。設定は data/knowledge/shards.json（0600）。

- 既定の分野は BUILTIN。分野は設定（API）で足せる。金庫（vault）かどうかは **作るときに決まり、後から公開へは変えられない**
  （id が `_vault` で終わる・`standards`・BUILTIN の vault は常に金庫。fail-closed）。
- 状態: resident（常駐。索引も本体も開いたまま・LRU で閉じない）／index_only（索引のみ。索引は開いたまま、本体は要るときだけ開いて LRU で閉じる）／
  dormant（休止。何も開かない。読み書きは 409）。
- 守る資料の分野（金庫）は既定が dormant ではなく index_only（本体は要るときだけ開く）。公開の分野で件数の多いものは index_only を既定にする。
"""
from __future__ import annotations

import json
import re
import threading
from dataclasses import dataclass
from pathlib import Path

from noesis.config import data_dir, inside

STATES = ("resident", "index_only", "dormant")
_ID = re.compile(r"^[a-z][a-z0-9_]{1,30}$")
OPTION_DEFAULTS = {"max_open_bodies": 3, "idle_seconds": 120}
_lock = threading.RLock()


class ShardError(Exception):
    """利用者に見せてよい理由つきの失敗（status は HTTP の状態）。"""

    def __init__(self, message: str, status: int = 422) -> None:
        super().__init__(message)
        self.message = message
        self.status = status


@dataclass(frozen=True)
class Shard:
    id: str
    label: str
    vault: bool = False             # 守る資料（自分のアイデア・案件・規格）。Noesis の LLM に入らない・金庫の読み取りの権限が要る
    state: str = "index_only"
    needs_policy: bool = False      # 書き込みに ControlDeck の判定済み policy が要る（規格。Noesis 側では判定しない）
    builtin: bool = False

    def public(self) -> dict:
        return {"id": self.id, "label": self.label, "vault": self.vault, "state": self.state, "needs_policy": self.needs_policy, "builtin": self.builtin}


# 名前は ControlDeck の分野（general・patents・standards・news）に合わせ、patents は公報（公開）・案件とアイデア（守る資料）に分ける。news は今の DB のまま（ここには作らない）
BUILTIN = (
    Shard("general", "一般", state="resident", builtin=True),
    Shard("papers", "論文", state="index_only", builtin=True),
    Shard("patents_public", "特許（公報）", state="index_only", builtin=True),
    Shard("software", "ソフトウェア", state="index_only", builtin=True),
    Shard("law", "法令", state="index_only", builtin=True),
    # 国立国会図書館の図書（書誌 → 全文）。公開（PDM の保護期間満了だけ全文。許諾・裁定は書誌だけ）・index_only が既定。容量の上限と大きさの記録は limits・usage（下）
    Shard("books", "図書（国会図書館）", state="index_only", builtin=True),
    Shard("economy", "経済", state="index_only", builtin=True),
    # 技術（2026-12-12 利用者「シミュレーション開発の知識を第二の脳へ」・ControlDeck の docs/PLAN-sim-knowledge.md）。公開・index_only。理論・検証用のベンチマーク（kind=benchmark）・作ったシミュレーションの結果を入れる。
    # 参照の実装（OSS のコードの索引。kind=code_ref）は既存の software。概念は /atlas/mentions で atlas の概念（entities）へ結ぶ（ControlDeck の simbench push）
    Shard("engineering", "技術", state="index_only", builtin=True),
    Shard("standards", "規格", vault=True, needs_policy=True, builtin=True),
    # 米国政府の公開規格（FAA・DoD 配布区分 A。著作権の対象でなく AI 利用も可と ControlDeck が判定したもの）だけの公開の分野。購入した規格は入れない（standards＝金庫）。
    # 公開かどうかは Noesis では判定しない: needs_policy で ControlDeck の判定済みの policy を連携の鍵で受けたものだけ入る
    Shard("standards_public", "規格（公開）", state="index_only", needs_policy=True, builtin=True),
    Shard("patents_vault", "特許（案件）", vault=True, builtin=True),
    Shard("ideas_vault", "アイデア", vault=True, builtin=True),
)
_BUILTIN = {s.id: s for s in BUILTIN}


def root() -> Path:
    path = data_dir() / "knowledge"
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    return path


def _conf_path() -> Path:
    return root() / "shards.json"


def is_vault_id(shard_id: str) -> bool:
    """名前だけで金庫と決まるもの（作る側が公開と言い張っても金庫にする）。"""
    b = _BUILTIN.get(shard_id)
    return bool(b.vault) if b else (shard_id.endswith("_vault") or shard_id == "standards")


def _read() -> dict:
    try:
        raw = json.loads(_conf_path().read_text("utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(conf: dict) -> None:
    """設定の書き込みは書き手（writer.write_file）へ寄せる。tmp→置き換え・設定の覚えの破棄・書き込みの記録を 1 か所で持つ。"""
    from noesis import writer

    writer.write_file(_conf_path(), json.dumps(conf, ensure_ascii=False, indent=1), name="knowledge.registry")


def _make(sid: str, raw: dict) -> Shard | None:
    base = _BUILTIN.get(sid)
    state = raw.get("state") if raw.get("state") in STATES else (base.state if base else "index_only")
    if base:
        return Shard(base.id, base.label, base.vault, state, base.needs_policy, True)
    if not _ID.match(sid):
        return None
    return Shard(sid, str(raw.get("label") or sid)[:40], is_vault_id(sid) or bool(raw.get("vault")), state, bool(raw.get("needs_policy")), False)


def load() -> dict[str, Shard]:
    with _lock:
        conf = _read()
        out = {s.id: s for s in BUILTIN}
        for sid, raw in (conf.get("shards") or {}).items():
            if isinstance(raw, dict) and (sh := _make(str(sid), raw)):
                out[sh.id] = sh
        return out


def options() -> dict:
    raw = _read().get("options") or {}
    out = dict(OPTION_DEFAULTS)
    for k, (lo, hi) in {"max_open_bodies": (1, 16), "idle_seconds": (5, 3600)}.items():
        try:
            out[k] = max(lo, min(hi, int(raw.get(k, out[k]))))
        except (TypeError, ValueError):
            pass
    return out


def get(shard_id: str) -> Shard:
    sh = load().get(shard_id)
    if sh is None:
        raise ShardError("その分野はありません", 404)
    return sh


def shard_dir(shard_id: str) -> Path:
    """分野の DB の置き場（data/knowledge/<id>/）。id は検証済みの形だけ・置き場の中を確かめる。"""
    if not _ID.match(shard_id):
        raise ShardError("分野の名前が正しくありません")
    path = inside(root() / shard_id)
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    return path


def set_state(shard_id: str, state: str) -> Shard:
    if state not in STATES:
        raise ShardError("状態は resident・index_only・dormant のどれかです")
    sh = get(shard_id)
    with _lock:
        conf = _read()
        entry = (conf.setdefault("shards", {})).setdefault(shard_id, {})
        entry["state"] = state
        _write(conf)
    return get(sh.id)


def add(shard_id: str, label: str, *, vault: bool = False, needs_policy: bool = False) -> Shard:
    shard_id = str(shard_id or "").strip()
    if not _ID.match(shard_id):
        raise ShardError("分野の名前は英小文字で始まる英数字と _ の 2〜31 文字です")
    if shard_id in load():
        raise ShardError("その分野はもうあります", 409)
    vault = vault or is_vault_id(shard_id)
    with _lock:
        conf = _read()
        (conf.setdefault("shards", {}))[shard_id] = {"label": str(label or shard_id)[:40], "vault": vault, "needs_policy": bool(needs_policy), "state": "index_only"}
        _write(conf)
    return get(shard_id)


# 分野ごとの容量の上限（DB の大きさ・原本の置き場の大きさ）と、最後に測った大きさの記録。上限が無い分野は測らない。値は MB。
LIMIT_DEFAULTS = {"books": {"db_mb": 40960, "artifacts_mb": 30720}}


def limits(shard_id: str) -> dict:
    """分野の容量の上限（設定があれば設定、なければ既定。上限を持たない分野は空）。"""
    base = dict(LIMIT_DEFAULTS.get(shard_id, {}))
    raw = ((_read().get("shards") or {}).get(shard_id) or {}).get("limits")
    if isinstance(raw, dict):
        for k in base:
            try:
                base[k] = max(1, int(raw[k]))
            except (KeyError, TypeError, ValueError):
                pass
    return base


def set_limits(shard_id: str, **kv) -> dict:
    get(shard_id)
    with _lock:
        conf = _read()
        entry = (conf.setdefault("shards", {})).setdefault(shard_id, {})
        cur = entry.setdefault("limits", {})
        for k, v in kv.items():
            if k in LIMIT_DEFAULTS.get(shard_id, {}) and v is not None:
                cur[k] = max(1, int(v))
        _write(conf)
    return limits(shard_id)


def usage(shard_id: str) -> dict:
    """最後に測った大きさの記録（quota.measure が書く）。"""
    raw = ((_read().get("shards") or {}).get(shard_id) or {}).get("usage")
    return dict(raw) if isinstance(raw, dict) else {}


def record_usage(shard_id: str, value: dict) -> None:
    """大きさの記録を書く（中身が同じなら writer.write_file が書き直さない）。"""
    with _lock:
        conf = _read()
        entry = (conf.setdefault("shards", {})).setdefault(shard_id, {})
        if entry.get("usage") == value:
            return
        entry["usage"] = value
        _write(conf)


def set_options(**kv) -> dict:
    with _lock:
        conf = _read()
        cur = conf.setdefault("options", {})
        for k, v in kv.items():
            if k in OPTION_DEFAULTS and v is not None:
                cur[k] = v
        _write(conf)
    return options()
