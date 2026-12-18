"""知識の分野ごとの DB（計画 N2）の試験: 分野の入り切り・LRU・公開と金庫の分離・入口（intake）・スコープ・/changes の分野ごとの配り・ニュースの既存の動き。

根拠（docs/ARCHITECTURE.md「知識の分野」・計画 1.6〜1.6.2・2026-11-29 利用者）:
- 守る資料（自分のアイデア・案件・規格）は Noesis の外部 LLM に触れない。コードで検査して試験で確かめる（記憶や運用に頼らない）。
- 知識への書き込みは入口 1 つ。入口の外から DB を書く道が増えたら、この試験（コードの検査）が落ちる。
- 規格のライセンスの判定は ControlDeck 側。Noesis は判定済みの policy に従うだけで、自分では判定しない。
- 分野は入り切りでき、本体は使わなければ閉じる（常駐の NAS で大量のデータを軽く持つため）。
外への通信・LLM は使わない。
"""
from __future__ import annotations

import ast
import asyncio
import re
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from noesis import auth, llm
from noesis.knowledge import access, guard, intake, pool, registry, shardstore
from noesis.knowledge.registry import ShardError
from tests.conftest import CSRF_HEADERS

PKG = Path(__file__).resolve().parent.parent / "noesis"
K = "/api/v1/knowledge"
VAULT = pool.Scope(True)


@pytest.fixture(autouse=True)
def _clean_pool():
    pool.close_all()
    guard.clear()
    yield
    pool.close_all()
    guard.clear()


def doc(n: int = 1, **kw) -> dict:
    return {"ident": f"note:doc-{n}", "kind": "note", "title": f"テスト資料{n}", "abstract": f"要旨 {n} 青いペンギン", **kw}


def put(shard: str, n: int = 1, scope=VAULT, **kw):
    return intake.intake(shard, scope, doc(n), body=kw.pop("body", f"本文{n} 赤いクジラの話"), chunks=kw.pop("chunks", [{"text": f"チャンク{n} 赤いクジラの話"}]), **kw)


def link_client(client, sens: str) -> TestClient:
    token = auth.create_token(1, "cd", scope="link", sens=sens)["token"]
    c = TestClient(client.app)
    c.headers.update({"Authorization": f"Bearer {token}"})
    return c


# ---- 分野の一覧と入り切り ----

def test_engineering_shard_is_public_index_only_and_takes_benchmark_and_code_ref(client):
    """目的: 分野 engineering（技術）が既定で公開・index_only にあり、種類 benchmark（engineering）・code_ref（software）の文書が入口を通る。種類が不正なら断る。
    根拠: ControlDeck docs/PLAN-sim-knowledge.md §6 S0 の決定（理論・ベンチマーク・作った結果は engineering、参照の実装の索引は software）。"""
    sh = registry.load()["engineering"]
    assert sh.vault is False and sh.state == "index_only" and sh.builtin is True and sh.needs_policy is False
    pub = pool.Scope(False)
    r = intake.intake("engineering", pub, {"ident": "simbench:fluid-dfg-cylinder-2d1", "kind": "benchmark", "title": "DFG 円柱 2D-1", "meta": {"status": "verified"}}, body="本文", chunks=[{"text": "本文"}])
    assert r["created"] is True and r["policy"]["sensitivity"] == "public"
    r2 = intake.intake("software", pub, {"ident": "simref:vedderb/bldc:motor/mcpwm_foc.c", "kind": "code_ref", "title": "x", "meta": {"copy_class": "read_only"}}, body="本文", chunks=[{"text": "本文"}])
    assert r2["created"] is True
    assert intake.intake("engineering", pub, {"ident": "simbench:fluid-dfg-cylinder-2d1", "kind": "benchmark", "title": "DFG 円柱 2D-1", "meta": {"status": "verified"}}, body="本文", chunks=[{"text": "本文"}])["unchanged"] is True
    with pytest.raises(ShardError):
        intake.intake("engineering", pub, {"ident": "simbench:x", "kind": "bogus", "title": "x"}, body="b", chunks=[{"text": "b"}])



def test_engineering_takes_lecture_as_local_only_and_keeps_it_from_the_llm(client):
    """目的: 種類 lecture（大学の公開講座の資料）が分野 engineering の入口を通り、ai_use=local_only のまま保たれ、Noesis の LLM への取り出し口（llm_text）は断る。
    根拠: 2026-12-12 利用者「MIT・TU Delft OCW（CC BY-NC-SA）は家の中だけで使い、クラウドの LLM へ出さない」・2026-12-13「講座は推奨から順に全部入れて」。"""
    pub = pool.Scope(False)
    r = intake.intake("engineering", pub, {"ident": "ocw:tudelft/electrical-machines-and-drives/lecture1.pdf", "kind": "lecture", "title": "Electrical machines and drives — lecture1",
                                           "meta": {"source": "tudelft-ocw", "license": "CC BY-NC-SA 4.0"}}, body="誘導機の等価回路", chunks=[{"text": "誘導機の等価回路"}],
                      policy={"ai_use": "local_only", "store_fulltext": True, "basis": "非営利の公開講座は家の中だけ"}, via="link")
    assert r["created"] is True and r["policy"]["sensitivity"] == "public" and r["policy"]["ai_use"] == "local_only"
    with pytest.raises(guard.VaultRefused):
        access.llm_text("engineering", r["id"])


def test_builtin_shards_and_vault_flags_cannot_be_downgraded(client):
    """目的: 既定の分野に守る資料（規格・案件・アイデア）が含まれ、名前で金庫と決まるものは作る側が公開と言っても金庫になる。根拠: fail-closed（2026-11-29 決定）。"""
    shards = registry.load()
    assert {"general", "papers", "patents_public", "software", "law", "economy", "engineering", "standards_public"} <= {s.id for s in shards.values() if not s.vault}
    assert {s.id for s in shards.values() if s.vault} == {"standards", "patents_vault", "ideas_vault"}
    assert registry.add("my_vault", "私の金庫", vault=False).vault is True
    assert registry.add("biology", "生物").vault is False
    with pytest.raises(ShardError):
        registry.add("Bad Name", "x")
    with pytest.raises(ShardError):
        registry.add("biology", "again")


def test_registry_writes_go_through_writer(client):
    """分野の設定（knowledge.json）の書き込みは書き手（writer.write_file）を通る。

    根拠: 設定の書き込みを 1 か所に寄せる（重複の整理・2026-12-01）。書き手を通らないと、QNAP の
    書き込みの記録・休止中の書き込みの数え・設定の覚えの破棄から漏れる。
    """
    from noesis import writer

    coord = writer.get()
    before = coord.writes["knowledge.registry"]
    registry.add("chemistry", "化学")
    registry.set_state("chemistry", "dormant")
    assert coord.writes["knowledge.registry"] == before + 2
    assert registry.get("chemistry").state == "dormant"
    assert not list(registry._conf_path().parent.glob("*.tmp"))  # noqa: SLF001


def test_state_switch_dormant_blocks_and_resume_keeps_data(client):
    """目的: 休止の分野は開かず 409、戻すと中身がそのまま。常駐・索引のみ・休止の切り替えが API で働く。根拠: 分野の状態（調査 3 章）。"""
    put("general", 1)
    assert client.put(f"{K}/shards/general/state", json={"state": "dormant"}, headers=CSRF_HEADERS).status_code == 200
    assert pool.open_indexes() == [] and pool.open_bodies() == []      # 休止は全部閉じる
    r = client.post(f"{K}/search", json={"q": "テスト資料"}, headers=CSRF_HEADERS)
    assert r.status_code == 200 and {"shard": "general", "reason": "dormant"} in r.json()["skipped"]
    assert client.post(f"{K}/search", json={"q": "テスト資料", "shards": ["general"]}, headers=CSRF_HEADERS).status_code == 409
    with pytest.raises(ShardError) as e:
        put("general", 2)
    assert e.value.status == 409
    assert client.put(f"{K}/shards/general/state", json={"state": "bogus"}, headers=CSRF_HEADERS).status_code == 422
    assert client.put(f"{K}/shards/general/state", json={"state": "index_only"}, headers=CSRF_HEADERS).status_code == 200
    hits = client.post(f"{K}/search", json={"q": "テスト資料"}, headers=CSRF_HEADERS).json()["hits"]
    assert [h["doc"]["ident"] for h in hits] == ["note:doc-1"]


def test_body_lru_limit_idle_and_resident(client):
    """目的: 本体は要るときだけ開き、同時に開く数の上限（LRU）と使われない時間で閉じる。常駐は閉じない。索引は開いたまま。根拠: 常駐の NAS で大量の分野を軽く持つ（調査 3 章）。"""
    registry.set_options(max_open_bodies=2, idle_seconds=3600)
    for s in ("papers", "law", "economy"):
        put(s, 1)
    assert len(pool.open_bodies()) <= 2 and "economy" in pool.open_bodies()      # 古い順に閉じ、最後に使ったものが残る
    assert "papers" not in pool.open_bodies()
    registry.set_state("economy", "resident")
    for s in ("papers", "law"):
        put(s, 2)
    assert "economy" in pool.open_bodies()      # 常駐は LRU の数え方にも入らず閉じない
    assert {"papers", "law", "economy"} <= set(pool.open_indexes())      # 索引は開いたまま
    # 使われない時間
    registry.set_options(idle_seconds=5)
    e = pool._entries["law"]  # noqa: SLF001
    e.body_used = time.monotonic() - 100
    with pool.acquire("papers", VAULT, body=True):
        pass
    assert "law" not in pool.open_bodies()
    # 閉じた本体は、次に要るとき開き直せて、中身が残っている
    assert access.get_document(VAULT, "law", 1, body=True)["doc"]["body"]["chunks"][0]["text"].startswith("チャンク1")


# ---- ファイルの配置・公開と金庫の分離 ----

def test_layout_index_and_body_are_separate_files_and_vault_is_separate_dir(client):
    """目的: 分野ごとに索引と本体が別のファイル、金庫は別のフォルダ・別の接続。本文は索引の DB に入らない。根拠: 3 層（索引は小さく常に開く・本体は大きい）・公開と金庫の DB を分ける（1.6.1）。"""
    put("papers", 1)
    put("ideas_vault", 1, body="金庫だけの語")
    root = registry.root()
    for s in ("papers", "ideas_vault"):
        assert (root / s / shardstore.INDEX_FILE).exists() and (root / s / shardstore.BODY_FILE).exists()
    idx = pool._entries["papers"].index  # noqa: SLF001
    tables = {r[0] for r in idx.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "bodies" not in tables and "chunks" not in tables
    assert idx.execute("SELECT COUNT(*) FROM docs").fetchone()[0] == 1
    assert pool._entries["papers"].index is not pool._entries["ideas_vault"].index  # noqa: SLF001
    assert (root / "papers").resolve() != (root / "ideas_vault").resolve()
    assert oct((root / "ideas_vault").stat().st_mode & 0o777) == "0o700"
    # 公開の分野のファイルに、金庫の文書の文字列が入らない（同じ語でも別のファイル）
    pool.close_all()
    for f in (root / "papers").iterdir():
        assert "金庫だけの語".encode() not in f.read_bytes()


def test_vault_scope_required_for_every_read_and_write_path(client):
    """目的: スコープの無い金庫の読み出し・書き込み・配りを全部断る（403）。公開だけが既定。根拠: 守る資料は本人のログインか連携の鍵 vault だけ（1.6）。"""
    put("ideas_vault", 1)
    pub = pool.PUBLIC
    with pytest.raises(ShardError) as e:
        access.get_document(pub, "ideas_vault", 1)
    assert e.value.status == 403
    for fn in (lambda: access.search(pub, "テスト", shards=["ideas_vault"]), lambda: access.feed(pub, "ideas_vault"), lambda: put("ideas_vault", 2, scope=pub),
               lambda: intake.remove("ideas_vault", pub, 1), lambda: access.llm_text("ideas_vault", 1)):
        with pytest.raises((ShardError, guard.VaultRefused)):
            fn()
    # 既定の検索・一覧は金庫を見せない（黙って除く）
    assert access.search(pub, "テスト")["hits"] == [] and "ideas_vault" not in {s["id"] for s in access.list_shards(pub)}
    assert "ideas_vault" in {s["id"] for s in access.list_shards(VAULT)}


def test_api_scopes_session_link_vault_and_read_token(client):
    """目的: API の範囲。本人のログインは金庫も可（include_vault 明示）・連携の鍵は vault を持つときだけ・読み取りの鍵は不可。要求しないときは公開だけ。根拠: 1.6.2。"""
    put("ideas_vault", 1)
    put("general", 1)
    body = {"q": "テスト資料"}
    assert [h["shard"] for h in client.post(f"{K}/search", json=body, headers=CSRF_HEADERS).json()["hits"]] == ["general"]
    r = client.post(f"{K}/search", json={**body, "include_vault": True}, headers=CSRF_HEADERS)
    assert r.status_code == 200 and {h["shard"] for h in r.json()["hits"]} == {"general", "ideas_vault"}
    assert client.get(f"{K}/documents/ideas_vault/1", headers=CSRF_HEADERS).status_code == 403      # 名指ししても include_vault が無ければ断る
    assert client.get(f"{K}/documents/ideas_vault/1?include_vault=true").status_code == 200
    plain = link_client(client, "public")
    assert plain.post(f"{K}/search", json={**body, "include_vault": True}).status_code == 403
    assert plain.get(f"{K}/documents/ideas_vault/1?include_vault=true").status_code == 403
    assert plain.get("/api/v1/changes?shard=ideas_vault").status_code == 403
    assert plain.get(f"{K}/shards?include_vault=true").status_code == 403
    assert plain.get(f"{K}/shards").json()["vault_permitted"] is False
    read_tok = TestClient(client.app)
    read_tok.headers.update({"Authorization": "Bearer " + auth.create_token(1, "r", scope="read", sens="public,confidential,vault")["token"]})
    assert read_tok.post(f"{K}/search", json={**body, "include_vault": True}).status_code == 403      # read のトークンは vault を持てない
    cdv = link_client(client, "public,vault")
    r = cdv.post(f"{K}/search", json={**body, "include_vault": True})
    assert r.status_code == 200 and {h["shard"] for h in r.json()["hits"]} == {"general", "ideas_vault"}
    assert cdv.get("/api/v1/changes?shard=ideas_vault").status_code == 200
    # 管理（分野の追加・状態）は連携の鍵では入れない
    assert cdv.put(f"{K}/shards/general/state", json={"state": "dormant"}).status_code in (401, 403)
    assert cdv.post(f"{K}/shards", json={"id": "newone"}).status_code in (401, 403)


# ---- 金庫は LLM に入らない ----

def test_vault_text_is_refused_by_every_llm_entry_and_taint_blocks_concatenation(client, monkeypatch):
    """目的: 金庫から読んだ文字列（印つき）・金庫を読んだ処理の中は、LLM の入口 3 つ（complete・_post・_post_gateway）で断る。連結して印が消えても汚染で止まる。根拠: ハブの LLM は守る資料に触れない（1.6）。"""
    text = access.get_document(VAULT, "ideas_vault", put("ideas_vault", 1)["id"], body=True)["doc"]["abstract"]
    assert isinstance(text, guard.VaultText)
    guard.clear()
    with pytest.raises(llm.LlmNotAllowed):
        asyncio.run(llm.complete("m", [{"role": "user", "content": text}]))
    with pytest.raises(llm.LlmNotAllowed):
        asyncio.run(llm._post({"messages": [{"role": "user", "content": text}]}, "k"))  # noqa: SLF001
    with pytest.raises(llm.LlmNotAllowed):
        asyncio.run(llm._post_gateway("http://gw.invalid", {"messages": [{"content": text}]}, "k", 5.0))  # noqa: SLF001
    plain = "あ" + str(text)
    assert not isinstance(plain, guard.VaultText)
    guard.mark_read()      # 金庫を読んだ処理（要求）の中
    with pytest.raises(llm.LlmNotAllowed):
        asyncio.run(llm.complete("m", [{"role": "user", "content": plain}]))
    guard.clear()
    guard.check_llm_payload([{"role": "user", "content": "普通の文"}])      # 印も汚染も無ければ通る


def test_llm_text_only_for_public_allowed_documents(client):
    """目的: LLM へ渡す文書の取り出し口 llm_text は、公開の分野で ai_use=allowed の文書だけ。金庫・local_only・prohibited は断る。根拠: ai_use の決まり（ControlDeck の intake と同じ）。"""
    a = put("general", 1)["id"]
    b = put("general", 2, policy={"ai_use": "local_only"})["id"]
    c = put("general", 3, policy={"ai_use": "prohibited"})["id"]
    v = put("ideas_vault", 1)["id"]
    assert "テスト資料1" in access.llm_text("general", a) and "赤いクジラ" in access.llm_text("general", a)
    for sid, d in (("general", b), ("general", c), ("ideas_vault", v)):
        with pytest.raises(guard.VaultRefused):
            access.llm_text(sid, d)


def _imports(path: Path) -> set[str]:
    out = set()
    for node in ast.walk(ast.parse(path.read_text("utf-8"))):
        if isinstance(node, ast.Import):
            out |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            out.add(base)
            out |= {f"{base}.{a.name}" for a in node.names}
    return out


def test_code_check_llm_callers_never_import_vault_readers():
    """目的（コードの検査）: LLM を呼ぶモジュール（llm を import するもの）が、知識の読み出し（access・pool・shardstore・intake）を import しない。新しい LLM の処理が金庫を読む道を、足した時点で落とす。
    根拠: 金庫は LLM の処理（下ごしらえ・要約・抽出）に入れない。例外は guard だけ（LLM の入口が検査に使う）。"""
    readers = ("noesis.knowledge.access", "noesis.knowledge.pool", "noesis.knowledge.shardstore", "noesis.knowledge.intake", "noesis.knowledge_router")
    bad = []
    llm_users = []
    for p in PKG.rglob("*.py"):
        imps = _imports(p)
        uses_llm = bool(imps & {"noesis.llm", "noesis.llm_task", "noesis.llm_try", "noesis.llm_models"}) or {"llm", "noesis.llm"} & imps or "noesis.llm" in " ".join(imps)
        if p.name == "llm.py" or uses_llm:
            llm_users.append(p.name)
            if imps & set(readers) or any(i.startswith("noesis.knowledge.") and i.split(".")[2] in ("access", "pool", "shardstore", "intake") for i in imps):
                bad.append(p.name)
    assert len(llm_users) >= 10      # 検査が空振りしていない
    assert bad == [], f"LLM を呼ぶモジュールが知識の読み出しを import しています: {bad}"
    assert "access" not in (PKG / "llm.py").read_text("utf-8").replace("knowledge import guard", "")


def test_code_check_only_intake_writes_to_shards():
    """目的（コードの検査）: shardstore.write_document・remove_document を呼ぶのは intake.py だけ。docs・bodies・chunks・vecs への INSERT/UPDATE/DELETE も shardstore.py だけ。
    根拠: Noesis の知識への書き込みは入口 1 つ（policy を入口で一度だけ決める）。"""
    callers = {}
    for p in PKG.rglob("*.py"):
        text = p.read_text("utf-8")
        if re.search(r"\b(write_document|remove_document)\(", text) and p.name != "shardstore.py":
            callers[p.name] = text
    assert set(callers) == {"intake.py"}
    sql = re.compile(r"(INSERT\s+(OR\s+\w+\s+)?INTO|UPDATE|DELETE\s+FROM)\s+(docs|docs_bi|vecs|bodies|chunks|chunks_bi)\b", re.I)      # change_log はニュースの DB（changes.py）にもある別の表
    offenders = [p.name for p in PKG.rglob("*.py") if p.name != "shardstore.py" and sql.search(p.read_text("utf-8"))]
    assert offenders == [], offenders
    # 書き込みの API は intake を通る（knowledge_router は shardstore を import しない）
    assert "shardstore" not in (PKG / "knowledge_router.py").read_text("utf-8")


# ---- 入口 ----

def test_intake_forces_class_and_refuses_confidential_into_public(client):
    """目的: 区分は入口が決める。公開の分野に confidential を言い張る入力は断る。金庫の分野は常に confidential・ai_use は local_only 以上。根拠: policy は入口で一度だけ（ControlDeck の intake と同じ形）。"""
    with pytest.raises(ShardError):
        put("general", 1, policy={"sensitivity": "confidential"})
    r = put("ideas_vault", 1, policy={"ai_use": "allowed", "sensitivity": "public"})
    assert r["policy"]["sensitivity"] == "confidential" and r["policy"]["ai_use"] == "local_only" and r["policy"]["vault"] is True
    r2 = put("ideas_vault", 2, policy={"ai_use": "prohibited"})
    assert r2["policy"]["ai_use"] == "prohibited"
    g = put("general", 3)
    assert g["policy"]["sensitivity"] == "public" and g["policy"]["ai_use"] == "allowed" and g["policy"]["decided_by"] == "noesis-intake"
    stored = access.get_document(VAULT, "ideas_vault", r["id"])["doc"]
    assert stored["sensitivity"] == "confidential" and stored["policy"]["decided_by"] == "noesis-intake"
    with pytest.raises(ShardError):
        intake.write(object(), VAULT, doc())      # 判定（admit）を通らない入れ物は断る
    adm = intake.admit("general", pool.PUBLIC)
    forged = intake.Admission(adm.shard, adm.vault, "public", "allowed", True, "", "x", {})      # _mint の無い偽造
    with pytest.raises(ShardError):
        intake.write(forged, pool.PUBLIC, doc())


def test_standard_policy_comes_from_controldeck_and_noesis_does_not_judge(client):
    """目的: 規格は ControlDeck の判定済み policy（store_fulltext・ai_use・basis）を連携の鍵で受け取り、その値に従う。Noesis 側では判定しない（無い・手書きは断る）。
    根拠: 規格のライセンス判定器は ControlDeck の standards_license が正（2026-11-29）。"""
    with pytest.raises(ShardError):
        put("standards", 1)      # policy 無し
    with pytest.raises(ShardError):
        put("standards", 1, policy={"ai_use": "local_only", "store_fulltext": True, "basis": "手書き"}, via="session")
    with pytest.raises(ShardError):
        put("standards", 1, policy={"ai_use": "local_only", "store_fulltext": True}, via="link")      # basis が無い
    ok = put("standards", 1, policy={"ai_use": "local_only", "store_fulltext": True, "basis": "個人の複製の範囲", "decision": {"rule": "x"}}, via="link")
    assert ok["policy"]["decided_by"] == "controldeck" and ok["policy"]["basis"] == "個人の複製の範囲" and ok["policy"]["decision"] == {"rule": "x"}
    # 保存が許されない文書は本文を書かない（題名などの断片だけ）
    with pytest.raises(ShardError):
        put("standards", 2, policy={"ai_use": "local_only", "store_fulltext": False, "basis": "保存不可"}, via="link")
    meta = intake.intake("standards", VAULT, doc(3), policy={"ai_use": "local_only", "store_fulltext": False, "basis": "保存不可"}, via="link",
                         chunks=[{"text": "規格名 X", "locator": {"kind": "metadata"}}])
    got = access.get_document(VAULT, "standards", meta["id"], body=True)["doc"]
    assert got["store_fulltext"] is False and "body" not in got
    assert pool._entries["standards"].body.execute("SELECT COUNT(*) FROM bodies WHERE doc_id = ?", (meta["id"],)).fetchone()[0] == 0  # noqa: SLF001
    # 規格を公開の分野へ入れる・ai_use prohibited に埋め込みは付けない
    with pytest.raises(ShardError):
        put("general", 5, policy={"ai_use": "prohibited"}, vectors=[[1.0, 0.0]])


def test_intake_is_idempotent_versions_and_tombstones(client):
    """目的: 同じ内容の再送は何もしない（PC の送り待ちの再送のため）・更新は版を積み増す・削除は墓標。根拠: 同期は「正本が 1 つ」・同じ操作を 2 回送っても同じ結果（1.6）。"""
    a = put("general", 1)
    assert a["created"] and not a["unchanged"]
    b = put("general", 1)
    assert b["unchanged"] and b["id"] == a["id"]
    c = intake.intake("general", VAULT, {**doc(1), "title": "改題", "version": "2"}, body="新しい本文", chunks=[{"text": "新チャンク"}])
    assert not c["created"] and not c["unchanged"] and c["id"] == a["id"]
    got = access.get_document(VAULT, "general", a["id"], body=True)["doc"]
    assert got["title"] == "改題" and got["version"] == "2" and got["body"]["text"] == "新しい本文" and len(got["body"]["chunks"]) == 1
    assert access.search(VAULT, "テスト資料1", shards=["general"])["hits"] == []      # 旧題は索引から消えている
    assert len(access.search(VAULT, "改題", shards=["general"])["hits"]) == 1
    feed = access.feed(VAULT, "general")
    assert [(x["op"], x["id"]) for x in feed["changes"]] == [("upsert", a["id"])] and feed["changes"][0]["seq"] == 2
    intake.remove("general", VAULT, a["id"])
    feed = access.feed(VAULT, "general", cursor=2)
    assert feed["changes"] == [{"seq": 3, "kind": "docs", "id": a["id"], "op": "delete", "data": None}]
    with pytest.raises(ShardError):
        intake.remove("general", VAULT, a["id"])


def test_search_modes_index_deep_and_int8_vectors(client):
    """目的: 索引だけ（既定）・deep（本体のチャンク）・埋め込み（INT8 の総当たり）の 3 通りで探せる。根拠: 索引は常に開く・本体は必要なときだけ・PC が止まっていても意味検索（遅くてよい）。"""
    intake.intake("papers", VAULT, doc(1), chunks=[{"text": "深海の発光生物"}], vectors=[[1.0, 0.0, 0.0]])
    intake.intake("papers", VAULT, doc(2, title="別の題"), chunks=[{"text": "山の植物"}], vectors=[[0.0, 1.0, 0.0]])
    assert access.search(VAULT, "発光生物", shards=["papers"])["hits"] == []      # 索引（題と要旨）には無い
    deep = access.search(VAULT, "発光生物", shards=["papers"], deep=True)["hits"]
    assert [h["doc"]["ident"] for h in deep] == ["note:doc-1"] and "発光" in deep[0]["snippet"]
    v = access.search(VAULT, "", shards=["papers"], vector=[0.1, 0.9, 0.0])["hits"]
    assert v[0]["doc"]["ident"] == "note:doc-2" and v[0]["score"] > 0.9
    scale, blob = shardstore.quantize([0.5, -1.0, 0.25])
    assert len(blob) == 3 and abs(scale - 1 / 127) < 1e-9
    with pytest.raises(ShardError):
        access.search(VAULT, "", shards=["papers"], vector=[0.0, 0.0])      # ゼロのベクトルは断る


# ---- /changes の分野ごとの配り ----

def test_changes_per_shard_feed_and_news_changes_unchanged(client):
    """目的: /changes?shard= で分野ごとに配れる（cursor は分野ごと・続きがある・reset・分野をまたいで混ざらない）。shard を付けない /changes（ニュース）は従来どおり。
    根拠: N3 で PC の写しが選んだ分野だけ追いつく。ニュースの既存の動きを変えない。"""
    for n in range(1, 6):
        put("papers", n)
    put("law", 1)
    r = client.get("/api/v1/changes?shard=papers&limit=3").json()
    assert r["shard"] == "papers" and len(r["changes"]) == 3 and r["has_more"] is True and r["latest"] == 5 and r["cursor"] == 3
    assert all(c["data"]["body"] for c in r["changes"])
    r2 = client.get(f"/api/v1/changes?shard=papers&cursor={r['cursor']}&limit=3").json()
    assert [c["seq"] for c in r2["changes"]] == [4, 5] and r2["has_more"] is False
    assert client.get("/api/v1/changes?shard=papers&cursor=99").json()["reset"] is True
    assert [c["data"]["ident"] for c in client.get("/api/v1/changes?shard=law").json()["changes"]] == ["note:doc-1"]
    assert client.get("/api/v1/changes?shard=nonexistent").status_code == 404
    assert client.put(f"{K}/shards/papers/state", json={"state": "dormant"}, headers=CSRF_HEADERS).status_code == 200
    assert client.get("/api/v1/changes?shard=papers").status_code == 409
    news = client.get("/api/v1/changes").json()
    assert set(news) >= {"cursor", "latest", "changes"} and "shard" not in news and news["changes"] == []


def test_news_untouched_by_shard_writes(client):
    """目的: 知識の分野への書き込みはニュースの記録（/changes の latest）に現れない。根拠: N2 は器と口だけ・ニュースの動きは変えない。"""
    before = client.get("/api/v1/changes").json()
    put("general", 1)
    put("ideas_vault", 1)
    assert client.get("/api/v1/changes").json() == before and before["latest"] == 0


def test_write_api_via_link_requires_vault_for_vault_shard_and_session_is_csrf_checked(client):
    """目的: 書き込み API の経路。連携の鍵は公開の分野へ書ける・金庫へは vault が要る・ログインは CSRF 検査つき・読み取りの鍵は書けない。根拠: 守る資料は本人か vault の鍵だけ。"""
    body = {"shard": "general", "ident": "note:api-1", "kind": "note", "title": "API の資料", "body": "本文", "chunks": [{"text": "本文のチャンク"}]}
    assert client.post(f"{K}/documents", json=body, headers={"Origin": "http://evil.example"}).status_code == 403      # 別サイトからのログイン済みの書き込みは断る
    assert client.post(f"{K}/documents", json=body, headers=CSRF_HEADERS).status_code == 200
    plain, cdv = link_client(client, "public"), link_client(client, "public,vault")
    assert plain.post(f"{K}/documents", json={**body, "ident": "note:api-2"}).status_code == 200
    vbody = {**body, "shard": "patents_vault", "ident": "note:api-3"}
    assert plain.post(f"{K}/documents", json=vbody).status_code == 403
    assert cdv.post(f"{K}/documents", json=vbody).status_code == 200
    sbody = {**body, "shard": "standards", "ident": "standard:iso-1"}
    assert cdv.post(f"{K}/documents", json=sbody).status_code == 422      # 判定済み policy が無い
    assert cdv.post(f"{K}/documents", json={**sbody, "policy": {"ai_use": "local_only", "store_fulltext": True, "basis": "判定済み"}}).status_code == 200
    assert client.post(f"{K}/documents", json={**vbody, "ident": "note:api-4"}, headers=CSRF_HEADERS).status_code == 200      # 本人は金庫へも書ける
    rd = TestClient(client.app)
    rd.headers.update({"Authorization": "Bearer " + auth.create_token(1, "r", scope="read")["token"]})
    assert rd.post(f"{K}/documents", json=body).status_code == 403
    assert cdv.delete(f"{K}/documents/patents_vault/1").status_code == 200
    assert plain.delete(f"{K}/documents/patents_vault/2").status_code == 403


def test_shard_list_hides_details_unless_asked_and_reports_sizes(client):
    """目的: 一覧は件数と状態だけ、detail=true（エキスパート）で大きさ・開閉・種類別が出る。根拠: UI は普段使うものだけ・詳細はエキスパート。"""
    put("papers", 1)
    rows = {s["id"]: s for s in client.get(f"{K}/shards").json()["shards"]}
    assert rows["papers"]["docs"] == 1 and "index_bytes" not in rows["papers"] and "ideas_vault" not in rows
    d = {s["id"]: s for s in client.get(f"{K}/shards?detail=true&include_vault=true").json()["shards"]}
    assert d["papers"]["index_bytes"] > 0 and d["papers"]["kinds"] == {"note": 1} and d["ideas_vault"]["docs"] == 0


# ---- 目録（N4: ControlDeck の移行の照合） ----

GOLDEN_FP = "93af4ba8c0f943115008d7a9373b9bb0ae433053e8766a740f8fbde768680bbb"      # ControlDeck 側の試験（test_noesis_migrate.py）と同じ値。作りが片方だけ変わったら両方が落ちる
GOLDEN_META_FP = "042c33cdea1b5cfdebda7b690e7063b9fab2fcd764c19559c40fe742d3dcbe75"


def test_manifest_fingerprints_match_the_controldeck_spec_and_page(client):
    """目的: 文書の目録（GET /knowledge/manifest/{分野}）が、中身の指紋・meta の指紋・埋め込みの数・区分を返し、ページで続きを読める。指紋の作りは ControlDeck の移行と同じ（固定値で縛る）。
    根拠: 2026-11-30 N4（一般の知識の移行）。件数と中身の sha256 で元と照らし合わせる（計画 1.6 の「件数と中身の照合」）。"""
    assert shardstore.doc_fingerprint("other", "題", "", "s", "本文", [{"text": "a", "locator": {"page": 1}}, {"text": "b"}]) == GOLDEN_FP
    assert shardstore.meta_fingerprint({"controldeck": {"a": 1, "b": [1, "日"]}}) == GOLDEN_META_FP
    chunks = [{"text": "a", "locator": {"page": 1}}, {"text": "b"}]
    for n in (1, 2, 3):
        intake.intake("general", pool.PUBLIC, {"ident": f"note:m-{n}", "kind": "other", "title": "題", "source": "s", "meta": {"n": n}}, body="本文", chunks=chunks, vectors=[[1.0, 0.0], [0.0, 1.0]] if n == 2 else None)
    api = link_client(client, "public")
    first = api.get(f"{K}/manifest/general?limit=2").json()
    assert first["total"] == 3 and len(first["docs"]) == 2 and first["next_after"] == first["docs"][-1]["id"]
    rest = api.get(f"{K}/manifest/general?after_id={first['next_after']}&limit=2").json()
    assert len(rest["docs"]) == 1 and rest["next_after"] is None
    docs = first["docs"] + rest["docs"]
    assert {d["fp"] for d in docs} == {GOLDEN_FP} and [d["n_vecs"] for d in docs] == [0, 2, 0]
    assert all(d["sensitivity"] == "public" and d["meta_fp"] == shardstore.meta_fingerprint({"n": i + 1}) for i, d in enumerate(docs))
    # light（2026-12-18）: 本体を読まず fp は空・ほかの欄と件数・ページの続きは同じ（講座の取り込みの「入っているか」の確認用。QNAP で本体を読むと 1 ページ数分かかった）
    lite = api.get(f"{K}/manifest/general?limit=2&light=true").json()
    assert lite["total"] == 3 and lite["next_after"] == first["next_after"]
    assert [d["ident"] for d in lite["docs"]] == [d["ident"] for d in first["docs"]] and {d["fp"] for d in lite["docs"]} == {""}
    assert [d["n_vecs"] for d in lite["docs"]] == [0, 2] and [d["meta_fp"] for d in lite["docs"]] == [d["meta_fp"] for d in first["docs"]]


def test_manifest_follows_the_vault_scope(client):
    """目的: 金庫の分野の目録はスコープ（本人のログインか vault の鍵）が無ければ 403。公開の鍵では金庫の指紋も件数も見えない。根拠: 公開と金庫の分離（1.6）。"""
    put("ideas_vault", 1)
    plain, cdv = link_client(client, "public"), link_client(client, "public,vault")
    assert plain.get(f"{K}/manifest/ideas_vault").status_code == 403
    assert plain.get(f"{K}/manifest/ideas_vault?include_vault=true").status_code == 403
    assert cdv.get(f"{K}/manifest/ideas_vault").status_code == 403      # 名指ししても include_vault が無ければ断る
    assert cdv.get(f"{K}/manifest/ideas_vault?include_vault=true").json()["total"] == 1


# ---- 機密 → 金庫の分野（N4 の機密版: ControlDeck の移行が general_vault へ書く形） ----

def test_controldeck_confidential_migration_lands_only_in_the_vault(client):
    """目的: ControlDeck の移行（noesis_migrate --sensitivity confidential）が送る形（policy.sensitivity=confidential・ai_use=allowed・include_vault）が、金庫の分野 general_vault へ
    confidential・local_only で入り、公開の検索・公開の範囲の目録と分野の一覧・LLM の入口（llm_text）・vault の無い鍵のどれからも見えないこと。金庫の目録は vault の鍵だけが読める。
    根拠: 2026-11-30 利用者の決定（機密の文書 298 件を Noesis の金庫へ移す）。守る資料は Noesis の LLM・公開の分野に出さない（1.6）。"""
    assert client.post(f"{K}/shards", json={"id": "general_vault", "label": "一般（機密）"}, headers=CSRF_HEADERS).json()["vault"] is True      # _vault で終わる分野は常に金庫
    plain, cdv = link_client(client, "public"), link_client(client, "public,vault")
    body = {"shard": "general_vault", "ident": "controldeck:chat-abc/a1", "kind": "other", "title": "添付", "source": "chat", "include_vault": True, "body": "青い秘密の本文",
            "chunks": [{"text": "青い秘密のチャンク", "locator": {}}], "meta": {"controldeck": {"conversation": {"collection": "chat-abc", "id": "abc"}}},
            "policy": {"ai_use": "allowed", "store_fulltext": True, "sensitivity": "confidential", "basis": "source_fact", "decision": {"by": "controldeck-n4-vault"}}}
    assert plain.post(f"{K}/documents", json=body).status_code == 403      # vault の無い鍵は金庫へ書けない
    assert plain.get(f"{K}/manifest/general_vault?include_vault=true").status_code == 403
    r = cdv.post(f"{K}/documents", json=body)
    assert r.status_code == 200 and r.json()["created"] is True and r.json()["policy"]["sensitivity"] == "confidential" and r.json()["policy"]["ai_use"] == "local_only"
    assert cdv.post(f"{K}/documents", json=body).json()["unchanged"] is True      # 再送は何もしない
    row = cdv.get(f"{K}/manifest/general_vault?include_vault=true").json()["docs"][0]
    assert row["sensitivity"] == "confidential" and row["ai_use"] == "local_only" and row["ident"] == "controldeck:chat-abc/a1"
    # 公開の範囲からは、検索・一覧・目録・文書の読み出し・LLM の入口のどれにも出ない
    assert "general_vault" not in {s["id"] for s in plain.get(f"{K}/shards").json()["shards"]}
    assert "general_vault" not in {s["id"] for s in cdv.get(f"{K}/shards").json()["shards"]}      # 鍵に vault があっても include_vault を付けなければ公開だけ
    assert all(h.get("shard") != "general_vault" for h in plain.post(f"{K}/search", json={"q": "青い秘密"}).json()["hits"])
    assert all(h.get("shard") != "general_vault" for h in cdv.post(f"{K}/search", json={"q": "青い秘密"}).json()["hits"])
    assert plain.post(f"{K}/search", json={"q": "青い秘密", "shards": ["general_vault"]}).status_code in (403, 404)
    with pytest.raises(guard.VaultRefused):
        access.llm_text("general_vault", row["id"])
    assert any(h.get("shard") == "general_vault" for h in cdv.post(f"{K}/search", json={"q": "青い秘密", "include_vault": True, "deep": True}).json()["hits"])      # vault の鍵が名指しすれば引ける


def test_standards_public_takes_only_controldeck_decided_allowed_documents(client):
    """目的: 米国政府の公開規格だけの公開の分野 standards_public は、ControlDeck が判定済みの policy（連携の鍵）で ai_use=allowed のものだけ受ける。
    根拠: 2026-12-02 利用者「公開の特許・規格を Noesis へ同期」。購入した規格は standards（金庫）のまま・公開の分野へは入れない（fail-closed）。"""
    sh = registry.load()["standards_public"]
    assert sh.vault is False and sh.needs_policy is True and registry.is_vault_id("standards_public") is False
    pol = {"ai_use": "allowed", "store_fulltext": True, "basis": "us_gov_public（17 U.S.C. 105）", "decision": {"instrument": "us_gov_public"}}
    with pytest.raises(ShardError):
        intake.intake("standards_public", pool.PUBLIC, doc(1), body="本文", chunks=[{"text": "x"}])      # policy 無し
    with pytest.raises(ShardError):
        intake.intake("standards_public", pool.PUBLIC, doc(1), policy=pol, via="session", body="本文", chunks=[{"text": "x"}])      # 手書き
    for use in ("local_only", "prohibited"):
        with pytest.raises(ShardError):
            intake.intake("standards_public", pool.PUBLIC, doc(1), policy={**pol, "ai_use": use}, via="link", body="本文", chunks=[{"text": "x"}])
    res = intake.intake("standards_public", pool.PUBLIC, doc(2), policy=pol, via="link", body="本文 青い空", chunks=[{"text": "青い空"}])
    assert res["created"] is True
    hits = access.search(pool.PUBLIC, "青いペンギン", shards=["standards_public"])["hits"]
    assert [h["shard"] for h in hits] == ["standards_public"] and hits[0]["doc"]["sensitivity"] == "public"
    assert "standards_public" in [h["shard"] for h in access.search(pool.PUBLIC, "青いペンギン")["hits"]]      # 分野を指定しない検索（横断）にも出る
