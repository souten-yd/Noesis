"""物の名前の整え・複合名の分割・括弧の別名の名寄せ（規則だけ・LLM なし・2026-11-30「物と関係の改善 1」）。

目的: 物差し（eval-extract）で、物の誤りの上位は「複合（言い回し付き）16」「名寄せ漏れ 9」だった。取り出した名前に、所有格（Amazon's eero 7）・括弧の注記（X（旧 Twitter）・明和産業（8103）・iPhone 17（256GB））・
種類の語の尾（… earbuds・… power bank）・「A と B」「A and B」が混ざる。**個別の辞書でなく、形の規則と DB の実在（すでにある物）で決める**。

- `clean_name`: ①末尾の括弧が注記（旧・formerly・可能性・など）か、数字・容量・コードだけなら外す ②所有格の持ち主が DB に実在する組織（記事 2 件以上）なら外す（Dragon's Dogma のような作品名は持ち主が組織でないので残る）
  ③①②のあとで、先頭が固有名の印を持つとき、尾の種類の語（earbuds・app・chip など閉じた一覧）を外す。結果が 2 文字未満・変わらないなら元のまま。
- `split_parts`: 「A と B」「A and B」「A & B」「A、B」の両側が、DB に実在する物（記事 2 件以上）の名前と一致するときだけ分ける（Pokémon Winds and Waves・UK Research and Innovation のような 1 つの名前は、両側が実在しないので残る）。
- `paren_alias`: 「X(Y)」の Y が別の物の名前と一致し、2 つが同じ記事に出ていれば、同じ物（括弧が別名）として名寄せする（`GTA6` と `グランド・セフト・オートVI(GTA6)`）。
- 適用: 登録のとき（`entities._get_or_create` が `clean_name`）と、夜・CLI の `sweep`（entity id の昇順・カーソル・冪等・版が変われば最初から）。外す・寄せる記録は `entity_merges`（名寄せと同じ。戻せる）。分割は元の物を `entity_retirements`（理由 split）に残す。
"""
from __future__ import annotations

import re
import unicodedata

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from qnapnewshub import entity_merge, rel_quality, searchindex, thing_filter
from qnapnewshub.db import ArticleEntity, Claim, Entity, EntityAlias
from qnapnewshub.extract import normalize_key

VERSION = "tn1"
BATCH = 500
MIN_ARTICLES_EXIST = 2      # 持ち主・分割の相手が「実在する物」とみなす記事の数
_META_CURSOR, _META_VERSION = "tn_cursor", "tn_version"

_PAREN_TAIL = re.compile(r"\s*[(（]([^()（）]*)[)）]\s*$")
_NOTE = re.compile(r"旧|元|formerly|a\.?k\.?a|別名|可能性|仮称|など|等|という名前|also known|previously|ex-", re.I)
_CODE = re.compile(r"^\d{3,}$|^[\d.,]+\s?(?:gb|tb|mb|ml|mm|cm|kg|インチ|型|円|万円|%)(?:[/・,／]\s?\S{1,8})?$", re.I)      # 3 桁以上の数（年・証券コード）か容量などの単位つき。「Phone (3)」の 1〜2 桁は型番なので外さない
_POSSESSIVE = re.compile(r"^(.+?)['’]s\s+(.+)$")
_HAS_MARK = re.compile(r"[A-Z0-9]|[^\x00-\x7f]")
_AND = re.compile(r"^(.+?)(?:\s+and\s+|\s*&\s*|\s*、\s*|\s*,\s+)(.+)$")
_CONTRACTION = frozenset("who it he she that there what here let how where".split())      # 所有格でない短縮形（Who's・It's）。文法語の閉じた一覧
_TO = re.compile(r"^([A-Za-z][A-Za-z0-9.+\-]{1,30})と([A-Za-z][A-Za-z0-9.+\-]{1,30})$")


def _nfkc(s: str) -> str:
    return unicodedata.normalize("NFKC", str(s or "")).strip()


def clean_name(name: str, org_keys: frozenset | set) -> str:
    """名前の整え。org_keys は DB に実在する組織（記事 2 件以上）の正規化キー。整えられなければ元の名前。"""
    out = str(name or "").strip()
    m = _PAREN_TAIL.search(out)
    if m and m.start() > 0 and (_NOTE.search(m.group(1)) or _CODE.match(_nfkc(m.group(1)))):
        out = out[:m.start()].strip()
    owner_stripped = False
    m = _POSSESSIVE.match(_nfkc(out))
    if m and normalize_key(m.group(1)) in org_keys and normalize_key(m.group(1)) not in _CONTRACTION and (m.group(2).strip()[:1].isupper() or re.search(r"\d", m.group(2))):      # 残りが固有名・型番らしい（先頭が大文字か数字を含む）ときだけ
        out, owner_stripped = f"{m.group(1).strip()} {m.group(2).strip()}", True      # 「Amazon's eero 7」→「Amazon eero 7」（持ち主を残して 's だけ外す。同じ名前の物があれば名寄せされる）
    toks = out.split()
    if len(toks) >= 2 and (owner_stripped or _HAS_MARK.match(toks[0])) and any(_HAS_MARK.search(t) for t in toks[:-1]):
        t = rel_quality._CAT_TAIL.sub("", out).strip()
        if t and t != out and re.search(r"\d|[A-Z].*[A-Z]", t.split()[-1]):      # 残りの最後の語が型番らしい（数字か大文字 2 つ以上）ときだけ
            out = t
    return out if len(normalize_key(out)) >= 2 else str(name or "")


def split_parts(name: str, exist_keys: frozenset | set) -> list[str] | None:
    """「A と B」「A and B」の両側が実在する物の名前と一致するときだけ [A, B]。それ以外は None。"""
    n = _nfkc(name)
    m = _TO.match(n) or _AND.match(n)
    if not m:
        return None
    a, b = m.group(1).strip(), m.group(2).strip()
    ka, kb = normalize_key(a), normalize_key(b)
    if ka and kb and ka != kb and ka in exist_keys and kb in exist_keys:
        return [a, b]
    return None


def ascii_to_parts(name: str) -> list[str] | None:
    """「TypeScriptとPython」のように英数字の語を「と」で並べた名前は、日本語の並列（固有名の一部になりにくい）。実在しなくても分ける。"""
    m = _TO.match(_nfkc(name))
    return [m.group(1), m.group(2)] if m and normalize_key(m.group(1)) != normalize_key(m.group(2)) else None


def paren_inner(name: str) -> str:
    m = _PAREN_TAIL.search(str(name or ""))
    return m.group(1).strip() if m and m.start() > 0 else ""


# ---- 既存の物に当てる（夜・CLI。冪等・再開できる） ----

def _meta(db: Session, key: str, default: str = "") -> str:
    return rel_quality._meta(db, key, default)


def known_org_keys(db: Session) -> frozenset:
    """DB に実在する組織（記事 2 件以上）の正規化キー（所有格の持ち主の判定用）。"""
    return frozenset(k for (k,) in db.execute(select(Entity.key).where(Entity.type == "org", Entity.article_count >= MIN_ARTICLES_EXIST, Entity.sensitivity == "public")))


def _known_keys(db: Session) -> tuple[frozenset, frozenset]:
    """(実在する組織のキー, 実在する物のキー)。記事 MIN_ARTICLES_EXIST 件以上・公開。"""
    org, anyk = set(), set()
    for key, typ in db.execute(select(Entity.key, Entity.type).where(Entity.article_count >= MIN_ARTICLES_EXIST, Entity.sensitivity == "public")):
        anyk.add(key)
        if typ == "org":
            org.add(key)
    return frozenset(org), frozenset(anyk)


def _articles(db: Session, eid: int) -> set[int]:
    return {a for (a,) in db.execute(select(ArticleEntity.article_id).where(ArticleEntity.entity_id == eid))}


def _recount(db: Session, ids) -> None:
    for eid in ids:
        ent = db.get(Entity, eid)
        if ent is not None:
            ent.article_count = int(db.scalar(select(func.count()).select_from(ArticleEntity).where(ArticleEntity.entity_id == eid)) or 0)


def _same_kind(a: str, b: str) -> bool:
    return entity_merge.compatible(a, b)


def sweep(db: Session, limit: int = BATCH, *, reset: bool = False) -> dict:
    """物の id の昇順に limit 個。名前の整え（改名か、同じ名前の物があれば名寄せ）・複合名の分割・括弧の別名の名寄せ。
    {"checked", "renamed", "merged", "split", "paren_merged", "done"}。コミットは呼ぶ側。"""
    if reset or _meta(db, _META_VERSION) != VERSION:
        rel_quality._set_meta(db, _META_VERSION, VERSION)
        rel_quality._set_meta(db, _META_CURSOR, "0")
    cursor = int(_meta(db, _META_CURSOR, "0") or 0)
    ents = list(db.scalars(select(Entity).where(Entity.id > cursor, Entity.sensitivity == "public").order_by(Entity.id).limit(limit)))
    out = {"checked": len(ents), "renamed": 0, "merged": 0, "split": 0, "paren_merged": 0, "done": len(ents) < limit}
    if not ents:
        return out
    org_keys, exist = _known_keys(db)
    touched_articles: set[int] = set()
    for ent in ents:
        rel_quality._set_meta(db, _META_CURSOR, str(ent.id))
        if db.get(Entity, ent.id) is None or ent.sensitivity != "public":
            continue
        parts = split_parts(ent.name, exist) or ascii_to_parts(ent.name)
        if parts and ent.article_count <= 3:
            arts = _articles(db, ent.id)
            first = None
            for p in parts:
                key = normalize_key(p)
                tgt = db.scalar(select(Entity).where(Entity.key == key)) or entity_merge.resolve_key(db, key)
                if tgt is None:      # 実在しない側は作る（元の物の種類・日時を引き継ぐ）
                    tgt = Entity(key=key, name=p[:200], type=ent.type, first_seen=ent.first_seen, last_seen=ent.last_seen)
                    db.add(tgt)
                    db.flush()
                first = first or tgt
                for a in arts:
                    if db.get(ArticleEntity, (a, tgt.id)) is None:
                        db.add(ArticleEntity(article_id=a, entity_id=tgt.id))
                _recount(db, [tgt.id])
            if first is not None:
                db.execute(update(Claim).where(Claim.entity_id == ent.id).values(entity_id=first.id))      # 主張は最初の物へ（関係は外す）
                db.flush()
                if thing_filter.retire(db, ent, "split"):
                    out["split"] += 1
                    touched_articles |= arts
                continue
        new = clean_name(ent.name, org_keys)
        if new != ent.name and normalize_key(new) != ent.key:
            nk = normalize_key(new)
            other = db.scalar(select(Entity).where(Entity.key == nk, Entity.id != ent.id)) or entity_merge.resolve_key(db, nk)
            if other is not None and other.id != ent.id:
                if _same_kind(other.type, ent.type) and entity_merge.merge(db, other.id, ent.id, mode="auto", reason="name") is not None:
                    out["merged"] += 1
                    touched_articles |= _articles(db, other.id)
                continue
            arts = _articles(db, ent.id)
            if not db.scalar(select(EntityAlias.id).where(EntityAlias.entity_id == ent.id, EntityAlias.alias == ent.name[:200])):
                db.add(EntityAlias(entity_id=ent.id, alias=ent.name[:200]))
            ent.name, ent.key = new[:200], nk
            db.flush()
            out["renamed"] += 1
            touched_articles |= arts
            continue
        inner = paren_inner(ent.name)
        if inner and len(normalize_key(inner)) >= 2:
            other = db.scalar(select(Entity).where(Entity.key == normalize_key(inner), Entity.id != ent.id, Entity.sensitivity == "public"))
            if other is not None and _same_kind(other.type, ent.type) and _articles(db, ent.id) & _articles(db, other.id):
                win, lose = (other, ent) if other.article_count >= ent.article_count else (ent, other)
                if entity_merge.merge(db, win.id, lose.id, mode="auto", reason="paren") is not None:
                    out["paren_merged"] += 1
                    touched_articles |= _articles(db, win.id)
    if touched_articles:
        searchindex.reindex_ids(db.connection(), sorted(touched_articles))
    return out
