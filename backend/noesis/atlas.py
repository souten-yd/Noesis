"""Knowledge Atlas の体系の表と読み書き（計画 docs/PLAN-knowledge-atlas.md §3・§10）。分野 books の図書を、分野（field）・NDC・件名で分類し、概念（entities の type=concept）と結ぶ。

- **taxonomy**: scheme=field は自分たちで書く分野（約 12。NDC の記号の範囲 `FIELDS` で定義。名前と説明は自分たちの文で、NDC の表の文言は写さない）。ndc・ndlc などの記号の行はラベルを持たない。
- **doc_classes**: 文書 ⇄ 分類（ndc・ndc9・ndlc・ndlsh・field）。P0（書誌の取り込み）で書く。basis は catalog（書誌の記号）か inferred。
- **knowledge_mentions**: 文書の断片 ⇄ 概念。PC（ControlDeck の atlas_worker）が P3・P5 の結果を書き戻す。quote は該当のチャンクの本文に**一字一句**あること（空白は無視。OCR の空白の揺れ）を確かめてから受ける。
- **knowledge_demand**: 引かれた文書（優先度の需要）。減衰つきの和・利用者の「この本を深く読む」（pinned）。
- 読む API の中身（分野の木・分野の概念・概念の札・本の一覧・進み具合）もここ。HTTP は atlas_router.py。同期の関数（asyncio.to_thread から呼ぶ）。DB への書き込みは書き手のスレッド（writer.run）で。
"""
from __future__ import annotations

import json
import math
import re
import unicodedata
from datetime import datetime, timezone

from sqlalchemy import and_, func, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from noesis import db as news_db
from noesis.db import DocClass, Entity, EntityAlias, KnowledgeDemand, KnowledgeMention, Relationship, Taxonomy
from noesis.extract import normalize_key
from noesis.knowledge import pool, shardstore

SHARD = "books"
# 概念への言及（mentions）を結べる分野。books が本体（NDL）。engineering・software は 2026-12-12 に足した（ベンチマーク・参照の実装の索引を概念で引くため。文書の本文はその分野にある）
MENTION_SHARDS = (SHARD, "engineering", "software")
SCHEMES = ("ndc", "ndc9", "ndlc", "ndlsh", "field")
BASES = ("catalog", "inferred")
ROLES = ("mention", "defines", "uses", "example", "heading")
REVIEW = ("pending", "confirmed", "rejected")
DEMAND_SOURCES = ("search", "assistant", "research", "mcp", "cli", "pin", "unpin")
DEMAND_HALF_LIFE_DAYS = 14.0
PIN_SCORE = 1000.0
STAGES = ("P0", "P1", "P2", "P3", "P4", "P5")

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
# 例: 541 は「電磁気」と「電気・電子」、423 は「力学」と物理の「力学」）。親をまたぐ小分野（電磁気 541・熱 533・流体 423.8・構造 501.34）は、本の親の分野にも両方入る。
FOCUS_FIELDS = {"software": "electrical.information_engineering", "math": "math.mathematics", "electrical_electronics": "electrical.electrical_electronics", "electromagnetism": "physics.electromagnetism",
                "thermal": "physics.thermal", "fluid": "mechanical.fluid", "aerodynamics": "mechanical.aerospace", "mechanics": "mechanical.mechanics", "structure": "civil_arch.structure"}
FOCUS_CODES = tuple(FOCUS_FIELDS.values())
FOCUS_PARENTS = tuple(dict.fromkeys(c.split(".")[0] for c in FOCUS_CODES))
FOCUS_WEIGHT = 3.0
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

def fields_of(codes: list[str], *, subs: bool = False) -> list[str]:
    """NDC の記号の列 → 分野の符号（前方一致。順は FIELDS の順・重複なし）。subs=True なら小分野（親.小分野）も後ろに足す。"""
    cleaned = [re.sub(r"[^0-9]", "", c) for c in codes if c]
    out = [f["code"] for f in FIELDS if any(c.startswith(p) for c in cleaned for p in f["ndc"])]
    if subs:
        hit = [(par, f"{par}.{key}") for par, key, _l, _d, prefixes in SUBS if any(c.startswith(re.sub(r"[^0-9]", "", p)) for c in cleaned for p in prefixes)]
        for par, _c in hit:      # 親をまたぐ小分野（重点の 4 つ）の親も付く（重複なし）
            if par not in out:
                out.append(par)
        out += [c for _p, c in hit]
    return out


def matches_fields(codes: list[str], selected: list[str]) -> bool:
    """本（NDC の記号）が、選んだ分野（親・小分野）に当たるか。親と、その小分野の一部を一緒に選んだときは、選んだ小分野だけを見る（親は束ねる名前。親ごと入れたいときは小分野を選ばない）。
    選びが空なら全部に当たる。"""
    if not selected:
        return True
    sel = set(selected)
    eff = {c for c in sel if "." in c or not any(s.startswith(c + ".") for s in sel)}
    return bool(eff & set(fields_of(codes, subs=True)))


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


def classes_for(ident: str, classes: list[tuple[str, str]], codes: list[str]) -> list[tuple]:
    """書誌 1 件の doc_classes の行（記号 + 計算した分野）。(shard, ident, scheme, code, basis)。"""
    rows = [(SHARD, ident, s, c[:80], "catalog") for s, c in classes]
    rows += [(SHARD, ident, "field", f, "catalog") for f in fields_of(codes, subs=True)]
    return rows


def put_classes(db: Session, rows: list[tuple]) -> int:
    """doc_classes を冪等に書く（同じ行は basis だけ更新）。書き手のスレッドから。"""
    n = 0
    for i in range(0, len(rows), 500):
        part = [{"shard": r[0], "doc_ident": r[1], "scheme": r[2], "code": r[3], "basis": r[4]} for r in rows[i:i + 500]]
        stmt = sqlite_insert(DocClass).values(part)
        db.execute(stmt.on_conflict_do_update(index_elements=["shard", "doc_ident", "scheme", "code"], set_={"basis": stmt.excluded.basis}))
        n += len(part)
    return n


_stage_cache: dict = {"at": 0.0, "map": {}}
STAGE_TTL = 20.0


def stage_map(*, fresh: bool = False) -> dict[str, tuple[str, str]]:
    """分野 books の {ident: (stage, text_status)}。分野の DB を 1 回なめる（短く覚える。DB が無ければ空）。"""
    import time as _t

    if not fresh and _t.monotonic() - _stage_cache["at"] < STAGE_TTL:
        return _stage_cache["map"]
    from noesis.knowledge import registry

    out: dict[str, tuple[str, str]] = {}
    if (registry.root() / SHARD / shardstore.INDEX_FILE).exists():
        with pool.acquire(SHARD, pool.PUBLIC) as (idx, _b):
            for ident, st, ts in idx.execute("SELECT ident, json_extract(meta, '$.stage'), json_extract(meta, '$.text_status') FROM docs WHERE kind = 'book'"):
                out[ident] = (st or "P0", ts or "")
    _stage_cache.update(at=_t.monotonic(), map=out)
    return out


def tree(db: Session, scheme: str = "field", *, vault: bool = False) -> dict:
    """分類の木。field は分野（12）の下に小分野（80）を `children` で持ち、各行に books（書誌のある本）・readable（本文を読める本・P1 以上）・concepts（結ばれた概念の数）。
    それ以外の scheme は記号ごとの件数の上位（ラベルは持たない）。"""
    if scheme not in SCHEMES:
        raise AtlasError("scheme は ndc・ndc9・ndlc・ndlsh・field のどれかです")
    if scheme == "field":
        ensure_fields(db)
        smap = stage_map()
        sens = sens_of(vault)
        books_n: dict[str, int] = {}
        read_n: dict[str, int] = {}
        for code, ident in db.execute(select(DocClass.code, DocClass.doc_ident).where(DocClass.shard == SHARD, DocClass.scheme == "field")):
            books_n[code] = books_n.get(code, 0) + 1
            if smap.get(ident, ("P0", ""))[0] != "P0":
                read_n[code] = read_n.get(code, 0) + 1
        concept_n: dict[str, int] = {}
        for code, n in db.execute(select(DocClass.code, func.count(func.distinct(KnowledgeMention.entity_id)))
                                  .join(KnowledgeMention, and_(KnowledgeMention.shard == DocClass.shard, KnowledgeMention.doc_ident == DocClass.doc_ident))
                                  .where(DocClass.shard == SHARD, DocClass.scheme == "field", KnowledgeMention.review_status != "rejected", KnowledgeMention.sensitivity.in_(sens)).group_by(DocClass.code)):
            concept_n[code] = int(n)
        rows = db.scalars(select(Taxonomy).where(Taxonomy.scheme == "field").order_by(Taxonomy.id)).all()
        by_id: dict[int, dict] = {}
        nodes: list[dict] = []
        for r in rows:
            meta = json.loads(r.meta or "{}")
            node = {"id": r.id, "code": r.code, "label": r.label, "parent_id": r.parent_id, "desc": meta.get("desc", ""), "books": books_n.get(r.code, 0), "readable": read_n.get(r.code, 0),
                    "concepts": concept_n.get(r.code, 0), "docs": books_n.get(r.code, 0), "children": []}
            by_id[r.id] = node
            (by_id[r.parent_id]["children"] if r.parent_id in by_id else nodes).append(node)
        return {"scheme": scheme, "nodes": nodes}
    top = db.execute(select(DocClass.code, func.count().label("n")).where(DocClass.shard == SHARD, DocClass.scheme == scheme).group_by(DocClass.code).order_by(func.count().desc()).limit(200)).all()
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


def concept_card(db: Session, entity_id: int, *, mentions: int = 20, vault: bool = False, include_hidden: bool = False) -> dict:
    """概念の札: 名前・別名・上位と下位（part_of）・関連・根拠の本と断片（原文の引用）。"""
    sens = sens_of(vault)
    ent = db.get(Entity, int(entity_id))
    if ent is None or ent.type != "concept" or ent.sensitivity not in sens:
        raise AtlasError("その概念はありません", 404)
    aliases = [a for (a,) in db.execute(select(EntityAlias.alias).where(EntityAlias.entity_id == ent.id)).all()]

    def rels(where):
        out = []
        for r in db.scalars(select(Relationship).where(where).order_by(Relationship.confidence.desc()).limit(50)):
            out.append(r)
        return out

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
    ms = db.scalars(select(KnowledgeMention).where(KnowledgeMention.entity_id == ent.id, KnowledgeMention.review_status != "rejected", KnowledgeMention.sensitivity.in_(sens))
                    .order_by(KnowledgeMention.confidence.desc(), KnowledgeMention.id).limit(max(1, min(int(mentions), 100)))).all()
    books = int(db.scalar(select(func.count(func.distinct(KnowledgeMention.doc_ident))).where(KnowledgeMention.entity_id == ent.id, KnowledgeMention.shard == SHARD, KnowledgeMention.review_status != "rejected", KnowledgeMention.sensitivity.in_(sens))) or 0)
    extras = _concept_extras(db, ent, sens)
    from noesis import concept_dict

    extras["wiki"] = concept_dict.of_entity(db, ent.id)      # 概念の辞書（Wikipedia・CC BY-SA 4.0）。無ければ None
    from noesis import atlas_claims

    cl = atlas_claims.claims_of(db, ent.id, sens, include_hidden=include_hidden)
    extras["claims"], extras["hidden_claims"] = cl["claims"], cl["hidden_count"]      # 項目（状態 → 新しさ → 根拠の数。wrong は include_hidden のときだけ）
    defs = [c for c in cl["claims"] if c["kind"] == "definition"]
    if defs:      # 定義は項目から（状態の順・wrong は既定で隠す）。項目が無いあいだは mentions の引用（従来）
        extras["definitions"] = [{"text": c["text"], "status": c["status"], "as_of": c["as_of"], "quote": next((e["quote"] for e in c["evidences"] if e["kind"] == "quote"), ""),
                                  "quote_modern": next((e["quote_modern"] for e in c["evidences"] if e["kind"] == "quote"), ""), "claim_id": c["id"], "book": c["book"]} for c in defs]
    return {"id": ent.id, "name": ent.name, "type": ent.type, "aliases": aliases, "parents": parents, "children": children, "related": other, "books": books, **extras,
            "mentions": [{"shard": m.shard, "doc_ident": m.doc_ident, "pid": m.doc_ident.split(":", 1)[-1], "chunk_ord": m.chunk_ord, "role": m.role, "quote": m.quote, "quote_modern": m.quote_modern, "basis": m.basis,
                          "confidence": m.confidence, "review_status": m.review_status} for m in ms]}


# ---- 書き戻し（PC → Noesis）----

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


def put_mentions(rows: list[dict], *, shard: str = SHARD) -> dict:
    """PC が P3・P5 の結果を書き戻す（冪等・版つき）。quote が該当のチャンクにそのまま（空白を除いて）無い行は断り、理由を返す。書き手のスレッドで書く。"""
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


def put_classes_api(rows: list[dict]) -> dict:
    """PC が書き戻す分類（P5 の推定など）。冪等。"""
    from noesis import writer

    tuples = [(SHARD, str(r["doc_ident"]), r["scheme"], str(r["code"])[:80], r.get("basis") or "inferred") for r in rows]

    def do() -> int:
        with news_db.session() as db:
            ensure_fields(db)
            n = put_classes(db, tuples)
            db.commit()
        return n
    return {"written": writer.run("atlas.classes", do, user=False)}


# ---- 需要 ----

def record_demand(idents: list[str], source: str, *, shard: str = SHARD) -> dict:
    """引かれた文書を数える（減衰つきの和）。pin は最高の優先度（pinned）・unpin で外す。書き手のスレッドで書く。"""
    from noesis import writer

    if source not in DEMAND_SOURCES:
        raise AtlasError("source は " + "・".join(DEMAND_SOURCES) + " のどれかです")
    idents = list(dict.fromkeys(str(i) for i in idents if i))

    def do() -> dict:
        now = datetime.now(timezone.utc)
        with news_db.session() as db:
            for ident in idents:
                row = db.get(KnowledgeDemand, (shard, ident))
                if row is None:
                    row = KnowledgeDemand(shard=shard, doc_ident=ident, hits=0, score=0.0, pinned=False)
                    db.add(row)
                row.score = decayed(row.score, row.at, now) + (0.0 if source in ("pin", "unpin") else 1.0)
                row.hits = (row.hits or 0) + (0 if source in ("pin", "unpin") else 1)
                if source == "pin":
                    row.pinned = True
                elif source == "unpin":
                    row.pinned = False
                row.last_source, row.at = source, now.strftime("%Y-%m-%dT%H:%M:%SZ")
            db.commit()
        return {"recorded": len(idents)}
    return writer.run("atlas.demand", do, user=False) if idents else {"recorded": 0}


def decayed(score: float, at: str, now: datetime) -> float:
    """半減期 DEMAND_HALF_LIFE_DAYS で減らした需要の点。"""
    if not score:
        return 0.0
    try:
        then = datetime.strptime(at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return float(score)
    days = max(0.0, (now - then).total_seconds() / 86400)
    return float(score) * math.pow(0.5, days / DEMAND_HALF_LIFE_DAYS)


# ---- 本の一覧・進み具合 ----

def _book(d: dict, fields: list[str] | None = None) -> dict:
    m = d.get("meta") or {}
    return {"id": d["id"], "ident": d["ident"], "pid": m.get("pid") or d["ident"].split(":", 1)[-1], "title": d["title"], "volume": m.get("volume", ""), "authors": m.get("authors", []),
            "year": m.get("year"), "ndc": m.get("ndc", ""), "rights": m.get("rights", ""), "stage": m.get("stage", "P0"), "text_format": m.get("text_format", ""),
            "text_status": m.get("text_status") or ("queued" if d["store_fulltext"] else "rights_biblio_only"), "error": m.get("error") or {}, "koma_count": m.get("koma_count", 0),
            "priority": m.get("priority", 0.0), "triage": {k: (m.get("triage") or {}).get(k) for k in ("verdict", "basis", "reason", "kinds")} if m.get("triage") else None, "ocr": m.get("ocr", {}), "store_fulltext": d["store_fulltext"], "url": d["url"],
            "fields": fields if fields is not None else fields_of([m.get("ndc", ""), m.get("ndc9", "")], subs=True)}


def books(db: Session, *, field: str = "", q: str = "", stage: str = "", cursor: str = "", limit: int = 50) -> dict:
    """本の一覧。q があれば全文検索（cursor は読み飛ばす件数）、無ければ ident 順（cursor は直前の ident）。field は doc_classes、stage は meta.stage。"""
    limit = max(1, min(int(limit), 200))
    if field and field not in ALL_FIELD_CODES:
        raise AtlasError("その分野はありません", 404)
    if stage and stage not in STAGES:
        raise AtlasError("段は P0〜P5 です")
    if q:
        return _books_search(db, field, q, stage, cursor, limit)
    items: list[dict] = []
    last = cursor or ""
    exhausted = False
    with pool.acquire(SHARD, pool.PUBLIC) as (idx, _b):
        while len(items) < limit and not exhausted:
            if field:
                idents = [i for (i,) in db.execute(select(DocClass.doc_ident).where(DocClass.shard == SHARD, DocClass.scheme == "field", DocClass.code == field,
                                                                                    DocClass.doc_ident > last).order_by(DocClass.doc_ident).limit(limit * 3)).all()]
                exhausted = len(idents) < limit * 3
                rows = []
                for i in range(0, len(idents), 400):
                    part = idents[i:i + 400]
                    rows += idx.execute(f"SELECT * FROM docs WHERE ident IN ({','.join('?' * len(part))}) ORDER BY ident", part).fetchall()
                if idents:
                    last = idents[-1]
            else:
                sql = "SELECT * FROM docs WHERE kind = 'book' AND ident > ?" + (" AND json_extract(meta, '$.stage') = ?" if stage else "") + " ORDER BY ident LIMIT ?"
                rows = idx.execute(sql, (last, *([stage] if stage else []), limit - len(items))).fetchall()
                exhausted = len(rows) < limit - len(items)
                if rows:
                    last = rows[-1]["ident"]
            for r in rows:
                d = shardstore.doc_row(r)
                if stage and d["meta"].get("stage", "P0") != stage:
                    continue
                items.append(_book(d, [field] if field else None))
                if len(items) >= limit:
                    last = d["ident"]
                    break
            if not rows and not field:
                break
    return {"items": items, "next_cursor": "" if exhausted and len(items) < limit else last}


def _books_search(db: Session, field: str, q: str, stage: str, cursor: str, limit: int) -> dict:
    from noesis.knowledge import access

    try:
        skip = int(cursor or 0)
    except ValueError:
        raise AtlasError("cursor が正しくありません") from None
    want = min(access.SEARCH_LIMIT_MAX, skip + limit)
    res = access.search(pool.PUBLIC, q, shards=[SHARD], limit=want)
    idents = [h["doc"]["ident"] for h in res["hits"]]
    fmap: dict[str, set[str]] = {}
    if idents:
        for ident, code in db.execute(select(DocClass.doc_ident, DocClass.code).where(DocClass.shard == SHARD, DocClass.scheme == "field", DocClass.doc_ident.in_(idents))).all():
            fmap.setdefault(ident, set()).add(code)
    with pool.acquire(SHARD, pool.PUBLIC) as (idx, _b):
        docs = {d["ident"]: d for d in shardstore.get_docs(idx, [h["doc"]["id"] for h in res["hits"]]).values()}
    items = []
    for ident in idents:
        d = docs.get(ident)
        if d is None or (field and field not in fmap.get(ident, set())) or (stage and d["meta"].get("stage", "P0") != stage):
            continue
        items.append(_book(d, sorted(fmap.get(ident, set()))))
    page = items[skip:skip + limit]
    return {"items": page, "next_cursor": str(skip + limit) if len(items) > skip + limit else ""}


def progress(db: Session) -> dict:
    """進み具合: 段ごとの冊数・全文なしの数・容量・原本の置き場（既定で見せるのは冊数だけ。残りはエキスパート）。"""
    from noesis import ndl_store
    from noesis.knowledge import quota

    with pool.acquire(SHARD, pool.PUBLIC) as (idx, _b):
        stages = {s or "P0": n for s, n in idx.execute("SELECT json_extract(meta, '$.stage'), COUNT(*) FROM docs WHERE kind = 'book' GROUP BY 1")}
        none = idx.execute("SELECT COUNT(*) FROM docs WHERE kind = 'book' AND json_extract(meta, '$.text_status') = 'none'").fetchone()[0]
        meta_only = idx.execute("SELECT COUNT(*) FROM docs WHERE kind = 'book' AND store_fulltext = 0").fetchone()[0]
    return {"stages": {s: int(stages.get(s, 0)) for s in STAGES}, "text_unavailable": int(none), "catalog_only": int(meta_only), "quota": quota.status(SHARD), "artifacts": ndl_store.usage(),
            "mentions": int(db.scalar(select(func.count()).select_from(KnowledgeMention)) or 0), "concepts": int(db.scalar(select(func.count()).select_from(Entity).where(Entity.type == "concept")) or 0)}


# ---- 概念の札の続き・本と概念 ----

def docs_by_ident(idents: list[str]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    idents = [i for i in dict.fromkeys(idents) if i]
    if not idents:
        return out
    with pool.acquire(SHARD, pool.PUBLIC) as (idx, _b):
        for i in range(0, len(idents), 400):
            part = idents[i:i + 400]
            for r in idx.execute(f"SELECT * FROM docs WHERE ident IN ({','.join('?' * len(part))})", part):
                d = shardstore.doc_row(r)
                out[d["ident"]] = d
    return out


def _locators(ms: list) -> dict[tuple[str, int], dict]:
    """(doc_ident, chunk_ord) → チャンクの locator（pid・koma・行の座標・見出し）。"""
    out: dict[tuple[str, int], dict] = {}
    if not ms:
        return out
    with pool.acquire(SHARD, pool.PUBLIC, body=True) as (idx, body):
        for m in ms:
            r = idx.execute("SELECT id FROM docs WHERE ident = ?", (m.doc_ident,)).fetchone()
            c = body.execute("SELECT locator FROM chunks WHERE doc_id = ? AND ord = ?", (r["id"], m.chunk_ord)).fetchone() if r else None
            if c is not None:
                try:
                    out[(m.doc_ident, m.chunk_ord)] = json.loads(c["locator"] or "{}")
                except ValueError:
                    pass
    return out


def _decade(year) -> int | None:
    return int(year) // 10 * 10 if isinstance(year, int) else None


def _concept_extras(db: Session, ent: Entity, sens: tuple[str, ...]) -> dict:
    """概念の札の続き: 別表記の根拠（basis）・分野・定義（原文の引用つき）・扱う本の順位とその理由・年代の分布。"""
    ms = db.scalars(select(KnowledgeMention).where(KnowledgeMention.entity_id == ent.id, KnowledgeMention.shard == SHARD, KnowledgeMention.review_status != "rejected", KnowledgeMention.sensitivity.in_(sens))).all()      # 本の見出し・年代は books の言及だけ（他の分野の言及は mentions に shard つきで出る）
    per_doc: dict[str, list[KnowledgeMention]] = {}
    for m in ms:
        per_doc.setdefault(m.doc_ident, []).append(m)
    docs = docs_by_ident(list(per_doc)) if per_doc else {}
    basis = max({m.basis for m in ms}, key=lambda b: sum(1 for m in ms if m.basis == b), default="")
    fcount: dict[str, int] = {}
    if per_doc:
        for code, n in db.execute(select(DocClass.code, func.count()).where(DocClass.shard == SHARD, DocClass.scheme == "field", DocClass.doc_ident.in_(list(per_doc)))
                                  .group_by(DocClass.code)):
            fcount[code] = int(n)
    labels = {r.code: r.label for r in db.scalars(select(Taxonomy).where(Taxonomy.scheme == "field", Taxonomy.code.in_(list(fcount) or [""])))}
    fields = sorted(({"code": c, "label": labels.get(c, ""), "books": n} for c, n in fcount.items()), key=lambda r: (-r["books"], r["code"]))
    defs_src = sorted([m for m in ms if m.quote], key=lambda m: (m.role != "defines", -m.confidence))[:5]
    locs = _locators(defs_src)
    definitions = []
    for m in defs_src:
        loc, d = locs.get((m.doc_ident, m.chunk_ord), {}), docs.get(m.doc_ident, {})
        definitions.append({"quote": m.quote, "quote_modern": m.quote_modern, "role": m.role, "pid": m.doc_ident.split(":", 1)[-1], "koma": loc.get("koma"), "lines": loc.get("lines", [])[:20], "heading": loc.get("heading", ""),
                            "title": d.get("title", ""), "year": (d.get("meta") or {}).get("year"), "review_status": m.review_status})
    order = {"P0": 0, "P1": 1, "P2": 2, "P3": 3, "P4": 4, "P5": 5}
    books_ = []
    for ident, rows in sorted(per_doc.items(), key=lambda kv: (-len(kv[1]), kv[0]))[:10]:
        d = docs.get(ident, {})
        meta = d.get("meta") or {}
        books_.append({"pid": ident.split(":", 1)[-1], "title": d.get("title", ""), "year": meta.get("year"), "stage": meta.get("stage", "P0"),
                       "reason": {"mentions": len(rows), "defines": sum(1 for r in rows if r.role == "defines"), "stage_rank": order.get(meta.get("stage", "P0"), 0)}})
    timeline: dict[int, int] = {}
    for ident in per_doc:
        dec = _decade((docs.get(ident, {}).get("meta") or {}).get("year"))
        if dec is not None:
            timeline[dec] = timeline.get(dec, 0) + 1
    return {"basis": basis, "fields": fields, "definitions": definitions, "book_list": books_, "timeline": [{"decade": k, "books": v} for k, v in sorted(timeline.items())]}


def concept_books(db: Session, entity_id: int, *, decade: int | None = None, cursor: str = "", limit: int = 50, vault: bool = False) -> dict:
    """概念を扱う本（記述の多い順）。decade（年代。1930 など）で絞れる。cursor は読み飛ばす件数。"""
    sens = sens_of(vault)
    ent = db.get(Entity, int(entity_id))
    if ent is None or ent.type != "concept" or ent.sensitivity not in sens:
        raise AtlasError("その概念はありません", 404)
    try:
        skip = int(cursor or 0)
    except ValueError:
        raise AtlasError("cursor が正しくありません") from None
    limit = max(1, min(int(limit), 200))
    rows = db.execute(select(KnowledgeMention.doc_ident, func.count(), func.sum(KnowledgeMention.role == "defines")).where(KnowledgeMention.entity_id == ent.id, KnowledgeMention.shard == SHARD, KnowledgeMention.review_status != "rejected", KnowledgeMention.sensitivity.in_(sens))
                      .group_by(KnowledgeMention.doc_ident)).all()
    docs = docs_by_ident([r[0] for r in rows])
    items = []
    for ident, n, nd in sorted(rows, key=lambda r: (-r[1], r[0])):
        d = docs.get(ident)
        if d is None or (decade is not None and _decade((d.get("meta") or {}).get("year")) != decade):
            continue
        b = _book(d)
        b["reason"] = {"mentions": int(n), "defines": int(nd or 0)}
        items.append(b)
    return {"concept": ent.id, "items": items[skip:skip + limit], "next_cursor": str(skip + limit) if len(items) > skip + limit else "", "total": len(items)}


def book_concepts(db: Session, pid: str, *, vault: bool = False) -> dict:
    """この本の概念（記述の数の順）。"""
    ident = f"ndl:{pid}"
    sens = sens_of(vault)
    q = (select(Entity.id, Entity.name, func.count().label("n"), func.max(KnowledgeMention.confidence), func.min(KnowledgeMention.review_status))
         .join(KnowledgeMention, KnowledgeMention.entity_id == Entity.id)
         .where(KnowledgeMention.shard == SHARD, KnowledgeMention.doc_ident == ident, KnowledgeMention.review_status != "rejected", KnowledgeMention.sensitivity.in_(sens), Entity.type == "concept", Entity.sensitivity.in_(sens))
         .group_by(Entity.id).order_by(func.count().desc(), Entity.id).limit(200))
    return {"pid": pid, "concepts": [{"id": i, "name": n, "mentions": int(c), "confidence": float(cf or 0), "review_status": rs} for i, n, c, cf, rs in db.execute(q).all()]}


def suggest(db: Session, q: str, limit: int = 8, *, vault: bool = False) -> dict:
    """名前でたどる窓: 概念（名前・別表記・扱う本の数）と本（題・年・段）。問いは新旧字体・空白を寄せて前方・部分一致で探す。"""
    from noesis import ja_normalize
    from noesis.knowledge import access

    q = " ".join(str(q or "").split())[:100]
    sens = sens_of(vault)
    limit = max(1, min(int(limit), 20))
    if not q:
        return {"concepts": [], "books": []}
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
            concepts.append({"id": eid, "name": e.name, "aliases": [a for (a,) in db.execute(select(EntityAlias.alias).where(EntityAlias.entity_id == eid).limit(5))], "books": int(n)})
    hits = access.search(pool.PUBLIC, q, shards=[SHARD], limit=limit)["hits"] if (pool.PUBLIC and _books_exist()) else []
    books_ = []
    for h in hits[:limit]:
        d = h["doc"]
        books_.append({"pid": d["ident"].split(":", 1)[-1], "title": d["title"], "year": _year_of(d["published_at"]), "stage": stage_map().get(d["ident"], ("P0", ""))[0]})
    return {"concepts": concepts, "books": books_}


def _books_exist() -> bool:
    from noesis.knowledge import registry

    return (registry.root() / SHARD / shardstore.INDEX_FILE).exists()


def _year_of(value) -> int | None:
    m = re.match(r"^(\d{4})", str(value or ""))
    return int(m.group(1)) if m else None


# ---- この本を深く読む（優先） ----

def priority_set(db: Session, pid: str, target: str = "P5") -> dict:
    """この本を最優先の列に入れる（pin）。応答に列の位置（いまの段で次に処理される順）。target は P1（先に読み込む）か P5（深く読む）。"""
    if target not in ("P1", "P5"):
        raise AtlasError("target は P1 か P5 です")
    ident = f"ndl:{pid}"
    if ident not in docs_by_ident([ident]):
        raise AtlasError("その本はありません", 404)
    record_demand([ident], "pin")
    d = docs_by_ident([ident])[ident]
    tv = (d["meta"].get("triage") or {}).get("verdict")
    if (d["meta"].get("stage") or "P0") == "P1" and tv in ("hold", "exclude"):
        include_book(pid, "pin")      # pin は hold・exclude を越えて流れに戻す
    return {"pid": pid, "target": target, "pinned": True, **queue_position(ident)}


def priority_unset(db: Session, pid: str) -> dict:
    ident = f"ndl:{pid}"
    record_demand([ident], "unpin")
    return {"pid": pid, "pinned": False, **queue_position(ident)}


def book_one(pid: str) -> dict:
    """本 1 冊の詳細（画面の本の詳細・中継の口）。一覧の形（_book）に、書誌の残り・目次・選別の全部・列の位置を足す。"""
    ident = f"ndl:{pid}"
    d = docs_by_ident([ident]).get(ident)
    if not d:
        raise AtlasError("その本はありません", 404)
    m = d.get("meta") or {}
    out = _book(d)
    out.update({k: m.get(k, "" if k not in ("ndlsh", "toc") else []) for k in ("publisher", "ndc9", "ndlc", "ndlsh", "series", "extent", "isbn", "attribution", "toc")})
    out["triage"] = m.get("triage") or None
    out["queue"] = queue_position(ident)
    return out


def _triage_of(ident: str) -> str:
    return ((docs_by_ident([ident]).get(ident) or {}).get("meta") or {}).get("triage", {}).get("verdict", "")


def queue_position(ident: str) -> dict:
    """その本が、いまの段の次の仕事の列で何番目か（優先度の順。列に無ければ position は None）。"""
    from noesis import atlas_priority

    stage, ts = stage_map(fresh=True).get(ident, ("P0", ""))
    if stage == "P0":
        if ts not in ("queued", ""):
            return {"position": None, "of": 0, "state": ts}
        rows = atlas_priority.ranked(("P0",), text_unset=True)
    else:
        nxt = {"P1": ("P1",), "P2": ("P2",), "P3": ("P3",), "P4": ("P4",), "P5": ()}.get(stage, ())
        rows = atlas_priority.ranked(nxt, triage="undecided" if stage == "P1" and not _triage_of(ident) else "include" if stage == "P1" else None) if nxt else []
    for n, r in enumerate(rows, 1):
        if r["ident"] == ident:
            return {"position": n, "of": len(rows), "state": "queued"}
    return {"position": None, "of": len(rows), "state": "done" if stage == "P5" else ts or "none"}


# ---- 状態（取り込みの帯・Noesis のカード） ----

def status(db: Session) -> dict:
    """取り込みの状態: 段ごとの冊数（全体と分野ごと）・今日の取得・状態（running・done_today・backoff・failed・idle）・列の長さ・失敗の数。"""
    import time as _t

    from noesis import connectors, conn_ndl, ndl_store
    from noesis.knowledge import quota

    smap = stage_map(fresh=True)
    stages = {s: 0 for s in STAGES}
    queued = failed = no_full = biblio = 0
    for st, ts in smap.values():
        stages[st] = stages.get(st, 0) + 1
        if st == "P0":
            queued += ts in ("queued", "")
            failed += ts == "failed"
            no_full += ts == "no_fulltext"
            biblio += ts == "rights_biblio_only"
    fields: dict[str, dict] = {}
    for code, ident in db.execute(select(DocClass.code, DocClass.doc_ident).where(DocClass.shard == SHARD, DocClass.scheme == "field")):
        st = smap.get(ident, ("P0", ""))[0]
        row = fields.setdefault(code, {s: 0 for s in STAGES})
        row[st] += 1
    cid = "ndl_text"
    c = connectors.conf(cid)
    u = connectors.usage(cid)
    cur = connectors.cursor_of(cid)
    st_ = connectors.state(cid)
    s = c["settings"]
    daily = min(c["daily_items"], s.get("daily_books", c["daily_items"]))
    total = int(cur.get("total_fetched", 0))
    state, reason = "idle", ""
    last = st_.get("last") or {}
    if cur.get("halt_day") == connectors.today():
        state, reason = "backoff", "http_429_5xx"
    elif not s.get("contact_registered") and total >= conn_ndl.CONTACT_LIMIT:
        state, reason = "need_contact", "contact_not_registered"
    elif st_.get("budget_stop") or u["items"] >= daily:
        state, reason = "done_today", "daily_limit"
    elif quota.status(SHARD).get("db_full") or quota.status(SHARD).get("artifacts_full"):
        state, reason = "failed", "quota"
    elif last.get("error"):
        state, reason = "failed", "error"
    elif cur.get("backoff_until", 0) > _t.time():
        state, reason = "backoff", "http_429_5xx"
    elif c["enabled"] and st_.get("more"):
        state, reason = "running", ""
    return {"state": state, "reason": reason, "enabled": c["enabled"], "stages": stages, "fields": fields, "queue": {"p1_queued": queued, "p2": stages["P1"], "p3": stages["P2"], "p4": stages["P3"], "p5": stages["P4"]},
            "triage": triage_counts(), "failed": failed, "no_fulltext": no_full, "catalog_only": biblio,
            "today": {"books": u["items"], "limit_books": daily, "mb": round(u["bytes"] / 1048576, 2), "limit_mb": c["daily_mb"], "requests": u["requests"]},
            "fetched_total": total, "contact": {"registered": bool(s.get("contact_registered")), "limit": conn_ndl.CONTACT_LIMIT, "fetched": total,
                                                "notice": not s.get("contact_registered") and total >= conn_ndl.CONTACT_NOTICE}, "artifacts": ndl_store.usage(), "quota": quota.status(SHARD),
            "last": {"at": last.get("at", ""), "count": last.get("count", 0), "note": last.get("note", ""), "error": last.get("error", "")}}


def progress_summary() -> dict:
    """connector の一覧の応答に付ける進み具合（段ごとの冊数と、残りの見込みの日数）。DB が無ければ空。"""
    from noesis import connectors

    smap = stage_map() if _books_exist() else {}
    stages = {s: 0 for s in STAGES}
    queued = 0
    for st, ts in smap.values():
        stages[st] += 1
        queued += st == "P0" and ts in ("queued", "")
    c = connectors.conf("ndl_text")
    per_day = max(1, min(c["daily_items"], c["settings"].get("daily_books", c["daily_items"])))
    return {"stages": stages, "triage": triage_counts(), "queued": queued, "eta_days": -(-queued // per_day) if queued else 0}


# ---- ページの原文 ----

def page_text(db: Session, pid: str, koma: int) -> dict:
    """ページの原文（行の type・bbox・conf・text・text_norm・読む順の ORDER）・ページの寸法・章と節・〓 の率。原本の ZIP が置き場にあるときだけ（無ければ 404）。"""
    from noesis import conn_ndl, ja_normalize, ndl_store

    ident = f"ndl:{pid}"
    d = docs_by_ident([ident]).get(ident)
    if d is None:
        raise AtlasError("その本はありません", 404)
    meta = d["meta"]
    name = meta.get("text_source") or ""
    if meta.get("stage", "P0") == "P0" or name not in ("layout.zip", "fulltext.zip"):
        raise AtlasError("この本の本文はまだありません", 404)
    data = ndl_store.read(pid, name)
    if data is None:
        raise AtlasError("原本が置き場にありません（取り直すまで原文を出せません）", 404)
    k = conn_ndl.parse_koma(data, name, int(koma))
    if k is None:
        raise AtlasError("そのコマの原文はありません", 404)
    toc = meta.get("toc") or []
    upto = [t for t in toc if t["koma"] <= k.n]
    chapter = next((t for t in reversed(upto) if t["level"] <= 2), None)
    section = next((t for t in reversed(upto) if t["level"] >= 3 and (chapter is None or t["koma"] >= chapter["koma"])), None)
    total = sum(len(ln.text.replace(" ", "")) for ln in k.lines)
    geta = sum(ln.text.count("〓") for ln in k.lines)
    return {"pid": pid, "koma": k.n, "format": meta.get("text_format", ""), "width": k.w, "height": k.h, "chapter": chapter, "section": section, "geta_ratio": round(geta / total, 4) if total else 0.0,
            "lines": [{"type": ln.type, "x": ln.x, "y": ln.y, "w": ln.w, "h": ln.h, "conf": ln.conf, "text": ln.text, "text_norm": ja_normalize.normalize(ln.text), "order": ln.order} for ln in k.lines],
            "attribution": meta.get("attribution", ""), "ndl_url": f"https://dl.ndl.go.jp/pid/{pid}/1/{k.n}"}


# ---- 選別（P1.5 triage。計画 §11.2）----
# 本文が手に入った直後・重い段（P2 以降）の前に、学術・技術の知識を含む本かを判断する。判定は include（取り込む）・hold（保留。人が決める）・exclude（取り込まない）。
# 書誌の規則（安い前段）は Noesis が持ち、規則に当たる本は basis="rule"・hold にする（取り込む／捨てるは LLM か人が決める）。LLM の判定は PC が POST /atlas/books/{pid}/triage で書き戻す。
TRIAGE_VERDICTS = ("include", "hold", "exclude")
TRIAGE_KINDS = ("principle", "method", "data", "design", "experiment", "history", "law", "原理", "方法", "データ", "設計", "実験", "歴史", "法規")
TEXT_STATUS_OF = {"include": "ok", "hold": "hold", "exclude": "excluded"}
TRIAGE_MANUAL = ("manual", "pin")      # 人の判断（取り込むへの上書き・pin）。あとから LLM の判定で上書きしない
# 規則は「種類の表」。語を 1 つずつ足し継がず、型（アルバム・沿革・名簿・記念・事業誌）ごとに持つ。title_words は題に含む語、ndc_regex は分類の形。
TRIAGE_RULES: tuple[dict, ...] = (
    {"kind": "album", "reason": "写真帖・図録の型（題）", "title_words": ("写真帖", "写真集", "画報", "図録")},
    {"kind": "history", "reason": "沿革・社史の型（題）", "title_words": ("沿革", "社史", "年史", "小史")},
    {"kind": "roster", "reason": "名簿・会員録の型（題）", "title_words": ("名簿", "会員録", "人名録")},
    {"kind": "commemoration", "reason": "記念誌の型（題）", "title_words": ("記念", "紀念")},
    {"kind": "business_history", "reason": "事業誌・技術史の分類（5xx.9）", "ndc_regex": r"^5\d\d\.9"},
)


def triage_rule(meta: dict, title: str) -> dict | None:
    """書誌の規則で決まる前段（題・分類）。当たれば {kind, reason}。"""
    from noesis import ja_normalize

    t = ja_normalize.normalize(title or meta.get("title", ""))
    ndcs = [str(meta.get("ndc") or ""), str(meta.get("ndc9") or "")]
    for r in TRIAGE_RULES:
        if any(w in t for w in r.get("title_words", ())) or ("ndc_regex" in r and any(re.match(r["ndc_regex"], c) for c in ndcs)):
            return {"kind": r["kind"], "reason": r["reason"]}
    return None


def triage_meta(verdict: str, basis: str, reason: str, *, summary: str = "", kinds=(), fields=(), model: str = "", version: str = "") -> dict:
    return {"verdict": verdict, "basis": basis, "reason": reason[:300], "summary": summary[:1500], "kinds": list(kinds)[:10], "fields": list(fields)[:10], "model": model[:80], "version": version[:16], "at": _now()}


def update_meta(ident: str, mutate, *, drop_vecs: bool = False) -> dict:
    """P1 の本の meta だけを書き換える（本文・チャンクはそのまま渡し直す。埋め込みのある本は 409。drop_vecs＝作り直しのとき、古いチャンクの埋め込みを捨ててよい）。mutate(meta) が False を返したら何も書かない。書き手のスレッドで。"""
    from noesis import conn_ndl
    from noesis.knowledge import intake

    with pool.acquire(SHARD, pool.PUBLIC, body=True) as (idx, body):
        row = idx.execute("SELECT * FROM docs WHERE ident = ?", (ident,)).fetchone()
        if row is None:
            raise AtlasError("その本はありません", 404)
        if not drop_vecs and idx.execute("SELECT 1 FROM vecs WHERE doc_id = ? LIMIT 1", (row["id"],)).fetchone():
            raise AtlasError("埋め込みのある本の選別は変えられません（段が先へ進んでいます）", 409)
        data = shardstore.read_body(body, row["id"])
    meta = json.loads(row["meta"] or "{}")
    if mutate(meta) is False:
        return {"updated": False}
    rec = {"ident": ident, "kind": "book", "title": row["title"], "url": row["url"], "source": row["source"], "published_at": row["published_at"], "version": row["version"],
           "abstract": row["abstract"], "meta": meta}
    chunks = [{"text": c["text"], "locator": c["locator"]} for c in data["chunks"]]
    intake.intake(SHARD, pool.PUBLIC, rec, policy=conn_ndl.policy_for(meta.get("rights", "")), via="session", body=data["text"], chunks=chunks)
    return {"updated": True}


def _p1_book(pid: str) -> dict:
    d = docs_by_ident([f"ndl:{pid}"]).get(f"ndl:{pid}")
    if d is None:
        raise AtlasError("その本はありません", 404)
    if (d["meta"].get("stage") or "P0") == "P0":
        raise AtlasError("本文がまだありません（選別は本文を取ったあとの P1 の本だけです）", 409)
    return d


def triage_set(pid: str, body: dict) -> dict:
    """選別の結果を書き戻す（PC。冪等）。人の判断（取り込むへの上書き・pin）が付いた本は、LLM の判定で上書きしない（ignored）。"""
    from noesis import writer

    verdict = body.get("verdict")
    if verdict not in TRIAGE_VERDICTS:
        raise AtlasError("verdict は include・hold・exclude のどれかです")
    kinds = [str(k)[:20] for k in (body.get("kinds") or [])][:10]
    fields = [str(f) for f in (body.get("fields") or [])][:10]
    if any(f not in ALL_FIELD_CODES for f in fields):
        raise AtlasError("知らない分野があります")
    d = _p1_book(pid)
    if (d["meta"].get("stage") or "P1") != "P1":
        raise AtlasError("選別は P1 の本だけです（段が先へ進んでいます）", 409)
    new = triage_meta(verdict, "llm", str(body.get("reason") or ""), summary=str(body.get("summary") or ""), kinds=kinds, fields=fields, model=str(body.get("model") or ""), version=str(body.get("version") or ""))

    def mutate(meta: dict):
        cur = meta.get("triage") or {}
        if cur.get("basis") in TRIAGE_MANUAL:
            return False
        if {k: v for k, v in cur.items() if k != "at"} == {k: v for k, v in new.items() if k != "at"}:
            return False
        meta["triage"] = new
        meta["text_status"] = TEXT_STATUS_OF[verdict]

    res = writer.run("atlas.triage", lambda: update_meta(f"ndl:{pid}", mutate))
    cur = (_p1_book(pid)["meta"].get("triage") or {})
    return {"pid": pid, "verdict": cur.get("verdict"), "basis": cur.get("basis"), "ignored": (cur.get("basis") in TRIAGE_MANUAL), "updated": res["updated"]}


def redo_from_p2(pid: str) -> dict:
    """分割の版が上がった本を、分割（P2）から作り直す。**消すもの**: ①機械が作った項目（claims。人の判断＝状態の履歴に by=human があるものは残す）とその根拠（evidences） ②機械が作った言及（knowledge_mentions。人が確認・却下したものは残す）
    ③古いチャンクの埋め込み（新しい分割で作り直すので、番号の合わない古い埋め込みを残さない）。**残すもの**: 選別の判定（meta.triage・text_status）・分類（doc_classes）・需要と pin・概念（entities。ほかの本も結んでいる）・本文とチャンク
    （P2 が POST /knowledge/documents で置き換えるまで読める）。段は P1 へ戻し、atlas.p2 の仕事を作る（同じ入力の版の仕事が既にあれば作らない＝job_created=false）。書き手のスレッドで。冪等（もう P1 でも掃除だけ行う）。"""
    from noesis import writer
    from noesis.atlas_claims import _checks
    from noesis.atlas_priority import INPUT_V, enqueue_target
    from noesis.db import Claim, Document, Evidence, Job

    ident = f"ndl:{pid}"
    d = docs_by_ident([ident]).get(ident)
    if d is None:
        raise AtlasError("その本はありません", 404)
    if (d["meta"].get("stage") or "P0") == "P0":
        raise AtlasError("本文がまだありません（P1 以降の本だけです）", 409)

    def do() -> dict:
        def to_p1(meta: dict):
            if meta.get("stage") == "P1":
                return False
            meta["stage"] = "P1"
        stage_changed = update_meta(ident, to_p1, drop_vecs=True)["updated"]
        with news_db.session() as db:
            doc = db.scalar(select(Document).where(Document.ident == ident))
            kept_claims = del_claims = 0
            if doc is not None:
                ids = []
                for c in db.scalars(select(Claim).where(Claim.document_id == doc.id)):
                    if any(e.get("method") == "status" and e.get("by") == "human" for e in _checks(c)):
                        kept_claims += 1
                    else:
                        ids.append(c.id)
                for i in range(0, len(ids), 500):
                    part = ids[i:i + 500]
                    db.execute(Evidence.__table__.delete().where(Evidence.claim_id.in_(part)))
                    db.execute(Claim.__table__.delete().where(Claim.id.in_(part)))
                del_claims = len(ids)
            mq = (KnowledgeMention.shard == SHARD, KnowledgeMention.doc_ident == ident)
            kept_mentions = db.scalar(select(func.count()).select_from(KnowledgeMention).where(*mq, KnowledgeMention.review_status != "pending")) or 0
            del_mentions = db.execute(KnowledgeMention.__table__.delete().where(*mq, KnowledgeMention.review_status == "pending")).rowcount or 0
            # 作り直しは、前に同じ版の仕事が済んでいても必ず新しい仕事にする（dedup_key は版ごとなので、済んだ仕事があると作られない）。
            # 待っている・借りられている分割の仕事があれば作らない（二重にしない・冪等）
            target = f"doc:{SHARD}:{ident}"
            open_job = db.scalar(select(Job.id).where(Job.kind == "atlas.p2", Job.target == target, Job.status.in_(("queued", "leased"))).limit(1))
            n = db.scalar(select(func.count()).select_from(Job).where(Job.kind == "atlas.p2", Job.target == target)) or 0
            created = False if open_job else enqueue_target(db, "atlas.p2", target, f"{INPUT_V['atlas.p2']}.redo{n + 1}")
            db.commit()
        _stage_cache.update(at=0.0, map={})
        return {"pid": pid, "stage": "P1", "stage_changed": stage_changed, "deleted_claims": del_claims, "kept_claims": kept_claims, "deleted_mentions": int(del_mentions), "kept_mentions": int(kept_mentions), "job_created": bool(created)}
    return writer.run("atlas.book_redo", do, user=False)


def include_book(pid: str, basis: str = "manual") -> dict:
    """判定を「取り込む」に上書きする（人の判断。hold・exclude の本を流れに戻す）。すでに先の段にある本は何もしない。"""
    from noesis import writer

    d = _p1_book(pid)
    if (d["meta"].get("stage") or "P1") != "P1":
        return {"pid": pid, "verdict": "include", "changed": False}

    def mutate(meta: dict):
        cur = meta.get("triage") or {}
        if cur.get("verdict") == "include" and cur.get("basis") in TRIAGE_MANUAL:
            return False
        meta["triage"] = triage_meta("include", basis, "人が取り込むに変えた" if basis == "manual" else "この本を深く読む（pin）で流れに戻した", summary=cur.get("summary", ""),
                                     kinds=cur.get("kinds", []), fields=cur.get("fields", []))
        meta["text_status"] = "ok"

    res = writer.run("atlas.triage", lambda: update_meta(f"ndl:{pid}", mutate))
    return {"pid": pid, "verdict": "include", "changed": res["updated"], **queue_position(f"ndl:{pid}")}


def triage_counts(*, fresh: bool = False) -> dict:
    """選別の件数（P1 以上の本）: include・hold・exclude・undecided（未判定）。"""
    out = {"include": 0, "hold": 0, "exclude": 0, "undecided": 0}
    if not _books_exist():
        return out
    with pool.acquire(SHARD, pool.PUBLIC) as (idx, _b):
        for v, n in idx.execute("SELECT json_extract(meta, '$.triage.verdict'), COUNT(*) FROM docs WHERE kind = 'book' AND json_extract(meta, '$.stage') <> 'P0' "
                                "AND json_extract(meta, '$.stage') IS NOT NULL GROUP BY 1"):
            out[v if v in TRIAGE_VERDICTS else "undecided"] += int(n)
    return out
