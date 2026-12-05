"""2 台の正本が分かれたあとの突き合わせ（段 R3。設計は docs/REPLICATION.md 6.3）。

通信だけが切れていた間に、2 台とも正本として書いた。戻ったとき、世代の高い方（勝った側）へ、低い方（負けた側）が分かれたあとに書いた分を**自然な鍵**で足す。
id は信用しない（分かれたあとに作った行の id は、両方で別の物を指しうる）。参照は全部、記事は URL・物は key へ直して運ぶ。

- 負けた側 `build()`: `repl_log` の seq が「最後に合っていた seq」より後の行を、自然な鍵の形（bundle）にして返す（`GET /replication/diverged`。1 ページずつ）。
- 勝った側 `apply()`: bundle を 1 トランザクションで足す（書き手のスレッド）。**冪等**（鍵で見つかれば足さない）なので、途中で止まっても同じページをもう一度当てて構わない。
  足すもの: 記事（URL。本文・訳・分析済みの内容も一緒）・物（key。別名は和集合）・関係（両端の key＋種類）・主張・出来事・利用者の操作（user・URL・種類）・見張り・物のメモ・設定の文書。
  足さないもの: 派生（分析の集計・地図の配置・カード・埋め込み）は勝った側が作り直す。分かれたあとに既存の行を書き換えた分・取り消した操作は、負けた側の前の DB（diverged-*）に残る（件数を結果に出す）。
- 結果（足した数・重複で捨てた数・足せなかった数・設定の食い違い）は呼ぶ側が診断と要対応に出す。
"""
from __future__ import annotations

import json
import logging
import sqlite3

from noesis import config_merge, replication, writer
from noesis.replication import dec, enc

logger = logging.getLogger("noesis.replication.merge")

PAGE_ROWS = 300
HANDLED = frozenset({"news_items", "news_body", "news_cold", "news_translation", "article_entities", "event_articles", "events", "entities", "entity_aliases", "relationships", "claims",
                     "news_actions", "watch_items", "entity_notes", "board_posts", "board_tasks", "skill_docs", "skill_versions"})


def _cols(con, table: str) -> list[str]:
    return [r[1] for r in con.execute(f"PRAGMA table_info({replication._qi(table)})")]  # noqa: SLF001


# ---- 負けた側: 自然な鍵の形にする ----

class _Keys:
    """id → 自然な鍵（読み取りの接続で。ページの中だけの覚え）。"""

    def __init__(self, con: sqlite3.Connection) -> None:
        self.con = con
        self._url: dict[int, str | None] = {}
        self._key: dict[int, str | None] = {}

    def url(self, item_id) -> str | None:
        if item_id is None:
            return None
        if item_id not in self._url:
            r = self.con.execute("SELECT url FROM news_items WHERE id = ?", (item_id,)).fetchone()
            self._url[item_id] = r[0] if r else None
        return self._url[item_id]

    def key(self, entity_id) -> str | None:
        if entity_id is None:
            return None
        if entity_id not in self._key:
            r = self.con.execute("SELECT key FROM entities WHERE id = ?", (entity_id,)).fetchone()
            self._key[entity_id] = r[0] if r else None
        return self._key[entity_id]


def _row(con: sqlite3.Connection, table: str, where: str, args: tuple) -> dict | None:
    r = con.execute(f"SELECT * FROM {replication._qi(table)} WHERE {where}", args).fetchone()  # noqa: SLF001
    return {k: enc(v) for k, v in dict(r).items()} if r is not None else None


def _without(row: dict | None, *drop: str) -> dict | None:
    return None if row is None else {k: v for k, v in row.items() if k not in drop}


def build(since: int, limit: int, allowed: frozenset[str]) -> dict:
    """負けた側が配る 1 ページ（`repl_log` の seq > since を最大 limit 行）。許された区分の外の行は渡さず数だけ残す。"""
    replication.refresh_configs(force=True)      # 設定の文書の変わりを記録に載せてから読む
    con = replication.ro()
    try:
        con.execute("BEGIN")
        latest = replication.latest_seq(con)
        tabs = replication.sync_tables(replication.q_sqlite(con))
        bad = replication._forbidden(con, tabs, allowed)  # noqa: SLF001
        log = con.execute("SELECT seq, tbl, pk, op FROM repl_log WHERE seq > ? AND tbl <> '_origin' ORDER BY seq LIMIT ?", (max(0, int(since)), limit + 1)).fetchall()
        more = len(log) > limit
        log = log[:limit]
        until = log[-1][0] if log else latest
        if not more:
            until = max(until, latest)
        keys = _Keys(con)
        arts: set[int] = set()
        ents: set[int] = set()
        evs: set[int] = set()
        rels: list[int] = []
        claims: list[int] = []
        actions: list[int] = []
        watches: list[int] = []
        notes: list[int] = []
        bposts: list[int] = []
        btasks: list[str] = []
        sdocs: list[list] = []
        svers: list[list] = []
        cfgs: set[str] = set()
        skipped: dict[str, int] = {}
        deleted = 0
        for _seq, tbl, pk, op in log:
            ids = json.loads(pk) if not tbl.startswith("config:") else []
            if tbl.startswith("config:"):
                cfgs.add(tbl[7:])
            elif op == "delete":
                deleted += 1
                if tbl in HANDLED:
                    skipped[f"{tbl}(削除)"] = skipped.get(f"{tbl}(削除)", 0) + 1
            elif tbl in ("news_items", "news_body", "news_cold", "news_translation"):
                arts.add(ids[0])
            elif tbl == "article_entities":
                arts.add(ids[0])
            elif tbl == "event_articles":
                arts.add(ids[0])
                r = con.execute("SELECT event_id FROM event_articles WHERE article_id = ?", (ids[0],)).fetchone()
                if r:
                    evs.add(r[0])
            elif tbl == "events":
                evs.add(ids[0])
            elif tbl == "entities":
                ents.add(ids[0])
            elif tbl == "entity_aliases":
                r = con.execute("SELECT entity_id FROM entity_aliases WHERE id = ?", (ids[0],)).fetchone()
                if r:
                    ents.add(r[0])
            elif tbl == "relationships":
                rels.append(ids[0])
            elif tbl == "claims":
                claims.append(ids[0])
            elif tbl == "news_actions":
                actions.append(ids[0])
            elif tbl == "watch_items":
                watches.append(ids[0])
            elif tbl == "entity_notes":
                notes.append(ids[0])
            elif tbl == "board_posts":
                bposts.append(ids[0])
            elif tbl == "board_tasks":
                btasks.append(ids[0])
            elif tbl == "skill_docs":
                sdocs.append(ids)
            elif tbl == "skill_versions":
                svers.append(ids)
            else:
                skipped[tbl] = skipped.get(tbl, 0) + 1
        withheld = 0

        def ok(table: str, row: dict | None) -> bool:
            nonlocal withheld
            if row is None:
                return False
            if not replication._row_allowed(tabs[table], row, allowed, bad):  # noqa: SLF001
                withheld += 1
                return False
            return True

        out: dict[str, list] = {"articles": [], "entities": [], "relationships": [], "claims": [], "events": [], "actions": [], "watch": [], "notes": []}
        for aid in sorted(arts):
            row = _row(con, "news_items", "id = ?", (aid,))
            if row is None:
                continue
            out["articles"].append({"url": row["url"], "row": _without(row, "id"),
                                    "body": _without(_row(con, "news_body", "item_id = ?", (aid,)), "item_id"), "cold": _without(_row(con, "news_cold", "item_id = ?", (aid,)), "item_id"),
                                    "translation": _without(_row(con, "news_translation", "item_id = ?", (aid,)), "item_id"),
                                    "entities": [k for (k,) in con.execute("SELECT e.key FROM article_entities a JOIN entities e ON e.id = a.entity_id WHERE a.article_id = ? ORDER BY e.key", (aid,))]})
        for eid in sorted(ents):
            row = _row(con, "entities", "id = ?", (eid,))
            if ok("entities", row):
                out["entities"].append({"key": row["key"], "row": _without(row, "id"), "aliases": [a for (a,) in con.execute("SELECT alias FROM entity_aliases WHERE entity_id = ? ORDER BY alias", (eid,))]})
        for rid in rels:
            row = _row(con, "relationships", "id = ?", (rid,))
            if ok("relationships", row) and keys.key(row["subject_id"]) and keys.key(row["object_id"]):
                out["relationships"].append({"subject": keys.key(row["subject_id"]), "object": keys.key(row["object_id"]), "row": _without(row, "id", "subject_id", "object_id")})
        for cid in claims:
            row = _row(con, "claims", "id = ?", (cid,))
            if ok("claims", row):
                out["claims"].append({"article": keys.url(row["article_id"]), "entity": keys.key(row["entity_id"]), "source_article": keys.url(row["source_article_id"]),
                                      "row": _without(row, "id", "article_id", "entity_id", "source_article_id", "document_id")})
        for vid in sorted(evs):
            row = _row(con, "events", "id = ?", (vid,))
            if row is not None and keys.url(row["rep_id"]):
                out["events"].append({"rep": keys.url(row["rep_id"]), "row": _without(row, "id", "rep_id"),
                                      "articles": [keys.url(a) for (a,) in con.execute("SELECT article_id FROM event_articles WHERE event_id = ? ORDER BY article_id", (vid,)) if keys.url(a)]})
        for xid in actions:
            row = _row(con, "news_actions", "id = ?", (xid,))
            if row is not None and keys.url(row["item_id"]):
                out["actions"].append({"user_id": row["user_id"], "url": keys.url(row["item_id"]), "action": row["action"], "at": row["at"]})
        for wid in watches:
            row = _row(con, "watch_items", "id = ?", (wid,))
            if ok("watch_items", row) and keys.key(row["entity_id"]):
                out["watch"].append({"entity": keys.key(row["entity_id"]), "row": _without(row, "id", "entity_id")})
        for nid in notes:
            row = _row(con, "entity_notes", "entity_id = ?", (nid,))
            if ok("entity_notes", row) and keys.key(nid):
                out["notes"].append({"entity": keys.key(nid), "row": _without(row, "entity_id")})
        from noesis import board

        out["board"] = board.merge_bundle(con, bposts, btasks)
        from noesis import skills

        out["skills"] = skills.merge_bundle(con, sdocs, svers)
        configs = []
        for name in sorted(cfgs):
            d = con.execute("SELECT ver, body, at FROM repl_docs WHERE name = ?", (name,)).fetchone()
            if d is not None:
                configs.append({"name": name, "ver": d["ver"], "body": d["body"], "at": d["at"]})
        page: dict = {"since": int(since), "until": int(until), "latest": latest, "has_more": more, "items": out, "configs": configs, "skipped": skipped, "withheld": withheld, "deleted": deleted}
        # 検索テーマ（channels）の id は両方で別の物を指しうるので、全ページに現物を付ける（勝った側が振り直しの表を毎回同じに作れる）。取得の状態は最後のページだけ
        page["channels_doc"] = replication._config_body("channels")  # noqa: SLF001
        if not more:
            from noesis import polling

            page["fetch_state"] = dict(list(polling.all_states().items())[:2000])
        return page
    finally:
        con.close()


# ---- 勝った側: 足す ----

def _insert(c, table: str, row: dict, cols: list[str], extra: dict | None = None) -> int:
    """列の無いものは読み飛ばし、id を渡さずに足す（採番は自分の側）。足した行の rowid。"""
    vals = {k: dec(v) for k, v in {**row, **(extra or {})}.items() if k in cols and k != "id"}
    names = list(vals)
    cur = c.execute(f"INSERT INTO {replication._qi(table)} ({', '.join(replication._qi(n) for n in names)}) VALUES ({', '.join('?' * len(names))})", [vals[n] for n in names])  # noqa: SLF001
    return int(cur.lastrowid)


def _id(c, sql: str, args: tuple) -> int | None:
    r = c.execute(sql, args).fetchone()
    return int(r[0]) if r else None


def apply(page: dict, *, split_at: str = "") -> dict:
    """bundle の 1 ページを自分（勝った側）へ足す。書き手のスレッドで 1 トランザクション。冪等。
    split_at: 自分が正本になった時刻（設定の文書を「自分も変えたか」で見分ける）。戻りは件数の表。"""
    from noesis import db as news_db

    items = page.get("items") or {}
    pre = _merge_channels(page.get("channels_doc"), split_at)
    remap = pre["remap"]
    if remap:      # theirs の検索テーマの id が振り直された: 記事の source_key（search:<id>:…）を付け替える
        for a in items.get("articles", []):
            a["row"]["source_key"] = config_merge.remap_key(str(a["row"].get("source_key") or ""), remap)

    def do() -> dict:
        st = {"added": {}, "duplicate": {}, "unresolved": {}, "config_conflicts": [], "config_adopted": []}

        def add(k: str) -> None:
            st["added"][k] = st["added"].get(k, 0) + 1

        def dup(k: str) -> None:
            st["duplicate"][k] = st["duplicate"].get(k, 0) + 1

        def lost(k: str) -> None:
            st["unresolved"][k] = st["unresolved"].get(k, 0) + 1

        with news_db.engine().begin() as conn:
            c = conn.connection.cursor()      # 生の接続（trigger は動く＝自分の repl_log・FTS に載る）
            cols = {t: _cols(conn.connection, t) for t in ("news_items", "news_body", "news_cold", "news_translation", "entities", "relationships", "claims", "events", "news_actions", "watch_items", "entity_notes")}
            ent_id: dict[str, int | None] = {}
            art_id: dict[str, int | None] = {}

            def eid(key: str | None) -> int | None:
                if key is None:
                    return None
                if key not in ent_id:
                    ent_id[key] = _id(c, "SELECT id FROM entities WHERE key = ?", (key,))
                return ent_id[key]

            def aid(url: str | None) -> int | None:
                if url is None:
                    return None
                if url not in art_id:
                    art_id[url] = _id(c, "SELECT id FROM news_items WHERE url = ?", (url,))
                return art_id[url]

            for e in items.get("entities", []):
                have = eid(e["key"])
                if have is None:
                    ent_id[e["key"]] = _insert(c, "entities", e["row"], cols["entities"])
                    have = ent_id[e["key"]]
                    add("entities")
                else:
                    dup("entities")
                for alias in e.get("aliases", []):
                    if c.execute("SELECT 1 FROM entity_aliases WHERE entity_id = ? AND alias = ?", (have, alias)).fetchone() is None:
                        c.execute("INSERT INTO entity_aliases (entity_id, alias) VALUES (?, ?)", (have, alias))
                        add("entity_aliases")
            for a in items.get("articles", []):
                have = aid(a["url"])
                if have is None:
                    art_id[a["url"]] = have = _insert(c, "news_items", {**a["row"], "dup_of": None}, cols["news_items"])
                    add("news_items")
                else:
                    dup("news_items")
                lvl = (c.execute("SELECT store_level FROM news_items WHERE id = ?", (have,)).fetchone() or (0,))[0] or 0      # 段下げで手放した物を、相手の全部の写しで戻さない
                for tbl, key in (("news_body", "body"), ("news_cold", "cold"), ("news_translation", "translation")):
                    if (tbl == "news_body" and lvl >= 2) or (tbl != "news_body" and lvl >= 3):
                        continue
                    if a.get(key) and c.execute(f"SELECT 1 FROM {tbl} WHERE item_id = ?", (have,)).fetchone() is None:      # 本文・訳は、無いときだけ（自分の側の物を守る）
                        _insert_child(c, tbl, a[key], cols[tbl], have)
                        add(tbl)
                for k in a.get("entities", []):
                    e_id = eid(k)
                    if e_id is None:
                        lost("article_entities")
                    elif c.execute("SELECT 1 FROM article_entities WHERE article_id = ? AND entity_id = ?", (have, e_id)).fetchone() is None:
                        c.execute("INSERT INTO article_entities (article_id, entity_id) VALUES (?, ?)", (have, e_id))
                        add("article_entities")
            for r in items.get("relationships", []):
                s_id, o_id = eid(r["subject"]), eid(r["object"])
                if s_id is None or o_id is None:
                    lost("relationships")
                elif _id(c, "SELECT id FROM relationships WHERE subject_id = ? AND object_id = ? AND type = ?", (s_id, o_id, r["row"]["type"])) is not None:
                    dup("relationships")
                else:
                    _insert(c, "relationships", r["row"], cols["relationships"], {"subject_id": s_id, "object_id": o_id})
                    add("relationships")
            for cl in items.get("claims", []):
                a_id, e_id, s_id = aid(cl["article"]), eid(cl["entity"]), aid(cl["source_article"])
                if (cl["article"] and a_id is None) or (cl["entity"] and e_id is None):
                    lost("claims")
                    continue
                row = cl["row"]
                if c.execute("SELECT 1 FROM claims WHERE article_id IS ? AND entity_id IS ? AND kind = ? AND text = ? AND value = ?", (a_id, e_id, row["kind"], row["text"], row["value"])).fetchone():
                    dup("claims")
                else:
                    _insert(c, "claims", row, cols["claims"], {"article_id": a_id, "entity_id": e_id, "source_article_id": s_id})
                    add("claims")
            for ev in items.get("events", []):
                rep = aid(ev["rep"])
                if rep is None:
                    lost("events")
                elif _id(c, "SELECT id FROM events WHERE rep_id = ?", (rep,)) is not None:
                    dup("events")
                else:
                    new = _insert(c, "events", ev["row"], cols["events"], {"rep_id": rep})
                    add("events")
                    for u in ev.get("articles", []):
                        a_id = aid(u)
                        if a_id is not None and c.execute("SELECT 1 FROM event_articles WHERE article_id = ?", (a_id,)).fetchone() is None:
                            c.execute("INSERT INTO event_articles (article_id, event_id) VALUES (?, ?)", (a_id, new))
            for x in items.get("actions", []):
                a_id = aid(x["url"])
                if a_id is None:
                    lost("news_actions")
                elif c.execute("SELECT 1 FROM news_actions WHERE user_id = ? AND item_id = ? AND action = ?", (x["user_id"], a_id, x["action"])).fetchone():
                    dup("news_actions")
                else:
                    c.execute("INSERT INTO news_actions (user_id, item_id, action, at) VALUES (?, ?, ?, ?)", (x["user_id"], a_id, x["action"], x["at"]))
                    add("news_actions")
            for w in items.get("watch", []):
                e_id = eid(w["entity"])
                if e_id is None:
                    lost("watch_items")
                elif c.execute("SELECT 1 FROM watch_items WHERE entity_id = ?", (e_id,)).fetchone():
                    dup("watch_items")
                else:
                    _insert(c, "watch_items", w["row"], cols["watch_items"], {"entity_id": e_id})
                    add("watch_items")
            for n in items.get("notes", []):
                e_id = eid(n["entity"])
                if e_id is None:
                    lost("entity_notes")
                    continue
                mine = c.execute("SELECT updated_at FROM entity_notes WHERE entity_id = ?", (e_id,)).fetchone()
                if mine is None:
                    _insert_child(c, "entity_notes", n["row"], cols["entity_notes"], e_id, key="entity_id")
                    add("entity_notes")
                elif str(n["row"].get("updated_at") or "") > str(mine[0] or ""):
                    c.execute("UPDATE entity_notes SET body = ?, updated_at = ?, updated_by = ? WHERE entity_id = ?", (n["row"].get("body", ""), n["row"].get("updated_at"), n["row"].get("updated_by", 0), e_id))
                    add("entity_notes(更新)")
                else:
                    dup("entity_notes")
            from noesis import board

            board.merge_apply(c, items.get("board") or {}, add, dup, lost)
            from noesis import skills

            skills.merge_apply(c, items.get("skills") or {}, add, dup, lost)
        return st
    st = writer.run("news.replication.merge", do, user=False)
    st["channel_remap"] = remap
    st["config_conflicts"].extend(pre["conflicts"])
    st["unresolved"]["channels"] = len(pre["unresolved"])
    if not st["unresolved"]["channels"]:
        del st["unresolved"]["channels"]
    for cfg in page.get("configs") or []:
        if cfg["name"] != "channels":      # channels は上で（全ページ・振り直しの表つきで）合わせた
            _merge_config(cfg, split_at, st, remap)
    if page.get("fetch_state"):
        from noesis import polling

        adopted = polling.adopt({config_merge.remap_key(k, remap): v for k, v in page["fetch_state"].items() if isinstance(v, dict)})
        if adopted:
            st["added"]["fetch_state"] = adopted
    return st


def _insert_child(c, table: str, row: dict, cols: list[str], parent: int, *, key: str = "item_id") -> None:
    vals = {k: dec(v) for k, v in row.items() if k in cols and k != key}
    vals[key] = parent
    names = list(vals)
    c.execute(f"INSERT INTO {replication._qi(table)} ({', '.join(replication._qi(n) for n in names)}) VALUES ({', '.join('?' * len(names))})", [vals[n] for n in names])  # noqa: SLF001


def _mine_changed(name: str, split_at: str) -> bool:
    """自分（勝った側）が分かれたあとにこの文書を変えたか。"""
    replication.refresh_configs(force=True)
    con = replication.ro()
    try:
        row = con.execute("SELECT at FROM repl_docs WHERE name = ?", (name,)).fetchone()
    finally:
        con.close()
    return row is not None and bool(split_at) and str(row["at"]) >= split_at


def _load(body: str | None):
    try:
        return json.loads(body) if body else None
    except ValueError:
        return None


def _write_doc(name: str, doc: dict) -> None:
    from noesis import replica

    replica._apply_config(name, config_merge.dumps(doc) if name != "settings" else json.dumps(doc, ensure_ascii=False, sort_keys=True, separators=(",", ":")))  # noqa: SLF001
    replication.refresh_configs(force=True)


def _merge_channels(theirs_body: str | None, split_at: str) -> dict:
    """検索テーマ（channels.json）を項目ごとに合わせ、theirs の id の振り直しの表を返す。全ページで呼ぶ（冪等）。
    自分が分かれたあとに変えていなければ相手の物をそのまま採る（id も同じ前提）。"""
    out = {"remap": {}, "conflicts": [], "unresolved": []}
    theirs = _load(theirs_body)
    if not theirs or not isinstance(theirs.get("channels"), list):
        return out
    mine_body = replication._config_body("channels")  # noqa: SLF001
    mine = _load(mine_body)
    if mine is None:
        _write_doc("channels", theirs)
        return out
    if mine == theirs:
        return out
    if not _mine_changed("channels", split_at):
        _write_doc("channels", theirs)      # 自分は触っていない: 相手の物を採る
        return out
    merged, remap, info = config_merge.merge_channels_doc(mine, theirs)
    if merged != mine:
        _write_doc("channels", merged)
    out["remap"] = remap or config_merge.channel_remap(merged["channels"], theirs["channels"])
    out["conflicts"] = [f"channels:{n}" for n in info["conflicts"]]
    out["unresolved"] = info["unresolved"]
    return out


def _merge_config(cfg: dict, split_at: str, st: dict, remap: dict | None = None) -> None:
    """設定の文書: 同じなら何もしない。自分が分かれたあとに変えていなければ相手の物を採る。
    両方で変えていれば**項目ごとに**合わせる（自分＝勝った側の id・値を優先。相手にだけある項目は足す）。同じ項目を別の値に変えていたら食い違いとして知らせる。"""
    name, body = cfg["name"], cfg["body"]
    if name not in replication.CONFIGS:
        return
    mine = replication._config_body(name)  # noqa: SLF001
    if mine == body:
        return
    from noesis import replica

    row_exists = mine is not None
    if name in replication.SIMPLE_DOCS and row_exists and _mine_changed(name, split_at):
        return      # 小さな文書（外した語・局の設定）は、両方で変えていたら勝った側のまま（食い違いにも出さない）
    if not row_exists or not _mine_changed(name, split_at):
        replica._apply_config(name, body)  # noqa: SLF001
        replication.refresh_configs(force=True)
        st["config_adopted"].append(name)
        return
    m, t = _load(mine), _load(body)
    if name == "users" or not isinstance(m, (dict, list)) or type(m) is not type(t):
        st["config_conflicts"].append(name)      # 利用者は項目ごとの合わせをしない（勝った側を採る）
        return
    merged, _, info = config_merge.merge_doc(name, m, t, None, remap)
    if merged != m:
        _write_doc(name, merged)
        st.setdefault("config_merged", []).append(name)
    st["config_conflicts"] += [f"{name}:{n}" for n in info["conflicts"]]


def totals(into: dict, st: dict) -> dict:
    """ページごとの結果を足し合わせる。"""
    for k in ("added", "duplicate", "unresolved"):
        into.setdefault(k, {})
        for t, n in st.get(k, {}).items():
            into[k][t] = into[k].get(t, 0) + n
    into.setdefault("channel_remap", {}).update(st.get("channel_remap") or {})
    for k in ("config_conflicts", "config_adopted", "config_merged"):
        into.setdefault(k, [])
        into[k] = sorted({*into[k], *st.get(k, [])})
    return into


def summary(t: dict) -> str:
    """要対応に出す 1 行の文。"""
    added = sum(t.get("added", {}).values())
    dups = sum(t.get("duplicate", {}).values())
    lost = sum(t.get("unresolved", {}).values())
    skipped = sum(t.get("not_merged", {}).values())
    line = f"分かれていた間の書き込みを 1 つに合わせました（足した {added} 件・重複で捨てた {dups} 件"
    if lost:
        line += f"・足せなかった {lost} 件"
    if skipped:
        line += f"・足さない種類の変更 {skipped} 件"
    line += "）"
    if t.get("config_conflicts"):
        line += f"。設定の食い違い（勝った側の値を採りました）: {', '.join(t['config_conflicts'])}"
    if t.get("config_merged"):
        line += f"。設定は項目ごとに合わせました: {', '.join(t['config_merged'])}"
    if t.get("channel_remap"):
        line += f"。検索テーマの id を振り直しました: {', '.join(f'{a}→{b}' for a, b in sorted(t['channel_remap'].items()))}"
    return line + "。負けた側の前のデータは replication/diverged-* に 30 日残します"

