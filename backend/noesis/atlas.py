"""Knowledge Atlas の体系の表と読み書き（概念の入口）。概念（entities の type=concept）と、分野（engineering・software ほか）の文書の言及（knowledge_mentions）を結ぶ。

2026-12-13: 国会図書館（NDL）専用の部分（本の一覧・段・優先・選別・ページ・需要・項目 claims）は削除した（docs/ATLAS.md）。残したのは次のとおり。
- **taxonomy**: scheme=field は自分たちで書く分野（約 12。NDC の記号の範囲 `FIELDS` で定義。名前と説明は自分たちの文）。いまは書き手の無い読み取りだけ（概念の分野の木）。
- **knowledge_mentions**: 文書の断片 ⇄ 概念。ControlDeck の simbench が engineering・software の文書を概念へ結ぶ（POST /atlas/mentions）。quote は該当のチャンクの本文に**一字一句**あること（空白は無視）を確かめてから受ける。
- 概念の札・分野の概念・概念の入口の名前引き（suggest）。HTTP は atlas_router.py。同期の関数（asyncio.to_thread から呼ぶ）。DB への書き込みは書き手のスレッド（writer.run）で。
"""
from __future__ import annotations

import json
import re
import unicodedata
from datetime import datetime, timezone

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from noesis import db as news_db
from noesis.db import DocClass, Entity, EntityAlias, KnowledgeMention, Relationship, Taxonomy
from noesis.extract import normalize_key
from noesis.knowledge import pool

# 概念への言及（mentions）を結べる分野（ControlDeck の simbench が engineering のベンチマーク・software の参照の実装の索引を概念で引くために使う）
MENTION_SHARDS = ("engineering", "software")
SCHEMES = ("ndc", "ndc9", "ndlc", "ndlsh", "field")
ROLES = ("mention", "defines", "uses", "example", "heading")
REVIEW = ("pending", "confirmed", "rejected")

# 分野（初版 12）。ndc は記号の前方一致（NDC の記号の範囲）。名前・説明は自分たちの言葉（NDC の表の文言を写さない）。
FIELDS: tuple[dict, ...] = (
    {"code": "math", "label": "数学", "desc": "数・図形・確率・計算の考え方を扱う本。", "ndc": ["41"]},
    {"code": "physics", "label": "物理学", "desc": "力・熱・光・電気磁気・原子など、自然の法則を数式でとらえる本。", "ndc": ["42"]},
    {"code": "chemistry", "label": "化学", "desc": "物質の性質・変化・成分の調べ方を扱う本。", "ndc": ["43"]},
    {"code": "earth_astro", "label": "地学・天文", "desc": "地球・大気・岩石・星や宇宙を扱う本。", "ndc": ["44", "45"]},
    {"code": "life", "label": "生物・生命", "desc": "動物・植物・微生物・遺伝など、生き物の仕組みを扱う本。", "ndc": ["46", "47", "48"]},
    {"code": "medicine", "label": "医学・薬学", "desc": "体の不調の見立て・手当て・予防・薬を扱う本。", "ndc": ["49"]},
    {"code": "civil_arch", "label": "土木・建築", "desc": "橋・道・水路・建物をつくり守る技術の本。", "ndc": ["51", "52"]},
    {"code": "mechanical", "label": "機械・航空", "desc": "機械の設計・動力・加工・乗り物・原子力などの本。", "ndc": ["53"]},
    {"code": "electrical", "label": "電気・電子・情報", "desc": "電力・通信・電子回路・計算機に関する工学の本。", "ndc": ["54", "007"]},
    {"code": "marine", "label": "船舶・海洋", "desc": "船のつくりと海を使う技術の本。", "ndc": ["55"]},
    {"code": "materials", "label": "材料・化学工業", "desc": "金属・鉱物・化学製品など、素材をつくり使う技術の本。", "ndc": ["56", "57"]},
    {"code": "manufacturing", "label": "製造・生活技術", "desc": "工場の製造・食品・衣類・暮らしに関わる技術の本。", "ndc": ["58", "59", "50"]},
)
FIELD_CODES = tuple(f["code"] for f in FIELDS)
# 小分野（2 段目。計 80）。親の分野の NDC の範囲の中を、記号の前方一致でさらに分ける。名前・説明は自分たちの言葉。コードは「親.小分野」。
SUBS: tuple[tuple[str, str, str, str, list[str]], ...] = (
    ("math", "foundations", "数学の基礎・総論", "数学全般・集合・論理・入門の本。", ["410", "411", "415", "416", "419"]),
    ("math", "algebra", "代数・数論", "式・整数・群など、構造を扱う本。", ["412"]),
    ("math", "analysis", "解析", "微分積分・級数・関数・微分方程式の本。", ["413"]),
    ("math", "geometry", "幾何", "図形・空間・位相の本。", ["414"]),
    ("math", "probability", "確率・統計", "偶然とデータの扱いの本。", ["417"]),
    ("math", "computation", "計算法・応用数学", "数値計算・計算図表・応用の本。", ["418"]),
    ("physics", "basics", "物理の基礎・総論", "物理学全般・理論・実験法の本。", ["420", "421", "422"]),
    ("physics", "mechanics", "力学", "運動・力・剛体・流れの本。", ["423"]),
    ("physics", "waves", "音・光", "音波・振動・光学の本。", ["424", "425"]),
    ("physics", "thermal", "熱", "温度・熱の移動・熱力学・熱機関の本（重点）。", ["426", "533"]),
    ("physics", "electromagnetism", "電磁気", "電場・磁場・電磁波・電気回路の理論の本（重点）。", ["427", "541"]),
    ("physics", "modern", "原子・量子・素粒子", "原子の構造・量子・放射線の本。", ["428", "429"]),
    ("chemistry", "theory", "理論・物理化学", "反応の速さ・平衡・熱化学の本。", ["430", "431"]),
    ("chemistry", "lab", "化学の実験・方法", "器具・操作・実験手順の本。", ["432"]),
    ("chemistry", "analysis", "分析化学", "成分を調べる方法の本。", ["433"]),
    ("chemistry", "inorganic", "無機化学", "元素と無機物質の本。", ["435"]),
    ("chemistry", "organic", "有機化学", "炭素化合物の構造と反応の本。", ["437"]),
    ("chemistry", "specialized", "その他の化学", "天然物・高分子・環境など個別の化学の本。", ["434", "436", "438", "439"]),
    ("earth_astro", "astronomy", "天文・宇宙", "星・太陽系・宇宙の本。", ["440", "441", "442", "443", "444", "445", "446", "447", "448", "449"]),
    ("earth_astro", "meteorology", "気象", "天気・大気の本。", ["451"]),
    ("earth_astro", "ocean_water", "海洋・陸水", "海・川・湖の科学の本。", ["452"]),
    ("earth_astro", "seismology", "地震・地球内部", "地震・火山・地球物理の本。", ["453"]),
    ("earth_astro", "geology", "地形・地質", "地形のでき方と地層・化石の本。", ["454", "455", "456"]),
    ("earth_astro", "minerals", "岩石・鉱物", "岩石と鉱物の本。", ["457", "458"]),
    ("earth_astro", "earth_general", "地球科学の総論", "地学全般・地誌・測地の本。", ["450", "459"]),
    ("life", "biology_basics", "生物学の基礎", "生物学全般・細胞・生理の本。", ["460", "461", "462", "463", "466"]),
    ("life", "biochem_microbe", "生化学・微生物", "体内の化学と微生物の本。", ["464", "465"]),
    ("life", "genetics_evolution", "遺伝・進化・人類", "遺伝子・進化・人類学の本。", ["467", "468", "469"]),
    ("life", "botany", "植物", "植物の形・分類・生態の本。", ["47"]),
    ("life", "zoology", "動物", "動物の形・分類・生態の本。", ["48"]),
    ("medicine", "medical_general", "医学の総論", "医学全般・医の歴史・制度の本。", ["490"]),
    ("medicine", "basic_medicine", "基礎医学", "人体の構造・働き・病気の成り立ちの本。", ["491"]),
    ("medicine", "internal", "内科・診断治療", "診断と内科的な治療の本。", ["492", "493"]),
    ("medicine", "surgery", "外科", "手術・外傷の本。", ["494"]),
    ("medicine", "women_children", "婦人・小児", "妊娠・出産・子どもの病気の本。", ["495"]),
    ("medicine", "senses_dental", "眼・耳鼻・歯", "目・耳・鼻・口の医学の本。", ["496", "497"]),
    ("medicine", "public_health", "衛生・公衆衛生", "感染症予防・社会の健康の本。", ["498"]),
    ("medicine", "pharmacy", "薬学", "薬の性質・調剤・薬事の本。", ["499"]),
    ("civil_arch", "civil_basics", "土木の基礎・材料・測量・施工", "土木の力学・材料・測量・設計施工の本。", ["510", "511", "512", "513"]),
    ("civil_arch", "roads_rail", "道路・鉄道", "道路と鉄道をつくる技術の本。", ["514", "516"]),
    ("civil_arch", "bridges", "橋", "橋のしくみと架け方の本。", ["515"]),
    ("civil_arch", "water_works", "河川・港湾・都市の衛生", "治水・港・上下水道・都市設備の本。", ["517", "518"]),
    ("civil_arch", "environment", "環境・公害", "環境保全・公害対策の本。", ["519"]),
    ("civil_arch", "building_theory", "建築の理論・歴史・構造", "建築学全般・歴史・構造の本。", ["520", "523", "524"]),
    ("civil_arch", "building_design", "建築の計画・住宅・意匠", "間取り・各種建物・住宅・装飾の本。", ["521", "522", "525", "526", "527", "529"]),
    ("civil_arch", "building_equipment", "建築設備", "暖冷房・給排水・電気の設備の本。", ["528"]),
    ("mechanical", "design_materials", "機械の総論・力学・材料・設計", "機械全般・強さ・材料・設計の本。", ["530", "531"]),
    ("mechanical", "machining", "機械工作", "削る・曲げる・組み立てる技術の本。", ["532"]),
    ("mechanical", "thermal_engines", "熱機関", "蒸気・内燃・ボイラーなど熱で動かす機械の本。", ["533"]),
    ("mechanical", "fluid", "流体", "流れの力学とポンプ・水車・送風など流れの機械の本（重点）。", ["423.8", "534"]),
    ("mechanical", "precision", "精密機器・光学機器", "時計・計器・光学の機器の本。", ["535"]),
    ("mechanical", "vehicles", "車両・自動車", "鉄道車両・自動車の本。", ["536", "537"]),
    ("mechanical", "aerospace", "空力（航空・宇宙）", "翼まわりの流れ・飛行機・ロケットの本（重点）。", ["538"]),
    ("mechanical", "nuclear", "原子力", "原子炉・核燃料・放射線防護の本。", ["539"]),
    ("electrical", "circuits_measurement", "電気回路・測定・材料", "回路の理論・電気計測・電気材料の本。", ["540", "541"]),
    ("electrical", "electric_machines", "電気機器", "発電機・電動機・変圧器の本。", ["542"]),
    ("electrical", "power_generation", "発電", "水力・火力などの発電の本。", ["543"]),
    ("electrical", "power_transmission", "送電・変電・配電", "電気を送り届ける設備の本。", ["544"]),
    ("electrical", "electric_applications", "電気の応用・電気鉄道", "電熱・照明・電気鉄道などの本。", ["545", "546"]),
    ("electrical", "communications", "通信", "電信電話・無線・放送の本。", ["547"]),
    ("electrical", "information_engineering", "ソフトウェア・計算機", "プログラム・計算機・情報処理の本（重点）。", ["548", "007"]),
    ("electrical", "electronics", "電子工学", "真空管・半導体・電子回路の本。", ["549"]),
    ("marine", "ship_theory", "船の理論・構造・設計", "浮かぶ・走る理屈と船体の本。", ["551", "552", "553", "555"]),
    ("marine", "marine_engines", "船の機関", "船を動かす機関の本。", ["554"]),
    ("marine", "ocean_development", "海洋・造船所", "海洋開発・造船の現場の本。", ["550", "556", "557"]),
    ("marine", "naval", "兵器・軍事技術", "艦・兵器・軍事に関わる技術の本。", ["558", "559"]),
    ("materials", "mining", "鉱山・採鉱", "鉱山と鉱物資源の採り方の本。", ["560", "561", "562", "569"]),
    ("materials", "metallurgy", "冶金・金属", "金属の精錬・加工・性質の本。", ["563", "564", "565", "566", "567", "568"]),
    ("materials", "chemical_industry", "化学工業", "化学薬品・電気化学工業の本。", ["570", "571", "572"]),
    ("materials", "ceramics", "窯業・セメント", "陶磁器・ガラス・セメントの本。", ["573"]),
    ("materials", "fuels_oils", "燃料・油脂", "燃料・油・石けんなどの本。", ["574", "575", "576"]),
    ("materials", "polymers", "高分子・繊維素材", "樹脂・ゴム・合成繊維の本。", ["578"]),
    ("materials", "bio_industry", "発酵・生物化学工業", "発酵・醸造・生物を使う工業の本。", ["577", "579"]),
    ("manufacturing", "tech_general", "技術・工学の総論", "工業の基礎・技術史・辞典の本。", ["50"]),
    ("manufacturing", "metal_wood_goods", "金属・木工の製品", "金属製品・木工・家具の製造の本。", ["581", "583"]),
    ("manufacturing", "textiles", "繊維・織物・皮革", "糸・布・皮の工業の本。", ["584", "585", "586", "587"]),
    ("manufacturing", "food_industry", "食品工業", "食品を大量に作る技術の本。", ["588"]),
    ("manufacturing", "misc_manufacturing", "その他の製造", "事務機器・雑工業などの本。", ["580", "582", "589"]),
    ("manufacturing", "clothing_crafts", "衣服・手芸・美容", "仕立て・手芸・身づくろいの本。", ["593", "594", "595"]),
    ("math", "mathematics", "数学（全般）", "数学の全体。代数・解析・幾何・確率をまとめて探すときの入口（重点）。", ["41"]),
    ("electrical", "electrical_electronics", "電気・電子（全般）", "電力・回路・機器・電子の工学をまとめて探すときの入口（重点）。", ["54"]),
    ("mechanical", "mechanics", "力学（機械力学・材料力学を含む）", "力と運動・振動・材料の強さの本（重点）。", ["423", "501.3", "531"]),
    ("civil_arch", "structure", "構造", "骨組み・橋・建物の強さと変形を扱う構造の本（重点）。", ["501.34", "511", "524"]),
    ("manufacturing", "home_living", "家庭・料理・住まい", "暮らし・料理・住まい・育児の本。", ["590", "591", "592", "596", "597", "598", "599"]),
)
SUB_CODES = tuple(f"{p}.{k}" for p, k, *_ in SUBS)
# 重点の分野（計画 §15。工学系を厚くする）。小分野の 9 つ。NDC の記号は 1 つが複数の小分野・親にまたがってよい（fields_of が小分野ごとに前方一致を独立に見るため。
ALL_FIELD_CODES = FIELD_CODES + SUB_CODES


def sens_of(vault: bool) -> tuple[str, ...]:
    """呼び手の鍵の範囲で見てよい区分。既定は公開だけ。金庫（confidential）の文書から来た根拠は、範囲の外には件数にも入れない。"""
    return ("public", "confidential") if vault else ("public",)


class AtlasError(Exception):
    def __init__(self, message: str, status: int = 422) -> None:
        super().__init__(message)
        self.message = message
        self.status = status


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---- 体系 ----

def ensure_fields(db: Session) -> int:
    """分野（12）と小分野（80）の行を足す・直す（冪等。同じ中身なら何も書かない）。書いた数。小分野の parent_id は親の分野の行の id。"""
    have = {r.code: r for r in db.scalars(select(Taxonomy).where(Taxonomy.scheme == "field"))}
    n = 0
    flushed = False
    entries = [(f["code"], f["label"], None, {"ndc": f["ndc"], "desc": f["desc"]}) for f in FIELDS]
    for code, label, parent, meta in entries + [(f"{p}.{k}", lbl, p, {"ndc": px, "desc": d, "parent": p}) for p, k, lbl, d, px in SUBS]:
        pid = have[parent].id if parent else None
        if parent and not flushed:
            db.flush()
            have.update({r.code: r for r in db.scalars(select(Taxonomy).where(Taxonomy.scheme == "field"))})
            pid, flushed = have[parent].id, True
        raw = json.dumps(meta, ensure_ascii=False, sort_keys=True)
        row = have.get(code)
        if row is None:
            row = Taxonomy(scheme="field", code=code, label=label, parent_id=pid, meta=raw)
            db.add(row)
            have[code] = row
            n += 1
        elif row.label != label or row.meta != raw or row.parent_id != pid:
            row.label, row.meta, row.parent_id = label, raw, pid
            n += 1
    if n:
        db.flush()
    return n

def tree(db: Session, scheme: str = "field", *, vault: bool = False) -> dict:
    """分類の木。field は分野（12）の下に小分野（80）を `children` で持ち、各行に docs（分類された文書）・concepts（結ばれた概念の数）。
    それ以外の scheme は記号ごとの件数の上位（ラベルは持たない）。"""
    if scheme not in SCHEMES:
        raise AtlasError("scheme は ndc・ndc9・ndlc・ndlsh・field のどれかです")
    if scheme == "field":
        ensure_fields(db)
        sens = sens_of(vault)
        docs_n: dict[str, int] = {}
        for code, n in db.execute(select(DocClass.code, func.count()).where(DocClass.scheme == "field").group_by(DocClass.code)):
            docs_n[code] = int(n)
        concept_n: dict[str, int] = {}
        for code, n in db.execute(select(DocClass.code, func.count(func.distinct(KnowledgeMention.entity_id)))
                                  .join(KnowledgeMention, and_(KnowledgeMention.shard == DocClass.shard, KnowledgeMention.doc_ident == DocClass.doc_ident))
                                  .where(DocClass.scheme == "field", KnowledgeMention.review_status != "rejected", KnowledgeMention.sensitivity.in_(sens)).group_by(DocClass.code)):
            concept_n[code] = int(n)
        rows = db.scalars(select(Taxonomy).where(Taxonomy.scheme == "field").order_by(Taxonomy.id)).all()
        by_id: dict[int, dict] = {}
        nodes: list[dict] = []
        for r in rows:
            meta = json.loads(r.meta or "{}")
            node = {"id": r.id, "code": r.code, "label": r.label, "parent_id": r.parent_id, "desc": meta.get("desc", ""),
                    "concepts": concept_n.get(r.code, 0), "docs": docs_n.get(r.code, 0), "children": []}
            by_id[r.id] = node
            (by_id[r.parent_id]["children"] if r.parent_id in by_id else nodes).append(node)
        return {"scheme": scheme, "nodes": nodes}
    top = db.execute(select(DocClass.code, func.count().label("n")).where(DocClass.scheme == scheme).group_by(DocClass.code).order_by(func.count().desc()).limit(200)).all()
    return {"scheme": scheme, "nodes": [{"code": c, "label": "", "docs": int(n)} for c, n in top], "truncated": len(top) >= 200}


# ---- 概念 ----

def field_concepts(db: Session, code: str, limit: int = 50, *, cursor: str = "", sub: str = "", vault: bool = False) -> dict:
    """分野の概念（結ばれた本の数の順）。概念は entities の type=concept。mentions の本のうち、その分野（sub があれば小分野）の本だけを数える。cursor は読み飛ばす件数。
    行は name・aliases・basis（取り出しの出どころ）・review_status（確かめた関係がひとつでもあれば confirmed、無ければ pending）・books。"""
    code = sub or code
    sens = sens_of(vault)
    if code not in ALL_FIELD_CODES:
        raise AtlasError("その分野はありません", 404)
    try:
        skip = int(cursor or 0)
    except ValueError:
        raise AtlasError("cursor が正しくありません") from None
    limit = max(1, min(int(limit), 200))
    base = (select(Entity.id, Entity.name, func.count(func.distinct(KnowledgeMention.doc_ident)).label("books"))
            .join(KnowledgeMention, KnowledgeMention.entity_id == Entity.id)
            .join(DocClass, and_(DocClass.shard == KnowledgeMention.shard, DocClass.doc_ident == KnowledgeMention.doc_ident, DocClass.scheme == "field", DocClass.code == code))
            .where(Entity.type == "concept", Entity.sensitivity.in_(sens), KnowledgeMention.review_status != "rejected", KnowledgeMention.sensitivity.in_(sens))
            .group_by(Entity.id).order_by(func.count(func.distinct(KnowledgeMention.doc_ident)).desc(), Entity.id))
    rows = db.execute(base.offset(skip).limit(limit + 1)).all()
    more = len(rows) > limit
    rows = rows[:limit]
    ids = [r[0] for r in rows]
    aliases: dict[int, list[str]] = {}
    basis: dict[int, str] = {}
    review: dict[int, str] = {}
    if ids:
        for eid, a in db.execute(select(EntityAlias.entity_id, EntityAlias.alias).where(EntityAlias.entity_id.in_(ids))):
            aliases.setdefault(eid, []).append(a)
        for eid, b, n in db.execute(select(KnowledgeMention.entity_id, KnowledgeMention.basis, func.count()).where(KnowledgeMention.entity_id.in_(ids), KnowledgeMention.sensitivity.in_(sens)).group_by(KnowledgeMention.entity_id, KnowledgeMention.basis)
                                    .order_by(func.count())):
            basis[eid] = b      # 件数の少ない順に上書き → 最後（最も多い）が残る
        for eid, n in db.execute(select(KnowledgeMention.entity_id, func.count()).where(KnowledgeMention.entity_id.in_(ids), KnowledgeMention.review_status == "confirmed", KnowledgeMention.sensitivity.in_(sens)).group_by(KnowledgeMention.entity_id)):
            review[eid] = "confirmed"
    return {"field": code, "concepts": [{"id": i, "name": n, "aliases": aliases.get(i, [])[:5], "basis": basis.get(i, ""), "review_status": review.get(i, "pending"), "books": int(b)} for i, n, b in rows],
            "next_cursor": str(skip + limit) if more else ""}


def concept_card(db: Session, entity_id: int, *, mentions: int = 20, vault: bool = False) -> dict:
    """概念の札: 名前・別名・上位と下位（part_of）・関連・根拠の文書と断片（原文の引用）。"""
    sens = sens_of(vault)
    ent = db.get(Entity, int(entity_id))
    if ent is None or ent.type != "concept" or ent.sensitivity not in sens:
        raise AtlasError("その概念はありません", 404)
    aliases = [a for (a,) in db.execute(select(EntityAlias.alias).where(EntityAlias.entity_id == ent.id)).all()]

    def rels(where):
        return list(db.scalars(select(Relationship).where(where).order_by(Relationship.confidence.desc()).limit(50)))

    names = {}

    def name_of(i: int) -> str:
        if i not in names:
            e = db.get(Entity, i)
            names[i] = e.name if e and e.sensitivity in sens else ""      # 範囲の外の概念は、名前も出さない
        return names[i]

    parents = [{"id": r.object_id, "name": name_of(r.object_id), "status": r.status, "confidence": r.confidence} for r in rels(and_(Relationship.subject_id == ent.id, Relationship.type == "part_of")) if name_of(r.object_id)]
    children = [{"id": r.subject_id, "name": name_of(r.subject_id), "status": r.status, "confidence": r.confidence} for r in rels(and_(Relationship.object_id == ent.id, Relationship.type == "part_of")) if name_of(r.subject_id)]
    other = []
    for r in rels(and_(((Relationship.subject_id == ent.id) | (Relationship.object_id == ent.id)), Relationship.type != "part_of")):
        oid = r.object_id if r.subject_id == ent.id else r.subject_id
        if not name_of(oid):
            continue
        other.append({"id": oid, "name": name_of(oid), "type": r.type, "status": r.status, "confidence": r.confidence})
    live = and_(KnowledgeMention.entity_id == ent.id, KnowledgeMention.review_status != "rejected", KnowledgeMention.sensitivity.in_(sens))
    ms = db.scalars(select(KnowledgeMention).where(live).order_by(KnowledgeMention.confidence.desc(), KnowledgeMention.id).limit(max(1, min(int(mentions), 100)))).all()
    docs = int(db.scalar(select(func.count(func.distinct(KnowledgeMention.doc_ident))).where(live)) or 0)
    from noesis import concept_dict

    return {"id": ent.id, "name": ent.name, "type": ent.type, "aliases": aliases, "parents": parents, "children": children, "related": other, "docs": docs,
            "wiki": concept_dict.of_entity(db, ent.id),      # 概念の辞書（Wikipedia・CC BY-SA 4.0）。無ければ None
            "mentions": [{"shard": m.shard, "doc_ident": m.doc_ident, "chunk_ord": m.chunk_ord, "role": m.role, "quote": m.quote, "quote_modern": m.quote_modern, "basis": m.basis,
                          "confidence": m.confidence, "review_status": m.review_status} for m in ms]}


# ---- 書き戻し（ControlDeck → Noesis）----

def _squash(s: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", s or ""))


def _chunk_texts(shard: str, wanted: dict[str, set[int]]) -> dict[tuple[str, int], str]:
    """(doc_ident, ord) → チャンクの本文（引用の照合用）。文書・チャンクが無ければ入らない。"""
    out: dict[tuple[str, int], str] = {}
    if not wanted:
        return out
    with pool.acquire(shard, pool.PUBLIC, body=True) as (idx, body):
        for ident, ords in wanted.items():
            r = idx.execute("SELECT id FROM docs WHERE ident = ?", (ident,)).fetchone()
            if r is None:
                continue
            for o in ords:
                c = body.execute("SELECT text FROM chunks WHERE doc_id = ? AND ord = ?", (r["id"], o)).fetchone()
                if c is not None:
                    out[(ident, o)] = c["text"]
    return out


def _doc_policies(shard: str, idents: list[str]) -> dict[str, tuple[str, str]]:
    """文書の方針 {ident: (sensitivity, ai_use)}（mentions へ引き継ぐ）。"""
    out: dict[str, tuple[str, str]] = {}
    with pool.acquire(shard, pool.PUBLIC) as (idx, _b):
        for ident in idents:
            r = idx.execute("SELECT sensitivity, ai_use FROM docs WHERE ident = ?", (ident,)).fetchone()
            if r is not None:
                out[ident] = (r["sensitivity"], r["ai_use"])
    return out


ALIASES_MAX = 20


def _find_concept(db: Session, name: str, *, by_alias: bool = False) -> Entity | None:
    """名前 → 既存の概念。正規化キー → 寄せた記録（entity_merge.resolve_key）の順。by_alias のときだけ、別名の表（EntityAlias）の完全一致も見る（別名で探す側が使う）。"""
    key = normalize_key(name)
    if not key:
        return None
    ent = db.scalar(select(Entity).where(Entity.key == key))
    if ent is None:
        from noesis import entity_merge

        ent = entity_merge.resolve_key(db, key)
    if ent is None and by_alias:
        eid = db.scalar(select(EntityAlias.entity_id).join(Entity, Entity.id == EntityAlias.entity_id).where(EntityAlias.alias == name.strip()[:200], Entity.type == "concept").order_by(EntityAlias.id).limit(1))
        ent = db.get(Entity, eid) if eid else None
    return ent


def _add_aliases(db: Session, ent: Entity, names: list[str]) -> None:
    known = set(db.scalars(select(EntityAlias.alias).where(EntityAlias.entity_id == ent.id)))
    for a in names:
        a = a.strip()[:200]
        if a and a != ent.name and a not in known:
            db.add(EntityAlias(entity_id=ent.id, alias=a))
            known.add(a)


def _concept(db: Session, name: str, sens: str = "public", ai_use: str = "allowed", aliases: list[str] | tuple[str, ...] = ()) -> Entity | None:
    """名前（と別名）から概念を解く。無ければ type=concept で作る。aliases（日英の対訳・言い換え）は、名前で見つからないとき既存の概念を探す手がかりにし、
    見つかった・作った概念に無い別名を EntityAlias として足す。aliases が空なら従来と同じ（名前だけ）。"""
    key = normalize_key(name)
    if not key:
        return None
    alias_list = [a.strip()[:200] for a in dict.fromkeys(aliases or ()) if a and a.strip()][:ALIASES_MAX]
    ent = _find_concept(db, name)
    if ent is None:
        for a in alias_list:
            ent = _find_concept(db, a, by_alias=True)
            if ent is not None:
                break
    if ent is None:
        now = news_db.utcnow()
        ent = Entity(key=key, name=name.strip()[:200], type="concept", first_seen=now, last_seen=now, sensitivity=sens, ai_use=ai_use)
        db.add(ent)
        db.flush()
    _add_aliases(db, ent, [name, *alias_list])
    return ent


def put_mentions(rows: list[dict], *, shard: str) -> dict:
    """ControlDeck が文書と概念の結びを書き戻す（冪等・版つき）。quote が該当のチャンクにそのまま（空白を除いて）無い行は断り、理由を返す。書き手のスレッドで書く。"""
    from noesis import writer

    wanted: dict[str, set[int]] = {}
    for r in rows:
        wanted.setdefault(str(r.get("doc_ident") or ""), set()).add(int(r.get("chunk_ord") or 0))
    texts = _chunk_texts(shard, wanted)
    policies = _doc_policies(shard, list(wanted))
    ok_rows, rejected = [], []
    for i, r in enumerate(rows):
        ident, o = str(r.get("doc_ident") or ""), int(r.get("chunk_ord") or 0)
        quote = str(r.get("quote") or "")
        if (ident, o) not in texts:
            rejected.append({"index": i, "reason": "その文書・チャンクがありません"})
        elif quote and _squash(quote) not in _squash(texts[(ident, o)]):
            rejected.append({"index": i, "reason": "quote がチャンクの原文にありません"})
        elif not r.get("entity_id") and not str(r.get("concept") or "").strip():
            rejected.append({"index": i, "reason": "entity_id か concept（名前）が要ります"})
        else:
            ok_rows.append(r)

    def do() -> dict:
        n_new = n_upd = 0
        with news_db.session() as db:
            for r in ok_rows:
                sens, ai_use = policies.get(str(r["doc_ident"]), ("public", "allowed"))      # 元の文書の方針を引き継ぐ
                ent = db.get(Entity, int(r["entity_id"])) if r.get("entity_id") else _concept(db, str(r["concept"]), sens, ai_use, r.get("aliases") or ())
                if ent is not None and r.get("entity_id") and r.get("aliases"):
                    _add_aliases(db, ent, [str(a) for a in list(dict.fromkeys(r["aliases"]))[:ALIASES_MAX]])      # 辞書の概念へ結んだときも、対訳を別名に足す
                if ent is not None and sens == "public" and ent.sensitivity != "public":
                    ent.sensitivity, ent.ai_use = "public", "allowed"      # 公開の文書に出た物は公開（kg の決まり）
                if ent is None:
                    rejected.append({"index": rows.index(r), "reason": "概念を作れません（名前が空）"})
                    continue
                key = dict(shard=shard, doc_ident=str(r["doc_ident"]), chunk_ord=int(r.get("chunk_ord") or 0), entity_id=ent.id, role=r.get("role") or "mention")
                row = db.scalar(select(KnowledgeMention).where(*[getattr(KnowledgeMention, k) == v for k, v in key.items()]))
                vals = dict(quote=str(r.get("quote") or "")[:600], quote_modern=str(r.get("quote_modern") or "")[:600], sensitivity=sens, ai_use=ai_use, basis=str(r.get("basis") or "extracted")[:16], confidence=float(r.get("confidence") or 0.0),
                            version=str(r.get("version") or "")[:16])
                if row is None:
                    db.add(KnowledgeMention(**key, **vals, review_status=r.get("review_status") or "pending", created=_now()))
                    n_new += 1
                else:
                    for k, v in vals.items():
                        setattr(row, k, v)
                    if row.review_status == "pending" and r.get("review_status") in REVIEW:
                        row.review_status = r["review_status"]
                    n_upd += 1
            db.commit()
        return {"created": n_new, "updated": n_upd}
    res = writer.run("atlas.mentions", do, user=False) if ok_rows else {"created": 0, "updated": 0}
    return {**res, "rejected": rejected}


# ---- 名前でたどる窓 ----

def suggest(db: Session, q: str, limit: int = 8, *, vault: bool = False) -> dict:
    """名前でたどる窓: 概念（名前・別表記・結ばれた文書の数）。問いは新旧字体・空白を寄せて前方・部分一致で探す。"""
    from noesis import ja_normalize

    q = " ".join(str(q or "").split())[:100]
    sens = sens_of(vault)
    limit = max(1, min(int(limit), 20))
    if not q:
        return {"concepts": []}
    nk = normalize_key(ja_normalize.normalize(q))
    concepts: list[dict] = []
    if nk:
        ids = [i for (i,) in db.execute(select(Entity.id).where(Entity.type == "concept", Entity.sensitivity.in_(sens), Entity.key.like(f"{nk}%")).limit(limit))]
        ids += [i for (i,) in db.execute(select(Entity.id).where(Entity.type == "concept", Entity.sensitivity.in_(sens), Entity.key.like(f"%{nk}%"), Entity.id.not_in(ids or [0])).limit(limit))]
        alias_ids = [i for (i,) in db.execute(select(EntityAlias.entity_id).where(EntityAlias.alias.like(f"%{q}%")).limit(limit))]
        for eid in list(dict.fromkeys(ids + [a for a in alias_ids if a not in ids]))[:limit]:
            e = db.get(Entity, eid)
            if e is None or e.type != "concept" or e.sensitivity not in sens:
                continue
            n = db.scalar(select(func.count(func.distinct(KnowledgeMention.doc_ident))).where(KnowledgeMention.entity_id == eid, KnowledgeMention.review_status != "rejected", KnowledgeMention.sensitivity.in_(sens))) or 0
            concepts.append({"id": eid, "name": e.name, "aliases": [a for (a,) in db.execute(select(EntityAlias.alias).where(EntityAlias.entity_id == eid).limit(5))], "docs": int(n)})
    return {"concepts": concepts}
