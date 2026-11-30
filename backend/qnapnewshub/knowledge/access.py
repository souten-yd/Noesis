"""スコープつきの読み出し: 分野の一覧・検索・文書の読み出し・変更の配り（/changes の分野ごと）。

- **スコープ**（pool.Scope）: 既定は公開だけ。金庫も読むには、利用者が include_vault を明示し、かつ許されていること（本人のログイン `session`、または連携の鍵のスコープ `vault`）。
  許されていないのに求めたら 403（黙って公開だけにしない）。金庫の分野を名指ししてもスコープが無ければ 403（pool.acquire）。
- 検索は索引（題と要旨）が既定。deep=true で、開ける分野の本体（チャンク）も探す。q が無く vector だけでも探せる（INT8 の総当たり）。
- 金庫から返す文字列は VaultText（guard）。
- 同期の関数（スレッドで呼ぶ）。
"""
from __future__ import annotations


from qnapnewshub.auth import AuthUser
from qnapnewshub import loadlog
from qnapnewshub.knowledge import guard, pool, registry, shardstore
from qnapnewshub.knowledge.registry import Shard, ShardError

SEARCH_LIMIT_MAX = 100
MANIFEST_LIMIT_MAX = 500


def vault_permitted(user: AuthUser) -> bool:
    """金庫の読み書きが許されるか。本人のログイン（session）か、連携の鍵（scope=link）でつないだとき金庫を許した（sens に vault）トークン。"""
    if user.via == "session":
        return True
    return user.scope in ("link", "peer") and "vault" in (user.sens or "").split(",")


def scope_of(user: AuthUser, include_vault: bool = False) -> pool.Scope:
    if not include_vault:
        return pool.PUBLIC
    if not vault_permitted(user):
        raise ShardError("守る資料（金庫）を読む権限がありません。本人のログインか、ControlDeck の連携の鍵（vault）が要ります", 403)
    return pool.Scope(True)


def _mark(shard: Shard, value):
    """金庫の文字列に印を付ける（guard.VaultText）。"""
    if not shard.vault:
        return value
    if isinstance(value, str):
        return guard.VaultText(value)
    if isinstance(value, dict):
        return {k: _mark(shard, v) for k, v in value.items()}
    if isinstance(value, list):
        return [_mark(shard, v) for v in value]
    return value


def _visible(scope: pool.Scope) -> list[Shard]:
    return [s for s in registry.load().values() if scope.vault or not s.vault]


def _file_size(shard_id: str, name: str) -> int:
    p = registry.root() / shard_id / name
    return p.stat().st_size if p.exists() else 0


def list_shards(scope: pool.Scope, *, detail: bool = False) -> list[dict]:
    """分野の一覧（スコープで見える分野だけ）。件数は休止でない・DB が既にある分野だけ（開いて数える）。detail は DB の大きさと開いている状態（エキスパート）。"""
    opened_b, opened_i = set(pool.open_bodies()), set(pool.open_indexes())
    out = []
    for sh in _visible(scope):
        row = sh.public()
        row.update(docs=None, body_chars=None, latest_seq=None)
        has_db = (registry.root() / sh.id / shardstore.INDEX_FILE).exists()
        if sh.state != "dormant" and has_db:
            with pool.acquire(sh.id, scope) as (idx, _b):
                c = shardstore.counts(idx)
            row.update(docs=c["docs"], body_chars=c["body_chars"], latest_seq=c["latest_seq"])
            if detail:
                row.update(vectors=c["vectors"], meta_only=c["meta_only"], kinds=c["kinds"])
        elif sh.state != "dormant":
            row.update(docs=0, body_chars=0, latest_seq=0)
        if detail:
            row.update(index_bytes=_file_size(sh.id, shardstore.INDEX_FILE), body_bytes=_file_size(sh.id, shardstore.BODY_FILE), index_open=sh.id in opened_i, body_open=sh.id in opened_b)
        out.append(row)
    return out


def _targets(scope: pool.Scope, shard_ids: list[str] | None) -> tuple[list[Shard], list[dict]]:
    """検索する分野。指定が無ければ、スコープで見える・休止でない分野（休止は skipped に書く）。指定があれば、その分野（金庫でスコープ無し・休止は断る）。"""
    allshards = registry.load()
    if shard_ids:
        out = []
        for sid in dict.fromkeys(shard_ids):
            sh = allshards.get(sid)
            if sh is None:
                raise ShardError(f"分野 {sid} はありません", 404)
            out.append(sh)
        return out, []
    visible = _visible(scope)
    return [s for s in visible if s.state != "dormant"], [{"shard": s.id, "reason": "dormant"} for s in visible if s.state == "dormant"]


def search(scope: pool.Scope, q: str = "", *, shards: list[str] | None = None, deep: bool = False, vector: list[float] | None = None, limit: int = 20) -> dict:
    limit = max(1, min(int(limit or 20), SEARCH_LIMIT_MAX))
    targets, skipped = _targets(scope, shards)
    hits: list[dict] = []
    for sh in targets:
        with pool.acquire(sh.id, scope, body=deep) as (idx, body):
            ids = shardstore.search_index(idx, q, limit) if q else []
            scores: dict[int, float] = {}
            snippets: dict[int, str] = {}
            if vector is not None:
                try:
                    for d, _o, s in shardstore.vec_search(idx, vector, limit):
                        if d not in scores:
                            scores[d] = round(s, 4)
                            if d not in ids:
                                ids.append(d)
                except ValueError as exc:
                    raise ShardError(str(exc)) from None
            if deep and q and body is not None:
                for m in shardstore.search_body(body, q, limit):
                    snippets.setdefault(m["doc_id"], m["snippet"])
                    if m["doc_id"] not in ids:
                        ids.append(m["doc_id"])
            docs = shardstore.get_docs(idx, ids[:limit * 2])
        for i in ids:
            d = docs.get(i)
            if d is None:
                continue
            hit = {"shard": sh.id, "doc": _mark(sh, _brief(d))}
            if i in scores:
                hit["score"] = scores[i]
            if i in snippets:
                hit["snippet"] = _mark(sh, snippets[i])
            hits.append(hit)
    return {"hits": hits[:limit * max(1, len(targets))], "skipped": skipped, "shards": [s.id for s in targets]}


def _brief(d: dict) -> dict:
    return {k: d[k] for k in ("id", "ident", "kind", "title", "url", "source", "published_at", "version", "sensitivity", "ai_use", "store_fulltext", "abstract", "n_chunks", "updated_at")}


def get_document(scope: pool.Scope, shard_id: str, doc_id: int, *, body: bool = False) -> dict:
    sh = registry.get(shard_id)
    with pool.acquire(shard_id, scope, body=body) as (idx, bodyc):
        d = shardstore.get_doc(idx, int(doc_id))
        if d is None:
            raise ShardError("その文書はありません", 404)
        if body and d["store_fulltext"] and bodyc is not None:
            d["body"] = shardstore.read_body(bodyc, d["id"])
    return {"shard": sh.id, "doc": _mark(sh, d)}


def manifest(scope: pool.Scope, shard_id: str, *, after_id: int = 0, limit: int = MANIFEST_LIMIT_MAX) -> dict:
    """分野の文書の目録（件数・中身の指紋）。ControlDeck の移行の照合・再開に使う（N4）。金庫はスコープが要る（pool.acquire）。休止は 409。"""
    sh = registry.get(shard_id)
    limit = max(1, min(int(limit or MANIFEST_LIMIT_MAX), MANIFEST_LIMIT_MAX))
    with pool.acquire(shard_id, scope, body=True) as (idx, bodyc):
        total = shardstore.counts(idx)["docs"]
        docs = shardstore.manifest(idx, bodyc, int(after_id), limit)
    return {"shard": sh.id, "total": total, "after_id": int(after_id), "next_after": docs[-1]["id"] if len(docs) == limit else None, "docs": _mark(sh, docs)}


def feed(scope: pool.Scope, shard_id: str, *, cursor: int = 0, limit: int = shardstore.CHANGE_LIMIT_DEFAULT, with_body: bool = True) -> dict:
    """分野 1 つの変更（cursor より後）。形はニュースの /changes と同じ（cursor・latest・has_more・reset・changes）。N3 で PC の写しが選んだ分野だけ追いつくのに使う。
    delete は墓標。本体は store_fulltext の文書だけ（保存が許されない文書の本文は元々無い）。"""
    sh = registry.get(shard_id)
    cursor = max(0, int(cursor))
    limit = max(1, min(int(limit or shardstore.CHANGE_LIMIT_DEFAULT), shardstore.CHANGE_LIMIT_MAX))
    with pool.acquire(shard_id, scope, body=with_body) as (idx, bodyc):
        latest = shardstore.latest_seq(idx)
        rows, more = shardstore.feed_rows(idx, cursor, limit)
        docs = shardstore.get_docs(idx, [r["doc_id"] for r in rows if r["op"] == "upsert"])
        out = []
        for r in rows:
            if r["op"] == "delete":
                out.append({"seq": r["seq"], "kind": "docs", "id": r["doc_id"], "op": "delete", "data": None})
                continue
            d = docs.get(r["doc_id"])
            if d is None:
                continue
            if with_body and bodyc is not None and d["store_fulltext"]:
                d["body"] = shardstore.read_body(bodyc, d["id"])
            out.append({"seq": r["seq"], "kind": "docs", "id": r["doc_id"], "op": "upsert", "data": _mark(sh, d)})
    return {"shard": sh.id, "cursor": rows[-1]["seq"] if rows else cursor, "latest": latest, "has_more": more, "reset": cursor > latest, "changes": out}


def llm_text(shard_id: str, doc_id: int) -> str:
    """Noesis の LLM へ渡してよい文書の文字列（題・要旨・本文）。**LLM に渡す文書は必ずここを通す**。金庫・ai_use が allowed でない文書は VaultRefused。"""
    sh = registry.get(shard_id)
    if sh.vault:
        raise guard.VaultRefused(guard.MESSAGE)
    with pool.acquire(shard_id, pool.PUBLIC, body=True) as (idx, bodyc):
        d = shardstore.get_doc(idx, int(doc_id))
        if d is None:
            raise ShardError("その文書はありません", 404)
        if not guard.llm_allowed(vault=sh.vault, ai_use=d["ai_use"]):
            raise guard.VaultRefused(guard.MESSAGE)
        text = (shardstore.read_body(bodyc, d["id"])["text"] or "") if d["store_fulltext"] else ""
    return "\n\n".join(x for x in (d["title"], d["abstract"], text) if x)


@loadlog.timed("shard_state")
def set_state(shard_id: str, state: str) -> Shard:
    sh = registry.set_state(shard_id, state)
    pool.apply_state(shard_id)
    return sh


