"""同期の設定の文書（sources・connectors・channels）が「取得先を大きく減らす」置き換えを当てない守り（2026-12-02 の事故の再発防止）。

事故: 移行の途中、空の機械（記事 0 件・既定の取得先だけ）が正本になり、突き合わせで勝って、0.2.10 の同期が sources.json をファイル丸ごとで置き換えた。
推論 PC の取得先が rss 460 → 2・github 21 → 1・categories 400 → 0 に減った。項目ごとの合わせ（config_merge）は「手元が分かれたあとに変えていない」とき相手の文書を
そのまま採るので、ここでは防げない。そこで**文書を手元へ書く直前（replica._apply_config）の 1 か所**で、項目数の減り方を見て止める。

- 止める条件（`shrink_reason`）: 項目が半分以下になり 3 件以上減る、または 50 件以上減る。または、相手の文書が既定の件数以下で、手元にデータ（記事）があり、手元の方が多い
  （記事 0 件の機械の既定の文書が、データのある機械の文書を置き換えない）。
- 止めた文書は `news/config-blocked.json` に本文ごと残す（捨てない）。要対応に「取得先が大きく減る変更を止めました」と出し、利用者が確かめて
  「当てる」（`apply`）か「捨てる」（`dismiss`）。同じ本文は何度来ても 1 件のまま（書き込みも増やさない）。
- 純粋な判定（`item_count`・`shrink_reason`）と、止めた物の保存・読み出しだけ。外へは出ない。
"""
from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timezone

from noesis import writer
from noesis.config import data_dir

logger = logging.getLogger(__name__)

GUARDED = ("sources", "connectors", "channels")
SOURCE_LISTS = ("rss", "pages", "github", "codeberg", "reddit", "discourse")
HALF_AND_AT_LEAST = 3          # 半分以下になり、かつこの件数以上減る
DROP_AT_LEAST = 50             # 半分でなくても、これだけ減る
NAMES = {"sources": "取得先（sources）", "connectors": "取得の入口（connectors）", "channels": "検索テーマ（channels）"}


def item_count(name: str, doc: object) -> int:
    """文書の「項目の数」（取得先の数）。sources は rss・pages・github・codeberg・reddit・discourse の合計。"""
    if not isinstance(doc, dict):
        return 0
    if name == "sources":
        return sum(len(doc[k]) for k in SOURCE_LISTS if isinstance(doc.get(k), list))
    if name == "connectors":
        c = doc.get("connectors")
        return len(c) if isinstance(c, dict) else 0
    if name == "channels":
        c = doc.get("channels")
        return len(c) if isinstance(c, list) else 0
    return 0


def default_count(name: str) -> int:
    from noesis import channels, sources

    if name == "sources":
        return item_count("sources", sources.DEFAULT_CONFIG)
    if name == "channels":
        return len(channels.DEFAULT_CHANNELS)
    return 0


def shrink_reason(name: str, cur: object, new: object, *, has_data: bool = False) -> str | None:
    """置き換えを止める理由（止めないなら None）。cur は手元の文書、new は来た文書。"""
    if name not in GUARDED:
        return None
    a, b = item_count(name, cur), item_count(name, new)
    if b >= a:
        return None
    if a - b >= DROP_AT_LEAST or (b * 2 <= a and a - b >= HALF_AND_AT_LEAST):
        return f"{a} 件 → {b} 件に減る"
    if has_data and name != "connectors" and b <= default_count(name) and a > b:
        return f"{a} 件 → {b} 件（既定の文書）。手元にはデータがあります"
    return None


def _path():
    return data_dir() / "news" / "config-blocked.json"


def blocked() -> dict:
    try:
        d = json.loads(_path().read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(d: dict) -> None:
    writer.write_file(_path(), json.dumps(d, ensure_ascii=False, indent=1), name="news.config_blocked", user=False)


def record(name: str, body: str, reason: str, cur_n: int, new_n: int) -> bool:
    """止めた文書を残す。同じ本文なら何もしない。新しく残したら True。"""
    d = blocked()
    sha = hashlib.sha256(body.encode("utf-8")).hexdigest()
    if d.get(name, {}).get("sha") == sha:
        return False
    d[name] = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "sha": sha, "reason": reason, "from": cur_n, "to": new_n, "body": body}
    _save(d)
    logger.warning("取得先が大きく減る変更を止めました（%s: %s）。要対応に出します", name, reason)
    return True


def summary() -> list[dict]:
    """要対応・診断用（本文は載せない）。"""
    return [{"name": n, "at": v.get("at"), "reason": v.get("reason"), "from": v.get("from"), "to": v.get("to")} for n, v in sorted(blocked().items())]


def dismiss(name: str) -> bool:
    d = blocked()
    if name not in d:
        return False
    d.pop(name)
    _save(d)
    return True


def apply(name: str) -> bool:
    """利用者が確かめて当てる（止めずに書く）。当てたら止めた記録を消す。"""
    from noesis import replica, replication

    d = blocked()
    if name not in d:
        return False
    replica._apply_config(name, d[name]["body"], force=True)  # noqa: SLF001
    replication.refresh_configs(force=True)
    dismiss(name)
    return True


def guard(name: str, body: str) -> bool:
    """文書 name の本文 body を手元へ書いてよいか。止めたら False（要対応の記録を残す）。"""
    if name not in GUARDED:
        return True
    try:
        from noesis import replication

        cur_body = replication._config_body(name)  # noqa: SLF001
        if cur_body is None:
            return True
        cur, new = json.loads(cur_body), json.loads(body)
    except (ValueError, OSError):
        return True
    has_data = _has_articles()
    reason = shrink_reason(name, cur, new, has_data=has_data)
    if reason is None:
        return True
    record(name, body, reason, item_count(name, cur), item_count(name, new))
    return False


def _has_articles() -> bool:
    try:
        from noesis import replication

        con = replication.ro()
        try:
            return con.execute("SELECT 1 FROM news_items LIMIT 1").fetchone() is not None
        finally:
            con.close()
    except Exception:  # noqa: BLE001 - 判定の補助。読めなければ「データなし」として、件数の条件だけで判定する
        return False
