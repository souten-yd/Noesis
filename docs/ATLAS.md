# Knowledge Atlas（概念の入口）— Noesis 側

計画の正本は ControlDeck 側の `docs/PLAN-knowledge-atlas.md`・`docs/PLAN-sim-knowledge.md`。ここには Noesis が持つ部分の実装と使い方だけを書く。

**2026-12-13: 国会図書館（NDL）専用のコードを削除した**（利用者「国会図書館関係のコードは不要」。データは 0.2.23 の取り除きで正本・写しとも消し済み）。残したのは、NDL 以外でも使う「概念の入口」だけ。

## 残したもの（ControlDeck の simbench・simrefs が使う）
- **概念との結び** `POST /atlas/mentions`（連携の鍵だけ）: `shard` は **engineering か software の必須**（既定の books は無くなった）。文書の断片（`doc_ident`・`chunk_ord`）を概念（entities の type=concept）へ結ぶ。`quote` はチャンクの原文に一字一句あること（空白は無視）を確かめてから受ける。冪等・版つき。`aliases`（日英の対訳・20 まで）で名前が違う既存の概念へ寄せる。元の文書の `sensitivity`・`ai_use` は mentions と、新しく作る概念へ引き継ぐ。
- **名前引き** `GET /atlas/concepts/lookup?name=`・`GET /atlas/suggest?q=`（旧字体を寄せる）。**概念の札** `GET /atlas/concepts/{id}`（上位・下位・関連・根拠の断片・辞書 `wiki`）。**分野の木** `GET /atlas/taxonomy`・`GET /atlas/fields/{code}/concepts`。
- **概念の辞書** `ConceptDict`（Wikipedia 由来・CC BY-SA 4.0）と `POST /atlas/concepts/bulk`: ControlDeck の simbench が `/atlas/concepts/lookup` で名寄せに使うので残した（`docs/PLAN-sim-knowledge.md` §7）。
- **表**（news DB・repl_log の対象）: `taxonomy`（分野 12・小分野 84）・`doc_classes`（読み取りだけ。書き手は無くなった）・`knowledge_mentions`（区分つきの表として同期）。`jobs.target` 列と claims・evidences に足した列（status など）は、古い DB との互換のため残してある（列を落とす移行はしない）。
- 鍵の範囲: 読み出しは既定で公開だけ。金庫の文書から来た根拠は件数にも入れない。`include_vault=true` は vault を許した連携の鍵だけ。

## 消したもの（2026-12-13）
- コード: `conn_ndl.py`（取得）・`ndl_store.py`（原本の置き場）・`source_purge.py`（取り除き）・`atlas_priority.py`（優先と atlas.* の仕事の作り手）・`atlas_claims.py`（本の項目）・`knowledge/quota.py` と `registry` の `limits`・`set_limits`・`usage`（分野の容量の枠。books だけが持っていた）・`shardstore` の `prefix_*`・`remove_many`・`intake.remove_prefix`・`count_prefix`・`peer.forget_docs`（取り除きだけが使っていた）。
- API: `GET /atlas/books`・`/atlas/books/{pid}`・`/atlas/books/{pid}/concepts`・`/atlas/concepts/{id}/books`・`/atlas/progress`・`/atlas/status`・`POST`/`DELETE /atlas/books/{pid}/priority`・`/atlas/books/{pid}/triage|include|redo`・`/atlas/classes`・`/atlas/claims`・`/atlas/claims/{id}/status`・`/atlas/claims/status-bulk`・`GET /knowledge/books/{pid}/page/{koma}`・`.../text`・`POST /knowledge/demand`・`GET`/`POST /connectors/ndl/purge`。
- connector `ndl_catalog`・`ndl_text`（と利用条件の行・画面のカード・取り除きのカード）。仕事の種類 `atlas.triage`・`atlas.p2`〜`atlas.p5`（claim の kinds に指定すると ValueError）。表 `knowledge_demand` のモデル（書くだけで読み手が無かった。古い DB の表は残る）。
- 概念の札の `claims`・`hidden_claims`・`definitions`・`book_list`・`timeline`・`fields`・`books`（本の数は `docs` に改めた）。
- 分野 `books`: BUILTIN から外し、`registry.RETIRED` に入れた。理由は docs/ARCHITECTURE.md 14.6。

## 古い DB・古い設定が残っても落ちない
- `connectors.json` に `ndl_*` の行が残っても、`normalize` は SPECS を軸に読むので無視する（状態の `ndl_*` も読まれないだけ）。
- `shards.json` に `books` の行が残っても `registry.load` が飛ばす。`data/knowledge/books/` の索引・本体のファイルは開かれない（手で消してよい）。
- 古い `jobs` に `atlas.*` の行が残っても、claim は KINDS だけを貸す。借りたまま残った行は complete で「未対応の種類」として rejected になり、試行の上限で dead になる。
- 表を落とす移行は足していない（`knowledge_demand`・`doc_classes` の books の行は残るだけ）。

## 運用の注意
- ControlDeck の `atlas_worker`（`atlas.*` の仕事を借りる）と `POST /atlas/mentions` の `shard: "books"`・`/atlas/books/*`・`/atlas/claims` の呼び出しは、Noesis 側で受けなくなった。ControlDeck 側の停止・削除が要る（`news/hub_sync.py` の `atlas_worker.run_once`・`HUB_ATLAS_KINDS`）。
- NDC の記号の範囲で定義した分野の木（`FIELDS`・`SUBS`）は、書き手が無くなったので、engineering・software の概念には分野が付かない。使い道が無ければ縮小する（次の整理）。
