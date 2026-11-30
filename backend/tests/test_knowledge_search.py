"""知識の分野の全文検索（knowledge/shardstore.search_text）の試験: 語に分けた OR＋BM25・句の一致の加点・英語の語幹・区分の守り・古い DB の移行。

目的: (1) 離れた語（文章の質問）で文書が引ける（OR）。(2) 全部の語を含む文書が上・句がそのまま当たる文書がさらに上。(3) 英語は語幹で・日本語は部分一致（trigram）で引ける。
(4) 金庫の区分（scopes）の守りは検索の作りを変えても同じ。(5) 語の索引を足す前の DB を開いたら 1 回だけ写して引ける・消した文書・更新前の語が残らない。
根拠: 2026-11-30 N4 の写しでの評価（~/ControlDeck-評価/2026-11-30-N4の写しでの移行と影の読み.md）。Noesis の知識の検索は句の一致だけで、離れた語 3 つの問いの Recall@10 が 0.00
（ControlDeck は 0.93）だった。N7（ControlDeck が Noesis から読む）の妨げ。順位づけは news の searchindex（rank_any）を使い回す（二重に作らない）。外への通信・LLM は使わない。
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
    add(1, "alpha beta gamma. alpha beta gamma. alpha beta gamma. alpha beta gamma. beta alpha. gamma alpha beta again")      # 語は多いが句 'gamma beta alpha' は無い
    add(2, "the exact order is gamma beta alpha here")
    assert idents("gamma beta alpha")[0] == "note:s-2"


def test_english_by_stem_and_japanese_by_trigram_substring(client):
    """目的: 英語は語幹（tests → test）・日本語は 3 文字以上の部分一致で引ける。根拠: ニュースの searchindex と同じ分け方（ASCII の語は porter・それ以外は trigram）。"""
    add(1, "unit test coverage for the parser")
    add(2, "深層学習による画像認識の研究")
    assert idents("tests") == ["note:s-1"]
    assert idents("画像認識") == ["note:s-2"]
    assert idents("認識の研") == ["note:s-2"]      # 語の途中から（部分一致）


def test_short_only_query_falls_back_to_like_and_short_terms_do_not_block(client):
    """目的: 3 文字未満の語だけの問いは LIKE で探す（今までの動き）。語が他にあるときは短い語で絞らない（OR の足を引っ張らない）。"""
    add(1, "認証の設計")
    add(2, "別の話題")
    assert idents("認証") == ["note:s-1"]
    assert idents("認証 話題") == []      # 短い語は索引で引けず、他に語が無い
    add(3, "kubernetes と 認証")
    assert idents("kubernetes 認証") == ["note:s-3"]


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


def test_database_without_the_word_index_is_filled_once_when_opened(client):
    """目的: 語の索引を足す前の DB（trigram だけ）を開いたら、既存の行を 1 回だけ写して引けるようになる。根拠: 稼働中の分野の DB は作り直さない（記憶域・書き込みを最小に）。"""
    add(1, "walrus migration patterns", title="Arctic notes")
    d = registry.shard_dir("general")
    pool.close_all()
    for name, tables in ((shardstore.INDEX_FILE, ("docs_fts_word",)), (shardstore.BODY_FILE, ("chunks_fts_word",))):      # 古い DB のふりをする（語の索引を空にする）
        conn = shardstore.connect(d / name, shardstore.INDEX_SCHEMA if name == shardstore.INDEX_FILE else shardstore.BODY_SCHEMA)
        for t in tables:
            conn.execute(f"DELETE FROM {t}")
            assert conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] == 0
        conn.close()
    assert idents("migrations") == ["note:s-1"] and idents("arctic", deep=False) == ["note:s-1"]
    with pool.acquire("general", PUB, body=True) as (idx, body):
        assert idx.execute("SELECT COUNT(*) FROM docs_fts_word").fetchone()[0] == 1 and body.execute("SELECT COUNT(*) FROM chunks_fts_word").fetchone()[0] == 1
