"""知識の分野の全文検索（knowledge/shardstore.search_text）の試験: bigram の 1 つの索引・合う語の数が先の順位・句の一致の加点・英語の語幹・区分の守り・古い DB の作り直し。

目的: (1) 離れた語（文章の質問）で文書が引ける（OR）。(2) 全部の語を含む文書が上・句がそのまま当たる文書がさらに上。(3) 英語は語幹で・日本語は部分一致（trigram）で引ける。
(4) 金庫の区分（scopes）の守りは検索の作りを変えても同じ。(5) 語の索引を足す前の DB を開いたら 1 回だけ写して引ける・消した文書・更新前の語が残らない。
根拠（bigram への置き換え・2026-11-30）: ニュースの写し 13,302 件の評価（~/ControlDeck-評価/2026-11-30-日本語の全文検索の方式の比較.md）で、trigram は 2 字の語だけの問い（「特許 電源 効率」）の Recall@10 が 0.00・
bigram 1 つ＋「合う語の数が先」は 0.99・索引は 49.5→15.0 MB。2 字の語・1 字の語・全語を含む文書が無い問いを固定する。
根拠（それ以前）: 2026-11-30 N4 の写しでの評価（~/ControlDeck-評価/2026-11-30-N4の写しでの移行と影の読み.md）。Noesis の知識の検索は句の一致だけで、離れた語 3 つの問いの Recall@10 が 0.00
（ControlDeck は 0.93）だった。N7（ControlDeck が Noesis から読む）の妨げ。句は searchindex.phrase を使い回す。外への通信・LLM は使わない。
"""
from __future__ import annotations

import pytest

from qnapnewshub.knowledge import access, intake, pool, registry, shardstore
from qnapnewshub.knowledge.registry import ShardError

VAULT = pool.Scope(True)
PUB = pool.PUBLIC


@pytest.fixture(autouse=True)
def _clean_pool():
    pool.close_all()
    yield
    pool.close_all()


def add(n: int, text: str, *, shard: str = "general", title: str | None = None, abstract: str = "") -> int:
    rec = {"ident": f"note:s-{n}", "kind": "note", "title": title if title is not None else f"資料{n}", "abstract": abstract}
    return intake.intake(shard, VAULT, rec, body=text, chunks=[{"text": text}])["id"]


def idents(q: str, shard: str = "general", *, scope=PUB, deep: bool = True, limit: int = 10) -> list[str]:
    return [h["doc"]["ident"] for h in access.search(scope, q, shards=[shard], deep=deep, limit=limit)["hits"]]


def test_separated_words_find_the_document_by_or_and_all_words_rank_first(client):
    """目的: 句にならない離れた語でも引ける（OR）。3 語とも含む文書が、2 語だけの文書より上。根拠: 離れた語 3 つの Recall@10 が 0.00 だった（N4 の評価）。"""
    add(1, "The quarterly report covers revenue growth. Later sections discuss kubernetes clusters and unrelated budget notes about holidays.")
    add(2, "A note about kubernetes only.")
    add(3, "Totally different text about cooking.")
    got = idents("revenue kubernetes holidays")
    assert got[0] == "note:s-1" and "note:s-2" in got and "note:s-3" not in got


def test_phrase_match_ranks_above_scattered_words(client):
    """目的: 問いの句がそのまま当たる文書を、同じ語がばらばらに多く出る文書より上にする（句の加点）。根拠: 文の問いは句の一致が最も確か（N4 の評価で句は 1.00 だった）。"""
    add(1, "alpha beta gamma. alpha beta gamma. alpha beta gamma. gamma alpha beta. beta alpha gamma again")      # 語は多いが句 'gamma beta alpha' は無い（句読点は索引に入らないので並びで確かめる）
    add(2, "the exact order is gamma beta alpha here")
    assert idents("gamma beta alpha")[0] == "note:s-2"


def test_english_by_stem_and_japanese_by_bigram_substring(client):
    """目的: 英語は語幹（tests → test）・日本語は 2 文字以上の部分一致で引ける。根拠: ASCII の語は porter の語幹・CJK は 2 文字ずつの句。"""
    add(1, "unit test coverage for the parser")
    add(2, "深層学習による画像認識の研究")
    assert idents("tests") == ["note:s-1"]
    assert idents("画像認識") == ["note:s-2"]
    assert idents("認識の研") == ["note:s-2"]      # 語の途中から（部分一致）


def test_two_char_words_only_query_finds_documents_in_cover_order(client):
    """目的: 2 字の語だけの問い（「特許 電源 効率」）が引ける。合う語の数が多い順に並ぶ。根拠: trigram は 2 字の語を引けず Recall@10 0.00 だった（13,302 件の評価）。"""
    add(1, "特許出願の電源回路の効率改善について")
    add(2, "電源回路の保護と特許の話")
    add(3, "料理の話と旅行")
    assert idents("特許 電源 効率") == ["note:s-1", "note:s-2"]


def test_query_without_a_document_containing_every_word_still_returns_the_best(client):
    """目的: 全部の語を含む文書が無くても 0 件にしない（やわらかい AND）。合う語の数が多い方が、点の高い方より先。根拠: 評価で「合う語の数が先・点が次」が 0.99、点だけの OR は 0.8 台だった。"""
    add(1, "kubernetes " * 30 + "の解説")      # 語 1 つが何度も出て点は高いが、合う語は 1 つ
    add(2, "kubernetes と 電源 の説明")      # 合う語は 2 つ
    add(3, "無関係な文章")
    assert idents("kubernetes 電源 画像") == ["note:s-2", "note:s-1"]


def test_one_char_words_count_as_matches_but_are_not_searched_in_the_index(client):
    """目的: 1 字の語は索引で引かず、候補に含まれるかで「合う語の数」に数える（加点は小さい）。全部が 1 字なら LIKE で含む語の数の多い順。根拠: bigram は 1 字を持たない・索引で引くと全文書に当たる。"""
    add(1, "猫の電源回路")
    add(2, "電源回路の説明")
    add(3, "猫と犬の話")
    assert idents("猫 電源") == ["note:s-1", "note:s-2"]      # 猫を含む方が上（候補は電源で集まり、猫は含むかで数える）
    assert idents("猫 犬") == ["note:s-3", "note:s-1"]      # 全部 1 字: 含む語の数（2 と 1）で並ぶ
    assert idents("猫", deep=False) == [] and idents("電", deep=False) == []      # 題・要旨に無ければ本体を見ない検索では出ない
    add(4, "x", title="猫の本", abstract="犬も")
    assert idents("猫 犬", deep=False) == ["note:s-4"]


def test_query_is_normalized_like_the_index(client):
    """目的: 全角・半角・大文字小文字の違いで外れない（索引と問いを同じ NFKC・小文字にする）。根拠: ニュースの検索と同じ。"""
    add(1, "GPU の電源設計")
    assert idents("ＧＰＵ") == ["note:s-1"] and idents("gpu 電源") == ["note:s-1"]


def test_title_and_abstract_are_searched_without_body_and_phrase_helps(client):
    """目的: 本体を開かない検索（deep=false）でも、題・要旨を OR で引け、句の一致が上。"""
    add(1, "本文", title="Gemma local inference guide", abstract="how to run")
    add(2, "本文", title="inference notes", abstract="guide for gemma users local")
    got = idents("local inference guide", deep=False)
    assert got[0] == "note:s-1" and "note:s-2" in got


def test_removed_and_updated_documents_leave_no_stale_words(client):
    """目的: 文書を消す・更新すると、語の索引（porter）からも消える（古い語で引けない）。根拠: 2 つの索引を持つので、片方だけ消し忘れると幽霊が出る。"""
    a = add(1, "walrus migration patterns")
    assert idents("migrations") == ["note:s-1"]
    intake.intake("general", VAULT, {"ident": "note:s-1", "kind": "note", "title": "資料1", "version": "2"}, body="penguin colonies notes", chunks=[{"text": "penguin colonies notes"}])
    assert idents("migrations") == [] and idents("colonies") == ["note:s-1"]
    intake.remove("general", VAULT, a)
    assert idents("colonies") == [] and idents("penguin colonies", deep=False) == []


def test_vault_scope_is_unchanged_by_the_new_search(client):
    """目的: 区分（scopes）の守りは検索の作りを変えても同じ。金庫は公開のスコープでは名指しでも 403・既定の検索に混ざらない・金庫の本文の抜粋は VaultText。"""
    add(1, "secret kubernetes roadmap", shard="ideas_vault")
    add(2, "public kubernetes note", shard="general")
    with pytest.raises(ShardError) as e:
        access.search(PUB, "kubernetes roadmap", shards=["ideas_vault"], deep=True)
    assert e.value.status == 403
    assert [h["doc"]["ident"] for h in access.search(PUB, "kubernetes roadmap", deep=True)["hits"]] == ["note:s-2"]      # 既定は金庫を見せない
    hits = access.search(VAULT, "kubernetes roadmap", shards=["ideas_vault"], deep=True)["hits"]
    from qnapnewshub.knowledge import guard
    assert hits[0]["doc"]["ident"] == "note:s-1" and isinstance(hits[0]["snippet"], guard.VaultText)


def _legacy(d) -> None:
    """古い DB のふり: bigram の索引を空にして印を消し、trigram の古い表（と語の表）を作る。"""
    for name, pairs in ((shardstore.INDEX_FILE, (("docs_fts", "title, abstract"), ("docs_fts_word", "title, abstract"))), (shardstore.BODY_FILE, (("chunks_fts", "text, doc_id UNINDEXED, ord UNINDEXED"), ("chunks_fts_word", "text, doc_id UNINDEXED, ord UNINDEXED")))):
        conn = shardstore.connect(d / name, shardstore.INDEX_SCHEMA if name == shardstore.INDEX_FILE else shardstore.BODY_SCHEMA)
        conn.execute("DELETE FROM docs_bi" if name == shardstore.INDEX_FILE else "DELETE FROM chunks_bi")
        conn.execute("DELETE FROM meta WHERE key = 'fts'")
        for t, cols in pairs:
            conn.execute(f"CREATE VIRTUAL TABLE {t} USING fts5({cols}, tokenize='trigram')")
            conn.execute(f"INSERT INTO {t} (rowid, {cols.split(' UNINDEXED')[0].split(', ')[0]}) VALUES (1, 'legacy')")
        conn.close()


def _tables(conn) -> set[str]:
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def test_old_trigram_database_is_rebuilt_once_from_the_rows_when_opened(client):
    """目的: 古い DB（trigram の docs_fts・chunks_fts）を開いたら、正本の行から bigram の索引を 1 回だけ作り直して古い表を捨てる。2 回目以降は何もしない。根拠: 稼働中の分野の DB は新しい索引へ移る必要があり、毎回作り直すと書き込みが増える。"""
    add(1, "walrus migration patterns", title="Arctic notes")
    add(2, "電源回路の効率", title="特許")
    d = registry.shard_dir("general")
    pool.close_all()
    _legacy(d)
    assert idents("migrations") == ["note:s-1"] and idents("電源 効率") == ["note:s-2"] and idents("特許", deep=False) == ["note:s-2"]
    with pool.acquire("general", PUB, body=True) as (idx, body):
        assert not ({"docs_fts", "docs_fts_word", "chunks_fts", "chunks_fts_word"} & (_tables(idx) | _tables(body)))
        assert idx.execute("SELECT value FROM meta WHERE key = 'fts'").fetchone()[0] == shardstore.FTS_VERSION
        idx.execute("DELETE FROM docs_bi WHERE rowid = 1")      # 印があれば、開き直しても作り直さない（消した行は戻らない）
    pool.close_all()
    with pool.acquire("general", PUB, body=True) as (idx, body):
        assert idx.execute("SELECT COUNT(*) FROM docs_bi").fetchone()[0] == 1 and body.execute("SELECT COUNT(*) FROM chunks_bi").fetchone()[0] == 2


def test_rebuild_interrupted_midway_leaves_the_old_tables_and_resumes_on_next_open(client, monkeypatch):
    """目的: 作り直しの途中で落ちても古い表は残り（半端な索引で引かない）、次に開くとき最初からやり直して完了する。根拠: 1 つの取引で作り直す設計（冪等・再開できる）。"""
    add(1, "walrus migration patterns")
    add(2, "電源回路の効率")
    add(3, "kubernetes cluster")
    d = registry.shard_dir("general")
    pool.close_all()
    _legacy(d)
    real, calls = shardstore.bigrams, {"n": 0}

    def boom(text):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("crash")
        return real(text)
    monkeypatch.setattr(shardstore, "bigrams", boom)
    with pytest.raises(RuntimeError):
        shardstore.connect(d / shardstore.INDEX_FILE, shardstore.INDEX_SCHEMA)
    monkeypatch.setattr(shardstore, "bigrams", real)
    raw = shardstore.sqlite3.connect(str(d / shardstore.INDEX_FILE))
    assert "docs_fts" in _tables(raw) and raw.execute("SELECT COUNT(*) FROM meta WHERE key = 'fts'").fetchone()[0] == 0 and raw.execute("SELECT COUNT(*) FROM docs_bi").fetchone()[0] == 0
    raw.close()
    assert idents("migration") == ["note:s-1"] and idents("電源") == ["note:s-2"]
