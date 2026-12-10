"""目的: 国立国会図書館の取り込みの「通信をしない部品」（書誌 TSV の行 → 文書・区分・分類、layouttext・fulltext の本文・目次・OCR の質、ZIP・XML の安全）と、原本の置き場の安全・上限を確かめる。
  ①対象の絞り込み（NDC の前方一致・権利区分・公開範囲）②区分: 保護期間満了だけ全文を持てる・許諾と裁定は書誌だけ ③meta は計画 §10 の形 ④LINE は ORDER の順・TYPE を保つ・見出しから目次（柱は除く）・〓 の率
  ⑤fulltext は座標つき JSON から行を作る（全連結のファイルは使わない）⑥ZIP 爆弾・DTD・実体宣言を断る ⑦原本の置き場: PID の形・resolve・LRU（画像が先）。
根拠: 計画 docs/PLAN-knowledge-atlas.md §1.1・§3.1・§4.3・§10、AGENTS.md 絶対ルール 3（パスは resolve して置き場の中を確かめる）・7（外の入力は信じない）、実データの形（tests/fixtures/ndl/README.md）。外へ通信しない。
"""
from __future__ import annotations

import io
import zipfile

import pytest

from noesis import conn_ndl, ndl_store
from tests import ndl_fixture as F

S = {"access": ["インターネット公開"], "rights": ["保護期間満了", "許諾", "裁定"], "ndc_prefixes": ["4", "5"]}


def rows():
    return list(conn_ndl.iter_tsv_rows(F.dataset_zip()))


def test_target_filter_by_ndc_rights_and_access():
    """NDC の前方一致・権利区分・公開範囲で絞る。見本の先頭にある 3 類（許諾）は 4・5 類の設定では対象外、3 を足せば入る。"""
    got = [conn_ndl.pid_of(r["永続的識別子"]) for r in rows() if conn_ndl.is_target(r, S)]
    assert got and all(conn_ndl.catalog_doc(r)["codes"][0][0] in "45" for r in rows() if conn_ndl.is_target(r, S))
    assert "14606683" not in got      # 751（芸術）
    wide = {**S, "ndc_prefixes": ["3", "4", "5"]}
    assert len([r for r in rows() if conn_ndl.is_target(r, wide)]) > len(got)
    only_pd = {**S, "rights": ["保護期間満了"]}
    assert all(r["権利区分"] == "保護期間満了" for r in rows() if conn_ndl.is_target(r, only_pd))
    closed = F.tsv_line("999", "館内限定の本", "540", access="図書館送信限定")
    r = dict(zip(F.head_rows()[0].split("\t"), closed.split("\t")))
    assert not conn_ndl.is_target(r, S)


def test_catalog_doc_shape_and_policy():
    """文書は ident ndl:<PID>・kind book・meta は計画 §10 の形（stage P0）。保護期間満了は全文を持てる（store_fulltext）・許諾と裁定は書誌だけ。分類は ndc・ndc9・ndlc・ndlsh。"""
    line = F.tsv_line("1025358", "電気機械変圧器及非同期機", "542", ndc9="542.1", ndlc="ND123", ndlsh="変圧器||誘導電動機", authors="高橋 著||鈴木 校", volume="上")
    header = F.head_rows()[0].split("\t")
    d = conn_ndl.catalog_doc(dict(zip(header, line.split("\t"))))
    rec, meta = d["rec"], d["rec"]["meta"]
    assert rec["ident"] == "ndl:1025358" and rec["kind"] == "book" and rec["url"].endswith("/pid/1025358") and rec["title"] == "電気機械変圧器及非同期機 上"
    assert meta["source"] == "ndl" and meta["pid"] == "1025358" and meta["stage"] == "P0" and meta["authors"] == ["高橋 著", "鈴木 校"] and meta["ndlsh"] == ["変圧器", "誘導電動機"]
    assert meta["ndc"] == "542" and meta["ndc9"] == "542.1" and meta["ndlc"] == "ND123" and meta["rights"] == "保護期間満了" and meta["year"] == 1935
    assert meta["attribution"] == "出典: 国立国会図書館デジタルコレクション（編集・加工済み）" and meta["toc"] == [] and meta["ocr"] == {}
    assert set(d["classes"]) == {("ndc", "542"), ("ndc9", "542.1"), ("ndlc", "ND123"), ("ndlsh", "変圧器"), ("ndlsh", "誘導電動機")}
    assert d["policy"]["store_fulltext"] is True and d["policy"]["ai_use"] == "allowed"
    for rights in ("許諾", "裁定"):
        p = conn_ndl.policy_for(rights)
        assert p["store_fulltext"] is False and p["ai_use"] == "allowed" and rights in p["basis"]
    assert conn_ndl.catalog_doc({"永続的識別子": "info:ndljp/pid/", "タイトル": "x"}) is None      # PID が読めない行は作らない


def test_layout_lines_in_order_with_types_toc_and_ocr_quality():
    """LINE は ORDER の順（XML の並びではない）・TYPE を保つ。見出し（タイトル）から目次を作り、旧字体の空白は目次だけ詰める。〓 の率と CONF の平均を出す。"""
    p = conn_ndl.parse_layout_zip(F.layout_zip())
    assert p.fmt == "layouttext/1" and [k.n for k in p.komas] == [9, 20]
    k20 = p.komas[1]
    assert (k20.w, k20.h) == (4048, 2864)
    left = [ln for ln in k20.lines if ln.x + ln.w / 2 < 2024]
    assert k20.lines[: len(left)] == left      # 見開きは左のページが先
    assert [(ln.y, ln.x) for ln in left] == sorted((ln.y, ln.x) for ln in left)      # 横書き: Y の順・次に X（ORDER は使わない）
    assert k20.lines[0].text == "と見る ことができ る から" and k20.lines[0].order == 5 and k20.lines[1].text.startswith("〓+d〓=〓sin0")      # 上の行（Y=434・ORDER 5）が式（Y=499・ORDER 0）より先
    assert k20.lines[0].type == "本文" and any(ln.type == "キャプション" for ln in k20.lines)
    titles = {t["title"]: t for t in p.toc}
    assert titles["第一編變壓器"]["level"] == 1 and titles["第一章變壓器の原理及び構造"]["level"] == 2 and titles["1. 變壓器"]["koma"] == 9
    assert titles["b. 鐵心のある場合"] == {"title": "b. 鐵心のある場合", "koma": 20, "level": 4}
    assert 0.8 < p.ocr["conf_mean"] < 0.95 and 0.01 < p.ocr["geta_ratio"] < 0.05


def test_running_heads_are_not_toc():
    """ほとんどのページに出る柱（繰り返しの見出し）は、章・編の形でなければ目次に入れない。"""
    komas = [conn_ndl.Koma(i, [conn_ndl.Line("變壓器及び非同期機", "タイトル本文", conf=0.9), conn_ndl.Line("本文", "本文", conf=0.9)]) for i in range(1, 31)]
    komas[4].lines.append(conn_ndl.Line("第二章 巻線", "タイトル本文", conf=0.9))
    assert [t["title"] for t in conn_ndl.build_toc(komas)] == ["第二章巻線"]


def test_chunks_keep_koma_lines_types_and_heading():
    """チャンクはコマごと。locator に pid・koma・行の座標・TYPE・いまの見出しを持つ。本文はコマを空行で区切る。"""
    p = conn_ndl.parse_layout_zip(F.layout_zip())
    body, chunks, truncated = conn_ndl.build_chunks(F.PID, p)
    assert not truncated and len(chunks) == 2 and body.count("\n\n") == 1
    loc = chunks[1]["locator"]
    assert loc["pid"] == F.PID and loc["koma"] == 20 and len(loc["lines"]) == len(loc["types"]) == len(p.komas[1].lines) and all(len(b) == 4 for b in loc["lines"])
    assert chunks[0]["locator"]["heading"] == "變壓器及び非同期機" and chunks[1]["locator"]["heading"] == "b. 鐵心のある場合"


def test_fulltext_zip_uses_coordinate_json_not_the_concatenated_file():
    """fulltext の ZIP は、コマごとの座標つき JSON から行を作る（全連結のファイルは読まない）。CONF は無い・見出しも無い。"""
    p = conn_ndl.parse_fulltext_zip(F.fulltext_zip())
    assert p.fmt == "fulltext/1" and [k.n for k in p.komas] == [20] and p.ocr["conf_mean"] is None and p.toc == []
    assert "と見ることができるから" in [ln.text for ln in p.komas[0].lines]      # 語を縦位置で行にまとめる
    assert "全連結" not in p.komas[0].text()


def test_hostile_zip_and_xml_are_refused():
    """展開後が大きすぎる ZIP・DTD や実体宣言を含む XML は読まない（zip 爆弾・billion laughs）。"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("1_0000001.xml", b"0" * (conn_ndl.ZIP_MAX_MEMBER + 1))
    with pytest.raises(ValueError):
        conn_ndl.parse_layout_zip(buf.getvalue())
    bad = b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><OCRDATASET><PAGE><LINE STRING="&a;" ORDER="0"/></PAGE></OCRDATASET>'
    with pytest.raises(ValueError):
        conn_ndl.parse_layout_xml(bad)
    with pytest.raises(ValueError):
        conn_ndl.parse_layout_xml(b"<OCRDATASET><PAGE>")      # 壊れた XML


# ---- 原本の置き場 ----

def test_store_paths_are_checked_and_confined(isolated_data):
    """PID は数字だけ・名前は決まった形だけ。../ やシンボリックリンクで置き場の外へ出ない。"""
    for bad in ("../x", "12/34", "abc", "", "1" * 13):
        with pytest.raises(ndl_store.StoreError):
            ndl_store.pid_dir(bad)
    for bad in ("../layout.zip", "evil.zip", "page_1.jpg", "layout.zip/x"):
        with pytest.raises(ndl_store.StoreError):
            ndl_store.file_path("1025358", bad)
    path = ndl_store.save("1025358", "layout.zip", b"zip")
    assert path.parent == ndl_store.root() / "1025358" and ndl_store.read("1025358", "layout.zip") == b"zip" and ndl_store.read("1025358", "fulltext.zip") is None
    outside = ndl_store.root().parent / "escape"
    outside.mkdir()
    link = ndl_store.root() / "777"
    link.symlink_to(outside)
    with pytest.raises(ndl_store.StoreError):
        ndl_store.pid_dir("777")
    assert ndl_store.page_name(20) == "page_000020.jpg"
    with pytest.raises(ndl_store.StoreError):
        ndl_store.page_name(0)


def test_store_evicts_least_recently_used_images_before_zips(isolated_data):
    """上限を超えたら、最後に使われていない順に消す。ページの画像が先・ZIP は後。いま書いたものは消さない。読むと使った印が付く。"""
    import os
    import time

    ndl_store.save("1", "layout.zip", b"z" * 100, enforce=False)
    ndl_store.save("1", "page_000001.jpg", b"a" * 100, enforce=False)
    ndl_store.save("2", "page_000001.jpg", b"b" * 100, enforce=False)
    now = time.time()
    os.utime(ndl_store.file_path("1", "layout.zip"), (now - 300, now - 300))
    os.utime(ndl_store.file_path("1", "page_000001.jpg"), (now - 200, now - 200))
    os.utime(ndl_store.file_path("2", "page_000001.jpg"), (now - 100, now - 100))
    assert ndl_store.read("1", "page_000001.jpg") == b"a" * 100      # 読んだ → 使った印（2 の画像より新しい）
    res = ndl_store.evict(250)
    assert res["removed"] == 1 and ndl_store.read("2", "page_000001.jpg") is None      # 画像のうち、いちばん使われていない 2 が消える（古い ZIP は残る）
    assert ndl_store.read("1", "layout.zip") is not None
    res = ndl_store.evict(150, keep=ndl_store.file_path("1", "layout.zip"))
    assert ndl_store.read("1", "layout.zip") is not None and ndl_store.read("1", "page_000001.jpg") is None      # keep は消さない


def L(text, x, y, w, h):
    return conn_ndl.Line(text, "本文", x, y, w, h)


def test_reading_order_spread_horizontal_and_vertical():
    """読む順は ORDER でなく座標で決める汎用の 1 つの関数: 見開き（幅 > 高さ）は中心の X で左右のページに分ける。横書きは左のページから Y・X の順。縦書き（行の高さ > 幅の 2 倍が過半）は右のページから X の大きい順。"""
    hl = [L("右下", 3000, 900, 300, 30), L("左下", 300, 900, 300, 30), L("右上", 3000, 100, 300, 30), L("左上2", 700, 100, 300, 30), L("左上1", 300, 100, 300, 30)]
    assert [ln.text for ln in conn_ndl.reading_order(hl, 4000, 2000)] == ["左上1", "左上2", "左下", "右上", "右下"]
    assert [ln.text for ln in conn_ndl.reading_order(hl, 2000, 4000)] == ["左上1", "左上2", "右上", "左下", "右下"]      # 単ページ（高さ > 幅）は全体を Y・X の順
    vl = [L("左の列", 500, 100, 30, 400), L("右ページの右列", 3500, 100, 30, 400), L("右ページの左列", 3200, 100, 30, 400), L("左ページの右列", 1800, 100, 30, 400)]
    assert [ln.text for ln in conn_ndl.reading_order(vl, 4000, 2000)] == ["右ページの右列", "右ページの左列", "左ページの右列", "左の列"]
    assert conn_ndl.reading_order([], 10, 10) == []


def test_ja_normalize_one_function_for_index_query_and_display(isolated_data):
    """新旧字体・字の間の空白を寄せる関数は 1 つ（FTS の索引・問い合わせ・text_norm が同じ）。仮名遣いは変えない。索引用は小文字、表示用は大文字小文字を保つ。語を分けるための空白は残る。"""
    from noesis import ja_normalize
    from noesis.knowledge import shardstore

    assert ja_normalize.normalize("變 壓 器 Ｔransformer") == "変圧器 Transformer"
    assert ja_normalize.normalize("やうに ゐる") == "やうにゐる"      # 空白は除くが、仮名遣いは変えない
    assert shardstore.norm("變壓器 TEST") == "変圧器 test"
    assert shardstore.bigrams("變 壓 器") == shardstore.bigrams("変圧器")
    keyed, _short = shardstore._split("變壓器 電氣")  # noqa: SLF001
    assert keyed == ["変圧器", "電気"]      # 語は空白で分けてから寄せる（つながらない）
    assert ja_normalize.TABLE_PATH.name == "kyuji_shinji.json"
