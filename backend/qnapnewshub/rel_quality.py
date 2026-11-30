"""関係（relations）の確かさの付け直しと述語の選び直し（規則だけ・LLM なし・2026-11-30「物と関係の改善 1」）。

目的: 本番 58 記事の物差し（eval-extract）で、関係の適合率が 25.5%・確かさが 0.7/0.8/0.9 の 3 値で選別に使えなかった。
引用が原文にあること（tier=exact）は関係が正しい証拠にならない（述語・向き・端の選び方が誤る）ので、**根拠の文の形**から確かさを付け直す。

- **確かさの規則（`score`。0〜1・2026-12-01 に「合計の閾値」から「関門」へ直した）**: 素点は ①根拠の引用に主語と目的語の両方が出るか ②述語の手がかり ③端が題に出るか ④端の質 の合計（文脈に出す側の中の並べ方に使う）。
  **出す・出さないは関門で決める**: 出さない（`FAIL_SCORE`）のは ⓐ引用に端が 1 つも出ない・端が一般語の疑い ⓑ残る develops（rewrite 済みの後。人・組織の手がける途中の仕事。dev で適合率 11%）
  ⓒ uses・supports・replaces・competes・cites・implements（`_WEAK`）で、手がかりの語も題に出る端も無い。それ以外は出す（`PASS_SCORE`以上）。
  旧: 素点の合計に閾値（0.45）で、手がかりの語の有無に引きずられて正しい関係を落としていた（e05 の返事で当たり 85 → 59。26 本失い、はずれは 48 本消えた）。part_of・made_by は手がかりが無くても適合率が 50〜60% あるので出す。
- **確かさの置き方**: 根拠（evidences.confidence）は exact の段で `0.3 + 0.4 × score`（最大は従来の exact と同じ 0.7）。paraphrase・none は従来の `TIER_CONF` のまま（もとから文脈に出ない側）。
  関係の確かさ（relationships.confidence）は kg.recompute_relationships が根拠から数え直す（最大の根拠＋同じ関係を述べた別の文書ごとに 0.1）ので、**消さずに印を付けるだけ**。
  `kg.REL_SHOW_MIN`（0.5）未満の型つき関係は、文脈（RAG・/things/context・検索の周り・カード）へ出さない。地図は確かさで辺を細くする（消さない）。
- **述語の選び直し（`rewrite`）**: 組織 develops 完成した物（ゲーム・製品・ソフト・モデル・技術）は、物差しの注釈の規則では made_by（物 → 組織）。develops は人（開発者）・組織が「手がける」途中の仕事に残す。
  人 made_by 組織（「X 社の創業者 Y」の向きの取り違え）は、肩書き・所属の手がかりがあれば part_of（所属）へ（型の規則は人の made_by を捨てるので、そのままでは正しい所属を失う）。
  人が組織へ所属する part_of（「X 社の創業者 Y」）は、手がかりの語（創業・率い・CEO・所属 など）があるときだけ許す（`relation_ok` の例外。`member_ok`）。
- **冪等・止めても再開できる**: `sweep` は関係の id の昇順に `BATCH` 本ずつ・カーソルを news_meta に残して進める。同じ入力に同じ出力（確かさは根拠の tier・引用・題・端の名前だけから決まり、前の値を読まない）。
  **全文の判定（evidences.verdict。analysis.py の③）は rq2 の関門より優先**する（`verdict_conf`）: yes は関門で落ちる関係も文脈に出し、partial・no は消さずに出さない側へ。判定が無い関係は今までどおり rq2 だけ。
  版（`VERSION`）を上げると全部やり直す。確定（人が確認・activity_by がある関係）は触らない。
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from qnapnewshub import kg, thing_filter
from qnapnewshub.db import Document, Entity, EntityAlias, Evidence, NewsMeta, Relationship
from qnapnewshub.extract import normalize_key

VERSION = "rq2"          # 規則を変えたら上げる（全部やり直す）。rq2＝確かさを関門に・人 made_by 組織 → part_of（2026-12-01）
BATCH = 400
EXACT_BASE, EXACT_SPAN = 0.3, 0.4      # exact の根拠の確かさ = 0.3 + 0.4 × score（score 1 で従来の 0.7）
_META_CURSOR, _META_VERSION = "rq_cursor", "rq_version"

# 文脈に出す・出さない（kg.REL_SHOW_MIN）の境の素点。出す側は evidence_conf(PASS_SCORE) ≥ REL_SHOW_MIN、出さない側は evidence_conf(FAIL_SCORE) < REL_SHOW_MIN（試験が固定する）
PASS_SCORE, FAIL_SCORE = 0.40, 0.30
VERDICT_LOW = {"partial": 0.3, "no": 0.15}      # 全文の判定が partial・no の根拠の確かさ（どちらも kg.REL_SHOW_MIN 未満。試験が固定する）
_WEAK = frozenset({"uses", "supports", "replaces", "competes", "cites", "implements"})      # 手がかりが無ければ適合率が低い型（uses 14〜30%・supports 33%）

_AGENT = frozenset({"org", "person"})
_THINGS = frozenset({"game", "product", "software", "model", "tech"})
MIN_KEY = 2

# ---- 手がかりの語・形（述語ごと。NFKC・小文字にした引用に当てる） ----
_CUES: dict[str, re.Pattern] = {
    "made_by": re.compile(r"\bby\b|\bfrom\b|\bof\b|['’]s\b|\bmaker\b|\bmade\b|\bpublisher|\bdeveloper|\bstudio|\bbuilt\b|\bcreated\b|\bannounc|\blaunch|\bunveil|\brelease|"
                          r"の|製|開発元|開発会社|提供|発売|発表|公開|リリース|手がけ|制作|ブランド|デビュー作|から"),
    "develops": re.compile(r"develop|\bbuild|\bbuilt\b|\bcreat|\blaunch|\breleas|\bannounc|\bunveil|\bship|\bmaker\b|\bstudio\b|\bbehind\b|\bworking on\b|\bleads?\b|\bdesign|"
                           r"開発|発売|発表|手がけ|リリース|提供|公開|制作|運営|デビュー作|設計|率い"),
    "part_of": re.compile(r"part of|\bseries\b|\bedition\b|\bversion\b|\bwithin\b|\binside\b|\bmodule\b|\bbelong|\bmember\b|\bjoin|\bunit\b|\bdivision\b|\bsubsidiary\b|\bof the\b|\bin the\b|"
                          r"シリーズ|の一部|エディション|版|所属|傘下|内の|メンバー|加入|系列|ブランド|に含|収録|搭載"),
    "uses": re.compile(r"\buse[sd]?\b|\busing\b|\bbased on\b|\bpowered by\b|\bbuilt (?:on|with)\b|\bruns? on\b|\brunning on\b|\bon top of\b|\bwith\b|\bvia\b|\bthrough\b|\bleverag|\badopt|\bintegrat|\bwrapper|"
                       r"採用|搭載|利用|使っ|使用|使い|基づ|ベース|上で|で動|活用|組み込|連携|経由|統合"),
    "supports": re.compile(r"support|compatib|work(?:s|ing)? with|\bsupports\b|対応|サポート|互換|動作|利用可能"),
    "replaces": re.compile(r"replac|successor|supersed|\bnew version\b|後継|置き換|代わり|代替|刷新|交代|乗り換|入れ替"),
    "competes": re.compile(r"\bvs\.?\b|versus|rival|compet|alternative|against|\bbeats?\b|\boutperform|競合|ライバル|対抗|比較|対決|と比べ|を上回|を超え"),
    "implements": re.compile(r"implement|\bport(?:ed|ing)?\b|reimplement|clone|rebuild|rewrite|compatible|実装|再実装|移植|互換|準拠"),
    "cites": re.compile(r"according to|\bcite|\breport|\bsaid\b|\bstates?\b|\bclaims?\b|によると|報じ|引用|指摘|述べ|発表"),
    "contradicts": re.compile(r"contradict|\bdisput|\bdeny|\bdenies|\bdenied|反論|否定|矛盾|異なる|食い違"),
}
# 人が組織・団体に所属する（part_of の例外）。誰かの肩書き・所属を述べる形
_MEMBER_CUE = re.compile(r"found(?:er|ed)|co-?found|\bceo\b|\bcto\b|\bcfo\b|\bcoo\b|chief|president|chairman|director|executive|engineer|programmer|designer|scientist|researcher|\bhead of\b|"
                         r"\bjoin|\bleads?\b|employee|staff|\bat\b|創業|創設|率い|社長|会長|代表|役員|取締役|責任者|所属|入社|在籍|出身|氏|エンジニア|研究者|プログラマ|デザイナー")
_CAT_TAIL = re.compile(r"\s+(?:earbuds|headphones|smartphone|phone|laptop|tablet|chip|processor|app|apps|feature|features|update|updates|handheld|handhelds|console|power bank|"
                       r"mouse|keyboard|speaker|camera|monitor|charger|soundbar)$")      # 小文字の種類の語だけ（Platform・Series・Monitor のような名前の一部は外さない）


def fold_text(text: str) -> str:
    return unicodedata.normalize("NFKC", str(text or "")).casefold()


def end_keys(name: str, aliases=()) -> set[str]:
    """端の物の表記のキー集合（名前・別名・括弧を除いた形・括弧の中）。短すぎるキーは使わない。"""
    out: set[str] = set()
    for n in (name, *aliases):
        n = unicodedata.normalize("NFKC", str(n or ""))
        out.add(normalize_key(n))
        outer = re.sub(r"[(（\[【][^()（）\[\]【】]*[)）\]】]", " ", n)
        if outer.strip() != n.strip():
            out.add(normalize_key(outer))
            out |= {normalize_key(m) for m in re.findall(r"[(（\[【]([^()（）\[\]【】]*)[)）\]】]", n)}
        out.add(normalize_key(re.sub(r"^\s*the\s+", "", n, flags=re.I)))
    return {k for k in out if len(k) >= MIN_KEY and (k.isascii() is False or len(k) >= 3)}


def _hit(keys: set[str], text_key: str) -> bool:
    return bool(text_key) and any(k in text_key for k in keys)


@dataclass(frozen=True)
class End:
    name: str
    type: str
    aliases: tuple = ()
    article_count: int | None = None      # 小文字 1 語の一般語の判定にだけ使う（None は判定しない）

    @property
    def keys(self) -> set[str]:
        return end_keys(self.name, self.aliases)


def end_quality(e: End) -> float:
    """端の物の質（0〜1）。一般語・説明句・断片の疑いは低く、種類 other（不明）は少し下げる。"""
    if thing_filter.reject(e.name, e.type, context=False, article_count=e.article_count):
        return 0.0
    return 0.6 if (e.type or "other") == "other" else 1.0


def _contains(a: set[str], b: set[str]) -> bool:
    """一方の名前が他方の名前に含まれる（製品名に組織名・シリーズ名が入る）。"""
    return any(x != y and (x in y or y in x) for x in a for y in b)


def cue_of(rtype: str, quote: str, s: End, o: End) -> bool:
    q = fold_text(quote)
    if rtype in ("made_by", "develops", "part_of", "implements", "uses") and _contains(s.keys, o.keys):
        return rtype in ("made_by", "part_of")      # 製品名に組織名・親の名前が入る（Razer Tartarus と Razer）。uses・implements には手がかりにならない
    pat = _CUES.get(rtype)
    if pat is None:
        return False
    # 手がかりは、端の名前そのものを除いた文面に当てる（名前の中の "of"・"by"・「の」を拾わない）
    plain = q
    for n in (s.name, o.name, *s.aliases, *o.aliases):
        n = fold_text(n)
        if len(n) >= 2:
            plain = plain.replace(n, " ")
    return bool(pat.search(plain))


def member_ok(rtype: str, s_type: str, o_type: str, quote: str) -> bool:
    """人 part_of 組織（所属・肩書き）。手がかりの語があるときだけ許す（REL_RULES は人の part_of を許さない）。"""
    return rtype == "part_of" and s_type == "person" and o_type == "org" and bool(_MEMBER_CUE.search(fold_text(quote)))


def score(rtype: str, s: End, o: End, quote: str, title: str) -> float:
    """関係 1 本（引用が原文にそのまま出る＝exact の根拠）の確かさの素点（0〜1）。"""
    q, t = normalize_key(quote), normalize_key(title)
    sk, ok = s.keys, o.keys
    both = _hit(sk, q) and _hit(ok, q)
    one = _hit(sk, q) or _hit(ok, q)
    qt = q + t      # 引用は文の一部だけのことがある。欠けた端が題に出ていれば、題と引用で両端が揃う
    grounding = 1.0 if both else 0.75 if (one and _hit(sk, qt) and _hit(ok, qt)) else 0.45 if one else 0.0
    centrality = (int(_hit(sk, t)) + int(_hit(ok, t))) / 2
    cue = cue_of(rtype, quote, s, o) or (rtype == "part_of" and member_ok(rtype, s.type, o.type, quote))
    ends = min(end_quality(s), end_quality(o))
    sc = 0.30 * grounding + 0.25 * (1.0 if cue else 0.0) + 0.30 * centrality + 0.15 * ends      # 並べる順（文脈に出す側の中の優先）。出す・出さないは下の関門が決める
    if rtype == "part_of" and _contains(sk, ok) and (s.type in _THINGS and o.type in _THINGS) and not cue:
        return FAIL_SCORE      # 製品名に親の名前を含むだけ（RTX 5090 と GIGABYTE RTX 5090）は part_of でなく名前の違い
    passes = (grounding > 0 and ends > 0.0                    # 引用に端が 1 つも出ない・端が一般語の疑いは出さない
              and rtype != "develops"                          # 組織 develops 完成した物は rewrite 済み。残る develops（人・組織の手がける途中の仕事）は正解と合わず適合率 11%
              and (rtype not in _WEAK or cue or centrality > 0))    # 適合率の低い型は、手がかりの語か、題に出る端のどちらかが要る
    return round(max(sc, PASS_SCORE) if passes else min(sc, FAIL_SCORE), 3)


def evidence_conf(sc: float) -> float:
    return round(EXACT_BASE + EXACT_SPAN * sc, 3)


def rewrite(rtype: str, s_type: str, o_type: str, quote: str = "") -> tuple[str, bool]:
    """述語の選び直し。(新しい型, 主語と目的語を入れ替えるか)。組織 develops 完成した物 → 物 made_by 組織。
    人 made_by 組織（「X 社の創業者 Y」の向きの取り違え）は、肩書き・所属の手がかりがあれば part_of（所属）へ。"""
    if rtype == "develops" and s_type == "org" and o_type in _THINGS:
        return "made_by", True
    if rtype == "made_by" and s_type == "person" and o_type == "org" and _MEMBER_CUE.search(fold_text(quote)):
        return "part_of", False
    return rtype, False


# ---- 既存の関係に当てる（夜の仕事・CLI。冪等・再開できる） ----

def _meta(db: Session, key: str, default: str = "") -> str:
    row = db.get(NewsMeta, key)
    return row.value if row is not None else default


def _set_meta(db: Session, key: str, value: str) -> None:
    row = db.get(NewsMeta, key)
    if row is None:
        db.add(NewsMeta(key=key, value=value))
    else:
        row.value = value


def _ends(db: Session, ids: set[int]) -> dict[int, End]:
    ents = {e.id: e for e in db.scalars(select(Entity).where(Entity.id.in_(ids)))}
    al: dict[int, list[str]] = {}
    for eid, a in db.execute(select(EntityAlias.entity_id, EntityAlias.alias).where(EntityAlias.entity_id.in_(ids))):
        al.setdefault(eid, []).append(a)
    return {i: End(e.name, e.type, tuple(al.get(i, ())), int(e.article_count or 0)) for i, e in ents.items()}


def _move_rel(db: Session, rel: Relationship, new_type: str, swap: bool) -> Relationship | None:
    """関係の型（と向き）を直す。同じ（主語・目的語・型）が既にあればそこへ根拠を移して、元の行は消す。直した先の行を返す。"""
    s, o = (rel.object_id, rel.subject_id) if swap else (rel.subject_id, rel.object_id)
    if (s, o, new_type) == (rel.subject_id, rel.object_id, rel.type):
        return rel
    target = kg.get_relationship(db, s, o, new_type)
    if target.id != rel.id:
        db.execute(update(Evidence).where(Evidence.relationship_id == rel.id).values(relationship_id=target.id))
        target.activity_model, target.activity_version = target.activity_model or rel.activity_model, target.activity_version or rel.activity_version
        db.delete(rel)
        db.flush()
    return target


def sweep(db: Session, limit: int = BATCH, *, reset: bool = False) -> dict:
    """既存の型つきの関係に、述語の選び直しと確かさの付け直しを当てる。関係の id の昇順に limit 本。カーソルは news_meta（版が変われば最初から）。
    {"checked", "rescored", "rewritten", "weak"（文脈に出ない側になった本数）, "done"（最後まで見た）}。コミットは呼ぶ側。"""
    if reset or _meta(db, _META_VERSION) != VERSION:
        _set_meta(db, _META_VERSION, VERSION)
        _set_meta(db, _META_CURSOR, "0")
    cursor = int(_meta(db, _META_CURSOR, "0") or 0)
    rels = list(db.scalars(select(Relationship).where(Relationship.id > cursor, Relationship.type != "co_occurs", Relationship.activity_by == "").order_by(Relationship.id).limit(limit)))
    if not rels:
        return {"checked": 0, "rescored": 0, "rewritten": 0, "weak": 0, "done": True}
    ends = _ends(db, {r.subject_id for r in rels} | {r.object_id for r in rels})
    touched: set[int] = set()
    rewritten = rescored = 0
    last = cursor
    for rel in rels:
        last = rel.id
        s, o = ends.get(rel.subject_id), ends.get(rel.object_id)
        if s is None or o is None:
            continue
        new_type, swap = rewrite(rel.type, s.type, o.type)
        if new_type != rel.type or swap:
            target = _move_rel(db, rel, new_type, swap)
            rewritten += 1
            touched.add(target.id)
            continue      # 次の回（同じ版の続き）でなく、いま付け直す
        touched.add(rel.id)
    for chunk_start in range(0, len(touched), 400):
        part = list(touched)[chunk_start:chunk_start + 400]
        _rescore(db, part, ends)
        rescored += len(part)
        kg.recompute_relationships(db, part)
    _set_meta(db, _META_CURSOR, str(last))
    weak = sum(1 for (c,) in db.execute(select(Relationship.confidence).where(Relationship.id.in_(list(touched) or [0]))) if c < kg.REL_SHOW_MIN)
    return {"checked": len(rels), "rescored": rescored, "rewritten": rewritten, "weak": weak, "done": len(rels) < limit}


def _rescore(db: Session, rel_ids: list[int], ends: dict[int, End]) -> None:
    """根拠（exact）の確かさを score から決め直す。exact 以外は従来の TIER_CONF（もとから文脈に出ない）。"""
    rels = {r.id: r for r in db.scalars(select(Relationship).where(Relationship.id.in_(rel_ids)))}
    missing = {i for r in rels.values() for i in (r.subject_id, r.object_id) if i not in ends}
    if missing:
        ends.update(_ends(db, missing))
    for ev, title in db.execute(select(Evidence, Document.title).join(Document, Document.id == Evidence.document_id).where(Evidence.relationship_id.in_(rel_ids))):
        rel = rels.get(ev.relationship_id)
        s, o = ends.get(rel.subject_id) if rel else None, ends.get(rel.object_id) if rel else None
        if rel is None or s is None or o is None:
            continue
        tier = kg.tier_of(ev.grounded, ev.tier)
        base = evidence_conf(score(rel.type, s, o, ev.quote, title or "")) if tier == "exact" else kg.TIER_CONF[tier]
        ev.confidence = verdict_conf(ev.verdict or "", base)      # 全文の判定がある根拠は、規則で付け直しても判定の結果を失わない


def verdict_conf(verdict: str, base: float) -> float:
    """全文での一括の判定（analysis.py の③。evidences.verdict）を、根拠の確かさ base（規則 rq2 か段階から決めたもの）へ効かせる。**判定は rq2 の関門より優先する**。
    yes＝記事の全文が述べていると確かめた関係。rq2 は引用の短い文と端の名前だけで決めた推定なので、関門で落ちる関係も文脈に出す側（evidence_conf(PASS_SCORE)）へ上げる（base がそれより高ければそのまま）。
    partial・no＝消さずに文脈に出さない側（`VERDICT_LOW`。kg.REL_SHOW_MIN 未満）へ。地図には薄く出る。判定が無い（""）なら base のまま。
    型の定義域・値域（extract.relation_ok）と rq2 の述語の選び直し（rewrite）は判定より前に効く（関係の向き・型を整えてから確かさを決める）。"""
    if verdict == "yes":
        return max(base, evidence_conf(PASS_SCORE))
    if verdict in ("partial", "no"):
        return min(base, VERDICT_LOW[verdict])
    return base


def summary_for_new(rtype: str, s: End, o: End, quote: str, title: str, tier: str, verdict: str = "") -> float:
    """新しく取り出した関係の根拠の確かさ（kg.apply_article_relations が呼ぶ）。exact だけ付け直す。全文の判定があれば verdict_conf で効かせる。"""
    base = evidence_conf(score(rtype, s, o, quote, title)) if tier == "exact" else kg.TIER_CONF.get(tier, kg.TIER_CONF["none"])
    return verdict_conf(verdict, base)
