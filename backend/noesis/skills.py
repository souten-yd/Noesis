"""スキルの台帳（段 3）: スキル・版・出どころ・検査の結果・許可・使った記録・評価。設計の正は ControlDeck の docs/PLAN-board-and-skills.md（3.4・10 の 7・12）と docs/design-skill-ledger.md。

- **正本は Noesis（QNAP が正本・PC は複製）**。表は news DB の `skill_docs`（今までの ControlDeck の state.json の 5 区画: installed・custom・candidates・deep_ng・kill_switch と、評価 eval・メタ _meta）と
  `skill_versions`（版の履歴・追記だけ）。同期する表なので既存の複製（repl_log の trigger）にそのまま乗る。**使った記録は新しい表を作らず、板の `board_posts`（kind=skill_use）をそのまま使う**
  （uid で冪等・複製と突き合わせの道が既にある・2 つ目の道を作らない）。
- **何を置き何を置かないか**: 置くのは記録（版・出どころ・検査の要約・許可・承認者・使った結果）だけ。スキルの本文・検査の箱・配り・外への通信の許可リストの強制は各機械（ControlDeck）の手元に残る。秘密らしい値は断る（保存しない）。
- **書くのは正本だけ**（写し・切り替え中は 409 `not_primary`）。機械の権限は板と同じ表（board_machines）で、台帳へ書くには `skills` の権限が要る（新しくつないだ機械の既定には入れない。管理者が与える）。読むのは read。
- **比較して書く（CAS）**: 書き込みは読んだときの rev（base_rev）と一致するときだけ。ずれたら 409 `stale_rev`（読み直して作り直す）。
- **ダウンロードしたスキルは変えない**: 同じ（スキル・版）の中身のハッシュは、出どころがダウンロード（git）のものでは書き換えられない（409 `immutable_version`）。自作（同梱・フォルダ）は磨き込みで上書きでき、rewrites が増える。
- **移行**（ControlDeck の今の台帳 → ここ）: `migrate` は一度だけ・やり直せる（replace）・戻せる（直前の写しを `_snapshot` に残し、`export_state` で全部取り出せる）。同じ内容の 2 回目は何もしない（冪等）。
- **評価**（`evaluate`）: 使った記録から客観の信号だけで、よく失敗するスキルの印と自作の磨き込みの候補を出す（自己申告・LLM の採点は使わない）。
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from noesis import board, board_guard, replication, writer
from noesis import db as news_db
from noesis.db import BoardPost, BoardTask, SkillDoc, SkillVersion

logger = logging.getLogger("noesis.skills")

SECTIONS = ("installed", "custom", "candidates", "deep_ng", "kill_switch")
META, EVAL, SNAPSHOT = "_meta", "eval", "_snapshot"
KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:+-]{0,159}$")
BODY_MAX = 30_000
CHANGES_MAX = 400
DOWNLOAD_SOURCES = ("git",)      # ダウンロード（変えない）。同梱（bundled）・フォルダ（folder）は自作（統廃合・磨き込み可）
OUTCOMES = ("delivered", "success", "failure", "blocked", "ended")
RESOLVED = ("success", "failure")
WINDOW_DAYS = 90
FAIL_MIN_RESULTS, FAIL_MIN_FAILURES, FAIL_RATE = 5, 3, 0.4      # よく失敗する印: 結果が出た使用が 5 回以上・失敗 3 回以上・失敗の割合 4 割以上
STUMBLE_MIN = 2      # 同じつまずきの指紋に結び付いた使用が 2 回以上
SNAPSHOTS_KEEP = 5

SKILL_ROLE = "skills"


def _now() -> str:
    return board.iso()


def _loads(text, default):
    return board._j(text, default)  # noqa: SLF001


def origin_of(source: str) -> str:
    return "download" if source in DOWNLOAD_SOURCES else "own"


# ---- 読む ----

def _rev(db) -> int:
    row = db.get(SkillDoc, (META, "rev"))
    return int(_loads(row.body, {}).get("n", 0)) if row else 0


def _sections(db) -> dict[str, dict]:
    out: dict[str, dict] = {s: {} for s in SECTIONS}
    for row in db.scalars(select(SkillDoc).where(SkillDoc.section.in_(SECTIONS))):
        out[row.section][row.key] = _loads(row.body, {})
    return out


def _migrated(db) -> dict | None:
    row = db.get(SkillDoc, (META, "migrated"))
    return _loads(row.body, {}) if row else None


def get_state() -> dict:
    """ControlDeck が読む形（state.json と同じ 5 区画）＋ rev。"""
    with news_db.session() as db:
        return {"rev": _rev(db), "sections": _sections(db), "migrated": _migrated(db), "at": _now()}


# ---- 書く ----

def _check_machine(db, machine: str, role: str) -> None:
    m = board.machine_for(db, machine)
    board.need(m, role)


def _guard(changes: dict) -> None:
    secret = board_guard.find_secret(board_guard.walk_text(changes))
    if secret:
        raise board.BoardError(422, f"秘密らしい値（{secret}）が含まれています。台帳には書けません", "secret")


def _clean_changes(changes) -> dict[str, dict[str, dict | None]]:
    if not isinstance(changes, dict):
        raise board.BoardError(422, "changes はオブジェクトです")
    out: dict[str, dict[str, dict | None]] = {}
    total = 0
    for section, items in changes.items():
        if section not in SECTIONS:
            raise board.BoardError(422, f"区画が正しくありません: {str(section)[:20]}")
        if not isinstance(items, dict):
            raise board.BoardError(422, "区画の中身はオブジェクトです")
        for key, body in items.items():
            total += 1
            if not isinstance(key, str) or not KEY_RE.match(key):
                raise board.BoardError(422, f"キーが正しくありません: {str(key)[:40]}")
            if body is not None and not isinstance(body, dict):
                raise board.BoardError(422, "中身はオブジェクトか null（削除）です")
            if body is not None and len(json.dumps(body, ensure_ascii=False)) > BODY_MAX:
                raise board.BoardError(422, f"1 件が大きすぎます（{BODY_MAX} 文字まで）")
        out[section] = items
    if total > CHANGES_MAX:
        raise board.BoardError(422, f"1 回に書けるのは {CHANGES_MAX} 件までです")
    _guard(out)
    return out


def _put_doc(db, section: str, key: str, body: dict | None, rev: int, machine: str) -> bool:
    """1 行を書く（None は削除）。変わったら True。"""
    row = db.get(SkillDoc, (section, key))
    if body is None:
        if row is None:
            return False
        db.delete(row)
        return True
    text = json.dumps(body, ensure_ascii=False, sort_keys=True)
    if row is not None and row.body == text:
        return False
    if row is None:
        db.add(SkillDoc(section=section, key=key, body=text, rev=rev, updated_at=_now(), updated_by=machine))
    else:
        row.body, row.rev, row.updated_at, row.updated_by = text, rev, _now(), machine
    return True


def _version_from(skill_id: str, rec: dict, custom: dict | None) -> dict | None:
    """installed の 1 件から版の履歴の行の値（版と中身のハッシュが無ければ作らない）。"""
    version, tree = str(rec.get("version") or ""), str(rec.get("tree_sha256") or "")
    if not version or not tree:
        return None
    source = str(rec.get("source") or (custom or {}).get("source") or "")
    scan = rec.get("scan") if isinstance(rec.get("scan"), dict) else {}
    return {"skill_id": skill_id, "version": version[:100], "origin": origin_of(source), "source": source[:12], "ref": str(rec.get("ref") or "")[:64], "tree_sha256": tree[:64],
            "verdict": str(scan.get("verdict") or "")[:12], "scan": json.dumps(scan, ensure_ascii=False, sort_keys=True), "grants": json.dumps(rec.get("grants") or {}, ensure_ascii=False, sort_keys=True),
            "approved_by": str(rec.get("approved_by") or "")[:60], "approved_at": str(rec.get("installed_at") or "")[:24]}


def _record_version(db, skill_id: str, rec: dict, custom: dict | None, machine: str) -> None:
    v = _version_from(skill_id, rec, custom)
    if v is None:
        return
    row = db.get(SkillVersion, (skill_id, v["version"]))
    if row is None:
        db.add(SkillVersion(**v, rewrites=0, machine=machine, created_at=_now()))
        return
    if row.tree_sha256 != v["tree_sha256"]:
        if row.origin == "download":      # ダウンロードしたものは変えない（直したければ派生を別に作る）
            raise board.BoardError(409, f"ダウンロードしたスキル（{skill_id} {v['version']}）の中身は変えられません。直したいときは派生を別のスキルとして作ってください", "immutable_version")
        row.rewrites += 1      # 自作の磨き込み: 上書きできる（印を残す）
    row.tree_sha256, row.scan, row.grants, row.verdict = v["tree_sha256"], v["scan"], v["grants"], v["verdict"]
    row.approved_by, row.approved_at, row.machine = v["approved_by"] or row.approved_by, v["approved_at"] or row.approved_at, machine


def _apply(db, changes: dict, machine: str, rev: int) -> int:
    """changes を適用して変わった件数を返す（呼ぶ側のトランザクション）。"""
    changed = 0
    customs = _sections(db)["custom"]
    for section, items in changes.items():
        for key, body in items.items():
            if _put_doc(db, section, key, body, rev, machine):
                changed += 1
                if section == "installed" and body is not None:
                    _record_version(db, key, body, customs.get(key) or (changes.get("custom") or {}).get(key), machine)
    return changed


def put_state(machine: str, base_rev: int, changes, by: str = "") -> dict:
    """変えた分だけを書く（None は削除）。base_rev が今の rev と違えば 409 stale_rev。変わりが無ければ rev も増やさない（QNAP の書き込みを減らす）。"""
    if replication.is_passive():
        raise board.BoardError(409, "この Noesis は写し（または切り替え中）です。正本へ送ってください", "not_primary")
    clean = _clean_changes(changes)

    def do() -> dict:
        with news_db.session() as db:
            _check_machine(db, machine, SKILL_ROLE)
            cur = _rev(db)
            if int(base_rev) != cur:
                raise board.BoardError(409, f"台帳が読んだときから変わっています（今の rev={cur}）。読み直してください", "stale_rev")
            new = cur + 1
            n = _apply(db, clean, by or machine, new)
            if n:
                _put_doc(db, META, "rev", {"n": new}, new, machine)
            db.commit()
            return {"rev": new if n else cur, "changed": n}
    return writer.run("news.skills.put", do, user=False)


def digest_of(state: dict) -> str:
    sections = {s: state.get(s) or {} for s in SECTIONS}
    return hashlib.sha256(json.dumps(sections, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def migrate(machine: str, state: dict, digest: str, by: str = "", replace: bool = False) -> dict:
    """ControlDeck の今の台帳を写す（一度だけ・やり直せる・戻せる）。
    - 台帳が空なら書く。同じ内容（digest）を 2 回送っても何もしない（冪等）。
    - 台帳に別の内容があるときは replace=true の明示が要る。そのとき直前の台帳全体を `_snapshot` に残してから置き換える（戻せる・SNAPSHOTS_KEEP 世代）。"""
    if replication.is_passive():
        raise board.BoardError(409, "この Noesis は写し（または切り替え中）です。正本へ送ってください", "not_primary")
    if not isinstance(state, dict):
        raise board.BoardError(422, "state はオブジェクトです")
    changes = _clean_changes({s: (state.get(s) or {}) for s in SECTIONS})
    if digest_of({s: changes[s] for s in SECTIONS}) != digest:
        raise board.BoardError(422, "digest が送った内容と合いません（送り直してください）", "digest_mismatch")

    def do() -> dict:
        with news_db.session() as db:
            _check_machine(db, machine, SKILL_ROLE)
            have = _sections(db)
            marker = _migrated(db)
            if marker and marker.get("digest") == digest and have == {s: changes[s] for s in SECTIONS}:
                return {"status": "already", "rev": _rev(db), "digest": digest}
            if any(have.values()) and not replace:
                raise board.BoardError(409, "台帳にすでに別の内容があります。置き換えるときは replace を指定してください（直前の台帳は写しに残ります）", "ledger_not_empty")
            cur = _rev(db)
            new = cur + 1
            if any(have.values()):
                snap = f"{new:08d}"
                _put_doc(db, SNAPSHOT, snap, {"at": _now(), "by": by or machine, "state": have}, new, machine)
                for old in sorted(r.key for r in db.scalars(select(SkillDoc).where(SkillDoc.section == SNAPSHOT)))[:-SNAPSHOTS_KEEP]:
                    _put_doc(db, SNAPSHOT, old, None, new, machine)
            # 置き換え: 区画ごとに、送られた物以外を消す
            drop = {s: {k: None for k in have[s] if k not in changes[s]} for s in SECTIONS}
            full = {s: {**drop[s], **changes[s]} for s in SECTIONS}
            _apply(db, full, by or machine, new)
            _put_doc(db, META, "rev", {"n": new}, new, machine)
            _put_doc(db, META, "migrated", {"digest": digest, "at": _now(), "by": by or machine, "machine": machine,
                                            "counts": {s: len(changes[s]) for s in SECTIONS}}, new, machine)
            db.commit()
            return {"status": "migrated", "rev": new, "digest": digest, "counts": {s: len(changes[s]) for s in SECTIONS}}
    return writer.run("news.skills.migrate", do, user=False)


def export_state() -> dict:
    """戻すための全部の取り出し（ControlDeck が state.json へ書き戻す）。"""
    st = get_state()
    return {"rev": st["rev"], "state": st["sections"], "digest": digest_of(st["sections"])}


def snapshots() -> list[dict]:
    with news_db.session() as db:
        rows = db.scalars(select(SkillDoc).where(SkillDoc.section == SNAPSHOT).order_by(SkillDoc.key.desc()))
        return [{"id": r.key, "at": _loads(r.body, {}).get("at"), "by": _loads(r.body, {}).get("by"), "skills": len((_loads(r.body, {}).get("state") or {}).get("installed") or {})} for r in rows]


# ---- 使った記録と評価 ----

def _uses(db, since: str) -> list[dict]:
    """板の skill_use（隔離されたものは除く）を、スキルごとの使用の行へ。結果の優先: 明示の失敗・止められた ＞ 明示の成功 ＞ 仕事の状態（完了・失敗）＞ 渡した。"""
    posts = list(db.scalars(select(BoardPost).where(BoardPost.kind == "skill_use", BoardPost.quarantined == 0, BoardPost.created_at >= since).order_by(BoardPost.id)))
    tasks = {t.uid: t for t in db.scalars(select(BoardTask).where(BoardTask.uid.in_({p.task_uid for p in posts if p.task_uid})))} if posts else {}
    stumbles: dict[str, set[str]] = {}
    for sp in db.scalars(select(BoardPost).where(BoardPost.kind == "stumble", BoardPost.quarantined == 0, BoardPost.task_uid.in_({p.task_uid for p in posts if p.task_uid}))) if tasks else []:
        fp = str(_loads(sp.body, {}).get("fingerprint") or "")
        if fp:
            stumbles.setdefault(sp.task_uid or "", set()).add(fp[:64])
    groups: dict[tuple[str, str, str], dict] = {}
    for p in posts:
        b = _loads(p.body, {})
        skill, version = str(b.get("skill") or ""), str(b.get("version") or "")
        if not skill:
            continue
        run = str(b.get("run") or p.uid)
        g = groups.setdefault((skill, version, run), {"skill": skill, "version": version, "run": run, "outcome": "delivered", "stumbles": set(), "at": p.created_at, "task_uid": p.task_uid, "agent": str(b.get("agent") or ""), "machine": p.machine})
        o = str(b.get("outcome") or "")
        if o in OUTCOMES:
            rank = {"delivered": 0, "ended": 1, "success": 2, "blocked": 3, "failure": 4}
            if rank[o] >= rank.get(g["outcome"], 0):
                g["outcome"] = o
        fp = str(b.get("stumble") or "")
        if fp:
            g["stumbles"].add(fp[:64])
        g["at"] = max(g["at"], p.created_at)
        g["task_uid"] = g["task_uid"] or p.task_uid
    out = []
    for g in groups.values():
        t = tasks.get(g["task_uid"] or "")
        if g["outcome"] in ("delivered", "ended") and t is not None:      # 明示の結果が無いとき、仕事の状態（客観）から
            if t.state == "completed":
                g["outcome"] = "success"
            elif t.state in ("failed", "quarantined"):
                g["outcome"] = "failure"
        g["stumbles"] |= stumbles.get(g["task_uid"] or "", set()) if g["outcome"] in ("failure", "blocked") else set()
        g["stumbles"] = sorted(g["stumbles"])
        out.append(g)
    return out


def _stats(rows: list[dict]) -> dict:
    res = [r for r in rows if r["outcome"] in RESOLVED]
    fail = sum(1 for r in res if r["outcome"] == "failure")
    fps: dict[str, int] = {}
    for r in rows:
        for fp in r["stumbles"]:
            fps[fp] = fps.get(fp, 0) + 1
    return {"uses": len(rows), "results": len(res), "success": len(res) - fail, "failure": fail, "blocked": sum(1 for r in rows if r["outcome"] == "blocked"),
            "failure_rate": round(fail / len(res), 3) if res else None, "last_used": max((r["at"] for r in rows), default=""),
            "stumbles": dict(sorted(fps.items(), key=lambda x: -x[1])[:10])}


def _flags(stats: dict, origin: str) -> list[dict]:
    flags: list[dict] = []
    often = stats["results"] >= FAIL_MIN_RESULTS and stats["failure"] >= FAIL_MIN_FAILURES and (stats["failure_rate"] or 0) >= FAIL_RATE
    if often:
        flags.append({"kind": "often_fails", "why": f"結果の出た {stats['results']} 回のうち {stats['failure']} 回が失敗（{round(100 * stats['failure_rate'])}%）"})
    linked = {fp: n for fp, n in stats["stumbles"].items() if n >= STUMBLE_MIN}
    if linked:
        flags.append({"kind": "stumble_linked", "why": f"同じつまずき（指紋 {len(linked)} 種）に {max(linked.values())} 回結び付いた"})
    if flags and origin == "own":
        flags.append({"kind": "polish_candidate", "why": "自作なので磨き込み・統廃合の候補（版を上げ、戻せる）"})
    elif flags:
        flags.append({"kind": "review_only", "why": "ダウンロードしたものは変えない。停止・上流の版への入れ替え・派生を別に作る、のどれかを検討"})
    return flags


def skill_rows(db) -> dict[str, dict]:
    st = _sections(db)
    ids = sorted({*st["installed"], *st["custom"], *st["candidates"]})
    versions: dict[str, list[SkillVersion]] = {}
    for v in db.scalars(select(SkillVersion).order_by(SkillVersion.skill_id, SkillVersion.created_at)):
        versions.setdefault(v.skill_id, []).append(v)
    since = (datetime.now(timezone.utc) - timedelta(days=WINDOW_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    uses = _uses(db, since)
    out: dict[str, dict] = {}
    for sid in ids:
        rec, cus, cand = st["installed"].get(sid) or {}, st["custom"].get(sid) or {}, st["candidates"].get(sid) or {}
        source = str(rec.get("source") or cus.get("source") or "")
        origin = origin_of(source)
        mine = [u for u in uses if u["skill"] == sid]
        stats = _stats(mine)
        by_version = {}
        for ver in sorted({u["version"] for u in mine}):
            by_version[ver] = _stats([u for u in mine if u["version"] == ver])
        scan = rec.get("scan") if isinstance(rec.get("scan"), dict) else {}
        out[sid] = {"id": sid, "name": cus.get("name") or sid, "summary": str(cus.get("summary") or "")[:300], "origin": origin, "source": source, "repository": cus.get("repository") or "",
                    "installed": bool(rec), "version": rec.get("version"), "enabled": bool(rec.get("enabled")) if rec else False, "verdict": scan.get("verdict") or "",
                    "grants": rec.get("grants") or {}, "approved_by": rec.get("approved_by") or "", "installed_at": rec.get("installed_at") or "", "candidate": cand.get("version"),
                    "versions": [{"version": v.version, "tree_sha256": v.tree_sha256[:12], "verdict": v.verdict, "approved_by": v.approved_by, "approved_at": v.approved_at, "rewrites": v.rewrites} for v in versions.get(sid, [])],
                    "stats": stats, "by_version": by_version, "flags": _flags(stats, origin)}
    return out


def list_skills() -> dict:
    with news_db.session() as db:
        rows = skill_rows(db)
        st = _sections(db)
        return {"rev": _rev(db), "migrated": _migrated(db), "window_days": WINDOW_DAYS, "kill_switch": (st["kill_switch"].get("global") or st["kill_switch"] or {}),
                "skills": sorted(rows.values(), key=lambda r: (not r["flags"], r["name"])), "flagged": sum(1 for r in rows.values() if r["flags"])}


def evaluate(machine: str = "", *, force: bool = False) -> dict:
    """評価を保存する（月 1 の定期・再発・害のきっかけで ControlDeck か管理者が呼ぶ）。印が変わったスキルだけ書く（QNAP の書き込みを減らす）。"""
    if replication.is_passive():
        raise board.BoardError(409, "この Noesis は写し（または切り替え中）です。正本へ送ってください", "not_primary")

    def do() -> dict:
        with news_db.session() as db:
            if machine:
                _check_machine(db, machine, SKILL_ROLE)
            rows = skill_rows(db)
            wrote = 0
            for sid, r in rows.items():
                snap = {"kinds": sorted(f["kind"] for f in r["flags"]), "stats": r["stats"], "at": _now(), "window_days": WINDOW_DAYS}
                old = db.get(SkillDoc, (EVAL, sid))
                if old is not None and not force and _loads(old.body, {}).get("kinds") == snap["kinds"]:
                    continue
                _put_doc(db, EVAL, sid, snap, 0, machine or "admin")
                wrote += 1
            db.commit()
            return {"evaluated": len(rows), "changed": wrote, "flagged": sorted(sid for sid, r in rows.items() if r["flags"])}
    return writer.run("news.skills.evaluate", do, user=False)


# ---- 突き合わせ（分かれた状態・6.3 と同じ形） ----

def merge_bundle(con, doc_keys: list[list], version_keys: list[list]) -> dict:
    docs, vers = [], []
    for sec, key in doc_keys:
        r = con.execute("SELECT * FROM skill_docs WHERE section = ? AND key = ?", (sec, key)).fetchone()
        if r is not None:
            docs.append(dict(r))
    for sid, ver in version_keys:
        r = con.execute("SELECT * FROM skill_versions WHERE skill_id = ? AND version = ?", (sid, ver)).fetchone()
        if r is not None:
            vers.append(dict(r))
    return {"docs": docs, "versions": vers}


def merge_apply(c, bundle: dict, add, dup, lost) -> None:
    """勝った側へ足す（生のカーソル c・冪等）。文書は rev（台帳全体の通し番号）の大きい側を採る（同じなら新しい updated_at）。評価は新しい側。
    版は無ければ足し、有れば自作の rewrites の多い側・ダウンロードは今の側を残す（変えない）。"""
    cols_d = [r[1] for r in c.execute("PRAGMA table_info(skill_docs)")]
    cols_v = [r[1] for r in c.execute("PRAGMA table_info(skill_versions)")]

    def put(table: str, row: dict, cols: list[str]) -> None:
        vals = {k: v for k, v in row.items() if k in cols}
        c.execute(f"INSERT OR REPLACE INTO {table} ({', '.join(vals)}) VALUES ({', '.join('?' * len(vals))})", list(vals.values()))

    for d in bundle.get("docs", []):
        mine = c.execute("SELECT rev, updated_at, body FROM skill_docs WHERE section = ? AND key = ?", (d["section"], d["key"])).fetchone()
        if mine is None:
            put("skill_docs", d, cols_d)
            add("skill_docs")
            continue
        if mine[2] == d.get("body"):
            dup("skill_docs")
            continue
        if d["section"] == EVAL:
            newer = str(d.get("updated_at") or "") > str(mine[1] or "")
        else:
            newer = (int(d.get("rev") or 0), str(d.get("updated_at") or "")) > (int(mine[0] or 0), str(mine[1] or ""))
        if newer:
            put("skill_docs", d, cols_d)
            add("skill_docs(更新)")
        else:
            dup("skill_docs")
    for v in bundle.get("versions", []):
        mine = c.execute("SELECT rewrites, origin FROM skill_versions WHERE skill_id = ? AND version = ?", (v["skill_id"], v["version"])).fetchone()
        if mine is None:
            put("skill_versions", v, cols_v)
            add("skill_versions")
        elif mine[1] != "download" and int(v.get("rewrites") or 0) > int(mine[0] or 0):
            put("skill_versions", v, cols_v)
            add("skill_versions(更新)")
        else:
            dup("skill_versions")
