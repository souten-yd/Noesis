"""正本と写しの同期の土台（正本側の変更の記録・配る API の中身・役割の設定）。設計は docs/REPLICATION.md（正）。段 R1。

- **役割の設定**: `data_dir/replication.json`（役割 primary｜replica｜none・世代 epoch・cluster_id・好みの正本・相手の URL・applied_seq）。書き込みは writer.write_file。
  起動の最初に読む（replica.boot）。1 つの機械は 1 つの役割だけ。正本の API（changes・status・snapshot）を初めて呼ばれたとき、役割が none なら primary になり cluster_id を作る。
- **変更の記録 repl_log**: 同期する全部の表（sqlite_master から作る。EXCLUDE と全文検索の影の表を除く）に INSERT・UPDATE・DELETE の trigger を足し、
  `repl_log(seq AUTOINCREMENT, tbl, pk, op, at, UNIQUE(tbl, pk))` に 1 行を書く（同じ行は最新の 1 行に圧縮＝古い行を消して入れ直す。消した行は op='delete' の墓標で 90 日残す）。
  pk は主キーの JSON の配列（複合キーも同じ形。主キーが無い表は rowid）。写しが取り込むあいだは repl_meta の mute の行で trigger を止める（写しの側で記録を二重に書かない）。
- **配る**（changes）: 記録の行のいまの中身を読んで返す。許された区分（トークンの sens）の外の行は、中身を出さず delete として返す（写しに古い写しがあっても消える）。
  since が墓標の切れ（floor）より古い・最新より大きいなら reset=true（全部の取り直し）。
- **全部の取り直しの写真**（snapshot）: `VACUUM INTO` の一貫した写しから、機械ごとの表（jobs・news_tr_cache）と許されない区分の行を消した版。その時の seq は写真の中の repl_log から読む。
- **設定の文書**: sources.json・connectors.json・channels.json・prefs.json と auth の users を「文書」（版つき）として repl_log に `config:<名前>` で載せる（変わったことは配るとき中身の hash で見つける）。
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from noesis import filecache, timeutil, writer
from noesis.config import data_dir

logger = logging.getLogger("noesis.replication")

CONFIG_NAME = "replication.json"
ROLES = ("none", "primary", "replica")
TOMBSTONE_DAYS = 90
ACKED_KEEP_SECONDS = 86400      # 写しが受け取り終えた記録も、この間は残す（写しが少し前の状態へ戻っても、取り直しにしない）
STALE_LOG_ROWS = 10_000      # もう配らない表の記録を 1 回に消す数（一度に全部だと、数十万行の書き込みになる。5 万行で 22MB だった）
APPLIED_OPS_DAYS = 180      # 正本が受けた写しの操作の id を覚えておく日数（同じ id を 2 回当てない）
PAGE_DEFAULT, PAGE_MAX = 500, 2000
PAGE_BYTES = 8 * 1024 * 1024      # 1 ページの中身の大きさの目安（記事の本文が大きいとき件数より先にここで切る）
# 同期しない表（設計 2 章）。全文検索の影の表は名前で見分ける（_FTS と仮想表の接頭辞）。
# あとから足す「同期しない表」は、ここへ書かずに名前へ fts を入れる: 起動できずに前の版へ戻ったとき、前の版はこの一覧の追加を知らず、
# 同期の対象と数えて相手へ配ってしまう（相手は「手元に無い表」で全部の取り直しを繰り返す）
EXCLUDE = frozenset({"change_log", "repl_log", "repl_meta", "repl_docs", "repl_applied_ops", "jobs", "news_tr_cache", "ana_topic", "sqlite_sequence"})
LOCAL_NOW = ("ana_topic", "ana_topic_src")      # 前の版では同期していた表。いまは機械ごとに記事から作る。前の版の正本から届いた行は読み飛ばす
_FTS = re.compile(r"(^|_)fts(_|$)")
# 別の表の行を指す列 → 指された表。指された行が「許されない区分」なら、この行も渡さない（別名・要約・引用から機密の物の名前が漏れない）
REF_COLUMNS = {"entity_id": "entities", "subject_id": "entities", "object_id": "entities", "claim_id": "claims", "measurement_id": "measurements", "document_id": "documents"}
SENS_TABLES = ("entities", "claims", "measurements", "documents", "knowledge_mentions")      # knowledge_mentions: 金庫の本から来た根拠（Atlas）は、許されない写しへ渡さない
CONFIGS = ("sources", "connectors", "channels", "prefs", "settings", "users", "muted", "station")
_CONFIG_FILES = {"sources": "sources.json", "connectors": "connectors.json", "channels": "channels.json", "prefs": "prefs.json", "settings": "settings.json",
                 "muted": "muted.json", "station": "station.json"}      # muted＝利用者が外した語・station＝今日の局の設定（4.8 の表）
SIMPLE_DOCS = ("muted", "station")      # 項目ごとの合わせはしない小さな文書（突き合わせでは勝った側を採る）
# 段 R3 で足した項目: fence（書き込みを止めている印。kind=switch｜yield）・promoted_at・last_seen_primary_seq（昇格のとき最後に取り込んでいた seq＝相手と最後に合っていた seq）・
# promote_seconds（0 は既定の 10 分）・preferred_at（好みの正本を決めた時刻。新しい方を採る）・notice（要対応に出す知らせ 1 行）・merge（突き合わせの途中の印）・last（直近の切り替え・突き合わせの結果）・peer_seen（相手の版と最後に届いた時刻）
DEFAULT = {"v": 1, "role": "none", "epoch": 0, "cluster_id": "", "preferred": "", "peer": {"url": "", "name": "", "enabled": True}, "applied_seq": 0, "updated_at": "",
           "fence": None, "promoted_at": "", "last_seen_primary_seq": 0, "promote_seconds": 0, "preferred_at": "", "notice": None, "merge": None, "last": None, "peer_seen": None}
_NOW_SQL = "strftime('%Y-%m-%dT%H:%M:%SZ','now')"
_MUTE = "(SELECT 1 FROM repl_meta WHERE k = 'mute') IS NULL"


class ReplicationError(Exception):
    """利用者に見せてよい理由つきの失敗。status は API の応答の状態。"""

    def __init__(self, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.message = message
        self.status = status


# ---- 役割の設定（replication.json） ----

def config_path() -> Path:
    return data_dir() / CONFIG_NAME


def _default() -> dict:
    return json.loads(json.dumps(DEFAULT))


def load() -> dict:
    """設定（無ければ role=none の既定）。読めない・形が違うときは壊れたファイルを .corrupt へ退避して既定に落とす（握りつぶさず、ログに残す）。"""
    path = config_path()

    def build() -> dict:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict) or raw.get("role") not in ROLES:
                raise ValueError("形が正しくありません")
        except FileNotFoundError:
            return _default()
        except (OSError, ValueError) as exc:
            logger.error("replication.json を読めません（%s）。壊れたファイルは .corrupt へ退避して、役割 none として続けます", exc)
            try:
                os.replace(path, path.with_suffix(".json.corrupt"))
            except OSError:
                pass
            return _default()
        out = _default()
        out.update({k: raw[k] for k in DEFAULT if k in raw and k != "peer"})
        out["peer"] = {**DEFAULT["peer"], **(raw.get("peer") if isinstance(raw.get("peer"), dict) else {})}
        return out
    return filecache.get(path, build)


def _config_job(fn):
    """設定（replication.json）を「読んで、直して、書く」までを、書き手のスレッドの 1 つの仕事として行う（書き手は 1 本なので、間に別の書き込みが入らない）。
    ここに錠を使わない: 錠を持って書き手を待つ者と、書き手の中（写しの差し替え）で同じ錠を待つ者が重なると、書き手が永久に止まり、記事の保存も全部止まる（2026-12-25 に再現）。"""
    return writer.run("replication.config", fn, user=False)


def save(patch: dict) -> dict:
    """patch を重ねて書く（原子的。writer.write_file）。"""
    return _config_job(lambda: _save_now(patch))


def _save_now(patch: dict) -> dict:
    cur = load()
    new = {**cur, **{k: v for k, v in patch.items() if k in DEFAULT and k != "peer"}}
    if "peer" in patch:
        new["peer"] = {**cur["peer"], **patch["peer"]}
    new["updated_at"] = timeutil.now_iso()
    writer.write_file(config_path(), json.dumps(new, ensure_ascii=False, indent=1), name="replication.config", user=False)
    return new


def save_if(cond, patch: dict) -> dict | None:
    """いまの設定が条件に合うときだけ書く（読むのと書くのを 1 つの仕事で行う）。見張りが古い読みのまま役割を上書きする競合を防ぐ（段 R3）。合わなければ None。"""
    return _config_job(lambda: _save_now(patch) if cond(load()) else None)


def role() -> str:
    return load()["role"]


def is_replica() -> bool:
    """写しか（取得・分析をしない。rest.blocks_fetch・blocks_analysis・service が見る。stat 1 回）。"""
    return load()["role"] == "replica"


def fence_state(cfg: dict | None = None) -> dict | None:
    """書き込みを止めている印（段 R3。予定した切り替えの間・突き合わせで負けた側）。切り替えの印は期限（until・エポック秒）で自然に切れる。突き合わせで負けた側（yield）は、勝った側が戻すまで解けない。"""
    cfg = cfg or load()
    f = cfg.get("fence")
    if not isinstance(f, dict) or cfg.get("role") != "primary":      # 止めは正本のもの（写しは止める物が無い。役割が替わったあとに古い止めが残っても効かない）
        return None
    if f.get("kind") == "switch" and time.time() > float(f.get("until") or 0):
        return None
    return f


def fenced() -> bool:
    return fence_state() is not None


def is_passive() -> bool:
    """取得・分析・保守をしない機械か: 写し、または書き込みを止めている正本（段 R3）。"""
    cfg = load()
    return cfg["role"] == "replica" or fence_state(cfg) is not None


def ensure_primary() -> dict:
    """正本の API が呼ばれたとき: 役割が none なら primary にして cluster_id を作る。写しなら断る（写しは配らない）。"""
    cfg = load()
    if cfg["role"] == "primary" and cfg["cluster_id"]:
        return cfg
    refuse = "この Noesis は写しなので、データを配りません（正本から取ってください）"
    if cfg["role"] == "replica":
        raise ReplicationError(refuse)

    def do() -> dict:
        cfg = load()
        if cfg["role"] == "replica":
            raise ReplicationError(refuse)
        if cfg["role"] != "primary" or not cfg["cluster_id"]:
            new = {**cfg, "role": "primary", "cluster_id": cfg["cluster_id"] or str(uuid.uuid4()), "epoch": max(1, int(cfg["epoch"] or 0)), "updated_at": timeutil.now_iso()}
            writer.write_file(config_path(), json.dumps(new, ensure_ascii=False, indent=1), name="replication.config", user=False)
            logger.info("正本になりました（組 %s・世代 %s）", new["cluster_id"][:8], new["epoch"])
            return new
        return cfg
    return _config_job(do)


# ---- 表の一覧と trigger ----

def _qi(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def sync_tables(q) -> dict[str, dict]:
    """同期する表 → {cols, pk, rowid, sens, refs}。q(sql, *args) は行の配列を返す関数。"""
    rows = q("SELECT name, sql FROM sqlite_master WHERE type = 'table'")
    virtual = [n for n, s in rows if s and s.upper().startswith("CREATE VIRTUAL")]
    out: dict[str, dict] = {}
    for name, _sql in rows:
        if name.startswith("sqlite_") or name in EXCLUDE or _FTS.search(name) or any(name == v or name.startswith(v + "_") for v in virtual):
            continue
        info = q(f"PRAGMA table_info({_qi(name)})")
        cols = [r[1] for r in info]
        pk = [r[1] for r in sorted((r for r in info if r[5]), key=lambda r: r[5])]
        out[name] = {"cols": cols, "pk": pk or ["rowid"], "rowid": not pk, "sens": "sensitivity" in cols,
                     "refs": {c: REF_COLUMNS[c] for c in cols if c in REF_COLUMNS and REF_COLUMNS[c] != name}}
    return out


def q_sqlalchemy(conn):
    return lambda sql, *a: conn.exec_driver_sql(sql, a).fetchall()


def q_sqlite(con: sqlite3.Connection):
    return lambda sql, *a: con.execute(sql, a).fetchall()


def _pk_expr(tab: dict, ref: str) -> str:
    return "json_array(" + ", ".join(f"{ref}.rowid" if c == "rowid" else f"{ref}.{_qi(c)}" for c in tab["pk"]) + ")"


def install(conn) -> None:
    """repl_log・repl_meta・repl_docs と、同期する全部の表の trigger を用意する（冪等。conn は SQLAlchemy の Connection。db._open から）。
    古い DB にも同じ作りで足す。claims の作り直し（db._rebuild_claims）で消えた trigger も、ここで戻る。"""
    conn.exec_driver_sql("CREATE TABLE IF NOT EXISTS repl_log (seq INTEGER PRIMARY KEY AUTOINCREMENT, tbl TEXT NOT NULL, pk TEXT NOT NULL, op TEXT NOT NULL, at TEXT NOT NULL, UNIQUE (tbl, pk))")
    conn.exec_driver_sql("CREATE TABLE IF NOT EXISTS repl_meta (k TEXT PRIMARY KEY, v TEXT NOT NULL)")
    conn.exec_driver_sql("CREATE TABLE IF NOT EXISTS repl_applied_ops (id TEXT PRIMARY KEY, at TEXT NOT NULL, kind TEXT NOT NULL, user_id INTEGER NOT NULL, state TEXT NOT NULL, status INTEGER NOT NULL DEFAULT 0, detail TEXT NOT NULL DEFAULT '')")
    conn.exec_driver_sql("CREATE TABLE IF NOT EXISTS repl_docs (name TEXT PRIMARY KEY, ver INTEGER NOT NULL, sha TEXT NOT NULL, body TEXT NOT NULL, at TEXT NOT NULL)")
    if conn.exec_driver_sql("SELECT 1 FROM repl_meta WHERE k = 'floor'").first() is None:
        # 記録の始まり: seq 1 の印（op='origin'。配らない・消さない）。これより前の変更は記録が無いので、since がこれ未満の写しは全部の取り直し
        conn.exec_driver_sql(f"INSERT OR IGNORE INTO repl_log (tbl, pk, op, at) VALUES ('_origin', '[]', 'origin', {_NOW_SQL})")
        conn.exec_driver_sql("INSERT OR IGNORE INTO repl_meta (k, v) VALUES ('floor', '1')")
    for name in LOCAL_NOW:
        for op in "iud":
            conn.exec_driver_sql(f"DROP TRIGGER IF EXISTS trg_repl_{name}_{op}")
    have = {r[0] for r in conn.exec_driver_sql("SELECT name FROM sqlite_master WHERE type = 'trigger' AND name LIKE 'trg_repl_%'").fetchall()}
    for name, tab in sync_tables(q_sqlalchemy(conn)).items():
        t = _qi(name)

        def put(op: str, ref: str) -> str:
            # DELETE してから INSERT（INSERT OR REPLACE にしない）: trigger の中の OR 句は、引き金になった文の OR 句（OR IGNORE・ON CONFLICT DO UPDATE など）に上書きされ、
            # 記録が落ちる・UNIQUE で書き込みごと失敗するため（2026-12-01 の試験で発見。SQLite の trigger の決まり）
            pk = _pk_expr(tab, ref)
            return f"DELETE FROM repl_log WHERE tbl = '{name}' AND pk = {pk}; INSERT INTO repl_log (tbl, pk, op, at) VALUES ('{name}', {pk}, '{op}', {_NOW_SQL});"

        if f"trg_repl_{name}_i" not in have:
            conn.exec_driver_sql(f"CREATE TRIGGER trg_repl_{name}_i AFTER INSERT ON {t} WHEN {_MUTE} BEGIN {put('upsert', 'NEW')} END")
        if f"trg_repl_{name}_u" not in have:      # 主キーが変わったら、古い主キーの墓標も残す
            old, new = _pk_expr(tab, "OLD"), _pk_expr(tab, "NEW")
            old_gone = (f"DELETE FROM repl_log WHERE tbl = '{name}' AND pk = {old} AND {old} IS NOT {new}; "
                        f"INSERT INTO repl_log (tbl, pk, op, at) SELECT '{name}', {old}, 'delete', {_NOW_SQL} WHERE {old} IS NOT {new};")
            conn.exec_driver_sql(f"CREATE TRIGGER trg_repl_{name}_u AFTER UPDATE ON {t} WHEN {_MUTE} BEGIN {old_gone} {put('upsert', 'NEW')} END")
        if f"trg_repl_{name}_d" not in have:
            conn.exec_driver_sql(f"CREATE TRIGGER trg_repl_{name}_d AFTER DELETE ON {t} WHEN {_MUTE} BEGIN {put('delete', 'OLD')} END")


_acks: dict[str, tuple[int, str]] = {}      # 写し（鍵の番号）→（取り込み終えた seq, 最後に来た時刻）。trim が repl_meta の acks へ残す


def note_ack(who: str, since: int) -> None:
    """写しが since を付けて続きを取りに来た＝そこまでは取り込み終えている（メモリに覚えるだけ）。"""
    _acks[str(who)] = (int(since), datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))


def trim(db) -> int:
    """要らなくなった記録を消し、消した最大の seq を floor にする（まとめ書きの中から。コミットは呼ぶ側）。floor 未満の since の写しは全部の取り直しになる。
    - 全部の写しが受け取り終えて 1 日たった記録は消す（二度と読まれない。floor 以下の upsert の行が永久に残り、記録が DB で最大の表になっていた。2026-12-25）。
      ただし突き合わせ（replication_merge）が読む表と設定の文書の記録は残す: 分かれた 2 台は、最後に合っていた所からあとの記録で足し合わせるので、
      ここで消すと負けた側の書いた分が黙って落ちる。残る分は 1 行に 1 件で、表の大きさより増えない（実データで全体の 1 割）。
    - 受け取りの分からない写しがある間は、TOMBSTONE_DAYS より古い墓標だけを消す。"""
    from sqlalchemy import bindparam, text

    from noesis import auth
    from noesis.replication_merge import HANDLED

    now = datetime.now(timezone.utc)

    def ago(**kw) -> str:
        return (now - timedelta(**kw)).strftime("%Y-%m-%dT%H:%M:%SZ")
    db.execute(text("DELETE FROM repl_applied_ops WHERE at < :cut AND state != 'applying'"), {"cut": ago(days=APPLIED_OPS_DAYS)})      # 送り箱の id の覚え（R2）
    stale = db.execute(text("DELETE FROM repl_log WHERE seq IN (SELECT seq FROM repl_log WHERE tbl IN :tbl LIMIT :n)").bindparams(bindparam("tbl", expanding=True)),
                   {"tbl": list(LOCAL_NOW), "n": STALE_LOG_ROWS}).rowcount or 0      # もう配らない表の記録。floor は動かさない（写しは読み飛ばすだけ）
    cut = ago(days=TOMBSTONE_DAYS)
    live = auth.active_peer_tokens(cut)
    saved = db.execute(text("SELECT v FROM repl_meta WHERE k = 'acks'")).scalar()
    acks = {w: a for w, a in {**{w: tuple(a) for w, a in json.loads(saved or "{}").items()}, **_acks}.items() if a[1] >= cut and w in live}      # 取り消した鍵・ずっと来ない写しは待たない
    if acks:
        db.execute(text("INSERT INTO repl_meta (k, v) VALUES ('acks', :v) ON CONFLICT(k) DO UPDATE SET v = excluded.v"), {"v": json.dumps(acks)})
    settled, tomb = db.execute(text("SELECT MAX(CASE WHEN at < :day THEN seq END), MAX(CASE WHEN op = 'delete' AND at < :cut THEN seq END) FROM repl_log"),
                               {"day": ago(seconds=ACKED_KEEP_SECONDS), "cut": cut}).one()
    done = min(int(settled or 0), min(a[0] for a in acks.values())) if acks and live <= acks.keys() else 0
    n = 0
    if tomb and int(tomb) > done:
        n += db.execute(text("DELETE FROM repl_log WHERE op = 'delete' AND at < :cut"), {"cut": cut}).rowcount or 0
    if done:
        n += db.execute(text("DELETE FROM repl_log WHERE seq <= :s AND tbl NOT IN :keep AND tbl NOT LIKE 'config:%'").bindparams(bindparam("keep", expanding=True)),
                        {"s": done, "keep": [*sorted(HANDLED), "_origin"]}).rowcount or 0
    if n:
        db.execute(text("INSERT INTO repl_meta (k, v) VALUES ('floor', :v) ON CONFLICT(k) DO UPDATE SET v = MAX(CAST(v AS INTEGER), CAST(excluded.v AS INTEGER))"),
                   {"v": str(max(done, int(tomb or 0)))})
    return n + stale


def expire(db, table: str, where: str, args: dict, spans: list[tuple[str, str]]) -> None:
    """期限で消える行（写しも同じ決まりで自分で消すもの）を、墓標を残さずに消す。spans は消える行の pk（JSON）の範囲で、残っている記録もここで消す。"""
    from sqlalchemy import text

    db.execute(text("INSERT OR REPLACE INTO repl_meta (k, v) VALUES ('mute', '1')"))
    db.execute(text(f"DELETE FROM {_qi(table)} WHERE {where}"), args)
    db.execute(text("DELETE FROM repl_meta WHERE k = 'mute'"))
    for lo, hi in spans:
        db.execute(text("DELETE FROM repl_log WHERE tbl = :t AND pk >= :lo AND pk < :hi"), {"t": table, "lo": lo, "hi": hi})


# ---- 読み取り ----

def ro() -> sqlite3.Connection:
    """ニュース DB の読み取りだけの接続（engine を先に開いて、表・trigger が揃ってから）。"""
    from noesis import db as news_db

    news_db.engine()
    con = sqlite3.connect(f"file:{news_db.path()}?mode=ro", uri=True, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA query_only=ON")
    return con


def meta(con: sqlite3.Connection, key: str, default: str = "") -> str:
    try:
        r = con.execute("SELECT v FROM repl_meta WHERE k = ?", (key,)).fetchone()
    except sqlite3.OperationalError:
        return default
    return r[0] if r else default


def latest_seq(con: sqlite3.Connection) -> int:
    r = con.execute("SELECT seq FROM sqlite_sequence WHERE name = 'repl_log'").fetchone()
    return int(r[0]) if r else 0


def enc(v):
    return {"$b": base64.b64encode(v).decode()} if isinstance(v, (bytes, bytearray, memoryview)) else v


def dec(v):
    return base64.b64decode(v["$b"]) if isinstance(v, dict) and "$b" in v else v


def _forbidden(con: sqlite3.Connection, tabs: dict, allowed: frozenset[str]) -> dict[str, set]:
    """許された区分の外の行の id（表ごと）。public が許されているときは「公開でない」を条件に足す（結果は同じ。公開でない行だけの索引 ix_*_restricted が使え、表を全部見ない）。"""
    marks = ",".join("?" * len(allowed))
    narrow = " AND sensitivity <> 'public'" if "public" in allowed else ""
    out: dict[str, set] = {}
    for t in SENS_TABLES:
        out[t] = {r[0] for r in con.execute(f"SELECT id FROM {t} WHERE sensitivity NOT IN ({marks}){narrow}", tuple(allowed))} if t in tabs and tabs[t]["sens"] else set()
    return out


def _row_allowed(tab: dict, row: dict, allowed: frozenset[str], bad: dict[str, set]) -> bool:
    if tab["sens"] and row.get("sensitivity") not in allowed:
        return False
    return all(row.get(col) not in bad[target] for col, target in tab["refs"].items())


# ---- 設定の文書 ----

def _config_body(name: str) -> str | None:
    if name == "users":
        from noesis import auth

        rows = auth._db().execute("SELECT id, username, pw_hash, active, created_at FROM users ORDER BY id").fetchall()  # noqa: SLF001
        return json.dumps([{"id": r[0], "username": r[1], "pw_hash": r[2], "active": r[3], "created_at": r[4]} for r in rows], ensure_ascii=False, separators=(",", ":")) if rows else None
    try:
        text = (data_dir() / "news" / _CONFIG_FILES[name]).read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    if name == "settings":      # 共有の項目だけ配る（機械ごとの項目は載せない。noesis/settings_share.py）
        from noesis import settings, settings_share

        try:
            return settings_share.body(settings.normalize(json.loads(text)))
        except ValueError:      # 壊れた設定は配らない（ConfigError も ValueError）
            return None
    return text


_cfg_checked = [0.0]


def refresh_configs(force: bool = False) -> int:
    """設定の文書の中身の hash を見て、変わっていれば版を上げて repl_log に載せる（配るとき。5 秒に 1 回まで）。変わった数を返す。"""
    now = time.monotonic()
    if not force and now - _cfg_checked[0] < 5:
        return 0
    _cfg_checked[0] = now
    current = {n: b for n in CONFIGS if (b := _config_body(n)) is not None}
    con = ro()
    try:
        have = {r["name"]: r["sha"] for r in con.execute("SELECT name, sha FROM repl_docs")}
    finally:
        con.close()
    changed = {n: b for n, b in current.items() if have.get(n) != hashlib.sha256(b.encode()).hexdigest()}
    if not changed:
        return 0

    def do() -> None:
        from noesis import db as news_db

        with news_db.engine().begin() as conn:
            for n, b in changed.items():
                conn.exec_driver_sql("INSERT INTO repl_docs (name, ver, sha, body, at) VALUES (?, 1, ?, ?, ?) ON CONFLICT(name) DO UPDATE SET ver = ver + 1, sha = excluded.sha, body = excluded.body, at = excluded.at",
                                     (n, hashlib.sha256(b.encode()).hexdigest(), b, timeutil.now_iso()))
                conn.exec_driver_sql(f"INSERT OR REPLACE INTO repl_log (tbl, pk, op, at) VALUES (?, ?, 'upsert', {_NOW_SQL})", (f"config:{n}", json.dumps([n])))
    writer.run("news.replication.configs", do, user=False)
    return len(changed)


def all_configs() -> list[dict]:
    refresh_configs(force=True)
    con = ro()
    try:
        return [{"name": r["name"], "ver": r["ver"], "body": r["body"]} for r in con.execute("SELECT name, ver, body FROM repl_docs ORDER BY name")]
    finally:
        con.close()


# ---- 配る（正本） ----

def status() -> dict:
    cfg = ensure_primary()
    con = ro()
    try:
        return {"role": cfg["role"], "epoch": cfg["epoch"], "cluster_id": cfg["cluster_id"], "latest": latest_seq(con), "floor": int(meta(con, "floor", "1")),
                "tables": len(sync_tables(q_sqlite(con))), "tombstone_days": TOMBSTONE_DAYS, "at": timeutil.now_iso(),
                "configs": {r["name"]: r["ver"] for r in con.execute("SELECT name, ver FROM repl_docs")}}
    finally:
        con.close()


def status_readonly() -> dict:
    """GET /replication/status の中身（段 R3）。役割が何でも 200 で返し、役割を変えない（ensure_primary と違い、none を primary にしない）。写しなら latest は手元の記録の最後で、正本の番号で取り込み済みの位置は applied_seq（遅れはこちらで測る）。"""
    from noesis import __version__, config

    cfg = load()
    out = {"role": cfg["role"], "epoch": cfg["epoch"], "cluster_id": cfg["cluster_id"], "platform": config.platform(), "version": __version__, "at": timeutil.now_iso(),
           "fenced": fence_state(cfg) is not None}
    con = ro()
    try:
        out.update(latest=latest_seq(con), floor=int(meta(con, "floor", "1")), tables=len(sync_tables(q_sqlite(con))), tombstone_days=TOMBSTONE_DAYS)
        if cfg["role"] == "replica":
            # 写しの latest は手元の記録の番号で、正本の番号とは別の数え方。遅れは「正本の latest − 写しの applied_seq」で測る（2026-12-02。
            # ControlDeck が latest どうしを引き算して、実際には無い 206 万件の遅れを出していた）
            v = meta(con, "applied_seq", "")
            out["applied_seq"] = int(v) if v != "" else None
        if cfg["role"] == "primary":
            refresh_configs()
            out["configs"] = {r["name"]: r["ver"] for r in con.execute("SELECT name, ver FROM repl_docs")}
    finally:
        con.close()
    return out


def changes(since: int, limit: int, allowed: frozenset[str], who: str = "") -> dict:
    """設計 3 章の形: {epoch, cluster_id, since, until, latest, has_more, reset, rows:[{seq, tbl, pk, op, row}]}。"""
    cfg = ensure_primary()
    refresh_configs()
    since, limit = max(0, int(since)), max(1, min(int(limit or PAGE_DEFAULT), PAGE_MAX))
    con = ro()
    try:
        con.execute("BEGIN")
        latest, floor = latest_seq(con), int(meta(con, "floor", "1"))
        head = {"epoch": cfg["epoch"], "cluster_id": cfg["cluster_id"], "since": since, "latest": latest}
        if since < floor or since > latest:
            return {**head, "until": since, "has_more": False, "reset": True, "rows": []}
        if who:
            note_ack(who, since)
        tabs = sync_tables(q_sqlite(con))
        bad = _forbidden(con, tabs, allowed)
        log = con.execute("SELECT seq, tbl, pk, op FROM repl_log WHERE seq > ? ORDER BY seq LIMIT ?", (since, limit + 1)).fetchall()
        more = len(log) > limit
        log = log[:limit]
        out: list[dict] = []
        until, size = since, 0
        for seq, tbl, pk, op in log:
            if size > PAGE_BYTES:      # 大きい行が続いたら、ここで 1 ページを閉じる（続きは次のページ）
                more = True
                break
            until = seq
            if tbl == "_origin" or (tbl not in tabs and not tbl.startswith("config:")):
                continue      # 記録の印・いまは同期しない表
            row = None
            if tbl.startswith("config:"):
                d = con.execute("SELECT ver, body FROM repl_docs WHERE name = ?", (tbl[7:],)).fetchone()
                if d is None:
                    continue
                row, op = {"ver": d["ver"], "body": d["body"]}, "upsert"
            elif op == "upsert":
                tab = tabs[tbl]
                where = " AND ".join(f"{'rowid' if c == 'rowid' else _qi(c)} = ?" for c in tab["pk"])
                found = con.execute(f"SELECT {'rowid AS rowid, ' if tab['rowid'] else ''}* FROM {_qi(tbl)} WHERE {where}", json.loads(pk)).fetchone()
                if found is not None and _row_allowed(tab, dict(found), allowed, bad):
                    row = {k: enc(v) for k, v in dict(found).items()}
                else:
                    op = "delete"      # 消えた行・許されない行は delete として渡す（写しに古い写しがあっても消える）
            out.append({"seq": seq, "tbl": tbl, "pk": json.loads(pk), "op": op, "row": row})
            size += len(json.dumps(row, ensure_ascii=False, separators=(",", ":"))) if row else 40
        if not more:
            until = latest      # 記録の最後まで読んだ（この読み取りの時点の最新）
        return {**head, "until": until, "has_more": more, "reset": False, "rows": out}
    finally:
        con.close()


# ---- 全部の取り直しの写真（正本） ----

_snapshot_lock = threading.Lock()


def serving_dir() -> Path:
    p = data_dir() / "replication" / "serving"
    p.mkdir(parents=True, exist_ok=True, mode=0o700)
    return p


def sweep_serving(older_than: float = 3600.0) -> None:
    for f in serving_dir().glob("*"):
        try:
            if time.time() - f.stat().st_mtime > older_than:
                f.unlink()
        except OSError:
            pass


def table_counts(con: sqlite3.Connection) -> dict[str, int]:
    return {t: con.execute(f"SELECT COUNT(*) FROM {_qi(t)}").fetchone()[0] for t in sorted(sync_tables(q_sqlite(con)))}


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def build_snapshot(allowed: frozenset[str]) -> dict:
    """一貫した写真を serving/ に作る。{path, seq, sha256, bytes, counts, epoch, cluster_id}。同時に 1 つだけ（走っていれば ReplicationError 429）。"""
    cfg = ensure_primary()
    if not _snapshot_lock.acquire(blocking=False):
        raise ReplicationError("別の写真を作っている最中です。しばらくして再試行してください", 429)
    dest = serving_dir() / f"{uuid.uuid4().hex}.sqlite3"
    try:
        sweep_serving()
        refresh_configs(force=True)
        from noesis import db as news_db

        news_db.engine()
        src = sqlite3.connect(str(news_db.path()), timeout=60)
        try:
            src.execute("VACUUM INTO ?", (str(dest),))      # 読み取りの 1 つの時点。書き込みを止めない（WAL）
        finally:
            src.close()
        con = sqlite3.connect(str(dest), timeout=60, isolation_level=None)
        try:
            con.execute("PRAGMA foreign_keys=OFF")
            seq = latest_seq(con)      # 写真の中の記録から（写真と同じ時点）
            tabs = sync_tables(q_sqlite(con))
            con.execute("BEGIN")
            for t in ("jobs", "news_tr_cache"):      # 機械ごとの表（同期しない）
                con.execute(f"DELETE FROM {t}")
            bad = _forbidden(con, tabs, allowed)
            for t, ids in bad.items():
                con.execute(f"CREATE TEMP TABLE _bad_{t} (id INTEGER PRIMARY KEY)")
                con.executemany(f"INSERT INTO _bad_{t} VALUES (?)", [(i,) for i in ids])
            for name, tab in tabs.items():      # 先に参照する側（別名・引用・測定の条件）、あとで本体
                for col, target in tab["refs"].items():
                    if bad[target]:
                        con.execute(f"DELETE FROM {_qi(name)} WHERE {_qi(col)} IN (SELECT id FROM _bad_{target})")
            for name, tab in tabs.items():
                if tab["sens"]:
                    con.execute(f"DELETE FROM {_qi(name)} WHERE sensitivity NOT IN ({','.join('?' * len(allowed))})", tuple(allowed))
            con.execute("DELETE FROM repl_log")      # 写しは正本の記録を持たない（seq の続きだけ引き継ぐ）
            con.execute("UPDATE sqlite_sequence SET seq = ? WHERE name = 'repl_log'", (seq,))
            for k, v in (("floor", str(seq)), ("applied_seq", str(seq)), ("cluster_id", cfg["cluster_id"]), ("epoch", str(cfg["epoch"]))):
                con.execute("INSERT OR REPLACE INTO repl_meta (k, v) VALUES (?, ?)", (k, v))
            con.execute("COMMIT")
            counts = {**table_counts(con), **{t: con.execute(f"SELECT COUNT(*) FROM {_qi(t)}").fetchone()[0] for t in LOCAL_NOW
                                              if con.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (t,)).fetchone()}}      # 前の版の写しは、この表も数えて突き合わせる
            con.execute("PRAGMA journal_mode=DELETE")
        finally:
            con.close()
        return {"path": dest, "seq": seq, "sha256": file_sha256(dest), "bytes": dest.stat().st_size, "counts": counts, "epoch": cfg["epoch"], "cluster_id": cfg["cluster_id"]}
    except Exception:
        dest.unlink(missing_ok=True)
        raise
    finally:
        _snapshot_lock.release()


def free_bytes() -> int:
    return shutil.disk_usage(data_dir()).free


# ---- 役割の入れ替え（段 R3）で DB の記録を揃える ----

def rebase_log(seq: int, *, keep_local: bool) -> int:
    """repl_log を、seq の続きから番号を振る状態に揃える（floor=seq。これより前の since の写しは全部の取り直し）。書き手のスレッドで 1 トランザクション。
    keep_local=True（写しが正本へ昇格するとき）: 写しの手元だけの書き込み（正本へ送る待ちの仮の反映・trigger が記録した行）は、新しい番号で記録し直す＝次の写しへ配られる（失われず、配られない食い違いも残らない）。
    戻りは記録し直した行数。"""
    from noesis import db as news_db

    def do() -> int:
        with news_db.engine().begin() as c:
            local = c.exec_driver_sql("SELECT tbl, pk, op FROM repl_log WHERE tbl <> '_origin' ORDER BY seq").fetchall() if keep_local else []
            c.exec_driver_sql("DELETE FROM repl_log")
            c.exec_driver_sql("DELETE FROM sqlite_sequence WHERE name = 'repl_log'")
            c.exec_driver_sql("INSERT INTO sqlite_sequence (name, seq) VALUES ('repl_log', ?)", (int(seq),))
            c.exec_driver_sql("INSERT OR REPLACE INTO repl_meta (k, v) VALUES ('floor', ?)", (str(int(seq)),))
            for tbl, pk, op in local:
                c.exec_driver_sql(f"INSERT INTO repl_log (tbl, pk, op, at) VALUES (?, ?, ?, {_NOW_SQL})", (tbl, pk, op))
            return len(local)
    return writer.run("news.replication.rebase", do, user=False)


def set_marks(applied_seq: int | None, cluster_id: str, epoch: int) -> None:
    """DB の印（applied_seq・cluster_id・epoch。写しの正）を書く。applied_seq=None は印を消す（次の同期で必ず全部の取り直し）。"""
    from noesis import db as news_db

    def do() -> None:
        with news_db.engine().begin() as c:
            if applied_seq is None:
                c.exec_driver_sql("DELETE FROM repl_meta WHERE k IN ('applied_seq', 'cluster_id', 'epoch')")
                return
            for k, v in (("applied_seq", str(int(applied_seq))), ("cluster_id", cluster_id), ("epoch", str(int(epoch)))):
                c.exec_driver_sql("INSERT OR REPLACE INTO repl_meta (k, v) VALUES (?, ?)", (k, v))
    writer.run("news.replication.marks", do, user=False)


def applied_ops_export(limit: int = 5000) -> list[dict]:
    """正本が受けた写しの操作の id（新しい順に limit 件）。役割が入れ替わるとき、新しい正本へ引き継ぐ（同じ操作を 2 回当てない）。"""
    con = ro()
    try:
        return [dict(r) for r in con.execute("SELECT id, at, kind, user_id, state, status, detail FROM repl_applied_ops WHERE state != 'applying' ORDER BY at DESC LIMIT ?", (max(1, min(int(limit), 20000)),))]
    finally:
        con.close()


def applied_ops_import(rows: list[dict]) -> int:
    """相手の覚えを足す（無い id だけ。あるものは自分の覚えを守る）。足した件数。"""
    from noesis import db as news_db

    clean = [r for r in rows if isinstance(r, dict) and isinstance(r.get("id"), str) and len(r["id"]) == 36]

    def do() -> int:
        n = 0
        with news_db.engine().begin() as c:
            for r in clean:
                if c.exec_driver_sql("SELECT 1 FROM repl_applied_ops WHERE id = ?", (r["id"],)).first() is None:
                    c.exec_driver_sql("INSERT INTO repl_applied_ops (id, at, kind, user_id, state, status, detail) VALUES (?, ?, ?, ?, ?, ?, ?)",
                                      (r["id"], str(r.get("at") or timeutil.now_iso()), str(r.get("kind", ""))[:60], int(r.get("user_id") or 0), str(r.get("state") or "applied"), int(r.get("status") or 0), str(r.get("detail") or "")[:300]))
                    n += 1
        return n
    return writer.run("news.replication.ops_import", do, user=False)


def forbidden_total(allowed: frozenset[str]) -> int:
    """この区分の範囲では写しへ渡せない行の数（許されない区分の行と、それを指す行）。0 でなければ、写しへ役割を渡すと行が失われる（予定した切り替えは断る）。"""
    con = ro()
    try:
        tabs = sync_tables(q_sqlite(con))
        bad = _forbidden(con, tabs, allowed)
        n = sum(len(v) for v in bad.values())
        for name, tab in tabs.items():
            for col, target in tab["refs"].items():
                if bad[target]:
                    marks = ",".join("?" * len(bad[target]))
                    n += con.execute(f"SELECT COUNT(*) FROM {_qi(name)} WHERE {_qi(col)} IN ({marks})", tuple(bad[target])).fetchone()[0]
        return n
    finally:
        con.close()
