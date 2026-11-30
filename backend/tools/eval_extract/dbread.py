"""DB の抽出結果を記事ごとに読む（読み取り専用: sqlite の mode=ro。何も書かない）。

物: article_entities → entities（＋別名 entity_aliases・Wikidata の名前と別名 entity_wikidata・名寄せで消えた物の名前 entity_merges）。
関係: relationships のうち、この記事の文書（news_documents）に根拠（evidences）がある行。co_occurs（集計が作る）は除く。
  記事ごとの根拠の段階（tier）・根拠の確かさ・原文に照合できたか（grounded）を添える。
主張: claims（article_id）。
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from pathlib import Path
from urllib.parse import urlsplit

from qnapnewshub import ztext

from . import names


def db_path(data: str) -> Path:
    base = Path(data).expanduser() if data else (
        Path(os.environ["NEWSHUB_DATA"]).expanduser() if os.environ.get("NEWSHUB_DATA") else Path.home() / ".local" / "share" / "qnapnewshub")
    base = base.resolve()
    return base if base.is_file() else base / "news" / "news.sqlite3"


def open_ro(path: Path) -> sqlite3.Connection:
    if not path.is_file():
        raise FileNotFoundError(f"{path} がありません")
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _json_list(text: str) -> list[str]:
    try:
        v = json.loads(text or "[]")
    except json.JSONDecodeError:
        return []
    return [str(x) for x in v] if isinstance(v, list) else []


def media_keys(conn: sqlite3.Connection) -> set[str]:
    """媒体名のキー: DB 全体の記事の取得元の名前（news_items.source）と、記事の URL のホスト名の主要部。"""
    out: set[str] = set()
    for (src,) in conn.execute("SELECT DISTINCT source FROM news_items"):
        out |= names.variants(src)
    for (url,) in conn.execute("SELECT DISTINCT substr(url, 1, 120) FROM news_items"):
        host = (urlsplit(url).hostname or "").lower()
        parts = [p for p in host.split(".") if p not in ("www", "com", "jp", "net", "org", "co", "io", "news")]
        if parts:
            out |= names.variants(parts[-1] if len(parts) == 1 else parts[0]) | names.variants(".".join(parts))
    return out


def article_head(conn: sqlite3.Connection, aid: int) -> dict | None:
    row = conn.execute("SELECT id, title, summary, source, extract_v, url FROM news_items WHERE id = ?", (aid,)).fetchone()
    if row is None:
        return None
    body = conn.execute("SELECT body FROM news_body WHERE item_id = ? AND state = 1", (aid,)).fetchone()
    text = ""
    if body is not None:
        try:
            text = ztext.unpack(body[0])
        except ValueError:
            text = ""
    return {"id": row["id"], "title": row["title"], "summary": row["summary"], "source": row["source"], "extract_v": row["extract_v"],
            "body_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest() if text else "", "body": text}


def entities_of(conn: sqlite3.Connection, aid: int) -> list[dict]:
    rows = conn.execute(
        "SELECT e.id, e.name, e.type, e.article_count FROM article_entities ae JOIN entities e ON e.id = ae.entity_id "
        "WHERE ae.article_id = ? ORDER BY e.article_count DESC, e.id", (aid,)).fetchall()
    out = []
    for r in rows:
        eid = r["id"]
        surface = [r["name"]]
        surface += [a[0] for a in conn.execute("SELECT alias FROM entity_aliases WHERE entity_id = ?", (eid,))]
        surface += [a[0] for a in conn.execute("SELECT loser_name FROM entity_merges WHERE winner_id = ? AND undone_at IS NULL", (eid,))]
        for w in conn.execute("SELECT label_ja, label_en, aliases FROM entity_wikidata WHERE entity_id = ? AND status = 'linked'", (eid,)):
            surface += [w["label_ja"], w["label_en"]] + _json_list(w["aliases"])
        out.append({"id": eid, "name": r["name"], "type": r["type"], "article_count": r["article_count"],
                    "keys": names.surface_keys(s for s in surface if s), "own_keys": names.variants(r["name"])})
    return out


def relations_of(conn: sqlite3.Connection, aid: int) -> list[dict]:
    rows = conn.execute(
        "SELECT r.id, r.subject_id, r.object_id, r.type, r.confidence, r.status, r.evidence_count, "
        "ev.tier, ev.grounded, ev.confidence AS ev_conf "
        "FROM relationships r JOIN evidences ev ON ev.relationship_id = r.id "
        "JOIN news_documents nd ON nd.document_id = ev.document_id "
        "WHERE nd.news_item_id = ? AND r.type != 'co_occurs'", (aid,)).fetchall()
    return [{"id": r["id"], "s": r["subject_id"], "o": r["object_id"], "type": r["type"], "conf": r["confidence"], "status": r["status"],
             "evidence_count": r["evidence_count"], "tier": r["tier"] or ("exact" if r["grounded"] else "none"),
             "grounded": bool(r["grounded"]), "ev_conf": r["ev_conf"]} for r in rows]


def claims_of(conn: sqlite3.Connection, aid: int) -> list[dict]:
    return [{"kind": r["kind"], "text": r["text"], "value": r["value"], "entity_id": r["entity_id"]}
            for r in conn.execute("SELECT kind, text, value, entity_id FROM claims WHERE article_id = ?", (aid,))]
