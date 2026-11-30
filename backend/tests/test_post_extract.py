"""目的: 物と関係の後処理（rel_quality・thing_name・thing_filter.shape_reason）の規則を固定する。
  ①関係の確かさ: 根拠の引用に両端が出る・述語の手がかりがある・端が題に出る関係が高く、手がかりの無い uses・片端だけの関係が低い。確かさの低い型つきの関係は文脈（kg_view.relations_of・検索の周り）へ出ず、カード・地図（weak_ok）は出す
  ②述語の選び直し: 組織 develops 完成した物 → 物 made_by 組織（人の develops は残す）。人の part_of（所属）は手がかりの語があるときだけ許す
  ③名前の整え: 所有格の持ち主が実在する組織なら 's だけ外す・括弧の注記（旧・可能性）と 3 桁以上の数・容量だけ外す（Phone (3) の型番は残す）・種類の語の尾は型番らしい残りのときだけ外す・分割は両側が実在するとき
  ④名前の形の除外: 記事の題・説明句・人の呼び名・小文字 1 語（記事 1〜2 件）。ゲーム名・小文字のソフト名は残す
  ⑤既存の DB に当てる sweep は冪等（2 回目は何も変えない）で、カーソルで再開できる。
  ⑥関係の後処理の直し（2026-12-01）: 確かさは「素点の合計に閾値」でなく関門（引用に端が出る・端が一般語でない・develops でない・弱い型は手がかりか題の端）で出す・出さないを決める。
     人 made_by 組織は肩書きの手がかりがあれば part_of へ選び直す。supports の対応先は組織（ストア）も許す。
根拠: 2026-11-30「物と関係の基準値」（関係 P 25.5%・確かさ 0.7/0.8/0.9 の 3 値で選別不能・uses P 14%・develops は述語違いばかり・物の複合 16・一般語 6・断片 4・媒体名 3）。
作りもののデータだけ。外へ通信しない・LLM は呼ばない。
"""
from __future__ import annotations

import pytest
from sqlalchemy import select

from qnapnewshub import db as news_db
from qnapnewshub import kg, kg_view, rel_quality, thing_filter, thing_name
from qnapnewshub.db import Entity, EntityAlias, Relationship
from tests.test_kg import art, ent_id  # noqa: F401

E = rel_quality.End


# ---- ① 確かさ ----

def test_score_orders_by_evidence_shape():
    """目的: 両端が引用に出て手がかりがあり題にも出る関係 > 手がかりの無い uses > 片端だけの関係。"""
    title = "Razer Tartarus V2 Pro keypad is out"
    good = rel_quality.score("made_by", E("Razer Tartarus V2 Pro", "product"), E("Razer", "org"), "Razer Tartarus V2 Pro", title)
    nocue = rel_quality.score("uses", E("GTA6", "game"), E("Radeon RX 9070 XT", "product"), "GTA6 on Radeon RX 9070 XT", "Ten games")
    one_end = rel_quality.score("uses", E("Qwen3", "model"), E("RTX 5070", "product"), "RTX 5070 と Foundry Local", "Local LLM test")
    assert good > nocue > one_end
    assert rel_quality.evidence_conf(good) >= kg.REL_SHOW_MIN > rel_quality.evidence_conf(one_end)
    assert rel_quality.evidence_conf(1.0) == pytest.approx(0.7)      # 最大は従来の exact と同じ


@pytest.mark.parametrize("rtype,s,o,quote,title,shown", [
    ("part_of", E("Rockstar", "org"), E("Take-Two Interactive", "org"), "Take-Two Interactive, the parent company of GTA 6 developer Rockstar", "GTA 6 hacker", True),      # 手がかりが無くても両端が引用にある part_of（所属）は出す（旧: 素点 0.35 で消えた TP）
    ("uses", E("Ladybird", "software"), E("Skia", "software"), "Skia for 2D graphics", "Ladybird's first alpha release", True),      # 弱い型でも題に出る端があれば出す
    ("uses", E("GTA6", "game"), E("Radeon RX 9070 XT", "product"), "GTA6 on Radeon RX 9070 XT", "Ten games", False),      # 弱い型で手がかりも題の端も無い → 出さない
    ("uses", E("Gemini 4 Neon", "model"), E("Hydrogen", "model"), "Neon が複数の Hydrogen に作業を任せる", "Gemini 4 Neon の使い方", True),
    ("made_by", E("Foo", "product"), E("Bar", "org"), "unrelated sentence", "Foo and Bar", False),      # 引用に端が 1 つも出ない → 出さない（引用だけの偶然の一致を防ぐ）
    ("develops", E("Pandemic", "org"), E("Star Wars: Battlefront", "other"), "Pandemic who were making Star Wars: Battlefront", "EA and Pandemic", False),      # 残る develops は適合率 11%（dev）
])
def test_gate_decides_shown(rtype, s, o, quote, title, shown):
    """目的: 確かさの付け直しは関門で決める。素点の合計の閾値は、手がかりの語の有無に引きずられて正しい関係（TP）を落とした（e05: 85 → 59）。"""
    conf = rel_quality.evidence_conf(rel_quality.score(rtype, s, o, quote, title))
    assert (conf >= kg.REL_SHOW_MIN) is shown


def test_gate_scores_straddle_show_threshold():
    """目的: 関門を通る関係の確かさは文脈に出す閾値以上、通らない関係は未満（PASS_SCORE・FAIL_SCORE と kg.REL_SHOW_MIN の結び付きを固定）。"""
    assert rel_quality.evidence_conf(rel_quality.PASS_SCORE) >= kg.REL_SHOW_MIN > rel_quality.evidence_conf(rel_quality.FAIL_SCORE)


def test_generic_end_is_pulled_down():
    """目的: 端が一般語・説明句の疑いなら、手がかりがあっても文脈に出さない側へ。"""
    sc = rel_quality.score("part_of", E("fund", "other", (), 1), E("Series F", "other", (), 1), "fund is part of Series F", "fund Series F")
    assert rel_quality.evidence_conf(sc) < kg.REL_SHOW_MIN


@pytest.mark.parametrize("rtype,s,o,out", [("develops", "org", "game", ("made_by", True)), ("develops", "org", "product", ("made_by", True)), ("develops", "person", "game", ("develops", False)),
                                           ("develops", "org", "other", ("develops", False)), ("uses", "org", "software", ("uses", False)), ("made_by", "product", "org", ("made_by", False))])
def test_rewrite_develops_to_made_by(rtype, s, o, out):
    """目的: 物差しの注釈の規則（製造元・提供元は made_by、人が手がけるのは develops）に合わせて、組織 develops 完成した物を made_by にする。"""
    assert rel_quality.rewrite(rtype, s, o) == out


@pytest.mark.parametrize("quote,out", [("G2i founder Gabe Greenberg", ("part_of", False)), ("Nvidiaのジェンスン・フアン氏", ("part_of", False)), ("Rob Pardo氏が2016年に設立した“Bonfire Studios”", ("part_of", False)),
                                       ("Gov. Kathy Hochul signed the legislation", ("made_by", False)), ("", ("made_by", False))])
def test_rewrite_person_made_by_org_to_member(quote, out):
    """目的: LLM が「X 社の創業者 Y」を 人 made_by 組織 と書く向きの取り違えを、肩書き・所属の手がかりがあるときだけ part_of（所属）へ選び直す（人の made_by は型の規則で捨てられ、正しい所属を失っていた）。"""
    assert rel_quality.rewrite("made_by", "person", "org", quote) == out


def test_supports_allows_org_target():
    """目的: supports の対応先に組織（ストア・サービス: GOG・Epic Games）を許す。製品 supports 組織以外の型の規則は変えない。"""
    from qnapnewshub.extract import relation_ok

    assert relation_ok("supports", "software", "org") and relation_ok("supports", "software", "software")
    assert not relation_ok("supports", "org", "software")


def test_member_of_needs_a_cue():
    """目的: 人 part_of 組織（所属）は、肩書き・所属の手がかりがあるときだけ許す。"""
    assert rel_quality.member_ok("part_of", "person", "org", "Hello Games founder Sean Murray")
    assert rel_quality.member_ok("part_of", "person", "org", "Rob Pardo氏率いるBonfire Studios")
    assert not rel_quality.member_ok("part_of", "person", "org", "Sean Murray and Hello Games")
    assert not rel_quality.member_ok("uses", "person", "org", "founder")


# ---- ③ 名前の整え ----

ORGS = frozenset({"amazon", "sony", "google", "who"})


@pytest.mark.parametrize("name,out", [("Amazon's eero 7", "Amazon eero 7"), ("Sony’s WI-C100 earbuds", "Sony WI-C100"), ("Dragon's Dogma 2", "Dragon's Dogma 2"),
                                      ("Agent Platform（旧Vertex AI）", "Agent Platform"), ("明和産業（8103）", "明和産業"), ("Google Pixel 10a（128GB）", "Google Pixel 10a"),
                                      ("Phone (3)", "Phone (3)"), ("Ear (3)", "Ear (3)"), ("Who's NULL?", "Who's NULL?"), ("Samsung Galaxy S25 Ultra", "Samsung Galaxy S25 Ultra"),
                                      ("Oracle AI Data Platform", "Oracle AI Data Platform"), ("Steam Play (Proton)", "Steam Play (Proton)")])
def test_clean_name(name, out):
    """目的: 所有格・注記・容量・コードだけを外し、型番の括弧・作品名・名前の一部の Platform などは残す。"""
    assert thing_name.clean_name(name, ORGS) == out


def test_split_only_when_both_sides_exist():
    """目的: 「A と B」「A and B」は両側が実在する物のときだけ分ける。1 つの名前（Pokémon Winds and Waves）は残す。"""
    exist = frozenset({"googledrive", "gemini", "typescript"})
    assert thing_name.split_parts("Google Drive and Gemini", exist) == ["Google Drive", "Gemini"]
    assert thing_name.split_parts("Pokémon Winds and Waves", exist) is None
    assert thing_name.split_parts("UK Research and Innovation", exist) is None
    assert thing_name.ascii_to_parts("TypeScriptとPython") == ["TypeScript", "Python"]
    assert thing_name.ascii_to_parts("日本語と英語") is None


# ---- ④ 名前の形 ----

@pytest.mark.parametrize("name,kind,count,why", [("9/UX: a Macintosh-inspired desktop for 9front", "other", None, "title"),
                                                 ("Getting 101 tok/s from Inkling 2 Mini in vLLM on one GB10", "other", None, "title"),
                                                 ("E Inkスクリーン搭載レトロキーリング", "other", None, "phrase"), ("高校2年生の少年", "other", None, "role"), ("日本人", "other", None, "role"),
                                                 ("judge", "person", 1, "generic"), ("history", "other", 2, "generic")])
def test_shape_rejects(name, kind, count, why):
    assert thing_filter.shape_reason(name, kind, count) == why


@pytest.mark.parametrize("name,kind,count", [("The Legend of Zelda: Breath of the Wild", "game", None), ("ffmpeg", "software", 1), ("judge", "person", 5), ("ollama", "other", None),
                                             ("ASUS ROG Phone 9 搭載", "org", None), ("Hela: of Mice", "game", None), ("ゼレンスキー大統領", "person", None)])
def test_shape_keeps_real_names(name, kind, count):
    """目的: ゲーム名・小文字のソフト名・記事の多い語・種類が固有名の物は落とさない（規則が広がりすぎない歯止め）。"""
    assert thing_filter.shape_reason(name, kind, count) == ""


# ---- ⑤ 既存の DB に当てる ----

def _snapshot():
    with news_db.session() as db:
        return (sorted((r.subject_id, r.object_id, r.type, round(r.confidence, 3)) for r in db.scalars(select(Relationship))),
                sorted((e.key, e.name) for e in db.scalars(select(Entity))))


def test_sweep_rewrites_hides_and_is_idempotent(client):
    """目的: 既存の DB に当てると、develops が made_by に直り、確かさが付け直り、確かさの低い関係が文脈から消えカードには残る。2 回目は何も変えない。カーソルで 1 件ずつでも終わる。"""
    ex = lambda s, t, o, q: {"subject": s, "type": t, "object": o, "quote": q, "grounded": True, "tier": "exact"}  # noqa: E731
    weak = lambda s, t, o: {"subject": s, "type": t, "object": o, "quote": "", "grounded": False, "tier": "none"}  # noqa: E731
    art(1, [("Valve", "org"), ("Deadlock", "game"), ("Amazon's eero 7", "other"), ("Amazon", "org"), ("Mesa", "software"), ("Vulkan", "tech")],
        relations=[ex("Deadlock", "made_by", "Valve", "Deadlock by Valve"), weak("Mesa", "uses", "Vulkan")], title="Deadlock by Valve gets a patch")
    art(2, [("Valve", "org"), ("Deadlock", "game"), ("Amazon", "org")], relations=[ex("Valve", "develops", "Deadlock", "Valve develops Deadlock")], title="Valve and Deadlock")      # 登録のとき made_by に選び直される
    with news_db.session() as db:      # カーソル: 1 件ずつでも最後まで進む
        out = rel_quality.sweep(db, limit=1, reset=True)
        db.commit()
        assert out["checked"] == 1 and not out["done"]
        while not out["done"]:
            out = rel_quality.sweep(db, limit=1)
            db.commit()
        thing_name.sweep(db, reset=True)
        db.commit()
    first = _snapshot()
    with news_db.session() as db:      # 版が同じなら、カーソルが進み切った後は何もしない。リセットしてやり直しても結果は同じ（前の値を読まない）
        assert rel_quality.sweep(db)["checked"] == 0
        rel_quality.sweep(db, reset=True)
        thing_name.sweep(db, reset=True)
        db.commit()
    assert _snapshot() == first
    with news_db.session() as db:
        types = {(db.get(Entity, r.subject_id).name, r.type, db.get(Entity, r.object_id).name) for r in db.scalars(select(Relationship))}
        assert ("Deadlock", "made_by", "Valve") in types and ("Valve", "develops", "Deadlock") not in types
        mesa = ent_id("Mesa")
        assert kg_view.relations_of(db, mesa, ["public"]) == []                      # 根拠の無い推測は文脈に出ない
        assert len(kg_view.relations_of(db, mesa, ["public"], weak_ok=True)) == 1      # カード・地図は出す（消さない）
        assert db.scalar(select(Entity.name).where(Entity.key == "amazoneero7")) == "Amazon eero 7"
        assert db.scalar(select(EntityAlias.alias).where(EntityAlias.alias == "Amazon's eero 7")) is not None
