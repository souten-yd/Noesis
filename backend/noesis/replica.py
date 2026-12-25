"""写し（replica）の取り込み。正本（primary）の変更を通し番号の順に、同じ DB・同じ id へ取り込む。設計は docs/REPLICATION.md 4 章。段 R1。

- **続きの取り込み**: 1 ページ = 1 トランザクション。行（upsert・delete）と applied_seq（repl_meta）を同じトランザクションで書く。途中で電源が落ちても、次は同じ since から取り直すので抜けも二重も無い（冪等）。
  取り込みの接続だけ `foreign_keys=OFF`（圧縮で親が子より後の番号になることがある）。追いついたら `foreign_key_check` の数を状態に残す。
  取り込みの間は trigger の記録を止める（repl_meta の mute）。FTS の trigger は動くので、写しの検索の索引は元の表から各機械で作られる。
  upsert は「UPDATE して無ければ INSERT」（`INSERT OR REPLACE` だと update の trigger が動かず FTS の古い行が残る。`ON CONFLICT DO UPDATE` は既存の change_log の trigger を落とす）。主キー以外の UNIQUE の衝突は、同じページの後ろの行で解けることがあるので、
  衝突した行を後回しにして繰り返す。解けなければページを取り込まず（ロールバック）、全部の取り直しへ進む（自分で直す）。
- **全部の取り直し**（reset）: 初めて・正本が求めたとき（墓標の切れ・作り直し）・取り込みが自分で直せないとき。写真を別の置き場（replication/incoming）へ受け取り、sha256・件数・quick_check を確かめてから差し替える。
  差し替えは「前の DB を replication/before-<時刻> へ・写真を本来の場所へ」の 2 つの rename で、前後に swap.json を置く。どこで止まっても recover（起動の最初）が前の状態か次の状態のどちらかへ揃える（半端を残さない）。
  前の DB は 1 世代だけ残す。**空きが足りなければ受け取りを始めず**、要対応（attention）にする。
- **自動**: 15 秒ごと（追いついているとき）。続きがあれば続けて。失敗は 30 秒から 5 分まで延ばして自動で再試行する。利用者の操作は「最初につなぐ」だけ（peer.pair）。
- **写しは取得・分析をしない**: is_replica() を rest.blocks_fetch・blocks_analysis・service が見る。
"""
from __future__ import annotations

import asyncio
import errno
import json
import logging
import os
import shutil
import sqlite3
import threading
import time
from pathlib import Path

from noesis import config_guard, outbox, replication, searchindex, timeutil, writer
from noesis.config import data_dir, platform
from noesis.replication import ReplicationError, dec

logger = logging.getLogger("noesis.replica")

PAGE = int(os.environ.get("NOESIS_REPL_PAGE", "1000"))      # 1 回に取る行数（試験が小さくして、取り込みの途中の kill を確かめる）
BUDGET_SECONDS = 25.0
IDLE_QNAP_SECONDS = 60.0      # QNAP が写しのときの間隔。15 秒ごとに小さな 1 ページを取り込むと、そのたびに集計の表・記録の表の同じページが WAL に書き直され、待機だけで 1 時間 20MB だった（2026-12-02 診断）。60 秒なら 4 分の 1
IDLE_SECONDS = float(os.environ.get("NOESIS_REPL_IDLE", str(IDLE_QNAP_SECONDS if platform() == "qnap" else 15)))      # 追いついているときの間隔（試験が短くする）
BACKOFF_MIN, BACKOFF_MAX = 30.0, 300.0
ATTENTION_AFTER_FAILS = 6      # 自動の再試行がこの回数続けて失敗したら、要対応に 1 行出す（約 10 分）
FK_CHECK_ROWS = 20000      # foreign_key_check の件数の上限（数えるだけ。上限で止める）
_lock = threading.Lock()      # 同時に 1 つの同期だけ
_wake = threading.Event()
_rt: dict = {"last_ok": "", "last_attempt": "", "error": "", "attention": "", "fails": 0, "pages": 0, "rows": 0, "resets": 0, "reset_seconds": 0.0,
             "fk_violations": None, "fk_checked_at": "", "page_ms": 0.0, "caught_up_at": "", "latest": 0, "force_reset": False, "ok_mono": 0.0}


class ApplyConflict(Exception):
    """ページの行が解けない（UNIQUE などの衝突が残る）。全部の取り直しで自分で直す。"""


class NeedsAttention(ReplicationError):
    """自分では直せない（ディスクの空き・別の組の機械）。要対応に 1 行出して、条件が変われば自動で再試行する。"""


def runtime() -> dict:
    return dict(_rt)


def wake() -> None:
    _wake.set()


# ---- 置き場 ----

def rep_dir() -> Path:
    p = data_dir() / "replication"
    p.mkdir(parents=True, exist_ok=True, mode=0o700)
    return p


def _news_path() -> Path:
    from noesis import db as news_db

    return news_db.path()


def _fsync_dir(path: Path) -> None:
    try:
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        pass


def _drop_side_files(db: Path) -> None:
    for suf in ("-wal", "-shm", "-journal"):
        Path(str(db) + suf).unlink(missing_ok=True)


# ---- 起動の最初（DB を開く前） ----

def boot() -> None:
    """起動の最初に 1 回: 差し替えの途中で止まっていたら揃える → 前の版の peer のつなぎを新しい同期へ移す（利用者は何もしない）。"""
    try:
        recover()
    except Exception:  # noqa: BLE001 - 揃えられなくても起動は続ける（診断に出す）
        logger.exception("写しの差し替えの途中の状態を揃えられませんでした")
        _rt["attention"] = "写しの差し替えが途中で止まっていて、自動で揃えられませんでした（replication フォルダを確かめてください）"
    try:
        migrate_legacy_peer()
    except Exception:  # noqa: BLE001
        logger.exception("前の版の peer のつなぎを新しい同期へ移せませんでした")
    try:
        n = outbox.promote_staged()      # 送り箱で準備中のまま止まった操作を、送る待ちにする（失われない。正本が同じ検査で受ける）
        if n:
            logger.info("送り箱の準備中だった操作 %s 件を送る待ちにしました", n)
    except Exception:  # noqa: BLE001
        logger.exception("送り箱を開けませんでした")
    for stale in ("incoming", "serving"):      # 受け取りの途中の残り・配り終えた写真
        shutil.rmtree(rep_dir() / stale, ignore_errors=True)


def migrate_legacy_peer() -> bool:
    """前の版（一方向の写し peer/mirror.sqlite3）でつないでいたら、replication.json を role=replica で作る（つなぎ直しは要らない）。
    手元の DB は、最初の取り直しで正本の写しに置き換わる（前の DB は replication/before-<時刻> に 1 世代残る）。mirror の rows（写しの写し）は捨てる。"""
    from noesis import secretbox

    if replication.config_path().exists() or not (data_dir() / "peer" / "mirror.sqlite3").exists():
        return False
    mirror = data_dir() / "peer" / "mirror.sqlite3"
    con = sqlite3.connect(mirror, timeout=10)
    try:
        row = con.execute("SELECT value FROM kv WHERE key = 'state'").fetchone()
        state = json.loads(row[0]) if row else {}
        if state.get("url") and secretbox.has_secret("peer_token"):
            writer.write_file(replication.config_path(), json.dumps({**replication.DEFAULT, "role": "replica", "peer": {"url": state["url"], "name": state.get("name", "")},
                                                                     "updated_at": timeutil.now_iso()}, ensure_ascii=False, indent=1), name="replication.config", user=False)
            logger.warning("前の版の peer のつなぎを新しい同期（写し）へ移しました: 最初の取り直しで手元の DB は正本の写しになります（前の DB は replication/before-* に残ります）")
        try:
            con.execute("DROP TABLE IF EXISTS rows")
            con.execute("DELETE FROM kv WHERE key IN ('cur:news', 'latest:news')")
            con.commit()
        except sqlite3.Error:
            pass
    finally:
        con.close()
    return True


def recover() -> str:
    """差し替えの途中で止まっていた状態を、前の状態か次の状態のどちらかへ揃える。返すのは何をしたか。"""
    swap = rep_dir() / "swap.json"
    if not swap.exists():
        return ""
    info = json.loads(swap.read_text(encoding="utf-8"))
    news, incoming = _news_path(), rep_dir() / "incoming" / "news.sqlite3"
    before = rep_dir() / info.get("before", "") / "news.sqlite3"
    if news.exists() and incoming.exists():      # 前の DB を動かす前に止まった: 前の状態のまま（受け取りは捨てる）
        incoming.unlink()
        did = "前の状態へ戻しました（差し替えの前に止まっていました）"
    elif not news.exists() and incoming.exists():      # 前の DB を退避した後・写真を置く前に止まった: 次の状態へ進める
        _drop_side_files(news)
        os.replace(incoming, news)
        _fsync_dir(news.parent)
        _finish_swap(info)
        did = "差し替えを最後まで進めました"
    elif news.exists():      # 写真を置いた後に止まった: 設定を揃えるだけ
        _finish_swap(info)
        did = "差し替えの後始末を終えました"
    elif before.exists():      # どちらも無い: 退避した前の DB を戻す
        _drop_side_files(news)
        os.replace(before, news)
        did = "前の DB を戻しました"
    else:
        did = "差し替えの記録だけ消しました"
    swap.unlink(missing_ok=True)
    logger.warning("写しの差し替えの途中の状態を揃えました: %s", did)
    return did


def _finish_swap(info: dict) -> None:
    replication.save({"role": "replica", "cluster_id": info.get("cluster_id", ""), "epoch": info.get("epoch", 0), "applied_seq": info.get("seq", 0)})


# ---- 状態の読み取り ----

def applied_seq() -> int | None:
    """DB の中の applied_seq（正）。写真を受け取っていなければ None。"""
    con = replication.ro()
    try:
        v = replication.meta(con, "applied_seq", "")
        return int(v) if v != "" else None
    finally:
        con.close()


def db_counts() -> dict:
    con = replication.ro()
    try:
        out = {}
        for key, tbl in (("items", "news_items"), ("entities", "entities"), ("events", "events"), ("rels", "relationships")):
            out[key] = con.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0]
        return out
    finally:
        con.close()


def attention() -> str:
    return _rt["attention"]


# ---- 取り込み（1 ページ） ----

def _apply_conn() -> sqlite3.Connection:
    con = sqlite3.connect(str(_news_path()), timeout=30, isolation_level=None)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.execute("PRAGMA wal_autocheckpoint=0")      # checkpoint は Write Coordinator が行う
    con.execute("PRAGMA busy_timeout=30000")
    con.execute("PRAGMA foreign_keys=OFF")      # 取り込みの接続だけ（設計 4.1）
    return con


def _upsert(con: sqlite3.Connection, tbl: str, tab: dict, row: dict) -> None:
    """UPDATE して、無ければ INSERT（`ON CONFLICT DO UPDATE`・`OR REPLACE` を使わない）。UPDATE なので update の trigger（FTS の作り直し）が動く。
    OR 句のある文は、trigger の中の `INSERT OR REPLACE`（既存の change_log の trigger）を上書きして UNIQUE で落とすため（2026-12-01 の試験で発見）。
    主キー以外の UNIQUE の衝突は IntegrityError のまま呼び出し側へ（後回しにして再試行）。"""
    q = replication._qi  # noqa: SLF001
    vals = {c: dec(row[c]) for c in tab["cols"] if c in row}
    if tab["rowid"] and "rowid" in row:
        vals["rowid"] = dec(row["rowid"])
    pkc = tab["pk"]
    pkv = [vals[c] for c in pkc]
    where = " AND ".join(f"{'rowid' if c == 'rowid' else q(c)} = ?" for c in pkc)
    sets = [c for c in vals if c not in pkc]
    if sets:
        if con.execute(f"UPDATE {q(tbl)} SET {', '.join(f'{q(c)} = ?' for c in sets)} WHERE {where}", [vals[c] for c in sets] + pkv).rowcount:
            return
    elif con.execute(f"SELECT 1 FROM {q(tbl)} WHERE {where}", pkv).fetchone():
        return
    names = list(vals)
    con.execute(f"INSERT INTO {q(tbl)} ({', '.join(q(c) for c in names)}) VALUES ({', '.join('?' * len(names))})", [vals[c] for c in names])


def _delete_stmt(tbl: str, tab: dict, pk: list) -> tuple[str, list]:
    where = " AND ".join(f"{'rowid' if c == 'rowid' else replication._qi(c)} = ?" for c in tab["pk"])  # noqa: SLF001
    return f"DELETE FROM {replication._qi(tbl)} WHERE {where}", pk  # noqa: SLF001


def apply_rows(rows: list[dict], until: int) -> dict:
    """1 ページを 1 トランザクションで取り込む（書き手のスレッドで）。行と applied_seq は同時に確定する。解けない衝突は ApplyConflict（何も書かない）。"""
    from noesis import analytics

    def do() -> dict:
        con = _apply_conn()
        try:
            tabs = replication.sync_tables(replication.q_sqlite(con))
            con.execute("BEGIN IMMEDIATE")
            try:
                con.execute("INSERT OR REPLACE INTO repl_meta (k, v) VALUES ('mute', '1')")
                pending = [r for r in rows if not r["tbl"].startswith("config:") and r["tbl"] not in replication.LOCAL_NOW]
                came = [int(r["pk"][0]) for r in pending if r["tbl"] == "news_items" and r["op"] == "upsert"]
                known = {i for (i,) in con.execute("SELECT id FROM news_items WHERE id IN (SELECT value FROM json_each(?))", (json.dumps(came),))} if came else set()
                unknown = sorted({r["tbl"] for r in pending if r["tbl"] not in tabs})
                if unknown:      # 手元に無い表: 黙って読み飛ばすと抜けになる。全部の取り直しで写真の形に揃える
                    raise ApplyConflict(f"手元に無い表があります: {', '.join(unknown[:3])}")
                applied = 0
                while pending:
                    failed = []
                    for r in pending:
                        tab = tabs[r["tbl"]]
                        try:
                            if r["op"] == "upsert" and r["row"] is not None:
                                _upsert(con, r["tbl"], tab, r["row"])
                            else:
                                con.execute(*_delete_stmt(r["tbl"], tab, r["pk"]))
                            applied += 1
                        except sqlite3.IntegrityError as exc:
                            failed.append((r, str(exc)))
                    if failed and len(failed) == len(pending):
                        raise ApplyConflict(f"{failed[0][0]['tbl']} {failed[0][0]['pk']}: {failed[0][1]}")
                    pending = [r for r, _ in failed]
                analytics.follow(con, [i for i in came if i not in known])      # 新しい記事の語の集計（正本からは配られない）
                searchindex.drain(con)      # 変わった記事の索引（この接続は生の sqlite3 なので自分で呼ぶ）
                con.execute("INSERT OR REPLACE INTO repl_meta (k, v) VALUES ('applied_seq', ?)", (str(until),))
                con.execute("DELETE FROM repl_meta WHERE k = 'mute'")
                con.execute("COMMIT")
            except BaseException:
                try:
                    con.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise
            return {"applied": applied}
        finally:
            con.close()
    return writer.run("news.replication.apply", do, user=False)


def _apply_config(name: str, body: str, *, force: bool = False) -> None:
    """設定の文書を手元へ（ファイルは原子的に置き換え。users は 1 トランザクション）。同じ中身なら何もしない（冪等。DB の取り込みより先に書く）。
    取得先（sources・connectors・channels）が大きく減る置き換えは当てない（config_guard。2026-12-02 の事故。force は利用者が確かめて当てるとき）。"""
    if name == "users":
        rows = json.loads(body)
        if not rows:
            return      # 利用者が 0 人になる置き換えはしない

        def do() -> None:
            from noesis import auth

            c = auth._db()  # noqa: SLF001
            c.execute("BEGIN IMMEDIATE")
            try:
                c.execute(f"DELETE FROM users WHERE id NOT IN ({','.join('?' * len(rows))})", [r["id"] for r in rows])
                for r in rows:
                    c.execute("INSERT INTO users (id, username, pw_hash, active, created_at) VALUES (?, ?, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET username = excluded.username, "
                              "pw_hash = excluded.pw_hash, active = excluded.active, created_at = excluded.created_at", (r["id"], r["username"], r["pw_hash"], r["active"], r["created_at"]))
                c.execute("COMMIT")
            except BaseException:
                c.execute("ROLLBACK")
                raise
        writer.run("auth.replication_users", do, user=False)
        return
    path = data_dir() / "news" / replication._CONFIG_FILES[name]  # noqa: SLF001
    if not force and not config_guard.guard(name, body):
        return
    if name == "settings":      # 共有の項目だけ上書きする（機械ごとの項目は手元のまま）
        from noesis import rest, settings, settings_share

        if replication._config_body("settings") == body:  # noqa: SLF001
            return
        merged = settings.normalize(settings_share.overlay(settings.load(), json.loads(body)))
        writer.write_file(path, json.dumps(merged, ensure_ascii=False, indent=1), name="news.replication.settings", user=False)
        rest.invalidate()
        return
    try:
        if path.read_text(encoding="utf-8") == body:
            return
    except FileNotFoundError:
        pass
    writer.write_file(path, body, name=f"news.replication.{name}", user=False)


def _fk_check(deadline_rows: int = FK_CHECK_ROWS) -> int:
    con = sqlite3.connect(f"file:{_news_path()}?mode=ro", uri=True, timeout=30)
    try:
        n = 0
        for _ in con.execute("PRAGMA foreign_key_check"):
            n += 1
            if n >= deadline_rows:
                break
        return n
    finally:
        con.close()


def _apply_page(r: dict) -> int:
    """正本の 1 ページ（changes の応答）を取り込む。行の数を返す。"""
    rows = r["rows"]
    for row in rows:
        if row["tbl"].startswith("config:") and row["row"] and row["tbl"][7:] in replication.CONFIGS:
            _apply_config(row["tbl"][7:], row["row"]["body"])
    t = time.monotonic()
    res = apply_rows(rows, int(r["until"]))
    _rt["page_ms"] = round((time.monotonic() - t) * 1000, 1)
    _rt["pages"] += 1
    _rt["rows"] += res["applied"]
    if rows:
        from noesis import analytics

        analytics.bump()      # 画面の覚え（集計の cache）を捨てる
    return res["applied"]


# ---- 全部の取り直し ----

def _check_disk(need: int) -> None:
    free = replication.free_bytes()
    margin = max(64 * 1024 * 1024, need // 10)
    if free < need + margin:
        raise NeedsAttention(f"ディスクの空きが足りないため、正本の写しを取り直せません（必要 約 {(need + margin) // 2 ** 20}MB・空き {free // 2 ** 20}MB）。空きができると自動で再試行します", 507)


def reset(cl, *, reason: str = "") -> dict:
    """全部の取り直し。写真を受け取り、確かめ、差し替える。どこで止まっても前の状態か次の状態のどちらか。"""
    t0 = time.monotonic()
    work = rep_dir() / "incoming"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True, mode=0o700)
    part, final = work / "news.sqlite3.part", work / "news.sqlite3"
    try:
        with cl.stream("/api/v1/replication/snapshot") as resp:
            h = resp.headers
            try:
                size, seq = int(h["x-repl-bytes"]), int(h["x-repl-seq"])
                want_sha, counts = h["x-repl-sha256"], json.loads(h["x-repl-counts"])
                cluster, epoch = h["x-repl-cluster"], int(h["x-repl-epoch"])
            except (KeyError, ValueError):
                raise ReplicationError("正本の写真の応答の形が正しくありません（正本の Noesis を更新してください）", 502) from None
            _check_disk(size)      # 受け取りの前に（始めてから足りなくなって半端を残さない）
            import hashlib

            sha = hashlib.sha256()
            got = 0
            try:
                with part.open("wb") as out:
                    for chunk in resp.iter_bytes(1 << 20):
                        out.write(chunk)
                        sha.update(chunk)
                        got += len(chunk)
                    out.flush()
                    os.fsync(out.fileno())
            except OSError as exc:
                if exc.errno == errno.ENOSPC:
                    raise NeedsAttention("ディスクがいっぱいになったため、写しの取り直しを止めました（前のデータはそのままです）。空きができると自動で再試行します", 507) from None
                raise
        if got != size or sha.hexdigest() != want_sha:
            raise ReplicationError("受け取った写真が壊れています（大きさか hash が合いません）。自動で取り直します", 502)
        os.replace(part, final)
        _verify(final, seq, counts)
        _stamp(final, seq, cluster, epoch)
        _swap(final, seq, cluster, epoch)
    except BaseException:
        shutil.rmtree(work, ignore_errors=True)
        raise
    shutil.rmtree(work, ignore_errors=True)
    try:
        for c in cl.get("/api/v1/replication/configs").get("configs", []):      # 設定の文書は写真に入らない
            if c["name"] in replication.CONFIGS:
                _apply_config(c["name"], c["body"])
    except Exception:  # noqa: BLE001 - 設定の文書は続きの取り込みでも来る（次の変更で追いつく）。DB は差し替え済み
        logger.exception("取り直しの後の設定の文書の取り込みに失敗しました")
    _rt["resets"] += 1
    _rt["reset_seconds"] = round(time.monotonic() - t0, 2)
    from noesis import analytics, store

    analytics.bump()
    store.forget_seen()
    logger.warning("写しを取り直しました（%s）: seq %s・%s バイト・%.1f 秒", reason or "初めて", seq, size, _rt["reset_seconds"])
    return {"seq": seq, "bytes": size, "seconds": _rt["reset_seconds"]}


def _verify(path: Path, seq: int, counts: dict) -> None:
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=30)
    try:
        res = con.execute("PRAGMA quick_check").fetchall()
        if res != [("ok",)]:
            raise ReplicationError("受け取った写真の整合の検査（quick_check）に通りません。自動で取り直します", 502)
        got = replication.table_counts(con)
        diff = sorted(t for t in (set(got) | set(counts)) - set(replication.LOCAL_NOW) if got.get(t) != counts.get(t))      # 機械ごとの表は、版によって申告に入る・入らないがある
        if diff:
            raise ReplicationError(f"受け取った写真の件数が正本の申告と合いません（{', '.join(diff[:5])}）。自動で取り直します", 502)
        if int(replication.meta(con, "applied_seq", "-1")) != seq:
            raise ReplicationError("受け取った写真の seq が合いません", 502)
    finally:
        con.close()


def _stamp(path: Path, seq: int, cluster: str, epoch: int) -> None:
    """差し替える写真に、写しの印（applied_seq・cluster_id・epoch）を確かめて書き、ディスクへ（受け取った hash は書く前に確かめ済み）。"""
    con = sqlite3.connect(str(path), timeout=30, isolation_level=None)
    try:
        for k, v in (("applied_seq", str(seq)), ("cluster_id", cluster), ("epoch", str(epoch))):
            con.execute("INSERT OR REPLACE INTO repl_meta (k, v) VALUES (?, ?)", (k, v))
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        con.close()
    _drop_side_files(path)
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _swap(incoming: Path, seq: int, cluster: str, epoch: int) -> None:
    """前の DB を before-<時刻> へ退避し、写真を本来の場所へ置く（書き手のスレッド）。swap.json が途中で止まったときの道しるべ（recover）。"""
    def do() -> None:
        from noesis import db as news_db

        news = _news_path()
        stamp = time.strftime("%Y%m%dT%H%M%S", time.gmtime())
        keep = (rep_dir() / "diverged.json").exists()      # 突き合わせで負けた・切り替えで書き込みが紛れた: 前の DB は 30 日残す（replication_switch.prune_diverged が消す）
        info = {"stage": "swapping", "seq": seq, "cluster_id": cluster, "epoch": epoch, "before": f"{'diverged' if keep else 'before'}-{stamp}-{time.time_ns() % 10**6:06d}", "at": timeutil.now_iso()}
        swap = rep_dir() / "swap.json"
        tmp = swap.with_suffix(".tmp")
        with tmp.open("w", encoding="utf-8") as f:
            f.write(json.dumps(info))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, swap)
        _fsync_dir(rep_dir())
        try:
            if news.exists():
                try:      # 前の DB の WAL を本体へ戻してから動かす（WAL を取り残さない）
                    c = sqlite3.connect(str(news), timeout=30)
                    c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                    c.close()
                except sqlite3.Error:
                    logger.exception("前の DB の checkpoint に失敗しました（WAL ごと退避します）")
            news_db.forget_engines()      # 開いた接続を閉じる（次に使うとき新しい DB を開く）
            before = rep_dir() / info["before"]
            if news.exists():
                before.mkdir(parents=True, mode=0o700)
                os.replace(news, before / "news.sqlite3")
                for suf in ("-wal", "-shm"):
                    side = Path(str(news) + suf)
                    if side.exists():
                        os.replace(side, before / f"news.sqlite3{suf}")
            _drop_side_files(news)
            os.replace(incoming, news)
            _fsync_dir(news.parent)
        except BaseException:
            _rollback(info)      # 動いている間の失敗は前の状態へ戻す（再起動を待たない）。電源断・kill は起動のときの recover が揃える
            raise
        _finish_swap(info)
        swap.unlink(missing_ok=True)
        if keep:
            (rep_dir() / "diverged.json").unlink(missing_ok=True)
        _prune_before(keep=info["before"])
    writer.run("news.replication.swap", do, user=False)


def _rollback(info: dict) -> None:
    """差し替えの途中の失敗を、前の DB を戻して元の状態にする。"""
    news = _news_path()
    before = rep_dir() / info["before"]
    try:
        if not news.exists() or (before / "news.sqlite3").exists():
            _drop_side_files(news)
            for suf in ("", "-wal", "-shm"):
                if (before / f"news.sqlite3{suf}").exists():
                    os.replace(before / f"news.sqlite3{suf}", Path(str(news) + suf))
        (rep_dir() / "swap.json").unlink(missing_ok=True)
        shutil.rmtree(before, ignore_errors=True)
    except OSError:
        logger.exception("差し替えの失敗を戻せませんでした（次の起動の recover が揃えます）")


def _prune_before(keep: str) -> None:
    """前の DB は 1 世代だけ残す（最新の before-*）。"""
    for p in sorted(rep_dir().glob("before-*")):
        if p.name != keep:
            shutil.rmtree(p, ignore_errors=True)


# ---- 1 回の同期 ----

def _check_cluster(cfg: dict, r: dict) -> None:
    mine = cfg.get("cluster_id") or ""
    if mine and r.get("cluster_id") and r["cluster_id"] != mine:
        raise NeedsAttention("相手は別の組（cluster）の Noesis です。つなぎ先を確かめてください（データは混ぜません）", 409)
    if mine and int(r.get("epoch") or 0) < int(cfg.get("epoch") or 0):
        raise NeedsAttention("相手の世代が自分より古いため、取り込みません（正本が入れ替わった可能性があります）", 409)


def sync(cl, deadline: float, *, force_files: bool = False) -> dict:
    """正本へ追いつく（同期の関数）。同時に 2 つは走らない（走っていれば busy）。失敗は _rt に残し、自動で再試行される。"""
    if not _lock.acquire(blocking=False):
        return {"ok": True, "busy": True}
    _rt["last_attempt"] = timeutil.now_iso()
    try:
        cfg = replication.load()
        if cfg["role"] != "replica":
            return {"ok": True, "skipped": True}
        total = resets = 0
        if _rt["force_reset"] or applied_seq() is None:
            reset(cl, reason="手元の自己修復" if _rt["force_reset"] else "")
            _rt["force_reset"] = False
            resets += 1
            cfg = replication.load()
        while True:
            since = applied_seq() or 0
            r = cl.get("/api/v1/replication/changes", since=since, limit=PAGE)
            _check_cluster(cfg, r)
            _rt["latest"] = int(r["latest"])
            if r["reset"]:
                if resets >= 1:
                    raise ReplicationError("正本が取り直しを求め続けています。しばらくして自動で再試行します", 502)
                reset(cl, reason="正本が求めた（墓標の期限切れか作り直し）")
                resets += 1
                cfg = replication.load()
                continue
            try:
                total += _apply_page(r)
            except ApplyConflict as exc:
                logger.warning("ページの取り込みに失敗しました（%s）。全部の取り直しで直します", exc)
                if resets >= 1:
                    raise ReplicationError(f"取り直しの後も取り込めません（{exc}）", 500) from None
                _rt["force_reset"] = True
                raise ReplicationError("取り込めない行があったため、全部の取り直しで直します", 500) from None
            if not r["has_more"]:
                _rt["caught_up_at"] = timeutil.now_iso()
                if total:
                    _fk(total)
                break
            if time.monotonic() > deadline:
                break
        _rt.update(last_ok=timeutil.now_iso(), error="", attention="", fails=0, ok_mono=time.monotonic())
        if not r.get("has_more"):      # 追いついたら、DB の外の物（画像・取得の状態・上限の集計。4.7）。失敗しても DB の同期は成功（次の回に再試行）
            from noesis import replication_files

            replication_files.run(cl, force=force_files or bool(resets))
            from noesis import analytics

            analytics.expire_replica()      # 期限で消える集計は、正本から知らせずに写しが自分で消す（1 時間に 1 回）
        return {"ok": True, "applied": total, "resets": resets, "applied_seq": applied_seq(), "latest": _rt["latest"], "more": bool(r.get("has_more"))}
    except NeedsAttention as exc:
        _fail(exc.message, attention=True)
        return {"ok": False, "error": exc.message}
    except ReplicationError as exc:
        _fail(exc.message)
        return {"ok": False, "error": exc.message}
    except Exception as exc:  # noqa: BLE001 - 通信の失敗（PeerError）も含めて、自動で再試行する
        msg = getattr(exc, "message", None) or f"内部の失敗（{type(exc).__name__}）。ログを見てください"
        if not hasattr(exc, "message"):
            logger.exception("写しの取り込みが失敗しました")
        _fail(msg)
        return {"ok": False, "error": msg}
    finally:
        _lock.release()


def _fk(total: int) -> None:
    t = time.monotonic()
    _rt["fk_violations"] = _fk_check()
    _rt["fk_checked_at"] = timeutil.now_iso()
    if _rt["fk_violations"]:
        logger.warning("追いついた後の外部キーの検査: 食い違い %s 件（%.1f 秒）", _rt["fk_violations"], time.monotonic() - t)


def _fail(message: str, *, attention: bool = False) -> None:
    _rt["fails"] += 1
    _rt["error"] = message
    if attention or _rt["fails"] >= ATTENTION_AFTER_FAILS:
        _rt["attention"] = message
    logger.warning("写しの取り込み: %s（%s 回続けて）", message, _rt["fails"])


def lag() -> int:
    a = applied_seq()
    return max(0, int(_rt["latest"]) - int(a or 0))


async def loop() -> None:
    """15 秒ごと（追いついているとき）・失敗は 30 秒から 5 分まで延ばして、自動で正本へ追いつく。写しでなければ何もしない。"""
    from noesis import memtrim, peer

    delay = 20.0
    busy = False
    while True:
        await asyncio.to_thread(_wake.wait, delay)
        _wake.clear()
        delay = IDLE_SECONDS
        try:
            from noesis import rest

            if replication.is_replica() and peer.enabled() and not (rest.active() and rest.mode() == "stop_all"):
                res = await asyncio.to_thread(peer.sync_news_step, time.monotonic() + BUDGET_SECONDS)
                if not res.get("ok", True):
                    delay = min(BACKOFF_MAX, BACKOFF_MIN * 2 ** min(_rt["fails"], 4))
                elif res.get("more") or res.get("sent"):
                    delay = 0.2
                    busy = True
                elif busy:      # 追いつき（大量の取り込み）が終わった: 作業領域を OS へ返す
                    busy = False
                    memtrim.trim("replica", force=True)
        except Exception:  # noqa: BLE001
            logger.exception("写しの見張りが失敗しました")
            delay = BACKOFF_MAX
